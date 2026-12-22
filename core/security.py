"""MermerERP çekirdek güvenlik katmanı: CSRF, HTTP başlıkları, brute-force koruması ve hata yönetimi."""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from typing import Any

from flask import (
    Flask,
    Response,
    current_app,
    jsonify,
    render_template,
    request,
    session,
)
from werkzeug.exceptions import InternalServerError, NotFound, RequestEntityTooLarge

from core.config import Config, is_production_env

CSRF_SESSION_KEY = "_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
CSRF_FORM_FIELD = "_csrf"
MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

DEFAULT_LOGIN_MAX_ATTEMPTS = 5
DEFAULT_LOGIN_LOCKOUT_SECONDS = 300  # 5 dakika


# ============================================================================
# 1. CSRF KORUMASI
# ============================================================================


def get_csrf_token() -> str:
    """Aktif oturum için kriptografik CSRF belirteci üretir veya mevcut olanı döndürür."""
    token = session.get(CSRF_SESSION_KEY)
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_hex(32)
        session[CSRF_SESSION_KEY] = token
    return token


def rotate_csrf_token() -> str:
    """Oturumun CSRF belirtecini yeniler (başarılı giriş sonrası çağrılır)."""
    token = secrets.token_hex(32)
    session[CSRF_SESSION_KEY] = token
    return token


def is_csrf_enabled(app_config: dict[str, Any]) -> bool:
    """Aktif uygulama yapılandırmasında CSRF doğrulamasının açık olup olmadığını döndürür."""
    if "CSRF_ENABLED" in app_config and app_config["CSRF_ENABLED"] is not None:
        return bool(app_config["CSRF_ENABLED"])
    if "WTF_CSRF_ENABLED" in app_config and app_config["WTF_CSRF_ENABLED"] is not None:
        return bool(app_config["WTF_CSRF_ENABLED"])
    if app_config.get("TESTING"):
        return False
    return True


def wants_json_response() -> bool:
    """İsteğin JSON yanıt bekleyip beklemediğini belirler."""
    if request.path.startswith("/api/"):
        return True
    if request.is_json:
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return (
        best == "application/json"
        and request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]
    )


def _extract_submitted_csrf_token() -> str | None:
    """İstek başlığından (X-CSRF-Token) veya form alanından (_csrf) CSRF belirtecini okur."""
    header_token = request.headers.get(CSRF_HEADER_NAME)
    if header_token:
        return header_token.strip()
    form_token = request.form.get(CSRF_FORM_FIELD)
    if form_token:
        return form_token.strip()
    return None


def validate_csrf_request():
    """Tüm mutating (POST/PUT/PATCH/DELETE) isteklerde CSRF belirtecini sabit-zamanlı doğrular."""
    if request.method.upper() not in MUTATING_METHODS:
        return None
    if not is_csrf_enabled(current_app.config):
        return None

    expected = session.get(CSRF_SESSION_KEY)
    provided = _extract_submitted_csrf_token()
    if (
        isinstance(expected, str)
        and isinstance(provided, str)
        and expected
        and provided
        and hmac.compare_digest(expected, provided)
    ):
        return None

    if wants_json_response():
        return (
            jsonify(
                {
                    "ok": False,
                    "error": "Güvenlik doğrulaması (CSRF) başarısız oldu. Lütfen sayfayı yenileyip tekrar deneyin.",
                }
            ),
            403,
        )
    return (
        render_template(
            "403.html",
            required_module="csrf",
            required_action="yazma",
            error_message=(
                "Güvenlik doğrulaması (CSRF) başarısız oldu. "
                "Lütfen sayfayı yenileyip işleminizi tekrar deneyiniz."
            ),
        ),
        403,
    )


# ============================================================================
# 2. GİRİŞ BRUTE-FORCE KORUMASI (IP + KULLANICI ADI BAZLI BELLEK İÇİ SAYAÇ)
# ============================================================================


