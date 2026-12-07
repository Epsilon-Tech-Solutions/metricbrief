"""Recurring report scheduler with strict tenant isolation and stale/incomplete auto-send blocking."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
import threading
import time
from typing import Optional
from zoneinfo import ZoneInfo

from app.agency_clients import compute_next_run_at
from app.audit import record_audit_event, utc_now_iso
from app.config import AppConfig
from app.connectors import sync_connection
from app.db import connect_db, db_transaction, new_id
from app.delivery import deliver_report_version
from app.reports import generate_report_version
from app.validation import validate_reporting_data


def _compute_scheduled_window(tz_name: str, frequency: str, now_dt: datetime) -> tuple[str, str]:
    local_today = now_dt.astimezone(ZoneInfo(tz_name)).date()
    end_d = local_today - timedelta(days=1)
    if frequency == "weekly":
        start_d = end_d - timedelta(days=6)
    else:
        # Previous full calendar month if near start of month, otherwise rolling 30 days
        if local_today.day <= 5:
            last_prev = local_today.replace(day=1) - timedelta(days=1)
            start_d = last_prev.replace(day=1)
            end_d = last_prev
        else:
            start_d = end_d - timedelta(days=29)
    return start_d.isoformat(), end_d.isoformat()


def run_due_schedules(
    conn: sqlite3.Connection,
    config: AppConfig,
    master_key: bytes,
    *,
    agency_id: Optional[str] = None,
    client_id: Optional[str] = None,
    now_dt: Optional[datetime] = None,
    force_due: bool = False,
) -> list[dict]:
    """
    Execute scheduled collection & report preparation.
    Strictly blocks unattended automatic sending whenever mandatory sources are stale,
    revoked, quota-limited, incomplete, or require_approval is enabled.
    """
    ref_now = now_dt or datetime.now(timezone.utc).replace(microsecond=0)
    sql = """
        SELECT crs.*, c.name AS client_name, c.status AS client_status
        FROM client_reporting_settings crs
        JOIN clients c ON c.id = crs.client_id AND c.agency_id = crs.agency_id
        WHERE crs.schedule_enabled = 1 AND c.status = 'active'
    """
    params: list = []
    if agency_id:
        sql += " AND crs.agency_id = ?"
        params.append(agency_id)
    if client_id:
        sql += " AND crs.client_id = ?"
        params.append(client_id)
    if not force_due:
        sql += " AND crs.next_run_at IS NOT NULL AND crs.next_run_at <= ?"
        params.append(ref_now.isoformat())

    due_rows = conn.execute(sql, params).fetchall()
    results: list[dict] = []

    for row in due_rows:
        ag_id = row["agency_id"]
        cl_id = row["client_id"]
        tz_name = row["timezone"]
        freq = row["frequency"]
        period_start, period_end = _compute_scheduled_window(tz_name, freq, ref_now)

        # 1. Sync active connectors for this client ONLY inside this agency_id
        conns = conn.execute(
            "SELECT id, provider, status, simulate_mode FROM data_connections WHERE agency_id = ? AND client_id = ?",
            (ag_id, cl_id),
        ).fetchall()
        sync_results = []
        for c_row in conns:
            sr = sync_connection(
                conn,
                agency_id=ag_id,
                connection_id=c_row["id"],
                master_key=master_key,
                window_start=date.fromisoformat(period_start),
                window_end=date.fromisoformat(period_end),
                sleep_fn=lambda _: None,
            )
            sync_results.append(sr)

        # 2. Generate report draft version (always tenant-scoped)
        rep_detail = generate_report_version(
            conn,
            config,
            agency_id=ag_id,
            client_id=cl_id,
            period_start=period_start,
            period_end=period_end,
            comparison_mode=row["comparison_mode"],
            title=f"{row['client_name']} Scheduled {freq.title()} Brief",
        )
        rep = rep_detail["report"]
        ver = rep_detail["version"]

        # 3. Validate unattended auto-send gate
        val = validate_reporting_data(conn, ag_id, cl_id, period_start, period_end, now_dt=ref_now)
        recipients = json.loads(row["default_recipients_json"] or "[]")
        require_approval = bool(row["require_approval"])

        outcome = "blocked"
        block_reason = None
        delivery_res = None

        if not val["can_auto_send"]:
            blocking_msgs = [i["message"] for i in val["issues"] if i["severity"] == "blocking" or i["code"] in ("MISSING_DAYS", "STALE_CONNECTION")]
            block_reason = "; ".join(blocking_msgs[:3]) or "Mandatory sources are stale or incomplete"
        elif require_approval:
            block_reason = "Awaiting mandatory operator approval before delivery"
        elif not recipients:
            block_reason = "No default recipients configured for scheduled delivery"
        else:
            # All gates clear: mark approved and deliver automatically
            now_iso = utc_now_iso()
            with db_transaction(conn):
                conn.execute("UPDATE report_versions SET status = 'approved' WHERE id = ? AND agency_id = ?", (ver["id"], ag_id))
                conn.execute("UPDATE reports SET status = 'approved', updated_at = ? WHERE id = ? AND agency_id = ?", (now_iso, rep["id"], ag_id))
                conn.execute(
                    """
                    INSERT INTO report_approvals (id, agency_id, report_version_id, action, actor_user_id, note, created_at)
                    VALUES (?, ?, ?, 'approved', NULL, 'Auto-approved: clean mandatory sources & require_approval=false', ?)
                    """,
                    (new_id("app"), ag_id, ver["id"], now_iso),
                )
            delivery_res = deliver_report_version(
                conn,
                config,
                agency_id=ag_id,
                report_id=rep["id"],
                version_id=ver["id"],
                recipients=recipients,
                trigger_type="scheduled",
            )
            outcome = delivery_res["status"]

        if outcome == "blocked":
            now_iso = utc_now_iso()
            job_id = new_id("job")
            with db_transaction(conn):
                conn.execute(
                    """
                    INSERT INTO delivery_jobs (
                        id, agency_id, report_id, report_version_id, trigger_type,
                        recipients_json, status, failure_reason, attempt_count,
                        scheduled_for, executed_at, created_at
                    ) VALUES (?, ?, ?, ?, 'scheduled', ?, 'blocked', ?, 0, ?, ?, ?)
                    """,
                    (
                        job_id,
                        ag_id,
                        rep["id"],
                        ver["id"],
                        json.dumps(recipients),
                        block_reason,
                        row["next_run_at"],
                        now_iso,
                        now_iso,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO delivery_events (
                        id, agency_id, delivery_job_id, report_id, report_version_id,
                        event_type, recipient, detail, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'blocked', ?, ?, ?)
                    """,
                    (
                        new_id("dev"),
                        ag_id,
                        job_id,
                        rep["id"],
                        ver["id"],
                        ", ".join(recipients),
                        block_reason,
                        now_iso,
                    ),
                )
                record_audit_event(
                    conn,
                    agency_id=ag_id,
                    action="schedule.auto_send_blocked",
                    resource_type="report_version",
                    resource_id=ver["id"],
                    metadata={"client_id": cl_id, "reason": block_reason},
                )

        # Advance next_run_at
        new_next_run = compute_next_run_at(
            tz_name,
            freq,
            row["schedule_day_of_week"],
            row["schedule_day_of_month"],
            row["schedule_hour_local"],
            from_dt=ref_now + timedelta(minutes=1),
        )
        with db_transaction(conn):
            conn.execute(
                "UPDATE client_reporting_settings SET next_run_at = ?, updated_at = ? WHERE client_id = ? AND agency_id = ?",
                (new_next_run, utc_now_iso(), cl_id, ag_id),
            )

        results.append(
            {
                "agency_id": ag_id,
                "client_id": cl_id,
                "client_name": row["client_name"],
                "report_id": rep["id"],
                "version_id": ver["id"],
                "outcome": outcome,
                "block_reason": block_reason,
                "delivery": delivery_res,
                "syncs": sync_results,
                "next_run_at": new_next_run,
            }
        )

    return results


class BackgroundSchedulerThread(threading.Thread):
    def __init__(self, config: AppConfig, master_key: bytes, interval_seconds: int = 30):
        super().__init__(daemon=True, name="metricbrief-scheduler")
        self.config = config
        self.master_key = master_key
        self.interval_seconds = interval_seconds
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                conn = connect_db(self.config.db_path)
                try:
                    run_due_schedules(conn, self.config, self.master_key)
                finally:
                    conn.close()
            except Exception:
                pass
            self._stop_event.wait(self.interval_seconds)
