"""İş Ortaklıkları modül kayıt tanımı (Blueprint + ORM metadata kaydı)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, TileSpec
from modules.ortaklik import models as _models  # noqa: F401 - Base.metadata kaydı için
from modules.ortaklik.models import Ortakliklar
from modules.ortaklik.routes import ortaklik_bp


def _count_open_ortakliklar(db: Session) -> int:
    stmt = select(func.count(Ortakliklar.id)).where(Ortakliklar.durum == "Acik")
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(Ortakliklar.firma_id == firma_id)
    return int(db.scalar(stmt) or 0)


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="ortaklik",
        name="İş Ortaklıkları",
        group="Yönetim Panosu",
        description="Proje ortaklıkları, dinamik ciro/maliyet/vergi/pay hesaplaşma, cari entegrasyonu ve yazdırılabilir ekstre",
        blueprint=ortaklik_bp,
        order=49,
        tiles=[
            TileSpec(
                key="ortakliklar",
                title="İş Ortaklıkları",
                subtitle="Proje ortaklıkları, sermaye katkısı, vergi, pay hesaplaşma ve ekstre",
                endpoint="ortaklik.index",
                icon="users",
                footer="Ortaklık Kâr & Hesaplaşma",
                unit="Açık Ortaklık",
                accent="indigo",
                count_fn=_count_open_ortakliklar,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="stok_maliyet",
            ),
        ],
    )
