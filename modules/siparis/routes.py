"""Faz 2 — Sipariş & Proforma Yönetimi Flask Blueprint rotaları (ince controller katmanı)."""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_file, url_for

from core.accounting import list_active_bank_accounts
from core.attachments import get_attachment, resolve_attachment_abs_path
from core.audit import log_audit
from core.auth import (
    can_view_stock_cost,
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.database import get_db, lock_for_update, safe_commit
from core.document_flow import build_document_flow
from core.i18n_docs import get_active_countries, resolve_doc_lang
from core.inventory import (
    build_sellable_stock_facets,
    get_lots_by_ids,
    get_shipment_detail_for_invoice,
    list_reservable_lots_for_company,
)
from core.kmh_gecmis import validate_gecmis_tarihli_cikis
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    SATIS_GIDER_TURLERI,
    SATIS_GIDER_TURU_KODLARI,
    Cariler,
    KasaBanka,
    KasaBankaHareketleri,
)
from core.params import list_active_gtip_kodlari, list_active_limanlar
from core.reklamasyon import (
    build_mahsup_display_rows,
    list_available_reklamasyon_credits,
    list_mahsuplar_for_target,
)
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date, normalize_kur_turu
from core.utils import (
    flash_error,
    flash_success,
    format_rate,
    format_tr_date,
    format_tr_number,
    parse_decimal,
    tr_upper_opt,
)
from modules.siparis.models import (
    BELGE_TIPLERI,
    KDV_ORANLARI,
    ODEME_SEKILLERI,
    SATIS_TURLERI,
    SIPARIS_BIRIMLERI,
    SIPARIS_DURUMLARI,
    SIPARIS_KATEGORILERI,
    TESLIM_SEKILLERI,
    TEVKIFAT_ORANLARI,
    Siparisler,
)
from modules.siparis.services import (
    build_packing_list_data,
    build_sales_profitability_report,
    cancel_siparis_with_reason,
    convert_proforma_to_order,
    create_siparis_revision,
    generate_next_siparis_no,
    get_siparis_by_id,
    get_siparis_kpi_summary,
    list_active_kdv_oranlari,
    list_active_odeme_sekilleri,
    list_active_tas_cinsleri,
    list_active_teslim_sekilleri,
    list_active_tevkifat_oranlari,
    list_active_yuzey_islemleri,
    list_musteri_cariler,
    list_siparis_revisions,
    list_siparisler,
    parse_kalemler_from_form,
    update_siparis_durum,
    validate_and_save_siparis,
)

siparis_bp = Blueprint(
    "siparis",
    __name__,
    url_prefix="/siparis",
    template_folder="templates",
    static_folder="static",
)


def _format_optional_num(val: Decimal | None, decimals: int = 2) -> str:
    if val is None or val == Decimal("0"):
        return ""
    return format_tr_number(val, decimals)


def _format_unit_weight(val: Decimal | None) -> str:
    if val is None or val <= Decimal("0"):
        return ""
    q3 = Decimal(val).quantize(Decimal("0.001"))
    decimals = 3 if (q3 * Decimal("100")) % 1 != 0 else 2
    return format_tr_number(q3, decimals)


def _kalem_to_form_dict(k) -> dict[str, str]:
    return {
        "kategori": k.kategori,
        "tas_cinsi_id": str(k.tas_cinsi_id),
        "yuzey_islemi_id": str(k.yuzey_islemi_id) if k.yuzey_islemi_id else "",
        "boy_cm": _format_optional_num(k.boy_cm, 2),
        "yukseklik_cm": _format_optional_num(k.yukseklik_cm, 2),
        "kalinlik_genislik_cm": _format_optional_num(k.kalinlik_genislik_cm, 2),
        "adet": str(k.adet) if k.adet else "",
        "kasa_adedi": str(k.kasa_adedi) if k.kasa_adedi else "",
        "kasa_ici_adet": str(k.kasa_ici_adet) if k.kasa_ici_adet else "",
        "birim": k.birim,
        "miktar": _format_optional_num(k.miktar, 3),
        "birim_agirlik": _format_unit_weight(k.birim_agirlik),
        "birim_fiyat": _format_optional_num(k.birim_fiyat, 2),
        "rezerve_lot_id": str(k.rezerve_lot_id) if k.rezerve_lot_id else "",
        "plaka_json": (
            json.dumps(
                [{"lot_id": p.stok_lot_id, "bundle_no": p.bundle_no} for p in k.plakalar],
                ensure_ascii=False,
            )
            if k.plakalar
            else ""
        ),
    }


