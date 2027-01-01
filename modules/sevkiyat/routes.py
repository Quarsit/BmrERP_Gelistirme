"""Faz 4A — Konteyner Sevkiyat & Yükleme Flask Blueprint rotaları (/sevkiyat/)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from flask import (
    Blueprint,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from core.attachments import (
    delete_attachment,
    get_attachment,
    read_attachment_bytes,
    resolve_attachment_abs_path,
    save_attachment,
)
from core.audit import log_audit
from core.auth import (
    get_active_firma,
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.database import get_db, safe_commit
from core.eposta import hesap_coz, send_corporate_email
from core.i18n_docs import get_active_countries, resolve_doc_lang
from core.inventory import get_order_detail_for_shipment
from core.models import BELGE_TURLERI, MONEY_QUANT, CariTemaslar
from core.params import list_active_gtip_kodlari, list_active_limanlar
from core.reporting import PDF_MIME, ReportColumn, build_filter_summary, send_table_export
from core.utils import flash_error, flash_success, format_tr_date, format_tr_number
from modules.sevkiyat import services
from modules.sevkiyat.models import (
    SEVKIYAT_DURUM_ETIKETLERI,
    SEVKIYAT_DURUMLARI,
    TASIMA_TIPI_ETIKETLERI,
    TASIMA_TIPLERI,
    Sevkiyatlar,
)

sevkiyat_bp = Blueprint(
    "sevkiyat",
    __name__,
    url_prefix="/sevkiyat",
    template_folder="templates",
    static_folder="static",
    static_url_path="/sevkiyat/static",
)


@sevkiyat_bp.route("/")
@require_permission("sevkiyat", "okuma")
def sevkiyat_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "tasima_tipi": request.args.get("tasima_tipi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "free_time_risk": request.args.get("free_time_risk", "").strip() == "1",
    }
    rows = services.list_sevkiyatlar(db, **filters)
    kpi = services.get_sevkiyat_kpi_summary(db)
    return render_template(
        "sevkiyat/sevkiyat_list.html",
        rows=rows,
        kpi=kpi,
        filters=filters,
        durumlar=SEVKIYAT_DURUMLARI,
        tasima_tipleri=TASIMA_TIPLERI,
    )


@sevkiyat_bp.route("/ihracat-operasyon")
@require_permission("sevkiyat", "okuma")
def ihracat_operasyon_list():
    """İhracat Operasyon & Gümrük Evrakları takip ekranı (BL, GÇB, ETD/ETA, Free Time & Arşiv)."""
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "tasima_tipi": request.args.get("tasima_tipi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
        "free_time_risk": request.args.get("free_time_risk", "").strip() == "1",
    }
    rows = services.list_sevkiyatlar(db, **filters)
    kpi = services.get_sevkiyat_kpi_summary(db)
    return render_template(
        "sevkiyat/ihracat_operasyon_list.html",
        rows=rows,
        kpi=kpi,
        filters=filters,
        durumlar=SEVKIYAT_DURUMLARI,
        tasima_tipleri=TASIMA_TIPLERI,
    )


@sevkiyat_bp.route("/export")
@require_permission("sevkiyat", "okuma")
def sevkiyat_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "tasima_tipi": request.args.get("tasima_tipi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    rows_data = services.list_sevkiyatlar(db, **filters)
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Durum", SEVKIYAT_DURUM_ETIKETLERI.get(filters["durum"], filters["durum"])),
            ("Taşıma", TASIMA_TIPI_ETIKETLERI.get(filters["tasima_tipi"], filters["tasima_tipi"])),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    columns = [
        ReportColumn("Sevkiyat No", align="left", weight=13),
        ReportColumn("Tarih", align="center", weight=9),
        ReportColumn("Sipariş No", align="left", weight=12),
        ReportColumn("Müşteri", align="left", weight=18),
        ReportColumn("Taşıma Tipi", align="center", weight=10),
        ReportColumn("Konteyner / Plaka", align="left", weight=13),
        ReportColumn("Mühür No", align="left", weight=10),
        ReportColumn("Adet", align="right", num_format="#,##0", weight=6),
        ReportColumn("Miktar (m²)", align="right", num_format="#,##0.000", pdf_decimals=3, weight=9),
        ReportColumn("Brüt Ağırlık (kg)", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("Durum", align="center", weight=10),
    ]

    export_rows = []
    tot_adet = 0
    tot_m2 = Decimal("0.000")
    tot_kg = Decimal("0.00")
    for entry in rows_data:
        svk: Sevkiyatlar = entry["sevkiyat"]
        sip = entry["siparis"]
        tot_adet += int(svk.toplam_adet or 0)
        tot_m2 += Decimal(svk.toplam_m2 or Decimal("0.000"))
        tot_kg += Decimal(svk.toplam_brut_kg or Decimal("0.00"))
        export_rows.append(
            [
                svk.sevkiyat_no,
                format_tr_date(svk.sevkiyat_tarihi),
                sip["siparis_no"] if sip else f"#{svk.siparis_id}",
                svk.cari.unvan if svk.cari else "-",
                svk.tasima_tipi_etiketi,
                svk.konteyner_no or svk.arac_plaka or "-",
                svk.muhur_no or "-",
                int(svk.toplam_adet or 0),
                Decimal(svk.toplam_m2 or Decimal("0.000")),
                Decimal(svk.toplam_brut_kg or Decimal("0.00")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                ),
                svk.durum_etiketi,
            ]
        )

    totals_row = [
        "TOPLAM",
        f"{len(rows_data)} Sevkiyat",
        "",
        "",
        "",
        "",
        "",
        tot_adet,
        tot_m2,
        tot_kg.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        "",
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="sevkiyat_konteyner_listesi",
        title="KONTEYNER SEVKİYAT & YÜKLEME LİSTESİ",
        columns=columns,
        rows=export_rows,
        totals_row=totals_row,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@sevkiyat_bp.route("/api/siparis/<int:siparis_id>/kalemler")
@require_permission("sevkiyat", "okuma")
def api_siparis_kalemler(siparis_id: int):
    """Sevkiyat formunda seçilen siparişin sevk edilebilir stok kalemlerini JSON döndürür."""
    db = get_db()
    firma_id = get_active_firma_id()
    order = get_order_detail_for_shipment(db, siparis_id)
    if order is None or (firma_id is not None and order.get("firma_id") != firma_id):
        return jsonify({"ok": False, "error": "Sipariş bulunamadı."}), 404

    items_payload = [
        {
            "stok_lot_id": it["stok_lot_id"],
            "display_code": it["display_code"],
            "kategori": it["kategori"],
            "cinsi": it["cinsi"],
            "yuzey_islemi": it["yuzey_islemi"],
            "bundle_no": it["bundle_no"],
            "depo_adi": it["depo_adi"],
            "miktar_m2": format_tr_number(it["miktar_m2"], 3),
            "adet": it["adet"],
            "agirlik_kg": format_tr_number(it["agirlik_kg"], 2),
            "birim_fiyat": format_tr_number(it["birim_fiyat"], 2),
            "satir_tutari": format_tr_number(it["satir_tutari"], 2),
            "already_shipped": bool(it["already_shipped"]),
        }
        for it in order.get("shippable_items", [])
    ]
    return jsonify(
        {
            "ok": True,
            "siparis_no": order["siparis_no"],
            "cari_unvan": order.get("cari_unvan") or "-",
            "para_birimi": order.get("para_birimi") or "USD",
            "items": items_payload,
        }
    )


@sevkiyat_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("sevkiyat", "yazma")
def sevkiyat_create():
    db = get_db()
    firma_id = get_active_firma_id()
    orders = services.list_shippable_orders(db, firma_id=firma_id)
    suggested_no = (
        services.generate_next_sevkiyat_no(db, firma_id=firma_id)
        if firma_id is not None
        else ""
    )

    if request.method == "POST":
        form_data = request.form.to_dict()
        raw_lot_ids = request.form.getlist("stok_lot_ids")
        lot_ids = [int(x) for x in raw_lot_ids if str(x).strip().isdigit()]
        user = get_current_user()

        svk, errors = services.create_shipment(
            db,
            form_data,
            selected_lot_ids=lot_ids,
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if not errors and svk is not None:
            flash_success(f"'{svk.sevkiyat_no}' sevkiyatı oluşturuldu ({len(svk.kalemler)} kalem).")
            return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=svk.id))

        for err in errors:
            flash_error(err)
        selected_order = None
        if str(form_data.get("siparis_id") or "").isdigit():
            cand = get_order_detail_for_shipment(db, int(form_data["siparis_id"]))
            if cand is not None and (firma_id is None or cand.get("firma_id") == firma_id):
                selected_order = cand
        return render_template(
            "sevkiyat/sevkiyat_form.html",
            orders=orders,
            selected_order=selected_order,
            form_data=form_data,
            selected_lot_ids=set(lot_ids),
            tasima_tipleri=TASIMA_TIPLERI,
            suggested_no=suggested_no,
            pol_limanlar=list_active_limanlar(db, yukleme_only=True),
            pod_limanlar=list_active_limanlar(db, bosaltma_only=True),
            gtip_kodlari=list_active_gtip_kodlari(db),
            ulkeler=get_active_countries(db),
        )

    pre_siparis_id = request.args.get("siparis_id", "").strip()
    selected_order = None
    if pre_siparis_id.isdigit():
        cand = get_order_detail_for_shipment(db, int(pre_siparis_id))
        if cand is not None and (firma_id is None or cand.get("firma_id") == firma_id):
            selected_order = cand

    default_data = {
        "sevkiyat_no": suggested_no,
        "siparis_id": str(selected_order["id"]) if selected_order else "",
        "sevkiyat_tarihi": date.today().isoformat(),
        "tasima_tipi": "KONTEYNER",
    }
    return render_template(
        "sevkiyat/sevkiyat_form.html",
        orders=orders,
        selected_order=selected_order,
        form_data=default_data,
        selected_lot_ids=set(),
        tasima_tipleri=TASIMA_TIPLERI,
        suggested_no=suggested_no,
        pol_limanlar=list_active_limanlar(db, yukleme_only=True),
        pod_limanlar=list_active_limanlar(db, bosaltma_only=True),
        gtip_kodlari=list_active_gtip_kodlari(db),
        ulkeler=get_active_countries(db),
    )


@sevkiyat_bp.route("/<int:sevkiyat_id>")
@require_permission("sevkiyat", "okuma")
def sevkiyat_detail(sevkiyat_id: int):
    db = get_db()
    detail = services.get_sevkiyat_detail(db, sevkiyat_id)
    if detail is None or not verify_record_company(detail["sevkiyat"]):
        abort(404)
    return render_template(
        "sevkiyat/sevkiyat_detail.html",
        belge_turleri=BELGE_TURLERI,
        pol_limanlar=list_active_limanlar(db, yukleme_only=True),
        pod_limanlar=list_active_limanlar(db, bosaltma_only=True),
        gtip_kodlari=list_active_gtip_kodlari(db),
        ulkeler=get_active_countries(db),
        **detail,
    )


@sevkiyat_bp.route("/<int:sevkiyat_id>/operasyon", methods=["POST"])
@require_permission("sevkiyat", "yazma")
def sevkiyat_operasyon_update(sevkiyat_id: int):
    """Sevkiyatın konşimento (BL), GÇB, gemi/sefer, liman, ETD/ETA ve Free Time bilgilerini kaydeder."""
    db = get_db()
    svk = db.get(Sevkiyatlar, sevkiyat_id)
    if svk is None or not verify_record_company(svk):
        abort(404)

    ok, errors = services.update_shipment_export_info(db, svk, request.form.to_dict())
    if ok:
        flash_success(f"'{svk.sevkiyat_no}' ihracat operasyon & gümrük bilgileri güncellendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=svk.id))


@sevkiyat_bp.route("/<int:sevkiyat_id>/evrak-yukle", methods=["POST"])
@require_permission("sevkiyat", "yazma")
def sevkiyat_evrak_yukle(sevkiyat_id: int):
    """Sevkiyata dijital evrak (BL, GÇB, Menşe, Fümigasyon, Yükleme Fotoğrafı vb.) yükler."""
    db = get_db()
    svk = db.get(Sevkiyatlar, sevkiyat_id)
    if svk is None or not verify_record_company(svk):
        abort(404)

    user = get_current_user()
    belge, errors = save_attachment(
        db,
        firma_id=svk.firma_id,
        kaynak_tip="SEVKIYAT",
        kaynak_id=svk.id,
        belge_turu=request.form.get("belge_turu", "DIGER"),
        file_storage=request.files.get("dosya"),
        aciklama=request.form.get("aciklama"),
        yukleyen_id=user.id if user is not None else None,
        belge_kodu=svk.sevkiyat_no,
    )
    if belge is not None and not errors:
        flash_success(f"'{belge.dosya_adi}' ({belge.belge_turu_etiketi}) yüklendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=svk.id))


@sevkiyat_bp.route("/<int:sevkiyat_id>/evrak/<int:belge_id>")
@require_permission("sevkiyat", "okuma")
def sevkiyat_evrak_indir(sevkiyat_id: int, belge_id: int):
    """Yüklenen sevkiyat evrakını tarayıcıda önizler veya ?download=1 ile indirir."""
    db = get_db()
    svk = db.get(Sevkiyatlar, sevkiyat_id)
    if svk is None or not verify_record_company(svk):
        abort(404)

    belge = get_attachment(
        db,
        belge_id,
        firma_id=svk.firma_id,
        kaynak_tip="SEVKIYAT",
        kaynak_id=svk.id,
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


@sevkiyat_bp.route("/<int:sevkiyat_id>/evrak/<int:belge_id>/sil", methods=["POST"])
@require_permission("sevkiyat", "yazma")
def sevkiyat_evrak_sil(sevkiyat_id: int, belge_id: int):
    """Yüklenen sevkiyat evrakını arşivden ve diskten siler."""
    db = get_db()
    svk = db.get(Sevkiyatlar, sevkiyat_id)
    if svk is None or not verify_record_company(svk):
        abort(404)

    belge = get_attachment(
        db,
        belge_id,
        firma_id=svk.firma_id,
        kaynak_tip="SEVKIYAT",
        kaynak_id=svk.id,
    )
    if belge is None:
        abort(404)

    dosya_adi = belge.dosya_adi
    ok, errors = delete_attachment(db, belge, belge_kodu=svk.sevkiyat_no)
    if ok:
        flash_success(f"'{dosya_adi}' evrakı silindi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=svk.id))


@sevkiyat_bp.route("/<int:sevkiyat_id>/packing-list")
@require_permission("sevkiyat", "okuma")
def sevkiyat_packing_list(sevkiyat_id: int):
    """Packing List (Çeki Listesi) HTML yazdırma veya ?format=pdf doğrudan PDF indirme görünümü."""
    db = get_db()
    packing_data = services.build_packing_list_data(db, sevkiyat_id)
    if packing_data is None or not verify_record_company(packing_data["sevkiyat"]):
        abort(404)

    lang = resolve_doc_lang(packing_data["sevkiyat"].cari, request.args.get("lang"))

    fmt = request.args.get("format", "html").strip().lower()
    if fmt == "pdf":
        pdf_buf = services.generate_packing_list_pdf(packing_data, lang=lang)
        svk = packing_data["sevkiyat"]
        return send_file(
            pdf_buf,
            mimetype=PDF_MIME,
            as_attachment=request.args.get("download", "").strip() == "1",
            download_name=f"Packing_List_{svk.sevkiyat_no}.pdf",
        )

    return render_template("sevkiyat/packing_list.html", lang=lang, **packing_data)


@sevkiyat_bp.route("/<int:sevkiyat_id>/eposta", methods=["POST"])
@require_permission("sevkiyat", "yazma")
def sevkiyat_send_email(sevkiyat_id: int):
    """Packing List PDF ve seçili sevkiyat evraklarını kurumsal e-posta ile müşteri/forwarder'a gönderir."""
    db = get_db()
    packing_data = services.build_packing_list_data(db, sevkiyat_id)
    if packing_data is None or not verify_record_company(packing_data["sevkiyat"]):
        return jsonify({"error": "Sevkiyat bulunamadı."}), 404

    svk: Sevkiyatlar = packing_data["sevkiyat"]
    firma = get_active_firma()
    user = get_current_user()

    account, acc_err = hesap_coz(user, firma)
    if acc_err or account is None:
        return jsonify({"error": acc_err or "SMTP ayarı eksik"}), 400

    payload = request.get_json(silent=True) if request.is_json else request.form.to_dict()
    payload = payload or {}

    raw_to = str(payload.get("alici") or payload.get("to") or (svk.cari.eposta if svk.cari else "") or "").strip()
    to_addrs = [addr.strip() for addr in raw_to.replace(";", ",").split(",") if addr.strip()]
    if not to_addrs:
        return jsonify({"error": "En az bir alıcı e-posta adresi zorunludur."}), 400

    pl_lang = resolve_doc_lang(svk.cari, str(payload.get("packing_list_lang") or "").strip() or None)
    if pl_lang == "en":
        default_subject = f"{svk.sevkiyat_no} — Packing List & Export Documents" + (
            f" (B/L: {svk.bl_no})" if svk.bl_no else ""
        )
        default_body = (
            f"Dear {svk.cari.unvan if svk.cari else 'Partner'},\n\n"
            f"Please find attached the Packing List and selected export documents for shipment {svk.sevkiyat_no}.\n"
            f"Container: {svk.konteyner_no or '-'} | B/L: {svk.bl_no or '-'} | Customs Decl.: {svk.gcb_no or '-'}\n\n"
            f"Best regards,\n{firma.unvan if firma else 'MermerERP'}"
        )
    else:
        default_subject = f"{svk.sevkiyat_no} — Çeki Listesi & Sevkiyat Evrakları" + (
            f" (B/L: {svk.bl_no})" if svk.bl_no else ""
        )
        default_body = (
            f"Sayın {svk.cari.unvan if svk.cari else 'Yetkili'},\n\n"
            f"{svk.sevkiyat_no} numaralı sevkiyatımıza ait Çeki Listesi ve seçili sevkiyat evrakları ekte sunulmuştur.\n"
            f"Konteyner: {svk.konteyner_no or '-'} | B/L: {svk.bl_no or '-'} | GÇB: {svk.gcb_no or '-'}\n\n"
            f"Saygılarımızla,\n{firma.unvan if firma else 'MermerERP'}"
        )

    subject = str(payload.get("konu") or "").strip() or default_subject
    body_text = str(payload.get("metin") or "").strip() or default_body

    include_pl = str(payload.get("include_packing_list", "true")).strip().lower() not in ("0", "false", "no")

    attachments: list[tuple[str, bytes, str]] = []
    if include_pl:
        pdf_buf = services.generate_packing_list_pdf(packing_data, lang=pl_lang)
        attachments.append((f"Packing_List_{svk.sevkiyat_no}.pdf", pdf_buf.getvalue(), PDF_MIME))

    raw_belge_ids = payload.get("belge_ids")
    if isinstance(raw_belge_ids, str):
        belge_ids = [int(x) for x in raw_belge_ids.split(",") if x.strip().isdigit()]
    elif isinstance(raw_belge_ids, list):
        belge_ids = [int(x) for x in raw_belge_ids if str(x).strip().isdigit()]
    else:
        belge_ids = [int(x) for x in request.form.getlist("belge_ids") if str(x).strip().isdigit()]

    attached_names: list[str] = [a[0] for a in attachments]
    for bid in dict.fromkeys(belge_ids):
        belge = get_attachment(
            db,
            bid,
            firma_id=svk.firma_id,
            kaynak_tip="SEVKIYAT",
            kaynak_id=svk.id,
        )
        if belge is None:
            continue
        raw_bytes = read_attachment_bytes(belge)
        if raw_bytes is None:
            continue
        attachments.append((belge.dosya_adi, raw_bytes, belge.mime_tipi))
        attached_names.append(belge.dosya_adi)

    ok, msg, warnings, kopya = send_corporate_email(
        account,
        to_addrs=to_addrs,
        subject=subject,
        body_text=body_text,
        attachments=attachments,
    )
    if not ok:
        return jsonify({"error": msg}), 400

    to_joined = ", ".join(to_addrs)
    if svk.cari_id is not None:
        db.add(
            CariTemaslar(
                firma_id=svk.firma_id,
                cari_id=svk.cari_id,
                tarih=date.today(),
                kanal="EPOSTA",
                ozet=f"{svk.sevkiyat_no} sevkiyat evrakları gönderildi ({to_joined}) — {len(attachments)} ek",
                olusturan_id=user.id if user is not None else None,
            )
        )
    log_audit(
        db,
        modul="EPOSTA",
        islem_turu="ONAY",
        belge_kodu=svk.sevkiyat_no,
        gerekce=f"Sevkiyat evrakları e-posta ile gönderildi ({to_joined}, {len(attachments)} ek)",
        sonraki={"alici": to_joined, "konu": subject, "ekler": attached_names},
        firma_id=svk.firma_id,
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "E-posta gönderim kaydı veritabanına işlenemedi."}), 500
    return (
        jsonify(
            {
                "ok": True,
                "message": msg,
                "ek_sayisi": len(attachments),
                "ekler": attached_names,
                "hesap_kaynak": account.kaynak,
                "warnings": warnings,
                "gonderilmis_kopya": kopya,
            }
        ),
        200,
    )


