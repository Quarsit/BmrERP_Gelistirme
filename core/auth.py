"""Çekirdek Kimlik Doğrulama, Çok Firmalı Oturum ve Modül Bazlı RBAC Koruma Katmanı."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from flask import (
    Flask,
    current_app,
    g,
    has_request_context,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import get_db
from core.models import Firmalar, KullaniciFirmaYetkileri, Kullanicilar
from core.navigation import (
    CARD_CATALOG,
    build_default_hub_card_permissions,
    cards_grant_module_permission,
    get_hub_spec,
    resolve_endpoint_card_key,
)
from core.utils import flash_error, tr_upper

# Oturum açmadan erişilebilen public endpointler
PUBLIC_ENDPOINTS: frozenset[str] = frozenset(
    {
        "static",
        "stok.static",
        "auth.login",
        "auth.logout",
    }
)

# Şifre değiştirme zorunluyken (ilk giriş) erişilebilen tek endpointler
FORCED_PASSWORD_ENDPOINTS: frozenset[str] = frozenset({"auth.sifre_degistir", "auth.logout"})


def is_forced_password_change_enabled(app_config: dict[str, Any]) -> bool:
    """Zorunlu şifre değiştirme yönlendirmesinin aktif olup olmadığını döndürür (gerçek ortamda her zaman açık)."""
    if "ENFORCE_PASSWORD_CHANGE" in app_config and app_config["ENFORCE_PASSWORD_CHANGE"] is not None:
        return bool(app_config["ENFORCE_PASSWORD_CHANGE"])
    return not bool(app_config.get("TESTING"))

# Giriş yapılmış ama henüz aktif firma seçilmemişken izin verilen endpointler
COMPANY_SELECTION_ENDPOINTS: frozenset[str] = frozenset(
    {
        "auth.firma_sec",
        "auth.firma_degistir",
        "auth.logout",
        "auth.sifre_degistir",
    }
)

# Sistem yöneticisinin firma seçim penceresinden doğrudan ulaşabileceği yönetim ekranları
SYSADMIN_PRE_COMPANY_ENDPOINTS: frozenset[str] = frozenset(
    {
        "auth.firmalar_list",
        "auth.firma_create",
        "auth.firma_edit",
        "auth.kullanicilar_list",
        "auth.kullanici_create",
        "auth.kullanici_edit",
        "auth.kullanici_yetkiler",
        "auth.kullanici_yetki_sil",
        "sistem.denetim_kayitlari",
        "sistem.denetim_kayitlari_export",
        "sistem.sistem_sagligi",
        "sistem.admin_yedekleme",
        "sistem.admin_yedekleme_olustur",
    }
)


def get_current_user() -> Kullanicilar | None:
    """Aktif istekteki oturum açmış kullanıcıyı döndürür."""
    if not has_request_context():
        return None
    return getattr(g, "current_user", None)


def get_active_firma() -> Firmalar | None:
    """Aktif istekte seçili firmayı döndürür."""
    if not has_request_context():
        return None
    return getattr(g, "active_firma", None)


def get_active_firma_id() -> int | None:
    """Aktif istekte seçili firma ID'sini döndürür (istek dışı birim testlerde None)."""
    if not has_request_context():
        return None
    return getattr(g, "active_firma_id", None)


def get_user_authorized_firmalar(db: Session, user: Kullanicilar) -> list[Firmalar]:
    """Kullanıcının erişim yetkisi olan aktif firmaları döndürür."""
    if user.sistem_yoneticisi:
        return list(
            db.scalars(
                select(Firmalar).where(Firmalar.aktif.is_(True)).order_by(Firmalar.kod.asc())
            ).all()
        )
    return list(
        db.scalars(
            select(Firmalar)
            .join(KullaniciFirmaYetkileri, KullaniciFirmaYetkileri.firma_id == Firmalar.id)
            .where(
                KullaniciFirmaYetkileri.kullanici_id == user.id,
                Firmalar.aktif.is_(True),
            )
            .order_by(Firmalar.kod.asc())
        ).all()
    )


def get_user_firma_yetki(
    db: Session,
    user: Kullanicilar,
    firma_id: int,
) -> KullaniciFirmaYetkileri | None:
    """Kullanıcının belirli bir firmadaki yetki satırını döndürür."""
    return db.scalar(
        select(KullaniciFirmaYetkileri).where(
            KullaniciFirmaYetkileri.kullanici_id == user.id,
            KullaniciFirmaYetkileri.firma_id == firma_id,
        )
    )


