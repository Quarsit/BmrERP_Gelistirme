"""Faz 3 — Üretim & Fason Takibi modül kayıt tanımı (Launchpad, Menü, Global Arama)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, SearchSpec, TileSpec
from core.utils import format_tr_number
from modules.uretim import models as _models  # noqa: F401 - Base.metadata kaydı için
from modules.uretim.routes import uretim_bp
from modules.uretim.services import get_uretim_kpi_summary, search_uretim_for_global_search


def _count_active_cutting(db: Session) -> int:
    kpi = get_uretim_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["kesimde_count"])


def _count_ready_blocks(db: Session) -> int:
    from core.inventory import list_cuttable_blocks_for_company

    blocks = list_cuttable_blocks_for_company(db, get_active_firma_id())
    return len(blocks)


def _footer_total_production(db: Session) -> str:
    kpi = get_uretim_kpi_summary(db, firma_id=get_active_firma_id())
    return (
        f"Üretim: {format_tr_number(kpi['toplam_m2'], 2)} m² "
        f"({kpi['toplam_plaka']} plaka)"
    )


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="uretim",
        name="Üretim & Fason İmalat",
        group="Üretim & Fason İmalat",
        description="Blok kesim, fason atölye takibi, tekil plaka üretimi, fire ve giydirilmiş maliyet dağıtımı",
        blueprint=uretim_bp,
        order=25,
        tiles=[
            TileSpec(
                key="uretim_emirleri",
                title="Üretim & Fason İmalat",
                subtitle="Blok kesim emirleri, tekil plaka üretimi & fire takibi",
                endpoint="uretim.uretim_list",
                icon="stone",
                footer="Üretim: 0,00 m²",
                unit="Kesimde Blok",
                accent="amber",
                count_fn=_count_active_cutting,
                footer_fn=_footer_total_production,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="uretim",
            ),
            TileSpec(
                key="yeni_kesim_emri",
                title="Yeni Kesim Emri",
                subtitle="Stoktaki bloktan yeni kesim / fason emri başlat",
                endpoint="uretim.uretim_create",
                icon="cube",
                footer="Hızlı Blok Kesim Başlatma",
                unit="Hazır Blok",
                accent="teal",
                count_fn=_count_ready_blocks,
                show_on_launchpad=False,
                show_in_nav=False,
                permission_key="uretim",
            ),
        ],
        search_providers=[
            SearchSpec(
                key="uretim_emirleri",
                title="Üretim & Fason İmalat",
                permission_key="uretim",
                search_fn=search_uretim_for_global_search,
            ),
        ],
    )
