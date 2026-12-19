"""Kurumsal E-Posta Gönderici Motoru (SMTP + IMAP \\Sent Kopyası), Hesap Çözücü ve Doğrulama Yardımcıları."""

from __future__ import annotations

import logging
import smtplib
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any

from core.eposta_kopya import gonderilmis_klasorune_kopyala
from core.i18n_docs import build_doc_email_template as build_doc_email_template
from core.smtp_guvenlik import (
    ALLOWED_SECURITY_MODES,
    SmtpPasswordDecryptError,
    classify_smtp_error,
    decrypt_smtp_password,
    encrypt_smtp_password,
    sanitize_smtp_log,
)

logger = logging.getLogger("mermererp.eposta")


@dataclass(slots=True)
class ResolvedSmtpAccount:
    """Gönderim için çözümlenmiş kişisel veya firma ortak SMTP/IMAP hesabı."""

    kaynak: str  # "kisisel" | "ortak"
    sahip_adi: str
    smtp_sunucu: str
    smtp_port: int
    smtp_guvenlik: str  # "tls" | "ssl"
    smtp_kullanici: str
    smtp_parola_enc: str
    imap_sunucu: str
    imap_port: int
    gonderen_ad: str
    gonderen_adres: str
    spf_uyarisi: bool = False


def has_personal_smtp_config(user: Any) -> bool:
    """Kullanıcının kendi kişisel SMTP alanlarından herhangi biri doldurulmuş mu kontrol eder."""
    if user is None:
        return False
    return bool(
        (getattr(user, "smtp_sunucu", None) or "").strip()
        or (getattr(user, "smtp_kullanici", None) or "").strip()
        or (getattr(user, "smtp_parola_enc", None) or "").strip()
    )


def build_account_from_entity(
    entity: Any,
    *,
    kaynak: str,
    sahip_adi: str,
) -> tuple[ResolvedSmtpAccount | None, str | None]:
    """Tek bir Firma veya Kullanıcı kaydından geçerli bir ResolvedSmtpAccount üretir."""
    if entity is None:
        return None, "SMTP ayarı eksik"

    sunucu = (getattr(entity, "smtp_sunucu", None) or "").strip()
    kullanici = (getattr(entity, "smtp_kullanici", None) or "").strip()
    parola_enc = (getattr(entity, "smtp_parola_enc", None) or "").strip()
    guvenlik = (getattr(entity, "smtp_guvenlik", None) or "tls").strip().lower()

    if guvenlik == "yok":
        logger.warning("smtp_sifresiz kaynak=%s sahip=%s", kaynak, sahip_adi)
        return None, "Güvenlik ayarı şifresiz; TLS seçip kaydedin."
    if guvenlik not in ALLOWED_SECURITY_MODES:
        guvenlik = "tls"

    if not sunucu or not kullanici or not parola_enc:
        return None, "SMTP ayarı eksik"

    smtp_port = int(getattr(entity, "smtp_port", None) or (465 if guvenlik == "ssl" else 587))
    imap_sunucu = (getattr(entity, "imap_sunucu", None) or "").strip()
    imap_port = int(getattr(entity, "imap_port", None) or 993)
    gonderen_ad = (getattr(entity, "gonderen_ad", None) or "").strip() or sahip_adi
    gonderen_adres = (getattr(entity, "gonderen_adres", None) or "").strip() or kullanici
    spf_uyarisi = gonderen_adres.strip().lower() != kullanici.strip().lower()

    return (
        ResolvedSmtpAccount(
            kaynak=kaynak,
            sahip_adi=sahip_adi,
            smtp_sunucu=sunucu,
            smtp_port=smtp_port,
            smtp_guvenlik=guvenlik,
            smtp_kullanici=kullanici,
            smtp_parola_enc=parola_enc,
            imap_sunucu=imap_sunucu,
            imap_port=imap_port,
            gonderen_ad=gonderen_ad,
            gonderen_adres=gonderen_adres,
            spf_uyarisi=spf_uyarisi,
        ),
        None,
    )


def hesap_coz(kullanici: Any, firma: Any) -> tuple[ResolvedSmtpAccount | None, str | None]:
    """Kullanıcının kişisel hesabı tanımlıysa onu, değilse firmanın ortak hesabını döndürür.

    Kişisel hesap tanımlı ama hatalı/eksik/çözülemez ise sessizce ortak hesaba düşmez.
    """
    if has_personal_smtp_config(kullanici):
        return build_account_from_entity(
            kullanici,
            kaynak="kisisel",
            sahip_adi=getattr(kullanici, "ad_soyad", "") or getattr(kullanici, "kullanici_adi", ""),
        )
    return build_account_from_entity(
        firma,
        kaynak="ortak",
        sahip_adi=getattr(firma, "unvan", "") if firma is not None else "MermerERP",
    )


