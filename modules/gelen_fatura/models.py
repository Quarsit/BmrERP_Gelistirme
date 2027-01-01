"""Gelen Faturalar (Alış Faturaları & Gider Onayı) ORM modeli."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.database import Base
from core.models import Cariler, Firmalar, Kullanicilar, TimestampMixin

GIDER_TIPLERI: tuple[tuple[str, str], ...] = (
    ("HAMMADDE_BLOK", "Hammadde / Blok Alışı"),
    ("PLAKA_ALIS", "Plaka / Ebatlı Alışı"),
    ("FASON_KESIM", "Fason İmalat"),
    ("NAKLIYE", "Nakliye & Lojistik"),
    ("GUMRUK_LIMAN", "Gümrük & Liman Masrafı"),
    ("GENEL_GIDER", "Genel İşletme Gideri"),
    ("DIGER", "Diğer Alış / Gider"),
)
GIDER_TIPI_KODLARI: tuple[str, ...] = tuple(k for k, _ in GIDER_TIPLERI)
GIDER_TIPI_ETIKETLERI: dict[str, str] = dict(GIDER_TIPLERI)

GELEN_FATURA_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("TASLAK", "Taslak"),
    ("ONAYLANDI", "Onaylandı"),
    ("KISMI_ODENDI", "Kısmi Ödendi"),
    ("ODENDI", "Ödendi"),
    ("IPTAL", "İptal"),
)
GELEN_FATURA_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in GELEN_FATURA_DURUMLARI)
GELEN_FATURA_DURUM_ETIKETLERI: dict[str, str] = dict(GELEN_FATURA_DURUMLARI)


class GelenFaturalar(TimestampMixin, Base):
    """Tedarikçi alış faturaları & gider onayı — onaylandığında cari hesaba ALACAK işlenir."""

    __tablename__ = "gelen_faturalar"
    __table_args__ = (
        UniqueConstraint(
            "firma_id",
            "cari_id",
            "fatura_no",
            name="uq_gelen_faturalar_firma_cari_no",
        ),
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
    fatura_no: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    fatura_tarihi: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        default=date.today,
        index=True,
    )
    vade_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)

    gider_tipi: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="GENEL_GIDER",
        index=True,
    )
    para_birimi: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="TRY",
        index=True,
    )
    kur: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    # İthalat faturaları için opsiyonel gümrük beyanname bilgileri
    gumruk_beyanname_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    gumruk_beyanname_kuru: Mapped[Decimal | None] = mapped_column(Numeric(12, 4), nullable=True)

    matrah: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kdv_orani: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("20.00"),
    )
    kdv_tutari: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    tevkifat_orani: Mapped[str | None] = mapped_column(String(16), nullable=True)
    tevkifat_tutari: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    genel_toplam: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )

    durum: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="TASLAK",
        index=True,
    )
    kur_farkina_tabi: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        index=True,
    )
    cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    siparis_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sevkiyat_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    gider_turu: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)

    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    onaylayan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    onay_tarihi: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    firma: Mapped[Firmalar] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    olusturan: Mapped[Kullanicilar | None] = relationship(
        Kullanicilar,
        foreign_keys=[olusturan_id],
    )
    onaylayan: Mapped[Kullanicilar | None] = relationship(
        Kullanicilar,
        foreign_keys=[onaylayan_id],
    )

    @property
    def gider_tipi_etiketi(self) -> str:
        return GIDER_TIPI_ETIKETLERI.get(self.gider_tipi, self.gider_tipi)

    @property
    def durum_etiketi(self) -> str:
        return GELEN_FATURA_DURUM_ETIKETLERI.get(self.durum, self.durum)

    @property
    def odenecek_kdv_tutari(self) -> Decimal:
        """Tedarikçiye ödenecek (tevkifat sonrası kalan) KDV tutarı."""
        return (
            Decimal(self.kdv_tutari or Decimal("0.00"))
            - Decimal(self.tevkifat_tutari or Decimal("0.00"))
        )

    def __repr__(self) -> str:
        return (
            f"<GelenFaturalar {self.fatura_no} {self.genel_toplam} "
            f"{self.para_birimi} [{self.durum}]>"
        )
