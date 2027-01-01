"""Faz 4B — Kasa/Banka Tahsilat & Ödeme Flask Blueprint rotaları (/finans/)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_file, url_for

from core.accounting import get_invoice_paid_amount
from core.auth import (
    get_active_firma_id,
    get_current_user,
    require_kdv_kilidi_manager,
    require_permission,
    verify_record_company,
)
from core.cashflow import HORIZON_OPTIONS, build_cashflow_projection
from core.database import get_db
from core.document_flow import list_active_sales_orders, list_active_shipments
from core.gcb import list_company_gcb_records
from core.idempotency import idempotent_post
from core.inventory import get_sales_invoice_snapshot
from core.kdv import (
    calculate_monthly_kdv_summary,
    create_yuklenilen_kdv_kalemi,
    delete_yuklenilen_kdv_kalemi,
    list_ihrac_kayitli_uyarilar,
    list_kdv_donem_kilitleri,
    list_yuklenilen_kdv_secilebilir_gelen_faturalar,
    parse_donem,
    serialize_kdv_summary_json,
    set_kdv_donem_kilidi,
    sync_otomatik_kdv_donem_kilitleri,
)
from core.models import (
    KDV_IADE_DURUMLARI,
    KDV_IADE_TURLERI,
    NAKIT_PLAN_YONLERI,
    PARA_BIRIMLERI,
    SABIT_GIDER_KATEGORILERI,
    SATIS_GIDER_TURLERI,
    KasaBankaHareketleri,
    KdvIadeDosyalari,
    NakitPlanKalemleri,
    SabitGiderler,
    YuklenilenKdvKalemleri,
)
from core.reporting import ReportColumn, ReportSection, build_filter_summary, send_table_export
from core.utils import flash_error, flash_success, format_tr_date, format_tr_number
from modules.finans import services
from modules.finans.mali_musavir_export import EXCEL_MIME, build_mali_musavir_paketi_xlsx

finans_bp = Blueprint(
    "finans",
    __name__,
    url_prefix="/finans",
    template_folder="templates",
)


@finans_bp.route("/")
@finans_bp.route("/hareketler")
@require_permission("finans", "okuma")
def hareketler_list():
    db = get_db()
    firma_id = get_active_firma_id()
    filters = {
        "q": request.args.get("q", "").strip(),
        "islem_turu": request.args.get("islem_turu", "").strip(),
        "kasa_banka_id": request.args.get("kasa_banka_id", "").strip(),
        "cari_id": request.args.get("cari_id", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    hareketler = services.list_finans_hareketleri(db, **filters)
    kpi = services.get_finans_kpi_summary(db, firma_id=firma_id)
    hesaplar, cariler, _ = services.list_form_options(db, firma_id=firma_id)
    return render_template(
        "finans/hareketler_list.html",
        hareketler=hareketler,
        kpi=kpi,
        filters=filters,
        hesaplar=hesaplar,
        cariler=cariler,
        islem_turleri=services.FINANS_ISLEM_TURLERI,
    )


@finans_bp.route("/export")
@require_permission("finans", "okuma")
def hareketler_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "islem_turu": request.args.get("islem_turu", "").strip(),
        "kasa_banka_id": request.args.get("kasa_banka_id", "").strip(),
        "cari_id": request.args.get("cari_id", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    hareketler = services.list_finans_hareketleri(db, **filters)
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("İşlem Türü", services.FINANS_ISLEM_ETIKETLERI.get(filters["islem_turu"], filters["islem_turu"])),
            ("Durum", filters["durum"]),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    columns = [
        ReportColumn("Tarih", align="center", weight=9),
        ReportColumn("İşlem", align="center", weight=10),
        ReportColumn("Belge / Dekont No", align="left", weight=12),
        ReportColumn("Kasa / Banka", align="left", weight=16),
        ReportColumn("Cari Hesap", align="left", weight=18),
        ReportColumn("Hesap Tutarı", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Hesap Döviz", align="center", weight=6),
        ReportColumn("Cari Karşılığı", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Cari Döviz", align="center", weight=6),
        ReportColumn("Kur", align="right", num_format="#,##0.0000", pdf_decimals=4, weight=8),
        ReportColumn("Durum", align="center", weight=8),
    ]
    rows = [
        [
            format_tr_date(h.tarih),
            services.FINANS_ISLEM_ETIKETLERI.get(h.islem_turu, h.islem_turu),
            h.belge_no or f"KBH-{h.id}",
            h.kasa_banka.hesap_adi if h.kasa_banka else "-",
            h.cari.unvan if h.cari else "-",
            Decimal(h.tutar or Decimal("0.00")),
            h.para_birimi,
            Decimal(h.cari_tutar or Decimal("0.00")),
            h.cari_para_birimi,
            Decimal(h.kur_degeri or Decimal("1.0000")),
            h.durum,
        ]
        for h in hareketler
    ]
    return send_table_export(
        fmt=fmt,
        filename_prefix="tahsilat_odeme_listesi",
        title="TAHSİLAT & ÖDEME HAREKETLERİ",
        columns=columns,
        rows=rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@finans_bp.route("/mali-musavir-paket", methods=["GET"])
@require_permission("finans", "okuma")
def mali_musavir_paket_export():
    """Aktif firma ve (yil, ay) dönemi için 5 sayfalı Mali Müşavir Excel (.xlsx) paketi indirir."""
    db = get_db()
    firma_id = get_active_firma_id()
    raw_yil = request.args.get("yil", "").strip()
    raw_ay = request.args.get("ay", "").strip()
    raw_donem = request.args.get("donem", "").strip()

    if raw_yil and raw_ay:
        try:
            yil = int(raw_yil)
            ay = int(raw_ay)
        except ValueError:
            abort(400, description="Geçersiz yıl/ay parametresi.")
    else:
        try:
            _, start_d, _ = parse_donem(raw_donem or None)
        except ValueError:
            abort(400, description="Dönem formatı YYYY-AA olmalıdır.")
        yil, ay = start_d.year, start_d.month

    try:
        buf = build_mali_musavir_paketi_xlsx(db, firma_id=firma_id, yil=yil, ay=ay)
    except ValueError as exc:
        abort(400, description=str(exc))

    return send_file(
        buf,
        mimetype=EXCEL_MIME,
        as_attachment=True,
        download_name=f"mali_musavir_paketi_{yil:04d}_{ay:02d}.xlsx",
    )


@finans_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("finans", "yazma")
@idempotent_post
def hareket_create():
    db = get_db()
    firma_id = get_active_firma_id()
    hesaplar, cariler, faturalar = services.list_form_options(db, firma_id=firma_id)
    siparisler = list_active_sales_orders(db, firma_id=firma_id)
    sevkiyatlar = list_active_shipments(db, firma_id=firma_id)

    if request.method == "POST":
        form_data = request.form.to_dict()
        user = get_current_user()
        rec, errors = services.record_cari_payment(
            db,
            form_data,
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if not errors and rec is not None:
            lbl = "Tahsilat" if rec.islem_turu == "TAHSILAT" else "Ödeme"
            flash_success(
                f"{lbl} kaydedildi: {format_tr_number(rec.tutar, 2)} {rec.para_birimi} "
                f"(Cari: {format_tr_number(rec.cari_tutar, 2)} {rec.cari_para_birimi})."
            )
            if rec.fatura_id:
                return redirect(url_for("fatura.fatura_detail", fatura_id=rec.fatura_id))
            return redirect(url_for("finans.hareketler_list"))

        for err in errors:
            flash_error(err)
        return render_template(
            "finans/hareket_form.html",
            form_data=form_data,
            hesaplar=hesaplar,
            cariler=cariler,
            faturalar=faturalar,
            siparisler=siparisler,
            sevkiyatlar=sevkiyatlar,
            satis_gider_turleri=SATIS_GIDER_TURLERI,
            islem_turleri=services.FINANS_ISLEM_TURLERI,
            para_birimleri=PARA_BIRIMLERI,
        )

    pre_tip = request.args.get("islem_turu", "TAHSILAT").strip().upper()
    if pre_tip not in services.FINANS_ISLEM_KODLARI:
        pre_tip = "TAHSILAT"
    pre_cari_id = request.args.get("cari_id", "").strip()
    pre_fatura_id = request.args.get("fatura_id", "").strip()
    pre_tutar = ""
    pre_cari_pb = ""
    if pre_fatura_id.isdigit():
        fsnap = get_sales_invoice_snapshot(db, int(pre_fatura_id))
        if fsnap and (firma_id is None or fsnap.get("firma_id") == firma_id):
            pre_cari_id = str(fsnap["cari_id"])
            pre_cari_pb = str(fsnap.get("para_birimi") or "USD").upper()
            paid = get_invoice_paid_amount(db, int(fsnap["id"]))
            rem = max(Decimal("0.00"), Decimal(fsnap["genel_toplam"] or Decimal("0.00")) - paid)
            if rem > Decimal("0.00"):
                pre_tutar = format_tr_number(rem, 2)

    default_data = {
        "islem_turu": pre_tip,
        "cari_id": pre_cari_id,
        "fatura_id": pre_fatura_id,
        "siparis_id": request.args.get("siparis_id", "").strip(),
        "sevkiyat_id": request.args.get("sevkiyat_id", "").strip(),
        "gider_turu": request.args.get("gider_turu", "").strip().upper(),
        "cari_para_birimi": pre_cari_pb,
        "tutar": pre_tutar,
        "tarih": date.today().isoformat(),
        "kur_degeri": "",
        "belge_no": "",
        "aciklama": "",
    }
    return render_template(
        "finans/hareket_form.html",
        form_data=default_data,
        hesaplar=hesaplar,
        cariler=cariler,
        faturalar=faturalar,
        siparisler=siparisler,
        sevkiyatlar=sevkiyatlar,
        satis_gider_turleri=SATIS_GIDER_TURLERI,
        islem_turleri=services.FINANS_ISLEM_TURLERI,
        para_birimleri=PARA_BIRIMLERI,
    )


@finans_bp.route("/<int:hareket_id>/iptal", methods=["POST"])
@require_permission("finans", "yazma")
def hareket_cancel(hareket_id: int):
    db = get_db()
    rec = db.get(KasaBankaHareketleri, hareket_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    ok, errors = services.cancel_cari_payment(db, rec, gerekce=request.form.get("gerekce", ""))
    if ok:
        flash_success("Finans hareketi iptal edildi; kasa/banka ve cari bakiyeleri geri alındı.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.hareketler_list"))


@finans_bp.route("/nakit-akisi")
@require_permission("finans", "okuma")
def nakit_akisi():
    """Nakit Akışı & Vade Projeksiyonu (30/60/90 gün veya özel aralık, günlük/haftalık/takvim)."""
    db = get_db()
    firma_id = get_active_firma_id()
    ufuk = request.args.get("ufuk", "30").strip().lower()
    baslangic = request.args.get("baslangic", "").strip()
    bitis = request.args.get("bitis", "").strip()
    para_birimi = request.args.get("para_birimi", "").strip().upper()
    gorunum = request.args.get("gorunum", "gunluk").strip().lower()
    siparis_dahil = request.args.get("siparis_dahil", "").strip() in ("1", "true", "on", "evet")

    proj = build_cashflow_projection(
        db,
        firma_id=firma_id,
        ufuk=ufuk,
        baslangic_str=baslangic,
        bitis_str=bitis,
        para_birimi=para_birimi,
        siparis_dahil=siparis_dahil,
        gorunum=gorunum,
    )
    return render_template(
        "finans/nakit_akisi.html",
        proj=proj,
        horizon_options=HORIZON_OPTIONS,
        para_birimleri=PARA_BIRIMLERI,
    )


@finans_bp.route("/nakit-akisi/export")
@require_permission("finans", "okuma")
def nakit_akisi_export():
    """Nakit Akışı & Vade Projeksiyonu filtre uyumlu Excel (.xlsx) dışa aktarımı."""
    db = get_db()
    firma_id = get_active_firma_id()
    ufuk = request.args.get("ufuk", "30").strip().lower()
    baslangic = request.args.get("baslangic", "").strip()
    bitis = request.args.get("bitis", "").strip()
    para_birimi = request.args.get("para_birimi", "").strip().upper()
    siparis_dahil = request.args.get("siparis_dahil", "").strip() in ("1", "true", "on", "evet")

    proj = build_cashflow_projection(
        db,
        firma_id=firma_id,
        ufuk=ufuk,
        baslangic_str=baslangic,
        bitis_str=bitis,
        para_birimi=para_birimi,
        siparis_dahil=siparis_dahil,
        gorunum="gunluk",
    )

    ufuk_lbl = {
        "30": "30 Gün",
        "60": "60 Gün",
        "90": "90 Gün",
        "ozel": "Özel Tarih Aralığı",
    }.get(proj["ufuk"], proj["ufuk"])
    filter_summary = build_filter_summary(
        [
            ("Zaman Ufku", ufuk_lbl),
            ("Dönem", f"{format_tr_date(proj['baslangic'])} - {format_tr_date(proj['bitis'])}"),
            ("Döviz", proj["para_birimi"] or "Tümü (TRY / USD / EUR)"),
            ("Kesinleşmiş Siparişler", "Dahil" if proj["siparis_dahil"] else "Hariç"),
        ]
    )

    columns = [
        ReportColumn("Vade Tarihi", align="center", weight=10),
        ReportColumn("Yön", align="center", weight=8),
        ReportColumn("Belge Türü", align="left", weight=14),
        ReportColumn("Belge No", align="left", weight=14),
        ReportColumn("Cari Hesap", align="left", weight=22),
        ReportColumn("Döviz", align="center", weight=6),
        ReportColumn("Beklenen Giriş", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("Beklenen Çıkış", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("Yürüyen Bakiye", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("Durum / Uyarı", align="center", weight=12),
    ]

    rows: list[list] = []
    # Açılış bakiyesi satırları
    for cs in proj["currency_summary"]:
        pb = cs["para_birimi"]
        rows.append(
            [
                format_tr_date(proj["baslangic"]),
                "AÇILIŞ",
                "Kasa / Banka Başlangıç",
                "—",
                "Mevcut Nakit & Banka Bakiyesi",
                pb,
                Decimal("0.00"),
                Decimal("0.00"),
                cs["baslangic"],
                "EKSİ BAKİYE" if cs["baslangic"] < Decimal("0.00") else "AÇILIŞ",
            ]
        )

    for fr in proj["flat_rows"]:
        it = fr["item"]
        rows.append(
            [
                format_tr_date(it.vade_tarihi),
                "GİRİŞ" if it.yon == "GIRIS" else "ÇIKIŞ",
                it.kaynak_etiketi,
                it.belge_no,
                it.cari_unvan,
                it.para_birimi,
                fr["giris"],
                fr["cikis"],
                fr["kumulatif"],
                "EKSİ UYARI" if fr["eksi_uyari"] else it.durum,
            ]
        )

    totals_rows = [
        [
            "",
            "",
            "",
            "",
            f"DÖNEM PROJEKSİYON ÖZETİ ({cs['para_birimi']})",
            cs["para_birimi"],
            cs["giris"],
            cs["cikis"],
            cs["projeksiyon"],
            "EKSİ RİSK" if cs["eksi_uyari"] else "POZİTİF",
        ]
        for cs in proj["currency_summary"]
    ]

    return send_table_export(
        fmt="excel",
        filename_prefix="nakit_akisi_projeksiyonu",
        title="NAKİT AKIŞI & VADE PROJEKSİYONU",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


# ============================================================================
# PAKET 2A: SABİT GİDERLER (/finans/sabit-giderler)
# ============================================================================


@finans_bp.route("/sabit-giderler", methods=["GET", "POST"])
@require_permission("finans", "okuma")
def sabit_giderler_list():
    db = get_db()
    firma_id = get_active_firma_id()

    if request.method == "POST":
        return sabit_gider_create()

    filters = {
        "q": request.args.get("q", "").strip(),
        "kategori": request.args.get("kategori", "").strip().upper(),
        "durum": request.args.get("durum", "").strip().upper(),
        "para_birimi": request.args.get("para_birimi", "").strip().upper(),
    }
    items = services.list_sabit_giderler(db, firma_id=firma_id, **filters)
    summary = services.summarize_sabit_giderler(items)
    edit_id_raw = request.args.get("duzenle", "").strip()
    edit_item = None
    if edit_id_raw.isdigit():
        cand = db.get(SabitGiderler, int(edit_id_raw))
        if cand is not None and verify_record_company(cand):
            edit_item = cand

    return render_template(
        "finans/sabit_giderler.html",
        items=items,
        summary=summary,
        filters=filters,
        edit_item=edit_item,
        kategoriler=SABIT_GIDER_KATEGORILERI,
        para_birimleri=PARA_BIRIMLERI,
    )


@finans_bp.route("/sabit-giderler/yeni", methods=["POST"])
@require_permission("finans", "yazma")
def sabit_gider_create():
    db = get_db()
    firma_id = get_active_firma_id()
    rec, errors = services.save_sabit_gider(db, request.form.to_dict(), firma_id=firma_id)
    if not errors and rec is not None:
        flash_success(
            f"Sabit gider eklendi: {rec.ad} ({format_tr_number(rec.tutar, 2)} {rec.para_birimi}, her ayın {rec.odeme_gunu}. günü)."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.sabit_giderler_list"))


@finans_bp.route("/sabit-giderler/<int:gider_id>/guncelle", methods=["POST"])
@require_permission("finans", "yazma")
def sabit_gider_update(gider_id: int):
    db = get_db()
    rec = db.get(SabitGiderler, gider_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    updated, errors = services.save_sabit_gider(db, request.form.to_dict(), gider=rec)
    if not errors and updated is not None:
        flash_success(f"Sabit gider güncellendi: {updated.ad}.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.sabit_giderler_list"))


@finans_bp.route("/sabit-giderler/<int:gider_id>/durum", methods=["POST"])
@require_permission("finans", "yazma")
def sabit_gider_toggle(gider_id: int):
    db = get_db()
    rec = db.get(SabitGiderler, gider_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    ok, errors = services.toggle_sabit_gider_aktif(db, rec)
    if ok:
        flash_success(f"'{rec.ad}' durumu {'Aktif' if rec.aktif else 'Pasif'} olarak güncellendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.sabit_giderler_list"))


@finans_bp.route("/sabit-giderler/<int:gider_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def sabit_gider_delete(gider_id: int):
    db = get_db()
    rec = db.get(SabitGiderler, gider_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    ad = rec.ad
    ok, errors = services.delete_sabit_gider(db, rec)
    if ok:
        flash_success(f"Sabit gider silindi: {ad}.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.sabit_giderler_list"))


# ============================================================================
# PAKET 2A: MANUEL NAKİT PLAN KALEMLERİ (/finans/nakit-plan)
# ============================================================================


@finans_bp.route("/nakit-plan", methods=["GET", "POST"])
@require_permission("finans", "okuma")
def nakit_plan_list():
    db = get_db()
    firma_id = get_active_firma_id()

    if request.method == "POST":
        return nakit_plan_create()

    filters = {
        "q": request.args.get("q", "").strip(),
        "yon": request.args.get("yon", "").strip().upper(),
        "durum": request.args.get("durum", "").strip().upper(),
        "para_birimi": request.args.get("para_birimi", "").strip().upper(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    items = services.list_nakit_plan_kalemleri(db, firma_id=firma_id, **filters)
    summary = services.summarize_nakit_plan_kalemleri(items)
    edit_id_raw = request.args.get("duzenle", "").strip()
    edit_item = None
    if edit_id_raw.isdigit():
        cand = db.get(NakitPlanKalemleri, int(edit_id_raw))
        if cand is not None and verify_record_company(cand):
            edit_item = cand

    kasa_hesaplari = [h for h in services.list_form_options(db, firma_id=firma_id)[0]]
    return render_template(
        "finans/nakit_plan.html",
        items=items,
        kasa_hesaplari=kasa_hesaplari,
        summary=summary,
        filters=filters,
        edit_item=edit_item,
        yonler=NAKIT_PLAN_YONLERI,
        para_birimleri=PARA_BIRIMLERI,
        today_iso=date.today().isoformat(),
    )


@finans_bp.route("/nakit-plan/yeni", methods=["POST"])
@require_permission("finans", "yazma")
def nakit_plan_create():
    db = get_db()
    firma_id = get_active_firma_id()
    rec, errors = services.save_nakit_plan_kalemi(db, request.form.to_dict(), firma_id=firma_id)
    if not errors and rec is not None:
        flash_success(
            f"Nakit plan kalemi eklendi: {format_tr_date(rec.tarih)} • {format_tr_number(rec.tutar, 2)} {rec.para_birimi}."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.nakit_plan_list"))


@finans_bp.route("/nakit-plan/<int:kalem_id>/guncelle", methods=["POST"])
@require_permission("finans", "yazma")
def nakit_plan_update(kalem_id: int):
    db = get_db()
    rec = db.get(NakitPlanKalemleri, kalem_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    updated, errors = services.save_nakit_plan_kalemi(db, request.form.to_dict(), kalem=rec)
    if not errors and updated is not None:
        flash_success("Nakit plan kalemi güncellendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.nakit_plan_list"))


def _nakit_plan_sonuc(ok: bool, errors: list[str], okmsg: str):
    if ok:
        flash_success(okmsg)
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.nakit_plan_list"))


@finans_bp.route("/nakit-plan/<int:kalem_id>/gerceklesti", methods=["POST"])
@require_permission("finans", "yazma")
@idempotent_post
def nakit_plan_toggle(kalem_id: int):
    """Bekleyen kalemi seçilen Kasa/Banka hesabında atomik olarak gerçekleştirir."""
    db = get_db()
    rec = db.get(NakitPlanKalemleri, kalem_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    user = get_current_user()
    ok, errors = services.gerceklestir_nakit_plan_kalemi(
        db, rec, request.form.to_dict(), user_id=getattr(user, "id", None)
    )
    return _nakit_plan_sonuc(
        ok, errors, "Nakit plan kalemi gerçekleşti; kasa/banka hareketi oluşturuldu ve bakiye güncellendi."
    )


@finans_bp.route("/nakit-plan/<int:kalem_id>/bekliyor", methods=["POST"])
@require_permission("finans", "yazma")
@idempotent_post
def nakit_plan_bekliyor(kalem_id: int):
    """Gerçekleşmiş kalemi geri alır; bağlı kasa/banka hareketini iptal eder."""
    db = get_db()
    rec = db.get(NakitPlanKalemleri, kalem_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    ok, errors = services.toggle_nakit_plan_gerceklesti(db, rec)
    return _nakit_plan_sonuc(
        ok, errors, "Nakit plan kalemi 'Bekliyor' durumuna alındı; bağlı kasa/banka hareketi iptal edildi."
    )

@finans_bp.route("/nakit-plan/<int:kalem_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def nakit_plan_delete(kalem_id: int):
    db = get_db()
    rec = db.get(NakitPlanKalemleri, kalem_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    ok, errors = services.delete_nakit_plan_kalemi(db, rec)
    if ok:
        flash_success("Nakit plan kalemi silindi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("finans.nakit_plan_list"))


# ============================================================================
# PAKET 2A: KDV İADE DOSYALARI (/kdv-iade) & AYLIK KDV ÖZETİ (/api/kdv-ozet)
# ============================================================================

kdv_iade_bp = Blueprint(
    "kdv_iade",
    __name__,
    template_folder="templates",
)


@kdv_iade_bp.route("/kdv-iade", methods=["GET", "POST"])
@require_permission("finans", "okuma")
def kdv_iade_list():
    db = get_db()
    firma_id = get_active_firma_id()

    if request.method == "POST":
        return kdv_iade_create()

    raw_donem = request.args.get("donem", "").strip()
    try:
        active_donem, active_start, _ = parse_donem(raw_donem or None)
    except ValueError:
        flash_error("Geçersiz dönem formatı; geçerli ay gösteriliyor (YYYY-AA).")
        active_donem, active_start, _ = parse_donem(None)

    sync_otomatik_kdv_donem_kilitleri(
        db,
        firma_id=firma_id,
        extra_periods=[(active_start.year, active_start.month)],
    )

    filters = {
        "donem": raw_donem,
        "tur": request.args.get("tur", "").strip().upper(),
        "durum": request.args.get("durum", "").strip().upper(),
        "q": request.args.get("q", "").strip(),
    }
    kdv_ozet = calculate_monthly_kdv_summary(db, firma_id=firma_id, donem=active_donem)
    dosyalar = services.list_kdv_iade_dosyalari(db, firma_id=firma_id, **filters)
    kilitli_donemler = list_kdv_donem_kilitleri(db, firma_id=firma_id, sadece_kilitli=True)
    ihrac_kayitli_uyarilar = list_ihrac_kayitli_uyarilar(db, firma_id=firma_id)
    secilebilir_gelen_faturalar = list_yuklenilen_kdv_secilebilir_gelen_faturalar(
        db, firma_id=firma_id
    )
    secilebilir_gcbler = list_company_gcb_records(db, firma_id)

    edit_id_raw = request.args.get("duzenle", "").strip()
    edit_item = None
    if edit_id_raw.isdigit():
        cand = db.get(KdvIadeDosyalari, int(edit_id_raw))
        if cand is not None and verify_record_company(cand):
            edit_item = cand

    return render_template(
        "finans/kdv_iade.html",
        active_donem=active_donem,
        kdv_ozet=kdv_ozet,
        dosyalar=dosyalar,
        kilitli_donemler=kilitli_donemler,
        ihrac_kayitli_uyarilar=ihrac_kayitli_uyarilar,
        secilebilir_gelen_faturalar=secilebilir_gelen_faturalar,
        secilebilir_gcbler=secilebilir_gcbler,
        filters=filters,
        edit_item=edit_item,
        iade_turleri=KDV_IADE_TURLERI,
        iade_durumlari=KDV_IADE_DURUMLARI,
    )


@kdv_iade_bp.route("/kdv-iade/yeni", methods=["POST"])
@require_permission("finans", "yazma")
def kdv_iade_create():
    db = get_db()
    firma_id = get_active_firma_id()
    form_data = request.form.to_dict()
    rec, errors = services.save_kdv_iade_dosyasi(db, form_data, firma_id=firma_id)
    if not errors and rec is not None:
        flash_success(
            f"KDV iade dosyası oluşturuldu: {rec.donem} • {rec.tur_etiketi} ({format_tr_number(rec.tutar, 2)} TRY)."
        )
        return redirect(url_for("kdv_iade.kdv_iade_list", donem=rec.donem))
    for err in errors:
        flash_error(err)
    return redirect(url_for("kdv_iade.kdv_iade_list", donem=form_data.get("donem") or None))


@kdv_iade_bp.route("/kdv-iade/<int:dosya_id>/guncelle", methods=["POST"])
@require_permission("finans", "yazma")
def kdv_iade_update(dosya_id: int):
    db = get_db()
    rec = db.get(KdvIadeDosyalari, dosya_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    form_data = request.form.to_dict()
    updated, errors = services.save_kdv_iade_dosyasi(db, form_data, dosya=rec)
    if not errors and updated is not None:
        flash_success(f"KDV iade dosyası güncellendi ({updated.donem} • {updated.durum_etiketi}).")
        return redirect(url_for("kdv_iade.kdv_iade_list", donem=updated.donem))
    for err in errors:
        flash_error(err)
    return redirect(url_for("kdv_iade.kdv_iade_list", donem=rec.donem))


@kdv_iade_bp.route("/kdv-iade/<int:dosya_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def kdv_iade_delete(dosya_id: int):
    db = get_db()
    rec = db.get(KdvIadeDosyalari, dosya_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    donem = rec.donem
    ok, errors = services.delete_kdv_iade_dosyasi(db, rec)
    if ok:
        flash_success(f"KDV iade dosyası silindi ({donem}).")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("kdv_iade.kdv_iade_list", donem=donem))


@kdv_iade_bp.route("/kdv-iade/donem-kilitle", methods=["POST"])
@require_kdv_kilidi_manager
def kdv_donem_kilitle():
    """Seçili KDV dönemini (ay/yıl) kilitler — yetkili admin / muhasebe kullanıcısı."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    raw_donem = (request.form.get("donem") or "").strip()
    raw_yil = (request.form.get("yil") or "").strip()
    raw_ay = (request.form.get("ay") or "").strip()
    aciklama = (request.form.get("aciklama") or "").strip()

    rec, errors = set_kdv_donem_kilidi(
        db,
        firma_id=firma_id,
        yil=int(raw_yil) if raw_yil.isdigit() else None,
        ay=int(raw_ay) if raw_ay.isdigit() else None,
        donem=raw_donem or None,
        kilitli=True,
        kilit_tipi="MANUEL",
        kullanici_id=user.id if user is not None else None,
        aciklama=aciklama or None,
    )
    if not errors and rec is not None:
        flash_success(f"{rec.donem_etiketi} KDV dönemi kilitlendi.")
        return redirect(url_for("kdv_iade.kdv_iade_list", donem=rec.donem_str))
    for err in errors:
        flash_error(err)
    return redirect(url_for("kdv_iade.kdv_iade_list", donem=raw_donem or None))


