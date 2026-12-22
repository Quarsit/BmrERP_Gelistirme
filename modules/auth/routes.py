"""Kimlik Doğrulama, Firma Seçimi ve Sistem Yönetimi (Kullanıcı, Firma, Yetki Matrisi) rotaları."""

from __future__ import annotations

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy import select

from core.auth import (
    get_active_firma_id,
    get_current_user,
    get_user_authorized_firmalar,
    is_forced_password_change_enabled,
    require_admin,
)
from core.database import get_db
from core.eposta import serialize_smtp_settings, validate_and_apply_smtp_fields
from core.models import (
    BIRIM_SECENEKLERI,
    PARA_BIRIMLERI,
    ROL_ADLARI,
    Firmalar,
    KullaniciFirmaYetkileri,
    Kullanicilar,
)
from core.navigation import (
    ALL_CARD_KEYS,
    ALL_HUB_KEYS,
    CARD_CATALOG,
    HUB_SPECS,
    build_default_hub_card_permissions,
)
from core.security import login_attempt_tracker, rotate_csrf_token
from core.smtp_guvenlik import SmtpKeyMissingError
from core.utils import flash_error, flash_info, flash_success, flash_warning, generate_next_code
from modules.auth import services

auth_bp = Blueprint(
    "auth",
    __name__,
    url_prefix="/auth",
    template_folder="templates",
)


# ============================================================================
# 1. GİRİŞ, ÇIKIŞ, FİRMA SEÇİMİ VE ŞİFRE DEĞİŞTİRME
# ============================================================================