class LoginAttemptTracker:
    """IP ve kullanıcı adı bazlı başarısız giriş sayacı ve geçici kilitleme yöneticisi."""

    def __init__(
        self,
        *,
        max_attempts: int = DEFAULT_LOGIN_MAX_ATTEMPTS,
        lockout_seconds: int = DEFAULT_LOGIN_LOCKOUT_SECONDS,
    ) -> None:
        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self._lock = threading.Lock()
        # key -> {"count": int, "locked_until": float}
        self._records: dict[tuple[str, str], dict[str, float | int]] = {}

    @staticmethod
    def _make_key(ip: str | None, username: str | None) -> tuple[str, str]:
        clean_ip = (ip or "unknown").strip() or "unknown"
        clean_user = (username or "").strip().lower()
        return clean_ip, clean_user

    def is_locked(
        self,
        ip: str | None,
        username: str | None,
        *,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Belirtilen IP + kullanıcı adı çiftinin kilitli olup olmadığını ve kalan saniyeyi döndürür."""
        ts = time.monotonic() if now is None else now
        key = self._make_key(ip, username)
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                return False, 0
            locked_until = float(rec.get("locked_until", 0.0))
            if locked_until > ts:
                return True, max(1, int(locked_until - ts))
            if locked_until > 0.0:
                # Kilit süresi dolmuş -> sayacı sıfırla
                self._records.pop(key, None)
            return False, 0

    def record_failure(
        self,
        ip: str | None,
        username: str | None,
        *,
        max_attempts: int | None = None,
        lockout_seconds: int | None = None,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Başarısız denemeyi kaydeder; eşiğe ulaşılırsa geçici kilit uygular."""
        ts = time.monotonic() if now is None else now
        limit = self.max_attempts if max_attempts is None else max(1, int(max_attempts))
        duration = self.lockout_seconds if lockout_seconds is None else max(1, int(lockout_seconds))
        key = self._make_key(ip, username)

        with self._lock:
            rec = self._records.get(key)
            if rec is not None and float(rec.get("locked_until", 0.0)) <= ts and float(rec.get("locked_until", 0.0)) > 0.0:
                rec = None
                self._records.pop(key, None)

            if rec is None:
                rec = {"count": 0, "locked_until": 0.0}
                self._records[key] = rec

            count = int(rec["count"]) + 1
            rec["count"] = count
            if count >= limit:
                rec["locked_until"] = ts + duration
                return True, duration
            return False, 0

    def reset(self, ip: str | None, username: str | None) -> None:
        """Başarılı girişte IP + kullanıcı adı sayacını temizler."""
        key = self._make_key(ip, username)
        with self._lock:
            self._records.pop(key, None)

    def clear_all(self) -> None:
        """Tüm deneme kayıtlarını temizler (test izolasyonu için)."""
        with self._lock:
            self._records.clear()


login_attempt_tracker = LoginAttemptTracker()


# ============================================================================
# 3. HTTP GÜVENLİK BAŞLIKLARI & MERKEZİ HATA SAYFALARI
# ============================================================================


def _is_https_request() -> bool:
    """İsteğin HTTPS üzerinden (doğrudan veya reverse-proxy arkasından) gelip gelmediğini kontrol eder."""
    if request.is_secure:
        return True
    forwarded_proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    return forwarded_proto == "https"


def apply_security_headers(response: Response) -> Response:
    """Tüm HTTP yanıtlarına temel güvenlik başlıklarını ekler."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if _is_https_request():
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )
    return response


def validate_secret_key(app: Flask) -> None:
    """SECRET_KEY güvenlik denetimi.

    Üretim ortamında (`ORTAM=uretim` / `FLASK_ENV=production`) boş veya varsayılan anahtar ile
    uygulama **açılmaz** (`RuntimeError`). Geliştirme ortamında yalnızca uyarı verilir.
    """
    secret_key = str(app.config.get("SECRET_KEY") or "").strip()
    is_weak = (not secret_key) or (secret_key == Config.DEFAULT_SECRET_KEY)
    if not is_weak:
        return
    if is_production_env(str(app.config.get("ENV", "") or "")):
        raise RuntimeError(
            "GÜVENLİK HATASI: Üretim ortamında FLASK_SECRET_KEY boş veya varsayılan geliştirme değerinde. "
            "Uygulama başlatılmadı. Lütfen .env dosyasında güçlü ve rastgele bir FLASK_SECRET_KEY tanımlayınız "
            "(python -c \"import secrets; print(secrets.token_hex(32))\")."
        )
    app.logger.warning(
        "GÜVENLİK UYARISI: Varsayılan geliştirme FLASK_SECRET_KEY değeri kullanılıyor. "
        "Üretime geçmeden önce .env dosyasında güçlü bir FLASK_SECRET_KEY tanımlayınız."
    )


def _render_error_response(
    status_code: int,
    title: str,
    message: str,
):
    """HTML veya JSON formatında stack trace sızdırmayan merkezi hata yanıtı üretir."""
    if wants_json_response():
        return jsonify({"ok": False, "error": message, "status": status_code}), status_code
    return (
        render_template(
            "error.html",
            status_code=status_code,
            error_title=title,
            error_message=message,
        ),
        status_code,
    )


def init_app_security(app: Flask) -> None:
    """Flask uygulamasına CSRF, güvenlik başlıkları ve merkezi hata sayfalarını bağlar."""
    app.jinja_env.globals["csrf_token"] = get_csrf_token

    validate_secret_key(app)

    @app.before_request
    def enforce_csrf_protection():
        return validate_csrf_request()

    @app.after_request
    def set_security_headers(response: Response) -> Response:
        return apply_security_headers(response)

    @app.errorhandler(404)
    def handle_not_found(_exc: NotFound):
        return _render_error_response(
            404,
            "Sayfa Bulunamadı",
            "Aradığınız sayfa veya kayıt bulunamadı ya da taşınmış olabilir.",
        )

    @app.errorhandler(413)
    def handle_request_entity_too_large(_exc: RequestEntityTooLarge):
        max_bytes = app.config.get("MAX_CONTENT_LENGTH") or Config.MAX_CONTENT_LENGTH
        max_mb = max(1, int(max_bytes // (1024 * 1024)))
        return _render_error_response(
            413,
            "İstek Boyutu Çok Büyük",
            f"Gönderdiğiniz dosya veya form verisi izin verilen {max_mb} MB üst sınırını aşıyor.",
        )

    @app.errorhandler(500)
    def handle_internal_server_error(exc: InternalServerError):
        app.logger.exception("Beklenmeyen sunucu hatası (500): %s", exc)
        try:
            from core.database import get_db

            db = get_db()
            if db is not None:
                db.rollback()
        except Exception:
            pass
        return _render_error_response(
            500,
            "Sunucu Hatası",
            "İşleminiz sırasında beklenmeyen bir sunucu hatası oluştu. Lütfen tekrar deneyiniz.",
        )
