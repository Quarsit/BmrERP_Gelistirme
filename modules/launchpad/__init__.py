"""Fiori Launchpad ana ekran ve global arama modülü."""

from __future__ import annotations

from core.registry import ModuleSpec
from modules.launchpad.routes import launchpad_bp


def get_module_spec() -> ModuleSpec:
    return ModuleSpec(
        key="launchpad",
        name="Fiori Launchpad",
        group="Ana Sayfa",
        description="MermerERP uygulama ana ekranı ve global arama",
        blueprint=launchpad_bp,
        order=0,
        tiles=[],
    )