@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("launchpad.index"))

    if request.method == "POST":
        db = get_db()
        username = request.form.get("kullanici_adi", "")
        password = request.form.get("sifre", "")
        client_ip = request.remote_addr or "unknown"
        max_attempts = current_app.config.get("LOGIN_MAX_ATTEMPTS")
        lockout_seconds = current_app.config.get("LOGIN_LOCKOUT_SECONDS")

        is_locked, remaining_sec = login_attempt_tracker.is_locked(client_ip, username)
        if is_locked:
            remaining_min = max(1, (remaining_sec + 59) // 60)
            flash_error(
                f"Çok fazla başarısız giriş denemesi. Lütfen {remaining_min} dakika sonra tekrar deneyiniz."
            )
            return render_template("auth/login.html", kullanici_adi=username), 429

        user, err = services.authenticate_user(db, username, password)
        if err or user is None:
            locked_now, remaining_sec = login_attempt_tracker.record_failure(
                client_ip,
                username,
                max_attempts=max_attempts,
                lockout_seconds=lockout_seconds,
            )
            if locked_now:
                remaining_min = max(1, (remaining_sec + 59) // 60)
                flash_error(
                    f"Çok fazla başarısız giriş denemesi. Hesap girişi {remaining_min} dakika süreyle geçici olarak kilitlendi."
                )
                return render_template("auth/login.html", kullanici_adi=username), 429
            flash_error(err or "Giriş başarısız.")
            return render_template("auth/login.html", kullanici_adi=username), 401

        firmalar = get_user_authorized_firmalar(db, user)
        if not firmalar:
            flash_error("Hesabınıza atanmış aktif bir firma bulunmuyor. Sistem yöneticisine başvurunuz.")
            return render_template("auth/login.html", kullanici_adi=username), 403

        login_attempt_tracker.reset(client_ip, username)
        session.clear()
        session.permanent = True
        session["user_id"] = user.id
        session["oturum_surum"] = int(getattr(user, "oturum_surum", 1) or 1)
        rotate_csrf_token()
        if getattr(user, "sifre_degistir_zorunlu", False) and is_forced_password_change_enabled(
            current_app.config
        ):
            flash_warning("İlk giriş: güvenliğiniz için başlangıç şifrenizi değiştirmeniz zorunludur.")
            return redirect(url_for("auth.sifre_degistir"))
        # Yetkili firma sayısı 1 olsa bile her girişte zorunlu Firma Seçimi ekranına yönlendir
        return redirect(url_for("auth.firma_sec"))

    return render_template("auth/login.html", kullanici_adi="")


@auth_bp.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    flash_info("Oturumunuz güvenli şekilde kapatıldı.")
    return redirect(url_for("auth.login"))


@auth_bp.route("/firma-sec", methods=["GET", "POST"])
def firma_sec():
    db = get_db()
    user = get_current_user()
    if user is None:
        return redirect(url_for("auth.login"))

    firmalar = get_user_authorized_firmalar(db, user)
    if not firmalar:
        session.clear()
        flash_error("Yetkili olduğunuz aktif firma bulunamadı.")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        try:
            chosen_id = int(request.form.get("firma_id", "0"))
        except ValueError:
            chosen_id = 0
        matched = next((f for f in firmalar if f.id == chosen_id), None)
        if matched is None:
            flash_error("Seçtiğiniz firma için erişim yetkiniz bulunmuyor.")
        else:
            session["aktif_firma_id"] = matched.id
            flash_success(f"Aktif firma '{matched.unvan}' olarak seçildi.")
            return redirect(url_for("launchpad.index"))

    yetki_map = {
        y.firma_id: y.rol_adi
        for y in db.scalars(
            select(KullaniciFirmaYetkileri).where(KullaniciFirmaYetkileri.kullanici_id == user.id)
        ).all()
    }
    return render_template(
        "auth/firma_sec.html",
        firmalar=firmalar,
        yetki_map=yetki_map,
    )


@auth_bp.route("/firma-degistir", methods=["POST"])
def firma_degistir():
    db = get_db()
    user = get_current_user()
    if user is None:
        return redirect(url_for("auth.login"))

    firmalar = get_user_authorized_firmalar(db, user)
    try:
        chosen_id = int(request.form.get("firma_id", "0"))
    except ValueError:
        chosen_id = 0

    matched = next((f for f in firmalar if f.id == chosen_id), None)
    if matched is None:
        flash_error("Seçilen firmaya geçiş yetkiniz yok.")
    else:
        session["aktif_firma_id"] = matched.id
        flash_success(f"Çalışma firması '{matched.unvan}' olarak değiştirildi.")
    return redirect(url_for("launchpad.index"))


@auth_bp.route("/sifre-degistir", methods=["GET", "POST"])
def sifre_degistir():
    db = get_db()
    user = get_current_user()
    if user is None:
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        errors = services.change_user_password(
            db,
            user,
            current_password=request.form.get("mevcut_sifre", ""),
            new_password=request.form.get("yeni_sifre", ""),
            confirm_password=request.form.get("yeni_sifre_tekrar", ""),
        )
        if not errors:
            session["oturum_surum"] = int(getattr(user, "oturum_surum", 1) or 1)
            flash_success("Şifreniz başarıyla güncellendi.")
            return redirect(url_for("auth.firma_sec"))
        for err in errors:
            flash_error(err)

    return render_template("auth/sifre_degistir.html")


# ============================================================================
# 2. FİRMA TANIMLARI (YÖNETİCİ / SİSTEM YÖNETİCİSİ)
# ============================================================================

@auth_bp.route("/firmalar")
@require_admin
def firmalar_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    firmalar = services.list_firmalar(db, **filters)
    return render_template(
        "auth/firmalar_list.html",
        firmalar=firmalar,
        filters=filters,
    )


@auth_bp.route("/firmalar/yeni", methods=["GET", "POST"])
@require_admin
def firma_create():
    db = get_db()
    suggested_code = generate_next_code(db, Firmalar, "kod", "FRM", width=3)

    if request.method == "POST":
        form_data = request.form.to_dict()
        firma, errors = services.validate_and_save_firma(
            db, form_data, creator_user=get_current_user()
        )
        if not errors and firma is not None:
            flash_success(f"'{firma.kod} - {firma.unvan}' firması oluşturuldu.")
            return redirect(url_for("auth.firmalar_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "auth/firma_form.html",
            is_edit=False,
            firma=None,
            form_data=form_data,
            para_birimleri=PARA_BIRIMLERI,
        )

    default_data = {
        "kod": suggested_code,
        "kisa_kod": "",
        "varsayilan_para_birimi": "USD",
        "aktif": True,
    }
    return render_template(
        "auth/firma_form.html",
        is_edit=False,
        firma=None,
        form_data=default_data,
        para_birimleri=PARA_BIRIMLERI,
    )


@auth_bp.route("/firmalar/<int:firma_id>/duzenle", methods=["GET", "POST"])
@require_admin
def firma_edit(firma_id: int):
    db = get_db()
    firma = db.get(Firmalar, firma_id)
    if firma is None:
        abort(404)

    if request.method == "POST":
        form_data = request.form.to_dict()
        updated, errors = services.validate_and_save_firma(db, form_data, instance=firma)
        if not errors and updated is not None:
            flash_success(f"'{updated.kod} - {updated.unvan}' firması güncellendi.")
            return redirect(url_for("auth.firmalar_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "auth/firma_form.html",
            is_edit=True,
            firma=firma,
            form_data=form_data,
            para_birimleri=PARA_BIRIMLERI,
        )

    form_data = {
        "kod": firma.kod,
        "kisa_kod": firma.kisa_kod or firma.resolved_kisa_kod,
        "unvan": firma.unvan,
        "vergi_dairesi": firma.vergi_dairesi or "",
        "vergi_no": firma.vergi_no or "",
        "adres": firma.adres or "",
        "varsayilan_para_birimi": firma.varsayilan_para_birimi,
        "aktif": firma.aktif,
    }
    return render_template(
        "auth/firma_form.html",
        is_edit=True,
        firma=firma,
        form_data=form_data,
        para_birimleri=PARA_BIRIMLERI,
    )


# ============================================================================
# 3. KULLANICI & YETKİ MATRİSİ YÖNETİMİ (RBAC)
# ============================================================================

@auth_bp.route("/kullanicilar")
@require_admin
def kullanicilar_list():
    db = get_db()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
    }
    kullanicilar = services.list_kullanicilar(db, **filters)
    return render_template(
        "auth/kullanicilar_list.html",
        kullanicilar=kullanicilar,
        filters=filters,
    )


def _build_kullanici_rbac_form_context(
    db,
    hedef_user: Kullanicilar | None = None,
    *,
    selected_hubs: list[str] | None = None,
    selected_cards: list[str] | None = None,
    selected_firma_ids: list[int] | None = None,
    genel_islem_yetkisi: str | None = None,
) -> dict:
    """Kullanıcı formunda firma seçimi, genel işlem yetkisi, Birim öneri ve Hub/Alt Kart matrisi bağlamını hazırlar."""
    firmalar = list(
        db.scalars(select(Firmalar).where(Firmalar.aktif.is_(True)).order_by(Firmalar.kod)).all()
    )

    if selected_firma_ids is None:
        if hedef_user is not None:
            selected_firma_ids = [
                y.firma_id
                for y in db.scalars(
                    select(KullaniciFirmaYetkileri).where(
                        KullaniciFirmaYetkileri.kullanici_id == hedef_user.id
                    )
                ).all()
            ]
        else:
            active_fid = get_active_firma_id()
            if active_fid and any(f.id == active_fid for f in firmalar):
                selected_firma_ids = [active_fid]
            elif firmalar:
                selected_firma_ids = [firmalar[0].id]
            else:
                selected_firma_ids = []

    if genel_islem_yetkisi is None:
        if hedef_user is not None and not hedef_user.sistem_yoneticisi:
            user_yetkiler = list(
                db.scalars(
                    select(KullaniciFirmaYetkileri).where(
                        KullaniciFirmaYetkileri.kullanici_id == hedef_user.id
                    )
                ).all()
            )
            if user_yetkiler and all(y.rol_adi == "İZLEYİCİ" for y in user_yetkiler):
                genel_islem_yetkisi = "SALT_OKUNUR"
            else:
                genel_islem_yetkisi = "TAM_YETKI"
        else:
            genel_islem_yetkisi = "TAM_YETKI"

    if selected_hubs is None:
        if hedef_user is not None:
            if hedef_user.sistem_yoneticisi:
                selected_hubs = list(ALL_HUB_KEYS)
            elif hedef_user.izinli_hublar_list is not None:
                selected_hubs = list(hedef_user.izinli_hublar_list)
            else:
                selected_hubs, _ = build_default_hub_card_permissions(hedef_user.birim)
        else:
            selected_hubs = []

    if selected_cards is None:
        if hedef_user is not None:
            if hedef_user.sistem_yoneticisi:
                selected_cards = list(ALL_CARD_KEYS)
            elif hedef_user.izinli_kartlar_list is not None:
                selected_cards = list(hedef_user.izinli_kartlar_list)
            else:
                _, selected_cards = build_default_hub_card_permissions(hedef_user.birim)
        else:
            selected_cards = []

    birim_presets: dict[str, dict[str, list[str]]] = {}
    for b_kod, _ in BIRIM_SECENEKLERI:
        h_list, c_list = build_default_hub_card_permissions(b_kod)
        birim_presets[b_kod] = {"hubs": h_list, "cards": c_list}

    rol_presets: dict[str, dict[str, list[str]]] = {}
    for r_kod in ROL_ADLARI:
        h_list, c_list = build_default_hub_card_permissions(None, r_kod)
        rol_presets[r_kod] = {"hubs": h_list, "cards": c_list}

    return {
        "firmalar": firmalar,
        "selected_firma_ids": set(selected_firma_ids),
        "genel_islem_yetkisi": genel_islem_yetkisi,
        "user_smtp": serialize_smtp_settings(hedef_user) if hedef_user is not None else serialize_smtp_settings(object()),
        "birim_secenekleri": BIRIM_SECENEKLERI,
        "rol_adlari": ROL_ADLARI,
        "hub_specs": HUB_SPECS,
        "card_catalog": CARD_CATALOG,
        "selected_hubs": set(selected_hubs),
        "selected_cards": set(selected_cards),
        "birim_presets_json": {"birimler": birim_presets, "roller": rol_presets},
    }


@auth_bp.route("/kullanicilar/yeni", methods=["GET", "POST"])
@require_admin
def kullanici_create():
    db = get_db()
    current_user = get_current_user()
    can_grant_sysadmin = bool(current_user and current_user.sistem_yoneticisi)

    if request.method == "POST":
        form_data = request.form.to_dict()
        matrix_submitted = form_data.get("hub_matrix_submitted") == "1"
        req_hubs = request.form.getlist("izinli_hublar") if matrix_submitted else None
        req_cards = request.form.getlist("izinli_kartlar") if matrix_submitted else None
        req_firmalar = (
            [int(x) for x in request.form.getlist("yetkili_firma_ids") if x.isdigit()]
            if matrix_submitted
            else None
        )
        req_genel_yetki = form_data.get("genel_islem_yetkisi") if matrix_submitted else None

        user, errors = services.validate_and_save_kullanici(
            db,
            form_data,
            can_grant_sysadmin=can_grant_sysadmin,
            izinli_hublar=req_hubs,
            izinli_kartlar=req_cards,
            yetkili_firma_ids=req_firmalar,
            genel_islem_yetkisi=req_genel_yetki,
        )
        if not errors and user is not None:
            flash_success(
                f"'{user.kullanici_adi} ({user.ad_soyad})' kullanıcısı ve yetkileri kaydedildi."
            )
            return redirect(url_for("auth.kullanicilar_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "auth/kullanici_form.html",
            is_edit=False,
            hedef_user=None,
            form_data=form_data,
            can_grant_sysadmin=can_grant_sysadmin,
            **_build_kullanici_rbac_form_context(
                db,
                selected_hubs=req_hubs or [],
                selected_cards=req_cards or [],
                selected_firma_ids=req_firmalar if req_firmalar is not None else [],
                genel_islem_yetkisi=req_genel_yetki or "TAM_YETKI",
            ),
        )

    default_data = {
        "aktif": True,
        "sistem_yoneticisi": False,
        "reklamasyon_indirim_onay": False,
        "birim": "",
    }
    return render_template(
        "auth/kullanici_form.html",
        is_edit=False,
        hedef_user=None,
        form_data=default_data,
        can_grant_sysadmin=can_grant_sysadmin,
        **_build_kullanici_rbac_form_context(db),
    )


@auth_bp.route("/kullanicilar/<int:user_id>/duzenle", methods=["GET", "POST"])
@require_admin
def kullanici_edit(user_id: int):
    db = get_db()
    hedef_user = db.get(Kullanicilar, user_id)
    if hedef_user is None:
        abort(404)
    current_user = get_current_user()
    can_grant_sysadmin = bool(current_user and current_user.sistem_yoneticisi)

    if request.method == "POST":
        form_data = request.form.to_dict()
        matrix_submitted = form_data.get("hub_matrix_submitted") == "1"
        req_hubs = request.form.getlist("izinli_hublar") if matrix_submitted else None
        req_cards = request.form.getlist("izinli_kartlar") if matrix_submitted else None
        req_firmalar = (
            [int(x) for x in request.form.getlist("yetkili_firma_ids") if x.isdigit()]
            if matrix_submitted
            else None
        )
        req_genel_yetki = form_data.get("genel_islem_yetkisi") if matrix_submitted else None

        updated, errors = services.validate_and_save_kullanici(
            db,
            form_data,
            instance=hedef_user,
            can_grant_sysadmin=can_grant_sysadmin,
            izinli_hublar=req_hubs,
            izinli_kartlar=req_cards,
            yetkili_firma_ids=req_firmalar,
            genel_islem_yetkisi=req_genel_yetki,
        )
        if not errors and updated is not None and form_data.get("user_smtp_submitted") == "1":
            try:
                smtp_ok, smtp_err, _ = validate_and_apply_smtp_fields(updated, form_data)
                if not smtp_ok:
                    errors.append(smtp_err or "Kişisel SMTP ayarları geçersiz.")
                else:
                    db.commit()
            except SmtpKeyMissingError as exc:
                db.rollback()
                errors.append(str(exc))
        if not errors and updated is not None:
            flash_success(f"'{updated.kullanici_adi}' kullanıcısı ve yetkileri güncellendi.")
            return redirect(url_for("auth.kullanicilar_list"))
        for err in errors:
            flash_error(err)
        return render_template(
            "auth/kullanici_form.html",
            is_edit=True,
            hedef_user=hedef_user,
            form_data=form_data,
            can_grant_sysadmin=can_grant_sysadmin,
            **_build_kullanici_rbac_form_context(
                db,
                hedef_user,
                selected_hubs=req_hubs,
                selected_cards=req_cards,
                selected_firma_ids=req_firmalar,
                genel_islem_yetkisi=req_genel_yetki,
            ),
        )

    form_data = {
        "kullanici_adi": hedef_user.kullanici_adi,
        "ad_soyad": hedef_user.ad_soyad,
        "eposta": hedef_user.eposta or "",
        "birim": hedef_user.birim or "",
        "sistem_yoneticisi": hedef_user.sistem_yoneticisi,
        "reklamasyon_indirim_onay": hedef_user.reklamasyon_indirim_onay,
        "aktif": hedef_user.aktif,
    }
    return render_template(
        "auth/kullanici_form.html",
        is_edit=True,
        hedef_user=hedef_user,
        form_data=form_data,
        can_grant_sysadmin=can_grant_sysadmin,
        **_build_kullanici_rbac_form_context(db, hedef_user),
    )


@auth_bp.route("/kullanicilar/<int:user_id>/yetkiler", methods=["GET", "POST"])
@require_admin
def kullanici_yetkiler(user_id: int):
    """Eski ayrı modül yetki matrisi sayfası tek birleşik kullanıcı düzenleme formuna yönlendirilir."""
    db = get_db()
    if db.get(Kullanicilar, user_id) is None:
        abort(404)
    return redirect(url_for("auth.kullanici_edit", user_id=user_id))


@auth_bp.route("/kullanicilar/<int:user_id>/yetkiler/<int:yetki_id>/sil", methods=["POST"])
@require_admin
def kullanici_yetki_sil(user_id: int, yetki_id: int):
    db = get_db()
    ok, err = services.delete_kullanici_firma_yetki(
        db, kullanici_id=user_id, yetki_id=yetki_id
    )
    if ok:
        flash_success("Firma yetki ataması kaldırıldı.")
    else:
        flash_error(err or "Yetki silinemedi.")
    return redirect(url_for("auth.kullanici_yetkiler", user_id=user_id))
