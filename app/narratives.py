"""Deterministic, rule-based factual commentary engine (zero LLM calls, zero causal invention)."""

from __future__ import annotations

from typing import Optional


CURRENCY_SYMBOLS = {
    "USD": "$",
    "GBP": "£",
    "EUR": "€",
    "KES": "KES ",
    "CAD": "CA$",
    "AUD": "A$",
}

SOURCE_DISPLAY_NAMES = {
    "ga4": "Google Analytics 4",
    "google_ads": "Google Ads",
    "meta_ads_csv": "Meta Ads (CSV)",
    "google_ads_csv": "Google Ads (CSV)",
    "csv": "CSV Import",
}


def format_source_name(src: str) -> str:
    if src in SOURCE_DISPLAY_NAMES:
        return SOURCE_DISPLAY_NAMES[src]
    if src.endswith("_csv"):
        return src[:-4].replace("_", " ").title() + " (CSV)"
    return src.replace("_", " ").title()


def format_metric_value(
    value: Optional[float],
    unit_type: str,
    currency: Optional[str],
    state: str,
    decimals: int = 0,
) -> str:
    if state == "missing":
        return "Unavailable"
    if state == "na":
        return "N/A"
    v = 0.0 if state == "zero" or value is None else float(value)
    if unit_type == "currency":
        sym = CURRENCY_SYMBOLS.get(currency or "USD", f"{currency} " if currency else "$")
        return f"{sym}{v:,.2f}"
    if unit_type == "percent":
        return f"{v:.2f}%"
    if decimals == 0:
        return f"{int(round(v)):,}"
    return f"{v:,.{decimals}f}"


def format_abs_change(
    abs_change: Optional[float],
    unit_type: str,
    currency: Optional[str],
    change_state: str,
    decimals: int = 0,
) -> str:
    if change_state in ("missing", "na") or abs_change is None:
        return "Unavailable" if change_state == "missing" else "N/A"
    sign = "+" if abs_change > 0 else ("-" if abs_change < 0 else "")
    mag = abs(float(abs_change))
    if unit_type == "currency":
        sym = CURRENCY_SYMBOLS.get(currency or "USD", f"{currency} " if currency else "$")
        return f"{sign}{sym}{mag:,.2f}"
    if unit_type == "percent":
        return f"{sign}{mag:.2f} pp"
    if decimals == 0:
        return f"{sign}{int(round(mag)):,}"
    return f"{sign}{mag:,.{decimals}f}"


def generate_narratives(metrics_payload: dict, validation_payload: dict) -> list[dict]:
    """Produce deterministic, testable narrative rules citing metric IDs, sources, and window."""
    windows = metrics_payload["windows"]
    currency = metrics_payload["currency"]
    window_label = f"{windows['period_start']} to {windows['period_end']} ({windows['timezone']})"
    prev_label = f"{windows['prev_period_start']} to {windows['prev_period_end']}"
    by_key = {m["metric_key"]: m for m in metrics_payload["metrics"]}

    statements: list[dict] = []
    order = 1

    def add_stmt(rule_id: str, severity: str, metric_ids: list[str], sources: list[str], text: str):
        nonlocal order
        statements.append(
            {
                "rule_id": rule_id,
                "severity": severity,
                "metric_ids": metric_ids,
                "sources": sources,
                "window_label": window_label,
                "text": text,
                "sort_order": order,
            }
        )
        order += 1

    # 1. Validation & data completeness rules
    for issue in validation_payload.get("issues", []):
        src = issue.get("source", "all")
        src_name = "All data sources" if src == "all" else format_source_name(src)
        code = issue.get("code")
        if code == "MISSING_DAYS":
            add_stmt(
                "RULE_INCOMPLETE_DAYS",
                "warning",
                ["sessions", "ad_spend", "conversions"],
                [src],
                f"{src_name} data is incomplete for {issue['missing_days']} of the selected "
                f"{issue['total_days']} days; this report is not approved for automatic sending.",
            )
        elif code in ("STALE_CONNECTION", "CONNECTION_REVOKED", "CONNECTOR_QUOTA_ERROR", "EMPTY_DATASET"):
            add_stmt(
                f"RULE_{code}",
                "warning",
                ["sessions", "ad_spend", "conversions"],
                [src],
                f"{issue['message']} Unattended automatic sending is blocked until resolved.",
            )
        elif code == "CURRENCY_MISMATCH":
            add_stmt(
                "RULE_CURRENCY_MISMATCH",
                "warning",
                ["ad_spend", "cpc", "cost_per_conversion"],
                [src],
                issue["message"],
            )

    # 2. Paid efficiency composite rule (Spend vs Conversions vs CPA)
    spend = by_key.get("ad_spend")
    conv = by_key.get("conversions")
    cpa = by_key.get("cost_per_conversion")

    if spend and conv and cpa:
        if cpa["current_state"] == "na":
            add_stmt(
                "RULE_CPA_ZERO_CONVERSIONS",
                "warning",
                ["ad_spend", "conversions", "cost_per_conversion"],
                cpa["provenance"]["current"].get("sources") or ["paid_media"],
                f"Cost per conversion is N/A for {window_label} because 0 conversions were recorded "
                f"against ad spend of {format_metric_value(spend['current_value'], 'currency', currency, spend['current_state'], 2)}.",
            )
        elif (
            spend["change_state"] == "ok"
            and conv["change_state"] == "ok"
            and cpa["change_state"] == "ok"
        ):
            s_pct = spend["pct_change"]
            c_pct = conv["pct_change"]
            cpa_pct = cpa["pct_change"]
            s_cur = format_metric_value(spend["current_value"], "currency", currency, spend["current_state"], 2)
            s_prev = format_metric_value(spend["previous_value"], "currency", currency, spend["previous_state"], 2)
            c_cur = format_metric_value(conv["current_value"], "count", None, conv["current_state"], 1)
            c_prev = format_metric_value(conv["previous_value"], "count", None, conv["previous_state"], 1)
            cpa_cur = format_metric_value(cpa["current_value"], "currency", currency, cpa["current_state"], 2)
            cpa_prev = format_metric_value(cpa["previous_value"], "currency", currency, cpa["previous_state"], 2)
            srcs = sorted(set(spend["provenance"]["current"].get("sources", [])) | set(conv["provenance"]["current"].get("sources", [])))

            if s_pct > 1.0 and c_pct < -1.0:
                add_stmt(
                    "RULE_SPEND_UP_CONVERSIONS_DOWN",
                    "negative",
                    ["ad_spend", "conversions", "cost_per_conversion"],
                    srcs or ["paid_media"],
                    f"Spend increased {s_pct:.1f}% ({s_prev} to {s_cur}) while conversions decreased "
                    f"{abs(c_pct):.1f}% ({c_prev} to {c_cur}); cost per conversion therefore increased "
                    f"{cpa_pct:.1f}% ({cpa_prev} to {cpa_cur}).",
                )
            elif s_pct < -1.0 and c_pct > 1.0:
                add_stmt(
                    "RULE_SPEND_DOWN_CONVERSIONS_UP",
                    "positive",
                    ["ad_spend", "conversions", "cost_per_conversion"],
                    srcs or ["paid_media"],
                    f"Spend decreased {abs(s_pct):.1f}% ({s_prev} to {s_cur}) while conversions increased "
                    f"{c_pct:.1f}% ({c_prev} to {c_cur}); cost per conversion therefore decreased "
                    f"{abs(cpa_pct):.1f}% ({cpa_prev} to {cpa_cur}).",
                )
            elif cpa_pct <= -5.0:
                add_stmt(
                    "RULE_CPA_IMPROVED",
                    "positive",
                    ["ad_spend", "conversions", "cost_per_conversion"],
                    srcs or ["paid_media"],
                    f"Cost per conversion decreased {abs(cpa_pct):.1f}% ({cpa_prev} to {cpa_cur}) as "
                    f"conversions changed {c_pct:+.1f}% ({c_prev} to {c_cur}) against spend change of {s_pct:+.1f}%.",
                )
            elif cpa_pct >= 5.0:
                add_stmt(
                    "RULE_CPA_INCREASED",
                    "negative",
                    ["ad_spend", "conversions", "cost_per_conversion"],
                    srcs or ["paid_media"],
                    f"Cost per conversion increased {cpa_pct:.1f}% ({cpa_prev} to {cpa_cur}) with "
                    f"ad spend changing {s_pct:+.1f}% ({s_prev} to {s_cur}) and conversions changing {c_pct:+.1f}%.",
                )

    # 3. Core traffic & volume metrics
    for mk, threshold in (("sessions", 3.0), ("users", 3.0), ("conversions", 3.0), ("clicks", 5.0), ("impressions", 5.0), ("ctr", 5.0), ("cpc", 5.0)):
        m = by_key.get(mk)
        if not m:
            continue
        srcs = m["provenance"]["current"].get("sources") or m["provenance"]["previous"].get("sources") or ["unavailable"]
        cur_fmt = format_metric_value(m["current_value"], m["unit_type"], currency, m["current_state"], m["decimals"])
        prev_fmt = format_metric_value(m["previous_value"], m["unit_type"], currency, m["previous_state"], m["decimals"])
        abs_fmt = format_abs_change(m["abs_change"], m["unit_type"], currency, m["change_state"], m["decimals"])

        if m["current_state"] == "missing" and m["previous_state"] == "missing":
            if mk in ("sessions", "ad_spend"):
                add_stmt(
                    f"RULE_{mk.upper()}_UNAVAILABLE",
                    "info",
                    [mk],
                    srcs,
                    f"{m['display_name']} data is unavailable for both {window_label} and the prior period ({prev_label}).",
                )
            continue

        if m["change_state"] == "missing":
            add_stmt(
                f"RULE_{mk.upper()}_NO_PRIOR",
                "info",
                [mk],
                srcs,
                f"No period-over-period comparison is available for {m['display_name']} because one period has missing data "
                f"(current: {cur_fmt}; previous: {prev_fmt}).",
            )
        elif m["change_state"] == "zero_denominator":
            add_stmt(
                f"RULE_{mk.upper()}_ZERO_BASELINE",
                "info",
                [mk],
                srcs,
                f"No comparison percentage is available for {m['display_name']} because the previous period "
                f"recorded 0 {m['display_name'].lower()}; current period recorded {cur_fmt} ({abs_fmt} change).",
            )
        elif m["change_state"] == "na":
            add_stmt(
                f"RULE_{mk.upper()}_NA",
                "info",
                [mk],
                srcs,
                f"{m['display_name']} comparison is N/A due to a zero denominator in the metric formula.",
            )
        elif m["change_state"] == "ok" and m["pct_change"] is not None:
            pct = m["pct_change"]
            if abs(pct) >= threshold:
                direction = "increased" if pct > 0 else "decreased"
                if mk in ("ctr", "cpc"):
                    sev = "positive" if ((pct > 0 and m["higher_is_better"]) or (pct < 0 and not m["higher_is_better"])) else "negative"
                else:
                    sev = "positive" if ((pct > 0 and m["higher_is_better"]) or (pct < 0 and not m["higher_is_better"])) else "negative"
                add_stmt(
                    f"RULE_{mk.upper()}_CHANGE",
                    sev,
                    [mk],
                    srcs,
                    f"{m['display_name']} {direction} {abs(pct):.1f}% ({abs_fmt}, from {prev_fmt} to {cur_fmt}) "
                    f"compared with the previous period ({prev_label}).",
                )
            elif mk == "sessions":
                add_stmt(
                    "RULE_SESSIONS_STABLE",
                    "info",
                    ["sessions"],
                    srcs,
                    f"Sessions remained steady ({pct:+.1f}%, {abs_fmt}, from {prev_fmt} to {cur_fmt}) compared with {prev_label}.",
                )

    return statements


def build_default_executive_summary(
    client: dict,
    metrics_payload: dict,
    validation_payload: dict,
    narratives: list[dict],
) -> str:
    w = metrics_payload["windows"]
    srcs = ", ".join(format_source_name(s) for s in metrics_payload["sources_used"]) or "No active sources"
    lines = [
        f"Performance brief for {client['name']} covering {w['period_start']} to {w['period_end']} "
        f"({w['timezone']}), compared against {w['prev_period_start']} to {w['prev_period_end']} in {metrics_payload['currency']}.",
        f"Included verified sources: {srcs}.",
    ]
    top_findings = [n["text"] for n in narratives[:3]]
    lines.extend(top_findings)
    if validation_payload["validation_status"] != "clean":
        lines.append(
            "Validation notice: review data completeness and freshness flags below prior to client delivery."
        )
    return "\n\n".join(lines)
