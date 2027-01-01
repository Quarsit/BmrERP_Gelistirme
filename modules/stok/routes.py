"""Stok & Depo Yönetimi Flask Blueprint rotaları (thin controllers)."""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from core.auth import (
    can_delete_stock,
    can_edit_stock_cost,
    can_view_stock_cost,
    get_active_firma,
    get_active_firma_id,
    get_current_user,
    has_permission,
    require_permission,
    verify_record_company,
)
from core.database import get_db
from core.excel_import import auto_map_columns, inspect_excel_workbook, parse_mapped_excel_rows
from core.idempotency import idempotent_post
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    URUN_KATEGORILERI,
    Cariler,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from core.params import list_active_gtip_kodlari
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.tcmb import KurBulunamadiError, get_usd_conversion_rate
from core.utils import (
    flash_error,
    flash_success,
    flash_warning,
    format_rate,
    format_tr_date,
    format_tr_number,
    generate_next_code,
    parse_decimal,
    tr_upper,
)
from modules.stok import services
from modules.stok.models import (
    ALIS_TIPLERI,
    DEPO_TIPLERI,
    FATURA_DURUMLARI,
    FIRE_GEREKCELERI,
    FIYATLANDIRMA_BIRIMLERI,
    HAREKET_TIPLERI,
    LOT_DURUMLARI,
    MALIYET_TURLERI,
    MALIYET_TURU_ETIKETLERI,
    STOK_KATEGORILERI,
    STOK_KAYNAKLARI,
    Depolar,
    StokLotlari,
    StokMaliyetKalemleri,
)

stok_bp = Blueprint(
    "stok",
    __name__,
    url_prefix="/stok",
    template_folder="templates",
    static_folder="static",
)


def _load_structured_entry_options(db):
    firma_id = get_active_firma_id()
    depo_stmt = select(Depolar).where(Depolar.aktif.is_(True)).order_by(Depolar.depo_kodu)
    if firma_id is not None:
        depo_stmt = depo_stmt.where(Depolar.firma_id == firma_id)
    depolar = list(db.scalars(depo_stmt).all())
    # Tüm firmalar arasında ortak ÜRETİCİ veya TEDARİKÇİ rolüne sahip aktif cariler
    ureticiler = services.list_uretici_tedarikci_cariler(db)
    tas_cinsleri = list(
        db.scalars(
            select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad)
        ).all()
    )
    yuzey_islemleri = list(
        db.scalars(
            select(YuzeyIslemleri)
            .where(YuzeyIslemleri.aktif.is_(True))
            .order_by(YuzeyIslemleri.ad)
        ).all()
    )
    return depolar, ureticiler, tas_cinsleri, yuzey_islemleri


def _extract_group_rows(kategori: str) -> list[dict[str, str]]:
    """POST formundan çoklu PLAKA veya EBATLI ölçü satırlarını çıkarır."""
    rows: list[dict[str, str]] = []
    if kategori == "PLAKA":
        boys = request.form.getlist("plaka_boy_cm[]")
        yuks = request.form.getlist("plaka_yukseklik_cm[]")
        kals = request.form.getlist("plaka_kalinlik_cm[]")
        adets = request.form.getlist("plaka_adet[]")
        bas_nos = request.form.getlist("plaka_baslangic_no[]")
        for i in range(max(len(boys), len(yuks), len(kals), len(adets), len(bas_nos))):
            boy = boys[i] if i < len(boys) else ""
            yuk = yuks[i] if i < len(yuks) else ""
            kal = kals[i] if i < len(kals) else ""
            adet = adets[i] if i < len(adets) else ""
            bas = bas_nos[i] if i < len(bas_nos) else ""
            if any(x.strip() for x in (boy, yuk, kal, adet, bas)):
                rows.append(
                    {
                        "boy_cm": boy,
                        "yukseklik_cm": yuk,
                        "kalinlik_cm": kal,
                        "adet": adet,
                        "plaka_baslangic_no": bas,
                    }
                )
    elif kategori == "EBATLI":
        boys = request.form.getlist("ebat_boy_cm[]")
        yuks = request.form.getlist("ebat_yukseklik_cm[]")
        kals = request.form.getlist("ebat_kalinlik_cm[]")
        kasalar = request.form.getlist("ebat_kasa_adedi[]")
        icler = request.form.getlist("ebat_kasa_ici_adet[]")
        for i in range(max(len(boys), len(yuks), len(kals), len(kasalar), len(icler))):
            boy = boys[i] if i < len(boys) else ""
            yuk = yuks[i] if i < len(yuks) else ""
            kal = kals[i] if i < len(kals) else ""
            kasa = kasalar[i] if i < len(kasalar) else ""
            ici = icler[i] if i < len(icler) else ""
            if any(x.strip() for x in (boy, yuk, kal, kasa, ici)):
                rows.append(
                    {
                        "boy_cm": boy,
                        "yukseklik_cm": yuk,
                        "kalinlik_cm": kal,
                        "kasa_adedi": kasa,
                        "kasa_ici_adet": ici,
                    }
                )
    return rows


def _build_quick_cost_lots_payload(db, source_lots: list[StokLotlari] | None = None) -> list[dict[str, object]]:
    """Hızlı maliyet ekleme modalı için aranabilir stok listesi verisini hazırlar."""
    picker_source = source_lots if source_lots is not None else services.list_lotlar(db)
    payload: list[dict[str, object]] = []
    for lt in picker_source:
        birim = lt.urun.birim if lt.urun else ""
        weight_kg = services._get_lot_weight_kg_for_allocation(lt)
        area_m2 = services._get_lot_area_m2_for_allocation(lt)
        payload.append(
            {
                "id": lt.id,
                "display_code": lt.display_code,
                "lot_no": lt.lot_no,
                "kategori": lt.kategori or (lt.urun.kategori if lt.urun else ""),
                "cinsi": lt.cinsi or (lt.urun.urun_adi if lt.urun else ""),
                "depo_adi": lt.depo.depo_adi if lt.depo else "-",
                "durum": lt.durum,
                "miktar_str": format_tr_number(lt.mevcut_miktar, 3),
                "birim": birim,
                "weight_kg": str(weight_kg),
                "weight_kg_str": format_tr_number(weight_kg, 0) if weight_kg > 0 else "",
                "area_m2": str(area_m2),
                "qty_num": str(lt.mevcut_miktar or Decimal("0.000")),
            }
        )
    return payload


# ============================================================================
# 1. STOK & LOT LİSTESİ / KATEGORİ BAZLI YENİ GİRİŞ / DÜZENLEME
# ============================================================================

@stok_bp.route("/")
@require_permission("stok", "okuma")
def stok_root():
    return redirect(url_for("stok.lotlar_list"))


@stok_bp.route("/excel-import")
@require_permission("stok", "yazma")
def excel_import_shortcut():
    return redirect(url_for("stok.lotlar_list", open_excel="1"))


@stok_bp.route("/lotlar")
@require_permission("stok", "okuma")
def lotlar_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "kategori": request.args.get("kategori", "").strip(),
        "tas_cinsi_id": request.args.get("tas_cinsi_id", "").strip(),
        "depo_id": request.args.get("depo_id", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "fatura_durumu": request.args.get("fatura_durumu", "").strip(),
    }
    lotlar = services.list_lotlar(db, **filters)
    summary = services.get_stock_summary(db, lotlar)
    depolar = services.list_depolar(db)
    tas_cinsleri = list(
        db.scalars(select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad)).all()
    )

    can_see_cost = can_view_stock_cost()
    can_add_cost = can_edit_stock_cost()
    can_import_excel = has_permission("stok", "yazma")
    extra_maliyet_turleri = [item for item in MALIYET_TURLERI if item[0] != "ALIS"]
    kdv_oranlari = (
        services.list_active_kdv_oranlari(db) if (can_add_cost or can_import_excel) else []
    )
    maliyet_cariler = (
        services.list_cost_supplier_cariler(db) if (can_add_cost or can_import_excel) else []
    )
    yuzey_islemleri = (
        list(
            db.scalars(
                select(YuzeyIslemleri)
                .where(YuzeyIslemleri.aktif.is_(True))
                .order_by(YuzeyIslemleri.ad)
            ).all()
        )
        if can_import_excel
        else []
    )
    quick_cost_lots = (
        _build_quick_cost_lots_payload(db, None if any(filters.values()) else lotlar)
        if can_add_cost
        else []
    )

    return render_template(
        "stok/lotlar_list.html",
        lotlar=lotlar,
        summary=summary,
        filters=filters,
        kategoriler=URUN_KATEGORILERI,
        tas_cinsleri=tas_cinsleri,
        yuzey_islemleri=yuzey_islemleri,
        depolar=depolar,
        lot_durumlari=LOT_DURUMLARI,
        fatura_durumlari=FATURA_DURUMLARI,
        can_see_cost=can_see_cost,
        can_add_cost=can_add_cost,
        can_delete=can_delete_stock(),
        maliyet_turleri=extra_maliyet_turleri,
        kdv_oranlari=kdv_oranlari,
        maliyet_cariler=maliyet_cariler,
        quick_cost_lots=quick_cost_lots,
        quick_cost_return_to="lotlar",
        para_birimleri=PARA_BIRIMLERI,
        today_iso=date.today().isoformat(),
    )


