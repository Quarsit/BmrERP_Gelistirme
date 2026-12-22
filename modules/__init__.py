"""MermerERP modül paketi — tüm iş modüllerini merkezi kayıt sistemine yükler."""

from __future__ import annotations

from core.registry import module_registry


def register_all_modules() -> None:
    """Aktif tüm ERP modüllerini module_registry üzerine kaydeder."""
    from modules.auth import get_module_spec as get_auth_spec
    from modules.cari import get_module_spec as get_cari_spec
    from modules.ceksenet import get_module_spec as get_ceksenet_spec
    from modules.eposta import get_module_spec as get_eposta_spec
    from modules.fatura import get_module_spec as get_fatura_spec
    from modules.finans import get_module_spec as get_finans_spec
    from modules.gcb import get_module_spec as get_gcb_spec
    from modules.gelen_fatura import get_module_spec as get_gelen_fatura_spec
    from modules.launchpad import get_module_spec as get_launchpad_spec
    from modules.master_data import get_module_spec as get_master_data_spec
    from modules.ortaklik import get_module_spec as get_ortaklik_spec
    from modules.rapor import get_module_spec as get_rapor_spec
    from modules.reklamasyon import get_module_spec as get_reklamasyon_spec
    from modules.sevkiyat import get_module_spec as get_sevkiyat_spec
    from modules.siparis import get_module_spec as get_siparis_spec
    from modules.sistem import get_module_spec as get_sistem_spec
    from modules.stok import get_module_spec as get_stok_spec
    from modules.tanimlamalar import get_module_spec as get_tanimlamalar_spec
    from modules.uretim import get_module_spec as get_uretim_spec

    module_registry.register(get_launchpad_spec())
    module_registry.register(get_master_data_spec())
    module_registry.register(get_stok_spec())
    module_registry.register(get_uretim_spec())
    module_registry.register(get_siparis_spec())
    module_registry.register(get_sevkiyat_spec())
    module_registry.register(get_gcb_spec())
    module_registry.register(get_fatura_spec())
    module_registry.register(get_gelen_fatura_spec())
    module_registry.register(get_finans_spec())
    module_registry.register(get_ceksenet_spec())
    module_registry.register(get_reklamasyon_spec())
    module_registry.register(get_cari_spec())
    module_registry.register(get_rapor_spec())
    module_registry.register(get_ortaklik_spec())
    module_registry.register(get_tanimlamalar_spec())
    module_registry.register(get_auth_spec())
    module_registry.register(get_eposta_spec())
    module_registry.register(get_sistem_spec())