def validate_and_apply_smtp_fields(
    target: Any,
    data: Mapping[str, Any],
) -> tuple[bool, str | None, int]:
    """SMTP/IMAP form/JSON alanlarını kısmi kayıt (partial update) desteğiyle doğrular ve uygular.

    İstek gövdesinde bulunmayan alanlara dokunulmaz (kayıtlı IMAP vb. korunur); yalnızca boş
    gönderilen alan temizlenir. Parola girilmiş ama ERP_SMTP_KEY yoksa HİÇBİR alan değişmez (503).
    Güvenlik ayarı 'yok' (veya tls/ssl dışı) ise 400 döner.
    """
    if "smtp_guvenlik" in data:
        raw_guvenlik = str(data.get("smtp_guvenlik") or "").strip().lower()
        if raw_guvenlik not in ALLOWED_SECURITY_MODES:
            return False, "Güvenlik ayarı yalnızca 'tls' veya 'ssl' olabilir; şifresiz bağlantı desteklenmez.", 400
    else:
        raw_guvenlik = (getattr(target, "smtp_guvenlik", None) or "tls").strip().lower()

    smtp_port_val: int | None = None
    if "smtp_port" in data:
        raw_port = str(data.get("smtp_port") or "").strip()
        if raw_port:
            try:
                smtp_port_val = int(raw_port)
                if smtp_port_val <= 0 or smtp_port_val > 65535:
                    return False, "Geçerli bir SMTP portu giriniz (ör. 587 veya 465).", 400
            except ValueError:
                return False, "Geçerli bir SMTP portu giriniz.", 400
        else:
            smtp_port_val = 465 if raw_guvenlik == "ssl" else 587

    imap_port_val: int | None = None
    if "imap_port" in data:
        raw_imap_port = str(data.get("imap_port") or "").strip()
        if raw_imap_port:
            try:
                imap_port_val = int(raw_imap_port)
                if imap_port_val <= 0 or imap_port_val > 65535:
                    return False, "Geçerli bir IMAP portu giriniz (ör. 993).", 400
            except ValueError:
                return False, "Geçerli bir IMAP portu giriniz.", 400
        else:
            imap_port_val = 993

    # ÖNCE parola şifrelemeyi dene -> ERP_SMTP_KEY yoksa hiçbir alan değişmeden 503 dön!
    new_parola_enc: str | None = None
    if "smtp_parola" in data:
        raw_parola = str(data.get("smtp_parola") or "")
        if raw_parola.strip():
            new_parola_enc = encrypt_smtp_password(raw_parola.strip())

    # Tüm doğrulamalar geçti -> yalnızca istekte gelen alanları atomik uygula
    if "smtp_sunucu" in data:
        target.smtp_sunucu = (str(data.get("smtp_sunucu") or "")).strip() or None
    if smtp_port_val is not None:
        target.smtp_port = smtp_port_val
    elif getattr(target, "smtp_port", None) is None:
        target.smtp_port = 465 if raw_guvenlik == "ssl" else 587
    if "smtp_guvenlik" in data:
        target.smtp_guvenlik = raw_guvenlik
    if "smtp_kullanici" in data:
        target.smtp_kullanici = (str(data.get("smtp_kullanici") or "")).strip() or None
    if new_parola_enc is not None:
        target.smtp_parola_enc = new_parola_enc
    if "imap_sunucu" in data:
        target.imap_sunucu = (str(data.get("imap_sunucu") or "")).strip() or None
    if imap_port_val is not None:
        target.imap_port = imap_port_val
    elif getattr(target, "imap_port", None) is None:
        target.imap_port = 993
    if "gonderen_ad" in data:
        target.gonderen_ad = (str(data.get("gonderen_ad") or "")).strip() or None
    if "gonderen_adres" in data:
        target.gonderen_adres = (str(data.get("gonderen_adres") or "")).strip() or None

    return True, None, 200


def serialize_smtp_settings(entity: Any) -> dict[str, Any]:
    """API yanıtlarında asla parola (düz veya şifreli) döndürmeden güvenli ayar özeti üretir."""
    kullanici = (getattr(entity, "smtp_kullanici", None) or "").strip()
    gonderen_adres = (getattr(entity, "gonderen_adres", None) or "").strip()
    guvenlik = (getattr(entity, "smtp_guvenlik", None) or "tls").strip().lower()
    guvenlik_uyarisi = (
        "Güvenlik ayarı şifresiz; TLS seçip kaydedin." if guvenlik == "yok" else None
    )
    spf_uyarisi = bool(kullanici and gonderen_adres and kullanici.lower() != gonderen_adres.lower())
    return {
        "smtp_sunucu": (getattr(entity, "smtp_sunucu", None) or ""),
        "smtp_port": int(getattr(entity, "smtp_port", None) or 587),
        "smtp_guvenlik": guvenlik,
        "smtp_kullanici": kullanici,
        "parola_kayitli": bool((getattr(entity, "smtp_parola_enc", None) or "").strip()),
        "imap_sunucu": (getattr(entity, "imap_sunucu", None) or ""),
        "imap_port": int(getattr(entity, "imap_port", None) or 993),
        "gonderen_ad": (getattr(entity, "gonderen_ad", None) or ""),
        "gonderen_adres": gonderen_adres,
        "spf_uyarisi": spf_uyarisi,
        "guvenlik_uyarisi": guvenlik_uyarisi,
    }


