"""Append-only audit logging with secret redaction."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from typing import Any, Optional

from app.db import new_id

REDACTED_KEYS = {
    "password",
    "password_hash",
    "access_token",
    "refresh_token",
    "encrypted_access_token",
    "encrypted_refresh_token",
    "token",
    "secret",
    "csrf_token",
    "raw_rows",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sanitize_metadata(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if str(k).lower() in REDACTED_KEYS:
                cleaned[k] = "[REDACTED]"
            else:
                cleaned[k] = _sanitize_metadata(v)
        return cleaned
    if isinstance(obj, list):
        return [_sanitize_metadata(item) for item in obj[:25]]
    if isinstance(obj, str) and len(obj) > 500:
        return obj[:497] + "..."
    return obj


def record_audit_event(
    conn: sqlite3.Connection,
    *,
    agency_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    actor_user_id: Optional[str] = None,
    actor_email: Optional[str] = None,
    metadata: Optional[dict] = None,
    ip_address: Optional[str] = None,
) -> str:
    event_id = new_id("aud")
    clean_meta = _sanitize_metadata(metadata or {})
    conn.execute(
        """
        INSERT INTO audit_events (
            id, agency_id, actor_user_id, actor_email, action,
            resource_type, resource_id, metadata_json, ip_address, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            agency_id,
            actor_user_id,
            actor_email,
            action,
            resource_type,
            resource_id,
            json.dumps(clean_meta),
            ip_address,
            utc_now_iso(),
        ),
    )
    return event_id


def list_audit_events(
    conn: sqlite3.Connection,
    agency_id: str,
    limit: int = 100,
    action_filter: str = "",
) -> list[dict]:
    sql = """
        SELECT id, agency_id, actor_user_id, actor_email, action,
               resource_type, resource_id, metadata_json, ip_address, created_at
        FROM audit_events
        WHERE agency_id = ?
    """
    params: list[Any] = [agency_id]
    if action_filter:
        sql += " AND action LIKE ?"
        params.append(f"%{action_filter}%")
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["metadata"] = json.loads(item.pop("metadata_json") or "{}")
        result.append(item)
    return result