@sevkiyat_bp.route("/<int:sevkiyat_id>/onayla", methods=["POST"])
@require_permission("sevkiyat", "yazma")
def sevkiyat_complete(sevkiyat_id: int):
    db = get_db()
    svk = db.get(Sevkiyatlar, sevkiyat_id)
    if svk is None or not verify_record_company(svk):
        abort(404)
    user = get_current_user()
    ok, errors = services.complete_shipment(
        db,
        svk,
        user_id=user.id if user is not None else None,
    )
    if ok:
        flash_success(
            f"'{svk.sevkiyat_no}' sevkiyatı onaylandı. Bağlı stoklar 'Sevk Edildi' durumuna alındı."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=svk.id))


@sevkiyat_bp.route("/<int:sevkiyat_id>/iptal", methods=["POST"])
@require_permission("sevkiyat", "yazma")
def sevkiyat_cancel(sevkiyat_id: int):
    db = get_db()
    svk = db.get(Sevkiyatlar, sevkiyat_id)
    if svk is None or not verify_record_company(svk):
        abort(404)
    ok, errors = services.cancel_shipment(db, svk, gerekce=request.form.get("gerekce", ""))
    if ok:
        flash_success(f"'{svk.sevkiyat_no}' sevkiyatı iptal edildi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("sevkiyat.sevkiyat_detail", sevkiyat_id=svk.id))


@sevkiyat_bp.route("/<int:sevkiyat_id>/yazdir")
@require_permission("sevkiyat", "okuma")
def sevkiyat_print(sevkiyat_id: int):
    """Konteyner Yükleme Listesi & Sevk İrsaliyesi yazdırma görünümü (TR / EN)."""
    db = get_db()
    detail = services.get_sevkiyat_detail(db, sevkiyat_id)
    if detail is None or not verify_record_company(detail["sevkiyat"]):
        abort(404)
    lang = resolve_doc_lang(detail["sevkiyat"].cari, request.args.get("lang"))
    return render_template("sevkiyat/sevkiyat_print.html", lang=lang, **detail)
