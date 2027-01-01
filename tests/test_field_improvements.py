"""Saha iyileştirmeleri test paketi:
1. Türkçe BÜYÜK HARF normalizasyonu
2. Cari çoklu rol seçimi ve filtreleme
3. Dinamik Taş Cinsleri & Yüzey İşlemleri
4. Kategori bazlı BLOK/PLAKA/EBATLI akıllı stok ve çoklu grup atomik kayıt
5. TCMB XML ayrıştırıcı ve tatil/hafta sonu önbelleği
6. Kasa/Banka KMH otomatik tamamlama (available_funds & check_and_withdraw)
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from core.database import Base, seed_default_definitions
from core.models import DovizBosGunler, DovizKurlari, Firmalar, KasaBanka, TasCinsleri, YuzeyIslemleri
from core.registry import module_registry
from core.tcmb import TcmbFetchError, TcmbNotFoundError, parse_tcmb_xml, sync_tcmb_rates
from core.utils import normalize_form_uppercase, tr_upper
from modules import register_all_modules
from modules.master_data.services import (
    list_cariler,
    save_tas_cinsi,
    save_yuzey_islemi,
    toggle_tas_cinsi,
    validate_and_save_cari,
)
from modules.stok.models import FATURA_BEKLEYEN_DURUM, StokHareketleri, StokLotlari
from modules.stok.services import (
    create_structured_stock_entry,
    get_stock_summary,
    list_lotlar,
    list_uretici_tedarikci_cariler,
    validate_and_save_depo,
    validate_and_save_lot,
)

SAMPLE_TCMB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<Tarih_Date Tarih="02.01.2024" Date="01/02/2024" Bulten_No="2024/1">
    <Currency CrossOrder="0" Kod="USD" CurrencyCode="USD">
        <Unit>1</Unit>
        <ForexBuying>29.6852</ForexBuying>
        <ForexSelling>29.7387</ForexSelling>
    </Currency>
    <Currency CrossOrder="9" Kod="EUR" CurrencyCode="EUR">
        <Unit>1</Unit>
        <ForexBuying>32.6941</ForexBuying>
        <ForexSelling>32.7530</ForexSelling>
    </Currency>
</Tarih_Date>
"""


@pytest.fixture()
def db() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    SessionTesting = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionTesting()
    seed_default_definitions(session)
    session.add(
        Firmalar(
            kod="FRM-001",
            unvan="TEST MERMER A.Ş.",
            varsayilan_para_birimi="TRY",
            aktif=True,
        )
    )
    session.add(
        DovizKurlari(
            tarih=date.today(),
            usd_alis=Decimal("39.8000"),
            usd_satis=Decimal("40.0000"),
            eur_alis=Decimal("43.7800"),
            eur_satis=Decimal("44.0000"),
        )
    )
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class TestTurkishUppercaseStandard:
    def test_tr_upper_handles_turkish_characters(self) -> None:
        assert tr_upper("istanbul ışık şanlıurfa ğüöç") == "İSTANBUL IŞIK ŞANLIURFA ĞÜÖÇ"
        assert tr_upper("limri traverten cilalı") == "LİMRİ TRAVERTEN CİLALI"
        assert tr_upper(None) == ""

    def test_normalize_form_uppercase_excludes_email_and_password(self) -> None:
        data = normalize_form_uppercase(
            {
                "unvan": "ege mermer ticaret ltd.",
                "sehir": "izmir",
                "eposta": "Info@EgeMermer.com",
                "password": "SecretPassword123",
                "aktif": "on",
            }
        )
        assert data["unvan"] == "EGE MERMER TİCARET LTD."
        assert data["sehir"] == "İZMİR"
        assert data["eposta"] == "Info@EgeMermer.com"
        assert data["password"] == "SecretPassword123"
        assert data["aktif"] == "on"