def has_permission(module_key: str, action: str = "okuma") -> bool:
    """Aktif kullanıcının seçili firmada belirtilen modül ve işlem yetkisi olup olmadığını kontrol eder."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True

    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False

    explicit_cards = user.izinli_kartlar_list
    if module_key == "sistem_yonetimi":
        if explicit_cards is not None and cards_grant_module_permission(
            explicit_cards, "sistem_yonetimi"
        ):
            return True if action == "okuma" else (tr_upper(yetki.rol_adi) != "İZLEYİCİ")
        return tr_upper(yetki.rol_adi) == "YÖNETİCİ"
    if module_key == "denetim":
        return can_view_audit_logs()
    if module_key == "stok_silme":
        return can_delete_stock()
    if module_key == "stok_maliyet":
        return can_edit_stock_cost() if action == "yazma" else can_view_stock_cost()
    if module_key == "gcb":
        return has_permission("finans", action) or has_permission("sevkiyat", action)

    if explicit_cards is not None and cards_grant_module_permission(explicit_cards, module_key):
        if action == "okuma":
            return True
        return yetki.can(module_key, "yazma")

    return yetki.can(module_key, action)


def can_read(module_key: str) -> bool:
    return has_permission(module_key, "okuma")


def can_write(module_key: str) -> bool:
    return has_permission(module_key, "yazma")


def can_manage_system() -> bool:
    return has_permission("sistem_yonetimi", "okuma")


def can_manage_kdv_kilidi() -> bool:
    """KDV dönem kilidi yönetme yetkisi: sistem yöneticisi, YÖNETİCİ veya MUHASEBE rolü."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True
    if can_manage_system():
        return True
    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False
    return tr_upper(yetki.rol_adi) in ("YÖNETİCİ", "MUHASEBE")


def can_access_hub(hub_key: str) -> bool:
    """Aktif kullanıcının belirtilen Ana Hub kartına erişim yetkisi olup olmadığını kontrol eder."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    hub = get_hub_spec(hub_key)
    if hub is None:
        return False
    if user.sistem_yoneticisi:
        return True

    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False

    explicit_hubs = user.izinli_hublar_list
    if explicit_hubs is not None:
        return hub.key in explicit_hubs

    if user.birim:
        default_hubs, _ = build_default_hub_card_permissions(user.birim, yetki.rol_adi)
        return hub.key in default_hubs

    if hub.key == "admin-panosu":
        return can_manage_system()

    return any(
        (CARD_CATALOG[ck].permission_key is None or can_read(CARD_CATALOG[ck].permission_key))
        for ck in hub.all_card_keys
        if ck in CARD_CATALOG
    )


def can_access_card(card_key: str) -> bool:
    """Aktif kullanıcının belirtilen alt kartı görme/erişme yetkisi olup olmadığını kontrol eder."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    card = CARD_CATALOG.get(card_key)
    if card is None:
        return False
    if user.sistem_yoneticisi:
        return True

    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False

    explicit_cards = user.izinli_kartlar_list
    if explicit_cards is not None:
        return card.key in explicit_cards

    if user.birim:
        _, default_cards = build_default_hub_card_permissions(user.birim, yetki.rol_adi)
        if card.key not in default_cards:
            return False

    return card.permission_key is None or can_read(card.permission_key)


def can_view_stock_cost() -> bool:
    """Kullanıcının stok birim fiyat / maliyet alanlarını görme yetkisi olup olmadığını döndürür."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True

    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False

    explicit_cards = user.izinli_kartlar_list
    if explicit_cards is not None and cards_grant_module_permission(explicit_cards, "stok_maliyet"):
        return True

    rol = tr_upper(yetki.rol_adi)
    if rol in ("YÖNETİCİ", "MUHASEBE"):
        return True
    return yetki.can("stok_maliyet", "okuma") or yetki.can("finans", "okuma")


def can_edit_stock_cost() -> bool:
    """Kullanıcının stok ek maliyeti işleme yetkisi (sistem_yoneticisi, YÖNETİCİ, MUHASEBE, stok_maliyet yazma) olup olmadığını döndürür."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True

    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False

    rol = tr_upper(yetki.rol_adi)
    if rol in ("YÖNETİCİ", "MUHASEBE"):
        return True
    return yetki.can("stok_maliyet", "yazma")


def can_delete_stock() -> bool:
    """Gerekçeli stok silme yetkisi: sistem yöneticisi, YÖNETİCİ rolü veya açık stok_silme yetkisi."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True
    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False
    if tr_upper(yetki.rol_adi) == "YÖNETİCİ":
        return True
    return yetki.can("stok_silme", "yazma")


def can_view_audit_logs() -> bool:
    """Denetim kayıtları görüntüleme yetkisi: sistem yöneticisi, YÖNETİCİ rolü veya açık denetim yetkisi."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True
    yetki: KullaniciFirmaYetkileri | None = getattr(g, "active_yetki", None)
    if yetki is None:
        return False
    explicit_cards = user.izinli_kartlar_list
    if explicit_cards is not None and cards_grant_module_permission(explicit_cards, "denetim"):
        return True
    if tr_upper(yetki.rol_adi) == "YÖNETİCİ":
        return True
    return yetki.can("denetim", "okuma")


