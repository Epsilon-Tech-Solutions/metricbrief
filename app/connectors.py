"""Simulated OAuth 2.0 service and GA4 / Google Ads connector adapters."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import sqlite3
import threading
import time
from typing import Callable, Optional

from app.agency_clients import DomainError, get_client
from app.audit import record_audit_event, utc_now_iso
from app.auth import AuthContext, require_permission
from app.crypto import decrypt_secret, encrypt_secret, generate_random_token, hash_token
from app.db import db_transaction, new_id

PROVIDER_MINIMUM_SCOPES = {
    "ga4": "https://www.googleapis.com/auth/analytics.readonly",
    "google_ads": "https://www.googleapis.com/auth/adwords",
}

PROVIDER_LABELS = {
    "ga4": "Google Analytics 4",
    "google_ads": "Google Ads",
}

_LOCKS_GUARD = threading.Lock()
_CONNECTION_LOCKS: dict[str, threading.Lock] = {}


def _get_connection_lock(connection_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _CONNECTION_LOCKS.get(connection_id)
        if lock is None:
            lock = threading.Lock()
            _CONNECTION_LOCKS[connection_id] = lock
        return lock


class ConnectorError(DomainError):
    pass


class RateLimitException(Exception):
    def __init__(self, message: str = "API quota limit exceeded (429 RESOURCE_EXHAUSTED)"):
        super().__init__(message)


class AdapterTimeoutException(Exception):
    def __init__(self, message: str = "Upstream API request timed out"):
        super().__init__(message)


class RevokedTokenException(Exception):
    def __init__(self, message: str = "OAuth token revoked (invalid_grant)"):
        super().__init__(message)


class SimulatedOAuthService:
    """In-process OAuth 2.0 token broker tracking refreshes for race-condition verification."""

    def __init__(self):
        self.refresh_count_by_connection: dict[str, int] = {}
        self._guard = threading.Lock()

    def exchange_auth_code(self, provider: str, auth_code: str) -> dict:
        if not auth_code or auth_code == "invalid_code":
            raise ConnectorError("OAUTH_EXCHANGE_FAILED", "Authorization code rejected by provider", status=400)
        return {
            "access_token": f"ya29.{provider}.{generate_random_token(18)}",
            "refresh_token": f"1//{provider}.{generate_random_token(24)}",
            "expires_in": 3600,
        }

    def refresh_token(self, connection_id: str, provider: str, refresh_token: str) -> dict:
        if refresh_token.startswith("REVOKED"):
            raise RevokedTokenException()
        with self._guard:
            self.refresh_count_by_connection[connection_id] = (
                self.refresh_count_by_connection.get(connection_id, 0) + 1
            )
        return {
            "access_token": f"ya29.{provider}.refreshed.{generate_random_token(18)}",
            "refresh_token": f"1//{provider}.rotated.{generate_random_token(24)}",
            "expires_in": 3600,
        }


DEFAULT_OAUTH_SERVICE = SimulatedOAuthService()


def _deterministic_seed_float(key: str) -> float:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big")
    return val / 0xFFFFFFFF


class SimulatedConnectorAdapter:
    """Deterministic paginated adapter simulating GA4 Data API v1 and Google Ads API."""

    def __init__(self, page_size: int = 10):
        self.page_size = page_size

    def fetch_page(
        self,
        *,
        provider: str,
        external_account_id: str,
        client_id: str,
        currency: str,
        window_start: date,
        window_end: date,
        page_index: int,
        simulate_mode: str,
        attempt: int = 1,
    ) -> dict:
        if simulate_mode == "revoked":
            raise RevokedTokenException()
        if simulate_mode == "quota_error":
            raise RateLimitException()

        all_dates: list[date] = []
        cur = window_start
        while cur <= window_end:
            all_dates.append(cur)
            cur += timedelta(days=1)

        if simulate_mode == "partial" and len(all_dates) >= 6:
            # Drop deterministic calendar days (every 15th ordinal day -> exactly 2 days per 30-day window)
            dropped = [d for d in all_dates if d.toordinal() % 15 == 0]
            if not dropped:
                mid = len(all_dates) // 2
                dropped = [all_dates[mid - 1], all_dates[mid]]
            drop_set = set(dropped)
            all_dates = [d for d in all_dates if d not in drop_set]

        start_idx = page_index * self.page_size
        slice_dates = all_dates[start_idx : start_idx + self.page_size]
        next_page_token = (
            f"pg_{page_index + 1}" if start_idx + self.page_size < len(all_dates) else None
        )

        rows = []
        for d in slice_dates:
            factor = 0.8 + 0.45 * _deterministic_seed_float(f"{client_id}:{provider}:{d.isoformat()}")
            weekday_mult = 0.85 if d.weekday() >= 5 else 1.12
            if provider == "ga4":
                sessions = int(round(420 * factor * weekday_mult))
                users = int(round(sessions * (0.76 + 0.08 * _deterministic_seed_float(f"u:{d}"))))
                conversions = round(sessions * 0.032 * factor, 1)
                rows.append(
                    {
                        "date": d.isoformat(),
                        "dimension_type": "channel",
                        "dimension_value": "organic_and_paid",
                        "currency": None,
                        "metrics": {
                            "sessions": float(sessions),
                            "users": float(users),
                            "conversions": float(conversions),
                        },
                    }
                )
            elif provider == "google_ads":
                impressions = int(round(6800 * factor * weekday_mult))
                clicks = int(round(impressions * (0.038 + 0.012 * _deterministic_seed_float(f"c:{d}"))))
                base_cpc = 1.45 if currency != "KES" else 115.0
                ad_spend = round(clicks * base_cpc * (0.85 + 0.3 * _deterministic_seed_float(f"s:{d}")), 2)
                conversions = round(clicks * 0.055 * factor, 1)
                rows.append(
                    {
                        "date": d.isoformat(),
                        "dimension_type": "campaign",
                        "dimension_value": "Search - Core Brand & Non-Brand",
                        "currency": currency,
                        "metrics": {
                            "impressions": float(impressions),
                            "clicks": float(clicks),
                            "ad_spend": float(ad_spend),
                            "conversions": float(conversions),
                        },
                    }
                )

        return {
            "provider": provider,
            "external_account_id": external_account_id,
            "rows": rows,
            "next_page_token": next_page_token,
            "api_version": "v1beta" if provider == "ga4" else "v17",
        }


DEFAULT_ADAPTER = SimulatedConnectorAdapter(page_size=12)


def validate_requested_scope(provider: str, scope: Optional[str]) -> str:
    if provider not in PROVIDER_MINIMUM_SCOPES:
        raise ConnectorError("UNSUPPORTED_PROVIDER", f"Unsupported connector provider: {provider}")
    required_min = PROVIDER_MINIMUM_SCOPES[provider]
    if not scope or not scope.strip():
        return required_min
    scopes = [s.strip() for s in scope.split() if s.strip()]
    if scopes != [required_min]:
        raise ConnectorError(
            "INVALID_OAUTH_SCOPE",
            f"OAuth scope must strictly equal minimum read-only scope '{required_min}'",
            status=400,
        )
    return required_min


def start_oauth_flow(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    *,
    client_id: str,
    provider: str,
    requested_scope: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_connectors")
    get_client(conn, ctx.agency_id, client_id)
    scope = validate_requested_scope(provider, requested_scope)

    state_token = generate_random_token(24)
    state_id = new_id("oas")
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    expires_at = (now_dt + timedelta(minutes=15)).isoformat()

    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO oauth_states (
                id, agency_id, client_id, user_id, provider, state_token_hash,
                scope, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                state_id,
                ctx.agency_id,
                client_id,
                ctx.user_id,
                provider,
                hash_token(state_token),
                scope,
                expires_at,
                now_dt.isoformat(),
            ),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="connector.oauth_started",
            resource_type="client",
            resource_id=client_id,
            metadata={"provider": provider, "scope": scope},
            ip_address=ip_address,
        )

    consent_url = (
        f"https://accounts.google.com/o/oauth2/v2/auth?"
        f"client_id=metricbrief-pilot&response_type=code&scope={scope}&state={state_token}"
    )
    return {
        "provider": provider,
        "scope": scope,
        "state": state_token,
        "expires_at": expires_at,
        "authorization_url": consent_url,
    }


def complete_oauth_callback(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    master_key: bytes,
    *,
    state_token: str,
    auth_code: str,
    external_account_id: str,
    external_account_name: str,
    granted_scope: Optional[str] = None,
    oauth_service: SimulatedOAuthService = DEFAULT_OAUTH_SERVICE,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_connectors")
    if not state_token:
        raise ConnectorError("MISSING_OAUTH_STATE", "OAuth state token is required", status=400)
    if not external_account_id.strip():
        raise ConnectorError("INVALID_ACCOUNT", "External property/account ID is required", status=400)

    state_row = conn.execute(
        """
        SELECT id, agency_id, client_id, user_id, provider, scope, expires_at, used_at
        FROM oauth_states
        WHERE state_token_hash = ? AND agency_id = ?
        """,
        (hash_token(state_token.strip()), ctx.agency_id),
    ).fetchone()
    if not state_row:
        raise ConnectorError("INVALID_OAUTH_STATE", "Invalid OAuth state or tenant mismatch", status=400)
    if state_row["used_at"] is not None:
        raise ConnectorError("REPLAYED_OAUTH_STATE", "OAuth state token has already been used", status=400)
    if datetime.fromisoformat(state_row["expires_at"]) < datetime.now(timezone.utc):
        raise ConnectorError("EXPIRED_OAUTH_STATE", "OAuth state token has expired", status=400)

    provider = state_row["provider"]
    final_scope = validate_requested_scope(provider, granted_scope or state_row["scope"])
    tokens = oauth_service.exchange_auth_code(provider, auth_code)

    existing = conn.execute(
        """
        SELECT id, token_version FROM data_connections
        WHERE agency_id = ? AND client_id = ? AND provider = ?
        """,
        (ctx.agency_id, state_row["client_id"], provider),
    ).fetchone()
    conn_id = existing["id"] if existing else new_id("con")
    new_version = (existing["token_version"] + 1) if existing else 1
    aad = f"agency:{ctx.agency_id}:conn:{conn_id}"
    enc_access = encrypt_secret(tokens["access_token"], master_key, aad=aad)
    enc_refresh = encrypt_secret(tokens["refresh_token"], master_key, aad=aad)

    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    token_expires_at = (now_dt + timedelta(seconds=tokens["expires_in"])).isoformat()

    with db_transaction(conn):
        updated = conn.execute(
            """
            UPDATE oauth_states
            SET used_at = ?
            WHERE id = ? AND used_at IS NULL
            """,
            (now_dt.isoformat(), state_row["id"]),
        ).rowcount
        if updated != 1:
            raise ConnectorError("REPLAYED_OAUTH_STATE", "OAuth state token already consumed", status=400)

        if existing:
            conn.execute(
                """
                UPDATE data_connections
                SET external_account_id = ?, external_account_name = ?, scope = ?,
                    encrypted_access_token = ?, encrypted_refresh_token = ?,
                    token_expires_at = ?, token_version = ?, status = 'connected',
                    health_message = 'OAuth connected', simulate_mode = 'normal',
                    updated_at = ?
                WHERE id = ? AND agency_id = ?
                """,
                (
                    external_account_id.strip(),
                    (external_account_name or external_account_id).strip(),
                    final_scope,
                    enc_access,
                    enc_refresh,
                    token_expires_at,
                    new_version,
                    now_dt.isoformat(),
                    conn_id,
                    ctx.agency_id,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO data_connections (
                    id, agency_id, client_id, provider, external_account_id, external_account_name,
                    scope, encrypted_access_token, encrypted_refresh_token, token_expires_at,
                    token_version, status, health_message, simulate_mode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'connected', 'OAuth connected', 'normal', ?, ?)
                """,
                (
                    conn_id,
                    ctx.agency_id,
                    state_row["client_id"],
                    provider,
                    external_account_id.strip(),
                    (external_account_name or external_account_id).strip(),
                    final_scope,
                    enc_access,
                    enc_refresh,
                    token_expires_at,
                    new_version,
                    now_dt.isoformat(),
                    now_dt.isoformat(),
                ),
            )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="connector.oauth_connected",
            resource_type="data_connection",
            resource_id=conn_id,
            metadata={
                "client_id": state_row["client_id"],
                "provider": provider,
                "external_account_id": external_account_id.strip(),
                "scope": final_scope,
            },
            ip_address=ip_address,
        )

    return get_connection(conn, ctx.agency_id, conn_id)