class TestCariMultiRolesAndDynamicDefinitions:
    def test_cari_multi_role_save_and_filter(self, db: Session) -> None:
        cari, errs = validate_and_save_cari(
            db,
            {
                "cari_kodu": "cri-0001",
                "unvan": "kaklık ocak mermer a.ş.",
                "sehir": "denizli",
                "ulke": "türkiye",
                "para_birimi": "usd",
                "eposta": "satis@kaklik.com",
                "aktif": "on",
            },
            roles=["üretici", "tedarikçi"],
        )
        assert errs == [] and cari is not None
        assert cari.cari_kodu == "CRI-0001"
        assert cari.unvan == "KAKLIK OCAK MERMER A.Ş."
        assert cari.sehir == "DENİZLİ"
        assert cari.eposta == "satis@kaklik.com"
        assert cari.roller == ["ÜRETİCİ", "TEDARİKÇİ"]
        assert cari.has_role("ÜRETİCİ")
        assert cari.has_role("TEDARİKÇİ")
        assert not cari.has_role("MÜŞTERİ")

        # Rol bazlı filtreleme her iki rol için de eşleşmeli
        assert len(list_cariler(db, cari_tipi="ÜRETİCİ")) == 1
        assert len(list_cariler(db, cari_tipi="TEDARİKÇİ")) == 1
        assert len(list_cariler(db, cari_tipi="MÜŞTERİ")) == 0

        # Rol seçilmezse reddedilmeli
        bad_cari, bad_errs = validate_and_save_cari(
            db,
            {"cari_kodu": "CRI-0002", "unvan": "ROLSÜZ FİRMA", "para_birimi": "TRY", "ulke": "TÜRKİYE"},
            roles=[],
        )
        assert bad_cari is None
        assert any("rol" in e.lower() for e in bad_errs)

    def test_dynamic_tas_cinsleri_and_yuzey_islemleri(self, db: Session) -> None:
        # Başlangıç verileri seed edilmiş olmalı
        tas_names = {t.ad for t in db.scalars(select(TasCinsleri)).all()}
        yuzey_names = {y.ad for y in db.scalars(select(YuzeyIslemleri)).all()}
        assert {"TRAVERTEN", "BEJ MERMER", "LİMRİ", "ONİKS"}.issubset(tas_names)
        assert {"HAM", "HONLU", "CİLALI", "ESKİTME"}.issubset(yuzey_names)

        # Yeni dinamik kayıt büyük harfe çevrilerek eklenir
        yeni_tas, errs = save_tas_cinsi(db, {"ad": "diyabaz siyah"})
        assert errs == [] and yeni_tas is not None
        assert yeni_tas.ad == "DİYABAZ SİYAH"

        # Pasife alma ve tekrar aktif etme
        toggled, err = toggle_tas_cinsi(db, yeni_tas.id)
        assert err is None and toggled is not None and toggled.aktif is False

        # Yeni yüzey işlemi
        yeni_yuzey, y_errs = save_yuzey_islemi(db, {"ad": "kum + fırça"})
        assert y_errs == [] and yeni_yuzey is not None
        assert yeni_yuzey.ad == "KUM + FIRÇA"