def _build_form_context(
    db,
    *,
    firma_id: int,
    instance: Siparisler | None = None,
    form_data: dict | None = None,
    items_data: list[dict[str, str]] | None = None,
) -> dict:
    linked_lot_ids: set[int] = set()
    if instance is not None:
        for k in instance.kalemler:
            if k.rezerve_lot_id:
                linked_lot_ids.add(k.rezerve_lot_id)
            for p in k.plakalar:
                linked_lot_ids.add(p.stok_lot_id)
    if form_data is None:
        if instance is not None:
            form_data = {
                "siparis_no": instance.siparis_no,
                "belge_tipi": instance.belge_tipi,
                "durum": instance.durum,
                "cari_id": str(instance.cari_id),
                "siparis_tarihi": instance.siparis_tarihi.isoformat(),
                "tahmini_sevk_tarihi": (
                    instance.tahmini_sevk_tarihi.isoformat()
                    if instance.tahmini_sevk_tarihi
                    else ""
                ),
                "gecerlilik_tarihi": (
                    instance.gecerlilik_tarihi.isoformat()
                    if instance.gecerlilik_tarihi
                    else ""
                ),
                "para_birimi": instance.para_birimi,
                "tcmb_kuru": format_rate(instance.tcmb_kuru),
                "teslim_sekli": instance.teslim_sekli or "",
                "odeme_sekli": instance.odeme_sekli or "",
                "yukleme_limani": instance.yukleme_limani or "",
                "varis_limani": instance.varis_limani or "",
                "gtip_kodu": instance.gtip_kodu or "",
                "kasa_konteyner_notu": instance.kasa_konteyner_notu or "",
                "genel_notlar": instance.genel_notlar or "",
                "banka_hesap_id": str(instance.banka_hesap_id) if instance.banka_hesap_id else "",
                "ek_masraf_tutari": _format_optional_num(instance.ek_masraf_tutari, 2),
                "satis_turu": instance.satis_turu or "IHRACAT",
                "kdv_orani": str(int(instance.kdv_orani)) if instance.kdv_orani is not None else "0",
                "tevkifat_orani": instance.tevkifat_orani or "",
            }
        else:
            today = date.today()
            try:
                default_kur_val, _ = get_tcmb_rate_for_date(db, today, "USD")
                default_kur_str = format_rate(default_kur_val)
            except KurBulunamadiError:
                default_kur_str = ""
            next_no = generate_next_siparis_no(
                db, firma_id=firma_id, belge_tipi="PROFORMA", belge_tarihi=today
            )
            form_data = {
                "siparis_no": next_no,
                "belge_tipi": "PROFORMA",
                "durum": "TASLAK",
                "cari_id": "",
                "siparis_tarihi": today.isoformat(),
                "tahmini_sevk_tarihi": "",
                "gecerlilik_tarihi": "",
                "para_birimi": "USD",
                "tcmb_kuru": default_kur_str,
                "teslim_sekli": "FOB",
                "odeme_sekli": "CAD - VESAİK MUKABİLİ",
                "yukleme_limani": "",
                "varis_limani": "",
                "gtip_kodu": "",
                "kasa_konteyner_notu": "",
                "genel_notlar": "",
                "banka_hesap_id": "",
                "ek_masraf_tutari": "",
                "satis_turu": "IHRACAT",
                "kdv_orani": "0",
                "tevkifat_orani": "7/10",
            }

    if items_data is None:
        if instance is not None and instance.kalemler:
            items_data = [_kalem_to_form_dict(k) for k in instance.kalemler]
        else:
            items_data = [
                {
                    "kategori": "PLAKA",
                    "tas_cinsi_id": "",
                    "yuzey_islemi_id": "",
                    "boy_cm": "",
                    "yukseklik_cm": "",
                    "kalinlik_genislik_cm": "",
                    "adet": "",
                    "kasa_adedi": "",
                    "kasa_ici_adet": "",
                    "birim": "M2",
                    "miktar": "",
                    "birim_agirlik": "",
                    "birim_fiyat": "",
                    "rezerve_lot_id": "",
                    "plaka_json": "",
                }
            ]

    # Merkezi Tanımlamalardan aktif parametreleri dinamik yükle;
    # düzenleme sırasında pasife alınmış geçmiş değer varsa kaydı bozmadan ekle.
    kdv_rows = list_active_kdv_oranlari(db)
    kdv_options: list[dict[str, str]] = [
        {"value": r.oran_str, "label": r.aciklama} for r in kdv_rows
    ] or [{"value": str(int(r)), "label": f"%{int(r)} KDV"} for r in KDV_ORANLARI]
    default_kdv_val = next((r.oran_str for r in kdv_rows if r.varsayilan), "20")

    tev_rows = list_active_tevkifat_oranlari(db)
    tev_options: list[dict[str, str]] = [
        {"value": r.kesir_kodu, "label": f"{r.kesir_kodu} — {r.aciklama}" if r.aciklama else r.kesir_kodu}
        for r in tev_rows
    ] or [{"value": t, "label": t} for t in TEVKIFAT_ORANLARI]

    teslim_rows = list_active_teslim_sekilleri(db)
    teslim_options: list[dict[str, str]] = [
        {"value": r.kod, "label": f"{r.kod} — {r.aciklama}" if r.aciklama else r.kod}
        for r in teslim_rows
    ] or [{"value": t, "label": t} for t in TESLIM_SEKILLERI]

    odeme_rows = list_active_odeme_sekilleri(db)
    odeme_options: list[dict[str, str]] = [
        {"value": r.ad, "label": r.ad} for r in odeme_rows
    ] or [{"value": o, "label": o} for o in ODEME_SEKILLERI]

    if instance is not None:
        inst_kdv = (
            str(int(instance.kdv_orani))
            if instance.kdv_orani == instance.kdv_orani.to_integral_value()
            else f"{instance.kdv_orani:.2f}".replace(".", ",")
        )
        if inst_kdv not in {o["value"] for o in kdv_options}:
            kdv_options.append({"value": inst_kdv, "label": f"%{inst_kdv} (Pasif)"})
        if instance.tevkifat_orani and instance.tevkifat_orani not in {o["value"] for o in tev_options}:
            tev_options.append(
                {"value": instance.tevkifat_orani, "label": f"{instance.tevkifat_orani} (Pasif)"}
            )
        if instance.teslim_sekli and instance.teslim_sekli not in {o["value"] for o in teslim_options}:
            teslim_options.append(
                {"value": instance.teslim_sekli, "label": f"{instance.teslim_sekli} (Pasif)"}
            )
        if instance.odeme_sekli and instance.odeme_sekli not in {o["value"] for o in odeme_options}:
            odeme_options.append(
                {"value": instance.odeme_sekli, "label": f"{instance.odeme_sekli} (Pasif)"}
            )

    reservable_lots = list_reservable_lots_for_company(
        db, firma_id, include_lot_ids=linked_lot_ids
    )
    plaka_pool = [
        {
            "id": item["id"],
            "lot_no": item["lot_no"],
            "display_code": item["display_code"],
            "blok_no": item["blok_no"],
            "cinsi": item["cinsi"],
            "tas_cinsi_id": item["tas_cinsi_id"],
            "yuzey_islemi": item["yuzey_islemi"],
            "yuzey_islemi_id": item["yuzey_islemi_id"],
            "boy_str": item["boy_str"],
            "yukseklik_str": item["yukseklik_str"],
            "genislik_str": item["genislik_str"],
            "alan_str": item["alan_str"],
            "alan_num": item["alan_num"],
            "hacim_m3_num": item["hacim_m3_num"],
            "birim_agirlik_str": item["birim_agirlik_str"],
            "birim_agirlik_num": item["birim_agirlik_num"],
            "agirlik_kg_str": item["agirlik_kg_str"],
            "agirlik_kg_num": item["agirlik_kg_num"],
            "bundle_no": item["bundle_no"],
            "durum": item["durum"],
            "depo_id": item["depo_id"],
            "depo_adi": item["depo_adi"],
        }
        for item in reservable_lots
        if item["kategori"] == "PLAKA"
    ]
    plaka_facet_res = build_sellable_stock_facets(plaka_pool)
    banka_hesaplari = list_active_bank_accounts(
        db, firma_id, preferred_currency=form_data.get("para_birimi", "USD")
    )
    banka_hesaplari_json = [b.to_bank_details_dict() for b in banka_hesaplari]

    sel_cari_id = (
        int(form_data["cari_id"])
        if str(form_data.get("cari_id") or "").isdigit()
        else (instance.cari_id if instance is not None else None)
    )
    available_reklamasyon_credits = (
        list_available_reklamasyon_credits(
            db,
            firma_id=firma_id,
            cari_id=sel_cari_id,
            para_birimi=form_data.get("para_birimi") or "USD",
            include_target_tip="PROFORMA" if instance is not None else None,
            include_target_id=instance.id if instance is not None else None,
        )
        if sel_cari_id
        else []
    )

    return {
        "is_edit": instance is not None,
        "siparis": instance,
        "form_data": form_data,
        "items_data": items_data,
        "available_reklamasyon_credits": available_reklamasyon_credits,
        "musteriler": list_musteri_cariler(db),
        "tas_cinsleri": list_active_tas_cinsleri(db),
        "yuzey_islemleri": list_active_yuzey_islemleri(db),
        "reservable_lots": reservable_lots,
        "reservable_plakalar_json": plaka_pool,
        "plaka_facets": plaka_facet_res["facets"],
        "plaka_total_count": plaka_facet_res["count"],
        "banka_hesaplari": banka_hesaplari,
        "banka_hesaplari_json": banka_hesaplari_json,
        "belge_tipleri": BELGE_TIPLERI,
        "siparis_durumlari": SIPARIS_DURUMLARI,
        "para_birimleri": PARA_BIRIMLERI,
        "teslim_options": teslim_options,
        "odeme_options": odeme_options,
        "pol_limanlar": list_active_limanlar(db, yukleme_only=True),
        "pod_limanlar": list_active_limanlar(db, bosaltma_only=True),
        "gtip_kodlari": list_active_gtip_kodlari(db),
        "ulkeler": get_active_countries(db),
        "kategoriler": SIPARIS_KATEGORILERI,
        "birimler": SIPARIS_BIRIMLERI,
        "satis_turleri": SATIS_TURLERI,
        "kdv_options": kdv_options,
        "default_kdv_val": default_kdv_val,
        "tevkifat_options": tev_options,
    }


