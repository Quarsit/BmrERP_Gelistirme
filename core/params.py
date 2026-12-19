"""Merkezi Limanlar (POL/POD) ve GTİP / HS Kodları ortak sorgu & kayıt yardımcıları."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.database import safe_commit
from core.i18n_docs import get_country_info, normalize_country_iso
from core.models import ONERILEN_GTIP_KODLARI, GtipKodu, Liman, Ulkeler
from core.utils import is_checked, tr_upper_opt


def normalize_port_input(session: Session, raw_value: Any) -> str | None:
    """Seçilen merkezi Liman etiketini korur; eski/serbest metin girdilerini TR büyük harfle saklar."""
    txt = str(raw_value or "").strip()
    if not txt:
        return None
    for liman in session.scalars(select(Liman)).all():
        if liman.display_label.lower() == txt.lower():
            return liman.display_label
    return tr_upper_opt(txt)


def normalize_gtip_input(raw_value: Any) -> str | None:
    txt = str(raw_value or "").strip().upper()
    return txt or None


def list_active_limanlar(
    session: Session,
    *,
    yukleme_only: bool = False,
    bosaltma_only: bool = False,
) -> list[Liman]:
    """Aktif limanları opsiyonel olarak POL (yükleme) veya POD (boşaltma) türüne göre listeler."""
    stmt = select(Liman).where(Liman.aktif.is_(True))
    if yukleme_only:
        stmt = stmt.where(Liman.yukleme_limani.is_(True))
    if bosaltma_only:
        stmt = stmt.where(Liman.bosaltma_limani.is_(True))
    return list(session.scalars(stmt.order_by(Liman.ad.asc(), Liman.ulke.asc())).all())


def list_all_limanlar(session: Session) -> list[Liman]:
    return list(
        session.scalars(select(Liman).order_by(Liman.aktif.desc(), Liman.ad.asc())).all()
    )


def list_active_gtip_kodlari(session: Session) -> list[GtipKodu]:
    return list(
        session.scalars(
            select(GtipKodu).where(GtipKodu.aktif.is_(True)).order_by(GtipKodu.kod.asc())
        ).all()
    )


def list_all_gtip_kodlari(session: Session) -> list[GtipKodu]:
    return list(
        session.scalars(select(GtipKodu).order_by(GtipKodu.aktif.desc(), GtipKodu.kod.asc())).all()
    )


def _resolve_ulke_name(session: Session, raw_ulke: str) -> str:
    txt = (raw_ulke or "").strip()
    if not txt:
        return ""
    if len(txt) == 2:
        db_u = session.scalar(select(Ulkeler).where(Ulkeler.iso_kod == txt.upper()))
        if db_u is not None:
            return db_u.ad_tr
        info = get_country_info(txt.upper())
        if info is not None:
            return info[1]
    iso = normalize_country_iso(txt)
    if iso:
        db_u = session.scalar(select(Ulkeler).where(Ulkeler.iso_kod == iso))
        if db_u is not None:
            return db_u.ad_tr
        info = get_country_info(iso)
        if info is not None:
            return info[1]
    return txt


def save_liman_record(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: Liman | None = None,
) -> tuple[Liman | None, list[str]]:
    """Liman kaydını doğrular ve kaydeder; en az bir POL/POD türü zorunludur."""
    errors: list[str] = []
    ad = str(form.get("ad") or "").strip()
    ulke_raw = str(form.get("ulke") or "").strip()
    ulke = _resolve_ulke_name(session, ulke_raw)

    yukleme_raw = form.get("yukleme_limani")
    bosaltma_raw = form.get("bosaltma_limani")
    yukleme_limani = (
        yukleme_raw if isinstance(yukleme_raw, bool) else is_checked(yukleme_raw)
    )
    bosaltma_limani = (
        bosaltma_raw if isinstance(bosaltma_raw, bool) else is_checked(bosaltma_raw)
    )

    aktif_raw = form.get("aktif")
    if instance is not None:
        aktif = aktif_raw if isinstance(aktif_raw, bool) else is_checked(aktif_raw)
    else:
        aktif = True

    notlar = str(form.get("notlar") or "").strip() or None

    if not ad:
        errors.append("Liman adı zorunludur.")
    if not ulke:
        errors.append("Ülke seçimi zorunludur.")
    if not yukleme_limani and not bosaltma_limani:
        errors.append("En az bir liman türü (Yükleme Limanı veya Boşaltma Limanı) işaretlenmelidir.")

    if not errors:
        dup_stmt = select(Liman).where(
            func.lower(Liman.ad) == ad.lower(),
            func.lower(Liman.ulke) == ulke.lower(),
        )
        if instance is not None:
            dup_stmt = dup_stmt.where(Liman.id != instance.id)
        if session.scalar(dup_stmt) is not None:
            errors.append(f"'{ad} ({ulke})' limanı zaten kayıtlı.")

    if errors:
        return None, errors

    rec = instance or Liman()
    rec.ad = ad
    rec.ulke = ulke
    rec.yukleme_limani = yukleme_limani
    rec.bosaltma_limani = bosaltma_limani
    rec.aktif = aktif
    rec.notlar = notlar
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"'{ad} ({ulke})' limanı zaten kayıtlı.")
    if not ok:
        return None, [err or "Liman kaydı kaydedilemedi."]
    return rec, []


def save_gtip_record(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: GtipKodu | None = None,
) -> tuple[GtipKodu | None, list[str]]:
    """GTİP / HS Kodu kaydını doğrular ve kaydeder."""
    errors: list[str] = []
    kod = str(form.get("kod") or "").strip().upper()
    aciklama = str(form.get("aciklama") or "").strip()

    # Tek satır hızlı ekleme desteği (ör. "6802.21 - İşlenmiş mermer, traverten")
    combined = str(form.get("yeni_deger") or "").strip()
    if combined and not kod and not aciklama:
        for sep in (" — ", " - ", " – ", "-", " "):
            if sep in combined:
                part_kod, part_acik = combined.split(sep, 1)
                kod = part_kod.strip().upper()
                aciklama = part_acik.strip()
                break
        if not kod:
            kod = combined.upper()

    if not kod:
        errors.append("GTİP / HS kodu zorunludur (örn. 6802.21).")
    if not aciklama:
        errors.append("GTİP / HS açıklaması zorunludur.")

    aktif_raw = form.get("aktif")
    if instance is not None:
        aktif = aktif_raw if isinstance(aktif_raw, bool) else is_checked(aktif_raw)
    else:
        aktif = True

    if errors:
        return None, errors

    rec = instance or GtipKodu()
    rec.kod = kod
    rec.aciklama = aciklama
    rec.aktif = aktif
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"'{kod}' GTİP / HS kodu zaten kayıtlı.")
    if not ok:
        return None, [err or "GTİP / HS kodu kaydedilemedi."]
    return rec, []


def seed_onerilen_gtip_kodlari(session: Session) -> tuple[int, list[str]]:
    """Önerilen 5 doğal taş GTİP / HS kodunu mevcut olmayanları ekleyerek kaydeder."""
    existing = {
        str(k).strip().upper()
        for k in session.scalars(select(GtipKodu.kod)).all()
    }
    added = 0
    for kod, aciklama in ONERILEN_GTIP_KODLARI:
        if kod.upper() in existing:
            continue
        session.add(GtipKodu(kod=kod, aciklama=aciklama, aktif=True))
        added += 1

    if added == 0:
        return 0, []

    ok, err = safe_commit(session)
    if not ok:
        return 0, [err or "Önerilen GTİP / HS kodları eklenemedi."]
    return added, []
