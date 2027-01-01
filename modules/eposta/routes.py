"""Kurumsal E-Posta Yönetimi, Test E-Postası ve Belge Gönderim API rotaları."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import select, update

from core.accounting import get_cari_statement
from core.audit import log_audit
from core.auth import (
    can_manage_system,
    can_write,
    get_active_firma,
    get_active_firma_id,
    get_current_user,
    require_admin,
    verify_record_company,
)
from core.database import Base, get_db, safe_commit
from core.eposta import (
    build_account_from_entity,
    hesap_coz,
    send_corporate_email,
    serialize_smtp_settings,
    validate_and_apply_smtp_fields,
    validate_test_recipient,
)
from core.i18n_docs import (
    build_doc_email_template,
    format_doc_date,
    format_doc_money,
    format_doc_number,
)
from core.models import Cariler, CariTemaslar, Firmalar, KullaniciFirmaYetkileri, Kullanicilar
from core.reklamasyon import build_mahsup_display_rows, list_mahsuplar_for_target
from core.reporting import ReportColumn, export_table_to_pdf
from core.smtp_guvenlik import SmtpKeyMissingError
from core.utils import format_currency

eposta_bp = Blueprint(
    "eposta",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/eposta/static",
)


def _get_payload() -> dict[str, Any]:
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


def _user_in_active_firma(db, current_user: Kullanicilar, hedef_user: Kullanicilar) -> bool:
    if current_user.sistem_yoneticisi or hedef_user.id == current_user.id:
        return True
    active_firma_id = get_active_firma_id()
    if active_firma_id is None:
        return False
    return (
        db.scalar(
            select(KullaniciFirmaYetkileri.id).where(
                KullaniciFirmaYetkileri.kullanici_id == hedef_user.id,
                KullaniciFirmaYetkileri.firma_id == active_firma_id,
            )
        )
        is not None
    )


# ============================================================================
# 1. ADMİN PANOSU — FİRMA ORTAK SMTP/IMAP AYARLARI & TEST
# ============================================================================


@eposta_bp.route("/admin/eposta-ayarlari", methods=["GET"])
@require_admin
def admin_ayarlari():
    firma = get_active_firma()
    if firma is None:
        return render_template("403.html", required_module="sistem_yonetimi", required_action="okuma"), 403
    settings_data = serialize_smtp_settings(firma)
    return render_template(
        "eposta/admin_ayarlari.html",
        firma=firma,
        smtp=settings_data,
    )


@eposta_bp.route("/api/ayarlar/smtp", methods=["GET"])
@require_admin
def api_get_firma_smtp():
    if not can_manage_system():
        return jsonify({"error": "Bu işlem için yönetici yetkisi gereklidir."}), 403
    firma = get_active_firma()
    if firma is None:
        return jsonify({"error": "Aktif firma seçili değil."}), 400
    return jsonify(serialize_smtp_settings(firma))


@eposta_bp.route("/api/ayarlar/smtp", methods=["POST", "PUT"])
@require_admin
def api_save_firma_smtp():
    if not can_write("sistem_yonetimi"):
        return jsonify({"error": "Bu işlem için yönetici yazma yetkisi gereklidir."}), 403
    db = get_db()
    firma_id = get_active_firma_id()
    firma = db.get(Firmalar, firma_id) if firma_id else None
    if firma is None:
        return jsonify({"error": "Aktif firma bulunamadı."}), 400

    payload = _get_payload()
    try:
        ok, err, status = validate_and_apply_smtp_fields(firma, payload)
    except SmtpKeyMissingError as exc:
        db.rollback()
        return jsonify({"error": str(exc)}), 503

    if not ok:
        db.rollback()
        return jsonify({"error": err}), status

    log_audit(
        db,
        modul="EPOSTA",
        islem_turu="GUNCELLEME",
        belge_kodu=f"SMTP-FIRMA-{firma.kod}",
        gerekce=f"{firma.kod} ortak SMTP/IMAP ayarları güncellendi",
        sonraki={
            "smtp_sunucu": firma.smtp_sunucu,
            "smtp_port": firma.smtp_port,
            "smtp_guvenlik": firma.smtp_guvenlik,
            "imap_sunucu": firma.imap_sunucu,
        },
        firma_id=firma.id,
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "SMTP ayarları kaydedilemedi."}), 400
    return jsonify(serialize_smtp_settings(firma)), 200


@eposta_bp.route("/api/ayarlar/smtp/test", methods=["POST"])
@require_admin
def api_test_firma_smtp():
    if not can_write("sistem_yonetimi"):
        return jsonify({"error": "Bu işlem için yönetici yazma yetkisi gereklidir."}), 403
    db = get_db()
    firma_id = get_active_firma_id()
    firma = db.get(Firmalar, firma_id) if firma_id else None
    user = get_current_user()
    if firma is None:
        return jsonify({"error": "Aktif firma bulunamadı."}), 400

    account, err = build_account_from_entity(firma, kaynak="ortak", sahip_adi=firma.unvan)
    if err or account is None:
        return jsonify({"error": err or "SMTP ayarı eksik"}), 400

    payload = _get_payload()
    target_to, rec_err = validate_test_recipient(
        payload.get("alici") or payload.get("to"),
        account_email=account.gonderen_adres,
        tester_email=user.eposta if user else None,
    )
    if rec_err or not target_to:
        return jsonify({"error": rec_err}), 400

    ok, msg, warnings, kopya = send_corporate_email(
        account,
        to_addrs=[target_to],
        subject=f"MermerERP Ortak E-Posta Testi — {firma.unvan}",
        body_text=(
            f"Merhaba,\n\n"
            f"Bu, {firma.unvan} kurumsal ortak e-posta ayarlarınızın doğrulama test e-postasıdır. "
            f"E-posta gönderim altyapınız sorunsuz çalışıyor.\n\n"
            f"MermerERP"
        ),
    )
    if not ok:
        return jsonify({"error": msg}), 400

    log_audit(
        db,
        modul="EPOSTA",
        islem_turu="ONAY",
        belge_kodu=f"SMTP-TEST-{firma.kod}",
        gerekce=f"Ortak SMTP test e-postası gönderildi ({target_to})",
        firma_id=firma.id,
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "Denetim kaydı kaydedilemedi."}), 500
    return (
        jsonify(
            {
                "ok": True,
                "message": msg,
                "to": target_to,
                "warnings": warnings,
                "gonderilmis_kopya": kopya,
            }
        ),
        200,
    )


# ============================================================================
# 2. KULLANICI KİŞİSEL SMTP/IMAP AYARLARI & TEST
# ============================================================================


@eposta_bp.route("/api/ayarlar/kullanici/<int:user_id>", methods=["GET", "PUT", "POST"])
@require_admin
def api_user_smtp(user_id: int):
    current_user = get_current_user()
    is_write = request.method in ("POST", "PUT")
    has_admin_access = can_write("sistem_yonetimi") if is_write else can_manage_system()
    if current_user is None or (current_user.id != user_id and not has_admin_access):
        return jsonify({"error": "Bu kullanıcının e-posta ayarlarına erişim yetkiniz yok."}), 403

    db = get_db()
    hedef_user = db.get(Kullanicilar, user_id)
    if hedef_user is None:
        return jsonify({"error": "Kullanıcı bulunamadı."}), 404
    if not _user_in_active_firma(db, current_user, hedef_user):
        return jsonify({"error": "Kullanıcı aktif firmaya ait değil."}), 403

    if request.method == "GET":
        return jsonify(serialize_smtp_settings(hedef_user))

    payload = _get_payload()
    try:
        ok, err, status = validate_and_apply_smtp_fields(hedef_user, payload)
    except SmtpKeyMissingError as exc:
        db.rollback()
        return jsonify({"error": str(exc)}), 503

    if not ok:
        db.rollback()
        return jsonify({"error": err}), status

    log_audit(
        db,
        modul="EPOSTA",
        islem_turu="GUNCELLEME",
        belge_kodu=f"SMTP-USER-{hedef_user.kullanici_adi}",
        gerekce=f"{hedef_user.kullanici_adi} kişisel SMTP/IMAP ayarları güncellendi",
        sonraki={
            "smtp_sunucu": hedef_user.smtp_sunucu,
            "smtp_port": hedef_user.smtp_port,
            "smtp_guvenlik": hedef_user.smtp_guvenlik,
        },
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "Kişisel SMTP ayarları kaydedilemedi."}), 400
    return jsonify(serialize_smtp_settings(hedef_user)), 200


@eposta_bp.route("/api/ayarlar/kullanici/<int:user_id>/eposta/test", methods=["POST"])
@require_admin
def api_test_user_smtp(user_id: int):
    current_user = get_current_user()
    if current_user is None or (current_user.id != user_id and not can_write("sistem_yonetimi")):
        return jsonify({"error": "Başka bir kullanıcının e-posta hesabını test etmek için yönetici yetkisi gerekir."}), 403

    db = get_db()
    hedef_user = db.get(Kullanicilar, user_id)
    if hedef_user is None:
        return jsonify({"error": "Kullanıcı bulunamadı."}), 404
    if not _user_in_active_firma(db, current_user, hedef_user):
        return jsonify({"error": "Kullanıcı aktif firmaya ait değil."}), 403

    account, err = build_account_from_entity(
        hedef_user,
        kaynak="kisisel",
        sahip_adi=hedef_user.ad_soyad,
    )
    if err or account is None:
        return jsonify({"error": err or "SMTP ayarı eksik"}), 400

    payload = _get_payload()
    target_to, rec_err = validate_test_recipient(
        payload.get("alici") or payload.get("to"),
        account_email=account.gonderen_adres,
        tester_email=current_user.eposta,
    )
    if rec_err or not target_to:
        return jsonify({"error": rec_err}), 400

    ok, msg, warnings, kopya = send_corporate_email(
        account,
        to_addrs=[target_to],
        subject=f"MermerERP Kişisel E-Posta Testi — {hedef_user.ad_soyad}",
        body_text=(
            f"Merhaba {hedef_user.ad_soyad},\n\n"
            f"Bu, kişisel MermerERP e-posta ayarlarınızın doğrulama test e-postasıdır. "
            f"E-posta gönderim altyapınız sorunsuz çalışıyor.\n\n"
            f"MermerERP"
        ),
    )
    if not ok:
        return jsonify({"error": msg}), 400

    log_audit(
        db,
        modul="EPOSTA",
        islem_turu="ONAY",
        belge_kodu=f"SMTP-TEST-{hedef_user.kullanici_adi}",
        gerekce=f"Kişisel SMTP test e-postası gönderildi ({target_to})",
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "Denetim kaydı kaydedilemedi."}), 500
    return (
        jsonify(
            {
                "ok": True,
                "message": msg,
                "to": target_to,
                "warnings": warnings,
                "gonderilmis_kopya": kopya,
            }
        ),
        200,
    )


# ============================================================================
# 3. BELGE E-POSTA GÖNDERİM UÇLARI (PROFORMA / FATURA / CARİ EKSTRE)
# ============================================================================


def _log_sent_crm_and_audit(
    db,
    *,
    firma_id: int | None,
    cari_id: int | None,
    user_id: int | None,
    belge_kodu: str,
    to_addr: str,
    subject: str,
    kaynak_hesap: str,
) -> None:
    if cari_id is not None:
        db.add(
            CariTemaslar(
                firma_id=firma_id,
                cari_id=cari_id,
                tarih=date.today(),
                kanal="EPOSTA",
                ozet=f"{belge_kodu} e-posta ile gönderildi ({to_addr}) — {subject}",
                olusturan_id=user_id,
            )
        )
    log_audit(
        db,
        modul="EPOSTA",
        islem_turu="ONAY",
        belge_kodu=belge_kodu,
        gerekce=f"{belge_kodu} e-posta ile gönderildi ({to_addr}, hesap={kaynak_hesap})",
        sonraki={"alici": to_addr, "konu": subject, "hesap": kaynak_hesap},
        firma_id=firma_id,
    )


@eposta_bp.route("/api/proforma/<int:siparis_id>/eposta", methods=["POST"])
def api_send_proforma_email(siparis_id: int):
    if not can_write("siparis"):
        return jsonify({"error": "Sipariş / Proforma gönderim (yazma) yetkiniz yok."}), 403

    db = get_db()
    firma = get_active_firma()
    user = get_current_user()
    firma_id = get_active_firma_id()

    sip_tbl = Base.metadata.tables.get("siparisler")
    sip_k_tbl = Base.metadata.tables.get("siparis_kalemleri")
    if sip_tbl is None:
        return jsonify({"error": "Sipariş tablosu bulunamadı."}), 500

    sip = db.execute(select(sip_tbl).where(sip_tbl.c.id == siparis_id)).mappings().first()
    if sip is None or (firma_id is not None and sip.get("firma_id") != firma_id):
        return jsonify({"error": "Proforma / Sipariş bulunamadı."}), 404

    account, acc_err = hesap_coz(user, firma)
    if acc_err or account is None:
        return jsonify({"error": acc_err or "SMTP ayarı eksik"}), 400

    cari = db.get(Cariler, sip["cari_id"]) if sip.get("cari_id") else None
    payload = _get_payload()
    to_addr = (str(payload.get("alici") or payload.get("to") or (cari.eposta if cari else "") or "")).strip()
    if not to_addr:
        return jsonify({"error": "Alıcı e-posta adresi zorunludur."}), 400

    sip_no = str(sip["siparis_no"])
    tpl = build_doc_email_template(
        "proforma",
        cari=cari,
        doc_no=sip_no,
        firma_unvan=firma.unvan if firma else "MermerERP",
    )
    doc_lang = tpl["lang"]
    is_en = doc_lang == "en"
    subject = (str(payload.get("konu") or "")).strip() or tpl["subject"]
    body_text = (str(payload.get("metin") or "")).strip() or tpl["body"]

    # PDF eki üret
    k_rows = (
        db.execute(select(sip_k_tbl).where(sip_k_tbl.c.siparis_id == siparis_id)).mappings().all()
        if sip_k_tbl is not None
        else []
    )
    pdf_cols = [
        ReportColumn("Category" if is_en else "Kategori", align="left", weight=12),
        ReportColumn("Quantity" if is_en else "Miktar", align="right", weight=10),
        ReportColumn("Unit" if is_en else "Birim", align="center", weight=8),
        ReportColumn("Unit Price" if is_en else "Birim Fiyat", align="right", weight=12),
        ReportColumn("Amount" if is_en else "Tutar", align="right", weight=14),
    ]
    pb = str(sip.get("para_birimi") or "USD")
    pdf_rows = [
        [
            str(k.get("kategori") or ""),
            format_doc_number(Decimal(k.get("miktar") or 0), doc_lang, 2),
            str(k.get("birim") or ""),
            format_doc_money(Decimal(k.get("birim_fiyat") or 0), pb, doc_lang),
            format_doc_money(Decimal(k.get("satir_toplami") or 0), pb, doc_lang),
        ]
        for k in k_rows
    ]
    sip_mahsuplar = list_mahsuplar_for_target(db, hedef_tip="PROFORMA", hedef_id=siparis_id)
    sip_disc_rows = build_mahsup_display_rows(sip_mahsuplar, pb, lang=doc_lang)
    sip_totals_rows = [
        [dr["line_text"], "", "", "", f"-{format_doc_money(dr['tutar'], pb, doc_lang)}"]
        for dr in sip_disc_rows
    ]
    if sip_totals_rows:
        sip_totals_rows.append(
            [
                "GRAND TOTAL" if is_en else "GENEL TOPLAM",
                "",
                "",
                "",
                format_doc_money(Decimal(sip.get("genel_toplam") or 0), pb, doc_lang),
            ]
        )
    pdf_bytes = export_table_to_pdf(
        title=(
            f"{sip_no} — PROFORMA INVOICE"
            if is_en
            else f"{sip_no} — {sip.get('belge_tipi') or 'PROFORMA'}"
        ),
        columns=pdf_cols,
        rows=pdf_rows
        or [
            [
                "-",
                format_doc_number(0, doc_lang, 2),
                "-",
                "-",
                format_doc_money(Decimal(sip.get("genel_toplam") or 0), pb, doc_lang),
            ]
        ],
        totals_rows=sip_totals_rows or None,
        filter_summary=(
            f"Buyer: {cari.unvan if cari else '-'} | Grand Total: {format_doc_money(Decimal(sip.get('genel_toplam') or 0), pb, doc_lang)}"
            if is_en
            else f"Müşteri: {cari.unvan if cari else '-'} | Genel Toplam: {format_currency(Decimal(sip.get('genel_toplam') or 0), pb)}"
        ),
    )

    ok, msg, warnings, kopya = send_corporate_email(
        account,
        to_addrs=[to_addr],
        subject=subject,
        body_text=body_text,
        attachments=[(f"{sip_no}.pdf", pdf_bytes, "application/pdf")],
    )
    if not ok:
        return jsonify({"error": msg}), 400

    # Gönderim başarılı -> Yalnızca firma/durum koşulu sağlayan Taslak proformayı kilitleyerek 'Gönderildi' yap
    new_durum = str(sip.get("durum") or "")
    locked_sip = (
        db.execute(
            select(sip_tbl.c.id, sip_tbl.c.durum, sip_tbl.c.firma_id)
            .where(sip_tbl.c.id == siparis_id)
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if (
        locked_sip is not None
        and (firma_id is None or locked_sip.get("firma_id") == firma_id)
        and str(locked_sip.get("durum") or "").strip().lower() in ("taslak", "")
    ):
        db.execute(
            update(sip_tbl)
            .where(sip_tbl.c.id == siparis_id)
            .values(durum="Gönderildi")
        )
        new_durum = "Gönderildi"
    elif locked_sip is not None:
        new_durum = str(locked_sip.get("durum") or new_durum)
    _log_sent_crm_and_audit(
        db,
        firma_id=firma_id,
        cari_id=sip.get("cari_id"),
        user_id=user.id if user else None,
        belge_kodu=sip_no,
        to_addr=to_addr,
        subject=subject,
        kaynak_hesap=account.kaynak,
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "E-posta gönderim kaydı veritabanına işlenemedi."}), 500
    return (
        jsonify(
            {
                "ok": True,
                "message": msg,
                "durum": new_durum,
                "hesap_kaynak": account.kaynak,
                "warnings": warnings,
                "gonderilmis_kopya": kopya,
            }
        ),
        200,
    )


@eposta_bp.route("/api/fatura/<int:fatura_id>/eposta", methods=["POST"])
def api_send_fatura_email(fatura_id: int):
    if not can_write("finans"):
        return jsonify({"error": "Satış Faturası gönderim (yazma) yetkiniz yok."}), 403

    db = get_db()
    firma = get_active_firma()
    user = get_current_user()
    firma_id = get_active_firma_id()

    ftr_tbl = Base.metadata.tables.get("faturalar")
    ftr_k_tbl = Base.metadata.tables.get("fatura_kalemleri")
    if ftr_tbl is None:
        return jsonify({"error": "Fatura tablosu bulunamadı."}), 500

    ftr = db.execute(select(ftr_tbl).where(ftr_tbl.c.id == fatura_id)).mappings().first()
    if ftr is None or (firma_id is not None and ftr.get("firma_id") != firma_id):
        return jsonify({"error": "Fatura bulunamadı."}), 404

    account, acc_err = hesap_coz(user, firma)
    if acc_err or account is None:
        return jsonify({"error": acc_err or "SMTP ayarı eksik"}), 400

    cari = db.get(Cariler, ftr["cari_id"]) if ftr.get("cari_id") else None
    payload = _get_payload()
    to_addr = (str(payload.get("alici") or payload.get("to") or (cari.eposta if cari else "") or "")).strip()
    if not to_addr:
        return jsonify({"error": "Alıcı e-posta adresi zorunludur."}), 400

    ftr_no = str(ftr["fatura_no"])
    pb = str(ftr.get("para_birimi") or "USD")
    tpl = build_doc_email_template(
        "fatura",
        cari=cari,
        doc_no=ftr_no,
        firma_unvan=firma.unvan if firma else "MermerERP",
    )
    doc_lang = tpl["lang"]
    is_en = doc_lang == "en"
    subject = (str(payload.get("konu") or "")).strip() or tpl["subject"]
    body_text = (str(payload.get("metin") or "")).strip() or tpl["body"]

    k_rows = (
        db.execute(select(ftr_k_tbl).where(ftr_k_tbl.c.fatura_id == fatura_id)).mappings().all()
        if ftr_k_tbl is not None
        else []
    )
    pdf_cols = [
        ReportColumn("Description" if is_en else "Açıklama", align="left", weight=24),
        ReportColumn("Qty" if is_en else "Miktar", align="right", weight=10),
        ReportColumn("Unit Price" if is_en else "Birim Fiyat", align="right", weight=12),
        ReportColumn("Total Amount" if is_en else "Tutar", align="right", weight=14),
    ]
    pdf_rows = [
        [
            str(k.get("aciklama") or "-"),
            format_doc_number(Decimal(k.get("miktar") or 0), doc_lang, 2),
            format_doc_money(Decimal(k.get("birim_fiyat") or 0), pb, doc_lang),
            format_doc_money(Decimal(k.get("satir_toplami") or 0), pb, doc_lang),
        ]
        for k in k_rows
    ]
    ftr_mahsuplar = list_mahsuplar_for_target(db, hedef_tip="FATURA", hedef_id=fatura_id)
    ftr_disc_rows = build_mahsup_display_rows(ftr_mahsuplar, pb, lang=doc_lang)
    ftr_totals_rows = [
        [dr["line_text"], "", "", f"-{format_doc_money(dr['tutar'], pb, doc_lang)}"]
        for dr in ftr_disc_rows
    ]
    if ftr_totals_rows:
        ftr_totals_rows.append(
            [
                "GRAND TOTAL" if is_en else "GENEL TOPLAM",
                "",
                "",
                format_doc_money(Decimal(ftr.get("genel_toplam") or 0), pb, doc_lang),
            ]
        )
    pdf_bytes = export_table_to_pdf(
        title=f"{ftr_no} — COMMERCIAL INVOICE" if is_en else f"{ftr_no} — SATIŞ FATURASI",
        columns=pdf_cols,
        rows=pdf_rows
        or [
            [
                "-",
                format_doc_number(0, doc_lang, 2),
                "-",
                format_doc_money(Decimal(ftr.get("genel_toplam") or 0), pb, doc_lang),
            ]
        ],
        totals_rows=ftr_totals_rows or None,
        filter_summary=(
            f"Buyer: {cari.unvan if cari else '-'} | Grand Total: {format_doc_money(Decimal(ftr.get('genel_toplam') or 0), pb, doc_lang)}"
            if is_en
            else f"Müşteri: {cari.unvan if cari else '-'} | Genel Toplam: {format_currency(Decimal(ftr.get('genel_toplam') or 0), pb)}"
        ),
    )

    ok, msg, warnings, kopya = send_corporate_email(
        account,
        to_addrs=[to_addr],
        subject=subject,
        body_text=body_text,
        attachments=[(f"{ftr_no}.pdf", pdf_bytes, "application/pdf")],
    )
    if not ok:
        return jsonify({"error": msg}), 400

    _log_sent_crm_and_audit(
        db,
        firma_id=firma_id,
        cari_id=ftr.get("cari_id"),
        user_id=user.id if user else None,
        belge_kodu=ftr_no,
        to_addr=to_addr,
        subject=subject,
        kaynak_hesap=account.kaynak,
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "E-posta gönderim kaydı veritabanına işlenemedi."}), 500
    return (
        jsonify(
            {
                "ok": True,
                "message": msg,
                "hesap_kaynak": account.kaynak,
                "warnings": warnings,
                "gonderilmis_kopya": kopya,
            }
        ),
        200,
    )


@eposta_bp.route("/api/cari/<int:cari_id>/ekstre/eposta", methods=["POST"])
def api_send_ekstre_email(cari_id: int):
    if not can_write("finans"):
        return jsonify({"error": "Finans / cari hesap ekstre gönderim (yazma) yetkiniz yok."}), 403

    db = get_db()
    firma = get_active_firma()
    user = get_current_user()
    firma_id = get_active_firma_id()

    cari = db.get(Cariler, cari_id)
    if cari is None or not verify_record_company(cari):
        return jsonify({"error": "Cari kartı bulunamadı."}), 404

    account, acc_err = hesap_coz(user, firma)
    if acc_err or account is None:
        return jsonify({"error": acc_err or "SMTP ayarı eksik"}), 400

    payload = _get_payload()
    to_addr = (str(payload.get("alici") or payload.get("to") or cari.eposta or "")).strip()
    if not to_addr:
        return jsonify({"error": "Alıcı e-posta adresi zorunludur."}), 400

    tpl = build_doc_email_template(
        "ekstre",
        cari=cari,
        firma_unvan=firma.unvan if firma else "MermerERP",
    )
    doc_lang = tpl["lang"]
    is_en = doc_lang == "en"
    subject = (str(payload.get("konu") or "")).strip() or tpl["subject"]
    body_text = (str(payload.get("metin") or "")).strip() or tpl["body"]

    stmt_data = get_cari_statement(db, firma_id=firma_id, cari_id=cari.id)
    pdf_cols = [
        ReportColumn("Date" if is_en else "Tarih", align="center", weight=10),
        ReportColumn("Document No" if is_en else "Belge No", align="left", weight=12),
        ReportColumn("Description" if is_en else "Açıklama", align="left", weight=26),
        ReportColumn("Debit" if is_en else "Borç", align="right", weight=12),
        ReportColumn("Credit" if is_en else "Alacak", align="right", weight=12),
    ]
    pdf_rows = [
        [
            format_doc_date(item["hareket"].tarih, doc_lang),
            item["hareket"].belge_no or "-",
            item["hareket"].aciklama,
            format_doc_money(item["hareket"].borc, item["hareket"].para_birimi, doc_lang),
            format_doc_money(item["hareket"].alacak, item["hareket"].para_birimi, doc_lang),
        ]
        for item in stmt_data.get("entries", [])[:150]
    ]
    pdf_bytes = export_table_to_pdf(
        title=(
            f"STATEMENT OF ACCOUNT (SOA) — {cari.unvan}"
            if is_en
            else f"CARİ HESAP EKSTRESİ — {cari.unvan}"
        ),
        columns=pdf_cols,
        rows=pdf_rows
        or [
            [
                format_doc_date(date.today(), doc_lang),
                "-",
                "No transactions" if is_en else "Hareket bulunmuyor",
                format_doc_number(0, doc_lang, 2),
                format_doc_number(0, doc_lang, 2),
            ]
        ],
        filter_summary=f"Account Code: {cari.cari_kodu}" if is_en else f"Cari Kodu: {cari.cari_kodu}",
    )

    ok, msg, warnings, kopya = send_corporate_email(
        account,
        to_addrs=[to_addr],
        subject=subject,
        body_text=body_text,
        attachments=[
            (
                f"soa_{cari.cari_kodu}.pdf" if is_en else f"ekstre_{cari.cari_kodu}.pdf",
                pdf_bytes,
                "application/pdf",
            )
        ],
    )
    if not ok:
        return jsonify({"error": msg}), 400

    _log_sent_crm_and_audit(
        db,
        firma_id=firma_id,
        cari_id=cari.id,
        user_id=user.id if user else None,
        belge_kodu=f"EKSTRE-{cari.cari_kodu}",
        to_addr=to_addr,
        subject=subject,
        kaynak_hesap=account.kaynak,
    )
    committed, commit_err = safe_commit(db)
    if not committed:
        return jsonify({"error": commit_err or "E-posta gönderim kaydı veritabanına işlenemedi."}), 500
    return (
        jsonify(
            {
                "ok": True,
                "message": msg,
                "hesap_kaynak": account.kaynak,
                "warnings": warnings,
                "gonderilmis_kopya": kopya,
            }
        ),
        200,
    )