def _extract_quick_cost_redirect():
    """Hızlı maliyet ekleme sonrası kaynak ekran ve aktif filtreleri koruyan yönlendirme URL'sini üretir."""
    return_to = (request.form.get("return_to") or "lotlar").strip().lower()
    if return_to == "maliyetler":
        params = {
            k: v
            for k, v in (
                ("q", request.form.get("return_q", "").strip()),
                ("maliyet_turu", request.form.get("return_maliyet_turu", "").strip()),
                ("tedarikci_cari_id", request.form.get("return_tedarikci_cari_id", "").strip()),
                ("olusturan_id", request.form.get("return_olusturan_id", "").strip()),
                ("baslangic", request.form.get("return_baslangic", "").strip()),
                ("bitis", request.form.get("return_bitis", "").strip()),
            )
            if v
        }
        return url_for("stok.maliyetler_list", **params)

    params = {
        k: v
        for k, v in (
            ("q", request.form.get("return_q", "").strip()),
            ("kategori", request.form.get("return_kategori", "").strip()),
            ("tas_cinsi_id", request.form.get("return_tas_cinsi_id", "").strip()),
            ("depo_id", request.form.get("return_depo_id", "").strip()),
            ("durum", request.form.get("return_durum", "").strip()),
            ("fatura_durumu", request.form.get("return_fatura_durumu", "").strip()),
        )
        if v
    }
    return url_for("stok.lotlar_list", **params)


@stok_bp.route("/lotlar/hizli-maliyet-ekle", methods=["POST"])
@require_permission("stok", "okuma")
def lotlar_quick_add_cost():
    if not can_edit_stock_cost():
        return (
            render_template(
                "403.html",
                required_module="stok_maliyet",
                required_action="yazma",
            ),
            403,
        )

    db = get_db()
    redirect_url = _extract_quick_cost_redirect()

    raw_ids: list[str] = []
    for val in request.form.getlist("lot_ids"):
        for part in str(val).split(","):
            cleaned = part.strip()
            if cleaned:
                raw_ids.append(cleaned)
    single_id = (request.form.get("lot_id") or "").strip()
    if single_id:
        raw_ids.append(single_id)

    unique_ids: list[int] = []
    seen_ids: set[int] = set()
    for raw in raw_ids:
        if raw.isdigit():
            lid = int(raw)
            if lid not in seen_ids:
                seen_ids.add(lid)
                unique_ids.append(lid)

    if not unique_ids:
        flash_error("Maliyet işlemek için en az bir stok / blok / plaka seçmelisiniz.")
        return redirect(redirect_url)

    loaded_lots = list(
        db.scalars(
            select(StokLotlari)
            .options(joinedload(StokLotlari.urun), joinedload(StokLotlari.depo))
            .where(StokLotlari.id.in_(unique_ids))
        ).all()
    )
    lot_by_id = {lt.id: lt for lt in loaded_lots}
    selected_lots: list[StokLotlari] = []
    for lid in unique_ids:
        lt = lot_by_id.get(lid)
        if lt is None or not verify_record_company(lt):
            flash_error("Seçilen stok kayıtlarından biri bulunamadı veya aktif firmaya ait değil.")
            return redirect(redirect_url)
        selected_lots.append(lt)

    user = get_current_user()
    created_items, basis_label, errors = services.add_quick_stock_cost_items(
        db,
        selected_lots,
        request.form.to_dict(),
        user_id=user.id if user is not None else None,
    )
    if errors or not created_items:
        for err in errors:
            flash_error(err)
    elif len(created_items) == 1:
        item = created_items[0]
        lot_code = selected_lots[0].display_code
        cari_note = ""
        if item.cari_hareket_id is not None:
            cari_note = (
                f" Tedarikçi carisine {format_tr_number(item.effective_brut_tutar, 2)} "
                f"{item.para_birimi} KDV dahil alacak işlendi."
            )
        flash_success(
            f"'{lot_code}' stoğuna '{item.tur_etiketi}' maliyeti eklendi "
            f"(Net: {format_tr_number(item.effective_net_tutar, 2)} {item.para_birimi} / "
            f"${format_tr_number(item.usd_karsiligi, 2)}).{cari_note}"
        )
    else:
        pb = created_items[0].para_birimi
        tur_lbl = created_items[0].tur_etiketi
        total_net = sum((it.effective_net_tutar for it in created_items), Decimal("0.00"))
        total_brut = sum((it.effective_brut_tutar for it in created_items), Decimal("0.00"))
        total_usd = sum((it.usd_karsiligi for it in created_items), Decimal("0.00"))
        has_cari = any(it.cari_hareket_id is not None for it in created_items)
        cari_note = (
            f" Tedarikçi carisine toplam {format_tr_number(total_brut, 2)} {pb} KDV dahil alacak işlendi."
            if has_cari
            else ""
        )
        flash_success(
            f"{len(created_items)} stoğa '{tur_lbl}' maliyeti {basis_label} oranına göre dağıtıldı "
            f"(Toplam Net: {format_tr_number(total_net, 2)} {pb} / ${format_tr_number(total_usd, 2)}).{cari_note}"
        )

    return redirect(redirect_url)


# ============================================================================
# 1B. MERKEZİ STOK MALİYETLERİ & GİDER DÖKÜMÜ (DENETİM İZİ + RAPORLAMA)
# ============================================================================

