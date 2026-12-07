"""Report generation, immutable versioning, warning acknowledgment, and approval lifecycle."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
from typing import Optional

from app.agency_clients import DomainError, get_agency_profile, get_client, list_report_templates
from app.audit import record_audit_event, utc_now_iso
from app.auth import AuthContext, require_permission
from app.config import AppConfig
from app.db import db_transaction, new_id
from app.metrics import calculate_client_metrics
from app.narratives import build_default_executive_summary, generate_narratives
from app.pdf_renderer import render_report_pdf
from app.report_renderer import render_report_html
from app.validation import validate_reporting_data


def _write_private_artifact(config: AppConfig, rel_path: str, content_bytes: bytes) -> None:
    abs_path = config.storage_dir / rel_path
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(abs_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content_bytes)
    finally:
        os.close(fd)


def _render_and_save_artifacts(
    config: AppConfig,
    *,
    agency: dict,
    client: dict,
    report_meta: dict,
    metrics_payload: dict,
    validation_payload: dict,
    narratives: list[dict],
    executive_summary: str,
) -> tuple[str, str, int]:
    report_id = report_meta["report_id"]
    version_id = report_meta["version_id"]
    html_rel = f"private/reports/{agency['id']}/{report_id}/{version_id}.html"
    pdf_rel = f"private/reports/{agency['id']}/{report_id}/{version_id}.pdf"

    html_str = render_report_html(
        agency=agency,
        client=client,
        report_meta=report_meta,
        metrics_payload=metrics_payload,
        validation_payload=validation_payload,
        narratives=narratives,
        executive_summary=executive_summary,
        pdf_download_url="",
    )
    pdf_bytes = render_report_pdf(
        agency=agency,
        client=client,
        report_meta=report_meta,
        metrics_payload=metrics_payload,
        validation_payload=validation_payload,
        narratives=narratives,
        executive_summary=executive_summary,
    )
    _write_private_artifact(config, html_rel, html_str.encode("utf-8"))
    _write_private_artifact(config, pdf_rel, pdf_bytes)
    return html_rel, pdf_rel, len(pdf_bytes)


def generate_report_version(
    conn: sqlite3.Connection,
    config: AppConfig,
    *,
    agency_id: str,
    client_id: str,
    period_start: str,
    period_end: str,
    comparison_mode: Optional[str] = None,
    template_id: Optional[str] = None,
    title: Optional[str] = None,
    existing_report_id: Optional[str] = None,
    actor_user_id: Optional[str] = None,
    actor_email: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> dict:
    agency = get_agency_profile(conn, agency_id)
    client = get_client(conn, agency_id, client_id)

    if not template_id:
        tmpls = list_report_templates(conn, agency_id)
        template_id = tmpls[0]["id"] if tmpls else None

    metrics_payload = calculate_client_metrics(
        conn, agency_id, client_id, period_start, period_end, comparison_mode
    )
    validation_payload = validate_reporting_data(
        conn, agency_id, client_id, period_start, period_end
    )
    narratives = generate_narratives(metrics_payload, validation_payload)
    exec_summary = build_default_executive_summary(
        client, metrics_payload, validation_payload, narratives
    )

    w = metrics_payload["windows"]
    now = utc_now_iso()

    if existing_report_id:
        rep_row = conn.execute(
            "SELECT * FROM reports WHERE id = ? AND agency_id = ?",
            (existing_report_id, agency_id),
        ).fetchone()
        if not rep_row:
            raise DomainError("REPORT_NOT_FOUND", "Report not found", status=404)
        report_id = rep_row["id"]
        report_title = title or rep_row["title"]
        max_ver = conn.execute(
            "SELECT COALESCE(MAX(version_number), 0) AS mv FROM report_versions WHERE report_id = ? AND agency_id = ?",
            (report_id, agency_id),
        ).fetchone()["mv"]
        version_number = int(max_ver) + 1
    else:
        report_id = new_id("rep")
        report_title = title or f"{client['name']} Performance Brief ({w['period_start']} to {w['period_end']})"
        version_number = 1

    version_id = new_id("rv")
    report_meta = {
        "report_id": report_id,
        "version_id": version_id,
        "version_number": version_number,
        "title": report_title,
        "status": "draft",
        "validation_status": validation_payload["validation_status"],
        "period_start": w["period_start"],
        "period_end": w["period_end"],
        "currency": metrics_payload["currency"],
        "warnings_acknowledged": False,
        "ack_note": None,
        "acknowledged_at": None,
    }

    html_rel, pdf_rel, pdf_size = _render_and_save_artifacts(
        config,
        agency=agency,
        client=client,
        report_meta=report_meta,
        metrics_payload=metrics_payload,
        validation_payload=validation_payload,
        narratives=narratives,
        executive_summary=exec_summary,
    )

    with db_transaction(conn):
        if not existing_report_id:
            conn.execute(
                """
                INSERT INTO reports (
                    id, agency_id, client_id, template_id, title,
                    period_start, period_end, prev_period_start, prev_period_end,
                    comparison_mode, timezone, currency, current_version_id, status,
                    created_by_user_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?)
                """,
                (
                    report_id,
                    agency_id,
                    client_id,
                    template_id,
                    report_title,
                    w["period_start"],
                    w["period_end"],
                    w["prev_period_start"],
                    w["prev_period_end"],
                    w["comparison_mode"],
                    w["timezone"],
                    metrics_payload["currency"],
                    version_id,
                    actor_user_id,
                    now,
                    now,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE reports
                SET current_version_id = ?, status = 'draft',
                    period_start = ?, period_end = ?,
                    prev_period_start = ?, prev_period_end = ?,
                    comparison_mode = ?, timezone = ?, currency = ?, updated_at = ?
                WHERE id = ? AND agency_id = ?
                """,
                (
                    version_id,
                    w["period_start"],
                    w["period_end"],
                    w["prev_period_start"],
                    w["prev_period_end"],
                    w["comparison_mode"],
                    w["timezone"],
                    metrics_payload["currency"],
                    now,
                    report_id,
                    agency_id,
                ),
            )

        conn.execute(
            """
            INSERT INTO report_versions (
                id, agency_id, report_id, version_number, status,
                executive_summary, executive_summary_edited, validation_status,
                validation_issues_json, warnings_acknowledged,
                data_freshness_json, sources_used_json,
                html_rel_path, pdf_rel_path, pdf_size_bytes,
                generated_by_user_id, created_at
            ) VALUES (?, ?, ?, ?, 'draft', ?, 0, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                agency_id,
                report_id,
                version_number,
                exec_summary,
                validation_payload["validation_status"],
                json.dumps(validation_payload["issues"]),
                json.dumps(validation_payload["freshness_by_source"]),
                json.dumps(metrics_payload["sources_used"]),
                html_rel,
                pdf_rel,
                pdf_size,
                actor_user_id,
                now,
            ),
        )

        # Store report_sections
        conn.execute(
            """
            INSERT INTO report_sections (id, agency_id, report_version_id, section_order, section_key, title, source_provider, summary_json)
            VALUES (?, ?, ?, 1, 'combined_scorecard', 'Canonical Metrics & Comparisons', 'combined', ?)
            """,
            (new_id("rsec"), agency_id, version_id, json.dumps({"windows": w})),
        )
        sec_ord = 2
        for src_name, src_rows in metrics_payload.get("by_source", {}).items():
            conn.execute(
                """
                INSERT INTO report_sections (id, agency_id, report_version_id, section_order, section_key, title, source_provider, summary_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("rsec"),
                    agency_id,
                    version_id,
                    sec_ord,
                    f"channel_{src_name}",
                    f"Channel: {src_name}",
                    src_name,
                    json.dumps({"rows": src_rows}),
                ),
            )
            sec_ord += 1

        # Store report_metrics (combined + source rows)
        for m in metrics_payload["metrics"]:
            conn.execute(
                """
                INSERT INTO report_metrics (
                    id, agency_id, report_version_id, metric_key, source_provider,
                    current_value, previous_value, current_state, previous_state,
                    abs_change, pct_change, change_state, unit_type, currency, provenance_json
                ) VALUES (?, ?, ?, ?, 'combined', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("rmet"),
                    agency_id,
                    version_id,
                    m["metric_key"],
                    m["current_value"],
                    m["previous_value"],
                    m["current_state"],
                    m["previous_state"],
                    m["abs_change"],
                    m["pct_change"],
                    m["change_state"],
                    m["unit_type"],
                    m["currency"],
                    json.dumps(m["provenance"]),
                ),
            )
        for src_name, src_rows in metrics_payload.get("by_source", {}).items():
            for m in src_rows:
                conn.execute(
                    """
                    INSERT INTO report_metrics (
                        id, agency_id, report_version_id, metric_key, source_provider,
                        current_value, previous_value, current_state, previous_state,
                        abs_change, pct_change, change_state, unit_type, currency, provenance_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("rmet"),
                        agency_id,
                        version_id,
                        m["metric_key"],
                        src_name,
                        m["current_value"],
                        m["previous_value"],
                        m["current_state"],
                        m["previous_state"],
                        m["abs_change"],
                        m["pct_change"],
                        m["change_state"],
                        m["unit_type"],
                        m["currency"],
                        json.dumps(m["provenance"]),
                    ),
                )

        # Store report_narratives
        for nar in narratives:
            conn.execute(
                """
                INSERT INTO report_narratives (
                    id, agency_id, report_version_id, rule_id, severity,
                    metric_ids_json, sources_json, window_label, text, sort_order
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("rnar"),
                    agency_id,
                    version_id,
                    nar["rule_id"],
                    nar["severity"],
                    json.dumps(nar["metric_ids"]),
                    json.dumps(nar["sources"]),
                    nar["window_label"],
                    nar["text"],
                    nar["sort_order"],
                ),
            )

        record_audit_event(
            conn,
            agency_id=agency_id,
            actor_user_id=actor_user_id,
            actor_email=actor_email,
            action="report.version_generated",
            resource_type="report_version",
            resource_id=version_id,
            metadata={
                "report_id": report_id,
                "client_id": client_id,
                "version_number": version_number,
                "validation_status": validation_payload["validation_status"],
            },
            ip_address=ip_address,
        )

    return get_report_detail(conn, agency_id, report_id, version_id)


def list_reports(conn: sqlite3.Connection, agency_id: str, client_id: Optional[str] = None) -> list[dict]:
    sql = """
        SELECT r.id, r.agency_id, r.client_id, c.name AS client_name, r.title,
               r.period_start, r.period_end, r.prev_period_start, r.prev_period_end,
               r.timezone, r.currency, r.current_version_id, r.status, r.created_at, r.updated_at,
               rv.version_number AS current_version_number, rv.validation_status,
               rv.warnings_acknowledged, rv.pdf_size_bytes
        FROM reports r
        JOIN clients c ON c.id = r.client_id AND c.agency_id = r.agency_id
        LEFT JOIN report_versions rv ON rv.id = r.current_version_id AND rv.agency_id = r.agency_id
        WHERE r.agency_id = ?
    """
    params: list = [agency_id]
    if client_id:
        sql += " AND r.client_id = ?"
        params.append(client_id)
    sql += " ORDER BY r.updated_at DESC"
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def _hydrate_version_payload(conn: sqlite3.Connection, agency_id: str, rep_row: sqlite3.Row, ver_row: sqlite3.Row) -> dict:
    metric_rows = conn.execute(
        """
        SELECT rm.*, md.display_name, md.category, md.decimals, md.higher_is_better,
               md.formula_description, md.attribution_window
        FROM report_metrics rm
        JOIN metric_definitions md ON md.metric_key = rm.metric_key
        WHERE rm.report_version_id = ? AND rm.agency_id = ?
        ORDER BY CASE rm.source_provider WHEN 'combined' THEN 0 ELSE 1 END, rm.rowid ASC
        """,
        (ver_row["id"], agency_id),
    ).fetchall()

    combined_metrics = []
    by_source: dict[str, list[dict]] = {}
    for mr in metric_rows:
        item = dict(mr)
        item["higher_is_better"] = bool(item["higher_is_better"])
        item["provenance"] = json.loads(item.pop("provenance_json") or "{}")
        if item["source_provider"] == "combined":
            # Rehydrate combined source list from provenance
            srcs = sorted(
                set(item["provenance"].get("current", {}).get("sources", []))
                | set(item["provenance"].get("previous", {}).get("sources", []))
            )
            item["source_provider"] = ", ".join(srcs) if srcs else "unavailable"
            combined_metrics.append(item)
        else:
            by_source.setdefault(item["source_provider"], []).append(item)

    narr_rows = conn.execute(
        """
        SELECT id, rule_id, severity, metric_ids_json, sources_json, window_label, text, sort_order
        FROM report_narratives
        WHERE report_version_id = ? AND agency_id = ?
        ORDER BY sort_order ASC
        """,
        (ver_row["id"], agency_id),
    ).fetchall()
    narratives = [
        {
            "id": nr["id"],
            "rule_id": nr["rule_id"],
            "severity": nr["severity"],
            "metric_ids": json.loads(nr["metric_ids_json"] or "[]"),
            "sources": json.loads(nr["sources_json"] or "[]"),
            "window_label": nr["window_label"],
            "text": nr["text"],
            "sort_order": nr["sort_order"],
        }
        for nr in narr_rows
    ]

    approvals = [
        dict(a)
        for a in conn.execute(
            """
            SELECT ra.*, u.full_name AS actor_name, u.email AS actor_email
            FROM report_approvals ra
            LEFT JOIN users u ON u.id = ra.actor_user_id
            WHERE ra.report_version_id = ? AND ra.agency_id = ?
            ORDER BY ra.created_at DESC
            """,
            (ver_row["id"], agency_id),
        ).fetchall()
    ]

    return {
        "combined_metrics": combined_metrics,
        "by_source": by_source,
        "narratives": narratives,
        "approvals": approvals,
    }


def get_report_detail(
    conn: sqlite3.Connection,
    agency_id: str,
    report_id: str,
    version_id: Optional[str] = None,
) -> dict:
    rep = conn.execute(
        "SELECT * FROM reports WHERE id = ? AND agency_id = ?",
        (report_id, agency_id),
    ).fetchone()
    if not rep:
        raise DomainError("REPORT_NOT_FOUND", "Report not found", status=404)

    target_vid = version_id or rep["current_version_id"]
    ver = conn.execute(
        "SELECT * FROM report_versions WHERE id = ? AND report_id = ? AND agency_id = ?",
        (target_vid, report_id, agency_id),
    ).fetchone()
    if not ver:
        raise DomainError("REPORT_VERSION_NOT_FOUND", "Report version not found", status=404)

    versions = [
        dict(v)
        for v in conn.execute(
            """
            SELECT id, version_number, status, validation_status, warnings_acknowledged,
                   pdf_size_bytes, created_at
            FROM report_versions
            WHERE report_id = ? AND agency_id = ?
            ORDER BY version_number DESC
            """,
            (report_id, agency_id),
        ).fetchall()
    ]

    hydrated = _hydrate_version_payload(conn, agency_id, rep, ver)
    client = get_client(conn, agency_id, rep["client_id"])
    agency = get_agency_profile(conn, agency_id)

    ver_dict = dict(ver)
    ver_dict["validation_issues"] = json.loads(ver_dict.pop("validation_issues_json") or "[]")
    ver_dict["data_freshness"] = json.loads(ver_dict.pop("data_freshness_json") or "{}")
    ver_dict["sources_used"] = json.loads(ver_dict.pop("sources_used_json") or "[]")
    ver_dict["warnings_acknowledged"] = bool(ver_dict["warnings_acknowledged"])
    ver_dict["executive_summary_edited"] = bool(ver_dict["executive_summary_edited"])

    deliveries = [
        dict(d)
        for d in conn.execute(
            """
            SELECT id, report_version_id, trigger_type, recipients_json, status,
                   failure_reason, attempt_count, executed_at, created_at
            FROM delivery_jobs
            WHERE report_id = ? AND agency_id = ?
            ORDER BY created_at DESC
            """,
            (report_id, agency_id),
        ).fetchall()
    ]
    for d in deliveries:
        d["recipients"] = json.loads(d.pop("recipients_json") or "[]")

    delivery_events = [
        dict(ev)
        for ev in conn.execute(
            """
            SELECT id, delivery_job_id, report_version_id, event_type, recipient, detail, created_at
            FROM delivery_events
            WHERE report_id = ? AND agency_id = ?
            ORDER BY created_at DESC
            LIMIT 40
            """,
            (report_id, agency_id),
        ).fetchall()
    ]

    share_links = [
        dict(sl)
        for sl in conn.execute(
            """
            SELECT id, report_version_id, token_prefix, expires_at, revoked_at,
                   access_count, last_accessed_at, created_at
            FROM share_links
            WHERE report_id = ? AND agency_id = ?
            ORDER BY created_at DESC
            """,
            (report_id, agency_id),
        ).fetchall()
    ]

    return {
        "report": dict(rep),
        "agency": agency,
        "client": client,
        "version": ver_dict,
        "versions": versions,
        "metrics": hydrated["combined_metrics"],
        "by_source": hydrated["by_source"],
        "narratives": hydrated["narratives"],
        "approvals": hydrated["approvals"],
        "deliveries": deliveries,
        "delivery_events": delivery_events,
        "share_links": share_links,
    }


def _re_render_existing_version(conn: sqlite3.Connection, config: AppConfig, agency_id: str, report_id: str, version_id: str) -> None:
    detail = get_report_detail(conn, agency_id, report_id, version_id)
    rep = detail["report"]
    ver = detail["version"]
    client = detail["client"]
    agency = detail["agency"]
    windows = {
        "period_start": rep["period_start"],
        "period_end": rep["period_end"],
        "period_days": 0,
        "prev_period_start": rep["prev_period_start"],
        "prev_period_end": rep["prev_period_end"],
        "comparison_mode": rep["comparison_mode"],
        "timezone": rep["timezone"],
    }
    from datetime import date
    windows["period_days"] = (date.fromisoformat(rep["period_end"]) - date.fromisoformat(rep["period_start"])).days + 1

    metrics_payload = {
        "windows": windows,
        "currency": rep["currency"],
        "sources_used": ver["sources_used"],
        "metrics": detail["metrics"],
        "by_source": detail["by_source"],
    }
    validation_payload = {
        "validation_status": ver["validation_status"],
        "issues": ver["validation_issues"],
        "freshness_by_source": ver["data_freshness"],
    }
    report_meta = {
        "report_id": report_id,
        "version_id": version_id,
        "version_number": ver["version_number"],
        "title": rep["title"],
        "status": ver["status"],
        "validation_status": ver["validation_status"],
        "period_start": rep["period_start"],
        "period_end": rep["period_end"],
        "currency": rep["currency"],
        "warnings_acknowledged": ver["warnings_acknowledged"],
        "ack_note": ver.get("ack_note"),
        "acknowledged_at": ver.get("acknowledged_at"),
    }
    html_rel, pdf_rel, pdf_size = _render_and_save_artifacts(
        config,
        agency=agency,
        client=client,
        report_meta=report_meta,
        metrics_payload=metrics_payload,
        validation_payload=validation_payload,
        narratives=detail["narratives"],
        executive_summary=ver["executive_summary"],
    )
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE report_versions
            SET html_rel_path = ?, pdf_rel_path = ?, pdf_size_bytes = ?
            WHERE id = ? AND agency_id = ?
            """,
            (html_rel, pdf_rel, pdf_size, version_id, agency_id),
        )


