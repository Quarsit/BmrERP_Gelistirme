"""Merkezi filtre uyumlu Excel (.xlsx) ve PDF (.pdf) raporlama altyapısı.

Tüm MermerERP liste ekranları kurumsal başlık, aktif firma ünvanı, rapor tarihi,
uygulanan filtre özeti, Türkçe sayı/para birimi formatlama ve alt toplam satırları
için bu modüldeki ortak yardımcıları kullanır.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from flask import Response, send_file
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.auth import get_active_firma
from core.utils import format_tr_date, format_tr_number

EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_MIME = "application/pdf"

_PDF_FONT_CACHE: tuple[str, str] | None = None


@dataclass(frozen=True, slots=True)
class ReportColumn:
    """Rapor tablosu sütun tanımı."""

    label: str
    align: str = "left"  # left | right | center
    num_format: str | None = None  # Excel sayı biçimi (ör. "#,##0.00", "#,##0.000", "#,##0")
    pdf_decimals: int | None = None  # PDF tarafında Decimal yuvarlama hane sayısı
    weight: int = 10  # PDF sütun genişlik ağırlığı (tam sayı)
    min_excel_width: int = 10
    max_excel_width: int = 42


@dataclass(frozen=True, slots=True)
class ReportSection:
    """Çok sayfalı (Excel sekmesi) / çok tablolu (PDF alt bölümü) ek rapor tablosu tanımı."""

    title: str
    columns: Sequence[ReportColumn]
    rows: Sequence[Sequence[Any]]
    totals_row: Sequence[Any] | None = None
    totals_rows: Sequence[Sequence[Any]] | None = None
    sheet_name: str | None = None
    filter_summary: str | None = None


def build_filter_summary(pairs: Sequence[tuple[str, str | None]]) -> str:
    """Aktif filtre çiftlerini okunabilir özet metnine dönüştürür."""
    parts = [
        f"{label}: {str(val).strip()}"
        for label, val in pairs
        if val is not None and str(val).strip() != ""
    ]
    if not parts:
        return "Filtre Uygulanmadı (Tüm Kayıtlar)"
    return "  |  ".join(parts)


def resolve_company_name(company_name: str | None = None) -> str:
    """Aktif seçili firmanın ünvanını döndürür."""
    if company_name and company_name.strip():
        return company_name.strip()
    firma = get_active_firma()
    if firma is not None and (firma.unvan or "").strip():
        return firma.unvan.strip()
    return "MERMER ERP A.Ş."


def _format_report_timestamp(report_date: datetime | date | str | None) -> str:
    if report_date is None:
        return datetime.now().strftime("%d.%m.%Y %H:%M")
    if isinstance(report_date, datetime):
        return report_date.strftime("%d.%m.%Y %H:%M")
    if isinstance(report_date, date):
        return report_date.strftime("%d.%m.%Y")
    return str(report_date)


def _normalize_totals_rows(
    totals_row: Sequence[Any] | None = None,
    totals_rows: Sequence[Sequence[Any]] | None = None,
) -> list[list[Any]]:
    out: list[list[Any]] = []
    if totals_row is not None:
        out.append(list(totals_row))
    if totals_rows:
        for row in totals_rows:
            out.append(list(row))
    return out


def _safe_excel_text(value: Any) -> Any:
    """Excel formül enjeksiyonuna karşı tehlikeli önekleri tek tırnakla etkisizleştirir."""
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _sanitize_excel_row(row: Sequence[Any]) -> list[Any]:
    return [_safe_excel_text(v) for v in row]


def _sanitize_sheet_name(title: str) -> str:
    invalid = set('[]:*?/\\')
    cleaned = "".join(ch for ch in (title or "Rapor") if ch not in invalid).strip()
    return (cleaned or "Rapor")[:31]


def _display_width_estimate(value: Any, col: ReportColumn) -> int:
    if value is None:
        return 0
    if isinstance(value, Decimal):
        dec = col.pdf_decimals if col.pdf_decimals is not None else 2
        return len(format_tr_number(value, decimals=dec)) + 2
    if isinstance(value, (date, datetime)):
        return 12
    lines = str(value).splitlines() or [""]
    return max(len(line) for line in lines)


# ============================================================================
# 1. EXCEL (.xlsx) DIŞA AKTARIM (openpyxl)
# ============================================================================


def _populate_excel_worksheet(
    ws: Any,
    *,
    title: str,
    columns: Sequence[ReportColumn],
    rows: Sequence[Sequence[Any]],
    totals_row: Sequence[Any] | None,
    totals_rows: Sequence[Sequence[Any]] | None,
    resolved_company: str,
    date_text: str,
    filter_text: str,
) -> None:
    col_count = max(len(columns), 1)
    last_col_letter = get_column_letter(col_count)

    # Stil tanımları (SAP Fiori Morning Horizon kurumsal palet)
    font_company = Font(name="Calibri", size=13, bold=True, color="1D2D3E")
    font_title = Font(name="Calibri", size=11, bold=True, color="0057D2")
    font_meta = Font(name="Calibri", size=9, italic=True, color="556B82")
    font_header = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_data = Font(name="Calibri", size=10, color="1D2D3E")
    font_total = Font(name="Calibri", size=10, bold=True, color="1D2D3E")

    fill_company = PatternFill(start_color="EBF5FF", end_color="EBF5FF", fill_type="solid")
    fill_header = PatternFill(start_color="1D2D3E", end_color="1D2D3E", fill_type="solid")
    fill_zebra = PatternFill(start_color="F7F9FB", end_color="F7F9FB", fill_type="solid")
    fill_total = PatternFill(start_color="EBF5FF", end_color="EBF5FF", fill_type="solid")

    thin_side = Side(style="thin", color="DCE3EA")
    header_side = Side(style="thin", color="1D2D3E")
    total_top = Side(style="medium", color="0057D2")
    total_bottom = Side(style="thin", color="0057D2")

    border_data = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    border_header = Border(left=header_side, right=header_side, top=header_side, bottom=header_side)
    border_total = Border(left=thin_side, right=thin_side, top=total_top, bottom=total_bottom)

    # Üst Kurumsal Başlık Bloğu (Satır 1-3)
    ws.merge_cells(f"A1:{last_col_letter}1")
    c_comp = ws["A1"]
    c_comp.value = resolved_company
    c_comp.font = font_company
    c_comp.fill = fill_company
    c_comp.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 26

    ws.merge_cells(f"A2:{last_col_letter}2")
    c_title = ws["A2"]
    c_title.value = f"{title}   —   Rapor Tarihi: {date_text}"
    c_title.font = font_title
    c_title.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 21

    ws.merge_cells(f"A3:{last_col_letter}3")
    c_meta = ws["A3"]
    c_meta.value = f"Uygulanan Filtreler: {filter_text}   |   Kayıt Sayısı: {len(rows)}"
    c_meta.font = font_meta
    c_meta.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[3].height = 18

    ws.row_dimensions[4].height = 8

    # Satır 5: Tablo Başlıkları
    header_row_idx = 5
    ws.row_dimensions[header_row_idx].height = 24
    col_widths: list[int] = [len(col.label) + 4 for col in columns]

    for col_idx, col in enumerate(columns, start=1):
        cell = ws.cell(row=header_row_idx, column=col_idx, value=col.label)
        cell.font = font_header
        cell.fill = fill_header
        cell.border = border_header
        cell.alignment = Alignment(
            horizontal=col.align if col.align in ("left", "right", "center") else "left",
            vertical="center",
            wrap_text=True,
        )

    ws.freeze_panes = f"A{header_row_idx + 1}"

    # Veri Satırları
    current_row = header_row_idx + 1
    if not rows:
        ws.merge_cells(f"A{current_row}:{last_col_letter}{current_row}")
        empty_cell = ws.cell(
            row=current_row,
            column=1,
            value="Seçili filtre kriterlerine uygun kayıt bulunamadı.",
        )
        empty_cell.font = font_meta
        empty_cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[current_row].height = 22
        current_row += 1
    else:
        for row_num, row_values in enumerate(rows):
            is_zebra = row_num % 2 == 1
            ws.row_dimensions[current_row].height = 20
            for col_idx, col in enumerate(columns, start=1):
                raw_val = row_values[col_idx - 1] if col_idx - 1 < len(row_values) else ""
                cell_val: Any
                if isinstance(raw_val, (date, datetime)):
                    cell_val = format_tr_date(raw_val)
                elif col.num_format == "General" and isinstance(raw_val, Decimal):
                    cell_val = (
                        int(raw_val)
                        if raw_val == raw_val.to_integral_value()
                        else raw_val.normalize()
                    )
                else:
                    cell_val = raw_val
                cell = ws.cell(row=current_row, column=col_idx, value=cell_val)
                cell.font = font_data
                cell.border = border_data
                if is_zebra:
                    cell.fill = fill_zebra
                cell.alignment = Alignment(
                    horizontal=col.align if col.align in ("left", "right", "center") else "left",
                    vertical="center",
                    wrap_text=False,
                )
                if col.num_format == "General":
                    cell.number_format = "General"
                elif isinstance(cell_val, Decimal):
                    cell.number_format = col.num_format or "#,##0.00"
                elif isinstance(cell_val, int) and not isinstance(cell_val, bool) and col.num_format:
                    cell.number_format = col.num_format

                est = _display_width_estimate(raw_val, col)
                if est > col_widths[col_idx - 1]:
                    col_widths[col_idx - 1] = est
            current_row += 1

    # Alt Toplam Satırları
    all_totals = _normalize_totals_rows(totals_row=totals_row, totals_rows=totals_rows)
    for tot_row in all_totals:
        ws.row_dimensions[current_row].height = 22
        for col_idx, col in enumerate(columns, start=1):
            raw_val = tot_row[col_idx - 1] if col_idx - 1 < len(tot_row) else ""
            cell = ws.cell(row=current_row, column=col_idx, value=raw_val)
            cell.font = font_total
            cell.fill = fill_total
            cell.border = border_total
            cell.alignment = Alignment(
                horizontal=col.align if col.align in ("left", "right", "center") else "left",
                vertical="center",
            )
            if isinstance(raw_val, Decimal):
                cell.number_format = col.num_format or "#,##0.00"
            elif isinstance(raw_val, int) and not isinstance(raw_val, bool) and col.num_format:
                cell.number_format = col.num_format

            est = _display_width_estimate(raw_val, col)
            if est > col_widths[col_idx - 1]:
                col_widths[col_idx - 1] = est
        current_row += 1

    # Otomatik Sütun Genişlikleri
    for col_idx, col in enumerate(columns, start=1):
        width = max(col.min_excel_width, min(col.max_excel_width, col_widths[col_idx - 1] + 3))
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    # A4 Yatay Yazdırma Ayarları
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def export_table_to_excel(
    *,
    title: str,
    columns: Sequence[ReportColumn],
    rows: Sequence[Sequence[Any]],
    totals_row: Sequence[Any] | None = None,
    totals_rows: Sequence[Sequence[Any]] | None = None,
    company_name: str | None = None,
    report_date: datetime | date | str | None = None,
    filter_summary: str | None = None,
    sheet_name: str | None = None,
    extra_sections: Sequence[ReportSection] | None = None,
) -> BytesIO:
    """Tablo verilerini kurumsal başlık, Türkçe sayı formatları ve alt toplamlarla .xlsx üretir."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = _sanitize_sheet_name(sheet_name or title)

    safe_title = _safe_excel_text(title)
    resolved_company = _safe_excel_text(resolve_company_name(company_name))
    date_text = _format_report_timestamp(report_date)
    filter_text = _safe_excel_text(
        (filter_summary or "").strip() or "Filtre Uygulanmadı (Tüm Kayıtlar)"
    )
    safe_columns = [replace(col, label=_safe_excel_text(col.label)) for col in columns]
    safe_rows = [_sanitize_excel_row(r) for r in rows]
    safe_totals_row = _sanitize_excel_row(totals_row) if totals_row is not None else None
    safe_totals_rows = (
        [_sanitize_excel_row(r) for r in totals_rows] if totals_rows is not None else None
    )

    _populate_excel_worksheet(
        ws,
        title=safe_title,
        columns=safe_columns,
        rows=safe_rows,
        totals_row=safe_totals_row,
        totals_rows=safe_totals_rows,
        resolved_company=resolved_company,
        date_text=date_text,
        filter_text=filter_text,
    )

    for sec in extra_sections or ():
        sec_ws = wb.create_sheet(title=_sanitize_sheet_name(sec.sheet_name or sec.title))
        sec_filter = _safe_excel_text((sec.filter_summary or filter_text).strip() or filter_text)
        _populate_excel_worksheet(
            sec_ws,
            title=_safe_excel_text(sec.title),
            columns=[replace(col, label=_safe_excel_text(col.label)) for col in sec.columns],
            rows=[_sanitize_excel_row(r) for r in sec.rows],
            totals_row=_sanitize_excel_row(sec.totals_row) if sec.totals_row is not None else None,
            totals_rows=(
                [_sanitize_excel_row(r) for r in sec.totals_rows]
                if sec.totals_rows is not None
                else None
            ),
            resolved_company=resolved_company,
            date_text=date_text,
            filter_text=sec_filter,
        )

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    return output


