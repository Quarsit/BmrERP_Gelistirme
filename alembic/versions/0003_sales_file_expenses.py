"""Satış dosyası gider bağlama alanlarını (`siparis_id`, `sevkiyat_id`, `gider_turu`) idempotent ekler.

Revision ID: 0003_sales_file_expenses
Revises: 0002_gtip_and_sha256
Create Date: 2026-12-31 01:46:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003_sales_file_expenses"
down_revision: str | None = "0002_gtip_and_sha256"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TARGET_TABLES: tuple[str, ...] = ("kasa_banka_hareketleri", "gelen_faturalar")
_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("siparis_id", sa.Integer()),
    ("sevkiyat_id", sa.Integer()),
    ("gider_turu", sa.String(length=32)),
)


def _column_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def _index_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {ix["name"] for ix in inspector.get_indexes(table_name) if ix.get("name")}


def upgrade() -> None:
    """`kasa_banka_hareketleri` ve `gelen_faturalar` tablolarına opsiyonel gider bağlama alanlarını ekler."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table_name in _TARGET_TABLES:
        if table_name not in tables:
            continue
        cols = _column_names(inspector, table_name)
        for col_name, col_type in _COLUMNS:
            if col_name not in cols:
                op.add_column(
                    table_name,
                    sa.Column(col_name, col_type, nullable=True),
                )
            ix_name = f"ix_{table_name}_{col_name}"
            if ix_name not in _index_names(inspector, table_name):
                op.create_index(ix_name, table_name, [col_name], unique=False)


def downgrade() -> None:
    """Eklenen `siparis_id`, `sevkiyat_id` ve `gider_turu` kolon/indekslerini güvenli şekilde kaldırır."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table_name in reversed(_TARGET_TABLES):
        if table_name not in tables:
            continue
        existing_ix = _index_names(inspector, table_name)
        existing_cols = _column_names(inspector, table_name)
        with op.batch_alter_table(table_name) as batch_op:
            for col_name, _ in reversed(_COLUMNS):
                ix_name = f"ix_{table_name}_{col_name}"
                if ix_name in existing_ix:
                    batch_op.drop_index(ix_name)
                if col_name in existing_cols:
                    batch_op.drop_column(col_name)
