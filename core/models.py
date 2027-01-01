"""Tüm MermerERP modüllerinin ortak kullandığı Multi-Company, RBAC ve Master Data ORM modelleri."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from core.database import Base
from core.utils import tr_upper

MONEY_QUANT = Decimal("0.01")
RATE_QUANT = Decimal("0.0001")

# Ortak seçim sabitleri (model, servis, form ve filtreler için tek doğruluk kaynağı)
CARI_ROLLERI: tuple[str, ...] = (
    "MÜŞTERİ",
    "ÜRETİCİ",
    "TEDARİKÇİ",
    "DİĞER",
)
CARI_TIPLERI: tuple[str, ...] = CARI_ROLLERI

PARA_BIRIMLERI: tuple[str, ...] = ("TRY", "USD", "EUR")

URUN_KATEGORILERI: tuple[str, ...] = ("BLOK", "PLAKA", "EBATLI", "SARF MALZEME")

URUN_BIRIMLERI: tuple[str, ...] = ("m2", "ton", "adet", "m3")

DEFAULT_TAS_CINSLERI: tuple[str, ...] = (
    "TRAVERTEN",
    "BEJ MERMER",
    "LİMRİ",
    "BAZALT",
    "ONİKS",
    "ANDESİT",
)

DEFAULT_YUZEY_ISLEMLERI: tuple[str, ...] = (
    "HAM",
    "HONLU",
    "CİLALI",
    "KUMLAMALI",
    "FIRÇALI",
    "PATLATMA",
    "ESKİTME",
)
YUZEY_ISLEMLERI: tuple[str, ...] = DEFAULT_YUZEY_ISLEMLERI

DEFAULT_KDV_ORANLARI: tuple[tuple[Decimal, str, bool, int], ...] = (
    (Decimal("20.00"), "%20 GENEL KDV", True, 10),
    (Decimal("10.00"), "%10 İNDİRİMLİ KDV", False, 20),
    (Decimal("1.00"), "%1 KDV", False, 30),
    (Decimal("0.00"), "%0 İSTİSNA", False, 40),
)

DEFAULT_TEVKIFAT_ORANLARI: tuple[tuple[str, int, int, str, int], ...] = (
    ("2/10", 2, 10, "2/10 KDV TEVKİFATI", 10),
    ("3/10", 3, 10, "3/10 KDV TEVKİFATI", 20),
    ("4/10", 4, 10, "4/10 KDV TEVKİFATI", 30),
    ("5/10", 5, 10, "5/10 KDV TEVKİFATI", 40),
    ("7/10", 7, 10, "7/10 KDV TEVKİFATI", 50),
    ("9/10", 9, 10, "9/10 KDV TEVKİFATI", 60),
)

DEFAULT_TESLIM_SEKILLERI: tuple[tuple[str, str, int], ...] = (
    ("FOB", "FREE ON BOARD (GEMİ BORDASINDA TESLİM)", 10),
    ("CIF", "COST, INSURANCE AND FREIGHT", 20),
    ("CFR", "COST AND FREIGHT", 30),
    ("EXW", "EX WORKS (İŞYERİNDE TESLİM)", 40),
    ("DDP", "DELIVERED DUTY PAID", 50),
    ("FCA", "FREE CARRIER", 60),
)

DEFAULT_ODEME_SEKILLERI: tuple[tuple[str, str, int], ...] = (
    ("CAD - VESAİK MUKABİLİ", "CASH AGAINST DOCUMENTS", 10),
    ("PEŞİN", "PEŞİN / ÖN ÖDEME", 20),
    ("AKREDİTİF (L/C)", "LETTER OF CREDIT", 30),
    ("VADELİ", "VADELİ AÇIK HESAP", 40),
)

HESAP_TIPLERI: tuple[str, ...] = ("Kasa", "Banka")

DEPO_TIPLERI: tuple[str, ...] = (
    "Merkez Depo",
    "Ocak Sahası",
    "Fason Atölye",
    "Liman/Serbest Bölge",
)

# Çok Firmalı & RBAC Yetki Sabitleri
BIRIM_SECENEKLERI: tuple[tuple[str, str], ...] = (
    ("MUHASEBE_FINANS", "Muhasebe & Finans"),
    ("URETIM_STOK", "Üretim & Stok Yönetimi"),
    ("PAZARLAMA_SATIS", "Pazarlama & Satış"),
    ("SEVKIYAT", "Sevkiyat"),
    ("YONETIM", "Yönetim"),
    ("ADMIN", "Admin / Sistem Yönetimi"),
)
BIRIM_KODLARI: tuple[str, ...] = tuple(k for k, _ in BIRIM_SECENEKLERI)
BIRIM_ETIKETLERI: dict[str, str] = dict(BIRIM_SECENEKLERI)

ROL_ADLARI: tuple[str, ...] = (
    "YÖNETİCİ",
    "OPERASYON",
    "MUHASEBE",
    "DEPO",
    "İZLEYİCİ",
)

YETKI_MODULLERI: tuple[tuple[str, str], ...] = (
    ("master_data", "Cari & Ana Veriler"),
    ("stok", "Stok & Depo Yönetimi"),
    ("stok_maliyet", "Stok Maliyet & Birim Fiyat"),
    ("kasa_banka", "Kasa & Banka Tanımları"),
    ("doviz", "Döviz Kurları"),
    ("siparis", "Sipariş & Proforma"),
    ("uretim", "Üretim & Fason"),
    ("sevkiyat", "Sevkiyat & Çeki Listesi"),
    ("finans", "Finans & Cari Hareket"),
    ("raporlar", "Raporlar & Analiz"),
)

YETKI_MODUL_ANAHTARLARI: tuple[str, ...] = tuple(k for k, _ in YETKI_MODULLERI)


def build_default_permissions(rol_adi: str) -> dict[str, dict[str, bool]]:
    """Rol şablonuna göre modül bazlı okuma/yazma varsayılan matrisini üretir."""
    rol = tr_upper((rol_adi or "İZLEYİCİ").strip())
    perms: dict[str, dict[str, bool]] = {
        key: {"okuma": False, "yazma": False} for key in YETKI_MODUL_ANAHTARLARI
    }
    if rol == "YÖNETİCİ":
        for key in YETKI_MODUL_ANAHTARLARI:
            perms[key] = {"okuma": True, "yazma": True}
    elif rol == "OPERASYON":
        for key in ("master_data", "stok", "siparis", "uretim", "sevkiyat"):
            perms[key] = {"okuma": True, "yazma": True}
        for key in ("doviz", "raporlar"):
            perms[key] = {"okuma": True, "yazma": False}
    elif rol == "MUHASEBE":
        for key in ("master_data", "stok_maliyet", "kasa_banka", "doviz", "finans", "raporlar"):
            perms[key] = {"okuma": True, "yazma": True}
        for key in ("stok", "siparis", "sevkiyat"):
            perms[key] = {"okuma": True, "yazma": False}
    elif rol == "DEPO":
        for key in ("stok", "uretim", "sevkiyat"):
            perms[key] = {"okuma": True, "yazma": True}
        perms["master_data"] = {"okuma": True, "yazma": False}
    else:  # İZLEYİCİ
        for key in YETKI_MODUL_ANAHTARLARI:
            if key == "stok_maliyet":
                continue
            perms[key] = {"okuma": True, "yazma": False}
    return perms


class TimestampMixin:
    """Tüm ana tablolarda ortak oluşturulma ve güncellenme zaman damgaları."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


# ============================================================================
# ÇOK FİRMALI & KULLANICI / RBAC MODELLERİ
# ============================================================================


class Firmalar(TimestampMixin, Base):
    """Sistemdeki şirket/firma tanımları (Multi-Company)."""

    __tablename__ = "firmalar"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kod: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    kisa_kod: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    unvan: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    vergi_dairesi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    vergi_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    adres: Mapped[str | None] = mapped_column(Text, nullable=True)
    varsayilan_para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    # Kurumsal Ortak E-Posta (SMTP + IMAP) Ayarları
    smtp_sunucu: Mapped[str | None] = mapped_column(String(200), nullable=True)
    smtp_port: Mapped[int | None] = mapped_column(Integer, nullable=True, default=587)
    smtp_guvenlik: Mapped[str | None] = mapped_column(String(10), nullable=True, default="tls")
    smtp_kullanici: Mapped[str | None] = mapped_column(String(200), nullable=True)
    smtp_parola_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    imap_sunucu: Mapped[str | None] = mapped_column(String(200), nullable=True)
    imap_port: Mapped[int | None] = mapped_column(Integer, nullable=True, default=993)
    gonderen_ad: Mapped[str | None] = mapped_column(String(160), nullable=True)
    gonderen_adres: Mapped[str | None] = mapped_column(String(200), nullable=True)

    @property
    def resolved_kisa_kod(self) -> str:
        """Belge numaralandırma öneki (örn. MLS, MRM); tanımsızsa unvanın ilk 3 ASCII harfini üretir."""
        tr_map = str.maketrans("ÇĞİÖŞÜçğıöşü", "CGIOSUCGIOSU")
        raw = (self.kisa_kod or "").strip().translate(tr_map).upper()
        cleaned = "".join(ch for ch in raw if ch.isalnum())
        if cleaned:
            return cleaned[:10]
        unvan_clean = "".join(
            ch for ch in (self.unvan or "").translate(tr_map).upper() if ch.isalpha()
        )
        return unvan_clean[:3] if len(unvan_clean) >= 3 else (unvan_clean or "FRM")

    def __repr__(self) -> str:
        return f"<Firmalar {self.kod} ({self.resolved_kisa_kod}) - {self.unvan}>"