def get_connection(conn: sqlite3.Connection, agency_id: str, connection_id: str) -> dict:
    row = conn.execute(
        """
        SELECT id, agency_id, client_id, provider, external_account_id, external_account_name,
               scope, token_expires_at, token_version, status, health_message, simulate_mode,
               last_synced_at, created_at, updated_at
        FROM data_connections
        WHERE id = ? AND agency_id = ?
        """,
        (connection_id, agency_id),
    ).fetchone()
    if not row:
        raise ConnectorError("CONNECTION_NOT_FOUND", "Data connection not found", status=404)
    return dict(row)


def refresh_connection_token_atomic(
    conn: sqlite3.Connection,
    agency_id: str,
    connection_id: str,
    master_key: bytes,
    *,
    force_if_version: Optional[int] = None,
    oauth_service: SimulatedOAuthService = DEFAULT_OAUTH_SERVICE,
    actor_user_id: Optional[str] = None,
    actor_email: Optional[str] = None,
) -> dict:
    """
    Atomically refresh OAuth access/refresh tokens.
    Prevents concurrent refresh races via per-connection lock + optimistic token_version CAS.
    """
    lock = _get_connection_lock(connection_id)
    with lock:
        row = conn.execute(
            """
            SELECT id, agency_id, client_id, provider, encrypted_access_token,
                   encrypted_refresh_token, token_expires_at, token_version, status, simulate_mode
            FROM data_connections
            WHERE id = ? AND agency_id = ?
            """,
            (connection_id, agency_id),
        ).fetchone()
        if not row:
            raise ConnectorError("CONNECTION_NOT_FOUND", "Data connection not found", status=404)
        if row["status"] == "revoked" or row["simulate_mode"] == "revoked":
            raise ConnectorError(
                "TOKEN_REVOKED",
                "OAuth authorization has been revoked; manual reconnect is required",
                status=401,
            )

        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        expires_dt = datetime.fromisoformat(row["token_expires_at"])
        aad = f"agency:{agency_id}:conn:{connection_id}"

        # If a concurrent thread already bumped token_version (or token is not near expiry when not forced)
        should_refresh = False
        if force_if_version is not None:
            should_refresh = row["token_version"] == force_if_version
        else:
            should_refresh = expires_dt <= now_dt + timedelta(seconds=60)

        if not should_refresh:
            access_token = decrypt_secret(row["encrypted_access_token"], master_key, aad=aad)
            return {
                "connection_id": connection_id,
                "token_version": row["token_version"],
                "refreshed": False,
                "access_token": access_token,
                "token_expires_at": row["token_expires_at"],
            }

        refresh_tok = decrypt_secret(row["encrypted_refresh_token"], master_key, aad=aad)
        try:
            refreshed = oauth_service.refresh_token(connection_id, row["provider"], refresh_tok)
        except RevokedTokenException:
            with db_transaction(conn):
                conn.execute(
                    """
                    UPDATE data_connections
                    SET status = 'revoked', health_message = 'Refresh token revoked by provider', updated_at = ?
                    WHERE id = ? AND agency_id = ?
                    """,
                    (now_dt.isoformat(), connection_id, agency_id),
                )
            raise ConnectorError(
                "TOKEN_REVOKED",
                "Refresh token was revoked by Google; please reconnect OAuth",
                status=401,
            )

        new_version = row["token_version"] + 1
        new_expires = (now_dt + timedelta(seconds=refreshed["expires_in"])).isoformat()
        enc_access = encrypt_secret(refreshed["access_token"], master_key, aad=aad)
        enc_refresh = encrypt_secret(refreshed["refresh_token"], master_key, aad=aad)

        with db_transaction(conn):
            updated = conn.execute(
                """
                UPDATE data_connections
                SET encrypted_access_token = ?, encrypted_refresh_token = ?,
                    token_expires_at = ?, token_version = ?, updated_at = ?
                WHERE id = ? AND agency_id = ? AND token_version = ?
                """,
                (
                    enc_access,
                    enc_refresh,
                    new_expires,
                    new_version,
                    now_dt.isoformat(),
                    connection_id,
                    agency_id,
                    row["token_version"],
                ),
            ).rowcount
            if updated != 1:
                # Another writer beat us despite lock (e.g., separate process); re-read cleanly
                latest = conn.execute(
                    "SELECT encrypted_access_token, token_version, token_expires_at FROM data_connections WHERE id = ? AND agency_id = ?",
                    (connection_id, agency_id),
                ).fetchone()
                return {
                    "connection_id": connection_id,
                    "token_version": latest["token_version"],
                    "refreshed": False,
                    "access_token": decrypt_secret(latest["encrypted_access_token"], master_key, aad=aad),
                    "token_expires_at": latest["token_expires_at"],
                }
            record_audit_event(
                conn,
                agency_id=agency_id,
                actor_user_id=actor_user_id,
                actor_email=actor_email,
                action="connector.token_refreshed",
                resource_type="data_connection",
                resource_id=connection_id,
                metadata={"provider": row["provider"], "token_version": new_version},
            )

        return {
            "connection_id": connection_id,
            "token_version": new_version,
            "refreshed": True,
            "access_token": refreshed["access_token"],
            "token_expires_at": new_expires,
        }


