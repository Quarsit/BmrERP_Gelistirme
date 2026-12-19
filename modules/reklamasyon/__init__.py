"""Paket 5: Satıştan İade, Reklamasyon (Credit Note) ve Konsinye Takibi Modülü."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.models import KonsinyeKayitlari, Reklamasyonlar
from core.registry import ModuleSpec, TileSpec
from modules.reklamasyon.routes import reklamasyon_bp


def _count_open_items(db: Session) -> int:
    firma_id = get_active_firma_id()
    rek_stmt = select(func.count(Reklamasyonlar.id)).where(
        Reklamasyonlar.durum.in_(("ONAY_BEKLIYOR", "ONAYLANDI", "ACIK", "KISMI_KULLANILDI"))
    )
    kns_stmt = select(func.count(KonsinyeKayitlari.id)).where(
        KonsinyeKayitlari.durum.in_(("ACIK", "KISMI_SATILDI"))
    )
    if firma_id is not None:
        rek_stmt = rek_stmt.where(Reklamasyonlar.firma_id == firma_id)
        kns_stmt = kns_stmt.where(KonsinyeKayitlari.firma_id == firma_id)
    return int(db.scalar(rek_stmt) or 0) + int(db.scalar(kns_stmt) or 0)


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="reklamasyon",
        name="İade, Reklamasyon & Konsinye",
        group="Finans & Muhasebe",
        description="Satıştan iade (IADE_GIRIS), reklamasyon (Credit Note) kredisi ve konsinye mutabakat takibi",
        blueprint=reklamasyon_bp,
        order=47,
        tiles=[
            TileSpec(
                key="iade-reklamasyon-konsinye",
                title="İade, Reklamasyon & Konsinye",
                subtitle="Satıştan iade (IADE_GIRIS), Credit Note kredisi ve konsinye mutabakatı",
                endpoint="reklamasyon.index",
                icon="document",
                footer="İade • Credit Note • Konsinye",
                unit="Açık Kayıt",
                accent="amber",
                count_fn=_count_open_items,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
        ],
    )
