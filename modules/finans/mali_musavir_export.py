"""P2-C — Mali Müşavir Aktarım Paketi çok sayfalı Excel (.xlsx) dışa aktarım servisi.

Seçilen firma ve (yil, ay) dönemi için tek bir `.xlsx` dosyası üretir:
1. Ozet_KDV
2. Satis_Faturalari
3. Gelen_Faturalar
4. Kasa_Banka_Tahsilat
5. Satis_Iadeleri

Modüller arası cross-module import yasağına uygun olarak `faturalar`,
`gelen_faturalar`, `satis_iadeleri` ve `cariler` tabloları
`core.database.Base.metadata.tables` üzerinden sorgulanır.
"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from core.database import Base
from core.kdv import calculate_monthly_kdv_summary
from core.models import (
    MONEY_QUANT,
    RATE_QUANT,
    CariHareketleri,
    Firmalar,
    KasaBankaHareketleri,
)
from core.utils import format_tr_date

EXCEL_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_EXPORT_ROWS = 10000

FMT_MONEY = "#,##0.00"
FMT_RATE = "0.0000"
FMT_INT = "#,##0"

_HEADER_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
_HEADER_FILL = PatternFill(start_color="1D2D3E", end_color="1D2D3E", fill_type="solid")
_DATA_FONT = Font(name="Calibri", size=10, color="1D2D3E")
_BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="1D2D3E")
_SECTION_FILL = PatternFill(start_color="EBF5FF", end_color="EBF5FF", fill_type="solid")
_ZEBRA_FILL = PatternFill(start_color="F7F9FB", end_color="F7F9FB", fill_type="solid")
_THIN_SIDE = Side(style="thin", color="DCE3EA")
_HEADER_SIDE = Side(style="thin", color="1D2D3E")
_DATA_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_HEADER_BORDER = Border(
    left=_HEADER_SIDE, right=_HEADER_SIDE, top=_HEADER_SIDE, bottom=_HEADER_SIDE
)

_ISLEM_YON_ETIKETLERI = {
    "TAHSILAT": "TAHSİLAT (GİRİŞ)",
    "ODEME": "ÖDEME (ÇIKIŞ)",
    "VIRMAN_GIRIS": "VİRMAN (GİRİŞ)",
    "VIRMAN_CIKIS": "VİRMAN (ÇIKIŞ)",
}


def _q2(val: Any) -> Decimal:
    if val is None or val == "":
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _q4(val: Any) -> Decimal | None:
    if val is None or str(val).strip() == "":
        return None
    if isinstance(val, Decimal):
        rate = val.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    else:
        rate = Decimal(str(val)).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    return rate if rate > Decimal("0.0000") else None


def _to_try(amount: Any, para_birimi: str | None, kur: Any) -> Decimal | None:
    amt = _q2(amount)
    if amt == Decimal("0.00"):
        return Decimal("0.00")
    pb = (para_birimi or "TRY").strip().upper()
    if pb == "TRY":
        return amt
    rate = _q4(kur)
    if rate is None:
        return None
    return (amt * rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _safe_excel_text(value: Any) -> str:
    """Kullanıcı kaynaklı metin hücrelerini Excel formül enjeksiyonuna karşı korur."""
    if value is None:
        return ""
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def _auto_fit_columns(ws: Any, *, min_width: int = 10, max_width: int = 44) -> None:
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = 0
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            if isinstance(val, Decimal):
                txt = f"{val:,.4f}" if abs(val.as_tuple().exponent) >= 4 else f"{val:,.2f}"
            else:
                txt = str(val)
            line_max = max((len(line) for line in txt.splitlines()), default=0)
            if line_max > max_len:
                max_len = line_max
        ws.column_dimensions[col_letter].width = max(min_width, min(max_width, max_len + 3))


def _write_table_sheet(
    ws: Any,
    headers: list[str],
    rows: list[list[Any]],
    *,
    num_formats: dict[int, str] | None = None,
) -> None:
    """1-tabanlı `num_formats` sütun indekslerine göre biçimlendirilmiş tablo sayfası yazar."""
    fmts = num_formats or {}
    for col_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=text)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.border = _HEADER_BORDER
        cell.alignment = Alignment(
            horizontal="right" if col_idx in fmts else "left",
            vertical="center",
            wrap_text=False,
        )
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"

    truncated = len(rows) > MAX_EXPORT_ROWS
    visible_rows = rows[:MAX_EXPORT_ROWS] if truncated else rows

    for r_offset, row_vals in enumerate(visible_rows, start=2):
        zebra = r_offset % 2 == 1
        for col_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=r_offset, column=col_idx, value=val)
            cell.font = _DATA_FONT
            cell.border = _DATA_BORDER
            if zebra:
                cell.fill = _ZEBRA_FILL
            if col_idx in fmts and isinstance(val, (Decimal, int, float)):
                cell.number_format = fmts[col_idx]
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

    if truncated:
        warn_row = len(visible_rows) + 2
        warn_cell = ws.cell(
            row=warn_row,
            column=1,
            value=(
                f"UYARI: Satır üst sınırı ({MAX_EXPORT_ROWS}) aşıldı; "
                "kalan kayıtlar bu dışa aktarımda yer almamaktadır."
            ),
        )
        warn_cell.font = _BOLD_FONT
        warn_cell.fill = _SECTION_FILL
        warn_cell.border = _DATA_BORDER
        warn_cell.alignment = Alignment(horizontal="left", vertical="center")

    _auto_fit_columns(ws)


def _resolve_firma_unvan(session: Session, firma_id: int | None) -> str:
    if firma_id is None:
        return "TÜM FİRMALAR"
    firma = session.get(Firmalar, int(firma_id))
    if firma is not None and (firma.unvan or "").strip():
        return firma.unvan.strip()
    return f"Firma #{firma_id}"


def _build_ozet_kdv_sheet(
    ws: Any,
    session: Session,
    *,
    firma_id: int | None,
    yil: int,
    ay: int,
    donem: str,
    start_d: date,
    end_d: date,
) -> None:
    summary = calculate_monthly_kdv_summary(session, firma_id=firma_id, donem=donem)
    firma_unvan = _resolve_firma_unvan(session, firma_id)

    headers = ["Kalem", "Değer", "Birim / Not"]
    for col_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=text)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.border = _HEADER_BORDER
        cell.alignment = Alignment(
            horizontal="right" if col_idx == 2 else "left",
            vertical="center",
        )
    ws.row_dimensions[1].height = 22
    ws.freeze_panes = "A2"

    kilit_durum = (
        f"Kilitli ({summary.get('donem_kilit_tipi') or 'MANUEL'})"
        if summary.get("donem_kilitli")
        else ("Geçici Açık" if summary.get("donem_kilit_durumu") == "kilidi_acildi" else "Açık")
    )

    entries: list[tuple[str, Any, str, str | None, bool]] = [
        ("Firma", _safe_excel_text(firma_unvan), f"ID: {firma_id}" if firma_id is not None else "", None, False),
        ("Dönem", donem, f"{ay:02d}/{yil:04d}", None, False),
        ("Başlangıç Tarihi", format_tr_date(start_d), "", None, False),
        ("Bitiş Tarihi", format_tr_date(end_d), "", None, False),
        ("Dönem Kilidi", kilit_durum, "", None, False),
        ("Satış Fatura Sayısı", int(summary.get("satis_fatura_sayisi", 0)), "Adet", FMT_INT, False),
        ("Gelen Fatura Sayısı", int(summary.get("gelen_fatura_sayisi", 0)), "Adet", FMT_INT, False),
        ("Satış İade Sayısı", int(summary.get("satis_iade_sayisi", 0)), "Adet", FMT_INT, False),
        ("Satış Matrahı (Net)", _q2(summary.get("satis_matrah")), "TRY", FMT_MONEY, False),
        ("İhracat Matrahı", _q2(summary.get("ihracat_matrah")), "TRY", FMT_MONEY, False),
        ("Satış İade Matrahı", _q2(summary.get("satis_iade_matrah")), "TRY", FMT_MONEY, False),
        ("Satış İade KDV", _q2(summary.get("satis_iade_kdv")), "TRY", FMT_MONEY, False),
        ("Alış Matrahı", _q2(summary.get("alis_matrah")), "TRY", FMT_MONEY, False),
        ("Hesaplanan KDV", _q2(summary.get("hesaplanan_kdv")), "TRY", FMT_MONEY, True),
        ("İhraç Kayıtlı (Tecil) KDV", _q2(summary.get("ihrac_kayitli_kdv")), "TRY (3065/11-1c)", FMT_MONEY, False),
        ("Tevkifat KDV (KDV-2)", _q2(summary.get("tevkifat_kdv")), "TRY", FMT_MONEY, False),
        ("İndirilecek KDV", _q2(summary.get("indirilecek_kdv")), "TRY", FMT_MONEY, True),
        ("Net KDV Farkı", _q2(summary.get("net_fark")), "TRY (Hesaplanan + Tevkifat - İndirilecek)", FMT_MONEY, True),
        ("Ödenecek KDV", _q2(summary.get("odenecek_kdv")), "TRY", FMT_MONEY, True),
        ("Devreden / İade Edilebilir KDV", _q2(summary.get("devreden_iade_kdv")), "TRY", FMT_MONEY, True),
        ("Yüklenilen KDV Toplamı", _q2(summary.get("yuklenilen_kdv_toplam")), "TRY", FMT_MONEY, False),
    ]

    for row_idx, (label, val, note, nfmt, highlight) in enumerate(entries, start=2):
        c1 = ws.cell(row=row_idx, column=1, value=label)
        c2 = ws.cell(row=row_idx, column=2, value=val)
        c3 = ws.cell(row=row_idx, column=3, value=note)
        font = _BOLD_FONT if highlight else _DATA_FONT
        for c in (c1, c2, c3):
            c.font = font
            c.border = _DATA_BORDER
            if highlight:
                c.fill = _SECTION_FILL
        c1.alignment = Alignment(horizontal="left", vertical="center")
        c3.alignment = Alignment(horizontal="left", vertical="center")
        if nfmt and isinstance(val, (Decimal, int, float)):
            c2.number_format = nfmt
            c2.alignment = Alignment(horizontal="right", vertical="center")
        else:
            c2.alignment = Alignment(horizontal="left", vertical="center")

    _auto_fit_columns(ws)


def _fetch_satis_faturalari_rows(
    session: Session, *, firma_id: int | None, start_d: date, end_d: date
) -> list[list[Any]]:
    ftr_tbl = Base.metadata.tables.get("faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if ftr_tbl is None:
        return []

    conds = [
        ftr_tbl.c.durum.in_(("ONAYLANDI", "KISMI_ODENDI", "ODENDI")),
        ftr_tbl.c.fatura_tarihi >= start_d,
        ftr_tbl.c.fatura_tarihi <= end_d,
    ]
    if firma_id is not None:
        conds.append(ftr_tbl.c.firma_id == int(firma_id))

    cols = [
        ftr_tbl.c.fatura_no,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.fatura_tipi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.kur,
        ftr_tbl.c.ara_toplam,
        ftr_tbl.c.reklamasyon_indirim_tutari,
        ftr_tbl.c.kdv_tutari,
        ftr_tbl.c.genel_toplam,
        ftr_tbl.c.durum,
    ]
    join_from = ftr_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, ftr_tbl.c.cari_id == cari_tbl.c.id)
        cols.extend([cari_tbl.c.unvan.label("cari_unvan"), cari_tbl.c.vergi_no.label("cari_vkn")])

    rows = (
        session.execute(
            select(*cols)
            .select_from(join_from)
            .where(*conds)
            .order_by(ftr_tbl.c.fatura_tarihi.asc(), ftr_tbl.c.id.asc())
            .limit(MAX_EXPORT_ROWS + 1)
        )
        .mappings()
        .all()
    )

    out: list[list[Any]] = []
    for r in rows:
        pb = (r["para_birimi"] or "TRY").upper()
        kur = Decimal("1.0000") if pb == "TRY" else _q4(r["kur"])
        ara_toplam = _q2(r["ara_toplam"])
        indirim = _q2(r.get("reklamasyon_indirim_tutari"))
        matrah = _q2(ara_toplam - indirim)
        kdv = _q2(r["kdv_tutari"])
        genel = _q2(r["genel_toplam"])
        try_karsilik = _to_try(genel, pb, kur)
        out.append(
            [
                _safe_excel_text(r["fatura_no"]),
                format_tr_date(r["fatura_tarihi"]) if r["fatura_tarihi"] else "",
                _safe_excel_text(r.get("cari_unvan")),
                _safe_excel_text(r.get("cari_vkn")),
                _safe_excel_text(r["fatura_tipi"]),
                pb,
                kur if kur is not None else "Kur eksik",
                ara_toplam,
                indirim,
                matrah,
                kdv,
                genel,
                try_karsilik if try_karsilik is not None else "Kur eksik",
                _safe_excel_text(r["durum"]),
            ]
        )
    return out


def _fetch_gelen_faturalar_rows(
    session: Session, *, firma_id: int | None, start_d: date, end_d: date
) -> list[list[Any]]:
    gf_tbl = Base.metadata.tables.get("gelen_faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if gf_tbl is None:
        return []

    conds = [
        gf_tbl.c.durum.in_(("ONAYLANDI", "KISMI_ODENDI", "ODENDI")),
        gf_tbl.c.fatura_tarihi >= start_d,
        gf_tbl.c.fatura_tarihi <= end_d,
    ]
    if firma_id is not None:
        conds.append(gf_tbl.c.firma_id == int(firma_id))

    cols = [
        gf_tbl.c.id,
        gf_tbl.c.fatura_no,
        gf_tbl.c.fatura_tarihi,
        gf_tbl.c.para_birimi,
        gf_tbl.c.kur,
        gf_tbl.c.matrah,
        gf_tbl.c.kdv_tutari,
        gf_tbl.c.genel_toplam,
        gf_tbl.c.durum,
    ]
    join_from = gf_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, gf_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("tedarikci_unvan"))

    rows = (
        session.execute(
            select(*cols)
            .select_from(join_from)
            .where(*conds)
            .order_by(gf_tbl.c.fatura_tarihi.asc(), gf_tbl.c.id.asc())
            .limit(MAX_EXPORT_ROWS + 1)
        )
        .mappings()
        .all()
    )
    if not rows:
        return []

    fatura_ids = [int(r["id"]) for r in rows]
    fatura_id_set = set(fatura_ids)

    ch_paid_map: dict[int, Decimal] = {}
    ch_rows = session.execute(
        select(
            CariHareketleri.kaynak_id,
            func.coalesce(func.sum(CariHareketleri.borc), Decimal("0.00")),
        )
        .where(
            CariHareketleri.kaynak_modul == "gelen_fatura",
            CariHareketleri.kaynak_id.in_(fatura_ids),
            CariHareketleri.hareket_tipi == "ODEME",
            CariHareketleri.aktif.is_(True),
        )
        .group_by(CariHareketleri.kaynak_id)
    ).all()
    for kid, total in ch_rows:
        if kid is not None:
            ch_paid_map[int(kid)] = _q2(total)

    kb_paid_map: dict[int, Decimal] = {}
    kb_tbl = Base.metadata.tables.get("kasa_banka_hareketleri")
    if kb_tbl is not None and fatura_ids:
        kb_chunk_size = 200
        for i in range(0, len(fatura_ids), kb_chunk_size):
            chunk_ids = fatura_ids[i : i + kb_chunk_size]
            id_conds = [kb_tbl.c.aciklama.like(f"%(GF#{fid})%") for fid in chunk_ids]
            kb_conds = [
                kb_tbl.c.aktif.is_(True),
                kb_tbl.c.islem_turu == "ODEME",
                or_(*id_conds),
            ]
            if firma_id is not None:
                kb_conds.append(kb_tbl.c.firma_id == int(firma_id))
            kb_rows = session.execute(
                select(
                    kb_tbl.c.aciklama,
                    func.coalesce(kb_tbl.c.cari_tutar, kb_tbl.c.tutar),
                ).where(*kb_conds)
            ).all()
            for aciklama_val, tutar_val in kb_rows:
                text = str(aciklama_val or "")
                idx = text.find("(GF#")
                if idx == -1:
                    continue
                rest = text[idx + 4 :]
                end_idx = rest.find(")")
                if end_idx == -1:
                    continue
                id_str = rest[:end_idx].strip()
                if not id_str.isdigit():
                    continue
                fid_val = int(id_str)
                if fid_val in fatura_id_set:
                    kb_paid_map[fid_val] = _q2(
                        kb_paid_map.get(fid_val, Decimal("0.00")) + _q2(tutar_val)
                    )

    out: list[list[Any]] = []
    for r in rows:
        fid = int(r["id"])
        pb = (r["para_birimi"] or "TRY").upper()
        kur = Decimal("1.0000") if pb == "TRY" else _q4(r["kur"])
        matrah = _q2(r["matrah"])
        kdv = _q2(r["kdv_tutari"])
        genel = _q2(r["genel_toplam"])
        durum = r["durum"] or ""
        odenen = max(
            _q2(ch_paid_map.get(fid, Decimal("0.00"))),
            _q2(kb_paid_map.get(fid, Decimal("0.00"))),
        )
        odeme_notu = ""
        if durum == "ODENDI" and odenen == Decimal("0.00"):
            odeme_notu = "Ödeme kaydı bulunamadı"
        kalan = max(Decimal("0.00"), _q2(genel - odenen))
        out.append(
            [
                _safe_excel_text(r["fatura_no"]),
                format_tr_date(r["fatura_tarihi"]) if r["fatura_tarihi"] else "",
                _safe_excel_text(r.get("tedarikci_unvan")),
                pb,
                kur if kur is not None else "Kur eksik",
                matrah,
                kdv,
                genel,
                odenen,
                kalan,
                _safe_excel_text(durum),
                odeme_notu,
            ]
        )
    return out


def _fetch_kasa_banka_rows(
    session: Session, *, firma_id: int | None, start_d: date, end_d: date
) -> list[list[Any]]:
    stmt = (
        select(KasaBankaHareketleri)
        .options(joinedload(KasaBankaHareketleri.kasa_banka))
        .where(
            KasaBankaHareketleri.aktif.is_(True),
            KasaBankaHareketleri.tarih >= start_d,
            KasaBankaHareketleri.tarih <= end_d,
        )
        .order_by(KasaBankaHareketleri.tarih.asc(), KasaBankaHareketleri.id.asc())
    )
    if firma_id is not None:
        stmt = stmt.where(KasaBankaHareketleri.firma_id == int(firma_id))

    stmt = stmt.limit(MAX_EXPORT_ROWS + 1)
    items = session.scalars(stmt).all()
    out: list[list[Any]] = []
    for h in items:
        hesap_ad = h.kasa_banka.hesap_adi if h.kasa_banka is not None else "-"
        tip_yon = _ISLEM_YON_ETIKETLERI.get(h.islem_turu or "", h.islem_turu or "")
        out.append(
            [
                format_tr_date(h.tarih) if h.tarih else "",
                _safe_excel_text(hesap_ad),
                _safe_excel_text(tip_yon),
                _q2(h.tutar),
                (h.para_birimi or "TRY").upper(),
                _safe_excel_text(h.aciklama),
            ]
        )
    return out


def _fetch_satis_iadeleri_rows(
    session: Session, *, firma_id: int | None, start_d: date, end_d: date
) -> list[list[Any]]:
    iade_tbl = Base.metadata.tables.get("satis_iadeleri")
    if iade_tbl is None:
        return []

    ftr_tbl = Base.metadata.tables.get("faturalar")
    conds = [
        iade_tbl.c.durum != "IPTAL",
        iade_tbl.c.iade_tarihi >= start_d,
        iade_tbl.c.iade_tarihi <= end_d,
    ]
    if firma_id is not None:
        conds.append(iade_tbl.c.firma_id == int(firma_id))

    rows = (
        session.execute(
            select(
                iade_tbl.c.iade_tarihi,
                iade_tbl.c.kaynak_fatura_id,
                iade_tbl.c.miktar,
                iade_tbl.c.tutar,
                iade_tbl.c.para_birimi,
            )
            .where(*conds)
            .order_by(iade_tbl.c.iade_tarihi.asc(), iade_tbl.c.id.asc())
            .limit(MAX_EXPORT_ROWS + 1)
        )
        .mappings()
        .all()
    )
    if not rows:
        return []

    src_map: dict[int, tuple[str, Decimal]] = {}
    src_ids = {
        int(r["kaynak_fatura_id"]) for r in rows if r["kaynak_fatura_id"] is not None
    }
    if src_ids and ftr_tbl is not None:
        for fr in (
            session.execute(
                select(ftr_tbl.c.id, ftr_tbl.c.fatura_tipi, ftr_tbl.c.kdv_orani).where(
                    ftr_tbl.c.id.in_(src_ids)
                )
            )
            .mappings()
            .all()
        ):
            src_map[int(fr["id"])] = (
                str(fr["fatura_tipi"] or "").upper(),
                _q2(fr["kdv_orani"]),
            )

    out: list[list[Any]] = []
    for r in rows:
        src_id = int(r["kaynak_fatura_id"]) if r["kaynak_fatura_id"] is not None else None
        if src_id is not None and src_id in src_map:
            src_tip, src_oran = src_map[src_id]
            if src_tip in ("SATIS_IHRACAT", "SATIS_IHRAC_KAYITLI"):
                kdv_notu = f"{src_tip} — Hesaplanan KDV'yi değiştirmez"
            elif src_oran > Decimal("0.00"):
                kdv_notu = f"Kaynak fatura KDV %{src_oran} düşülür"
            else:
                kdv_notu = "KDV %0 / istisna"
        else:
            kdv_notu = "Kaynak fatura KDV bilgisi yok"

        out.append(
            [
                format_tr_date(r["iade_tarihi"]) if r["iade_tarihi"] else "",
                src_id if src_id is not None else "",
                _q2(r["miktar"]),
                _q2(r["tutar"]),
                (r["para_birimi"] or "TRY").upper(),
                _safe_excel_text(kdv_notu),
            ]
        )
    return out


def build_mali_musavir_paketi_xlsx(
    session: Session,
    *,
    firma_id: int | None,
    yil: int,
    ay: int,
) -> BytesIO:
    """Aktif firma ve `(yil, ay)` dönemi için 5 sayfalı Mali Müşavir Excel paketini üretir."""
    if not (2000 <= int(yil) <= 2100):
        raise ValueError("Geçerli bir yıl giriniz (2000–2100).")
    if not (1 <= int(ay) <= 12):
        raise ValueError("Geçerli bir ay giriniz (1–12).")

    yil_i, ay_i = int(yil), int(ay)
    donem = f"{yil_i:04d}-{ay_i:02d}"
    last_day = calendar.monthrange(yil_i, ay_i)[1]
    start_d = date(yil_i, ay_i, 1)
    end_d = date(yil_i, ay_i, last_day)

    wb = Workbook()

    # 1. Ozet_KDV
    ws_ozet = wb.active
    ws_ozet.title = "Ozet_KDV"
    _build_ozet_kdv_sheet(
        ws_ozet,
        session,
        firma_id=firma_id,
        yil=yil_i,
        ay=ay_i,
        donem=donem,
        start_d=start_d,
        end_d=end_d,
    )

    # 2. Satis_Faturalari
    ws_satis = wb.create_sheet(title="Satis_Faturalari")
    _write_table_sheet(
        ws_satis,
        [
            "Fatura No",
            "Tarih",
            "Cari",
            "VKN",
            "Tip",
            "Döviz",
            "Kur",
            "Ara Toplam",
            "İndirim",
            "Matrah",
            "KDV",
            "Genel Toplam",
            "TRY Karşılığı",
            "Durum",
        ],
        _fetch_satis_faturalari_rows(session, firma_id=firma_id, start_d=start_d, end_d=end_d),
        num_formats={
            7: FMT_RATE,
            8: FMT_MONEY,
            9: FMT_MONEY,
            10: FMT_MONEY,
            11: FMT_MONEY,
            12: FMT_MONEY,
            13: FMT_MONEY,
        },
    )

    # 3. Gelen_Faturalar
    ws_gelen = wb.create_sheet(title="Gelen_Faturalar")
    _write_table_sheet(
        ws_gelen,
        [
            "Fatura No",
            "Tarih",
            "Tedarikçi",
            "Döviz",
            "Kur",
            "Matrah",
            "KDV",
            "Genel Toplam",
            "Ödenen Tutar",
            "Kalan Bakiye",
            "Durum",
            "Not",
        ],
        _fetch_gelen_faturalar_rows(session, firma_id=firma_id, start_d=start_d, end_d=end_d),
        num_formats={
            5: FMT_RATE,
            6: FMT_MONEY,
            7: FMT_MONEY,
            8: FMT_MONEY,
            9: FMT_MONEY,
            10: FMT_MONEY,
        },
    )

    # 4. Kasa_Banka_Tahsilat
    ws_kb = wb.create_sheet(title="Kasa_Banka_Tahsilat")
    _write_table_sheet(
        ws_kb,
        ["Tarih", "Hesap", "Tip / Yön", "Tutar", "Döviz", "Açıklama"],
        _fetch_kasa_banka_rows(session, firma_id=firma_id, start_d=start_d, end_d=end_d),
        num_formats={4: FMT_MONEY},
    )

    # 5. Satis_Iadeleri
    ws_iade = wb.create_sheet(title="Satis_Iadeleri")
    _write_table_sheet(
        ws_iade,
        ["Tarih", "Kaynak Fatura ID", "Miktar", "Tutar", "Döviz", "KDV Notu"],
        _fetch_satis_iadeleri_rows(session, firma_id=firma_id, start_d=start_d, end_d=end_d),
        num_formats={3: FMT_MONEY, 4: FMT_MONEY},
    )

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
