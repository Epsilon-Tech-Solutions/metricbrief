"""Deterministic rule-based narratives, report versioning, warning acknowledgment, and multi-page PDF checks."""

from __future__ import annotations

import unittest

from app.agency_clients import DomainError, create_client
from app.db import db_transaction, new_id
from app.narratives import generate_narratives
from app.pdf_renderer import extract_pdf_text_for_checks
from app.reports import (
    acknowledge_report_warnings,
    edit_executive_summary,
    generate_report_version,
    read_report_artifact,
    transition_report_status,
)
from tests.test_helpers import BaseMetricBriefTestCase


class TestNarrativesAndPdf(BaseMetricBriefTestCase):
    def test_narrative_rules_and_source_linkage(self):
        # Construct deterministic payload: spend up 10%, conversions down 10% -> CPA up
        metrics_payload = {
            "currency": "USD",
            "sources_used": ["ga4", "google_ads"],
            "windows": {
                "period_start": "2026-11-01",
                "period_end": "2026-11-30",
                "prev_period_start": "2026-10-02",
                "prev_period_end": "2026-10-31",
                "timezone": "America/New_York",
            },
            "metrics": [
                {
                    "metric_key": "sessions",
                    "display_name": "Sessions",
                    "unit_type": "count",
                    "decimals": 0,
                    "higher_is_better": True,
                    "current_value": 11200.0,
                    "previous_value": 10000.0,
                    "current_state": "ok",
                    "previous_state": "ok",
                    "abs_change": 1200.0,
                    "pct_change": 12.0,
                    "change_state": "ok",
                    "provenance": {"current": {"sources": ["ga4"]}, "previous": {"sources": ["ga4"]}},
                },
                {
                    "metric_key": "ad_spend",
                    "display_name": "Ad Spend",
                    "unit_type": "currency",
                    "decimals": 2,
                    "higher_is_better": False,
                    "current_value": 4400.0,
                    "previous_value": 4000.0,
                    "current_state": "ok",
                    "previous_state": "ok",
                    "abs_change": 400.0,
                    "pct_change": 10.0,
                    "change_state": "ok",
                    "provenance": {"current": {"sources": ["google_ads"]}, "previous": {"sources": ["google_ads"]}},
                },
                {
                    "metric_key": "conversions",
                    "display_name": "Conversions / Key Events",
                    "unit_type": "count",
                    "decimals": 1,
                    "higher_is_better": True,
                    "current_value": 90.0,
                    "previous_value": 100.0,
                    "current_state": "ok",
                    "previous_state": "ok",
                    "abs_change": -10.0,
                    "pct_change": -10.0,
                    "change_state": "ok",
                    "provenance": {"current": {"sources": ["google_ads"]}, "previous": {"sources": ["google_ads"]}},
                },
                {
                    "metric_key": "cost_per_conversion",
                    "display_name": "Cost per Conversion",
                    "unit_type": "currency",
                    "decimals": 2,
                    "higher_is_better": False,
                    "current_value": 48.89,
                    "previous_value": 40.0,
                    "current_state": "ok",
                    "previous_state": "ok",
                    "abs_change": 8.89,
                    "pct_change": 22.22,
                    "change_state": "ok",
                    "provenance": {"current": {"sources": ["google_ads"]}, "previous": {"sources": ["google_ads"]}},
                },
            ],
        }
        validation_payload = {
            "validation_status": "warnings",
            "issues": [
                {
                    "code": "MISSING_DAYS",
                    "severity": "warning",
                    "source": "google_ads",
                    "missing_days": 2,
                    "total_days": 30,
                    "message": "google_ads incomplete",
                }
            ],
        }
        narrs = generate_narratives(metrics_payload, validation_payload)
        rules = {n["rule_id"]: n for n in narrs}

        self.assertIn("RULE_INCOMPLETE_DAYS", rules)
        self.assertIn("not approved for automatic sending", rules["RULE_INCOMPLETE_DAYS"]["text"])
        self.assertIn("RULE_SPEND_UP_CONVERSIONS_DOWN", rules)
        self.assertIn("cost per conversion therefore increased", rules["RULE_SPEND_UP_CONVERSIONS_DOWN"]["text"])
        self.assertIn("RULE_SESSIONS_CHANGE", rules)
        self.assertIn("increased 12.0%", rules["RULE_SESSIONS_CHANGE"]["text"])

        for n in narrs:
            self.assertTrue(len(n["metric_ids"]) >= 1)
            self.assertTrue(len(n["sources"]) >= 1)
            self.assertIn("2026-11-01 to 2026-11-30", n["window_label"])

    def test_report_versioning_summary_edit_warning_ack_and_multipage_pdf(self):
        director = self.make_ctx("director@northstar.agency")
        mgr = self.make_ctx("manager@northstar.agency")

        # Verve Fitness has warning status due to 2 missing days
        verve_rep = self.conn.execute(
            "SELECT id, current_version_id, period_start, period_end FROM reports WHERE client_id = 'cli_ns_verve' LIMIT 1"
        ).fetchone()

        # Cannot approve while warnings are unacknowledged
        with self.assertRaises(DomainError) as err_ack:
            transition_report_status(
                self.conn, self.config, director, verve_rep["id"], verve_rep["current_version_id"], "approved"
            )
        self.assertEqual(err_ack.exception.code, "WARNINGS_UNACKNOWLEDGED")

        # Edit executive summary & acknowledge warnings
        edited = edit_executive_summary(
            self.conn,
            self.config,
            mgr,
            verve_rep["id"],
            verve_rep["current_version_id"],
            "Custom operator note: Verve UK search paused 2 days during studio maintenance.",
        )
        self.assertTrue(edited["version"]["executive_summary_edited"])

        ack = acknowledge_report_warnings(
            self.conn,
            self.config,
            mgr,
            verve_rep["id"],
            verve_rep["current_version_id"],
            "Confirmed 2 missing days with paid media lead.",
        )
        self.assertTrue(ack["version"]["warnings_acknowledged"])

        approved = transition_report_status(
            self.conn,
            self.config,
            director,
            verve_rep["id"],
            verve_rep["current_version_id"],
            "approved",
        )
        self.assertEqual(approved["version"]["status"], "approved")

        # Regenerate v2 on same report -> v1 remains immutable & preserved
        v2 = generate_report_version(
            self.conn,
            self.config,
            agency_id=director.agency_id,
            client_id="cli_ns_verve",
            period_start=verve_rep["period_start"],
            period_end=verve_rep["period_end"],
            existing_report_id=verve_rep["id"],
            actor_user_id=director.user_id,
            actor_email=director.email,
        )
        self.assertEqual(v2["version"]["version_number"], 2)
        self.assertEqual(len(v2["versions"]), 2)

        # Verify generated PDF structure, branding, content, and multi-page page breaks on Kestrel (3 sources -> multi-page)
        kes_rep = self.conn.execute(
            "SELECT id, current_version_id FROM reports WHERE client_id = 'cli_ns_kestrel' LIMIT 1"
        ).fetchone()
        pdf_bytes, fname = read_report_artifact(
            self.conn, self.config, director.agency_id, kes_rep["id"], kes_rep["current_version_id"], "pdf"
        )
        self.assertTrue(fname.endswith(".pdf"))
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))
        self.assertTrue(pdf_bytes.rstrip().endswith(b"%%EOF"))
        self.assertGreaterEqual(pdf_bytes.count(b"/Type /Page "), 2)

        extracted = extract_pdf_text_for_checks(pdf_bytes)
        self.assertIn("Northstar Digital", extracted)
        self.assertIn("Kestrel Home Goods", extracted)
        self.assertIn("Canonical Performance Metrics", extracted)
        self.assertIn("Deterministic Factual Commentary", extracted)
        self.assertIn("Page 1 of", extracted)
        self.assertIn("Page 2 of", extracted)


if __name__ == "__main__":
    unittest.main()
