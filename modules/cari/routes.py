"""Cari Hesaplar Blueprint rotaları: Detay, Çok Yönlü Hareket CRUD, Genel Liste, Ekstre, Kişiler & Temaslar."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from urllib.parse import urlparse

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select

from core.accounting import (
    CARI_HAREKET_TIPI_ETIKETLERI,
    CARI_ISLEM_ALT_TIPI_MAP,
    get_cari_islem_alt_tipi_groups,
    get_cari_statement,
)
from core.auth import (
    get_active_firma,
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.database import get_db
from core.i18n_docs import format_doc_date, format_doc_number, resolve_doc_lang
from core.idempotency import idempotent_post
from core.inventory import list_orders_for_cari
from core.models import (
    PARA_BIRIMLERI,
    TEMAS_KANALLARI,
    CariHareketleri,
    CariKisiler,
    Cariler,
    CariTemaslar,
    KasaBanka,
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
)
from modules.cari import services

cari_bp = Blueprint(
    "cari",
    __name__,
    url_prefix="/cari",
    template_folder="templates",
    static_folder="static",
)


def _safe_redirect_target(fallback_url: str) -> str:
    raw = (request.form.get("next_url") or request.args.get("next") or "").strip()
    if raw:
        parsed = urlparse(raw)
        if not parsed.scheme and not parsed.netloc and raw.startswith("/"):
            return raw
    return fallback_url


# ============================================================================
# 1. TAM DONANIMLI CARİ KART DETAY EKRANI (/cari/<id>)
# ============================================================================


@cari_bp.route("/")
@require_permission("master_data", "okuma")
def cari_root():
    sadece_musteri = request.args.get("sadece_musteri", "").strip()
    if sadece_musteri == "1":
        return redirect(url_for("master_data.cariler_list", sadece_musteri="1"))
    return redirect(url_for("master_data.cariler_list"))


@cari_bp.route("/<int:cari_id>")
@require_permission("master_data", "okuma")
def cari_detail(cari_id: int):
    """Cari Kart Detay sayfası: Bakiye özeti, vadesi geçenler, son hareketler, belgeler, temaslar ve kişiler."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    firma_id = get_active_firma_id()
    ctx = services.get_cari_detail_context(db, cari, firma_id=firma_id)
    today_iso = date.today().isoformat()
    default_pb = (cari.para_birimi or "TRY").upper()
    try:
        default_kur_val, default_kur_date = get_tcmb_rate_for_date(db, date.today(), default_pb)
        default_kur_str = format_rate(default_kur_val)
    except KurBulunamadiError:
        default_kur_str, default_kur_date = "", None

    return render_template(
        "cari/cari_detail.html",
        cari=cari,
        today_iso=today_iso,
        default_kur=default_kur_str,
        default_kur_date=format_tr_date(default_kur_date) if default_kur_date else "",
        para_birimleri=PARA_BIRIMLERI,
        temas_kanallari=TEMAS_KANALLARI,
        modal_islem_gruplari=get_cari_islem_alt_tipi_groups(modal_only=True),
        islem_meta_map=CARI_ISLEM_ALT_TIPI_MAP,
        ekstre_hareket_tipleri=list(CARI_HAREKET_TIPI_ETIKETLERI.items()),
        **ctx,
    )


# ============================================================================
# 2. GENEL CARİ HAREKETLER LİSTESİ & EXPORT (/cari/hareketler)
# ============================================================================


@cari_bp.route("/hareketler")
@require_permission("master_data", "okuma")
def hareketler_list():
    """Tüm carilerin borç/alacak hareketlerini çoklu filtrelerle listeler."""
    db = get_db()
    firma_id = get_active_firma_id()
    filters = {
        "cari_id": request.args.get("cari_id", "").strip(),
        "islem_alt_tipi": request.args.get("islem_alt_tipi", "").strip().upper(),
        "yon": request.args.get("yon", "").strip().upper(),
        "para_birimi": request.args.get("para_birimi", "").strip().upper(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "evrak_no": request.args.get("evrak_no", "").strip(),
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "AKTİF").strip(),
    }
    data = services.list_all_cari_hareketleri(db, firma_id=firma_id, **filters)

    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if firma_id is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == firma_id)
    tum_cariler = list(db.scalars(cari_stmt).all())
    kb_stmt = select(KasaBanka).where(KasaBanka.aktif.is_(True)).order_by(KasaBanka.hesap_kodu.asc())
    if firma_id is not None:
        kb_stmt = kb_stmt.where(KasaBanka.firma_id == firma_id)
    hesaplar = list(db.scalars(kb_stmt).all())

    today_iso = date.today().isoformat()
    try:
        default_kur_val, default_kur_date = get_tcmb_rate_for_date(db, date.today(), "USD")
        default_kur_str = format_rate(default_kur_val)
    except KurBulunamadiError:
        default_kur_str, default_kur_date = "", None

    return render_template(
        "cari/hareketler_list.html",
        items=data["items"],
        summary_by_pb=data["summary_by_pb"],
        filters=filters,
        tum_cariler=tum_cariler,
        hesaplar=hesaplar,
        para_birimleri=PARA_BIRIMLERI,
        modal_islem_gruplari=get_cari_islem_alt_tipi_groups(modal_only=True),
        all_islem_gruplari=get_cari_islem_alt_tipi_groups(modal_only=False),
        islem_meta_map=CARI_ISLEM_ALT_TIPI_MAP,
        today_iso=today_iso,
        default_kur=default_kur_str,
        default_kur_date=format_tr_date(default_kur_date) if default_kur_date else "",
    )


