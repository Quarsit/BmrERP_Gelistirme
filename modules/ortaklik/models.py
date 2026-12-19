"""İş Ortaklıkları (Joint Venture / Proje Ortaklığı) SQLAlchemy 2.0 ORM modelleri."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.database import Base
from core.models import Cariler, Firmalar, Kullanicilar

ORTAKLIK_DOVIZLERI: tuple[str, ...] = ("USD", "EUR", "TRY")
ANAPARA_YONTEMLERI: tuple[tuple[str, str], ...] = (
    ("once_iade", "Önce Anapara İadesi"),
    ("ayri", "Anapara Ayrı (Sadece Kâr Payı)"),
)
ANAPARA_YONTEM_KODLARI: tuple[str, ...] = tuple(k for k, _ in ANAPARA_YONTEMLERI)

ORTAKLIK_DURUMLARI: tuple[str, ...] = ("Acik", "Kapandi")
KAYNAK_TIPLERI: tuple[str, ...] = ("SIPARIS", "SEVKIYAT", "PROFORMA", "BLOK", "PLAKA", "EBATLI")
SERMAYE_TARAFLARI: tuple[str, ...] = ("biz", "ortak")
SERMAYE_YONLERI: tuple[str, ...] = ("koydu", "iade")
SERMAYE_KAYNAK_TIPLERI: tuple[str, ...] = ("ELLE", "MALIYET")
VERGI_MATRAH_TIPLERI: tuple[tuple[str, str], ...] = (
    ("kar", "Brüt Kâr Üzerinden (%)"),
    ("ciro", "Ciro Üzerinden (%)"),
    ("sabit", "Sabit Tutar"),
)
VERGI_MATRAH_KODLARI: tuple[str, ...] = tuple(k for k, _ in VERGI_MATRAH_TIPLERI)
VERGI_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("tahmini", "Tahmini"),
    ("kesinlesti", "Kesinleşti"),
    ("odendi", "Ödendi"),
)
VERGI_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in VERGI_DURUMLARI)


class Ortakliklar(Base):
    """İş ortaklığı ana kaydı (firma izolasyonlu, dinamik hesaplaşma kurallı)."""

    __tablename__ = "ortaklik"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    ad: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    ortak_cari_id: Mapped[int | None] = mapped_column(
        ForeignKey("cariler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    ortak_ad: Mapped[str | None] = mapped_column(String(150), nullable=True)
    bizim_pay: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False, default=Decimal("50.00"))
    ortak_pay: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False, default=Decimal("50.00"))
    doviz: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    anapara_yontemi: Mapped[str] = mapped_column(String(20), nullable=False, default="once_iade")
    durum: Mapped[str] = mapped_column(String(20), nullable=False, default="Acik", index=True)
    baslangic: Mapped[date] = mapped_column(Date, nullable=False, default=date.today)
    bitis: Mapped[date | None] = mapped_column(Date, nullable=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    kullanici_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    olusturma: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    guncelleme: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    ortak_cari: Mapped[Cariler | None] = relationship(Cariler)
    kullanici: Mapped[Kullanicilar | None] = relationship(Kullanicilar)
    isler: Mapped[list[OrtaklikIsleri]] = relationship(
        "OrtaklikIsleri",
        back_populates="ortaklik",
        cascade="all, delete-orphan",
        order_by="OrtaklikIsleri.id.asc()",
    )
    sermayeler: Mapped[list[OrtaklikSermayeleri]] = relationship(
        "OrtaklikSermayeleri",
        back_populates="ortaklik",
        cascade="all, delete-orphan",
        order_by="OrtaklikSermayeleri.tarih.asc(), OrtaklikSermayeleri.id.asc()",
    )
    vergiler: Mapped[list[OrtaklikVergileri]] = relationship(
        "OrtaklikVergileri",
        back_populates="ortaklik",
        cascade="all, delete-orphan",
        order_by="OrtaklikVergileri.id.asc()",
    )
    dagitimlar: Mapped[list[OrtaklikDagitimlari]] = relationship(
        "OrtaklikDagitimlari",
        back_populates="ortaklik",
        cascade="all, delete-orphan",
        order_by="OrtaklikDagitimlari.tarih.asc(), OrtaklikDagitimlari.id.asc()",
    )

    @property
    def ortak_gorunen_ad(self) -> str:
        if self.ortak_cari is not None:
            return self.ortak_cari.unvan
        return (self.ortak_ad or "").strip() or "-"

    def __repr__(self) -> str:
        return f"<Ortakliklar #{self.id} {self.ad} ({self.doviz})>"


class OrtaklikIsleri(Base):
    """Ortaklığa bağlı ERP iş/lot kayıtları (firma bazında benzersiz, çift bağlama yasak)."""

    __tablename__ = "ortaklik_is"
    __table_args__ = (
        UniqueConstraint(
            "firma_id",
            "kaynak_tip",
            "kaynak_id",
            name="uq_ortaklik_is_firma_kaynak",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    ortaklik_id: Mapped[int] = mapped_column(
        ForeignKey("ortaklik.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kaynak_tip: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    kaynak_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    olusturma: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    ortaklik: Mapped[Ortakliklar] = relationship(Ortakliklar, back_populates="isler")

    def __repr__(self) -> str:
        return f"<OrtaklikIsleri #{self.id} o={self.ortaklik_id} {self.kaynak_tip}:{self.kaynak_id}>"


class OrtaklikSermayeleri(Base):
    """Ortaklık sermaye / anapara koyma, iade ve ERP maliyet katkısı hareketleri."""

    __tablename__ = "ortaklik_sermaye"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ortaklik_id: Mapped[int] = mapped_column(
        ForeignKey("ortaklik.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    taraf: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # biz | ortak
    yon: Mapped[str] = mapped_column(String(16), nullable=False, default="koydu")  # koydu | iade
    tutar: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    doviz: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    kur: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False, default=Decimal("1.0000"))
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    kaynak_tip: Mapped[str] = mapped_column(String(16), nullable=False, default="ELLE")  # ELLE | MALIYET
    maliyet_kalem_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturma: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    ortaklik: Mapped[Ortakliklar] = relationship(Ortakliklar, back_populates="sermayeler")

    def __repr__(self) -> str:
        return f"<OrtaklikSermayeleri #{self.id} o={self.ortaklik_id} {self.taraf}/{self.yon} {self.tutar} {self.doviz}>"


class OrtaklikVergileri(Base):
    """Ortaklık vergi kalemleri (Brüt Kâr %, Ciro % veya Sabit Tutar; Tahmini/Kesinleşti/Ödendi)."""

    __tablename__ = "ortaklik_vergi"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ortaklik_id: Mapped[int] = mapped_column(
        ForeignKey("ortaklik.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ad: Mapped[str] = mapped_column(String(120), nullable=False)
    matrah_tipi: Mapped[str] = mapped_column(String(16), nullable=False, default="kar")  # kar | ciro | sabit
    oran: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)
    tutar: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    durum: Mapped[str] = mapped_column(String(16), nullable=False, default="tahmini")
    odeme_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturma: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    ortaklik: Mapped[Ortakliklar] = relationship(Ortakliklar, back_populates="vergiler")

    def __repr__(self) -> str:
        return f"<OrtaklikVergileri #{self.id} o={self.ortaklik_id} {self.ad} [{self.matrah_tipi}]>"


class OrtaklikDagitimlari(Base):
    """Ortaklık kâr / anapara dağıtımları ve opsiyonel Cari Hareket bağlantısı."""

    __tablename__ = "ortaklik_dagitim"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ortaklik_id: Mapped[int] = mapped_column(
        ForeignKey("ortaklik.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    taraf: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # biz | ortak
    tutar: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    doviz: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    kur: Mapped[Decimal] = mapped_column(Numeric(12, 4), nullable=False, default=Decimal("1.0000"))
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    olusturma: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    ortaklik: Mapped[Ortakliklar] = relationship(Ortakliklar, back_populates="dagitimlar")

    def __repr__(self) -> str:
        return f"<OrtaklikDagitimlari #{self.id} o={self.ortaklik_id} {self.taraf} {self.tutar} {self.doviz}>"
