"""Cari Hesaplar modül kayıt tanımı: Cari Kart Detayı, Çok Yönlü Cari Hareketler ve Ekstre."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, TileSpec
from modules.cari.routes import cari_bp
from modules.cari.services import count_active_cari_hareketler


def _count_cari_hareketler(db: Session) -> int:
    return count_active_cari_hareketler(db, firma_id=get_active_firma_id())


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="cari",
        name="Cari Hesaplar & Hareketler",
        group="Cari Yönetimi",
        description="Tam donanımlı Cari Kart detayı, çok yönlü borç/alacak hareketleri, ekstre, kişiler ve temas geçmişi",
        blueprint=cari_bp,
        order=12,
        tiles=[
            TileSpec(
                key="cari-hareketler",
                title="Cari Hareketler",
                subtitle="Tüm carilerin borç/alacak, çek, avans, virman ve mahsup hareketleri",
                endpoint="cari.hareketler_list",
                icon="transfer",
                footer="Çok Yönlü Cari Defteri",
                unit="Aktif Hareket",
                accent="blue",
                count_fn=_count_cari_hareketler,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="master_data",
            ),
        ],
    )
