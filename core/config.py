"""MermerERP ortam değişkenleri ve merkezi uygulama yapılandırması."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


PRODUCTION_ENV_VALUES: frozenset[str] = frozenset({"uretim", "üretim", "production", "prod"})


def is_production_env(env_value: str | None = None) -> bool:
    """`ORTAM=uretim` veya `FLASK_ENV=production` (ya da verilen ENV değeri) üretim ortamı sayılır."""
    candidates = [env_value, os.getenv("ORTAM"), os.getenv("FLASK_ENV"), os.getenv("ENV")]
    return any((c or "").strip().lower() in PRODUCTION_ENV_VALUES for c in candidates)


class Config:
    """Flask ve SQLAlchemy uygulama yapılandırması."""

    APP_NAME: str = "MermerERP"
    APP_SUBTITLE: str = "Kurumsal Kaynak Planlama"
    APP_VERSION: str = "0.1.0"

    DEFAULT_SECRET_KEY: str = "mermer-erp-dev-secret-change-in-production"
    SECRET_KEY: str = os.getenv("FLASK_SECRET_KEY", DEFAULT_SECRET_KEY)
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://postgres:postgres@localhost:5432/mermer_erp",
    )

    DEBUG: bool = _parse_bool_env("FLASK_DEBUG", False)
    ENV: str = (os.getenv("ORTAM") or os.getenv("FLASK_ENV") or os.getenv("ENV") or "development").strip().lower()
    HOST: str = os.getenv("FLASK_HOST", "127.0.0.1")
    PORT: int = int(os.getenv("FLASK_PORT", "5000"))

    # Güvenli Oturum Çerezi (Session Cookie) ve İstek Boyut Limiti
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str = "Lax"
    SESSION_COOKIE_SECURE: bool = _parse_bool_env(
        "SESSION_COOKIE_SECURE",
        default=(not DEBUG and ENV in PRODUCTION_ENV_VALUES),
    )
    PERMANENT_SESSION_LIFETIME: timedelta = timedelta(hours=12)
    MAX_CONTENT_LENGTH: int = 20 * 1024 * 1024  # 20 MB

    SQLALCHEMY_ECHO: bool = os.getenv("SQLALCHEMY_ECHO", "0").strip().lower() in {"1", "true", "yes"}
    UPLOAD_DIR: Path = Path(os.getenv("MERMER_UPLOAD_DIR", str(BASE_DIR / "uploads" / "belgeler")))
    UPLOADS_ROOT_DIR: Path = Path(os.getenv("MERMER_UPLOADS_ROOT_DIR", str(BASE_DIR / "uploads")))
    BACKUP_DIR: Path = Path(os.getenv("MERMER_BACKUP_DIR", str(BASE_DIR / "backups")))
    BACKUP_CLOUD_ENABLED: bool = os.getenv("BACKUP_CLOUD_ENABLED", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    BACKUP_RCLONE_REMOTE: str = os.getenv("BACKUP_RCLONE_REMOTE", "").strip()
    BACKUP_RCLONE_CRYPT_MODE: bool = _parse_bool_env("BACKUP_RCLONE_CRYPT_MODE", False)
    BACKUP_GPG_PASSPHRASE: str = os.getenv("BACKUP_GPG_PASSPHRASE", "").strip()
    BACKUP_GPG_RECIPIENT: str = os.getenv("BACKUP_GPG_RECIPIENT", "").strip()
    BACKUP_RETENTION_DAYS: int = max(1, int(os.getenv("BACKUP_RETENTION_DAYS", "30") or "30"))
    # P0-7: 5–10 Yıllık Yasal Arşiv Yedeği Katmanı (VUK md. 253 min 1825 gün / TTK md. 82 varsayılan 3650 gün)
    BACKUP_ARCHIVE_ENABLED: bool = _parse_bool_env("BACKUP_ARCHIVE_ENABLED", True)
    BACKUP_ARCHIVE_RETENTION_DAYS: int = max(
        1825,
        min(7300, int(os.getenv("BACKUP_ARCHIVE_RETENTION_DAYS", "3650") or "3650")),
    )
    BACKUP_ARCHIVE_CADENCE: str = (
        os.getenv("BACKUP_ARCHIVE_CADENCE", "monthly") or "monthly"
    ).strip().lower()
    BACKUP_ARCHIVE_IMMUTABLE: bool = _parse_bool_env("BACKUP_ARCHIVE_IMMUTABLE", True)
    BACKUP_ARCHIVE_RCLONE_REMOTE: str = os.getenv("BACKUP_ARCHIVE_RCLONE_REMOTE", "").strip()
    MAX_ATTACHMENT_BYTES: int = 15 * 1024 * 1024  # 15 MB

    # Türkiye KDV Beyanname Takvimi: Takip eden ayın 28'i geçildiğinde (gun >= 29) önceki ay otomatik kilitlenir
    OTOMATIK_KDV_KILIT_GUNU: int = max(
        1, min(31, int(os.getenv("OTOMATIK_KDV_KILIT_GUNU", "29") or "29"))
    )
