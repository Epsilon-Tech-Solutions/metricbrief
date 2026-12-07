"""OAuth state validation, minimum scopes, atomic concurrent refresh, quota/partial/timeout adapter tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import unittest

from app.connectors import (
    AdapterTimeoutException,
    ConnectorError,
    PROVIDER_MINIMUM_SCOPES,
    RateLimitException,
    SimulatedConnectorAdapter,
    SimulatedOAuthService,
    complete_oauth_callback,
    refresh_connection_token_atomic,
    revoke_connection,
    start_oauth_flow,
    sync_connection,
)
from app.db import connect_db, db_transaction
from tests.test_helpers import BaseMetricBriefTestCase


class TestOAuthAndConnectors(BaseMetricBriefTestCase):
    def test_oauth_minimum_scope_and_state_replay_protection(self):
        ctx = self.make_ctx("owner@northstar.agency")

        # Excessive scope must be rejected
        with self.assertRaises(ConnectorError) as err_scope:
            start_oauth_flow(
                self.conn,
                ctx,
                client_id="cli_ns_harbor",
                provider="ga4",
                requested_scope="https://www.googleapis.com/auth/analytics.edit",
            )
        self.assertEqual(err_scope.exception.code, "INVALID_OAUTH_SCOPE")

        flow = start_oauth_flow(self.conn, ctx, client_id="cli_ns_harbor", provider="ga4")
        self.assertEqual(flow["scope"], PROVIDER_MINIMUM_SCOPES["ga4"])

        conn_res = complete_oauth_callback(
            self.conn,
            ctx,
            self.master_key,
            state_token=flow["state"],
            auth_code="auth_ok_123",
            external_account_id="properties/999000111",
            external_account_name="Harbor GA4 Connected",
        )
        self.assertEqual(conn_res["status"], "connected")

        # Replaying same state token must fail
        with self.assertRaises(ConnectorError) as err_replay:
            complete_oauth_callback(
                self.conn,
                ctx,
                self.master_key,
                state_token=flow["state"],
                auth_code="auth_ok_123",
                external_account_id="properties/999000111",
                external_account_name="Harbor GA4 Replay",
            )
        self.assertEqual(err_replay.exception.code, "REPLAYED_OAUTH_STATE")

        # Expired state token must fail
        flow2 = start_oauth_flow(self.conn, ctx, client_id="cli_ns_harbor", provider="ga4")
        with db_transaction(self.conn):
            self.conn.execute(
                "UPDATE oauth_states SET expires_at = ?",
                ((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),),
            )
        with self.assertRaises(ConnectorError) as err_exp:
            complete_oauth_callback(
                self.conn,
                ctx,
                self.master_key,
                state_token=flow2["state"],
                auth_code="auth_ok_456",
                external_account_id="properties/999000111",
                external_account_name="Expired",
            )
        self.assertEqual(err_exp.exception.code, "EXPIRED_OAUTH_STATE")

    def test_atomic_concurrent_token_refresh_prevents_race(self):
        ctx = self.make_ctx("owner@northstar.agency")
        conn_row = self.conn.execute(
            "SELECT id, token_version FROM data_connections WHERE client_id = 'cli_ns_kestrel' AND provider = 'ga4'"
        ).fetchone()
        conn_id = conn_row["id"]
        initial_ver = conn_row["token_version"]

        oauth_svc = SimulatedOAuthService()

        def worker():
            c = connect_db(self.config.db_path)
            try:
                return refresh_connection_token_atomic(
                    c,
                    ctx.agency_id,
                    conn_id,
                    self.master_key,
                    force_if_version=initial_ver,
                    oauth_service=oauth_svc,
                )
            finally:
                c.close()

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: worker(), range(6)))

        self.assertEqual(oauth_svc.refresh_count_by_connection.get(conn_id, 0), 1)
        self.assertTrue(all(r["token_version"] == initial_ver + 1 for r in results))
        tokens = {r["access_token"] for r in results}
        self.assertEqual(len(tokens), 1)

    def test_revoked_connection_blocks_refresh_and_sync(self):
        ctx = self.make_ctx("owner@northstar.agency")
        conn_row = self.conn.execute(
            "SELECT id FROM data_connections WHERE client_id = 'cli_ns_kestrel' AND provider = 'google_ads'"
        ).fetchone()
        revoke_connection(self.conn, ctx, self.master_key, conn_row["id"])

        with self.assertRaises(ConnectorError) as err:
            refresh_connection_token_atomic(self.conn, ctx.agency_id, conn_row["id"], self.master_key)
        self.assertEqual(err.exception.code, "TOKEN_REVOKED")

        sync_res = sync_connection(
            self.conn,
            agency_id=ctx.agency_id,
            connection_id=conn_row["id"],
            master_key=self.master_key,
            window_start=date(2026, 11, 1),
            window_end=date(2026, 11, 5),
            sleep_fn=lambda _: None,
        )
        self.assertEqual(sync_res["status"], "failed")
        self.assertEqual(sync_res["error_code"], "TOKEN_REVOKED")

    def test_pagination_quota_backoff_partial_and_timeout(self):
        ctx = self.make_ctx("owner@northstar.agency")
        conn_row = self.conn.execute(
            "SELECT id FROM data_connections WHERE client_id = 'cli_ns_kestrel' AND provider = 'ga4'"
        ).fetchone()
        conn_id = conn_row["id"]

        # Pagination: 14 days with page_size=5 -> 3 pages
        paginated = SimulatedConnectorAdapter(page_size=5)
        res_pag = sync_connection(
            self.conn,
            agency_id=ctx.agency_id,
            connection_id=conn_id,
            master_key=self.master_key,
            window_start=date(2026, 10, 1),
            window_end=date(2026, 10, 14),
            adapter=paginated,
            sleep_fn=lambda _: None,
        )
        self.assertEqual(res_pag["status"], "success")
        self.assertEqual(res_pag["pages_fetched"], 3)
        self.assertEqual(res_pag["rows_fetched"], 14)

        # Transient 429 on attempt 1 succeeds on attempt 2 with backoff
        class FlakyQuotaAdapter(SimulatedConnectorAdapter):
            def fetch_page(self, **kwargs):
                if kwargs["page_index"] == 0 and kwargs["attempt"] == 1:
                    raise RateLimitException("429 temporary burst")
                return super().fetch_page(**kwargs)

        sleeps = []
        res_retry = sync_connection(
            self.conn,
            agency_id=ctx.agency_id,
            connection_id=conn_id,
            master_key=self.master_key,
            window_start=date(2026, 10, 1),
            window_end=date(2026, 10, 5),
            adapter=FlakyQuotaAdapter(page_size=10),
            sleep_fn=lambda s: sleeps.append(s),
        )
        self.assertEqual(res_retry["status"], "success")
        self.assertEqual(len(sleeps), 1)

        # Persistent 429 exhausts retries & records rate_limited + connector_errors
        class AlwaysQuotaAdapter(SimulatedConnectorAdapter):
            def fetch_page(self, **kwargs):
                raise RateLimitException("429 RESOURCE_EXHAUSTED")

        res_ql = sync_connection(
            self.conn,
            agency_id=ctx.agency_id,
            connection_id=conn_id,
            master_key=self.master_key,
            window_start=date(2026, 10, 1),
            window_end=date(2026, 10, 5),
            adapter=AlwaysQuotaAdapter(),
            sleep_fn=lambda _: None,
            max_retries=2,
        )
        self.assertEqual(res_ql["status"], "rate_limited")
        self.assertEqual(res_ql["error_code"], "RESOURCE_EXHAUSTED")

        # Timeout failure
        class TimeoutAdapter(SimulatedConnectorAdapter):
            def fetch_page(self, **kwargs):
                raise AdapterTimeoutException("Read timed out after 30s")

        res_to = sync_connection(
            self.conn,
            agency_id=ctx.agency_id,
            connection_id=conn_id,
            master_key=self.master_key,
            window_start=date(2026, 10, 1),
            window_end=date(2026, 10, 5),
            adapter=TimeoutAdapter(),
            sleep_fn=lambda _: None,
        )
        self.assertEqual(res_to["status"], "failed")
        self.assertEqual(res_to["error_code"], "TIMEOUT")


if __name__ == "__main__":
    unittest.main()