# ============================================================================
# 2. PDF (.pdf) DIŞA AKTARIM (ReportLab + UTF-8 Türkçe Font + Sayfa No)
# ============================================================================


def _register_turkish_fonts() -> tuple[str, str]:
    """UTF-8 Türkçe karakter (ÇĞİÖŞÜçğıöşü) destekli TrueType font çiftini kaydeder."""
    global _PDF_FONT_CACHE  # noqa: PLW0603
    if _PDF_FONT_CACHE is not None:
        return _PDF_FONT_CACHE

    candidates = [
        (Path(r"C:\Windows\Fonts\segoeui.ttf"), Path(r"C:\Windows\Fonts\segoeuib.ttf")),
        (Path(r"C:\Windows\Fonts\arial.ttf"), Path(r"C:\Windows\Fonts\arialbd.ttf")),
        (Path(r"C:\Windows\Fonts\tahoma.ttf"), Path(r"C:\Windows\Fonts\tahomabd.ttf")),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ),
        (
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ),
    ]

    for reg_path, bold_path in candidates:
        if reg_path.exists():
            try:
                regular_name = "MermerSans"
                bold_name = "MermerSans-Bold"
                if regular_name not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont(regular_name, str(reg_path)))
                if bold_path.exists():
                    if bold_name not in pdfmetrics.getRegisteredFontNames():
                        pdfmetrics.registerFont(TTFont(bold_name, str(bold_path)))
                else:
                    bold_name = regular_name
                registerFontFamily(
                    regular_name,
                    normal=regular_name,
                    bold=bold_name,
                    italic=regular_name,
                    boldItalic=bold_name,
                )
                _PDF_FONT_CACHE = (regular_name, bold_name)
                return _PDF_FONT_CACHE
            except Exception:  # noqa: BLE001
                continue

    _PDF_FONT_CACHE = ("Helvetica", "Helvetica-Bold")
    return _PDF_FONT_CACHE