@cari_bp.route("/hareketler/export")
@require_permission("master_data", "okuma")
def hareketler_export():
    """Filtrelenmiş genel cari hareketleri listesini Excel (.xlsx) veya PDF (.pdf) olarak indirir."""
    db = get_db()
    firma_id = get_active_firma_id()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "cari_id": request.args.get("cari_id", "").strip(),
        "islem_alt_tipi": request.args.get("islem_alt_tipi", "").strip().upper(),
        "yon": request.args.get("yon", "").strip().upper(),
        "para_birimi": request.args.get("para_birimi", "").strip().upper(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "evrak_no": request.args.get("evrak_no", "").strip(),
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "AKTİF").strip(),
    }
    data = services.list_all_cari_hareketleri(db, firma_id=firma_id, **filters)

    cari_label = ""
    if filters["cari_id"].isdigit():
        c_obj = db.get(Cariler, int(filters["cari_id"]))
        if c_obj is not None and not verify_record_company(c_obj):
            c_obj = None
        cari_label = f"{c_obj.cari_kodu} - {c_obj.unvan}" if c_obj else filters["cari_id"]

    filter_summary = build_filter_summary(
        [
            ("Cari", cari_label),
            (
                "İşlem Tipi",
                CARI_HAREKET_TIPI_ETIKETLERI.get(
                    filters["islem_alt_tipi"], filters["islem_alt_tipi"]
                ),
            ),
            ("Yön", filters["yon"]),
            ("Döviz", filters["para_birimi"]),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
            ("Evrak No", filters["evrak_no"]),
            ("Arama", filters["q"]),
            ("Durum", filters["durum"]),
        ]
    )

    columns = [
        ReportColumn("Tarih", align="center", weight=8),
        ReportColumn("Cari Hesap", align="left", weight=18),
        ReportColumn("İşlem Tipi", align="left", weight=13),
        ReportColumn("Evrak No", align="left", weight=10),
        ReportColumn("Açıklama", align="left", weight=22),
        ReportColumn("Döviz", align="center", weight=5),
        ReportColumn("Kur", align="right", num_format="#,##0.0000", pdf_decimals=4, weight=8),
        ReportColumn("Borç", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
        ReportColumn("Alacak", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
        ReportColumn("Durum", align="center", weight=6),
    ]

    export_rows = [
        [
            format_tr_date(item["hareket"].tarih),
            item["hareket"].cari.unvan if item["hareket"].cari else "-",
            item["tip_etiketi"],
            item["hareket"].belge_no or "-",
            item.get("display_aciklama") or item["hareket"].aciklama,
            item["hareket"].para_birimi,
            item["hareket"].resolved_kur,
            item["borc"],
            item["alacak"],
            item["hareket"].durum,
        ]
        for item in data["items"]
    ]

    totals_rows = [
        [
            "TOPLAM",
            f"Net: {format_tr_number(s['net_mutlak'], 2)} {s['para_birimi']} ({s['net_yon']})",
            "",
            "",
            f"Aktif Toplam ({s['para_birimi']})",
            s["para_birimi"],
            "",
            s["toplam_borc"],
            s["toplam_alacak"],
            "",
        ]
        for s in data["summary_by_pb"]
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="cari_hareketler",
        title="GENEL CARİ HAREKETLER LİSTESİ",
        columns=columns,
        rows=export_rows,
        totals_rows=totals_rows or None,
        filter_summary=filter_summary,
        orientation="landscape",
    )


# ============================================================================
# 3. CARİ HAREKET EKLE / DÜZENLE / GEREKÇELİ İPTAL
# ============================================================================


@cari_bp.route("/hareket/kaydet", methods=["POST"])
@require_permission("finans", "yazma")
@idempotent_post
def hareket_create():
    """Kapsamlı modal üzerinden yeni cari hareketi atomik kaydeder."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    form_data = request.form.to_dict()
    fallback_cari_id = (
        int(form_data["cari_id"]) if str(form_data.get("cari_id") or "").isdigit() else None
    )

    hareket, errors = services.create_cari_hareket_full(
        db,
        form_data,
        firma_id=firma_id,
        user_id=user.id if user is not None else None,
        fallback_cari_id=fallback_cari_id,
    )
    if errors or hareket is None:
        for err in errors:
            flash_error(err)
        fallback = (
            url_for("cari.cari_detail", cari_id=fallback_cari_id)
            if fallback_cari_id
            else url_for("cari.hareketler_list")
        )
        return redirect(_safe_redirect_target(fallback))

    tip_lbl = CARI_HAREKET_TIPI_ETIKETLERI.get(hareket.resolved_alt_tipi, hareket.resolved_alt_tipi)
    flash_success(
        f"{tip_lbl} ({format_tr_number(hareket.tutar, 2)} {hareket.para_birimi}) başarıyla işlendi."
    )
    return redirect(_safe_redirect_target(url_for("cari.cari_detail", cari_id=hareket.cari_id)))


@cari_bp.route("/hareket/<int:hareket_id>/duzenle", methods=["POST"])
@require_permission("finans", "yazma")
def hareket_edit(hareket_id: int):
    """Mevcut cari hareketi (ve bağlı kasa/banka ile karşı cari hareketini) atomik günceller."""
    db = get_db()
    hareket = db.get(CariHareketleri, hareket_id)
    if hareket is None or not verify_record_company(hareket):
        abort(404)

    user = get_current_user()
    updated, errors = services.update_cari_hareket_full(
        db,
        hareket,
        request.form.to_dict(),
        firma_id=get_active_firma_id(),
        user_id=user.id if user is not None else None,
    )
    if errors or updated is None:
        for err in errors:
            flash_error(err)
    else:
        flash_success("Cari hareket kaydı ve bağlı bakiyeler başarıyla güncellendi.")

    return redirect(_safe_redirect_target(url_for("cari.cari_detail", cari_id=hareket.cari_id)))


@cari_bp.route("/hareket/<int:hareket_id>/iptal", methods=["POST"])
@require_permission("finans", "yazma")
def hareket_cancel(hareket_id: int):
    """Cari hareketi zorunlu gerekçeyle atomik iptal eder ve bağlı bakiyeleri geri alır."""
    db = get_db()
    hareket = db.get(CariHareketleri, hareket_id)
    if hareket is None or not verify_record_company(hareket):
        abort(404)

    gerekce = request.form.get("gerekce", "").strip()
    ok, errors = services.cancel_cari_hareket_full(db, hareket, gerekce=gerekce)
    if ok:
        flash_success("Cari hareket iptal edildi ve bağlı kasa/banka ile cari bakiyeleri geri alındı.")
    else:
        for err in errors:
            flash_error(err)

    return redirect(_safe_redirect_target(url_for("cari.cari_detail", cari_id=hareket.cari_id)))


# ============================================================================
# 4. CARİ KİŞİLER & TEMAS GEÇMİŞİ ROTALARI
# ============================================================================


@cari_bp.route("/<int:cari_id>/kisiler/kaydet", methods=["POST"])
@require_permission("master_data", "yazma")
def kisi_save(cari_id: int):
    """Cari karta yeni yetkili kişi ekler veya mevcut kişiyi günceller."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    raw_kisi_id = request.form.get("kisi_id", "").strip()
    kisi: CariKisiler | None = None
    if raw_kisi_id.isdigit():
        kisi = db.get(CariKisiler, int(raw_kisi_id))
        if kisi is None or kisi.cari_id != cari.id or not verify_record_company(kisi):
            abort(404)

    saved, errors = services.save_cari_kisi(
        db,
        cari,
        request.form.to_dict(),
        kisi=kisi,
        firma_id=get_active_firma_id(),
    )
    if errors or saved is None:
        for err in errors:
            flash_error(err)
    else:
        flash_success(f"Yetkili kişi '{saved.ad_soyad}' kaydedildi.")
    return redirect(url_for("cari.cari_detail", cari_id=cari.id))


@cari_bp.route("/<int:cari_id>/kisiler/<int:kisi_id>/sil", methods=["POST"])
@require_permission("master_data", "yazma")
def kisi_delete(cari_id: int, kisi_id: int):
    db = get_db()
    cari = db.get(Cariler, cari_id)
    kisi = db.get(CariKisiler, kisi_id)
    if (
        cari is None
        or kisi is None
        or kisi.cari_id != cari.id
        or not verify_record_company(cari)
        or not verify_record_company(kisi)
    ):
        abort(404)

    ok, errors = services.delete_cari_kisi(db, kisi, cari)
    if ok:
        flash_success("Yetkili kişi kaydı silindi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("cari.cari_detail", cari_id=cari.id))


@cari_bp.route("/<int:cari_id>/temaslar/ekle", methods=["POST"])
@require_permission("master_data", "yazma")
def temas_create(cari_id: int):
    """Cari karta yeni temas / görüşme kaydı ekler."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    user = get_current_user()
    saved, errors = services.create_cari_temas(
        db,
        cari,
        request.form.to_dict(),
        firma_id=get_active_firma_id(),
        user_id=user.id if user is not None else None,
    )
    if errors or saved is None:
        for err in errors:
            flash_error(err)
    else:
        flash_success("Temas kaydı eklendi.")
    return redirect(url_for("cari.cari_detail", cari_id=cari.id))


@cari_bp.route("/<int:cari_id>/temaslar/<int:temas_id>/sil", methods=["POST"])
@require_permission("master_data", "yazma")
def temas_delete(cari_id: int, temas_id: int):
    db = get_db()
    cari = db.get(Cariler, cari_id)
    temas = db.get(CariTemaslar, temas_id)
    if (
        cari is None
        or temas is None
        or temas.cari_id != cari.id
        or not verify_record_company(cari)
        or not verify_record_company(temas)
    ):
        abort(404)

    ok, errors = services.delete_cari_temas(db, temas, cari)
    if ok:
        flash_success("Temas kaydı silindi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("cari.cari_detail", cari_id=cari.id))


# ============================================================================
# 5. JSON API YARDIMCILARI (TCMB Kur & Cari Açık Belgeler)
# ============================================================================


@cari_bp.route("/api/tcmb-kur")
@require_permission("master_data", "okuma")
def api_tcmb_kur():
    """Belge tarihi ve para birimine göre otomatik TCMB satış kuru JSON servisi."""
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


@cari_bp.route("/api/cari-belgeler/<int:cari_id>")
@require_permission("master_data", "okuma")
def api_cari_belgeler(cari_id: int):
    """Seçili carinin açık satış faturalarını, açık alış borçlarını ve siparişlerini JSON döndürür."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        return jsonify({"error": "Cari bulunamadı"}), 404

    firma_id = get_active_firma_id()
    targets = services.list_open_settlement_targets(db, firma_id=firma_id, cari_id=cari.id)
    orders = list_orders_for_cari(db, firma_id, cari.id, limit=30)

    return jsonify(
        {
            "cari_id": cari.id,
            "para_birimi": (cari.para_birimi or "TRY").upper(),
            "satis_faturalari": [
                {
                    "value": inv["value"],
                    "label": (
                        f"{inv['fatura_no']} — Kalan: {format_tr_number(inv['kalan'], 2)} "
                        f"{inv['para_birimi']} (Toplam: {format_tr_number(inv['genel_toplam'], 2)})"
                    ),
                    "kalan": format_tr_number(inv["kalan"], 2),
                    "para_birimi": inv["para_birimi"],
                }
                for inv in targets["satis_faturalari"]
            ],
            "alis_borclari": [
                {
                    "value": a["value"],
                    "label": (
                        f"{a['belge_no']} ({a['tip_etiketi']}) — Kalan: "
                        f"{format_tr_number(a['kalan'], 2)} {a['para_birimi']}"
                    ),
                    "kalan": format_tr_number(a["kalan"], 2),
                    "para_birimi": a["para_birimi"],
                }
                for a in targets["alis_borclari"]
            ],
            "siparisler": [
                {
                    "id": str(o["id"]),
                    "label": (
                        f"{o['siparis_no']} ({o['belge_tipi']}) — "
                        f"{format_tr_number(o.get('cari_borc_tutari') or o.get('genel_toplam') or 0, 2)} "
                        f"{o['para_birimi']} [{o['durum']}]"
                    ),
                }
                for o in orders
            ],
        }
    )


# ============================================================================
# 6. DETAYLI CARİ HESAP EKSTRESİ (/cari/<id>/ekstre & export)
# ============================================================================


@cari_bp.route("/<int:cari_id>/ekstre")
@require_permission("master_data", "okuma")
def cari_ekstre(cari_id: int):
    """Müşteri / tedarikçi cari hesap ekstresi (devreden + yürüyen bakiye)."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    filters = {
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip().upper(),
        "hareket_tipi": request.args.get("hareket_tipi", "").strip().upper(),
    }
    try:
        statement = get_cari_statement(
            db,
            cari_id=cari.id,
            firma_id=get_active_firma_id(),
            **filters,
        )
    except KurBulunamadiError as exc:
        flash_error(str(exc))
        statement = get_cari_statement(
            db,
            cari_id=cari.id,
            firma_id=get_active_firma_id(),
            baslangic=filters["baslangic"],
            bitis=filters["bitis"],
            para_birimi="",
            hareket_tipi=filters["hareket_tipi"],
        )
    doc_lang = resolve_doc_lang(cari, request.args.get("lang"))
    return render_template(
        "cari/ekstre.html",
        cari=cari,
        statement=statement,
        filters=filters,
        para_birimleri=PARA_BIRIMLERI,
        hareket_tipleri=list(CARI_HAREKET_TIPI_ETIKETLERI.items()),
        doc_lang=doc_lang,
        today=date.today(),
    )


@cari_bp.route("/<int:cari_id>/ekstre/yazdir")
@require_permission("master_data", "okuma")
def cari_ekstre_print(cari_id: int):
    """Temiz, yazdırılabilir A4 Yatay (Landscape) Cari Hesap Ekstresi (ERP menüsü ve filtre formu içermez)."""
    if request.args.get("format", "").strip().lower() == "pdf":
        return cari_ekstre_export(cari_id)

    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    raw_pb = request.args.get("para_birimi", "").strip().upper()
    selected_pb = raw_pb if raw_pb in PARA_BIRIMLERI else (cari.para_birimi or "TRY").upper()
    baslangic = request.args.get("baslangic", "").strip()
    bitis = request.args.get("bitis", "").strip()
    selected_types = [
        t.strip().upper()
        for t in request.args.getlist("hareket_tipi")
        if t and t.strip()
    ]
    convert_flag = request.args.get("convert", "1").strip().lower() not in ("0", "false", "no")

    try:
        statement = get_cari_statement(
            db,
            cari_id=cari.id,
            firma_id=get_active_firma_id(),
            baslangic=baslangic,
            bitis=bitis,
            para_birimi=selected_pb,
            hareket_tipleri=selected_types or None,
            convert_to_currency=convert_flag,
        )
    except KurBulunamadiError as exc:
        flash_error(str(exc))
        statement = get_cari_statement(
            db,
            cari_id=cari.id,
            firma_id=get_active_firma_id(),
            baslangic=baslangic,
            bitis=bitis,
            para_birimi=selected_pb,
            hareket_tipleri=selected_types or None,
            convert_to_currency=False,
        )
    summary = next(
        (s for s in statement["summary_by_pb"] if s["para_birimi"] == selected_pb),
        {
            "para_birimi": selected_pb,
            "devreden": Decimal("0.00"),
            "devreden_mutlak": Decimal("0.00"),
            "devreden_yon": "DENGELİ",
            "toplam_borc": Decimal("0.00"),
            "toplam_alacak": Decimal("0.00"),
            "kapanis": Decimal("0.00"),
            "kapanis_mutlak": Decimal("0.00"),
            "kapanis_yon": "DENGELİ",
        },
    )
    primary_kisi = db.scalar(
        select(CariKisiler)
        .where(CariKisiler.cari_id == cari.id)
        .order_by(CariKisiler.id.asc())
        .limit(1)
    )
    doc_lang = resolve_doc_lang(cari, request.args.get("lang"))
    return render_template(
        "cari/ekstre_print.html",
        cari=cari,
        firma=get_active_firma(),
        statement=statement,
        summary=summary,
        selected_pb=selected_pb,
        primary_kisi=primary_kisi,
        doc_lang=doc_lang,
        today=date.today(),
    )


@cari_bp.route("/<int:cari_id>/ekstre/export")
@require_permission("master_data", "okuma")
def cari_ekstre_export(cari_id: int):
    """Mutabakat için Excel (.xlsx) veya PDF (.pdf) Cari Hesap Ekstresi çıktısı üretir."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    fmt = request.args.get("format", "excel").strip().lower()
    doc_lang = resolve_doc_lang(cari, request.args.get("lang"))
    is_en = doc_lang == "en"
    selected_types = [
        t.strip().upper()
        for t in request.args.getlist("hareket_tipi")
        if t and t.strip()
    ]
    convert_flag = request.args.get("convert", "0").strip().lower() in ("1", "true", "evet", "yes")
    filters = {
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip().upper(),
        "hareket_tipi": selected_types[0] if len(selected_types) == 1 else "",
    }
    try:
        statement = get_cari_statement(
            db,
            cari_id=cari.id,
            firma_id=get_active_firma_id(),
            baslangic=filters["baslangic"],
            bitis=filters["bitis"],
            para_birimi=filters["para_birimi"],
            hareket_tipleri=selected_types or None,
            convert_to_currency=convert_flag,
        )
    except KurBulunamadiError as exc:
        flash_error(str(exc))
        return redirect(url_for("cari.cari_ekstre", cari_id=cari.id))

    def _dir_label(yon: str) -> str:
        if not is_en:
            return yon
        return {"BORÇLU": "DEBIT", "ALACAKLI": "CREDIT", "DENGELİ": "BALANCED"}.get(yon, yon)

    filter_summary = build_filter_summary(
        [
            ("Account" if is_en else "Cari", f"{cari.cari_kodu} - {cari.unvan}"),
            ("Start Date" if is_en else "Başlangıç", filters["baslangic"]),
            ("End Date" if is_en else "Bitiş", filters["bitis"]),
            ("Currency" if is_en else "Para Birimi", filters["para_birimi"]),
            (
                "Type" if is_en else "Hareket Türü",
                CARI_HAREKET_TIPI_ETIKETLERI.get(filters["hareket_tipi"], filters["hareket_tipi"]),
            ),
        ]
    )

    columns = [
        ReportColumn("Date" if is_en else "Tarih", align="center", weight=9),
        ReportColumn("Document No" if is_en else "Belge / Dekont No", align="left", weight=12),
        ReportColumn("Type" if is_en else "Hareket Türü", align="left", weight=12),
        ReportColumn("Description" if is_en else "Açıklama", align="left", weight=24),
        ReportColumn("Debit" if is_en else "Borç", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Credit" if is_en else "Alacak", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Balance" if is_en else "Yürüyen Bakiye", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Dr/Cr" if is_en else "Yön / Döviz", align="center", weight=10),
    ]

    export_rows: list[list[object]] = []
    if statement["has_opening"]:
        for s_pb in statement["summary_by_pb"]:
            dev = Decimal(s_pb["devreden"])
            export_rows.append(
                [
                    format_doc_date(statement["start_date"], doc_lang),
                    "-",
                    "OPENING" if is_en else "DEVİR",
                    (
                        f"Opening Balance ({s_pb['para_birimi']})"
                        if is_en
                        else f"DEVREDEN BAKİYE ({s_pb['para_birimi']})"
                    ),
                    dev if dev > Decimal("0.00") else Decimal("0.00"),
                    abs(dev) if dev < Decimal("0.00") else Decimal("0.00"),
                    s_pb["devreden_mutlak"],
                    f"{_dir_label(s_pb['devreden_yon'])} ({s_pb['para_birimi']})",
                ]
            )

    for item in statement["entries"]:
        h = item["hareket"]
        export_rows.append(
            [
                format_doc_date(h.tarih, doc_lang),
                h.belge_no or "-",
                item["tip_etiketi"],
                item.get("display_aciklama") or h.aciklama,
                item["borc"],
                item["alacak"],
                item["yuruyen_mutlak"],
                f"{_dir_label(item['yuruyen_yon'])} ({item['para_birimi']})",
            ]
        )

    totals_rows = [
        [
            "CLOSING BALANCE" if is_en else "KAPANIŞ",
            s_pb["para_birimi"],
            (
                f"Opening: {format_doc_number(s_pb['devreden_mutlak'], doc_lang, 2)} {_dir_label(s_pb['devreden_yon'])}"
                if is_en
                else f"Devir: {format_tr_number(s_pb['devreden_mutlak'], 2)} {s_pb['devreden_yon']}"
            ),
            (
                f"Total Debit / Credit ({s_pb['para_birimi']})"
                if is_en
                else f"Dönem Toplamı ({s_pb['para_birimi']})"
            ),
            s_pb["toplam_borc"],
            s_pb["toplam_alacak"],
            s_pb["kapanis_mutlak"],
            f"{_dir_label(s_pb['kapanis_yon'])} ({s_pb['para_birimi']})",
        ]
        for s_pb in statement["summary_by_pb"]
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix=f"soa_{cari.cari_kodu}" if is_en else f"cari_ekstre_{cari.cari_kodu}",
        title=(
            f"STATEMENT OF ACCOUNT (SOA) — {cari.unvan}"
            if is_en
            else f"CARİ HESAP EKSTRESİ — {cari.unvan}"
        ),
        columns=columns,
        rows=export_rows,
        totals_rows=totals_rows or None,
        filter_summary=filter_summary,
        orientation="landscape",
    )


# ============================================================================
# 7. SİPARİŞ AVANSI KAYDIRMA & SİPARİŞ BAZLI CARİ EKSTRE
# ============================================================================


@cari_bp.route("/hareket/<int:hareket_id>/siparise-kaydir", methods=["POST"])
@require_permission("finans", "yazma")
def hareket_reassign_advance(hareket_id: int):
    """Mevcut sipariş avansını (tamamını veya kısmi) müşterinin başka bir aktif siparişine kaydırır."""
    db = get_db()
    user = get_current_user()
    firma_id = get_active_firma_id()
    hareket = db.get(CariHareketleri, hareket_id)
    fallback_url = (
        url_for("cari.cari_detail", cari_id=hareket.cari_id)
        if hareket is not None
        else url_for("cari.hareketler_list")
    )
    target_url = _safe_redirect_target(fallback_url)

    raw_hedef = (request.form.get("hedef_siparis_id") or "").strip()
    if not raw_hedef.isdigit():
        flash_error("Avansın aktarılacağı hedef siparişi seçiniz.")
        return redirect(target_url)

    cikis_h, giris_h, errors = services.reassign_advance_to_order(
        db,
        source_hareket_id=hareket_id,
        hedef_siparis_id=int(raw_hedef),
        tutar_raw=request.form.get("tutar"),
        tarih_raw=request.form.get("tarih", ""),
        aciklama=request.form.get("aciklama", ""),
        firma_id=firma_id,
        user_id=user.id if user is not None else None,
    )
    if errors or cikis_h is None or giris_h is None:
        for err in errors or ["Avans aktarımı gerçekleştirilemedi."]:
            flash_error(err)
    else:
        flash_success(
            f"{cikis_h.aciklama} ({format_tr_number(cikis_h.tutar, 2)} {cikis_h.para_birimi}) işlendi."
        )
    return redirect(target_url)


@cari_bp.route("/<int:cari_id>/siparis-ekstresi")
@require_permission("master_data", "okuma")
def cari_siparis_ekstresi(cari_id: int):
    """Müşteri / tedarikçi bazlı Sipariş Ekstresi (tüm siparişler veya seçili sipariş detayı)."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    siparis_id = request.args.get("siparis_id", type=int)
    doc_lang = resolve_doc_lang(cari, request.args.get("lang"))
    data = services.get_cari_order_statement(
        db,
        cari,
        firma_id=get_active_firma_id(),
        siparis_id=siparis_id,
    )
    return render_template(
        "cari/siparis_ekstresi.html",
        cari=cari,
        orders=data["orders"],
        selected_order=data["selected_order"],
        kpi_cards=data["kpi_cards"],
        entries=data["entries"],
        selected_siparis_id=str(siparis_id) if siparis_id else "",
        doc_lang=doc_lang,
        today=date.today(),
    )


@cari_bp.route("/<int:cari_id>/siparis-ekstresi/export")
@require_permission("master_data", "okuma")
def cari_siparis_ekstresi_export(cari_id: int):
    """Seçili sipariş (veya tüm siparişler) ekstresini Excel (.xlsx) veya PDF (.pdf) olarak indirir."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)

    fmt = request.args.get("format", "excel").strip().lower()
    doc_lang = resolve_doc_lang(cari, request.args.get("lang"))
    is_en = doc_lang == "en"
    siparis_id = request.args.get("siparis_id", type=int)
    data = services.get_cari_order_statement(
        db,
        cari,
        firma_id=get_active_firma_id(),
        siparis_id=siparis_id,
    )
    sel = data["selected_order"]
    sip_label = (
        f"{sel['siparis_no']} ({sel['belge_tipi']})"
        if sel
        else ("All Orders" if is_en else "Tüm Siparişler")
    )

    def _dir_label(yon: str) -> str:
        if not is_en:
            return yon
        return {"BORÇLU": "DEBIT", "ALACAKLI": "CREDIT", "DENGELİ": "BALANCED"}.get(yon, yon)

    filter_summary = build_filter_summary(
        [
            ("Account" if is_en else "Cari", f"{cari.cari_kodu} - {cari.unvan}"),
            ("Scope" if is_en else "Kapsam", sip_label),
        ]
    )

    columns = [
        ReportColumn("Date" if is_en else "Tarih", align="center", weight=9),
        ReportColumn("Order No" if is_en else "Sipariş No", align="left", weight=12),
        ReportColumn("Document No" if is_en else "Belge No", align="left", weight=11),
        ReportColumn("Type" if is_en else "İşlem Türü", align="left", weight=14),
        ReportColumn("Description" if is_en else "Açıklama", align="left", weight=24),
        ReportColumn("Debit" if is_en else "Borç", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Credit" if is_en else "Alacak", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Running Balance" if is_en else "Yürüyen Bakiye", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Dr/Cr" if is_en else "Yön / Döviz", align="center", weight=10),
    ]

    export_rows: list[list[object]] = []
    for item in data["entries"]:
        h = item["hareket"]
        export_rows.append(
            [
                format_doc_date(h.tarih, doc_lang),
                item["siparis_no"],
                h.belge_no or "-",
                item["tip_etiketi"],
                h.aciklama,
                item["borc"],
                item["alacak"],
                item["yuruyen_mutlak"],
                f"{_dir_label(item['yuruyen_yon'])} ({item['para_birimi']})",
            ]
        )

    totals_rows = [
        [
            "SUMMARY" if is_en else "ÖZET",
            k["para_birimi"],
            (
                f"Order: {format_doc_number(k['siparis_tutari'], doc_lang, 2)}"
                if is_en
                else f"Sipariş: {format_tr_number(k['siparis_tutari'], 2)}"
            ),
            (
                f"Invoiced: {format_doc_number(k['faturalanan_tutar'], doc_lang, 2)}"
                if is_en
                else f"Faturalanan: {format_tr_number(k['faturalanan_tutar'], 2)}"
            ),
            (
                f"Advance/Paid: {format_doc_number(k['alinan_avans_tahsilat'], doc_lang, 2)}"
                if is_en
                else f"Avans/Tahsilat: {format_tr_number(k['alinan_avans_tahsilat'], 2)}"
            ),
            k["faturalanan_tutar"],
            k["alinan_avans_tahsilat"],
            abs(k["kalan_bakiye"]),
            (
                f"{'BALANCE DUE' if k['kalan_bakiye'] > 0 else ('EXCESS ADVANCE' if k['kalan_bakiye'] < 0 else 'CLOSED')} ({k['para_birimi']})"
                if is_en
                else f"{'KALAN BORÇ' if k['kalan_bakiye'] > 0 else ('FAZLA AVANS' if k['kalan_bakiye'] < 0 else 'KAPALI')} ({k['para_birimi']})"
            ),
        ]
        for k in data["kpi_cards"]
    ]

    suffix = sel["siparis_no"] if sel else cari.cari_kodu
    return send_table_export(
        fmt=fmt,
        filename_prefix=f"order_statement_{suffix}" if is_en else f"siparis_ekstresi_{suffix}",
        title=(
            f"ORDER STATEMENT — {cari.unvan} ({sip_label})"
            if is_en
            else f"SİPARİŞ EKSTRESİ — {cari.unvan} ({sip_label})"
        ),
        columns=columns,
        rows=export_rows,
        totals_rows=totals_rows or None,
        filter_summary=filter_summary,
        orientation="landscape",
    )


# ============================================================================
# 7. KUR FARKI HESAPLAMA & TEK TIKLA FATURALANDIRMA (/cari/kur-farki)
# ============================================================================


def _render_kur_farki_page(fixed_cari_id: int | None = None):
    db = get_db()
    firma_id = get_active_firma_id()
    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if firma_id is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == firma_id)
    tum_cariler = list(db.scalars(cari_stmt).all())
    kdv_oranlari = services.list_active_kdv_rates_for_kur_farki(db)

    raw_cari_id = str(fixed_cari_id or request.args.get("cari_id") or "").strip()
    selected_cari = db.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
    if selected_cari is not None and not verify_record_company(selected_cari):
        selected_cari = None

    default_pb = "USD"
    if selected_cari is not None and (selected_cari.para_birimi or "").upper() in ("USD", "EUR"):
        default_pb = selected_cari.para_birimi.upper()
    para_birimi = (request.args.get("para_birimi") or default_pb).strip().upper()
    if para_birimi not in ("USD", "EUR"):
        para_birimi = "USD"

    yontem = (request.args.get("yontem") or "KAPANAN").strip().upper()
    if yontem not in ("KAPANAN", "ACIK_BAKIYE"):
        yontem = "KAPANAN"

    today = date.today()
    val_date = today
    raw_dt = (request.args.get("degerleme_tarihi") or "").strip()
    if raw_dt:
        try:
            val_date = date.fromisoformat(raw_dt)
        except ValueError:
            val_date = today

    manuel_kur: Decimal | None = None
    raw_mk = (request.args.get("manuel_kur") or "").strip()
    if raw_mk:
        try:
            manuel_kur = parse_decimal(raw_mk, decimals=4, allow_negative=False)
        except ValueError:
            flash_error("Değerleme kuru geçersiz; TCMB kuru kullanıldı.")

    kdv_modu = (request.args.get("kdv_modu") or "HARIC").strip().upper()
    if kdv_modu not in ("HARIC", "DAHIL"):
        kdv_modu = "HARIC"

    kdv_orani: Decimal | None = None
    raw_kdv = (request.args.get("kdv_orani") or "").strip()
    if raw_kdv:
        try:
            kdv_orani = parse_decimal(raw_kdv, decimals=2, allow_negative=False)
        except ValueError:
            kdv_orani = None

    calc = None
    if selected_cari is not None:
        try:
            calc = services.calculate_kur_farki(
                db,
                firma_id=firma_id,
                cari=selected_cari,
                para_birimi=para_birimi,
                yontem=yontem,
                degerleme_tarihi=val_date,
                manuel_kur=manuel_kur,
                kdv_orani=kdv_orani,
                kdv_modu=kdv_modu,
            )
        except KurBulunamadiError as exc:
            flash_error(str(exc))
            calc = None

    return render_template(
        "cari/kur_farki.html",
        fixed_cari=selected_cari if fixed_cari_id is not None else None,
        selected_cari=selected_cari,
        tum_cariler=tum_cariler,
        kdv_oranlari=kdv_oranlari,
        yontemler=services.KUR_FARKI_YONTEMLERI,
        calc=calc,
        today_iso=today.isoformat(),
        filters={
            "cari_id": str(selected_cari.id) if selected_cari else "",
            "para_birimi": para_birimi,
            "yontem": yontem,
            "degerleme_tarihi": val_date.isoformat(),
            "manuel_kur": raw_mk,
            "kdv_orani": (
                str(int(calc["kdv_orani"]))
                if calc is not None and calc["kdv_orani"] == calc["kdv_orani"].to_integral_value()
                else (format_tr_number(calc["kdv_orani"], 2) if calc is not None else (raw_kdv or "20"))
            ),
            "kdv_modu": kdv_modu,
        },
    )


@cari_bp.route("/kur-farki")
@require_permission("finans", "okuma")
def kur_farki_index():
    """Genel Kur Farkı Hesaplama ve Faturalandırma ekranı."""
    return _render_kur_farki_page(fixed_cari_id=None)


@cari_bp.route("/<int:cari_id>/kur-farki")
@require_permission("finans", "okuma")
def cari_kur_farki(cari_id: int):
    """Seçili cariye özel Kur Farkı Hesaplama ve Faturalandırma ekranı."""
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)
    return _render_kur_farki_page(fixed_cari_id=cari_id)


@cari_bp.route("/kur-farki/uygula", methods=["POST"])
@require_permission("finans", "yazma")
def kur_farki_uygula():
    """Seçilen kur farkı satırlarından tek tıkla Kur Farkı Faturası veya Cari Alacak kaydı oluşturur."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()

    raw_cari_id = (request.form.get("cari_id") or "").strip()
    if not raw_cari_id.isdigit():
        flash_error("Geçerli bir cari hesap seçiniz.")
        return redirect(url_for("cari.kur_farki_index"))
    cari_id = int(raw_cari_id)

    para_birimi = (request.form.get("para_birimi") or "USD").strip().upper()
    yontem = (request.form.get("yontem") or "KAPANAN").strip().upper()
    kdv_modu = (request.form.get("kdv_modu") or "HARIC").strip().upper()
    selected_rows = request.form.getlist("selected_rows")

    val_date: date | None = None
    raw_vd = (request.form.get("degerleme_tarihi") or "").strip()
    if raw_vd:
        try:
            val_date = date.fromisoformat(raw_vd)
        except ValueError:
            val_date = None

    manuel_kur: Decimal | None = None
    raw_mk = (request.form.get("manuel_kur") or "").strip()
    if raw_mk:
        try:
            manuel_kur = parse_decimal(raw_mk, decimals=4, allow_negative=False)
        except ValueError:
            manuel_kur = None

    kdv_orani: Decimal | None = None
    raw_kdv = (request.form.get("kdv_orani") or "").strip()
    if raw_kdv:
        try:
            kdv_orani = parse_decimal(raw_kdv, decimals=2, allow_negative=False)
        except ValueError:
            kdv_orani = None

    fatura_tarihi = date.today()
    raw_ft = (request.form.get("fatura_tarihi") or "").strip()
    if raw_ft:
        try:
            fatura_tarihi = date.fromisoformat(raw_ft)
        except ValueError:
            fatura_tarihi = date.today()

    approve_immediately = (request.form.get("onay_modu") or "ONAYLI").strip().upper() != "TASLAK"
    karsi_fatura_no = (request.form.get("karsi_fatura_no") or "").strip()
    aciklama = (request.form.get("aciklama") or "").strip()

    result, errors = services.execute_kur_farki_islem(
        db,
        firma_id=firma_id,
        cari_id=cari_id,
        para_birimi=para_birimi,
        yontem=yontem,
        selected_row_keys=selected_rows,
        degerleme_tarihi=val_date,
        manuel_kur=manuel_kur,
        kdv_orani=kdv_orani,
        kdv_modu=kdv_modu,
        fatura_tarihi=fatura_tarihi,
        karsi_fatura_no=karsi_fatura_no,
        approve_immediately=approve_immediately,
        aciklama=aciklama,
        user_id=user.id if user is not None else None,
    )

    if errors or result is None:
        for err in errors:
            flash_error(err)
        return redirect(
            _safe_redirect_target(
                url_for("cari.cari_kur_farki", cari_id=cari_id, para_birimi=para_birimi, yontem=yontem)
            )
        )

    if result["yon"] == "BIZ_KESERIZ":
        durum_lbl = "onaylandı ve cariye borç işlendi" if approve_immediately else "taslak olarak oluşturuldu"
        flash_success(
            f"Kur Farkı Faturası '{result['belge_no']}' ({format_tr_number(result['genel_try'], 2)} TRY) {durum_lbl}."
        )
        if result.get("fatura_id"):
            return redirect(url_for("fatura.fatura_detail", fatura_id=result["fatura_id"]))
    else:
        flash_success(
            f"Karşı taraf kur farkı faturası '{result['belge_no']}' "
            f"({format_tr_number(result['genel_try'], 2)} TRY) cariye ALACAK olarak işlendi."
        )
    return redirect(url_for("cari.cari_detail", cari_id=cari_id))
