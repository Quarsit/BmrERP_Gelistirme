"""Tekil plaka stok takibi, toplu plaka migrasyonu, çoklu plaka + Bundle rezervasyonu ve Bundle Packing List testleri."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import (
    Base,
    migrate_bulk_plaka_lots_to_individual,
    seed_default_company_and_admin,
    seed_default_definitions,
)
from core.models import (
    Cariler,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    Urunler,
    YuzeyIslemleri,
)
from modules.siparis.models import Siparisler
from modules.siparis.services import (
    build_packing_list_data,
    get_siparis_by_id,
    update_siparis_durum,
)
from modules.stok.models import Depolar, StokLotlari
from modules.stok.services import create_structured_stock_entry


@pytest.fixture()
def slab_env(monkeypatch):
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

        f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert f1 is not None and admin is not None

        tas = TasCinsleri(ad="SILVER ROOTS", ozgul_agirlik=Decimal("2.70"), aktif=True)
        yuzey = YuzeyIslemleri(ad="HONED / BOOKMATCHED", aktif=True)
        musteri = Cariler(
            cari_kodu="CRI-EXP1",
            unvan="MEDITERRANEAN MARBLE CORP.",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            sehir="MIAMI",
            para_birimi="USD",
            aktif=True,
        )
        depo = Depolar(
            firma_id=f1.id,
            depo_kodu="DEP-SLAB",
            depo_adi="MERKEZ PLAKA SAHASI",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        s.add_all([tas, yuzey, musteri, depo])
        s.commit()

        ids = {
            "f1_id": f1.id,
            "admin_id": admin.id,
            "tas_id": tas.id,
            "yuzey_id": yuzey.id,
            "musteri_id": musteri.id,
            "depo_id": depo.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


class TestIndividualSlabsAndMigration:
    def test_serial_slab_entry_creates_11_individual_slabs_k6490_01_to_11(self, slab_env) -> None:
        _, TestSession, ids = slab_env
        with TestSession() as s:
            lots, errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "PLAKA",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "yuzey_islemi_id": str(ids["yuzey_id"]),
                    "blok_no": "K6490",
                    "plaka_baslangic_no": "1",
                    "kaynak": "ÜRETİM",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "38,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[
                    {"boy_cm": "310", "yukseklik_cm": "185", "kalinlik_cm": "2", "adet": "5"},
                    {"boy_cm": "310", "yukseklik_cm": "189", "kalinlik_cm": "2", "adet": "5"},
                    {"boy_cm": "319", "yukseklik_cm": "187", "kalinlik_cm": "2", "adet": "1"},
                ],
                firma_id=ids["f1_id"],
            )
            assert errs == []
            assert len(lots) == 11
            assert [lot.lot_no for lot in lots] == [f"K6490-{i:02d}" for i in range(1, 12)]
            assert all(lot.adet == 1 for lot in lots)
            assert all(lot.ana_lot_kodu == "K6490" for lot in lots)
            assert [lot.plaka_sira_no for lot in lots] == list(range(1, 12))

            # 310 × 185 = 5,735 m²; ağırlık = 310 × 185 × 2 × 2.70 / 1000 = 309,69 kg
            assert lots[0].mevcut_miktar == Decimal("5.735")
            assert lots[0].agirlik_kg == Decimal("309.69")
            # 310 × 189 = 5,859 m²; ağırlık = 316,39 kg
            assert lots[5].mevcut_miktar == Decimal("5.859")
            assert lots[5].agirlik_kg == Decimal("316.39")
            # 319 × 187 = 5,965 m²; ağırlık = 322,13 kg
            assert lots[10].mevcut_miktar == Decimal("5.965")
            assert lots[10].agirlik_kg == Decimal("322.13")

    def test_bulk_plaka_migration_splits_and_is_idempotent(self, slab_env) -> None:
        _, TestSession, ids = slab_env
        with TestSession() as s:
            urun = Urunler(
                urun_kodu="URN-OLD-01",
                urun_adi="SILVER ROOTS PLAKA",
                kategori="PLAKA",
                birim="m2",
                yuzey_islemi="HONED / BOOKMATCHED",
                aktif=True,
            )
            s.add(urun)
            s.flush()
            bulk = StokLotlari(
                firma_id=ids["f1_id"],
                lot_no="LOT-0002",
                urun_id=urun.id,
                depo_id=ids["depo_id"],
                kategori="PLAKA",
                cinsi="SILVER ROOTS",
                tas_cinsi_id=ids["tas_id"],
                yuzey_islemi="HONED / BOOKMATCHED",
                yuzey_islemi_id=ids["yuzey_id"],
                blok_no="BLK-OLD",
                boy_cm=Decimal("300.00"),
                yukseklik_cm=Decimal("200.00"),
                kalinlik_cm=Decimal("2.00"),
                adet=4,
                mevcut_miktar=Decimal("24.000"),
                birim_maliyet=Decimal("30.00"),
                para_birimi="USD",
                durum="Stokta",
            )
            s.add(bulk)
            s.commit()

            converted = migrate_bulk_plaka_lots_to_individual(s)
            s.commit()
            assert converted == 4

            slabs = list(
                s.scalars(
                    select(StokLotlari).order_by(StokLotlari.lot_no.asc())
                ).all()
            )
            assert [x.lot_no for x in slabs] == [
                "LOT-0002-01",
                "LOT-0002-02",
                "LOT-0002-03",
                "LOT-0002-04",
            ]
            assert all(x.adet == 1 and x.mevcut_miktar == Decimal("6.000") for x in slabs)
            assert all(x.agirlik_kg == Decimal("324.00") for x in slabs)

            # İkinci çalışma idempotent olmalı (0 dönüşüm)
            assert migrate_bulk_plaka_lots_to_individual(s) == 0


class TestMultiSlabBundleReservationAndExportPackingList:
    def test_proforma_multi_bundle_slabs_and_rowspan_packing_list(self, slab_env) -> None:
        app, TestSession, ids = slab_env
        with TestSession() as s:
            lots, errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "PLAKA",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "yuzey_islemi_id": str(ids["yuzey_id"]),
                    "blok_no": "K6490",
                    "plaka_baslangic_no": "1",
                    "kaynak": "ÜRETİM",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "38,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[
                    {"boy_cm": "310", "yukseklik_cm": "185", "kalinlik_cm": "2", "adet": "5"},
                    {"boy_cm": "310", "yukseklik_cm": "189", "kalinlik_cm": "2", "adet": "5"},
                    {"boy_cm": "319", "yukseklik_cm": "187", "kalinlik_cm": "2", "adet": "1"},
                ],
                firma_id=ids["f1_id"],
            )
            assert errs == [] and len(lots) == 11
            lot_ids = [lot.id for lot in lots]

        # Bundle 1: 5 adet (310×185) + 2 adet (310×189) = 7 plaka
        # Bundle 2: 3 adet (310×189) + 1 adet (319×187) = 4 plaka
        plaka_payload = (
            [{"lot_id": lid, "bundle_no": "1"} for lid in lot_ids[:7]]
            + [{"lot_id": lid, "bundle_no": "2"} for lid in lot_ids[7:]]
        )

        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        # Stok listesi tekil plakaları ve kg ağırlıklarını göstermeli
        stok_html = client.get("/stok/lotlar").text
        assert "K6490-01" in stok_html
        assert "K6490-11" in stok_html
        assert "309,69 kg" in stok_html

        # Proforma oluşturma formu iki aşamalı Bundle modalı ve kısa 'Uygula' / 'Seçilenlere Ata' butonlarını içermeli
        new_form_html = client.get("/siparis/yeni").text
        assert "Stoktan Plaka &amp; Bundle Seç" in new_form_html
        assert "Seçilenlere Ata" in new_form_html
        assert '>Uygula</button>' in new_form_html
        assert "Atanan: 0 Plaka" in new_form_html

        # JS dosyası iki aşamalı modal ve kilitli satır hidden mirror mantığını içermeli
        js_resp = client.get("/siparis/static/siparis/siparis.js")
        assert js_resp.status_code == 200
        assert "modalAssignedMap" in js_resp.text
        assert "modalTempChecked" in js_resp.text
        assert "setRowSlabLocked" in js_resp.text
        assert "js-lock-mirror" in js_resp.text
        assert "js-modal-unassign-btn" in js_resp.text

        # Proforma oluştur: tek kaleme 11 plaka ve 2 bundle bağla
        resp = client.post(
            "/siparis/yeni",
            data={
                "belge_tipi": "PROFORMA",
                "durum": "ONAYLANDI",
                "cari_id": str(ids["musteri_id"]),
                "siparis_tarihi": "2026-04-12",
                "para_birimi": "USD",
                "tcmb_kuru": "38,5000",
                "satis_turu": "IHRACAT",
                "teslim_sekli": "FOB",
                "yukleme_limani": "İZMİR ALİAĞA",
                "varis_limani": "MIAMI",
                "item_kategori[]": ["PLAKA"],
                "item_tas_cinsi_id[]": [""],  # Plakadan otomatik dolmalı!
                "item_yuzey_islemi_id[]": [""],  # Plakadan otomatik dolmalı!
                "item_boy_cm[]": [""],
                "item_yukseklik_cm[]": [""],
                "item_kalinlik_genislik_cm[]": [""],
                "item_adet[]": [""],
                "item_kasa_adedi[]": [""],
                "item_kasa_ici_adet[]": [""],
                "item_birim[]": ["M2"],
                "item_miktar[]": [""],
                "item_birim_fiyat[]": ["55,00"],
                "item_rezerve_lot_id[]": [""],
                "item_plaka_json[]": [json.dumps(plaka_payload)],
            },
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert "11 Tekil Plaka" in resp.text

        with TestSession() as s:
            sip = s.scalar(select(Siparisler).where(Siparisler.siparis_no == "MRM26041201"))
            assert sip is not None
            sip_loaded = get_siparis_by_id(s, sip.id)
            assert sip_loaded is not None
            assert len(sip_loaded.kalemler) == 1
            kalem = sip_loaded.kalemler[0]
            assert kalem.adet == 11
            # 5*5.735 + 5*5.859 + 1*5.965 = 28.675 + 29.295 + 5.965 = 63.935 m²
            assert kalem.miktar == Decimal("63.935")
            assert len(kalem.plakalar) == 11

            # Tüm 11 plaka Rezerve olmuş ve bundle_no atanmış olmalı
            refreshed_slabs = list(
                s.scalars(select(StokLotlari).where(StokLotlari.id.in_(lot_ids))).all()
            )
            assert all(x.durum == "Rezerve" for x in refreshed_slabs)
            b_counts = {"1": 0, "2": 0}
            for x in refreshed_slabs:
                assert x.bundle_no in ("1", "2")
                b_counts[x.bundle_no] += 1
            assert b_counts == {"1": 7, "2": 4}

            # Bundle gruplu Packing List doğrulaması
            pl = build_packing_list_data(s, sip_loaded)
            b_rows = pl["bundle_rows"]
            assert len(b_rows) == 4  # Bundle 1: 2 farklı ölçü grubu + Bundle 2: 2 farklı ölçü grubu

            # Bundle 1 -> rowspan 2, 5*309.69 + 2*316.39 = 1548.45 + 632.78 = 2181.23 kg
            assert b_rows[0]["bundle_no"] == "1" and b_rows[0]["bundle_rowspan"] == 2
            assert b_rows[0]["pcs"] == 5 and b_rows[0]["sqm"] == Decimal("28.675")
            assert b_rows[1]["bundle_no"] == "1" and b_rows[1]["bundle_rowspan"] == 0
            assert b_rows[1]["pcs"] == 2 and b_rows[1]["sqm"] == Decimal("11.718")
            assert b_rows[0]["bundle_weight_kg"] == Decimal("2181.23")

            # Bundle 2 -> rowspan 2, 3*316.39 + 1*322.13 = 949.17 + 322.13 = 1271.30 kg
            assert b_rows[2]["bundle_no"] == "2" and b_rows[2]["bundle_rowspan"] == 2
            assert b_rows[2]["pcs"] == 3 and b_rows[2]["sqm"] == Decimal("17.577")
            assert b_rows[3]["bundle_no"] == "2" and b_rows[3]["bundle_rowspan"] == 0
            assert b_rows[3]["pcs"] == 1 and b_rows[3]["sqm"] == Decimal("5.965")
            assert b_rows[2]["bundle_weight_kg"] == Decimal("1271.30")

            # TOTALLY satırı: 11 PCS, 63.935 m², 3452.53 kg
            assert pl["totally"]["toplam_bundle"] == 2
            assert pl["totally"]["pcs"] == 11
            assert pl["totally"]["sqm"] == Decimal("63.935")
            assert pl["totally"]["weight_kg"] == Decimal("3452.53")
            sip_id = sip.id

        # Tekil Packing List ve Birleşik Proforma + Packing List HTML kontrolü
        pl_resp = client.get(f"/siparis/{sip_id}/packing-list?lang=en")
        assert pl_resp.status_code == 200
        html = pl_resp.text
        for col_hdr in (
            "BUNDLE NO",
            "BLOCK NO",
            "DESCRIPTION OF GOODS",
            "SURFACE SPEC.",
            "DIMENSIONS (CM)",
            "PCS",
            "SQM (M²)",
            "WEIGHT (KG)",
            "BUNDLE WEIGHT (KG)",
            "TOTALLY",
        ):
            assert col_hdr in html
        assert 'rowspan="2"' in html
        assert "2.181,23" in html
        assert "1.271,30" in html
        assert "3.452,53 kg" in html
        assert "55,00 USD" not in html
        assert "Unit Price" not in html

        combo_resp = client.get(f"/siparis/{sip_id}/yazdir?lang=en&paket=1")
        assert combo_resp.status_code == 200
        assert "PROFORMA INVOICE" in combo_resp.text
        assert "BUNDLE WEIGHT (KG)" in combo_resp.text
        assert "TOTALLY" in combo_resp.text

        # Sipariş İPTAL edildiğinde tüm 11 tekil plaka tekrar Stokta olmalı ve bundle_no temizlenmeli
        with TestSession() as s:
            sip_obj = get_siparis_by_id(s, sip_id)
            assert sip_obj is not None
            ok, u_errs = update_siparis_durum(s, sip_obj, "İPTAL")
            assert ok is True and u_errs == []
            released = list(
                s.scalars(select(StokLotlari).where(StokLotlari.id.in_(lot_ids))).all()
            )
            assert all(x.durum == "Stokta" and x.bundle_no is None for x in released)