class Kullanicilar(TimestampMixin, Base):
    """MermerERP kullanıcı hesapları."""

    __tablename__ = "kullanicilar"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kullanici_adi: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    ad_soyad: Mapped[str] = mapped_column(String(160), nullable=False)
    eposta: Mapped[str | None] = mapped_column(String(160), nullable=True)
    sifre_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    birim: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    izinli_hublar: Mapped[str | None] = mapped_column(Text, nullable=True)
    izinli_kartlar: Mapped[str | None] = mapped_column(Text, nullable=True)
    reklamasyon_indirim_onay: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sistem_yoneticisi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    oturum_surum: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    # İlk kurulumdaki varsayılan ADMIN şifresi ilk girişte değiştirilmek zorundadır
    sifre_degistir_zorunlu: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    son_giris: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Kişisel E-Posta (SMTP + IMAP) Ayarları (boşsa firma ortak hesabı kullanılır)
    smtp_sunucu: Mapped[str | None] = mapped_column(String(200), nullable=True)
    smtp_port: Mapped[int | None] = mapped_column(Integer, nullable=True, default=587)
    smtp_guvenlik: Mapped[str | None] = mapped_column(String(10), nullable=True, default="tls")
    smtp_kullanici: Mapped[str | None] = mapped_column(String(200), nullable=True)
    smtp_parola_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    imap_sunucu: Mapped[str | None] = mapped_column(String(200), nullable=True)
    imap_port: Mapped[int | None] = mapped_column(Integer, nullable=True, default=993)
    gonderen_ad: Mapped[str | None] = mapped_column(String(160), nullable=True)
    gonderen_adres: Mapped[str | None] = mapped_column(String(200), nullable=True)

    firma_yetkileri: Mapped[list[KullaniciFirmaYetkileri]] = relationship(
        "KullaniciFirmaYetkileri",
        back_populates="kullanici",
        cascade="all, delete-orphan",
    )

    def set_password(self, raw_password: str) -> None:
        self.sifre_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        if not self.sifre_hash:
            return False
        return check_password_hash(self.sifre_hash, raw_password)

    @property
    def birim_etiketi(self) -> str:
        if not self.birim:
            return "ADMIN / Sistem Yönetimi" if self.sistem_yoneticisi else "-"
        return BIRIM_ETIKETLERI.get(self.birim, self.birim)

    @property
    def izinli_hublar_list(self) -> list[str] | None:
        """JSON olarak saklanan izinli Hub anahtar listesini döndürür (tanımsızsa None)."""
        if self.izinli_hublar is None:
            return None
        try:
            raw = json.loads(self.izinli_hublar)
        except (ValueError, TypeError):
            return []
        if not isinstance(raw, list):
            return []
        return [str(x).strip() for x in raw if str(x).strip()]

    def set_izinli_hublar(self, hubs: list[str] | tuple[str, ...] | None) -> None:
        if hubs is None:
            self.izinli_hublar = None
            return
        cleaned = list(dict.fromkeys(str(h).strip() for h in hubs if str(h).strip()))
        self.izinli_hublar = json.dumps(cleaned, ensure_ascii=False)

    @property
    def izinli_kartlar_list(self) -> list[str] | None:
        """JSON olarak saklanan izinli alt kart anahtar listesini döndürür (tanımsızsa None)."""
        if self.izinli_kartlar is None:
            return None
        try:
            raw = json.loads(self.izinli_kartlar)
        except (ValueError, TypeError):
            return []
        if not isinstance(raw, list):
            return []
        return [str(x).strip() for x in raw if str(x).strip()]

    def set_izinli_kartlar(self, cards: list[str] | tuple[str, ...] | None) -> None:
        if cards is None:
            self.izinli_kartlar = None
            return
        cleaned = list(dict.fromkeys(str(c).strip() for c in cards if str(c).strip()))
        self.izinli_kartlar = json.dumps(cleaned, ensure_ascii=False)

    @property
    def initials(self) -> str:
        parts = [p for p in (self.ad_soyad or self.kullanici_adi or "SY").split() if p]
        if len(parts) >= 2:
            return f"{parts[0][0]}{parts[-1][0]}".upper()
        return (parts[0][:2] if parts else "SY").upper()

    def __repr__(self) -> str:
        return f"<Kullanicilar {self.kullanici_adi} ({self.ad_soyad})>"