def validate_test_recipient(
    requested_to: str | None,
    *,
    account_email: str,
    tester_email: str | None,
) -> tuple[str | None, str | None]:
    """Test e-postası alıcısını doğrular: boşsa hesabın kendi adresi; doluysa yalnızca hesap/test eden adresi."""
    acc_norm = (account_email or "").strip().lower()
    tester_norm = (tester_email or "").strip().lower()
    req_clean = (requested_to or "").strip()
    if not req_clean:
        if not acc_norm:
            return None, "SMTP ayarı eksik"
        return acc_norm, None

    req_norm = req_clean.lower()
    allowed = {e for e in (acc_norm, tester_norm) if e}
    if req_norm not in allowed:
        return (
            None,
            "Test e-postası yalnız hesabın kendi adresine ya da sizin adresinize gönderilebilir",
        )
    return req_norm, None


def send_corporate_email(
    account: ResolvedSmtpAccount,
    *,
    to_addrs: list[str],
    subject: str,
    body_text: str,
    attachments: list[tuple[str, bytes, str]] | None = None,
    timeout: int = 15,
) -> tuple[bool, str, list[str], dict[str, str]]:
    """7 adımlı kurumsal e-posta gönderimi (Fernet çöz -> TLS/SSL SMTP -> tekil IMAP \\Sent kopyası).

    Dönüş: (basarili_mi, mesaj, uyarilar, gonderilmis_kopya)
    """
    denenmedi = {"durum": "denenmedi", "mesaj": ""}
    cleaned_to = [a.strip() for a in to_addrs if a and a.strip()]
    if not cleaned_to:
        return False, "En az bir alıcı e-posta adresi gereklidir.", [], denenmedi

    # Adım 3: Parola çöz (hatalı anahtarsa dur, asla ortak hesaba düşme)
    try:
        plain_password = decrypt_smtp_password(account.smtp_parola_enc)
    except SmtpPasswordDecryptError as exc:
        return False, str(exc), [], denenmedi

    if not plain_password:
        return False, "SMTP ayarı eksik", [], denenmedi

    # Adım 5 hazırlığı: Türkçe UTF-8 MIME mesajı + PDF ekleri
    msg = EmailMessage()
    msg["From"] = formataddr((account.gonderen_ad, account.gonderen_adres))
    msg["To"] = ", ".join(cleaned_to)
    msg["Subject"] = subject
    msg.set_content(body_text, subtype="plain", charset="utf-8")

    for filename, payload, mime_type in attachments or []:
        raw_payload = payload.getvalue() if hasattr(payload, "getvalue") else payload
        maintype, subtype = (mime_type.split("/", 1) if "/" in mime_type else ("application", "pdf"))
        msg.add_attachment(raw_payload, maintype=maintype, subtype=subtype, filename=filename)

    raw_bytes = msg.as_bytes()
    tls_context = ssl.create_default_context()

    # Adım 4 & 5: SMTP bağlantısı ve gönderim (tam TLS sertifika + hostname doğrulaması zorunlu)
    server = None
    try:
        if account.smtp_guvenlik == "ssl":
            server = smtplib.SMTP_SSL(
                account.smtp_sunucu,
                account.smtp_port,
                timeout=timeout,
                context=tls_context,
            )
            server.ehlo()
        else:
            server = smtplib.SMTP(account.smtp_sunucu, account.smtp_port, timeout=timeout)
            server.ehlo()
            server.starttls(context=tls_context)
            server.ehlo()

        server.login(account.smtp_kullanici, plain_password)
        server.send_message(msg)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "SMTP gönderim hatası (%s:%s): %s",
            account.smtp_sunucu,
            account.smtp_port,
            sanitize_smtp_log(str(exc), (plain_password, account.smtp_kullanici)),
        )
        return False, classify_smtp_error(exc), [], denenmedi
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:  # noqa: BLE001
                pass

    # Adım 6: Tekil core.eposta_kopya işleviyle IMAP Gönderilmiş klasörüne kopya
    kopya = gonderilmis_klasorune_kopyala(account, plain_password, raw_bytes)
    warnings: list[str] = []
    if kopya["durum"] == "basarisiz":
        detail_cls = kopya.get("mesaj") or "Sunucuya bağlanılamadı"
        warnings.append(f"Gönderilmiş klasörüne kopyalanamadı: {detail_cls}")

    return True, "E-posta başarıyla gönderildi.", warnings, kopya
