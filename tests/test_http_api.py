"""End-to-end HTTP integration tests covering auth, CSRF, security headers, tenant isolation, CSV, PDF, and share links."""

from __future__ import annotations

from http import cookiejar
from http.server import ThreadingHTTPServer
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, OpenerDirector, Request, build_opener

from app.seed import DEMO_PASSWORD
from app.server import MetricBriefApplication, MetricBriefRequestHandler
from tests.test_helpers import BaseMetricBriefTestCase


class _NoRedirectHandler(object):
    pass


class TestHttpApiIntegration(BaseMetricBriefTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = MetricBriefApplication(self.config, self.master_key)

        class _TestServer(ThreadingHTTPServer):
            allow_reuse_address = True

        self.httpd = _TestServer(("127.0.0.1", 0), MetricBriefRequestHandler)
        self.httpd.app = self.app  # type: ignore[attr-defined]
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def _new_client_opener(self) -> OpenerDirector:
        jar = cookiejar.CookieJar()
        return build_opener(HTTPCookieProcessor(jar))

    def _req(self, opener: OpenerDirector, method: str, path: str, body=None, csrf_token: str = None):
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if csrf_token:
            headers["X-CSRF-Token"] = csrf_token
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except HTTPError as err:
            return err.code, dict(err.headers), err.read()

    def test_security_headers_csrf_and_cross_tenant_http_isolation(self):
        op_ns = self._new_client_opener()
        status, hdrs, raw = self._req(
            op_ns,
            "POST",
            "/api/auth/login",
            body={"email": "owner@northstar.agency", "password": DEMO_PASSWORD},
        )
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
        self.assertIn("HttpOnly", hdrs.get("Set-Cookie", ""))
        csrf_ns = json.loads(raw)["csrf_token"]

        # Mutating endpoint WITHOUT X-CSRF-Token must return 403
        st_no_csrf, _, _ = self._req(
            op_ns,
            "POST",
            "/api/clients",
            body={"name": "No CSRF Client"},
            csrf_token=None,
        )
        self.assertEqual(st_no_csrf, 403)

        # Login as Meridian (Tenant 2) and attempt to fetch Northstar's client & report
        op_mr = self._new_client_opener()
        st2, _, raw2 = self._req(
            op_mr,
            "POST",
            "/api/auth/login",
            body={"email": "owner@meridian.agency", "password": DEMO_PASSWORD},
        )
        self.assertEqual(st2, 200)
        csrf_mr = json.loads(raw2)["csrf_token"]

        st_iso_cli, _, _ = self._req(op_mr, "GET", "/api/clients/cli_ns_kestrel")
        self.assertEqual(st_iso_cli, 404)

        st_iso_rep, _, _ = self._req(
            op_mr,
            "POST",
            "/api/reports/generate",
            body={"client_id": "cli_ns_kestrel", "period_start": "2026-11-01", "period_end": "2026-11-07"},
            csrf_token=csrf_mr,
        )
        self.assertEqual(st_iso_rep, 404)

        # Clean logout clears session
        st_out, _, _ = self._req(op_ns, "POST", "/api/auth/logout", body={}, csrf_token=csrf_ns)
        self.assertEqual(st_out, 200)
        st_me, _, _ = self._req(op_ns, "GET", "/api/auth/me")
        self.assertEqual(st_me, 401)

    def test_end_to_end_csv_report_pdf_and_share_link_http_flow(self):
        op = self._new_client_opener()
        st, _, raw = self._req(
            op,
            "POST",
            "/api/auth/login",
            body={"email": "director@northstar.agency", "password": DEMO_PASSWORD},
        )
        self.assertEqual(st, 200)
        csrf = json.loads(raw)["csrf_token"]

        # 1. Download CSV template
        st_tpl, hdr_tpl, tpl_bytes = self._req(op, "GET", "/api/csv/template")
        self.assertEqual(st_tpl, 200)
        self.assertIn("text/csv", hdr_tpl.get("Content-Type", ""))
        self.assertIn(b"date,campaign,channel,currency", tpl_bytes)

        # 2. Preview & commit CSV on Harbor Legal (USD)
        st_prev, _, raw_prev = self._req(
            op,
            "POST",
            "/api/clients/cli_ns_harbor/csv/preview",
            body={"csv_text": tpl_bytes.decode("utf-8"), "filename": "harbor_meta.csv", "source_label": "meta_ads_csv"},
            csrf_token=csrf,
        )
        self.assertEqual(st_prev, 201)
        imp_id = json.loads(raw_prev)["csv_import"]["id"]

        st_com, _, _ = self._req(
            op, "POST", f"/api/clients/cli_ns_harbor/csv/{imp_id}/commit", body={}, csrf_token=csrf
        )
        self.assertEqual(st_com, 200)

        # 3. Generate report for Kestrel & download PDF over HTTP
        st_rep, _, raw_rep = self._req(
            op,
            "POST",
            "/api/reports/generate",
            body={"client_id": "cli_ns_kestrel"},
            csrf_token=csrf,
        )
        self.assertEqual(st_rep, 201)
        rep_data = json.loads(raw_rep)
        rep_id = rep_data["report"]["id"]
        ver_id = rep_data["version"]["id"]

        st_pdf, hdr_pdf, pdf_bytes = self._req(op, "GET", f"/api/reports/{rep_id}/versions/{ver_id}/pdf")
        self.assertEqual(st_pdf, 200)
        self.assertEqual(hdr_pdf.get("Content-Type"), "application/pdf")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-1.4"))

        # 4. Create share link, access publicly WITHOUT session cookie, then revoke
        st_sl, _, raw_sl = self._req(
            op,
            "POST",
            f"/api/reports/{rep_id}/versions/{ver_id}/share-links",
            body={"expires_in_hours": 24},
            csrf_token=csrf,
        )
        self.assertEqual(st_sl, 201)
        share_info = json.loads(raw_sl)["share_link"]

        anon = self._new_client_opener()
        st_pub, _, pub_html = self._req(anon, "GET", share_info["share_path"])
        self.assertEqual(st_pub, 200)
        self.assertIn(b"Kestrel Home Goods", pub_html)

        st_pub_pdf, _, pub_pdf = self._req(anon, "GET", f"{share_info['share_path']}/pdf")
        self.assertEqual(st_pub_pdf, 200)
        self.assertTrue(pub_pdf.startswith(b"%PDF-1.4"))

        st_rev, _, _ = self._req(op, "POST", f"/api/share-links/{share_info['id']}/revoke", body={}, csrf_token=csrf)
        self.assertEqual(st_rev, 200)

        st_after_rev, _, _ = self._req(anon, "GET", share_info["share_path"])
        self.assertEqual(st_after_rev, 410)


if __name__ == "__main__":
    unittest.main()
