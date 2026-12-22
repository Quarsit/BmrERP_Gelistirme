"""Faz 3 — Üretim & Fason Takibi Flask Blueprint rotaları (thin controllers)."""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for

from core.auth import (
    can_view_stock_cost,
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.database import get_db
from core.excel_import import auto_map_columns, inspect_excel_workbook, parse_mapped_excel_rows
from core.inventory import (
    get_block_snapshot,
    list_active_orders_for_cutting,
    list_cuttable_blocks_for_company,
)
from core.models import MONEY_QUANT, PARA_BIRIMLERI
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.tcmb import KurBulunamadiError, get_usd_conversion_rate
from core.utils import (
    flash_error,
    flash_success,
    format_rate,
    format_tr_date,
    format_tr_number,
)
from modules.uretim import services
from modules.uretim.models import (
    URETIM_DURUMLARI,
    URETIM_TIPI_ETIKETLERI,
    URETIM_TIPLERI,
    UretimEmirleri,
)

uretim_bp = Blueprint(
    "uretim",
    __name__,
    url_prefix="/uretim",
    template_folder="templates",
    static_folder="static",
)


def _extract_slab_groups() -> list[dict[str, str]]:
    """Kesim tamamlama formundan çıkan plaka ölçü gruplarını çıkarır."""
    boys = request.form.getlist("plaka_boy_cm[]")
    yuks = request.form.getlist("plaka_yukseklik_cm[]")
    kals = request.form.getlist("plaka_kalinlik_cm[]")
    adets = request.form.getlist("plaka_adet[]")
    rows: list[dict[str, str]] = []
    for i in range(max(len(boys), len(yuks), len(kals), len(adets))):
        boy = boys[i] if i < len(boys) else ""
        yuk = yuks[i] if i < len(yuks) else ""
        kal = kals[i] if i < len(kals) else ""
        adet = adets[i] if i < len(adets) else ""
        if any(x.strip() for x in (boy, yuk, kal, adet)):
            rows.append(
                {
                    "boy_cm": boy,
                    "yukseklik_cm": yuk,
                    "kalinlik_cm": kal,
                    "adet": adet,
                }
            )
    return rows


@uretim_bp.route("/")
@require_permission("uretim", "okuma")
def uretim_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "uretim_tipi": request.args.get("uretim_tipi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    rows = services.list_uretim_emirleri(db, **filters)
    kpi = services.get_uretim_kpi_summary(db)
    return render_template(
        "uretim/uretim_list.html",
        rows=rows,
        kpi=kpi,
        filters=filters,
        uretim_durumlari=URETIM_DURUMLARI,
        uretim_tipleri=URETIM_TIPLERI,
        can_see_cost=can_view_stock_cost(),
    )


@uretim_bp.route("/export")
@require_permission("uretim", "okuma")
def uretim_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "uretim_tipi": request.args.get("uretim_tipi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    entries = services.list_uretim_emirleri(db, **filters)
    can_see_cost = can_view_stock_cost()

    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Durum", filters["durum"]),
            ("Üretim Tipi", URETIM_TIPI_ETIKETLERI.get(filters["uretim_tipi"].upper(), filters["uretim_tipi"])),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    columns = [
        ReportColumn("Emir No", align="left", weight=11),
        ReportColumn("Başlangıç", align="center", weight=8),
        ReportColumn("Kaynak Blok", align="left", weight=10),
        ReportColumn("Taş Cinsi", align="left", weight=11),
        ReportColumn("Üretim Tipi", align="left", weight=10),
        ReportColumn("Fason Fabrika / Cari", align="left", weight=14),
        ReportColumn("Hedef Kalınlık / Yüzey", align="left", weight=11),
        ReportColumn("Hedef Depo", align="left", weight=11),
        ReportColumn("Üretilen Adet", align="right", num_format="#,##0", weight=7),
        ReportColumn("Üretilen m²", align="right", num_format="#,##0.000", pdf_decimals=3, weight=8),
        ReportColumn("Fire (%)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=7),
        ReportColumn("Durum", align="center", weight=8),
    ]
    if can_see_cost:
        columns.append(
            ReportColumn("Toplam Maliyet (USD)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10)
        )

    total_adet = 0
    total_m2 = Decimal("0.000")
    total_cost_usd = Decimal("0.00")

    rows: list[list[object]] = []
    for entry in entries:
        em: UretimEmirleri = entry["emir"]
        blk = entry["block"]
        adet = int(em.toplam_uretilen_adet or 0)
        m2 = Decimal(em.toplam_uretilen_m2 or Decimal("0.000"))
        cost_usd = Decimal(em.toplam_maliyet_usd or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        total_adet += adet
        total_m2 += m2
        total_cost_usd = (total_cost_usd + cost_usd).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        row_vals: list[object] = [
            em.emri_no,
            format_tr_date(em.baslangic_tarihi),
            blk["display_code"] if blk else f"#{em.kaynak_blok_id}",
            (blk.get("cinsi") or "-") if blk else "-",
            em.uretim_tipi_etiketi,
            em.fason_cari.unvan if em.fason_cari else "Kendi Tesisimiz",
            f"{format_tr_number(em.hedef_kalinlik_cm, 1)} cm • {em.hedef_yuzey}",
            em.hedef_depo.depo_adi if em.hedef_depo else "-",
            adet,
            m2,
            Decimal(em.fire_orani_yuzde) if em.fire_orani_yuzde is not None else "",
            em.durum,
        ]
        if can_see_cost:
            row_vals.append(cost_usd if em.toplam_maliyet_usd is not None else "")
        rows.append(row_vals)

    totals_row: list[object] = [
        "GENEL TOPLAM",
        f"{len(entries)} Emir",
        "",
        "",
        "",
        "",
        "",
        "",
        total_adet,
        total_m2,
        "",
        "",
    ]
    if can_see_cost:
        totals_row.append(total_cost_usd)

    return send_table_export(
        fmt=fmt,
        filename_prefix="uretim_fason_kesim_emirleri",
        title="ÜRETİM & FASON İMALAT EMİRLERİ RAPORU",
        columns=columns,
        rows=rows,
        totals_rows=[totals_row],
        filter_summary=filter_summary,
        orientation="landscape",
    )


@uretim_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("uretim", "yazma")
def uretim_create():
    db = get_db()
    firma_id = get_active_firma_id()
    blocks = list_cuttable_blocks_for_company(db, firma_id)
    orders = list_active_orders_for_cutting(db, firma_id)
    depolar = services.list_active_depolar(db, firma_id)
    fason_cariler = services.list_fason_cariler(db)
    yuzeyler = services.list_active_yuzeyler(db)
    can_see_cost = can_view_stock_cost()

    if request.method == "POST":
        form_data = request.form.to_dict()
        user = get_current_user()
        emir, errors = services.create_cutting_order(
            db,
            form_data,
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if not errors and emir is not None:
            flash_success(f"'{emir.emri_no}' kesim emri açıldı ve kaynak blok kesime alındı.")
            return redirect(url_for("uretim.uretim_detail", emir_id=emir.id))
        for err in errors:
            flash_error(err)
        return render_template(
            "uretim/uretim_form.html",
            form_data=form_data,
            blocks=blocks,
            orders=orders,
            depolar=depolar,
            fason_cariler=fason_cariler,
            yuzeyler=yuzeyler,
            uretim_tipleri=URETIM_TIPLERI,
            can_see_cost=can_see_cost,
        )

    preselected_blok = request.args.get("blok_id", "").strip()
    default_data = {
        "kaynak_blok_id": preselected_blok,
        "uretim_tipi": "KENDI_TESIS",
        "hedef_kalinlik_cm": "2,00",
        "hedef_yuzey": "CİLALI",
        "baslangic_tarihi": date.today().isoformat(),
    }
    return render_template(
        "uretim/uretim_form.html",
        form_data=default_data,
        blocks=blocks,
        orders=orders,
        depolar=depolar,
        fason_cariler=fason_cariler,
        yuzeyler=yuzeyler,
        uretim_tipleri=URETIM_TIPLERI,
        can_see_cost=can_see_cost,
    )


@uretim_bp.route("/<int:emir_id>")
@require_permission("uretim", "okuma")
def uretim_detail(emir_id: int):
    db = get_db()
    detail = services.get_uretim_emri_detail(db, emir_id)
    if detail is None or not verify_record_company(detail["emir"]):
        abort(404)

    emir: UretimEmirleri = detail["emir"]
    can_see_cost = can_view_stock_cost()
    kdv_oranlari = services.list_active_kdv_oranlari(db)
    fason_cariler = services.list_fason_cariler(db)

    birim_m2_usd = Decimal("0.00")
    if emir.toplam_maliyet_usd is not None and emir.toplam_uretilen_m2 and emir.toplam_uretilen_m2 > 0:
        birim_m2_usd = (
            Decimal(emir.toplam_maliyet_usd) / Decimal(emir.toplam_uretilen_m2)
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    return render_template(
        "uretim/uretim_detail.html",
        emir=emir,
        block=detail["block"],
        order=detail["order"],
        slabs=detail["slabs"],
        birim_m2_usd=birim_m2_usd,
        can_see_cost=can_see_cost,
        kdv_oranlari=kdv_oranlari,
        fason_cariler=fason_cariler,
        para_birimleri=PARA_BIRIMLERI,
        today_iso=date.today().isoformat(),
    )


@uretim_bp.route("/<int:emir_id>/tamamla", methods=["POST"])
@require_permission("uretim", "yazma")
def uretim_complete(emir_id: int):
    db = get_db()
    emir = db.get(UretimEmirleri, emir_id)
    if emir is None or not verify_record_company(emir):
        abort(404)

    slab_groups = _extract_slab_groups()
    user = get_current_user()
    updated, created_slabs, errors = services.complete_cutting_order(
        db,
        emir,
        request.form.to_dict(),
        slab_groups=slab_groups,
        user_id=user.id if user is not None else None,
    )
    if errors or updated is None:
        for err in errors:
            flash_error(err)
    else:
        cari_msg = (
            " Fason faturası KDV dahil olarak tedarikçi carisine işlendi."
            if updated.cari_hareket_id is not None
            else ""
        )
        flash_success(
            f"'{updated.emri_no}' kesim emri tamamlandı: {len(created_slabs)} tekil plaka "
            f"({format_tr_number(updated.toplam_uretilen_m2, 3)} m², Fire: %{format_tr_number(updated.fire_orani_yuzde, 2)}) "
            f"stoğa alındı.{cari_msg}"
        )
    return redirect(url_for("uretim.uretim_detail", emir_id=emir.id))


@uretim_bp.route("/<int:emir_id>/iptal", methods=["POST"])
@require_permission("uretim", "yazma")
def uretim_cancel(emir_id: int):
    db = get_db()
    emir = db.get(UretimEmirleri, emir_id)
    if emir is None or not verify_record_company(emir):
        abort(404)

    ok, msg = services.cancel_cutting_order(
        db,
        emir,
        gerekce=request.form.get("gerekce", ""),
    )
    if ok:
        flash_success(msg)
    else:
        flash_error(msg)
    return redirect(url_for("uretim.uretim_detail", emir_id=emir.id))


@uretim_bp.route("/api/usd-kur")
@require_permission("uretim", "okuma")
def api_usd_kur():
    """Kesim tamamlama ekranı için seçili tarih ve dövize göre TCMB USD çevrim kuru JSON servisi."""
    db = get_db()
    tarih_raw = request.args.get("tarih", "").strip()
    pb = request.args.get("para_birimi", "TRY").strip().upper()
    try:
        target = date.fromisoformat(tarih_raw) if tarih_raw else date.today()
    except ValueError:
        target = date.today()

    try:
        rate, rate_date = get_usd_conversion_rate(db, target, pb)
    except (KurBulunamadiError, ValueError) as exc:
        return jsonify({"hata": str(exc)}), 404
    return jsonify(
        {
            "para_birimi": pb,
            "kur": format_rate(rate),
            "kur_raw": str(rate),
            "kur_tarihi": format_tr_date(rate_date) if rate_date else "",
        }
    )


def _parse_uretim_excel_mapping(
    file_bytes: bytes,
    filename: str,
    sheet_name: str,
) -> dict[str, int | None]:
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

    inspected = inspect_excel_workbook(file_bytes, filename, default_kategori="PLAKA", mode="uretim")
    for sh in inspected["sheets"]:
        if sh["name"] == sheet_name or not sheet_name:
            headers = [h["label"] for h in sh["headers"]]
            return auto_map_columns(headers, "PLAKA", mode="uretim")
    return {}


@uretim_bp.route("/<int:emir_id>/api/excel-inspect", methods=["POST"])
@require_permission("uretim", "yazma")
def api_uretim_excel_inspect(emir_id: int):
    """Kesim tamamlama ekranı için Excel çalışma kitabını inceler (Adım 1)."""
    db = get_db()
    emir = db.get(UretimEmirleri, emir_id)
    if emir is None or not verify_record_company(emir):
        abort(404)

    uploaded = request.files.get("excel_file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"ok": False, "error": "Lütfen bir Excel (.xlsx / .xls) dosyası seçiniz."}), 400

    file_bytes = uploaded.read()
    try:
        info = inspect_excel_workbook(file_bytes, uploaded.filename, default_kategori="PLAKA", mode="uretim")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, **info})


@uretim_bp.route("/<int:emir_id>/api/excel-preview", methods=["POST"])
@require_permission("uretim", "yazma")
def api_uretim_excel_preview(emir_id: int):
    """Kesim tamamlama ekranı için sütun eşleştirme + ilk 5 satır & tahmini fire önizlemesi (Adım 2-3)."""
    db = get_db()
    emir = db.get(UretimEmirleri, emir_id)
    if emir is None or not verify_record_company(emir):
        abort(404)

    uploaded = request.files.get("excel_file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"ok": False, "error": "Önizleme için önce Excel dosyası seçiniz."}), 400

    file_bytes = uploaded.read()
    sheet_name = (request.form.get("sheet_name") or "").strip()
    mapping = _parse_uretim_excel_mapping(file_bytes, uploaded.filename, sheet_name)

    try:
        parsed = parse_mapped_excel_rows(
            file_bytes,
            uploaded.filename,
            sheet_name=sheet_name,
            kategori="PLAKA",
            mapping=mapping,
            default_kalinlik_cm=Decimal(emir.hedef_kalinlik_cm or Decimal("2.00")),
            mode="uretim",
        )
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    # Blok hacmine göre tahmini fire oranı hesapla
    block = get_block_snapshot(db, emir.kaynak_blok_id)
    blok_vol = Decimal(block.get("computed_hacim_m3") or Decimal("0.000")) if block else Decimal("0.000")
    plaka_vol = Decimal(parsed["summary"]["total_m3_raw"])
    fire_pct = services.calculate_cutting_yield_and_fire(
        blok_hacmi_m3=blok_vol,
        plakalar_hacmi_m3=plaka_vol,
    )
    parsed["summary"]["fire_orani"] = format_tr_number(fire_pct, 2)
    parsed["summary"]["blok_hacmi_m3"] = format_tr_number(blok_vol, 3)

    return jsonify(
        {
            "ok": True,
            "sheet_name": parsed["sheet_name"],
            "kategori": "PLAKA",
            "preview_rows": parsed["preview_rows"],
            "summary": parsed["summary"],
            "errors": parsed["errors"][:10],
            "total_error_count": len(parsed["errors"]),
        }
    )


@uretim_bp.route("/<int:emir_id>/excel-tamamla", methods=["POST"])
@require_permission("uretim", "yazma")
def uretim_complete_excel(emir_id: int):
    """Adım 4: Kesim listesi Excel dosyasından tekil plakaları üretir, maliyeti dağıtır ve emri tamamlar."""
    db = get_db()
    emir = db.get(UretimEmirleri, emir_id)
    if emir is None or not verify_record_company(emir):
        abort(404)

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.form.get("ajax") == "1"
    uploaded = request.files.get("excel_file")
    if uploaded is None or not uploaded.filename:
        err = "Kesim listesi Excel (.xlsx / .xls) dosyası seçilmelidir."
        if is_ajax:
            return jsonify({"ok": False, "errors": [err]}), 400
        flash_error(err)
        return redirect(url_for("uretim.uretim_detail", emir_id=emir.id))

    file_bytes = uploaded.read()
    form_data = request.form.to_dict()
    sheet_name = (form_data.get("sheet_name") or "").strip()
    mapping = _parse_uretim_excel_mapping(file_bytes, uploaded.filename, sheet_name)

    user = get_current_user()
    updated, created_slabs, errors = services.complete_cutting_order_from_excel(
        db,
        emir,
        file_bytes=file_bytes,
        filename=uploaded.filename,
        form=form_data,
        mapping=mapping,
        user_id=user.id if user is not None else None,
    )
    if errors or updated is None:
        err_list = errors or ["Excel kesim listesi tamamlanamadı."]
        if is_ajax:
            return jsonify({"ok": False, "errors": err_list}), 400
        for err in err_list[:6]:
            flash_error(err)
        return redirect(url_for("uretim.uretim_detail", emir_id=emir.id))

    cari_msg = (
        " Fason faturası KDV dahil olarak tedarikçi carisine işlendi."
        if updated.cari_hareket_id is not None
        else ""
    )
    flash_success(
        f"'{updated.emri_no}' kesim emri Excel listesiyle tamamlandı: {len(created_slabs)} tekil plaka "
        f"({format_tr_number(updated.toplam_uretilen_m2, 3)} m², Fire: %{format_tr_number(updated.fire_orani_yuzde, 2)}) "
        f"stoğa alındı.{cari_msg}"
    )
    target_url = url_for("uretim.uretim_detail", emir_id=emir.id)
    if is_ajax:
        return jsonify({"ok": True, "redirect_url": target_url, "count": len(created_slabs)})
    return redirect(target_url)