@kdv_iade_bp.route("/kdv-iade/donem-kilit-ac", methods=["POST"])
@require_kdv_kilidi_manager
def kdv_donem_kilit_ac():
    """Kilitli KDV döneminin kilidini geçici olarak açar (`kilidi_acildi`) — yetkili admin / muhasebe kullanıcısı."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    raw_donem = (request.form.get("donem") or "").strip()
    raw_yil = (request.form.get("yil") or "").strip()
    raw_ay = (request.form.get("ay") or "").strip()
    aciklama = (request.form.get("aciklama") or "").strip()

    rec, errors = set_kdv_donem_kilidi(
        db,
        firma_id=firma_id,
        yil=int(raw_yil) if raw_yil.isdigit() else None,
        ay=int(raw_ay) if raw_ay.isdigit() else None,
        donem=raw_donem or None,
        kilitli=False,
        kullanici_id=user.id if user is not None else None,
        aciklama=aciklama or None,
    )
    if not errors and rec is not None:
        flash_success(f"{rec.donem_etiketi} KDV döneminin kilidi açıldı.")
        redirect_donem = (request.form.get("return_donem") or "").strip() or rec.donem_str
        return redirect(url_for("kdv_iade.kdv_iade_list", donem=redirect_donem))
    for err in errors:
        flash_error(err)
    return redirect(url_for("kdv_iade.kdv_iade_list", donem=raw_donem or None))


@kdv_iade_bp.route("/kdv-iade/yuklenilen/yeni", methods=["POST"])
@require_permission("finans", "yazma")
def kdv_yuklenilen_create():
    """Alış/gider faturasından dönem ve opsiyonel GÇB bazında yüklenilen KDV paylaştırma kaydı ekler."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    form_data = request.form.to_dict()
    rec, errors = create_yuklenilen_kdv_kalemi(
        db,
        form_data,
        firma_id=firma_id,
        kullanici_id=user.id if user is not None else None,
    )
    if not errors and rec is not None:
        flash_success(
            f"Yüklenilen KDV dağıtımı eklendi ({rec.donem_etiketi} • {format_tr_number(rec.yuklenilen_kdv_tutari, 2)} TRY)."
        )
        return redirect(url_for("kdv_iade.kdv_iade_list", donem=rec.donem_str))
    for err in errors:
        flash_error(err)
    return redirect(url_for("kdv_iade.kdv_iade_list", donem=form_data.get("donem") or None))


