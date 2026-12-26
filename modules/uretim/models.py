"""Faz 3 — Üretim & Fason Takibi (Blok Kesim -> Tekil Plaka Üretimi) ORM modelleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import Boolean, Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.database import Base
from core.models import (
    CariHareketleri,
    Cariler,
    Depolar,
    Firmalar,
    Kullanicilar,
    TimestampMixin,
)

URETIM_TIPLERI: tuple[tuple[str, str], ...] = (
    ("KENDI_TESIS", "Kendi Tesisimiz"),
    ("FASON", "Fason İmalat / Cila"),
)
URETIM_TIPI_KODLARI: tuple[str, ...] = tuple(k for k, _ in URETIM_TIPLERI)
URETIM_TIPI_ETIKETLERI: dict[str, str] = dict(URETIM_TIPLERI)

URETIM_DURUMLARI: tuple[str, ...] = (
    "KESİMDE",
    "TAMAMLANDI",
    "İPTAL",
)


class UretimEmirleri(TimestampMixin, Base):
    """Blok kesim ve fason üretim emirleri (kaynak blok -> tekil plakalar + fire ve maliyet dağıtımı)."""

    __tablename__ = "uretim_emirleri"
    __table_args__ = (
        UniqueConstraint("firma_id", "emri_no", name="uq_uretim_emirleri_firma_emri_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    emri_no: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    kaynak_blok_id: Mapped[int] = mapped_column(
        ForeignKey("stok_lotlari.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    siparis_id: Mapped[int | None] = mapped_column(
        ForeignKey("siparisler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    uretim_tipi: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="KENDI_TESIS",
        index=True,
    )
    fason_cari_id: Mapped[int | None] = mapped_column(
        ForeignKey("cariler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    hedef_depo_id: Mapped[int] = mapped_column(
        ForeignKey("depolar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    hedef_kalinlik_cm: Mapped[Decimal] = mapped_column(
        Numeric(8, 2),
        nullable=False,
        default=Decimal("2.00"),
    )
    hedef_yuzey: Mapped[str] = mapped_column(String(80), nullable=False, default="HAM")
    baslangic_tarihi: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        default=date.today,
        index=True,
    )
    tamamlanma_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    durum: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="KESİMDE",
        index=True,
    )
    fire_orani_yuzde: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    toplam_uretilen_m2: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    toplam_uretilen_adet: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    baslangic_plaka_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    haric_plaka_nolari: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Fason fatura & maliyet dağıtım alanları
    fason_tutar: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    fason_para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")
    fason_kdv_orani: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("20.00"),
    )
    fason_kdv_dahil: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fason_fatura_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    cari_hareket_id: Mapped[int | None] = mapped_column(
        ForeignKey("cari_hareketleri.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Tamamlama anındaki giydirilmiş maliyet özetleri (USD)
    kaynak_blok_maliyet_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    fason_net_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    toplam_maliyet_usd: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)

    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    fason_cari: Mapped[Cariler | None] = relationship(Cariler, foreign_keys=[fason_cari_id])
    hedef_depo: Mapped[Depolar] = relationship(Depolar, foreign_keys=[hedef_depo_id])
    cari_hareket: Mapped[CariHareketleri | None] = relationship(
        CariHareketleri, foreign_keys=[cari_hareket_id]
    )
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def uretim_tipi_etiketi(self) -> str:
        return URETIM_TIPI_ETIKETLERI.get(self.uretim_tipi, self.uretim_tipi)

    def __repr__(self) -> str:
        return f"<UretimEmirleri {self.emri_no} blok={self.kaynak_blok_id} [{self.durum}]>"
