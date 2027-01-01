"""Merkezi denetim izi (audit log) yazma ve sorgulama yardımcıları.

Kayıtlar çağıran iş akışının transaction'ı içinde yazılır (commit çağıran tarafa aittir);
böylece iş akışı geri alınırsa denetim kaydı da geri alınır, başarılı olursa birlikte kalıcılaşır.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from core.auth import get_active_firma_id, get_current_user
from core.models import DENETIM_ISLEM_TURLERI, DENETIM_MODULLERI, DenetimKayitlari
from core.utils import tr_upper

DENETIM_MODUL_ETIKETLERI: dict[str, str] = {
    "STOK": "Stok & Depo",
    "MALIYET": "Stok Maliyeti",
    "URETIM": "Üretim & Kesim",
    "SIPARIS": "Sipariş & Proforma",
    "SEVKIYAT": "Sevkiyat & Konteyner",
    "FATURA": "Satış Faturası",
    "CARI": "Cari Hesaplar",
    "KASA_BANKA": "Kasa & Banka",
    "CEK_SENET": "Çek & Senet",
    "TANIMLAMALAR": "Tanımlamalar",
    "GUVENLIK": "Kullanıcı & Yetki",
    "ORTAKLIK": "İş Ortaklıkları",
    "EPOSTA": "Kurumsal E-Posta",
    "SISTEM": "Sistem & Yedekleme",
}

DENETIM_ISLEM_ETIKETLERI: dict[str, str] = {
    "OLUSTURMA": "Oluşturma",
    "GUNCELLEME": "Güncelleme",
    "SILME": "Silme",
    "IPTAL": "İptal",
    "REVIZYON": "Revizyon",
    "EXCEL_ICE_AKTAR": "Excel İçe Aktar",
    "KESIM_TAMAMLA": "Kesim Tamamla",
    "SEVK_ET": "Sevk Onayı",
    "ONAY": "Onay",
    "TAHSILAT": "Tahsilat",
    "ODEME": "Ödeme",
    "AVANS_KAYDIRMA": "Avans Kaydırma",
    "CIRO": "Ciro Etme",
    "KARSILIKSIZ": "Karşılıksız",
    "IADE": "İade",
    "FIRE": "Fire / Sayım Düşümü",
    "YEDEKLEME": "Yedekleme",
    "GERI_YUKLEME": "Geri Yükleme",
}


def _json_default(value: Any) -> Any:
    if isinstance(value, (Decimal, date, datetime)):
        return str(value)
    return str(value)


def dump_summary(data: Any) -> str | None:
    """Önceki/sonraki özet verisini okunabilir JSON metnine çevirir."""
    if data is None or data == "":
        return None
    if isinstance(data, str):
        return data
    return json.dumps(data, ensure_ascii=False, default=_json_default, sort_keys=True)


def compute_audit_content_hash(entry: DenetimKayitlari) -> str:
    """Denetim kaydının temel alanları ve özet verileri üzerinden deterministik SHA-256 özeti üretir.

    Şema değişikliği gerektirmez; mevcut `onceki_ozet`, `sonraki_ozet` ve `gerekce` alanlarını
    değiştirilemezlik / bütünlük doğrulaması için kanonik JSON olarak özetler.
    """
    payload = {
        "firma_id": entry.firma_id,
        "islem_zamani": entry.islem_zamani.isoformat() if entry.islem_zamani is not None else None,
        "kullanici_id": entry.kullanici_id,
        "kullanici_adi": entry.kullanici_adi,
        "modul": entry.modul,
        "islem_turu": entry.islem_turu,
        "belge_kodu": entry.belge_kodu,
        "gerekce": entry.gerekce,
        "onceki_ozet": entry.onceki_ozet,
        "sonraki_ozet": entry.sonraki_ozet,
    }
    canonical = json.dumps(payload, ensure_ascii=False, default=_json_default, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_audit_content_hash(entry: DenetimKayitlari, expected_hash: str) -> bool:
    """Verilen SHA-256 özetinin denetim kaydının mevcut içeriğiyle eşleşip eşleşmediğini doğrular."""
    if not expected_hash:
        return False
    return hmac.compare_digest(compute_audit_content_hash(entry), expected_hash.strip().lower())


def log_audit(
    session: Session,
    *,
    modul: str,
    islem_turu: str,
    belge_kodu: str | None = None,
    gerekce: str | None = None,
    onceki: Any = None,
    sonraki: Any = None,
    firma_id: int | None = None,
) -> DenetimKayitlari:
    """Denetim kaydı ekler (commit etmez; çağıranın atomik transaction'ına katılır)."""
    modul_code = modul.strip().upper()
    islem_code = islem_turu.strip().upper()
    if modul_code not in DENETIM_MODULLERI:
        raise ValueError(f"Geçersiz denetim modülü: {modul}")
    if islem_code not in DENETIM_ISLEM_TURLERI:
        raise ValueError(f"Geçersiz denetim işlem türü: {islem_turu}")

    user = get_current_user()
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    entry = DenetimKayitlari(
        firma_id=resolved_firma,
        islem_zamani=datetime.now(),
        kullanici_id=user.id if user is not None else None,
        kullanici_adi=(user.kullanici_adi if user is not None else "SİSTEM"),
        modul=modul_code,
        islem_turu=islem_code,
        belge_kodu=(belge_kodu or "")[:160] or None,
        gerekce=(gerekce or "").strip() or None,
        onceki_ozet=dump_summary(onceki),
        sonraki_ozet=dump_summary(sonraki),
    )
    session.add(entry)
    return entry


def _apply_audit_firma_filter(stmt: Any, resolved_firma: int | None) -> Any:
    """Firma yöneticilerine yalnızca kendi firmasını, sistem yöneticisine ise global (NULL) kayıtları da gösterir."""
    if resolved_firma is None:
        return stmt
    user = get_current_user()
    if user is not None and bool(getattr(user, "sistem_yoneticisi", False)):
        return stmt.where(
            or_(DenetimKayitlari.firma_id == resolved_firma, DenetimKayitlari.firma_id.is_(None))
        )
    return stmt.where(DenetimKayitlari.firma_id == resolved_firma)


def list_audit_records(
    session: Session,
    *,
    modul: str = "",
    islem_turu: str = "",
    kullanici: str = "",
    q: str = "",
    baslangic: str = "",
    bitis: str = "",
    firma_id: int | None = None,
    limit: int | None = 1000,
) -> list[DenetimKayitlari]:
    """Filtrelenmiş denetim kayıtlarını yeniden eskiye döndürür."""
    stmt = select(DenetimKayitlari)
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = _apply_audit_firma_filter(stmt, resolved_firma)
    if modul and modul.upper() in DENETIM_MODULLERI:
        stmt = stmt.where(DenetimKayitlari.modul == modul.upper())
    if islem_turu and islem_turu.upper() in DENETIM_ISLEM_TURLERI:
        stmt = stmt.where(DenetimKayitlari.islem_turu == islem_turu.upper())
    if kullanici:
        stmt = stmt.where(DenetimKayitlari.kullanici_adi == kullanici)
    if baslangic:
        try:
            stmt = stmt.where(
                DenetimKayitlari.islem_zamani >= datetime.combine(date.fromisoformat(baslangic), time.min)
            )
        except ValueError:
            pass
    if bitis:
        try:
            end_excl = datetime.combine(date.fromisoformat(bitis) + timedelta(days=1), time.min)
            stmt = stmt.where(DenetimKayitlari.islem_zamani < end_excl)
        except ValueError:
            pass
    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                DenetimKayitlari.belge_kodu.ilike(like_raw),
                DenetimKayitlari.gerekce.ilike(like_raw),
                DenetimKayitlari.onceki_ozet.ilike(like_raw),
                DenetimKayitlari.sonraki_ozet.ilike(like_raw),
                DenetimKayitlari.kullanici_adi.ilike(like_raw),
                func.upper(DenetimKayitlari.belge_kodu).like(like_up),
                func.upper(DenetimKayitlari.gerekce).like(like_up),
                func.upper(DenetimKayitlari.onceki_ozet).like(like_up),
                func.upper(DenetimKayitlari.sonraki_ozet).like(like_up),
            )
        )
    stmt = stmt.order_by(desc(DenetimKayitlari.islem_zamani), desc(DenetimKayitlari.id))
    if limit:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt).all())


