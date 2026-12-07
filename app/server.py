"""HTTP server, API routing, security headers, CSRF enforcement, and static/public routes."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import sqlite3
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from app.agency_clients import (
    DomainError,
    create_client,
    get_agency_profile,
    get_client,
    list_clients,
    list_report_templates,
    update_agency_branding,
    update_client_settings,
)
from app.audit import list_audit_events, record_audit_event
from app.auth import (
    AuthContext,
    AuthError,
    authenticate_user,
    confirm_mfa,
    get_auth_context,
    invite_agency_user,
    list_agency_users,
    logout_session,
    register_agency_owner,
    require_permission,
    setup_mfa,
    update_user_role,
    verify_pending_mfa,
    verify_user_email,
)
from app.backup import (
    create_encrypted_backup,
    delete_client_data,
    export_client_data,
    list_backups,
)
from app.config import AppConfig, load_config
from app.connectors import (
    complete_oauth_callback,
    list_sync_history,
    refresh_connection_token_atomic,
    revoke_connection,
    start_oauth_flow,
    sync_connection,
    update_connection_simulation,
)
from app.crypto import load_or_create_master_key
from app.csv_importer import (
    commit_csv_import,
    generate_sample_csv_template,
    get_csv_import_detail,
    list_csv_imports,
    purge_raw_csv,
    stage_csv_preview,
)
from app.db import connect_db, db_transaction, init_database
from app.delivery import (
    create_share_link,
    deliver_report_version,
    resolve_share_link,
    revoke_share_link,
)
from app.metrics import calculate_client_metrics
from app.narratives import generate_narratives
from app.report_renderer import render_report_html
from app.reports import (
    acknowledge_report_warnings,
    edit_executive_summary,
    generate_report_version,
    get_report_detail,
    list_reports,
    read_report_artifact,
    transition_report_status,
)
from app.scheduler import BackgroundSchedulerThread, run_due_schedules
from app.seed import seed_database
from app.validation import validate_reporting_data

SESSION_COOKIE_NAME = "mb_session"
MAX_BODY_BYTES = 6 * 1024 * 1024


class ApiBadRequest(DomainError):
    pass


class MetricBriefApplication:
    def __init__(self, config: AppConfig, master_key: bytes):
        self.config = config
        self.master_key = master_key

    def open_db(self) -> sqlite3.Connection:
        return connect_db(self.config.db_path)


def _get_dashboard_data(conn: sqlite3.Connection, agency_id: str) -> dict:
    agency = get_agency_profile(conn, agency_id)
    clients = list_clients(conn, agency_id)
    reports = list_reports(conn, agency_id)

    connector_health = {"connected": 0, "stale": 0, "quota_error": 0, "revoked": 0, "disconnected": 0}
    alerts = []
    upcoming_schedules = []

    for c in clients:
        for dc in c["connections"]:
            st = dc["status"]
            connector_health[st] = connector_health.get(st, 0) + 1
            if st != "connected":
                alerts.append(
                    {
                        "client_id": c["id"],
                        "client_name": c["name"],
                        "connection_id": dc["id"],
                        "provider": dc["provider"],
                        "status": st,
                        "message": dc["health_message"],
                    }
                )
        s = c["settings"]
        if s.get("schedule_enabled"):
            upcoming_schedules.append(
                {
                    "client_id": c["id"],
                    "client_name": c["name"],
                    "frequency": s["frequency"],
                    "timezone": s["timezone"],
                    "next_run_at": s["next_run_at"],
                    "require_approval": s["require_approval"],
                }
            )
    upcoming_schedules.sort(key=lambda x: x["next_run_at"] or "9999")

    recent_blocked = [
        dict(r)
        for r in conn.execute(
            """
            SELECT dj.id, dj.report_id, dj.report_version_id, dj.status, dj.failure_reason,
                   dj.executed_at, r.title AS report_title, c.name AS client_name
            FROM delivery_jobs dj
            JOIN reports r ON r.id = dj.report_id AND r.agency_id = dj.agency_id
            JOIN clients c ON c.id = r.client_id AND c.agency_id = r.agency_id
            WHERE dj.agency_id = ? AND dj.status IN ('blocked', 'failed')
            ORDER BY dj.created_at DESC
            LIMIT 10
            """,
            (agency_id,),
        ).fetchall()
    ]

    status_counts = {"draft": 0, "reviewed": 0, "approved": 0, "sent": 0, "failed": 0}
    for rep in reports:
        status_counts[rep["status"]] = status_counts.get(rep["status"], 0) + 1

    return {
        "agency": agency,
        "summary": {
            "active_clients": sum(1 for c in clients if c["status"] == "active"),
            "total_clients": len(clients),
            "reports_total": len(reports),
            "reports_sent": status_counts["sent"],
            "reports_pending_approval": status_counts["draft"] + status_counts["reviewed"],
            "connector_health": connector_health,
        },
        "alerts": alerts,
        "upcoming_schedules": upcoming_schedules,
        "blocked_or_failed_deliveries": recent_blocked,
        "recent_reports": reports[:12],
    }


def _render_shared_error_page(title: str, detail: str) -> bytes:
    import html
    t = html.escape(title)
    d = html.escape(detail)
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{t} — MetricBrief</title>
<style>body{{font-family:system-ui,sans-serif;background:#F1F5F9;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;}}
.card{{background:#fff;padding:32px;border-radius:12px;max-width:460px;box-shadow:0 8px 24px rgba(15,23,42,0.08);}}
h1{{margin-top:0;font-size:20px;color:#0F172A;}}p{{color:#475569;}}</style></head>
<body><div class="card"><h1>{t}</h1><p>{d}</p></div></body></html>"""
    return doc.encode("utf-8")