def revoke_connection(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    master_key: bytes,
    connection_id: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_connectors")
    row = get_connection(conn, ctx.agency_id, connection_id)
    now = utc_now_iso()
    aad = f"agency:{ctx.agency_id}:conn:{connection_id}"
    rev_access = encrypt_secret("REVOKED", master_key, aad=aad)
    rev_refresh = encrypt_secret("REVOKED", master_key, aad=aad)
    with db_transaction(conn):
        conn.execute(
            """
            UPDATE data_connections
            SET status = 'revoked', simulate_mode = 'revoked',
                health_message = 'Disconnected and OAuth token revoked by operator',
                encrypted_access_token = ?, encrypted_refresh_token = ?,
                token_version = token_version + 1, updated_at = ?
            WHERE id = ? AND agency_id = ?
            """,
            (rev_access, rev_refresh, now, connection_id, ctx.agency_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="connector.revoked",
            resource_type="data_connection",
            resource_id=connection_id,
            metadata={"provider": row["provider"], "client_id": row["client_id"]},
            ip_address=ip_address,
        )
    return get_connection(conn, ctx.agency_id, connection_id)


def update_connection_simulation(
    conn: sqlite3.Connection,
    ctx: AuthContext,
    connection_id: str,
    simulate_mode: str,
    ip_address: Optional[str] = None,
) -> dict:
    require_permission(ctx, "manage_connectors")
    if simulate_mode not in ("normal", "stale", "quota_error", "revoked", "partial"):
        raise ConnectorError("INVALID_SIM_MODE", "Invalid simulation mode")
    conn_row = get_connection(conn, ctx.agency_id, connection_id)
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    status_map = {
        "normal": ("connected", "Healthy"),
        "partial": ("connected", "Partial daily coverage detected on last sync"),
        "stale": ("stale", "Sync data exceeds freshness SLA"),
        "quota_error": ("quota_error", "API quota exhausted (429 RESOURCE_EXHAUSTED)"),
        "revoked": ("revoked", "OAuth authorization revoked (invalid_grant)"),
    }
    new_status, msg = status_map[simulate_mode]
    last_synced = conn_row["last_synced_at"]
    if simulate_mode == "stale":
        last_synced = (now_dt - timedelta(days=5)).isoformat()
    elif simulate_mode == "normal" and not last_synced:
        last_synced = now_dt.isoformat()

    with db_transaction(conn):
        conn.execute(
            """
            UPDATE data_connections
            SET simulate_mode = ?, status = ?, health_message = ?,
                last_synced_at = ?, updated_at = ?
            WHERE id = ? AND agency_id = ?
            """,
            (simulate_mode, new_status, msg, last_synced, now_dt.isoformat(), connection_id, ctx.agency_id),
        )
        record_audit_event(
            conn,
            agency_id=ctx.agency_id,
            actor_user_id=ctx.user_id,
            actor_email=ctx.email,
            action="connector.simulation_mode_set",
            resource_type="data_connection",
            resource_id=connection_id,
            metadata={"simulate_mode": simulate_mode, "status": new_status},
            ip_address=ip_address,
        )
    return get_connection(conn, ctx.agency_id, connection_id)


def sync_connection(
    conn: sqlite3.Connection,
    *,
    agency_id: str,
    connection_id: str,
    master_key: bytes,
    window_start: date,
    window_end: date,
    adapter: SimulatedConnectorAdapter = DEFAULT_ADAPTER,
    oauth_service: SimulatedOAuthService = DEFAULT_OAUTH_SERVICE,
    actor_user_id: Optional[str] = None,
    actor_email: Optional[str] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_retries: int = 3,
    ip_address: Optional[str] = None,
) -> dict:
    """Pull bounded window metrics with pagination, quota backoff, and normalized provenance."""
    conn_row = get_connection(conn, agency_id, connection_id)
    client = get_client(conn, agency_id, conn_row["client_id"])
    tz_name = client["settings"]["timezone"]
    currency = client["settings"]["currency"]
    provider = conn_row["provider"]

    sync_run_id = new_id("syn")
    started_at = utc_now_iso()
    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO sync_runs (
                id, agency_id, client_id, connection_id, provider,
                window_start, window_end, status, started_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)
            """,
            (
                sync_run_id,
                agency_id,
                client["id"],
                connection_id,
                provider,
                window_start.isoformat(),
                window_end.isoformat(),
                started_at,
            ),
        )

    # Ensure fresh OAuth token before calling adapter
    try:
        refresh_connection_token_atomic(
            conn,
            agency_id,
            connection_id,
            master_key,
            oauth_service=oauth_service,
            actor_user_id=actor_user_id,
            actor_email=actor_email,
        )
    except ConnectorError as exc:
        finished = utc_now_iso()
        with db_transaction(conn):
            conn.execute(
                """
                UPDATE sync_runs
                SET status = 'failed', finished_at = ?, error_code = ?, error_message = ?
                WHERE id = ?
                """,
                (finished, exc.code, exc.message, sync_run_id),
            )
            conn.execute(
                """
                INSERT INTO connector_errors (
                    id, agency_id, client_id, connection_id, sync_run_id,
                    error_code, message, retryable, occurred_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (new_id("cerr"), agency_id, client["id"], connection_id, sync_run_id, exc.code, exc.message, finished),
            )
        return {
            "sync_run_id": sync_run_id,
            "status": "failed",
            "error_code": exc.code,
            "error_message": exc.message,
            "rows_fetched": 0,
            "pages_fetched": 0,
        }

    # If simulate_mode is stale, keep stale status without updating last_synced_at
    if conn_row["simulate_mode"] == "stale":
        finished = utc_now_iso()
        with db_transaction(conn):
            conn.execute(
                """
                UPDATE sync_runs
                SET status = 'failed', finished_at = ?, error_code = 'STALE_UPSTREAM',
                    error_message = 'Upstream property export delayed beyond freshness SLA'
                WHERE id = ?
                """,
                (finished, sync_run_id),
            )
            conn.execute(
                """
                UPDATE data_connections
                SET status = 'stale', health_message = 'Upstream property export delayed', updated_at = ?
                WHERE id = ? AND agency_id = ?
                """,
                (finished, connection_id, agency_id),
            )
        return {
            "sync_run_id": sync_run_id,
            "status": "failed",
            "error_code": "STALE_UPSTREAM",
            "error_message": "Upstream property export delayed beyond freshness SLA",
            "rows_fetched": 0,
            "pages_fetched": 0,
        }

    collected_rows: list[dict] = []
    pages_fetched = 0
    page_index = 0
    last_cursor = None
    backoff = 0.05

    while True:
        attempt = 0
        page_payload = None
        while attempt < max_retries:
            attempt += 1
            try:
                page_payload = adapter.fetch_page(
                    provider=provider,
                    external_account_id=conn_row["external_account_id"],
                    client_id=client["id"],
                    currency=currency,
                    window_start=window_start,
                    window_end=window_end,
                    page_index=page_index,
                    simulate_mode=conn_row["simulate_mode"],
                    attempt=attempt,
                )
                break
            except RateLimitException as exc:
                if attempt >= max_retries:
                    finished = utc_now_iso()
                    with db_transaction(conn):
                        conn.execute(
                            """
                            UPDATE sync_runs
                            SET status = 'rate_limited', pages_fetched = ?, rows_fetched = ?,
                                finished_at = ?, error_code = 'RESOURCE_EXHAUSTED', error_message = ?
                            WHERE id = ?
                            """,
                            (pages_fetched, len(collected_rows), finished, str(exc), sync_run_id),
                        )
                        conn.execute(
                            """
                            UPDATE data_connections
                            SET status = 'quota_error', health_message = ?, updated_at = ?
                            WHERE id = ? AND agency_id = ?
                            """,
                            (str(exc), finished, connection_id, agency_id),
                        )
                        conn.execute(
                            """
                            INSERT INTO connector_errors (
                                id, agency_id, client_id, connection_id, sync_run_id,
                                error_code, message, retryable, occurred_at
                            ) VALUES (?, ?, ?, ?, ?, 'RESOURCE_EXHAUSTED', ?, 1, ?)
                            """,
                            (new_id("cerr"), agency_id, client["id"], connection_id, sync_run_id, str(exc), finished),
                        )
                    return {
                        "sync_run_id": sync_run_id,
                        "status": "rate_limited",
                        "error_code": "RESOURCE_EXHAUSTED",
                        "error_message": str(exc),
                        "rows_fetched": len(collected_rows),
                        "pages_fetched": pages_fetched,
                    }
                sleep_fn(backoff)
                backoff *= 2
            except (AdapterTimeoutException, RevokedTokenException) as exc:
                is_revoked = isinstance(exc, RevokedTokenException)
                err_code = "TOKEN_REVOKED" if is_revoked else "TIMEOUT"
                new_status = "revoked" if is_revoked else "stale"
                finished = utc_now_iso()
                with db_transaction(conn):
                    conn.execute(
                        """
                        UPDATE sync_runs
                        SET status = 'failed', pages_fetched = ?, rows_fetched = ?,
                            finished_at = ?, error_code = ?, error_message = ?
                        WHERE id = ?
                        """,
                        (pages_fetched, len(collected_rows), finished, err_code, str(exc), sync_run_id),
                    )
                    conn.execute(
                        """
                        UPDATE data_connections
                        SET status = ?, health_message = ?, updated_at = ?
                        WHERE id = ? AND agency_id = ?
                        """,
                        (new_status, str(exc), finished, connection_id, agency_id),
                    )
                    conn.execute(
                        """
                        INSERT INTO connector_errors (
                            id, agency_id, client_id, connection_id, sync_run_id,
                            error_code, message, retryable, occurred_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id("cerr"),
                            agency_id,
                            client["id"],
                            connection_id,
                            sync_run_id,
                            err_code,
                            str(exc),
                            0 if is_revoked else 1,
                            finished,
                        ),
                    )
                return {
                    "sync_run_id": sync_run_id,
                    "status": "failed",
                    "error_code": err_code,
                    "error_message": str(exc),
                    "rows_fetched": len(collected_rows),
                    "pages_fetched": pages_fetched,
                }

        pages_fetched += 1
        collected_rows.extend(page_payload["rows"])
        last_cursor = page_payload.get("next_page_token")
        if not last_cursor:
            break
        page_index += 1

    # Persist normalized observations
    finished = utc_now_iso()
    expected_days = (window_end - window_start).days + 1
    observed_days = {r["date"] for r in collected_rows}
    is_partial = len(observed_days) < expected_days
    run_status = "partial" if is_partial else "success"
    health_msg = (
        f"Partial sync: {len(observed_days)}/{expected_days} days received"
        if is_partial
        else f"Synced {len(observed_days)} days cleanly"
    )
    provenance_ref = f"{provider}:{connection_id}:sync:{sync_run_id}"

    with db_transaction(conn):
        for r in collected_rows:
            for metric_key, value_num in r["metrics"].items():
                conn.execute(
                    """
                    INSERT INTO metric_observations (
                        id, agency_id, client_id, source_provider, connection_id, csv_import_id,
                        obs_date, dimension_type, dimension_value, metric_key,
                        value_num, currency, timezone, provenance_ref, created_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(agency_id, client_id, source_provider, obs_date, dimension_type, dimension_value, metric_key)
                    DO UPDATE SET
                        value_num = excluded.value_num,
                        currency = excluded.currency,
                        timezone = excluded.timezone,
                        provenance_ref = excluded.provenance_ref,
                        connection_id = excluded.connection_id
                    """,
                    (
                        new_id("obs"),
                        agency_id,
                        client["id"],
                        provider,
                        connection_id,
                        r["date"],
                        r["dimension_type"],
                        r["dimension_value"],
                        metric_key,
                        float(value_num),
                        r["currency"],
                        tz_name,
                        provenance_ref,
                        finished,
                    ),
                )
        conn.execute(
            """
            UPDATE sync_runs
            SET status = ?, rows_fetched = ?, pages_fetched = ?, cursor_token = ?, finished_at = ?
            WHERE id = ?
            """,
            (run_status, len(collected_rows), pages_fetched, last_cursor, finished, sync_run_id),
        )
        conn.execute(
            """
            INSERT INTO sync_cursors (id, agency_id, connection_id, stream_name, cursor_value, last_window_end, updated_at)
            VALUES (?, ?, ?, 'daily_metrics', ?, ?, ?)
            ON CONFLICT(connection_id, stream_name) DO UPDATE SET
                cursor_value = excluded.cursor_value,
                last_window_end = excluded.last_window_end,
                updated_at = excluded.updated_at
            """,
            (new_id("cur"), agency_id, connection_id, last_cursor or "EOF", window_end.isoformat(), finished),
        )
        conn.execute(
            """
            UPDATE data_connections
            SET status = 'connected', health_message = ?, last_synced_at = ?, updated_at = ?
            WHERE id = ? AND agency_id = ?
            """,
            (health_msg, finished, finished, connection_id, agency_id),
        )
        conn.execute(
            """
            UPDATE connector_errors
            SET resolved_at = ?
            WHERE connection_id = ? AND agency_id = ? AND resolved_at IS NULL
            """,
            (finished, connection_id, agency_id),
        )
        record_audit_event(
            conn,
            agency_id=agency_id,
            actor_user_id=actor_user_id,
            actor_email=actor_email,
            action="connector.synced",
            resource_type="data_connection",
            resource_id=connection_id,
            metadata={
                "provider": provider,
                "status": run_status,
                "rows_fetched": len(collected_rows),
                "pages_fetched": pages_fetched,
                "window": f"{window_start.isoformat()}..{window_end.isoformat()}",
            },
            ip_address=ip_address,
        )

    return {
        "sync_run_id": sync_run_id,
        "status": run_status,
        "rows_fetched": len(collected_rows),
        "pages_fetched": pages_fetched,
        "observed_days": len(observed_days),
        "expected_days": expected_days,
        "health_message": health_msg,
    }


def list_sync_history(conn: sqlite3.Connection, agency_id: str, client_id: str) -> dict:
    runs = conn.execute(
        """
        SELECT id, connection_id, provider, window_start, window_end, status,
               rows_fetched, pages_fetched, started_at, finished_at, error_code, error_message
        FROM sync_runs
        WHERE agency_id = ? AND client_id = ?
        ORDER BY started_at DESC
        LIMIT 25
        """,
        (agency_id, client_id),
    ).fetchall()
    errors = conn.execute(
        """
        SELECT id, connection_id, sync_run_id, error_code, message, retryable, occurred_at, resolved_at
        FROM connector_errors
        WHERE agency_id = ? AND client_id = ?
        ORDER BY occurred_at DESC
        LIMIT 25
        """,
        (agency_id, client_id),
    ).fetchall()
    return {
        "sync_runs": [dict(r) for r in runs],
        "connector_errors": [dict(e) for e in errors],
    }
