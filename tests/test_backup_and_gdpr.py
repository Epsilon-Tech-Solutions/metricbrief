"""Encrypted backup creation, integrity-verified restoration, and GDPR export/deletion tests."""

from __future__ import annotations

from pathlib import Path
import unittest

from app.backup import (
    create_encrypted_backup,
    delete_client_data,
    export_client_data,
    restore_encrypted_backup,
)
from tests.test_helpers import BaseMetricBriefTestCase


class TestBackupAndGdpr(BaseMetricBriefTestCase):
    def test_encrypted_backup_and_restoration_verification(self):
        owner = self.make_ctx("owner@northstar.agency")
        bk = create_encrypted_backup(self.conn, self.config, owner, self.master_key)
        bk_path = Path(bk["path"])
        self.assertTrue(bk_path.exists())
        # Backup file must be encrypted (not raw SQLite header)
        self.assertFalse(bk_path.read_bytes().startswith(b"SQLite format 3"))

        restored_db = self.config.db_path.parent / "restored.db"
        res = restore_encrypted_backup(bk_path, restored_db, self.master_key)
        self.assertEqual(res["integrity_check"], "ok")
        self.assertEqual(res["agencies_count"], 2)
        self.assertEqual(res["clients_count"], 6)

    def test_client_gdpr_export_and_full_deletion_preserves_audit_trail(self):
        owner = self.make_ctx("owner@northstar.agency")
        bundle = export_client_data(self.conn, owner, "cli_ns_kestrel")
        self.assertEqual(bundle["client"]["name"], "Kestrel Home Goods")
        self.assertGreater(len(bundle["metric_observations"]), 10)
        self.assertGreaterEqual(len(bundle["reports"]), 1)

        # Check report artifacts exist before deletion
        ver = self.conn.execute(
            "SELECT pdf_rel_path FROM report_versions WHERE agency_id = ? AND report_id IN (SELECT id FROM reports WHERE client_id = 'cli_ns_kestrel')",
            (owner.agency_id,),
        ).fetchone()
        pdf_path = self.config.storage_dir / ver["pdf_rel_path"]
        self.assertTrue(pdf_path.exists())

        del_res = delete_client_data(self.conn, self.config, owner, "cli_ns_kestrel")
        self.assertTrue(del_res["deleted"])

        # Client rows & disk artifacts are completely gone
        self.assertIsNone(self.conn.execute("SELECT id FROM clients WHERE id = 'cli_ns_kestrel'").fetchone())
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM metric_observations WHERE client_id = 'cli_ns_kestrel'").fetchone()[0],
            0,
        )
        self.assertFalse(pdf_path.exists())

        # Append-only audit log preserves deletion event
        audit_row = self.conn.execute(
            "SELECT action, resource_id FROM audit_events WHERE agency_id = ? AND action = 'client.data_deleted' AND resource_id = 'cli_ns_kestrel'",
            (owner.agency_id,),
        ).fetchone()
        self.assertIsNotNone(audit_row)


if __name__ == "__main__":
    unittest.main()
