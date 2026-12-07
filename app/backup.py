"""Encrypted SQLite backups, restoration verification, and client GDPR data export/deletion."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from typing import Optional

from app.agency_clients import DomainError, get_client
from app.audit import record_audit_event, utc_now_iso
from app.auth import AuthContext, require_permission
from app.config import AppConfig
from app.crypto import decrypt_secret, encrypt_secret
from app.db import connect_db, db_transaction


def create_encrypted_backup(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    master_key: bytes,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_backups")
    backups_dir = config.storage_dir / "private" / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_filename = f"metricbrief-{ts}.mbk"
    backup_path = backups_dir / backup_filename

    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as tmp:
        tmp_path = Path(tmp.name)

    try:
        dest = sqlite3.connect(str(tmp_path))
        try:
            conn.backup(dest)
        finally:
            dest.close()
        raw_db_bytes = tmp_path.read_bytes()
    finally:
        if tmp_path.exists():
            tmp_path.unlink()

    b64_payload = base64.b64encode(raw_db_bytes).decode("ascii")
    encrypted = encrypt_secret(b64_payload, master_key, aad="metricbrief:backup:v1")

    fd = os.open(str(backup_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encrypted.encode("ascii"))
    finally:
        os.close(fd)

    with db_transaction(conn):
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="system.backup_created",
            resource_type="backup",
            resource_id=backup_filename,
            metadata={"bytes": len(encrypted)},
            ip_address=ip_address,
        )

    return {
        "filename": backup_filename,
        "path": str(backup_path),
        "encrypted_bytes": len(encrypted),
        "raw_db_bytes": len(raw_db_bytes),
        "created_at": utc_now_iso(),
    }


def restore_encrypted_backup(backup_path: Path, target_db_path: Path, master_key: bytes) -> dict:
    if not backup_path.exists():
        raise DomainError("BACKUP_NOT_FOUND", "Backup file not found", status=404)
    enc_text = backup_path.read_text(encoding="ascii")
    b64_payload = decrypt_secret(enc_text, master_key, aad="metricbrief:backup:v1")
    raw_bytes = base64.b64decode(b64_payload.encode("ascii"))

    target_db_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(target_db_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, raw_bytes)
    finally:
        os.close(fd)

    check_conn = connect_db(target_db_path)
    try:
        integrity = check_conn.execute("PRAGMA integrity_check;").fetchone()[0]
        agencies_count = check_conn.execute("SELECT COUNT(*) FROM agencies").fetchone()[0]
        clients_count = check_conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
    finally:
        check_conn.close()

    return {
        "restored_to": str(target_db_path),
        "integrity_check": integrity,
        "agencies_count": agencies_count,
        "clients_count": clients_count,
    }


def list_backups(config: AppConfig, ctx: AuthContext) -> list[dict]:
    require_permission(ctx, "manage_backups")
    backups_dir = config.storage_dir / "private" / "backups"
    if not backups_dir.exists():
        return []
    out = []
    for p in sorted(backups_dir.glob("*.mbk"), reverse=True):
        st = p.stat()
        out.append(
            {
                "filename": p.name,
                "size_bytes": st.st_size,
                "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).replace(microsecond=0).isoformat(),
            }
        )
    return out


def export_client_data(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    client_id: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "export_client_data")
    client = get_client(conn, ctx.agency_id, client_id)

    observations = [
        dict(r)
        for r in conn.execute(
            """
            SELECT source_provider, obs_date, dimension_type, dimension_value,
                   metric_key, value_num, currency, timezone, provenance_ref, created_at
            FROM metric_observations
            WHERE agency_id = ? AND client_id = ?
            ORDER BY obs_date ASC
            """,
            (ctx.agency_id, client_id),
        ).fetchall()
    ]
    csv_imports = [
        dict(r)
        for r in conn.execute(
            """
            SELECT id, source_label, original_filename, sha256_checksum,
                   detected_currency, row_count, valid_row_count, status, created_at, imported_at
            FROM csv_imports
            WHERE agency_id = ? AND client_id = ?
            """,
            (ctx.agency_id, client_id),
        ).fetchall()
    ]
    reports = [
        dict(r)
        for r in conn.execute(
            """
            SELECT id, title, period_start, period_end, timezone, currency, status, created_at
            FROM reports
            WHERE agency_id = ? AND client_id = ?
            """,
            (ctx.agency_id, client_id),
        ).fetchall()
    ]

    with db_transaction(conn):
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="client.data_exported",
            resource_type="client",
            resource_id=client_id,
            metadata={"observations": len(observations), "reports": len(reports)},
            ip_address=ip_address,
        )

    return {
        "exported_at": utc_now_iso(),
        "agency_id": ctx.agency_id,
        "client": client,
        "csv_imports": csv_imports,
        "reports": reports,
        "metric_observations": observations,
    }


def delete_client_data(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    client_id: str,
    ip_address: Optional[str] = None,
) -> dict:
    """
    GDPR/privacy client deletion: deletes client files on disk and cascades DB records,
    while preserving append-only audit_events documenting the deletion.
    """
    require_permission(ctx, "delete_client_data")
    client = get_client(conn, ctx.agency_id, client_id)

    csv_paths = [
        r["storage_rel_path"]
        for r in conn.execute(
            "SELECT storage_rel_path FROM csv_imports WHERE agency_id = ? AND client_id = ? AND storage_rel_path IS NOT NULL",
            (ctx.agency_id, client_id),
        ).fetchall()
    ]
    rep_ids = [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM reports WHERE agency_id = ? AND client_id = ?",
            (ctx.agency_id, client_id),
        ).fetchall()
    ]

    with db_transaction(conn):
        conn.execute(
            "DELETE FROM clients WHERE id = ? AND agency_id = ?",
            (client_id, ctx.agency_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="client.data_deleted",
            resource_type="client",
            resource_id=client_id,
            metadata={"deleted_client_name": client["name"], "reports_deleted": len(rep_ids)},
            ip_address=ip_address,
        )

    storage_root = config.storage_dir.resolve()
    for rel in csv_paths:
        p = (config.storage_dir / rel).resolve()
        if str(p).startswith(str(storage_root)) and p.exists():
            p.unlink()
    for rid in rep_ids:
        rdir = (config.storage_dir / "private" / "reports" / ctx.agency_id / rid).resolve()
        if str(rdir).startswith(str(storage_root)) and rdir.exists():
            shutil.rmtree(rdir, ignore_errors=True)

    return {"deleted": True, "client_id": client_id, "client_name": client["name"]}