class _NumberedCanvas(canvas.Canvas):
    """Her sayfanın altına firma bilgisi ve 'Sayfa X / Y' numarası basan PDF tuvali."""

    def __init__(self, *args: Any, footer_left: str = "", font_name: str = "Helvetica", **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict[str, Any]] = []
        self._footer_left = footer_left
        self._font_name = font_name

    def showPage(self) -> None:  # noqa: N802
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count: int) -> None:
        width = self._pagesize[0]
        margin_x = 12 * mm
        y_line = 11.5 * mm
        y_text = 7.5 * mm

        self.saveState()
        self.setStrokeColor(colors.HexColor("#DCE3EA"))
        self.setLineWidth(0.6)
        self.line(margin_x, y_line, width - margin_x, y_line)

        self.setFont(self._font_name, 7.5)
        self.setFillColor(colors.HexColor("#556B82"))
        self.drawString(margin_x, y_text, self._footer_left)
        self.drawRightString(width - margin_x, y_text, f"Sayfa {self._pageNumber} / {page_count}")
        self.restoreState()


def _format_pdf_cell_text(value: Any, col: ReportColumn) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, Decimal):
        decimals = col.pdf_decimals if col.pdf_decimals is not None else 2
        return format_tr_number(value, decimals=decimals)
    if isinstance(value, bool):
        return "Evet" if value else "Hayır"
    if isinstance(value, int):
        return format_tr_number(value, decimals=0) if col.num_format else str(value)
    if isinstance(value, (date, datetime)):
        return format_tr_date(value)
    return str(value)


