"""Faz 4B — Kasa/Banka Tahsilat & Ödeme Flask Blueprint rotaları (/finans/)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from flask import Blueprint, abort, redirect, render_template, request, url_for

from core.accounting import get_invoice_paid_amount
from core.auth import (
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.cashflow import HORIZON_OPTIONS, build_cashflow_projection
from core.database import get_db
from core.inventory import get_sales_invoice_snapshot
from core.models import PARA_BIRIMLERI, KasaBankaHareketleri
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.utils import flash_error, flash_success, format_tr_date, format_tr_number
from modules.finans import services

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


@finans_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def hareket_create():
    db = get_db()
    firma_id = get_active_firma_id()
    hesaplar, cariler, faturalar = services.list_form_options(db, firma_id=firma_id)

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
