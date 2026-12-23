"""MermerERP Alembic çalışma ortamı (env.py).

- Veritabanı bağlantı URL'sini öncelikle `-x db_url=...` / `alembic.ini` override'ından,
  yoksa ortam değişkeninden (`DATABASE_URL`) ve `core.config.Config.DATABASE_URL` üzerinden alır.
- Çekirdek (`core.models`) ve tüm iş modüllerindeki (`modules.*.models`) SQLAlchemy 2.0
  ORM modellerini eksiksiz yükleyerek `Base.metadata` olarak `target_metadata`'ya bağlar.
- Hem PostgreSQL hem de SQLite (`render_as_batch=True`) üzerinde güvenli çalışır.
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from sqlalchemy import engine_from_config, pool

from alembic import context

# Proje kök dizinini sys.path içine ekle
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import core.models  # noqa: E402, F401
from core.config import Config  # noqa: E402
from core.database import Base  # noqa: E402
from modules import register_all_modules  # noqa: E402

# Modül içi ORM modellerinin (fatura, gelen_fatura, ortaklik, sevkiyat, siparis, stok, uretim vb.)
# Base.metadata üzerine eksiksiz kaydolmasını garanti et
register_all_modules()

config = context.config

if config.config_file_name is not None and not config.attributes.get("skip_logging_config"):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def resolve_database_url() -> str:
    """Aktif veritabanı URL'sini öncelik sırasıyla çözümler."""
    x_args = context.get_x_argument(as_dictionary=True)
    if x_args.get("db_url"):
        return str(x_args["db_url"]).strip()

    configured_url = (config.get_main_option("sqlalchemy.url") or "").strip()
    if configured_url:
        return configured_url

    env_url = (os.getenv("DATABASE_URL") or "").strip()
    if env_url:
        return env_url

    return Config.DATABASE_URL


def run_migrations_offline() -> None:
    """'Offline' modda (canlı DB bağlantısı açmadan SQL üretimi) göçleri çalıştırır."""
    url = resolve_database_url()
    is_sqlite = url.startswith("sqlite")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=is_sqlite,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """'Online' modda (Engine / Connection üzerinden) göçleri çalıştırır."""
    connectable = config.attributes.get("connection")

    if connectable is None:
        section = config.get_section(config.config_ini_section, {}) or {}
        section["sqlalchemy.url"] = resolve_database_url()
        connectable = engine_from_config(
            section,
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
            future=True,
        )
        with connectable.connect() as connection:
            is_sqlite = connection.dialect.name == "sqlite"
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
                render_as_batch=is_sqlite,
            )
            with context.begin_transaction():
                context.run_migrations()
    else:
        is_sqlite = connectable.dialect.name == "sqlite"
        context.configure(
            connection=connectable,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