class KullaniciFirmaYetkileri(TimestampMixin, Base):
    """Kullanıcının belirli bir firma üzerindeki rolü ve modül bazlı okuma/yazma yetki matrisi."""

    __tablename__ = "kullanici_firma_yetkileri"
    __table_args__ = (
        UniqueConstraint("kullanici_id", "firma_id", name="uq_kullanici_firma"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kullanici_id: Mapped[int] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rol_adi: Mapped[str] = mapped_column(String(32), nullable=False, default="İZLEYİCİ")
    yetkiler_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")

    kullanici: Mapped[Kullanicilar] = relationship(Kullanicilar, back_populates="firma_yetkileri")
    firma: Mapped[Firmalar] = relationship(Firmalar)

    @property
    def yetkiler(self) -> dict[str, dict[str, bool]]:
        """JSON metnini güvenli modül -> {okuma, yazma} sözlüğüne çevirir."""
        base = {k: {"okuma": False, "yazma": False} for k in YETKI_MODUL_ANAHTARLARI}
        try:
            raw = json.loads(self.yetkiler_json or "{}")
        except (ValueError, TypeError):
            raw = {}
        if isinstance(raw, dict):
            for key, val in raw.items():
                if isinstance(val, dict):
                    yazma = bool(val.get("yazma", False))
                    # Yazma yetkisi olan modülde okuma yetkisi de doğal olarak açıktır
                    okuma = bool(val.get("okuma", False)) or yazma
                    base[key] = {"okuma": okuma, "yazma": yazma}
        return base

    def set_yetkiler(self, perms: dict[str, dict[str, bool]]) -> None:
        cleaned: dict[str, dict[str, bool]] = {}
        for key in YETKI_MODUL_ANAHTARLARI:
            entry = perms.get(key, {}) if isinstance(perms, dict) else {}
            yazma = bool(entry.get("yazma", False))
            okuma = bool(entry.get("okuma", False)) or yazma
            cleaned[key] = {"okuma": okuma, "yazma": yazma}
        self.yetkiler_json = json.dumps(cleaned, ensure_ascii=False)

    def can(self, module_key: str, action: str = "okuma") -> bool:
        """Belirtilen modülde okuma veya yazma yetkisini kontrol eder."""
        if module_key == "sistem_yonetimi":
            return tr_upper(self.rol_adi) == "YÖNETİCİ"
        entry = self.yetkiler.get(module_key, {"okuma": False, "yazma": False})
        if action == "yazma":
            return bool(entry.get("yazma", False))
        return bool(entry.get("okuma", False) or entry.get("yazma", False))

    def __repr__(self) -> str:
        return f"<KullaniciFirmaYetkileri u={self.kullanici_id} f={self.firma_id} rol={self.rol_adi}>"


# ============================================================================
# ORTAK MASTER DATA MODELLERİ
# ============================================================================


class Ulkeler(TimestampMixin, Base):
    """Birleşmiş Milletler 193 üye ülke referans tablosu (ISO 3166-1 alpha-2)."""

    __tablename__ = "ulkeler"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    iso_kod: Mapped[str] = mapped_column(String(2), unique=True, nullable=False, index=True)
    ad_tr: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    ad_en: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    sira: Mapped[int] = mapped_column(Integer, nullable=False, default=100, index=True)

    def __repr__(self) -> str:
        return f"<Ulkeler {self.iso_kod} - {self.ad_tr}>"


class Cariler(TimestampMixin, Base):
    """Çoklu rol destekli (Müşteri, Üretici, Tedarikçi, Diğer) firma bazlı cari kartları."""

    __tablename__ = "cariler"
    __table_args__ = (
        UniqueConstraint("firma_id", "cari_kodu", name="uq_cariler_firma_cari_kodu"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    cari_kodu: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    unvan: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    cari_tipi: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    vergi_dairesi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    vergi_no: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    ulke_kodu: Mapped[str | None] = mapped_column(String(2), nullable=True, index=True)
    ulke: Mapped[str] = mapped_column(String(80), nullable=False, default="TÜRKİYE")
    sehir: Mapped[str | None] = mapped_column(String(80), nullable=True)
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    telefon: Mapped[str | None] = mapped_column(String(40), nullable=True)
    eposta: Mapped[str | None] = mapped_column(String(160), nullable=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    @property
    def roller(self) -> list[str]:
        if not self.cari_tipi:
            return []
        return [part.strip() for part in self.cari_tipi.split(",") if part.strip()]

    def has_role(self, role: str) -> bool:
        target = tr_upper(role.strip())
        return any(tr_upper(r) == target for r in self.roller)

    @staticmethod
    def normalize_roles(roles: list[str] | tuple[str, ...]) -> list[str]:
        normalized_input = {tr_upper(r.strip()) for r in roles if r and r.strip()}
        invalid = normalized_input - set(CARI_ROLLERI)
        if invalid:
            raise ValueError(f"Geçersiz cari rolü: {', '.join(sorted(invalid))}")
        return [role for role in CARI_ROLLERI if role in normalized_input]

    def __repr__(self) -> str:
        return f"<Cariler {self.cari_kodu} - {self.unvan} [{self.cari_tipi}]>"


class CariFirmaBakiyeleri(TimestampMixin, Base):
    """Ortak Cari kartlarının Firma + Para Birimi bazında tamamen izole borç/alacak bakiyeleri."""

    __tablename__ = "cari_firma_bakiyeleri"
    __table_args__ = (
        UniqueConstraint("firma_id", "cari_id", "para_birimi", name="uq_cari_firma_para_birimi"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    borc_toplami: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    alacak_toplami: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)

    @property
    def net_bakiye(self) -> Decimal:
        """Borç - Alacak net bakiyesi (>0 Borçlu, <0 Alacaklı, 0 Dengeli)."""
        borc = (self.borc_toplami if self.borc_toplami is not None else Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        alacak = (
            self.alacak_toplami if self.alacak_toplami is not None else Decimal("0.00")
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return (borc - alacak).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @property
    def bakiye_mutlak(self) -> Decimal:
        return abs(self.net_bakiye)

    @property
    def bakiye_yonu(self) -> str:
        net = self.net_bakiye
        if net > Decimal("0.00"):
            return "BORÇLU"
        if net < Decimal("0.00"):
            return "ALACAKLI"
        return "DENGELİ"

    def apply_entry(
        self,
        *,
        borc: Decimal = Decimal("0.00"),
        alacak: Decimal = Decimal("0.00"),
    ) -> Decimal:
        """Borç veya alacak tutarını kesin Decimal hassasiyetiyle işler."""
        if isinstance(borc, float) or not isinstance(borc, Decimal):
            raise TypeError("Borç tutarı kesinlikle Decimal tipinde olmalıdır.")
        if isinstance(alacak, float) or not isinstance(alacak, Decimal):
            raise TypeError("Alacak tutarı kesinlikle Decimal tipinde olmalıdır.")

        borc_q = borc.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        alacak_q = alacak.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if borc_q < Decimal("0.00") or alacak_q < Decimal("0.00"):
            raise ValueError("Borç ve alacak tutarları negatif olamaz.")

        cur_borc = (self.borc_toplami or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        cur_alacak = (self.alacak_toplami or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        self.borc_toplami = (cur_borc + borc_q).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.alacak_toplami = (cur_alacak + alacak_q).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return self.net_bakiye

    def reverse_entry(
        self,
        *,
        borc: Decimal = Decimal("0.00"),
        alacak: Decimal = Decimal("0.00"),
    ) -> Decimal:
        """Daha önce işlenmiş borç veya alacak tutarını kesin Decimal hassasiyetiyle geri alır."""
        if isinstance(borc, float) or not isinstance(borc, Decimal):
            raise TypeError("Borç tutarı kesinlikle Decimal tipinde olmalıdır.")
        if isinstance(alacak, float) or not isinstance(alacak, Decimal):
            raise TypeError("Alacak tutarı kesinlikle Decimal tipinde olmalıdır.")

        borc_q = borc.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        alacak_q = alacak.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if borc_q < Decimal("0.00") or alacak_q < Decimal("0.00"):
            raise ValueError("Geri alınacak borç ve alacak tutarları negatif olamaz.")

        cur_borc = (self.borc_toplami or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        cur_alacak = (self.alacak_toplami or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        new_borc = (cur_borc - borc_q).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        new_alacak = (cur_alacak - alacak_q).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if new_borc < Decimal("0.00"):
            raise ValueError(
                f"Cari bakiye borç toplamı ({cur_borc}) geri alınacak tutardan ({borc_q}) küçük olamaz."
            )
        if new_alacak < Decimal("0.00"):
            raise ValueError(
                f"Cari bakiye alacak toplamı ({cur_alacak}) geri alınacak tutardan ({alacak_q}) küçük olamaz."
            )
        self.borc_toplami = new_borc
        self.alacak_toplami = new_alacak
        return self.net_bakiye

    def __repr__(self) -> str:
        return (
            f"<CariFirmaBakiyeleri f={self.firma_id} c={self.cari_id} "
            f"{self.bakiye_mutlak} {self.para_birimi} {self.bakiye_yonu}>"
        )


class CariHareketleri(TimestampMixin, Base):
    """Cari hesap borç/alacak hareket defteri (fatura, stok ek maliyet, tahsilat, ödeme, çek, virman, mahsup)."""

    __tablename__ = "cari_hareketleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    vade_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    hareket_tipi: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="MASRAF_FATURASI",
        index=True,
    )
    islem_alt_tipi: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
        index=True,
    )
    yon: Mapped[str | None] = mapped_column(
        String(10),
        nullable=True,
        index=True,
    )  # BORC | ALACAK
    belge_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    aciklama: Mapped[str] = mapped_column(String(300), nullable=False)
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    borc: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    alacak: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kur_degeri: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    sozlesme_kuru_mu: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    uygulanan_kur: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4),
        nullable=True,
    )
    kasa_banka_hesap_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kasa_banka_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    bagli_fatura_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    bagli_siparis_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    karsi_cari_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kaynak_modul: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    kaynak_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kur_farkina_tabi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    kur_farki_islendi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    durum: Mapped[str] = mapped_column(String(20), nullable=False, default="AKTİF", index=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar | None] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def resolved_alt_tipi(self) -> str:
        return (self.islem_alt_tipi or self.hareket_tipi or "MASRAF_FATURASI").upper()

    @property
    def resolved_yon(self) -> str:
        if self.yon in ("BORC", "ALACAK"):
            return self.yon
        return "BORC" if Decimal(self.borc or Decimal("0.00")) > Decimal("0.00") else "ALACAK"

    @property
    def resolved_kur(self) -> Decimal:
        raw = self.uygulanan_kur if self.uygulanan_kur is not None else self.kur_degeri
        return Decimal(raw or Decimal("1.0000")).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)

    @property
    def tutar(self) -> Decimal:
        borc_v = Decimal(self.borc or Decimal("0.00"))
        alacak_v = Decimal(self.alacak or Decimal("0.00"))
        return (borc_v if borc_v > Decimal("0.00") else alacak_v).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    def __repr__(self) -> str:
        return (
            f"<CariHareketleri #{self.id} c={self.cari_id} {self.resolved_alt_tipi} "
            f"borc={self.borc} alacak={self.alacak} {self.para_birimi} [{self.durum}]>"
        )


TEMAS_KANALLARI: tuple[tuple[str, str], ...] = (
    ("TELEFON", "Telefon"),
    ("EPOSTA", "E-posta"),
    ("TOPLANTI", "Toplantı"),
    ("WHATSAPP", "WhatsApp"),
    ("SAHA_ZIYARETI", "Saha Ziyareti"),
)
TEMAS_KANAL_KODLARI: tuple[str, ...] = tuple(k for k, _ in TEMAS_KANALLARI)
TEMAS_KANAL_ETIKETLERI: dict[str, str] = dict(TEMAS_KANALLARI)


class CariKisiler(TimestampMixin, Base):
    """Cari karta bağlı yetkili kişi ve iletişim bilgileri."""

    __tablename__ = "cari_kisiler"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ad_soyad: Mapped[str] = mapped_column(String(160), nullable=False)
    unvan: Mapped[str | None] = mapped_column(String(120), nullable=True)
    telefon: Mapped[str | None] = mapped_column(String(40), nullable=True)
    eposta: Mapped[str | None] = mapped_column(String(160), nullable=True)
    notlar: Mapped[str | None] = mapped_column(Text, nullable=True)

    firma: Mapped[Firmalar | None] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)

    def __repr__(self) -> str:
        return f"<CariKisiler #{self.id} c={self.cari_id} {self.ad_soyad}>"


class CariTemaslar(TimestampMixin, Base):
    """Cari karta ait iletişim / görüşme temas geçmişi."""

    __tablename__ = "cari_temaslar"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    kanal: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="TELEFON",
        index=True,
    )
    ozet: Mapped[str] = mapped_column(Text, nullable=False)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar | None] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def kanal_etiketi(self) -> str:
        return TEMAS_KANAL_ETIKETLERI.get(self.kanal, self.kanal)

    def __repr__(self) -> str:
        return f"<CariTemaslar #{self.id} c={self.cari_id} {self.tarih} {self.kanal}>"


NUMUNE_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("HAZIRLANIYOR", "Hazırlanıyor"),
    ("KARGOLANDI", "Kargolandı"),
    ("TESLIM_EDILDI", "Teslim Edildi"),
    ("ONAYLANDI", "Onaylandı"),
    ("RED", "Reddedildi"),
)
NUMUNE_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in NUMUNE_DURUMLARI)
NUMUNE_DURUM_ETIKETLERI: dict[str, str] = dict(NUMUNE_DURUMLARI)


class NumuneGonderimleri(TimestampMixin, Base):
    """Müşterilere gönderilen doğal taş numune gönderi başlık tablosu (1 gönderi → N kalem)."""

    __tablename__ = "numune_gonderimleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tas_cinsi: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    yuzey_islemi: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ebat_adet: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gonderim_tarihi: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        default=date.today,
        index=True,
    )
    kargo_firmasi: Mapped[str | None] = mapped_column(String(100), nullable=True)
    takip_no: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="HAZIRLANIYOR",
        index=True,
    )
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar | None] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)
    kalemler: Mapped[list[NumuneKalemleri]] = relationship(
        "NumuneKalemleri",
        back_populates="gonderim",
        cascade="all, delete-orphan",
        order_by="NumuneKalemleri.id.asc()",
    )

    @property
    def durum_etiketi(self) -> str:
        return NUMUNE_DURUM_ETIKETLERI.get(self.durum, self.durum)

    @property
    def kalem_sayisi(self) -> int:
        if self.kalemler:
            return len(self.kalemler)
        return 1 if (self.tas_cinsi or "").strip() else 0

    @property
    def kalem_ozeti(self) -> str:
        if self.kalemler:
            names = [k.tas_cinsi for k in self.kalemler if k.tas_cinsi]
            if not names:
                return "-"
            if len(names) <= 2:
                return ", ".join(names)
            return f"{names[0]}, {names[1]} +{len(names) - 2}"
        return self.tas_cinsi or "-"

    def __repr__(self) -> str:
        return f"<NumuneGonderimleri #{self.id} c={self.cari_id} ({self.kalem_sayisi} kalem, {self.durum})>"


class NumuneKalemleri(TimestampMixin, Base):
    """Bir numune gönderisine bağlı tekil taş numune kalemleri."""

    __tablename__ = "numune_kalemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    numune_gonderim_id: Mapped[int] = mapped_column(
        ForeignKey("numune_gonderimleri.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tas_cinsi: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    yuzey_islemi: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ebat_adet: Mapped[str] = mapped_column(String(120), nullable=False)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)

    gonderim: Mapped[NumuneGonderimleri] = relationship(
        NumuneGonderimleri,
        back_populates="kalemler",
    )

    def __repr__(self) -> str:
        return f"<NumuneKalemleri #{self.id} g={self.numune_gonderim_id} {self.tas_cinsi}>"


class TasCinsleri(TimestampMixin, Base):
    """Sistem geneli ortak dinamik taş cinsi / ürün adı ve özgül ağırlık tanımları."""

    __tablename__ = "tas_cinsleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ad: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    ozgul_agirlik: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 2),
        nullable=True,
        default=Decimal("2.70"),
    )
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    def __repr__(self) -> str:
        return f"<TasCinsleri {self.ad}>"


class YuzeyIslemleri(TimestampMixin, Base):
    """Sistem geneli ortak dinamik yüzey işlemi / özellik tanımları."""

    __tablename__ = "yuzey_islemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ad: Mapped[str] = mapped_column(String(120), unique=True, nullable=False, index=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    def __repr__(self) -> str:
        return f"<YuzeyIslemleri {self.ad}>"


class KdvOranlari(TimestampMixin, Base):
    """Sistem geneli dinamik KDV oranları tanım tablosu."""

    __tablename__ = "kdv_oranlari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    oran: Mapped[Decimal] = mapped_column(Numeric(5, 2), unique=True, nullable=False, index=True)
    aciklama: Mapped[str] = mapped_column(String(120), nullable=False)
    varsayilan: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sira_no: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    @property
    def oran_str(self) -> str:
        val = Decimal(self.oran or Decimal("0.00"))
        if val == val.to_integral_value():
            return str(int(val))
        return f"{val:.2f}".replace(".", ",")

    def __repr__(self) -> str:
        return f"<KdvOranlari %{self.oran} ({self.aciklama})>"


