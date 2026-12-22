"""GÇB (Gümrük Çıkış Beyannamesi) Takip Flask Blueprint rotaları (/gcb/)."""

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
    resolve_attachment_abs_path,
    save_attachment,
)
from core.auth import (
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.database import get_db
from core.gcb import resolve_gcb_kapanis_kuru
from core.idempotency import idempotent_post
from core.models import (
    BELGE_TURLERI,
    GCB_DURUM_ETIKETLERI,
    GCB_DURUMLARI,
    MONEY_QUANT,
    PARA_BIRIMLERI,
    GcbKayitlari,
)
from core.params import list_active_gtip_kodlari
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.tcmb import KurBulunamadiError
from core.utils import (
    flash_error,
    flash_success,
    format_input_decimal,
    format_rate,
    format_tr_date,
)
from modules.gcb import services

gcb_bp = Blueprint(
    "gcb",
    __name__,
    url_prefix="/gcb",
    template_folder="templates",
)


@gcb_bp.route("/")
@require_permission("gcb", "okuma")
def gcb_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip().upper(),
        "doviz": request.args.get("doviz", "").strip().upper(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    rows = services.list_gcb_kayitlari(db, **filters)
    kpi = services.get_gcb_kpi_summary(db)
    return render_template(
        "gcb/gcb_list.html",
        rows=rows,
        kpi=kpi,
        filters=filters,
        durumlar=GCB_DURUMLARI,
        para_birimleri=PARA_BIRIMLERI,
    )


@gcb_bp.route("/export")
@require_permission("gcb", "okuma")
def gcb_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip().upper(),
        "doviz": request.args.get("doviz", "").strip().upper(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    rows_data = services.list_gcb_kayitlari(db, **filters)
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Durum", GCB_DURUM_ETIKETLERI.get(filters["durum"], filters["durum"])),
            ("Döviz", filters["doviz"]),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )
    columns = [
        ReportColumn("GÇB No", align="left", weight=16),
        ReportColumn("Tescil Tarihi", align="center", weight=10),
        ReportColumn("Fiili İhraç (Kapanış)", align="center", weight=11),
        ReportColumn("Gümrük İdaresi", align="left", weight=16),
        ReportColumn("Teslim", align="center", weight=7),
        ReportColumn("GTİP Özeti", align="left", weight=14),
        ReportColumn("Toplam Tutar", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Döviz", align="center", weight=6),
        ReportColumn("Kapanış Kuru", align="right", num_format="#,##0.0000", pdf_decimals=4, weight=10),
        ReportColumn("TL Matrah / Karşılık", align="right", num_format="#,##0.00", pdf_decimals=2, weight=13),
        ReportColumn("Durum", align="center", weight=10),
    ]
    export_rows: list[list[object]] = []
    tot_tl = Decimal("0.00")
    for entry in rows_data:
        g: GcbKayitlari = entry["gcb"]
        tl_val = g.tl_tutari or Decimal("0.00")
        tot_tl = (tot_tl + tl_val).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        export_rows.append(
            [
                g.gcb_no,
                format_tr_date(g.tescil_tarihi) if g.tescil_tarihi else "-",
                format_tr_date(g.fiili_ihrac_tarihi) if g.fiili_ihrac_tarihi else "-",
                g.gumruk_idaresi or "-",
                g.teslim_sekli or "-",
                g.gtip_ozet or "-",
                Decimal(g.toplam_tutar or Decimal("0.00")),
                g.doviz,
                Decimal(g.kapanis_kuru) if g.kapanis_kuru is not None else "-",
                tl_val if g.tl_tutari is not None else "-",
                g.durum_etiketi,
            ]
        )

    totals_row = [
        "TOPLAM",
        f"{len(rows_data)} GÇB",
        "",
        "",
        "",
        "",
        "",
        "",
        "Kapanan TL:",
        tot_tl,
        "",
    ]
    return send_table_export(
        fmt=fmt,
        filename_prefix="gcb_takip_listesi",
        title="GÜMRÜK ÇIKIŞ BEYANNAMESİ (GÇB) TAKİP LİSTESİ",
        columns=columns,
        rows=export_rows,
        totals_row=totals_row,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@gcb_bp.route("/api/tcmb-alis-kur")
@require_permission("gcb", "okuma")
def api_tcmb_alis_kur():
    """GÇB fiili ihraç tarihi için TCMB Döviz Alış Kurunu JSON döndürür."""
    db = get_db()
    pb = (request.args.get("doviz") or "USD").strip().upper()
    raw_dt = (request.args.get("tarih") or "").strip()
    if not raw_dt:
        return jsonify({"hata": "Fiili ihraç tarihi seçiniz."}), 400
    try:
        dt = date.fromisoformat(raw_dt)
    except ValueError:
        return jsonify({"hata": "Geçersiz tarih formatı."}), 400
    try:
        kur, kur_tarihi = resolve_gcb_kapanis_kuru(db, dt, pb)
    except (KurBulunamadiError, ValueError) as exc:
        return jsonify({"hata": str(exc)}), 404
    return jsonify(
        {
            "doviz": pb,
            "kur_turu": "alis",
            "kapanis_kuru": format_rate(kur),
            "kapanis_kuru_raw": str(kur),
            "kur_tarihi": format_tr_date(kur_tarihi),
        }
    )


def _render_gcb_form(
    db,
    *,
    is_edit: bool,
    gcb: GcbKayitlari | None,
    form_data: dict,
    selected_fatura_ids: set[int],
    selected_sevkiyat_ids: set[int],
):
    firma_id = gcb.firma_id if gcb is not None else (get_active_firma_id() or 0)
    return render_template(
        "gcb/gcb_form.html",
        is_edit=is_edit,
        gcb=gcb,
        form_data=form_data,
        selected_fatura_ids=selected_fatura_ids,
        selected_sevkiyat_ids=selected_sevkiyat_ids,
        durumlar=GCB_DURUMLARI,
        para_birimleri=PARA_BIRIMLERI,
        teslim_sekilleri=services.list_active_teslim_sekilleri(db),
        gtip_kodlari=list_active_gtip_kodlari(db),
        linkable_invoices=services.list_linkable_company_invoices(
            db, firma_id=firma_id, current_gcb_id=gcb.id if gcb else None
        ),
        linkable_shipments=services.list_linkable_company_shipments(
            db, firma_id=firma_id, current_gcb_id=gcb.id if gcb else None
        ),
    )


@gcb_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("gcb", "yazma")
def gcb_create():
    db = get_db()
    firma_id = get_active_firma_id()
    if request.method == "POST":
        form_data = request.form.to_dict()
        f_ids = [x for x in request.form.getlist("fatura_ids") if str(x).strip()]
        s_ids = [x for x in request.form.getlist("sevkiyat_ids") if str(x).strip()]
        form_data["fatura_ids"] = f_ids
        form_data["sevkiyat_ids"] = s_ids
        user = get_current_user()
        rec, errors = services.save_gcb_kaydi(
            db,
            form_data,
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if not errors and rec is not None:
            flash_success(f"'{rec.gcb_no}' GÇB kaydı oluşturuldu ({rec.durum_etiketi}).")
            return redirect(url_for("gcb.gcb_detail", gcb_id=rec.id))
        for err in errors:
            flash_error(err)
        return _render_gcb_form(
            db,
            is_edit=False,
            gcb=None,
            form_data=form_data,
            selected_fatura_ids={int(x) for x in f_ids if x.isdigit()},
            selected_sevkiyat_ids={int(x) for x in s_ids if x.isdigit()},
        )

    pre_svk = request.args.get("sevkiyat_id", type=int)
    pre_ftr = request.args.get("fatura_id", type=int)
    default_data = {
        "gcb_no": request.args.get("gcb_no", "").strip(),
        "tescil_tarihi": date.today().isoformat(),
        "fiili_ihrac_tarihi": "",
        "gumruk_idaresi": "",
        "gtip_ozet": "",
        "teslim_sekli": "FOB",
        "doviz": "USD",
        "toplam_tutar": "",
        "durum": "TESCIL_EDILDI",
        "notlar": "",
    }
    return _render_gcb_form(
        db,
        is_edit=False,
        gcb=None,
        form_data=default_data,
        selected_fatura_ids={pre_ftr} if pre_ftr else set(),
        selected_sevkiyat_ids={pre_svk} if pre_svk else set(),
    )


@gcb_bp.route("/<int:gcb_id>/duzenle", methods=["GET", "POST"])
@require_permission("gcb", "yazma")
def gcb_edit(gcb_id: int):
    db = get_db()
    detail = services.get_gcb_detail(db, gcb_id)
    if detail is None or not verify_record_company(detail["gcb"]):
        abort(404)
    gcb: GcbKayitlari = detail["gcb"]

    if request.method == "POST":
        form_data = request.form.to_dict()
        f_ids = [x for x in request.form.getlist("fatura_ids") if str(x).strip()]
        s_ids = [x for x in request.form.getlist("sevkiyat_ids") if str(x).strip()]
        form_data["fatura_ids"] = f_ids
        form_data["sevkiyat_ids"] = s_ids
        updated, errors = services.save_gcb_kaydi(db, form_data, gcb=gcb)
        if not errors and updated is not None:
            flash_success(f"'{updated.gcb_no}' GÇB kaydı güncellendi.")
            return redirect(url_for("gcb.gcb_detail", gcb_id=updated.id))
        for err in errors:
            flash_error(err)
        return _render_gcb_form(
            db,
            is_edit=True,
            gcb=gcb,
            form_data=form_data,
            selected_fatura_ids={int(x) for x in f_ids if x.isdigit()},
            selected_sevkiyat_ids={int(x) for x in s_ids if x.isdigit()},
        )

    form_data = {
        "gcb_no": gcb.gcb_no,
        "tescil_tarihi": gcb.tescil_tarihi.isoformat() if gcb.tescil_tarihi else "",
        "fiili_ihrac_tarihi": gcb.fiili_ihrac_tarihi.isoformat() if gcb.fiili_ihrac_tarihi else "",
        "gumruk_idaresi": gcb.gumruk_idaresi or "",
        "gtip_ozet": gcb.gtip_ozet or "",
        "teslim_sekli": gcb.teslim_sekli or "",
        "doviz": gcb.doviz,
        "toplam_tutar": format_input_decimal(gcb.toplam_tutar, 2) if gcb.toplam_tutar else "",
        "kapanis_kuru": format_rate(gcb.kapanis_kuru) if gcb.kapanis_kuru is not None else "",
        "durum": gcb.durum,
        "notlar": gcb.notlar or "",
    }
    return _render_gcb_form(
        db,
        is_edit=True,
        gcb=gcb,
        form_data=form_data,
        selected_fatura_ids={int(r["id"]) for r in detail["bagli_faturalar"]},
        selected_sevkiyat_ids={int(r["id"]) for r in detail["bagli_sevkiyatlar"]},
    )


@gcb_bp.route("/<int:gcb_id>")
@require_permission("gcb", "okuma")
def gcb_detail(gcb_id: int):
    db = get_db()
    detail = services.get_gcb_detail(db, gcb_id)
    if detail is None or not verify_record_company(detail["gcb"]):
        abort(404)
    return render_template(
        "gcb/gcb_detail.html",
        belge_turleri=BELGE_TURLERI,
        today_iso=date.today().isoformat(),
        **detail,
    )


@gcb_bp.route("/<int:gcb_id>/kapat", methods=["POST"])
@require_permission("gcb", "yazma")
@idempotent_post
def gcb_close(gcb_id: int):
    """Fiili ihraç (intaç) tarihini kaydedip GÇB'yi kapatır ve TCMB Döviz Alış Kurunu dondurur."""
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    closed, errors = services.close_gcb_kaydi(
        db,
        gcb,
        fiili_ihrac_tarihi=request.form.get("fiili_ihrac_tarihi"),
        notlar=request.form.get("notlar") if "notlar" in request.form else None,
    )
    if not errors and closed is not None:
        flash_success(
            f"'{closed.gcb_no}' GÇB kapatıldı (Fiili İhraç: {format_tr_date(closed.fiili_ihrac_tarihi)} • "
            f"TCMB Döviz Alış Kapanış Kuru: {format_rate(closed.kapanis_kuru)})."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))


@gcb_bp.route("/<int:gcb_id>/fatura-bagla", methods=["POST"])
@require_permission("gcb", "yazma")
def gcb_fatura_bagla(gcb_id: int):
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    raw_fid = (request.form.get("fatura_id") or "").strip()
    if not raw_fid.isdigit():
        flash_error("Bağlanacak bir satış faturası seçiniz.")
        return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))
    ok, errors = services.link_invoice_to_gcb(db, gcb, int(raw_fid))
    if ok:
        flash_success("Satış faturası GÇB kaydına bağlandı.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))


@gcb_bp.route("/<int:gcb_id>/fatura-ayir/<int:fatura_id>", methods=["POST"])
@require_permission("gcb", "yazma")
def gcb_fatura_ayir(gcb_id: int, fatura_id: int):
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    ok, errors = services.unlink_invoice_from_gcb(db, gcb, fatura_id)
    if ok:
        flash_success("Faturanın GÇB bağlantısı kaldırıldı.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))


@gcb_bp.route("/<int:gcb_id>/sevkiyat-bagla", methods=["POST"])
@require_permission("gcb", "yazma")
def gcb_sevkiyat_bagla(gcb_id: int):
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    raw_sid = (request.form.get("sevkiyat_id") or "").strip()
    if not raw_sid.isdigit():
        flash_error("Bağlanacak bir sevkiyat seçiniz.")
        return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))
    ok, errors = services.link_shipment_to_gcb(db, gcb, int(raw_sid))
    if ok:
        flash_success("Sevkiyat GÇB kaydına bağlandı.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))


@gcb_bp.route("/<int:gcb_id>/sevkiyat-ayir/<int:sevkiyat_id>", methods=["POST"])
@require_permission("gcb", "yazma")
def gcb_sevkiyat_ayir(gcb_id: int, sevkiyat_id: int):
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    ok, errors = services.unlink_shipment_from_gcb(db, gcb, sevkiyat_id)
    if ok:
        flash_success("Sevkiyatın GÇB bağlantısı kaldırıldı.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))


@gcb_bp.route("/<int:gcb_id>/evrak-yukle", methods=["POST"])
@require_permission("gcb", "yazma")
def gcb_evrak_yukle(gcb_id: int):
    """GÇB kaydına dijital beyanname PDF'i, intaç çıktısı veya görsel ekler."""
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    user = get_current_user()
    belge, errors = save_attachment(
        db,
        firma_id=gcb.firma_id,
        kaynak_tip="GCB",
        kaynak_id=gcb.id,
        belge_turu=request.form.get("belge_turu", "GUMRUK_GCB"),
        file_storage=request.files.get("dosya"),
        aciklama=request.form.get("aciklama"),
        yukleyen_id=user.id if user is not None else None,
        belge_kodu=gcb.gcb_no,
    )
    if belge is not None and not errors:
        flash_success(f"'{belge.dosya_adi}' ({belge.belge_turu_etiketi}) yüklendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))


@gcb_bp.route("/<int:gcb_id>/evrak/<int:belge_id>")
@require_permission("gcb", "okuma")
def gcb_evrak_indir(gcb_id: int, belge_id: int):
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    belge = get_attachment(
        db,
        belge_id,
        firma_id=gcb.firma_id,
        kaynak_tip="GCB",
        kaynak_id=gcb.id,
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


@gcb_bp.route("/<int:gcb_id>/evrak/<int:belge_id>/sil", methods=["POST"])
@require_permission("gcb", "yazma")
def gcb_evrak_sil(gcb_id: int, belge_id: int):
    db = get_db()
    gcb = db.get(GcbKayitlari, gcb_id)
    if gcb is None or not verify_record_company(gcb):
        abort(404)
    belge = get_attachment(
        db,
        belge_id,
        firma_id=gcb.firma_id,
        kaynak_tip="GCB",
        kaynak_id=gcb.id,
    )
    if belge is None:
        abort(404)
    dosya_adi = belge.dosya_adi
    ok, errors = delete_attachment(db, belge, belge_kodu=gcb.gcb_no)
    if ok:
        flash_success(f"'{dosya_adi}' evrakı silindi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gcb.gcb_detail", gcb_id=gcb.id))
