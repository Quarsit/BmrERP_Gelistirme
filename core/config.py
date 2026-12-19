"""MermerERP ortam değişkenleri ve merkezi uygulama yapılandırması."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Config:
    """Flask ve SQLAlchemy uygulama yapılandırması."""

    APP_NAME: str = "MermerERP"
    APP_SUBTITLE: str = "Kurumsal Kaynak Planlama"
    APP_VERSION: str = "0.1.0"

    SECRET_KEY: str = os.getenv("FLASK_SECRET_KEY", "mermer-erp-dev-secret-change-in-production")
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://postgres:postgres@localhost:5432/mermer_erp",
    )

    DEBUG: bool = os.getenv("FLASK_DEBUG", "0").strip().lower() in {"1", "true", "yes", "on"}
    HOST: str = os.getenv("FLASK_HOST", "127.0.0.1")
    PORT: int = int(os.getenv("FLASK_PORT", "5000"))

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
    BACKUP_RETENTION_DAYS: int = max(1, int(os.getenv("BACKUP_RETENTION_DAYS", "30") or "30"))
    MAX_ATTACHMENT_BYTES: int = 15 * 1024 * 1024  # 15 MB
