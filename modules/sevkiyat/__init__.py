"""Faz 4A — Konteyner Sevkiyat & Yükleme modül kayıt tanımı."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, SearchSpec, TileSpec
from core.utils import format_tr_number
from modules.sevkiyat import models as _models  # noqa: F401 - Base.metadata kaydı için
from modules.sevkiyat.routes import sevkiyat_bp
from modules.sevkiyat.services import (
    get_sevkiyat_kpi_summary,
    search_sevkiyat_for_global_search,
)


def _count_shipments(db: Session) -> int:
    kpi = get_sevkiyat_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["sevk_edildi_count"])


def _footer_shipments(db: Session) -> str:
    kpi = get_sevkiyat_kpi_summary(db, firma_id=get_active_firma_id())
    return f"Sevk: {format_tr_number(kpi['toplam_m2'], 2)} m² • Hazırlanan: {kpi['hazirlaniyor_count']}"


def _count_export_risk(db: Session) -> int:
    kpi = get_sevkiyat_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["free_time_risk_count"])


def _footer_export_ops(db: Session) -> str:
    kpi = get_sevkiyat_kpi_summary(db, firma_id=get_active_firma_id())
    return (
        f"Free Time Riski: {kpi['free_time_risk_count']} • "
        f"Arşiv Evrak: {kpi['toplam_evrak_count']}"
    )


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="sevkiyat",
        name="Sevkiyat & Konteyner",
        group="Satış & İhracat",
        description="Konteyner/tır yükleme, kısmi sevkiyat, ihracat operasyon, gümrük evrakları ve Packing List",
        blueprint=sevkiyat_bp,
        order=35,
        tiles=[
            TileSpec(
                key="sevkiyat",
                title="Sevkiyat & Konteyner",
                subtitle="Konteyner yükleme, mühür, kısmi sevkiyat & irsaliye",
                endpoint="sevkiyat.sevkiyat_list",
                icon="transfer",
                footer="Konteyner & Lojistik",
                unit="Sevk Edilen",
                accent="teal",
                count_fn=_count_shipments,
                footer_fn=_footer_shipments,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="sevkiyat",
            ),
            TileSpec(
                key="ihracat_operasyon",
                title="İhracat Operasyon & Evrak",
                subtitle="Konşimento (BL), GÇB, ETD/ETA, Free Time riski & dijital arşiv",
                endpoint="sevkiyat.ihracat_operasyon_list",
                icon="document",
                footer="BL, GÇB & Free Time",
                unit="Riskli Dosya",
                accent="amber",
                count_fn=_count_export_risk,
                footer_fn=_footer_export_ops,
                show_on_launchpad=False,
                show_in_nav=True,
                permission_key="sevkiyat",
            ),
        ],
        search_providers=[
            SearchSpec(
                key="sevkiyat",
                title="Sevkiyat & Konteyner",
                permission_key="sevkiyat",
                search_fn=search_sevkiyat_for_global_search,
            ),
        ],
    )