@siparis_bp.route("/")
@require_permission("siparis", "okuma")
def siparisler_list():
    db = get_db()
    firma_id = get_active_firma_id()
    q = request.args.get("q", "").strip()
    belge_tipi = request.args.get("belge_tipi", "").strip()
    durum = request.args.get("durum", "").strip()
    cari_id_raw = request.args.get("cari_id", "").strip()
    cari_id = int(cari_id_raw) if cari_id_raw.isdigit() else None

    siparisler = list_siparisler(
        db,
        firma_id=firma_id,
        q=q,
        belge_tipi=belge_tipi,
        durum=durum,
        cari_id=cari_id,
    )
    kpi = get_siparis_kpi_summary(db, firma_id=firma_id)
    return render_template(
        "siparis/siparisler_list.html",
        siparisler=siparisler,
        kpi=kpi,
        musteriler=list_musteri_cariler(db),
        belge_tipleri=BELGE_TIPLERI,
        siparis_durumlari=SIPARIS_DURUMLARI,
        q=q,
        selected_belge_tipi=belge_tipi,
        selected_durum=durum,
        selected_cari_id=cari_id,
    )


@siparis_bp.route("/export")
@require_permission("siparis", "okuma")
def siparisler_export():
    db = get_db()
    firma_id = get_active_firma_id()
    fmt = request.args.get("format", "excel").strip().lower()
    q = request.args.get("q", "").strip()
    belge_tipi = request.args.get("belge_tipi", "").strip()
    durum = request.args.get("durum", "").strip()
    cari_id_raw = request.args.get("cari_id", "").strip()
    cari_id = int(cari_id_raw) if cari_id_raw.isdigit() else None

    siparisler = list_siparisler(
        db,
        firma_id=firma_id,
        q=q,
        belge_tipi=belge_tipi,
        durum=durum,
        cari_id=cari_id,
    )

    cari_label = ""
    if cari_id is not None:
        c_obj = db.get(Cariler, cari_id)
        cari_label = (
            f"{c_obj.cari_kodu} - {c_obj.unvan}"
            if (c_obj and verify_record_company(c_obj))
            else str(cari_id)
        )
    filter_summary = build_filter_summary(
        [
            ("Arama", q),
            ("Belge Tipi", belge_tipi),
            ("Durum", durum),
            ("Müşteri", cari_label),
        ]
    )

    columns = [
        ReportColumn("Belge No", align="left", weight=11),
        ReportColumn("Belge Tipi", align="center", weight=9),
        ReportColumn("Müşteri", align="left", weight=16),
        ReportColumn("Tarih", align="center", weight=8),
        ReportColumn("Tahmini Sevk", align="center", weight=8),
        ReportColumn("Satış Türü", align="left", weight=10),
        ReportColumn("Kalem", align="right", num_format="#,##0", weight=5),
        ReportColumn("TCMB Kuru", align="right", num_format="#,##0.0000", pdf_decimals=4, weight=8),
        ReportColumn("Genel Toplam", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Cari Borç", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Döviz", align="center", weight=5),
        ReportColumn("TL Karşılığı", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Durum", align="center", weight=9),
    ]

    total_kalem = 0
    genel_by_pb: dict[str, Decimal] = {}
    cari_borc_by_pb: dict[str, Decimal] = {}
    tl_by_pb: dict[str, Decimal] = {}
    grand_tl_total = Decimal("0.00")

    rows = []
    for s in siparisler:
        pb = (s.para_birimi or "USD").upper()
        genel = (s.genel_toplam or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        cari_borc = (
            s.cari_borc_tutari if s.cari_borc_tutari is not None else genel
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tl_val = s.tl_karsiligi
        k_count = len(s.kalemler)

        total_kalem += k_count
        genel_by_pb[pb] = (genel_by_pb.get(pb, Decimal("0.00")) + genel).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        cari_borc_by_pb[pb] = (cari_borc_by_pb.get(pb, Decimal("0.00")) + cari_borc).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        tl_by_pb[pb] = (tl_by_pb.get(pb, Decimal("0.00")) + tl_val).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        grand_tl_total = (grand_tl_total + tl_val).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        rows.append(
            [
                s.siparis_no,
                s.belge_tipi,
                f"{s.cari.cari_kodu} - {s.cari.unvan}" if s.cari else "-",
                s.siparis_tarihi,
                s.tahmini_sevk_tarihi or "-",
                s.satis_turu_etiketi,
                k_count,
                s.tcmb_kuru,
                genel,
                cari_borc,
                pb,
                tl_val,
                s.durum,
            ]
        )

    totals_rows: list[list[object]] = []
    currencies = sorted(genel_by_pb.keys())
    if not currencies:
        totals_rows.append(
            [
                "TOPLAM",
                "0 Belge",
                "",
                "",
                "",
                "",
                0,
                "",
                Decimal("0.00"),
                Decimal("0.00"),
                "TRY",
                Decimal("0.00"),
                "",
            ]
        )
    elif len(currencies) == 1:
        pb = currencies[0]
        totals_rows.append(
            [
                f"TOPLAM ({pb})",
                f"{len(siparisler)} Belge",
                "",
                "",
                "",
                "",
                total_kalem,
                "",
                genel_by_pb[pb],
                cari_borc_by_pb[pb],
                pb,
                grand_tl_total,
                "",
            ]
        )
    else:
        for pb in currencies:
            totals_rows.append(
                [
                    f"TOPLAM ({pb})",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    genel_by_pb[pb],
                    cari_borc_by_pb[pb],
                    pb,
                    tl_by_pb[pb],
                    "",
                ]
            )
        totals_rows.append(
            [
                "GENEL TL TOPLAMI",
                f"{len(siparisler)} Belge",
                "",
                "",
                "",
                "",
                total_kalem,
                "",
                "",
                "",
                "TRY",
                grand_tl_total,
                "",
            ]
        )

    return send_table_export(
        fmt=fmt,
        filename_prefix="siparis_proforma_listesi",
        title="SİPARİŞ & PROFORMA LİSTESİ RAPORU",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@siparis_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("siparis", "yazma")
def siparis_create():
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    if firma_id is None or user is None:
        return redirect(url_for("auth.firma_sec"))

    if request.method == "POST":
        items = parse_kalemler_from_form(request.form)
        record, errors = validate_and_save_siparis(
            db,
            request.form,
            firma_id=firma_id,
            user_id=user.id,
            items=items,
        )
        if errors:
            for err in errors:
                flash_error(err)
            ctx = _build_form_context(
                db,
                firma_id=firma_id,
                form_data=dict(request.form),
                items_data=items or None,
            )
            return render_template("siparis/siparis_form.html", **ctx), 400

        assert record is not None
        flash_success(f"{record.belge_tipi} '{record.siparis_no}' başarıyla oluşturuldu.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=record.id))

    ctx = _build_form_context(db, firma_id=firma_id)
    pre_cari_id = request.args.get("cari_id", "").strip()
    if pre_cari_id.isdigit():
        ctx["form_data"]["cari_id"] = pre_cari_id
    pre_belge_tipi = request.args.get("belge_tipi", "").strip().upper()
    if pre_belge_tipi in BELGE_TIPLERI:
        ctx["form_data"]["belge_tipi"] = pre_belge_tipi
    return render_template("siparis/siparis_form.html", **ctx)


@siparis_bp.route("/<int:siparis_id>")
@require_permission("siparis", "okuma")
def siparis_detail(siparis_id: int):
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)

    lot_ids = {k.rezerve_lot_id for k in siparis.kalemler if k.rezerve_lot_id}
    for k in siparis.kalemler:
        for p in k.plakalar:
            lot_ids.add(p.stok_lot_id)
    lot_map = {
        lid: info
        for lid, info in get_lots_by_ids(db, lot_ids).items()
        if info.get("firma_id") == siparis.firma_id
    }
    revisions = list_siparis_revisions(db, siparis)
    mahsuplar = list_mahsuplar_for_target(db, hedef_tip="PROFORMA", hedef_id=siparis.id)
    reklamasyon_indirim_satirlari_tr = build_mahsup_display_rows(
        mahsuplar, siparis.para_birimi, lang="tr"
    )
    document_flow = build_document_flow(
        db, firma_id=siparis.firma_id, siparis_id=siparis.id
    )
    from sqlalchemy import select as sa_select

    kasa_banka_hesaplari = list(
        db.scalars(
            sa_select(KasaBanka)
            .where(KasaBanka.firma_id == siparis.firma_id, KasaBanka.aktif.is_(True))
            .order_by(KasaBanka.hesap_tipi.asc(), KasaBanka.hesap_adi.asc())
        ).all()
    )
    return render_template(
        "siparis/siparis_detail.html",
        siparis=siparis,
        lot_map=lot_map,
        revisions=revisions,
        siparis_durumlari=SIPARIS_DURUMLARI,
        reklamasyon_indirim_satirlari=reklamasyon_indirim_satirlari_tr,
        document_flow=document_flow,
        kasa_banka_hesaplari=kasa_banka_hesaplari,
        satis_gider_turleri=SATIS_GIDER_TURLERI,
        today_iso=date.today().isoformat(),
    )


@siparis_bp.route("/<int:siparis_id>/satis-gideri-ekle", methods=["POST"])
@require_permission("siparis", "yazma")
def siparis_gider_ekle(siparis_id: int):
    """Sipariş / sevkiyat dosyasına doğrudan satış gideri (Kasa/Banka ödemesi) ekleyip bağlar."""
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)

    gider_turu = (request.form.get("gider_turu") or "DIGER").strip().upper()
    if gider_turu not in SATIS_GIDER_TURU_KODLARI:
        gider_turu = "DIGER"

    raw_kb_id = (request.form.get("kasa_banka_id") or "").strip()
    if not raw_kb_id.isdigit():
        flash_error("Lütfen geçerli bir Kasa / Banka hesabı seçin.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))
    hesap = db.get(KasaBanka, int(raw_kb_id))
    if hesap is None or hesap.firma_id != siparis.firma_id or not hesap.aktif:
        flash_error("Seçilen Kasa / Banka hesabı bulunamadı veya aktif değil.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    raw_tarih = (request.form.get("tarih") or "").strip()
    try:
        islem_tarihi = date.fromisoformat(raw_tarih) if raw_tarih else date.today()
    except ValueError:
        flash_error("Geçersiz gider tarihi.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    try:
        tutar = parse_decimal(request.form.get("tutar"), default=Decimal("0.00"), allow_negative=False)
        tutar = tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    except (ValueError, TypeError) as exc:
        flash_error(f"Tutar geçersiz: {exc}")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))
    if tutar <= Decimal("0.00"):
        flash_error("Gider tutarı sıfırdan büyük olmalıdır.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    para_birimi = (hesap.para_birimi or "TRY").strip().upper()
    if para_birimi == "TRY":
        kur_degeri = Decimal("1.0000")
    else:
        raw_kur = (request.form.get("kur_degeri") or "").strip()
        if raw_kur:
            try:
                kur_degeri = parse_decimal(
                    raw_kur, decimals=4, default=Decimal("1.0000"), allow_negative=False
                ).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            except (ValueError, TypeError) as exc:
                flash_error(f"Kur değeri geçersiz: {exc}")
                return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))
        else:
            try:
                kur_degeri, _ = get_tcmb_rate_for_date(db, islem_tarihi, para_birimi)
            except KurBulunamadiError as exc:
                flash_error(
                    f"{para_birimi} gideri için {islem_tarihi.strftime('%d.%m.%Y')} tarihli TCMB kuru bulunamadı ({exc}). "
                    "Lütfen manuel kur değeri giriniz veya TCMB kurunu senkronize ediniz."
                )
                return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))
        if kur_degeri <= Decimal("0"):
            flash_error("Kur değeri sıfırdan büyük olmalıdır.")
            return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    raw_svk = (request.form.get("sevkiyat_id") or "").strip()
    sevkiyat_id = int(raw_svk) if raw_svk.isdigit() and int(raw_svk) > 0 else None
    if raw_svk and sevkiyat_id is None:
        flash_error("Geçersiz sevkiyat seçimi.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))
    if sevkiyat_id is not None:
        svk_snap = get_shipment_detail_for_invoice(db, sevkiyat_id)
        if (
            svk_snap is None
            or svk_snap.get("firma_id") != siparis.firma_id
            or svk_snap.get("siparis_id") != siparis.id
            or svk_snap.get("cari_id") != siparis.cari_id
        ):
            flash_error("Seçilen sevkiyat bulunamadı veya bu sipariş/cari/firma ile eşleşmiyor.")
            return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))
    belge_no = tr_upper_opt(request.form.get("belge_no"))
    aciklama = tr_upper_opt(request.form.get("aciklama")) or f"{siparis.siparis_no} {gider_turu} GİDERİ"

    try:
        hesap = lock_for_update(db, KasaBanka, hesap.id)
        if hesap is None or not hesap.aktif:
            raise ValueError("Seçilen Kasa / Banka hesabı bulunamadı veya aktif değil.")
        validate_gecmis_tarihli_cikis(db, hesap, tarih=islem_tarihi, tutar=tutar)
        hesap.apply_balance_change(-tutar)
    except ValueError as exc:
        db.rollback()
        flash_error(str(exc))
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    user = get_current_user()
    hareket = KasaBankaHareketleri(
        firma_id=siparis.firma_id,
        kasa_banka_id=hesap.id,
        siparis_id=siparis.id,
        sevkiyat_id=sevkiyat_id,
        gider_turu=gider_turu,
        tarih=islem_tarihi,
        islem_turu="ODEME",
        belge_no=belge_no[:60] if belge_no else None,
        aciklama=aciklama[:300],
        tutar=tutar,
        para_birimi=para_birimi,
        cari_tutar=tutar,
        cari_para_birimi=para_birimi,
        kur_degeri=kur_degeri,
        durum="AKTİF",
        aktif=True,
        olusturan_id=user.id if user else None,
    )
    db.add(hareket)
    db.flush()
    log_audit(
        db,
        modul="SIPARIS",
        islem_turu="ODEME",
        belge_kodu=siparis.siparis_no,
        gerekce=f"Satış dosyası gideri eklendi ({gider_turu} • {format_tr_number(tutar, 2)} {para_birimi})",
        sonraki={
            "hareket_id": hareket.id,
            "kasa_banka_id": hesap.id,
            "sevkiyat_id": sevkiyat_id,
            "gider_turu": gider_turu,
            "tarih": islem_tarihi.isoformat(),
            "tutar": tutar,
            "para_birimi": para_birimi,
            "kur_degeri": kur_degeri,
        },
        firma_id=siparis.firma_id,
    )
    ok, err = safe_commit(db)
    if not ok:
        flash_error(err or "Satış gideri kaydedilemedi.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))
    flash_success(f"Satış gideri ({gider_turu} • {format_tr_number(tutar, 2)} {para_birimi}) dosyaya eklendi.")
    return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id) + "#satis-dosyasi-pnl-paneli")


