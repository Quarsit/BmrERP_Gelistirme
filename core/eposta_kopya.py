"""Tekil IMAP Gönderilmiş (\\Sent) klasörü kopyalama işlevi (sızıntı korumalı)."""

from __future__ import annotations

import imaplib
import logging
import re
import ssl
from typing import Any

from core.smtp_guvenlik import (
    ERR_AUTH,
    ERR_CONNECT,
    classify_smtp_error,
    sanitize_smtp_log,
)

logger = logging.getLogger("mermererp.eposta")

IMAP_SENT_FALLBACK_FOLDERS: tuple[str, ...] = (
    "Sent",
    "INBOX.Sent",
    "Sent Items",
    "Gonderilmis",
)

_IMAP_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+"?(?P<delim>[^"\s]+)"?\s+(?P<name>.+)$')


def _parse_imap_mailbox_entry(raw_line: bytes | str) -> tuple[str, str]:
    line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
    m = _IMAP_LIST_RE.match(line.strip())
    if not m:
        return "", ""
    flags = m.group("flags") or ""
    name = (m.group("name") or "").strip().strip('"')
    return flags, name


def _classify_imap_error(exc: BaseException) -> str:
    if isinstance(exc, imaplib.IMAP4.error):
        low = str(exc).lower()
        if any(tok in low for tok in ("auth", "login", "password", "credential", "denied")):
            return ERR_AUTH
        return ERR_CONNECT
    return classify_smtp_error(exc)


def gonderilmis_klasorune_kopyala(
    account: Any,
    plain_password: str,
    raw_message: bytes,
) -> dict[str, str]:
    """Gönderilen MIME postasını IMAP \\Sent (veya yedek Sent) klasörüne kopyalar.

    Dönüş:
      {"durum": "basarili" | "basarisiz" | "denenmedi", "mesaj": "..."}

    Sunucunun klasör listesi yalnızca 'imap_hata' sunucu loguna yazılır; yanıta asla sızmaz.
    """
    imap_sunucu = (getattr(account, "imap_sunucu", None) or "").strip()
    if not imap_sunucu:
        return {"durum": "denenmedi", "mesaj": ""}

    imap_port = int(getattr(account, "imap_port", None) or 993)
    smtp_kullanici = (getattr(account, "smtp_kullanici", None) or "").strip()
    ctx = ssl.create_default_context()
    imap = None

    try:
        imap = imaplib.IMAP4_SSL(imap_sunucu, imap_port, ssl_context=ctx)
        imap.login(smtp_kullanici, plain_password)

        status, mailboxes = imap.list()
        sent_folder: str | None = None
        available_names: list[str] = []

        if status == "OK" and mailboxes:
            for item in mailboxes:
                flags, name = _parse_imap_mailbox_entry(item)
                if not name:
                    continue
                available_names.append(name)
                if "\\sent" in flags.lower():
                    sent_folder = name
                    break

        if sent_folder is None:
            lower_map = {n.lower(): n for n in available_names}
            for candidate in IMAP_SENT_FALLBACK_FOLDERS:
                if candidate.lower() in lower_map:
                    sent_folder = lower_map[candidate.lower()]
                    break

        if sent_folder is None:
            logger.warning(
                "imap_hata sebep=sent_klasoru_yok klasorler=%s",
                sanitize_smtp_log(", ".join(available_names[:10]), (plain_password,)),
            )
            return {"durum": "basarisiz", "mesaj": "Gönderilmiş klasörü bulunamadı"}

        app_status, _ = imap.append(sent_folder, "\\Seen", None, raw_message)
        if app_status != "OK":
            logger.warning(
                "imap_hata sebep=append_reddedildi klasor=%s",
                sanitize_smtp_log(sent_folder, (plain_password,)),
            )
            return {"durum": "basarisiz", "mesaj": "Sunucuya bağlanılamadı"}

        return {"durum": "basarili", "mesaj": "Gönderilmiş klasörüne kopyalandı"}
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "imap_hata detay=%s",
            sanitize_smtp_log(str(exc), (plain_password, smtp_kullanici)),
        )
        return {"durum": "basarisiz", "mesaj": _classify_imap_error(exc)}
    finally:
        if imap is not None:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass
