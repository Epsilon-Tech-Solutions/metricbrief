"""CSV upload/paste preview, header mapping, strict validation, checksums, and private raw storage."""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Optional

from app.agency_clients import DomainError, get_agency_profile, get_client
from app.audit import record_audit_event, utc_now_iso
from app.auth import AuthContext, require_permission
from app.config import AppConfig
from app.db import db_transaction, new_id

MAX_CSV_BYTES = 5 * 1024 * 1024  # 5 MB

CANONICAL_CSV_FIELDS = (
    "date",
    "campaign",
    "channel",
    "currency",
    "impressions",
    "clicks",
    "ad_spend",
    "conversions",
    "sessions",
    "users",
)

HEADER_ALIASES = {
    "date": ["date", "day", "reporting_starts", "date_start", "segment_date"],
    "campaign": ["campaign", "campaign_name", "ad_set", "adset_name", "dimension"],
    "channel": ["channel", "platform", "source", "source_provider"],
    "currency": ["currency", "currency_code", "account_currency"],
    "impressions": ["impressions", "impr"],
    "clicks": ["clicks", "link_clicks"],
    "ad_spend": ["ad_spend", "spend", "amount_spent", "cost"],
    "conversions": ["conversions", "results", "purchases", "key_events"],
    "sessions": ["sessions"],
    "users": ["users", "active_users", "total_users"],
}

INT_METRICS = {"impressions", "clicks", "sessions", "users"}
DECIMAL_METRICS = {"ad_spend", "conversions"}
HTML_XSS_RE = re.compile(r"<\s*(script|html|iframe|svg|body|!doctype)\b", re.IGNORECASE)
THOUSANDS_RE = re.compile(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$")


class CsvImportError(DomainError):
    pass


def generate_sample_csv_template(currency: str = "USD") -> str:
    rows = [
        ["date", "campaign", "channel", "currency", "impressions", "clicks", "spend", "conversions", "sessions", "users"],
        ["2026-11-01", "Prospecting - Meta Video", "meta_ads_csv", currency, "14200", "410", "328.50", "18", "390", "312"],
        ["2026-11-02", "Retargeting - Dynamic", "meta_ads_csv", currency, "9850", "312", "245.10", "15", "295", "240"],
        ["2026-11-03", "Prospecting - Meta Video", "meta_ads_csv", currency, "15100", "445", "356.00", "21", "425", "341"],
        ["2026-11-04", "Retargeting - Dynamic", "meta_ads_csv", currency, "10400", "338", "264.80", "16", "320", "258"],
        ["2026-11-05", "Prospecting - Meta Video", "meta_ads_csv", currency, "16200", "479", "384.20", "23", "460", "372"],
        ["2026-11-06", "Retargeting - Dynamic", "meta_ads_csv", currency, "11150", "362", "288.90", "17", "345", "278"],
        ["2026-11-07", "Prospecting - Meta Video", "meta_ads_csv", currency, "14980", "430", "349.40", "19", "410", "330"],
    ]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerows(rows)
    return buf.getvalue()


def detect_header_mapping(headers: list[str], override_mapping: Optional[dict] = None) -> dict[str, Optional[str]]:
    norm_to_orig = {h.strip().lower(): h for h in headers if h and h.strip()}
    mapping: dict[str, Optional[str]] = {field: None for field in CANONICAL_CSV_FIELDS}
    for field, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            if alias in norm_to_orig:
                mapping[field] = norm_to_orig[alias]
                break
    if override_mapping:
        for field, col_name in override_mapping.items():
            if field in mapping:
                if col_name and col_name in headers:
                    mapping[field] = col_name
                elif col_name is None or col_name == "":
                    mapping[field] = None
    return mapping


def _parse_decimal_value(raw: str, is_integer: bool) -> Decimal:
    s = (raw or "").strip()
    if not s:
        raise ValueError("Empty numeric value")
    # Strip optional leading currency symbol like $, £, € only if clean, reject garbage
    if s[0] in ("$", "£", "€"):
        s = s[1:].strip()
    if THOUSANDS_RE.match(s):
        s = s.replace(",", "")
    try:
        dec = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"Non-numeric value '{raw}'")
    if not dec.is_finite():
        raise ValueError(f"Invalid non-finite number '{raw}'")
    if dec < 0:
        raise ValueError(f"Negative metric value not permitted: '{raw}'")
    if is_integer:
        if dec != dec.to_integral_value():
            raise ValueError(f"Expected whole integer, got '{raw}'")
        return dec.to_integral_value()
    return dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _validate_raw_csv_safety(raw_bytes: bytes, filename: str) -> str:
    if not raw_bytes or not raw_bytes.strip():
        raise CsvImportError("EMPTY_CSV", "CSV content cannot be empty")
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise CsvImportError("CSV_TOO_LARGE", f"CSV exceeds maximum allowed size ({MAX_CSV_BYTES} bytes)")
    if b"\x00" in raw_bytes:
        raise CsvImportError("BINARY_FILE_REJECTED", "Binary file contents are not allowed for CSV import")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvImportError("INVALID_ENCODING", "CSV file must be valid UTF-8 text")
    if HTML_XSS_RE.search(text[:8192]):
        raise CsvImportError("UNSAFE_CSV_CONTENT", "Active HTML or script markup detected in CSV upload")
    safe_name = os.path.basename(filename or "upload.csv")
    if not safe_name.lower().endswith(".csv") and "." in safe_name:
        raise CsvImportError("INVALID_EXTENSION", "Uploaded file must have a .csv extension")
    return text