class TevkifatOranlari(TimestampMixin, Base):
    """Sistem geneli dinamik KDV tevkifat kesir oranları tablosu."""

    __tablename__ = "tevkifat_oranlari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kesir_kodu: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)
    pay: Mapped[int] = mapped_column(Integer, nullable=False)
    payda: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    aciklama: Mapped[str | None] = mapped_column(String(160), nullable=True)
    sira_no: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    def __repr__(self) -> str:
        return f"<TevkifatOranlari {self.kesir_kodu}>"


class TeslimSekilleri(TimestampMixin, Base):
    """Sistem geneli dinamik Incoterms / teslim şekilleri tablosu."""

    __tablename__ = "teslim_sekilleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kod: Mapped[str] = mapped_column(String(24), unique=True, nullable=False, index=True)
    aciklama: Mapped[str | None] = mapped_column(String(160), nullable=True)
    sira_no: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    def __repr__(self) -> str:
        return f"<TeslimSekilleri {self.kod}>"


class OdemeSekilleri(TimestampMixin, Base):
    """Sistem geneli dinamik ödeme şekilleri tablosu."""

    __tablename__ = "odeme_sekilleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ad: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    aciklama: Mapped[str | None] = mapped_column(String(160), nullable=True)
    sira_no: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    def __repr__(self) -> str:
        return f"<OdemeSekilleri {self.ad}>"


class Liman(TimestampMixin, Base):
    """Merkezi Yükleme (POL) / Boşaltma (POD) Liman tanımları."""

    __tablename__ = "limanlar"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ad: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    ulke: Mapped[str] = mapped_column(String(100), nullable=False, default="Türkiye", index=True)
    yukleme_limani: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    bosaltma_limani: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    notlar: Mapped[str | None] = mapped_column(Text, nullable=True)

    @property
    def display_label(self) -> str:
        ulke_txt = (self.ulke or "").strip()
        return f"{self.ad} ({ulke_txt})" if ulke_txt else self.ad

    def __repr__(self) -> str:
        return f"<Liman {self.ad} ({self.ulke})>"


Port = Liman


ONERILEN_GTIP_KODLARI: tuple[tuple[str, str], ...] = (
    ("2515.11", "Ham mermer blok"),
    ("2515.12", "Kesilmiş mermer blok/levha"),
    ("6802.21", "İşlenmiş mermer, traverten"),
    ("6802.91", "Mermer, diğer işlenmiş"),
    ("6802.93", "Granit, işlenmiş"),
)


class GtipKodu(TimestampMixin, Base):
    """Doğal taş gümrük tarife (GTİP / HS) kodları referans tablosu."""

    __tablename__ = "gtip_kodlari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kod: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    aciklama: Mapped[str] = mapped_column(String(240), nullable=False)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    @property
    def display_label(self) -> str:
        return f"{self.kod} — {self.aciklama}"

    def __repr__(self) -> str:
        return f"<GtipKodu {self.kod} - {self.aciklama}>"


HsCode = GtipKodu


class Urunler(TimestampMixin, Base):
    """Firma bazlı doğal taş (blok, plaka, ebatlı) ve sarf malzeme katalog kartları."""

    __tablename__ = "urunler"
    __table_args__ = (
        UniqueConstraint("firma_id", "urun_kodu", name="uq_urunler_firma_urun_kodu"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    urun_kodu: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    urun_adi: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    kategori: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    birim: Mapped[str] = mapped_column(String(20), nullable=False)
    yuzey_islemi: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    kalinlik_ebat: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gtip_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    def __repr__(self) -> str:
        return f"<Urunler {self.urun_kodu} - {self.urun_adi}>"


class DovizKurlari(TimestampMixin, Base):
    """Sistem geneli ortak günlük USD ve EUR alış/satış kurları (4 ondalık hane hassasiyeti)."""

    __tablename__ = "doviz_kurlari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tarih: Mapped[date] = mapped_column(Date, unique=True, nullable=False, index=True)
    usd_alis: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    usd_satis: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    eur_alis: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)
    eur_satis: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False)

    def validate_rates(self) -> None:
        fields = (
            ("usd_alis", "USD Alış"),
            ("usd_satis", "USD Satış"),
            ("eur_alis", "EUR Alış"),
            ("eur_satis", "EUR Satış"),
        )
        for attr, label in fields:
            value = getattr(self, attr)
            if isinstance(value, float) or not isinstance(value, Decimal):
                raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")
            if value <= Decimal("0"):
                raise ValueError(f"{label} sıfırdan büyük olmalıdır.")
            setattr(self, attr, value.quantize(RATE_QUANT, rounding=ROUND_HALF_UP))

    def __repr__(self) -> str:
        return f"<DovizKurlari {self.tarih} USD={self.usd_satis} EUR={self.eur_satis}>"


class DovizBosGunler(TimestampMixin, Base):
    """TCMB'de kur açıklanmayan hafta sonu ve resmi tatil günlerinin önbellek tablosu."""

    __tablename__ = "doviz_bos_gunler"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tarih: Mapped[date] = mapped_column(Date, unique=True, nullable=False, index=True)
    neden: Mapped[str] = mapped_column(String(80), nullable=False, default="RESMİ TATİL / KUR YOK")

    def __repr__(self) -> str:
        return f"<DovizBosGunler {self.tarih} ({self.neden})>"