def edit_executive_summary(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    report_id: str,
    version_id: str,
    summary_text: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "edit_report_summary")
    detail = get_report_detail(conn, ctx.agency_id, report_id, version_id)
    ver = detail["version"]
    if ver["status"] in ("approved", "sent"):
        raise DomainError(
            "VERSION_IMMUTABLE",
            f"Version v{ver['version_number']} is '{ver['status']}' and cannot be edited; regenerate a new version instead",
            status=400,
        )
    cleaned = (summary_text or "").strip()
    if not cleaned:
        raise DomainError("EMPTY_SUMMARY", "Executive summary cannot be empty", status=400)

    now = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE report_versions
            SET executive_summary = ?, executive_summary_edited = 1, status = 'draft'
            WHERE id = ? AND agency_id = ?
            """,
            (cleaned, version_id, ctx.agency_id),
        )
        conn.execute(
            "UPDATE reports SET status = 'draft', updated_at = ? WHERE id = ? AND agency_id = ?",
            (now, report_id, ctx.agency_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="report.summary_edited",
            resource_type="report_version",
            resource_id=version_id,
            metadata={"report_id": report_id},
            ip_address=ip_address,
        )
    _re_render_existing_version(conn, config, ctx.agency_id, report_id, version_id)
    return get_report_detail(conn, ctx.agency_id, report_id, version_id)


def acknowledge_report_warnings(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    report_id: str,
    version_id: str,
    note: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "acknowledge_warnings")
    detail = get_report_detail(conn, ctx.agency_id, report_id, version_id)
    ver = detail["version"]
    if ver["validation_status"] == "blocked":
        raise DomainError(
            "BLOCKING_ERRORS_PRESENT",
            "Blocking validation errors (e.g. empty dataset or currency mismatch) cannot be bypassed by acknowledgment",
            status=400,
        )
    now = utc_now_iso()
    clean_note = (note or "Reviewed data completeness warnings").strip()
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE report_versions
            SET warnings_acknowledged = 1, acknowledged_by_user_id = ?,
                acknowledged_at = ?, ack_note = ?
            WHERE id = ? AND agency_id = ?
            """,
            (ctx.user_id, now, clean_note, version_id, ctx.agency_id),
        )
        conn.execute(
            """
            INSERT INTO report_approvals (id, agency_id, report_version_id, action, actor_user_id, note, created_at)
            VALUES (?, ?, ?, 'warning_ack', ?, ?, ?)
            """,
            (new_id("app"), ctx.agency_id, version_id, ctx.user_id, clean_note, now),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="report.warnings_acknowledged",
            resource_type="report_version",
            resource_id=version_id,
            metadata={"report_id": report_id, "note": clean_note},
            ip_address=ip_address,
        )
    _re_render_existing_version(conn, config, ctx.agency_id, report_id, version_id)
    return get_report_detail(conn, ctx.agency_id, report_id, version_id)


