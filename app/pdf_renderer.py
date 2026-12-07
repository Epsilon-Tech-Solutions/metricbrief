"""Pure-Python PDF 1.4 generator for agency-branded multi-page MetricBrief reports."""

from __future__ import annotations

import re
import textwrap
from typing import Optional

from app.narratives import format_abs_change, format_metric_value, format_source_name

PAGE_WIDTH = 612.0
PAGE_HEIGHT = 792.0
MARGIN_X = 42.0
CONTENT_WIDTH = PAGE_WIDTH - (2 * MARGIN_X)
BOTTOM_LIMIT = 64.0


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    h = (hex_color or "#1D4ED8").strip().lstrip("#")
    if len(h) != 6:
        h = "1D4ED8"
    try:
        r = int(h[0:2], 16) / 255.0
        g = int(h[2:4], 16) / 255.0
        b = int(h[4:6], 16) / 255.0
        return round(r, 4), round(g, 4), round(b, 4)
    except ValueError:
        return 0.114, 0.306, 0.847


def _pdf_escape(text: str) -> str:
    """Encode Unicode string into WinAnsi-safe PDF literal string bytes."""
    normalized = (
        (text or "")
        .replace("\u2014", "--")
        .replace("\u2013", "-")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2022", "*")
    )
    out = []
    for ch in normalized:
        code = ord(ch)
        if ch in ("\\", "(", ")"):
            out.append("\\" + ch)
        elif 32 <= code <= 126:
            out.append(ch)
        elif ch == "£":
            out.append("\\243")
        elif ch == "€":
            out.append("\\200")
        elif 128 <= code <= 255:
            out.append(f"\\{code:03o}")
        else:
            out.append("?")
    return "".join(out)


