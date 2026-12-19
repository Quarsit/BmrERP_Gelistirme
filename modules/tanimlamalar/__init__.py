"""Merkezi Tanımlamalar modül kayıt tanımı (Launchpad + Sol üst menü: Tanımlamalar grubu)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.models import Depolar, TasCinsleri
from core.registry import ModuleSpec, TileSpec
from modules.tanimlamalar.routes import tanimlamalar_bp
from modules.tanimlamalar.services import TANIM_SEKMELERI


def _count_tanim_groups(_session: Session) -> int:
    return len(TANIM_SEKMELERI)


def _footer_tanim_summary(session: Session) -> str:
    depo_stmt = select(func.count(Depolar.id)).where(Depolar.aktif.is_(True))
    firma_id = get_active_firma_id()
    if firma_id is not None:
        depo_stmt = depo_stmt.where(Depolar.firma_id == firma_id)
    depo_cnt = int(session.scalar(depo_stmt) or 0)
    tas_cnt = int(
        session.scalar(select(func.count(TasCinsleri.id)).where(TasCinsleri.aktif.is_(True))) or 0
    )
    return f"{depo_cnt} Depo • {tas_cnt} Taş Cinsi"


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="tanimlamalar",
        name="Tanımlamalar",
        group="Tanımlamalar",
        description="KDV, Tevkifat, Taş Cinsleri, Yüzey İşlemleri, Teslim, Ödeme Şekilleri ve Depo parametre yönetimi",
        blueprint=tanimlamalar_bp,
        order=85,
        tiles=[
            TileSpec(
                key="tanimlamalar",
                title="Merkezi Tanımlamalar",
                subtitle="KDV, Tevkifat, Taş, Yüzey, Depolar, Kısaltmalar",
                endpoint="tanimlamalar.index",
                icon="sparkles",
                footer="Dinamik Parametreler",
                unit="Tanım Grubu",
                accent="indigo",
                count_fn=_count_tanim_groups,
                footer_fn=_footer_tanim_summary,
                show_on_launchpad=False,
                show_in_nav=False,
                permission_key="master_data",
            ),
        ],
    )