def transition_report_status(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    report_id: str,
    version_id: str,
    target_status: str,
    note: str = "",
    ip_address: Optional[str] = None,
) -> dict:
    if target_status == "reviewed":
        require_permission(ctx, "review_report")
    elif target_status == "approved":
        require_permission(ctx, "approve_report")
    else:
        raise DomainError("INVALID_TRANSITION", f"Unsupported transition target '{target_status}'")

    detail = get_report_detail(conn, ctx.agency_id, report_id, version_id)
    ver = detail["version"]

    if target_status == "reviewed":
        if ver["status"] != "draft":
            raise DomainError("INVALID_STATE", f"Only draft versions can be marked reviewed (current: {ver['status']})")
    elif target_status == "approved":
        if ver["status"] not in ("draft", "reviewed"):
            raise DomainError("INVALID_STATE", f"Version cannot be approved from '{ver['status']}'")
        if ver["validation_status"] == "blocked":
            raise DomainError(
                "VALIDATION_BLOCKED",
                "Cannot approve report while blocking data validation errors remain unresolved",
                status=400,
            )
        if ver["validation_status"] == "warnings" and not ver["warnings_acknowledged"]:
            raise DomainError(
                "WARNINGS_UNACKNOWLEDGED",
                "Validation warnings must be acknowledged by an operator before approving",
                status=400,
            )

    now = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            "UPDATE report_versions SET status = ? WHERE id = ? AND agency_id = ?",
            (target_status, version_id, ctx.agency_id),
        )
        conn.execute(
            "UPDATE reports SET status = ?, current_version_id = ?, updated_at = ? WHERE id = ? AND agency_id = ?",
            (target_status, version_id, now, report_id, ctx.agency_id),
        )
        conn.execute(
            """
            INSERT INTO report_approvals (id, agency_id, report_version_id, action, actor_user_id, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (new_id("app"), ctx.agency_id, version_id, target_status, ctx.user_id, (note or "").strip(), now),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action=f"report.{target_status}",
            resource_type="report_version",
            resource_id=version_id,
            metadata={"report_id": report_id, "version_number": ver["version_number"]},
            ip_address=ip_address,
        )
    _re_render_existing_version(conn, config, ctx.agency_id, report_id, version_id)
    return get_report_detail(conn, ctx.agency_id, report_id, version_id)


def read_report_artifact(
    conn: sqlite3.Connection,
    config: AppConfig,
    agency_id: str,
    report_id: str,
    version_id: Optional[str],
    kind: str,
) -> tuple[bytes, str]:
    detail = get_report_detail(conn, agency_id, report_id, version_id)
    ver = detail["version"]
    rel = ver["pdf_rel_path"] if kind == "pdf" else ver["html_rel_path"]
    if not rel:
        raise DomainError("ARTIFACT_MISSING", "Report file artifact not found", status=404)
    abs_path = (config.storage_dir / rel).resolve()
    root = config.storage_dir.resolve()
    if not str(abs_path).startswith(str(root)) or not abs_path.exists():
        raise DomainError("ARTIFACT_MISSING", "Report file artifact is missing on storage", status=404)
    filename = f"metricbrief-{detail['client']['name'].lower().replace(' ', '-')}-v{ver['version_number']}.{kind}"
    return abs_path.read_bytes(), filename
