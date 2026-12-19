"""Merkezi Sistem Denetim Kayıtları (Audit Log) modülü."""

from __future__ import annotations

from core.audit import count_audit_today
from core.registry import ModuleSpec, TileSpec
from modules.sistem.routes import sistem_bp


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
