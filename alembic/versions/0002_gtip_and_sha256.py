"""Eksik olabilecek 7 `gtip_kodu` kolonu ve `belge_ekleri.sha256` kolonunu idempotent ekler.

Revision ID: 0002_gtip_and_sha256
Revises: 0001_baseline
Create Date: 2026-12-30 17:21:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002_gtip_and_sha256"
down_revision: str | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GTIP_COLUMNS: tuple[tuple[str, bool], ...] = (
    ("urunler", True),
    ("stok_lotlari", True),
    ("siparisler", True),
    ("siparis_kalemleri", False),
    ("faturalar", True),
    ("fatura_kalemleri", False),
    ("sevkiyatlar", True),
)


def _column_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def _index_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {ix["name"] for ix in inspector.get_indexes(table_name) if ix.get("name")}


def upgrade() -> None:
    """Eksik `gtip_kodu` (7 tablo) ve `belge_ekleri.sha256` kolonlarını güvenli şekilde ekler."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    for table_name, indexed in _GTIP_COLUMNS:
        if table_name not in tables:
            continue
        cols = _column_names(inspector, table_name)
        if "gtip_kodu" not in cols:
            op.add_column(
                table_name,
                sa.Column("gtip_kodu", sa.String(length=32), nullable=True),
            )
        if indexed:
            ix_name = f"ix_{table_name}_gtip_kodu"
            if ix_name not in _index_names(inspector, table_name):
                op.create_index(ix_name, table_name, ["gtip_kodu"], unique=False)

    if "belge_ekleri" in tables and "sha256" not in _column_names(inspector, "belge_ekleri"):
        op.add_column(
            "belge_ekleri",
            sa.Column("sha256", sa.String(length=64), nullable=True),
        )


def downgrade() -> None:
    """Eklenen `belge_ekleri.sha256` ve 7 `gtip_kodu` kolonunu güvenli şekilde geri alır."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "belge_ekleri" in tables and "sha256" in _column_names(inspector, "belge_ekleri"):
        with op.batch_alter_table("belge_ekleri") as batch_op:
            batch_op.drop_column("sha256")

    for table_name, indexed in reversed(_GTIP_COLUMNS):
        if table_name not in tables:
            continue
        ix_name = f"ix_{table_name}_gtip_kodu"
        has_index = indexed and ix_name in _index_names(inspector, table_name)
        has_col = "gtip_kodu" in _column_names(inspector, table_name)
        if not has_index and not has_col:
            continue
        with op.batch_alter_table(table_name) as batch_op:
            if has_index:
                batch_op.drop_index(ix_name)
            if has_col:
                batch_op.drop_column("gtip_kodu")
