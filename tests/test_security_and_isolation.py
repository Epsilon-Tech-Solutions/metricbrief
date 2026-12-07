"""Security, multi-agency isolation, RBAC, PBKDF2, MFA, encryption, and append-only audit tests."""

from __future__ import annotations

import sqlite3
import unittest

from app.agency_clients import DomainError, create_client, get_client, list_clients, update_agency_branding
from app.audit import record_audit_event
from app.auth import (
    AuthError,
    authenticate_user,
    confirm_mfa,
    get_auth_context,
    invite_agency_user,
    register_agency_owner,
    setup_mfa,
    verify_user_email,
)
from app.crypto import compute_totp, decrypt_secret, encrypt_secret, hash_password, verify_password
from app.csv_importer import stage_csv_preview
from app.delivery import create_share_link, revoke_share_link
from app.reports import generate_report_version, get_report_detail, transition_report_status
from app.seed import DEMO_PASSWORD
from tests.test_helpers import BaseMetricBriefTestCase


class TestSecurityAndIsolation(BaseMetricBriefTestCase):
    def test_pbkdf2_password_hashing_and_email_verification_gate(self):
        h1 = hash_password("StrongPass!99", iterations=5000)
        h2 = hash_password("StrongPass!99", iterations=5000)
        self.assertNotEqual(h1, h2)
        self.assertTrue(h1.startswith("pbkdf2_sha256$5000$"))
        self.assertTrue(verify_password("StrongPass!99", h1))
        self.assertFalse(verify_password("WrongPass", h1))

        reg = register_agency_owner(
            self.conn,
            self.config,
            agency_name="Beacon Growth",
            owner_name="Alex Kim",
            email="alex@beacon.example",
            password="BeaconPassword!1",
        )
        with self.assertRaises(AuthError) as err:
            authenticate_user(
                self.conn,
                self.config,
                self.master_key,
                email="alex@beacon.example",
                password="BeaconPassword!1",
            )
        self.assertEqual(err.exception.code, "EMAIL_NOT_VERIFIED")

        verify_user_email(self.conn, reg["verification_token"])
        login_res = authenticate_user(
            self.conn,
            self.config,
            self.master_key,
            email="alex@beacon.example",
            password="BeaconPassword!1",
        )
        self.assertEqual(login_res["user"]["role"], "owner")
        self.assertFalse(login_res["mfa_required"])

    def test_optional_totp_mfa_flow(self):
        ctx = self.make_ctx("owner@northstar.agency")
        mfa_init = setup_mfa(self.conn, ctx, self.master_key)
        code = compute_totp(mfa_init["secret"])
        confirm_mfa(self.conn, ctx, self.master_key, code)

        # Login without MFA code creates pending session that cannot access API
        pending = authenticate_user(
            self.conn,
            self.config,
            self.master_key,
            email="owner@northstar.agency",
            password=DEMO_PASSWORD,
        )
        self.assertTrue(pending["mfa_required"])
        with self.assertRaises(AuthError) as err:
            get_auth_context(self.conn, pending["session_token"])
        self.assertEqual(err.exception.code, "MFA_REQUIRED")

        # Login with valid MFA code succeeds immediately
        ok = authenticate_user(
            self.conn,
            self.config,
            self.master_key,
            email="owner@northstar.agency",
            password=DEMO_PASSWORD,
            mfa_code=compute_totp(mfa_init["secret"]),
        )
        self.assertFalse(ok["mfa_required"])
        authed = get_auth_context(self.conn, ok["session_token"])
        self.assertEqual(authed.email, "owner@northstar.agency")

    def test_strict_cross_agency_tenant_isolation(self):
        ns_owner = self.make_ctx("owner@northstar.agency")
        mr_owner = self.make_ctx("owner@meridian.agency")

        ns_clients = list_clients(self.conn, ns_owner.agency_id)
        mr_clients = list_clients(self.conn, mr_owner.agency_id)
        self.assertTrue(all(c["agency_id"] == ns_owner.agency_id for c in ns_clients))
        self.assertTrue(all(c["agency_id"] == mr_owner.agency_id for c in mr_clients))

        # Meridian owner cannot access Northstar client, CSV, report, or share link
        with self.assertRaises(DomainError) as err_c:
            get_client(self.conn, mr_owner.agency_id, "cli_ns_kestrel")
        self.assertEqual(err_c.exception.status, 404)

        ns_rep = self.conn.execute(
            "SELECT id, current_version_id FROM reports WHERE agency_id = ? LIMIT 1",
            (ns_owner.agency_id,),
        ).fetchone()
        with self.assertRaises(DomainError) as err_r:
            get_report_detail(self.conn, mr_owner.agency_id, ns_rep["id"])
        self.assertEqual(err_r.exception.status, 404)

        with self.assertRaises(DomainError) as err_csv:
            stage_csv_preview(
                self.conn,
                self.config,
                mr_owner,
                client_id="cli_ns_kestrel",
                csv_text="date,spend\n2026-11-01,10\n",
            )
        self.assertEqual(err_csv.exception.status, 404)

        ns_link = create_share_link(self.conn, ns_owner, ns_rep["id"], ns_rep["current_version_id"])
        with self.assertRaises(DomainError) as err_sl:
            revoke_share_link(self.conn, mr_owner, ns_link["id"])
        self.assertEqual(err_sl.exception.status, 404)

    def test_role_permissions_matrix(self):
        viewer = self.make_ctx("viewer@northstar.agency")
        mgr = self.make_ctx("manager@northstar.agency")
        director = self.make_ctx("director@northstar.agency")
        owner = self.make_ctx("owner@northstar.agency")

        # Viewer is strictly read-only
        with self.assertRaises(AuthError) as e1:
            create_client(self.conn, viewer, {"name": "Blocked Client"})
        self.assertEqual(e1.exception.status, 403)

        with self.assertRaises(AuthError) as e2:
            generate_report_version(
                self.conn,
                self.config,
                agency_id=viewer.agency_id,
                client_id="cli_ns_kestrel",
                period_start="2026-11-01",
                period_end="2026-11-07",
            ) if False else update_agency_branding(self.conn, viewer, {"name": "Hijack"})
        self.assertEqual(e2.exception.status, 403)

        # Account manager can review, edit, create share link, import CSV, CANNOT approve or invite users
        kestrel_rep = self.conn.execute(
            "SELECT id, current_version_id FROM reports WHERE client_id = 'cli_ns_verve' LIMIT 1"
        ).fetchone()
        transition_report_status(
            self.conn, self.config, mgr, kestrel_rep["id"], kestrel_rep["current_version_id"], "reviewed"
        )
        with self.assertRaises(AuthError) as e3:
            transition_report_status(
                self.conn, self.config, mgr, kestrel_rep["id"], kestrel_rep["current_version_id"], "approved"
            )
        self.assertEqual(e3.exception.status, 403)

        with self.assertRaises(AuthError) as e4:
            invite_agency_user(
                self.conn,
                self.config,
                mgr,
                email="new@northstar.agency",
                full_name="New User",
                role="viewer",
                password="Password!123",
            )
        self.assertEqual(e4.exception.status, 403)

        # Director cannot change branding or invite users, Owner can
        with self.assertRaises(AuthError) as e5:
            update_agency_branding(self.conn, director, {"brand_primary_color": "#000000"})
        self.assertEqual(e5.exception.status, 403)

        updated_ag = update_agency_branding(self.conn, owner, {"brand_primary_color": "#2563EB"})
        self.assertEqual(updated_ag["brand_primary_color"], "#2563EB")

    def test_encryption_aad_binding_and_append_only_audit_log(self):
        ct = encrypt_secret("my-secret-oauth-token", self.master_key, aad="agency:ag1:conn:c1")
        self.assertEqual(decrypt_secret(ct, self.master_key, aad="agency:ag1:conn:c1"), "my-secret-oauth-token")
        with self.assertRaises(ValueError):
            decrypt_secret(ct, self.master_key, aad="agency:ag2:conn:c1")
        with self.assertRaises(ValueError):
            decrypt_secret(ct[:-2] + "AA", self.master_key, aad="agency:ag1:conn:c1")

        # Master key must not appear inside database
        self.assertFalse(self.config.key_path.read_text() in self.config.db_path.read_bytes().decode("latin-1", errors="ignore"))

        # Audit log rejects UPDATE and DELETE via SQLite triggers
        ev_id = record_audit_event(
            self.conn,
            agency_id="ag_northstar_001",
            action="test.event",
            resource_type="test",
            resource_id="t1",
            metadata={"access_token": "ya29.secret_value", "safe": "ok"},
        )
        row = self.conn.execute("SELECT metadata_json FROM audit_events WHERE id = ?", (ev_id,)).fetchone()
        self.assertIn("[REDACTED]", row["metadata_json"])
        self.assertNotIn("ya29.secret_value", row["metadata_json"])

        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("UPDATE audit_events SET action = 'tampered' WHERE id = ?", (ev_id,))
        with self.assertRaises(sqlite3.DatabaseError):
            self.conn.execute("DELETE FROM audit_events WHERE id = ?", (ev_id,))


if __name__ == "__main__":
    unittest.main()
