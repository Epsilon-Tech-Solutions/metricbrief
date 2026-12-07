"""Metric calculations, zero denominators, missing vs zero vs N/A, DST/month boundaries, and validation engine tests."""

from __future__ import annotations

import unittest

from app.agency_clients import create_client
from app.db import db_transaction, new_id
from app.metrics import calculate_client_metrics, compute_period_windows
from app.validation import validate_reporting_data
from tests.test_helpers import BaseMetricBriefTestCase


class TestMetricsAndValidation(BaseMetricBriefTestCase):
    def test_timezone_dst_and_month_length_boundaries(self):
        # US Spring forward 2026-03-08 (23-hour day in America/New_York)
        spring_w = compute_period_windows("2026-03-08", "2026-03-08", "previous_equivalent", "America/New_York")
        self.assertEqual(spring_w["current_local_hours"], 23.0)

        # US Fall back 2026-11-01 (25-hour day in America/New_York)
        fall_w = compute_period_windows("2026-11-01", "2026-11-01", "previous_equivalent", "America/New_York")
        self.assertEqual(fall_w["current_local_hours"], 25.0)

        # March vs February non-leap & leap year in previous_month mode
        mar_non_leap = compute_period_windows("2026-03-01", "2026-03-31", "previous_month", "UTC")
        self.assertEqual(mar_non_leap["period_days"], 31)
        self.assertEqual(mar_non_leap["prev_period_start"], "2026-02-01")
        self.assertEqual(mar_non_leap["prev_period_end"], "2026-02-28")
        self.assertEqual(mar_non_leap["prev_period_days"], 28)

        mar_leap = compute_period_windows("2024-03-01", "2024-03-31", "previous_month", "UTC")
        self.assertEqual(mar_leap["prev_period_start"], "2024-02-01")
        self.assertEqual(mar_leap["prev_period_end"], "2024-02-29")
        self.assertEqual(mar_leap["prev_period_days"], 29)

    def test_distinguishes_missing_zero_and_na_zero_denominator(self):
        owner = self.make_ctx("owner@northstar.agency")
        cli = create_client(
            self.conn,
            owner,
            {
                "name": "Zero & Missing Edge Client",
                "timezone": "UTC",
                "currency": "USD",
                "mandatory_sources": ["google_ads"],
            },
        )
        cid = cli["id"]

        # Previous period (2026-09-01..2026-09-05): impressions=1000, clicks=50, ad_spend=100, conversions=0 (explicit ZERO!)
        # Current period (2026-09-06..2026-09-10): impressions=2000, clicks=100, ad_spend=200, conversions=0 (explicit ZERO!)
        # Notice GA4 sessions/users are NEVER recorded -> must be 'missing', NOT 0!
        with db_transaction(self.conn):
            for obs_date, impr, clk, sp, conv in (
                ("2026-09-01", 1000, 50, 100.0, 0.0),
                ("2026-09-06", 2000, 100, 200.0, 0.0),
            ):
                for mk, val, cur in (
                    ("impressions", impr, None),
                    ("clicks", clk, None),
                    ("ad_spend", sp, "USD"),
                    ("conversions", conv, None),
                ):
                    self.conn.execute(
                        """
                        INSERT INTO metric_observations (
                            id, agency_id, client_id, source_provider, obs_date,
                            dimension_type, dimension_value, metric_key, value_num,
                            currency, timezone, provenance_ref, created_at
                        ) VALUES (?, ?, ?, 'google_ads', ?, 'campaign', 'Test', ?, ?, ?, 'UTC', 'fixture:1', '2026-09-11T00:00:00Z')
                        """,
                        (new_id("obs"), owner.agency_id, cid, obs_date, mk, val, cur),
                    )

        res = calculate_client_metrics(self.conn, owner.agency_id, cid, "2026-09-06", "2026-09-10")
        by_key = {m["metric_key"]: m for m in res["metrics"]}

        # Missing sessions remain 'missing', NEVER 0
        self.assertEqual(by_key["sessions"]["current_state"], "missing")
        self.assertIsNone(by_key["sessions"]["current_value"])

        # Explicit 0 conversions is 'zero', NOT 'missing'
        self.assertEqual(by_key["conversions"]["current_state"], "zero")
        self.assertEqual(by_key["conversions"]["current_value"], 0.0)
        self.assertEqual(by_key["conversions"]["change_state"], "zero_denominator")
        self.assertIsNone(by_key["conversions"]["pct_change"])

        # Derived metric with 0 denominator is 'na', NOT 0 or crash
        self.assertEqual(by_key["cost_per_conversion"]["current_state"], "na")
        self.assertIsNone(by_key["cost_per_conversion"]["current_value"])

        # Valid positive metrics compute cleanly
        self.assertEqual(by_key["ctr"]["current_state"], "ok")
        self.assertEqual(by_key["ctr"]["current_value"], 5.0)
        self.assertEqual(by_key["cpc"]["current_value"], 2.0)

    def test_validation_detects_missing_days_stale_and_currency_mismatch(self):
        owner = self.make_ctx("owner@northstar.agency")
        # Verve Fitness Studio has partial Google Ads (missing 2 days)
        verve = self.conn.execute("SELECT id FROM clients WHERE id = 'cli_ns_verve'").fetchone()
        rep = self.conn.execute("SELECT period_start, period_end FROM reports WHERE client_id = ?", (verve["id"],)).fetchone()
        val = validate_reporting_data(self.conn, owner.agency_id, verve["id"], rep["period_start"], rep["period_end"])
        self.assertEqual(val["validation_status"], "warnings")
        self.assertFalse(val["can_auto_send"])
        self.assertTrue(any(i["code"] == "MISSING_DAYS" and i["missing_days"] == 2 for i in val["issues"]))

        # Inject mismatched currency observation -> triggers blocking CURRENCY_MISMATCH
        with db_transaction(self.conn):
            self.conn.execute(
                """
                INSERT INTO metric_observations (
                    id, agency_id, client_id, source_provider, obs_date,
                    dimension_type, dimension_value, metric_key, value_num,
                    currency, timezone, provenance_ref, created_at
                ) VALUES (?, ?, 'cli_ns_verve', 'meta_ads_csv', ?, 'campaign', 'Mix', 'ad_spend', 500.0, 'EUR', 'Europe/London', 'bad:1', '2026-12-01T00:00:00Z')
                """,
                (new_id("obs"), owner.agency_id, rep["period_start"]),
            )
        val_bad = validate_reporting_data(self.conn, owner.agency_id, "cli_ns_verve", rep["period_start"], rep["period_end"])
        self.assertEqual(val_bad["validation_status"], "blocked")
        self.assertFalse(val_bad["can_auto_send"])
        self.assertTrue(any(i["code"] == "CURRENCY_MISMATCH" for i in val_bad["issues"]))


if __name__ == "__main__":
    unittest.main()
