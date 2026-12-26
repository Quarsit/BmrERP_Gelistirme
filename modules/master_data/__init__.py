"""Master Data (Ana Veriler) modülü — Blueprint ve Fiori Tile tanımları."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.models import Cariler, DovizKurlari, KasaBanka, TasCinsleri, YuzeyIslemleri
from core.registry import ModuleSpec, TileSpec
from modules.master_data.routes import master_data_bp


def _count_cariler(session: Session) -> int:
    stmt = select(func.count(Cariler.id))
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(Cariler.firma_id == firma_id)
    return int(session.scalar(stmt) or 0)


def _count_doviz(session: Session) -> int:
    return int(session.scalar(select(func.count(DovizKurlari.id))) or 0)


def _count_kasabanka(session: Session) -> int:
    stmt = select(func.count(KasaBanka.id))
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(KasaBanka.firma_id == firma_id)
    return int(session.scalar(stmt) or 0)


def _count_tas_cinsleri(session: Session) -> int:
    return int(
        session.scalar(select(func.count(TasCinsleri.id)).where(TasCinsleri.aktif.is_(True))) or 0
    )


def _count_yuzey_islemleri(session: Session) -> int:
    return int(
        session.scalar(select(func.count(YuzeyIslemleri.id)).where(YuzeyIslemleri.aktif.is_(True)))
        or 0
    )


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="master_data",
        name="Ana Veriler",
        group="Ana Veriler (Master Data)",
        description="Cari, dinamik taş/yüzey tanımları, TCMB döviz kuru ve kasa/banka yönetimi",
        blueprint=master_data_bp,
        order=10,
        tiles=[
            TileSpec(
                key="cariler",
                title="Cari Kartları",
                subtitle="Müşteri, üretici, tedarikçi ve diğer cariler",
                endpoint="master_data.cariler_list",
                icon="users",
                footer="Çoklu Rol Yönetimi",
                unit="Cari",
                accent="blue",
                count_fn=_count_cariler,
                permission_key="master_data",
            ),
            TileSpec(
                key="tas-cinsleri",
                title="Taş Cinsleri",
                subtitle="Dinamik taş cinsi / ürün adı tanımları",
                endpoint="master_data.tas_cinsleri_list",
                icon="stone",
                footer="Dinamik Tanım Listesi",
                unit="Aktif Cins",
                accent="teal",
                count_fn=_count_tas_cinsleri,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="master_data",
            ),
            TileSpec(
                key="yuzey-islemleri",
                title="Yüzey İşlemleri",
                subtitle="Ham, honlu, cilalı, eskitme vb. özellikler",
                endpoint="master_data.yuzey_islemleri_list",
                icon="sparkles",
                footer="Dinamik Tanım Listesi",
                unit="Aktif İşlem",
                accent="indigo",
                count_fn=_count_yuzey_islemleri,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="master_data",
            ),
            TileSpec(
                key="doviz-kurlari",
                title="TCMB Döviz Kurları",
                subtitle="TCMB otomatik 2019–bugün USD & EUR kurları",
                endpoint="master_data.doviz_list",
                icon="currency",
                footer="4 Ondalık TCMB Arşivi",
                unit="İş Günü",
                accent="amber",
                count_fn=_count_doviz,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="doviz",
            ),
            TileSpec(
                key="kasa-banka",
                title="Kasa / Banka Tanımları",
                subtitle="Nakit kasalar, banka hesapları ve KMH limiti",
                endpoint="master_data.kasabanka_list",
                icon="bank",
                footer="KMH & Kullanılabilir Limit",
                unit="Hesap",
                accent="indigo",
                count_fn=_count_kasabanka,
                permission_key="kasa_banka",
            ),
        ],
    )