def _build_pdf_table(
    *,
    doc_width: float,
    columns: Sequence[ReportColumn],
    rows: Sequence[Sequence[Any]],
    totals_row: Sequence[Any] | None,
    totals_rows: Sequence[Sequence[Any]] | None,
    header_styles: dict[str, ParagraphStyle],
    cell_styles: dict[str, ParagraphStyle],
    total_styles: dict[str, ParagraphStyle],
) -> Table:
    total_weight = sum(max(1, col.weight) for col in columns) or 1
    col_widths = [(doc_width * max(1, col.weight)) / total_weight for col in columns]

    header_cells = [
        Paragraph(xml_escape(col.label), header_styles.get(col.align, header_styles["left"]))
        for col in columns
    ]
    table_rows: list[list[Any]] = [header_cells]

    if not rows:
        empty_row = [
            Paragraph(
                "Seçili filtre kriterlerine uygun kayıt bulunamadı.",
                cell_styles["center"],
            )
        ] + ["" for _ in range(max(len(columns) - 1, 0))]
        table_rows.append(empty_row)
    else:
        for row_values in rows:
            pdf_row: list[Any] = []
            for col_idx, col in enumerate(columns):
                raw_val = row_values[col_idx] if col_idx < len(row_values) else ""
                text = _format_pdf_cell_text(raw_val, col)
                escaped = xml_escape(text).replace("\n", "<br/>")
                pdf_row.append(
                    Paragraph(escaped, cell_styles.get(col.align, cell_styles["left"]))
                )
            table_rows.append(pdf_row)

    all_totals = _normalize_totals_rows(totals_row=totals_row, totals_rows=totals_rows)
    totals_start_idx = len(table_rows)
    for tot_row in all_totals:
        pdf_tot: list[Any] = []
        for col_idx, col in enumerate(columns):
            raw_val = tot_row[col_idx] if col_idx < len(tot_row) else ""
            text = _format_pdf_cell_text(raw_val, col)
            escaped = xml_escape(text).replace("\n", "<br/>")
            pdf_tot.append(
                Paragraph(escaped, total_styles.get(col.align, total_styles["left"]))
            )
        table_rows.append(pdf_tot)

    table = Table(table_rows, colWidths=col_widths, repeatRows=1)
    style_cmds: list[tuple[Any, ...]] = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1D2D3E")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, 0), 5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 1), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 3.5),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#DCE3EA")),
    ]

    if not rows:
        style_cmds.append(("SPAN", (0, 1), (-1, 1)))
    else:
        for r_idx in range(1, totals_start_idx):
            if r_idx % 2 == 0:
                style_cmds.append(("BACKGROUND", (0, r_idx), (-1, r_idx), colors.HexColor("#F7F9FB")))

    if all_totals:
        style_cmds.extend(
            [
                ("BACKGROUND", (0, totals_start_idx), (-1, -1), colors.HexColor("#EBF5FF")),
                ("LINEABOVE", (0, totals_start_idx), (-1, totals_start_idx), 1.1, colors.HexColor("#0057D2")),
                ("LINEBELOW", (0, -1), (-1, -1), 0.9, colors.HexColor("#0057D2")),
                ("TOPPADDING", (0, totals_start_idx), (-1, -1), 4.5),
                ("BOTTOMPADDING", (0, totals_start_idx), (-1, -1), 4.5),
            ]
        )

    table.setStyle(TableStyle(style_cmds))
    return table


