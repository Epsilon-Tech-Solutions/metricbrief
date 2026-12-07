"""Simulated email delivery, safe retries without duplicate versions, and expiring share links."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
from typing import Optional

from app.agency_clients import DomainError, _validate_recipients
from app.audit import record_audit_event, utc_now_iso
from app.auth import AuthContext, require_permission
from app.config import AppConfig
from app.crypto import generate_random_token, hash_token
from app.db import db_transaction, new_id
from app.reports import get_report_detail, read_report_artifact


class SimulatedMailTransport:
    """Writes structured simulated emails to private outbox; supports failure simulation for retry testing."""

    def send(
        self,
        config: AppConfig,
        *,
        agency_id: str,
        report_id: str,
        version_id: str,
        recipients: list[str],
        subject: str,
        body_text: str,
        attachment_name: str,
        attachment_bytes: bytes,
        simulate_failure: bool = False,
    ) -> dict:
        if simulate_failure:
            raise RuntimeError("Simulated SMTP 421 temporary delivery failure")
        outbox_dir = config.storage_dir / "private" / "outbox" / agency_id
        outbox_dir.mkdir(parents=True, exist_ok=True)
        msg_id = new_id("mail")
        envelope = {
            "message_id": msg_id,
            "report_id": report_id,
            "version_id": version_id,
            "recipients": recipients,
            "subject": subject,
            "body_text": body_text,
            "attachment_name": attachment_name,
            "attachment_bytes": len(attachment_bytes),
            "sent_at": utc_now_iso(),
        }
        out_file = outbox_dir / f"{msg_id}.json"
        fd = os.open(str(out_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(envelope, indent=2).encode("utf-8"))
        finally:
            os.close(fd)
        return envelope


DEFAULT_MAIL_TRANSPORT = SimulatedMailTransport()


def create_share_link(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    report_id: str,
    version_id: Optional[str] = None,
    expires_in_hours: int = 168,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "create_share_link")
    detail = get_report_detail(conn, ctx.agency_id, report_id, version_id)
    ver = detail["version"]

    hours = max(1, min(24 * 90, int(expires_in_hours)))
    raw_token = generate_random_token(32)
    link_id = new_id("shr")
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    expires_at = (now_dt + timedelta(hours=hours)).isoformat()

    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO share_links (
                id, agency_id, report_id, report_version_id, token_hash, token_prefix,
                expires_at, created_by_user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                link_id,
                ctx.agency_id,
                report_id,
                ver["id"],
                hash_token(raw_token),
                raw_token[:8],
                expires_at,
                ctx.user_id,
                now_dt.isoformat(),
            ),
        )
        conn.execute(
            """
            INSERT INTO delivery_events (
                id, agency_id, report_id, report_version_id, event_type, detail, created_at
            ) VALUES (?, ?, ?, ?, 'share_link_created', ?, ?)
            """,
            (
                new_id("dev"),
                ctx.agency_id,
                report_id,
                ver["id"],
                f"Share link created (prefix={raw_token[:8]}..., expires={expires_at})",
                now_dt.isoformat(),
            ),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="report.share_link_created",
            resource_type="share_link",
            resource_id=link_id,
            metadata={"report_id": report_id, "version_id": ver["id"], "expires_at": expires_at},
            ip_address=ip_address,
        )

    return {
        "id": link_id,
        "report_id": report_id,
        "report_version_id": ver["id"],
        "token": raw_token,
        "share_path": f"/shared/{raw_token}",
        "expires_at": expires_at,
    }


def revoke_share_link(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    share_link_id: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "revoke_share_link")
    row = conn.execute(
        "SELECT * FROM share_links WHERE id = ? AND agency_id = ?",
        (share_link_id, ctx.agency_id),
    ).fetchone()
    if not row:
        raise DomainError("SHARE_LINK_NOT_FOUND", "Share link not found", status=404)

    now = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE share_links
            SET revoked_at = ?, revoked_by_user_id = ?
            WHERE id = ? AND agency_id = ?
            """,
            (now, ctx.user_id, share_link_id, ctx.agency_id),
        )
        conn.execute(
            """
            INSERT INTO delivery_events (
                id, agency_id, report_id, report_version_id, event_type, detail, created_at
            ) VALUES (?, ?, ?, ?, 'share_link_revoked', ?, ?)
            """,
            (
                new_id("dev"),
                ctx.agency_id,
                row["report_id"],
                row["report_version_id"],
                f"Share link {row['token_prefix']}... revoked by {ctx.email}",
                now,
            ),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="report.share_link_revoked",
            resource_type="share_link",
            resource_id=share_link_id,
            metadata={"report_id": row["report_id"]},
            ip_address=ip_address,
        )
    return {"id": share_link_id, "revoked_at": now}


