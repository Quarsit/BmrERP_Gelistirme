"""Kurumsal E-Posta Parola Şifreleme (Fernet enc:v1:), Sızıntı Temizleyici ve Hata Sınıflandırıcı."""

from __future__ import annotations

import os
import re
import smtplib
import socket
import ssl
from collections.abc import Iterable

from cryptography.fernet import Fernet, InvalidToken

ENC_PREFIX = "enc:v1:"
ENV_KEY_NAME = "ERP_SMTP_KEY"
ALLOWED_SECURITY_MODES: tuple[str, ...] = ("tls", "ssl")

ERR_CONNECT = "Sunucuya bağlanılamadı"
ERR_AUTH = "Kimlik doğrulama başarısız"
ERR_REJECTED = "Gönderim reddedildi"
ERR_TIMEOUT = "Zaman aşımı"

_BASE64_RE = re.compile(r"\b[A-Za-z0-9+/]{16,}={0,2}\b")
_AUTH_LINE_RE = re.compile(r"AUTH\s+\S+(?:\s+\S+)?", re.IGNORECASE)


class SmtpKeyMissingError(RuntimeError):
    """ERP_SMTP_KEY ortam değişkeni tanımlı değil veya geçersiz Fernet anahtarı."""


class SmtpPasswordDecryptError(RuntimeError):
    """Kayıtlı şifreli parola aktif ERP_SMTP_KEY ile çözülemedi."""


def get_fernet() -> Fernet:
    """Sunucu ortam değişkeninden (ERP_SMTP_KEY) Fernet örneği döndürür."""
    raw_key = (os.environ.get(ENV_KEY_NAME) or "").strip()
    if not raw_key:
        raise SmtpKeyMissingError(
            "Şifreleme anahtarı tanımlı değil, hiçbir değişiklik kaydedilmedi"
        )
    try:
        return Fernet(raw_key.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise SmtpKeyMissingError(
            "Şifreleme anahtarı tanımlı değil, hiçbir değişiklik kaydedilmedi"
        ) from exc


def is_encrypted_password(stored: str | None) -> bool:
    return bool(stored and stored.startswith(ENC_PREFIX))


def encrypt_smtp_password(plain_or_enc: str) -> str:
    """Düz metin SMTP parolasını enc:v1: önekiyle Fernet şifreli hale getirir (idempotent)."""
    if not plain_or_enc:
        return ""
    if is_encrypted_password(plain_or_enc):
        return plain_or_enc
    token = get_fernet().encrypt(plain_or_enc.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_smtp_password(stored: str | None) -> str:
    """Veritabanındaki parolayı çözer. enc:v1: ile başlamayan eski düz metin kayıtlarla uyumludur."""
    if not stored:
        return ""
    if not is_encrypted_password(stored):
        return stored
    token = stored[len(ENC_PREFIX) :].encode("ascii")
    try:
        fernet = get_fernet()
        return fernet.decrypt(token).decode("utf-8")
    except (InvalidToken, SmtpKeyMissingError, Exception) as exc:  # noqa: BLE001
        raise SmtpPasswordDecryptError("SMTP parolası yeniden girilmeli") from exc


def sanitize_smtp_log(detail: str, secrets: Iterable[str] = ()) -> str:
    """Sunucu loguna yazılacak SMTP/IMAP hata metninden parola ve base64 kalıplarını temizler (maks. 160 karakter)."""
    cleaned = str(detail or "")
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "***")
    cleaned = _AUTH_LINE_RE.sub("AUTH ***", cleaned)
    cleaned = _BASE64_RE.sub("***", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > 160:
        cleaned = cleaned[:157] + "..."
    return cleaned


def classify_smtp_error(exc: BaseException) -> str:
    """Ham SMTP/SSL/ağ istisnasını kullanıcıya güvenli 4 hata sınıfından birine dönüştürür."""
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return ERR_TIMEOUT
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ERR_AUTH
    if isinstance(
        exc,
        (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError),
    ):
        return ERR_REJECTED
    if isinstance(exc, (ssl.SSLError, ConnectionError, OSError, smtplib.SMTPException)):
        return ERR_CONNECT
    return ERR_CONNECT