@siparis_bp.route("/<int:siparis_id>/evrak/<int:belge_id>")
@require_permission("siparis", "okuma")
def siparis_evrak_indir(siparis_id: int, belge_id: int):
    """Sipariş veya proforma ekini tarayıcıda önizler veya ?download=1 ile indirir."""
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)
    belge = get_attachment(
        db, belge_id, firma_id=siparis.firma_id, kaynak_tip="SIPARIS", kaynak_id=siparis.id
    )
    if belge is None:
        belge = get_attachment(
            db, belge_id, firma_id=siparis.firma_id, kaynak_tip="PROFORMA", kaynak_id=siparis.id
        )
    if belge is None:
        abort(404)
    abs_path = resolve_attachment_abs_path(belge)
    if abs_path is None or not abs_path.is_file():
        abort(404)
    as_download = request.args.get("download", "").strip() == "1"
    return send_file(
        abs_path,
        mimetype=belge.mime_tipi,
        as_attachment=as_download,
        download_name=belge.dosya_adi,
    )


@siparis_bp.route("/<int:siparis_id>/duzenle", methods=["GET", "POST"])
@require_permission("siparis", "yazma")
def siparis_edit(siparis_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    if firma_id is None or user is None:
        return redirect(url_for("auth.firma_sec"))

    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)
    if siparis.durum in ("REVİZE EDİLDİ", "İPTAL"):
        msg = (
            "Revize edilmiş eski belge düzenlenemez; lütfen güncel revizyonu kullanın."
            if siparis.durum == "REVİZE EDİLDİ"
            else "İptal edilmiş bir belge düzenlenemez."
        )
        flash_error(msg)
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    if request.method == "POST":
        items = parse_kalemler_from_form(request.form)
        record, errors = validate_and_save_siparis(
            db,
            request.form,
            firma_id=firma_id,
            user_id=user.id,
            items=items,
            instance=siparis,
        )
        if errors:
            for err in errors:
                flash_error(err)
            ctx = _build_form_context(
                db,
                firma_id=firma_id,
                instance=siparis,
                form_data=dict(request.form),
                items_data=items or None,
            )
            return render_template("siparis/siparis_form.html", **ctx), 400

        assert record is not None
        flash_success(f"'{record.siparis_no}' kaydı başarıyla güncellendi.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=record.id))

    ctx = _build_form_context(db, firma_id=firma_id, instance=siparis)
    return render_template("siparis/siparis_form.html", **ctx)


@siparis_bp.route("/<int:siparis_id>/kesinlestir", methods=["POST"])
@require_permission("siparis", "yazma")
def siparis_kesinlestir(siparis_id: int):
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)
    if siparis.durum == "REVİZE EDİLDİ":
        flash_error("Revize edilmiş eski belge düzenlenemez; lütfen güncel revizyonu kullanın.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    old_no = siparis.siparis_no
    ok, errors = convert_proforma_to_order(db, siparis)
    if not ok:
        for err in errors:
            flash_error(err)
    else:
        flash_success(
            f"Proforma '{old_no}' kesin siparişe dönüştürüldü -> '{siparis.siparis_no}' (ONAYLANDI)."
        )
    return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))


