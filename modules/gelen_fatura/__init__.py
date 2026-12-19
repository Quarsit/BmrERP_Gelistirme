"""Gelen Faturalar (Alış Faturaları & Gider Onayı) modül kayıt tanımı."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.registry import ModuleSpec, SearchSpec, TileSpec
from core.utils import format_tr_number
from modules.gelen_fatura import models as _models  # noqa: F401 - Base.metadata kaydı için
from modules.gelen_fatura.routes import gelen_fatura_bp
from modules.gelen_fatura.services import (
    get_gelen_fatura_kpi_summary,
    search_gelen_fatura_for_global_search,
)


def _count_gelen_invoices(db: Session) -> int:
    kpi = get_gelen_fatura_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["onayli_count"] + kpi["odendi_count"])


def _footer_gelen_invoices(db: Session) -> str:
    kpi = get_gelen_fatura_kpi_summary(db, firma_id=get_active_firma_id())
    if kpi["indirilecek_kdv_try"]:
        return f"İnd. KDV: {format_tr_number(kpi['indirilecek_kdv_try'], 2)} TRY"
    return f"Taslak: {kpi['taslak_count']} fatura"


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="gelen_fatura",
        name="Gelen Faturalar",
        group="Muhasebe & Finans",
        description="Tedarikçi alış faturaları, KDV/tevkifat hesabı, gider onayı ve otomatik cari ALACAK kaydı",
        blueprint=gelen_fatura_bp,
        order=39,
        tiles=[
            TileSpec(
                key="gelen-faturalar",
                title="Gelen Faturalar",
                subtitle="Alış faturaları, KDV/tevkifat, gider onayı & otomatik cari alacak",
                endpoint="gelen_fatura.gelen_faturalar_list",
                icon="document",
                footer="Alış & Gider Onayı",
                unit="Onaylı Fatura",
                accent="amber",
                count_fn=_count_gelen_invoices,
                footer_fn=_footer_gelen_invoices,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
        ],
        search_providers=[
            SearchSpec(
                key="gelen_fatura",
                title="Gelen Faturalar",
                permission_key="finans",
                search_fn=search_gelen_fatura_for_global_search,
            ),
        ],
    )
