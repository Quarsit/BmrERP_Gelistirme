"""Gelen Faturalar (Alış Faturaları & Gider Onayı) Flask Blueprint rotaları (/gelen-faturalar/)."""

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
from sqlalchemy import select

from core.attachments import (
    count_attachments_by_source,
    delete_attachment,
    get_attachment,
    list_attachments,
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
from core.document_flow import list_active_sales_orders, list_active_shipments
from core.models import (
    BELGE_TURLERI,
    MONEY_QUANT,
    PARA_BIRIMLERI,
    SATIS_GIDER_TURLERI,
    CariHareketleri,
    KasaBanka,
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
    is_checked,
)
from modules.gelen_fatura import services
from modules.gelen_fatura.models import (
    GELEN_FATURA_DURUM_ETIKETLERI,
    GELEN_FATURA_DURUMLARI,
    GIDER_TIPI_ETIKETLERI,
    GIDER_TIPLERI,
    GelenFaturalar,
)

gelen_fatura_bp = Blueprint(
    "gelen_fatura",
    __name__,
    url_prefix="/gelen-faturalar",
    template_folder="templates",
    static_folder="static",
)


def _form_context(db, *, fatura: GelenFaturalar | None = None, form_data: dict | None = None) -> dict:
    firma_id = fatura.firma_id if fatura is not None else get_active_firma_id()
    cariler = services.list_supplier_cariler(db)
    kdv_oranlari = services.list_active_kdv_oranlari(db)
    tevkifat_oranlari = services.list_active_tevkifat_oranlari(db)
    siparisler = list_active_sales_orders(db, firma_id=firma_id)
    sevkiyatlar = list_active_shipments(db, firma_id=firma_id)

    if form_data is not None:
        fd = form_data
    elif fatura is not None:
        fd = {
            "cari_id": str(fatura.cari_id),
            "fatura_no": fatura.fatura_no,
            "fatura_tarihi": fatura.fatura_tarihi.isoformat() if fatura.fatura_tarihi else "",
            "vade_tarihi": fatura.vade_tarihi.isoformat() if fatura.vade_tarihi else "",
            "gider_tipi": fatura.gider_tipi,
            "para_birimi": fatura.para_birimi,
            "kur": format_rate(fatura.kur),
            "gumruk_beyanname_tarihi": (
                fatura.gumruk_beyanname_tarihi.isoformat() if fatura.gumruk_beyanname_tarihi else ""
            ),
            "gumruk_beyanname_kuru": (
                format_rate(fatura.gumruk_beyanname_kuru) if fatura.gumruk_beyanname_kuru else ""
            ),
            "matrah": format_input_decimal(fatura.matrah, 2),
            "kdv_orani": format_input_decimal(fatura.kdv_orani, 2),
            "tevkifat_orani": fatura.tevkifat_orani or "",
            "kur_farkina_tabi": "1" if fatura.kur_farkina_tabi else "",
            "siparis_id": str(fatura.siparis_id) if fatura.siparis_id is not None else "",
            "sevkiyat_id": str(fatura.sevkiyat_id) if fatura.sevkiyat_id is not None else "",
            "gider_turu": fatura.gider_turu or "",
            "aciklama": fatura.aciklama or "",
        }
    else:
        default_kdv = next((k.oran for k in kdv_oranlari if k.varsayilan), Decimal("20.00"))
        fd = {
            "cari_id": request.args.get("cari_id", "").strip(),
            "fatura_no": "",
            "fatura_tarihi": date.today().isoformat(),
            "vade_tarihi": "",
            "gider_tipi": "HAMMADDE_BLOK",
            "para_birimi": "TRY",
            "kur": "1,0000",
            "gumruk_beyanname_tarihi": "",
            "gumruk_beyanname_kuru": "",
            "matrah": "",
            "kdv_orani": format_input_decimal(default_kdv, 2),
            "tevkifat_orani": "",
            "kur_farkina_tabi": "1",
            "siparis_id": request.args.get("siparis_id", "").strip(),
            "sevkiyat_id": request.args.get("sevkiyat_id", "").strip(),
            "gider_turu": request.args.get("gider_turu", "").strip().upper(),
            "aciklama": "",
        }

    return {
        "fatura": fatura,
        "form_data": fd,
        "cariler": cariler,
        "gider_tipleri": GIDER_TIPLERI,
        "para_birimleri": PARA_BIRIMLERI,
        "kdv_oranlari": kdv_oranlari,
        "tevkifat_oranlari": tevkifat_oranlari,
        "siparisler": siparisler,
        "sevkiyatlar": sevkiyatlar,
        "satis_gider_turleri": SATIS_GIDER_TURLERI,
    }


@gelen_fatura_bp.route("/")
@require_permission("finans", "okuma")
def gelen_faturalar_list():
    db = get_db()
    firma_id = get_active_firma_id()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "gider_tipi": request.args.get("gider_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    faturalar = services.list_gelen_faturalar(db, firma_id=firma_id, **filters)
    kpi = services.summarize_gelen_faturalar_kdv(faturalar)
    evrak_counts = count_attachments_by_source(
        db,
        firma_id=firma_id,
        kaynak_tip="GELEN_FATURA",
        kaynak_ids=[f.id for f in faturalar],
    )
    return render_template(
        "gelen_fatura/gelen_faturalar_list.html",
        faturalar=faturalar,
        kpi=kpi,
        evrak_counts=evrak_counts,
        filters=filters,
        durumlar=GELEN_FATURA_DURUMLARI,
        gider_tipleri=GIDER_TIPLERI,
        para_birimleri=PARA_BIRIMLERI,
    )


@gelen_fatura_bp.route("/export")
@require_permission("finans", "okuma")
def gelen_faturalar_export():
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "gider_tipi": request.args.get("gider_tipi", "").strip(),
        "para_birimi": request.args.get("para_birimi", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }
    faturalar = services.list_gelen_faturalar(db, **filters)
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Durum", GELEN_FATURA_DURUM_ETIKETLERI.get(filters["durum"], filters["durum"])),
            ("Gider Tipi", GIDER_TIPI_ETIKETLERI.get(filters["gider_tipi"], filters["gider_tipi"])),
            ("Döviz", filters["para_birimi"]),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    columns = [
        ReportColumn("Fatura No", align="left", weight=13),
        ReportColumn("Tarih", align="center", weight=9),
        ReportColumn("Tedarikçi (Cari)", align="left", weight=20),
        ReportColumn("Gider Tipi", align="left", weight=14),
        ReportColumn("Matrah", align="right", num_format="#,##0.00", pdf_decimals=2, weight=10),
        ReportColumn("KDV", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
        ReportColumn("Tevkifat", align="right", num_format="#,##0.00", pdf_decimals=2, weight=9),
        ReportColumn("Genel Toplam", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Döviz", align="center", weight=6),
        ReportColumn("Durum", align="center", weight=9),
    ]

    export_rows = []
    totals_by_pb: dict[str, Decimal] = {}
    for f in faturalar:
        pb = (f.para_birimi or "TRY").upper()
        gt = Decimal(f.genel_toplam or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if f.durum != "IPTAL":
            totals_by_pb[pb] = (totals_by_pb.get(pb, Decimal("0.00")) + gt).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
        export_rows.append(
            [
                f.fatura_no,
                format_tr_date(f.fatura_tarihi),
                f.cari.unvan if f.cari else "-",
                f.gider_tipi_etiketi,
                Decimal(f.matrah or Decimal("0.00")),
                Decimal(f.kdv_tutari or Decimal("0.00")),
                Decimal(f.tevkifat_tutari or Decimal("0.00")),
                gt,
                pb,
                f.durum_etiketi,
            ]
        )

    totals_rows = [
        ["TOPLAM", f"{len(faturalar)} Fatura", "", f"Aktif ({pb})", "", "", "", val, pb, ""]
        for pb, val in sorted(totals_by_pb.items())
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="gelen_faturalar",
        title="GELEN FATURALAR (ALIŞ & GİDER) LİSTESİ",
        columns=columns,
        rows=export_rows,
        totals_rows=totals_rows or None,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@gelen_fatura_bp.route("/api/tcmb-kur")
@require_permission("finans", "okuma")
def api_tcmb_kur():
    """Seçilen tarih ve para birimi için TCMB kurunu 4 ondalık formatında JSON döndürür."""
    db = get_db()
    pb = (request.args.get("para_birimi") or "TRY").strip().upper()
    raw_date = (request.args.get("tarih") or "").strip()
    try:
        dt = date.fromisoformat(raw_date) if raw_date else date.today()
    except ValueError:
        dt = date.today()

    try:
        turu = normalize_kur_turu(request.args.get("kur_turu"))
        kur, kur_tarihi = get_tcmb_rate_for_date(db, dt, pb, turu)
    except (KurBulunamadiError, ValueError) as exc:
        return jsonify({"hata": str(exc)}), 404
    return jsonify(
        {
            "para_birimi": pb,
            "kur": format_rate(kur),
            "kur_raw": str(kur),
            "kur_tarihi": format_tr_date(kur_tarihi) if kur_tarihi else "",
        }
    )


@gelen_fatura_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def gelen_fatura_create():
    db = get_db()
    firma_id = get_active_firma_id()

    if request.method == "POST":
        form_data = request.form.to_dict()
        user = get_current_user()
        fatura, errors = services.create_gelen_fatura(
            db,
            form_data,
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if errors or fatura is None:
            for err in errors:
                flash_error(err)
            return render_template(
                "gelen_fatura/gelen_fatura_form.html",
                **_form_context(db, form_data=form_data),
            )

        # İsteğe bağlı fatura PDF/fotoğraf eki yüklemesi
        file_obj = request.files.get("dosya")
        if file_obj is not None and (file_obj.filename or "").strip():
            _, att_errors = save_attachment(
                db,
                firma_id=fatura.firma_id,
                kaynak_tip="GELEN_FATURA",
                kaynak_id=fatura.id,
                belge_turu="DIGER",
                file_storage=file_obj,
                aciklama=f"Tedarikçi Faturası ({fatura.fatura_no})",
                yukleyen_id=user.id if user is not None else None,
                belge_kodu=fatura.fatura_no,
            )
            for aerr in att_errors:
                flash_error(f"Fatura kaydedildi ancak ek yüklenemedi: {aerr}")

        flash_success(
            f"Gelen fatura '{fatura.fatura_no}' taslak olarak kaydedildi "
            f"({format_tr_number(fatura.genel_toplam, 2)} {fatura.para_birimi}). "
            "Onaylayarak tedarikçi carisine ALACAK işleyebilirsiniz."
        )
        return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))

    return render_template(
        "gelen_fatura/gelen_fatura_form.html",
        **_form_context(db),
    )


@gelen_fatura_bp.route("/<int:fatura_id>")
@require_permission("finans", "okuma")
def gelen_fatura_detail(fatura_id: int):
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    cari_hareket = (
        db.get(CariHareketleri, fatura.cari_hareket_id)
        if fatura.cari_hareket_id is not None
        else None
    )
    evraklar = list_attachments(
        db,
        firma_id=fatura.firma_id,
        kaynak_tip="GELEN_FATURA",
        kaynak_id=fatura.id,
    )
    odenen_tutar = services.get_gelen_fatura_odenen_tutar(db, fatura)
    genel_toplam = Decimal(fatura.genel_toplam or Decimal("0.00")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    kalan_bakiye = max(
        Decimal("0.00"),
        (genel_toplam - odenen_tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
    )
    odeme_hesaplari = (
        db.scalars(
            select(KasaBanka)
            .where(
                KasaBanka.aktif.is_(True),
                KasaBanka.para_birimi == fatura.para_birimi,
                (KasaBanka.firma_id == fatura.firma_id) | KasaBanka.firma_id.is_(None),
            )
            .order_by(KasaBanka.hesap_adi.asc())
        ).all()
        if fatura.durum in ("ONAYLANDI", "KISMI_ODENDI")
        else []
    )
    return render_template(
        "gelen_fatura/gelen_fatura_detail.html",
        fatura=fatura,
        cari_hareket=cari_hareket,
        evraklar=evraklar,
        belge_turleri=BELGE_TURLERI,
        odeme_hesaplari=odeme_hesaplari,
        odenen_tutar=odenen_tutar,
        kalan_bakiye=kalan_bakiye,
    )


@gelen_fatura_bp.route("/<int:fatura_id>/duzenle", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def gelen_fatura_edit(fatura_id: int):
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    if fatura.durum != "TASLAK":
        flash_error("Yalnızca TASLAK durumundaki gelen faturalar düzenlenebilir.")
        return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))

    if request.method == "POST":
        form_data = request.form.to_dict()
        updated, errors = services.update_gelen_fatura(db, fatura, form_data)
        if errors or updated is None:
            for err in errors:
                flash_error(err)
            return render_template(
                "gelen_fatura/gelen_fatura_form.html",
                **_form_context(db, fatura=fatura, form_data=form_data),
            )
        flash_success(f"Gelen fatura '{updated.fatura_no}' güncellendi.")
        return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=updated.id))

    return render_template(
        "gelen_fatura/gelen_fatura_form.html",
        **_form_context(db, fatura=fatura),
    )


@gelen_fatura_bp.route("/<int:fatura_id>/onayla", methods=["POST"])
@require_permission("finans", "yazma")
def gelen_fatura_approve(fatura_id: int):
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    user = get_current_user()
    ok, errors = services.approve_gelen_fatura(
        db,
        fatura,
        user_id=user.id if user is not None else None,
    )
    if ok:
        flash_success(
            f"'{fatura.fatura_no}' onaylandı ve tedarikçi carisine "
            f"{format_tr_number(fatura.genel_toplam, 2)} {fatura.para_birimi} ALACAK işlendi."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))


@gelen_fatura_bp.route("/<int:fatura_id>/odendi", methods=["POST"])
@require_permission("finans", "yazma")
def gelen_fatura_mark_paid(fatura_id: int):
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    user = get_current_user()
    kasa_banka_id = request.form.get("kasa_banka_id", type=int)
    odeme_tarihi_raw = (request.form.get("odeme_tarihi") or "").strip()
    odeme_tarihi = None
    if odeme_tarihi_raw:
        try:
            odeme_tarihi = date.fromisoformat(odeme_tarihi_raw)
        except ValueError:
            flash_error("Geçersiz ödeme tarihi formatı (YYYY-AA-GG bekleniyor).")
            return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))

    odenen_tutar_raw = (request.form.get("odenen_tutar") or "").strip()

    ok, errors = services.mark_gelen_fatura_paid(
        db,
        fatura,
        kasa_banka_id=kasa_banka_id,
        odeme_tarihi=odeme_tarihi,
        odenen_tutar=odenen_tutar_raw or None,
        user_id=user.id if user is not None else None,
    )
    if ok:
        if fatura.durum == "KISMI_ODENDI":
            flash_success(
                f"'{fatura.fatura_no}' için kısmi ödeme kaydedildi; kasa/banka çıkışı ve cari BORÇ hareketi oluşturuldu."
            )
        else:
            flash_success(
                f"'{fatura.fatura_no}' ÖDENDİ olarak işaretlendi; kasa/banka çıkışı ve cari BORÇ hareketi oluşturuldu."
            )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))


