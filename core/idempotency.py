"""Yinelenen İstek Kalkanı (Idempotency Key): kritik finansal POST işlemlerinde çift gönderimi engeller.

Kullanım::

    @finans_bp.route("/yeni", methods=["GET", "POST"])
    @require_permission("finans", "yazma")
    @idempotent_post
    def hareket_create(): ...

İstemci (static/js/fiori.js) ``data-idempotent`` formlarına sayfa yüklenişinde tekil ``_idem`` gizli alanı
ekler; fetch/XHR istemcileri ``X-Idempotency-Key`` başlığı gönderebilir. Anahtar yoksa dekoratör şeffaftır.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import wraps
from typing import Any
from urllib.parse import urlparse

from flask import current_app, jsonify, redirect, request
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id, get_current_user
from core.database import apply_for_update, get_db
from core.models import IstekIzi
from core.utils import flash_warning

logger = logging.getLogger(__name__)

IDEM_FORM_FIELD = "_idem"
IDEM_HEADER_NAME = "X-Idempotency-Key"
IDEM_RETENTION_DAYS = 7
_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{8,64}$")

DUPLICATE_MESSAGE = (
    "Bu işlem daha önce gönderildi; mükerrer kayıt oluşmaması için tekrar işlenmedi. "
    "Sonucu ilgili listeden kontrol ediniz."
)


def extract_idempotency_key() -> str | None:
    """İstek başlığından veya form alanından geçerli idempotency anahtarını okur."""
    raw = request.headers.get(IDEM_HEADER_NAME) or request.form.get(IDEM_FORM_FIELD) or ""
    raw = raw.strip()
    return raw if _KEY_RE.match(raw) else None


def _scope_filters(firma_id: int | None, kullanici_id: int | None, anahtar: str, uc_nokta: str):
    return (
        IstekIzi.firma_id.is_(None) if firma_id is None else IstekIzi.firma_id == firma_id,
        IstekIzi.kullanici_id.is_(None)
        if kullanici_id is None
        else IstekIzi.kullanici_id == kullanici_id,
        IstekIzi.anahtar == anahtar,
        IstekIzi.uc_nokta == uc_nokta,
    )


def claim_request(
    session: Session,
    *,
    anahtar: str,
    uc_nokta: str,
    firma_id: int | None,
    kullanici_id: int | None,
) -> bool:
    """Anahtarı (firma + kullanıcı + uç nokta kapsamında) rezerve eder. Daha önce alındıysa False döner."""
    cutoff = datetime.now(UTC) - timedelta(days=IDEM_RETENTION_DAYS)
    session.execute(delete(IstekIzi).where(IstekIzi.olusturma_zamani < cutoff))

    check_stmt = select(IstekIzi.id).where(
        *_scope_filters(firma_id, kullanici_id, anahtar, uc_nokta)
    )
    if firma_id is None or kullanici_id is None:
        check_stmt = apply_for_update(session, check_stmt)
    existing = session.scalar(check_stmt)
    if existing is not None:
        session.rollback()
        return False
    session.add(
        IstekIzi(firma_id=firma_id, kullanici_id=kullanici_id, anahtar=anahtar, uc_nokta=uc_nokta)
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return False
    return True


def finalize_request(
    session: Session,
    *,
    anahtar: str,
    uc_nokta: str,
    firma_id: int | None,
    kullanici_id: int | None,
    durum_kodu: int,
    keep: bool,
) -> None:
    """İşlem sonucunu kaydeder; başarısız/doğrulama hatalı isteklerde anahtarı serbest bırakır."""
    try:
        filters = _scope_filters(firma_id, kullanici_id, anahtar, uc_nokta)
        if keep:
            rec = session.scalar(select(IstekIzi).where(*filters))
            if rec is not None:
                rec.durum_kodu = durum_kodu
        else:
            session.execute(delete(IstekIzi).where(*filters))
        session.commit()
    except Exception as exc:  # noqa: BLE001 - izleme hatası iş akışını bozmamalı
        session.rollback()
        logger.warning(
            "Idempotency finalize_request failed (anahtar=%s, uc_nokta=%s): %s",
            anahtar,
            uc_nokta,
            exc,
        )


def _safe_back_url() -> str:
    ref = request.referrer or ""
    parsed = urlparse(ref)
    if ref and parsed.netloc == request.host:
        return ref
    return "/"


def idempotent_post(view: Callable[..., Any]) -> Callable[..., Any]:
    """POST isteğini idempotency anahtarıyla korur (anahtar yoksa doğrudan çalışır)."""

    @wraps(view)
    def wrapper(*args: Any, **kwargs: Any):
        if request.method != "POST":
            return view(*args, **kwargs)
        anahtar = extract_idempotency_key()
        if anahtar is None:
            return view(*args, **kwargs)

        db = get_db()
        user = get_current_user()
        firma_id = get_active_firma_id()
        kullanici_id = user.id if user is not None else None
        uc_nokta = (request.endpoint or request.path)[:120]

        if not claim_request(
            db, anahtar=anahtar, uc_nokta=uc_nokta, firma_id=firma_id, kullanici_id=kullanici_id
        ):
            if request.is_json or request.headers.get(IDEM_HEADER_NAME):
                return jsonify({"ok": False, "error": DUPLICATE_MESSAGE, "duplicate": True}), 409
            flash_warning(DUPLICATE_MESSAGE)
            return redirect(_safe_back_url(), code=303)

        try:
            rv = view(*args, **kwargs)
            response = current_app.make_response(rv)
        except Exception:
            finalize_request(
                db,
                anahtar=anahtar,
                uc_nokta=uc_nokta,
                firma_id=firma_id,
                kullanici_id=kullanici_id,
                durum_kodu=500,
                keep=False,
            )
            raise
        finalize_request(
            db,
            anahtar=anahtar,
            uc_nokta=uc_nokta,
            firma_id=firma_id,
            kullanici_id=kullanici_id,
            durum_kodu=response.status_code,
            keep=300 <= response.status_code < 400,
        )
        return response

    return wrapper
