"""Muhasebesel bütünlük, Kasa/Banka KMH limitleri, kur hassasiyeti ve mimari izolasyon testleri."""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Numeric, create_engine
from sqlalchemy.orm import Session, sessionmaker

from core.accounting import (
    convert_payment_amount_to_invoice_currency,
    get_invoice_paid_amount,
    get_invoices_paid_map,
)
from core.database import Base
from core.models import Cariler, DovizKurlari, Firmalar, KasaBanka
from core.utils import generate_next_code
from modules.fatura.models import Faturalar
from modules.finans.services import record_cari_payment
from modules.master_data.services import validate_and_save_doviz, validate_and_save_kasabanka

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def memory_db() -> Session:
    """PostgreSQL bağımsız hızlı birim testler için bellek içi SQLite oturumu."""
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    SessionTesting = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionTesting()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class TestSchemaPrecision:
    def test_kasabanka_columns_are_numeric_15_2(self) -> None:
        for col_name in ("guncel_bakiye", "kmh_limiti"):
            col = KasaBanka.__table__.columns[col_name]
            assert isinstance(col.type, Numeric)
            assert col.type.precision == 15
            assert col.type.scale == 2

    def test_doviz_kurlari_columns_are_numeric_12_4(self) -> None:
        for col_name in ("usd_alis", "usd_satis", "eur_alis", "eur_satis"):
            col = DovizKurlari.__table__.columns[col_name]
            assert isinstance(col.type, Numeric)
            assert col.type.precision == 12
            assert col.type.scale == 4


class TestKasaBankaAccountingRules:
    def test_kasa_cannot_go_below_zero_on_validation(self) -> None:
        kasa = KasaBanka(
            hesap_kodu="KSA-0001",
            hesap_adi="Merkez TRY Kasası",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("-0.01"),
            kmh_limiti=Decimal("0.00"),
        )
        with pytest.raises(ValueError, match="sıfırın altına düşemez"):
            kasa.validate_balance_constraints()

    def test_kasa_cannot_have_kmh_limit(self) -> None:
        kasa = KasaBanka(
            hesap_kodu="KSA-0002",
            hesap_adi="USD Kasası",
            hesap_tipi="Kasa",
            para_birimi="USD",
            guncel_bakiye=Decimal("1000.00"),
            kmh_limiti=Decimal("500.00"),
        )
        with pytest.raises(ValueError, match="KMH limiti tanımlanamaz"):
            kasa.validate_balance_constraints()

    def test_kasa_apply_balance_change_rejects_overdraft_atomically(self) -> None:
        kasa = KasaBanka(
            hesap_kodu="KSA-0003",
            hesap_adi="Merkez Kasa",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("500.00"),
            kmh_limiti=Decimal("0.00"),
        )
        with pytest.raises(ValueError, match="sıfırın altına düşemez"):
            kasa.apply_balance_change(Decimal("-500.01"))
        # Kural ihlalinde mevcut bakiye bozulmamış olmalı
        assert kasa.guncel_bakiye == Decimal("500.00")

        # Tam 500,00 çekim sıfırda kalır ve izin verilir
        assert kasa.apply_balance_change(Decimal("-500.00")) == Decimal("0.00")
        assert kasa.kullanilabilir_limit == Decimal("0.00")

    def test_banka_allows_negative_balance_within_kmh_limit(self) -> None:
        banka = KasaBanka(
            hesap_kodu="BNK-0001",
            hesap_adi="Ticari TRY Bankası",
            hesap_tipi="Banka",
            para_birimi="TRY",
            guncel_bakiye=Decimal("10000.00"),
            kmh_limiti=Decimal("50000.00"),
        )
        banka.validate_balance_constraints()
        assert banka.kullanilabilir_limit == Decimal("60000.00")

        # 35.000 TRY ödeme -> bakiye -25.000 TRY (KMH limiti dahilinde)
        new_bal = banka.apply_balance_change(Decimal("-35000.00"))
        assert new_bal == Decimal("-25000.00")
        assert banka.kullanilabilir_limit == Decimal("25000.00")

        # Tam limite kadar (-25.000 TRY daha) izin verilir
        new_bal = banka.apply_balance_change(Decimal("-25000.00"))
        assert new_bal == Decimal("-50000.00")
        assert banka.kullanilabilir_limit == Decimal("0.00")

        # 0,01 TRY dahi KMH limitini aşarsa reddedilir ve bakiye değişmez
        with pytest.raises(ValueError, match="KMH limitini"):
            banka.apply_balance_change(Decimal("-0.01"))
        assert banka.guncel_bakiye == Decimal("-50000.00")

    def test_float_inputs_are_strictly_rejected(self) -> None:
        banka = KasaBanka(
            hesap_kodu="BNK-0002",
            hesap_adi="EUR Hesabı",
            hesap_tipi="Banka",
            para_birimi="EUR",
            guncel_bakiye=Decimal("100.00"),
            kmh_limiti=Decimal("0.00"),
        )
        with pytest.raises(TypeError, match="Decimal"):
            banka.apply_balance_change(10.5)  # type: ignore[arg-type]

        with pytest.raises(TypeError, match="Decimal"):
            KasaBanka.validate_balance_values(
                hesap_tipi="Kasa",
                guncel_bakiye=100.0,  # type: ignore[arg-type]
            )

    def test_service_blocks_invalid_kasa_and_banka_balances(self, memory_db: Session) -> None:
        firma = Firmalar(kod="FRM-001", unvan="TEST FİRMA A.Ş.", aktif=True)
        memory_db.add(firma)
        memory_db.flush()

        # Negatif Kasa reddedilmeli
        hesap, errors = validate_and_save_kasabanka(
            memory_db,
            {
                "hesap_kodu": "KSA-0001",
                "hesap_adi": "Hatalı Kasa",
                "hesap_tipi": "Kasa",
                "para_birimi": "TRY",
                "guncel_bakiye": "-100,00",
                "aktif": "on",
            },
            firma_id=firma.id,
        )
        assert hesap is None
        assert any("sıfırın altına düşemez" in err for err in errors)

        # KMH limitini aşan Banka reddedilmeli
        hesap, errors = validate_and_save_kasabanka(
            memory_db,
            {
                "hesap_kodu": "BNK-0001",
                "hesap_adi": "Aşımlı Banka",
                "hesap_tipi": "Banka",
                "para_birimi": "TRY",
                "guncel_bakiye": "-60.000,00",
                "kmh_limiti": "50.000,00",
                "aktif": "on",
            },
            firma_id=firma.id,
        )
        assert hesap is None
        assert any("KMH limitini" in err for err in errors)

        # KMH limiti dahilindeki Banka başarıyla kaydedilmeli
        hesap, errors = validate_and_save_kasabanka(
            memory_db,
            {
                "hesap_kodu": "BNK-0001",
                "hesap_adi": "Geçerli Banka",
                "hesap_tipi": "Banka",
                "para_birimi": "TRY",
                "guncel_bakiye": "-40.000,50",
                "kmh_limiti": "50.000,00",
                "aktif": "on",
            },
            firma_id=firma.id,
        )
        assert errors == []
        assert hesap is not None
        assert hesap.guncel_bakiye == Decimal("-40000.50")
        assert hesap.kullanilabilir_limit == Decimal("9999.50")


class TestExchangeRatePrecision:
    def test_doviz_validate_rates_precision_and_type(self) -> None:
        kur = DovizKurlari(
            tarih=date(2026, 12, 12),
            usd_alis=Decimal("38.45124"),
            usd_satis=Decimal("38.52345"),
            eur_alis=Decimal("41.1000"),
            eur_satis=Decimal("41.25555"),
        )
        kur.validate_rates()
        assert kur.usd_alis == Decimal("38.4512")
        assert kur.usd_satis == Decimal("38.5235")
        assert kur.eur_satis == Decimal("41.2556")

        kur_float = DovizKurlari(
            tarih=date(2026, 12, 13),
            usd_alis=38.45,  # type: ignore[arg-type]
            usd_satis=Decimal("38.5000"),
            eur_alis=Decimal("41.1000"),
            eur_satis=Decimal("41.2000"),
        )
        with pytest.raises(TypeError, match="Decimal"):
            kur_float.validate_rates()

    def test_doviz_service_saves_4_decimals_and_blocks_duplicate_date(
        self, memory_db: Session
    ) -> None:
        kur, errors = validate_and_save_doviz(
            memory_db,
            {
                "tarih": "2026-12-12",
                "usd_alis": "38,4512",
                "usd_satis": "38,5235",
                "eur_alis": "41,1205",
                "eur_satis": "41,2480",
            },
        )
        assert errors == []
        assert kur is not None
        assert kur.usd_alis == Decimal("38.4512")
        assert kur.eur_satis == Decimal("41.2480")

        # Aynı tarihle ikinci kur girişi engellenmeli
        kur_dup, dup_errors = validate_and_save_doviz(
            memory_db,
            {
                "tarih": "2026-12-12",
                "usd_alis": "39,0000",
                "usd_satis": "39,1000",
                "eur_alis": "42,0000",
                "eur_satis": "42,1000",
            },
        )
        assert kur_dup is None
        assert any("zaten mevcut" in err for err in dup_errors)