class KasaBanka(TimestampMixin, Base):
    """Firma bazlı nakit kasa ve banka hesap tanımları (KMH limiti dahil)."""

    __tablename__ = "kasa_banka"
    __table_args__ = (
        UniqueConstraint("firma_id", "hesap_kodu", name="uq_kasa_banka_firma_hesap_kodu"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    hesap_kodu: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    hesap_adi: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    hesap_tipi: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    guncel_bakiye: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kmh_limiti: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    banka_adi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sube_adi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sube_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True)
    hesap_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    iban: Mapped[str | None] = mapped_column(String(40), nullable=True)
    swift_kodu: Mapped[str | None] = mapped_column(String(20), nullable=True)
    hesap_sahibi: Mapped[str | None] = mapped_column(String(160), nullable=True)
    cek_kullanimi_var: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    def to_bank_details_dict(self) -> dict[str, Any]:
        """Proforma / Satış Faturası formları ve yazdırma şablonları için standart banka bilgisi sözlüğü."""
        return {
            "id": self.id,
            "hesap_kodu": self.hesap_kodu,
            "hesap_adi": self.hesap_adi,
            "para_birimi": (self.para_birimi or "TRY").upper(),
            "banka_adi": self.banka_adi or "",
            "sube_adi": self.sube_adi or "",
            "sube_kodu": self.sube_kodu or "",
            "hesap_no": self.hesap_no or "",
            "iban": self.iban or "",
            "swift_kodu": self.swift_kodu or "",
            "hesap_sahibi": self.hesap_sahibi or "",
        }

    @property
    def kullanilabilir_limit(self) -> Decimal:
        return self.available_funds()

    def available_funds(self) -> Decimal:
        bakiye = (self.guncel_bakiye if self.guncel_bakiye is not None else Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if self.hesap_tipi == "Banka":
            kmh = (self.kmh_limiti if self.kmh_limiti is not None else Decimal("0.00")).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            return (bakiye + kmh).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return bakiye

    @staticmethod
    def validate_balance_values(
        *,
        hesap_tipi: str,
        guncel_bakiye: Decimal,
        kmh_limiti: Decimal = Decimal("0.00"),
    ) -> None:
        if isinstance(guncel_bakiye, float) or not isinstance(guncel_bakiye, Decimal):
            raise TypeError("Güncel bakiye kesinlikle Decimal tipinde olmalıdır.")
        if isinstance(kmh_limiti, float) or not isinstance(kmh_limiti, Decimal):
            raise TypeError("KMH limiti kesinlikle Decimal tipinde olmalıdır.")

        bakiye = guncel_bakiye.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        kmh = kmh_limiti.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        if kmh < Decimal("0.00"):
            raise ValueError("KMH limiti negatif olamaz.")

        if hesap_tipi == "Kasa":
            if kmh != Decimal("0.00"):
                raise ValueError("Kasa hesaplarına KMH limiti tanımlanamaz.")
            if bakiye < Decimal("0.00"):
                raise ValueError("Kasa hesabı bakiyesi sıfırın altına düşemez.")
        elif hesap_tipi == "Banka":
            if bakiye < -kmh:
                raise ValueError(f"Banka hesabı bakiyesi tanımlı KMH limitini ({kmh}) aşamaz.")
        else:
            raise ValueError(f"Geçersiz hesap tipi: {hesap_tipi}")

    def validate_balance_constraints(self) -> None:
        self.validate_balance_values(
            hesap_tipi=self.hesap_tipi,
            guncel_bakiye=self.guncel_bakiye if self.guncel_bakiye is not None else Decimal("0.00"),
            kmh_limiti=self.kmh_limiti if self.kmh_limiti is not None else Decimal("0.00"),
        )

    def apply_balance_change(self, delta: Decimal) -> Decimal:
        if isinstance(delta, float) or not isinstance(delta, Decimal):
            raise TypeError("Bakiye değişim tutarı kesinlikle Decimal tipinde olmalıdır.")

        current = (self.guncel_bakiye if self.guncel_bakiye is not None else Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        kmh = (self.kmh_limiti if self.kmh_limiti is not None else Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        new_balance = (current + delta).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        self.validate_balance_values(
            hesap_tipi=self.hesap_tipi,
            guncel_bakiye=new_balance,
            kmh_limiti=kmh,
        )
        self.guncel_bakiye = new_balance
        return self.guncel_bakiye

    def check_and_withdraw(self, amount: Decimal) -> dict[str, Decimal]:
        if isinstance(amount, float) or not isinstance(amount, Decimal):
            raise TypeError("Ödeme tutarı kesinlikle Decimal tipinde olmalıdır.")

        tutar = amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if tutar <= Decimal("0.00"):
            raise ValueError("Ödeme tutarı sıfırdan büyük olmalıdır.")

        usable = self.available_funds()
        if tutar > usable:
            raise ValueError(
                f"Yetersiz bakiye/limit: Talep edilen {tutar} {self.para_birimi}, "
                f"kullanılabilir limit {usable} {self.para_birimi}."
            )

        current = (self.guncel_bakiye if self.guncel_bakiye is not None else Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        positive_cash = max(current, Decimal("0.00"))
        nakit_kullanilan = min(positive_cash, tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        kmh_kullanilan = (tutar - nakit_kullanilan).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        self.apply_balance_change(-tutar)
        return {
            "tutar": tutar,
            "nakit_kullanilan": nakit_kullanilan,
            "kmh_kullanilan": kmh_kullanilan,
            "yeni_bakiye": self.guncel_bakiye,
            "kalan_kullanilabilir": self.available_funds(),
        }

    def __repr__(self) -> str:
        return f"<KasaBanka {self.hesap_kodu} - {self.hesap_adi} ({self.para_birimi})>"


SATIS_GIDER_TURLERI: tuple[tuple[str, str], ...] = (
    ("NAVLUN", "Navlun / Taşıma"),
    ("LIMAN", "Liman / THC / Ardiye"),
    ("GUMRUK", "Gümrük Masrafı"),
    ("KOMISYON", "Komisyon / Acente"),
    ("SIGORTA", "Nakliyat Sigortası"),
    ("BANKA_SWIFT", "Banka / Swift Masrafı"),
    ("DIGER", "Diğer Satış Gideri"),
)
SATIS_GIDER_TURU_KODLARI: tuple[str, ...] = tuple(k for k, _ in SATIS_GIDER_TURLERI)
SATIS_GIDER_TURU_ETIKETLERI: dict[str, str] = dict(SATIS_GIDER_TURLERI)


class KasaBankaHareketleri(TimestampMixin, Base):
    """Kasa ve Banka tahsilat/ödeme hareket defteri (çoklu döviz + cari/fatura bağlantılı)."""

    __tablename__ = "kasa_banka_hareketleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    kasa_banka_id: Mapped[int] = mapped_column(
        ForeignKey("kasa_banka.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    cari_id: Mapped[int | None] = mapped_column(
        ForeignKey("cariler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    cari_hareket_id: Mapped[int | None] = mapped_column(
        ForeignKey("cari_hareketleri.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    fatura_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    siparis_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sevkiyat_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    gider_turu: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    islem_turu: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # TAHSILAT | ODEME
    belge_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    aciklama: Mapped[str] = mapped_column(String(300), nullable=False)
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    cari_tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    cari_para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    kur_degeri: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    durum: Mapped[str] = mapped_column(String(20), nullable=False, default="AKTİF", index=True)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar | None] = relationship(Firmalar)
    kasa_banka: Mapped[KasaBanka] = relationship(KasaBanka)
    cari: Mapped[Cariler | None] = relationship(Cariler)
    cari_hareket: Mapped[CariHareketleri | None] = relationship(CariHareketleri)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    def __repr__(self) -> str:
        return (
            f"<KasaBankaHareketleri #{self.id} {self.islem_turu} "
            f"{self.tutar} {self.para_birimi} [{self.durum}]>"
        )


class Depolar(TimestampMixin, Base):
    """Fiziksel depolar, ocak sahaları, fason atölyeler ve liman lokasyonları (firma bazlı)."""

    __tablename__ = "depolar"
    __table_args__ = (
        UniqueConstraint("firma_id", "depo_kodu", name="uq_depolar_firma_depo_kodu"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    depo_kodu: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    depo_adi: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    depo_tipi: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    cari_id: Mapped[int | None] = mapped_column(
        ForeignKey("cariler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)

    cari: Mapped[Cariler | None] = relationship(Cariler)

    def __repr__(self) -> str:
        return f"<Depolar {self.depo_kodu} - {self.depo_adi} ({self.depo_tipi})>"


# ============================================================================
# MERKEZİ SİSTEM DENETİM KAYITLARI (AUDIT LOG)
# ============================================================================

DENETIM_MODULLERI: tuple[str, ...] = (
    "STOK",
    "MALIYET",
    "URETIM",
    "SIPARIS",
    "SEVKIYAT",
    "GCB",
    "FATURA",
    "CARI",
    "KASA_BANKA",
    "CEK_SENET",
    "TANIMLAMALAR",
    "GUVENLIK",
    "ORTAKLIK",
    "EPOSTA",
    "REKLAMASYON",
    "SISTEM",
)

DENETIM_ISLEM_TURLERI: tuple[str, ...] = (
    "OLUSTURMA",
    "GUNCELLEME",
    "SILME",
    "IPTAL",
    "REVIZYON",
    "EXCEL_ICE_AKTAR",
    "KESIM_TAMAMLA",
    "SEVK_ET",
    "ONAY",
    "TAHSILAT",
    "ODEME",
    "AVANS_KAYDIRMA",
    "CIRO",
    "KARSILIKSIZ",
    "IADE",
    "MAHSUP",
    "KONSINYE",
    "FIRE",
    "YEDEKLEME",
    "GERI_YUKLEME",
)


class DenetimKayitlari(Base):
    """Kritik işlemlerin kim, ne zaman, hangi gerekçeyle yapıldığını tutan değiştirilemez denetim izi."""

    __tablename__ = "denetim_kayitlari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    islem_zamani: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.now,
        index=True,
    )
    kullanici_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kullanici_adi: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    modul: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    islem_turu: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    belge_kodu: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    gerekce: Mapped[str | None] = mapped_column(Text, nullable=True)
    onceki_ozet: Mapped[str | None] = mapped_column(Text, nullable=True)
    sonraki_ozet: Mapped[str | None] = mapped_column(Text, nullable=True)

    kullanici: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    def __repr__(self) -> str:
        return f"<DenetimKayitlari #{self.id} {self.modul}/{self.islem_turu} {self.belge_kodu}>"


@event.listens_for(DenetimKayitlari, "before_update")
def _prevent_denetim_kaydi_update(mapper: Any, connection: Any, target: DenetimKayitlari) -> None:
    """Denetim izi kayıtlarının uygulama seviyesinde güncellenmesini engeller (append-only)."""
    _ = (mapper, connection)
    raise ValueError(
        f"Denetim kaydı (#{target.id}) güncellenemez; denetim izi yalnızca ekleme (append-only) destekler."
    )


@event.listens_for(DenetimKayitlari, "before_delete")
def _prevent_denetim_kaydi_delete(mapper: Any, connection: Any, target: DenetimKayitlari) -> None:
    """Denetim izi kayıtlarının uygulama seviyesinde silinmesini engeller (append-only)."""
    _ = (mapper, connection)
    raise ValueError(
        f"Denetim kaydı (#{target.id}) silinemez; denetim izi yalnızca ekleme (append-only) destekler."
    )


# ============================================================================
# ÇEK & SENET YÖNETİMİ (ORTAK ÇEKİRDEK TABLOLAR — CARİ & FİNANS ENTEGRASYONU)
# ============================================================================

CEK_SENET_TURLERI: tuple[str, ...] = ("CEK", "SENET")
CEK_SENET_YONLERI: tuple[str, ...] = ("ALINAN", "VERILEN")
CEK_SENET_DURUMLARI: tuple[str, ...] = (
    "PORTFOYDE",
    "TAHSILDE_BANKADA",
    "TAHSIL_EDILDI",
    "ODENDI",
    "CIRO_EDILDI",
    "KARSILIKSIZ",
    "IADE_EDILDI",
    "IPTAL",
)

CEK_SENET_TUR_ETIKETLERI: dict[str, str] = {
    "CEK": "Çek",
    "SENET": "Senet",
}

CEK_SENET_YON_ETIKETLERI: dict[str, str] = {
    "ALINAN": "Alınan (Müşteri)",
    "VERILEN": "Verilen (Kendi Evrakımız)",
}

CEK_SENET_DURUM_ETIKETLERI: dict[str, str] = {
    "PORTFOYDE": "Portföyde",
    "TAHSILDE_BANKADA": "Bankada Tahsilde",
    "TAHSIL_EDILDI": "Tahsil Edildi",
    "ODENDI": "Ödendi",
    "CIRO_EDILDI": "Ciro Edildi",
    "KARSILIKSIZ": "Karşılıksız",
    "IADE_EDILDI": "İade Edildi",
    "IPTAL": "İptal",
}


class CekSenetler(TimestampMixin, Base):
    """Alınan (müşteri) ve verilen (kendi) çek/senet portföy ve vade takip tablosu."""

    __tablename__ = "cek_senetler"
    __table_args__ = (
        UniqueConstraint("firma_id", "portfoy_no", name="uq_cek_senetler_firma_portfoy_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    portfoy_no: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    evrak_turu: Mapped[str] = mapped_column(String(16), nullable=False, default="CEK", index=True)
    yon: Mapped[str] = mapped_column(String(16), nullable=False, default="ALINAN", index=True)
    belge_no: Mapped[str] = mapped_column(String(60), nullable=False, index=True)

    kesideci_cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    ciro_cari_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)

    banka_adi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sube_adi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    hesap_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    kasa_banka_hesap_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kocan_id: Mapped[int | None] = mapped_column(
        ForeignKey("cek_kocanlari.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    duzenleme_tarihi: Mapped[date] = mapped_column(Date, nullable=False, default=date.today)
    vade_tarihi: Mapped[date] = mapped_column(Date, nullable=False, index=True)

    tutar: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    uygulanan_kur: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="PORTFOYDE",
        index=True,
    )

    bagli_siparis_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    bagli_fatura_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    son_cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)

    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    kesideci_cari: Mapped[Cariler] = relationship(Cariler, foreign_keys=[kesideci_cari_id])
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)
    hareketler: Mapped[list[CekSenetHareketleri]] = relationship(
        "CekSenetHareketleri",
        back_populates="cek_senet",
        order_by="CekSenetHareketleri.tarih.asc(), CekSenetHareketleri.id.asc()",
        cascade="all, delete-orphan",
    )

    @property
    def tur_etiketi(self) -> str:
        return CEK_SENET_TUR_ETIKETLERI.get(self.evrak_turu, self.evrak_turu)

    @property
    def yon_etiketi(self) -> str:
        return CEK_SENET_YON_ETIKETLERI.get(self.yon, self.yon)

    @property
    def durum_etiketi(self) -> str:
        return CEK_SENET_DURUM_ETIKETLERI.get(self.durum, self.durum)

    def __repr__(self) -> str:
        return f"<CekSenetler {self.portfoy_no} {self.yon}/{self.evrak_turu} {self.tutar} {self.para_birimi} ({self.durum})>"


class CekSenetHareketleri(Base):
    """Çek/Senet yaşam döngüsündeki her durum değişikliğinin tarihçesi."""

    __tablename__ = "cek_senet_hareketleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    cek_senet_id: Mapped[int] = mapped_column(
        ForeignKey("cek_senetler.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    onceki_durum: Mapped[str | None] = mapped_column(String(24), nullable=True)
    yeni_durum: Mapped[str] = mapped_column(String(24), nullable=False)
    ilgili_cari_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ilgili_kasa_banka_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kasa_banka_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now)

    cek_senet: Mapped[CekSenetler] = relationship(CekSenetler, back_populates="hareketler")
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def onceki_durum_etiketi(self) -> str:
        if not self.onceki_durum:
            return "—"
        return CEK_SENET_DURUM_ETIKETLERI.get(self.onceki_durum, self.onceki_durum)

    @property
    def yeni_durum_etiketi(self) -> str:
        return CEK_SENET_DURUM_ETIKETLERI.get(self.yeni_durum, self.yeni_durum)

    def __repr__(self) -> str:
        return f"<CekSenetHareketleri #{self.id} {self.onceki_durum}->{self.yeni_durum}>"


class CekKocanlari(TimestampMixin, Base):
    """Bankalardan alınan çek karneleri (koçanları) ve yaprak sıra numarası takip tablosu."""

    __tablename__ = "cek_kocanlari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kasa_banka_hesap_id: Mapped[int] = mapped_column(
        ForeignKey("kasa_banka.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kocan_adi: Mapped[str] = mapped_column(String(100), nullable=False)
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY", index=True)
    seri_oneki: Mapped[str | None] = mapped_column(String(30), nullable=True)
    baslangic_no: Mapped[str] = mapped_column(String(40), nullable=False)
    yaprak_sayisi: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    teslim_alma_tarihi: Mapped[date] = mapped_column(Date, nullable=False, default=date.today)
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    banka_hesap: Mapped[KasaBanka] = relationship(KasaBanka, foreign_keys=[kasa_banka_hesap_id])
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)
    zayiler: Mapped[list[CekKocanZayileri]] = relationship(
        "CekKocanZayileri",
        back_populates="kocan",
        cascade="all, delete-orphan",
        order_by="CekKocanZayileri.yaprak_no.asc()",
    )

    def __repr__(self) -> str:
        return f"<CekKocanlari #{self.id} {self.kocan_adi} ({self.baslangic_no} x{self.yaprak_sayisi})>"


class CekKocanZayileri(Base):
    """Çek koçanında hatalı/yırtılan/iptal edilen (zayi) yaprakların kaydı."""

    __tablename__ = "cek_kocan_zayileri"
    __table_args__ = (UniqueConstraint("kocan_id", "yaprak_no", name="uq_cek_kocan_zayi_yaprak"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kocan_id: Mapped[int] = mapped_column(
        ForeignKey("cek_kocanlari.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    yaprak_no: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today)
    gerekce: Mapped[str] = mapped_column(Text, nullable=False)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.now)

    kocan: Mapped[CekKocanlari] = relationship(CekKocanlari, back_populates="zayiler")
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    def __repr__(self) -> str:
        return f"<CekKocanZayileri #{self.id} kocan={self.kocan_id} yaprak={self.yaprak_no}>"


BELGE_KAYNAK_TIPLERI: tuple[str, ...] = (
    "SEVKIYAT",
    "GCB",
    "SIPARIS",
    "PROFORMA",
    "FATURA",
    "GELEN_FATURA",
    "CARI",
    "NUMUNE",
    "NUMUNE_KALEM",
    "REKLAMASYON",
)

BELGE_TURLERI: tuple[tuple[str, str], ...] = (
    ("BL", "Konşimento (Bill of Lading)"),
    ("GUMRUK_GCB", "Gümrük Beyannamesi (GÇB)"),
    ("MENSE", "Menşe Şahadetnamesi / EUR.1"),
    ("FUMIGASYON", "Fümigasyon / ISPM-15"),
    ("PACKING_LIST", "Packing List (Çeki Listesi)"),
    ("DEKONT", "Banka Dekontu / Ödeme"),
    ("SOZLESME", "Sözleşme / Sipariş Onayı"),
    ("YUKLEME_FOTO", "Yükleme Fotoğrafı"),
    ("NUMUNE_FOTO", "Numune Fotoğrafı"),
    ("REKLAMASYON_FOTO", "Kusurlu Ürün / Reklamasyon Fotoğrafı"),
    ("YAZISMA", "Yazışma / Mutabakat Eki"),
    ("DIGER", "Diğer Evrak"),
)
BELGE_TURU_KODLARI: tuple[str, ...] = tuple(k for k, _ in BELGE_TURLERI)
BELGE_TURU_ETIKETLERI: dict[str, str] = dict(BELGE_TURLERI)


class BelgeEkleri(Base):
    """Merkezi Dijital Arşiv: Sevkiyat, Sipariş, Proforma, Fatura ve Cari evrak ekleri."""

    __tablename__ = "belge_ekleri"
    __table_args__ = (
        Index("ix_belge_ekleri_firma_kaynak", "firma_id", "kaynak_tip", "kaynak_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kaynak_tip: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    kaynak_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    belge_turu: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="DIGER",
        index=True,
    )
    dosya_adi: Mapped[str] = mapped_column(String(255), nullable=False)
    saklama_yolu: Mapped[str] = mapped_column(String(500), nullable=False)
    boyut: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mime_tipi: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        default="application/octet-stream",
    )
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    yukleyen_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    yukleme_tarihi: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.now,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    yukleyen: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def belge_turu_etiketi(self) -> str:
        return BELGE_TURU_ETIKETLERI.get(self.belge_turu, self.belge_turu)

    @property
    def boyut_metni(self) -> str:
        size = int(self.boyut or 0)
        if size < 1024:
            return f"{size} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / (1024 * 1024):.2f} MB"

    @property
    def is_image(self) -> bool:
        return (self.mime_tipi or "").lower().startswith("image/")

    @property
    def is_pdf(self) -> bool:
        return (self.mime_tipi or "").lower() == "application/pdf"

    def __repr__(self) -> str:
        return f"<BelgeEkleri #{self.id} {self.kaynak_tip}:{self.kaynak_id} {self.belge_turu} ({self.dosya_adi})>"


# ============================================================================
# PAKET 5: SATIŞTAN İADE, REKLAMASYON (CREDIT NOTE) & KONSİNYE TAKİBİ
# ============================================================================

REKLAMASYON_GEREKCELERI: tuple[tuple[str, str, str], ...] = (
    ("TON_FARKI", "Ton / Damar Farkı", "Color / Vein Variation"),
    ("CATLAK", "Çatlak / Kılcal Kusur", "Crack / Hairline Defect"),
    ("KIRIK", "Kırık / Hasarlı Ürün", "Breakage / Damaged Goods"),
    ("OLCU_FARKI", "Ölçü / Kalınlık Farkı", "Dimension / Thickness Discrepancy"),
    ("DIGER", "Diğer / Ticari Mutabakat", "Other / Commercial Adjustment"),
)
REKLAMASYON_GEREKCE_KODLARI: tuple[str, ...] = tuple(k for k, _, _ in REKLAMASYON_GEREKCELERI)
REKLAMASYON_GEREKCE_ETIKETLERI: dict[str, str] = {k: tr for k, tr, _ in REKLAMASYON_GEREKCELERI}
REKLAMASYON_GEREKCE_EN_ETIKETLERI: dict[str, str] = {k: en for k, _, en in REKLAMASYON_GEREKCELERI}

REKLAMASYON_UYGULAMA_TIPLERI: tuple[tuple[str, str, str], ...] = (
    ("FATURADAN_DUS", "Faturadan Düş (Alacak Dekontu)", "Deduct from Source Invoice"),
    ("SONRAKI_SIPARISE_KREDI", "Sonraki Siparişe Kredi (Mahsup)", "Credit for Future Orders"),
)
REKLAMASYON_UYGULAMA_KODLARI: tuple[str, ...] = tuple(k for k, _, _ in REKLAMASYON_UYGULAMA_TIPLERI)
REKLAMASYON_UYGULAMA_ETIKETLERI: dict[str, str] = {k: tr for k, tr, _ in REKLAMASYON_UYGULAMA_TIPLERI}
REKLAMASYON_UYGULAMA_EN_ETIKETLERI: dict[str, str] = {k: en for k, _, en in REKLAMASYON_UYGULAMA_TIPLERI}

REKLAMASYON_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("ONAY_BEKLIYOR", "Yönetici / Yetkili Onayı Bekliyor"),
    ("ONAYLANDI", "Onaylandı"),
    ("ACIK", "Açık"),
    ("KISMI_KULLANILDI", "Kısmi Kullanıldı"),
    ("KAPALI", "Kapalı"),
    ("IPTAL", "İptal"),
)
REKLAMASYON_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in REKLAMASYON_DURUMLARI)
REKLAMASYON_DURUM_ETIKETLERI: dict[str, str] = dict(REKLAMASYON_DURUMLARI)

SATIS_IADE_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("ONAYLANDI", "Onaylandı"),
    ("IPTAL", "İptal"),
)
SATIS_IADE_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in SATIS_IADE_DURUMLARI)
SATIS_IADE_DURUM_ETIKETLERI: dict[str, str] = dict(SATIS_IADE_DURUMLARI)

KONSINYE_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("ACIK", "Açık (Konsinyede)"),
    ("KISMI_SATILDI", "Kısmi Satıldı"),
    ("KAPALI", "Kapalı (Mutabakat Tamam)"),
)
KONSINYE_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in KONSINYE_DURUMLARI)
KONSINYE_DURUM_ETIKETLERI: dict[str, str] = dict(KONSINYE_DURUMLARI)

KONSINYE_ODEME_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("ODENMEDI", "Fatura Henüz Ödenmedi — Satıldıkça Ödenecek"),
    ("ODENDI", "Fatura Ödendi"),
)
KONSINYE_ODEME_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in KONSINYE_ODEME_DURUMLARI)
KONSINYE_ODEME_DURUM_ETIKETLERI: dict[str, str] = dict(KONSINYE_ODEME_DURUMLARI)


class Reklamasyonlar(TimestampMixin, Base):
    """Reklamasyon / Credit Note (Alacak Dekontu) ve gelecek sipariş kredisi takip tablosu."""

    __tablename__ = "reklamasyonlar"
    __table_args__ = (
        UniqueConstraint("firma_id", "reklamasyon_no", name="uq_reklamasyonlar_firma_reklamasyon_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    reklamasyon_no: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    kaynak_proforma_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kaynak_proforma_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    kaynak_fatura_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kaynak_fatura_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    kur: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kullanilan_tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kalan_tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    gerekce: Mapped[str] = mapped_column(String(30), nullable=False, default="DIGER", index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    uygulama_tipi: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="SONRAKI_SIPARISE_KREDI",
        index=True,
    )
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="ACIK",
        index=True,
    )
    cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    onaylayan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    onay_tarihi: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    onaylayan: Mapped[Kullanicilar | None] = relationship(
        Kullanicilar, foreign_keys=[onaylayan_id]
    )
    olusturan: Mapped[Kullanicilar | None] = relationship(
        Kullanicilar, foreign_keys=[olusturan_id]
    )
    mahsuplar: Mapped[list[ReklamasyonMahsuplari]] = relationship(
        "ReklamasyonMahsuplari",
        back_populates="reklamasyon",
        order_by="ReklamasyonMahsuplari.tarih.desc(), ReklamasyonMahsuplari.id.desc()",
        cascade="all, delete-orphan",
    )

    @property
    def gerekce_etiketi(self) -> str:
        return REKLAMASYON_GEREKCE_ETIKETLERI.get(self.gerekce, self.gerekce)

    @property
    def gerekce_etiketi_en(self) -> str:
        return REKLAMASYON_GEREKCE_EN_ETIKETLERI.get(self.gerekce, self.gerekce)

    @property
    def uygulama_tipi_etiketi(self) -> str:
        return REKLAMASYON_UYGULAMA_ETIKETLERI.get(self.uygulama_tipi, self.uygulama_tipi)

    @property
    def uygulama_tipi_etiketi_en(self) -> str:
        return REKLAMASYON_UYGULAMA_EN_ETIKETLERI.get(self.uygulama_tipi, self.uygulama_tipi)

    @property
    def durum_etiketi(self) -> str:
        return REKLAMASYON_DURUM_ETIKETLERI.get(self.durum, self.durum)

    def __repr__(self) -> str:
        return (
            f"<Reklamasyonlar {self.reklamasyon_no} {self.tutar} {self.para_birimi} "
            f"(kalan={self.kalan_tutar}, {self.durum})>"
        )


class ReklamasyonMahsuplari(TimestampMixin, Base):
    """Reklamasyon kredilerinin yeni proforma ve satış faturalarında kullanım/mahsup izleme tablosu."""

    __tablename__ = "reklamasyon_mahsuplari"
    __table_args__ = (
        Index("ix_reklamasyon_mahsup_hedef", "hedef_tip", "hedef_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    reklamasyon_id: Mapped[int] = mapped_column(
        ForeignKey("reklamasyonlar.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    hedef_tip: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # PROFORMA | FATURA
    hedef_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    hedef_no: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    reklamasyon: Mapped[Reklamasyonlar] = relationship(Reklamasyonlar, back_populates="mahsuplar")
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    def __repr__(self) -> str:
        return (
            f"<ReklamasyonMahsuplari #{self.id} cn={self.reklamasyon_id} "
            f"-> {self.hedef_tip}:{self.hedef_no} ({self.tutar})>"
        )


class SatisIadeleri(TimestampMixin, Base):
    """Satıştan iade (IADE_GIRIS) ve cari alacak / stok geri alım kayıtları."""

    __tablename__ = "satis_iadeleri"
    __table_args__ = (
        UniqueConstraint("firma_id", "iade_no", name="uq_satis_iadeleri_firma_iade_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    iade_no: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kaynak_fatura_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kaynak_fatura_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    kaynak_odeme_durumu: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="ODENMEDI",
        index=True,
    )
    kaynak_sevkiyat_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kaynak_sevkiyat_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    iade_tarihi: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    depo_id: Mapped[int] = mapped_column(
        ForeignKey("depolar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    stok_lot_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    lot_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    urun_aciklama: Mapped[str | None] = mapped_column(String(240), nullable=True)
    miktar: Mapped[Decimal] = mapped_column(
        Numeric(15, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    birim: Mapped[str] = mapped_column(String(16), nullable=False, default="M2")
    adet: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    birim_fiyat: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        default=Decimal("0.0000"),
    )
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    kur: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    stok_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    iptal_stok_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    durum: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="ONAYLANDI",
        index=True,
    )
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    depo: Mapped[Depolar] = relationship(Depolar)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def durum_etiketi(self) -> str:
        return SATIS_IADE_DURUM_ETIKETLERI.get(self.durum, self.durum)

    def __repr__(self) -> str:
        return f"<SatisIadeleri {self.iade_no} {self.miktar} {self.birim} = {self.tutar} {self.para_birimi} [{self.durum}]>"


class KonsinyeKayitlari(TimestampMixin, Base):
    """Konsinye pozisyonundaki mal / stok ve gerçekleşen satış mutabakat takip tablosu."""

    __tablename__ = "konsinye_kayitlari"
    __table_args__ = (
        UniqueConstraint("firma_id", "konsinye_no", name="uq_konsinye_kayitlari_firma_konsinye_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    konsinye_no: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kaynak_fatura_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kaynak_fatura_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    kaynak_odeme_durumu: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="ODENMEDI",
        index=True,
    )
    kaynak_sevkiyat_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    kaynak_sevkiyat_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    lot_no: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    birim: Mapped[str] = mapped_column(String(16), nullable=False, default="M2")
    miktar: Mapped[Decimal] = mapped_column(
        Numeric(15, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    kalan_miktar: Mapped[Decimal] = mapped_column(
        Numeric(15, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    birim_fiyat: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        default=Decimal("0.0000"),
    )
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    toplam_tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kalan_tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    satilan_tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="ACIK",
        index=True,
    )
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)
    satislar: Mapped[list[KonsinyeSatislari]] = relationship(
        "KonsinyeSatislari",
        back_populates="konsinye",
        order_by="KonsinyeSatislari.tarih.asc(), KonsinyeSatislari.id.asc()",
        cascade="all, delete-orphan",
    )

    @property
    def durum_etiketi(self) -> str:
        return KONSINYE_DURUM_ETIKETLERI.get(self.durum, self.durum)

    @property
    def kaynak_odeme_durumu_etiketi(self) -> str:
        return KONSINYE_ODEME_DURUM_ETIKETLERI.get(
            self.kaynak_odeme_durumu or "ODENMEDI",
            self.kaynak_odeme_durumu or "ODENMEDI",
        )

    @property
    def toplam_satilan_miktar(self) -> Decimal:
        if self.satislar:
            return sum(
                (Decimal(s.satilan_miktar or Decimal("0")) for s in self.satislar),
                Decimal("0.000"),
            ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        return max(
            Decimal("0.000"),
            (Decimal(self.miktar or Decimal("0")) - Decimal(self.kalan_miktar or Decimal("0"))).quantize(
                Decimal("0.001"), rounding=ROUND_HALF_UP
            ),
        )

    @property
    def ortalama_birim_fiyat(self) -> Decimal:
        satilan_m = self.toplam_satilan_miktar
        if satilan_m <= Decimal("0.000"):
            return Decimal("0.00")
        return (Decimal(self.satilan_tutar or Decimal("0.00")) / satilan_m).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    def __repr__(self) -> str:
        return (
            f"<KonsinyeKayitlari {self.konsinye_no} kalan={self.kalan_miktar}/{self.miktar} "
            f"({self.kalan_tutar} {self.para_birimi}) [{self.durum}]>"
        )


class KonsinyeSatislari(Base):
    """Parçalı konsinye satışlarının hareket dökümü / geçmiş listesi."""

    __tablename__ = "konsinye_satislari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    konsinye_id: Mapped[int] = mapped_column(
        ForeignKey("konsinye_kayitlari.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    satilan_miktar: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("0.0000"),
    )
    birim_fiyat: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    satis_tutari: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    hedef_birim_fiyat: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    fiyat_farki_tutari: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    reklamasyon_id: Mapped[int | None] = mapped_column(
        ForeignKey("reklamasyonlar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_kullanici_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    olusturma_zamani: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=datetime.now,
    )

    konsinye: Mapped[KonsinyeKayitlari] = relationship(
        KonsinyeKayitlari, back_populates="satislar"
    )
    reklamasyon: Mapped[Reklamasyonlar | None] = relationship(Reklamasyonlar)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def hedefe_gore_fark(self) -> Decimal:
        """Hedef fiyata göre işaretli fark (gerçekleşen - hedef, ör. 48 vs 50 -> -40.00)."""
        return (-Decimal(self.fiyat_farki_tutari or Decimal("0.00"))).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    def __repr__(self) -> str:
        return (
            f"<KonsinyeSatislari #{self.id} kns={self.konsinye_id} "
            f"miktar={self.satilan_miktar} @ {self.birim_fiyat} = {self.satis_tutari}>"
        )


# ============================================================================
# PAKET 2A: SABİT GİDERLER, MANUEL NAKİT PLAN KALEMLERİ & KDV İADE DOSYALARI
# ============================================================================

SABIT_GIDER_KATEGORILERI: tuple[tuple[str, str], ...] = (
    ("KIRA", "Kira & İşyeri"),
    ("MAAS", "Personel Maaş & SGK"),
    ("ENERJI", "Elektrik / Su / Doğalgaz"),
    ("VERGI", "Vergi & Mali Yükümlülük"),
    ("SIGORTA", "Sigorta & Kasko"),
    ("KREDI", "Kredi / Leasing Taksiti"),
    ("HABERLESME", "Haberleşme & Yazılım"),
    ("DIGER", "Diğer Sabit Gider"),
)
SABIT_GIDER_KATEGORI_KODLARI: tuple[str, ...] = tuple(k for k, _ in SABIT_GIDER_KATEGORILERI)
SABIT_GIDER_KATEGORI_ETIKETLERI: dict[str, str] = dict(SABIT_GIDER_KATEGORILERI)

NAKIT_PLAN_YONLERI: tuple[tuple[str, str], ...] = (
    ("GIRIS", "Nakit Girişi"),
    ("CIKIS", "Nakit Çıkışı"),
)
NAKIT_PLAN_YON_KODLARI: tuple[str, ...] = tuple(k for k, _ in NAKIT_PLAN_YONLERI)
NAKIT_PLAN_YON_ETIKETLERI: dict[str, str] = dict(NAKIT_PLAN_YONLERI)

KDV_IADE_TURLERI: tuple[tuple[str, str], ...] = (
    ("IHRACAT", "İhracat KDV İadesi"),
    ("TEVKIFAT", "Tevkifat Kaynaklı İade"),
    ("DIGER", "Diğer KDV İadesi"),
)
KDV_IADE_TUR_KODLARI: tuple[str, ...] = tuple(k for k, _ in KDV_IADE_TURLERI)
KDV_IADE_TUR_ETIKETLERI: dict[str, str] = dict(KDV_IADE_TURLERI)

KDV_IADE_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("HAZIRLANIYOR", "Hazırlanıyor"),
    ("VERGI_DAIRESINDE", "Vergi Dairesinde"),
    ("YMM_INCELEMEDE", "YMM İncelemede"),
    ("ODENDI", "Ödendi / Mahsup Edildi"),
    ("REDDEDILDI", "Reddedildi"),
)
KDV_IADE_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in KDV_IADE_DURUMLARI)
KDV_IADE_DURUM_ETIKETLERI: dict[str, str] = dict(KDV_IADE_DURUMLARI)


class SabitGiderler(TimestampMixin, Base):
    """Aylık tekrarlayan sabit gider tanımları (nakit akışı vade projeksiyonuna dahil edilir)."""

    __tablename__ = "sabit_giderler"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    ad: Mapped[str] = mapped_column(String(140), nullable=False)
    kategori: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        default="DIGER",
        index=True,
    )
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    para_birimi: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="TRY",
        index=True,
    )
    odeme_gunu: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    kdv_orani: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2),
        nullable=True,
        default=None,
    )
    aktif: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)

    firma: Mapped[Firmalar] = relationship(Firmalar)

    @property
    def kategori_etiketi(self) -> str:
        return SABIT_GIDER_KATEGORI_ETIKETLERI.get(self.kategori, self.kategori)

    def __repr__(self) -> str:
        return (
            f"<SabitGiderler #{self.id} {self.ad} {self.tutar} {self.para_birimi} "
            f"(gün={self.odeme_gunu}, aktif={self.aktif})>"
        )


class NakitPlanKalemleri(TimestampMixin, Base):
    """Manuel nakit planlama giriş/çıkış kalemleri (gerçekleşmeyenler nakit akışına dahil edilir)."""

    __tablename__ = "nakit_plan_kalemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    tarih: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    yon: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
        default="CIKIS",
        index=True,
    )
    aciklama: Mapped[str] = mapped_column(String(250), nullable=False)
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    para_birimi: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="TRY",
        index=True,
    )
    gerceklesti: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    kasa_banka_id: Mapped[int | None] = mapped_column(
        ForeignKey("kasa_banka.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kasa_hareket_id: Mapped[int | None] = mapped_column(
        ForeignKey("kasa_banka_hareketleri.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)

    @property
    def yon_etiketi(self) -> str:
        return NAKIT_PLAN_YON_ETIKETLERI.get(self.yon, self.yon)

    def __repr__(self) -> str:
        return (
            f"<NakitPlanKalemleri #{self.id} {self.tarih} {self.yon} "
            f"{self.tutar} {self.para_birimi} (gerceklesti={self.gerceklesti})>"
        )


class KdvIadeDosyalari(TimestampMixin, Base):
    """Dönem bazlı KDV iade dosyaları ve vergi dairesi / YMM süreç takibi."""

    __tablename__ = "kdv_iade_dosyalari"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    donem: Mapped[str] = mapped_column(String(7), nullable=False, index=True)
    tur: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="IHRACAT",
        index=True,
    )
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="HAZIRLANIYOR",
        index=True,
    )
    basvuru_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    odeme_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)

    firma: Mapped[Firmalar] = relationship(Firmalar)

    @property
    def tur_etiketi(self) -> str:
        return KDV_IADE_TUR_ETIKETLERI.get(self.tur, self.tur)

    @property
    def durum_etiketi(self) -> str:
        return KDV_IADE_DURUM_ETIKETLERI.get(self.durum, self.durum)

    def __repr__(self) -> str:
        return (
            f"<KdvIadeDosyalari #{self.id} {self.donem} {self.tur} "
            f"{self.tutar} ({self.durum})>"
        )


class IstekIzi(Base):
    """Kritik finansal POST işlemleri için yinelenen istek (çift tıklama / ağ tekrarı) izi."""

    __tablename__ = "istek_izleri"
    __table_args__ = (
        UniqueConstraint(
            "firma_id", "kullanici_id", "anahtar", "uc_nokta", name="uq_istek_izi_anahtar"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    kullanici_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    anahtar: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    uc_nokta: Mapped[str] = mapped_column(String(120), nullable=False)
    durum_kodu: Mapped[int | None] = mapped_column(Integer, nullable=True)
    olusturma_zamani: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )

    def __repr__(self) -> str:
        return f"<IstekIzi {self.uc_nokta} {self.anahtar[:8]} durum={self.durum_kodu}>"


# ============================================================================
# GÇB (GÜMRÜK ÇIKIŞ BEYANNAMESİ) TAKİP MODELİ
# ============================================================================

GCB_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("TASLAK", "Taslak"),
    ("TESCIL_EDILDI", "Tescil Edildi"),
    ("KAPANDI", "Kapandı (İntaç)"),
)
GCB_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in GCB_DURUMLARI)
GCB_DURUM_ETIKETLERI: dict[str, str] = dict(GCB_DURUMLARI)


class GcbKayitlari(Base):
    """Firma bazlı Gümrük Çıkış Beyannamesi (GÇB) ve fiili ihraç kapanış kuru takip tablosu."""

    __tablename__ = "gcb_kayitlari"
    __table_args__ = (
        UniqueConstraint("firma_id", "gcb_no", name="uq_gcb_firma_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    gcb_no: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    tescil_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    fiili_ihrac_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    gumruk_idaresi: Mapped[str | None] = mapped_column(String(160), nullable=True)
    gtip_ozet: Mapped[str | None] = mapped_column(String(240), nullable=True)
    teslim_sekli: Mapped[str | None] = mapped_column(String(24), nullable=True)
    doviz: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    toplam_tutar: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kapanis_kuru: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4),
        nullable=True,
    )
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="TASLAK",
        index=True,
    )
    notlar: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    olusturma_tarihi: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def durum_etiketi(self) -> str:
        return GCB_DURUM_ETIKETLERI.get(self.durum, self.durum)

    @property
    def tl_tutari(self) -> Decimal | None:
        tutar = Decimal(self.toplam_tutar or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if (self.doviz or "USD").upper() == "TRY":
            return tutar
        if self.kapanis_kuru is None:
            return None
        return (tutar * Decimal(self.kapanis_kuru)).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    def __repr__(self) -> str:
        return f"<GcbKayitlari {self.gcb_no} {self.toplam_tutar} {self.doviz} [{self.durum}]>"


# ============================================================================
# PAKET 3A: KDV DÖNEM KİLİTLERİ & YÜKLENİLEN KDV PAYLAŞTIRMA TABLOLARI
# ============================================================================


class KdvDonemKilitleri(Base):
    """Firma ve ay/yıl bazlı KDV dönem kilidi kayıtları (Manuel / Otomatik + kilidi_acildi istisnası)."""

    __tablename__ = "kdv_donem_kilitleri"
    __table_args__ = (
        UniqueConstraint(
            "firma_id",
            "yil",
            "ay",
            name="uq_kdv_donem_kilidi_firma_yil_ay",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    yil: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    ay: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    kilitli: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    kilit_tipi: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="MANUEL",
        server_default="MANUEL",
        index=True,
    )
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="kilitli",
        server_default="kilitli",
        index=True,
    )
    kilitleyen_kullanici_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kilit_tarihi: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=datetime.now,
    )
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)

    firma: Mapped[Firmalar] = relationship(Firmalar)
    kilitleyen: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def donem_str(self) -> str:
        return f"{self.yil:04d}-{self.ay:02d}"

    @property
    def donem_etiketi(self) -> str:
        return f"{self.ay:02d}/{self.yil:04d}"

    @property
    def otomatik_mi(self) -> bool:
        return (self.kilit_tipi or "MANUEL").strip().upper() == "OTOMATIK"

    @property
    def kilit_tipi_etiketi(self) -> str:
        return "Otomatik" if self.otomatik_mi else "Manuel"

    @property
    def kilidi_acildi_mi(self) -> bool:
        return (not self.kilitli) or (self.durum or "").strip().lower() == "kilidi_acildi"

    def __repr__(self) -> str:
        durum = "AÇIK (kilidi_acildi)" if self.kilidi_acildi_mi else f"KİLİTLİ/{self.kilit_tipi_etiketi}"
        return f"<KdvDonemKilitleri firma={self.firma_id} {self.donem_etiketi} [{durum}]>"


class YuklenilenKdvKalemleri(Base):
    """Alış/hizmet (gelen) faturalarının dönem ve opsiyonel GÇB bazında yüklenilen KDV paylaştırma tablosu."""

    __tablename__ = "yuklenilen_kdv_kalemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    donem_yil: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    donem_ay: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    # core -> modules import yasağına uyum için ORM seviyesinde Integer; PostgreSQL FK constraint init-db'de eklenir
    gelen_fatura_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    gcb_id: Mapped[int | None] = mapped_column(
        ForeignKey("gcb_kayitlari.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    yuklenilen_kdv_tutari: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturma_tarihi: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=datetime.now,
        server_default=func.now(),
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    gcb: Mapped[GcbKayitlari | None] = relationship(GcbKayitlari)

    @property
    def donem_str(self) -> str:
        return f"{self.donem_yil:04d}-{self.donem_ay:02d}"

    @property
    def donem_etiketi(self) -> str:
        return f"{self.donem_ay:02d}/{self.donem_yil:04d}"

    def __repr__(self) -> str:
        return (
            f"<YuklenilenKdvKalemleri #{self.id} {self.donem_etiketi} "
            f"gf={self.gelen_fatura_id} gcb={self.gcb_id} tutar={self.yuklenilen_kdv_tutari}>"
        )
