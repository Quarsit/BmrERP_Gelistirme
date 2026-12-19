"""Kurumsal E-Posta Yönetimi (SMTP + IMAP) modül kayıt tanımı."""

from __future__ import annotations

from core.registry import ModuleSpec, TileSpec
from modules.eposta.routes import eposta_bp


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="eposta",
        name="Kurumsal E-Posta",
        group="Admin Panosu",
        description="Firma ortak SMTP/IMAP hesabı, kişisel e-posta ayarları ve belge e-posta gönderimi",
        blueprint=eposta_bp,
        order=92,
        tiles=[
            TileSpec(
                key="eposta-ayarlari",
                title="E-Posta Ayarları",
                subtitle="Firma ortak SMTP/IMAP hesabı, şifreli parola ve test gönderimi",
                endpoint="eposta.admin_ayarlari",
                icon="document",
                footer="SMTP / IMAP Yönetimi",
                unit="Hesap",
                accent="indigo",
                show_on_launchpad=False,
                show_in_nav=False,
                permission_key="sistem_yonetimi",
            ),
        ],
    )