def can_approve_reklamasyon_discount(user: Kullanicilar | None = None) -> bool:
    """Kullanıcı bazlı Reklamasyon / İndirim Onay Yetkisi (`reklamasyon_indirim_onay`).

    Rol adı sabit kodlamadan yalnızca sistem yöneticisi veya kullanıcı kartında
    `reklamasyon_indirim_onay` izni açık olan kullanıcılara izin verir.
    Sevkiyat birimi reklamasyon onay ekranlarını göremez.
    """
    u = user if user is not None else get_current_user()
    if u is None or not u.aktif:
        return False
    if u.sistem_yoneticisi:
        return True
    if (u.birim or "").strip().upper() == "SEVKIYAT":
        return False
    return bool(getattr(u, "reklamasyon_indirim_onay", False))


def can_access_reklamasyon(user: Kullanicilar | None = None) -> bool:
    """Reklamasyon / İade / Konsinye modülü erişim kontrolü (Sevkiyat rolü tamamen kapalıdır)."""
    u = user if user is not None else get_current_user()
    if u is None or not u.aktif:
        return False
    if u.sistem_yoneticisi:
        return True
    if (u.birim or "").strip().upper() == "SEVKIYAT":
        return False
    if can_approve_reklamasyon_discount(u):
        return True
    return can_read("finans") or can_access_card("iade-reklamasyon-konsinye")


def verify_record_company(record: Any) -> bool:
    """Kaydın aktif seçili firmaya ait olduğunu doğrular (sıkı firma izolasyon koruması)."""
    if record is None or not hasattr(record, "firma_id"):
        return True
    active_firma_id = get_active_firma_id()
    if active_firma_id is None:
        return True
    rec_firma = getattr(record, "firma_id", None)
    return rec_firma == active_firma_id


def require_permission(module_key: str, action: str = "okuma") -> Callable:
    """Modül bazlı okuma/yazma RBAC route koruyucusu (yetkisiz erişimde 403 Fiori sayfası)."""

    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            if not has_permission(module_key, action):
                return (
                    render_template(
                        "403.html",
                        required_module=module_key,
                        required_action=action,
                    ),
                    403,
                )
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def require_admin(fn: Callable) -> Callable:
    """Yalnızca aktif sistem yöneticisi (sistem_yoneticisi=True) rolüne izin verir."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        user = get_current_user()
        if user is None or not user.aktif or not user.sistem_yoneticisi:
            return (
                render_template(
                    "403.html",
                    required_module="sistem_yonetimi",
                    required_action="yazma",
                ),
                403,
            )
        return fn(*args, **kwargs)

    return wrapper


def require_kdv_kilidi_manager(fn: Callable) -> Callable:
    """KDV dönem kilitleme ve kilit açma işlemlerine yalnızca ADMIN / YÖNETİCİ / MUHASEBE rolüne izin verir."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        if not can_manage_kdv_kilidi():
            return (
                render_template(
                    "403.html",
                    required_module="finans",
                    required_action="yazma",
                ),
                403,
            )
        return fn(*args, **kwargs)

    return wrapper


def _load_test_bypass_session(db: Session) -> tuple[Kullanicilar | None, Firmalar | None]:
    """TESTING=True ve TEST_BYPASS_AUTH=True modunda mevcut test istemcisi için varsayılan oturum."""
    admin = db.scalar(
        select(Kullanicilar)
        .where(Kullanicilar.aktif.is_(True))
        .order_by(Kullanicilar.sistem_yoneticisi.desc(), Kullanicilar.id.asc())
        .limit(1)
    )
    firma = db.scalar(
        select(Firmalar).where(Firmalar.aktif.is_(True)).order_by(Firmalar.id.asc()).limit(1)
    )
    return admin, firma


