"""Stok & Depo Yönetimi modülü — Blueprint, ORM metadata ve Fiori Launchpad Tile kaydı."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.models import Urunler
from core.registry import ModuleSpec, TileSpec
from core.utils import format_tr_number
from modules.stok import models as stok_models  # noqa: F401 - Base.metadata kaydı için
from modules.stok.models import Depolar, StokHareketleri, StokLotlari, StokMaliyetKalemleri
from modules.stok.routes import stok_bp


def _count_active_lots(session: Session) -> int:
    stmt = select(func.count(StokLotlari.id)).where(
        StokLotlari.mevcut_miktar > Decimal("0.000"),
        StokLotlari.durum.notin_(("Sevk Edildi", "Tükendi (Kesildi)")),
    )
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(StokLotlari.firma_id == firma_id)
    return int(session.scalar(stmt) or 0)


def _footer_total_m2(session: Session) -> str:
    stmt = (
        select(func.coalesce(func.sum(StokLotlari.mevcut_miktar), Decimal("0.000")))
        .join(Urunler, StokLotlari.urun_id == Urunler.id)
        .where(
            Urunler.birim == "m2",
            StokLotlari.mevcut_miktar > Decimal("0.000"),
            StokLotlari.durum.notin_(("Sevk Edildi", "Tükendi (Kesildi)")),
        )
    )
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(StokLotlari.firma_id == firma_id)
    total_m2 = session.scalar(stmt)
    return f"Toplam: {format_tr_number(total_m2, decimals=2)} m²"


def _count_hareketler(session: Session) -> int:
    stmt = select(func.count(StokHareketleri.id))
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(StokHareketleri.firma_id == firma_id)
    return int(session.scalar(stmt) or 0)


def _count_depolar(session: Session) -> int:
    stmt = select(func.count(Depolar.id)).where(Depolar.aktif.is_(True))
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(Depolar.firma_id == firma_id)
    return int(session.scalar(stmt) or 0)


def _count_maliyet_kalemleri(session: Session) -> int:
    stmt = select(func.count(StokMaliyetKalemleri.id))
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(StokMaliyetKalemleri.firma_id == firma_id)
    return int(session.scalar(stmt) or 0)


def _footer_toplam_maliyet_usd(session: Session) -> str:
    stmt = select(func.coalesce(func.sum(StokMaliyetKalemleri.usd_karsiligi), Decimal("0.00")))
    firma_id = get_active_firma_id()
    if firma_id is not None:
        stmt = stmt.where(StokMaliyetKalemleri.firma_id == firma_id)
    total_usd = session.scalar(stmt) or Decimal("0.00")
    return f"Net Toplam: {format_tr_number(total_usd, decimals=2)} USD"


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="stok",
        name="Stok & Depo Yönetimi",
        group="Stok & Depo Yönetimi",
        description="Doğal taş blok, bandıl/plaka, ebatlı kasa lotları, depo ve transfer yönetimi",
        blueprint=stok_bp,
        order=20,
        tiles=[
            TileSpec(
                key="lotlar",
                title="Stok & Lot Yönetimi",
                subtitle="Blok, plaka bandılı ve ebatlı kasa takibi",
                endpoint="stok.lotlar_list",
                icon="layers",
                footer="Toplam: 0,00 m²",
                unit="Aktif Lot",
                accent="teal",
                count_fn=_count_active_lots,
                footer_fn=_footer_total_m2,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="stok",
            ),
            TileSpec(
                key="excel-import",
                title="Excel Toplu Stok İçe Aktar",
                subtitle="4 adımlı akıllı Excel blok/plaka/ebatlı aktarım sihirbazı",
                endpoint="stok.excel_import_shortcut",
                icon="document",
                footer="Otomatik Sütun Eşleştirme",
                unit="Aktif Lot",
                accent="blue",
                count_fn=_count_active_lots,
                show_on_launchpad=False,
                show_in_nav=False,
                permission_key="stok",
            ),
            TileSpec(
                key="maliyetler",
                title="Stok Maliyetleri & Gider Dökümü",
                subtitle="Merkezi maliyet dökümü, fatura bazlı düzenleme ve denetim izi",
                endpoint="stok.maliyetler_list",
                icon="currency",
                footer="Net Toplam: 0,00 USD",
                unit="Maliyet",
                accent="amber",
                count_fn=_count_maliyet_kalemleri,
                footer_fn=_footer_toplam_maliyet_usd,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="stok_maliyet",
            ),
            TileSpec(
                key="hareketler",
                title="Stok Hareketleri & Transfer",
                subtitle="Giriş, çıkış, depolar arası transfer ve fason",
                endpoint="stok.hareketler_list",
                icon="transfer",
                footer="Atomik Hareket Kaydı",
                unit="Hareket",
                accent="blue",
                count_fn=_count_hareketler,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="stok",
            ),
            TileSpec(
                key="depolar",
                title="Depolar & Sahalar",
                subtitle="Merkez fabrika, liman, serbest bölge ve fason depolar",
                endpoint="stok.depolar_list",
                icon="warehouse",
                footer="Aktif Depo & Saha Tanımları",
                unit="Depo",
                accent="indigo",
                count_fn=_count_depolar,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="stok",
            ),
        ],
    )
