"""Çek & Senet Yönetimi modül kayıt tanımı."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, SearchSpec, TileSpec
from modules.ceksenet.routes import ceksenet_bp
from modules.ceksenet.services import (
    get_cek_senet_kpi_summary,
    search_ceksenet_for_global_search,
)


def _count_portfoy(db: Session) -> int:
    kpi = get_cek_senet_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["portfoy_alinan_count"] + kpi["odenecek_verilen_count"])


def _footer_ceksenet(db: Session) -> str:
    kpi = get_cek_senet_kpi_summary(db, firma_id=get_active_firma_id())
    return (
        f"7g Vade: {kpi['yaklasan_7_count']} • "
        f"Riskli: {kpi['riskli_count']} • "
        f"Toplam: {kpi['toplam_count']}"
    )


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="ceksenet",
        name="Çek & Senet Yönetimi",
        group="Finans & Muhasebe",
        description="Alınan ve verilen çek/senet portföyü, vade takibi, tahsilat, ciro ve karşılıksız yönetimi",
        blueprint=ceksenet_bp,
        order=46,
        tiles=[
            TileSpec(
                key="ceksenet",
                title="Çek & Senetler",
                subtitle="Portföy, vade takibi, banka tahsilat, ciro & karşılıksız",
                endpoint="ceksenet.ceksenet_list",
                icon="document",
                footer="Portföy & Vade Takibi",
                unit="Açık Evrak",
                accent="amber",
                count_fn=_count_portfoy,
                footer_fn=_footer_ceksenet,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
        ],
        search_providers=[
            SearchSpec(
                key="ceksenet",
                title="Çek & Senetler",
                permission_key="finans",
                search_fn=search_ceksenet_for_global_search,
            ),
        ],
    )
