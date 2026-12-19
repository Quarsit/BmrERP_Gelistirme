"""Stok Detay, Giydirilmiş Maliyet (Landed Cost), Kaynak Zinciri ve Yaşam Döngüsü Geçmişi testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Numeric, create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import (
    Base,
    seed_default_company_and_admin,
    seed_default_definitions,
    seed_initial_stok_maliyet_kalemleri,
)
from core.models import (
    CariFirmaBakiyeleri,
    CariHareketleri,
    Cariler,
    Depolar,
    DovizKurlari,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.siparis.services import validate_and_save_siparis
from modules.stok.models import StokLotlari, StokMaliyetKalemleri
from modules.stok.services import (
    calculate_lot_landed_cost,
    create_bulk_stock_movements,
    create_structured_stock_entry,
    delete_stok_maliyet_kalemi,
)


@pytest.fixture()
def landed_env(monkeypatch):
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=test_engine)
    TestSession = sessionmaker(
        bind=test_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(core_db, "engine", test_engine)
    monkeypatch.setattr(core_db, "SessionLocal", TestSession)

    with TestSession() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)

        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        tas_trv = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        yuzey_cilali = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "CİLALI"))
        assert firma and admin and tas_trv and yuzey_cilali

        # TCMB kurları: USD=40.0000, EUR=44.0000 -> EUR/USD = 1.1000
        kur = DovizKurlari(
            tarih=date(2026, 12, 10),
            usd_alis=Decimal("39.8000"),
            usd_satis=Decimal("40.0000"),
            eur_alis=Decimal("43.7800"),
            eur_satis=Decimal("44.0000"),
        )
        s.add(kur)

        depo_merkez = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-01",
            depo_adi="MERKEZ FABRİKA DEPOSU",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        depo_liman = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-02",
            depo_adi="İZMİR LİMAN SAHASI",
            depo_tipi="Liman/Serbest Bölge",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="CRI-OCAK1",
            unvan="ARNAVUTLUK MERMER OCAK LTD.",
            cari_tipi="ÜRETİCİ,TEDARİKÇİ",
            ulke="ARNAVUTLUK",
            para_birimi="USD",
            aktif=True,
        )
        musteri = Cariler(
            cari_kodu="CRI-MUS1",
            unvan="GLOBAL STONE IMPORTS INC.",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            para_birimi="USD",
            aktif=True,
        )
        nakliyeci = Cariler(
            cari_kodu="CRI-NAK1",
            unvan="EGE MERMER NAKLİYAT A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([depo_merkez, depo_liman, tedarikci, musteri, nakliyeci])
        s.commit()

        # 20,000 ton BLOK @ $150,00 / ton = $3.000,00 USD
        blok_lots, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "depo_id": str(depo_merkez.id),
                "tedarikci_id": str(tedarikci.id),
                "tas_cinsi_id": str(tas_trv.id),
                "blok_no": "MLS-BLK-01",
                "mense": "ARNAVUTLUK",
                "fiyatlandirma_birimi": "TON",
                "tonaj": "20,000",
                "boy_cm": "280",
                "yukseklik_cm": "180",
                "genislik_cm": "150",
                "birim_agirlik": "2,70",
                "alis_fiyati": "150,00",
                "para_birimi": "USD",
                "alis_tipi": "İTHALAT",
                "fatura_no": "ALB20260905",
                "fatura_tarihi": "2026-12-10",
                "giris_tarihi": "2026-12-10",
            },
            firma_id=firma.id,
        )
        assert errs == [] and len(blok_lots) == 1
        blok = blok_lots[0]

        # Kesimden türeyen 1 örnek plaka (kaynak_lot_id = blok.id)
        plaka_lots, p_errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "depo_id": str(depo_merkez.id),
                "tas_cinsi_id": str(tas_trv.id),
                "yuzey_islemi_id": str(yuzey_cilali.id),
                "blok_no": "MLS-BLK-01",
                "birim_agirlik": "2,70",
                "alis_fiyati": "35,00",
                "para_birimi": "USD",
            },
            groups=[{"boy_cm": "250", "yukseklik_cm": "180", "kalinlik_cm": "2", "adet": "1"}],
            firma_id=firma.id,
        )
        assert p_errs == [] and len(plaka_lots) == 1
        plaka_lots[0].kaynak_lot_id = blok.id

        # Standart DEPO kullanıcısı (maliyet görme yetkisi yok)
        depo_user, u_errs = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "DEPO_USR",
                "ad_soyad": "SAHA DEPO SORUMLUSU",
                "sifre": "1234",
                "aktif": "on",
            },
            can_grant_sysadmin=False,
        )
        assert u_errs == [] and depo_user is not None
        save_kullanici_firma_yetki(
            s,
            kullanici=depo_user,
            firma_id=firma.id,
            rol_adi="DEPO",
            form={"perm_stok_okuma": "on", "perm_stok_yazma": "on"},
        )
        s.commit()

        ids = {
            "firma_id": firma.id,
            "admin_id": admin.id,
            "depo_merkez_id": depo_merkez.id,
            "depo_liman_id": depo_liman.id,
            "musteri_id": musteri.id,
            "nakliyeci_id": nakliyeci.id,
            "tas_trv_id": tas_trv.id,
            "blok_id": blok.id,
            "plaka_id": plaka_lots[0].id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False

    admin_client = app.test_client()
    admin_client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    admin_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})

    yield app, admin_client, TestSession, ids
    test_engine.dispose()


class TestLandedCostSchemaAndMultiCurrencyCalculation:
    def test_schema_columns_and_idempotent_alis_seed(self, landed_env) -> None:
        _, _, TestSession, ids = landed_env

        lot_cols = StokLotlari.__table__.columns
        for expected_col in (
            "tedarikci_cari_id",
            "mensei",
            "alis_fatura_no",
            "alis_fatura_tarihi",
            "alis_tipi",
            "kaynak_lot_id",
        ):
            assert expected_col in lot_cols

        cost_cols = StokMaliyetKalemleri.__table__.columns
        assert isinstance(cost_cols["tutar"].type, Numeric)
        assert cost_cols["tutar"].type.precision == 14
        assert cost_cols["tutar"].type.scale == 2
        assert isinstance(cost_cols["kur_degeri"].type, Numeric)
        assert cost_cols["kur_degeri"].type.precision == 12
        assert cost_cols["kur_degeri"].type.scale == 4
        assert isinstance(cost_cols["usd_karsiligi"].type, Numeric)
        assert cost_cols["usd_karsiligi"].type.precision == 14
        assert cost_cols["usd_karsiligi"].type.scale == 2
        for extra_col in (
            "tedarikci_cari_id",
            "kdv_orani",
            "kdv_dahil",
            "net_tutar",
            "kdv_tutari",
            "brut_tutar",
            "cari_hareket_id",
        ):
            assert extra_col in cost_cols
        assert cost_cols["kdv_orani"].type.precision == 5
        assert cost_cols["kdv_orani"].type.scale == 2
        assert cost_cols["net_tutar"].type.precision == 14
        assert cost_cols["brut_tutar"].type.precision == 14

        # Eski bir lotun ALIS kaydını silip seed'in idempotent çalıştığını doğrula
        with TestSession() as s:
            existing_alis = s.scalars(
                select(StokMaliyetKalemleri).where(
                    StokMaliyetKalemleri.stok_lot_id == ids["blok_id"],
                    StokMaliyetKalemleri.maliyet_turu == "ALIS",
                )
            ).all()
            assert len(existing_alis) == 1
            for rec in existing_alis:
                s.delete(rec)
            s.commit()

            added1 = seed_initial_stok_maliyet_kalemleri(s)
            assert added1 == 1
            added2 = seed_initial_stok_maliyet_kalemleri(s)
            assert added2 == 0

            reseeded = s.scalars(
                select(StokMaliyetKalemleri).where(
                    StokMaliyetKalemleri.stok_lot_id == ids["blok_id"],
                    StokMaliyetKalemleri.maliyet_turu == "ALIS",
                )
            ).all()
            assert len(reseeded) == 1
            assert reseeded[0].usd_karsiligi == Decimal("3000.00")

    def test_eur_and_try_extra_costs_compute_exact_landed_cost_per_ton(self, landed_env) -> None:
        _, client, TestSession, ids = landed_env

        # TCMB USD çevrim API'sini doğrula
        r_eur = client.get("/stok/api/usd-kur?para_birimi=EUR&tarih=2026-12-10")
        assert r_eur.status_code == 200
        assert r_eur.get_json()["kur"] == "1,1000"

        r_try = client.get("/stok/api/usd-kur?para_birimi=TRY&tarih=2026-12-10")
        assert r_try.status_code == 200
        assert r_try.get_json()["kur"] == "40,0000"

        # 1) TRY Nakliye: 20.000,00 TRY / 40,0000 = 500,00 USD
        p1 = client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet-ekle",
            data={
                "maliyet_turu": "NAKLIYE",
                "aciklama": "Nakliye (Ocak - Fabrika)",
                "belge_no": "HMZ0164/26",
                "islem_tarihi": "2026-12-10",
                "tutar": "20.000,00",
                "para_birimi": "TRY",
                "kur_degeri": "",  # Otomatik TCMB'den 40,0000 çekilmeli
            },
            follow_redirects=True,
        )
        assert p1.status_code == 200
        assert "HMZ0164/26" in p1.text

        # 2) EUR Gümrük/Liman: 500,00 EUR * 1,1000 = 550,00 USD
        p2 = client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet-ekle",
            data={
                "maliyet_turu": "GUMRUK_LIMAN",
                "aciklama": "Gümrük / Liman Masrafı",
                "belge_no": "GMR-2026-88",
                "islem_tarihi": "2026-12-10",
                "tutar": "500,00",
                "para_birimi": "EUR",
                "kur_degeri": "",  # Otomatik TCMB çapraz 1,1000 çekilmeli
            },
            follow_redirects=True,
        )
        assert p2.status_code == 200

        with TestSession() as s:
            blok = s.get(StokLotlari, ids["blok_id"])
            assert blok is not None
            landed = calculate_lot_landed_cost(s, blok)

            # Alış: $3.000 + Nakliye: $500 + Gümrük: $550 = $4.050 / 20 ton = $202,50 / ton
            assert landed["alis_usd"] == Decimal("3000.00")
            assert landed["ek_maliyet_usd"] == Decimal("1050.00")
            assert landed["toplam_usd"] == Decimal("4050.00")
            assert landed["giydirilmis_birim_usd"] == Decimal("202.50")

            # ALIS kalemi silinemez, ek kalem silinebilir
            alis_item = landed["alis_kalemleri"][0]
            ok_alis, _ = delete_stok_maliyet_kalemi(s, blok, alis_item.id)
            assert ok_alis is False

            ek_item = landed["ek_kalemleri"][0]
            ok_ek, _ = delete_stok_maliyet_kalemi(s, blok, ek_item.id)
            assert ok_ek is True
            landed_after = calculate_lot_landed_cost(s, blok)
            assert landed_after["toplam_usd"] == Decimal("3550.00")


class TestLotDetailTimelineAndCostRbac:
    def test_lot_detail_renders_timeline_lineage_and_hides_costs_for_depo_role(
        self, landed_env
    ) -> None:
        app, admin_client, TestSession, ids = landed_env

        # Ek maliyet ekle + Depo transferi yap + Siparişe rezerve et
        admin_client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet-ekle",
            data={
                "maliyet_turu": "NAKLIYE",
                "aciklama": "Liman Nakliyesi",
                "belge_no": "NAK-001",
                "islem_tarihi": "2026-12-10",
                "tutar": "400,00",
                "para_birimi": "USD",
                "kur_degeri": "1,0000",
            },
            follow_redirects=True,
        )

        with TestSession() as s:
            moves, _, trn_no, m_errs = create_bulk_stock_movements(
                s,
                {
                    "hareket_tipi": "Depolar Arası Transfer",
                    "tarih": "2026-12-11",
                    "kaynak_depo_id": str(ids["depo_merkez_id"]),
                    "hedef_depo_id": str(ids["depo_liman_id"]),
                    "belge_no": "TRN-LIFE-01",
                },
                items=[{"lot_id": str(ids["blok_id"]), "miktar": "20,000"}],
                firma_id=ids["firma_id"],
            )
            assert m_errs == [] and len(moves) == 1 and trn_no == "TRN-LIFE-01"

            sip, s_errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "KESİN SİPARİŞ",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-12-12",
                    "para_birimi": "USD",
                    "tcmb_kuru": "40,0000",
                    "satis_turu": "IHRACAT",
                    "teslim_sekli": "FOB",
                    "odeme_sekli": "PEŞİN",
                },
                firma_id=ids["firma_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_trv_id"]),
                        "birim": "TON",
                        "miktar": "20,000",
                        "birim_fiyat": "250,00",
                        "rezerve_lot_id": str(ids["blok_id"]),
                    }
                ],
            )
            assert s_errs == [] and sip is not None
            sip_no = sip.siparis_no

        # 1) Yetkili (ADMIN) kullanıcı: tüm maliyetler, giydirilmiş maliyet, kaynak zinciri ve yaşam döngüsü görünür
        admin_resp = admin_client.get(f"/stok/lot/{ids['blok_id']}")
        assert admin_resp.status_code == 200
        html_admin = admin_resp.text
        assert "MLS-BLK-01" in html_admin
        assert "ARNAVUTLUK" in html_admin
        assert "ALB20260905" in html_admin
        assert "Giydirilmiş Maliyet" in html_admin
        assert "Maliyet Dökümü (Landed Cost)" in html_admin
        # ($3000 + $400) / 20 ton = $170,00 / ton
        assert "170,00 USD" in html_admin
        assert "3.400,00 USD" in html_admin
        assert "+ Maliyet Ekle" in html_admin
        assert "TRN-LIFE-01" in html_admin
        assert sip_no in html_admin
        assert "Siparişe Rezerve Edildi" in html_admin
        assert "Depo Transferi" in html_admin
        assert "Kesimden Ürün Üretildi" in html_admin
        assert "MLS-BLK-01-01" in html_admin

        # Stok listesinde satır ve kod linki /stok/lot/<id> hedeflemeli
        list_resp = admin_client.get("/stok/lotlar")
        assert list_resp.status_code == 200
        assert f"/stok/lot/{ids['blok_id']}" in list_resp.text

        # 2) Maliyet yetkisi olmayan DEPO kullanıcısı: sayfa 200 OK ama maliyetler ve ekleme tamamen gizli!
        depo_client = app.test_client()
        depo_client.post("/auth/login", data={"kullanici_adi": "DEPO_USR", "sifre": "1234"})
        depo_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})

        depo_resp = depo_client.get(f"/stok/lot/{ids['blok_id']}")
        assert depo_resp.status_code == 200
        html_depo = depo_resp.text
        assert "MLS-BLK-01" in html_depo
        assert "ARNAVUTLUK" in html_depo
        assert "TRN-LIFE-01" in html_depo
        assert "Depo Transferi" in html_depo
        assert "Giydirilmiş Maliyet" not in html_depo
        assert "Maliyet Dökümü" not in html_depo
        assert "+ Maliyet Ekle" not in html_depo
        assert "170,00 USD" not in html_depo
        assert "3.400,00 USD" not in html_depo
        assert "Maliyet Eklendi" not in html_depo

        # Yetkisiz kullanıcı doğrudan POST ile maliyet ekleyememeli (403)
        post_blocked = depo_client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet-ekle",
            data={
                "maliyet_turu": "NAKLIYE",
                "aciklama": "Yetkisiz Deneme",
                "tutar": "100,00",
                "para_birimi": "USD",
            },
        )
        assert post_blocked.status_code == 403


class TestCostVatBreakdownAndCariIntegration:
    def test_kdv_dahil_and_haric_net_cost_vs_cari_ledger_and_lifecycle(self, landed_env) -> None:
        _, client, TestSession, ids = landed_env

        # Modal arayüzünün yeni alanları ve bilgi metinlerini içerdiğini doğrula
        detail_resp = client.get(f"/stok/lot/{ids['blok_id']}")
        assert detail_resp.status_code == 200
        html_initial = detail_resp.text
        assert "birim maliyetine" in html_initial
        assert "Tedarikçi (cari)" in html_initial
        assert "Tutar KDV dahil" in html_initial
        assert "Stoğa Yansıyacak Net Maliyet:" in html_initial
        assert "Cariye İşlenecek KDV Dahil Tutar:" in html_initial
        assert "— yok —" in html_initial
        assert "%20" in html_initial

        # 1) KDV DAHİL senaryo: Tutar = 12.000 TRY, KDV = %20, kdv_dahil = on, Tedarikçi = Seçili
        #    Beklenen: stoğa 10.000 TRY net (250,00 USD @ 40,0000), cariye 12.000 TRY brüt alacak
        r1 = client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet-ekle",
            data={
                "maliyet_turu": "NAKLIYE",
                "belge_no": "NKL-2026-001",
                "islem_tarihi": "2026-12-10",
                "tutar": "12.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "tedarikci_cari_id": str(ids["nakliyeci_id"]),
                "kdv_dahil": "on",
                "aciklama": "",  # Opsiyonel not boş bırakılabilir
            },
            follow_redirects=True,
        )
        assert r1.status_code == 200
        assert "EGE MERMER NAKLİYAT A.Ş." in r1.text
        assert "NKL-2026-001" in r1.text
        assert "10.000,00 TRY" in r1.text
        assert "12.000,00 TRY" in r1.text

        with TestSession() as s:
            blok = s.get(StokLotlari, ids["blok_id"])
            assert blok is not None
            landed1 = calculate_lot_landed_cost(s, blok)
            assert len(landed1["ek_kalemleri"]) == 1
            item1 = landed1["ek_kalemleri"][0]

            assert item1.tutar == Decimal("12000.00")
            assert item1.kdv_orani == Decimal("20.00")
            assert item1.kdv_dahil is True
            assert item1.net_tutar == Decimal("10000.00")
            assert item1.kdv_tutari == Decimal("2000.00")
            assert item1.brut_tutar == Decimal("12000.00")
            # 10.000 TRY / 40,0000 = 250,00 USD (KDV dahil 12.000 değil!)
            assert item1.usd_karsiligi == Decimal("250.00")
            assert landed1["ek_maliyet_usd"] == Decimal("250.00")
            assert landed1["toplam_usd"] == Decimal("3250.00")
            assert landed1["giydirilmis_birim_usd"] == Decimal("162.50")

            # Otomatik oluşan cari hareketi doğrula
            assert item1.cari_hareket_id is not None
            ch1 = s.get(CariHareketleri, item1.cari_hareket_id)
            assert ch1 is not None
            assert ch1.cari_id == ids["nakliyeci_id"]
            assert ch1.para_birimi == "TRY"
            assert ch1.borc == Decimal("0.00")
            assert ch1.alacak == Decimal("12000.00")
            assert ch1.aktif is True
            assert ch1.durum == "AKTİF"
            assert "MLS-BLK-01" in ch1.aciklama
            assert "Nakliye (Ocak-Fabrika)" in ch1.aciklama
            assert "[Ftr: NKL-2026-001]" in ch1.aciklama

            bakiye1 = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye1 is not None
            assert bakiye1.alacak_toplami == Decimal("12000.00")
            assert bakiye1.net_bakiye == Decimal("-12000.00")
            item1_id = item1.id
            ch1_id = ch1.id

        # 2) KDV HARİÇ senaryo: Tutar = 12.000 TRY, KDV = %20, kdv_dahil işaretsiz, Tedarikçi = Seçili
        #    Beklenen: stoğa 12.000 TRY net (300,00 USD @ 40,0000), cariye 14.400 TRY brüt alacak
        r2 = client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet-ekle",
            data={
                "maliyet_turu": "FASON_KESIM",
                "belge_no": "FSN-2026-002",
                "islem_tarihi": "2026-12-10",
                "tutar": "12.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "tedarikci_cari_id": str(ids["nakliyeci_id"]),
                "aciklama": "Katrak kesim bedeli",
            },
            follow_redirects=True,
        )
        assert r2.status_code == 200
        assert "14.400,00 TRY" in r2.text

        with TestSession() as s:
            blok = s.get(StokLotlari, ids["blok_id"])
            assert blok is not None
            landed2 = calculate_lot_landed_cost(s, blok)
            assert len(landed2["ek_kalemleri"]) == 2
            item2 = landed2["ek_kalemleri"][1]

            assert item2.tutar == Decimal("12000.00")
            assert item2.kdv_orani == Decimal("20.00")
            assert item2.kdv_dahil is False
            assert item2.net_tutar == Decimal("12000.00")
            assert item2.kdv_tutari == Decimal("2400.00")
            assert item2.brut_tutar == Decimal("14400.00")
            # 12.000 TRY / 40,0000 = 300,00 USD
            assert item2.usd_karsiligi == Decimal("300.00")
            assert landed2["ek_maliyet_usd"] == Decimal("550.00")
            assert landed2["toplam_usd"] == Decimal("3550.00")

            assert item2.cari_hareket_id is not None
            ch2 = s.get(CariHareketleri, item2.cari_hareket_id)
            assert ch2 is not None
            assert ch2.alacak == Decimal("14400.00")
            assert "MLS-BLK-01" in ch2.aciklama
            assert "Fason İmalat/Cila" in ch2.aciklama
            assert "[Ftr: FSN-2026-002]" in ch2.aciklama

            bakiye2 = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye2 is not None
            # 12.000 + 14.400 = 26.400 TRY
            assert bakiye2.alacak_toplami == Decimal("26400.00")
            item2_id = item2.id
            ch2_id = ch2.id

        # 3) Güncelleme tutarlılığı: item2 tutarını 6.000 TRY (%20 KDV hariç -> 7.200 TRY brüt) yap
        r_upd = client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet/{item2_id}/guncelle",
            data={
                "maliyet_turu": "FASON_KESIM",
                "belge_no": "FSN-2026-002-REV",
                "islem_tarihi": "2026-12-10",
                "tutar": "6.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "tedarikci_cari_id": str(ids["nakliyeci_id"]),
                "aciklama": "Revize kesim bedeli",
            },
            follow_redirects=True,
        )
        assert r_upd.status_code == 200

        with TestSession() as s:
            upd_item2 = s.get(StokMaliyetKalemleri, item2_id)
            upd_ch2 = s.get(CariHareketleri, ch2_id)
            bakiye_upd = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert upd_item2 is not None and upd_ch2 is not None and bakiye_upd is not None
            assert upd_item2.net_tutar == Decimal("6000.00")
            assert upd_item2.brut_tutar == Decimal("7200.00")
            assert upd_item2.usd_karsiligi == Decimal("150.00")
            assert upd_ch2.alacak == Decimal("7200.00")
            assert "[Ftr: FSN-2026-002-REV]" in upd_ch2.aciklama
            # 12.000 + 7.200 = 19.200 TRY
            assert bakiye_upd.alacak_toplami == Decimal("19200.00")

        # 4) Silme tutarlılığı: item1 silindiğinde bağlı cari hareketi iptal edilip bakiye düşmeli
        r_del = client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet/{item1_id}/sil",
            follow_redirects=True,
        )
        assert r_del.status_code == 200

        with TestSession() as s:
            del_ch1 = s.get(CariHareketleri, ch1_id)
            bakiye_del = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert del_ch1 is not None and bakiye_del is not None
            assert del_ch1.aktif is False
            assert del_ch1.durum == "İPTAL"
            assert bakiye_del.alacak_toplami == Decimal("7200.00")

        # 5) Güncellemede tedarikçi kaldırılırsa bağlı cari hareket iptal edilip bakiye sıfırlanmalı
        r_clear = client.post(
            f"/stok/lot/{ids['blok_id']}/maliyet/{item2_id}/guncelle",
            data={
                "maliyet_turu": "FASON_KESIM",
                "belge_no": "FSN-2026-002-REV",
                "islem_tarihi": "2026-12-10",
                "tutar": "6.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "tedarikci_cari_id": "",
                "aciklama": "Carisiz gider",
            },
            follow_redirects=True,
        )
        assert r_clear.status_code == 200

        with TestSession() as s:
            cleared_item2 = s.get(StokMaliyetKalemleri, item2_id)
            cleared_ch2 = s.get(CariHareketleri, ch2_id)
            bakiye_final = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert cleared_item2 is not None and cleared_ch2 is not None and bakiye_final is not None
            assert cleared_item2.tedarikci_cari_id is None
            assert cleared_item2.cari_hareket_id is None
            assert cleared_ch2.aktif is False
            assert cleared_ch2.durum == "İPTAL"
            assert bakiye_final.alacak_toplami == Decimal("0.00")


class TestListQuickAddCostModalAndAllocation:
    def test_quick_cost_button_rbac_and_single_and_multi_lot_allocation(self, landed_env) -> None:
        app, admin_client, TestSession, ids = landed_env

        # MUHASEBE rolü (stok okuma + stok_maliyet yazma; stok yazma yok) oluştur
        with TestSession() as s:
            muh_user, mu_errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "MUH_USR",
                    "ad_soyad": "MUHASEBE UZMANI",
                    "sifre": "1234",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
            )
            assert mu_errs == [] and muh_user is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=muh_user,
                firma_id=ids["firma_id"],
                rol_adi="MUHASEBE",
                form={
                    "perm_stok_okuma": "on",
                    "perm_stok_maliyet_okuma": "on",
                    "perm_stok_maliyet_yazma": "on",
                },
            )
            # Çoklu dağıtım testi için 10 ton ikinci BLOK ekle (Blok 1 = 20 ton, Blok 2 = 10 ton)
            blok2_lots, b2_errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "BLOK",
                    "depo_id": str(ids["depo_merkez_id"]),
                    "tas_cinsi_id": str(ids["tas_trv_id"]),
                    "blok_no": "MLS-BLK-02",
                    "mense": "ARNAVUTLUK",
                    "fiyatlandirma_birimi": "TON",
                    "tonaj": "10,000",
                    "birim_agirlik": "2,70",
                    "alis_fiyati": "150,00",
                    "para_birimi": "USD",
                    "giris_tarihi": "2026-12-10",
                },
                firma_id=ids["firma_id"],
            )
            assert b2_errs == [] and len(blok2_lots) == 1
            blok2_id = blok2_lots[0].id
            s.commit()

        # 1) ADMIN: liste sayfasında "+ Maliyet Ekle" butonu ve modal görünür
        admin_list = admin_client.get("/stok/lotlar?kategori=BLOK")
        assert admin_list.status_code == 200
        assert "btnOpenQuickCostModal" in admin_list.text
        assert "+ Maliyet Ekle" in admin_list.text
        assert "quickCostModal" in admin_list.text
        assert "Stok / Blok / Plaka Seçimi" in admin_list.text
        assert "qmSelectFilteredBtn" in admin_list.text
        assert "Hepsini Seç" in admin_list.text
        assert "qmClearLotsBtn" in admin_list.text
        assert "Seçimleri Bırak" in admin_list.text

        # 2) MUHASEBE: "+ Maliyet Ekle" butonu ve modal görünür
        muh_client = app.test_client()
        muh_client.post("/auth/login", data={"kullanici_adi": "MUH_USR", "sifre": "1234"})
        muh_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})
        muh_list = muh_client.get("/stok/lotlar")
        assert muh_list.status_code == 200
        assert "btnOpenQuickCostModal" in muh_list.text
        assert "quickCostModal" in muh_list.text

        # 3) DEPO (yetkisiz): buton ve modal tamamen gizli + doğrudan POST 403
        depo_client = app.test_client()
        depo_client.post("/auth/login", data={"kullanici_adi": "DEPO_USR", "sifre": "1234"})
        depo_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})
        depo_list = depo_client.get("/stok/lotlar")
        assert depo_list.status_code == 200
        assert "btnOpenQuickCostModal" not in depo_list.text
        assert "quickCostModal" not in depo_list.text

        blocked_post = depo_client.post(
            "/stok/lotlar/hizli-maliyet-ekle",
            data={
                "lot_ids": [str(ids["blok_id"])],
                "maliyet_turu": "NAKLIYE",
                "tutar": "1.000,00",
                "para_birimi": "TRY",
            },
        )
        assert blocked_post.status_code == 403

        # 4) Liste ekranından tekil stok hızlı maliyet ekleme + filtrelerin korunması + cari hareket
        #    Tutar = 12.000 TRY, KDV %20 hariç -> Net = 12.000 TRY (300 USD), Brüt Cari = 14.400 TRY
        single_post = muh_client.post(
            "/stok/lotlar/hizli-maliyet-ekle",
            data={
                "lot_ids": [str(ids["blok_id"])],
                "maliyet_turu": "NAKLIYE",
                "belge_no": "LST-NKL-01",
                "islem_tarihi": "2026-12-10",
                "tutar": "12.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "tedarikci_cari_id": str(ids["nakliyeci_id"]),
                "return_kategori": "BLOK",
                "return_q": "MLS",
            },
            follow_redirects=False,
        )
        assert single_post.status_code == 302
        assert "kategori=BLOK" in single_post.headers["Location"]
        assert "q=MLS" in single_post.headers["Location"]

        with TestSession() as s:
            blok1 = s.get(StokLotlari, ids["blok_id"])
            assert blok1 is not None
            landed1 = calculate_lot_landed_cost(s, blok1)
            assert landed1["ek_maliyet_usd"] == Decimal("300.00")
            assert landed1["toplam_usd"] == Decimal("3300.00")
            assert landed1["ek_kalemleri"][0].cari_hareket_id is not None

            bakiye_after_single = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye_after_single is not None
            assert bakiye_after_single.alacak_toplami == Decimal("14400.00")

        # 5) Çoklu stok seçimi (Blok 1: 20 ton, Blok 2: 10 ton -> 2:1 ağırlık oranı)
        #    18.000 TRY KDV dahil (%20) -> Toplam Net = 15.000 TRY (375 USD), Brüt = 18.000 TRY
        #    Blok 1 payı: 10.000 TRY net (250 USD) / 12.000 TRY brüt
        #    Blok 2 payı:  5.000 TRY net (125 USD) /  6.000 TRY brüt
        multi_post = admin_client.post(
            "/stok/lotlar/hizli-maliyet-ekle",
            data={
                "lot_ids": [str(ids["blok_id"]), str(blok2_id)],
                "dagitim_bazi": "auto",
                "maliyet_turu": "GUMRUK_LIMAN",
                "belge_no": "GMR-GRP-02",
                "islem_tarihi": "2026-12-10",
                "tutar": "18.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "kdv_dahil": "on",
                "tedarikci_cari_id": str(ids["nakliyeci_id"]),
            },
            follow_redirects=True,
        )
        assert multi_post.status_code == 200

        with TestSession() as s:
            blok1 = s.get(StokLotlari, ids["blok_id"])
            blok2 = s.get(StokLotlari, blok2_id)
            assert blok1 is not None and blok2 is not None

            landed_b1 = calculate_lot_landed_cost(s, blok1)
            landed_b2 = calculate_lot_landed_cost(s, blok2)
            # Blok 1: $3000 alış + $300 tekil nakliye + $250 çoklu gümrük = $3550
            assert landed_b1["ek_maliyet_usd"] == Decimal("550.00")
            assert landed_b1["toplam_usd"] == Decimal("3550.00")
            # Blok 2: $1500 alış + $125 çoklu gümrük = $1625
            assert landed_b2["ek_maliyet_usd"] == Decimal("125.00")
            assert landed_b2["toplam_usd"] == Decimal("1625.00")
            assert landed_b2["ek_kalemleri"][0].net_tutar == Decimal("5000.00")
            assert landed_b2["ek_kalemleri"][0].brut_tutar == Decimal("6000.00")

            # Toplam cari alacağı: 14.400 (tekil) + 12.000 (blok1) + 6.000 (blok2) = 32.400 TRY
            bakiye_total = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye_total is not None
            assert bakiye_total.alacak_toplami == Decimal("32400.00")


class TestCentralizedStockCostsLedgerPage:
    def test_maliyetler_page_rbac_filters_export_and_delete_sync(self, landed_env) -> None:
        app, admin_client, TestSession, ids = landed_env

        # MUHASEBE kullanıcısı oluştur (kaydeden kullanıcı filtresini test etmek için)
        with TestSession() as s:
            muh_user, mu_errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "MUH_AUDIT",
                    "ad_soyad": "DENETİM MUHASEBE",
                    "sifre": "1234",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
            )
            assert mu_errs == [] and muh_user is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=muh_user,
                firma_id=ids["firma_id"],
                rol_adi="MUHASEBE",
                form={
                    "perm_stok_okuma": "on",
                    "perm_stok_maliyet_okuma": "on",
                    "perm_stok_maliyet_yazma": "on",
                },
            )
            muh_user_id = muh_user.id
            s.commit()

        muh_client = app.test_client()
        muh_client.post("/auth/login", data={"kullanici_adi": "MUH_AUDIT", "sifre": "1234"})
        muh_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})

        depo_client = app.test_client()
        depo_client.post("/auth/login", data={"kullanici_adi": "DEPO_USR", "sifre": "1234"})
        depo_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})

        # 1) Navigasyon & Hub RBAC kontrolü
        admin_hub = admin_client.get("/hub/muhasebe-finans")
        assert admin_hub.status_code == 200
        assert "/stok/maliyetler" in admin_hub.text
        assert "Stok Maliyetleri" in admin_hub.text

        admin_lotlar = admin_client.get("/stok/lotlar")
        assert admin_lotlar.status_code == 200
        assert "Maliyet Dökümü" in admin_lotlar.text

        depo_lp = depo_client.get("/")
        assert depo_lp.status_code == 200
        assert "/stok/maliyetler" not in depo_lp.text

        depo_lotlar = depo_client.get("/stok/lotlar")
        assert depo_lotlar.status_code == 200
        assert "Maliyet Dökümü" not in depo_lotlar.text

        # Yetkisiz rol /stok/maliyetler ve export erişiminde uyarıyla ana sayfaya yönlendirilmeli
        depo_costs = depo_client.get("/stok/maliyetler", follow_redirects=False)
        assert depo_costs.status_code == 302
        assert depo_costs.headers["Location"].endswith("/")

        depo_costs_followed = depo_client.get("/stok/maliyetler", follow_redirects=True)
        assert depo_costs_followed.status_code == 200
        assert "yetkiniz bulunmamaktadır" in depo_costs_followed.text

        depo_exp = depo_client.get("/stok/maliyetler/export?format=excel", follow_redirects=False)
        assert depo_exp.status_code == 302
        assert depo_exp.headers["Location"].endswith("/")

        # 2) ADMIN (2026-12-10, Nakliye, 12.000 TRY %20 KDV dahil -> 10.000 TRY net = 250 USD, Cari: 12.000 TRY)
        #    ve MUH_AUDIT (2026-12-12, Fason, 4.000 TRY %0 KDV -> 100 USD) tarafından iki ek maliyet gir
        p_admin = admin_client.post(
            "/stok/lotlar/hizli-maliyet-ekle",
            data={
                "return_to": "maliyetler",
                "return_maliyet_turu": "NAKLIYE",
                "lot_ids": [str(ids["blok_id"])],
                "maliyet_turu": "NAKLIYE",
                "belge_no": "NKL-AUDIT-01",
                "islem_tarihi": "2026-12-10",
                "tutar": "12.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "kdv_dahil": "on",
                "tedarikci_cari_id": str(ids["nakliyeci_id"]),
                "aciklama": "Ocak nakliye denetim kaydı",
            },
            follow_redirects=False,
        )
        assert p_admin.status_code == 302
        assert "/stok/maliyetler" in p_admin.headers["Location"]
        assert "maliyet_turu=NAKLIYE" in p_admin.headers["Location"]

        p_muh = muh_client.post(
            "/stok/lotlar/hizli-maliyet-ekle",
            data={
                "return_to": "maliyetler",
                "lot_ids": [str(ids["blok_id"])],
                "maliyet_turu": "FASON_KESIM",
                "belge_no": "FSN-AUDIT-02",
                "islem_tarihi": "2026-12-12",
                "tutar": "4.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "0",
                "aciklama": "Fason katrak kesim",
            },
            follow_redirects=True,
        )
        assert p_muh.status_code == 200

        # 3) Yetkili kullanıcı: /stok/maliyetler 200 OK + tüm sütunlar + KPI + filtreler
        all_resp = admin_client.get("/stok/maliyetler")
        assert all_resp.status_code == 200
        assert "Stok Maliyetleri &amp; Gider Dökümü" in all_resp.text
        assert "NKL-AUDIT-01" in all_resp.text
        assert "FSN-AUDIT-02" in all_resp.text
        assert "EGE MERMER NAKLİYAT A.Ş." in all_resp.text
        assert "DENETİM MUHASEBE" in all_resp.text
        assert "btnOpenQuickCostModal" in all_resp.text

        # Maliyet türü filtresi
        by_tur = admin_client.get("/stok/maliyetler?maliyet_turu=NAKLIYE")
        assert by_tur.status_code == 200
        assert "NKL-AUDIT-01" in by_tur.text
        assert "FSN-AUDIT-02" not in by_tur.text
        assert "250,00 USD" in by_tur.text

        # Kaydeden kullanıcı filtresi
        by_user = admin_client.get(f"/stok/maliyetler?olusturan_id={muh_user_id}")
        assert by_user.status_code == 200
        assert "FSN-AUDIT-02" in by_user.text
        assert "NKL-AUDIT-01" not in by_user.text
        assert "100,00 USD" in by_user.text

        # Tarih aralığı filtresi
        by_date = admin_client.get("/stok/maliyetler?baslangic=2026-12-11&bitis=2026-12-12")
        assert by_date.status_code == 200
        assert "FSN-AUDIT-02" in by_date.text
        assert "NKL-AUDIT-01" not in by_date.text

        # 4) Excel ve PDF dışa aktarım kontrolü
        exp_xlsx = admin_client.get("/stok/maliyetler/export?format=excel&maliyet_turu=NAKLIYE")
        assert exp_xlsx.status_code == 200
        assert "spreadsheetml" in exp_xlsx.content_type
        assert len(exp_xlsx.data) > 1000

        exp_pdf = admin_client.get("/stok/maliyetler/export?format=pdf&maliyet_turu=NAKLIYE")
        assert exp_pdf.status_code == 200
        assert "pdf" in exp_pdf.content_type
        assert exp_pdf.data[:4] == b"%PDF"

        # 5) Maliyet Dökümü sayfasından silme -> bağlı cari hareketi iptal edilmeli & landed cost güncellenmeli
        with TestSession() as s:
            nakliye_item = s.scalar(
                select(StokMaliyetKalemleri).where(StokMaliyetKalemleri.belge_no == "NKL-AUDIT-01")
            )
            assert nakliye_item is not None and nakliye_item.cari_hareket_id is not None
            nakliye_id = nakliye_item.id
            nakliye_ch_id = nakliye_item.cari_hareket_id

        # Yetkisiz kullanıcı silememeli
        depo_del = depo_client.post(f"/stok/maliyetler/{nakliye_id}/sil", follow_redirects=False)
        assert depo_del.status_code == 302
        assert depo_del.headers["Location"].endswith("/")

        # Yetkili silme
        del_resp = admin_client.post(
            f"/stok/maliyetler/{nakliye_id}/sil",
            data={"return_maliyet_turu": "NAKLIYE"},
            follow_redirects=False,
        )
        assert del_resp.status_code == 302
        assert "/stok/maliyetler" in del_resp.headers["Location"]
        assert "maliyet_turu=NAKLIYE" in del_resp.headers["Location"]

        with TestSession() as s:
            assert s.get(StokMaliyetKalemleri, nakliye_id) is None
            ch_cancelled = s.get(CariHareketleri, nakliye_ch_id)
            assert ch_cancelled is not None
            assert ch_cancelled.aktif is False
            assert ch_cancelled.durum == "İPTAL"

            bakiye_after = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["nakliyeci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye_after is not None
            assert bakiye_after.alacak_toplami == Decimal("0.00")

            # Stoğun giydirilmiş maliyeti: $3.000 alış + $100 fason = $3.100 / 20 ton = $155,00 / ton
            blok = s.get(StokLotlari, ids["blok_id"])
            assert blok is not None
            landed_after = calculate_lot_landed_cost(s, blok)
            assert landed_after["ek_maliyet_usd"] == Decimal("100.00")
            assert landed_after["toplam_usd"] == Decimal("3100.00")
            assert landed_after["giydirilmis_birim_usd"] == Decimal("155.00")
