"""Paket 5 Flask Blueprint Rotaları: İade, Reklamasyon (Credit Note) & Konsinye Takibi."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO

from flask import Blueprint, abort, jsonify, redirect, render_template, request, send_file, url_for

from core.attachments import (
    delete_attachment,
    get_attachment,
    list_attachments,
    read_attachment_bytes,
    save_attachment,
)
from core.auth import (
    can_access_reklamasyon,
    can_approve_reklamasyon_discount,
    can_read,
    can_write,
    get_active_firma_id,
    get_current_user,
    require_permission,
    verify_record_company,
)
from core.database import get_db
from core.i18n_docs import resolve_doc_lang
from core.models import (
    BELGE_TURLERI,
    KONSINYE_ODEME_DURUMLARI,
    PARA_BIRIMLERI,
    REKLAMASYON_DURUMLARI,
    REKLAMASYON_GEREKCELERI,
    REKLAMASYON_UYGULAMA_TIPLERI,
    KonsinyeKayitlari,
    SatisIadeleri,
)
from core.reklamasyon import list_available_reklamasyon_credits
from core.utils import flash_error, flash_info, flash_success, format_tr_number
from modules.reklamasyon import services

reklamasyon_bp = Blueprint(
    "reklamasyon",
    __name__,
    url_prefix="/reklamasyon",
    template_folder="templates",
)

REKLAMASYON_BELGE_TURLERI = tuple(
    (k, lbl)
    for k, lbl in BELGE_TURLERI
    if k in ("REKLAMASYON_FOTO", "YAZISMA", "DEKONT", "PACKING_LIST", "DIGER")
)


@reklamasyon_bp.before_request
def _enforce_reklamasyon_access():
    """Sevkiyat rolü ve yetkisiz kullanıcılar reklamasyon tutar ve onay ekranlarını göremez."""
    if request.endpoint == "reklamasyon.api_cari_kredileri":
        user = get_current_user()
        is_sevkiyat = user is not None and (user.birim or "").strip().upper() == "SEVKIYAT"
        if not (can_access_reklamasyon() or (not is_sevkiyat and can_read("siparis"))):
            return jsonify({"error": "Bu işlem için yetkiniz yok.", "credits": []}), 403
        return None
    if not can_access_reklamasyon():
        return (
            render_template(
                "403.html",
                required_module="reklamasyon",
                required_action="okuma",
            ),
            403,
        )
    return None


@reklamasyon_bp.route("/")
def index():
    """3 sekmeli kompakt görünüm: Reklamasyon (Credit Note) | Satıştan İade | Konsinye Takibi."""
    db = get_db()
    firma_id = get_active_firma_id()
    tab = (request.args.get("tab") or "reklamasyon").strip().lower()
    if tab not in ("reklamasyon", "iade", "konsinye"):
        tab = "reklamasyon"

    q = (request.args.get("q") or "").strip()
    durum = (request.args.get("durum") or "").strip().upper()
    uygulama_tipi = (request.args.get("uygulama_tipi") or "").strip().upper()

    reklamasyonlar = services.list_reklamasyonlar(
        db, firma_id=firma_id, q=q, durum=durum, uygulama_tipi=uygulama_tipi
    )
    iadeler = services.list_satis_iadeleri(db, firma_id=firma_id, q=q)
    konsinyeler = services.list_konsinye_kayitlari(db, firma_id=firma_id, q=q)

    acik_kredi_by_pb: dict[str, Decimal] = {}
    for cn in reklamasyonlar:
        if cn.durum in ("ONAYLANDI", "ACIK", "KISMI_KULLANILDI") and cn.kalan_tutar > Decimal("0.00"):
            acik_kredi_by_pb[cn.para_birimi] = acik_kredi_by_pb.get(cn.para_birimi, Decimal("0.00")) + Decimal(cn.kalan_tutar)

    acik_konsinye_by_pb: dict[str, Decimal] = {}
    for k in konsinyeler:
        if k.durum in ("ACIK", "KISMI_SATILDI") and k.kalan_tutar > Decimal("0.00"):
            acik_konsinye_by_pb[k.para_birimi] = acik_konsinye_by_pb.get(k.para_birimi, Decimal("0.00")) + Decimal(k.kalan_tutar)

    return render_template(
        "reklamasyon/index.html",
        active_tab=tab,
        q=q,
        durum=durum,
        uygulama_tipi=uygulama_tipi,
        reklamasyonlar=reklamasyonlar,
        iadeler=iadeler,
        konsinyeler=konsinyeler,
        acik_kredi_by_pb=acik_kredi_by_pb,
        acik_konsinye_by_pb=acik_konsinye_by_pb,
        reklamasyon_durumlari=REKLAMASYON_DURUMLARI,
        uygulama_tipleri=REKLAMASYON_UYGULAMA_TIPLERI,
    )


# ============================================================================
# REKLAMASYON (CREDIT NOTE)
# ============================================================================


@reklamasyon_bp.route("/yeni", methods=["GET", "POST"])
def reklamasyon_create():
    if not (can_write("finans") or can_write("siparis") or can_approve_reklamasyon_discount()):
        return (
            render_template(
                "403.html",
                required_module="reklamasyon",
                required_action="yazma",
            ),
            403,
        )
    db = get_db()
    firma_id = get_active_firma_id()
    refs = services.get_form_reference_lists(db, firma_id)
    has_approval = can_approve_reklamasyon_discount()

    if request.method == "POST":
        user = get_current_user()
        cn, errors = services.create_reklamasyon(
            db,
            request.form.to_dict(),
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
            can_approve=has_approval,
        )
        if not errors and cn is not None:
            if cn.durum == "ONAY_BEKLIYOR":
                flash_info(
                    f"'{cn.reklamasyon_no}' reklamasyon talebi oluşturuldu — Yönetici / Yetkili Onayı Bekliyor."
                )
            else:
                flash_success(
                    f"'{cn.reklamasyon_no}' reklamasyon (Credit Note) oluşturuldu ve onaylandı."
                )
            return redirect(url_for("reklamasyon.reklamasyon_detail", reklamasyon_id=cn.id))
        for err in errors:
            flash_error(err)
        return render_template(
            "reklamasyon/reklamasyon_form.html",
            form_data=request.form.to_dict(),
            para_birimleri=PARA_BIRIMLERI,
            gerekceler=REKLAMASYON_GEREKCELERI,
            uygulama_tipleri=REKLAMASYON_UYGULAMA_TIPLERI,
            **refs,
        ), 400

    return render_template(
        "reklamasyon/reklamasyon_form.html",
        form_data={"tarih": date.today().isoformat(), "para_birimi": "USD", "uygulama_tipi": "SONRAKI_SIPARISE_KREDI", "gerekce": "TON_FARKI"},
        para_birimleri=PARA_BIRIMLERI,
        gerekceler=REKLAMASYON_GEREKCELERI,
        uygulama_tipleri=REKLAMASYON_UYGULAMA_TIPLERI,
        **refs,
    )


@reklamasyon_bp.route("/<int:reklamasyon_id>")
def reklamasyon_detail(reklamasyon_id: int):
    db = get_db()
    cn = services.get_reklamasyon_by_id(db, reklamasyon_id)
    if cn is None or not verify_record_company(cn):
        abort(404)
    ekler = list_attachments(
        db,
        firma_id=cn.firma_id,
        kaynak_tip="REKLAMASYON",
        kaynak_id=cn.id,
    )
    default_lang = resolve_doc_lang(cn.cari)
    return render_template(
        "reklamasyon/reklamasyon_detail.html",
        cn=cn,
        ekler=ekler,
        default_lang=default_lang,
        belge_turleri=REKLAMASYON_BELGE_TURLERI,
    )


@reklamasyon_bp.route("/<int:reklamasyon_id>/yazdir")
def reklamasyon_print(reklamasyon_id: int):
    """Credit Note / Reklamasyon Dekontu A4 yazdırma/PDF görünümü (otomatik TR/EN + toggle)."""
    db = get_db()
    cn = services.get_reklamasyon_by_id(db, reklamasyon_id)
    if cn is None or not verify_record_company(cn):
        abort(404)
    lang = resolve_doc_lang(cn.cari, request.args.get("lang"))
    return render_template("reklamasyon/reklamasyon_print.html", cn=cn, lang=lang)


@reklamasyon_bp.route("/<int:reklamasyon_id>/onayla", methods=["POST"])
def reklamasyon_approve(reklamasyon_id: int):
    """Yalnızca `reklamasyon_indirim_onay` yetkisi açık kullanıcılar reklamasyon/indirimi onaylayabilir."""
    if not can_approve_reklamasyon_discount():
        return (
            render_template(
                "403.html",
                required_module="reklamasyon_indirim_onay",
                required_action="yazma",
            ),
            403,
        )
    db = get_db()
    cn = services.get_reklamasyon_by_id(db, reklamasyon_id)
    if cn is None or not verify_record_company(cn):
        abort(404)
    user = get_current_user()
    ok, errors = services.approve_reklamasyon(db, cn, approver=user)
    if ok:
        flash_success(
            f"'{cn.reklamasyon_no}' onaylandı ve cariye {format_tr_number(cn.tutar, 2)} {cn.para_birimi} ALACAK işlendi."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("reklamasyon.reklamasyon_detail", reklamasyon_id=cn.id))


@reklamasyon_bp.route("/<int:reklamasyon_id>/iptal", methods=["POST"])
def reklamasyon_cancel(reklamasyon_id: int):
    if not (can_write("finans") or can_approve_reklamasyon_discount()):
        return (
            render_template(
                "403.html",
                required_module="reklamasyon",
                required_action="yazma",
            ),
            403,
        )
    db = get_db()
    cn = services.get_reklamasyon_by_id(db, reklamasyon_id)
    if cn is None or not verify_record_company(cn):
        abort(404)
    ok, errors = services.cancel_reklamasyon(db, cn, gerekce=request.form.get("gerekce", ""))
    if ok:
        flash_success(f"'{cn.reklamasyon_no}' iptal edildi ve bağlı cari alacak kaydı geri alındı.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("reklamasyon.reklamasyon_detail", reklamasyon_id=cn.id))


@reklamasyon_bp.route("/<int:reklamasyon_id>/ek-yukle", methods=["POST"])
@require_permission("finans", "yazma")
def reklamasyon_upload_ek(reklamasyon_id: int):
    db = get_db()
    cn = services.get_reklamasyon_by_id(db, reklamasyon_id)
    if cn is None or not verify_record_company(cn):
        abort(404)
    user = get_current_user()
    belge, errors = save_attachment(
        db,
        firma_id=cn.firma_id,
        kaynak_tip="REKLAMASYON",
        kaynak_id=cn.id,
        belge_turu=request.form.get("belge_turu", "REKLAMASYON_FOTO"),
        file_storage=request.files.get("dosya"),
        aciklama=request.form.get("aciklama"),
        yukleyen_id=user.id if user is not None else None,
        belge_kodu=cn.reklamasyon_no,
    )
    if belge is not None:
        flash_success(f"'{belge.dosya_adi}' reklamasyon eki olarak yüklendi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("reklamasyon.reklamasyon_detail", reklamasyon_id=cn.id))


@reklamasyon_bp.route("/<int:reklamasyon_id>/ek/<int:ek_id>/indir")
@require_permission("finans", "okuma")
def reklamasyon_download_ek(reklamasyon_id: int, ek_id: int):
    db = get_db()
    cn = services.get_reklamasyon_by_id(db, reklamasyon_id)
    if cn is None or not verify_record_company(cn):
        abort(404)
    belge = get_attachment(
        db,
        ek_id,
        firma_id=cn.firma_id,
        kaynak_tip="REKLAMASYON",
        kaynak_id=cn.id,
    )
    if belge is None:
        abort(404)
    raw = read_attachment_bytes(belge)
    if raw is None:
        abort(404)
    as_attachment = request.args.get("inline", "") != "1"
    return send_file(
        BytesIO(raw),
        mimetype=belge.mime_tipi,
        as_attachment=as_attachment,
        download_name=belge.dosya_adi,
    )


@reklamasyon_bp.route("/<int:reklamasyon_id>/ek/<int:ek_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def reklamasyon_delete_ek(reklamasyon_id: int, ek_id: int):
    db = get_db()
    cn = services.get_reklamasyon_by_id(db, reklamasyon_id)
    if cn is None or not verify_record_company(cn):
        abort(404)
    belge = get_attachment(
        db,
        ek_id,
        firma_id=cn.firma_id,
        kaynak_tip="REKLAMASYON",
        kaynak_id=cn.id,
    )
    if belge is None:
        abort(404)
    ok, errors = delete_attachment(db, belge, belge_kodu=cn.reklamasyon_no)
    if ok:
        flash_success("Reklamasyon eki silindi.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("reklamasyon.reklamasyon_detail", reklamasyon_id=cn.id))


# ============================================================================
# SATIŞTAN İADE
# ============================================================================


@reklamasyon_bp.route("/iade/yeni", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def iade_create():
    db = get_db()
    firma_id = get_active_firma_id()
    refs = services.get_form_reference_lists(db, firma_id)

    if request.method == "POST":
        user = get_current_user()
        iade, errors = services.create_satis_iadesi(
            db,
            request.form.to_dict(),
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if not errors and iade is not None:
            flash_success(
                f"'{iade.iade_no}' satıştan iade onaylandı: Cariye {format_tr_number(iade.tutar, 2)} {iade.para_birimi} ALACAK ve depoya IADE_GIRIS işlendi."
            )
            return redirect(url_for("reklamasyon.index", tab="iade"))
        for err in errors:
            flash_error(err)
        return render_template(
            "reklamasyon/iade_form.html",
            form_data=request.form.to_dict(),
            para_birimleri=PARA_BIRIMLERI,
            **refs,
        ), 400

    return render_template(
        "reklamasyon/iade_form.html",
        form_data={"iade_tarihi": date.today().isoformat(), "para_birimi": "USD", "birim": "M2"},
        para_birimleri=PARA_BIRIMLERI,
        **refs,
    )


@reklamasyon_bp.route("/iade/<int:iade_id>/iptal", methods=["POST"])
@require_permission("finans", "yazma")
def iade_cancel(iade_id: int):
    db = get_db()
    iade = db.get(SatisIadeleri, iade_id)
    if iade is None or not verify_record_company(iade):
        abort(404)
    ok, errors = services.cancel_satis_iadesi(db, iade, gerekce=request.form.get("gerekce", ""))
    if ok:
        flash_success(f"'{iade.iade_no}' iadesi iptal edildi; cari hareket ve stok girişi geri alındı.")
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("reklamasyon.index", tab="iade"))


# ============================================================================
# KONSİNYE TAKİBİ & MUTABAKAT
# ============================================================================


@reklamasyon_bp.route("/konsinye/yeni", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def konsinye_create():
    db = get_db()
    firma_id = get_active_firma_id()
    refs = services.get_form_reference_lists(db, firma_id)

    if request.method == "POST":
        user = get_current_user()
        kns, errors = services.create_konsinye(
            db,
            request.form.to_dict(),
            firma_id=firma_id,
            user_id=user.id if user is not None else None,
        )
        if not errors and kns is not None:
            flash_success(
                f"'{kns.konsinye_no}' konsinye kaydı açıldı ({format_tr_number(kns.toplam_tutar, 2)} {kns.para_birimi})."
            )
            return redirect(url_for("reklamasyon.index", tab="konsinye"))
        for err in errors:
            flash_error(err)
        return render_template(
            "reklamasyon/konsinye_form.html",
            form_data=request.form.to_dict(),
            para_birimleri=PARA_BIRIMLERI,
            odeme_durumlari=KONSINYE_ODEME_DURUMLARI,
            **refs,
        ), 400

    return render_template(
        "reklamasyon/konsinye_form.html",
        form_data={
            "tarih": date.today().isoformat(),
            "para_birimi": "USD",
            "birim": "M2",
            "kaynak_odeme_durumu": "ODENMEDI",
        },
        para_birimleri=PARA_BIRIMLERI,
        odeme_durumlari=KONSINYE_ODEME_DURUMLARI,
        **refs,
    )


@reklamasyon_bp.route("/konsinye/<int:konsinye_id>/mutabakat", methods=["POST"])
@require_permission("finans", "yazma")
def konsinye_mutabakat(konsinye_id: int):
    db = get_db()
    kns = db.get(KonsinyeKayitlari, konsinye_id)
    if kns is None or not verify_record_company(kns):
        abort(404)
    user = get_current_user()
    res, errors = services.settle_konsinye_sale(
        db,
        kns,
        request.form.to_dict(),
        user_id=user.id if user is not None else None,
    )
    if res is not None:
        msg = f"'{kns.konsinye_no}' için {format_tr_number(res['gerceklesen_tutar'], 2)} {kns.para_birimi} satış mutabakatı işlendi."
        if res.get("created_cn_no"):
            msg += f" Fiyat farkı için '{res['created_cn_no']}' reklamasyon kaydı oluşturuldu."
        flash_success(msg)
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("reklamasyon.index", tab="konsinye"))


@reklamasyon_bp.route("/konsinye/<int:konsinye_id>/satis/<int:satis_id>/sil", methods=["POST"])
@require_permission("finans", "yazma")
def konsinye_satis_delete(konsinye_id: int, satis_id: int):
    db = get_db()
    kns = db.get(KonsinyeKayitlari, konsinye_id)
    if kns is None or not verify_record_company(kns):
        abort(404)
    ok, errors = services.delete_konsinye_satisi(
        db,
        kns,
        satis_id,
        gerekce=request.form.get("gerekce", ""),
    )
    if ok:
        flash_success(
            f"'{kns.konsinye_no}' konsinye satış kaydı silindi ve kalan miktar güncellendi."
        )
    else:
        for err in errors:
            flash_error(err)
    return redirect(url_for("reklamasyon.index", tab="konsinye"))


# ============================================================================
# AJAX API: PROFORMA / FATURA FORMU İÇİN CARİ REKLAMASYON KREDİLERİ
# ============================================================================


@reklamasyon_bp.route("/api/cari-kredileri")
def api_cari_kredileri():
    user = get_current_user()
    is_sevkiyat = user is not None and (user.birim or "").strip().upper() == "SEVKIYAT"
    if not (can_access_reklamasyon() or (not is_sevkiyat and can_read("siparis"))):
        return jsonify({"error": "Bu işlem için yetkiniz yok.", "credits": []}), 403
    db = get_db()
    firma_id = get_active_firma_id()
    cari_id = request.args.get("cari_id", type=int)
    para_birimi = (request.args.get("para_birimi") or "").strip().upper() or None
    hedef_tip = (request.args.get("hedef_tip") or "").strip().upper() or None
    hedef_id = request.args.get("hedef_id", type=int)
    if not cari_id:
        return jsonify({"credits": []})
    credits = list_available_reklamasyon_credits(
        db,
        firma_id=firma_id,
        cari_id=cari_id,
        para_birimi=para_birimi,
        include_target_tip=hedef_tip,
        include_target_id=hedef_id,
    )
    serialized = [
        {
            **c,
            "tutar": str(c["tutar"]),
            "kalan_tutar": str(c["kalan_tutar"]),
            "mevcut_secili_tutar": str(c["mevcut_secili_tutar"]),
        }
        for c in credits
    ]
    return jsonify({"credits": serialized})