def init_app_auth(app: Flask) -> None:
    """Flask uygulamasına global kimlik doğrulama ve firma seçim denetimini bağlar."""

    @app.before_request
    def enforce_authentication_and_company():
        g.current_user = None
        g.active_firma = None
        g.active_firma_id = None
        g.active_yetki = None
        g.authorized_firmalar = []

        endpoint = request.endpoint or ""
        if endpoint in PUBLIC_ENDPOINTS or endpoint.endswith(".static"):
            return None

        db = get_db()
        user_id = session.get("user_id")
        user: Kullanicilar | None = db.get(Kullanicilar, user_id) if user_id else None

        # Yalnızca TESTING=True ve açıkça TEST_BYPASS_AUTH=True/1 ayarlandığında otomatik admin bağla (üretimde her zaman kapalı)
        if (
            user is None
            and current_app.config.get("TESTING") is True
            and current_app.config.get("TEST_BYPASS_AUTH") in (True, 1, "1")
        ):
            user, default_firma = _load_test_bypass_session(db)
            if user is not None:
                g.current_user = user
                g.authorized_firmalar = get_user_authorized_firmalar(db, user)
                if default_firma is not None:
                    g.active_firma = default_firma
                    g.active_firma_id = default_firma.id
                    g.active_yetki = get_user_firma_yetki(db, user, default_firma.id)
                    if request.blueprint in ("kdv_iade", "fatura", "gelen_fatura"):
                        from core.kdv import sync_otomatik_kdv_donem_kilitleri

                        sync_otomatik_kdv_donem_kilitleri(
                            db,
                            firma_id=default_firma.id,
                            include_invoice_history=(request.blueprint == "kdv_iade"),
                        )
                return None

        if user is None or not user.aktif:
            session.pop("user_id", None)
            session.pop("aktif_firma_id", None)
            session.pop("oturum_surum", None)
            next_url = request.full_path if request.query_string else request.path
            return redirect(url_for("auth.login", next=next_url))

        db_session_ver = int(getattr(user, "oturum_surum", 1) or 1)
        sess_ver = session.get("oturum_surum")
        ver_mismatch = False
        if sess_ver is None:
            if not current_app.config.get("TESTING"):
                ver_mismatch = True
        else:
            try:
                if int(sess_ver) != db_session_ver:
                    ver_mismatch = True
            except (TypeError, ValueError):
                ver_mismatch = True

        if ver_mismatch:
            session.clear()
            flash_error(
                "Hesap bilgileriniz veya yetkileriniz güncellendiği için oturumunuz sonlandırıldı. "
                "Lütfen yeniden giriş yapınız."
            )
            return redirect(url_for("auth.login"))

        g.current_user = user
        if (
            getattr(user, "sifre_degistir_zorunlu", False)
            and is_forced_password_change_enabled(current_app.config)
            and endpoint not in FORCED_PASSWORD_ENDPOINTS
        ):
            return redirect(url_for("auth.sifre_degistir"))
        authorized_firmalar = get_user_authorized_firmalar(db, user)
        g.authorized_firmalar = authorized_firmalar

        if endpoint in COMPANY_SELECTION_ENDPOINTS or (
            user.sistem_yoneticisi and endpoint in SYSADMIN_PRE_COMPANY_ENDPOINTS
        ):
            cur_fid = session.get("aktif_firma_id")
            if cur_fid:
                match = next((f for f in authorized_firmalar if f.id == cur_fid), None)
                if match is not None:
                    g.active_firma = match
                    g.active_firma_id = match.id
                    g.active_yetki = get_user_firma_yetki(db, user, match.id)
            return None

        if not authorized_firmalar:
            session.clear()
            flash_error("Hesabınıza atanmış aktif bir firma bulunmuyor. Lütfen sistem yöneticisiyle görüşün.")
            return redirect(url_for("auth.login"))

        aktif_firma_id = session.get("aktif_firma_id")
        selected = next((f for f in authorized_firmalar if f.id == aktif_firma_id), None)

        # Tek yetkili firma olsa bile otomatik seçim yapılmaz; kullanıcı Firma Seçimi ekranından onaylar
        if selected is None:
            return redirect(url_for("auth.firma_sec"))

        g.active_firma = selected
        g.active_firma_id = selected.id
        g.active_yetki = get_user_firma_yetki(db, user, selected.id)

        if request.blueprint in ("kdv_iade", "fatura", "gelen_fatura"):
            from core.kdv import sync_otomatik_kdv_donem_kilitleri

            sync_otomatik_kdv_donem_kilitleri(
                db,
                firma_id=selected.id,
                include_invoice_history=(request.blueprint == "kdv_iade"),
            )

        # Kart bazlı açık yetkilendirme tanımlı kullanıcılar için doğrudan URL koruması
        if not user.sistem_yoneticisi and user.izinli_kartlar is not None:
            card_key = resolve_endpoint_card_key(endpoint, request.args)
            if card_key is not None and not can_access_card(card_key):
                return (
                    render_template(
                        "403.html",
                        required_module=card_key,
                        required_action="okuma",
                    ),
                    403,
                )
        return None
