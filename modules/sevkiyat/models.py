"""Faz 4A — Konteyner Sevkiyat & Yükleme ORM modelleri (Sevkiyatlar, SevkiyatKalemleri)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.database import Base
from core.models import Cariler, Firmalar, GcbKayitlari, Kullanicilar, TimestampMixin

TASIMA_TIPLERI: tuple[tuple[str, str], ...] = (
    ("KONTEYNER", "Konteyner (Denizyolu / İhracat)"),
    ("TIR_KAMYON", "Tır / Kamyon (Karayolu)"),
    ("PARSIYEL", "Parsiyel / LCL Yükleme"),
)
TASIMA_TIPI_KODLARI: tuple[str, ...] = tuple(k for k, _ in TASIMA_TIPLERI)
TASIMA_TIPI_ETIKETLERI: dict[str, str] = dict(TASIMA_TIPLERI)

SEVKIYAT_DURUMLARI: tuple[tuple[str, str], ...] = (
    ("HAZIRLANIYOR", "Hazırlanıyor"),
    ("SEVK_EDILDI", "Sevk Edildi"),
    ("İPTAL", "İptal"),
)
SEVKIYAT_DURUM_KODLARI: tuple[str, ...] = tuple(k for k, _ in SEVKIYAT_DURUMLARI)
SEVKIYAT_DURUM_ETIKETLERI: dict[str, str] = dict(SEVKIYAT_DURUMLARI)


class Sevkiyatlar(TimestampMixin, Base):
    """Onaylı Kesin Siparişlerden oluşturulan konteyner/tır sevkiyat başlık tablosu."""

    __tablename__ = "sevkiyatlar"
    __table_args__ = (
        UniqueConstraint("firma_id", "sevkiyat_no", name="uq_sevkiyatlar_firma_sevkiyat_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    sevkiyat_no: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    siparis_id: Mapped[int] = mapped_column(
        ForeignKey("siparisler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    sevkiyat_tarihi: Mapped[date] = mapped_column(
        Date,
        nullable=False,
        default=date.today,
        index=True,
    )
    irsaliye_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    tasima_tipi: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="KONTEYNER",
        index=True,
    )
    konteyner_no: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    muhur_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    arac_plaka: Mapped[str | None] = mapped_column(String(40), nullable=True)
    sofor_bilgisi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gemi_acente: Mapped[str | None] = mapped_column(String(120), nullable=True)

    # İhracat Operasyon & Gümrük Alanları
    gcb_id: Mapped[int | None] = mapped_column(
        ForeignKey("gcb_kayitlari.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    gcb_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    bl_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    gemi_adi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sefer_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    yukleme_limani: Mapped[str | None] = mapped_column(String(120), nullable=True)
    varis_limani: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gtip_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    etd_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    eta_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    free_time_bitis: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    hat_acente: Mapped[str | None] = mapped_column(String(120), nullable=True)

    toplam_m2: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    toplam_adet: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    toplam_brut_kg: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    durum: Mapped[str] = mapped_column(
        String(20),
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

    firma: Mapped[Firmalar] = relationship(Firmalar)
    cari: Mapped[Cariler] = relationship(Cariler)
    gcb: Mapped[GcbKayitlari | None] = relationship(GcbKayitlari)
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)
    kalemler: Mapped[list[SevkiyatKalemleri]] = relationship(
        "SevkiyatKalemleri",
        back_populates="sevkiyat",
        order_by="SevkiyatKalemleri.id.asc()",
        cascade="all, delete-orphan",
    )

    @property
    def tasima_tipi_etiketi(self) -> str:
        return TASIMA_TIPI_ETIKETLERI.get(self.tasima_tipi, self.tasima_tipi)

    @property
    def durum_etiketi(self) -> str:
        return SEVKIYAT_DURUM_ETIKETLERI.get(self.durum, self.durum)

    @property
    def toplam_tutar(self) -> Decimal:
        return sum(
            (Decimal(k.satir_tutari or Decimal("0.00")) for k in self.kalemler),
            Decimal("0.00"),
        )

    def get_free_time_status(self, today: date | None = None) -> dict[str, object] | None:
        """Açık sevkiyatlarda Free Time bitiş tarihine 5 gün veya daha az kaldıysa risk özeti döndürür."""
        if self.durum == "İPTAL" or self.free_time_bitis is None:
            return None
        ref = today or date.today()
        kalan_gun = (self.free_time_bitis - ref).days
        if kalan_gun > 5:
            return {
                "is_risk": False,
                "kalan_gun": kalan_gun,
                "severity": "positive",
                "badge_text": f"Free Time: {kalan_gun} gün",
            }
        if kalan_gun < 0:
            return {
                "is_risk": True,
                "kalan_gun": kalan_gun,
                "severity": "negative",
                "badge_text": f"Free Time Riski ({abs(kalan_gun)} gün geçti)",
            }
        if kalan_gun == 0:
            return {
                "is_risk": True,
                "kalan_gun": 0,
                "severity": "negative",
                "badge_text": "Free Time Riski (Bugün son gün)",
            }
        severity = "negative" if kalan_gun <= 2 else "critical"
        return {
            "is_risk": True,
            "kalan_gun": kalan_gun,
            "severity": severity,
            "badge_text": f"Free Time Riski ({kalan_gun} gün kaldı)",
        }

    @property
    def free_time_status(self) -> dict[str, object] | None:
        return self.get_free_time_status()

    def __repr__(self) -> str:
        return f"<Sevkiyatlar {self.sevkiyat_no} [{self.durum}]>"


class SevkiyatKalemleri(Base):
    """Sevkiyata yüklenen tekil stok lotu / plaka / blok / bundle satırları."""

    __tablename__ = "sevkiyat_kalemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    sevkiyat_id: Mapped[int] = mapped_column(
        ForeignKey("sevkiyatlar.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    siparis_kalem_id: Mapped[int | None] = mapped_column(
        ForeignKey("siparis_kalemleri.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    stok_lot_id: Mapped[int] = mapped_column(
        ForeignKey("stok_lotlari.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    bundle_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    miktar_m2: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    adet: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    agirlik_kg: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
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

    sevkiyat: Mapped[Sevkiyatlar] = relationship("Sevkiyatlar", back_populates="kalemler")

    def __repr__(self) -> str:
        return f"<SevkiyatKalemleri #{self.id} lot={self.stok_lot_id} m2={self.miktar_m2}>"
