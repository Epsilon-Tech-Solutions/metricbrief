"""Data validation engine: missing days, empty datasets, stale connectors, duplicates, currency mismatches."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from typing import Optional

from app.agency_clients import get_client


def _date_range_list(start_str: str, end_str: str) -> list[str]:
    d = date.fromisoformat(start_str)
    end = date.fromisoformat(end_str)
    out = []
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def validate_reporting_data(
    conn: sqlite3.Connection,
    agency_id: str,
    client_id: str,
    period_start: str,
    period_end: str,
    now_dt: Optional[datetime] = None,
) -> dict:
    """
    Validate completeness, freshness, connector health, duplicates, and currency consistency.
    Strictly distinguishes blocking errors vs acknowledgable warnings, and determines
    whether unattended automatic delivery is permitted.
    """
    client = get_client(conn, agency_id, client_id)
    settings = client["settings"]
    expected_currency = settings["currency"]
    mandatory_sources = settings["mandatory_sources"] or []
    freshness_sla_hours = int(settings.get("freshness_sla_hours", 48))
    now_utc = now_dt or datetime.now(timezone.utc)

    expected_days = _date_range_list(period_start, period_end)
    total_days = len(expected_days)
    expected_set = set(expected_days)

    issues: list[dict] = []
    freshness_by_source: dict[str, dict] = {}

    conns_by_provider = {c["provider"]: c for c in client["connections"]}

    # Inspect observations in reporting window grouped by source_provider
    obs_rows = conn.execute(
        """
        SELECT source_provider, obs_date, currency
        FROM metric_observations
        WHERE agency_id = ? AND client_id = ?
          AND obs_date >= ? AND obs_date <= ?
        """,
        (agency_id, client_id, period_start, period_end),
    ).fetchall()

    days_by_source: dict[str, set[str]] = {}
    currencies_by_source: dict[str, set[str]] = {}
    for r in obs_rows:
        src = r["source_provider"]
        days_by_source.setdefault(src, set()).add(r["obs_date"])
        if r["currency"]:
            currencies_by_source.setdefault(src, set()).add(r["currency"])

    # Check currency mismatches across any source in window
    for src, curs in sorted(currencies_by_source.items()):
        bad = sorted(c for c in curs if c != expected_currency)
        if bad:
            issues.append(
                {
                    "code": "CURRENCY_MISMATCH",
                    "severity": "blocking",
                    "source": src,
                    "message": (
                        f"Source '{src}' contains currency {', '.join(bad)} which conflicts with "
                        f"client reporting currency {expected_currency}. Never combine mismatched currencies."
                    ),
                }
            )

    # Check connectors & mandatory sources
    all_checked_sources = sorted(set(mandatory_sources) | set(conns_by_provider.keys()) | set(days_by_source.keys()))
    for src in all_sources_order(all_checked_sources):
        is_mandatory = src in mandatory_sources
        obs_days = days_by_source.get(src, set())
        missing_days = sorted(expected_set - obs_days)
        missing_count = len(missing_days)

        # Handle 'csv' mandatory alias: satisfied if any *_csv or csv source exists
        if src == "csv":
            csv_days = set()
            for s_name, s_days in days_by_source.items():
                if s_name == "csv" or s_name.endswith("_csv"):
                    csv_days |= s_days
            obs_days = csv_days
            missing_days = sorted(expected_set - obs_days)
            missing_count = len(missing_days)

        conn_info = conns_by_provider.get(src)
        source_status = "healthy"
        last_synced = conn_info["last_synced_at"] if conn_info else None

        if src in ("ga4", "google_ads"):
            if not conn_info:
                source_status = "disconnected"
                if is_mandatory:
                    issues.append(
                        {
                            "code": "MANDATORY_SOURCE_DISCONNECTED",
                            "severity": "blocking",
                            "source": src,
                            "message": f"Mandatory source '{src}' is not connected for this client.",
                        }
                    )
            else:
                c_status = conn_info["status"]
                if c_status == "revoked" or c_status == "disconnected":
                    source_status = c_status
                    issues.append(
                        {
                            "code": "CONNECTION_REVOKED",
                            "severity": "blocking" if (is_mandatory or len(obs_days) == 0) else "warning",
                            "source": src,
                            "message": f"OAuth connection for '{src}' is {c_status}; reconnect required.",
                        }
                    )
                elif c_status == "quota_error":
                    source_status = "quota_error"
                    issues.append(
                        {
                            "code": "CONNECTOR_QUOTA_ERROR",
                            "severity": "blocking" if (is_mandatory or len(obs_days) == 0) else "warning",
                            "source": src,
                            "message": f"Connector '{src}' experienced API quota exhaustion (429 RESOURCE_EXHAUSTED).",
                        }
                    )
                elif c_status == "stale":
                    source_status = "stale"
                    issues.append(
                        {
                            "code": "STALE_CONNECTION",
                            "severity": "warning" if len(obs_days) > 0 else "blocking",
                            "source": src,
                            "message": f"Connector '{src}' is stale (last sync: {last_synced or 'never'}).",
                        }
                    )
                elif last_synced:
                    age_hours = (now_utc - datetime.fromisoformat(last_synced)).total_seconds() / 3600.0
                    if age_hours > freshness_sla_hours:
                        source_status = "stale"
                        issues.append(
                            {
                                "code": "STALE_CONNECTION",
                                "severity": "warning" if len(obs_days) > 0 else "blocking",
                                "source": src,
                                "message": (
                                    f"Connector '{src}' last synced {int(age_hours)}h ago, "
                                    f"exceeding {freshness_sla_hours}h SLA."
                                ),
                            }
                        )

        # Dataset completeness check
        if len(obs_days) == 0:
            if is_mandatory or src in conns_by_provider:
                issues.append(
                    {
                        "code": "EMPTY_DATASET",
                        "severity": "blocking" if is_mandatory else "warning",
                        "source": src,
                        "missing_days": missing_count,
                        "total_days": total_days,
                        "message": f"No observations found for '{src}' in window {period_start} to {period_end}.",
                    }
                )
        elif missing_count > 0:
            issues.append(
                {
                    "code": "MISSING_DAYS",
                    "severity": "warning",
                    "source": src,
                    "missing_days": missing_count,
                    "total_days": total_days,
                    "missing_dates": missing_days[:10],
                    "message": (
                        f"{src} data is incomplete for {missing_count} of the selected {total_days} days "
                        f"({', '.join(missing_days[:5])}{'...' if missing_count > 5 else ''})."
                    ),
                }
            )

        freshness_by_source[src] = {
            "source": src,
            "mandatory": is_mandatory,
            "status": source_status,
            "last_synced_at": last_synced,
            "observed_days": len(obs_days),
            "expected_days": total_days,
            "missing_days": missing_count,
        }

    # Check if client has zero metrics overall across ALL sources
    if not obs_rows:
        issues.append(
            {
                "code": "NO_REPORT_DATA",
                "severity": "blocking",
                "source": "all",
                "message": f"Empty dataset: zero metric observations exist between {period_start} and {period_end}.",
            }
        )

    # Check latest CSV imports overlapping this window for duplicate/rejected rows
    csv_rows = conn.execute(
        """
        SELECT id, source_label, original_filename, rejected_row_count, duplicate_row_count, validation_summary_json
        FROM csv_imports
        WHERE agency_id = ? AND client_id = ? AND status IN ('imported', 'raw_purged')
        ORDER BY imported_at DESC
        LIMIT 5
        """,
        (agency_id, client_id),
    ).fetchall()
    for cr in csv_rows:
        if cr["duplicate_row_count"] > 0 or cr["rejected_row_count"] > 0:
            issues.append(
                {
                    "code": "CSV_ROW_WARNINGS",
                    "severity": "warning",
                    "source": cr["source_label"],
                    "message": (
                        f"CSV import '{cr['original_filename']}' had {cr['duplicate_row_count']} duplicate "
                        f"and {cr['rejected_row_count']} invalid row(s) excluded during import."
                    ),
                }
            )

    has_blocking = any(i["severity"] == "blocking" for i in issues)
    has_warnings = any(i["severity"] == "warning" for i in issues)

    # Unattended automatic sending is strictly blocked if ANY mandatory source is incomplete/stale/blocked
    # OR if any blocking error exists OR if any missing_days/stale warning exists on mandatory sources.
    mandatory_incomplete_or_stale = any(
        (i["source"] in mandatory_sources or i["source"] == "all")
        and i["code"]
        in (
            "MISSING_DAYS",
            "EMPTY_DATASET",
            "STALE_CONNECTION",
            "CONNECTION_REVOKED",
            "CONNECTOR_QUOTA_ERROR",
            "MANDATORY_SOURCE_DISCONNECTED",
            "CURRENCY_MISMATCH",
            "NO_REPORT_DATA",
        )
        for i in issues
    )
    can_auto_send = (not has_blocking) and (not mandatory_incomplete_or_stale)

    validation_status = "blocked" if has_blocking else ("warnings" if has_warnings else "clean")

    return {
        "validation_status": validation_status,
        "can_auto_send": can_auto_send,
        "issues": issues,
        "freshness_by_source": freshness_by_source,
        "mandatory_sources": mandatory_sources,
    }


def all_sources_order(sources: list[str]) -> list[str]:
    priority = {"ga4": 1, "google_ads": 2, "csv": 3}
    return sorted(sources, key=lambda s: (priority.get(s, 10), s))
