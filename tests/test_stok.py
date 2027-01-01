"""Faz 1 — Stok & Depo Yönetimi test paketi (negatif bakiye, transfer, kısmi alt-lot, m² ve özetler)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import Numeric, create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from core.database import Base
from core.models import Cariler, Firmalar, Urunler
from modules.stok.models import StokHareketleri, StokLotlari
from modules.stok.services import (
    create_stok_hareketi,
    get_stock_summary,
    validate_and_save_depo,
    validate_and_save_lot,
)


@pytest.fixture()
def stok_db() -> Session:
    """Stok testleri için bellek içi SQLite oturumu ve başlangıç verileri."""
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    SessionTesting = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionTesting()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def seed_data(stok_db: Session) -> dict:
    """Temel cari, ürün (Blok, Plaka, Ebatlı) ve depo (Merkez, Fason) verilerini oluşturur."""
    firma = Firmalar(
        kod="FRM-001",
        unvan="TEST MERMER A.Ş.",
        varsayilan_para_birimi="TRY",
        aktif=True,
    )
    stok_db.add(firma)
    stok_db.flush()

    fason_cari = Cariler(
        firma_id=firma.id,
        cari_kodu="CRI-0001",
        unvan="Denizli Katrak Fason A.Ş.",
        cari_tipi="Fason Atölye",
        ulke="Türkiye",
        para_birimi="TRY",
        aktif=True,
    )
    urun_blok = Urunler(
        firma_id=firma.id,
        urun_kodu="URN-0001",
        urun_adi="Denizli Traverten Blok",
        kategori="Blok",
        birim="ton",
        yuzey_islemi="Ham",
        aktif=True,
    )
    urun_plaka = Urunler(
        firma_id=firma.id,
        urun_kodu="URN-0002",
        urun_adi="Classic Traverten Plaka 2 cm",
        kategori="Plaka",
        birim="m2",
        yuzey_islemi="Honlu",
        kalinlik_ebat="2 cm",
        aktif=True,
    )
    urun_ebatli = Urunler(
        firma_id=firma.id,
        urun_kodu="URN-0003",
        urun_adi="Silver Traverten 30x60x2",
        kategori="Ebatlı",
        birim="m2",
        yuzey_islemi="Cilalı",
        kalinlik_ebat="30x60x2 cm",
        aktif=True,
    )
    stok_db.add_all([fason_cari, urun_blok, urun_plaka, urun_ebatli])
    stok_db.commit()

    depo_merkez, err1 = validate_and_save_depo(
        stok_db,
        {
            "depo_kodu": "DEP-01",
            "depo_adi": "Merkez Fabrika Deposu",
            "depo_tipi": "Merkez Depo",
            "aktif": "on",
        },
    )
    assert err1 == [] and depo_merkez is not None

    depo_fason, err2 = validate_and_save_depo(
        stok_db,
        {
            "depo_kodu": "DEP-02",
            "depo_adi": "Katrak Fason Atölyesi",
            "depo_tipi": "Fason Atölye",
            "cari_id": str(fason_cari.id),
            "aktif": "on",
        },
    )
    assert err2 == [] and depo_fason is not None

    depo_pasif, err3 = validate_and_save_depo(
        stok_db,
        {
            "depo_kodu": "DEP-99",
            "depo_adi": "Eski Kapalı Saha",
            "depo_tipi": "Ocak Sahası",
        },
    )
    assert err3 == [] and depo_pasif is not None

    return {
        "fason_cari": fason_cari,
        "urun_blok": urun_blok,
        "urun_plaka": urun_plaka,
        "urun_ebatli": urun_ebatli,
        "depo_merkez": depo_merkez,
        "depo_fason": depo_fason,
        "depo_pasif": depo_pasif,
    }


class TestStokSchemaAndDomain:
    def test_numeric_column_precisions(self) -> None:
        for dim_col in ("en_cm", "boy_cm", "kalinlik_cm"):
            col = StokLotlari.__table__.columns[dim_col]
            assert isinstance(col.type, Numeric)
            assert col.type.precision == 10
            assert col.type.scale == 2

        lot_qty = StokLotlari.__table__.columns["mevcut_miktar"]
        assert isinstance(lot_qty.type, Numeric)
        assert lot_qty.type.precision == 15
        assert lot_qty.type.scale == 3

        lot_cost = StokLotlari.__table__.columns["birim_maliyet"]
        assert isinstance(lot_cost.type, Numeric)
        assert lot_cost.type.precision == 15
        assert lot_cost.type.scale == 2

        move_qty = StokHareketleri.__table__.columns["miktar"]
        assert isinstance(move_qty.type, Numeric)
        assert move_qty.type.precision == 15
        assert move_qty.type.scale == 3

        move_price = StokHareketleri.__table__.columns["birim_fiyat"]
        assert isinstance(move_price.type, Numeric)
        assert move_price.type.precision == 15
        assert move_price.type.scale == 2

    def test_area_m2_calculation_and_float_rejection(self) -> None:
        # 150 cm × 280 cm × 20 plaka / 10000 = 84,000 m²
        area = StokLotlari.calculate_area_m2(Decimal("150.00"), Decimal("280.00"), 20)
        assert area == Decimal("84.000")

        # 30 cm × 60 cm × 50 parça / 10000 = 9,000 m²
        area_tile = StokLotlari.calculate_area_m2(Decimal("30.00"), Decimal("60.00"), 50)
        assert area_tile == Decimal("9.000")

        with pytest.raises(TypeError, match="Decimal"):
            StokLotlari.calculate_area_m2(150.0, Decimal("280.00"), 10)  # type: ignore[arg-type]

        with pytest.raises(TypeError, match="Decimal"):
            StokLotlari.validate_quantity_value(12.5)  # type: ignore[arg-type]


class TestNegativeStockProtection:
    def test_cannot_create_lot_with_negative_quantity(self, stok_db: Session, seed_data: dict) -> None:
        lot, errors = validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-NEG",
                "urun_id": str(seed_data["urun_plaka"].id),
                "depo_id": str(seed_data["depo_merkez"].id),
                "mevcut_miktar": "-5,000",
                "birim_maliyet": "450,00",
                "para_birimi": "TRY",
                "durum": "Stokta",
            },
        )
        assert lot is None
        assert any("sıfırın altına düşemez" in err for err in errors)
        assert stok_db.scalars(select(StokLotlari)).all() == []

    def test_outbound_and_adjustment_cannot_drop_below_zero(
        self, stok_db: Session, seed_data: dict
    ) -> None:
        lot, errors = validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-0001",
                "urun_id": str(seed_data["urun_plaka"].id),
                "depo_id": str(seed_data["depo_merkez"].id),
                "en_cm": "150,00",
                "boy_cm": "200,00",
                "kalinlik_cm": "2,00",
                "adet": "10",
                "mevcut_miktar": "30,000",
                "birim_maliyet": "25,00",
                "para_birimi": "USD",
                "durum": "Stokta",
            },
        )
        assert errors == [] and lot is not None
        # Açılış hareketi otomatik yazılmış olmalı
        moves = stok_db.scalars(select(StokHareketleri)).all()
        assert len(moves) == 1
        assert moves[0].hareket_tipi == "Giriş / Satınalma"
        assert moves[0].miktar == Decimal("30.000")

        # 30,001 m² çıkış -> reddedilmeli ve lot miktarı 30,000 kalmalı
        move, _, errs = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Çıkış / Sevkiyat",
                "lot_id": str(lot.id),
                "miktar": "30,001",
            },
        )
        assert move is None
        assert any("sıfırın altına düşemez" in e for e in errs)
        stok_db.refresh(lot)
        assert lot.mevcut_miktar == Decimal("30.000")
        assert lot.durum == "Stokta"

        # Sayım düzeltme ile -35,000 -> reddedilmeli
        move2, _, errs2 = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Sayım Düzeltme",
                "lot_id": str(lot.id),
                "miktar": "-35,000",
            },
        )
        assert move2 is None
        assert any("sıfırın altına düşemez" in e for e in errs2)
        stok_db.refresh(lot)
        assert lot.mevcut_miktar == Decimal("30.000")

        # Tam 30,000 m² çıkış -> 0,000 ve durum "Sevk Edildi"
        move3, _, errs3 = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Çıkış / Sevkiyat",
                "lot_id": str(lot.id),
                "miktar": "30,000",
            },
        )
        assert errs3 == [] and move3 is not None
        stok_db.refresh(lot)
        assert lot.mevcut_miktar == Decimal("0.000")
        assert lot.durum == "Sevk Edildi"


class TestWarehouseTransferAndPartialSplit:
    def test_full_transfer_to_fason_updates_depot_status_and_logs_movement(
        self, stok_db: Session, seed_data: dict
    ) -> None:
        lot, errs = validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-0010",
                "urun_id": str(seed_data["urun_blok"].id),
                "depo_id": str(seed_data["depo_merkez"].id),
                "adet": "1",
                "mevcut_miktar": "24,500",
                "birim_maliyet": "180,00",
                "para_birimi": "USD",
                "durum": "Stokta",
            },
        )
        assert errs == [] and lot is not None

        hareket, child, t_errs = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Fasona Gönderim",
                "lot_id": str(lot.id),
                "hedef_depo_id": str(seed_data["depo_fason"].id),
                "miktar": "24,500",
                "aciklama": "Katrak kesimine gönderildi",
            },
        )
        assert t_errs == []
        assert hareket is not None
        assert child is None  # Tam transferde yeni alt-lot oluşmaz

        stok_db.refresh(lot)
        assert lot.depo_id == seed_data["depo_fason"].id
        assert lot.durum == "Fason Kesimde"
        assert lot.mevcut_miktar == Decimal("24.500")
        assert hareket.kaynak_depo_id == seed_data["depo_merkez"].id
        assert hareket.hedef_depo_id == seed_data["depo_fason"].id

    def test_partial_transfer_creates_sequential_child_lots_atomically(
        self, stok_db: Session, seed_data: dict
    ) -> None:
        lot, errs = validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-0001",
                "urun_id": str(seed_data["urun_plaka"].id),
                "depo_id": str(seed_data["depo_merkez"].id),
                "seleksiyon": "1. Kalite",
                "en_cm": "150,00",
                "boy_cm": "250,00",
                "kalinlik_cm": "2,00",
                "adet": "20",
                "mevcut_miktar": "100,000",
                "birim_maliyet": "32,50",
                "para_birimi": "EUR",
                "durum": "Stokta",
            },
        )
        assert errs == [] and lot is not None

        # 1. Kısmi transfer: 40,000 m² ve 8 plaka fasona gönderilir -> LOT-0001-T1
        move1, child1, errs1 = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Depolar Arası Transfer",
                "lot_id": str(lot.id),
                "hedef_depo_id": str(seed_data["depo_fason"].id),
                "miktar": "40,000",
                "transfer_adet": "8",
                "aciklama": "Honlama işlemi",
            },
        )
        assert errs1 == [] and move1 is not None and child1 is not None
        stok_db.refresh(lot)

        assert lot.mevcut_miktar == Decimal("60.000")
        assert lot.adet == 12
        assert lot.depo_id == seed_data["depo_merkez"].id
        assert child1.lot_no == "LOT-0001-T1"
        assert child1.mevcut_miktar == Decimal("40.000")
        assert child1.adet == 8
        assert child1.depo_id == seed_data["depo_fason"].id
        assert child1.durum == "Fason Kesimde"  # Hedef depo tipi Fason Atölye olduğu için

        # 2. Kısmi transfer: 15,000 m² daha -> LOT-0001-T2
        move2, child2, errs2 = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Fasona Gönderim",
                "lot_id": str(lot.id),
                "hedef_depo_id": str(seed_data["depo_fason"].id),
                "miktar": "15,000",
                "transfer_adet": "3",
            },
        )
        assert errs2 == [] and move2 is not None and child2 is not None
        stok_db.refresh(lot)
        assert lot.mevcut_miktar == Decimal("45.000")
        assert child2.lot_no == "LOT-0001-T2"
        # Toplam miktar korunmalı: 45 + 40 + 15 = 100
        assert lot.mevcut_miktar + child1.mevcut_miktar + child2.mevcut_miktar == Decimal("100.000")

    def test_invalid_transfers_are_rejected(self, stok_db: Session, seed_data: dict) -> None:
        lot, _ = validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-0020",
                "urun_id": str(seed_data["urun_ebatli"].id),
                "depo_id": str(seed_data["depo_merkez"].id),
                "mevcut_miktar": "50,000",
                "birim_maliyet": "20,00",
                "para_birimi": "USD",
                "durum": "Stokta",
            },
        )
        assert lot is not None

        # Aynı depoya transfer reddedilmeli
        m1, _, e1 = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Depolar Arası Transfer",
                "lot_id": str(lot.id),
                "hedef_depo_id": str(seed_data["depo_merkez"].id),
                "miktar": "10,000",
            },
        )
        assert m1 is None and any("aynı olamaz" in x for x in e1)

        # Pasif depoya transfer reddedilmeli
        m2, _, e2 = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Depolar Arası Transfer",
                "lot_id": str(lot.id),
                "hedef_depo_id": str(seed_data["depo_pasif"].id),
                "miktar": "10,000",
            },
        )
        assert m2 is None and any("Pasif" in x for x in e2)

        # Mevcut miktardan fazla transfer reddedilmeli
        m3, _, e3 = create_stok_hareketi(
            stok_db,
            {
                "tarih": "2026-12-12",
                "hareket_tipi": "Depolar Arası Transfer",
                "lot_id": str(lot.id),
                "hedef_depo_id": str(seed_data["depo_fason"].id),
                "miktar": "50,001",
            },
        )
        assert m3 is None and any("aşamaz" in x for x in e3)


class TestStockSummary:
    def test_category_and_depot_totals(self, stok_db: Session, seed_data: dict) -> None:
        validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-B1",
                "urun_id": str(seed_data["urun_blok"].id),
                "depo_id": str(seed_data["depo_merkez"].id),
                "adet": "1",
                "mevcut_miktar": "22,500",
                "birim_maliyet": "200,00",
                "para_birimi": "USD",
                "durum": "Stokta",
            },
        )
        validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-P1",
                "urun_id": str(seed_data["urun_plaka"].id),
                "depo_id": str(seed_data["depo_merkez"].id),
                "adet": "15",
                "mevcut_miktar": "60,000",
                "birim_maliyet": "30,00",
                "para_birimi": "USD",
                "durum": "Stokta",
            },
        )
        validate_and_save_lot(
            stok_db,
            {
                "lot_no": "LOT-E1",
                "urun_id": str(seed_data["urun_ebatli"].id),
                "depo_id": str(seed_data["depo_fason"].id),
                "adet": "100",
                "mevcut_miktar": "18,000",
                "birim_maliyet": "500,00",
                "para_birimi": "TRY",
                "durum": "Fason Kesimde",
            },
        )

        summary = get_stock_summary(stok_db)
        assert summary["total_lots"] == 3
        assert summary["total_ton"] == Decimal("22.500")
        assert summary["total_m2"] == Decimal("78.000")
        assert summary["total_adet"] == 116
        assert summary["by_category"]["BLOK"]["ton"] == Decimal("22.500")
        assert summary["by_category"]["PLAKA"]["m2"] == Decimal("60.000")
        assert summary["by_category"]["EBATLI"]["m2"] == Decimal("18.000")
        # USD: (22.5 * 200 = 4500) + (60 * 30 = 1800) = 6300.00 USD
        assert summary["total_value_by_currency"]["USD"] == Decimal("6300.00")
        # TRY: 18 * 500 = 9000.00 TRY
        assert summary["total_value_by_currency"]["TRY"] == Decimal("9000.00")
        assert len(summary["by_depo"]) == 2