class TestSmartStockEntryBlokPlakaEbatli:
    def test_blok_volume_and_entry(self, db: Session) -> None:
        # 300 × 200 × 165 / 1.000.000 = 9,900 m³
        assert StokLotlari.calculate_blok_volume_m3(
            Decimal("300"), Decimal("200"), Decimal("165")
        ) == Decimal("9.900")

        depo, _ = validate_and_save_depo(
            db, {"depo_kodu": "DEP-01", "depo_adi": "MERKEZ DEPO", "depo_tipi": "Merkez Depo", "aktif": "on"}
        )
        tas = db.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert depo is not None and tas is not None

        lots, errs = create_structured_stock_entry(
            db,
            {
                "kategori": "BLOK",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "mense": "denizli kaklık",
                "blok_no": "blk-2026-01",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "210,00",
                "para_birimi": "USD",
                "fiyatlandirma_birimi": "M3",
                "tonaj": "25,400",
                "boy_cm": "300",
                "yukseklik_cm": "200",
                "genislik_cm": "165",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "fatura_no": "gib-1001",
                "fatura_tarihi": "2026-12-10",
                "nakliye_dahil": "on",
                "kdv_dahil": "on",
                "notlar": "temiz blok",
            },
        )
        assert errs == [] and len(lots) == 1
        lot = lots[0]
        assert lot.kategori == "BLOK"
        assert lot.mense == "DENİZLİ KAKLIK"
        assert lot.blok_no == "BLK-2026-01"
        assert lot.hacim_m3 == Decimal("9.900")
        assert lot.mevcut_miktar == Decimal("9.900")
        assert lot.tonaj == Decimal("25.400")
        assert lot.nakliye_dahil is True and lot.kdv_dahil is True

    def test_plaka_multi_group_atomic_save_and_rollback(self, db: Session) -> None:
        # 300 × 200 × 20 / 10.000 = 120,000 m²
        assert StokLotlari.calculate_plaka_m2(
            Decimal("300"), Decimal("200"), 20
        ) == Decimal("120.000")

        depo, _ = validate_and_save_depo(
            db, {"depo_kodu": "DEP-01", "depo_adi": "MERKEZ DEPO", "depo_tipi": "Merkez Depo", "aktif": "on"}
        )
        tas = db.scalar(select(TasCinsleri).where(TasCinsleri.ad == "BEJ MERMER"))
        yuzey = db.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "CİLALI"))
        assert depo is not None and tas is not None and yuzey is not None

        # İkinci satır hatalı (adet=0) -> atomik olarak HİÇBİR satır kaydedilmemeli
        bad_lots, bad_errs = create_structured_stock_entry(
            db,
            {
                "kategori": "PLAKA",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "yuzey_islemi_id": str(yuzey.id),
                "blok_no": "BLK-55",
                "kaynak": "ÜRETİM",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "35,00",
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
            },
            groups=[
                {"boy_cm": "300", "yukseklik_cm": "200", "kalinlik_cm": "2", "adet": "20", "plaka_baslangic_no": "P-01"},
                {"boy_cm": "280", "yukseklik_cm": "180", "kalinlik_cm": "2", "adet": "0", "plaka_baslangic_no": "P-21"},
            ],
        )
        assert bad_lots == [] and len(bad_errs) > 0
        assert db.scalars(select(StokLotlari)).all() == []

        # İki geçerli grup (20 + 10 = 30 tekil plaka) -> tek transaction'da 30 tekil plaka ve 30 hareket
        lots, errs = create_structured_stock_entry(
            db,
            {
                "kategori": "PLAKA",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "yuzey_islemi_id": str(yuzey.id),
                "blok_no": "BLK-55",
                "kaynak": "ÜRETİM",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "35,00",
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
            },
            groups=[
                {"boy_cm": "300", "yukseklik_cm": "200", "kalinlik_cm": "2", "adet": "20", "plaka_baslangic_no": "p-01"},
                {"boy_cm": "250", "yukseklik_cm": "160", "kalinlik_cm": "3", "adet": "10", "plaka_baslangic_no": "p-21"},
            ],
        )
        assert errs == [] and len(lots) == 30
        assert all(lot.adet == 1 for lot in lots)
        assert lots[0].lot_no == "BLK-55-01"
        assert lots[0].mevcut_miktar == Decimal("6.000")
        assert lots[-1].lot_no == "BLK-55-30"
        assert lots[-1].mevcut_miktar == Decimal("4.000")
        assert sum(lot.mevcut_miktar for lot in lots) == Decimal("160.000")
        moves = db.scalars(select(StokHareketleri)).all()
        assert len(moves) == 30
        assert all(m.hareket_tipi == "Üretim Girişi" for m in moves)

    def test_ebatli_multi_kasa_save(self, db: Session) -> None:
        depo, _ = validate_and_save_depo(
            db, {"depo_kodu": "DEP-01", "depo_adi": "MERKEZ DEPO", "depo_tipi": "Merkez Depo", "aktif": "on"}
        )
        tas = db.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        yuzey = db.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "HONLU"))
        assert depo is not None and tas is not None and yuzey is not None

        lots, errs = create_structured_stock_entry(
            db,
            {
                "kategori": "EBATLI",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "yuzey_islemi_id": str(yuzey.id),
                "kasa_no": "ks-01",
                "kaynak": "SATIN ALMA",
                "alis_tipi": "İHRAÇ KAYITLI",
                "alis_fiyati": "22,50",
                "para_birimi": "EUR",
                "fatura_durumu": "FATURASIZ - MAL GELDİ, FATURA BEKLENİYOR",
            },
            groups=[
                # 60 × 30 × 50 × 4 / 10.000 = 36,000 m²
                {"boy_cm": "60", "yukseklik_cm": "30", "kalinlik_cm": "2", "kasa_adedi": "4", "kasa_ici_adet": "50"},
                # 60 × 60 × 25 × 2 / 10.000 = 18,000 m²
                {"boy_cm": "60", "yukseklik_cm": "60", "kalinlik_cm": "2", "kasa_adedi": "2", "kasa_ici_adet": "25"},
            ],
        )
        assert errs == [] and len(lots) == 2
        assert lots[0].mevcut_miktar == Decimal("36.000")
        assert lots[0].kasa_adedi == 4 and lots[0].kasa_ici_adet == 50 and lots[0].adet == 200
        assert lots[1].mevcut_miktar == Decimal("18.000")
        assert lots[0].kasa_no == "KS-01"


