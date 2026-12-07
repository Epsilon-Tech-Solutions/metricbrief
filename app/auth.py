"""Authentication, RBAC, email verification, optional TOTP MFA, and tenant isolation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from typing import Optional

from app.audit import record_audit_event, utc_now_iso
from app.config import AppConfig
from app.crypto import (
    decrypt_secret,
    encrypt_secret,
    generate_random_token,
    generate_totp_secret,
    hash_password,
    hash_token,
    verify_password,
    verify_totp,
)
from app.db import db_transaction, new_id

VALID_ROLES = ("owner", "account_director", "account_manager", "viewer")

ROLE_PERMISSIONS = {
    "owner": {
        "view_dashboard",
        "view_clients",
        "manage_clients",
        "view_metrics",
        "manage_connectors",
        "sync_connectors",
        "import_csv",
        "purge_csv_raw",
        "view_reports",
        "generate_report",
        "edit_report_summary",
        "acknowledge_warnings",
        "review_report",
        "approve_report",
        "send_report",
        "manage_schedules",
        "create_share_link",
        "revoke_share_link",
        "download_pdf",
        "view_audit",
        "manage_branding",
        "invite_users",
        "manage_roles",
        "export_client_data",
        "delete_client_data",
        "manage_backups",
    },
    "account_director": {
        "view_dashboard",
        "view_clients",
        "manage_clients",
        "view_metrics",
        "manage_connectors",
        "sync_connectors",
        "import_csv",
        "purge_csv_raw",
        "view_reports",
        "generate_report",
        "edit_report_summary",
        "acknowledge_warnings",
        "review_report",
        "approve_report",
        "send_report",
        "manage_schedules",
        "create_share_link",
        "revoke_share_link",
        "download_pdf",
        "view_audit",
        "export_client_data",
    },
    "account_manager": {
        "view_dashboard",
        "view_clients",
        "view_metrics",
        "manage_connectors",
        "sync_connectors",
        "import_csv",
        "view_reports",
        "generate_report",
        "edit_report_summary",
        "acknowledge_warnings",
        "review_report",
        "create_share_link",
        "download_pdf",
    },
    "viewer": {
        "view_dashboard",
        "view_clients",
        "view_metrics",
        "view_reports",
        "download_pdf",
    },
}


class AuthError(Exception):
    def __init__(self, code: str, message: str, status: int = 401):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(frozen=True)
class AuthContext:
    session_id: str
    user_id: str
    email: str
    full_name: str
    agency_id: str
    agency_name: str
    agency_slug: str
    role: str
    csrf_token: str
    mfa_enabled: bool
    mfa_verified: bool
    permissions: frozenset[str]


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "agency"


def _initials(name: str) -> str:
    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    if parts:
        return parts[0][:2].upper()
    return "MB"


def has_permission(ctx: AuthContext, permission: str) -> bool:
    return permission in ctx.permissions


def require_permission(ctx: AuthContext, permission: str) -> None:
    if permission not in ctx.permissions:
        raise AuthError(
            "FORBIDDEN",
            f"Role '{ctx.role}' is not permitted to perform '{permission}'",
            status=403,
        )


def register_agency_owner(
    conn: sqlite3.Connection,
    config: AppConfig,
    *,
    agency_name: str,
    owner_name: str,
    email: str,
    password: str,
    default_timezone: str = "UTC",
    default_currency: str = "USD",
    ip_address: Optional[str] = None,
) -> dict:
    email_norm = email.strip().lower()
    if not email_norm or "@" not in email_norm:
        raise AuthError("INVALID_EMAIL", "Valid email address is required", status=400)
    if not agency_name.strip() or not owner_name.strip():
        raise AuthError("INVALID_INPUT", "Agency name and full name are required", status=400)
    try:
        pw_hash = hash_password(password, iterations=config.pbkdf2_iterations)
    except ValueError as exc:
        raise AuthError("WEAK_PASSWORD", str(exc), status=400)

    existing = conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone()
    if existing:
        raise AuthError("EMAIL_EXISTS", "An account with that email already exists", status=409)

    base_slug = _slugify(agency_name)
    slug = base_slug
    suffix = 1
    while conn.execute("SELECT id FROM agencies WHERE slug = ?", (slug,)).fetchone():
        suffix += 1
        slug = f"{base_slug}-{suffix}"

    agency_id = new_id("ag")
    user_id = new_id("usr")
    role_id = new_id("aur")
    tmpl_id = new_id("tpl")
    verify_token = generate_random_token(24)
    now = utc_now_iso()

    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO agencies (
                id, name, slug, brand_primary_color, brand_secondary_color,
                logo_initials, default_timezone, default_currency,
                default_frequency, retention_days, created_at
            ) VALUES (?, ?, ?, '#1D4ED8', '#0F172A', ?, ?, ?, 'monthly', ?, ?)
            """,
            (
                agency_id,
                agency_name.strip(),
                slug,
                _initials(agency_name),
                default_timezone,
                default_currency.upper(),
                config.default_retention_days,
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO users (
                id, email, full_name, password_hash, email_verified,
                email_verification_token_hash, mfa_enabled, created_at
            ) VALUES (?, ?, ?, ?, 0, ?, 0, ?)
            """,
            (user_id, email_norm, owner_name.strip(), pw_hash, hash_token(verify_token), now),
        )
        conn.execute(
            """
            INSERT INTO agency_user_roles (id, agency_id, user_id, role, created_at)
            VALUES (?, ?, ?, 'owner', ?)
            """,
            (role_id, agency_id, user_id, now),
        )
        conn.execute(
            """
            INSERT INTO report_templates (id, agency_id, name, description, layout_json, is_default, created_at)
            VALUES (?, ?, 'Executive Performance Brief', 'Standard agency-branded client monthly/weekly summary', '{}', 1, ?)
            """,
            (tmpl_id, agency_id, now),
        )
        record_audit_event(
            conn,
            agency_id=agency_id,
            actor_user_id=user_id,
            actor_email=email_norm,
            action="agency.registered",
            resource_type="agency",
            resource_id=agency_id,
            metadata={"agency_name": agency_name.strip(), "slug": slug},
            ip_address=ip_address,
        )

    return {
        "agency_id": agency_id,
        "agency_slug": slug,
        "user_id": user_id,
        "email": email_norm,
        "email_verified": False,
        "verification_token": verify_token,
    }


def verify_user_email(conn: sqlite3.Connection, token: str, ip_address: Optional[str] = None) -> dict:
    if not token:
        raise AuthError("INVALID_TOKEN", "Verification token is required", status=400)
    t_hash = hash_token(token.strip())
    row = conn.execute(
        """
        SELECT u.id, u.email, u.email_verified, aur.agency_id
        FROM users u
        JOIN agency_user_roles aur ON aur.user_id = u.id
        WHERE u.email_verification_token_hash = ?
        """,
        (t_hash,),
    ).fetchone()
    if not row:
        raise AuthError("INVALID_TOKEN", "Email verification token is invalid or expired", status=400)

    with db_transaction(conn):
        conn.execute(
            """
            UPDATE users
            SET email_verified = 1, email_verification_token_hash = NULL
            WHERE id = ?
            """,
            (row["id"],),
        )
        record_audit_event(
            conn,
            agency_id=row["agency_id"],
            actor_user_id=row["id"],
            actor_email=row["email"],
            action="user.email_verified",
            resource_type="user",
            resource_id=row["id"],
            ip_address=ip_address,
        )
    return {"user_id": row["id"], "email": row["email"], "email_verified": True}


def authenticate_user(
    conn: sqlite3.Connection,
    config: AppConfig,
    master_key: bytes,
    *,
    email: str,
    password: str,
    mfa_code: Optional[str] = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> dict:
    email_norm = email.strip().lower()
    row = conn.execute(
        """
        SELECT u.id, u.email, u.full_name, u.password_hash, u.email_verified,
               u.mfa_enabled, u.mfa_secret_enc,
               aur.agency_id, aur.role,
               a.name AS agency_name, a.slug AS agency_slug
        FROM users u
        JOIN agency_user_roles aur ON aur.user_id = u.id
        JOIN agencies a ON a.id = aur.agency_id
        WHERE u.email = ?
        ORDER BY aur.created_at ASC
        LIMIT 1
        """,
        (email_norm,),
    ).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        raise AuthError("INVALID_CREDENTIALS", "Invalid email or password", status=401)
    if not row["email_verified"]:
        raise AuthError(
            "EMAIL_NOT_VERIFIED",
            "Please verify your email address before signing in",
            status=403,
        )

    mfa_verified = True
    if row["mfa_enabled"]:
        if mfa_code:
            secret = decrypt_secret(
                row["mfa_secret_enc"], master_key, aad=f"user:{row['id']}:mfa"
            )
            if not verify_totp(secret, mfa_code.strip()):
                raise AuthError("INVALID_MFA_CODE", "Invalid 6-digit MFA code", status=401)
            mfa_verified = True
        else:
            mfa_verified = False

    session_token = generate_random_token(32)
    csrf_token = generate_random_token(24)
    session_id = new_id("ses")
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    expires_at = (now_dt + timedelta(hours=config.session_ttl_hours)).isoformat()

    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO sessions (
                id, user_id, agency_id, token_hash, csrf_token,
                mfa_verified, expires_at, created_at, ip_address, user_agent
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                row["id"],
                row["agency_id"],
                hash_token(session_token),
                csrf_token,
                1 if mfa_verified else 0,
                expires_at,
                now_dt.isoformat(),
                ip_address,
                (user_agent or "")[:200],
            ),
        )
        if mfa_verified:
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_dt.isoformat(), row["id"]))
        record_audit_event(
            conn,
            agency_id=row["agency_id"],
            actor_user_id=row["id"],
            actor_email=row["email"],
            action="user.login" if mfa_verified else "user.login_mfa_pending",
            resource_type="session",
            resource_id=session_id,
            ip_address=ip_address,
        )

    return {
        "session_token": session_token,
        "csrf_token": csrf_token,
        "mfa_required": not mfa_verified,
        "expires_at": expires_at,
        "user": {
            "id": row["id"],
            "email": row["email"],
            "full_name": row["full_name"],
            "agency_id": row["agency_id"],
            "agency_name": row["agency_name"],
            "agency_slug": row["agency_slug"],
            "role": row["role"],
            "mfa_enabled": bool(row["mfa_enabled"]),
            "permissions": sorted(ROLE_PERMISSIONS.get(row["role"], set())),
        },
    }


def get_auth_context(
    conn: sqlite3.Connection, session_token: Optional[str], allow_pending_mfa: bool = False
) -> AuthContext:
    if not session_token:
        raise AuthError("UNAUTHENTICATED", "Authentication required", status=401)
    row = conn.execute(
        """
        SELECT s.id AS session_id, s.user_id, s.agency_id, s.csrf_token,
               s.mfa_verified, s.expires_at,
               u.email, u.full_name, u.mfa_enabled, u.email_verified,
               aur.role,
               a.name AS agency_name, a.slug AS agency_slug
        FROM sessions s
        JOIN users u ON u.id = s.user_id
        JOIN agencies a ON a.id = s.agency_id
        JOIN agency_user_roles aur ON aur.user_id = u.id AND aur.agency_id = s.agency_id
        WHERE s.token_hash = ?
        """,
        (hash_token(session_token),),
    ).fetchone()
    if not row:
        raise AuthError("UNAUTHENTICATED", "Invalid or expired session", status=401)
    expires_dt = datetime.fromisoformat(row["expires_at"])
    if expires_dt < datetime.now(timezone.utc):
        with db_transaction(conn):
            conn.execute("DELETE FROM sessions WHERE id = ?", (row["session_id"],))
        raise AuthError("SESSION_EXPIRED", "Session expired", status=401)
    if not row["email_verified"]:
        raise AuthError("EMAIL_NOT_VERIFIED", "Email is not verified", status=403)
    if not allow_pending_mfa and not row["mfa_verified"]:
        raise AuthError("MFA_REQUIRED", "Multi-factor authentication verification required", status=401)

    perms = frozenset(ROLE_PERMISSIONS.get(row["role"], set()))
    return AuthContext(
        session_id=row["session_id"],
        user_id=row["user_id"],
        email=row["email"],
        full_name=row["full_name"],
        agency_id=row["agency_id"],
        agency_name=row["agency_name"],
        agency_slug=row["agency_slug"],
        role=row["role"],
        csrf_token=row["csrf_token"],
        mfa_enabled=bool(row["mfa_enabled"]),
        mfa_verified=bool(row["mfa_verified"]),
        permissions=perms,
    )


def logout_session(conn: sqlite3.Connection, ctx: AuthContext, ip_address: Optional[str] = None) -> None:
    with db_transaction(conn):
        conn.execute("DELETE FROM sessions WHERE id = ? AND agency_id = ?", (ctx.session_id, ctx.agency_id))
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="user.logout",
            resource_type="session",
            resource_id=ctx.session_id,
            ip_address=ip_address,
        )


def setup_mfa(conn: sqlite3.Connection, ctx: AuthContext, master_key: bytes) -> dict:
    secret = generate_totp_secret()
    enc = encrypt_secret(secret, master_key, aad=f"user:{ctx.user_id}:mfa")
    with db_transaction(conn):
        conn.execute(
            "UPDATE users SET mfa_secret_enc = ?, mfa_enabled = 0 WHERE id = ?",
            (enc, ctx.user_id),
        )
    uri = f"otpauth://totp/MetricBrief:{ctx.email}?secret={secret}&issuer=MetricBrief"
    return {"secret": secret, "otpauth_uri": uri}


def confirm_mfa(
    conn: sqlite3.Connection, ctx: AuthContext, master_key: bytes, code: str, ip_address: Optional[str] = None
) -> dict:
    row = conn.execute("SELECT mfa_secret_enc FROM users WHERE id = ?", (ctx.user_id,)).fetchone()
    if not row or not row["mfa_secret_enc"]:
        raise AuthError("MFA_NOT_INITIALIZED", "Initialize MFA setup first", status=400)
    secret = decrypt_secret(row["mfa_secret_enc"], master_key, aad=f"user:{ctx.user_id}:mfa")
    if not verify_totp(secret, (code or "").strip()):
        raise AuthError("INVALID_MFA_CODE", "Invalid 6-digit verification code", status=400)
    with db_transaction(conn):
        conn.execute("UPDATE users SET mfa_enabled = 1 WHERE id = ?", (ctx.user_id,))
        conn.execute("UPDATE sessions SET mfa_verified = 1 WHERE id = ?", (ctx.session_id,))
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="user.mfa_enabled",
            resource_type="user",
            resource_id=ctx.user_id,
            ip_address=ip_address,
        )
    return {"mfa_enabled": True}


def verify_pending_mfa(
    conn: sqlite3.Connection, ctx: AuthContext, master_key: bytes, code: str, ip_address: Optional[str] = None
) -> dict:
    row = conn.execute("SELECT mfa_secret_enc FROM users WHERE id = ?", (ctx.user_id,)).fetchone()
    if not row or not row["mfa_secret_enc"]:
        raise AuthError("MFA_NOT_ENABLED", "MFA is not configured for user", status=400)
    secret = decrypt_secret(row["mfa_secret_enc"], master_key, aad=f"user:{ctx.user_id}:mfa")
    if not verify_totp(secret, (code or "").strip()):
        raise AuthError("INVALID_MFA_CODE", "Invalid 6-digit MFA code", status=401)
    with db_transaction(conn):
        conn.execute("UPDATE sessions SET mfa_verified = 1 WHERE id = ?", (ctx.session_id,))
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (utc_now_iso(), ctx.user_id))
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="user.mfa_verified",
            resource_type="session",
            resource_id=ctx.session_id,
            ip_address=ip_address,
        )
    return {"mfa_verified": True}


def list_agency_users(conn: sqlite3.Connection, ctx: AuthContext) -> list[dict]:
    rows = conn.execute(
        """
        SELECT u.id, u.email, u.full_name, u.email_verified, u.mfa_enabled, u.last_login_at,
               aur.role, aur.created_at AS joined_at
        FROM agency_user_roles aur
        JOIN users u ON u.id = aur.user_id
        WHERE aur.agency_id = ?
        ORDER BY CASE aur.role
            WHEN 'owner' THEN 1
            WHEN 'account_director' THEN 2
            WHEN 'account_manager' THEN 3
            ELSE 4 END, u.full_name ASC
        """,
        (ctx.agency_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def invite_agency_user(
    conn: sqlite3.Connection,
    config: AppConfig,
    ctx: AuthContext,
    *,
    email: str,
    full_name: str,
    role: str,
    password: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "invite_users")
    if role not in VALID_ROLES:
        raise AuthError("INVALID_ROLE", f"Role must be one of {VALID_ROLES}", status=400)
    email_norm = email.strip().lower()
    if not email_norm or "@" not in email_norm:
        raise AuthError("INVALID_EMAIL", "Valid email is required", status=400)
    try:
        pw_hash = hash_password(password, iterations=config.pbkdf2_iterations)
    except ValueError as exc:
        raise AuthError("WEAK_PASSWORD", str(exc), status=400)

    existing = conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone()
    if existing:
        raise AuthError("EMAIL_EXISTS", "A user with this email already exists", status=409)

    user_id = new_id("usr")
    role_id = new_id("aur")
    now = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO users (id, email, full_name, password_hash, email_verified, mfa_enabled, created_at)
            VALUES (?, ?, ?, ?, 1, 0, ?)
            """,
            (user_id, email_norm, full_name.strip() or email_norm, pw_hash, now),
        )
        conn.execute(
            """
            INSERT INTO agency_user_roles (id, agency_id, user_id, role, invited_by_user_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (role_id, ctx.agency_id, user_id, role, ctx.user_id, now),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="agency.user_invited",
            resource_type="user",
            resource_id=user_id,
            metadata={"invited_email": email_norm, "role": role},
            ip_address=ip_address,
        )
    return {"id": user_id, "email": email_norm, "full_name": full_name.strip(), "role": role}


def update_user_role(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    *,
    target_user_id: str,
    new_role: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_roles")
    if new_role not in VALID_ROLES:
        raise AuthError("INVALID_ROLE", f"Role must be one of {VALID_ROLES}", status=400)
    row = conn.execute(
        "SELECT id, role FROM agency_user_roles WHERE agency_id = ? AND user_id = ?",
        (ctx.agency_id, target_user_id),
    ).fetchone()
    if not row:
        raise AuthError("NOT_FOUND", "User not found in agency", status=404)
    if target_user_id == ctx.user_id and row["role"] == "owner" and new_role != "owner":
        owners = conn.execute(
            "SELECT COUNT(*) AS c FROM agency_user_roles WHERE agency_id = ? AND role = 'owner'",
            (ctx.agency_id,),
        ).fetchone()["c"]
        if owners <= 1:
            raise AuthError("LAST_OWNER", "Agency must keep at least one owner", status=400)

    with db_transaction(conn):
        conn.execute(
            "UPDATE agency_user_roles SET role = ? WHERE agency_id = ? AND user_id = ?",
            (new_role, ctx.agency_id, target_user_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="agency.user_role_updated",
            resource_type="user",
            resource_id=target_user_id,
            metadata={"old_role": row["role"], "new_role": new_role},
            ip_address=ip_address,
        )
    return {"user_id": target_user_id, "role": new_role}