@gelen_fatura_bp.route("/<int:fatura_id>/iptal", methods=["POST"])
@require_permission("finans", "yazma")
def gelen_fatura_cancel(fatura_id: int):
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    gerekce = request.form.get("gerekce", "")
    delete_attachments = is_checked(request.form.get("sil_ekler"))
    ok, errors = services.cancel_gelen_fatura(
        db,
        fatura,
        gerekce=gerekce,
        delete_attachments=delete_attachments,
    )
    if ok:
        flash_success(
            f"'{fatura.fatura_no}' iptal edildi; bağlı cari ALACAK hareketi güvenle terslendi."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))


@gelen_fatura_bp.route("/<int:fatura_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def gelen_fatura_delete(fatura_id: int):
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    fatura_no = fatura.fatura_no
    gerekce = request.form.get("gerekce", "")
    ok, errors = services.delete_gelen_fatura(db, fatura, gerekce=gerekce)
    if ok:
        flash_success(
            f"'{fatura_no}' ve bağlı tüm belge ekleri kalıcı olarak silindi."
        )
        return redirect(url_for("gelen_fatura.gelen_faturalar_list"))
    for err in errors:
        flash_error(err)
    return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura_id))


@gelen_fatura_bp.route("/<int:fatura_id>/evrak-yukle", methods=["POST"])
@require_permission("finans", "yazma")
def gelen_fatura_evrak_yukle(fatura_id: int):
    """Tedarikçi faturasının PDF/fotoğraf kopyasını merkezi BelgeEkleri arşivine yükler."""
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    user = get_current_user()
    belge, errors = save_attachment(
        db,
        firma_id=fatura.firma_id,
        kaynak_tip="GELEN_FATURA",
        kaynak_id=fatura.id,
        belge_turu=request.form.get("belge_turu", "DIGER"),
        file_storage=request.files.get("dosya"),
        aciklama=request.form.get("aciklama"),
        yukleyen_id=user.id if user is not None else None,
        belge_kodu=fatura.fatura_no,
    )
    if belge is not None and not errors:
        flash_success(f"'{belge.dosya_adi}' dijital arşive yüklendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))


@gelen_fatura_bp.route("/<int:fatura_id>/evrak/<int:belge_id>")
@require_permission("finans", "okuma")
def gelen_fatura_evrak_indir(fatura_id: int, belge_id: int):
    """Gelen fatura ekini tarayıcıda önizler veya ?download=1 ile indirir."""
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    belge = get_attachment(
        db,
        belge_id,
        firma_id=fatura.firma_id,
        kaynak_tip="GELEN_FATURA",
        kaynak_id=fatura.id,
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


@gelen_fatura_bp.route("/<int:fatura_id>/evrak/<int:belge_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def gelen_fatura_evrak_sil(fatura_id: int, belge_id: int):
    """Gelen fatura ekini arşivden ve diskten siler."""
    db = get_db()
    fatura = db.get(GelenFaturalar, fatura_id)
    if fatura is None or not verify_record_company(fatura):
        abort(404)

    if (
        fatura.durum != "TASLAK"
        or fatura.cari_hareket_id is not None
        or fatura.onay_tarihi is not None
    ):
        flash_error(
            f"'{fatura.durum_etiketi}' durumundaki gelen faturaya ait belge ekleri VUK muhafaza yükümlülüğü gereği silinemez; yalnızca TASLAK belgelerin ekleri silinebilir."
        )
        return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))

    belge = get_attachment(
        db,
        belge_id,
        firma_id=fatura.firma_id,
        kaynak_tip="GELEN_FATURA",
        kaynak_id=fatura.id,
    )
    if belge is None:
        abort(404)

    dosya_adi = belge.dosya_adi
    ok, errors = delete_attachment(db, belge, belge_kodu=fatura.fatura_no)
    if ok:
        flash_success(f"'{dosya_adi}' evrakı silindi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("gelen_fatura.gelen_fatura_detail", fatura_id=fatura.id))