class _PdfCanvas:
    def __init__(self, agency: dict, client: dict, report_meta: dict):
        self.agency = agency
        self.client = client
        self.meta = report_meta
        self.pages: list[list[str]] = []
        self.ops: list[str] = []
        self.y = PAGE_HEIGHT - 42.0
        self.primary_rgb = _hex_to_rgb(agency.get("brand_primary_color", "#1D4ED8"))
        self.secondary_rgb = _hex_to_rgb(agency.get("brand_secondary_color", "#0F172A"))
        self._start_page(first_page=True)

    def _start_page(self, first_page: bool = False) -> None:
        if self.ops:
            self.pages.append(self.ops)
        self.ops = []
        if first_page:
            self._draw_first_page_banner()
        else:
            self._draw_continuation_header()

    def ensure_space(self, needed_height: float) -> None:
        if self.y - needed_height < BOTTOM_LIMIT:
            self._start_page(first_page=False)

    def _rect(self, x: float, y: float, w: float, h: float, fill_rgb: Optional[tuple[float, float, float]] = None, stroke_rgb: Optional[tuple[float, float, float]] = None, line_w: float = 0.75) -> None:
        parts = ["q"]
        if fill_rgb is not None:
            parts.append(f"{fill_rgb[0]} {fill_rgb[1]} {fill_rgb[2]} rg")
        if stroke_rgb is not None:
            parts.append(f"{line_w} w {stroke_rgb[0]} {stroke_rgb[1]} {stroke_rgb[2]} RG")
        parts.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re")
        if fill_rgb is not None and stroke_rgb is not None:
            parts.append("B")
        elif fill_rgb is not None:
            parts.append("f")
        else:
            parts.append("S")
        parts.append("Q")
        self.ops.append(" ".join(parts))

    def _text(self, x: float, y: float, text: str, font: str = "F1", size: float = 10.0, rgb: tuple[float, float, float] = (0.1, 0.13, 0.18)) -> None:
        esc = _pdf_escape(text)
        self.ops.append(
            f"BT /{font} {size:.1f} Tf {rgb[0]} {rgb[1]} {rgb[2]} rg 1 0 0 1 {x:.2f} {y:.2f} Tm ({esc}) Tj ET"
        )

    def _line(self, x1: float, y1: float, x2: float, y2: float, rgb: tuple[float, float, float] = (0.85, 0.88, 0.92), width: float = 0.75) -> None:
        self.ops.append(
            f"q {width} w {rgb[0]} {rgb[1]} {rgb[2]} RG {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S Q"
        )

    def _draw_first_page_banner(self) -> None:
        banner_h = 88.0
        banner_y = PAGE_HEIGHT - banner_h
        self._rect(0, banner_y, PAGE_WIDTH, banner_h, fill_rgb=self.primary_rgb)

        # Agency monogram badge
        self._rect(MARGIN_X, banner_y + 22.0, 44.0, 44.0, fill_rgb=self.secondary_rgb)
        initials = (self.agency.get("logo_initials") or "MB")[:3]
        self._text(MARGIN_X + 10.0, banner_y + 39.0, initials, font="F2", size=15.0, rgb=(1.0, 1.0, 1.0))

        self._text(MARGIN_X + 58.0, banner_y + 52.0, self.agency.get("name", "MetricBrief Agency"), font="F2", size=14.0, rgb=(1.0, 1.0, 1.0))
        self._text(
            MARGIN_X + 58.0,
            banner_y + 34.0,
            f"Client Performance Brief: {self.client['name']}",
            font="F1",
            size=11.0,
            rgb=(0.94, 0.96, 1.0),
        )
        self._text(
            MARGIN_X + 58.0,
            banner_y + 18.0,
            f"Version v{self.meta['version_number']}  |  Status: {self.meta['status'].upper()}  |  Validation: {self.meta['validation_status'].upper()}",
            font="F3",
            size=8.5,
            rgb=(0.9, 0.94, 1.0),
        )
        self.y = banner_y - 20.0

    def _draw_continuation_header(self) -> None:
        y_top = PAGE_HEIGHT - 36.0
        self._rect(0, PAGE_HEIGHT - 44.0, PAGE_WIDTH, 44.0, fill_rgb=(0.96, 0.97, 0.99))
        self._text(
            MARGIN_X,
            y_top,
            f"{self.agency.get('name', 'MetricBrief')}  --  {self.client['name']} ({self.meta['period_start']} to {self.meta['period_end']})",
            font="F2",
            size=9.5,
            rgb=self.secondary_rgb,
        )
        self._text(
            PAGE_WIDTH - MARGIN_X - 95.0,
            y_top,
            f"v{self.meta['version_number']} | {self.meta['currency']}",
            font="F3",
            size=8.5,
            rgb=(0.4, 0.45, 0.52),
        )
        self._line(0, PAGE_HEIGHT - 44.0, PAGE_WIDTH, PAGE_HEIGHT - 44.0, rgb=self.primary_rgb, width=1.2)
        self.y = PAGE_HEIGHT - 64.0

    def add_section_heading(self, title: str) -> None:
        self.ensure_space(34.0)
        self._text(MARGIN_X, self.y, title, font="F2", size=12.5, rgb=self.secondary_rgb)
        self._line(MARGIN_X, self.y - 5.0, PAGE_WIDTH - MARGIN_X, self.y - 5.0, rgb=self.primary_rgb, width=1.2)
        self.y -= 20.0

    def add_wrapped_paragraph(self, text: str, font: str = "F1", size: float = 9.5, width_chars: int = 92, rgb: tuple[float, float, float] = (0.15, 0.19, 0.25), indent: float = 0.0) -> None:
        for para in (text or "").splitlines():
            if not para.strip():
                self.y -= 6.0
                continue
            lines = textwrap.wrap(para.strip(), width=width_chars) or [""]
            for line in lines:
                self.ensure_space(14.0)
                self._text(MARGIN_X + indent, self.y, line, font=font, size=size, rgb=rgb)
                self.y -= 13.0
        self.y -= 4.0

    def add_metadata_box(self, w: dict, sources: list[str]) -> None:
        self.ensure_space(68.0)
        box_h = 56.0
        self._rect(MARGIN_X, self.y - box_h + 10.0, CONTENT_WIDTH, box_h, fill_rgb=(0.96, 0.97, 0.99), stroke_rgb=(0.84, 0.87, 0.92))
        src_text = ", ".join(format_source_name(s) for s in sources) or "None"
        self._text(MARGIN_X + 10.0, self.y - 6.0, f"Reporting Window: {w['period_start']} to {w['period_end']} ({w['period_days']} days, {w['timezone']})", font="F2", size=9.0, rgb=self.secondary_rgb)
        self._text(MARGIN_X + 10.0, self.y - 21.0, f"Comparison Window: {w['prev_period_start']} to {w['prev_period_end']} ({w['comparison_mode']})", font="F1", size=9.0, rgb=(0.25, 0.3, 0.38))
        self._text(MARGIN_X + 10.0, self.y - 36.0, f"Currency: {self.meta['currency']}   |   Verified Sources: {src_text}", font="F1", size=9.0, rgb=(0.25, 0.3, 0.38))
        self.y -= (box_h + 6.0)

    def add_kpi_grid(self, metrics: list[dict], currency: str) -> None:
        featured = [m for m in metrics if m["metric_key"] in ("sessions", "users", "ad_spend", "clicks", "conversions", "cost_per_conversion")]
        self.ensure_space(135.0)
        cols = 3
        gap = 10.0
        card_w = (CONTENT_WIDTH - gap * (cols - 1)) / cols
        card_h = 52.0

        for idx, m in enumerate(featured[:6]):
            row_i = idx // cols
            col_i = idx % cols
            x = MARGIN_X + col_i * (card_w + gap)
            y_top = self.y - row_i * (card_h + 8.0)
            self._rect(x, y_top - card_h + 10.0, card_w, card_h, fill_rgb=(0.99, 0.99, 1.0), stroke_rgb=(0.84, 0.88, 0.93))
            self._text(x + 8.0, y_top - 4.0, m["display_name"][:24], font="F2", size=8.5, rgb=(0.35, 0.4, 0.48))
            val_str = format_metric_value(m["current_value"], m["unit_type"], currency, m["current_state"], m["decimals"])
            self._text(x + 8.0, y_top - 22.0, val_str, font="F2", size=13.0, rgb=self.secondary_rgb)
            if m["change_state"] == "ok" and m["pct_change"] is not None:
                delta_str = f"{m['pct_change']:+.1f}% vs prior"
                d_rgb = (0.05, 0.5, 0.28) if ((m["pct_change"] >= 0 and m["higher_is_better"]) or (m["pct_change"] < 0 and not m["higher_is_better"])) else (0.72, 0.14, 0.14)
            elif m["change_state"] == "zero_denominator":
                delta_str = "Prior: 0 (N/A %)"
                d_rgb = (0.4, 0.45, 0.52)
            else:
                delta_str = "Comparison N/A" if m["change_state"] == "na" else "Prior unavailable"
                d_rgb = (0.4, 0.45, 0.52)
            self._text(x + 8.0, y_top - 36.0, delta_str, font="F1", size=8.0, rgb=d_rgb)

        rows_used = (min(len(featured), 6) + cols - 1) // cols
        self.y -= rows_used * (card_h + 8.0) + 8.0

    def add_comparison_bar_chart(self, metrics: list[dict], currency: str) -> None:
        chart_keys = ("sessions", "users", "clicks", "conversions", "ad_spend")
        items = [m for m in metrics if m["metric_key"] in chart_keys and m["current_state"] in ("ok", "zero")]
        if not items:
            return
        chart_h = 132.0
        self.ensure_space(chart_h + 26.0)
        self._text(MARGIN_X, self.y, "Period Comparison Chart (Normalized Scale: Current vs Prior = 100%)", font="F2", size=10.0, rgb=self.secondary_rgb)
        self.y -= 12.0
        box_bottom = self.y - chart_h + 10.0
        self._rect(MARGIN_X, box_bottom, CONTENT_WIDTH, chart_h, fill_rgb=(0.98, 0.99, 1.0), stroke_rgb=(0.86, 0.89, 0.93))

        # Legend
        self._rect(MARGIN_X + 12.0, box_bottom + chart_h - 16.0, 9.0, 9.0, fill_rgb=self.primary_rgb)
        self._text(MARGIN_X + 25.0, box_bottom + chart_h - 15.0, "Current Period", font="F1", size=8.0)
        self._rect(MARGIN_X + 105.0, box_bottom + chart_h - 16.0, 9.0, 9.0, fill_rgb=(0.72, 0.77, 0.84))
        self._text(MARGIN_X + 118.0, box_bottom + chart_h - 15.0, "Previous Period", font="F1", size=8.0)

        bar_area_top = box_bottom + chart_h - 28.0
        bar_area_bottom = box_bottom + 24.0
        max_bar_h = bar_area_top - bar_area_bottom
        slot_w = (CONTENT_WIDTH - 24.0) / max(len(items), 1)

        for i, m in enumerate(items):
            cur = float(m["current_value"] or 0.0)
            prev = float(m["previous_value"] or 0.0) if m["previous_state"] in ("ok", "zero") else 0.0
            local_max = max(cur, prev, 1.0)
            cur_h = max(2.0, (cur / local_max) * max_bar_h)
            prev_h = max(2.0, (prev / local_max) * max_bar_h) if m["previous_state"] in ("ok", "zero") else 0.0
            cx = MARGIN_X + 20.0 + i * slot_w

            if prev_h > 0:
                self._rect(cx, bar_area_bottom, 16.0, prev_h, fill_rgb=(0.72, 0.77, 0.84))
            self._rect(cx + 20.0, bar_area_bottom, 16.0, cur_h, fill_rgb=self.primary_rgb)
            self._text(cx - 2.0, box_bottom + 10.0, m["display_name"][:14], font="F2", size=7.5, rgb=(0.25, 0.3, 0.38))

        self.y = box_bottom - 16.0

    def add_metrics_table(self, title: str, rows: list[dict], currency: str) -> None:
        self.add_section_heading(title)
        col_x = [MARGIN_X, MARGIN_X + 128.0, MARGIN_X + 215.0, MARGIN_X + 292.0, MARGIN_X + 368.0, MARGIN_X + 448.0]
        headers = ["Metric", "Source", "Current", "Previous", "Abs Delta", "% Change"]

        def draw_table_header():
            self.ensure_space(34.0)
            self._rect(MARGIN_X, self.y - 14.0, CONTENT_WIDTH, 18.0, fill_rgb=self.secondary_rgb)
            for hx, htitle in zip(col_x, headers):
                self._text(hx + 4.0, self.y - 9.0, htitle, font="F2", size=8.0, rgb=(1.0, 1.0, 1.0))
            self.y -= 20.0

        draw_table_header()
        for idx, m in enumerate(rows):
            if self.y - 18.0 < BOTTOM_LIMIT:
                self._start_page(first_page=False)
                draw_table_header()
            if idx % 2 == 1:
                self._rect(MARGIN_X, self.y - 12.0, CONTENT_WIDTH, 16.0, fill_rgb=(0.96, 0.97, 0.99))

            cur_s = format_metric_value(m["current_value"], m["unit_type"], currency, m["current_state"], m["decimals"])
            prev_s = format_metric_value(m["previous_value"], m["unit_type"], currency, m["previous_state"], m["decimals"])
            abs_s = format_abs_change(m["abs_change"], m["unit_type"], currency, m["change_state"], m["decimals"])
            if m["change_state"] == "ok" and m["pct_change"] is not None:
                pct_s = f"{m['pct_change']:+.1f}%"
            elif m["change_state"] == "zero_denominator":
                pct_s = "N/A (0 base)"
            elif m["change_state"] == "na":
                pct_s = "N/A"
            else:
                pct_s = "Unavailable"

            src_s = format_source_name(m["source_provider"].split(",")[0].strip())[:16]
            vals = [m["display_name"][:22], src_s, cur_s[:14], prev_s[:14], abs_s[:14], pct_s[:14]]
            for vx, val in zip(col_x, vals):
                self._text(vx + 4.0, self.y - 8.0, val, font="F1", size=8.0, rgb=(0.15, 0.18, 0.24))
            self._line(MARGIN_X, self.y - 12.0, PAGE_WIDTH - MARGIN_X, self.y - 12.0, rgb=(0.9, 0.92, 0.95), width=0.4)
            self.y -= 16.0
        self.y -= 10.0

    def finalize_pdf_bytes(self) -> bytes:
        if self.ops:
            self.pages.append(self.ops)
        total_pages = len(self.pages)
        footer_text = self.agency.get("report_footer_text", "Prepared with MetricBrief")

        # Add footer to every page
        finalized_streams: list[bytes] = []
        for idx, page_ops in enumerate(self.pages, start=1):
            ops = list(page_ops)
            ops.append(f"q 0.6 w 0.82 0.85 0.9 RG {MARGIN_X:.2f} 44.00 m {PAGE_WIDTH - MARGIN_X:.2f} 44.00 l S Q")
            esc_foot = _pdf_escape(f"{footer_text[:72]}  |  Report {self.meta['report_id']} v{self.meta['version_number']}")
            esc_pg = _pdf_escape(f"Page {idx} of {total_pages}")
            ops.append(f"BT /F1 8.0 Tf 0.42 0.47 0.54 rg 1 0 0 1 {MARGIN_X:.2f} 30.00 Tm ({esc_foot}) Tj ET")
            ops.append(f"BT /F2 8.0 Tf 0.42 0.47 0.54 rg 1 0 0 1 {PAGE_WIDTH - MARGIN_X - 58.0:.2f} 30.00 Tm ({esc_pg}) Tj ET")
            finalized_streams.append("\n".join(ops).encode("latin-1", errors="replace"))

        # Assemble PDF 1.4 objects
        objects: list[bytes] = []

        # 1: Catalog, 2: Pages, 3: F1 Helvetica, 4: F2 Helvetica-Bold, 5: F3 Courier
        page_obj_nums = []
        next_obj = 6
        for _ in finalized_streams:
            page_obj_nums.append(next_obj)
            next_obj += 2  # page dict + content stream

        kids_str = " ".join(f"{n} 0 R" for n in page_obj_nums)
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        objects.append(f"<< /Type /Pages /Kids [ {kids_str} ] /Count {total_pages} >>".encode("ascii"))
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>")

        for idx, stream_bytes in enumerate(finalized_streams):
            page_num = page_obj_nums[idx]
            content_num = page_num + 1
            page_dict = (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {int(PAGE_WIDTH)} {int(PAGE_HEIGHT)}] "
                f"/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> "
                f"/Contents {content_num} 0 R >>"
            ).encode("ascii")
            stream_obj = (
                f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
                + stream_bytes
                + b"\nendstream"
            )
            objects.append(page_dict)
            objects.append(stream_obj)

        buf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for obj_id, obj_body in enumerate(objects, start=1):
            offsets.append(len(buf))
            buf.extend(f"{obj_id} 0 obj\n".encode("ascii"))
            buf.extend(obj_body)
            buf.extend(b"\nendobj\n")

        xref_offset = len(buf)
        buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        buf.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
        buf.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(buf)


