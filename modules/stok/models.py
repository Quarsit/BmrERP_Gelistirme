"""Stok & Depo Yönetimi ORM modelleri (Depolar, StokLotlari, StokHareketleri)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Boolean, Date, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from core.database import Base
from core.models import (
    DEPO_TIPLERI as DEPO_TIPLERI,
)
from core.models import (
    CariHareketleri,
    Cariler,
    Depolar,
    Kullanicilar,
    TasCinsleri,
    TimestampMixin,
    Urunler,
    YuzeyIslemleri,
)
from core.utils import resolve_stock_display_code

QTY_QUANT = Decimal("0.001")
DIM_QUANT = Decimal("0.01")
MONEY_QUANT = Decimal("0.01")
RATE_QUANT = Decimal("0.0001")

MALIYET_TURLERI: tuple[tuple[str, str], ...] = (
    ("ALIS", "Alış / Mal Bedeli"),
    ("NAKLIYE", "Nakliye (Ocak-Fabrika)"),
    ("GUMRUK_LIMAN", "Gümrük/Liman Masrafı"),
    ("FASON_KESIM", "Fason İmalat/Cila"),
    ("DIGER_VERGI", "Diğer Vergiler"),
    ("DIGER", "Diğer"),
)
MALIYET_TURU_KODLARI: tuple[str, ...] = tuple(k for k, _ in MALIYET_TURLERI)
MALIYET_TURU_ETIKETLERI: dict[str, str] = dict(MALIYET_TURLERI)

LOT_DURUMLARI: tuple[str, ...] = (
    "Stokta",
    "Rezerve",
    "Kesimde",
    "Fason Kesimde",
    "Tükendi (Kesildi)",
    "Sevk Edildi",
)

HAREKET_TIPLERI: tuple[str, ...] = (
    "Giriş / Satınalma",
    "Çıkış / Sevkiyat",
    "Depolar Arası Transfer",
    "Fasona Gönderim",
    "Üretim Girişi",
    "Sayım Düzeltme",
    "IADE_GIRIS",
    "IADE_IPTAL_CIKIS",
    "FIRE",
)

FIRE_GEREKCELERI: tuple[tuple[str, str], ...] = (
    ("KIRIK", "Kırık"),
    ("CATLAK", "Çatlak"),
    ("SAYIM_EKSIGI", "Sayım Eksiği"),
    ("NUMUNE_KESIMI", "Numune Kesimi"),
)
FIRE_GEREKCE_KODLARI: tuple[str, ...] = tuple(k for k, _ in FIRE_GEREKCELERI)
FIRE_GEREKCE_ETIKETLERI: dict[str, str] = dict(FIRE_GEREKCELERI)

STOK_KATEGORILERI: tuple[str, ...] = ("BLOK", "PLAKA", "EBATLI")

ALIS_TIPLERI: tuple[str, ...] = (
    "YURT İÇİ (KDV'Lİ)",
    "İTHALAT",
    "İHRAÇ KAYITLI",
    "İSTİSNA / MUAF",
)

FIYATLANDIRMA_BIRIMLERI: tuple[str, ...] = ("TON", "M3", "ADET")

STOK_KAYNAKLARI: tuple[str, ...] = ("ÜRETİM", "SATIN ALMA")

FATURA_BEKLEYEN_DURUM: str = "FATURASIZ - MAL GELDİ, FATURA BEKLENİYOR"

FATURA_DURUMLARI: tuple[str, ...] = (
    "FATURALI - FATURA VE MAL BİRLİKTE",
    FATURA_BEKLEYEN_DURUM,
    "FATURA KESİLDİ MAL BEKLENİYOR",
)


class StokLotlari(TimestampMixin, Base):
    """Doğal taş blok, plaka bandılı veya ebatlı kasa bazlı izlenebilir stok lotları."""

    __tablename__ = "stok_lotlari"
    __table_args__ = (
        UniqueConstraint("firma_id", "lot_no", name="uq_stok_lotlari_firma_lot_no"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    lot_no: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    urun_id: Mapped[int] = mapped_column(
        ForeignKey("urunler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    depo_id: Mapped[int] = mapped_column(
        ForeignKey("depolar.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    tedarikci_id: Mapped[int | None] = mapped_column(
        ForeignKey("cariler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    tedarikci_cari_id: Mapped[int | None] = mapped_column(
        ForeignKey("cariler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kaynak_lot_id: Mapped[int | None] = mapped_column(
        ForeignKey("stok_lotlari.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    # Doğal taş sektörü nitelikleri
    kategori: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    cinsi: Mapped[str | None] = mapped_column(String(120), nullable=True)
    gtip_kodu: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tas_cinsi_id: Mapped[int | None] = mapped_column(
        ForeignKey("tas_cinsleri.id", ondelete="SET NULL"),
        nullable=True,
    )
    yuzey_islemi: Mapped[str | None] = mapped_column(String(80), nullable=True)
    yuzey_islemi_id: Mapped[int | None] = mapped_column(
        ForeignKey("yuzey_islemleri.id", ondelete="SET NULL"),
        nullable=True,
    )
    mense: Mapped[str | None] = mapped_column(String(120), nullable=True)
    mensei: Mapped[str | None] = mapped_column(String(80), nullable=True)
    blok_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    kasa_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    plaka_baslangic_no: Mapped[str | None] = mapped_column(String(40), nullable=True)
    plaka_sira_no: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    ana_lot_kodu: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    bundle_no: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    kaynak: Mapped[str | None] = mapped_column(String(32), nullable=True)
    alis_tipi: Mapped[str | None] = mapped_column(String(60), nullable=True)
    fiyatlandirma_birimi: Mapped[str | None] = mapped_column(String(16), nullable=True)
    seleksiyon: Mapped[str | None] = mapped_column(String(80), nullable=True)

    # Ölçü & miktar alanları
    en_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)  # BLOK: Genişlik (cm)
    boy_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)  # Boy (cm)
    yukseklik_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)  # Yükseklik (cm)
    kalinlik_cm: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)  # Kalınlık (cm)
    tonaj: Mapped[Decimal | None] = mapped_column(Numeric(15, 3), nullable=True)
    hacim_m3: Mapped[Decimal | None] = mapped_column(Numeric(15, 3), nullable=True)
    birim_agirlik: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    agirlik_kg: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    adet: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kasa_adedi: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    kasa_ici_adet: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mevcut_miktar: Mapped[Decimal] = mapped_column(
        Numeric(15, 3),
        nullable=False,
        default=Decimal("0.000"),
    )
    birim_maliyet: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="TRY")

    # Fatura & ticari koşullar
    fatura_durumu: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fatura_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    fatura_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    alis_fatura_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    alis_fatura_tarihi: Mapped[date | None] = mapped_column(Date, nullable=True)
    nakliye_dahil: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    kdv_dahil: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fatura_islendi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    durum: Mapped[str] = mapped_column(String(32), nullable=False, default="Stokta", index=True)
    notlar: Mapped[str | None] = mapped_column(Text, nullable=True)

    urun: Mapped[Urunler] = relationship(Urunler)
    depo: Mapped[Depolar] = relationship(Depolar)
    tedarikci: Mapped[Cariler | None] = relationship(Cariler, foreign_keys=[tedarikci_id])
    tedarikci_cari: Mapped[Cariler | None] = relationship(Cariler, foreign_keys=[tedarikci_cari_id])
    tas_cinsi_ref: Mapped[TasCinsleri | None] = relationship(TasCinsleri)
    yuzey_islemi_ref: Mapped[YuzeyIslemleri | None] = relationship(YuzeyIslemleri)
    kaynak_lot: Mapped[StokLotlari | None] = relationship(
        "StokLotlari",
        remote_side=[id],
        foreign_keys=[kaynak_lot_id],
        back_populates="tureyen_lotlar",
    )
    tureyen_lotlar: Mapped[list[StokLotlari]] = relationship(
        "StokLotlari",
        foreign_keys=[kaynak_lot_id],
        back_populates="kaynak_lot",
    )
    maliyet_kalemleri: Mapped[list[StokMaliyetKalemleri]] = relationship(
        "StokMaliyetKalemleri",
        back_populates="stok_lot",
        order_by="StokMaliyetKalemleri.islem_tarihi.asc(), StokMaliyetKalemleri.id.asc()",
        cascade="all, delete-orphan",
    )

    @property
    def effective_tedarikci(self) -> Cariler | None:
        return self.tedarikci_cari or self.tedarikci

    @property
    def effective_mensei(self) -> str | None:
        return self.mensei or self.mense

    @property
    def effective_alis_fatura_no(self) -> str | None:
        return self.alis_fatura_no or self.fatura_no

    @property
    def effective_alis_fatura_tarihi(self) -> date | None:
        return self.alis_fatura_tarihi or self.fatura_tarihi

    @property
    def display_code(self) -> str:
        """Sahada gösterilen birincil stok kodu (BLOK: blok_no, PLAKA: BLOK_NO-01, EBATLI: kasa_no)."""
        kat = self.kategori or (self.urun.kategori if self.urun else "")
        return resolve_stock_display_code(
            lot_no=self.lot_no,
            kategori=kat,
            blok_no=self.blok_no,
            ana_lot_kodu=self.ana_lot_kodu,
            plaka_sira_no=self.plaka_sira_no,
            kasa_no=self.kasa_no,
        )

    @property
    def fatura_bekliyor(self) -> bool:
        """Lotun faturasız (mal geldi, fatura bekleniyor) durumda olup olmadığını döndürür."""
        return self.fatura_durumu == FATURA_BEKLEYEN_DURUM

    @property
    def toplam_maliyet(self) -> Decimal:
        """Lotun güncel miktar × birim maliyet üzerinden toplam değeri (2 ondalık)."""
        miktar = self.mevcut_miktar if self.mevcut_miktar is not None else Decimal("0.000")
        maliyet = self.birim_maliyet if self.birim_maliyet is not None else Decimal("0.00")
        return (miktar * maliyet).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @property
    def hesaplanan_m2(self) -> Decimal | None:
        """(en_cm/yukseklik_cm × boy_cm × adet) / 10000 formülüyle hesaplanan teorik alan (m²)."""
        second_dim = self.yukseklik_cm if self.yukseklik_cm is not None else self.en_cm
        return self.calculate_area_m2(second_dim, self.boy_cm, self.adet)

    @property
    def toplam_m2(self) -> Decimal:
        """Lotun güncel m² alanı (3 ondalık Decimal)."""
        return (self.mevcut_miktar if self.mevcut_miktar is not None else Decimal("0.000")).quantize(
            QTY_QUANT, rounding=ROUND_HALF_UP
        )

    @staticmethod
    def calculate_slab_weight_kg(
        boy_cm: Decimal | None,
        yukseklik_cm: Decimal | None,
        kalinlik_cm: Decimal | None,
        ozgul_agirlik: Decimal | None = None,
    ) -> Decimal:
        """Tekil plakanın net ağırlığını (Boy × Yükseklik × Kalınlık / 1.000.000 × Özgül Ağırlık × 1000) kg hesaplar."""
        if boy_cm is None or yukseklik_cm is None or kalinlik_cm is None:
            return Decimal("0.00")
        for label, val in (
            ("boy_cm", boy_cm),
            ("yukseklik_cm", yukseklik_cm),
            ("kalinlik_cm", kalinlik_cm),
        ):
            if isinstance(val, float) or not isinstance(val, Decimal):
                raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")
        if boy_cm <= 0 or yukseklik_cm <= 0 or kalinlik_cm <= 0:
            return Decimal("0.00")
        density = (
            ozgul_agirlik
            if (ozgul_agirlik is not None and ozgul_agirlik > Decimal("0"))
            else Decimal("2.70")
        )
        if isinstance(density, float) or not isinstance(density, Decimal):
            raise TypeError("ozgul_agirlik kesinlikle Decimal tipinde olmalıdır.")
        # (cm³ / 1.000.000) m³ * (ton/m³) * 1000 kg/ton = cm³ * density / 1000
        kg = (boy_cm * yukseklik_cm * kalinlik_cm * density) / Decimal("1000")
        return kg.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def calculate_blok_volume_m3(
        boy_cm: Decimal,
        yukseklik_cm: Decimal,
        genislik_cm: Decimal,
    ) -> Decimal:
        """BLOK hacmini (Boy × Yükseklik × Genişlik) / 1.000.000 formülüyle kesin Decimal m³ olarak hesaplar."""
        for label, val in (
            ("boy_cm", boy_cm),
            ("yukseklik_cm", yukseklik_cm),
            ("genislik_cm", genislik_cm),
        ):
            if isinstance(val, float) or not isinstance(val, Decimal):
                raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")
            if val <= Decimal("0"):
                raise ValueError(f"{label} sıfırdan büyük olmalıdır.")
        vol = (boy_cm * yukseklik_cm * genislik_cm) / Decimal("1000000")
        return vol.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def calculate_plaka_m2(
        boy_cm: Decimal,
        yukseklik_cm: Decimal,
        adet: int,
    ) -> Decimal:
        """PLAKA alanını (Boy × Yükseklik × Adet) / 10.000 formülüyle kesin Decimal m² olarak hesaplar."""
        for label, val in (("boy_cm", boy_cm), ("yukseklik_cm", yukseklik_cm)):
            if isinstance(val, float) or not isinstance(val, Decimal):
                raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")
            if val <= Decimal("0"):
                raise ValueError(f"{label} sıfırdan büyük olmalıdır.")
        if adet <= 0:
            raise ValueError("Plaka adedi sıfırdan büyük olmalıdır.")
        area = (boy_cm * yukseklik_cm * Decimal(adet)) / Decimal("10000")
        return area.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def calculate_ebatli_m2(
        boy_cm: Decimal,
        yukseklik_cm: Decimal,
        kasa_ici_adet: int,
        kasa_adedi: int,
    ) -> Decimal:
        """EBATLI alanını (Boy × Yükseklik × Kasa İçi Adet × Kasa Adedi) / 10.000 ile hesaplar."""
        for label, val in (("boy_cm", boy_cm), ("yukseklik_cm", yukseklik_cm)):
            if isinstance(val, float) or not isinstance(val, Decimal):
                raise TypeError(f"{label} kesinlikle Decimal tipinde olmalıdır.")
            if val <= Decimal("0"):
                raise ValueError(f"{label} sıfırdan büyük olmalıdır.")
        if kasa_ici_adet <= 0 or kasa_adedi <= 0:
            raise ValueError("Kasa adedi ve kasa içi adet sıfırdan büyük olmalıdır.")
        area = (
            boy_cm * yukseklik_cm * Decimal(kasa_ici_adet) * Decimal(kasa_adedi)
        ) / Decimal("10000")
        return area.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def calculate_area_m2(
        en_cm: Decimal | None,
        boy_cm: Decimal | None,
        adet: int,
    ) -> Decimal | None:
        """Plaka ve ebatlı ürünler için kesin Decimal hassasiyetinde m² hesaplar."""
        if en_cm is None or boy_cm is None or adet <= 0:
            return None
        if isinstance(en_cm, float) or not isinstance(en_cm, Decimal):
            raise TypeError("en_cm kesinlikle Decimal tipinde olmalıdır.")
        if isinstance(boy_cm, float) or not isinstance(boy_cm, Decimal):
            raise TypeError("boy_cm kesinlikle Decimal tipinde olmalıdır.")
        if en_cm <= Decimal("0") or boy_cm <= Decimal("0"):
            return None
        area = (en_cm * boy_cm * Decimal(adet)) / Decimal("10000")
        return area.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

    @staticmethod
    def validate_quantity_value(mevcut_miktar: Decimal) -> Decimal:
        """Miktarın Decimal olduğunu ve sıfırın altına düşmediğini doğrular."""
        if isinstance(mevcut_miktar, float) or not isinstance(mevcut_miktar, Decimal):
            raise TypeError("Stok miktarı kesinlikle Decimal tipinde olmalıdır.")
        qty = mevcut_miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        if qty < Decimal("0.000"):
            raise ValueError("Stok lot miktarı sıfırın altına düşemez.")
        return qty

    def validate_quantity_constraints(self) -> None:
        """Lot üzerindeki miktar ve birim maliyet kısıtlarını doğrular."""
        qty = self.mevcut_miktar if self.mevcut_miktar is not None else Decimal("0.000")
        self.validate_quantity_value(qty)
        maliyet = self.birim_maliyet if self.birim_maliyet is not None else Decimal("0.00")
        if isinstance(maliyet, float) or not isinstance(maliyet, Decimal):
            raise TypeError("Birim maliyet kesinlikle Decimal tipinde olmalıdır.")
        if maliyet < Decimal("0.00"):
            raise ValueError("Birim maliyet negatif olamaz.")
        if self.adet < 0:
            raise ValueError("Plaka/parça adedi negatif olamaz.")

    def apply_quantity_change(self, delta: Decimal) -> Decimal:
        """Lot miktarını atomik ön kontrol ile günceller; ihlalde mevcut miktarı korur."""
        if isinstance(delta, float) or not isinstance(delta, Decimal):
            raise TypeError("Miktar değişimi kesinlikle Decimal tipinde olmalıdır.")
        current = (
            self.mevcut_miktar if self.mevcut_miktar is not None else Decimal("0.000")
        ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        new_qty = (current + delta).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        self.validate_quantity_value(new_qty)
        self.mevcut_miktar = new_qty
        return self.mevcut_miktar

    def __repr__(self) -> str:
        return f"<StokLotlari {self.lot_no} miktar={self.mevcut_miktar} ({self.durum})>"


class StokHareketleri(TimestampMixin, Base):
    """Tüm stok giriş, çıkış, depolar arası transfer, fason ve sayım hareket kayıtları."""

    __tablename__ = "stok_hareketleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    tarih: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    belge_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    hareket_tipi: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    lot_id: Mapped[int] = mapped_column(
        ForeignKey("stok_lotlari.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    urun_id: Mapped[int] = mapped_column(
        ForeignKey("urunler.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    kaynak_depo_id: Mapped[int | None] = mapped_column(
        ForeignKey("depolar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    hedef_depo_id: Mapped[int | None] = mapped_column(
        ForeignKey("depolar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    miktar: Mapped[Decimal] = mapped_column(Numeric(15, 3), nullable=False)
    birim_fiyat: Mapped[Decimal] = mapped_column(
        Numeric(15, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    aciklama: Mapped[str | None] = mapped_column(Text, nullable=True)

    lot: Mapped[StokLotlari] = relationship(StokLotlari)
    urun: Mapped[Urunler] = relationship(Urunler)
    kaynak_depo: Mapped[Depolar | None] = relationship(Depolar, foreign_keys=[kaynak_depo_id])
    hedef_depo: Mapped[Depolar | None] = relationship(Depolar, foreign_keys=[hedef_depo_id])

    @property
    def toplam_tutar(self) -> Decimal:
        """Hareketin mutlak miktar × birim fiyat tutarı (2 ondalık)."""
        miktar = abs(self.miktar if self.miktar is not None else Decimal("0.000"))
        fiyat = self.birim_fiyat if self.birim_fiyat is not None else Decimal("0.00")
        return (miktar * fiyat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    def __repr__(self) -> str:
        return f"<StokHareketleri #{self.id} {self.hareket_tipi} miktar={self.miktar}>"


class StokMaliyetKalemleri(TimestampMixin, Base):
    """Stok lotlarına ait alış bedeli ve giydirilmiş ek maliyet (Landed Cost) kalemleri."""

    __tablename__ = "stok_maliyet_kalemleri"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    firma_id: Mapped[int | None] = mapped_column(
        ForeignKey("firmalar.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    stok_lot_id: Mapped[int] = mapped_column(
        ForeignKey("stok_lotlari.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    maliyet_turu: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    aciklama: Mapped[str] = mapped_column(String(240), nullable=False)
    belge_no: Mapped[str | None] = mapped_column(String(60), nullable=True, index=True)
    islem_tarihi: Mapped[date] = mapped_column(Date, nullable=False, default=date.today, index=True)
    tutar: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    para_birimi: Mapped[str] = mapped_column(String(3), nullable=False, default="USD")
    kur_degeri: Mapped[Decimal] = mapped_column(
        Numeric(12, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    usd_karsiligi: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    tedarikci_cari_id: Mapped[int | None] = mapped_column(
        ForeignKey("cariler.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kdv_orani: Mapped[Decimal] = mapped_column(
        Numeric(5, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kdv_dahil: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    net_tutar: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    kdv_tutari: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    brut_tutar: Mapped[Decimal] = mapped_column(
        Numeric(14, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    cari_hareket_id: Mapped[int | None] = mapped_column(
        ForeignKey("cari_hareketleri.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    kur_farkina_tabi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    kur_farki_islendi: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    olusturan_id: Mapped[int | None] = mapped_column(
        ForeignKey("kullanicilar.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    stok_lot: Mapped[StokLotlari] = relationship("StokLotlari", back_populates="maliyet_kalemleri")
    tedarikci_cari: Mapped[Cariler | None] = relationship(
        Cariler, foreign_keys=[tedarikci_cari_id]
    )
    cari_hareket: Mapped[CariHareketleri | None] = relationship(
        CariHareketleri, foreign_keys=[cari_hareket_id]
    )
    olusturan: Mapped[Kullanicilar | None] = relationship(Kullanicilar)

    @property
    def tur_etiketi(self) -> str:
        return MALIYET_TURU_ETIKETLERI.get(self.maliyet_turu, self.maliyet_turu)

    @property
    def effective_net_tutar(self) -> Decimal:
        """KDV hariç net tutar (eski kayıtlarda net_tutar 0 ise tutar değerine döner)."""
        net = Decimal(self.net_tutar or Decimal("0.00"))
        if net > Decimal("0.00"):
            return net.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return Decimal(self.tutar or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    @property
    def effective_brut_tutar(self) -> Decimal:
        """KDV dahil toplam fatura tutarı (eski kayıtlarda brut_tutar 0 ise tutar değerine döner)."""
        brut = Decimal(self.brut_tutar or Decimal("0.00"))
        if brut > Decimal("0.00"):
            return brut.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return Decimal(self.tutar or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    def __repr__(self) -> str:
        return (
            f"<StokMaliyetKalemleri #{self.id} lot={self.stok_lot_id} "
            f"{self.maliyet_turu} {self.tutar} {self.para_birimi} (${self.usd_karsiligi})>"
        )
