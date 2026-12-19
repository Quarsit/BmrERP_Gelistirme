"""Faz 4A — Satış Faturası modül kayıt tanımı."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, SearchSpec, TileSpec
from core.utils import format_tr_number
from modules.fatura import models as _models  # noqa: F401 - Base.metadata kaydı için
from modules.fatura.routes import fatura_bp
from modules.fatura.services import (
    get_fatura_kpi_summary,
    search_fatura_for_global_search,
)


def _count_invoices(db: Session) -> int:
    kpi = get_fatura_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["onayli_count"])


def _footer_invoices(db: Session) -> str:
    kpi = get_fatura_kpi_summary(db, firma_id=get_active_firma_id())
    totals = kpi.get("totals_by_pb") or {}
    if totals:
        parts = [f"{format_tr_number(v, 2)} {pb}" for pb, v in sorted(totals.items())]
        return " • ".join(parts[:2])
    return f"Taslak: {kpi['taslak_count']} fatura"


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="fatura",
        name="Satış Faturaları",
        group="Satış & İhracat",
        description="İhracat ve yurt içi satış faturaları ile otomatik müşteri cari borç entegrasyonu",
        blueprint=fatura_bp,
        order=38,
        tiles=[
            TileSpec(
                key="fatura",
                title="Satış Faturaları",
                subtitle="İhracat (%0 KDV) & yurt içi fatura, otomatik cari borç",
                endpoint="fatura.faturalar_list",
                icon="document",
                footer="Faturalama & Cari",
                unit="Onaylı Fatura",
                accent="blue",
                count_fn=_count_invoices,
                footer_fn=_footer_invoices,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
        ],
        search_providers=[
            SearchSpec(
                key="fatura",
                title="Satış Faturaları",
                permission_key="finans",
                search_fn=search_fatura_for_global_search,
            ),
        ],
    )
