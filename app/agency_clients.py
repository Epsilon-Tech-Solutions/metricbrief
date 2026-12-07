"""Agency branding and client account management with strict tenant isolation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from typing import Optional
from zoneinfo import ZoneInfo, available_timezones

from app.audit import record_audit_event, utc_now_iso
from app.auth import AuthContext, AuthError, require_permission
from app.db import db_transaction, new_id

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def validate_timezone(tz_name: str) -> str:
    tz = (tz_name or "").strip()
    if tz not in available_timezones() and tz != "UTC":
        raise DomainError("INVALID_TIMEZONE", f"Unsupported IANA timezone: {tz_name}")
    return tz


def validate_currency(code: str) -> str:
    cur = (code or "").strip().upper()
    if not CURRENCY_RE.match(cur):
        raise DomainError("INVALID_CURRENCY", f"Currency must be a 3-letter ISO code, got: {code}")
    return cur


def compute_next_run_at(
    tz_name: str,
    frequency: str,
    day_of_week: int = 1,
    day_of_month: int = 1,
    hour_local: int = 9,
    from_dt: Optional[datetime] = None,
) -> str:
    tz = ZoneInfo(tz_name)
    now_local = (from_dt or datetime.now(timezone.utc)).astimezone(tz)
    hour_local = max(0, min(23, int(hour_local)))

    if frequency == "weekly":
        target_dow = max(0, min(6, int(day_of_week)))  # 0=Monday .. 6=Sunday
        days_ahead = (target_dow - now_local.weekday()) % 7
        candidate = now_local.replace(hour=hour_local, minute=0, second=0, microsecond=0) + timedelta(days=days_ahead)
        if candidate <= now_local:
            candidate += timedelta(days=7)
        return candidate.astimezone(timezone.utc).replace(microsecond=0).isoformat()

    # Monthly
    target_dom = max(1, min(28, int(day_of_month)))
    candidate = now_local.replace(day=target_dom, hour=hour_local, minute=0, second=0, microsecond=0)
    if candidate <= now_local:
        if candidate.month == 12:
            candidate = candidate.replace(year=candidate.year + 1, month=1)
        else:
            candidate = candidate.replace(month=candidate.month + 1)
    return candidate.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def get_agency_profile(conn: sqlite3.Connection, agency_id: str) -> dict:
    row = conn.execute(
        """
        SELECT id, name, slug, brand_primary_color, brand_secondary_color,
               logo_initials, report_footer_text, default_timezone,
               default_currency, default_frequency, retention_days, plan_tier, created_at
        FROM agencies
        WHERE id = ?
        """,
        (agency_id,),
    ).fetchone()
    if not row:
        raise DomainError("AGENCY_NOT_FOUND", "Agency not found", status=404)
    return dict(row)


def update_agency_branding(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    payload: dict,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_branding")
    current = get_agency_profile(conn, ctx.agency_id)

    name = (payload.get("name") or current["name"]).strip()
    if not name:
        raise DomainError("INVALID_NAME", "Agency name cannot be empty")
    primary = (payload.get("brand_primary_color") or current["brand_primary_color"]).strip()
    secondary = (payload.get("brand_secondary_color") or current["brand_secondary_color"]).strip()
    if not HEX_COLOR_RE.match(primary) or not HEX_COLOR_RE.match(secondary):
        raise DomainError("INVALID_COLOR", "Brand colors must be hex format #RRGGBB")

    initials = (payload.get("logo_initials") or current["logo_initials"]).strip().upper()[:4]
    if not initials:
        initials = current["logo_initials"]

    footer = (payload.get("report_footer_text") if "report_footer_text" in payload else current["report_footer_text"]).strip()
    tz = validate_timezone(payload.get("default_timezone") or current["default_timezone"])
    currency = validate_currency(payload.get("default_currency") or current["default_currency"])
    freq = payload.get("default_frequency") or current["default_frequency"]
    if freq not in ("weekly", "monthly"):
        raise DomainError("INVALID_FREQUENCY", "Frequency must be weekly or monthly")
    retention_days = int(payload.get("retention_days") or current["retention_days"])
    if retention_days < 7 or retention_days > 3650:
        raise DomainError("INVALID_RETENTION", "Retention days must be between 7 and 3650")

    with db_transaction(conn):
        conn.execute(
            """
            UPDATE agencies
            SET name = ?, brand_primary_color = ?, brand_secondary_color = ?,
                logo_initials = ?, report_footer_text = ?, default_timezone = ?,
                default_currency = ?, default_frequency = ?, retention_days = ?
            WHERE id = ?
            """,
            (name, primary, secondary, initials, footer, tz, currency, freq, retention_days, ctx.agency_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="agency.branding_updated",
            resource_type="agency",
            resource_id=ctx.agency_id,
            metadata={"primary": primary, "secondary": secondary, "retention_days": retention_days},
            ip_address=ip_address,
        )
    return get_agency_profile(conn, ctx.agency_id)


def list_report_templates(conn: sqlite3.Connection, agency_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, agency_id, name, description, layout_json, is_default, created_at
        FROM report_templates
        WHERE agency_id = ?
        ORDER BY is_default DESC, created_at ASC
        """,
        (agency_id,),
    ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["layout"] = json.loads(item.pop("layout_json") or "{}")
        item["is_default"] = bool(item["is_default"])
        out.append(item)
    return out