def resolve_share_link(conn: sqlite3.Connection, raw_token: str) -> dict:
    if not raw_token or len(raw_token) < 16:
        raise DomainError("INVALID_SHARE_LINK", "Share link is invalid", status=404)
    row = conn.execute(
        "SELECT * FROM share_links WHERE token_hash = ?",
        (hash_token(raw_token.strip()),),
    ).fetchone()
    if not row:
        raise DomainError("SHARE_LINK_NOT_FOUND", "Share link not found", status=404)
    if row["revoked_at"] is not None:
        raise DomainError("SHARE_LINK_REVOKED", "This share link has been revoked by the agency", status=410)
    if datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
        raise DomainError("SHARE_LINK_EXPIRED", "This share link has expired", status=410)

    now = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE share_links
            SET access_count = access_count + 1, last_accessed_at = ?
            WHERE id = ?
            """,
            (now, row["id"]),
        )
        conn.execute(
            """
            INSERT INTO delivery_events (
                id, agency_id, report_id, report_version_id, event_type, detail, created_at
            ) VALUES (?, ?, ?, ?, 'share_link_accessed', ?, ?)
            """,
            (
                new_id("dev"),
                row["agency_id"],
                row["report_id"],
                row["report_version_id"],
                f"Public share link accessed (prefix={row['token_prefix']}...)",
                now,
            ),
        )

    return {
        "share_link_id": row["id"],
        "agency_id": row["agency_id"],
        "report_id": row["report_id"],
        "report_version_id": row["report_version_id"],
        "expires_at": row["expires_at"],
    }


def deliver_report_version(
    conn: sqlite3.Connection,
    config: AppConfig,
    *,
    agency_id: str,
    report_id: str,
    version_id: str,
    recipients: Optional[list[str]] = None,
    trigger_type: str = "manual",
    simulate_failure: bool = False,
    mail_transport: SimulatedMailTransport = DEFAULT_MAIL_TRANSPORT,
    actor_user_id: Optional[str] = None,
    actor_email: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> dict:
    """
    Deliver an approved report version via email.
    Prevents duplicate sending of an already-sent version using idempotency checks,
    and updates delivery_jobs / status WITHOUT creating duplicate report versions on retry.
    """
    detail = get_report_detail(conn, agency_id, report_id, version_id)
    ver = detail["version"]
    rep = detail["report"]
    client = detail["client"]
    agency = detail["agency"]

    if ver["status"] == "sent":
        raise DomainError(
            "ALREADY_SENT",
            f"Version v{ver['version_number']} has already been delivered; duplicate send prevented",
            status=409,
        )
    if ver["status"] not in ("approved", "failed"):
        raise DomainError(
            "REPORT_NOT_APPROVED",
            f"Report version must be 'approved' before sending (current status: {ver['status']})",
            status=400,
        )

    final_recipients = _validate_recipients(
        recipients if recipients is not None else client["settings"]["default_recipients"]
    )
    if not final_recipients:
        raise DomainError("NO_RECIPIENTS", "At least one recipient email is required for delivery", status=400)

    # Check existing job for this version to support safe retry without creating a new version
    existing_failed = conn.execute(
        """
        SELECT * FROM delivery_jobs
        WHERE report_version_id = ? AND agency_id = ? AND status = 'failed'
        ORDER BY created_at DESC LIMIT 1
        """,
        (version_id, agency_id),
    ).fetchone()

    now = utc_now_iso()
    if existing_failed and trigger_type == "retry":
        job_id = existing_failed["id"]
        attempt_count = int(existing_failed["attempt_count"]) + 1
    else:
        job_id = new_id("job")
        attempt_count = 1
        idem_key = f"send:{version_id}"
        # Prevent double delivery race if a sent job already exists for this version
        sent_exists = conn.execute(
            "SELECT id FROM delivery_jobs WHERE idempotency_key = ? AND status = 'sent'",
            (idem_key,),
        ).fetchone()
        if sent_exists:
            raise DomainError("DUPLICATE_DELIVERY_BLOCKED", "Version already delivered", status=409)

        with db_transaction(conn):
            conn.execute(
                """
                INSERT INTO delivery_jobs (
                    id, agency_id, report_id, report_version_id, trigger_type,
                    recipients_json, status, attempt_count, idempotency_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?)
                """,
                (
                    job_id,
                    agency_id,
                    report_id,
                    version_id,
                    trigger_type,
                    json.dumps(final_recipients),
                    None if simulate_failure else idem_key,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO delivery_events (
                    id, agency_id, delivery_job_id, report_id, report_version_id,
                    event_type, recipient, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)
                """,
                (
                    new_id("dev"),
                    agency_id,
                    job_id,
                    report_id,
                    version_id,
                    ", ".join(final_recipients),
                    f"Delivery job queued ({trigger_type})",
                    now,
                ),
            )

    pdf_bytes, pdf_name = read_report_artifact(conn, config, agency_id, report_id, version_id, "pdf")
    subject = f"[{agency['name']}] {rep['title']} (v{ver['version_number']})"
    body = (
        f"Hello,\n\nAttached is the performance brief for {client['name']} "
        f"covering {rep['period_start']} to {rep['period_end']} ({rep['timezone']}).\n\n"
        f"{ver['executive_summary']}\n\n-- {agency['name']}"
    )

    try:
        envelope = mail_transport.send(
            config,
            agency_id=agency_id,
            report_id=report_id,
            version_id=version_id,
            recipients=final_recipients,
            subject=subject,
            body_text=body,
            attachment_name=pdf_name,
            attachment_bytes=pdf_bytes,
            simulate_failure=simulate_failure,
        )
        finished = utc_now_iso()
        ev_type = "retry_succeeded" if trigger_type == "retry" else "email_sent"
        with db_transaction(conn):
            conn.execute(
                """
                UPDATE delivery_jobs
                SET status = 'sent', failure_reason = NULL, attempt_count = ?,
                    idempotency_key = ?, executed_at = ?, recipients_json = ?
                WHERE id = ? AND agency_id = ?
                """,
                (attempt_count, f"send:{version_id}", finished, json.dumps(final_recipients), job_id, agency_id),
            )
            conn.execute(
                "UPDATE report_versions SET status = 'sent' WHERE id = ? AND agency_id = ?",
                (version_id, agency_id),
            )
            conn.execute(
                "UPDATE reports SET status = 'sent', updated_at = ? WHERE id = ? AND agency_id = ?",
                (finished, report_id, agency_id),
            )
            conn.execute(
                """
                INSERT INTO report_approvals (id, agency_id, report_version_id, action, actor_user_id, note, created_at)
                VALUES (?, ?, ?, 'sent', ?, ?, ?)
                """,
                (new_id("app"), agency_id, version_id, actor_user_id, f"Sent to {', '.join(final_recipients)}", finished),
            )
            conn.execute(
                """
                INSERT INTO delivery_events (
                    id, agency_id, delivery_job_id, report_id, report_version_id,
                    event_type, recipient, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("dev"),
                    agency_id,
                    job_id,
                    report_id,
                    version_id,
                    ev_type,
                    ", ".join(final_recipients),
                    f"Delivered PDF ({len(pdf_bytes)} bytes) via simulated mail transport (msg={envelope['message_id']})",
                    finished,
                ),
            )
            record_audit_event(
                conn,
                agency_id=agency_id,
                actor_user_id=actor_user_id,
                actor_email=actor_email,
                action="report.delivered",
                resource_type="report_version",
                resource_id=version_id,
                metadata={
                    "report_id": report_id,
                    "job_id": job_id,
                    "trigger_type": trigger_type,
                    "recipient_count": len(final_recipients),
                },
                ip_address=ip_address,
            )
        return {
            "delivery_job_id": job_id,
            "status": "sent",
            "attempt_count": attempt_count,
            "report_version_id": version_id,
            "version_number": ver["version_number"],
            "message_id": envelope["message_id"],
        }
    except Exception as exc:
        finished = utc_now_iso()
        err_msg = str(exc)
        with db_transaction(conn):
            conn.execute(
                """
                UPDATE delivery_jobs
                SET status = 'failed', failure_reason = ?, attempt_count = ?, executed_at = ?
                WHERE id = ? AND agency_id = ?
                """,
                (err_msg, attempt_count, finished, job_id, agency_id),
            )
            conn.execute(
                "UPDATE report_versions SET status = 'failed' WHERE id = ? AND agency_id = ?",
                (version_id, agency_id),
            )
            conn.execute(
                "UPDATE reports SET status = 'failed', updated_at = ? WHERE id = ? AND agency_id = ?",
                (finished, report_id, agency_id),
            )
            conn.execute(
                """
                INSERT INTO report_approvals (id, agency_id, report_version_id, action, actor_user_id, note, created_at)
                VALUES (?, ?, ?, 'failed', ?, ?, ?)
                """,
                (new_id("app"), agency_id, version_id, actor_user_id, err_msg, finished),
            )
            conn.execute(
                """
                INSERT INTO delivery_events (
                    id, agency_id, delivery_job_id, report_id, report_version_id,
                    event_type, recipient, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, 'email_failed', ?, ?, ?)
                """,
                (
                    new_id("dev"),
                    agency_id,
                    job_id,
                    report_id,
                    version_id,
                    ", ".join(final_recipients),
                    err_msg,
                    finished,
                ),
            )
            record_audit_event(
                conn,
                agency_id=agency_id,
                actor_user_id=actor_user_id,
                actor_email=actor_email,
                action="report.delivery_failed",
                resource_type="report_version",
                resource_id=version_id,
                metadata={"report_id": report_id, "job_id": job_id, "error": err_msg},
                ip_address=ip_address,
            )
        return {
            "delivery_job_id": job_id,
            "status": "failed",
            "failure_reason": err_msg,
            "attempt_count": attempt_count,
            "report_version_id": version_id,
            "version_number": ver["version_number"],
        }
