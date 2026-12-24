"""MermerERP Flask Application Factory ve giriş noktası."""

from __future__ import annotations

import os
from datetime import date

import click
from flask import Flask, g, jsonify, request

from core.auth import (
    can_access_card,
    can_access_hub,
    can_access_reklamasyon,
    can_approve_reklamasyon_discount,
    can_delete_stock,
    can_edit_stock_cost,
    can_manage_kdv_kilidi,
    can_manage_system,
    can_read,
    can_view_stock_cost,
    can_write,
    get_active_firma,
    get_current_user,
    init_app_auth,
)
from core.config import Config
from core.database import check_db_connection, init_app_db, init_db
from core.eposta import hesap_coz
from core.i18n_docs import build_doc_email_template, resolve_cari_doc_lang
from core.navigation import (
    build_context_subnav,
    build_hub_nav_groups,
    resolve_back_fallback_url,
    resolve_parent_hub,
)
from core.registry import module_registry
from core.security import init_app_security
from core.tcmb import TCMB_START_DATE, start_background_tcmb_sync, sync_tcmb_rates
from core.utils import register_template_filters
from modules import register_all_modules


def create_app() -> Flask:
    """Modüler MermerERP Flask uygulamasını oluşturur ve yapılandırır."""
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", Config.SECRET_KEY)
    app.config["DEBUG"] = Config.DEBUG
    app.config["ENV"] = (
        os.getenv("ORTAM") or os.getenv("FLASK_ENV") or os.getenv("ENV") or Config.ENV
    ).strip().lower()
    app.config["SESSION_COOKIE_HTTPONLY"] = Config.SESSION_COOKIE_HTTPONLY
    app.config["SESSION_COOKIE_SAMESITE"] = Config.SESSION_COOKIE_SAMESITE
    app.config["SESSION_COOKIE_SECURE"] = Config.SESSION_COOKIE_SECURE
    app.config["PERMANENT_SESSION_LIFETIME"] = Config.PERMANENT_SESSION_LIFETIME
    app.config["MAX_CONTENT_LENGTH"] = Config.MAX_CONTENT_LENGTH

    # Veritabanı oturum yaşam döngüsü, güvenlik katmanı, kimlik doğrulama ve Jinja TR formatlama filtreleri
    init_app_db(app)
    init_app_security(app)
    init_app_auth(app)
    register_template_filters(app)

    # Tüm ERP modüllerini (Blueprint + Launchpad Tile metadata) kaydet
    register_all_modules()
    module_registry.init_app(app)

    # Tüm şablonlara ortak Shell Bar, aktif firma ve RBAC yardımcı bağlamını enjekte et
    @app.context_processor
    def inject_shell_context() -> dict:
        db_online, _ = check_db_connection()
        current_user = get_current_user()
        nav_groups = (
            build_hub_nav_groups(
                can_access_hub_fn=can_access_hub,
                can_access_card_fn=can_access_card,
            )
            if current_user is not None
            else []
        )
        nav_back_url = resolve_back_fallback_url(request.endpoint)
        parent_hub = (
            resolve_parent_hub(
                request.endpoint,
                request_args=request.args,
                referrer=request.referrer,
            )
            if current_user is not None
            else None
        )
        context_subnav = (
            build_context_subnav(
                request.endpoint,
                request_args=request.args,
                can_read_fn=can_read,
                can_write_fn=can_write,
                can_view_cost_fn=can_view_stock_cost,
            )
            if current_user is not None
            else None
        )
        active_hub_key: str | None = None
        if request.endpoint == "launchpad.hub_view" and request.view_args:
            active_hub_key = str(request.view_args.get("hub_kodu") or "").strip().lower() or None
        elif parent_hub is not None:
            active_hub_key = parent_hub.get("key")
        active_nav_group = (
            next((grp for grp in nav_groups if grp["key"] == active_hub_key), None)
            if active_hub_key
            else None
        )
        active_firma = get_active_firma()
        active_smtp_account, active_smtp_error = (
            hesap_coz(current_user, active_firma) if current_user is not None else (None, None)
        )
        return {
            "app_name": Config.APP_NAME,
            "app_subtitle": Config.APP_SUBTITLE,
            "app_version": Config.APP_VERSION,
            "nav_groups": nav_groups,
            "active_nav_group": active_nav_group,
            "nav_back_url": nav_back_url,
            "parent_hub": parent_hub,
            "context_subnav": context_subnav,
            "db_online": db_online,
            "current_user": current_user,
            "active_firma": active_firma,
            "active_smtp_account": active_smtp_account,
            "active_smtp_error": active_smtp_error,
            "authorized_firmalar": getattr(g, "authorized_firmalar", []),
            "can_read": can_read,
            "can_write": can_write,
            "can_access_hub": can_access_hub,
            "can_access_card": can_access_card,
            "can_manage_system": can_manage_system,
            "can_manage_kdv_kilidi": can_manage_kdv_kilidi,
            "can_view_stock_cost": can_view_stock_cost,
            "can_edit_stock_cost": can_edit_stock_cost,
            "can_delete_stock": can_delete_stock,
            "can_approve_reklamasyon_discount": can_approve_reklamasyon_discount,
            "can_access_reklamasyon": can_access_reklamasyon,
            "resolve_cari_doc_lang": resolve_cari_doc_lang,
            "build_doc_email_template": build_doc_email_template,
        }

    @app.route("/api/limanlar", methods=["GET", "POST"])
    def api_limanlar():
        """Hızlı Liman Ekleme ve tür bazlı (POL/POD) listeleme API uç noktası."""
        from core.database import get_db
        from core.params import list_active_limanlar, save_liman_record

        current_user = get_current_user()
        if current_user is None:
            return jsonify({"ok": False, "errors": ["Oturum açmanız gerekiyor."]}), 401

        db = get_db()
        if request.method == "GET":
            tur = (request.args.get("tur") or "").strip().lower()
            rows = list_active_limanlar(
                db,
                yukleme_only=(tur == "pol"),
                bosaltma_only=(tur == "pod"),
            )
            return jsonify(
                {
                    "ok": True,
                    "limanlar": [
                        {
                            "id": r.id,
                            "ad": r.ad,
                            "ulke": r.ulke,
                            "display_label": r.display_label,
                            "yukleme_limani": bool(r.yukleme_limani),
                            "bosaltma_limani": bool(r.bosaltma_limani),
                        }
                        for r in rows
                    ],
                }
            )

        if not (
            can_manage_system()
            or can_write("master_data")
            or can_write("siparis")
            or can_write("sevkiyat")
            or can_write("finans")
        ):
            return jsonify({"ok": False, "errors": ["Liman ekleme yetkiniz bulunmuyor."]}), 403

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = request.form

        rec, errors = save_liman_record(db, payload)
        if errors or rec is None:
            return jsonify({"ok": False, "errors": errors or ["Liman kaydedilemedi."]}), 400

        return (
            jsonify(
                {
                    "ok": True,
                    "liman": {
                        "id": rec.id,
                        "ad": rec.ad,
                        "ulke": rec.ulke,
                        "display_label": rec.display_label,
                        "yukleme_limani": bool(rec.yukleme_limani),
                        "bosaltma_limani": bool(rec.bosaltma_limani),
                    },
                }
            ),
            201,
        )

    # CLI: flask init-db
    @app.cli.command("init-db")
    def init_db_command() -> None:
        """PostgreSQL üzerinde tüm MermerERP tablolarını oluşturur, yükseltir ve temel verileri yükler."""
        tables = init_db()
        click.echo(f"Tablolar başarıyla oluşturuldu/doğrulandı: {', '.join(tables)}")

    @app.cli.command("check-db")
    def check_db_command() -> None:
        """PostgreSQL veritabanı bağlantısını test eder."""
        ok, msg = check_db_connection()
        if ok:
            click.echo(f"OK: {msg}")
        else:
            raise click.ClickException(f"Bağlantı hatası: {msg}")

    @app.cli.command("sync-tcmb")
    @click.option(
        "--start",
        "start_str",
        default=TCMB_START_DATE.isoformat(),
        show_default=True,
        help="Başlangıç tarihi (YYYY-AA-GG).",
    )
    @click.option(
        "--end",
        "end_str",
        default=None,
        help="Bitiş tarihi (YYYY-AA-GG). Boş bırakılırsa TCMB son bülten tarihine kadar çeker.",
    )
    def sync_tcmb_command(start_str: str, end_str: str | None) -> None:
        """TCMB XML servisinden eksik USD/EUR kurlarını çeker ve tatil günlerini önbelleğe alır."""
        start_d = date.fromisoformat(start_str)
        end_d = date.fromisoformat(end_str) if end_str else None
        click.echo(f"TCMB senkronizasyonu başlatılıyor ({start_d.isoformat()} -> bugün)...")
        result = sync_tcmb_rates(start_date=start_d, end_date=end_d)
        click.echo(
            f"Tamamlandı ({result['start_date']} .. {result['end_date']}): "
            f"Eklenen iş günü: {result['added_business_days']}, "
            f"Tatil önbelleği: {result['cached_holidays']}, "
            f"Hafta sonu önbelleği: {result['cached_weekends']}, "
            f"Zaten kayıtlı/atlanan: {result['skipped_existing']}, "
            f"Başarısız: {result['failed_days']}"
        )

    @app.cli.command("smtp-sifrele")
    @click.option(
        "--geri-al",
        "geri_al",
        is_flag=True,
        default=False,
        help="Şifreli (enc:v1:) SMTP parolalarını düz metne geri çevirir.",
    )
    def smtp_sifrele_command(geri_al: bool) -> None:
        """Firmalar ve Kullanicilar tablolarındaki SMTP parolalarını Fernet (enc:v1:) ile şifreler veya geri alır."""
        from sqlalchemy import select as sa_select

        from core.database import db_session
        from core.models import Firmalar, Kullanicilar
        from core.smtp_guvenlik import (
            SmtpKeyMissingError,
            SmtpPasswordDecryptError,
            decrypt_smtp_password,
            encrypt_smtp_password,
            is_encrypted_password,
        )

        updated_count = 0
        skipped_count = 0
        try:
            with db_session() as db:
                entities = list(db.scalars(sa_select(Firmalar)).all()) + list(
                    db.scalars(sa_select(Kullanicilar)).all()
                )
                for entity in entities:
                    stored = (entity.smtp_parola_enc or "").strip()
                    if not stored:
                        continue
                    if geri_al:
                        if not is_encrypted_password(stored):
                            skipped_count += 1
                            continue
                        entity.smtp_parola_enc = decrypt_smtp_password(stored)
                        updated_count += 1
                    else:
                        if is_encrypted_password(stored):
                            skipped_count += 1
                            continue
                        entity.smtp_parola_enc = encrypt_smtp_password(stored)
                        updated_count += 1
        except (SmtpKeyMissingError, SmtpPasswordDecryptError) as exc:
            raise click.ClickException(str(exc)) from exc

        islem = "geri alındı" if geri_al else "şifrelendi"
        click.echo(f"SMTP parolaları {islem}: güncellenen={updated_count}, atlanan={skipped_count}")

    return app


app = create_app()


if __name__ == "__main__":
    if os.getenv("TCMB_AUTO_SYNC", "1").strip().lower() not in {"0", "false", "no"}:
        if not Config.DEBUG or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
            start_background_tcmb_sync()
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG)