def summarize_audit_records(records: list[DenetimKayitlari]) -> dict[str, int]:
    """Listelenen denetim kayıtları için özet KPI sayılarını hesaplar."""
    today = date.today()
    today_count = sum(
        1 for r in records if r.islem_zamani is not None and r.islem_zamani.date() == today
    )
    delete_cancel_count = sum(1 for r in records if r.islem_turu in ("SILME", "IPTAL"))
    unique_users = len({r.kullanici_adi for r in records if r.kullanici_adi})
    unique_modules = len({r.modul for r in records if r.modul})
    return {
        "total": len(records),
        "today": today_count,
        "delete_cancel": delete_cancel_count,
        "unique_users": unique_users,
        "unique_modules": unique_modules,
    }


def list_audit_users(session: Session, *, firma_id: int | None = None) -> list[str]:
    stmt = select(DenetimKayitlari.kullanici_adi).where(DenetimKayitlari.kullanici_adi.is_not(None)).distinct()
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = _apply_audit_firma_filter(stmt, resolved_firma)
    return sorted(u for u in session.scalars(stmt).all() if u)


def count_audit_today(session: Session) -> int:
    start = datetime.combine(date.today(), time.min)
    stmt = select(func.count(DenetimKayitlari.id)).where(DenetimKayitlari.islem_zamani >= start)
    firma_id = get_active_firma_id()
    stmt = _apply_audit_firma_filter(stmt, firma_id)
    return int(session.scalar(stmt) or 0)
