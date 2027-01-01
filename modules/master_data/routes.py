"""Master Data Blueprint rotaları (Cari, Ürün, Dinamik Tanımlar, TCMB Döviz Kuru, Kasa/Banka)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, abort, redirect, render_template, request, url_for
from sqlalchemy import func, select

from core.accounting import get_cari_bakiyeler_map_for_firma
from core.auth import can_write, get_active_firma_id, require_permission, verify_record_company
from core.database import get_db, lock_for_update
from core.i18n_docs import get_active_countries, normalize_country_iso
from core.models import (
    CARI_ROLLERI,
    HESAP_TIPLERI,
    MONEY_QUANT,
    PARA_BIRIMLERI,
    URUN_BIRIMLERI,
    URUN_KATEGORILERI,
    Cariler,
    DovizBosGunler,
    DovizKurlari,
    KasaBanka,
    TasCinsleri,
    Urunler,
    YuzeyIslemleri,
)
from core.params import list_active_gtip_kodlari
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.tcmb import get_tcmb_sync_status, start_background_tcmb_sync
from core.utils import (
    flash_error,
    flash_info,
    flash_success,
    format_currency,
    generate_next_code,
)
from modules.master_data import services

master_data_bp = Blueprint(
    "master_data",
    __name__,
    url_prefix="/master-data",
    template_folder="templates",
)


# ============================================================================
# 1. CARİ KARTLARI (ÇOKLU ROL)
# ============================================================================

@master_data_bp.route("/cariler")
@require_permission("master_data", "okuma")
def cariler_list():
    db = get_db()
    sadece_musteri = request.args.get("sadece_musteri", "").strip() == "1"
    filters = {
        "q": request.args.get("q", "").strip(),
        "cari_tipi": "MÜŞTERİ" if sadece_musteri else request.args.get("cari_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "ulke_kodu": request.args.get("ulke_kodu", "").strip().upper(),
        "durum": request.args.get("durum", "").strip(),
    }
    cariler = services.list_cariler(db, firma_id=get_active_firma_id(), **filters)
    bakiyeler_map = get_cari_bakiyeler_map_for_firma(db, get_active_firma_id())
    ulkeler = get_active_countries(db)
    return render_template(
        "master_data/cariler_list.html",
        cariler=cariler,
        bakiyeler_map=bakiyeler_map,
        filters=filters,
        sadece_musteri=sadece_musteri,
        cari_rolleri=CARI_ROLLERI,
        para_birimleri=PARA_BIRIMLERI,
        ulkeler=ulkeler,
    )


@master_data_bp.route("/cariler/export")
@require_permission("master_data", "okuma")
def cariler_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "cari_tipi": request.args.get("cari_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "ulke_kodu": request.args.get("ulke_kodu", "").strip().upper(),
        "durum": request.args.get("durum", "").strip(),
    }
    cariler = services.list_cariler(db, firma_id=get_active_firma_id(), **filters)
    bakiyeler_map = get_cari_bakiyeler_map_for_firma(db, get_active_firma_id())

    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Cari Rolü", filters["cari_tipi"]),
            ("Para Birimi", filters["para_birimi"]),
            ("Ülke", filters["ulke_kodu"]),
            ("Durum", filters["durum"].upper() if filters["durum"] else ""),
        ]
    )

    columns = [
        ReportColumn("Cari Kodu", align="left", weight=9),
        ReportColumn("Ünvan", align="left", weight=18),
        ReportColumn("Roller", align="left", weight=11),
        ReportColumn("Vergi Dairesi / No", align="left", weight=12),
        ReportColumn("Ülke / Şehir", align="left", weight=10),
        ReportColumn("Döviz", align="center", weight=5),
        ReportColumn("Aktif Firma Bakiyesi", align="right", weight=14),
        ReportColumn("İletişim", align="left", weight=12),
        ReportColumn("Durum", align="center", weight=6),
    ]

    net_by_currency: dict[str, Decimal] = {}
    rows = []
    for cari in cariler:
        cb_list = bakiyeler_map.get(cari.id, [])
        if cb_list:
            bakiye_parts = []
            for cb in cb_list:
                pb = (cb.para_birimi or "TRY").upper()
                net_by_currency[pb] = (
                    net_by_currency.get(pb, Decimal("0.00")) + cb.net_bakiye
                ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                bakiye_parts.append(f"{format_currency(cb.bakiye_mutlak, pb)} ({cb.bakiye_yonu})")
            bakiye_str = " / ".join(bakiye_parts)
        else:
            bakiye_str = f"0,00 {cari.para_birimi}"

        vergi_str = (
            f"{cari.vergi_dairesi or '-'} / {cari.vergi_no or '-'}"
            if (cari.vergi_dairesi or cari.vergi_no)
            else "-"
        )
        loc_str = f"{cari.ulke} / {cari.sehir}" if cari.sehir else cari.ulke
        iletisim_parts = [p for p in (cari.telefon, cari.eposta) if p]
        iletisim_str = " | ".join(iletisim_parts) if iletisim_parts else "-"

        rows.append(
            [
                cari.cari_kodu,
                cari.unvan,
                ", ".join(cari.roller),
                vergi_str,
                loc_str,
                cari.para_birimi,
                bakiye_str,
                iletisim_str,
                "Aktif" if cari.aktif else "Pasif",
            ]
        )

    totals_rows: list[list[object]] = []
    if net_by_currency:
        for idx, pb in enumerate(sorted(net_by_currency.keys())):
            net = net_by_currency[pb]
            yon = "BORÇLU" if net > 0 else ("ALACAKLI" if net < 0 else "DENGELİ")
            totals_rows.append(
                [
                    "NET BAKİYE TOPLAMI" if idx == 0 else "",
                    f"{len(cariler)} Cari Kartı" if idx == 0 else "",
                    "",
                    "",
                    "",
                    pb,
                    f"{format_currency(abs(net), pb)} ({yon})",
                    "",
                    "",
                ]
            )
    else:
        totals_rows.append(
            [
                "TOPLAM",
                f"{len(cariler)} Cari Kartı",
                "",
                "",
                "",
                "",
                "0,00",
                "",
                "",
            ]
        )

    return send_table_export(
        fmt=fmt,
        filename_prefix="cari_listesi",
        title="CARİ KARTLARI LİSTESİ RAPORU",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@master_data_bp.route("/cariler/yeni", methods=["GET", "POST"])
@require_permission("master_data", "yazma")
def cari_create():
    db = get_db()
    suggested_code = generate_next_code(
        db, Cariler, "cari_kodu", "CRI", width=4, firma_id=get_active_firma_id()
    )
    ulkeler = get_active_countries(db)
    sadece_musteri = (
        (request.args.get("sadece_musteri") or request.form.get("sadece_musteri") or "").strip()
        == "1"
    )

    if request.method == "POST":
        form_data = request.form.to_dict()
        # Pazarlama & Satış Müşteri Kartları modunda rol sunucu tarafında da MÜŞTERİ olarak kilitlenir
        selected_roles = ["MÜŞTERİ"] if sadece_musteri else request.form.getlist("cari_rolleri")
        cari, errors = services.validate_and_save_cari(
            db, form_data, roles=selected_roles, firma_id=get_active_firma_id()
        )
        if not errors and cari is not None:
            flash_success(f"'{cari.cari_kodu} - {cari.unvan}' cari kartı oluşturuldu.")
            if sadece_musteri:
                return redirect(url_for("master_data.cariler_list", sadece_musteri="1"))
            return redirect(url_for("master_data.cariler_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/cari_form.html",
            is_edit=False,
            cari=None,
            form_data=form_data,
            selected_roles=selected_roles,
            sadece_musteri=sadece_musteri,
            cari_rolleri=CARI_ROLLERI,
            para_birimleri=PARA_BIRIMLERI,
            ulkeler=ulkeler,
            legacy_unmatched_ulke=None,
        )

    default_data = {
        "cari_kodu": suggested_code,
        "ulke_kodu": "TR",
        "ulke": "Türkiye",
        "para_birimi": "TRY",
        "aktif": True,
    }
    return render_template(
        "master_data/cari_form.html",
        is_edit=False,
        cari=None,
        form_data=default_data,
        selected_roles=["MÜŞTERİ"],
        sadece_musteri=sadece_musteri,
        cari_rolleri=CARI_ROLLERI,
        para_birimleri=PARA_BIRIMLERI,
        ulkeler=ulkeler,
        legacy_unmatched_ulke=None,
    )


@master_data_bp.route("/cariler/<int:cari_id>/duzenle", methods=["GET", "POST"])
@require_permission("master_data", "yazma")
def cari_edit(cari_id: int):
    db = get_db()
    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        abort(404)
    ulkeler = get_active_countries(db)
    resolved_iso = cari.ulke_kodu or normalize_country_iso(cari.ulke)
    legacy_unmatched = cari.ulke if (not resolved_iso and (cari.ulke or "").strip()) else None

    if request.method == "POST":
        form_data = request.form.to_dict()
        selected_roles = request.form.getlist("cari_rolleri")
        updated, errors = services.validate_and_save_cari(
            db, form_data, roles=selected_roles, instance=cari, firma_id=get_active_firma_id()
        )
        if not errors and updated is not None:
            flash_success(f"'{updated.cari_kodu} - {updated.unvan}' cari kartı güncellendi.")
            return redirect(url_for("master_data.cariler_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/cari_form.html",
            is_edit=True,
            cari=cari,
            form_data=form_data,
            selected_roles=selected_roles,
            cari_rolleri=CARI_ROLLERI,
            para_birimleri=PARA_BIRIMLERI,
            ulkeler=ulkeler,
            legacy_unmatched_ulke=legacy_unmatched,
        )

    form_data = {
        "cari_kodu": cari.cari_kodu,
        "unvan": cari.unvan,
        "vergi_dairesi": cari.vergi_dairesi or "",
        "vergi_no": cari.vergi_no or "",
        "ulke_kodu": resolved_iso or "",
        "ulke": cari.ulke,
        "sehir": cari.sehir or "",
        "para_birimi": cari.para_birimi,
        "telefon": cari.telefon or "",
        "eposta": cari.eposta or "",
        "aktif": cari.aktif,
    }
    return render_template(
        "master_data/cari_form.html",
        is_edit=True,
        cari=cari,
        form_data=form_data,
        selected_roles=cari.roller,
        cari_rolleri=CARI_ROLLERI,
        para_birimleri=PARA_BIRIMLERI,
        ulkeler=ulkeler,
        legacy_unmatched_ulke=legacy_unmatched,
    )


# ============================================================================
# 2. DİNAMİK TANIMLAR: TAŞ CİNSLERİ & YÜZEY İŞLEMLERİ
# ============================================================================

@master_data_bp.route("/tas-cinsleri", methods=["GET", "POST"])
@require_permission("master_data", "okuma")
def tas_cinsleri_list():
    db = get_db()
    if request.method == "POST":
        if not can_write("master_data"):
            return render_template("403.html", required_module="master_data", required_action="yazma"), 403
        item, errors = services.save_tas_cinsi(db, request.form.to_dict())
        if not errors and item is not None:
            flash_success(f"'{item.ad}' taş cinsi eklendi.")
            return redirect(url_for("master_data.tas_cinsleri_list"))
        for err in errors:
            flash_error(err)

    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    kayitlar = services.list_tas_cinsleri(db, **filters)
    return render_template(
        "master_data/tas_cinsleri.html",
        kayitlar=kayitlar,
        filters=filters,
    )


@master_data_bp.route("/tas-cinsleri/<int:tas_id>/duzenle", methods=["POST"])
@require_permission("master_data", "yazma")
def tas_cinsi_edit(tas_id: int):
    db = get_db()
    item = db.get(TasCinsleri, tas_id)
    if item is None:
        abort(404)
    updated, errors = services.save_tas_cinsi(db, request.form.to_dict(), instance=item)
    if not errors and updated is not None:
        flash_success(f"Taş cinsi '{updated.ad}' olarak güncellendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("master_data.tas_cinsleri_list"))


@master_data_bp.route("/tas-cinsleri/<int:tas_id>/durum", methods=["POST"])
@require_permission("master_data", "yazma")
def tas_cinsi_toggle(tas_id: int):
    db = get_db()
    item, err = services.toggle_tas_cinsi(db, tas_id)
    if err or item is None:
        flash_error(err or "İşlem başarısız.")
    else:
        durum_str = "AKTİF" if item.aktif else "PASİF"
        flash_success(f"'{item.ad}' taş cinsi {durum_str} yapıldı.")
    return redirect(url_for("master_data.tas_cinsleri_list"))


@master_data_bp.route("/yuzey-islemleri", methods=["GET", "POST"])
@require_permission("master_data", "okuma")
def yuzey_islemleri_list():
    db = get_db()
    if request.method == "POST":
        if not can_write("master_data"):
            return render_template("403.html", required_module="master_data", required_action="yazma"), 403
        item, errors = services.save_yuzey_islemi(db, request.form.to_dict())
        if not errors and item is not None:
            flash_success(f"'{item.ad}' yüzey işlemi eklendi.")
            return redirect(url_for("master_data.yuzey_islemleri_list"))
        for err in errors:
            flash_error(err)

    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    kayitlar = services.list_yuzey_islemleri(db, **filters)
    return render_template(
        "master_data/yuzey_islemleri.html",
        kayitlar=kayitlar,
        filters=filters,
    )


@master_data_bp.route("/yuzey-islemleri/<int:yuzey_id>/duzenle", methods=["POST"])
@require_permission("master_data", "yazma")
def yuzey_islemi_edit(yuzey_id: int):
    db = get_db()
    item = db.get(YuzeyIslemleri, yuzey_id)
    if item is None:
        abort(404)
    updated, errors = services.save_yuzey_islemi(db, request.form.to_dict(), instance=item)
    if not errors and updated is not None:
        flash_success(f"Yüzey işlemi '{updated.ad}' olarak güncellendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("master_data.yuzey_islemleri_list"))


@master_data_bp.route("/yuzey-islemleri/<int:yuzey_id>/durum", methods=["POST"])
@require_permission("master_data", "yazma")
def yuzey_islemi_toggle(yuzey_id: int):
    db = get_db()
    item, err = services.toggle_yuzey_islemi(db, yuzey_id)
    if err or item is None:
        flash_error(err or "İşlem başarısız.")
    else:
        durum_str = "AKTİF" if item.aktif else "PASİF"
        flash_success(f"'{item.ad}' yüzey işlemi {durum_str} yapıldı.")
    return redirect(url_for("master_data.yuzey_islemleri_list"))


# ============================================================================
# 3. ÜRÜN KARTLARI (DİNAMİK TAŞ CİNSİ & YÜZEY İŞLEMİ BAĞLANTILI)
# ============================================================================

@master_data_bp.route("/urunler")
@require_permission("master_data", "okuma")
def urunler_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "kategori": request.args.get("kategori", "").strip(),
        "yuzey_islemi": request.args.get("yuzey_islemi", "").strip(),
        "birim": request.args.get("birim", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    urunler = services.list_urunler(db, firma_id=get_active_firma_id(), **filters)
    yuzey_list = [y.ad for y in services.get_active_yuzey_islemleri(db)]
    return render_template(
        "master_data/urunler_list.html",
        urunler=urunler,
        filters=filters,
        kategoriler=URUN_KATEGORILERI,
        birimler=URUN_BIRIMLERI,
        yuzey_islemleri=yuzey_list,
    )


@master_data_bp.route("/urunler/yeni", methods=["GET", "POST"])
@require_permission("master_data", "yazma")
def urun_create():
    db = get_db()
    suggested_code = generate_next_code(
        db, Urunler, "urun_kodu", "URN", width=4, firma_id=get_active_firma_id()
    )
    tas_cinsleri = services.get_active_tas_cinsleri(db)
    yuzey_islemleri = services.get_active_yuzey_islemleri(db)
    gtip_kodlari = list_active_gtip_kodlari(db)

    if request.method == "POST":
        form_data = request.form.to_dict()
        urun, errors = services.validate_and_save_urun(
            db, form_data, firma_id=get_active_firma_id()
        )
        if not errors and urun is not None:
            flash_success(f"'{urun.urun_kodu} - {urun.urun_adi}' ürün kartı oluşturuldu.")
            return redirect(url_for("master_data.urunler_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/urun_form.html",
            is_edit=False,
            urun=None,
            form_data=form_data,
            kategoriler=URUN_KATEGORILERI,
            birimler=URUN_BIRIMLERI,
            tas_cinsleri=tas_cinsleri,
            yuzey_islemleri=yuzey_islemleri,
            gtip_kodlari=gtip_kodlari,
        )

    default_data = {
        "urun_kodu": suggested_code,
        "kategori": "PLAKA",
        "birim": "m2",
        "yuzey_islemi": "CİLALI",
        "aktif": True,
    }
    return render_template(
        "master_data/urun_form.html",
        is_edit=False,
        urun=None,
        form_data=default_data,
        kategoriler=URUN_KATEGORILERI,
        birimler=URUN_BIRIMLERI,
        tas_cinsleri=tas_cinsleri,
        yuzey_islemleri=yuzey_islemleri,
        gtip_kodlari=gtip_kodlari,
    )


@master_data_bp.route("/urunler/<int:urun_id>/duzenle", methods=["GET", "POST"])
@require_permission("master_data", "yazma")
def urun_edit(urun_id: int):
    db = get_db()
    urun = db.get(Urunler, urun_id)
    if urun is None or not verify_record_company(urun):
        abort(404)

    tas_cinsleri = services.get_active_tas_cinsleri(db)
    yuzey_islemleri = services.get_active_yuzey_islemleri(db)
    gtip_kodlari = list_active_gtip_kodlari(db)

    if request.method == "POST":
        form_data = request.form.to_dict()
        updated, errors = services.validate_and_save_urun(
            db, form_data, instance=urun, firma_id=get_active_firma_id()
        )
        if not errors and updated is not None:
            flash_success(f"'{updated.urun_kodu} - {updated.urun_adi}' ürün kartı güncellendi.")
            return redirect(url_for("master_data.urunler_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/urun_form.html",
            is_edit=True,
            urun=urun,
            form_data=form_data,
            kategoriler=URUN_KATEGORILERI,
            birimler=URUN_BIRIMLERI,
            tas_cinsleri=tas_cinsleri,
            yuzey_islemleri=yuzey_islemleri,
            gtip_kodlari=gtip_kodlari,
        )

    form_data = {
        "urun_kodu": urun.urun_kodu,
        "urun_adi": urun.urun_adi,
        "kategori": urun.kategori,
        "birim": urun.birim,
        "yuzey_islemi": urun.yuzey_islemi or "",
        "kalinlik_ebat": urun.kalinlik_ebat or "",
        "gtip_kodu": urun.gtip_kodu or "",
        "aktif": urun.aktif,
    }
    return render_template(
        "master_data/urun_form.html",
        is_edit=True,
        urun=urun,
        form_data=form_data,
        kategoriler=URUN_KATEGORILERI,
        birimler=URUN_BIRIMLERI,
        tas_cinsleri=tas_cinsleri,
        yuzey_islemleri=yuzey_islemleri,
        gtip_kodlari=gtip_kodlari,
    )


# ============================================================================
# 4. DÖVİZ KURLARI + TCMB OTOMASYONU
# ============================================================================

@master_data_bp.route("/doviz-kurlari")
@require_permission("doviz", "okuma")
def doviz_list():
    db = get_db()
    baslangic = request.args.get("baslangic", "").strip()
    bitis = request.args.get("bitis", "").strip()

    raw_page = (request.args.get("sayfa") or request.args.get("page") or "1").strip()
    try:
        page = max(1, int(raw_page))
    except ValueError:
        page = 1

    raw_per_page = (request.args.get("adet") or request.args.get("per_page") or "").strip()
    try:
        parsed_per_page = int(raw_per_page)
    except ValueError:
        parsed_per_page = services.DEFAULT_DOVIZ_PER_PAGE
    per_page = (
        parsed_per_page
        if parsed_per_page in services.DOVIZ_PER_PAGE_OPTIONS
        else services.DEFAULT_DOVIZ_PER_PAGE
    )

    filters = {
        "baslangic": baslangic,
        "bitis": bitis,
        "adet": per_page,
    }
    pagination = services.paginate_doviz_kurlari(
        db,
        baslangic=baslangic,
        bitis=bitis,
        page=page,
        per_page=per_page,
    )
    toplam_is_gunu = int(db.scalar(select(func.count(DovizKurlari.id))) or 0)
    toplam_bos_gun = int(db.scalar(select(func.count(DovizBosGunler.id))) or 0)
    sync_status = get_tcmb_sync_status()

    return render_template(
        "master_data/doviz_list.html",
        kurlar=pagination["items"],
        pagination=pagination,
        per_page_options=services.DOVIZ_PER_PAGE_OPTIONS,
        default_per_page=services.DEFAULT_DOVIZ_PER_PAGE,
        filters=filters,
        toplam_is_gunu=toplam_is_gunu,
        toplam_bos_gun=toplam_bos_gun,
        sync_status=sync_status,
    )


@master_data_bp.route("/doviz-kurlari/tcmb-senkronize", methods=["POST"])
@require_permission("doviz", "yazma")
def doviz_tcmb_sync():
    started = start_background_tcmb_sync()
    if started:
        flash_info(
            "TCMB döviz kurları senkronizasyonu (01.01.2019 – bugün) arka planda başlatıldı. "
            "Kayıtlar tamamlandıkça sayfayı yenileyerek görebilirsiniz."
        )
    else:
        flash_info("TCMB senkronizasyonu şu an zaten arka planda çalışıyor.")
    return redirect(url_for("master_data.doviz_list"))


@master_data_bp.route("/doviz-kurlari/yeni", methods=["GET", "POST"])
@require_permission("doviz", "yazma")
def doviz_create():
    db = get_db()

    if request.method == "POST":
        form_data = request.form.to_dict()
        kur, errors = services.validate_and_save_doviz(db, form_data)
        if not errors and kur is not None:
            flash_success(f"{kur.tarih.strftime('%d.%m.%Y')} tarihli döviz kuru kaydedildi.")
            return redirect(url_for("master_data.doviz_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/doviz_form.html",
            is_edit=False,
            kur=None,
            form_data=form_data,
        )

    default_data = {
        "tarih": date.today().isoformat(),
        "usd_alis": "",
        "usd_satis": "",
        "eur_alis": "",
        "eur_satis": "",
    }
    return render_template(
        "master_data/doviz_form.html",
        is_edit=False,
        kur=None,
        form_data=default_data,
    )


@master_data_bp.route("/doviz-kurlari/<int:kur_id>/duzenle", methods=["GET", "POST"])
@require_permission("doviz", "yazma")
def doviz_edit(kur_id: int):
    db = get_db()
    kur = db.get(DovizKurlari, kur_id)
    if kur is None:
        abort(404)

    if request.method == "POST":
        form_data = request.form.to_dict()
        updated, errors = services.validate_and_save_doviz(db, form_data, instance=kur)
        if not errors and updated is not None:
            flash_success(f"{updated.tarih.strftime('%d.%m.%Y')} tarihli döviz kuru güncellendi.")
            return redirect(url_for("master_data.doviz_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/doviz_form.html",
            is_edit=True,
            kur=kur,
            form_data=form_data,
        )

    form_data = {
        "tarih": kur.tarih.isoformat(),
        "usd_alis": kur.usd_alis,
        "usd_satis": kur.usd_satis,
        "eur_alis": kur.eur_alis,
        "eur_satis": kur.eur_satis,
    }
    return render_template(
        "master_data/doviz_form.html",
        is_edit=True,
        kur=kur,
        form_data=form_data,
    )


# ============================================================================
# 5. KASA / BANKA TANIMLARI
# ============================================================================

@master_data_bp.route("/kasa-banka")
@require_permission("kasa_banka", "okuma")
def kasabanka_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "hesap_tipi": request.args.get("hesap_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    hesaplar = services.list_kasabanka(db, **filters)
    summary_by_currency = services.summarize_kasabanka(hesaplar)
    return render_template(
        "master_data/kasabanka_list.html",
        hesaplar=hesaplar,
        summary_by_currency=summary_by_currency,
        filters=filters,
        hesap_tipleri=HESAP_TIPLERI,
        para_birimleri=PARA_BIRIMLERI,
    )


@master_data_bp.route("/kasa-banka/export")
@require_permission("kasa_banka", "okuma")
def kasabanka_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "hesap_tipi": request.args.get("hesap_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    hesaplar = services.list_kasabanka(db, **filters)

    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Hesap Tipi", filters["hesap_tipi"]),
            ("Para Birimi", filters["para_birimi"]),
            ("Durum", filters["durum"].upper() if filters["durum"] else ""),
        ]
    )

    columns = [
        ReportColumn("Hesap Kodu", align="left", weight=10),
        ReportColumn("Hesap Adı", align="left", weight=20),
        ReportColumn("Hesap Tipi", align="center", weight=8),
        ReportColumn("Döviz", align="center", weight=6),
        ReportColumn("Güncel Bakiye", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn("KMH Limiti", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
        ReportColumn(
            "Kullanılabilir Limit", align="right", num_format="#,##0.00", pdf_decimals=2, weight=13
        ),
        ReportColumn("Durum", align="center", weight=7),
    ]

    totals_by_pb: dict[str, dict[str, Decimal]] = {}
    rows = []
    for h in hesaplar:
        pb = (h.para_birimi or "TRY").upper()
        bakiye = (h.guncel_bakiye or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        kmh = (
            (h.kmh_limiti or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            if h.hesap_tipi == "Banka"
            else Decimal("0.00")
        )
        usable = h.available_funds()
        bucket = totals_by_pb.setdefault(
            pb,
            {
                "bakiye": Decimal("0.00"),
                "kmh": Decimal("0.00"),
                "usable": Decimal("0.00"),
            },
        )
        bucket["bakiye"] = (bucket["bakiye"] + bakiye).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        bucket["kmh"] = (bucket["kmh"] + kmh).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        bucket["usable"] = (bucket["usable"] + usable).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        rows.append(
            [
                h.hesap_kodu,
                h.hesap_adi,
                h.hesap_tipi,
                pb,
                bakiye,
                kmh if h.hesap_tipi == "Banka" else Decimal("0.00"),
                usable,
                "Aktif" if h.aktif else "Pasif",
            ]
        )

    totals_rows: list[list[object]] = []
    if totals_by_pb:
        for idx, pb in enumerate(sorted(totals_by_pb.keys())):
            b = totals_by_pb[pb]
            totals_rows.append(
                [
                    f"TOPLAM ({pb})",
                    f"{len(hesaplar)} Hesap" if idx == 0 else "",
                    "",
                    pb,
                    b["bakiye"],
                    b["kmh"],
                    b["usable"],
                    "",
                ]
            )
    else:
        totals_rows.append(
            [
                "TOPLAM",
                "0 Hesap",
                "",
                "TRY",
                Decimal("0.00"),
                Decimal("0.00"),
                Decimal("0.00"),
                "",
            ]
        )

    return send_table_export(
        fmt=fmt,
        filename_prefix="kasa_banka_listesi",
        title="KASA & BANKA HESAPLARI RAPORU",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@master_data_bp.route("/kasa-banka/yeni", methods=["GET", "POST"])
@require_permission("kasa_banka", "yazma")
def kasabanka_create():
    db = get_db()
    firma_id = get_active_firma_id()
    suggested_kasa = generate_next_code(db, KasaBanka, "hesap_kodu", "KSA", width=4, firma_id=firma_id)
    suggested_banka = generate_next_code(db, KasaBanka, "hesap_kodu", "BNK", width=4, firma_id=firma_id)

    if request.method == "POST":
        form_data = request.form.to_dict()
        hesap, errors = services.validate_and_save_kasabanka(db, form_data)
        if not errors and hesap is not None:
            flash_success(f"'{hesap.hesap_kodu} - {hesap.hesap_adi}' hesabı oluşturuldu.")
            return redirect(url_for("master_data.kasabanka_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/kasabanka_form.html",
            is_edit=False,
            hesap=None,
            form_data=form_data,
            hesap_tipleri=HESAP_TIPLERI,
            para_birimleri=PARA_BIRIMLERI,
            suggested_kasa=suggested_kasa,
            suggested_banka=suggested_banka,
        )

    default_data = {
        "hesap_kodu": suggested_kasa,
        "hesap_tipi": "Kasa",
        "para_birimi": "TRY",
        "guncel_bakiye": "",
        "kmh_limiti": "",
        "banka_adi": "",
        "sube_adi": "",
        "sube_kodu": "",
        "hesap_no": "",
        "iban": "",
        "swift_kodu": "",
        "hesap_sahibi": "",
        "cek_kullanimi_var": False,
        "aktif": True,
    }
    return render_template(
        "master_data/kasabanka_form.html",
        is_edit=False,
        hesap=None,
        form_data=default_data,
        hesap_tipleri=HESAP_TIPLERI,
        para_birimleri=PARA_BIRIMLERI,
        suggested_kasa=suggested_kasa,
        suggested_banka=suggested_banka,
    )


@master_data_bp.route("/kasa-banka/<int:hesap_id>/duzenle", methods=["GET", "POST"])
@require_permission("kasa_banka", "yazma")
def kasabanka_edit(hesap_id: int):
    db = get_db()
    hesap = db.get(KasaBanka, hesap_id)
    if hesap is None or not verify_record_company(hesap):
        abort(404)

    if request.method == "POST":
        hesap = lock_for_update(db, KasaBanka, hesap_id)
        if hesap is None or not verify_record_company(hesap):
            abort(404)
        form_data = request.form.to_dict()
        updated, errors = services.validate_and_save_kasabanka(db, form_data, instance=hesap)
        if not errors and updated is not None:
            flash_success(f"'{updated.hesap_kodu} - {updated.hesap_adi}' hesabı güncellendi.")
            return redirect(url_for("master_data.kasabanka_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "master_data/kasabanka_form.html",
            is_edit=True,
            hesap=hesap,
            form_data=form_data,
            hesap_tipleri=HESAP_TIPLERI,
            para_birimleri=PARA_BIRIMLERI,
            suggested_kasa="",
            suggested_banka="",
        )

    form_data = {
        "hesap_kodu": hesap.hesap_kodu,
        "hesap_adi": hesap.hesap_adi,
        "hesap_tipi": hesap.hesap_tipi,
        "para_birimi": hesap.para_birimi,
        "guncel_bakiye": hesap.guncel_bakiye,
        "kmh_limiti": hesap.kmh_limiti,
        "banka_adi": hesap.banka_adi or "",
        "sube_adi": hesap.sube_adi or "",
        "sube_kodu": hesap.sube_kodu or "",
        "hesap_no": hesap.hesap_no or "",
        "iban": hesap.iban or "",
        "swift_kodu": hesap.swift_kodu or "",
        "hesap_sahibi": hesap.hesap_sahibi or "",
        "cek_kullanimi_var": bool(hesap.cek_kullanimi_var),
        "aktif": hesap.aktif,
    }
    return render_template(
        "master_data/kasabanka_form.html",
        is_edit=True,
        hesap=hesap,
        form_data=form_data,
        hesap_tipleri=HESAP_TIPLERI,
        para_birimleri=PARA_BIRIMLERI,
        suggested_kasa="",
        suggested_banka="",
    )