def _hydrate_client_row(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    agency_id = row["agency_id"]
    client_id = row["id"]
    settings = conn.execute(
        """
        SELECT timezone, currency, frequency, comparison_mode, mandatory_sources_json,
               default_recipients_json, schedule_enabled, schedule_day_of_week,
               schedule_day_of_month, schedule_hour_local, next_run_at,
               require_approval, freshness_sla_hours, updated_at
        FROM client_reporting_settings
        WHERE agency_id = ? AND client_id = ?
        """,
        (agency_id, client_id),
    ).fetchone()
    contacts = conn.execute(
        """
        SELECT id, name, email, is_primary, receives_reports, created_at
        FROM client_contacts
        WHERE agency_id = ? AND client_id = ?
        ORDER BY is_primary DESC, name ASC
        """,
        (agency_id, client_id),
    ).fetchall()
    conns = conn.execute(
        """
        SELECT id, provider, external_account_id, external_account_name, scope,
               token_expires_at, token_version, status, health_message, simulate_mode,
               last_synced_at, updated_at
        FROM data_connections
        WHERE agency_id = ? AND client_id = ?
        ORDER BY provider ASC
        """,
        (agency_id, client_id),
    ).fetchall()

    s_dict = dict(settings) if settings else {}
    if s_dict:
        s_dict["mandatory_sources"] = json.loads(s_dict.pop("mandatory_sources_json") or "[]")
        s_dict["default_recipients"] = json.loads(s_dict.pop("default_recipients_json") or "[]")
        s_dict["schedule_enabled"] = bool(s_dict["schedule_enabled"])
        s_dict["require_approval"] = bool(s_dict["require_approval"])

    return {
        "id": client_id,
        "agency_id": agency_id,
        "name": row["name"],
        "industry": row["industry"],
        "website": row["website"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "settings": s_dict,
        "contacts": [dict(c) for c in contacts],
        "connections": [dict(dc) for dc in conns],
    }


def list_clients(conn: sqlite3.Connection, agency_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, agency_id, name, industry, website, status, created_at, updated_at
        FROM clients
        WHERE agency_id = ?
        ORDER BY name ASC
        """,
        (agency_id,),
    ).fetchall()
    return [_hydrate_client_row(conn, r) for r in rows]


def get_client(conn: sqlite3.Connection, agency_id: str, client_id: str) -> dict:
    row = conn.execute(
        """
        SELECT id, agency_id, name, industry, website, status, created_at, updated_at
        FROM clients
        WHERE id = ? AND agency_id = ?
        """,
        (client_id, agency_id),
    ).fetchone()
    if not row:
        raise DomainError("CLIENT_NOT_FOUND", "Client account not found", status=404)
    return _hydrate_client_row(conn, row)


def _validate_recipients(recipients: list) -> list[str]:
    clean = []
    for r in recipients or []:
        em = str(r).strip().lower()
        if not em:
            continue
        if not EMAIL_RE.match(em):
            raise DomainError("INVALID_RECIPIENT", f"Invalid recipient email: {r}")
        if em not in clean:
            clean.append(em)
    return clean


def create_client(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    payload: dict,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_clients")
    name = (payload.get("name") or "").strip()
    if not name:
        raise DomainError("INVALID_NAME", "Client name is required")

    agency = get_agency_profile(conn, ctx.agency_id)
    tz = validate_timezone(payload.get("timezone") or agency["default_timezone"])
    currency = validate_currency(payload.get("currency") or agency["default_currency"])
    freq = payload.get("frequency") or agency["default_frequency"]
    if freq not in ("weekly", "monthly"):
        raise DomainError("INVALID_FREQUENCY", "Reporting frequency must be weekly or monthly")
    comp_mode = payload.get("comparison_mode") or "previous_equivalent"
    if comp_mode not in ("previous_equivalent", "previous_month"):
        raise DomainError("INVALID_COMPARISON_MODE", "Invalid comparison_mode")

    mandatory = payload.get("mandatory_sources")
    if mandatory is None:
        mandatory = ["ga4"]
    mandatory_clean = [str(s).strip() for s in mandatory if str(s).strip() in ("ga4", "google_ads", "csv")]

    recipients = _validate_recipients(payload.get("recipients") or [])
    schedule_enabled = bool(payload.get("schedule_enabled", False))
    dow = int(payload.get("schedule_day_of_week", 1))
    dom = int(payload.get("schedule_day_of_month", 1))
    hour = int(payload.get("schedule_hour_local", 9))
    require_approval = bool(payload.get("require_approval", True))
    next_run_at = payload.get("next_run_at") or (
        compute_next_run_at(tz, freq, dow, dom, hour) if schedule_enabled else None
    )

    client_id = new_id("cli")
    settings_id = new_id("crs")
    now = utc_now_iso()

    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO clients (id, agency_id, name, industry, website, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (
                client_id,
                ctx.agency_id,
                name,
                (payload.get("industry") or "Digital Commerce").strip(),
                (payload.get("website") or "").strip(),
                now,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO client_reporting_settings (
                id, agency_id, client_id, timezone, currency, frequency, comparison_mode,
                mandatory_sources_json, default_recipients_json, schedule_enabled,
                schedule_day_of_week, schedule_day_of_month, schedule_hour_local,
                next_run_at, require_approval, freshness_sla_hours, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                settings_id,
                ctx.agency_id,
                client_id,
                tz,
                currency,
                freq,
                comp_mode,
                json.dumps(mandatory_clean),
                json.dumps(recipients),
                1 if schedule_enabled else 0,
                dow,
                dom,
                hour,
                next_run_at,
                1 if require_approval else 0,
                int(payload.get("freshness_sla_hours", 48)),
                now,
            ),
        )
        for idx, email_addr in enumerate(recipients):
            conn.execute(
                """
                INSERT INTO client_contacts (id, agency_id, client_id, name, email, is_primary, receives_reports, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    new_id("ctc"),
                    ctx.agency_id,
                    client_id,
                    email_addr.split("@")[0].replace(".", " ").title(),
                    email_addr,
                    1 if idx == 0 else 0,
                    now,
                ),
            )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="client.created",
            resource_type="client",
            resource_id=client_id,
            metadata={"name": name, "timezone": tz, "currency": currency},
            ip_address=ip_address,
        )
    return get_client(conn, ctx.agency_id, client_id)


def update_client_settings(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    client_id: str,
    payload: dict,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_clients")
    client = get_client(conn, ctx.agency_id, client_id)
    s = client["settings"]

    name = (payload.get("name") or client["name"]).strip()
    industry = (payload.get("industry") if "industry" in payload else client["industry"]).strip()
    website = (payload.get("website") if "website" in payload else client["website"]).strip()
    status = payload.get("status") or client["status"]
    if status not in ("active", "paused", "archived"):
        raise DomainError("INVALID_STATUS", "Invalid client status")

    tz = validate_timezone(payload.get("timezone") or s["timezone"])
    currency = validate_currency(payload.get("currency") or s["currency"])
    freq = payload.get("frequency") or s["frequency"]
    if freq not in ("weekly", "monthly"):
        raise DomainError("INVALID_FREQUENCY", "Invalid reporting frequency")
    comp_mode = payload.get("comparison_mode") or s["comparison_mode"]
    if comp_mode not in ("previous_equivalent", "previous_month"):
        raise DomainError("INVALID_COMPARISON_MODE", "Invalid comparison mode")

    mandatory = payload.get("mandatory_sources", s["mandatory_sources"])
    mandatory_clean = [str(x).strip() for x in mandatory if str(x).strip() in ("ga4", "google_ads", "csv")]

    recipients = _validate_recipients(
        payload["recipients"] if "recipients" in payload else s["default_recipients"]
    )
    schedule_enabled = bool(payload.get("schedule_enabled", s["schedule_enabled"]))
    dow = int(payload.get("schedule_day_of_week", s["schedule_day_of_week"]))
    dom = int(payload.get("schedule_day_of_month", s["schedule_day_of_month"]))
    hour = int(payload.get("schedule_hour_local", s["schedule_hour_local"]))
    require_approval = bool(payload.get("require_approval", s["require_approval"]))
    freshness_sla_hours = int(payload.get("freshness_sla_hours", s.get("freshness_sla_hours", 48)))

    if "next_run_at" in payload and payload["next_run_at"]:
        next_run_at = payload["next_run_at"]
    elif schedule_enabled:
        next_run_at = s["next_run_at"] or compute_next_run_at(tz, freq, dow, dom, hour)
    else:
        next_run_at = None

    now = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE clients
            SET name = ?, industry = ?, website = ?, status = ?, updated_at = ?
            WHERE id = ? AND agency_id = ?
            """,
            (name, industry, website, status, now, client_id, ctx.agency_id),
        )
        conn.execute(
            """
            UPDATE client_reporting_settings
            SET timezone = ?, currency = ?, frequency = ?, comparison_mode = ?,
                mandatory_sources_json = ?, default_recipients_json = ?,
                schedule_enabled = ?, schedule_day_of_week = ?,
                schedule_day_of_month = ?, schedule_hour_local = ?,
                next_run_at = ?, require_approval = ?, freshness_sla_hours = ?, updated_at = ?
            WHERE client_id = ? AND agency_id = ?
            """,
            (
                tz,
                currency,
                freq,
                comp_mode,
                json.dumps(mandatory_clean),
                json.dumps(recipients),
                1 if schedule_enabled else 0,
                dow,
                dom,
                hour,
                next_run_at,
                1 if require_approval else 0,
                freshness_sla_hours,
                now,
                client_id,
                ctx.agency_id,
            ),
        )
        if "recipients" in payload:
            conn.execute(
                "DELETE FROM client_contacts WHERE client_id = ? AND agency_id = ?",
                (client_id, ctx.agency_id),
            )
            for idx, email_addr in enumerate(recipients):
                conn.execute(
                    """
                    INSERT INTO client_contacts (id, agency_id, client_id, name, email, is_primary, receives_reports, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        new_id("ctc"),
                        ctx.agency_id,
                        client_id,
                        email_addr.split("@")[0].replace(".", " ").title(),
                        email_addr,
                        1 if idx == 0 else 0,
                        now,
                    ),
                )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="client.updated",
            resource_type="client",
            resource_id=client_id,
            metadata={"timezone": tz, "currency": currency, "schedule_enabled": schedule_enabled},
            ip_address=ip_address,
        )
    return get_client(conn, ctx.agency_id, client_id)
