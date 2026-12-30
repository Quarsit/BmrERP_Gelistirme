"""Faz 2 — Sipariş & Proforma Yönetimi ORM modelleri (Siparisler, SiparisKalemleri)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.database import Base
from core.models import (
    MONEY_QUANT,
    RATE_QUANT,
    Cariler,
    Firmalar,
    KasaBanka,
    Kullanicilar,
    TasCinsleri,
    TimestampMixin,
    YuzeyIslemleri,
)

QTY_QUANT = Decimal("0.001")
DIM_QUANT = Decimal("0.01")

BELGE_TIPLERI: tuple[str, ...] = ("PROFORMA", "KESİN SİPARİŞ")

SIPARIS_DURUMLARI: tuple[str, ...] = (
    "TASLAK",
    "ONAYLANDI",
    "ÜRETİMDE",
    "SEVKİYATA HAZIR",
    "KISMİ SEVK",
    "SEVK EDİLDİ",
    "TAMAMLANDI",
    "REVİZE EDİLDİ",
    "İPTAL",
)

RESERVATION_ACTIVE_DURUMLAR: frozenset[str] = frozenset(
    {"ONAYLANDI", "ÜRETİMDE", "SEVKİYATA HAZIR", "KISMİ SEVK"}
)

ACIK_SIPARIS_DURUMLARI: frozenset[str] = frozenset(
    {"TASLAK", "ONAYLANDI", "ÜRETİMDE", "SEVKİYATA HAZIR", "KISMİ SEVK"}
)

TESLIM_SEKILLERI: tuple[str, ...] = ("FOB", "CIF", "CFR", "EXW", "DDP")

ODEME_SEKILLERI: tuple[str, ...] = (
    "CAD - VESAİK MUKABİLİ",
    "PEŞİN",
    "AKREDİTİF (L/C)",
    "VADELİ",
)

SIPARIS_KATEGORILERI: tuple[str, ...] = ("BLOK", "PLAKA", "EBATLI")

SIPARIS_BIRIMLERI: tuple[str, ...] = ("M2", "M3", "TON", "ADET")
BLOK_BIRIMLERI: tuple[str, ...] = ("M3", "TON")
EBATLI_BIRIMLERI: tuple[str, ...] = ("M2", "ADET")

# Satış Türü & Türk Vergi Mevzuatı Sabitleri
SATIS_TURLERI: tuple[tuple[str, str], ...] = (
    ("IHRACAT", "İHRACAT (KDV İSTİSNASI — %0)"),
    ("YURT_ICI_KDVLI", "YURT İÇİ — KDV'Lİ"),
    ("IHRAC_KAYITLI", "YURT İÇİ — İHRAÇ KAYITLI (3065/11-1c)"),
    ("TEVKIFATLI", "YURT İÇİ — TEVKİFATLI KDV"),
    ("KDV_MUAF", "YURT İÇİ — KDV MUAF / İSTİSNA"),
)
SATIS_TURU_KODLARI: tuple[str, ...] = tuple(code for code, _ in SATIS_TURLERI)
SATIS_TURU_ETIKETLERI: dict[str, str] = dict(SATIS_TURLERI)

KDV_ORANLARI: tuple[Decimal, ...] = (
    Decimal("0.00"),
    Decimal("1.00"),
    Decimal("10.00"),
    Decimal("20.00"),
)
TEVKIFAT_ORANLARI: tuple[str, ...] = ("2/10", "3/10", "4/10", "5/10", "7/10", "9/10")


class Siparisler(TimestampMixin, Base):
    """Çok firmalı (firma_id izole) ve ihracat şartlı Proforma / Kesin Sipariş başlık tablosu."""

    __tablename__ = "siparisler"
    __table_args__ = (
        UniqueConstraint("firma_id", "siparis_no", name="uq_siparis_firma_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    olusturan_kullanici_id: Mapped[int] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    siparis_no: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    belge_tipi: Mapped[str] = mapped_column(String(24), nullable=False, default="PROFORMA", index=True)
    durum: Mapped[str] = mapped_column(String(32), nullable=False, default="TASLAK", index=True)
    revizyon_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ana_siparis_id: Mapped[int | None] = mapped_column(
        ForeignKey("siparisler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    durum_aciklamasi: Mapped[str | None] = mapped_column(Text, nullable=True)

    cari_id: Mapped[int] = mapped_column(
        ForeignKey("cariler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    siparis_tarihi: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    tahmini_sevk_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    gecerlilik_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)

    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    tcmb_kuru: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )

    # İhracat & Ticari Şartlar
    teslim_sekli: Mapped[str | None] = mapped_column(String(24), nullable=True)
    odeme_sekli: Mapped[str | None] = mapped_column(String(48), nullable=True)
    yukleme_limani: Mapped[str | None] = mapped_column(String(120), nullable=True)
    varis_limani: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gtip_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    kasa_konteyner_notu: Mapped[str | None] = mapped_column(Text, nullable=True)
    genel_notlar: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Satış Türü & Türk Vergi Mevzuatı (KDV / İhraç Kayıtlı / Tevkifat)
    satis_turu: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="IHRACAT",
        index=True,
    )
    kdv_orani: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    tevkifat_orani: Mapped[str | None] = mapped_column(String(10), nullable=True)

    # Parasal Toplamlar & Vergi Kırılımı (Numeric(15, 2) muhasebe kuralı)
    ara_toplam: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    ek_masraf_tutari: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kdv_matrahi: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    hesaplanan_kdv: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    tevkif_edilen_kdv: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    cariye_yansiyan_kdv: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    genel_toplam: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    reklamasyon_indirim_tutari: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    cari_borc_tutari: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    banka_hesap_id: Mapped[int | None] = mapped_column(
        ForeignKey("kasa_banka.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    firma: Mapped[Firmalar] = relationship(Firmalar)
    olusturan_kullanici: Mapped[Kullanicilar] = relationship(Kullanicilar)
    cari: Mapped[Cariler] = relationship(Cariler)
    banka_hesabi: Mapped[KasaBanka | None] = relationship(KasaBanka)
    kalemler: Mapped[list[SiparisKalemleri]] = relationship(
        "SiparisKalemleri",
        back_populates="siparis",
        order_by="SiparisKalemleri.sira_no",
        cascade="all, delete-orphan",
    )

    @property
    def satis_turu_etiketi(self) -> str:
        return SATIS_TURU_ETIKETLERI.get(self.satis_turu or "IHRACAT", self.satis_turu or "-")

    @property
    def tl_karsiligi(self) -> Decimal:
        """Cari borç tutarının seçili TCMB kuru üzerinden TRY karşılığı (2 ondalık)."""
        baz = (
            Decimal(self.cari_borc_tutari)
            if self.cari_borc_tutari is not None and Decimal(self.cari_borc_tutari) > 0
            else Decimal(self.genel_toplam or Decimal("0.00"))
        )
        kur = Decimal(self.tcmb_kuru or Decimal("1.0000"))
        if self.para_birimi == "TRY":
            return baz.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return (baz * kur).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def calculate_tax_breakdown(
        *,
        ara_toplam: Decimal,
        ek_masraf_tutari: Decimal,
        satis_turu: str,
        kdv_orani: Decimal = Decimal("0.00"),
        tevkifat_orani: str | None = None,
    ) -> dict[str, Decimal | str | None]:
        """Türk Vergi Mevzuatına göre 5 satış türünde kesin Decimal KDV ve cari borç kırılımını hesaplar."""
        for label, val in (
            ("ara_toplam", ara_toplam),
            ("ek_masraf_tutari", ek_masraf_tutari),
            ("kdv_orani", kdv_orani),
        ):
            if isinstance(val, float) or not isinstance(val, Decimal):
                raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")

        matrah = (ara_toplam + ek_masraf_tutari).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        st = (satis_turu or "IHRACAT").strip().upper()
        if st not in SATIS_TURU_KODLARI:
            raise ValueError(f"Geçersiz satış türü: '{satis_turu}'.")

        zero = Decimal("0.00")
        if st in ("IHRACAT", "KDV_MUAF"):
            return {
                "satis_turu": st,
                "kdv_orani": zero,
                "tevkifat_orani": None,
                "kdv_matrahi": matrah,
                "hesaplanan_kdv": zero,
                "tevkif_edilen_kdv": zero,
                "cariye_yansiyan_kdv": zero,
                "genel_toplam": matrah,
                "cari_borc_tutari": matrah,
            }

        eff_kdv = kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if eff_kdv < Decimal("0.00") or eff_kdv > Decimal("100.00"):
            raise ValueError("KDV oranı %0 ile %100 arasında olmalıdır.")

        hesaplanan = (matrah * eff_kdv / Decimal("100")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

        if st == "YURT_ICI_KDVLI":
            toplam = (matrah + hesaplanan).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            return {
                "satis_turu": st,
                "kdv_orani": eff_kdv,
                "tevkifat_orani": None,
                "kdv_matrahi": matrah,
                "hesaplanan_kdv": hesaplanan,
                "tevkif_edilen_kdv": zero,
                "cariye_yansiyan_kdv": hesaplanan,
                "genel_toplam": toplam,
                "cari_borc_tutari": toplam,
            }

        if st == "IHRAC_KAYITLI":
            # 3065/11-1c: KDV hesaplanır (tecil edilir) fakat alıcıdan tahsil edilmez -> cari borç = matrah
            belge_toplam = (matrah + hesaplanan).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            return {
                "satis_turu": st,
                "kdv_orani": eff_kdv,
                "tevkifat_orani": None,
                "kdv_matrahi": matrah,
                "hesaplanan_kdv": hesaplanan,
                "tevkif_edilen_kdv": zero,
                "cariye_yansiyan_kdv": zero,
                "genel_toplam": belge_toplam,
                "cari_borc_tutari": matrah,
            }

        # TEVKIFATLI
        tev_str = (tevkifat_orani or "").strip()
        parts = tev_str.split("/")
        if (
            len(parts) != 2
            or not parts[0].isdigit()
            or not parts[1].isdigit()
            or int(parts[0]) <= 0
            or int(parts[1]) <= 0
            or int(parts[0]) >= int(parts[1])
        ):
            raise ValueError(
                "Tevkifatlı satışta geçerli bir tevkifat kesir oranı (örn. 7/10) seçilmelidir."
            )
        num_str, den_str = parts
        tevkif_edilen = (hesaplanan * Decimal(num_str) / Decimal(den_str)).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        cariye_yansiyan = (hesaplanan - tevkif_edilen).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        net_toplam = (matrah + cariye_yansiyan).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return {
            "satis_turu": st,
            "kdv_orani": eff_kdv,
            "tevkifat_orani": tev_str,
            "kdv_matrahi": matrah,
            "hesaplanan_kdv": hesaplanan,
            "tevkif_edilen_kdv": tevkif_edilen,
            "cariye_yansiyan_kdv": cariye_yansiyan,
            "genel_toplam": net_toplam,
            "cari_borc_tutari": net_toplam,
        }

    def validate_monetary_fields(self) -> None:
        """Parasal tutar ve kur alanlarının kesin Decimal hassasiyetini doğrular."""
        for label, val in (
            ("tcmb_kuru", self.tcmb_kuru),
            ("kdv_orani", self.kdv_orani),
            ("ara_toplam", self.ara_toplam),
            ("ek_masraf_tutari", self.ek_masraf_tutari),
            ("kdv_matrahi", self.kdv_matrahi),
            ("hesaplanan_kdv", self.hesaplanan_kdv),
            ("tevkif_edilen_kdv", self.tevkif_edilen_kdv),
            ("cariye_yansiyan_kdv", self.cariye_yansiyan_kdv),
            ("genel_toplam", self.genel_toplam),
            ("cari_borc_tutari", self.cari_borc_tutari),
        ):
            if isinstance(val, float) or not isinstance(val, Decimal):
                raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")
        if self.tcmb_kuru <= Decimal("0.0000"):
            raise ValueError("TCMB kuru sıfırdan büyük olmalıdır.")
        if self.ek_masraf_tutari < Decimal("0.00"):
            raise ValueError("Ek masraf tutarı negatif olamaz.")
        for field_val in (
            self.ara_toplam,
            self.kdv_matrahi,
            self.hesaplanan_kdv,
            self.tevkif_edilen_kdv,
            self.cariye_yansiyan_kdv,
            self.genel_toplam,
            self.cari_borc_tutari,
        ):
            if field_val < Decimal("0.00"):
                raise ValueError("Sipariş tutarları negatif olamaz.")
        self.tcmb_kuru = self.tcmb_kuru.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        self.kdv_orani = self.kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.ara_toplam = self.ara_toplam.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.ek_masraf_tutari = self.ek_masraf_tutari.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.kdv_matrahi = self.kdv_matrahi.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.hesaplanan_kdv = self.hesaplanan_kdv.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.tevkif_edilen_kdv = self.tevkif_edilen_kdv.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.cariye_yansiyan_kdv = self.cariye_yansiyan_kdv.quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        self.genel_toplam = self.genel_toplam.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        self.cari_borc_tutari = self.cari_borc_tutari.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    def __repr__(self) -> str:
        return f"<Siparisler {self.siparis_no} ({self.belge_tipi} / {self.durum})>"


class SiparisKalemleri(TimestampMixin, Base):
    """Proforma / Sipariş satır kalemleri (BLOK, PLAKA, EBATLI ölçü ve lot rezervasyon destekli)."""

    __tablename__ = "siparis_kalemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    siparis_id: Mapped[int] = mapped_column(
        ForeignKey("siparisler.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sira_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    kategori: Mapped[str] = mapped_column(String(20), nullable=False, default="PLAKA")

    tas_cinsi_id: Mapped[int] = mapped_column(
        ForeignKey("tas_cinsleri.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    yuzey_islemi_id: Mapped[int | None] = mapped_column(
        ForeignKey("yuzey_islemleri.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    gtip_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True)

    boy_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    yukseklik_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    kalinlik_genislik_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)

    adet: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kasa_adedi: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kasa_ici_adet: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    miktar: Mapped[Decimal] = mapped_column(
        Numeric(12, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    birim: Mapped[str] = mapped_column(String(16), nullable=False, default="M2")
    birim_agirlik: Mapped[Decimal | None] = mapped_column(Numeric(12, 3), nullable=True)
    birim_fiyat: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    satir_toplam: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    rezerve_lot_id: Mapped[int | None] = mapped_column(
        ForeignKey("stok_lotlari.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    siparis: Mapped[Siparisler] = relationship(Siparisler, back_populates="kalemler")
    tas_cinsi: Mapped[TasCinsleri] = relationship(TasCinsleri)
    yuzey_islemi: Mapped[YuzeyIslemleri | None] = relationship(YuzeyIslemleri)
    plakalar: Mapped[list[SiparisKalemPlakalari]] = relationship(
        "SiparisKalemPlakalari",
        back_populates="kalem",
        order_by="SiparisKalemPlakalari.id",
        cascade="all, delete-orphan",
    )

    @staticmethod
    def _ensure_decimal_or_none(label: str, val: Decimal | None) -> Decimal | None:
        if val is None:
            return None
        if isinstance(val, float) or not isinstance(val, Decimal):
            raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")
        return val

    @classmethod
    def calculate_miktar(
        cls,
        kategori: str,
        *,
        birim: str,
        boy_cm: Decimal | None = None,
        yukseklik_cm: Decimal | None = None,
        kalinlik_genislik_cm: Decimal | None = None,
        adet: int = 0,
        kasa_adedi: int = 0,
        kasa_ici_adet: int = 0,
        manual_miktar: Decimal | None = None,
    ) -> Decimal:
        """Kategoriye göre kesin Decimal hassasiyetinde sipariş miktarını (m², m³, ton) hesaplar."""
        boy = cls._ensure_decimal_or_none("boy_cm", boy_cm)
        yuk = cls._ensure_decimal_or_none("yukseklik_cm", yukseklik_cm)
        kal = cls._ensure_decimal_or_none("kalinlik_genislik_cm", kalinlik_genislik_cm)
        man = cls._ensure_decimal_or_none("manual_miktar", manual_miktar)

        kat = (kategori or "PLAKA").strip().upper()
        brm = (birim or "M2").strip().upper()

        if kat == "PLAKA":
            if boy is not None and yuk is not None and boy > 0 and yuk > 0 and adet > 0:
                val = (boy * yuk * Decimal(adet)) / Decimal("10000")
                return val.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        elif kat == "EBATLI":
            if brm == "ADET":
                if kasa_adedi > 0 and kasa_ici_adet > 0:
                    return Decimal(kasa_adedi * kasa_ici_adet).quantize(
                        QTY_QUANT, rounding=ROUND_HALF_UP
                    )
                if man is not None and man > Decimal("0"):
                    return man.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                if adet > 0:
                    return Decimal(adet).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            elif (
                boy is not None
                and yuk is not None
                and boy > 0
                and yuk > 0
                and kasa_adedi > 0
                and kasa_ici_adet > 0
            ):
                val = (boy * yuk * Decimal(kasa_ici_adet) * Decimal(kasa_adedi)) / Decimal("10000")
                return val.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        elif kat == "BLOK":
            if (
                brm == "M3"
                and boy is not None
                and yuk is not None
                and kal is not None
                and boy > 0
                and yuk > 0
                and kal > 0
            ):
                val = (boy * yuk * kal) / Decimal("1000000")
                return val.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            if brm == "ADET" and adet > 0 and (man is None or man <= 0):
                return Decimal(adet).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

        if man is not None and man > Decimal("0"):
            return man.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        return Decimal("0.000")

    @staticmethod
    def calculate_satir_toplam(miktar: Decimal, birim_fiyat: Decimal) -> Decimal:
        """Satır tutarını (miktar × birim fiyat) kesin Decimal 2 ondalık olarak hesaplar."""
        if isinstance(miktar, float) or not isinstance(miktar, Decimal):
            raise TypeError("miktar kesinlikle Decimal tipinde olmalıdır.")
        if isinstance(birim_fiyat, float) or not isinstance(birim_fiyat, Decimal):
            raise TypeError("birim_fiyat kesinlikle Decimal tipinde olmalıdır.")
        if miktar < Decimal("0") or birim_fiyat < Decimal("0"):
            raise ValueError("Miktar ve birim fiyat negatif olamaz.")
        return (miktar * birim_fiyat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    def __repr__(self) -> str:
        return f"<SiparisKalemleri #{self.sira_no} {self.kategori} {self.miktar} {self.birim}>"


class SiparisKalemPlakalari(TimestampMixin, Base):
    """Bir Proforma/Sipariş kalemine bağlı tekil stok plakaları ve ihracat Bundle numaraları."""

    __tablename__ = "siparis_kalem_plakalari"
    __table_args__ = (
        UniqueConstraint("siparis_kalem_id", "stok_lot_id", name="uq_kalem_plaka_lot"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    siparis_kalem_id: Mapped[int] = mapped_column(
        ForeignKey("siparis_kalemleri.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    stok_lot_id: Mapped[int] = mapped_column(
        ForeignKey("stok_lotlari.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    bundle_no: Mapped[str] = mapped_column(String(32), nullable=False, default="1", index=True)

    kalem: Mapped[SiparisKalemleri] = relationship(SiparisKalemleri, back_populates="plakalar")

    def __repr__(self) -> str:
        return f"<SiparisKalemPlakalari kalem={self.siparis_kalem_id} lot={self.stok_lot_id} bundle={self.bundle_no}>"