@stok_bp.route("/maliyet-dokumu")
@stok_bp.route("/maliyetler")
def maliyetler_list():
    if not can_view_stock_cost():
        flash_warning("Stok maliyetleri ve gider dökümünü görüntüleme yetkiniz bulunmamaktadır.")
        return redirect(url_for("launchpad.index"))

    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "maliyet_turu": request.args.get("maliyet_turu", "").strip(),
        "tedarikci_cari_id": request.args.get("tedarikci_cari_id", "").strip(),
        "olusturan_id": request.args.get("olusturan_id", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    kalemler = services.list_maliyet_kalemleri(db, **filters)
    summary = services.get_maliyet_summary(kalemler)
    cost_documents, item_to_doc = services.build_cost_document_groups(kalemler)
    maliyet_cariler = services.list_cost_supplier_cariler(db)
    kullanicilar = services.list_maliyet_kullanicilar(db)

    can_add_cost = can_edit_stock_cost()
    extra_maliyet_turleri = [item for item in MALIYET_TURLERI if item[0] != "ALIS"]
    kdv_oranlari = services.list_active_kdv_oranlari(db) if can_add_cost else []
    quick_cost_lots = _build_quick_cost_lots_payload(db) if can_add_cost else []

    auto_edit_doc = None
    raw_edit_doc = request.args.get("edit_doc", "").strip()
    if can_add_cost and raw_edit_doc.isdigit():
        edit_doc_id = int(raw_edit_doc)
        if edit_doc_id in item_to_doc:
            auto_edit_doc = item_to_doc[edit_doc_id]["modal_data"]
        else:
            doc_items = services.resolve_cost_document_items(
                db, edit_doc_id, firma_id=get_active_firma_id()
            )
            if doc_items and doc_items[0].maliyet_turu != "ALIS":
                docs_tmp, _ = services.build_cost_document_groups(doc_items)
                if docs_tmp:
                    auto_edit_doc = docs_tmp[0]["modal_data"]

    return render_template(
        "stok/maliyetler_list.html",
        kalemler=kalemler,
        cost_documents=cost_documents,
        item_to_doc=item_to_doc,
        auto_edit_doc=auto_edit_doc,
        summary=summary,
        filters=filters,
        tum_maliyet_turleri=MALIYET_TURLERI,
        maliyet_turleri=extra_maliyet_turleri,
        maliyet_cariler=maliyet_cariler,
        kullanicilar=kullanicilar,
        can_add_cost=can_add_cost,
        kdv_oranlari=kdv_oranlari,
        quick_cost_lots=quick_cost_lots,
        quick_cost_return_to="maliyetler",
        para_birimleri=PARA_BIRIMLERI,
        today_iso=date.today().isoformat(),
    )


@stok_bp.route("/maliyetler/export")
def maliyetler_export():
    if not can_view_stock_cost():
        flash_warning("Stok maliyetleri raporunu dışa aktarma yetkiniz bulunmamaktadır.")
        return redirect(url_for("launchpad.index"))

    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "maliyet_turu": request.args.get("maliyet_turu", "").strip(),
        "tedarikci_cari_id": request.args.get("tedarikci_cari_id", "").strip(),
        "olusturan_id": request.args.get("olusturan_id", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    kalemler = services.list_maliyet_kalemleri(db, **filters)
    summary = services.get_maliyet_summary(kalemler)

    cari_label = ""
    if filters["tedarikci_cari_id"].isdigit():
        c_obj = db.get(Cariler, int(filters["tedarikci_cari_id"]))
        cari_label = (
            c_obj.unvan
            if (c_obj and verify_record_company(c_obj))
            else filters["tedarikci_cari_id"]
        )
    user_label = ""
    if filters["olusturan_id"].isdigit():
        u_obj = db.get(Kullanicilar, int(filters["olusturan_id"]))
        user_label = u_obj.ad_soyad if u_obj else filters["olusturan_id"]
    tur_label = MALIYET_TURU_ETIKETLERI.get(filters["maliyet_turu"].upper(), filters["maliyet_turu"])

    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Maliyet Türü", tur_label),
            ("Tedarikçi (Cari)", cari_label),
            ("Kaydeden", user_label),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    columns = [
        ReportColumn("Tarih", align="center", weight=8),
        ReportColumn("Stok Kodu", align="left", weight=10),
        ReportColumn("Taş Cinsi", align="left", weight=11),
        ReportColumn("Maliyet Türü", align="left", weight=12),
        ReportColumn("Fatura / Belge No", align="left", weight=10),
        ReportColumn("Açıklama", align="left", weight=15),
        ReportColumn("Tedarikçi (Cari)", align="left", weight=14),
        ReportColumn("Orijinal Tutar", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
        ReportColumn("Döviz", align="center", weight=5),
        ReportColumn("KDV (%)", align="right", num_format="#,##0", pdf_decimals=0, weight=5),
        ReportColumn("Net Tutar", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
        ReportColumn("Kur", align="right", num_format="#,##0.0000", pdf_decimals=4, weight=7),
        ReportColumn("Net Maliyet (USD)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Kaydeden", align="left", weight=10),
    ]

    rows: list[list[object]] = []
    for mk in kalemler:
        lot = mk.stok_lot
        stok_code = lot.display_code if lot else "-"
        cins = (lot.cinsi or (lot.urun.urun_adi if lot.urun else "-")) if lot else "-"
        ted_ad = mk.tedarikci_cari.unvan if mk.tedarikci_cari else "-"
        kaydeden = mk.olusturan.ad_soyad if mk.olusturan else "Sistem"
        rows.append(
            [
                format_tr_date(mk.islem_tarihi),
                stok_code,
                cins,
                mk.tur_etiketi,
                mk.belge_no or "-",
                mk.aciklama or "-",
                ted_ad,
                Decimal(mk.tutar or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                mk.para_birimi,
                Decimal(mk.kdv_orani or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                mk.effective_net_tutar,
                Decimal(mk.kur_degeri or Decimal("1.0000")),
                Decimal(mk.usd_karsiligi or Decimal("0.00")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                ),
                kaydeden,
            ]
        )

    totals_rows: list[list[object]] = [
        [
            "GENEL TOPLAM",
            f"{summary['toplam_kayit']} Kayıt",
            f"Alış: {format_tr_number(summary['alis_usd'], 2)} USD",
            f"Ek Maliyet: {format_tr_number(summary['ek_maliyet_usd'], 2)} USD",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            summary["toplam_net_usd"],
            "",
        ]
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="stok_maliyetleri_gider_dokumu",
        title="STOK MALİYETLERİ & GİDER DÖKÜMÜ",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@stok_bp.route("/maliyetler/<int:maliyet_id>/sil", methods=["POST"])
def maliyet_delete_from_list(maliyet_id: int):
    if not can_view_stock_cost() or not can_edit_stock_cost():
        flash_warning("Maliyet kalemi silme yetkiniz bulunmamaktadır.")
        return redirect(url_for("launchpad.index"))

    db = get_db()
    redirect_params = {
        k: v
        for k, v in (
            ("q", request.form.get("return_q", "").strip()),
            ("maliyet_turu", request.form.get("return_maliyet_turu", "").strip()),
            ("tedarikci_cari_id", request.form.get("return_tedarikci_cari_id", "").strip()),
            ("olusturan_id", request.form.get("return_olusturan_id", "").strip()),
            ("baslangic", request.form.get("return_baslangic", "").strip()),
            ("bitis", request.form.get("return_bitis", "").strip()),
        )
        if v
    }

    item = db.get(StokMaliyetKalemleri, maliyet_id)
    if item is None:
        flash_error("Maliyet kalemi bulunamadı.")
        return redirect(url_for("stok.maliyetler_list", **redirect_params))

    lot = db.get(StokLotlari, item.stok_lot_id)
    if lot is None or not verify_record_company(lot):
        flash_error("Maliyet kalemi aktif firmaya ait değil.")
        return redirect(url_for("stok.maliyetler_list", **redirect_params))

    ok, msg = services.delete_stok_maliyet_kalemi(db, lot, maliyet_id)
    if ok:
        flash_success(msg)
    else:
        flash_error(msg)
    return redirect(url_for("stok.maliyetler_list", **redirect_params))


def _extract_maliyet_return_params() -> dict[str, str]:
    return {
        k: v
        for k, v in (
            ("q", request.form.get("return_q", "").strip()),
            ("maliyet_turu", request.form.get("return_maliyet_turu", "").strip()),
            ("tedarikci_cari_id", request.form.get("return_tedarikci_cari_id", "").strip()),
            ("olusturan_id", request.form.get("return_olusturan_id", "").strip()),
            ("baslangic", request.form.get("return_baslangic", "").strip()),
            ("bitis", request.form.get("return_bitis", "").strip()),
        )
        if v
    }


@stok_bp.route("/maliyet-dokumu/belge/<int:maliyet_id>/duzenle", methods=["POST"])
@stok_bp.route("/maliyetler/belge/<int:maliyet_id>/duzenle", methods=["POST"])
def maliyet_belge_edit(maliyet_id: int):
    if not can_view_stock_cost() or not can_edit_stock_cost():
        flash_warning("Maliyet belgesi düzenleme yetkiniz bulunmamaktadır.")
        return redirect(url_for("launchpad.index"))

    db = get_db()
    user = get_current_user()
    redirect_params = _extract_maliyet_return_params()

    updated_items, errors = services.update_cost_document(
        db,
        maliyet_id,
        request.form.to_dict(),
        firma_id=get_active_firma_id(),
        user_id=user.id if user is not None else None,
    )
    if errors or not updated_items:
        for err in errors or ["Maliyet belgesi güncellenemedi."]:
            flash_error(err)
    else:
        rep = updated_items[0]
        label = rep.belge_no or f"#{rep.id}"
        flash_success(
            f"'{label}' maliyet belgesi güncellendi ve {len(updated_items)} lota kuruş farkı olmadan yeniden dağıtıldı."
        )
    return redirect(url_for("stok.maliyetler_list", **redirect_params))


@stok_bp.route("/maliyet-dokumu/belge/<int:maliyet_id>/sil", methods=["POST"])
@stok_bp.route("/maliyetler/belge/<int:maliyet_id>/sil", methods=["POST"])
def maliyet_belge_delete(maliyet_id: int):
    if not can_view_stock_cost() or not can_edit_stock_cost():
        flash_warning("Maliyet belgesi silme yetkiniz bulunmamaktadır.")
        return redirect(url_for("launchpad.index"))

    db = get_db()
    redirect_params = _extract_maliyet_return_params()
    gerekce = request.form.get("gerekce", "").strip()

    ok, msg = services.delete_cost_document(
        db,
        maliyet_id,
        gerekce,
        firma_id=get_active_firma_id(),
    )
    if ok:
        flash_success(msg)
    else:
        flash_error(msg)
    return redirect(url_for("stok.maliyetler_list", **redirect_params))


@stok_bp.route("/lotlar/export")
@require_permission("stok", "okuma")
def lotlar_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "kategori": request.args.get("kategori", "").strip(),
        "tas_cinsi_id": request.args.get("tas_cinsi_id", "").strip(),
        "depo_id": request.args.get("depo_id", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "fatura_durumu": request.args.get("fatura_durumu", "").strip(),
    }
    lotlar = services.list_lotlar(db, **filters)

    # Filtre özetinde ID yerine okunabilir adları göster
    tas_label = ""
    if filters["tas_cinsi_id"].isdigit():
        tc = db.get(TasCinsleri, int(filters["tas_cinsi_id"]))
        tas_label = tc.ad if (tc and verify_record_company(tc)) else filters["tas_cinsi_id"]
    depo_label = ""
    if filters["depo_id"].isdigit():
        dp = db.get(Depolar, int(filters["depo_id"]))
        depo_label = (
            f"{dp.depo_kodu} - {dp.depo_adi}"
            if (dp and verify_record_company(dp))
            else filters["depo_id"]
        )
    fatura_label = (
        "FATURA BEKLİYOR"
        if filters["fatura_durumu"].lower() == "fatura_bekliyor"
        else filters["fatura_durumu"]
    )
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Kategori", filters["kategori"]),
            ("Taş Cinsi", tas_label),
            ("Depo", depo_label),
            ("Durum", filters["durum"]),
            ("Fatura Durumu", fatura_label),
        ]
    )

    is_pdf = fmt == "pdf"
    show_cost = can_view_stock_cost()
    cost_columns = (
        [
            ReportColumn("Birim Fiyat", align="right", num_format="#,##0.00", pdf_decimals=2, weight=8),
            ReportColumn("Toplam Değer", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
            ReportColumn("Döviz", align="center", weight=5),
        ]
        if show_cost
        else []
    )
    if is_pdf:
        columns = [
            ReportColumn("Stok Kodu", align="left", weight=11),
            ReportColumn("Bandıl / Ref", align="left", weight=9),
            ReportColumn("Kategori", align="center", weight=7),
            ReportColumn("Taş Cinsi & Özellik", align="left", weight=14),
            ReportColumn("Depo", align="left", weight=11),
            ReportColumn("Ölçü (cm)", align="center", weight=9),
            ReportColumn("Adet", align="right", num_format="#,##0", weight=5),
            ReportColumn("Miktar", align="right", num_format="#,##0.000", pdf_decimals=3, weight=8),
            ReportColumn("Birim", align="center", weight=5),
            ReportColumn("Ağırlık (kg)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=8),
            *cost_columns,
            ReportColumn("Durum", align="center", weight=8),
        ]
    else:
        columns = [
            ReportColumn("Stok Kodu", align="left", weight=11),
            ReportColumn("Bandıl / Ref", align="left", weight=9),
            ReportColumn("Kategori", align="center", weight=7),
            ReportColumn("Taş Cinsi & Özellik", align="left", weight=14),
            ReportColumn("Depo", align="left", weight=11),
            ReportColumn(
                "Uzunluk",
                align="right",
                num_format="General",
                pdf_decimals=2,
                weight=6,
                min_excel_width=10,
            ),
            ReportColumn(
                "Yükseklik",
                align="right",
                num_format="General",
                pdf_decimals=2,
                weight=6,
                min_excel_width=10,
            ),
            ReportColumn(
                "Kalınlık",
                align="right",
                num_format="General",
                pdf_decimals=2,
                weight=6,
                min_excel_width=10,
            ),
            ReportColumn("Adet", align="right", num_format="#,##0", weight=5),
            ReportColumn("Miktar", align="right", num_format="#,##0.000", pdf_decimals=3, weight=8),
            ReportColumn("Birim", align="center", weight=5),
            ReportColumn("Ağırlık (kg)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=8),
            *cost_columns,
            ReportColumn("Durum", align="center", weight=8),
        ]

    qty_quant = Decimal("0.001")
    total_adet = 0
    total_m2 = Decimal("0.000")
    total_m3 = Decimal("0.000")
    total_ton = Decimal("0.000")
    total_kg = Decimal("0.00")
    value_by_currency: dict[str, Decimal] = {}

    rows = []
    for lot in lotlar:
        primary_code = lot.display_code
        ref_parts = []
        if lot.bundle_no:
            ref_parts.append(f"BND:{lot.bundle_no}")
        if lot.blok_no and lot.blok_no != primary_code and not primary_code.startswith(f"{lot.blok_no}-"):
            ref_parts.append(f"BLK:{lot.blok_no}")
        if lot.kasa_no and lot.kasa_no != primary_code:
            ref_parts.append(f"KASA:{lot.kasa_no}")
        ref_str = " / ".join(ref_parts) or "-"

        kat = lot.kategori or (lot.urun.kategori if lot.urun else "-")
        cins = lot.cinsi or (lot.urun.urun_adi if lot.urun else "-")
        yuzey = lot.yuzey_islemi or (lot.urun.yuzey_islemi if lot.urun else "") or ""
        cins_label = f"{cins} ({yuzey})" if yuzey else cins

        depo_str = f"{lot.depo.depo_kodu} - {lot.depo.depo_adi}" if lot.depo else "-"

        uzunluk_dec = Decimal(lot.boy_cm) if lot.boy_cm is not None else None
        yukseklik_src = (
            lot.yukseklik_cm
            if lot.yukseklik_cm is not None
            else (lot.en_cm if lot.kalinlik_cm is not None else None)
        )
        yukseklik_dec = Decimal(yukseklik_src) if yukseklik_src is not None else None
        kalinlik_src = (
            lot.kalinlik_cm
            if lot.kalinlik_cm is not None
            else (lot.en_cm if lot.yukseklik_cm is not None else None)
        )
        kalinlik_dec = Decimal(kalinlik_src) if kalinlik_src is not None else None

        if uzunluk_dec is not None or yukseklik_dec is not None or kalinlik_dec is not None:
            d1 = format_tr_number(uzunluk_dec, 0) if uzunluk_dec is not None else "-"
            d2 = format_tr_number(yukseklik_dec, 0) if yukseklik_dec is not None else "-"
            d3 = (
                format_tr_number(kalinlik_dec, 1 if lot.kalinlik_cm is not None else 0)
                if kalinlik_dec is not None
                else "-"
            )
            olcu_str = f"{d1}x{d2}x{d3}"
        else:
            olcu_str = "-"

        birim = lot.urun.birim if lot.urun else ""
        miktar = (lot.mevcut_miktar or Decimal("0.000")).quantize(qty_quant, rounding=ROUND_HALF_UP)
        kg = (
            Decimal(lot.agirlik_kg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            if lot.agirlik_kg is not None
            else Decimal("0.00")
        )
        birim_fiyat = (lot.birim_maliyet or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        toplam_deger = lot.toplam_maliyet
        pb = (lot.para_birimi or "TRY").upper()
        lot_adet = int(lot.adet or 0)

        total_adet += lot_adet
        total_kg = (total_kg + kg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if birim == "m2":
            total_m2 = (total_m2 + miktar).quantize(qty_quant, rounding=ROUND_HALF_UP)
        elif birim == "m3":
            total_m3 = (total_m3 + miktar).quantize(qty_quant, rounding=ROUND_HALF_UP)
        elif birim == "ton":
            total_ton = (total_ton + miktar).quantize(qty_quant, rounding=ROUND_HALF_UP)
        value_by_currency[pb] = (
            value_by_currency.get(pb, Decimal("0.00")) + toplam_deger
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        def _excel_dim(val: Decimal | None) -> int | Decimal | str:
            if val is None:
                return ""
            return int(val) if val == val.to_integral_value() else val.normalize()

        dim_cells: list[object] = (
            [olcu_str]
            if is_pdf
            else [
                _excel_dim(uzunluk_dec),
                _excel_dim(yukseklik_dec),
                _excel_dim(kalinlik_dec),
            ]
        )

        cost_cells: list[object] = [birim_fiyat, toplam_deger, pb] if show_cost else []
        rows.append(
            [
                primary_code,
                ref_str,
                kat,
                cins_label,
                depo_str,
                *dim_cells,
                lot_adet,
                miktar,
                birim,
                kg if lot.agirlik_kg is not None else "",
                *cost_cells,
                lot.durum,
            ]
        )

    unit_parts = []
    if total_m2 > Decimal("0.000"):
        unit_parts.append(f"{format_tr_number(total_m2, 3)} m²")
    if total_m3 > Decimal("0.000"):
        unit_parts.append(f"{format_tr_number(total_m3, 3)} m³")
    if total_ton > Decimal("0.000"):
        unit_parts.append(f"{format_tr_number(total_ton, 3)} ton")
    unit_summary = " | ".join(unit_parts) if unit_parts else "0,000"

    dim_pad = [""] if is_pdf else ["", "", ""]
    totals_rows: list[list[object]] = []
    currencies = sorted(value_by_currency.keys())
    if not show_cost:
        totals_rows.append(
            [
                "GENEL TOPLAM",
                f"{len(lotlar)} Lot",
                "",
                f"Miktar Özeti: {unit_summary}",
                "",
                *dim_pad,
                total_adet,
                total_m2 if total_m2 > 0 else (total_m3 if total_m3 > 0 else total_ton),
                "m²" if total_m2 > 0 else ("m³" if total_m3 > 0 else ("ton" if total_ton > 0 else "")),
                total_kg,
                "",
            ]
        )
    elif len(currencies) <= 1:
        only_pb = currencies[0] if currencies else "TRY"
        only_val = value_by_currency.get(only_pb, Decimal("0.00"))
        totals_rows.append(
            [
                "GENEL TOPLAM",
                f"{len(lotlar)} Lot",
                "",
                f"Miktar Özeti: {unit_summary}",
                "",
                *dim_pad,
                total_adet,
                total_m2 if total_m2 > 0 else (total_m3 if total_m3 > 0 else total_ton),
                "m²" if total_m2 > 0 else ("m³" if total_m3 > 0 else ("ton" if total_ton > 0 else "")),
                total_kg,
                "",
                only_val,
                only_pb,
                "",
            ]
        )
    else:
        totals_rows.append(
            [
                "MİKTAR TOPLAMI",
                f"{len(lotlar)} Lot",
                "",
                f"m²: {format_tr_number(total_m2, 3)} | m³: {format_tr_number(total_m3, 3)} | ton: {format_tr_number(total_ton, 3)}",
                "",
                *dim_pad,
                total_adet,
                "",
                "",
                total_kg,
                "",
                "",
                "",
                "",
            ]
        )
        for pb in currencies:
            totals_rows.append(
                [
                    f"TOPLAM DEĞER ({pb})",
                    "",
                    "",
                    "",
                    "",
                    *dim_pad,
                    "",
                    "",
                    "",
                    "",
                    "",
                    value_by_currency[pb],
                    pb,
                    "",
                ]
            )

    return send_table_export(
        fmt=fmt,
        filename_prefix="stok_lot_listesi",
        title="STOK & LOT LİSTESİ RAPORU",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@stok_bp.route("/lotlar/yeni", methods=["GET", "POST"])
@require_permission("stok", "yazma")
def lot_create():
    db = get_db()
    depolar, ureticiler, tas_cinsleri, yuzey_islemleri = _load_structured_entry_options(db)

    if request.method == "POST":
        form_data = request.form.to_dict()
        kategori = tr_upper((form_data.get("kategori") or "BLOK").strip())
        groups = _extract_group_rows(kategori)

        created_lots, errors = services.create_structured_stock_entry(
            db, form_data, groups=groups
        )
        if not errors and created_lots:
            if len(created_lots) > 5:
                lot_codes = f"{created_lots[0].lot_no} .. {created_lots[-1].lot_no}"
            else:
                lot_codes = ", ".join(lot.lot_no for lot in created_lots)
            flash_success(f"{len(created_lots)} stok kaydı oluşturuldu: {lot_codes}")
            return redirect(url_for("stok.lotlar_list"))

        for err in errors:
            flash_error(err)
        return render_template(
            "stok/lot_form.html",
            is_edit=False,
            lot=None,
            form_data=form_data,
            plaka_rows=groups if kategori == "PLAKA" else [],
            ebatli_rows=groups if kategori == "EBATLI" else [],
            depolar=depolar,
            ureticiler=ureticiler,
            tas_cinsleri=tas_cinsleri,
            yuzey_islemleri=yuzey_islemleri,
            stok_kategorileri=STOK_KATEGORILERI,
            alis_tipleri=ALIS_TIPLERI,
            fiyatlandirma_birimleri=FIYATLANDIRMA_BIRIMLERI,
            stok_kaynaklari=STOK_KAYNAKLARI,
            fatura_durumlari=FATURA_DURUMLARI,
            para_birimleri=PARA_BIRIMLERI,
            lot_durumlari=LOT_DURUMLARI,
            kdv_oranlari=services.list_active_kdv_oranlari(db),
            gtip_kodlari=list_active_gtip_kodlari(db),
        )

    initial_cat = tr_upper(request.args.get("kategori", "BLOK").strip())
    if initial_cat not in STOK_KATEGORILERI:
        initial_cat = "BLOK"

    default_data = {
        "kategori": initial_cat,
        "giris_tarihi": date.today().isoformat(),
        "alis_tipi": ALIS_TIPLERI[0],
        "para_birimi": "TRY",
        "fiyatlandirma_birimi": "TON",
        "kaynak": "SATIN ALMA",
        "fatura_durumu": FATURA_DURUMLARI[0],
        "alis_fiyati": "",
    }
    return render_template(
        "stok/lot_form.html",
        is_edit=False,
        lot=None,
        form_data=default_data,
        plaka_rows=[],
        ebatli_rows=[],
        depolar=depolar,
        ureticiler=ureticiler,
        tas_cinsleri=tas_cinsleri,
        yuzey_islemleri=yuzey_islemleri,
        stok_kategorileri=STOK_KATEGORILERI,
        alis_tipleri=ALIS_TIPLERI,
        fiyatlandirma_birimleri=FIYATLANDIRMA_BIRIMLERI,
        stok_kaynaklari=STOK_KAYNAKLARI,
        fatura_durumlari=FATURA_DURUMLARI,
        para_birimleri=PARA_BIRIMLERI,
        lot_durumlari=LOT_DURUMLARI,
        kdv_oranlari=services.list_active_kdv_oranlari(db),
        gtip_kodlari=list_active_gtip_kodlari(db),
    )


@stok_bp.route("/lotlar/<int:lot_id>/duzenle", methods=["GET", "POST"])
@require_permission("stok", "yazma")
def lot_edit(lot_id: int):
    db = get_db()
    lot = db.get(StokLotlari, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)

    depolar, ureticiler, tas_cinsleri, yuzey_islemleri = _load_structured_entry_options(db)

    if request.method == "POST":
        form_data = request.form.to_dict()
        # Ürün kartı arka planda korunduğu için düzenleme ekranında mevcut urun_id'yi koru
        form_data.setdefault("urun_id", str(lot.urun_id))
        updated, errors = services.validate_and_save_lot(db, form_data, instance=lot)
        if not errors and updated is not None:
            flash_success(f"'{updated.lot_no}' stok lotu güncellendi.")
            return redirect(url_for("stok.lotlar_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "stok/lot_form.html",
            is_edit=True,
            lot=lot,
            form_data=form_data,
            depolar=depolar,
            ureticiler=ureticiler,
            tas_cinsleri=tas_cinsleri,
            yuzey_islemleri=yuzey_islemleri,
            alis_tipleri=ALIS_TIPLERI,
            fatura_durumlari=FATURA_DURUMLARI,
            para_birimleri=PARA_BIRIMLERI,
            lot_durumlari=LOT_DURUMLARI,
            gtip_kodlari=list_active_gtip_kodlari(db),
        )

    form_data = {
        "lot_no": lot.lot_no,
        "urun_id": str(lot.urun_id),
        "depo_id": str(lot.depo_id),
        "tedarikci_id": str(lot.tedarikci_id) if lot.tedarikci_id else "",
        "cinsi": lot.cinsi or (lot.urun.urun_adi if lot.urun else ""),
        "yuzey_islemi": lot.yuzey_islemi or (lot.urun.yuzey_islemi if lot.urun else "") or "",
        "mense": lot.mense or "",
        "blok_no": lot.blok_no or "",
        "kasa_no": lot.kasa_no or "",
        "plaka_baslangic_no": lot.plaka_baslangic_no or "",
        "seleksiyon": lot.seleksiyon or "",
        "gtip_kodu": lot.gtip_kodu or "",
        "alis_tipi": lot.alis_tipi or "",
        "en_cm": lot.en_cm,
        "boy_cm": lot.boy_cm,
        "yukseklik_cm": lot.yukseklik_cm,
        "kalinlik_cm": lot.kalinlik_cm,
        "adet": str(lot.adet),
        "mevcut_miktar": lot.mevcut_miktar,
        "birim_maliyet": lot.birim_maliyet,
        "para_birimi": lot.para_birimi,
        "fatura_durumu": lot.fatura_durumu or "",
        "fatura_no": lot.fatura_no or "",
        "fatura_tarihi": lot.fatura_tarihi.isoformat() if lot.fatura_tarihi else "",
        "nakliye_dahil": lot.nakliye_dahil,
        "kdv_dahil": lot.kdv_dahil,
        "fatura_islendi": lot.fatura_islendi,
        "durum": lot.durum,
        "notlar": lot.notlar or "",
    }
    return render_template(
        "stok/lot_form.html",
        is_edit=True,
        lot=lot,
        form_data=form_data,
        depolar=depolar,
        ureticiler=ureticiler,
        tas_cinsleri=tas_cinsleri,
        yuzey_islemleri=yuzey_islemleri,
        alis_tipleri=ALIS_TIPLERI,
        fatura_durumlari=FATURA_DURUMLARI,
        para_birimleri=PARA_BIRIMLERI,
        lot_durumlari=LOT_DURUMLARI,
        gtip_kodlari=list_active_gtip_kodlari(db),
    )


@stok_bp.route("/lot/<int:lot_id>")
@require_permission("stok", "okuma")
def lot_detail(lot_id: int):
    db = get_db()
    lot = services.get_lot_detail_by_id(db, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)

    can_see_cost = can_view_stock_cost()
    can_delete = can_delete_stock()
    delete_blockers = services.check_lot_delete_blockers(db, lot) if can_delete else []
    landed = services.calculate_lot_landed_cost(db, lot) if can_see_cost else None
    timeline = services.build_lot_lifecycle_timeline(db, lot, include_costs=can_see_cost)
    siblings = services.list_sibling_lots_for_lineage(db, lot)

    extra_maliyet_turleri = [item for item in MALIYET_TURLERI if item[0] != "ALIS"]
    kdv_oranlari = services.list_active_kdv_oranlari(db) if can_see_cost else []
    maliyet_cariler = services.list_cost_supplier_cariler(db) if can_see_cost else []
    return render_template(
        "stok/lot_detail.html",
        lot=lot,
        can_see_cost=can_see_cost,
        can_delete=can_delete,
        delete_blockers=delete_blockers,
        landed=landed,
        timeline=timeline,
        siblings=siblings,
        maliyet_turleri=extra_maliyet_turleri,
        fire_gerekceleri=FIRE_GEREKCELERI,
        kdv_oranlari=kdv_oranlari,
        maliyet_cariler=maliyet_cariler,
        para_birimleri=PARA_BIRIMLERI,
        today_iso=date.today().isoformat(),
        open_fire=request.args.get("open_fire") == "1",
    )


@stok_bp.route("/lot/<int:lot_id>/etiket")
@require_permission("stok", "okuma")
def lot_etiket(lot_id: int):
    """Kasa / Plaka / Bandıl etiketi (yazıcı dostu, TR/EN)."""
    db = get_db()
    lot = services.get_lot_detail_by_id(db, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)
    lang = "en" if (request.args.get("lang") or "tr").strip().lower() == "en" else "tr"
    kopya = request.args.get("kopya", default=1, type=int) or 1
    kopya = max(1, min(kopya, 50))
    dara_giris = (request.args.get("dara_kg") or "").strip()
    dara_kg = None
    if dara_giris:
        try:
            dara_kg = parse_decimal(dara_giris, decimals=2, allow_negative=False)
        except ValueError:
            flash_warning("Dara değeri geçersiz; brüt ağırlık net ağırlığa eşit alındı.")
            dara_giris = ""
    firma = get_active_firma()
    return render_template(
        "stok/lot_etiket.html",
        lot=lot,
        etiket=services.build_lot_label_data(lot, dara_kg=dara_kg),
        lang=lang,
        kopya=kopya,
        dara_giris=dara_giris,
        firma_unvan=firma.unvan if firma is not None else "",
        today=date.today(),
    )


@stok_bp.route("/lot/<int:lot_id>/fire", methods=["POST"])
@require_permission("stok", "yazma")
def lot_fire_deduct(lot_id: int):
    """Stok/lot kartından gerekçeli fire / kırık / sayım farkı düşümü yapar."""
    db = get_db()
    lot = db.get(StokLotlari, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)

    hareket, errors = services.deduct_stock_fire(db, lot, request.form.to_dict())
    if errors or hareket is None:
        for err in errors:
            flash_error(err)
    else:
        birim = lot.urun.birim if lot.urun else ""
        flash_success(
            f"{lot.display_code} için {format_tr_number(hareket.miktar, 3)} {birim} fire düşümü işlendi "
            f"(Kalan: {format_tr_number(lot.mevcut_miktar, 3)} {birim})."
        )
    return redirect(url_for("stok.lot_detail", lot_id=lot.id))


@stok_bp.route("/lot/<int:lot_id>/maliyet-ekle", methods=["POST"])
@require_permission("stok", "okuma")
def lot_add_cost(lot_id: int):
    if not can_edit_stock_cost():
        return (
            render_template(
                "403.html",
                required_module="stok_maliyet",
                required_action="yazma",
            ),
            403,
        )

    db = get_db()
    lot = db.get(StokLotlari, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)

    user = get_current_user()
    item, errors = services.add_stok_maliyet_kalemi(
        db,
        lot,
        request.form.to_dict(),
        user_id=user.id if user is not None else None,
    )
    if errors or item is None:
        for err in errors:
            flash_error(err)
    else:
        cari_note = ""
        if item.cari_hareket_id is not None:
            cari_note = (
                f" Tedarikçi carisine {format_tr_number(item.effective_brut_tutar, 2)} "
                f"{item.para_birimi} KDV dahil alacak işlendi."
            )
        flash_success(
            f"'{item.tur_etiketi}' maliyeti eklendi (Net: {format_tr_number(item.effective_net_tutar, 2)} "
            f"{item.para_birimi} / ${format_tr_number(item.usd_karsiligi, 2)}).{cari_note}"
        )
    return redirect(url_for("stok.lot_detail", lot_id=lot.id))


@stok_bp.route("/lot/<int:lot_id>/maliyet/<int:maliyet_id>/guncelle", methods=["POST"])
@require_permission("stok", "okuma")
def lot_update_cost(lot_id: int, maliyet_id: int):
    if not can_edit_stock_cost():
        return (
            render_template(
                "403.html",
                required_module="stok_maliyet",
                required_action="yazma",
            ),
            403,
        )

    db = get_db()
    lot = db.get(StokLotlari, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)

    user = get_current_user()
    item, errors = services.update_stok_maliyet_kalemi(
        db,
        lot,
        maliyet_id,
        request.form.to_dict(),
        user_id=user.id if user is not None else None,
    )
    if errors or item is None:
        for err in errors:
            flash_error(err)
    else:
        flash_success(
            f"'{item.tur_etiketi}' maliyet kalemi güncellendi (Net: {format_tr_number(item.effective_net_tutar, 2)} "
            f"{item.para_birimi} / ${format_tr_number(item.usd_karsiligi, 2)})."
        )
    return redirect(url_for("stok.lot_detail", lot_id=lot.id))


@stok_bp.route("/lot/<int:lot_id>/maliyet/<int:maliyet_id>/sil", methods=["POST"])
@require_permission("stok", "okuma")
def lot_delete_cost(lot_id: int, maliyet_id: int):
    if not can_edit_stock_cost():
        return (
            render_template(
                "403.html",
                required_module="stok_maliyet",
                required_action="yazma",
            ),
            403,
        )

    db = get_db()
    lot = db.get(StokLotlari, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)

    ok, msg = services.delete_stok_maliyet_kalemi(db, lot, maliyet_id)
    if ok:
        flash_success(msg)
    else:
        flash_error(msg)
    return redirect(url_for("stok.lot_detail", lot_id=lot.id))


@stok_bp.route("/lot/<int:lot_id>/sil", methods=["POST"])
@require_permission("stok", "okuma")
def lot_delete_single(lot_id: int):
    """Tekil stok kaydını zorunlu gerekçe ve denetim iziyle siler (yalnızca yetkili roller)."""
    if not can_delete_stock():
        return (
            render_template(
                "403.html",
                required_module="sistem_yonetimi",
                required_action="silme",
            ),
            403,
        )

    db = get_db()
    lot = db.get(StokLotlari, lot_id)
    if lot is None or not verify_record_company(lot):
        abort(404)

    gerekce = request.form.get("gerekce", "")
    deleted_codes, errors = services.delete_stock_lots(
        db,
        [lot.id],
        gerekce,
        firma_id=get_active_firma_id(),
    )
    if errors or not deleted_codes:
        for err in errors:
            flash_error(err)
        return redirect(url_for("stok.lot_detail", lot_id=lot.id))

    flash_success(
        f"'{deleted_codes[0]}' stok kaydı (ve bağlı maliyet/cari etkileri) denetim kaydı oluşturularak silindi."
    )
    return redirect(url_for("stok.lotlar_list"))


@stok_bp.route("/lotlar/toplu-sil", methods=["POST"])
@require_permission("stok", "okuma")
def lotlar_bulk_delete():
    """Seçili birden fazla stok kaydını zorunlu gerekçe ve denetim iziyle tek transaction'da siler."""
    if not can_delete_stock():
        return (
            render_template(
                "403.html",
                required_module="sistem_yonetimi",
                required_action="silme",
            ),
            403,
        )

    db = get_db()
    raw_ids: list[str] = []
    for key in ("lot_ids", "lot_ids[]"):
        for val in request.form.getlist(key):
            for part in str(val).split(","):
                cleaned = part.strip()
                if cleaned:
                    raw_ids.append(cleaned)
    lot_ids = [int(x) for x in raw_ids if x.isdigit()]
    gerekce = request.form.get("gerekce", "")

    redirect_params = {
        k: v
        for k, v in (
            ("q", request.form.get("return_q", "").strip()),
            ("kategori", request.form.get("return_kategori", "").strip()),
            ("tas_cinsi_id", request.form.get("return_tas_cinsi_id", "").strip()),
            ("depo_id", request.form.get("return_depo_id", "").strip()),
            ("durum", request.form.get("return_durum", "").strip()),
            ("fatura_durumu", request.form.get("return_fatura_durumu", "").strip()),
        )
        if v
    }
    back_url = url_for("stok.lotlar_list", **redirect_params)

    deleted_codes, errors = services.delete_stock_lots(
        db,
        lot_ids,
        gerekce,
        firma_id=get_active_firma_id(),
    )
    if errors or not deleted_codes:
        for err in errors[:6]:
            flash_error(err)
        if len(errors) > 6:
            flash_warning(f"...ve {len(errors) - 6} ek engelleme daha bulundu. Hiçbir stok silinmedi.")
        return redirect(back_url)

    span = deleted_codes[0] if len(deleted_codes) == 1 else f"{deleted_codes[0]} .. {deleted_codes[-1]}"
    flash_success(
        f"{len(deleted_codes)} adet stok kaydı ({span}) denetim izi oluşturularak silindi."
    )
    return redirect(back_url)


@stok_bp.route("/api/usd-kur")
@require_permission("stok", "okuma")
def api_usd_kur():
    """Maliyet ekleme modalı için seçili tarih ve dövize göre USD çevrim kuru JSON servisi."""
    db = get_db()
    tarih_raw = request.args.get("tarih", "").strip()
    pb = request.args.get("para_birimi", "USD").strip().upper()
    try:
        target = date.fromisoformat(tarih_raw) if tarih_raw else date.today()
    except ValueError:
        target = date.today()

    try:
        rate, rate_date = get_usd_conversion_rate(db, target, pb)
    except (KurBulunamadiError, ValueError) as exc:
        return jsonify({"hata": str(exc)}), 404
    mode = "divide" if pb == "TRY" else ("multiply" if pb == "EUR" else "identity")
    return jsonify(
        {
            "para_birimi": pb,
            "kur": format_rate(rate),
            "kur_raw": str(rate),
            "kur_tarihi": format_tr_date(rate_date) if rate_date else "",
            "mode": mode,
        }
    )


# ============================================================================
# 2. STOK HAREKETLERİ & TRANSFER / FASON GÖNDERİM
# ============================================================================

@stok_bp.route("/hareketler")
@require_permission("stok", "okuma")
def hareketler_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "hareket_tipi": request.args.get("hareket_tipi", "").strip(),
        "depo_id": request.args.get("depo_id", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    hareketler = services.list_hareketler(db, **filters)
    depolar = services.list_depolar(db)

    return render_template(
        "stok/hareketler_list.html",
        hareketler=hareketler,
        filters=filters,
        hareket_tipleri=HAREKET_TIPLERI,
        depolar=depolar,
    )


@stok_bp.route("/hareketler/export")
@require_permission("stok", "okuma")
def hareketler_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "hareket_tipi": request.args.get("hareket_tipi", "").strip(),
        "depo_id": request.args.get("depo_id", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    hareketler = services.list_hareketler(db, **filters)

    depo_label = ""
    if filters["depo_id"].isdigit():
        dp = db.get(Depolar, int(filters["depo_id"]))
        depo_label = (
            f"{dp.depo_kodu} - {dp.depo_adi}"
            if (dp and verify_record_company(dp))
            else filters["depo_id"]
        )
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Hareket Tipi", filters["hareket_tipi"]),
            ("Depo", depo_label),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    show_cost = can_view_stock_cost()
    cost_columns = (
        [
            ReportColumn("Birim Fiyat", align="right", num_format="#,##0.00", pdf_decimals=2, weight=8),
            ReportColumn("Tutar", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
            ReportColumn("Döviz", align="center", weight=5),
        ]
        if show_cost
        else []
    )
    columns = [
        ReportColumn("Tarih", align="center", weight=8),
        ReportColumn("Sevkiyat / Ref No", align="left", weight=11),
        ReportColumn("Hareket Tipi", align="left", weight=11),
        ReportColumn("Stok Kodu", align="left", weight=10),
        ReportColumn("Ürün", align="left", weight=14),
        ReportColumn("Kaynak Depo", align="left", weight=11),
        ReportColumn("Hedef Depo", align="left", weight=11),
        ReportColumn("Miktar", align="right", num_format="#,##0.000", pdf_decimals=3, weight=8),
        ReportColumn("Birim", align="center", weight=5),
        *cost_columns,
        ReportColumn("Açıklama", align="left", weight=13),
    ]

    qty_quant = Decimal("0.001")
    qty_by_unit: dict[str, Decimal] = {}
    val_by_pb: dict[str, Decimal] = {}
    rows = []
    for h in hareketler:
        birim = h.urun.birim if h.urun else ""
        pb = (h.lot.para_birimi if h.lot else "TRY").upper()
        miktar = (h.miktar or Decimal("0.000")).quantize(qty_quant, rounding=ROUND_HALF_UP)
        tutar = h.toplam_tutar
        qty_by_unit[birim] = (qty_by_unit.get(birim, Decimal("0.000")) + miktar).quantize(
            qty_quant, rounding=ROUND_HALF_UP
        )
        val_by_pb[pb] = (val_by_pb.get(pb, Decimal("0.00")) + tutar).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        cost_cells: list[object] = [h.birim_fiyat, tutar, pb] if show_cost else []
        rows.append(
            [
                h.tarih,
                h.belge_no or "-",
                h.hareket_tipi,
                h.lot.display_code if h.lot else "-",
                f"{h.urun.urun_kodu} - {h.urun.urun_adi}" if h.urun else "-",
                f"{h.kaynak_depo.depo_kodu} - {h.kaynak_depo.depo_adi}" if h.kaynak_depo else "-",
                f"{h.hedef_depo.depo_kodu} - {h.hedef_depo.depo_adi}" if h.hedef_depo else "-",
                miktar,
                birim,
                *cost_cells,
                h.aciklama or "-",
            ]
        )

    unit_txt = " | ".join(
        f"{format_tr_number(q_val, 3)} {u}" for u, q_val in sorted(qty_by_unit.items()) if u
    )
    totals_rows: list[list[object]] = []
    pbs = sorted(val_by_pb.keys())
    if not show_cost:
        totals_rows.append(
            [
                "TOPLAM",
                "",
                f"{len(hareketler)} Hareket",
                "",
                unit_txt,
                "",
                "",
                "",
                "",
                "",
            ]
        )
    elif len(pbs) <= 1:
        pb = pbs[0] if pbs else "TRY"
        totals_rows.append(
            [
                "TOPLAM",
                "",
                f"{len(hareketler)} Hareket",
                "",
                unit_txt,
                "",
                "",
                "",
                "",
                "",
                val_by_pb.get(pb, Decimal("0.00")),
                pb,
                "",
            ]
        )
    else:
        for pb in pbs:
            totals_rows.append(
                [
                    f"TOPLAM ({pb})",
                    "",
                    f"{len(hareketler)} Hareket" if pb == pbs[0] else "",
                    "",
                    unit_txt if pb == pbs[0] else "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    val_by_pb[pb],
                    pb,
                    "",
                ]
            )

    return send_table_export(
        fmt=fmt,
        filename_prefix="stok_hareketleri",
        title="STOK HAREKET GEÇMİŞİ RAPORU",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


def _parse_bulk_movement_items() -> list[dict[str, str]]:
    """POST formundan çok kalemli stok hareket satırlarını çıkarır (JSON veya dizi alanları)."""
    raw_json = (request.form.get("items_json") or "").strip()
    if raw_json:
        try:
            parsed = json.loads(raw_json)
        except (ValueError, TypeError):
            parsed = []
        if isinstance(parsed, list):
            out: list[dict[str, str]] = []
            for entry in parsed:
                if not isinstance(entry, dict):
                    continue
                lid = str(entry.get("lot_id") or "").strip()
                if not lid:
                    continue
                out.append(
                    {
                        "lot_id": lid,
                        "miktar": str(entry.get("miktar") or "").strip(),
                        "transfer_adet": str(entry.get("transfer_adet") or "").strip(),
                        "birim_fiyat": str(entry.get("birim_fiyat") or "").strip(),
                    }
                )
            return out

    lot_ids = request.form.getlist("item_lot_id[]")
    miktarlar = request.form.getlist("item_miktar[]")
    adetler = request.form.getlist("item_transfer_adet[]")
    fiyatlar = request.form.getlist("item_birim_fiyat[]")
    rows: list[dict[str, str]] = []
    for i, lid in enumerate(lot_ids):
        lid_clean = lid.strip()
        if not lid_clean:
            continue
        rows.append(
            {
                "lot_id": lid_clean,
                "miktar": miktarlar[i].strip() if i < len(miktarlar) else "",
                "transfer_adet": adetler[i].strip() if i < len(adetler) else "",
                "birim_fiyat": fiyatlar[i].strip() if i < len(fiyatlar) else "",
            }
        )
    return rows


def _build_movement_lot_pool(
    lotlar: list[StokLotlari],
    *,
    include_cost: bool = True,
) -> list[dict[str, object]]:
    pool: list[dict[str, object]] = []
    for lot in lotlar:
        kat = (lot.kategori or (lot.urun.kategori if lot.urun else "")).upper()
        cins = lot.cinsi or (lot.urun.urun_adi if lot.urun else "-")
        yuzey = lot.yuzey_islemi or (lot.urun.yuzey_islemi if lot.urun else "") or ""
        birim = lot.urun.birim if lot.urun else ""

        if lot.boy_cm or lot.yukseklik_cm or lot.kalinlik_cm or lot.en_cm:
            d1 = format_tr_number(lot.boy_cm, 0) if lot.boy_cm else "-"
            d2 = (
                format_tr_number(lot.yukseklik_cm, 0)
                if lot.yukseklik_cm
                else (format_tr_number(lot.en_cm, 0) if lot.en_cm else "-")
            )
            d3 = (
                format_tr_number(lot.kalinlik_cm, 1)
                if lot.kalinlik_cm
                else (format_tr_number(lot.en_cm, 0) if (lot.yukseklik_cm and lot.en_cm) else "-")
            )
            olcu = f"{d1}×{d2}×{d3}"
        else:
            olcu = "-"

        pool.append(
            {
                "id": lot.id,
                "lot_no": lot.lot_no,
                "display_code": lot.display_code,
                "blok_no": lot.blok_no or "",
                "kasa_no": lot.kasa_no or "",
                "bundle_no": lot.bundle_no or "",
                "kategori": kat,
                "cinsi": cins,
                "tas_cinsi_id": str(lot.tas_cinsi_id) if lot.tas_cinsi_id else "",
                "yuzey_islemi": yuzey,
                "urun": f"{lot.urun.urun_kodu} - {lot.urun.urun_adi}" if lot.urun else cins,
                "birim": birim,
                "depo_id": str(lot.depo_id),
                "depo_kodu": lot.depo.depo_kodu if lot.depo else "",
                "depo_adi": f"{lot.depo.depo_kodu} - {lot.depo.depo_adi}" if lot.depo else "",
                "olcu": olcu,
                "adet": int(lot.adet or 0),
                "mevcut_miktar": format_tr_number(lot.mevcut_miktar, 3),
                "mevcut_miktar_input": str(lot.mevcut_miktar).replace(".", ","),
                "mevcut_miktar_num": str(lot.mevcut_miktar or Decimal("0.000")),
                "birim_maliyet": (
                    str(lot.birim_maliyet or Decimal("0.00")).replace(".", ",")
                    if include_cost
                    else ""
                ),
                "para_birimi": (lot.para_birimi or "TRY").upper(),
                "durum": lot.durum,
                "is_single_slab": kat == "PLAKA" and int(lot.adet or 0) == 1,
            }
        )
    return pool


@stok_bp.route("/hareketler/yeni", methods=["GET", "POST"])
@require_permission("stok", "yazma")
@idempotent_post
def hareket_create():
    db = get_db()
    firma_id = get_active_firma_id()
    lot_stmt = (
        select(StokLotlari)
        .options(joinedload(StokLotlari.urun), joinedload(StokLotlari.depo))
        .order_by(
            StokLotlari.ana_lot_kodu.asc(),
            StokLotlari.plaka_sira_no.asc(),
            StokLotlari.lot_no.asc(),
        )
    )
    depo_stmt = select(Depolar).where(Depolar.aktif.is_(True)).order_by(Depolar.depo_kodu)
    if firma_id is not None:
        lot_stmt = lot_stmt.where(StokLotlari.firma_id == firma_id)
        depo_stmt = depo_stmt.where(Depolar.firma_id == firma_id)
    lotlar = list(db.scalars(lot_stmt).all())
    depolar = list(db.scalars(depo_stmt).all())
    tas_cinsleri = list(
        db.scalars(select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad)).all()
    )
    can_see_cost = can_view_stock_cost()
    lot_pool = _build_movement_lot_pool(lotlar, include_cost=can_see_cost)
    suggested_belge_no = services.generate_next_hareket_belge_no(
        db,
        hareket_tipi="Depolar Arası Transfer",
        tarih=date.today(),
        firma_id=firma_id,
    )

    if request.method == "POST":
        form_data = request.form.to_dict()
        is_bulk = (
            form_data.get("bulk_mode") == "1"
            or "items_json" in request.form
            or bool(request.form.getlist("item_lot_id[]"))
        )
        if is_bulk:
            bulk_items = _parse_bulk_movement_items()
            hareketler, children, belge_no, errors = services.create_bulk_stock_movements(
                db,
                form_data,
                items=bulk_items,
                firma_id=firma_id,
                allow_cost_override=can_see_cost,
            )
            if not errors and hareketler:
                extra = f" ({len(children)} alt-lot oluşturuldu)" if children else ""
                flash_success(
                    f"{len(hareketler)} kalem '{form_data.get('hareket_tipi')}' hareketi "
                    f"'{belge_no}' sevkiyat referansıyla atomik olarak kaydedildi{extra}."
                )
                return redirect(url_for("stok.hareketler_list"))
            for err in errors:
                flash_error(err)
            return render_template(
                "stok/hareket_form.html",
                form_data=form_data,
                depolar=depolar,
                tas_cinsleri=tas_cinsleri,
                stok_kategorileri=STOK_KATEGORILERI,
                hareket_tipleri=HAREKET_TIPLERI,
                lot_pool_json=lot_pool,
                initial_basket_json=bulk_items,
                suggested_belge_no=suggested_belge_no,
                can_see_cost=can_see_cost,
            )

        # Geriye dönük tekil lot POST uyumluluğu
        hareket, child_lot, errors = services.create_stok_hareketi(
            db, form_data, allow_cost_override=can_see_cost
        )
        if not errors and hareket is not None:
            if child_lot is not None:
                flash_success(
                    f"Stok hareketi kaydedildi. Kısmi transfer ile '{child_lot.lot_no}' alt lotu oluşturuldu."
                )
            else:
                flash_success(f"'{hareket.hareket_tipi}' stok hareketi başarıyla kaydedildi.")
            return redirect(url_for("stok.hareketler_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "stok/hareket_form.html",
            form_data=form_data,
            depolar=depolar,
            tas_cinsleri=tas_cinsleri,
            stok_kategorileri=STOK_KATEGORILERI,
            hareket_tipleri=HAREKET_TIPLERI,
            lot_pool_json=lot_pool,
            initial_basket_json=[],
            suggested_belge_no=suggested_belge_no,
            can_see_cost=can_see_cost,
        )

    preselected_lot_id = request.args.get("lot_id", "").strip()
    initial_basket: list[dict[str, str]] = []
    default_kaynak_depo_id = ""
    if preselected_lot_id.isdigit():
        match_lot = next((item for item in lot_pool if str(item["id"]) == preselected_lot_id), None)
        if match_lot is not None:
            default_kaynak_depo_id = str(match_lot["depo_id"])
            initial_basket.append(
                {
                    "lot_id": str(match_lot["id"]),
                    "miktar": str(match_lot["mevcut_miktar_input"]),
                    "transfer_adet": str(match_lot["adet"]) if not match_lot["is_single_slab"] else "",
                    "birim_fiyat": str(match_lot["birim_maliyet"]) if can_see_cost else "",
                }
            )

    default_data = {
        "tarih": date.today().isoformat(),
        "hareket_tipi": request.args.get("tip", "Depolar Arası Transfer"),
        "kaynak_depo_id": default_kaynak_depo_id,
        "hedef_depo_id": "",
        "belge_no": "",
        "aciklama": "",
    }
    return render_template(
        "stok/hareket_form.html",
        form_data=default_data,
        depolar=depolar,
        tas_cinsleri=tas_cinsleri,
        stok_kategorileri=STOK_KATEGORILERI,
        hareket_tipleri=HAREKET_TIPLERI,
        lot_pool_json=lot_pool,
        initial_basket_json=initial_basket,
        suggested_belge_no=suggested_belge_no,
        can_see_cost=can_see_cost,
    )


# ============================================================================
# 3. DEPO TANIMLARI
# ============================================================================

@stok_bp.route("/depolar")
@require_permission("stok", "okuma")
def depolar_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "depo_tipi": request.args.get("depo_tipi", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    depolar = services.list_depolar(db, **filters)
    return render_template(
        "stok/depolar_list.html",
        depolar=depolar,
        filters=filters,
        depo_tipleri=DEPO_TIPLERI,
    )


@stok_bp.route("/depolar/yeni", methods=["GET", "POST"])
@require_permission("stok", "yazma")
def depo_create():
    db = get_db()
    firma_id = get_active_firma_id()
    suggested_code = generate_next_code(db, Depolar, "depo_kodu", "DEP", width=2, firma_id=firma_id)
    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.cari_kodu)
    if firma_id is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == firma_id)
    cariler = list(db.scalars(cari_stmt).all())

    if request.method == "POST":
        form_data = request.form.to_dict()
        depo, errors = services.validate_and_save_depo(db, form_data)
        if not errors and depo is not None:
            flash_success(f"'{depo.depo_kodu} - {depo.depo_adi}' deposu oluşturuldu.")
            return redirect(url_for("stok.depolar_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "stok/depo_form.html",
            is_edit=False,
            depo=None,
            form_data=form_data,
            depo_tipleri=DEPO_TIPLERI,
            cariler=cariler,
        )

    default_data = {
        "depo_kodu": suggested_code,
        "depo_tipi": "Merkez Depo",
        "aktif": True,
    }
    return render_template(
        "stok/depo_form.html",
        is_edit=False,
        depo=None,
        form_data=default_data,
        depo_tipleri=DEPO_TIPLERI,
        cariler=cariler,
    )


@stok_bp.route("/depolar/<int:depo_id>/duzenle", methods=["GET", "POST"])
@require_permission("stok", "yazma")
def depo_edit(depo_id: int):
    db = get_db()
    depo = db.get(Depolar, depo_id)
    if depo is None or not verify_record_company(depo):
        abort(404)
    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.cari_kodu)
    if get_active_firma_id() is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == get_active_firma_id())
    cariler = list(db.scalars(cari_stmt).all())

    if request.method == "POST":
        form_data = request.form.to_dict()
        updated, errors = services.validate_and_save_depo(db, form_data, instance=depo)
        if not errors and updated is not None:
            flash_success(f"'{updated.depo_kodu} - {updated.depo_adi}' deposu güncellendi.")
            return redirect(url_for("stok.depolar_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "stok/depo_form.html",
            is_edit=True,
            depo=depo,
            form_data=form_data,
            depo_tipleri=DEPO_TIPLERI,
            cariler=cariler,
        )

    form_data = {
        "depo_kodu": depo.depo_kodu,
        "depo_adi": depo.depo_adi,
        "depo_tipi": depo.depo_tipi,
        "cari_id": str(depo.cari_id) if depo.cari_id else "",
        "aktif": depo.aktif,
    }
    return render_template(
        "stok/depo_form.html",
        is_edit=True,
        depo=depo,
        form_data=form_data,
        depo_tipleri=DEPO_TIPLERI,
        cariler=cariler,
    )


# ============================================================================
# 6. EXCEL'DEN 4 ADIMLI AKILLI TOPLU STOK İÇE AKTARMA API & KAYIT ROTALARI
# ============================================================================


def _parse_mapping_from_request(
    file_bytes: bytes,
    filename: str,
    sheet_name: str,
    kategori: str,
) -> dict[str, int | None]:
    """İstekten mapping_json (veya map_<alan> form alanlarını) okur; yoksa otomatik eşleştirir."""
    raw_json = (request.form.get("mapping_json") or "").strip()
    if raw_json:
        try:
            loaded = json.loads(raw_json)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            pass

    form_map: dict[str, int | None] = {}
    for k, v in request.form.items():
        if k.startswith("map_"):
            fkey = k[4:]
            form_map[fkey] = int(v) if str(v).strip().isdigit() else None
    if form_map:
        return form_map

    inspected = inspect_excel_workbook(file_bytes, filename, default_kategori=kategori, mode="stok")
    for sh in inspected["sheets"]:
        if sh["name"] == sheet_name or not sheet_name:
            headers = [h["label"] for h in sh["headers"]]
            return auto_map_columns(headers, kategori, mode="stok")
    return {}


@stok_bp.route("/api/excel-inspect", methods=["POST"])
@require_permission("stok", "yazma")
def api_excel_inspect():
    """Adım 1: Yüklenen .xlsx/.xls dosyasını inceler; sayfaları, satır sayılarını ve otomatik eşleştirmeleri döner."""
    uploaded = request.files.get("excel_file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"ok": False, "error": "Lütfen bir Excel (.xlsx / .xls) dosyası seçiniz."}), 400

    file_bytes = uploaded.read()
    try:
        info = inspect_excel_workbook(file_bytes, uploaded.filename, default_kategori="PLAKA", mode="stok")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **info})


@stok_bp.route("/api/excel-preview", methods=["POST"])
@require_permission("stok", "yazma")
def api_excel_preview():
    """Adım 2-3: Seçilen sayfa, kategori ve sütun eşleştirmesine göre ilk 5 satır + m²/ton önizlemesi döner."""
    db = get_db()
    uploaded = request.files.get("excel_file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"ok": False, "error": "Önizleme için önce Excel dosyası seçiniz."}), 400

    file_bytes = uploaded.read()
    sheet_name = (request.form.get("sheet_name") or "").strip()
    kategori = tr_upper((request.form.get("kategori") or "PLAKA").strip())
    mapping = _parse_mapping_from_request(file_bytes, uploaded.filename, sheet_name, kategori)

    default_kal = Decimal("2.00")
    raw_kal = (request.form.get("kalinlik_cm") or "").strip()
    if raw_kal:
        try:
            default_kal = Decimal(raw_kal.replace(",", "."))
        except Exception:  # noqa: BLE001
            default_kal = Decimal("2.00")

    default_ba: Decimal | None = None
    tas_id_raw = (request.form.get("tas_cinsi_id") or "").strip()
    if tas_id_raw.isdigit():
        tas_obj = db.get(TasCinsleri, int(tas_id_raw))
        if tas_obj and tas_obj.ozgul_agirlik and Decimal(tas_obj.ozgul_agirlik) > 0:
            default_ba = Decimal(tas_obj.ozgul_agirlik)

    try:
        parsed = parse_mapped_excel_rows(
            file_bytes,
            uploaded.filename,
            sheet_name=sheet_name,
            kategori=kategori,
            mapping=mapping,
            default_kalinlik_cm=default_kal,
            default_birim_agirlik=default_ba,
            mode="stok",
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    return jsonify(
        {
            "ok": True,
            "sheet_name": parsed["sheet_name"],
            "kategori": parsed["kategori"],
            "preview_rows": parsed["preview_rows"],
            "summary": parsed["summary"],
            "errors": parsed["errors"][:10],
            "total_error_count": len(parsed["errors"]),
        }
    )


@stok_bp.route("/lotlar/excel-ice-aktar", methods=["POST"])
@require_permission("stok", "yazma")
def lotlar_excel_import():
    """Adım 4: Excel'den BLOK / PLAKA / EBATLI kayıtlarını atomik olarak stoğa ve tedarikçi carisine işler."""
    db = get_db()
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.form.get("ajax") == "1"
    uploaded = request.files.get("excel_file")
    if uploaded is None or not uploaded.filename:
        err = "İçe aktarılacak Excel (.xlsx / .xls) dosyası bulunamadı."
        if is_ajax:
            return jsonify({"ok": False, "errors": [err]}), 400
        flash_error(err)
        return redirect(url_for("stok.lotlar_list"))

    file_bytes = uploaded.read()
    form_data = request.form.to_dict()
    sheet_name = (form_data.get("sheet_name") or "").strip()
    kategori = tr_upper((form_data.get("kategori") or "PLAKA").strip())
    mapping = _parse_mapping_from_request(file_bytes, uploaded.filename, sheet_name, kategori)

    user = get_current_user()
    created_lots, meta, errors = services.import_stock_rows_from_excel(
        db,
        file_bytes=file_bytes,
        filename=uploaded.filename,
        form=form_data,
        mapping=mapping,
        firma_id=get_active_firma_id(),
        user_id=user.id if user is not None else None,
    )

    if errors or not created_lots:
        err_list = errors or ["İçe aktarılacak kayıt oluşturulamadı."]
        if is_ajax:
            return jsonify({"ok": False, "errors": err_list}), 400
        for e in err_list[:6]:
            flash_error(e)
        return redirect(url_for("stok.lotlar_list"))

    code_span = (
        meta["first_code"]
        if meta["count"] == 1
        else f"{meta['first_code']} .. {meta['last_code']}"
    )
    cari_msg = (
        f" Tedarikçi carisine KDV dahil {format_tr_number(meta['total_brut'], 2)} {meta['para_birimi']} işlendi."
        if meta.get("cari_hareket_id")
        else ""
    )
    haric_msg = f" (Hariç tutulan: {meta['haric_plaka_nolari']})" if meta.get("haric_plaka_nolari") else ""
    flash_success(
        f"Excel'den {meta['count']} adet {meta['kategori']} stoğa alındı ({code_span}){haric_msg}.{cari_msg}"
    )
    target_url = url_for("stok.lotlar_list")
    if is_ajax:
        return jsonify({"ok": True, "redirect_url": target_url, "count": meta["count"]})
    return redirect(target_url)
