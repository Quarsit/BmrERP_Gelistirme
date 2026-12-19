"""Faz 4B — Kasa/Banka Tahsilat & Ödeme modül kayıt tanımı."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id
from core.cashflow import count_upcoming_cashflow_items
from core.models import KdvIadeDosyalari, NakitPlanKalemleri, SabitGiderler
from core.registry import ModuleSpec, TileSpec
from modules.finans.routes import finans_bp, kdv_iade_bp
from modules.finans.services import get_finans_kpi_summary


def _count_finans_ops(db: Session) -> int:
    kpi = get_finans_kpi_summary(db, firma_id=get_active_firma_id())
    return int(kpi["toplam_count"])


def _footer_finans_ops(db: Session) -> str:
    kpi = get_finans_kpi_summary(db, firma_id=get_active_firma_id())
    return f"Tahsilat: {kpi['tahsilat_count']} • Ödeme: {kpi['odeme_count']}"


def _count_nakit_akisi(db: Session) -> int:
    return count_upcoming_cashflow_items(db, firma_id=get_active_firma_id(), days=30)


def _count_sabit_giderler(db: Session) -> int:
    fid = get_active_firma_id()
    stmt = select(func.count(SabitGiderler.id)).where(SabitGiderler.aktif.is_(True))
    if fid is not None:
        stmt = stmt.where(SabitGiderler.firma_id == fid)
    return int(db.scalar(stmt) or 0)


def _count_nakit_plan(db: Session) -> int:
    fid = get_active_firma_id()
    stmt = select(func.count(NakitPlanKalemleri.id)).where(
        NakitPlanKalemleri.gerceklesti.is_(False)
    )
    if fid is not None:
        stmt = stmt.where(NakitPlanKalemleri.firma_id == fid)
    return int(db.scalar(stmt) or 0)


def _count_kdv_iade(db: Session) -> int:
    fid = get_active_firma_id()
    stmt = select(func.count(KdvIadeDosyalari.id)).where(
        KdvIadeDosyalari.durum.in_(("HAZIRLANIYOR", "VERGI_DAIRESINDE", "YMM_INCELEMEDE"))
    )
    if fid is not None:
        stmt = stmt.where(KdvIadeDosyalari.firma_id == fid)
    return int(db.scalar(stmt) or 0)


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
            TileSpec(
                key="sabit-giderler",
                title="Sabit Giderler",
                subtitle="Kira, maaş, enerji ve aylık tekrarlayan gider tanımları (nakit akışına bağlı)",
                endpoint="finans.sabit_giderler_list",
                icon="currency",
                footer="Aylık Sabit Gider Planı",
                unit="Aktif Gider",
                accent="amber",
                count_fn=_count_sabit_giderler,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
            TileSpec(
                key="nakit-plan",
                title="Nakit Plan Kalemleri",
                subtitle="Manuel beklenen nakit giriş ve çıkış kalemleri (gerçekleşmeyenler projeksiyonda)",
                endpoint="finans.nakit_plan_list",
                icon="transfer",
                footer="Manuel Nakit Planlama",
                unit="Bekleyen Kalem",
                accent="blue",
                count_fn=_count_nakit_plan,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
            TileSpec(
                key="kdv-iade",
                title="KDV İade & Aylık Özet",
                subtitle="Aylık Hesaplanan/İndirilecek KDV özeti ve KDV iade dosyaları süreç takibi",
                endpoint="kdv_iade.kdv_iade_list",
                icon="document",
                footer="Vergi & KDV İade Takibi",
                unit="Açık Dosya",
                accent="indigo",
                count_fn=_count_kdv_iade,
                show_on_launchpad=True,
                show_in_nav=True,
                permission_key="finans",
            ),
        ],
        extra_blueprints=[kdv_iade_bp],
    )