def stage_csv_preview(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    *,
    client_id: str,
    csv_text: Optional[str] = None,
    raw_bytes: Optional[bytes] = None,
    filename: str = "import.csv",
    source_label: str = "meta_ads_csv",
    header_mapping_override: Optional[dict] = None,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "import_csv")
    client = get_client(conn, ctx.agency_id, client_id)
    agency = get_agency_profile(conn, ctx.agency_id)

    if raw_bytes is None:
        raw_bytes = (csv_text or "").encode("utf-8")
    text = _validate_raw_csv_safety(raw_bytes, filename)
    checksum = hashlib.sha256(raw_bytes).hexdigest()

    clean_source = re.sub(r"[^a-z0-9_]+", "_", (source_label or "meta_ads_csv").strip().lower()).strip("_") or "meta_ads_csv"
    if not clean_source.endswith("_csv") and clean_source != "csv":
        clean_source = f"{clean_source}_csv"

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise CsvImportError("MISSING_HEADERS", "CSV must contain a header row")
    headers = [h for h in reader.fieldnames if h is not None]
    mapping = detect_header_mapping(headers, header_mapping_override)

    if not mapping["date"]:
        raise CsvImportError("MISSING_DATE_COLUMN", "Could not detect a date column; map a column to 'date'")
    metric_fields = [m for m in ("ad_spend", "clicks", "impressions", "conversions", "sessions", "users") if mapping.get(m)]
    if not metric_fields:
        raise CsvImportError(
            "MISSING_METRIC_COLUMNS",
            "CSV must map at least one metric column (spend, clicks, impressions, conversions, sessions, or users)",
        )

    client_currency = client["settings"]["currency"]
    import_id = new_id("csv")
    rel_path = f"private/csv/{ctx.agency_id}/{import_id}.csv"
    abs_path = config.storage_dir / rel_path
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(abs_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, raw_bytes)
    finally:
        os.close(fd)

    # Check existing observations for duplicate detection
    existing_keys = set()
    existing_rows = conn.execute(
        """
        SELECT DISTINCT obs_date, dimension_value
        FROM metric_observations
        WHERE agency_id = ? AND client_id = ? AND source_provider = ?
        """,
        (ctx.agency_id, client_id, clean_source),
    ).fetchall()
    for er in existing_rows:
        existing_keys.add((er["obs_date"], er["dimension_value"]))

    seen_in_file = set()
    staged_rows: list[dict] = []
    valid_count = 0
    invalid_count = 0
    duplicate_count = 0
    currencies_seen: set[str] = set()
    currency_mismatch_count = 0

    for idx, raw_row in enumerate(reader, start=1):
        # Skip completely blank trailing lines
        if not any(v and str(v).strip() for v in raw_row.values()):
            continue
        errors: list[str] = []
        raw_date_str = (raw_row.get(mapping["date"]) or "").strip()
        parsed_date: Optional[str] = None
        if not raw_date_str:
            errors.append("Missing date")
        else:
            try:
                parsed_date = date.fromisoformat(raw_date_str).isoformat()
            except ValueError:
                errors.append(f"Invalid ISO date '{raw_date_str}' (expected YYYY-MM-DD)")

        campaign_val = "all"
        if mapping["campaign"]:
            c_raw = (raw_row.get(mapping["campaign"]) or "").strip()
            if c_raw:
                campaign_val = c_raw[:120]

        row_currency = client_currency
        if mapping["currency"]:
            cur_raw = (raw_row.get(mapping["currency"]) or "").strip().upper()
            if cur_raw:
                currencies_seen.add(cur_raw)
                if len(cur_raw) != 3 or not cur_raw.isalpha():
                    errors.append(f"Invalid currency code '{cur_raw}'")
                elif cur_raw != client_currency:
                    currency_mismatch_count += 1
                    errors.append(f"Currency mismatch: row has {cur_raw}, client requires {client_currency}")
                row_currency = cur_raw

        metrics_norm: dict[str, float] = {}
        for mf in metric_fields:
            col = mapping[mf]
            raw_val = raw_row.get(col) if col else None
            if raw_val is None or str(raw_val).strip() == "":
                continue
            try:
                dec = _parse_decimal_value(str(raw_val), is_integer=(mf in INT_METRICS))
                metrics_norm[mf] = float(dec)
            except ValueError as exc:
                errors.append(f"{mf}: {exc}")

        if not metrics_norm and not errors:
            errors.append("Row contains no numeric metric values")

        validation_status = "valid"
        if errors:
            validation_status = "invalid"
            invalid_count += 1
        else:
            dedupe_key = (parsed_date, campaign_val)
            if dedupe_key in seen_in_file:
                validation_status = "duplicate"
                duplicate_count += 1
                errors.append(f"Duplicate row in CSV for date={parsed_date}, campaign={campaign_val}")
            elif dedupe_key in existing_keys:
                validation_status = "duplicate"
                duplicate_count += 1
                errors.append(f"Already imported in existing observations for date={parsed_date}, campaign={campaign_val}")
            else:
                seen_in_file.add(dedupe_key)
                valid_count += 1

        staged_rows.append(
            {
                "row_number": idx,
                "raw": raw_row,
                "normalized": {
                    "obs_date": parsed_date,
                    "dimension_value": campaign_val,
                    "currency": row_currency,
                    "metrics": metrics_norm,
                },
                "obs_date": parsed_date,
                "dimension_value": campaign_val,
                "currency": row_currency,
                "validation_status": validation_status,
                "validation_errors": errors,
            }
        )

    total_rows = len(staged_rows)
    if total_rows == 0:
        raise CsvImportError("NO_DATA_ROWS", "CSV contains headers but zero data rows")

    status = "staged" if valid_count > 0 else "rejected"
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    retention_until = (now_dt + timedelta(days=agency["retention_days"])).isoformat()
    detected_currency = ", ".join(sorted(currencies_seen)) if currencies_seen else client_currency
    summary = {
        "headers": headers,
        "mapped_metrics": metric_fields,
        "currencies_seen": sorted(currencies_seen),
        "currency_mismatch_count": currency_mismatch_count,
        "mixed_currencies": len(currencies_seen) > 1,
    }

    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO csv_imports (
                id, agency_id, client_id, uploaded_by_user_id, source_label,
                original_filename, storage_rel_path, sha256_checksum, file_size_bytes,
                header_mapping_json, detected_currency, row_count, valid_row_count,
                rejected_row_count, duplicate_row_count, validation_summary_json,
                status, retention_until, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                import_id,
                ctx.agency_id,
                client_id,
                ctx.user_id,
                clean_source,
                os.path.basename(filename or "import.csv")[:120],
                rel_path,
                checksum,
                len(raw_bytes),
                json.dumps(mapping),
                detected_currency,
                total_rows,
                valid_count,
                invalid_count,
                duplicate_count,
                json.dumps(summary),
                status,
                retention_until,
                now_dt.isoformat(),
            ),
        )
        for sr in staged_rows:
            conn.execute(
                """
                INSERT INTO csv_import_rows (
                    id, agency_id, csv_import_id, row_number, raw_json, normalized_json,
                    obs_date, dimension_value, currency, validation_status, validation_errors_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("crow"),
                    ctx.agency_id,
                    import_id,
                    sr["row_number"],
                    json.dumps(sr["raw"]),
                    json.dumps(sr["normalized"]),
                    sr["obs_date"],
                    sr["dimension_value"],
                    sr["currency"],
                    sr["validation_status"],
                    json.dumps(sr["validation_errors"]),
                ),
            )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="csv.staged",
            resource_type="csv_import",
            resource_id=import_id,
            metadata={
                "client_id": client_id,
                "source_label": clean_source,
                "sha256": checksum,
                "valid_rows": valid_count,
                "invalid_rows": invalid_count,
                "duplicate_rows": duplicate_count,
            },
            ip_address=ip_address,
        )

    return get_csv_import_detail(conn, ctx.agency_id, import_id)


def get_csv_import_detail(conn: sqlite3.Connection, agency_id: str, import_id: str) -> dict:
    row = conn.execute(
        """
        SELECT id, agency_id, client_id, uploaded_by_user_id, source_label,
               original_filename, storage_rel_path, sha256_checksum, file_size_bytes,
               header_mapping_json, detected_currency, row_count, valid_row_count,
               rejected_row_count, duplicate_row_count, validation_summary_json,
               status, retention_until, created_at, imported_at, raw_deleted_at
        FROM csv_imports
        WHERE id = ? AND agency_id = ?
        """,
        (import_id, agency_id),
    ).fetchone()
    if not row:
        raise CsvImportError("CSV_IMPORT_NOT_FOUND", "CSV import record not found", status=404)

    preview_rows = conn.execute(
        """
        SELECT row_number, obs_date, dimension_value, currency,
               validation_status, validation_errors_json, normalized_json
        FROM csv_import_rows
        WHERE csv_import_id = ? AND agency_id = ?
        ORDER BY row_number ASC
        LIMIT 100
        """,
        (import_id, agency_id),
    ).fetchall()

    item = dict(row)
    item["header_mapping"] = json.loads(item.pop("header_mapping_json") or "{}")
    item["validation_summary"] = json.loads(item.pop("validation_summary_json") or "{}")
    item["rows"] = [
        {
            "row_number": r["row_number"],
            "obs_date": r["obs_date"],
            "dimension_value": r["dimension_value"],
            "currency": r["currency"],
            "validation_status": r["validation_status"],
            "validation_errors": json.loads(r["validation_errors_json"] or "[]"),
            "normalized": json.loads(r["normalized_json"] or "{}"),
        }
        for r in preview_rows
    ]
    return item


def commit_csv_import(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    client_id: str,
    import_id: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "import_csv")
    get_client(conn, ctx.agency_id, client_id)
    imp = get_csv_import_detail(conn, ctx.agency_id, import_id)
    if imp["client_id"] != client_id:
        raise CsvImportError("CSV_CLIENT_MISMATCH", "CSV import does not belong to specified client", status=404)
    if imp["status"] == "imported":
        return imp
    if imp["status"] != "staged" or imp["valid_row_count"] <= 0:
        raise CsvImportError(
            "CSV_NOT_COMMITTABLE",
            "CSV import cannot be committed because no valid rows passed validation",
            status=400,
        )

    client = get_client(conn, ctx.agency_id, client_id)
    tz_name = client["settings"]["timezone"]
    source_provider = imp["source_label"]
    provenance_ref = f"csv:{import_id}:sha256:{imp['sha256_checksum'][:12]}"
    now = utc_now_iso()

    valid_rows = conn.execute(
        """
        SELECT normalized_json, obs_date, dimension_value, currency
        FROM csv_import_rows
        WHERE csv_import_id = ? AND agency_id = ? AND validation_status = 'valid'
        ORDER BY row_number ASC
        """,
        (import_id, ctx.agency_id),
    ).fetchall()

    observations_written = 0
    with db_transaction(conn):
        for vr in valid_rows:
            norm = json.loads(vr["normalized_json"])
            metrics = norm.get("metrics") or {}
            dim_val = vr["dimension_value"] or "all"
            for metric_key, value_num in metrics.items():
                row_currency = vr["currency"] if metric_key == "ad_spend" else None
                conn.execute(
                    """
                    INSERT INTO metric_observations (
                        id, agency_id, client_id, source_provider, connection_id, csv_import_id,
                        obs_date, dimension_type, dimension_value, metric_key,
                        value_num, currency, timezone, provenance_ref, created_at
                    ) VALUES (?, ?, ?, ?, NULL, ?, ?, 'campaign', ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(agency_id, client_id, source_provider, obs_date, dimension_type, dimension_value, metric_key)
                    DO UPDATE SET
                        value_num = excluded.value_num,
                        currency = excluded.currency,
                        csv_import_id = excluded.csv_import_id,
                        provenance_ref = excluded.provenance_ref
                    """,
                    (
                        new_id("obs"),
                        ctx.agency_id,
                        client_id,
                        source_provider,
                        import_id,
                        vr["obs_date"],
                        dim_val,
                        metric_key,
                        float(value_num),
                        row_currency,
                        tz_name,
                        provenance_ref,
                        now,
                    ),
                )
                observations_written += 1

        conn.execute(
            """
            UPDATE csv_imports
            SET status = 'imported', imported_at = ?
            WHERE id = ? AND agency_id = ?
            """,
            (now, import_id, ctx.agency_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="csv.imported",
            resource_type="csv_import",
            resource_id=import_id,
            metadata={
                "client_id": client_id,
                "source_provider": source_provider,
                "valid_rows": len(valid_rows),
                "observations_written": observations_written,
            },
            ip_address=ip_address,
        )

    return get_csv_import_detail(conn, ctx.agency_id, import_id)


def list_csv_imports(conn: sqlite3.Connection, agency_id: str, client_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, client_id, source_label, original_filename, sha256_checksum,
               file_size_bytes, detected_currency, row_count, valid_row_count,
               rejected_row_count, duplicate_row_count, status, retention_until,
               created_at, imported_at, raw_deleted_at
        FROM csv_imports
        WHERE agency_id = ? AND client_id = ?
        ORDER BY created_at DESC
        """,
        (agency_id, client_id),
    ).fetchall()
    return [dict(r) for r in rows]


def purge_raw_csv(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    import_id: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "purge_csv_raw")
    imp = get_csv_import_detail(conn, ctx.agency_id, import_id)
    rel_path = imp.get("storage_rel_path")
    if rel_path:
        abs_path = (config.storage_dir / rel_path).resolve()
        storage_root = config.storage_dir.resolve()
        if str(abs_path).startswith(str(storage_root)) and abs_path.exists():
            abs_path.unlink()
    now = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE csv_imports
            SET status = CASE WHEN status = 'imported' THEN 'raw_purged' ELSE status END,
                storage_rel_path = NULL,
                raw_deleted_at = ?
            WHERE id = ? AND agency_id = ?
            """,
            (now, import_id, ctx.agency_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="csv.raw_purged",
            resource_type="csv_import",
            resource_id=import_id,
            metadata={"sha256_checksum": imp["sha256_checksum"]},
            ip_address=ip_address,
        )
    return get_csv_import_detail(conn, ctx.agency_id, import_id)
