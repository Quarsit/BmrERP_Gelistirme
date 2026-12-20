"""Merkezi Sistem Denetim Kayıtları (Audit Log) modülü."""

from __future__ import annotations

from core.audit import count_audit_today
from core.auth import get_active_firma_id
from core.registry import ModuleSpec, TileSpec
from core.sistem_sagligi import rozet_sayisi
from modules.sistem.routes import sistem_bp


def _saglik_rozeti(session) -> int:
    return rozet_sayisi(session, get_active_firma_id())


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="sistem",
        name="Sistem Denetim Kayıtları",
        group="Sistem Yönetimi",
        description="Stok silme, maliyet, üretim, sipariş ve güvenlik işlemlerinin merkezi denetim izi raporu",
        blueprint=sistem_bp,
        order=95,
        tiles=[
            TileSpec(
                key="denetim-kayitlari",
                title="Sistem Denetim Kayıtları",
                subtitle="Kritik silme, iptal, maliyet ve yetki işlemlerinin değiştirilemez kaydı",
                endpoint="sistem.denetim_kayitlari",
                icon="document",
                footer="Merkezi Denetim İzi",
                unit="Bugünkü İşlem",
                accent="indigo",
                count_fn=count_audit_today,
                permission_key="sistem_yonetimi",
            ),
            TileSpec(
                key="sistem-sagligi",
                title="Sistem Sağlığı",
                subtitle="Cari/kasa-banka bakiye mutabakatı, fatura bağlantıları ve yedek yaşı (salt-okunur)",
                endpoint="sistem.sistem_sagligi",
                icon="shield",
                footer="Veri Tutarlılığı Tarayıcısı",
                unit="Sorun / Uyarı",
                accent="amber",
                count_fn=_saglik_rozeti,
                permission_key="sistem_yonetimi",
            ),
            TileSpec(
                key="veritabani-yedekleme",
                title="Yedekleme & Kurtarma",
                subtitle="Sistem + Veri yedekleme, bulut eşitleme (rclone) ve felaket kurtarma",
                endpoint="sistem.admin_yedekleme",
                icon="shield",
                footer="Yerel & Bulut Yedekleme",
                unit="Yedek Dosyası",
                accent="teal",
                permission_key="sistem_yonetimi",
            ),
        ],
    )
