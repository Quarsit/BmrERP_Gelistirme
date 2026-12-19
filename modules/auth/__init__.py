"""Kimlik Doğrulama, Çok Firmalı Seçim ve Sistem Yönetimi (RBAC) modülü."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.models import Firmalar, Kullanicilar
from core.registry import ModuleSpec, TileSpec
from modules.auth.routes import auth_bp


def _count_active_users(session: Session) -> int:
    return int(
        session.scalar(select(func.count(Kullanicilar.id)).where(Kullanicilar.aktif.is_(True))) or 0
    )


def _count_active_firmalar(session: Session) -> int:
    return int(
        session.scalar(select(func.count(Firmalar.id)).where(Firmalar.aktif.is_(True))) or 0
    )


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="auth",
        name="Sistem Yönetimi",
        group="Sistem Yönetimi",
        description="Kullanıcı hesapları, firma tanımları ve modül bazlı okuma/yazma yetki matrisi",
        blueprint=auth_bp,
        order=90,
        tiles=[
            TileSpec(
                key="kullanicilar",
                title="Kullanıcı & Yetki Yönetimi",
                subtitle="Kullanıcı hesapları, roller ve modül yetki matrisi",
                endpoint="auth.kullanicilar_list",
                icon="shield",
                footer="RBAC Yetki Yönetimi",
                unit="Aktif Kullanıcı",
                accent="indigo",
                count_fn=_count_active_users,
                permission_key="sistem_yonetimi",
            ),
            TileSpec(
                key="firmalar",
                title="Firma Tanımları",
                subtitle="Çok firmalı (Multi-Company) şirket yönetimi",
                endpoint="auth.firmalar_list",
                icon="building",
                footer="Şirket & Vergi Bilgileri",
                unit="Aktif Firma",
                accent="blue",
                count_fn=_count_active_firmalar,
                permission_key="sistem_yonetimi",
            ),
        ],
    )