def render_report_pdf(
    *,
    agency: dict,
    client: dict,
    report_meta: dict,
    metrics_payload: dict,
    validation_payload: dict,
    narratives: list[dict],
    executive_summary: str,
) -> bytes:
    """Render complete multi-page agency-branded PDF document."""
    canvas = _PdfCanvas(agency, client, report_meta)
    w = metrics_payload["windows"]
    currency = metrics_payload["currency"]

    canvas.add_metadata_box(w, metrics_payload["sources_used"])

    canvas.add_section_heading("Executive Summary")
    canvas.add_wrapped_paragraph(executive_summary, font="F1", size=9.5, width_chars=92)

    canvas.add_section_heading("Key Performance Scorecard")
    canvas.add_kpi_grid(metrics_payload["metrics"], currency)
    canvas.add_comparison_bar_chart(metrics_payload["metrics"], currency)

    # Guarantee detailed tables & commentary flow cleanly across pages with automatic page breaks
    canvas.add_metrics_table("Canonical Performance Metrics & Comparisons", metrics_payload["metrics"], currency)

    for src_name, src_rows in metrics_payload.get("by_source", {}).items():
        if src_rows:
            canvas.add_metrics_table(f"Source Breakdown: {format_source_name(src_name)}", src_rows, currency)

    canvas.add_section_heading("Deterministic Factual Commentary & Provenance")
    if not narratives:
        canvas.add_wrapped_paragraph("No deterministic narrative statements generated for this window.", font="F1", size=9.0)
    else:
        for item in narratives:
            metrics_ref = ", ".join(item["metric_ids"])
            sources_ref = ", ".join(item["sources"])
            canvas.add_wrapped_paragraph(
                f"* {item['text']}",
                font="F1",
                size=9.2,
                width_chars=90,
                indent=4.0,
            )
            canvas.add_wrapped_paragraph(
                f"  [metrics: {metrics_ref} | sources: {sources_ref} | window: {item['window_label']}]",
                font="F3",
                size=7.5,
                width_chars=98,
                rgb=(0.42, 0.47, 0.54),
                indent=8.0,
            )

    canvas.add_section_heading("Data Validation, Freshness & Governance")
    freshness = validation_payload.get("freshness_by_source", {})
    for src, info in freshness.items():
        canvas.add_wrapped_paragraph(
            f"* {format_source_name(src)}: status={info['status']} | observed {info['observed_days']}/{info['expected_days']} days | last_sync={info['last_synced_at'] or 'n/a'}",
            font="F1",
            size=8.8,
            width_chars=94,
            indent=4.0,
        )
    for iss in validation_payload.get("issues", []):
        canvas.add_wrapped_paragraph(
            f"[{iss['severity'].upper()}] {iss['code']}: {iss['message']}",
            font="F1",
            size=8.6,
            width_chars=94,
            rgb=(0.68, 0.14, 0.14) if iss["severity"] == "blocking" else (0.58, 0.36, 0.04),
            indent=4.0,
        )
    if report_meta.get("warnings_acknowledged"):
        canvas.add_wrapped_paragraph(
            f"Operator warning acknowledgment recorded: {report_meta.get('ack_note') or 'Acknowledged'} ({report_meta.get('acknowledged_at') or ''})",
            font="F2",
            size=8.5,
            width_chars=94,
            rgb=(0.12, 0.4, 0.25),
        )

    return canvas.finalize_pdf_bytes()


def extract_pdf_text_for_checks(pdf_bytes: bytes) -> str:
    """Decode PDF literal text operators from uncompressed PDF streams for validation & testing."""
    raw = pdf_bytes.decode("latin-1", errors="replace")
    parts = []
    for m in re.finditer(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", raw):
        s = m.group(1)
        s = s.replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
        s = s.replace("\\243", "£").replace("\\200", "€")
        parts.append(s)
    return "\n".join(parts)
