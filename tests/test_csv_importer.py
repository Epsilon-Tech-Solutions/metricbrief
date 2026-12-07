"""CSV header mapping, validation, duplicates, decimals, currencies, XSS protection, and raw purge tests."""

from __future__ import annotations

from pathlib import Path
import unittest

from app.csv_importer import (
    CsvImportError,
    commit_csv_import,
    generate_sample_csv_template,
    purge_raw_csv,
    stage_csv_preview,
)
from tests.test_helpers import BaseMetricBriefTestCase


class TestCsvImporter(BaseMetricBriefTestCase):
    def test_sample_template_roundtrip_and_checksum(self):
        ctx = self.make_ctx("manager@northstar.agency")
        sample = generate_sample_csv_template("USD")
        staged = stage_csv_preview(
            self.conn,
            self.config,
            ctx,
            client_id="cli_ns_harbor",
            csv_text=sample,
            filename="sample_paid.csv",
            source_label="linkedin_ads",
        )
        self.assertEqual(staged["status"], "staged")
        self.assertEqual(staged["valid_row_count"], 7)
        self.assertEqual(staged["rejected_row_count"], 0)
        self.assertEqual(len(staged["sha256_checksum"]), 64)

        committed = commit_csv_import(self.conn, ctx, "cli_ns_harbor", staged["id"])
        self.assertEqual(committed["status"], "imported")

        # Raw file stored privately with 0600 and purgable per retention policy
        raw_path = self.config.storage_dir / committed["storage_rel_path"]
        self.assertTrue(raw_path.exists())
        purged = purge_raw_csv(self.conn, self.config, ctx if False else self.make_ctx("owner@northstar.agency"), staged["id"])
        self.assertEqual(purged["status"], "raw_purged")
        self.assertFalse(raw_path.exists())

    def test_custom_header_mapping_and_malformed_row_validation(self):
        ctx = self.make_ctx("manager@northstar.agency")
        csv_body = (
            "day,camp,cur,imps,clk,amt,res\n"
            "2026-10-01,Fall Brand,USD,10000,250,\"1,250.55\",12\n"
            "2026-02-30,Fall Brand,USD,5000,100,100.00,4\n"
            "2026-10-02,Fall Brand,USD,5000,12.5,not_a_number,4\n"
            "2026-10-03,Fall Brand,EUR,5000,100,100.00,4\n"
            "2026-10-01,Fall Brand,USD,10000,250,1250.55,12\n"
        )
        staged = stage_csv_preview(
            self.conn,
            self.config,
            ctx,
            client_id="cli_ns_harbor",
            csv_text=csv_body,
            filename="custom_cols.csv",
            source_label="tiktok_ads_csv",
            header_mapping_override={
                "date": "day",
                "campaign": "camp",
                "currency": "cur",
                "impressions": "imps",
                "clicks": "clk",
                "ad_spend": "amt",
                "conversions": "res",
            },
        )
        # Row 1: valid (with comma thousands 1,250.55 -> 1250.55)
        # Row 2: invalid date 2026-02-30
        # Row 3: invalid fractional clicks + non-numeric spend
        # Row 4: invalid currency mismatch (EUR vs USD)
        # Row 5: duplicate of Row 1
        self.assertEqual(staged["valid_row_count"], 1)
        self.assertEqual(staged["rejected_row_count"], 3)
        self.assertEqual(staged["duplicate_row_count"], 1)

        statuses = {r["row_number"]: r["validation_status"] for r in staged["rows"]}
        self.assertEqual(statuses[1], "valid")
        self.assertEqual(statuses[2], "invalid")
        self.assertEqual(statuses[3], "invalid")
        self.assertEqual(statuses[4], "invalid")
        self.assertEqual(statuses[5], "duplicate")

        committed = commit_csv_import(self.conn, ctx, "cli_ns_harbor", staged["id"])
        self.assertEqual(committed["status"], "imported")

        # Re-importing the exact same row detects duplicate against DB observations
        restaged = stage_csv_preview(
            self.conn,
            self.config,
            ctx,
            client_id="cli_ns_harbor",
            csv_text="day,camp,cur,imps,clk,amt,res\n2026-10-01,Fall Brand,USD,10000,250,1250.55,12\n",
            filename="reimport.csv",
            source_label="tiktok_ads_csv",
            header_mapping_override={
                "date": "day",
                "campaign": "camp",
                "currency": "cur",
                "impressions": "imps",
                "clicks": "clk",
                "ad_spend": "amt",
                "conversions": "res",
            },
        )
        self.assertEqual(restaged["duplicate_row_count"], 1)
        self.assertEqual(restaged["status"], "rejected")

    def test_rejects_html_xss_and_binary_uploads(self):
        ctx = self.make_ctx("manager@northstar.agency")
        with self.assertRaises(CsvImportError) as e_xss:
            stage_csv_preview(
                self.conn,
                self.config,
                ctx,
                client_id="cli_ns_harbor",
                csv_text="date,spend\n2026-10-01,<script>alert(1)</script>\n",
                filename="evil.csv",
            )
        self.assertEqual(e_xss.exception.code, "UNSAFE_CSV_CONTENT")

        with self.assertRaises(CsvImportError) as e_bin:
            stage_csv_preview(
                self.conn,
                self.config,
                ctx,
                client_id="cli_ns_harbor",
                raw_bytes=b"date,spend\x00\x01\x02",
                filename="bin.csv",
            )
        self.assertEqual(e_bin.exception.code, "BINARY_FILE_REJECTED")


if __name__ == "__main__":
    unittest.main()