class TestTcmbSyncAndHolidayCache:
    def test_parse_tcmb_xml_returns_4_decimal_decimals(self) -> None:
        parsed = parse_tcmb_xml(SAMPLE_TCMB_XML)
        assert parsed["tarih"] == date(2024, 1, 2)
        assert parsed["usd_alis"] == Decimal("29.6852")
        assert parsed["usd_satis"] == Decimal("29.7387")
        assert parsed["eur_alis"] == Decimal("32.6941")
        assert parsed["eur_satis"] == Decimal("32.7530")

    def test_sync_caches_holidays_and_weekends_and_skips_on_rerun(self, db: Session) -> None:
        calls: list[str] = []

        def fake_fetcher(url: str) -> bytes:
            calls.append(url)
            if url.endswith("01012024.xml"):
                raise TcmbNotFoundError("1 Ocak Resmi Tatil")
            if url.endswith("02012024.xml"):
                return SAMPLE_TCMB_XML
            if url.endswith("03012024.xml"):
                raise TcmbFetchError("Geçici zaman aşımı")
            raise TcmbNotFoundError("Yok")

        # 30.12.2023 (Cmt), 31.12.2023 (Paz), 01.01.2024 (Tatil 404), 02.01.2024 (OK), 03.01.2024 (Hata)
        res1 = sync_tcmb_rates(
            db,
            start_date=date(2023, 12, 30),
            end_date=date(2024, 1, 3),
            fetcher=fake_fetcher,
            max_workers=2,
            use_today_ceiling=False,
        )
        assert res1["cached_weekends"] == 2
        assert res1["cached_holidays"] == 1
        assert res1["added_business_days"] == 1
        assert res1["failed_days"] == 1

        # Hafta sonu günleri için HTTP isteği atılmamış olmalı
        assert not any("30122023" in u or "31122023" in u for u in calls)
        assert db.scalar(select(DovizKurlari).where(DovizKurlari.tarih == date(2024, 1, 2))) is not None
        assert db.scalar(select(DovizBosGunler).where(DovizBosGunler.tarih == date(2024, 1, 1))) is not None
        # Ağ hatası alan 03.01.2024 tatil önbelleğine yazılmamalı!
        assert db.scalar(select(DovizBosGunler).where(DovizBosGunler.tarih == date(2024, 1, 3))) is None

        # İkinci çalışmada yalnızca başarısız olan 03.01.2024 tekrar denenmeli
        calls.clear()
        res2 = sync_tcmb_rates(
            db,
            start_date=date(2023, 12, 30),
            end_date=date(2024, 1, 3),
            fetcher=lambda url: (calls.append(url), SAMPLE_TCMB_XML)[1],
            max_workers=2,
            use_today_ceiling=False,
        )
        assert len(calls) == 1 and calls[0].endswith("03012024.xml")
        assert res2["added_business_days"] == 1
        assert res2["skipped_existing"] == 4


class TestKasaBankaAutoKmhWithdrawal:
    def test_banka_check_and_withdraw_auto_uses_kmh(self) -> None:
        banka = KasaBanka(
            hesap_kodu="BNK-0001",
            hesap_adi="GARANTİ TRY",
            hesap_tipi="Banka",
            para_birimi="TRY",
            guncel_bakiye=Decimal("10000.00"),
            kmh_limiti=Decimal("50000.00"),
        )
        assert banka.available_funds() == Decimal("60000.00")

        # 35.000 TRY tediye: 10.000 nakit + 25.000 KMH otomatik tamamlama
        receipt = banka.check_and_withdraw(Decimal("35000.00"))
        assert receipt["nakit_kullanilan"] == Decimal("10000.00")
        assert receipt["kmh_kullanilan"] == Decimal("25000.00")
        assert receipt["yeni_bakiye"] == Decimal("-25000.00")
        assert receipt["kalan_kullanilabilir"] == Decimal("25000.00")

        # 25.000,01 TRY daha çekmek istenirse reddedilir, bakiye bozulmaz
        with pytest.raises(ValueError, match="Yetersiz bakiye/limit"):
            banka.check_and_withdraw(Decimal("25000.01"))
        assert banka.guncel_bakiye == Decimal("-25000.00")

    def test_kasa_check_and_withdraw_never_uses_kmh(self) -> None:
        kasa = KasaBanka(
            hesap_kodu="KSA-0001",
            hesap_adi="MERKEZ TRY KASASI",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("5000.00"),
            kmh_limiti=Decimal("0.00"),
        )
        receipt = kasa.check_and_withdraw(Decimal("3000.00"))
        assert receipt["nakit_kullanilan"] == Decimal("3000.00")
        assert receipt["kmh_kullanilan"] == Decimal("0.00")
        assert kasa.guncel_bakiye == Decimal("2000.00")

        with pytest.raises(ValueError, match="Yetersiz bakiye/limit"):
            kasa.check_and_withdraw(Decimal("2000.01"))
        assert kasa.guncel_bakiye == Decimal("2000.00")


