"""SQLite database utilities, metric catalogue bootstrap, and storage helpers."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import uuid

from app.config import AppConfig

_DB_INIT_LOCK = threading.Lock()

CANONICAL_METRICS = [
    {
        "metric_key": "sessions",
        "display_name": "Sessions",
        "category": "Traffic & Engagement",
        "source_providers": ["ga4", "csv"],
        "unit_type": "count",
        "formula_description": "Sum of recorded user sessions within reporting window",
        "numerator_metric": None,
        "denominator_metric": None,
        "decimals": 0,
        "higher_is_better": 1,
        "attribution_window": "GA4 session timeout (30 min)",
    },
    {
        "metric_key": "users",
        "display_name": "Users",
        "category": "Traffic & Engagement",
        "source_providers": ["ga4", "csv"],
        "unit_type": "count",
        "formula_description": "Active users recorded in reporting window",
        "numerator_metric": None,
        "denominator_metric": None,
        "decimals": 0,
        "higher_is_better": 1,
        "attribution_window": "Daily unique user count",
    },
    {
        "metric_key": "conversions",
        "display_name": "Conversions / Key Events",
        "category": "Outcomes",
        "source_providers": ["ga4", "google_ads", "csv"],
        "unit_type": "count",
        "formula_description": "Configured key events or attributed ad conversions",
        "numerator_metric": None,
        "denominator_metric": None,
        "decimals": 1,
        "higher_is_better": 1,
        "attribution_window": "Platform configured (30d click / GA4 default)",
    },
    {
        "metric_key": "ad_spend",
        "display_name": "Ad Spend",
        "category": "Paid Media",
        "source_providers": ["google_ads", "csv"],
        "unit_type": "currency",
        "formula_description": "Total media cost in client reporting currency",
        "numerator_metric": None,
        "denominator_metric": None,
        "decimals": 2,
        "higher_is_better": 0,
        "attribution_window": "Spend date",
    },
    {
        "metric_key": "clicks",
        "display_name": "Clicks",
        "category": "Paid Media",
        "source_providers": ["google_ads", "csv"],
        "unit_type": "count",
        "formula_description": "Total ad clicks in reporting window",
        "numerator_metric": None,
        "denominator_metric": None,
        "decimals": 0,
        "higher_is_better": 1,
        "attribution_window": "Click date",
    },
    {
        "metric_key": "impressions",
        "display_name": "Impressions",
        "category": "Paid Media",
        "source_providers": ["google_ads", "csv"],
        "unit_type": "count",
        "formula_description": "Total ad impressions served in reporting window",
        "numerator_metric": None,
        "denominator_metric": None,
        "decimals": 0,
        "higher_is_better": 1,
        "attribution_window": "Impression date",
    },
    {
        "metric_key": "ctr",
        "display_name": "CTR",
        "category": "Paid Efficiency",
        "source_providers": ["google_ads", "csv"],
        "unit_type": "percent",
        "formula_description": "(Clicks / Impressions) * 100; N/A when impressions = 0",
        "numerator_metric": "clicks",
        "denominator_metric": "impressions",
        "decimals": 2,
        "higher_is_better": 1,
        "attribution_window": "Derived from clicks and impressions",
    },
    {
        "metric_key": "cpc",
        "display_name": "CPC",
        "category": "Paid Efficiency",
        "source_providers": ["google_ads", "csv"],
        "unit_type": "currency",
        "formula_description": "Ad Spend / Clicks; N/A when clicks = 0",
        "numerator_metric": "ad_spend",
        "denominator_metric": "clicks",
        "decimals": 2,
        "higher_is_better": 0,
        "attribution_window": "Derived from spend and clicks",
    },
    {
        "metric_key": "cost_per_conversion",
        "display_name": "Cost per Conversion",
        "category": "Paid Efficiency",
        "source_providers": ["google_ads", "csv"],
        "unit_type": "currency",
        "formula_description": "Ad Spend / Conversions; N/A when conversions = 0",
        "numerator_metric": "ad_spend",
        "denominator_metric": "conversions",
        "decimals": 2,
        "higher_is_better": 0,
        "attribution_window": "Derived from spend and conversions",
    },
]


def new_id(prefix: str = "") -> str:
    uid = uuid.uuid4().hex
    return f"{prefix}_{uid[:20]}" if prefix else uid


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    return conn


@contextmanager
def db_transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
        conn.execute("COMMIT;")
    except Exception:
        conn.execute("ROLLBACK;")
        raise


def ensure_storage_dirs(storage_dir: Path) -> None:
    for sub in ("private/csv", "private/reports", "private/outbox", "private/backups"):
        (storage_dir / sub).mkdir(parents=True, exist_ok=True)


def init_database(config: AppConfig) -> None:
    with _DB_INIT_LOCK:
        ensure_storage_dirs(config.storage_dir)
        conn = connect_db(config.db_path)
        try:
            schema_sql = config.schema_path.read_text(encoding="utf-8")
            conn.executescript(schema_sql)
            seed_metric_definitions(conn)
        finally:
            conn.close()


def seed_metric_definitions(conn: sqlite3.Connection) -> None:
    with db_transaction(conn):
        for m in CANONICAL_METRICS:
            conn.execute(
                """
                INSERT INTO metric_definitions (
                    metric_key, display_name, category, source_providers_json,
                    unit_type, formula_description, numerator_metric,
                    denominator_metric, decimals, higher_is_better, attribution_window
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(metric_key) DO UPDATE SET
                    display_name = excluded.display_name,
                    category = excluded.category,
                    source_providers_json = excluded.source_providers_json,
                    unit_type = excluded.unit_type,
                    formula_description = excluded.formula_description,
                    numerator_metric = excluded.numerator_metric,
                    denominator_metric = excluded.denominator_metric,
                    decimals = excluded.decimals,
                    higher_is_better = excluded.higher_is_better,
                    attribution_window = excluded.attribution_window
                """,
                (
                    m["metric_key"],
                    m["display_name"],
                    m["category"],
                    json.dumps(m["source_providers"]),
                    m["unit_type"],
                    m["formula_description"],
                    m["numerator_metric"],
                    m["denominator_metric"],
                    m["decimals"],
                    m["higher_is_better"],
                    m["attribution_window"],
                ),
            )