@siparis_bp.route("/<int:siparis_id>/durum", methods=["POST"])
@require_permission("siparis", "yazma")
def siparis_durum_guncelle(siparis_id: int):
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)
    if siparis.durum == "REVİZE EDİLDİ":
        flash_error("Revize edilmiş eski belge düzenlenemez; lütfen güncel revizyonu kullanın.")
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    yeni_durum = request.form.get("durum", "").strip()
    ok, errors = update_siparis_durum(db, siparis, yeni_durum)
    if not ok:
        for err in errors:
            flash_error(err)
    else:
        flash_success(f"'{siparis.siparis_no}' durumu '{siparis.durum}' olarak güncellendi.")
    return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))


@siparis_bp.route("/<int:siparis_id>/revizyon", methods=["POST"])
@require_permission("siparis", "yazma")
def siparis_revizyon(siparis_id: int):
    db = get_db()
    user = get_current_user()
    if user is None:
        return redirect(url_for("auth.login"))

    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)

    gerekce = request.form.get("gerekce", "").strip()
    new_rev, errors = create_siparis_revision(
        db, siparis, gerekce=gerekce, user_id=user.id
    )
    if errors or new_rev is None:
        for err in errors:
            flash_error(err)
        return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))

    flash_success(
        f"'{siparis.siparis_no}' belgesi REVİZE EDİLDİ olarak işaretlendi; "
        f"'{new_rev.siparis_no}' revizyonu düzenlemeye açıldı."
    )
    return redirect(url_for("siparis.siparis_edit", siparis_id=new_rev.id))