class TestSecondFieldReviewRefinements:
    def test_launchpad_and_nav_visibility_rules(self) -> None:
        register_all_modules()
        launchpad_keys = {
            t.key for g in module_registry.get_groups(for_launchpad=True) for t in g["tiles"]
        }
        nav_keys = {
            t.key for g in module_registry.get_groups(for_nav=True) for t in g["tiles"]
        }

        # Ürün Kartları ne Launchpad'de ne de menüde yer almalı
        assert "urunler" not in launchpad_keys
        assert "urunler" not in nav_keys

        # Taş Cinsleri, Yüzey İşlemleri ve TCMB Döviz Kurları hem sol üst menüde hem Launchpad'de yer almalı
        assert {"tas-cinsleri", "yuzey-islemleri", "doviz-kurlari"}.issubset(launchpad_keys)
        assert {"tas-cinsleri", "yuzey-islemleri", "doviz-kurlari"}.issubset(nav_keys)

        # Kaldırılan 3 kart (Excel Toplu Stok İçe Aktar, Yeni Kesim Emri, Merkezi Tanımlamalar) menü/launchpad kartlarında yer almamalı
        assert "excel-import" not in launchpad_keys
        assert "yeni_kesim_emri" not in launchpad_keys
        assert "tanimlamalar" not in launchpad_keys

        # Kalan ana kartlar kayıtlı olmalı
        assert {
            "cariler",
            "kasa-banka",
            "lotlar",
            "maliyetler",
            "hareketler",
            "depolar",
            "uretim_emirleri",
        }.issubset(launchpad_keys)

    def test_stok_only_lists_and_accepts_uretici_or_tedarikci_cariler(self, db: Session) -> None:
        c_musteri, _ = validate_and_save_cari(
            db,
            {"cari_kodu": "CRI-M1", "unvan": "SADECE MÜŞTERİ LTD", "ulke": "TÜRKİYE", "para_birimi": "TRY", "aktif": "on"},
            roles=["MÜŞTERİ"],
        )
        c_diger, _ = validate_and_save_cari(
            db,
            {"cari_kodu": "CRI-D1", "unvan": "NAKLİYE DİĞER LTD", "ulke": "TÜRKİYE", "para_birimi": "TRY", "aktif": "on"},
            roles=["DİĞER"],
        )
        c_uretici, _ = validate_and_save_cari(
            db,
            {"cari_kodu": "CRI-U1", "unvan": "OCAK ÜRETİCİ AŞ", "ulke": "TÜRKİYE", "para_birimi": "USD", "aktif": "on"},
            roles=["ÜRETİCİ"],
        )
        c_tedarikci, _ = validate_and_save_cari(
            db,
            {"cari_kodu": "CRI-T1", "unvan": "KARMA TEDARİKÇİ AŞ", "ulke": "TÜRKİYE", "para_birimi": "EUR", "aktif": "on"},
            roles=["MÜŞTERİ", "TEDARİKÇİ"],
        )
        c_pasif, _ = validate_and_save_cari(
            db,
            {"cari_kodu": "CRI-P1", "unvan": "PASİF ÜRETİCİ AŞ", "ulke": "TÜRKİYE", "para_birimi": "TRY"},
            roles=["ÜRETİCİ"],
        )
        assert all([c_musteri, c_diger, c_uretici, c_tedarikci, c_pasif])

        eligible = list_uretici_tedarikci_cariler(db)
        eligible_codes = [c.cari_kodu for c in eligible]
        assert eligible_codes == ["CRI-U1", "CRI-T1"]
        assert "CRI-M1" not in eligible_codes
        assert "CRI-D1" not in eligible_codes
        assert "CRI-P1" not in eligible_codes

        # Sunucu tarafı doğrulama: MÜŞTERİ rolündeki cari üretici olarak kabul edilmemeli
        depo, _ = validate_and_save_depo(
            db, {"depo_kodu": "DEP-01", "depo_adi": "MERKEZ", "depo_tipi": "Merkez Depo", "aktif": "on"}
        )
        tas = db.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert depo is not None and tas is not None and c_musteri is not None

        lots, errs = create_structured_stock_entry(
            db,
            {
                "kategori": "BLOK",
                "depo_id": str(depo.id),
                "uretici_id": str(c_musteri.id),
                "tas_cinsi_id": str(tas.id),
                "tonaj": "20,000",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "para_birimi": "TRY",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
            },
        )
        assert lots == []
        assert any("ÜRETİCİ veya TEDARİKÇİ" in e for e in errs)

    def test_fatura_bekliyor_filter_and_lot_edit_invoice_completion(self, db: Session) -> None:
        depo, _ = validate_and_save_depo(
            db, {"depo_kodu": "DEP-01", "depo_adi": "MERKEZ", "depo_tipi": "Merkez Depo", "aktif": "on"}
        )
        tas = db.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert depo is not None and tas is not None

        lots, errs = create_structured_stock_entry(
            db,
            {
                "kategori": "BLOK",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "blok_no": "BLK-F1",
                "tonaj": "18,500",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "150,00",
                "para_birimi": "USD",
                "fatura_durumu": FATURA_BEKLEYEN_DURUM,
            },
        )
        assert errs == [] and len(lots) == 1
        lot = lots[0]
        assert lot.fatura_bekliyor is True
        assert lot.fatura_islendi is False

        # Liste filtresi ve özet sayacı faturasız lotu yakalamalı
        bekleyenler = list_lotlar(db, fatura_durumu="fatura_bekliyor")
        assert len(bekleyenler) == 1 and bekleyenler[0].id == lot.id
        summary = get_stock_summary(db)
        assert summary["fatura_bekleyen_count"] == 1

        # Lot düzenleme ekranıyla sonradan fatura bilgisi tamamlama + fatura_islendi işaretleme
        updated, u_errs = validate_and_save_lot(
            db,
            {
                "lot_no": lot.lot_no,
                "urun_id": str(lot.urun_id),
                "depo_id": str(depo.id),
                "mevcut_miktar": "18,500",
                "birim_maliyet": "150,00",
                "para_birimi": "USD",
                "durum": "Stokta",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "fatura_no": "gib2026000099",
                "fatura_tarihi": "2026-12-12",
                "fatura_islendi": "on",
            },
            instance=lot,
        )
        assert u_errs == [] and updated is not None
        assert updated.fatura_bekliyor is False
        assert updated.fatura_no == "GIB2026000099"
        assert updated.fatura_tarihi == date(2026, 12, 12)
        assert updated.fatura_islendi is True
        assert list_lotlar(db, fatura_durumu="fatura_bekliyor") == []

    def test_empty_price_and_balance_fields_default_to_zero_decimal(self, db: Session) -> None:
        from modules.master_data.services import validate_and_save_kasabanka

        # Kasa/Banka boş bakiye ve KMH ile kaydedildiğinde 0.00 Decimal olmalı
        hesap, k_errs = validate_and_save_kasabanka(
            db,
            {
                "hesap_kodu": "BNK-0099",
                "hesap_adi": "BOŞ AÇILIŞ BANKASI",
                "hesap_tipi": "Banka",
                "para_birimi": "TRY",
                "guncel_bakiye": "",
                "kmh_limiti": "",
                "aktif": "on",
            },
        )
        assert k_errs == [] and hesap is not None
        assert hesap.guncel_bakiye == Decimal("0.00")
        assert hesap.kmh_limiti == Decimal("0.00")

        # Yeni Stok Girişi boş alış fiyatı ile kaydedildiğinde 0.00 Decimal olmalı
        depo, _ = validate_and_save_depo(
            db, {"depo_kodu": "DEP-01", "depo_adi": "MERKEZ", "depo_tipi": "Merkez Depo", "aktif": "on"}
        )
        tas = db.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert depo is not None and tas is not None

        lots, s_errs = create_structured_stock_entry(
            db,
            {
                "kategori": "BLOK",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "tonaj": "20,000",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "",
                "para_birimi": "TRY",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
            },
        )
        assert s_errs == [] and len(lots) == 1
        assert lots[0].birim_maliyet == Decimal("0.00")