class TestCodeGeneratorAndArchitecture:
    def test_generate_next_code_sequence(self, memory_db: Session) -> None:
        firma = Firmalar(kod="FRM-001", unvan="TEST FİRMA A.Ş.", aktif=True)
        memory_db.add(firma)
        memory_db.flush()

        assert (
            generate_next_code(memory_db, Cariler, "cari_kodu", "CRI", firma_id=firma.id)
            == "CRI-0001"
        )
        memory_db.add(
            Cariler(
                firma_id=firma.id,
                cari_kodu="CRI-0001",
                unvan="İlk Cari",
                cari_tipi="Müşteri",
                ulke="Türkiye",
                para_birimi="TRY",
                aktif=True,
            )
        )
        memory_db.commit()
        assert (
            generate_next_code(memory_db, Cariler, "cari_kodu", "CRI", firma_id=firma.id)
            == "CRI-0002"
        )

    def test_architecture_isolation_no_core_to_modules_or_cross_module_imports(self) -> None:
        """03-code-audit-architecture.md: core -> modules ve cross-module import yasağı."""
        # 1. core/ hiçbir zaman modules/ altından import yapamaz
        for py_file in (PROJECT_ROOT / "core").rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith("modules"), (
                        f"Mimari ihlali: {py_file} -> {node.module}"
                    )
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith("modules"), (
                            f"Mimari ihlali: {py_file} -> {alias.name}"
                        )

        # 2. modules/<A> başka bir modules/<B> modülünden import yapamaz
        modules_dir = PROJECT_ROOT / "modules"
        for submod_dir in modules_dir.iterdir():
            if not submod_dir.is_dir() or submod_dir.name.startswith("__"):
                continue
            own_prefix = f"modules.{submod_dir.name}"
            for py_file in submod_dir.rglob("*.py"):
                tree = ast.parse(py_file.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module:
                        if node.module.startswith("modules."):
                            assert node.module.startswith(own_prefix), (
                                f"Cross-module import ihlali: {py_file} -> {node.module}"
                            )


class TestCrossCurrencyInvoiceSettlement:
    def test_convert_helper_requires_valid_positive_rate(self) -> None:
        # Aynı para birimi doğrudan döner
        assert (
            convert_payment_amount_to_invoice_currency(Decimal("5000.00"), "USD", "USD")
            == Decimal("5000.00")
        )
        # EUR -> TRY -> USD çevrimi
        assert (
            convert_payment_amount_to_invoice_currency(
                Decimal("2000.00"),
                "EUR",
                "USD",
                payment_kur=Decimal("39.6000"),
                fatura_kur=Decimal("36.0000"),
            )
            == Decimal("2200.00")
        )
        # Kur eksik veya 0 ise sessizce 0/1.0000 kullanılmaz
        with pytest.raises(ValueError):
            convert_payment_amount_to_invoice_currency(
                Decimal("2000.00"), "EUR", "USD", payment_kur=None, fatura_kur=Decimal("36.0000")
            )
        with pytest.raises(ValueError):
            convert_payment_amount_to_invoice_currency(
                Decimal("1000.00"), "TRY", "USD", fatura_kur=Decimal("0.0000")
            )

    def test_cross_currency_payments_close_usd_invoice_and_block_overpayment(
        self, memory_db: Session
    ) -> None:
        firma = Firmalar(kod="FRM-CC", unvan="ÇAPRAZ DÖVİZ TEST A.Ş.", aktif=True)
        memory_db.add(firma)
        memory_db.flush()

        cari = Cariler(
            firma_id=firma.id,
            cari_kodu="CRI-CC1",
            unvan="MÜŞTERİ LTD.",
            cari_tipi="Müşteri",
            ulke="Türkiye",
            para_birimi="USD",
            aktif=True,
        )
        kasa_usd = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-USD",
            hesap_adi="USD Banka",
            hesap_tipi="Banka",
            para_birimi="USD",
            guncel_bakiye=Decimal("0.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        kasa_eur = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-EUR",
            hesap_adi="EUR Banka",
            hesap_tipi="Banka",
            para_birimi="EUR",
            guncel_bakiye=Decimal("0.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        kasa_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-TRY",
            hesap_adi="TRY Banka",
            hesap_tipi="Banka",
            para_birimi="TRY",
            guncel_bakiye=Decimal("0.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        kur = DovizKurlari(
            tarih=date(2026, 12, 12),
            usd_alis=Decimal("35.9000"),
            usd_satis=Decimal("36.0000"),
            eur_alis=Decimal("39.5000"),
            eur_satis=Decimal("39.6000"),
        )
        memory_db.add_all([cari, kasa_usd, kasa_eur, kasa_try, kur])
        memory_db.flush()

        fatura = Faturalar(
            firma_id=firma.id,
            fatura_no="FTR-CC-001",
            cari_id=cari.id,
            fatura_tarihi=date(2026, 12, 12),
            para_birimi="USD",
            kur=Decimal("36.0000"),
            ara_toplam=Decimal("10000.00"),
            kdv_orani=Decimal("0.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("10000.00"),
            durum="ONAYLANDI",
        )
        memory_db.add(fatura)
        memory_db.commit()

        # 1) 5.000 USD tahsilat
        kb1, err1 = record_cari_payment(
            memory_db,
            {
                "islem_turu": "TAHSILAT",
                "cari_id": str(cari.id),
                "kasa_banka_id": str(kasa_usd.id),
                "fatura_id": str(fatura.id),
                "tarih": "2026-12-12",
                "tutar": "5000,00",
                "cari_para_birimi": "USD",
            },
            firma_id=firma.id,
        )
        assert err1 == []
        assert kb1 is not None

        # 2) 2.000 EUR tahsilat (EUR/TRY=39,6000 -> 79.200 TRY / 36,0000 = 2.200,00 USD)
        kb2, err2 = record_cari_payment(
            memory_db,
            {
                "islem_turu": "TAHSILAT",
                "cari_id": str(cari.id),
                "kasa_banka_id": str(kasa_eur.id),
                "fatura_id": str(fatura.id),
                "tarih": "2026-12-12",
                "tutar": "2000,00",
                "cari_para_birimi": "EUR",
            },
            firma_id=firma.id,
        )
        assert err2 == []
        assert kb2 is not None
        assert get_invoice_paid_amount(memory_db, fatura.id) == Decimal("7200.00")

        # 3) Kalan 2.800 USD -> 100.800 TRY ödeme; önce fazla ödeme (100.801 TRY) engellenmeli
        kb_over, err_over = record_cari_payment(
            memory_db,
            {
                "islem_turu": "TAHSILAT",
                "cari_id": str(cari.id),
                "kasa_banka_id": str(kasa_try.id),
                "fatura_id": str(fatura.id),
                "tarih": "2026-12-12",
                "tutar": "100801,00",
                "cari_para_birimi": "TRY",
            },
            firma_id=firma.id,
        )
        assert kb_over is None
        assert any("kalan bakiyesini" in e for e in err_over)

        # Tam kalan 100.800 TRY ile fatura kapanmalı (toplam = 10.000,00 USD)
        kb3, err3 = record_cari_payment(
            memory_db,
            {
                "islem_turu": "TAHSILAT",
                "cari_id": str(cari.id),
                "kasa_banka_id": str(kasa_try.id),
                "fatura_id": str(fatura.id),
                "tarih": "2026-12-12",
                "tutar": "100800,00",
                "cari_para_birimi": "TRY",
            },
            firma_id=firma.id,
        )
        assert err3 == []
        assert kb3 is not None
        assert get_invoice_paid_amount(memory_db, fatura.id) == Decimal("10000.00")
        assert get_invoices_paid_map(memory_db, [fatura.id]) == {fatura.id: Decimal("10000.00")}
