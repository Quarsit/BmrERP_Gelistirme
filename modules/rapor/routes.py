"""Faz 4B — Sipariş & Sevkiyat Bazlı Gerçek Kârlılık Analizi rotaları (/rapor/karlilik)."""

from __future__ import annotations

from flask import Blueprint, render_template, request
from sqlalchemy import select

from core.auth import can_view_stock_cost, get_active_firma_id
from core.database import get_db
from core.inventory import list_profitability_rows
from core.models import Cariler, TasCinsleri
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.utils import format_tr_date

rapor_bp = Blueprint(
    "rapor",
    __name__,
    url_prefix="/rapor",
    template_folder="templates",
)


def _check_cost_access():
    if not can_view_stock_cost():
        return (
            render_template(
                "403.html",
                required_module="stok_maliyet",
                required_action="okuma",
            ),
            403,
        )
    return None


@rapor_bp.route("/karlilik")
def karlilik_raporu():
    denied = _check_cost_access()
    if denied is not None:
        return denied

    db = get_db()
    filters = {
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "cari_id": request.args.get("cari_id", "").strip(),
        "tas_cinsi_id": request.args.get("tas_cinsi_id", "").strip(),
    }
    firma_id = get_active_firma_id()
    data = list_profitability_rows(db, firma_id=firma_id, **filters)
    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if firma_id is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == firma_id)
    cariler = list(db.scalars(cari_stmt).all())
    tas_cinsleri = list(
        db.scalars(select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad.asc())).all()
    )
    return render_template(
        "rapor/karlilik.html",
        data=data,
        filters=filters,
        cariler=cariler,
        tas_cinsleri=tas_cinsleri,
    )


@rapor_bp.route("/karlilik/export")
def karlilik_export():
    denied = _check_cost_access()
    if denied is not None:
        return denied

    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "cari_id": request.args.get("cari_id", "").strip(),
        "tas_cinsi_id": request.args.get("tas_cinsi_id", "").strip(),
    }
    data = list_profitability_rows(db, firma_id=get_active_firma_id(), **filters)

    cari_lbl = ""
    if filters["cari_id"].isdigit():
        c = db.get(Cariler, int(filters["cari_id"]))
        if c is not None and get_active_firma_id() is not None and c.firma_id != get_active_firma_id():
            c = None
        cari_lbl = c.unvan if c else filters["cari_id"]
    tas_lbl = ""
    if filters["tas_cinsi_id"].isdigit():
        tc = db.get(TasCinsleri, int(filters["tas_cinsi_id"]))
        tas_lbl = tc.ad if tc else filters["tas_cinsi_id"]

    filter_summary = build_filter_summary(
        [
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
            ("Müşteri", cari_lbl),
            ("Taş Cinsi", tas_lbl),
        ]
    )

    columns = [
        ReportColumn("Tarih", align="center", weight=9),
        ReportColumn("Müşteri", align="left", weight=18),
        ReportColumn("Sevkiyat / Sipariş / Fatura", align="left", weight=16),
        ReportColumn("Taş Cinsi", align="left", weight=13),
        ReportColumn("Sevk (m²)", align="right", num_format="#,##0.000", pdf_decimals=3, weight=9),
        ReportColumn("Net Satış (USD)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Giydirilmiş Maliyet (USD)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("Brüt Kâr (USD)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Kâr Marjı (%)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
    ]

    export_rows = [
        [
            format_tr_date(r["sevkiyat_tarihi"]),
            r["cari_unvan"],
            f"{r['sevkiyat_no']} / {r['siparis_no']}" + (f" / {r['fatura_no']}" if r["fatura_no"] else ""),
            r["tas_cinsleri"],
            r["sevk_m2"],
            r["net_satis_usd"],
            r["maliyet_usd"],
            r["brut_kar_usd"],
            r["kar_marji_yuzde"],
        ]
        for r in data["rows"]
    ]

    totals_row = [
        "GENEL TOPLAM",
        f"{len(data['rows'])} Sevkiyat",
        "",
        "",
        data["toplam_m2"],
        data["toplam_satis_usd"],
        data["toplam_maliyet_usd"],
        data["toplam_kar_usd"],
        data["ortalama_marj"],
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="siparis_sevkiyat_karlilik_analizi",
        title="SİPARİŞ & SEVKİYAT BAZLI GERÇEK KÂRLILIK ANALİZİ",
        columns=columns,
        rows=export_rows,
        totals_row=totals_row,
        filter_summary=filter_summary,
        orientation="landscape",
    )