class MetricBriefRequestHandler(BaseHTTPRequestHandler):
    server_version = "MetricBrief/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy default stderr logging or keep concise without tokens/PII
        return

    @property
    def app(self) -> MetricBriefApplication:
        return self.server.app  # type: ignore[attr-defined]

    def _client_ip(self) -> str:
        return self.client_address[0] if self.client_address else "127.0.0.1"

    def _apply_security_headers(self, *, is_api_or_private: bool = True, allow_sameorigin_frame: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if allow_sameorigin_frame else "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        frame_ancestors = "'self'" if allow_sameorigin_frame else "'none'"
        self.send_header(
            "Content-Security-Policy",
            f"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors {frame_ancestors}",
        )
        if is_api_or_private:
            self.send_header("Cache-Control", "no-store")

    def _send_json(self, status: int, payload: Any, extra_headers: Optional[dict[str, str]] = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._apply_security_headers(is_api_or_private=True)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        is_private: bool = True,
        allow_sameorigin_frame: bool = False,
        attachment_filename: Optional[str] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if attachment_filename:
            safe_name = attachment_filename.replace('"', "")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self._apply_security_headers(is_api_or_private=is_private, allow_sameorigin_frame=allow_sameorigin_frame)
        self.end_headers()
        self.wfile.write(body)

    def _read_body_bytes(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        try:
            length = int(raw_len)
        except ValueError:
            raise ApiBadRequest("INVALID_CONTENT_LENGTH", "Invalid Content-Length header", status=400)
        if length < 0 or length > MAX_BODY_BYTES:
            raise ApiBadRequest("PAYLOAD_TOO_LARGE", "Request body exceeds limit", status=413)
        return self.rfile.read(length) if length > 0 else b""

    def _read_json_body(self) -> dict:
        raw = self._read_body_bytes()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ApiBadRequest("INVALID_JSON", "Request body must be valid JSON", status=400)
        if not isinstance(data, dict):
            raise ApiBadRequest("INVALID_JSON", "JSON payload must be an object", status=400)
        return data

    def _get_session_cookie(self) -> Optional[str]:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return None
        jar = cookies.SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return None
        morsel = jar.get(SESSION_COOKIE_NAME)
        return morsel.value if morsel else None

    def _format_session_cookie(self, token: str, max_age: Optional[int] = None) -> str:
        parts = [f"{SESSION_COOKIE_NAME}={token}", "Path=/", "HttpOnly", "SameSite=Lax"]
        if max_age is not None:
            parts.append(f"Max-Age={max_age}")
        if self.app.config.secure_cookies or self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            parts.append("Secure")
        return "; ".join(parts)

    def _require_auth(self, conn: sqlite3.Connection, *, require_csrf: bool = False, allow_pending_mfa: bool = False) -> AuthContext:
        ctx = get_auth_context(conn, self._get_session_cookie(), allow_pending_mfa=allow_pending_mfa)
        if require_csrf:
            sent_csrf = self.headers.get("X-CSRF-Token", "")
            import hmac
            if not sent_csrf or not hmac.compare_digest(sent_csrf, ctx.csrf_token):
                raise AuthError("CSRF_INVALID", "Missing or invalid X-CSRF-Token header", status=403)
        return ctx

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        qs = parse_qs(parsed.query)

        try:
            # Static assets and landing page
            if method == "GET" and path == "/":
                html_path = self.app.config.static_dir / "index.html"
                return self._send_bytes(200, "text/html; charset=utf-8", html_path.read_bytes(), is_private=False)

            if method == "GET" and path.startswith("/static/"):
                rel = path[len("/static/"):]
                static_root = self.app.config.static_dir.resolve()
                target = (static_root / rel).resolve()
                if not str(target).startswith(str(static_root)) or not target.is_file():
                    return self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "Asset not found"}})
                ctype, _ = mimetypes.guess_type(str(target))
                return self._send_bytes(200, ctype or "application/octet-stream", target.read_bytes(), is_private=False)

            if method == "GET" and path == "/health":
                return self._send_json(200, {"ok": True, "service": "metricbrief"})

            conn = self.app.open_db()
            try:
                return self._route_with_db(conn, method, path, qs)
            finally:
                conn.close()

        except (AuthError, DomainError) as exc:
            return self._send_json(exc.status, {"error": {"code": exc.code, "message": exc.message}})
        except Exception as exc:
            return self._send_json(500, {"error": {"code": "INTERNAL_ERROR", "message": str(exc)}})

    def _route_with_db(self, conn: sqlite3.Connection, method: str, path: str, qs: dict) -> None:
        parts = [p for p in path.strip("/").split("/") if p]
        ip = self._client_ip()

        # Public share links (/shared/<token> and /shared/<token>/pdf)
        if parts and parts[0] == "shared" and method == "GET":
            if len(parts) not in (2, 3) or (len(parts) == 3 and parts[2] != "pdf"):
                return self._send_bytes(404, "text/html; charset=utf-8", _render_shared_error_page("Not Found", "Invalid report link."))
            token = parts[1]
            try:
                link_info = resolve_share_link(conn, token)
            except DomainError as exc:
                return self._send_bytes(
                    exc.status,
                    "text/html; charset=utf-8",
                    _render_shared_error_page("Report Link Unavailable", exc.message),
                )
            if len(parts) == 3:
                pdf_bytes, fname = read_report_artifact(
                    conn,
                    self.app.config,
                    link_info["agency_id"],
                    link_info["report_id"],
                    link_info["report_version_id"],
                    "pdf",
                )
                return self._send_bytes(200, "application/pdf", pdf_bytes, is_private=True, attachment_filename=fname)

            detail = get_report_detail(conn, link_info["agency_id"], link_info["report_id"], link_info["report_version_id"])
            rep = detail["report"]
            ver = detail["version"]
            win = {
                "period_start": rep["period_start"],
                "period_end": rep["period_end"],
                "period_days": (date.fromisoformat(rep["period_end"]) - date.fromisoformat(rep["period_start"])).days + 1,
                "prev_period_start": rep["prev_period_start"],
                "prev_period_end": rep["prev_period_end"],
                "comparison_mode": rep["comparison_mode"],
                "timezone": rep["timezone"],
            }
            html_doc = render_report_html(
                agency=detail["agency"],
                client=detail["client"],
                report_meta={
                    "report_id": rep["id"],
                    "version_id": ver["id"],
                    "version_number": ver["version_number"],
                    "title": rep["title"],
                    "status": ver["status"],
                    "validation_status": ver["validation_status"],
                },
                metrics_payload={
                    "windows": win,
                    "currency": rep["currency"],
                    "sources_used": ver["sources_used"],
                    "metrics": detail["metrics"],
                    "by_source": detail["by_source"],
                },
                validation_payload={
                    "validation_status": ver["validation_status"],
                    "issues": ver["validation_issues"],
                    "freshness_by_source": ver["data_freshness"],
                },
                narratives=detail["narratives"],
                executive_summary=ver["executive_summary"],
                pdf_download_url=f"/shared/{token}/pdf",
            )
            return self._send_bytes(200, "text/html; charset=utf-8", html_doc.encode("utf-8"), is_private=True)

        # All remaining endpoints start with /api/...
        if not parts or parts[0] != "api":
            return self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "Endpoint not found"}})

        # ---- Auth endpoints ----
        if parts == ["api", "auth", "register"] and method == "POST":
            body = self._read_json_body()
            res = register_agency_owner(
                conn,
                self.app.config,
                agency_name=body.get("agency_name", ""),
                owner_name=body.get("full_name", ""),
                email=body.get("email", ""),
                password=body.get("password", ""),
                default_timezone=body.get("default_timezone", "UTC"),
                default_currency=body.get("default_currency", "USD"),
                ip_address=ip,
            )
            return self._send_json(201, res)

        if parts == ["api", "auth", "verify-email"] and method == "POST":
            body = self._read_json_body()
            res = verify_user_email(conn, body.get("token", ""), ip_address=ip)
            return self._send_json(200, res)

        if parts == ["api", "auth", "login"] and method == "POST":
            body = self._read_json_body()
            res = authenticate_user(
                conn,
                self.app.config,
                self.app.master_key,
                email=body.get("email", ""),
                password=body.get("password", ""),
                mfa_code=body.get("mfa_code"),
                ip_address=ip,
                user_agent=self.headers.get("User-Agent"),
            )
            cookie_hdr = self._format_session_cookie(
                res["session_token"], max_age=self.app.config.session_ttl_hours * 3600
            )
            payload = {k: v for k, v in res.items() if k != "session_token"}
            return self._send_json(200, payload, extra_headers={"Set-Cookie": cookie_hdr})

        if parts == ["api", "auth", "mfa", "verify"] and method == "POST":
            ctx = self._require_auth(conn, require_csrf=True, allow_pending_mfa=True)
            body = self._read_json_body()
            res = verify_pending_mfa(conn, ctx, self.app.master_key, body.get("code", ""), ip_address=ip)
            return self._send_json(200, res)

        if parts == ["api", "auth", "logout"] and method == "POST":
            ctx = self._require_auth(conn, require_csrf=True, allow_pending_mfa=True)
            logout_session(conn, ctx, ip_address=ip)
            expired_cookie = self._format_session_cookie("", max_age=0)
            return self._send_json(200, {"logged_out": True}, extra_headers={"Set-Cookie": expired_cookie})

        if parts == ["api", "auth", "me"] and method == "GET":
            ctx = self._require_auth(conn, require_csrf=False)
            agency = get_agency_profile(conn, ctx.agency_id)
            return self._send_json(
                200,
                {
                    "user": {
                        "id": ctx.user_id,
                        "email": ctx.email,
                        "full_name": ctx.full_name,
                        "agency_id": ctx.agency_id,
                        "agency_name": ctx.agency_name,
                        "agency_slug": ctx.agency_slug,
                        "role": ctx.role,
                        "mfa_enabled": ctx.mfa_enabled,
                        "permissions": sorted(ctx.permissions),
                    },
                    "agency": agency,
                    "csrf_token": ctx.csrf_token,
                },
            )

        if parts == ["api", "auth", "mfa", "setup"] and method == "POST":
            ctx = self._require_auth(conn, require_csrf=True)
            return self._send_json(200, setup_mfa(conn, ctx, self.app.master_key))

        if parts == ["api", "auth", "mfa", "confirm"] and method == "POST":
            ctx = self._require_auth(conn, require_csrf=True)
            body = self._read_json_body()
            return self._send_json(200, confirm_mfa(conn, ctx, self.app.master_key, body.get("code", ""), ip_address=ip))

        # All other /api routes require full authenticated session (+ CSRF for mutations)
        is_mutation = method in ("POST", "PUT", "PATCH", "DELETE")
        ctx = self._require_auth(conn, require_csrf=is_mutation)

        # ---- Dashboard & Catalogue ----
        if parts == ["api", "dashboard"] and method == "GET":
            require_permission(ctx, "view_dashboard")
            return self._send_json(200, _get_dashboard_data(conn, ctx.agency_id))

        if parts == ["api", "metric-definitions"] and method == "GET":
            rows = [dict(r) for r in conn.execute("SELECT * FROM metric_definitions").fetchall()]
            for r in rows:
                r["source_providers"] = json.loads(r.pop("source_providers_json") or "[]")
            return self._send_json(200, {"metrics": rows})

        if parts == ["api", "csv", "template"] and method == "GET":
            agency = get_agency_profile(conn, ctx.agency_id)
            csv_txt = generate_sample_csv_template(agency["default_currency"])
            return self._send_bytes(
                200,
                "text/csv; charset=utf-8",
                csv_txt.encode("utf-8"),
                is_private=True,
                attachment_filename="metricbrief_sample_template.csv",
            )

        # ---- Agency Branding, Team, Audit, Backups ----
        if parts == ["api", "agency"] and method == "GET":
            return self._send_json(
                200,
                {
                    "agency": get_agency_profile(conn, ctx.agency_id),
                    "templates": list_report_templates(conn, ctx.agency_id),
                },
            )

        if parts == ["api", "agency", "branding"] and method == "PUT":
            body = self._read_json_body()
            updated = update_agency_branding(conn, ctx, body, ip_address=ip)
            return self._send_json(200, {"agency": updated})

        if parts == ["api", "agency", "users"] and method == "GET":
            return self._send_json(200, {"users": list_agency_users(conn, ctx)})

        if parts == ["api", "agency", "users"] and method == "POST":
            body = self._read_json_body()
            user = invite_agency_user(
                conn,
                self.app.config,
                ctx,
                email=body.get("email", ""),
                full_name=body.get("full_name", ""),
                role=body.get("role", "viewer"),
                password=body.get("password", ""),
                ip_address=ip,
            )
            return self._send_json(201, {"user": user})

        if len(parts) == 5 and parts[:3] == ["api", "agency", "users"] and parts[4] == "role" and method == "PATCH":
            body = self._read_json_body()
            res = update_user_role(conn, ctx, target_user_id=parts[3], new_role=body.get("role", ""), ip_address=ip)
            return self._send_json(200, res)

        if parts == ["api", "audit-events"] and method == "GET":
            require_permission(ctx, "view_audit")
            action_f = (qs.get("action") or [""])[0]
            limit = min(200, max(1, int((qs.get("limit") or ["100"])[0])))
            return self._send_json(200, {"events": list_audit_events(conn, ctx.agency_id, limit=limit, action_filter=action_f)})

        if parts == ["api", "backups"] and method == "GET":
            return self._send_json(200, {"backups": list_backups(self.app.config, ctx)})

        if parts == ["api", "backups"] and method == "POST":
            res = create_encrypted_backup(conn, self.app.config, ctx, self.app.master_key, ip_address=ip)
            return self._send_json(201, res)

        # ---- Clients & Sub-resources ----
        if parts == ["api", "clients"] and method == "GET":
            require_permission(ctx, "view_clients")
            return self._send_json(200, {"clients": list_clients(conn, ctx.agency_id)})

        if parts == ["api", "clients"] and method == "POST":
            body = self._read_json_body()
            created = create_client(conn, ctx, body, ip_address=ip)
            return self._send_json(201, {"client": created})

        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "clients":
            client_id = parts[2]
            if len(parts) == 3 and method == "GET":
                require_permission(ctx, "view_clients")
                client = get_client(conn, ctx.agency_id, client_id)
                return self._send_json(
                    200,
                    {
                        "client": client,
                        "sync_history": list_sync_history(conn, ctx.agency_id, client_id),
                        "csv_imports": list_csv_imports(conn, ctx.agency_id, client_id),
                        "reports": list_reports(conn, ctx.agency_id, client_id=client_id),
                    },
                )

            if len(parts) == 3 and method == "PUT":
                body = self._read_json_body()
                updated = update_client_settings(conn, ctx, client_id, body, ip_address=ip)
                return self._send_json(200, {"client": updated})

            if len(parts) == 3 and method == "DELETE":
                res = delete_client_data(conn, self.app.config, ctx, client_id, ip_address=ip)
                return self._send_json(200, res)

            if parts[3:] == ["export"] and method == "GET":
                return self._send_json(200, export_client_data(conn, ctx, client_id, ip_address=ip))

            # OAuth endpoints
            if parts[3:] == ["oauth", "start"] and method == "POST":
                body = self._read_json_body()
                res = start_oauth_flow(
                    conn,
                    ctx,
                    client_id=client_id,
                    provider=body.get("provider", ""),
                    requested_scope=body.get("scope"),
                    ip_address=ip,
                )
                return self._send_json(200, res)

            if parts[3:] == ["oauth", "callback"] and method == "POST":
                body = self._read_json_body()
                res = complete_oauth_callback(
                    conn,
                    ctx,
                    self.app.master_key,
                    state_token=body.get("state", ""),
                    auth_code=body.get("code", "demo_auth_code"),
                    external_account_id=body.get("external_account_id", ""),
                    external_account_name=body.get("external_account_name", ""),
                    granted_scope=body.get("scope"),
                    ip_address=ip,
                )
                return self._send_json(200, {"connection": res})

            # Connection actions
            if len(parts) == 6 and parts[3] == "connections" and method == "POST":
                conn_id = parts[4]
                action = parts[5]
                # Ensure connection belongs to this client & agency
                c_row = conn.execute(
                    "SELECT id FROM data_connections WHERE id = ? AND client_id = ? AND agency_id = ?",
                    (conn_id, client_id, ctx.agency_id),
                ).fetchone()
                if not c_row:
                    raise DomainError("CONNECTION_NOT_FOUND", "Connection not found for client", status=404)

                if action == "sync":
                    require_permission(ctx, "sync_connectors")
                    body = self._read_json_body()
                    today = date.today()
                    end_s = body.get("window_end") or (today - timedelta(days=1)).isoformat()
                    start_s = body.get("window_start") or (date.fromisoformat(end_s) - timedelta(days=29)).isoformat()
                    res = sync_connection(
                        conn,
                        agency_id=ctx.agency_id,
                        connection_id=conn_id,
                        master_key=self.app.master_key,
                        window_start=date.fromisoformat(start_s),
                        window_end=date.fromisoformat(end_s),
                        actor_user_id=ctx.user_id,
                        actor_email=ctx.email,
                        sleep_fn=lambda _: None,
                        ip_address=ip,
                    )
                    return self._send_json(200, res)

                if action == "refresh":
                    require_permission(ctx, "manage_connectors")
                    res = refresh_connection_token_atomic(
                        conn,
                        ctx.agency_id,
                        conn_id,
                        self.app.master_key,
                        force_if_version=None,
                        actor_user_id=ctx.user_id,
                        actor_email=ctx.email,
                    )
                    # Do not return raw decrypted token over HTTP JSON
                    safe_res = {k: v for k, v in res.items() if k != "access_token"}
                    return self._send_json(200, safe_res)

                if action == "simulate":
                    body = self._read_json_body()
                    res = update_connection_simulation(conn, ctx, conn_id, body.get("simulate_mode", "normal"), ip_address=ip)
                    return self._send_json(200, {"connection": res})

                if action == "revoke":
                    res = revoke_connection(conn, ctx, self.app.master_key, conn_id, ip_address=ip)
                    return self._send_json(200, {"connection": res})

            # CSV import endpoints
            if parts[3:] == ["csv", "preview"] and method == "POST":
                body = self._read_json_body()
                res = stage_csv_preview(
                    conn,
                    self.app.config,
                    ctx,
                    client_id=client_id,
                    csv_text=body.get("csv_text", ""),
                    filename=body.get("filename", "import.csv"),
                    source_label=body.get("source_label", "meta_ads_csv"),
                    header_mapping_override=body.get("header_mapping"),
                    ip_address=ip,
                )
                return self._send_json(201, {"csv_import": res})

            if len(parts) == 5 and parts[3] == "csv" and method == "GET":
                require_permission(ctx, "view_clients")
                imp = get_csv_import_detail(conn, ctx.agency_id, parts[4])
                if imp["client_id"] != client_id:
                    raise DomainError("NOT_FOUND", "CSV import not found for client", status=404)
                return self._send_json(200, {"csv_import": imp})

            if len(parts) == 6 and parts[3] == "csv" and parts[5] == "commit" and method == "POST":
                res = commit_csv_import(conn, ctx, client_id, parts[4], ip_address=ip)
                return self._send_json(200, {"csv_import": res})

            if len(parts) == 6 and parts[3] == "csv" and parts[5] == "purge-raw" and method == "POST":
                imp = get_csv_import_detail(conn, ctx.agency_id, parts[4])
                if imp["client_id"] != client_id:
                    raise DomainError("NOT_FOUND", "CSV import not found for client", status=404)
                res = purge_raw_csv(conn, self.app.config, ctx, parts[4], ip_address=ip)
                return self._send_json(200, {"csv_import": res})

            # Metrics & validation explorer
            if parts[3:] == ["metrics"] and method == "GET":
                require_permission(ctx, "view_metrics")
                today = date.today()
                p_end = (qs.get("period_end") or [(today - timedelta(days=1)).isoformat()])[0]
                p_start = (qs.get("period_start") or [(date.fromisoformat(p_end) - timedelta(days=29)).isoformat()])[0]
                comp_mode = (qs.get("comparison_mode") or [None])[0]
                metrics_payload = calculate_client_metrics(conn, ctx.agency_id, client_id, p_start, p_end, comp_mode)
                validation_payload = validate_reporting_data(conn, ctx.agency_id, client_id, p_start, p_end)
                narratives = generate_narratives(metrics_payload, validation_payload)
                return self._send_json(
                    200,
                    {
                        "metrics_payload": metrics_payload,
                        "validation": validation_payload,
                        "narratives": narratives,
                    },
                )

        # ---- Reports, Versions, Approvals, Delivery, Share Links ----
        if parts == ["api", "reports"] and method == "GET":
            require_permission(ctx, "view_reports")
            client_f = (qs.get("client_id") or [None])[0]
            return self._send_json(200, {"reports": list_reports(conn, ctx.agency_id, client_id=client_f)})

        if parts == ["api", "reports", "generate"] and method == "POST":
            require_permission(ctx, "generate_report")
            body = self._read_json_body()
            today = date.today()
            p_end = body.get("period_end") or (today - timedelta(days=1)).isoformat()
            p_start = body.get("period_start") or (date.fromisoformat(p_end) - timedelta(days=29)).isoformat()
            res = generate_report_version(
                conn,
                self.app.config,
                agency_id=ctx.agency_id,
                client_id=body.get("client_id", ""),
                period_start=p_start,
                period_end=p_end,
                comparison_mode=body.get("comparison_mode"),
                template_id=body.get("template_id"),
                title=body.get("title"),
                existing_report_id=body.get("existing_report_id"),
                actor_user_id=ctx.user_id,
                actor_email=ctx.email,
                ip_address=ip,
            )
            return self._send_json(201, res)

        if len(parts) >= 3 and parts[0] == "api" and parts[1] == "reports":
            report_id = parts[2]
            if len(parts) == 3 and method == "GET":
                require_permission(ctx, "view_reports")
                vid = (qs.get("version_id") or [None])[0]
                return self._send_json(200, get_report_detail(conn, ctx.agency_id, report_id, vid))

            if len(parts) == 6 and parts[3] == "versions":
                version_id = parts[4]
                action = parts[5]

                if action == "summary" and method == "PUT":
                    body = self._read_json_body()
                    res = edit_executive_summary(
                        conn, self.app.config, ctx, report_id, version_id, body.get("executive_summary", ""), ip_address=ip
                    )
                    return self._send_json(200, res)

                if action == "acknowledge-warnings" and method == "POST":
                    body = self._read_json_body()
                    res = acknowledge_report_warnings(
                        conn, self.app.config, ctx, report_id, version_id, body.get("note", ""), ip_address=ip
                    )
                    return self._send_json(200, res)

                if action == "review" and method == "POST":
                    body = self._read_json_body()
                    res = transition_report_status(
                        conn, self.app.config, ctx, report_id, version_id, "reviewed", body.get("note", ""), ip_address=ip
                    )
                    return self._send_json(200, res)

                if action == "approve" and method == "POST":
                    body = self._read_json_body()
                    res = transition_report_status(
                        conn, self.app.config, ctx, report_id, version_id, "approved", body.get("note", ""), ip_address=ip
                    )
                    return self._send_json(200, res)

                if action == "deliver" and method == "POST":
                    require_permission(ctx, "send_report")
                    body = self._read_json_body()
                    trigger = body.get("trigger_type", "manual")
                    if trigger not in ("manual", "retry"):
                        trigger = "manual"
                    res = deliver_report_version(
                        conn,
                        self.app.config,
                        agency_id=ctx.agency_id,
                        report_id=report_id,
                        version_id=version_id,
                        recipients=body.get("recipients"),
                        trigger_type=trigger,
                        simulate_failure=bool(body.get("simulate_failure", False)),
                        actor_user_id=ctx.user_id,
                        actor_email=ctx.email,
                        ip_address=ip,
                    )
                    return self._send_json(200, res)

                if action == "share-links" and method == "POST":
                    body = self._read_json_body()
                    res = create_share_link(
                        conn,
                        ctx,
                        report_id,
                        version_id,
                        expires_in_hours=int(body.get("expires_in_hours", 168)),
                        ip_address=ip,
                    )
                    return self._send_json(201, {"share_link": res})

                if action == "preview" and method == "GET":
                    require_permission(ctx, "view_reports")
                    html_bytes, _ = read_report_artifact(conn, self.app.config, ctx.agency_id, report_id, version_id, "html")
                    return self._send_bytes(
                        200,
                        "text/html; charset=utf-8",
                        html_bytes,
                        is_private=True,
                        allow_sameorigin_frame=True,
                    )

                if action == "pdf" and method == "GET":
                    require_permission(ctx, "download_pdf")
                    pdf_bytes, fname = read_report_artifact(conn, self.app.config, ctx.agency_id, report_id, version_id, "pdf")
                    with db_transaction(conn):
                        record_audit_event(
                            conn,
                            agency_id=ctx.agency_id,
                            actor_user_id=ctx.user_id,
                            actor_email=ctx.email,
                            action="report.pdf_downloaded",
                            resource_type="report_version",
                            resource_id=version_id,
                            metadata={"report_id": report_id},
                            ip_address=ip,
                        )
                    return self._send_bytes(
                        200,
                        "application/pdf",
                        pdf_bytes,
                        is_private=True,
                        attachment_filename=fname,
                    )

        if len(parts) == 4 and parts[:2] == ["api", "share-links"] and parts[3] == "revoke" and method == "POST":
            res = revoke_share_link(conn, ctx, parts[2], ip_address=ip)
            return self._send_json(200, res)

        if parts == ["api", "scheduler", "run"] and method == "POST":
            require_permission(ctx, "manage_schedules")
            body = self._read_json_body()
            results = run_due_schedules(
                conn,
                self.app.config,
                self.app.master_key,
                agency_id=ctx.agency_id,
                client_id=body.get("client_id"),
                force_due=bool(body.get("force_due", False)),
            )
            return self._send_json(200, {"runs": results})

        return self._send_json(404, {"error": {"code": "NOT_FOUND", "message": f"Unknown route: {method} {path}"}})


def run_server() -> None:
    config = load_config()
    master_key = load_or_create_master_key(config.key_path)
    init_database(config)
    seed_info = seed_database(config, master_key, force_reset=False)

    app = MetricBriefApplication(config, master_key)

    class _Server(ThreadingHTTPServer):
        allow_reuse_address = True

    httpd = _Server((config.host, config.port), MetricBriefRequestHandler)
    httpd.app = app  # type: ignore[attr-defined]

    sched_thread: Optional[BackgroundSchedulerThread] = None
    if config.enable_scheduler:
        sched_thread = BackgroundSchedulerThread(config, master_key, interval_seconds=45)
        sched_thread.start()

    print(
        f"MetricBrief server listening on http://{config.host}:{config.port} "
        f"(db={config.db_path}, seeded={seed_info.get('seeded')})",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if sched_thread:
            sched_thread.stop()
        httpd.server_close()


if __name__ == "__main__":
    run_server()
