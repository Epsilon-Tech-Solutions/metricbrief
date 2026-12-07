"""Rich, deterministic seed data for two isolated agencies and all MetricBrief workflows."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3

from app.audit import record_audit_event, utc_now_iso
from app.auth import AuthContext, ROLE_PERMISSIONS
from app.config import AppConfig
from app.connectors import PROVIDER_MINIMUM_SCOPES, sync_connection
from app.crypto import encrypt_secret, hash_password
from app.csv_importer import commit_csv_import, stage_csv_preview
from app.db import connect_db, db_transaction, init_database, new_id
from app.delivery import create_share_link, deliver_report_version
from app.reports import generate_report_version, transition_report_status

DEMO_PASSWORD = "MetricBrief!2026"


def _seed_connection(
    conn: sqlite3.Connection,
    master_key: bytes,
    *,
    agency_id: str,
    client_id: str,
    provider: str,
    external_account_id: str,
    external_account_name: str,
    status: str = "connected",
    simulate_mode: str = "normal",
    health_message: str = "Healthy",
    last_synced_at: str = None,
) -> str:
    conn_id = new_id("con")
    now_dt = datetime.now(timezone.utc).replace(microsecond=0)
    aad = f"agency:{agency_id}:conn:{conn_id}"
    enc_access = encrypt_secret(f"ya29.seed.{provider}.{conn_id}", master_key, aad=aad)
    enc_refresh = encrypt_secret(f"1//seed.{provider}.{conn_id}", master_key, aad=aad)
    expires_at = (now_dt + timedelta(hours=1)).isoformat()

    with db_transaction(conn):
        conn.execute(
            """
            INSERT INTO data_connections (
                id, agency_id, client_id, provider, external_account_id, external_account_name,
                scope, encrypted_access_token, encrypted_refresh_token, token_expires_at,
                token_version, status, health_message, simulate_mode, last_synced_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
            """,
            (
                conn_id,
                agency_id,
                client_id,
                provider,
                external_account_id,
                external_account_name,
                PROVIDER_MINIMUM_SCOPES[provider],
                enc_access,
                enc_refresh,
                expires_at,
                status,
                health_message,
                simulate_mode,
                last_synced_at or now_dt.isoformat(),
                now_dt.isoformat(),
                now_dt.isoformat(),
            ),
        )
    return conn_id


def _make_ctx(agency_id: str, agency_name: str, agency_slug: str, user_id: str, email: str, full_name: str, role: str) -> AuthContext:
    return AuthContext(
        session_id="seed_session",
        user_id=user_id,
        email=email,
        full_name=full_name,
        agency_id=agency_id,
        agency_name=agency_name,
        agency_slug=agency_slug,
        role=role,
        csrf_token="seed_csrf",
        mfa_enabled=False,
        mfa_verified=True,
        permissions=frozenset(ROLE_PERMISSIONS[role]),
    )


def _build_meta_csv(start_d: date, end_d: date, currency: str, campaign: str, scale: float = 1.0) -> str:
    lines = ["date,campaign,channel,currency,impressions,clicks,spend,conversions"]
    cur = start_d
    idx = 0
    while cur <= end_d:
        idx += 1
        impr = int(round((11200 + (idx % 7) * 950) * scale))
        clicks = int(round((340 + (idx % 5) * 38) * scale))
        spend = round((265.0 + (idx % 6) * 28.5) * scale * (115.0 if currency == "KES" else 1.0), 2)
        conv = round((14 + (idx % 4) * 3) * scale, 1)
        lines.append(f"{cur.isoformat()},{campaign},meta_ads_csv,{currency},{impr},{clicks},{spend},{conv}")
        cur += timedelta(days=1)
    return "\n".join(lines) + "\n"


def seed_database(config: AppConfig, master_key: bytes, force_reset: bool = False) -> dict:
    if force_reset:
        for p in (config.db_path, Path(str(config.db_path) + "-wal"), Path(str(config.db_path) + "-shm")):
            if p.exists():
                p.unlink()
        if config.storage_dir.exists():
            shutil.rmtree(config.storage_dir, ignore_errors=True)

    init_database(config)
    conn = connect_db(config.db_path)
    try:
        existing_agencies = conn.execute("SELECT COUNT(*) FROM agencies").fetchone()[0]
        if existing_agencies > 0 and not force_reset:
            return {"seeded": False, "reason": "Database already initialized"}

        now_dt = datetime.now(timezone.utc).replace(microsecond=0)
        now = now_dt.isoformat()
        pw_hash = hash_password(DEMO_PASSWORD, iterations=config.pbkdf2_iterations)

        today = date.today()
        cur_end = today - timedelta(days=1)
        cur_start = cur_end - timedelta(days=29)
        prev_end = cur_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=29)

        # ---- Agency 1: Northstar Digital ----
        ag1_id = "ag_northstar_001"
        ag2_id = "ag_meridian_002"

        u_ns_owner = "usr_ns_owner"
        u_ns_dir = "usr_ns_director"
        u_ns_mgr = "usr_ns_manager"
        u_ns_view = "usr_ns_viewer"
        u_mr_owner = "usr_mr_owner"
        u_mr_mgr = "usr_mr_manager"

        with db_transaction(conn):
            conn.execute(
                """
                INSERT INTO agencies (
                    id, name, slug, brand_primary_color, brand_secondary_color,
                    logo_initials, report_footer_text, default_timezone, default_currency,
                    default_frequency, retention_days, plan_tier, created_at
                ) VALUES (?, 'Northstar Digital', 'northstar', '#1D4ED8', '#0F172A', 'ND',
                          'Northstar Digital • Verified Performance Reporting', 'America/New_York', 'USD', 'monthly', 90, 'agency_growth', ?)
                """,
                (ag1_id, now),
            )
            conn.execute(
                """
                INSERT INTO agencies (
                    id, name, slug, brand_primary_color, brand_secondary_color,
                    logo_initials, report_footer_text, default_timezone, default_currency,
                    default_frequency, retention_days, plan_tier, created_at
                ) VALUES (?, 'Meridian Performance', 'meridian', '#0F766E', '#134E4A', 'MP',
                          'Meridian Performance • Confidential Client Brief', 'America/Los_Angeles', 'USD', 'monthly', 90, 'agency_pro', ?)
                """,
                (ag2_id, now),
            )

            users_data = [
                (u_ns_owner, "owner@northstar.agency", "Maya Lin", ag1_id, "owner"),
                (u_ns_dir, "director@northstar.agency", "Daniel Okafor", ag1_id, "account_director"),
                (u_ns_mgr, "manager@northstar.agency", "Sofia Morales", ag1_id, "account_manager"),
                (u_ns_view, "viewer@northstar.agency", "Liam Patel", ag1_id, "viewer"),
                (u_mr_owner, "owner@meridian.agency", "Elena Vance", ag2_id, "owner"),
                (u_mr_mgr, "manager@meridian.agency", "Noah Brooks", ag2_id, "account_manager"),
            ]
            for uid, email, fname, agid, role in users_data:
                conn.execute(
                    "INSERT INTO users (id, email, full_name, password_hash, email_verified, mfa_enabled, created_at) VALUES (?, ?, ?, ?, 1, 0, ?)",
                    (uid, email, fname, pw_hash, now),
                )
                conn.execute(
                    "INSERT INTO agency_user_roles (id, agency_id, user_id, role, created_at) VALUES (?, ?, ?, ?, ?)",
                    (new_id("aur"), agid, uid, role, now),
                )

            conn.execute(
                "INSERT INTO report_templates (id, agency_id, name, description, layout_json, is_default, created_at) VALUES (?, ?, 'Northstar Executive Brief', 'Branded monthly/weekly summary with KPI scorecard and deterministic commentary', '{}', 1, ?)",
                ("tpl_ns_default", ag1_id, now),
            )
            conn.execute(
                "INSERT INTO report_templates (id, agency_id, name, description, layout_json, is_default, created_at) VALUES (?, ?, 'Meridian Growth Report', 'Executive paid & organic performance brief', '{}', 1, ?)",
                ("tpl_mr_default", ag2_id, now),
            )

        ns_owner_ctx = _make_ctx(ag1_id, "Northstar Digital", "northstar", u_ns_owner, "owner@northstar.agency", "Maya Lin", "owner")
        ns_dir_ctx = _make_ctx(ag1_id, "Northstar Digital", "northstar", u_ns_dir, "director@northstar.agency", "Daniel Okafor", "account_director")
        mr_owner_ctx = _make_ctx(ag2_id, "Meridian Performance", "meridian", u_mr_owner, "owner@meridian.agency", "Elena Vance", "owner")

        # ---- Northstar Clients ----
        clients_spec = [
            ("cli_ns_kestrel", ag1_id, "Kestrel Home Goods", "E-commerce", "https://kestrelhome.example.com", "America/New_York", "USD", "monthly", ["ga4", "google_ads"], ["vp.marketing@kestrelhome.example.com", "finance@kestrelhome.example.com"], 1, 1, (now_dt + timedelta(hours=12)).isoformat()),
            ("cli_ns_verve", ag1_id, "Verve Fitness Studio", "Health & Wellness", "https://vervefitness.example.co.uk", "Europe/London", "GBP", "monthly", ["ga4", "google_ads"], ["alex@vervefitness.example.co.uk"], 1, 0, (now_dt - timedelta(minutes=15)).isoformat()),
            ("cli_ns_solstice", ag1_id, "Solstice Roasters", "Food & Beverage", "https://solsticeroasters.example.co.ke", "Africa/Nairobi", "KES", "weekly", ["ga4"], ["marketing@solsticeroasters.example.co.ke"], 1, 1, (now_dt + timedelta(days=2)).isoformat()),
            ("cli_ns_harbor", ag1_id, "Harbor Legal Partners", "B2B Legal", "https://harborlegal.example.com", "America/Chicago", "USD", "monthly", ["ga4", "google_ads"], ["managing.partner@harborlegal.example.com"], 0, 1, None),
            ("cli_mr_cascade", ag2_id, "Cascade Outdoor Gear", "Outdoor Retail", "https://cascadegear.example.com", "America/Los_Angeles", "USD", "monthly", ["ga4", "google_ads"], ["growth@cascadegear.example.com"], 1, 1, (now_dt + timedelta(days=1)).isoformat()),
            ("cli_mr_lumen", ag2_id, "Lumen FinTech", "Financial Services", "https://lumenfintech.example.de", "Europe/Berlin", "EUR", "monthly", ["ga4", "google_ads"], ["cmo@lumenfintech.example.de"], 0, 1, None),
        ]

        with db_transaction(conn):
            for cid, agid, cname, ind, web, tz, cur, freq, mand, recips, sched_en, req_app, next_run in clients_spec:
                conn.execute(
                    "INSERT INTO clients (id, agency_id, name, industry, website, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                    (cid, agid, cname, ind, web, now, now),
                )
                conn.execute(
                    """
                    INSERT INTO client_reporting_settings (
                        id, agency_id, client_id, timezone, currency, frequency, comparison_mode,
                        mandatory_sources_json, default_recipients_json, schedule_enabled,
                        schedule_day_of_week, schedule_day_of_month, schedule_hour_local,
                        next_run_at, require_approval, freshness_sla_hours, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'previous_equivalent', ?, ?, ?, 1, 1, 9, ?, ?, 48, ?)
                    """,
                    (new_id("crs"), agid, cid, tz, cur, freq, json.dumps(mand), json.dumps(recips), sched_en, next_run, req_app, now),
                )
                for idx, em in enumerate(recips):
                    conn.execute(
                        "INSERT INTO client_contacts (id, agency_id, client_id, name, email, is_primary, receives_reports, created_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                        (new_id("ctc"), agid, cid, em.split("@")[0].replace(".", " ").title(), em, 1 if idx == 0 else 0, now),
                    )

        # 1. Kestrel Home Goods: Healthy GA4 + Google Ads + Meta CSV + Sent Report v1 + Share Link
        c_kes_ga4 = _seed_connection(conn, master_key, agency_id=ag1_id, client_id="cli_ns_kestrel", provider="ga4", external_account_id="properties/412890123", external_account_name="Kestrel Home Web (GA4)")
        c_kes_ads = _seed_connection(conn, master_key, agency_id=ag1_id, client_id="cli_ns_kestrel", provider="google_ads", external_account_id="394-821-1042", external_account_name="Kestrel Google Ads")
        sync_connection(conn, agency_id=ag1_id, connection_id=c_kes_ga4, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)
        sync_connection(conn, agency_id=ag1_id, connection_id=c_kes_ads, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)

        kes_csv = _build_meta_csv(prev_start, cur_end, "USD", "Meta Prospecting & Retargeting", scale=1.0)
        kes_imp = stage_csv_preview(conn, config, ns_owner_ctx, client_id="cli_ns_kestrel", csv_text=kes_csv, filename="kestrel_meta_ads.csv", source_label="meta_ads_csv")
        commit_csv_import(conn, ns_owner_ctx, "cli_ns_kestrel", kes_imp["id"])

        kes_rep = generate_report_version(
            conn,
            config,
            agency_id=ag1_id,
            client_id="cli_ns_kestrel",
            period_start=cur_start.isoformat(),
            period_end=cur_end.isoformat(),
            actor_user_id=u_ns_owner,
            actor_email="owner@northstar.agency",
        )
        transition_report_status(conn, config, ns_dir_ctx, kes_rep["report"]["id"], kes_rep["version"]["id"], "approved", note="Reconciled GA4, Google Ads and Meta CSV totals")
        deliver_report_version(
            conn,
            config,
            agency_id=ag1_id,
            report_id=kes_rep["report"]["id"],
            version_id=kes_rep["version"]["id"],
            trigger_type="manual",
            actor_user_id=u_ns_dir,
            actor_email="director@northstar.agency",
        )
        create_share_link(conn, ns_dir_ctx, kes_rep["report"]["id"], kes_rep["version"]["id"], expires_in_hours=168)

        # 2. Verve Fitness Studio (GBP): Healthy GA4 + Partial Google Ads (missing 2 days -> warnings)
        c_ver_ga4 = _seed_connection(conn, master_key, agency_id=ag1_id, client_id="cli_ns_verve", provider="ga4", external_account_id="properties/519004221", external_account_name="Verve Studio UK (GA4)")
        c_ver_ads = _seed_connection(conn, master_key, agency_id=ag1_id, client_id="cli_ns_verve", provider="google_ads", external_account_id="882-145-6620", external_account_name="Verve UK Search", simulate_mode="partial")
        sync_connection(conn, agency_id=ag1_id, connection_id=c_ver_ga4, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)
        sync_connection(conn, agency_id=ag1_id, connection_id=c_ver_ads, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)
        generate_report_version(
            conn,
            config,
            agency_id=ag1_id,
            client_id="cli_ns_verve",
            period_start=cur_start.isoformat(),
            period_end=cur_end.isoformat(),
            actor_user_id=u_ns_mgr,
            actor_email="manager@northstar.agency",
        )

        # 3. Solstice Roasters (KES): Revoked GA4 + CSV Fallback imported
        stale_ts = (now_dt - timedelta(days=4)).isoformat()
        _seed_connection(conn, master_key, agency_id=ag1_id, client_id="cli_ns_solstice", provider="ga4", external_account_id="properties/609887112", external_account_name="Solstice Kenya Web", status="revoked", simulate_mode="revoked", health_message="OAuth token revoked (invalid_grant) — reconnect needed", last_synced_at=stale_ts)
        sol_csv = _build_meta_csv(prev_start, cur_end, "KES", "Nairobi Coffee Launch", scale=0.8)
        sol_imp = stage_csv_preview(conn, config, ns_owner_ctx, client_id="cli_ns_solstice", csv_text=sol_csv, filename="solstice_google_ads_fallback.csv", source_label="google_ads_csv")
        commit_csv_import(conn, ns_owner_ctx, "cli_ns_solstice", sol_imp["id"])

        # 4. Harbor Legal Partners (USD): Quota Error on Google Ads + Zero-conversion period test case on GA4/Ads
        c_har_ga4 = _seed_connection(conn, master_key, agency_id=ag1_id, client_id="cli_ns_harbor", provider="ga4", external_account_id="properties/712334556", external_account_name="Harbor Legal Web")
        c_har_ads = _seed_connection(conn, master_key, agency_id=ag1_id, client_id="cli_ns_harbor", provider="google_ads", external_account_id="774-901-3318", external_account_name="Harbor Legal Search", status="quota_error", simulate_mode="quota_error", health_message="API quota exhausted (429 RESOURCE_EXHAUSTED)", last_synced_at=stale_ts)
        sync_connection(conn, agency_id=ag1_id, connection_id=c_har_ga4, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)
        sync_connection(conn, agency_id=ag1_id, connection_id=c_har_ads, master_key=master_key, window_start=cur_start, window_end=cur_end, sleep_fn=lambda _: None)

        # ---- Meridian Performance (Tenant 2) ----
        c_cas_ga4 = _seed_connection(conn, master_key, agency_id=ag2_id, client_id="cli_mr_cascade", provider="ga4", external_account_id="properties/901223344", external_account_name="Cascade Outdoor GA4")
        c_cas_ads = _seed_connection(conn, master_key, agency_id=ag2_id, client_id="cli_mr_cascade", provider="google_ads", external_account_id="512-900-4412", external_account_name="Cascade Outdoor Ads")
        sync_connection(conn, agency_id=ag2_id, connection_id=c_cas_ga4, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)
        sync_connection(conn, agency_id=ag2_id, connection_id=c_cas_ads, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)
        cas_rep = generate_report_version(
            conn,
            config,
            agency_id=ag2_id,
            client_id="cli_mr_cascade",
            period_start=cur_start.isoformat(),
            period_end=cur_end.isoformat(),
            actor_user_id=u_mr_owner,
            actor_email="owner@meridian.agency",
        )
        transition_report_status(conn, config, mr_owner_ctx, cas_rep["report"]["id"], cas_rep["version"]["id"], "approved", note="Meridian monthly close")

        c_lum_ga4 = _seed_connection(conn, master_key, agency_id=ag2_id, client_id="cli_mr_lumen", provider="ga4", external_account_id="properties/998812233", external_account_name="Lumen EU GA4")
        sync_connection(conn, agency_id=ag2_id, connection_id=c_lum_ga4, master_key=master_key, window_start=prev_start, window_end=cur_end, sleep_fn=lambda _: None)

        with db_transaction(conn):
            record_audit_event(
                conn,
                agency_id=ag1_id,
                actor_user_id=u_ns_owner,
                actor_email="owner@northstar.agency",
                action="system.seeded",
                resource_type="agency",
                resource_id=ag1_id,
                metadata={"clients": 4},
            )
            record_audit_event(
                conn,
                agency_id=ag2_id,
                actor_user_id=u_mr_owner,
                actor_email="owner@meridian.agency",
                action="system.seeded",
                resource_type="agency",
                resource_id=ag2_id,
                metadata={"clients": 2},
            )

        return {
            "seeded": True,
            "agencies": 2,
            "clients": 6,
            "default_window": f"{cur_start.isoformat()}..{cur_end.isoformat()}",
        }
    finally:
        conn.close()
