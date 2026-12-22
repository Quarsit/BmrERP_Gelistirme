"""Gümrük Çıkış Beyannamesi (GÇB) Takip Modülü kayıt tanımı."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, SearchSpec, TileSpec
from modules.gcb.routes import gcb_bp
from modules.gcb.services import get_gcb_kpi_summary, search_gcb_for_global_search


def _count_gcb(db: Session) -> int:
    kpi = get_gcb_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["toplam_count"])


def _footer_gcb(db: Session) -> str:
    kpi = get_gcb_kpi_summary(db, firma_id=get_active_firma_id())
    return f"Kapandı: {kpi['kapandi_count']} • Açık/Tescil: {kpi['acik_count']}"


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="gcb",
        name="GÇB Takip & İntaç",
        group="Satış & İhracat",
        description="Gümrük Çıkış Beyannamesi (GÇB) tescil, fiili ihraç kapanış kuru (TCMB Döviz Alış) ve fatura/sevkiyat bağlantısı",
        blueprint=gcb_bp,
        order=37,
        tiles=[
            TileSpec(
                key="gcb-takip",
                title="GÇB Takip & İntaç",
                subtitle="Gümrük Çıkış Beyannamesi tescil/intaç takibi, TCMB alış kapanış kuru ve kur farkı",
                endpoint="gcb.gcb_list",
                icon="document",
                footer="Tescil • İntaç • Kapanış Kuru",
                unit="Kayıtlı GÇB",
                accent="indigo",
                count_fn=_count_gcb,
                footer_fn=_footer_gcb,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="gcb",
            ),
        ],
        search_providers=[
            SearchSpec(
                key="gcb",
                title="Gümrük Çıkış Beyannameleri (GÇB)",
                permission_key="gcb",
                search_fn=search_gcb_for_global_search,
            ),
        ],
    )
