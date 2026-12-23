"""MermerERP başlangıç (baseline) şema revizyonu.

Halihazırda çalışan PostgreSQL ve SQLite veritabanlarını bozmadan Alembic'e geçiş sağlar:
- Mevcut canlı veritabanlarında `alembic stamp head` ile hiçbir tabloya dokunulmadan sürüm işaretlenir
  (veya yanlışlıkla `upgrade head` çalıştırılsa bile `checkfirst=True` sayesinde mevcut tablolar korunur).
- Boş bir veritabanında `alembic upgrade head` çalıştırıldığında tüm güncel ORM tabloları oluşturulur.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-23 00:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _get_metadata():
    import core.models  # noqa: F401
    from core.database import Base
    from modules import register_all_modules

    register_all_modules()
    return Base.metadata


def upgrade() -> None:
    """Boş veritabanında eksik tabloları idempotent (`checkfirst=True`) oluşturur; mevcut DB'yi bozmaz."""
    bind = op.get_bind()
    metadata = _get_metadata()
    metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    """Baseline öncesi sürüm bulunmadığından mevcut üretim verilerini korumak adına tablo silmez."""
    # Güvenlik notu: Baseline revizyonunun geri alınması (downgrade base) canlı veritabanındaki
    # tüm ERP tablolarını düşüreceğinden yıkıcı DROP işlemi bilinçli olarak çalıştırılmaz.
    pass
