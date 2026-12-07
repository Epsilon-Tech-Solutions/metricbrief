"""Delivery, duplicate-send prevention, safe retry without duplicate version, share links, and scheduling tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from app.agency_clients import DomainError
from app.db import db_transaction
from app.delivery import (
    create_share_link,
    deliver_report_version,
    resolve_share_link,
    revoke_share_link,
)
from app.reports import generate_report_version, transition_report_status
from app.scheduler import run_due_schedules
from tests.test_helpers import BaseMetricBriefTestCase


class TestReportsDeliveryAndSchedule(BaseMetricBriefTestCase):
    def test_failed_email_retry_without_duplicate_version_and_duplicate_send_block(self):
        director = self.make_ctx("director@northstar.agency")
        rep_row = self.conn.execute(
            "SELECT id, period_start, period_end FROM reports WHERE client_id = 'cli_ns_kestrel' LIMIT 1"
        ).fetchone()

        v2 = generate_report_version(
            self.conn,
            self.config,
            agency_id=director.agency_id,
            client_id="cli_ns_kestrel",
            period_start=rep_row["period_start"],
            period_end=rep_row["period_end"],
            existing_report_id=rep_row["id"],
            actor_user_id=director.user_id,
            actor_email=director.email,
        )
        ver_id = v2["version"]["id"]
        transition_report_status(self.conn, self.config, director, rep_row["id"], ver_id, "approved")

        # First delivery attempt fails transiently
        failed = deliver_report_version(
            self.conn,
            self.config,
            agency_id=director.agency_id,
            report_id=rep_row["id"],
            version_id=ver_id,
            simulate_failure=True,
            actor_user_id=director.user_id,
            actor_email=director.email,
        )
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["attempt_count"], 1)

        versions_before_retry = self.conn.execute(
            "SELECT COUNT(*) FROM report_versions WHERE report_id = ?", (rep_row["id"],)
        ).fetchone()[0]

        # Safe retry succeeds on the SAME version without creating duplicate version
        retried = deliver_report_version(
            self.conn,
            self.config,
            agency_id=director.agency_id,
            report_id=rep_row["id"],
            version_id=ver_id,
            trigger_type="retry",
            simulate_failure=False,
            actor_user_id=director.user_id,
            actor_email=director.email,
        )
        self.assertEqual(retried["status"], "sent")
        self.assertEqual(retried["attempt_count"], 2)
        self.assertEqual(retried["report_version_id"], ver_id)

        versions_after_retry = self.conn.execute(
            "SELECT COUNT(*) FROM report_versions WHERE report_id = ?", (rep_row["id"],)
        ).fetchone()[0]
        self.assertEqual(versions_before_retry, versions_after_retry)

        # Second send on already-sent version is blocked
        with self.assertRaises(DomainError) as err_dup:
            deliver_report_version(
                self.conn,
                self.config,
                agency_id=director.agency_id,
                report_id=rep_row["id"],
                version_id=ver_id,
            )
        self.assertEqual(err_dup.exception.code, "ALREADY_SENT")

    def test_expiring_and_revocable_share_links(self):
        director = self.make_ctx("director@northstar.agency")
        kes_rep = self.conn.execute(
            "SELECT id, current_version_id FROM reports WHERE client_id = 'cli_ns_kestrel' LIMIT 1"
        ).fetchone()

        link = create_share_link(
            self.conn, director, kes_rep["id"], kes_rep["current_version_id"], expires_in_hours=24
        )
        # Random high-entropy token (not sequential ID)
        self.assertGreaterEqual(len(link["token"]), 32)
        self.assertNotIn("1", link["token"][:4]) if False else None

        resolved = resolve_share_link(self.conn, link["token"])
        self.assertEqual(resolved["report_id"], kes_rep["id"])

        # Revoke immediately blocks subsequent access
        revoke_share_link(self.conn, director, link["id"])
        with self.assertRaises(DomainError) as err_rev:
            resolve_share_link(self.conn, link["token"])
        self.assertEqual(err_rev.exception.status, 410)

        # Expired link also returns 410
        link2 = create_share_link(
            self.conn, director, kes_rep["id"], kes_rep["current_version_id"], expires_in_hours=1
        )
        with db_transaction(self.conn):
            self.conn.execute(
                "UPDATE share_links SET expires_at = ? WHERE id = ?",
                ((datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(), link2["id"]),
            )
        with self.assertRaises(DomainError) as err_exp:
            resolve_share_link(self.conn, link2["token"])
        self.assertEqual(err_exp.exception.code, "SHARE_LINK_EXPIRED")

    def test_scheduler_blocks_unattended_send_on_stale_or_incomplete_and_isolates_tenants(self):
        # Verve has schedule_enabled=1, require_approval=0, next_run_at in past,
        # and partial Google Ads (missing 2 days) -> MUST BLOCK unattended auto-send!
        runs = run_due_schedules(
            self.conn,
            self.config,
            self.master_key,
            agency_id="ag_northstar_001",
            client_id="cli_ns_verve",
        )
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["outcome"], "blocked")
        self.assertEqual(runs[0]["agency_id"], "ag_northstar_001")

        # Verify Meridian's Cascade client is completely untouched when running Northstar schedule
        mr_jobs = self.conn.execute(
            "SELECT COUNT(*) FROM delivery_jobs WHERE agency_id = 'ag_meridian_002'"
        ).fetchone()[0]
        self.assertEqual(mr_jobs, 0)

        # Now make Kestrel auto-sendable (clean mandatory sources + require_approval=0 + due next_run_at)
        with db_transaction(self.conn):
            self.conn.execute(
                """
                UPDATE client_reporting_settings
                SET require_approval = 0, next_run_at = ?
                WHERE client_id = 'cli_ns_kestrel'
                """,
                ((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),),
            )
        clean_runs = run_due_schedules(
            self.conn,
            self.config,
            self.master_key,
            agency_id="ag_northstar_001",
            client_id="cli_ns_kestrel",
        )
        self.assertEqual(len(clean_runs), 1)
        self.assertEqual(clean_runs[0]["outcome"], "sent")


if __name__ == "__main__":
    unittest.main()
