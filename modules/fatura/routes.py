"""Faz 4A — Satış Faturası Flask Blueprint rotaları (/fatura/)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy import select

from core.accounting import get_invoice_paid_amount, list_active_bank_accounts
from core.attachments import get_attachment, resolve_attachment_abs_path
from core.auth import (
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.database import get_db
from core.document_flow import build_document_flow
from core.gcb import get_company_gcb
from core.i18n_docs import get_active_countries, resolve_doc_lang
from core.idempotency import idempotent_post
from core.models import MONEY_QUANT, PARA_BIRIMLERI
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
    format_input_decimal,
    format_rate,
    format_tr_date,
    format_tr_number,
)
from modules.fatura import services
from modules.fatura.models import (
    FATURA_DURUM_ETIKETLERI,
    FATURA_DURUMLARI,
    FATURA_TIPI_ETIKETLERI,
    FATURA_TIPLERI,
    Faturalar,
)

fatura_bp = Blueprint(
    "fatura",
    __name__,
    url_prefix="/fatura",
    template_folder="templates",
    static_folder="static",
)


def _extract_invoice_lines() -> list[dict[str, str]]:
    lot_ids = request.form.getlist("line_stok_lot_id[]")
    kodlar = request.form.getlist("line_stok_kodu[]")
    aciklamalar = request.form.getlist("line_aciklama[]")
    miktarlar = request.form.getlist("line_miktar[]")
    birimler = request.form.getlist("line_birim[]")
    fiyatlar = request.form.getlist("line_birim_fiyat[]")
    rows: list[dict[str, str]] = []
    n = max(len(aciklamalar), len(miktarlar), len(fiyatlar), len(kodlar), 0)
    for i in range(n):
        ac = aciklamalar[i].strip() if i < len(aciklamalar) else ""
        mk = miktarlar[i].strip() if i < len(miktarlar) else ""
        bf = fiyatlar[i].strip() if i < len(fiyatlar) else ""
        sk = kodlar[i].strip() if i < len(kodlar) else ""
        lid = lot_ids[i].strip() if i < len(lot_ids) else ""
        if any((ac, mk, bf, sk, lid)):
            rows.append(
                {
                    "stok_lot_id": lid,
                    "stok_kodu": sk,
                    "aciklama": ac,
                    "miktar": mk,
                    "birim": birimler[i].strip() if i < len(birimler) else "M2",
                    "birim_fiyat": bf,
                }
            )
    return rows


def _build_stock_picker_context(
    db,
    *,
    firma_id: int | None,
    cari_id: int | None = None,
    siparis_id: int | None = None,
    include_lot_ids: set[int] | None = None,
) -> dict:
    stock_payload = services.search_sellable_lots_with_facets(
        db,
        firma_id=firma_id,
        cari_id=cari_id,
        siparis_id=siparis_id,
        include_lot_ids=include_lot_ids,
        limit=250,
    )
    banka_hesaplari = list_active_bank_accounts(db, firma_id)
    return {
        "initial_sellable_lots": stock_payload["lots"],
        "initial_stock_facets": stock_payload["facets"],
        "banka_hesaplari": banka_hesaplari,
        "banka_hesaplari_json": [b.to_bank_details_dict() for b in banka_hesaplari],
        "pol_limanlar": list_active_limanlar(db, yukleme_only=True),
        "pod_limanlar": list_active_limanlar(db, bosaltma_only=True),
        "gtip_kodlari": list_active_gtip_kodlari(db),
        "ulkeler": get_active_countries(db),
    }


@fatura_bp.route("/")
@require_permission("finans", "okuma")
def faturalar_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "fatura_tipi": request.args.get("fatura_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    faturalar = services.list_faturalar(db, **filters)
    kpi = services.get_fatura_kpi_summary(db)
    return render_template(
        "fatura/faturalar_list.html",
        faturalar=faturalar,
        kpi=kpi,
        filters=filters,
        durumlar=FATURA_DURUMLARI,
        fatura_tipleri=FATURA_TIPLERI,
        para_birimleri=PARA_BIRIMLERI,
    )


@fatura_bp.route("/export")
@require_permission("finans", "okuma")
def faturalar_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "fatura_tipi": request.args.get("fatura_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    faturalar = services.list_faturalar(db, **filters)
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Durum", FATURA_DURUM_ETIKETLERI.get(filters["durum"], filters["durum"])),
            ("Tip", FATURA_TIPI_ETIKETLERI.get(filters["fatura_tipi"], filters["fatura_tipi"])),
            ("Döviz", filters["para_birimi"]),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    columns = [
        ReportColumn("Fatura No", align="left", weight=14),
        ReportColumn("Tarih", align="center", weight=9),
        ReportColumn("Tip", align="left", weight=14),
        ReportColumn("Müşteri (Cari)", align="left", weight=20),
        ReportColumn("Ara Toplam", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("KDV (%)", align="right", num_format="#,##0", pdf_decimals=0, weight=6),
        ReportColumn("KDV Tutarı", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
        ReportColumn("Genel Toplam", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Döviz", align="center", weight=6),
        ReportColumn("Durum", align="center", weight=9),
    ]

    export_rows = []
    totals_by_pb: dict[str, Decimal] = {}
    for f in faturalar:
        pb = (f.para_birimi or "USD").upper()
        gt = Decimal(f.genel_toplam or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        totals_by_pb[pb] = (totals_by_pb.get(pb, Decimal("0.00")) + gt).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        export_rows.append(
            [
                f.fatura_no,
                format_tr_date(f.fatura_tarihi),
                f.fatura_tipi_etiketi,
                f.cari.unvan if f.cari else "-",
                Decimal(f.ara_toplam or Decimal("0.00")),
                Decimal(f.kdv_orani or Decimal("0.00")),
                Decimal(f.kdv_tutari or Decimal("0.00")),
                gt,
                pb,
                f.durum_etiketi,
            ]
        )

    totals_rows = [
        ["TOPLAM", f"{len(faturalar)} Fatura", "", f"Döviz ({pb})", "", "", "", val, pb, ""]
        for pb, val in sorted(totals_by_pb.items())
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="satis_faturalari",
        title="SATIŞ FATURALARI LİSTESİ",
        columns=columns,
        rows=export_rows,
        totals_rows=totals_rows or None,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@fatura_bp.route("/sevkiyattan-olustur/<int:sevkiyat_id>", methods=["POST"])
@require_permission("finans", "yazma")
def fatura_from_sevkiyat(sevkiyat_id: int):
    """Tamamlanmış bir sevkiyattan tek tıkla taslak satış faturası üretip detay ekranına yönlendirir."""
    db = get_db()
    user = get_current_user()
    fatura, errors = services.create_draft_invoice_from_shipment(
        db,
        sevkiyat_id,
        firma_id=get_active_firma_id(),
        user_id=user.id if user is not None else None,
    )
    if errors or fatura is None:
        for err in errors:
            flash_error(err)
        return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=sevkiyat_id))

    flash_success(
        f"Sevkiyattan '{fatura.fatura_no}' taslak satış faturası oluşturuldu "
        f"({format_tr_number(fatura.genel_toplam, 2)} {fatura.para_birimi}). Onaylayarak cariye işleyebilirsiniz."
    )
    return redirect(url_for("fatura.fatura_detail", fatura_id=fatura.id))


@fatura_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def fatura_create():
    db = get_db()
    firma_id = get_active_firma_id()
    cariler = services.list_customer_cariler(db)
    kdv_oranlari = services.list_active_kdv_oranlari(db)
    shipments, orders = services.list_invoice_sources(db, firma_id=firma_id)
    suggested_no = (
        services.generate_next_fatura_no(db, firma_id=firma_id) if firma_id is not None else ""
    )

    if request.method == "POST":
        form_data = request.form.to_dict()
        form_data["reklamasyon_mahsup_id[]"] = request.form.getlist("reklamasyon_mahsup_id[]")
        form_data["reklamasyon_mahsup_tutar[]"] = request.form.getlist("reklamasyon_mahsup_tutar[]")
        lines = _extract_invoice_lines()
        user = get_current_user()
        fatura, errors = services.create_sales_invoice(
            db,
            form_data,
            lines=lines,
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if not errors and fatura is not None:
            flash_success(f"'{fatura.fatura_no}' satış faturası taslağı oluşturuldu.")
            return redirect(url_for("fatura.fatura_detail", fatura_id=fatura.id))

        for err in errors:
            flash_error(err)
        sel_cari = int(form_data["cari_id"]) if str(form_data.get("cari_id") or "").isdigit() else None
        sel_sip = int(form_data["siparis_id"]) if str(form_data.get("siparis_id") or "").isdigit() else None
        picker_ctx = _build_stock_picker_context(
            db, firma_id=firma_id, cari_id=sel_cari, siparis_id=sel_sip
        )
        avail_credits = (
            list_available_reklamasyon_credits(
                db,
                firma_id=firma_id,
                cari_id=sel_cari,
                para_birimi=form_data.get("para_birimi") or "USD",
            )
            if sel_cari
            else []
        )
        return render_template(
            "fatura/fatura_form.html",
            is_edit=False,
            fatura=None,
            form_data=form_data,
            lines=lines or [{"stok_lot_id": "", "stok_kodu": "", "aciklama": "", "miktar": "", "birim": "M2", "birim_fiyat": ""}],
            cariler=cariler,
            kdv_oranlari=kdv_oranlari,
            shipments=shipments,
            orders=orders,
            fatura_tipleri=FATURA_TIPLERI,
            para_birimleri=PARA_BIRIMLERI,
            suggested_no=suggested_no,
            available_reklamasyon_credits=avail_credits,
            **picker_ctx,
        )

    pre_svk = request.args.get("sevkiyat_id", type=int)
    pre_sip = request.args.get("siparis_id", type=int)
    pre_cari = request.args.get("cari_id", type=int)
    prefill, pre_lines = services.build_prefill_from_source(
        db,
        sevkiyat_id=pre_svk,
        siparis_id=pre_sip,
        firma_id=firma_id,
    )
    resolved_cari_id = (
        int(prefill["cari_id"])
        if str(prefill.get("cari_id") or "").isdigit()
        else pre_cari
    )
    resolved_sip_id = (
        int(prefill["siparis_id"])
        if str(prefill.get("siparis_id") or "").isdigit()
        else pre_sip
    )
    picker_ctx = _build_stock_picker_context(
        db,
        firma_id=firma_id,
        cari_id=resolved_cari_id,
        siparis_id=resolved_sip_id,
    )
    default_ftip = prefill.get("fatura_tipi", "SATIS_IHRACAT")
    default_pb = prefill.get("para_birimi", "USD")
    default_kur_turu = (
        "alis" if default_ftip == "SATIS_IHRACAT" else prefill.get("kur_turu", "satis")
    )
    default_kur = "" if default_ftip == "SATIS_IHRACAT" else prefill.get("kur", "")
    if not default_kur:
        if default_pb == "TRY":
            default_kur = "1,0000"
        else:
            try:
                _kval, _ = get_tcmb_rate_for_date(db, date.today(), default_pb, default_kur_turu)
                default_kur = format_rate(_kval)
            except KurBulunamadiError:
                default_kur = ""

    default_data = {
        "fatura_no": suggested_no,
        "fatura_tipi": default_ftip,
        "cari_id": prefill.get("cari_id", str(pre_cari) if pre_cari else ""),
        "siparis_id": prefill.get("siparis_id", ""),
        "sevkiyat_id": prefill.get("sevkiyat_id", ""),
        "fatura_tarihi": date.today().isoformat(),
        "vade_tarihi": "",
        "para_birimi": default_pb,
        "kur": default_kur,
        "kur_turu": default_kur_turu,
        "kdv_orani": prefill.get("kdv_orani", "0"),
        "banka_hesap_id": prefill.get("banka_hesap_id", ""),
        "yukleme_limani": prefill.get("yukleme_limani", ""),
        "varis_limani": prefill.get("varis_limani", ""),
        "gtip_kodu": prefill.get("gtip_kodu", ""),
        "kur_farkina_tabi": True,
        "ihrac_kayitli_ek_sure": False,
        "aciklama": prefill.get("aciklama", ""),
    }
    avail_credits = (
        list_available_reklamasyon_credits(
            db,
            firma_id=firma_id,
            cari_id=resolved_cari_id,
            para_birimi=default_data.get("para_birimi") or "USD",
        )
        if resolved_cari_id
        else []
    )
    return render_template(
        "fatura/fatura_form.html",
        is_edit=False,
        fatura=None,
        form_data=default_data,
        lines=pre_lines
        or [{"stok_lot_id": "", "stok_kodu": "", "aciklama": "", "miktar": "", "birim": "M2", "birim_fiyat": ""}],
        cariler=cariler,
        kdv_oranlari=kdv_oranlari,
        shipments=shipments,
        orders=orders,
        fatura_tipleri=FATURA_TIPLERI,
        para_birimleri=PARA_BIRIMLERI,
        suggested_no=suggested_no,
        available_reklamasyon_credits=avail_credits,
        **picker_ctx,
    )


@fatura_bp.route("/<int:fatura_id>/duzenle", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def fatura_edit(fatura_id: int):
    """TASLAK durumundaki satış faturasını düzenler."""
    db = get_db()
    detail = services.get_fatura_detail(db, fatura_id)
    if detail is None or not verify_record_company(detail["fatura"]):
        abort(404)
    fatura: Faturalar = detail["fatura"]
    if fatura.durum != "TASLAK":
        flash_error("Yalnızca TASLAK durumundaki satış faturaları düzenlenebilir.")
        return redirect(url_for("fatura.fatura_detail", fatura_id=fatura.id))

    firma_id = get_active_firma_id()
    cariler = services.list_customer_cariler(db)
    kdv_oranlari = services.list_active_kdv_oranlari(db)
    shipments, orders = services.list_invoice_sources(db, firma_id=firma_id)
    existing_lot_ids = {int(k.stok_lot_id) for k in fatura.kalemler if k.stok_lot_id}

    if request.method == "POST":
        form_data = request.form.to_dict()
        form_data["reklamasyon_mahsup_id[]"] = request.form.getlist("reklamasyon_mahsup_id[]")
        form_data["reklamasyon_mahsup_tutar[]"] = request.form.getlist("reklamasyon_mahsup_tutar[]")
        lines = _extract_invoice_lines()
        updated, errors = services.update_sales_invoice(
            db,
            fatura,
            form_data,
            lines=lines,
        )
        if not errors and updated is not None:
            flash_success(f"'{updated.fatura_no}' satış faturası taslağı güncellendi.")
            return redirect(url_for("fatura.fatura_detail", fatura_id=updated.id))

        for err in errors:
            flash_error(err)
        sel_cari = int(form_data["cari_id"]) if str(form_data.get("cari_id") or "").isdigit() else fatura.cari_id
        sel_sip = int(form_data["siparis_id"]) if str(form_data.get("siparis_id") or "").isdigit() else fatura.siparis_id
        picker_ctx = _build_stock_picker_context(
            db,
            firma_id=firma_id,
            cari_id=sel_cari,
            siparis_id=sel_sip,
            include_lot_ids=existing_lot_ids,
        )
        avail_credits = (
            list_available_reklamasyon_credits(
                db,
                firma_id=firma_id,
                cari_id=sel_cari,
                para_birimi=form_data.get("para_birimi") or fatura.para_birimi,
                include_target_tip="FATURA",
                include_target_id=fatura.id,
            )
            if sel_cari
            else []
        )
        return render_template(
            "fatura/fatura_form.html",
            is_edit=True,
            fatura=fatura,
            form_data=form_data,
            lines=lines or [{"stok_lot_id": "", "stok_kodu": "", "aciklama": "", "miktar": "", "birim": "M2", "birim_fiyat": ""}],
            cariler=cariler,
            kdv_oranlari=kdv_oranlari,
            shipments=shipments,
            orders=orders,
            fatura_tipleri=FATURA_TIPLERI,
            para_birimleri=PARA_BIRIMLERI,
            suggested_no=fatura.fatura_no,
            available_reklamasyon_credits=avail_credits,
            **picker_ctx,
        )

    form_data = {
        "fatura_no": fatura.fatura_no,
        "fatura_tipi": fatura.fatura_tipi,
        "cari_id": str(fatura.cari_id),
        "siparis_id": str(fatura.siparis_id) if fatura.siparis_id else "",
        "sevkiyat_id": str(fatura.sevkiyat_id) if fatura.sevkiyat_id else "",
        "fatura_tarihi": fatura.fatura_tarihi.isoformat(),
        "vade_tarihi": fatura.vade_tarihi.isoformat() if fatura.vade_tarihi else "",
        "para_birimi": fatura.para_birimi,
        "kur": format_rate(fatura.kur),
        "kur_turu": "alis" if fatura.fatura_tipi == "SATIS_IHRACAT" else (fatura.kur_turu or "satis"),
        "kdv_orani": str(int(fatura.kdv_orani)) if fatura.kdv_orani is not None else "0",
        "banka_hesap_id": str(fatura.banka_hesap_id) if fatura.banka_hesap_id else "",
        "yukleme_limani": fatura.yukleme_limani or "",
        "varis_limani": fatura.varis_limani or "",
        "gtip_kodu": fatura.gtip_kodu or "",
        "kur_farkina_tabi": bool(fatura.kur_farkina_tabi),
        "ihrac_kayitli_ek_sure": bool(fatura.ihrac_kayitli_ek_sure),
        "aciklama": fatura.aciklama or "",
    }
    lines = [
        {
            "stok_lot_id": str(k.stok_lot_id) if k.stok_lot_id else "",
            "stok_kodu": k.stok_kodu or "",
            "aciklama": k.aciklama,
            "miktar": format_input_decimal(k.miktar, 3),
            "birim": k.birim,
            "birim_fiyat": format_input_decimal(k.birim_fiyat, 2),
        }
        for k in fatura.kalemler
    ]
    picker_ctx = _build_stock_picker_context(
        db,
        firma_id=firma_id,
        cari_id=fatura.cari_id,
        siparis_id=fatura.siparis_id,
        include_lot_ids=existing_lot_ids,
    )
    avail_credits = list_available_reklamasyon_credits(
        db,
        firma_id=firma_id,
        cari_id=fatura.cari_id,
        para_birimi=fatura.para_birimi,
        include_target_tip="FATURA",
        include_target_id=fatura.id,
    )
    return render_template(
        "fatura/fatura_form.html",
        is_edit=True,
        fatura=fatura,
        form_data=form_data,
        lines=lines
        or [{"stok_lot_id": "", "stok_kodu": "", "aciklama": "", "miktar": "", "birim": "M2", "birim_fiyat": ""}],
        cariler=cariler,
        kdv_oranlari=kdv_oranlari,
        shipments=shipments,
        orders=orders,
        fatura_tipleri=FATURA_TIPLERI,
        para_birimleri=PARA_BIRIMLERI,
        suggested_no=fatura.fatura_no,
        available_reklamasyon_credits=avail_credits,
        **picker_ctx,
    )


@fatura_bp.route("/api/tcmb-kur")
@require_permission("finans", "okuma")
def api_tcmb_kur():
    """Seçilen tarih, para birimi ve kur türüne (alis/satis) göre TCMB kurunu JSON döndürür.

    İhracat faturalarında (`fatura_tipi=SATIS_IHRACAT`) kur türü mevzuat gereği otomatik `alis`
    olarak kilitlenir ve bağlı GÇB'nin `fiili_ihrac_tarihi` varsa o tarih esas alınır.
    """
    db = get_db()
    firma_id = get_active_firma_id()
    pb = (request.args.get("para_birimi") or "USD").strip().upper()
    ftip = (request.args.get("fatura_tipi") or "").strip().upper()
    raw_gcb_id = (request.args.get("gcb_id") or "").strip()
    raw_date = (request.args.get("tarih") or "").strip()
    try:
        dt = date.fromisoformat(raw_date) if raw_date else date.today()
    except ValueError:
        dt = date.today()

    kaynak = "FATURA_TARIHI"
    if ftip == "SATIS_IHRACAT" and raw_gcb_id.isdigit():
        gcb = get_company_gcb(db, int(raw_gcb_id), firma_id)
        if gcb is not None and gcb.fiili_ihrac_tarihi is not None:
            dt = gcb.fiili_ihrac_tarihi
            kaynak = "GCB_KAPANIS"

    try:
        turu = "alis" if ftip == "SATIS_IHRACAT" else normalize_kur_turu(request.args.get("kur_turu"))
        kur, kur_tarihi = get_tcmb_rate_for_date(db, dt, pb, turu)
    except (KurBulunamadiError, ValueError) as exc:
        return jsonify({"hata": str(exc)}), 404
    return jsonify(
        {
            "para_birimi": pb,
            "kur_turu": turu,
            "kur": format_rate(kur),
            "kur_raw": str(kur),
            "kur_tarihi": format_tr_date(kur_tarihi) if kur_tarihi else "",
            "kaynak": kaynak,
        }
    )


@fatura_bp.route("/api/stok-lotlari")
@require_permission("finans", "okuma")
def api_stok_lotlari():
    """Satış faturası çoklu stok seçici için kaskad filtre seçenekleri ve satılabilir lot JSON servisi."""
    db = get_db()
    firma_id = get_active_firma_id()
    cari_id = request.args.get("cari_id", type=int)
    siparis_id = request.args.get("siparis_id", type=int)
    payload = services.search_sellable_lots_with_facets(
        db,
        firma_id=firma_id,
        kategori=request.args.get("kategori", "").strip(),
        tas_cinsi_id=request.args.get("tas_cinsi_id", "").strip(),
        yuzey_islemi_id=request.args.get("yuzey_islemi_id", "").strip(),
        depo_id=request.args.get("depo_id", "").strip(),
        q=request.args.get("q", "").strip(),
        cari_id=cari_id,
        siparis_id=siparis_id,
        limit=300,
    )
    return jsonify(payload)


@fatura_bp.route("/<int:fatura_id>")
@require_permission("finans", "okuma")
def fatura_detail(fatura_id: int):
    db = get_db()
    detail = services.get_fatura_detail(db, fatura_id)
    if detail is None or not verify_record_company(detail["fatura"]):
        abort(404)
    fatura = detail["fatura"]
    odenen_tutar = get_invoice_paid_amount(db, fatura.id)
    kalan_tutar = max(
        Decimal("0.00"),
        (Decimal(fatura.genel_toplam or Decimal("0.00")) - odenen_tutar).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        ),
    )
    document_flow = build_document_flow(
        db, firma_id=fatura.firma_id, fatura_id=fatura.id
    )
    return render_template(
        "fatura/fatura_detail.html",
        odenen_tutar=odenen_tutar,
        kalan_tutar=kalan_tutar,
        document_flow=document_flow,
        **detail,
    )


@fatura_bp.route("/<int:fatura_id>/evrak/<int:belge_id>")
@require_permission("finans", "okuma")
def fatura_evrak_indir(fatura_id: int, belge_id: int):
    """Satış faturası ekini tarayıcıda önizler veya ?download=1 ile indirir."""
    db = get_db()
    fatura = db.get(Faturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)
    belge = get_attachment(
        db, belge_id, firma_id=fatura.firma_id, kaynak_tip="FATURA", kaynak_id=fatura.id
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


@fatura_bp.route("/<int:fatura_id>/onayla", methods=["POST"])
@require_permission("finans", "yazma")
@idempotent_post
def fatura_approve(fatura_id: int):
    db = get_db()
    fatura = db.get(Faturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)
    user = get_current_user()
    ok, errors = services.approve_sales_invoice(
        db,
        fatura,
        user_id=user.id if user is not None else None,
    )
    if ok:
        flash_success(
            f"'{fatura.fatura_no}' onaylandı ve müşteri carisine "
            f"{format_tr_number(fatura.genel_toplam, 2)} {fatura.para_birimi} borç işlendi."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("fatura.fatura_detail", fatura_id=fatura.id))


@fatura_bp.route("/<int:fatura_id>/iptal", methods=["POST"])
@require_permission("finans", "yazma")
def fatura_cancel(fatura_id: int):
    db = get_db()
    fatura = db.get(Faturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)
    ok, errors = services.cancel_sales_invoice(
        db,
        fatura,
        gerekce=request.form.get("gerekce", ""),
    )
    if ok:
        flash_success(
            f"'{fatura.fatura_no}' iptal edildi ve bağlı cari borç kaydı temizlendi."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("fatura.fatura_detail", fatura_id=fatura.id))


@fatura_bp.route("/<int:fatura_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def fatura_delete(fatura_id: int):
    db = get_db()
    fatura = db.get(Faturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)
    fatura_no = fatura.fatura_no
    ok, errors = services.delete_sales_invoice(
        db,
        fatura,
        gerekce=request.form.get("gerekce", ""),
    )
    if ok:
        flash_success(f"'{fatura_no}' satış faturası kalıcı olarak silindi.")
        return redirect(url_for("fatura.faturalar_list"))
    for err in errors:
        flash_error(err)
    return redirect(url_for("fatura.fatura_detail", fatura_id=fatura_id))


@fatura_bp.route("/<int:fatura_id>/ek-sure", methods=["POST"])
@require_permission("finans", "yazma")
def fatura_toggle_ek_sure(fatura_id: int):
    db = get_db()
    fatura = db.get(Faturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)
    raw_val = (request.form.get("ek_sure") or "").strip().lower()
    explicit = None if not raw_val else (raw_val in ("1", "true", "on", "evet"))
    ok, errors = services.toggle_ihrac_kayitli_ek_sure(db, fatura, ek_sure=explicit)
    if ok:
        if fatura.ihrac_kayitli_ek_sure:
            flash_success(f"'{fatura.fatura_no}' için +90 gün ihraç kayıtlı ek süresi tanımlandı (Toplam 180 gün).")
        else:
            flash_success(f"'{fatura.fatura_no}' için +90 gün ek süre bayrağı kaldırıldı.")
    else:
        for err in errors:
            flash_error(err)
    next_url = (request.form.get("next") or "").strip()
    if next_url.startswith("/") and not next_url.startswith("//"):
        return redirect(next_url)
    return redirect(url_for("fatura.fatura_detail", fatura_id=fatura.id))


@fatura_bp.route("/<int:fatura_id>/yazdir")
@require_permission("finans", "okuma")
def fatura_print(fatura_id: int):
    db = get_db()
    detail = services.get_fatura_detail(db, fatura_id)
    if detail is None or not verify_record_company(detail["fatura"]):
        abort(404)
    lang = resolve_doc_lang(detail["fatura"].cari, request.args.get("lang"))
    reklamasyon_indirim_satirlari = (
        detail["reklamasyon_indirim_satirlari_en"]
        if lang == "en"
        else detail["reklamasyon_indirim_satirlari_tr"]
    )
    return render_template(
        "fatura/fatura_print.html",
        lang=lang,
        reklamasyon_indirim_satirlari=reklamasyon_indirim_satirlari,
        **detail,
    )


@fatura_bp.route("/<int:fatura_id>/commercial-invoice")
@require_permission("finans", "okuma")
def fatura_commercial_invoice(fatura_id: int):
    """Commercial Invoice (ihracat ticari faturası) yazdırma görünümü — varsayılan EN, TR seçilebilir."""
    db = get_db()
    detail = services.get_fatura_detail(db, fatura_id)
    if detail is None or not verify_record_company(detail["fatura"]):
        abort(404)
    lang = "tr" if (request.args.get("lang") or "en").strip().lower() == "tr" else "en"
    reklamasyon_indirim_satirlari = (
        detail["reklamasyon_indirim_satirlari_en"]
        if lang == "en"
        else detail["reklamasyon_indirim_satirlari_tr"]
    )
    return render_template(
        "fatura/commercial_invoice.html",
        lang=lang,
        reklamasyon_indirim_satirlari=reklamasyon_indirim_satirlari,
        **detail,
    )


@fatura_bp.route("/sevkiyattan-commercial-invoice/<int:sevkiyat_id>")
@require_permission("finans", "okuma")
def sevkiyat_commercial_invoice(sevkiyat_id: int):
    """Sevkiyat detayından tek tıkla bağlı (iptal olmayan) faturanın Commercial Invoice çıktısını açar."""
    db = get_db()
    fatura = db.scalar(
        select(Faturalar)
        .where(
            Faturalar.sevkiyat_id == sevkiyat_id,
            Faturalar.firma_id == get_active_firma_id(),
            Faturalar.durum != "İPTAL",
        )
        .order_by(Faturalar.id.desc())
        .limit(1)
    )
    if fatura is None:
        flash_error("Bu sevkiyata bağlı fatura bulunamadı. Önce sevkiyattan fatura oluşturunuz.")
        return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=sevkiyat_id))
    return redirect(
        url_for("fatura.fatura_commercial_invoice", fatura_id=fatura.id, lang=request.args.get("lang") or "en")
    )


@fatura_bp.route("/<int:fatura_id>/export")
@require_permission("finans", "okuma")
def fatura_single_export(fatura_id: int):
    """Tekil Satış Faturasını reklamasyon indirim referanslarıyla Excel/PDF dışa aktarır."""
    db = get_db()
    detail = services.get_fatura_detail(db, fatura_id)
    if detail is None or not verify_record_company(detail["fatura"]):
        abort(404)
    fatura: Faturalar = detail["fatura"]
    fmt = request.args.get("format", "excel").strip().lower()
    lang = resolve_doc_lang(fatura.cari, request.args.get("lang"))
    is_en = lang == "en"
    mahsuplar = list_mahsuplar_for_target(db, hedef_tip="FATURA", hedef_id=fatura.id)
    disc_rows = build_mahsup_display_rows(mahsuplar, fatura.para_birimi, lang=lang)

    columns = [
        ReportColumn("#", align="center", weight=4),
        ReportColumn("Code" if is_en else "Stok Kodu", weight=12),
        ReportColumn("Description" if is_en else "Mal / Hizmet Açıklaması", weight=28),
        ReportColumn("Qty" if is_en else "Miktar", align="right", num_format="#,##0.000", pdf_decimals=3, weight=10),
        ReportColumn("Unit" if is_en else "Birim", align="center", weight=6),
        ReportColumn("Unit Price" if is_en else "Birim Fiyat", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Total Amount" if is_en else "Tutar", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
    ]
    rows: list[list[object]] = [
        [k.sira_no, k.stok_kodu or "-", k.aciklama, k.miktar, k.birim, k.birim_fiyat, k.satir_tutari]
        for k in fatura.kalemler
    ]
    totals_rows: list[list[object]] = [
        ["", "", "Subtotal" if is_en else "Ara Toplam", "", "", "", fatura.ara_toplam],
        ["", "", ("VAT" if is_en else "KDV") + f" (%{int(fatura.kdv_orani or 0)})", "", "", "", fatura.kdv_tutari],
    ]
    for dr in disc_rows:
        totals_rows.append(["", "", dr["line_text"], "", "", "", -dr["tutar"]])
    totals_rows.append(
        [
            "",
            "",
            ("GRAND TOTAL" if is_en else "GENEL TOPLAM") + f" ({fatura.para_birimi})",
            "",
            "",
            "",
            fatura.genel_toplam,
        ]
    )

    return send_table_export(
        fmt=fmt,
        filename_prefix=f"fatura_{fatura.fatura_no}_{lang}",
        title=f"{'Commercial Invoice' if is_en else 'Satış Faturası'} {fatura.fatura_no}",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=f"{'Buyer' if is_en else 'Alıcı'}: {fatura.cari.unvan if fatura.cari else '-'}",
    )
