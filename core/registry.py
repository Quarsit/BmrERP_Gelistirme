"""Modüler ERP kayıt mekanizması: Launchpad Tile ve Shell Bar menü yönetimi."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from flask import Blueprint, Flask
from sqlalchemy.orm import Session


@dataclass(slots=True)
class TileSpec:
    """Fiori Launchpad üzerinde gösterilecek uygulama kartı (Tile) tanımı."""

    key: str
    title: str
    subtitle: str
    endpoint: str
    icon: str
    footer: str = ""
    unit: str = "Kayıt"
    accent: str = "blue"  # blue | teal | indigo | amber
    count_fn: Callable[[Session], int | str] | None = None
    footer_fn: Callable[[Session], str] | None = None
    show_on_launchpad: bool = True
    show_in_nav: bool = True
    permission_key: str | None = None


@dataclass(slots=True)
class SearchSpec:
    """Global Shell Bar arama motoruna modül bazlı kayıt sağlayıcısı."""

    key: str
    title: str
    permission_key: str | None
    search_fn: Callable[[Session, str, int | None], dict | None]


@dataclass(slots=True)
class ModuleSpec:
    """Bir MermerERP modülünün Flask Blueprint ve navigasyon tanımı."""

    key: str
    name: str
    group: str
    description: str
    blueprint: Blueprint
    order: int = 100
    tiles: list[TileSpec] = field(default_factory=list)
    search_providers: list[SearchSpec] = field(default_factory=list)
    extra_blueprints: list[Blueprint] = field(default_factory=list)


class ModuleRegistry:
    """Çekirdeğe bağımlı kalmadan yeni modüllerin sisteme eklenmesini sağlar."""

    def __init__(self) -> None:
        self._modules: dict[str, ModuleSpec] = {}

    def register(self, spec: ModuleSpec) -> None:
        self._modules[spec.key] = spec

    def init_app(self, app: Flask) -> None:
        for spec in self.list_modules():
            if spec.blueprint.name not in app.blueprints:
                app.register_blueprint(spec.blueprint)
            for extra_bp in spec.extra_blueprints:
                if extra_bp.name not in app.blueprints:
                    app.register_blueprint(extra_bp)

    def list_modules(self) -> list[ModuleSpec]:
        return sorted(self._modules.values(), key=lambda m: (m.order, m.name))

    def get_groups(
        self,
        *,
        for_launchpad: bool = False,
        for_nav: bool = False,
        permission_check: Callable[[str], bool] | None = None,
    ) -> list[dict]:
        """Launchpad veya Shell Bar menüsü için yetkiye göre filtrelenmiş grupları döndürür."""
        grouped: dict[str, list[TileSpec]] = {}
        for mod in self.list_modules():
            filtered_tiles = [
                tile
                for tile in mod.tiles
                if (not for_launchpad or tile.show_on_launchpad)
                and (not for_nav or tile.show_in_nav)
                and (
                    permission_check is None
                    or tile.permission_key is None
                    or permission_check(tile.permission_key)
                )
            ]
            if not filtered_tiles:
                continue
            grouped.setdefault(mod.group, []).extend(filtered_tiles)
        return [{"name": group, "tiles": tiles} for group, tiles in grouped.items()]

    def run_global_search(
        self,
        session: Session,
        query: str,
        *,
        firma_id: int | None = None,
        permission_check: Callable[[str], bool] | None = None,
    ) -> list[dict]:
        """Kayıtlı tüm modüllerin global arama sağlayıcılarını yetki kontrolüyle çalıştırır."""
        sections: list[dict] = []
        if not query:
            return sections
        for mod in self.list_modules():
            for provider in mod.search_providers:
                if (
                    permission_check is not None
                    and provider.permission_key is not None
                    and not permission_check(provider.permission_key)
                ):
                    continue
                result = provider.search_fn(session, query, firma_id)
                if result and result.get("rows"):
                    sections.append(result)
        return sections


module_registry = ModuleRegistry()