def export_table_to_pdf(
    *,
    title: str,
    columns: Sequence[ReportColumn],
    rows: Sequence[Sequence[Any]],
    totals_row: Sequence[Any] | None = None,
    totals_rows: Sequence[Sequence[Any]] | None = None,
    company_name: str | None = None,
    report_date: datetime | date | str | None = None,
    filter_summary: str | None = None,
    orientation: str = "landscape",
    extra_sections: Sequence[ReportSection] | None = None,
) -> BytesIO:
    """Tablo verilerini Türkçe UTF-8 destekli, kurumsal başlıklı, sayfa numaralı PDF'e dönüştürür."""
    regular_font, bold_font = _register_turkish_fonts()
    resolved_company = resolve_company_name(company_name)
    date_text = _format_report_timestamp(report_date)
    filter_text = (filter_summary or "").strip() or "Filtre Uygulanmadı (Tüm Kayıtlar)"

    pagesize = landscape(A4) if orientation.lower() != "portrait" else A4
    output = BytesIO()
    doc = SimpleDocTemplate(
        output,
        pagesize=pagesize,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=12 * mm,
        bottomMargin=16 * mm,
        title=title,
        author=resolved_company,
    )

    style_company = ParagraphStyle(
        "MermerCompany",
        fontName=bold_font,
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#1D2D3E"),
    )
    style_title = ParagraphStyle(
        "MermerTitle",
        fontName=bold_font,
        fontSize=10,
        leading=13,
        textColor=colors.HexColor("#0057D2"),
    )
    style_meta = ParagraphStyle(
        "MermerMeta",
        fontName=regular_font,
        fontSize=8,
        leading=11,
        textColor=colors.HexColor("#556B82"),
    )

    align_map = {"left": TA_LEFT, "right": TA_RIGHT, "center": TA_CENTER}
    header_styles = {
        key: ParagraphStyle(
            f"MermerTh_{key}",
            fontName=bold_font,
            fontSize=7.5,
            leading=9.5,
            alignment=align_val,
            textColor=colors.white,
        )
        for key, align_val in align_map.items()
    }
    cell_styles = {
        key: ParagraphStyle(
            f"MermerTd_{key}",
            fontName=regular_font,
            fontSize=7.2,
            leading=9.2,
            alignment=align_val,
            textColor=colors.HexColor("#1D2D3E"),
        )
        for key, align_val in align_map.items()
    }
    total_styles = {
        key: ParagraphStyle(
            f"MermerTot_{key}",
            fontName=bold_font,
            fontSize=7.5,
            leading=9.5,
            alignment=align_val,
            textColor=colors.HexColor("#1D2D3E"),
        )
        for key, align_val in align_map.items()
    }

    story: list[Any] = [
        Paragraph(xml_escape(resolved_company), style_company),
        Paragraph(
            f"{xml_escape(title)} &nbsp;&mdash;&nbsp; Rapor Tarihi: {xml_escape(date_text)}",
            style_title,
        ),
        Paragraph(
            f"<b>Uygulanan Filtreler:</b> {xml_escape(filter_text)} &nbsp;&bull;&nbsp; "
            f"<b>Kayıt Sayısı:</b> {len(rows)}",
            style_meta,
        ),
        Spacer(1, 3.5 * mm),
        _build_pdf_table(
            doc_width=doc.width,
            columns=columns,
            rows=rows,
            totals_row=totals_row,
            totals_rows=totals_rows,
            header_styles=header_styles,
            cell_styles=cell_styles,
            total_styles=total_styles,
        ),
    ]

    for sec in extra_sections or ():
        sec_filter = (sec.filter_summary or filter_text).strip() or filter_text
        story.extend(
            [
                Spacer(1, 6 * mm),
                Paragraph(xml_escape(sec.title), style_title),
                Paragraph(
                    f"<b>Özet:</b> {xml_escape(sec_filter)} &nbsp;&bull;&nbsp; "
                    f"<b>Kayıt Sayısı:</b> {len(sec.rows)}",
                    style_meta,
                ),
                Spacer(1, 2.5 * mm),
                _build_pdf_table(
                    doc_width=doc.width,
                    columns=sec.columns,
                    rows=sec.rows,
                    totals_row=sec.totals_row,
                    totals_rows=sec.totals_rows,
                    header_styles=header_styles,
                    cell_styles=cell_styles,
                    total_styles=total_styles,
                ),
            ]
        )

    footer_left = f"MermerERP  •  {resolved_company}  •  {date_text}"

    def _canvas_factory(*args: Any, **kwargs: Any) -> _NumberedCanvas:
        return _NumberedCanvas(
            *args,
            footer_left=footer_left,
            font_name=regular_font,
            **kwargs,
        )

    doc.build(story, canvasmaker=_canvas_factory)
    output.seek(0)
    return output


