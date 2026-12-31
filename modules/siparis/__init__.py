"""Faz 2 — Sipariş & Proforma Yönetimi modül kayıt tanımı (Launchpad, Menü, Global Arama)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, SearchSpec, TileSpec
from core.utils import format_currency
from modules.siparis import models as _models  # noqa: F401 - Base.metadata kaydı
from modules.siparis.routes import siparis_bp
from modules.siparis.services import (
    count_open_siparisler_for_firma,
    get_siparis_kpi_summary,
    search_siparisler_for_global_search,
)


def _open_orders_count(db: Session) -> int:
    return count_open_siparisler_for_firma(db, get_active_firma_id())


def _open_orders_footer(db: Session) -> str:
    kpi = get_siparis_kpi_summary(db, firma_id=get_active_firma_id())
    parts = [
        format_currency(val, pb)
        for pb, val in sorted(kpi["acik_tutar_by_pb"].items())
        if val > 0
    ]
    if parts:
        return " • ".join(parts[:2])
    return f"{kpi['bekleyen_proforma']} Bekleyen Proforma"


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="siparis",
        name="Sipariş & Proforma",
        group="Satış & İhracat",
        description="Doğal taş ve ihracat proforma, kesin sipariş ve stok lot rezervasyon yönetimi",
        blueprint=siparis_bp,
        order=30,
        tiles=[
            TileSpec(
                key="siparisler",
                title="Sipariş & Proforma",
                subtitle="İhracat Proforma & Kesin Sipariş",
                endpoint="siparis.siparisler_list",
                icon="document",
                footer="Açık Siparişler",
                unit="Açık Belge",
                accent="teal",
                count_fn=_open_orders_count,
                footer_fn=_open_orders_footer,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="siparis",
            ),
            TileSpec(
                key="karlilik_raporu",
                title="Satış Kârlılık Raporu",
                subtitle="Sipariş Bazlı Gelir, Gider & Net Kâr",
                endpoint="siparis.karlilik_raporu",
                icon="chart",
                footer="Order-Level P&L",
                unit="Rapor",
                accent="teal",
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="siparis",
            ),
        ],
        search_providers=[
            SearchSpec(
                key="siparisler",
                title="Sipariş & Proforma",
                permission_key="siparis",
                search_fn=search_siparisler_for_global_search,
            ),
        ],
    )