@siparis_bp.route("/<int:siparis_id>/iptal", methods=["POST"])
@require_permission("siparis", "yazma")
def siparis_iptal(siparis_id: int):
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)

    gerekce = request.form.get("gerekce", "").strip()
    ok, errors = cancel_siparis_with_reason(db, siparis, gerekce=gerekce)
    if not ok:
        for err in errors:
            flash_error(err)
    else:
        flash_success(
            f"'{siparis.siparis_no}' iptal edildi ve bağlı tüm stok/plaka rezervasyonları boşa çıkarıldı."
        )
    return redirect(url_for("siparis.siparis_detail", siparis_id=siparis.id))


@siparis_bp.route("/<int:siparis_id>/yazdir")
@require_permission("siparis", "okuma")
def siparis_print(siparis_id: int):
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)

    lang = resolve_doc_lang(siparis.cari, request.args.get("lang"))
    include_packing = request.args.get("paket", "").strip().lower() in ("1", "true", "evet", "yes")
    packing = build_packing_list_data(db, siparis) if include_packing else None
    mahsuplar = list_mahsuplar_for_target(db, hedef_tip="PROFORMA", hedef_id=siparis.id)
    reklamasyon_indirim_satirlari = build_mahsup_display_rows(
        mahsuplar, siparis.para_birimi, lang=lang
    )
    return render_template(
        "siparis/siparis_print.html",
        siparis=siparis,
        lang=lang,
        include_packing=include_packing,
        packing=packing,
        reklamasyon_indirim_satirlari=reklamasyon_indirim_satirlari,
    )


