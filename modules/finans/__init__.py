"""Faz 4B — Kasa/Banka Tahsilat & Ödeme modül kayıt tanımı."""

from __future__ import annotations

from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.cashflow import count_upcoming_cashflow_items
from core.registry import ModuleSpec, TileSpec
from modules.finans.routes import finans_bp
from modules.finans.services import get_finans_kpi_summary


def _count_finans_ops(db: Session) -> int:
    kpi = get_finans_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["toplam_count"])


def _footer_finans_ops(db: Session) -> str:
    kpi = get_finans_kpi_summary(db, firma_id=get_active_firma_id())
    return f"Tahsilat: {kpi['tahsilat_count']} • Ödeme: {kpi['odeme_count']}"


def _count_nakit_akisi(db: Session) -> int:
    return count_upcoming_cashflow_items(db, firma_id=get_active_firma_id(), days=30)


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="finans",
        name="Tahsilat & Ödeme",
        group="Finans & Muhasebe",
        description="Kasa/Banka tahsilat ve tedarikçi ödemeleri, KMH limit koruması ve çoklu döviz çevrimi",
        blueprint=finans_bp,
        order=45,
        tiles=[
            TileSpec(
                key="tahsilat-odeme",
                title="Tahsilat & Ödeme",
                subtitle="Kasa/Banka tahsilat, tedarikçi ödemesi & fatura kapama",
                endpoint="finans.hareketler_list",
                icon="currency",
                footer="Nakit & Banka Akışı",
                unit="Aktif Hareket",
                accent="teal",
                count_fn=_count_finans_ops,
                footer_fn=_footer_finans_ops,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
            TileSpec(
                key="nakit-akisi",
                title="Nakit Akışı & Vade Projeksiyonu",
                subtitle="30/60/90 günlük beklenen tahsilat, ödeme, çek/senet & net nakit projeksiyonu",
                endpoint="finans.nakit_akisi",
                icon="currency",
                footer="30 Günlük Vade Projeksiyonu",
                unit="Vade Kalemi",
                accent="teal",
                count_fn=_count_nakit_akisi,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
        ],
    )
