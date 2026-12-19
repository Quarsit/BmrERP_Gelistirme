"""Faz 4B — Sipariş & Sevkiyat Bazlı Gerçek Kârlılık Analizi modül kayıt tanımı."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.inventory import list_profitability_rows
from core.registry import ModuleSpec, TileSpec
from core.utils import format_tr_number
from modules.rapor.routes import rapor_bp


def _count_profitability_shipments(db: Session) -> int:
    data = list_profitability_rows(db, firma_id=get_active_firma_id())
    return len(data["rows"])


def _footer_profitability_margin(db: Session) -> str:
    data = list_profitability_rows(db, firma_id=get_active_firma_id())
    return (
        f"Brüt Kâr: ${format_tr_number(data['toplam_kar_usd'], 2)} "
        f"(%{format_tr_number(data['ortalama_marj'], 1)})"
    )


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="rapor",
        name="Kârlılık Analizi",
        group="Finans & Muhasebe",
        description="Tamamlanan sipariş ve sevkiyatların giydirilmiş maliyet bazlı gerçek kâr-zarar analizi",
        blueprint=rapor_bp,
        order=48,
        tiles=[
            TileSpec(
                key="karlilik",
                title="Kârlılık Analizi",
                subtitle="Sipariş & sevkiyat bazlı giydirilmiş maliyet ve brüt kâr marjı",
                endpoint="rapor.karlilik_raporu",
                icon="sparkles",
                footer="Gerçek Kâr-Zarar",
                unit="Sevk Edilen",
                accent="amber",
                count_fn=_count_profitability_shipments,
                footer_fn=_footer_profitability_margin,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="stok_maliyet",
            ),
        ],
    )
