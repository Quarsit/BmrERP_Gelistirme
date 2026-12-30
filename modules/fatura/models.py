"""Faz 4A — Satış Faturası ORM modelleri (Faturalar, FaturaKalemleri)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import Boolean, Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.database import Base
from core.models import Cariler, Firmalar, GcbKayitlari, KasaBanka, Kullanicilar, TimestampMixin

FATURA_TIPLERI: tuple[tuple[str, str], ...] = (
    ("SATIS_IHRACAT", "İhracat Satış Faturası (%0 KDV)"),
    ("SATIS_YURTICI", "Yurt İçi Satış Faturası (KDV'li)"),
    ("SATIS_IHRAC_KAYITLI", "İhraç Kayıtlı Satış Faturası (3065/11-1c)"),
    ("KUR_FARKI", "Kur Farkı Faturası"),
)
FATURA_TIPI_KODLARI: tuple[str, ...] = tuple(k for k, _ in FATURA_TIPLERI)
FATURA_TIPI_ETIKETLERI: dict[str, str] = dict(FATURA_TIPLERI)

FATURA_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("TASLAK", "Taslak"),
    ("ONAYLANDI", "Onaylandı"),
    ("İPTAL", "İptal"),
)
FATURA_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in FATURA_DURUMLARI)
FATURA_DURUM_ETIKETLERI: dict[str, str] = dict(FATURA_DURUMLARI)


class Faturalar(TimestampMixin, Base):
    """Müşteri satış faturaları (ihracat & yurt içi) — onaylandığında cari hesaba borç işlenir."""

    __tablename__ = "faturalar"
    __table_args__ = (
        UniqueConstraint("firma_id", "fatura_no", name="uq_faturalar_firma_fatura_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    fatura_no: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    fatura_tipi: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="SATIS_IHRACAT",
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    siparis_id: Mapped[int | None] = mapped_column(
        ForeignKey("siparisler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sevkiyat_id: Mapped[int | None] = mapped_column(
        ForeignKey("sevkiyatlar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    gcb_id: Mapped[int | None] = mapped_column(
        ForeignKey("gcb_kayitlari.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    fatura_tarihi: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        default=date.today,
        index=True,
    )
    vade_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    kur: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    # Kur kaydı donduruldu: hangi TCMB kur türüyle (alis / satis) alındığı
    kur_turu: Mapped[str] = mapped_column(String(10), nullable=False, default="satis", server_default="satis")

    ara_toplam: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kdv_orani: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kdv_tutari: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    reklamasyon_indirim_tutari: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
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
    cari_hareket_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    banka_hesap_id: Mapped[int | None] = mapped_column(
        ForeignKey("kasa_banka.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kur_farkina_tabi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    kur_farki_islendi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    ihrac_kayitli_ek_sure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    yukleme_limani: Mapped[str | None] = mapped_column(String(120), nullable=True)
    varis_limani: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gtip_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    gcb: Mapped[GcbKayitlari | None] = relationship(GcbKayitlari)
    banka_hesabi: Mapped[KasaBanka | None] = relationship(KasaBanka)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)
    kalemler: Mapped[list[FaturaKalemleri]] = relationship(
        "FaturaKalemleri",
        back_populates="fatura",
        order_by="FaturaKalemleri.sira_no.asc(), FaturaKalemleri.id.asc()",
        cascade="all, delete-orphan",
    )

    @property
    def fatura_tipi_etiketi(self) -> str:
        return FATURA_TIPI_ETIKETLERI.get(self.fatura_tipi, self.fatura_tipi)

    @property
    def durum_etiketi(self) -> str:
        return FATURA_DURUM_ETIKETLERI.get(self.durum, self.durum)

    def __repr__(self) -> str:
        return f"<Faturalar {self.fatura_no} {self.genel_toplam} {self.para_birimi} [{self.durum}]>"


class FaturaKalemleri(Base):
    """Satış faturası satır kalemleri."""

    __tablename__ = "fatura_kalemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    fatura_id: Mapped[int] = mapped_column(
        ForeignKey("faturalar.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sira_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    stok_lot_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    stok_kodu: Mapped[str | None] = mapped_column(String(60), nullable=True)
    gtip_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True)
    aciklama: Mapped[str] = mapped_column(String(240), nullable=False)
    miktar: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    birim: Mapped[str] = mapped_column(String(16), nullable=False, default="M2")
    birim_fiyat: Mapped[Decimal] = mapped_column(
        Numeric(14, 4),
        nullable=False,
        default=Decimal("0.0000"),
    )
    satir_tutari: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )

    fatura: Mapped[Faturalar] = relationship("Faturalar", back_populates="kalemler")

    def __repr__(self) -> str:
        return f"<FaturaKalemleri #{self.sira_no} {self.aciklama[:30]}={self.satir_tutari}>"