@siparis_bp.route("/<int:siparis_id>/export")
@require_permission("siparis", "okuma")
def siparis_single_export(siparis_id: int):
    """Tekil Proforma / Sipariş belgesini reklamasyon indirim referanslarıyla Excel/PDF dışa aktarır."""
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)

    fmt = request.args.get("format", "excel").strip().lower()
    lang = resolve_doc_lang(siparis.cari, request.args.get("lang"))
    is_en = lang == "en"
    mahsuplar = list_mahsuplar_for_target(db, hedef_tip="PROFORMA", hedef_id=siparis.id)
    disc_rows = build_mahsup_display_rows(mahsuplar, siparis.para_birimi, lang=lang)

    columns = [
        ReportColumn("#", align="center", weight=4),
        ReportColumn("Description" if is_en else "Ürün / Taş Cinsi", weight=28),
        ReportColumn("Quantity" if is_en else "Miktar", align="right", num_format="#,##0.000", pdf_decimals=3, weight=10),
        ReportColumn("Unit" if is_en else "Birim", align="center", weight=6),
        ReportColumn("Unit Price" if is_en else "Birim Fiyat", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Amount" if is_en else "Tutar", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
    ]
    rows: list[list[object]] = []
    for k in siparis.kalemler:
        desc_txt = f"{k.kategori} - {k.tas_cinsi.ad if k.tas_cinsi else '-'}"
        if k.yuzey_islemi:
            desc_txt += f" / {k.yuzey_islemi.ad}"
        rows.append([k.sira_no, desc_txt, k.miktar, k.birim, k.birim_fiyat, k.satir_toplam])

    totals_rows: list[list[object]] = [
        ["", "Subtotal" if is_en else "Ara Toplam", "", "", "", siparis.ara_toplam],
    ]
    if siparis.ek_masraf_tutari and siparis.ek_masraf_tutari > 0:
        totals_rows.append(
            ["", "Freight / Extra Charges" if is_en else "Ek Masraf", "", "", "", siparis.ek_masraf_tutari]
        )
    if siparis.hesaplanan_kdv and siparis.hesaplanan_kdv > 0:
        totals_rows.append(
            ["", "VAT" if is_en else "KDV", "", "", "", siparis.hesaplanan_kdv]
        )
    for dr in disc_rows:
        totals_rows.append(["", dr["line_text"], "", "", "", -dr["tutar"]])
    totals_rows.append(
        [
            "",
            ("GRAND TOTAL" if is_en else "GENEL TOPLAM") + f" ({siparis.para_birimi})",
            "",
            "",
            "",
            siparis.cari_borc_tutari,
        ]
    )

    doc_title = (
        f"Proforma Invoice {siparis.siparis_no}"
        if is_en
        else f"Proforma / Sipariş {siparis.siparis_no}"
    )
    return send_table_export(
        fmt=fmt,
        filename_prefix=f"proforma_{siparis.siparis_no}_{lang}",
        title=doc_title,
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=f"{'Buyer' if is_en else 'Cari'}: {siparis.cari.unvan if siparis.cari else '-'}",
    )


@siparis_bp.route("/<int:siparis_id>/packing-list")
@require_permission("siparis", "okuma")
def siparis_packing_list(siparis_id: int):
    db = get_db()
    siparis = get_siparis_by_id(db, siparis_id)
    if siparis is None or not verify_record_company(siparis):
        abort(404)

    lang = resolve_doc_lang(siparis.cari, request.args.get("lang"))
    packing = build_packing_list_data(db, siparis)
    return render_template(
        "siparis/packing_list_print.html",
        siparis=siparis,
        lang=lang,
        packing=packing,
    )


@siparis_bp.route("/api/tcmb-kur")
@require_permission("siparis", "okuma")
def api_tcmb_kur():
    """Sipariş tarih ve para birimine göre otomatik TCMB satış kuru JSON servisi."""
    db = get_db()
    tarih_raw = request.args.get("tarih", "").strip()
    pb = request.args.get("para_birimi", "USD").strip().upper()
    try:
        target = date.fromisoformat(tarih_raw) if tarih_raw else date.today()
    except ValueError:
        target = date.today()

    try:
        turu = normalize_kur_turu(request.args.get("kur_turu"))
        rate, rate_date = get_tcmb_rate_for_date(db, target, pb, turu)
    except (KurBulunamadiError, ValueError) as exc:
        return jsonify({"hata": str(exc)}), 404
    return jsonify(
        {
            "para_birimi": pb,
            "kur_turu": turu,
            "kur": format_rate(rate),
            "kur_raw": str(rate),
            "kur_tarihi": format_tr_date(rate_date) if rate_date else "",
        }
    )


@siparis_bp.route("/karlilik-raporu")
@require_permission("siparis", "okuma")
def karlilik_raporu():
    """Tüm aktif/onaylı satış siparişlerinin gider ve net kârlılık raporu."""
    if not can_view_stock_cost():
        abort(403)
    db = get_db()
    firma_id = get_active_firma_id()
    q = request.args.get("q", "").strip()
    baslangic = request.args.get("baslangic", "").strip()
    bitis = request.args.get("bitis", "").strip()
    cari_id_raw = request.args.get("cari_id", "").strip()
    cari_id = int(cari_id_raw) if cari_id_raw.isdigit() else None

    report = build_sales_profitability_report(
        db,
        firma_id=firma_id,
        baslangic=baslangic,
        bitis=bitis,
        cari_id=cari_id,
        q=q,
    )
    musteriler = list_musteri_cariler(db, firma_id)

    return render_template(
        "siparis/karlilik_raporu.html",
        report=report,
        musteriler=musteriler,
        q=q,
        baslangic=baslangic,
        bitis=bitis,
        selected_cari_id=cari_id_raw,
    )


@siparis_bp.route("/karlilik-raporu/export")
@require_permission("siparis", "okuma")
def karlilik_raporu_export():
    """Satış Dosyası Kârlılık Raporu Excel (.xlsx) / PDF (.pdf) dışa aktarımı."""
    if not can_view_stock_cost():
        abort(403)
    db = get_db()
    firma_id = get_active_firma_id()
    fmt = request.args.get("format", "excel").strip().lower()
    q = request.args.get("q", "").strip()
    baslangic = request.args.get("baslangic", "").strip()
    bitis = request.args.get("bitis", "").strip()
    cari_id_raw = request.args.get("cari_id", "").strip()
    cari_id = int(cari_id_raw) if cari_id_raw.isdigit() else None

    report = build_sales_profitability_report(
        db,
        firma_id=firma_id,
        baslangic=baslangic,
        bitis=bitis,
        cari_id=cari_id,
        q=q,
    )
    cari_label = ""
    if cari_id:
        cobj = db.get(Cariler, cari_id)
        cari_label = cobj.unvan if (cobj and verify_record_company(cobj)) else f"Cari #{cari_id}"

    filter_summary = build_filter_summary(
        [
            ("Arama / Fatura No", q),
            ("Başlangıç", baslangic),
            ("Bitiş", bitis),
            ("Müşteri", cari_label),
        ]
    )

    columns = [
        ReportColumn("Sipariş No", align="left", weight=12),
        ReportColumn("Fatura No", align="left", weight=14),
        ReportColumn("Tarih", align="center", weight=9),
        ReportColumn("Müşteri", align="left", weight=18),
        ReportColumn("Satış Geliri (TRY)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("İade/Reklamasyon", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Ürün/Lot Maliyeti", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Doğrudan Satış Giderleri", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Net Kâr (TRY)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Marj (%)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=7),
    ]
    export_rows = [
        [
            r["siparis_no"],
            r["fatura_no_ozeti"] or "-",
            format_tr_date(r["tarih"]) if r["tarih"] else "-",
            r["cari_unvan"],
            r["satis_geliri_try"],
            r["iade_reklamasyon_try"],
            r["urun_maliyeti_try"],
            r["dogrudan_gider_try"],
            r["net_kar_try"],
            r["kar_marji_yuzde"],
        ]
        for r in report["rows"]
    ]
    t = report["totals"]
    totals_rows = [
        [
            "GENEL TOPLAM",
            "",
            f"{report['count']} Sipariş",
            "",
            t["satis_geliri_try"],
            t["iade_reklamasyon_try"],
            t["urun_maliyeti_try"],
            t["dogrudan_gider_try"],
            t["net_kar_try"],
            t["kar_marji_yuzde"],
        ]
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="satis_dosyasi_karlilik_raporu",
        title="SATIŞ DOSYASI KÂRLILIK RAPORU",
        columns=columns,
        rows=export_rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )
