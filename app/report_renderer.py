"""Branded HTML report renderer for live preview and read-only expiring share links."""

from __future__ import annotations

import html

from app.narratives import format_abs_change, format_metric_value, format_source_name


def _esc(val: object) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _render_svg_comparison_chart(metrics: list[dict], primary_color: str) -> str:
    chart_keys = ("sessions", "users", "clicks", "conversions", "ad_spend")
    items = [m for m in metrics if m["metric_key"] in chart_keys and m["current_state"] in ("ok", "zero")]
    if not items:
        return "<p class='muted'>No chartable metric observations in selected window.</p>"

    width = 640
    height = 190
    pad_left = 20
    bar_bottom = 152
    max_h = 105
    slot_w = (width - 40) / max(len(items), 1)
    bars = []

    for i, m in enumerate(items):
        cur = float(m["current_value"] or 0.0)
        prev = float(m["previous_value"] or 0.0) if m["previous_state"] in ("ok", "zero") else 0.0
        local_max = max(cur, prev, 1.0)
        cur_h = max(3.0, (cur / local_max) * max_h)
        prev_h = max(3.0, (prev / local_max) * max_h) if m["previous_state"] in ("ok", "zero") else 0.0
        cx = pad_left + i * slot_w + 18

        if prev_h > 0:
            bars.append(
                f"<rect x='{cx:.1f}' y='{bar_bottom - prev_h:.1f}' width='22' height='{prev_h:.1f}' rx='3' fill='#CBD5E1' />"
            )
        bars.append(
            f"<rect x='{cx + 26:.1f}' y='{bar_bottom - cur_h:.1f}' width='22' height='{cur_h:.1f}' rx='3' fill='{_esc(primary_color)}' />"
        )
        bars.append(
            f"<text x='{cx + 24:.1f}' y='172' text-anchor='middle' font-size='11' fill='#334155' font-family='system-ui, sans-serif'>{_esc(m['display_name'][:14])}</text>"
        )

    return (
        f"<svg viewBox='0 0 {width} {height}' width='100%' style='max-width:680px;height:auto;background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;'>"
        f"<rect x='20' y='12' width='12' height='12' rx='2' fill='{_esc(primary_color)}' />"
        f"<text x='38' y='22' font-size='11' fill='#334155' font-family='system-ui, sans-serif'>Current Period</text>"
        f"<rect x='135' y='12' width='12' height='12' rx='2' fill='#CBD5E1' />"
        f"<text x='153' y='22' font-size='11' fill='#334155' font-family='system-ui, sans-serif'>Previous Period (Normalized Scale)</text>"
        + "".join(bars)
        + "</svg>"
    )


def _render_metric_rows_html(rows: list[dict], currency: str) -> str:
    html_rows = []
    for m in rows:
        cur_s = format_metric_value(m["current_value"], m["unit_type"], currency, m["current_state"], m["decimals"])
        prev_s = format_metric_value(m["previous_value"], m["unit_type"], currency, m["previous_state"], m["decimals"])
        abs_s = format_abs_change(m["abs_change"], m["unit_type"], currency, m["change_state"], m["decimals"])
        if m["change_state"] == "ok" and m["pct_change"] is not None:
            pct_s = f"{m['pct_change']:+.1f}%"
            good = (m["pct_change"] >= 0 and m["higher_is_better"]) or (m["pct_change"] < 0 and not m["higher_is_better"])
            cls = "delta-pos" if good else "delta-neg"
        elif m["change_state"] == "zero_denominator":
            pct_s = "N/A (0 baseline)"
            cls = "delta-muted"
        elif m["change_state"] == "na":
            pct_s = "N/A"
            cls = "delta-muted"
        else:
            pct_s = "Unavailable"
            cls = "delta-muted"

        src_names = ", ".join(format_source_name(s.strip()) for s in m["source_provider"].split(",") if s.strip())
        html_rows.append(
            "<tr>"
            f"<td><strong>{_esc(m['display_name'])}</strong><div class='sub'>{_esc(m['metric_key'])}</div></td>"
            f"<td>{_esc(src_names)}</td>"
            f"<td class='num'>{_esc(cur_s)}</td>"
            f"<td class='num'>{_esc(prev_s)}</td>"
            f"<td class='num'>{_esc(abs_s)}</td>"
            f"<td class='num {cls}'>{_esc(pct_s)}</td>"
            "</tr>"
        )
    return "\n".join(html_rows)


def render_report_html(
    *,
    agency: dict,
    client: dict,
    report_meta: dict,
    metrics_payload: dict,
    validation_payload: dict,
    narratives: list[dict],
    executive_summary: str,
    pdf_download_url: str = "",
) -> str:
    primary = agency.get("brand_primary_color", "#1D4ED8")
    secondary = agency.get("brand_secondary_color", "#0F172A")
    initials = agency.get("logo_initials", "MB")
    w = metrics_payload["windows"]
    currency = metrics_payload["currency"]
    sources_str = ", ".join(format_source_name(s) for s in metrics_payload["sources_used"]) or "None"

    kpi_cards = []
    for m in metrics_payload["metrics"]:
        if m["metric_key"] not in ("sessions", "users", "ad_spend", "clicks", "conversions", "cost_per_conversion"):
            continue
        cur_s = format_metric_value(m["current_value"], m["unit_type"], currency, m["current_state"], m["decimals"])
        if m["change_state"] == "ok" and m["pct_change"] is not None:
            pct_s = f"{m['pct_change']:+.1f}% vs prior"
        elif m["change_state"] == "zero_denominator":
            pct_s = "Prior: 0 (N/A %)"
        else:
            pct_s = "N/A" if m["change_state"] == "na" else "Unavailable"
        kpi_cards.append(
            "<div class='kpi'>"
            f"<div class='kpi-label'>{_esc(m['display_name'])}</div>"
            f"<div class='kpi-val'>{_esc(cur_s)}</div>"
            f"<div class='kpi-delta'>{_esc(pct_s)}</div>"
            "</div>"
        )

    narr_items = []
    for n in narratives:
        narr_items.append(
            f"<li class='narr-{_esc(n['severity'])}'>"
            f"<div>{_esc(n['text'])}</div>"
            f"<div class='provenance'>metrics: {_esc(', '.join(n['metric_ids']))} | sources: {_esc(', '.join(n['sources']))} | window: {_esc(n['window_label'])}</div>"
            "</li>"
        )

    channel_sections = []
    for src, rows in metrics_payload.get("by_source", {}).items():
        if not rows:
            continue
        channel_sections.append(
            f"<h3>{_esc(format_source_name(src))}</h3>"
            "<table><thead><tr><th>Metric</th><th>Source</th><th class='num'>Current</th><th class='num'>Previous</th><th class='num'>Abs Delta</th><th class='num'>% Change</th></tr></thead>"
            f"<tbody>{_render_metric_rows_html(rows, currency)}</tbody></table>"
        )

    freshness_rows = []
    for src, info in validation_payload.get("freshness_by_source", {}).items():
        freshness_rows.append(
            f"<li><strong>{_esc(format_source_name(src))}</strong>: status=<code>{_esc(info['status'])}</code>, "
            f"coverage={info['observed_days']}/{info['expected_days']} days, "
            f"last_sync={_esc(info['last_synced_at'] or 'n/a')}</li>"
        )

    issues_html = ""
    if validation_payload.get("issues"):
        iss_items = "".join(
            f"<li class='issue-{_esc(i['severity'])}'><strong>{_esc(i['code'])}</strong>: {_esc(i['message'])}</li>"
            for i in validation_payload["issues"]
        )
        issues_html = f"<ul class='issues'>{iss_items}</ul>"

    summary_paras = "".join(f"<p>{_esc(p)}</p>" for p in (executive_summary or "").split("\n\n") if p.strip())
    pdf_btn = f"<a class='btn-pdf' href='{_esc(pdf_download_url)}'>Download Branded PDF</a>" if pdf_download_url else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{_esc(client['name'])} — {_esc(report_meta['title'])}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; margin: 0; background: #F1F5F9; color: #0F172A; line-height: 1.5; }}
  .sheet {{ max-width: 920px; margin: 24px auto; background: #FFFFFF; border-radius: 12px; overflow: hidden; box-shadow: 0 8px 30px rgba(15,23,42,0.08); }}
  .header {{ background: {_esc(primary)}; color: #fff; padding: 24px 32px; display: flex; justify-content: space-between; align-items: center; gap: 16px; flex-wrap: wrap; }}
  .brand-left {{ display: flex; align-items: center; gap: 16px; }}
  .badge {{ width: 52px; height: 52px; border-radius: 10px; background: {_esc(secondary)}; display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 20px; color: #fff; }}
  .header h1 {{ margin: 0; font-size: 20px; }}
  .header .sub {{ font-size: 13px; opacity: 0.92; }}
  .btn-pdf {{ background: #fff; color: {_esc(secondary)}; text-decoration: none; padding: 9px 14px; border-radius: 8px; font-weight: 600; font-size: 13px; }}
  .body {{ padding: 28px 32px; }}
  .meta-box {{ background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 14px 16px; font-size: 13px; margin-bottom: 24px; }}
  h2 {{ font-size: 16px; color: {_esc(secondary)}; border-bottom: 2px solid {_esc(primary)}; padding-bottom: 6px; margin: 24px 0 12px; }}
  h3 {{ font-size: 14px; color: #334155; margin: 18px 0 8px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 20px; }}
  .kpi {{ border: 1px solid #E2E8F0; border-radius: 8px; padding: 12px 14px; background: #fff; }}
  .kpi-label {{ font-size: 12px; color: #64748B; font-weight: 600; }}
  .kpi-val {{ font-size: 22px; font-weight: 700; color: {_esc(secondary)}; margin: 4px 0; }}
  .kpi-delta {{ font-size: 12px; color: #475569; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-bottom: 16px; }}
  th {{ background: {_esc(secondary)}; color: #fff; text-align: left; padding: 8px 10px; }}
  td {{ padding: 8px 10px; border-bottom: 1px solid #E2E8F0; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  td .sub {{ font-size: 11px; color: #64748B; }}
  .delta-pos {{ color: #15803D; font-weight: 600; }}
  .delta-neg {{ color: #B91C1C; font-weight: 600; }}
  .delta-muted {{ color: #64748B; }}
  .narratives, .issues, .freshness {{ padding-left: 18px; font-size: 13.5px; }}
  .narratives li {{ margin-bottom: 10px; }}
  .provenance {{ font-size: 11px; color: #64748B; font-family: ui-monospace, SFMono-Regular, monospace; }}
  .issue-blocking {{ color: #B91C1C; }}
  .issue-warning {{ color: #B45309; }}
  .footer {{ background: #F8FAFC; border-top: 1px solid #E2E8F0; padding: 14px 32px; font-size: 12px; color: #64748B; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }}
  @media print {{ body {{ background: #fff; }} .sheet {{ box-shadow: none; margin: 0; }} .btn-pdf {{ display: none; }} }}
</style>
</head>
<body>
<div class="sheet">
  <div class="header">
    <div class="brand-left">
      <div class="badge">{_esc(initials)}</div>
      <div>
        <h1>{_esc(agency['name'])} — {_esc(client['name'])}</h1>
        <div class="sub">{_esc(report_meta['title'])} • Version v{report_meta['version_number']} • Status: {_esc(report_meta['status'].upper())}</div>
      </div>
    </div>
    {pdf_btn}
  </div>
  <div class="body">
    <div class="meta-box">
      <div><strong>Reporting Period:</strong> {_esc(w['period_start'])} to {_esc(w['period_end'])} ({w['period_days']} days, {_esc(w['timezone'])})</div>
      <div><strong>Comparison Period:</strong> {_esc(w['prev_period_start'])} to {_esc(w['prev_period_end'])} ({_esc(w['comparison_mode'])})</div>
      <div><strong>Currency:</strong> {_esc(currency)} &nbsp;|&nbsp; <strong>Sources:</strong> {_esc(sources_str)} &nbsp;|&nbsp; <strong>Validation:</strong> {_esc(report_meta['validation_status'].upper())}</div>
    </div>

    <h2>Executive Summary</h2>
    {summary_paras}

    <h2>Key Performance Scorecard</h2>
    <div class="kpi-grid">{''.join(kpi_cards)}</div>
    {_render_svg_comparison_chart(metrics_payload['metrics'], primary)}

    <h2>Canonical Metrics & Period Comparison</h2>
    <table>
      <thead><tr><th>Metric</th><th>Source</th><th class="num">Current</th><th class="num">Previous</th><th class="num">Abs Delta</th><th class="num">% Change</th></tr></thead>
      <tbody>{_render_metric_rows_html(metrics_payload['metrics'], currency)}</tbody>
    </table>

    <h2>Channel Breakdowns</h2>
    {''.join(channel_sections) or '<p>No source-level rows.</p>'}

    <h2>Deterministic Commentary & Provenance</h2>
    <ul class="narratives">{''.join(narr_items) or '<li>No commentary generated.</li>'}</ul>

    <h2>Data Freshness & Validation</h2>
    <ul class="freshness">{''.join(freshness_rows)}</ul>
    {issues_html}
  </div>
  <div class="footer">
    <span>{_esc(agency.get('report_footer_text', 'Prepared with MetricBrief'))}</span>
    <span>Report ID: {_esc(report_meta['report_id'])} v{report_meta['version_number']}</span>
  </div>
</div>
</body>
</html>"""
