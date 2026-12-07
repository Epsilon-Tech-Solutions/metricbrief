"""Canonical metric calculations, period-over-period comparisons, and timezone boundaries."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import sqlite3
from typing import Optional
from zoneinfo import ZoneInfo

from app.agency_clients import DomainError, get_client

CANONICAL_METRIC_ORDER = (
    "sessions",
    "users",
    "conversions",
    "ad_spend",
    "clicks",
    "impressions",
    "ctr",
    "cpc",
    "cost_per_conversion",
)


def compute_period_windows(
    period_start_str: str,
    period_end_str: str,
    comparison_mode: str = "previous_equivalent",
    tz_name: str = "UTC",
) -> dict:
    try:
        p_start = date.fromisoformat(period_start_str)
        p_end = date.fromisoformat(period_end_str)
    except ValueError as exc:
        raise DomainError("INVALID_DATE_RANGE", f"Invalid ISO date: {exc}")
    if p_start > p_end:
        raise DomainError("INVALID_DATE_RANGE", "period_start must be on or before period_end")

    tz = ZoneInfo(tz_name)
    days_count = (p_end - p_start).days + 1

    is_full_calendar_month = (p_start.day == 1) and ((p_end + timedelta(days=1)).day == 1) and (
        p_start.month == p_end.month and p_start.year == p_end.year
    )

    if comparison_mode == "previous_month" and is_full_calendar_month:
        prev_end = p_start - timedelta(days=1)
        prev_start = prev_end.replace(day=1)
    else:
        prev_end = p_start - timedelta(days=1)
        prev_start = prev_end - timedelta(days=days_count - 1)

    prev_days_count = (prev_end - prev_start).days + 1

    cur_start_local = datetime(p_start.year, p_start.month, p_start.day, 0, 0, 0, tzinfo=tz)
    cur_end_local = datetime(p_end.year, p_end.month, p_end.day, 23, 59, 59, tzinfo=tz)
    prev_start_local = datetime(prev_start.year, prev_start.month, prev_start.day, 0, 0, 0, tzinfo=tz)
    prev_end_local = datetime(prev_end.year, prev_end.month, prev_end.day, 23, 59, 59, tzinfo=tz)

    cur_hours = round(
        (cur_end_local.astimezone(timezone.utc) - cur_start_local.astimezone(timezone.utc) + timedelta(seconds=1)).total_seconds()
        / 3600.0,
        2,
    )
    prev_hours = round(
        (prev_end_local.astimezone(timezone.utc) - prev_start_local.astimezone(timezone.utc) + timedelta(seconds=1)).total_seconds()
        / 3600.0,
        2,
    )

    return {
        "period_start": p_start.isoformat(),
        "period_end": p_end.isoformat(),
        "period_days": days_count,
        "prev_period_start": prev_start.isoformat(),
        "prev_period_end": prev_end.isoformat(),
        "prev_period_days": prev_days_count,
        "comparison_mode": comparison_mode,
        "timezone": tz_name,
        "current_local_hours": cur_hours,
        "previous_local_hours": prev_hours,
        "current_utc_start": cur_start_local.astimezone(timezone.utc).isoformat(),
        "current_utc_end": cur_end_local.astimezone(timezone.utc).isoformat(),
        "previous_utc_start": prev_start_local.astimezone(timezone.utc).isoformat(),
        "previous_utc_end": prev_end_local.astimezone(timezone.utc).isoformat(),
    }


def _load_metric_defs(conn: sqlite3.Connection) -> dict[str, dict]:
    rows = conn.execute("SELECT * FROM metric_definitions").fetchall()
    return {r["metric_key"]: dict(r) for r in rows}


def _fetch_observations_window(
    conn: sqlite3.Connection,
    agency_id: str,
    client_id: str,
    start_date: str,
    end_date: str,
) -> list[dict]:
    rows = conn.execute(
        """
        SELECT source_provider, obs_date, dimension_type, dimension_value,
               metric_key, value_num, currency, provenance_ref
        FROM metric_observations
        WHERE agency_id = ? AND client_id = ?
          AND obs_date >= ? AND obs_date <= ?
        ORDER BY obs_date ASC
        """,
        (agency_id, client_id, start_date, end_date),
    ).fetchall()
    return [dict(r) for r in rows]


def _aggregate_base_metrics(
    obs_rows: list[dict],
    allowed_sources: Optional[set[str]],
    expected_currency: str,
) -> tuple[dict[str, dict], set[str], set[str]]:
    """Aggregate raw observations while preserving missing vs zero and checking currencies."""
    buckets: dict[str, dict] = {}
    sources_used: set[str] = set()
    mismatched_currencies: set[str] = set()

    for r in obs_rows:
        src = r["source_provider"]
        if allowed_sources is not None and src not in allowed_sources:
            continue
        cur = r["currency"]
        if cur and cur != expected_currency:
            mismatched_currencies.add(cur)
            continue
        mk = r["metric_key"]
        sources_used.add(src)
        b = buckets.setdefault(
            mk,
            {"sum": 0.0, "count": 0, "sources": set(), "provenance": set(), "dates": set()},
        )
        b["sum"] += float(r["value_num"])
        b["count"] += 1
        b["sources"].add(src)
        b["provenance"].add(r["provenance_ref"])
        b["dates"].add(r["obs_date"])

    return buckets, sources_used, mismatched_currencies


def _build_metric_state(
    metric_key: str,
    buckets: dict[str, dict],
    decimals: int,
) -> tuple[Optional[float], str, dict]:
    b = buckets.get(metric_key)
    if not b or b["count"] == 0:
        return None, "missing", {"sources": [], "provenance_refs": [], "observation_count": 0}
    total = round(b["sum"], decimals)
    state = "zero" if total == 0 else "ok"
    return (
        0.0 if state == "zero" else total,
        state,
        {
            "sources": sorted(b["sources"]),
            "provenance_refs": sorted(b["provenance"])[:10],
            "observation_count": b["count"],
            "distinct_days": len(b["dates"]),
        },
    )


def _compute_derived_metric(
    metric_key: str,
    base_results: dict[str, tuple[Optional[float], str, dict]],
    decimals: int,
) -> tuple[Optional[float], str, dict]:
    if metric_key == "ctr":
        num_key, den_key, mult = "clicks", "impressions", 100.0
    elif metric_key == "cpc":
        num_key, den_key, mult = "ad_spend", "clicks", 1.0
    elif metric_key == "cost_per_conversion":
        num_key, den_key, mult = "ad_spend", "conversions", 1.0
    else:
        return None, "missing", {}

    num_val, num_state, num_prov = base_results[num_key]
    den_val, den_state, den_prov = base_results[den_key]

    sources = sorted(set(num_prov.get("sources", [])) | set(den_prov.get("sources", [])))
    prov = {
        "sources": sources,
        "numerator": num_key,
        "denominator": den_key,
        "provenance_refs": sorted(
            set(num_prov.get("provenance_refs", [])) | set(den_prov.get("provenance_refs", []))
        )[:10],
    }

    if num_state == "missing" or den_state == "missing":
        return None, "missing", prov
    if den_state == "zero" or den_val == 0:
        return None, "na", prov
    if num_state == "zero" or num_val == 0:
        return 0.0, "zero", prov

    val = round((num_val / den_val) * mult, decimals)
    return val, ("zero" if val == 0 else "ok"), prov


def _compare_periods(
    cur_val: Optional[float],
    cur_state: str,
    prev_val: Optional[float],
    prev_state: str,
    decimals: int,
) -> tuple[Optional[float], Optional[float], str]:
    if cur_state == "missing" or prev_state == "missing":
        return None, None, "missing"
    if cur_state == "na" or prev_state == "na":
        return None, None, "na"
    c = float(cur_val or 0.0)
    p = float(prev_val or 0.0)
    abs_change = round(c - p, decimals)
    if p == 0.0:
        return abs_change, None, "zero_denominator"
    pct_change = round(((c - p) / p) * 100.0, 2)
    return abs_change, pct_change, "ok"


def _compute_scope_metrics(
    metric_defs: dict[str, dict],
    cur_obs: list[dict],
    prev_obs: list[dict],
    expected_currency: str,
    scope_mode: str,
    source_filter: Optional[set[str]] = None,
) -> tuple[list[dict], set[str], set[str]]:
    """
    Compute canonical scorecard metrics.
    For 'combined' mode, traffic comes from GA4 (or CSV fallback if no GA4),
    and paid metrics come from Google Ads + CSV paid sources without double-counting GA4 conversions
    when paid sources exist.
    """
    cur_buckets_all, cur_srcs, cur_bad_cur = _aggregate_base_metrics(cur_obs, source_filter, expected_currency)
    prev_buckets_all, prev_srcs, prev_bad_cur = _aggregate_base_metrics(prev_obs, source_filter, expected_currency)

    if scope_mode == "combined":
        ga4_cur, _, _ = _aggregate_base_metrics(cur_obs, {"ga4"}, expected_currency)
        ga4_prev, _, _ = _aggregate_base_metrics(prev_obs, {"ga4"}, expected_currency)

        paid_sources = {r["source_provider"] for r in (cur_obs + prev_obs) if r["source_provider"] != "ga4"}
        paid_cur, _, _ = _aggregate_base_metrics(cur_obs, paid_sources, expected_currency) if paid_sources else ({}, set(), set())
        paid_prev, _, _ = _aggregate_base_metrics(prev_obs, paid_sources, expected_currency) if paid_sources else ({}, set(), set())
    else:
        ga4_cur = cur_buckets_all
        ga4_prev = prev_buckets_all
        paid_cur = cur_buckets_all
        paid_prev = prev_buckets_all

    cur_base: dict[str, tuple[Optional[float], str, dict]] = {}
    prev_base: dict[str, tuple[Optional[float], str, dict]] = {}

    for mk in ("sessions", "users", "conversions", "ad_spend", "clicks", "impressions"):
        mdef = metric_defs[mk]
        dec = int(mdef["decimals"])
        if scope_mode == "combined":
            if mk in ("sessions", "users"):
                # Prefer GA4 for web sessions/users, fall back to CSV if GA4 absent
                src_cur = ga4_cur if mk in ga4_cur else cur_buckets_all
                src_prev = ga4_prev if mk in ga4_prev else prev_buckets_all
            elif mk == "conversions":
                # Use paid conversions if paid media sources exist (for accurate cost_per_conversion), else GA4 key events
                src_cur = paid_cur if "conversions" in paid_cur else ga4_cur
                src_prev = paid_prev if "conversions" in paid_prev else ga4_prev
            else:
                src_cur = paid_cur
                src_prev = paid_prev
        else:
            src_cur = cur_buckets_all
            src_prev = prev_buckets_all

        cur_base[mk] = _build_metric_state(mk, src_cur, dec)
        prev_base[mk] = _build_metric_state(mk, src_prev, dec)

    for mk in ("ctr", "cpc", "cost_per_conversion"):
        dec = int(metric_defs[mk]["decimals"])
        cur_base[mk] = _compute_derived_metric(mk, cur_base, dec)
        prev_base[mk] = _compute_derived_metric(mk, prev_base, dec)

    rows = []
    for mk in CANONICAL_METRIC_ORDER:
        mdef = metric_defs[mk]
        dec = int(mdef["decimals"])
        c_val, c_state, c_prov = cur_base[mk]
        p_val, p_state, p_prov = prev_base[mk]
        abs_chg, pct_chg, chg_state = _compare_periods(c_val, c_state, p_val, p_state, dec)

        # Determine source label
        combined_srcs = sorted(set(c_prov.get("sources", [])) | set(p_prov.get("sources", [])))
        src_label = (
            next(iter(source_filter)) if source_filter and len(source_filter) == 1 else (
                ", ".join(combined_srcs) if combined_srcs else "unavailable"
            )
        )
        rows.append(
            {
                "metric_key": mk,
                "display_name": mdef["display_name"],
                "category": mdef["category"],
                "unit_type": mdef["unit_type"],
                "decimals": dec,
                "higher_is_better": bool(mdef["higher_is_better"]),
                "formula_description": mdef["formula_description"],
                "attribution_window": mdef["attribution_window"],
                "source_provider": src_label if scope_mode == "combined" else next(iter(source_filter or ["combined"])),
                "current_value": c_val,
                "current_state": c_state,
                "previous_value": p_val,
                "previous_state": p_state,
                "abs_change": abs_chg,
                "pct_change": pct_chg,
                "change_state": chg_state,
                "currency": expected_currency if mdef["unit_type"] == "currency" else None,
                "provenance": {
                    "current": c_prov,
                    "previous": p_prov,
                },
            }
        )

    return rows, (cur_srcs | prev_srcs), (cur_bad_cur | prev_bad_cur)


def calculate_client_metrics(
    conn: sqlite3.Connection,
    agency_id: str,
    client_id: str,
    period_start: str,
    period_end: str,
    comparison_mode: Optional[str] = None,
) -> dict:
    client = get_client(conn, agency_id, client_id)
    settings = client["settings"]
    tz_name = settings["timezone"]
    currency = settings["currency"]
    comp_mode = comparison_mode or settings["comparison_mode"]

    windows = compute_period_windows(period_start, period_end, comp_mode, tz_name)
    metric_defs = _load_metric_defs(conn)

    cur_obs = _fetch_observations_window(
        conn, agency_id, client_id, windows["period_start"], windows["period_end"]
    )
    prev_obs = _fetch_observations_window(
        conn, agency_id, client_id, windows["prev_period_start"], windows["prev_period_end"]
    )

    combined_metrics, sources_used, mismatched_currencies = _compute_scope_metrics(
        metric_defs, cur_obs, prev_obs, currency, scope_mode="combined"
    )

    # Channel breakdown per source
    all_sources = sorted({r["source_provider"] for r in (cur_obs + prev_obs)})
    by_source: dict[str, list[dict]] = {}
    for src in all_sources:
        src_rows, _, _ = _compute_scope_metrics(
            metric_defs, cur_obs, prev_obs, currency, scope_mode="source", source_filter={src}
        )
        # Keep only metrics relevant to this source or non-missing
        relevant = [
            row
            for row in src_rows
            if row["current_state"] != "missing" or row["previous_state"] != "missing"
        ]
        by_source[src] = relevant

    # Daily trend series for chart rendering
    daily_map: dict[str, dict] = {}
    for r in cur_obs:
        if r["currency"] and r["currency"] != currency:
            continue
        d = daily_map.setdefault(
            r["obs_date"],
            {"date": r["obs_date"], "sessions": 0.0, "clicks": 0.0, "ad_spend": 0.0, "conversions": 0.0},
        )
        if r["metric_key"] in ("sessions", "clicks", "ad_spend", "conversions"):
            d[r["metric_key"]] += float(r["value_num"])
    daily_series = [daily_map[k] for k in sorted(daily_map.keys())]

    return {
        "client": client,
        "windows": windows,
        "currency": currency,
        "sources_used": sorted(sources_used),
        "mismatched_currencies": sorted(mismatched_currencies),
        "metrics": combined_metrics,
        "by_source": by_source,
        "daily_series": daily_series,
    }
