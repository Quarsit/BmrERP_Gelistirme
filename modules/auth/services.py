"""Kimlik doğrulama, firma yönetimi, kullanıcı ve RBAC yetki matrisi servisleri."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from core.audit import log_audit
from core.database import safe_commit
from core.models import (
    BIRIM_KODLARI,
    PARA_BIRIMLERI,
    ROL_ADLARI,
    YETKI_MODUL_ANAHTARLARI,
    Firmalar,
    KullaniciFirmaYetkileri,
    Kullanicilar,
    build_default_permissions,
)
from core.navigation import (
    ALL_CARD_KEYS,
    ALL_HUB_KEYS,
    derive_module_permissions_from_cards,
)
from core.utils import code_upper, is_checked, tr_upper, tr_upper_opt

logger = logging.getLogger(__name__)


def normalize_username(raw: str | None) -> str:
    """Kullanıcı adını e-posta ise küçük harf, değilse ASCII BÜYÜK HARF olarak normalize eder."""
    text = (raw or "").strip()
    if not text:
        return ""
    if "@" in text:
        return text.lower()
    return code_upper(text)


# ============================================================================
# 1. KİMLİK DOĞRULAMA
# ============================================================================

def authenticate_user(
    session: Session,
    username: str,
    password: str,
) -> tuple[Kullanicilar | None, str | None]:
    """Kullanıcı adı (veya e-posta) ve şifre doğrulaması yapar; son giriş zamanını günceller."""
    cleaned = (username or "").strip()
    if not cleaned or not password:
        return None, "Kullanıcı adı ve şifre zorunludur."

    norm = normalize_username(cleaned)
    user = session.scalar(
        select(Kullanicilar).where(
            or_(
                func.lower(Kullanicilar.kullanici_adi) == cleaned.lower(),
                Kullanicilar.kullanici_adi == norm,
                func.lower(Kullanicilar.eposta) == cleaned.lower(),
            )
        )
    )
    if user is None or not user.check_password(password):
        return None, "Kullanıcı adı veya şifre hatalı."
    if not user.aktif:
        return None, "Bu kullanıcı hesabı pasif durumdadır. Sistem yöneticisiyle iletişime geçiniz."

    user.son_giris = datetime.now(UTC)
    ok, err = safe_commit(session)
    if not ok:
        logger.warning(
            "authenticate_user: son_giris güncellenemedi (user_id=%s): %s",
            user.id,
            err,
        )
    return user, None


def change_user_password(
    session: Session,
    user: Kullanicilar,
    *,
    current_password: str,
    new_password: str,
    confirm_password: str,
) -> list[str]:
    errors: list[str] = []
    if not user.check_password(current_password):
        errors.append("Mevcut şifreniz hatalı.")
    if getattr(user, "sifre_degistir_zorunlu", False):
        if new_password == current_password:
            errors.append("Yeni şifre mevcut (başlangıç) şifreyle aynı olamaz.")
        if len(new_password or "") < 8:
            errors.append("İlk giriş şifre değişiminde yeni şifre en az 8 karakter olmalıdır.")
    if len(new_password or "") < 4:
        errors.append("Yeni şifre en az 4 karakter olmalıdır.")
    if new_password != confirm_password:
        errors.append("Yeni şifre ile şifre tekrarı uyuşmuyor.")
    if errors:
        return errors

    user.set_password(new_password)
    user.sifre_degistir_zorunlu = False
    user.oturum_surum = int(getattr(user, "oturum_surum", 1) or 1) + 1
    ok, err = safe_commit(session)
    if not ok:
        return [err or "Şifre güncellenemedi."]
    return []


# ============================================================================
# 2. FİRMA TANIMLARI (MULTI-COMPANY)
# ============================================================================

def list_firmalar(session: Session, *, q: str = "", durum: str = "") -> list[Firmalar]:
    stmt = select(Firmalar)
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                Firmalar.kod.ilike(like),
                Firmalar.unvan.ilike(like),
                Firmalar.vergi_no.ilike(like),
            )
        )
    if durum == "aktif":
        stmt = stmt.where(Firmalar.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(Firmalar.aktif.is_(False))
    return list(session.scalars(stmt.order_by(Firmalar.kod.asc())).all())


def validate_and_save_firma(
    session: Session,
    form: dict[str, Any],
    *,
    instance: Firmalar | None = None,
    creator_user: Kullanicilar | None = None,
) -> tuple[Firmalar | None, list[str]]:
    errors: list[str] = []

    kod = code_upper(form.get("kod"))
    raw_kisa = str(form.get("kisa_kod") or "").strip()
    tr_map = str.maketrans("ÇĞİÖŞÜçğıöşü", "CGIOSUCGIOSU")
    kisa_kod = "".join(ch for ch in raw_kisa.translate(tr_map).upper() if ch.isalnum())[:10]
    unvan = tr_upper((form.get("unvan") or "").strip())
    para_birimi = code_upper(form.get("varsayilan_para_birimi") or "USD")
    aktif = is_checked(form.get("aktif"))

    if not kod:
        errors.append("Firma kodu zorunludur (ör. FRM-001).")
    if not unvan:
        errors.append("Firma ünvanı zorunludur.")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir varsayılan para birimi seçiniz.")

    if errors:
        return None, errors

    is_new = instance is None
    if is_new:
        instance = Firmalar()
        session.add(instance)

    instance.kod = kod
    instance.unvan = unvan
    instance.kisa_kod = kisa_kod or instance.resolved_kisa_kod
    instance.vergi_dairesi = tr_upper_opt(form.get("vergi_dairesi"))
    instance.vergi_no = code_upper(form.get("vergi_no")) or None
    instance.adres = tr_upper_opt(form.get("adres"))
    instance.varsayilan_para_birimi = para_birimi
    instance.aktif = aktif

    if is_new and creator_user is not None:
        session.flush()
        yetki = KullaniciFirmaYetkileri(
            kullanici_id=creator_user.id,
            firma_id=instance.id,
            rol_adi="YÖNETİCİ",
        )
        yetki.set_yetkiler(build_default_permissions("YÖNETİCİ"))
        session.add(yetki)

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{kod}' firma kodu zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Firma kaydedilemedi."]
    return instance, []


# ============================================================================
# 3. KULLANICI & YETKİ MATRİSİ YÖNETİMİ (RBAC)
# ============================================================================

def list_kullanicilar(session: Session, *, q: str = "", durum: str = "") -> list[Kullanicilar]:
    stmt = select(Kullanicilar).options(
        joinedload(Kullanicilar.firma_yetkileri).joinedload(KullaniciFirmaYetkileri.firma)
    )
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                Kullanicilar.kullanici_adi.ilike(like),
                Kullanicilar.ad_soyad.ilike(like),
                Kullanicilar.eposta.ilike(f"%{q.strip()}%"),
            )
        )
    if durum == "aktif":
        stmt = stmt.where(Kullanicilar.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(Kullanicilar.aktif.is_(False))
    return list(session.scalars(stmt.order_by(Kullanicilar.kullanici_adi.asc())).unique().all())


def _resolve_synced_role(
    *,
    sistem_yoneticisi: bool,
    birim: str | None,
    card_keys: list[str],
    can_write: bool,
) -> str:
    """Seçilen birim, kartlar ve genel işlem yetkisine göre arka plan firma rolünü belirler."""
    if sistem_yoneticisi:
        return "YÖNETİCİ"
    if not can_write:
        return "İZLEYİCİ"
    if any(ck in ("kullanici-yetki", "firma-tanimlari", "sistem-denetim") for ck in card_keys):
        return "YÖNETİCİ"
    birim_map = {
        "MUHASEBE_FINANS": "MUHASEBE",
        "SEVKIYAT": "DEPO",
        "URETIM_STOK": "OPERASYON",
        "PAZARLAMA_SATIS": "OPERASYON",
        "YONETIM": "YÖNETİCİ",
        "ADMIN": "YÖNETİCİ",
    }
    return birim_map.get((birim or "").upper(), "OPERASYON")


def validate_and_save_kullanici(
    session: Session,
    form: dict[str, Any],
    *,
    instance: Kullanicilar | None = None,
    can_grant_sysadmin: bool = True,
    izinli_hublar: list[str] | None = None,
    izinli_kartlar: list[str] | None = None,
    yetkili_firma_ids: list[int] | None = None,
    genel_islem_yetkisi: str | None = None,
) -> tuple[Kullanicilar | None, list[str]]:
    errors: list[str] = []

    kullanici_adi = normalize_username(form.get("kullanici_adi"))
    ad_soyad = tr_upper((form.get("ad_soyad") or "").strip())
    eposta = (form.get("eposta") or "").strip() or None
    sifre = form.get("sifre") or ""
    birim_raw = (form.get("birim") or "").strip().upper()
    birim = birim_raw if birim_raw in BIRIM_KODLARI else None
    aktif = is_checked(form.get("aktif"))
    sistem_yoneticisi = is_checked(form.get("sistem_yoneticisi")) if can_grant_sysadmin else False
    reklamasyon_indirim_onay = is_checked(form.get("reklamasyon_indirim_onay"))
    genel_yetki = (genel_islem_yetkisi or form.get("genel_islem_yetkisi") or "TAM_YETKI").strip().upper()
    if genel_yetki not in ("TAM_YETKI", "SALT_OKUNUR"):
        genel_yetki = "TAM_YETKI"
    can_write_mode = genel_yetki != "SALT_OKUNUR"

    if birim_raw and birim is None:
        errors.append("Geçerli bir birim seçiniz.")
    if not kullanici_adi:
        errors.append("Kullanıcı adı zorunludur.")
    if not ad_soyad:
        errors.append("Ad Soyad zorunludur.")
    if instance is None and len(sifre) < 4:
        errors.append("Yeni kullanıcı için en az 4 karakterli bir şifre belirleyiniz.")
    elif instance is not None and sifre and len(sifre) < 4:
        errors.append("Yeni şifre en az 4 karakter olmalıdır.")
    if yetkili_firma_ids is not None and not sistem_yoneticisi and len(yetkili_firma_ids) == 0:
        errors.append("En az bir yetkili firma seçmelisiniz.")

    if errors:
        return None, errors

    is_new_user = instance is None
    prev_aktif = instance.aktif if instance is not None else True
    prev_sysadmin = instance.sistem_yoneticisi if instance is not None else False
    prev_birim = instance.birim if instance is not None else None
    prev_hublar = instance.izinli_hublar if instance is not None else None
    prev_kartlar = instance.izinli_kartlar if instance is not None else None
    if instance is None:
        instance = Kullanicilar(sifre_hash="")
        session.add(instance)

    instance.kullanici_adi = kullanici_adi
    instance.ad_soyad = ad_soyad
    instance.eposta = eposta
    instance.birim = birim or ("ADMIN" if sistem_yoneticisi else instance.birim)
    instance.aktif = aktif
    instance.reklamasyon_indirim_onay = reklamasyon_indirim_onay
    if can_grant_sysadmin:
        instance.sistem_yoneticisi = sistem_yoneticisi
    if sifre:
        instance.set_password(sifre)

    if izinli_hublar is not None:
        valid_hubs = [h for h in izinli_hublar if h in ALL_HUB_KEYS]
        instance.set_izinli_hublar(valid_hubs)
    if izinli_kartlar is not None:
        valid_cards = [c for c in izinli_kartlar if c in ALL_CARD_KEYS]
        instance.set_izinli_kartlar(valid_cards)

    session.flush()

    roles_changed = False
    # Firma erişimleri ve alt kartlardan türetilen backend modül yetkilerini otomatik senkronize et
    if yetkili_firma_ids is not None or izinli_kartlar is not None:
        effective_cards = (
            list(ALL_CARD_KEYS)
            if instance.sistem_yoneticisi
            else (instance.izinli_kartlar_list or [])
        )
        synced_role = _resolve_synced_role(
            sistem_yoneticisi=instance.sistem_yoneticisi,
            birim=instance.birim,
            card_keys=effective_cards,
            can_write=can_write_mode,
        )
        derived_perms = (
            build_default_permissions("YÖNETİCİ")
            if instance.sistem_yoneticisi
            else derive_module_permissions_from_cards(effective_cards, can_write=can_write_mode)
        )

        existing_rows = list(
            session.scalars(
                select(KullaniciFirmaYetkileri).where(
                    KullaniciFirmaYetkileri.kullanici_id == instance.id
                )
            ).all()
        )
        existing_by_firma = {y.firma_id: y for y in existing_rows}
        prev_role_snapshot = {y.firma_id: (y.rol_adi, y.yetkiler_json) for y in existing_rows}

        if yetkili_firma_ids is not None:
            valid_firma_ids = set(
                session.scalars(
                    select(Firmalar.id).where(
                        Firmalar.id.in_(yetkili_firma_ids), Firmalar.aktif.is_(True)
                    )
                ).all()
            )
            # Kaldırılan firmaların yetkilerini sil
            for fid, row in list(existing_by_firma.items()):
                if fid not in valid_firma_ids:
                    session.delete(row)
                    roles_changed = True
            # Seçilen firmalara yetki ekle/güncelle
            for fid in sorted(valid_firma_ids):
                row = existing_by_firma.get(fid)
                if row is None:
                    row = KullaniciFirmaYetkileri(
                        kullanici_id=instance.id,
                        firma_id=fid,
                        rol_adi=synced_role,
                    )
                    session.add(row)
                    roles_changed = True
                else:
                    row.rol_adi = synced_role
                row.set_yetkiler(derived_perms)
                if prev_role_snapshot.get(fid) != (row.rol_adi, row.yetkiler_json):
                    roles_changed = True
        else:
            # Sadece kartlar güncellendiyse mevcut firma satırlarını senkronize et
            for row in existing_rows:
                row.rol_adi = synced_role
                row.set_yetkiler(derived_perms)
                if prev_role_snapshot.get(row.firma_id) != (row.rol_adi, row.yetkiler_json):
                    roles_changed = True

    if not is_new_user and (
        bool(sifre)
        or (prev_aktif and not instance.aktif)
        or (prev_sysadmin != instance.sistem_yoneticisi)
        or (prev_birim != instance.birim)
        or (prev_hublar != instance.izinli_hublar)
        or (prev_kartlar != instance.izinli_kartlar)
        or roles_changed
    ):
        instance.oturum_surum = int(getattr(instance, "oturum_surum", 1) or 1) + 1

    log_audit(
        session,
        modul="GUVENLIK",
        islem_turu="OLUSTURMA" if is_new_user else "GUNCELLEME",
        belge_kodu=kullanici_adi,
        gerekce=f"Kullanıcı hesabı {'oluşturuldu' if is_new_user else 'güncellendi'}: {ad_soyad}",
        sonraki={
            "kullanici_adi": kullanici_adi,
            "birim": instance.birim,
            "aktif": aktif,
            "sistem_yoneticisi": instance.sistem_yoneticisi,
            "reklamasyon_indirim_onay": instance.reklamasyon_indirim_onay,
            "genel_islem_yetkisi": genel_yetki,
            "yetkili_firma_ids": yetkili_firma_ids,
            "izinli_hublar": instance.izinli_hublar_list,
            "izinli_kartlar_sayisi": (
                len(instance.izinli_kartlar_list)
                if instance.izinli_kartlar_list is not None
                else None
            ),
        },
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{kullanici_adi}' kullanıcı adı zaten mevcut.",
    )
    if not ok:
        return None, [err or "Kullanıcı kaydedilemedi."]
    return instance, []


def save_kullanici_firma_yetki(
    session: Session,
    *,
    kullanici: Kullanicilar,
    firma_id: int,
    rol_adi: str,
    form: dict[str, Any],
) -> tuple[KullaniciFirmaYetkileri | None, list[str]]:
    errors: list[str] = []

    firma = session.get(Firmalar, firma_id)
    if firma is None:
        errors.append("Seçilen firma bulunamadı.")

    rol = tr_upper((rol_adi or "").strip())
    if rol not in ROL_ADLARI:
        errors.append("Geçerli bir rol seçiniz.")

    if errors or firma is None:
        return None, errors

    yetki = session.scalar(
        select(KullaniciFirmaYetkileri).where(
            KullaniciFirmaYetkileri.kullanici_id == kullanici.id,
            KullaniciFirmaYetkileri.firma_id == firma.id,
        )
    )
    if yetki is None:
        yetki = KullaniciFirmaYetkileri(
            kullanici_id=kullanici.id,
            firma_id=firma.id,
        )
        session.add(yetki)

    yetki.rol_adi = rol
    matrix: dict[str, dict[str, bool]] = {}
    for mod_key in YETKI_MODUL_ANAHTARLARI:
        okuma = is_checked(form.get(f"perm_{mod_key}_okuma"))
        yazma = is_checked(form.get(f"perm_{mod_key}_yazma"))
        matrix[mod_key] = {"okuma": okuma or yazma, "yazma": yazma}
    yetki.set_yetkiler(matrix)
    kullanici.oturum_surum = int(getattr(kullanici, "oturum_surum", 1) or 1) + 1
    log_audit(
        session,
        modul="GUVENLIK",
        islem_turu="GUNCELLEME",
        belge_kodu=f"{kullanici.kullanici_adi}@{firma.kod}",
        gerekce=f"Firma rolü '{rol}' olarak güncellendi",
        sonraki={"kullanici": kullanici.kullanici_adi, "firma": firma.kod, "rol": rol},
        firma_id=firma.id,
    )

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Yetki matrisi kaydedilemedi."]
    return yetki, []


def delete_kullanici_firma_yetki(
    session: Session,
    *,
    kullanici_id: int,
    yetki_id: int,
) -> tuple[bool, str | None]:
    yetki = session.get(KullaniciFirmaYetkileri, yetki_id)
    if yetki is None or yetki.kullanici_id != kullanici_id:
        return False, "Yetki kaydı bulunamadı."
    kullanici = session.get(Kullanicilar, kullanici_id)
    if kullanici is not None:
        kullanici.oturum_surum = int(getattr(kullanici, "oturum_surum", 1) or 1) + 1
    session.delete(yetki)
    return safe_commit(session)