# ============================================================================
# 3. ORTAK FLASK İNDİRME YANIT YARDIMCISI
# ============================================================================


def send_table_export(
    *,
    fmt: str,
    filename_prefix: str,
    title: str,
    columns: Sequence[ReportColumn],
    rows: Sequence[Sequence[Any]],
    totals_row: Sequence[Any] | None = None,
    totals_rows: Sequence[Sequence[Any]] | None = None,
    company_name: str | None = None,
    report_date: datetime | date | str | None = None,
    filter_summary: str | None = None,
    orientation: str = "landscape",
    sheet_name: str | None = None,
    extra_sections: Sequence[ReportSection] | None = None,
) -> Response:
    """İstenen formata (excel/pdf) göre kurumsal raporu ek dosya olarak döndürür."""
    normalized = (fmt or "excel").strip().lower()
    stamp = date.today().strftime("%Y%m%d")

    if normalized in ("pdf",):
        buf = export_table_to_pdf(
            title=title,
            columns=columns,
            rows=rows,
            totals_row=totals_row,
            totals_rows=totals_rows,
            company_name=company_name,
            report_date=report_date,
            filter_summary=filter_summary,
            orientation=orientation,
            extra_sections=extra_sections,
        )
        return send_file(
            buf,
            mimetype=PDF_MIME,
            as_attachment=True,
            download_name=f"{filename_prefix}_{stamp}.pdf",
        )

    safe_title = _safe_excel_text(title)
    safe_company_name = _safe_excel_text(resolve_company_name(company_name))
    safe_filter_summary = _safe_excel_text(filter_summary) if filter_summary is not None else None
    safe_columns = [replace(col, label=_safe_excel_text(col.label)) for col in columns]
    safe_rows = [_sanitize_excel_row(r) for r in rows]
    safe_totals_row = _sanitize_excel_row(totals_row) if totals_row is not None else None
    safe_totals_rows = (
        [_sanitize_excel_row(r) for r in totals_rows] if totals_rows is not None else None
    )
    safe_extra_sections = (
        [
            ReportSection(
                title=_safe_excel_text(sec.title),
                columns=[replace(col, label=_safe_excel_text(col.label)) for col in sec.columns],
                rows=[_sanitize_excel_row(r) for r in sec.rows],
                totals_row=_sanitize_excel_row(sec.totals_row) if sec.totals_row is not None else None,
                totals_rows=(
                    [_sanitize_excel_row(r) for r in sec.totals_rows]
                    if sec.totals_rows is not None
                    else None
                ),
                sheet_name=sec.sheet_name,
                filter_summary=(
                    _safe_excel_text(sec.filter_summary) if sec.filter_summary is not None else None
                ),
            )
            for sec in extra_sections
        ]
        if extra_sections
        else None
    )

    buf = export_table_to_excel(
        title=safe_title,
        columns=safe_columns,
        rows=safe_rows,
        totals_row=safe_totals_row,
        totals_rows=safe_totals_rows,
        company_name=safe_company_name,
        report_date=report_date,
        filter_summary=safe_filter_summary,
        sheet_name=sheet_name or title,
        extra_sections=safe_extra_sections,
    )
    return send_file(
        buf,
        mimetype=EXCEL_MIME,
        as_attachment=True,
        download_name=f"{filename_prefix}_{stamp}.xlsx",
    )