@kdv_iade_bp.route("/kdv-iade/yuklenilen/<int:kalem_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def kdv_yuklenilen_delete(kalem_id: int):
    """Yüklenilen KDV paylaştırma kalemini siler (firma izolasyonu korumalı)."""
    db = get_db()
    rec = db.get(YuklenilenKdvKalemleri, kalem_id)
    if rec is None or not verify_record_company(rec):
        abort(404)
    donem_str = rec.donem_str
    ok, errors = delete_yuklenilen_kdv_kalemi(db, rec)
    if ok:
        flash_success(f"Yüklenilen KDV dağıtım kalemi silindi ({donem_str}).")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("kdv_iade.kdv_iade_list", donem=donem_str))


@kdv_iade_bp.route("/kdv-iade/export", methods=["GET"])
@require_permission("finans", "okuma")
def kdv_iade_export():
    """Seçili dönemin KDV İade & Bağlı GÇB TL Matrah Dökümü ve Yüklenilen KDV Listesini Excel/PDF olarak dışa aktarır."""
    db = get_db()
    firma_id = get_active_firma_id()
    fmt = request.args.get("format", "excel").strip().lower()
    raw_donem = request.args.get("donem", "").strip()
    try:
        active_donem, _, _ = parse_donem(raw_donem or None)
    except ValueError:
        active_donem, _, _ = parse_donem(None)

    kdv_ozet = calculate_monthly_kdv_summary(db, firma_id=firma_id, donem=active_donem)
    gcb_rows = kdv_ozet.get("gcb_faturalar", [])
    yuklenilen_rows = kdv_ozet.get("yuklenilen_kdv_kalemleri", [])
    yuklenilen_toplam = kdv_ozet.get("yuklenilen_kdv_toplam", Decimal("0.00"))

    columns = [
        ReportColumn("Fatura No", align="left", weight=13),
        ReportColumn("Fatura Tarihi", align="center", weight=9),
        ReportColumn("Müşteri", align="left", weight=17),
        ReportColumn("GÇB No", align="left", weight=14),
        ReportColumn("Tescil Tarihi", align="center", weight=9),
        ReportColumn("Fiili İhraç (Kapanış)", align="center", weight=10),
        ReportColumn("Kapanış Kuru", align="right", num_format="#,##0.0000", pdf_decimals=4, weight=9),
        ReportColumn("Döviz Matrah", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Döviz", align="center", weight=5),
        ReportColumn("TL Matrah", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("İhraç Kayıtlı Süre", align="center", weight=11),
    ]

    export_rows: list[list[object]] = []
    for item in gcb_rows:
        sure = item.get("ihrac_kayitli_sure")
        if sure is None:
            sure_txt = "Doğrudan İhracat"
        elif sure["kapandi_mi"]:
            sure_txt = "Tamamlandı"
        else:
            sure_txt = sure.get("etiket") or f"{sure['kalan_gun']} gün kaldı"

        export_rows.append(
            [
                item["fatura_no"],
                format_tr_date(item["fatura_tarihi"]),
                item["cari_unvan"],
                item["gcb_no"] or "-",
                format_tr_date(item["tescil_tarihi"]) if item["tescil_tarihi"] else "-",
                format_tr_date(item["fiili_ihrac_tarihi"]) if item["fiili_ihrac_tarihi"] else "-",
                item["kapanis_kuru"] if item["kapanis_kuru"] is not None else "-",
                item["doviz_matrah"],
                item["para_birimi"],
                item["tl_matrah"],
                sure_txt,
            ]
        )

    totals_row = [
        "TOPLAM",
        f"{len(gcb_rows)} Fatura",
        "",
        "",
        "",
        "",
        "",
        "",
        "TRY",
        kdv_ozet.get("gcb_toplam_tl_matrah", Decimal("0.00")),
        "",
    ]

    yuklenilen_columns = [
        ReportColumn("Dönem", align="center", weight=8),
        ReportColumn("Alış Fatura No", align="left", weight=14),
        ReportColumn("Fatura Tarihi", align="center", weight=9),
        ReportColumn("Tedarikçi", align="left", weight=20),
        ReportColumn("Bağlı GÇB No", align="left", weight=15),
        ReportColumn("Fatura Toplam KDV (TRY)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("Yüklenilen KDV (TRY)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("Açıklama", align="left", weight=16),
    ]
    yuklenilen_export_rows: list[list[object]] = [
        [
            yk["donem_etiketi"],
            yk["gelen_fatura_no"],
            format_tr_date(yk["gelen_fatura_tarihi"]) if yk["gelen_fatura_tarihi"] else "-",
            yk["tedarikci_unvan"],
            yk["gcb_no"] or "Genel / GÇB Yok",
            yk["fatura_toplam_kdv_try"],
            yk["yuklenilen_kdv_tutari"],
            yk["aciklama"] or "-",
        ]
        for yk in yuklenilen_rows
    ]
    yuklenilen_totals_row = [
        "TOPLAM",
        f"{len(yuklenilen_rows)} Kalem",
        "",
        "",
        "",
        "",
        yuklenilen_toplam,
        "",
    ]
    yuklenilen_section = ReportSection(
        title=f"YÜKLENİLEN KDV LİSTESİ ({active_donem})",
        sheet_name="Yüklenilen KDV Listesi",
        columns=yuklenilen_columns,
        rows=yuklenilen_export_rows,
        totals_row=yuklenilen_totals_row,
        filter_summary=build_filter_summary(
            [
                ("Dönem", active_donem),
                ("Toplam Yüklenilen KDV", f"{format_tr_number(yuklenilen_toplam, 2)} TRY"),
            ]
        ),
    )

    return send_table_export(
        fmt=fmt,
        filename_prefix=f"kdv_iade_gcb_ozeti_{active_donem}",
        title=f"KDV İADE & BAĞLI GÇB TL MATRAH ÖZETİ ({active_donem})",
        sheet_name="KDV İade & GÇB Matrah",
        columns=columns,
        rows=export_rows,
        totals_row=totals_row,
        filter_summary=build_filter_summary(
            [
                ("Dönem", active_donem),
                ("Devreden/İade KDV", f"{format_tr_number(kdv_ozet['devreden_iade_kdv'], 2)} TRY"),
                ("Yüklenilen KDV", f"{format_tr_number(yuklenilen_toplam, 2)} TRY"),
            ]
        ),
        orientation="landscape",
        extra_sections=[yuklenilen_section],
    )


@kdv_iade_bp.route("/api/kdv-ozet", methods=["GET"])
@require_permission("finans", "okuma")
def api_kdv_ozet():
    """Seçili dönem için salt-okunur Aylık KDV Özeti JSON API ucu (?donem=YYYY-AA)."""
    db = get_db()
    firma_id = get_active_firma_id()
    raw_donem = request.args.get("donem", "").strip()
    try:
        summary = calculate_monthly_kdv_summary(
            db,
            firma_id=firma_id,
            donem=raw_donem or None,
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify(serialize_kdv_summary_json(summary))
