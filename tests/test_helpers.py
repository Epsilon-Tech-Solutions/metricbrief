"""Shared test environment setup helpers for MetricBrief unittest suite."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from app.auth import AuthContext, ROLE_PERMISSIONS
from app.config import AppConfig
from app.crypto import load_or_create_master_key
from app.db import connect_db
from app.seed import seed_database


class BaseMetricBriefTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        project_root = Path(__file__).resolve().parent.parent
        self.config = AppConfig(
            project_root=project_root,
            host="127.0.0.1",
            port=0,
            db_path=base / "test.db",
            storage_dir=base / "storage",
            key_path=base / "secrets" / "master.key",
            schema_path=project_root / "db" / "schema.sql",
            static_dir=project_root / "app" / "static",
            secure_cookies=False,
            enable_scheduler=False,
            session_ttl_hours=24,
            pbkdf2_iterations=10000,
            default_retention_days=90,
        )
        self.master_key = load_or_create_master_key(self.config.key_path)
        seed_database(self.config, self.master_key, force_reset=True)
        self.conn = connect_db(self.config.db_path)

    def tearDown(self) -> None:
        try:
            self.conn.close()
        finally:
            self._tmp.cleanup()

    def make_ctx(self, email: str) -> AuthContext:
        row = self.conn.execute(
            """
            SELECT u.id AS user_id, u.email, u.full_name, u.mfa_enabled,
                   aur.agency_id, aur.role, a.name AS agency_name, a.slug AS agency_slug
            FROM users u
            JOIN agency_user_roles aur ON aur.user_id = u.id
            JOIN agencies a ON a.id = aur.agency_id
            WHERE u.email = ?
            """,
            (email,),
        ).fetchone()
        assert row is not None, f"Seeded user not found: {email}"
        return AuthContext(
            session_id="test_session",
            user_id=row["user_id"],
            email=row["email"],
            full_name=row["full_name"],
            agency_id=row["agency_id"],
            agency_name=row["agency_name"],
            agency_slug=row["agency_slug"],
            role=row["role"],
            csrf_token="test_csrf",
            mfa_enabled=bool(row["mfa_enabled"]),
            mfa_verified=True,
            permissions=frozenset(ROLE_PERMISSIONS[row["role"]]),
        )
