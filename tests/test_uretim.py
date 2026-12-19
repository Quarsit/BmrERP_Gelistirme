"""Faz 3 — Üretim & Fason Takibi (Blok Kesim -> Tekil Plaka Üretimi, Fire & Maliyet Dağıtımı) testleri."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    CariFirmaBakiyeleri,
    CariHareketleri,
    Cariler,
    Depolar,
    DovizKurlari,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.stok.models import StokHareketleri, StokLotlari, StokMaliyetKalemleri
from modules.stok.services import (
    add_stok_maliyet_kalemi,
    calculate_lot_landed_cost,
    create_structured_stock_entry,
    get_stock_summary,
)
from modules.uretim.models import UretimEmirleri


@pytest.fixture()
def uretim_env(monkeypatch):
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
        assert firma and admin and tas_trv
        firma.kisa_kod = "MLS"

        # TCMB kurları: USD = 40.0000
        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 13),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        depo_blok = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-BLK",
            depo_adi="BLOK SAHASI",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        depo_plaka = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-PLK",
            depo_adi="PLAKA SHOWROOM DEPOSU",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        fasoncu = Cariler(
            cari_kodu="CRI-FSN1",
            unvan="DENİZLİ KATRAK FASON A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([depo_blok, depo_plaka, fasoncu])
        s.flush()

        # BUL901: 300 × 180 × 150 cm = 8,100 m³, yoğunluk 2,70 -> 21,870 ton
        # Alış: 20,000 ton @ $150,00 = $3.000,00 + $500,00 nakliye = $3.500,00 toplam blok giydirilmiş maliyeti
        b1_lots, errs1 = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "depo_id": str(depo_blok.id),
                "tas_cinsi_id": str(tas_trv.id),
                "blok_no": "BUL901",
                "mense": "DENİZLİ",
                "fiyatlandirma_birimi": "TON",
                "tonaj": "20,000",
                "boy_cm": "300",
                "yukseklik_cm": "180",
                "genislik_cm": "150",
                "birim_agirlik": "2,70",
                "alis_fiyati": "150,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-13",
            },
            firma_id=firma.id,
        )
        assert errs1 == [] and len(b1_lots) == 1
        blok1 = b1_lots[0]

        _, c_errs = add_stok_maliyet_kalemi(
            s,
            blok1,
            {
                "maliyet_turu": "NAKLIYE",
                "aciklama": "Ocak-Fabrika Nakliye",
                "islem_tarihi": "2026-12-13",
                "tutar": "500,00",
                "para_birimi": "USD",
            },
            user_id=admin.id,
        )
        assert c_errs == []

        # İptal testi için ikinci blok BUL902
        b2_lots, errs2 = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "depo_id": str(depo_blok.id),
                "tas_cinsi_id": str(tas_trv.id),
                "blok_no": "BUL902",
                "fiyatlandirma_birimi": "TON",
                "tonaj": "18,000",
                "boy_cm": "280",
                "yukseklik_cm": "170",
                "genislik_cm": "140",
                "birim_agirlik": "2,70",
                "alis_fiyati": "140,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-13",
            },
            firma_id=firma.id,
        )
        assert errs2 == [] and len(b2_lots) == 1

        # DEPO kullanıcısı (üretim yetkisi var, stok maliyet yetkisi yok)
        depo_user, u_errs = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "DEPO_URT",
                "ad_soyad": "ATÖLYE DEPO SORUMLUSU",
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
            form={
                "perm_stok_okuma": "on",
                "perm_stok_yazma": "on",
                "perm_uretim_okuma": "on",
                "perm_uretim_yazma": "on",
            },
        )
        s.commit()

        ids = {
            "firma_id": firma.id,
            "depo_blok_id": depo_blok.id,
            "depo_plaka_id": depo_plaka.id,
            "fasoncu_id": fasoncu.id,
            "blok1_id": blok1.id,
            "blok2_id": b2_lots[0].id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False

    admin_client = app.test_client()
    admin_client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    admin_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})

    yield app, admin_client, TestSession, ids
    test_engine.dispose()


class TestPhase3BlockCuttingAndFasonWorkflow:
    def test_fason_cutting_30_slabs_lineage_fire_landed_cost_and_cari(self, uretim_env) -> None:
        app, client, TestSession, ids = uretim_env

        # 0) Launchpad'de Üretim & Stok Yönetimi Hub'ı ve içinde Üretim & Fason İmalat kartı görünmeli
        lp = client.get("/")
        assert lp.status_code == 200
        assert "ÜRETİM &amp; STOK YÖNETİMİ" in lp.text
        assert "/hub/uretim-stok" in lp.text
        hub_us = client.get("/hub/uretim-stok")
        assert hub_us.status_code == 200
        assert "Üretim &amp; Fason İmalat" in hub_us.text
        assert "/uretim/" in hub_us.text

        # 1) BUL901 bloğunu FASON kesime ver
        create_resp = client.post(
            "/uretim/yeni",
            data={
                "kaynak_blok_id": str(ids["blok1_id"]),
                "uretim_tipi": "FASON",
                "fason_cari_id": str(ids["fasoncu_id"]),
                "hedef_depo_id": str(ids["depo_plaka_id"]),
                "hedef_kalinlik_cm": "2,00",
                "hedef_yuzey": "CİLALI",
                "baslangic_tarihi": "2026-12-13",
                "aciklama": "Katrak kesim ve cila",
            },
            follow_redirects=False,
        )
        assert create_resp.status_code == 302
        assert "/uretim/" in create_resp.headers["Location"]

        with TestSession() as s:
            emir = s.scalar(select(UretimEmirleri).where(UretimEmirleri.kaynak_blok_id == ids["blok1_id"]))
            assert emir is not None
            assert emir.emri_no == "MLS-KSM-26121301"
            assert emir.durum == "KESİMDE"
            assert emir.uretim_tipi == "FASON"
            emir_id = emir.id

            blok1 = s.get(StokLotlari, ids["blok1_id"])
            assert blok1 is not None
            assert blok1.durum == "Kesimde"

            move = s.scalar(
                select(StokHareketleri).where(
                    StokHareketleri.lot_id == ids["blok1_id"],
                    StokHareketleri.belge_no == "MLS-KSM-26121301",
                )
            )
            assert move is not None
            assert move.hareket_tipi == "Kesime Verildi"

        # 2) Kesimi 30 plaka ile tamamla: 28 adet 295×185×2 cm + 2 adet 260×170×2 cm
        #    Fason faturası: 24.000 TRY %20 KDV dahil -> Net = 20.000 TRY ($500 USD @ 40,0000), Cari = 24.000 TRY
        #    Toplam üretim maliyeti = $3.500 (blok) + $500 (fason net) = $4.000,00 USD
        complete_resp = client.post(
            f"/uretim/{emir_id}/tamamla",
            data={
                "tamamlanma_tarihi": "2026-12-13",
                "plaka_boy_cm[]": ["295", "260"],
                "plaka_yukseklik_cm[]": ["185", "170"],
                "plaka_kalinlik_cm[]": ["2,00", "2,00"],
                "plaka_adet[]": ["28", "2"],
                "fason_fatura_no": "FSN-2026-099",
                "fason_tutar": "24.000,00",
                "fason_para_birimi": "TRY",
                "fason_kdv_orani": "20",
                "fason_kdv_dahil": "on",
                "fason_kur_degeri": "",
            },
            follow_redirects=True,
        )
        assert complete_resp.status_code == 200
        assert "TAMAMLANDI" in complete_resp.text
        assert "BUL901-01" in complete_resp.text
        assert "BUL901-30" in complete_resp.text
        assert "4.000,00 USD" in complete_resp.text

        with TestSession() as s:
            emir = s.get(UretimEmirleri, emir_id)
            blok1 = s.get(StokLotlari, ids["blok1_id"])
            assert emir is not None and blok1 is not None

            assert emir.durum == "TAMAMLANDI"
            assert emir.toplam_uretilen_adet == 30
            # 28 * 5.458 + 2 * 4.420 = 152.824 + 8.840 = 161.664 m²
            expected_m2 = Decimal("161.664")
            assert emir.toplam_uretilen_m2 == expected_m2

            # Fire % = ((8.100 - 161.664 * 0.02) / 8.100) * 100 = ((8.100 - 3.23328) / 8.100) * 100 = 60.08%
            expected_fire = (
                ((Decimal("8.100") - (expected_m2 * Decimal("0.02"))) / Decimal("8.100"))
                * Decimal("100")
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            assert emir.fire_orani_yuzde == expected_fire

            assert emir.kaynak_blok_maliyet_usd == Decimal("3500.00")
            assert emir.fason_net_usd == Decimal("500.00")
            assert emir.toplam_maliyet_usd == Decimal("4000.00")
            assert blok1.durum == "Tükendi (Kesildi)"

            # 30 tekil plaka: BUL901-01 .. BUL901-30, kaynak_lot_id = blok1.id, birim_agirlik = 2.70
            slabs = list(
                s.scalars(
                    select(StokLotlari)
                    .where(StokLotlari.kaynak_lot_id == ids["blok1_id"])
                    .order_by(StokLotlari.plaka_sira_no.asc())
                ).all()
            )
            assert len(slabs) == 30
            assert [sl.lot_no for sl in slabs] == [f"BUL901-{i:02d}" for i in range(1, 31)]
            for sl in slabs:
                assert sl.kategori == "PLAKA"
                assert sl.adet == 1
                assert sl.kaynak_lot_id == ids["blok1_id"]
                assert sl.depo_id == ids["depo_plaka_id"]
                assert sl.birim_agirlik == Decimal("2.70")
                assert sl.yuzey_islemi == "CİLALI"
                assert sl.durum == "Stokta"

            # Maliyet dağıtımı: toplam 30 plakanın USD maliyeti tam $4.000,00 USD olmalı
            slab_ids = [sl.id for sl in slabs]
            slab_costs = list(
                s.scalars(
                    select(StokMaliyetKalemleri).where(
                        StokMaliyetKalemleri.stok_lot_id.in_(slab_ids)
                    )
                ).all()
            )
            assert len(slab_costs) == 30
            assert sum((c.usd_karsiligi for c in slab_costs), Decimal("0.00")) == Decimal("4000.00")

            # Büyük plaka (5.458 m²) ile küçük plaka (4.420 m²) birim $/m² maliyeti tutarlı olmalı (~$24,74/m²)
            landed_big = calculate_lot_landed_cost(s, slabs[0])
            landed_small = calculate_lot_landed_cost(s, slabs[-1])
            assert landed_big["toplam_usd"] > landed_small["toplam_usd"]
            assert abs(landed_big["giydirilmis_birim_usd"] - landed_small["giydirilmis_birim_usd"]) <= Decimal("0.05")

            # Fasoncu carisine KDV dahil 24.000,00 TRY işlenmiş olmalı
            assert emir.cari_hareket_id is not None
            ch = s.get(CariHareketleri, emir.cari_hareket_id)
            assert ch is not None
            assert ch.cari_id == ids["fasoncu_id"]
            assert ch.para_birimi == "TRY"
            assert ch.borc == Decimal("0.00")
            assert ch.alacak == Decimal("24000.00")
            assert "BUL901" in ch.aciklama
            assert "FSN-2026-099" in ch.aciklama

            bakiye = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["fasoncu_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye is not None
            assert bakiye.alacak_toplami == Decimal("24000.00")

            # Tükendi (Kesildi) bloğu aktif stok özetinden düşmüş, 30 plaka dahil olmuş olmalı
            summary = get_stock_summary(s, firma_id=ids["firma_id"])
            assert summary["by_category"]["PLAKA"]["lots"] == 30
            assert summary["by_category"]["BLOK"]["lots"] == 1  # Yalnızca BUL902 kaldı
            first_slab_id = slabs[0].id

        # 3) Kaynak Zinciri: blok detayında 30 plaka, plaka detayında BUL901 bağlantısı görünmeli
        blok_detail = client.get(f"/stok/lot/{ids['blok1_id']}")
        assert blok_detail.status_code == 200
        assert "BUL901-01" in blok_detail.text
        assert "BUL901-30" in blok_detail.text
        assert "MLS-KSM-26121301" in blok_detail.text

        slab_detail = client.get(f"/stok/lot/{first_slab_id}")
        assert slab_detail.status_code == 200
        assert "BUL901" in slab_detail.text
        assert f"/stok/lot/{ids['blok1_id']}" in slab_detail.text

        # 4) Liste, filtre ve Excel/PDF dışa aktarım + Maliyet RBAC kontrolü
        list_resp = client.get("/uretim/?uretim_tipi=FASON&durum=TAMAMLANDI")
        assert list_resp.status_code == 200
        assert "MLS-KSM-26121301" in list_resp.text
        assert "4.000,00 USD" in list_resp.text

        exp_xlsx = client.get("/uretim/export?format=excel")
        assert exp_xlsx.status_code == 200
        assert "spreadsheetml" in exp_xlsx.content_type

        exp_pdf = client.get("/uretim/export?format=pdf")
        assert exp_pdf.status_code == 200
        assert exp_pdf.data[:4] == b"%PDF"

        # DEPO kullanıcısı üretim detayını görür ama maliyetleri görmez
        depo_client = app.test_client()
        depo_client.post("/auth/login", data={"kullanici_adi": "DEPO_URT", "sifre": "1234"})
        depo_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})
        depo_det = depo_client.get(f"/uretim/{emir_id}")
        assert depo_det.status_code == 200
        assert "MLS-KSM-26121301" in depo_det.text
        assert "BUL901-01" in depo_det.text
        assert "4.000,00 USD" not in depo_det.text
        assert "3.500,00 USD" not in depo_det.text

    def test_cancel_cutting_order_restores_block_to_stokta(self, uretim_env) -> None:
        _, client, TestSession, ids = uretim_env

        r_new = client.post(
            "/uretim/yeni",
            data={
                "kaynak_blok_id": str(ids["blok2_id"]),
                "uretim_tipi": "KENDI_TESIS",
                "hedef_depo_id": str(ids["depo_plaka_id"]),
                "hedef_kalinlik_cm": "3,00",
                "hedef_yuzey": "HONLU",
                "baslangic_tarihi": "2026-12-13",
            },
            follow_redirects=False,
        )
        assert r_new.status_code == 302

        with TestSession() as s:
            em = s.scalar(select(UretimEmirleri).where(UretimEmirleri.kaynak_blok_id == ids["blok2_id"]))
            assert em is not None
            em_id = em.id
            assert s.get(StokLotlari, ids["blok2_id"]).durum == "Kesimde"

        # Gerekçesiz iptal reddedilmeli
        r_bad = client.post(f"/uretim/{em_id}/iptal", data={"gerekce": ""}, follow_redirects=True)
        assert r_bad.status_code == 200
        with TestSession() as s:
            assert s.get(UretimEmirleri, em_id).durum == "KESİMDE"

        # Gerekçeli iptal bloğu tekrar Stokta yapmalı
        r_ok = client.post(
            f"/uretim/{em_id}/iptal",
            data={"gerekce": "Müşteri siparişi ertelendi"},
            follow_redirects=True,
        )
        assert r_ok.status_code == 200
        with TestSession() as s:
            assert s.get(UretimEmirleri, em_id).durum == "İPTAL"
            assert s.get(StokLotlari, ids["blok2_id"]).durum == "Stokta"

    def test_uretim_module_has_no_cross_module_imports(self) -> None:
        uretim_dir = Path("modules/uretim")
        for py_file in uretim_dir.rglob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            assert "from modules.stok" not in content
            assert "import modules.stok" not in content
            assert "from modules.siparis" not in content
            assert "import modules.siparis" not in content

    def test_domestic_block_purchase_vat_excluded_from_stock_and_fason_kdv_haric_balanced_slabs(
        self, uretim_env
    ) -> None:
        _, client, TestSession, ids = uretim_env

        with TestSession() as s:
            tas = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
            tedarikci = Cariler(
                cari_kodu="CRI-OCAK-VAT",
                unvan="DENİZLİ OCAK A.Ş.",
                cari_tipi="ÜRETİCİ,TEDARİKÇİ",
                ulke="TÜRKİYE",
                para_birimi="USD",
                aktif=True,
            )
            s.add(tedarikci)
            s.flush()
            assert tas is not None

            # 1) YURT İÇİ (KDV'Lİ) + KDV DAHİL blok girişi:
            #    22 ton × 720,00 USD (KDV %20 dahil) -> Brüt = 15.840,00 USD
            #    Stoğa yansıyacak net: 600,00 USD/ton -> 13.200,00 USD (KDV 2.640,00 USD hariç!)
            #    Tedarikçi carisine: 15.840,00 USD (KDV dahil brüt!)
            b_dahil, e1 = create_structured_stock_entry(
                s,
                {
                    "kategori": "BLOK",
                    "depo_id": str(ids["depo_blok_id"]),
                    "tedarikci_id": str(tedarikci.id),
                    "tas_cinsi_id": str(tas.id),
                    "blok_no": "MLD4577-KDV",
                    "fiyatlandirma_birimi": "TON",
                    "tonaj": "22,000",
                    "boy_cm": "285",
                    "yukseklik_cm": "180",
                    "genislik_cm": "170",
                    "birim_agirlik": "2,50",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "720,00",
                    "para_birimi": "USD",
                    "kdv_orani": "20",
                    "kdv_dahil": "on",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                    "fatura_no": "GIB-VAT-01",
                    "fatura_tarihi": "2026-12-13",
                    "giris_tarihi": "2026-12-13",
                },
                firma_id=ids["firma_id"],
            )
            assert e1 == [] and len(b_dahil) == 1
            blok_d = b_dahil[0]
            assert blok_d.birim_maliyet == Decimal("600.00")
            landed_d = calculate_lot_landed_cost(s, blok_d)
            assert landed_d["alis_usd"] == Decimal("13200.00")
            alis_d = landed_d["alis_kalemleri"][0]
            assert alis_d.kdv_orani == Decimal("20.00")
            assert alis_d.kdv_dahil is True
            assert alis_d.net_tutar == Decimal("13200.00")
            assert alis_d.kdv_tutari == Decimal("2640.00")
            assert alis_d.brut_tutar == Decimal("15840.00")
            assert alis_d.cari_hareket_id is not None
            ch_d = s.get(CariHareketleri, alis_d.cari_hareket_id)
            assert ch_d is not None and ch_d.alacak == Decimal("15840.00")

            # 2) YURT İÇİ (KDV'Lİ) + KDV HARİÇ blok girişi:
            #    22 ton × 600,00 USD (KDV %20 hariç) -> Net = 13.200,00 USD, Brüt = 15.840,00 USD
            b_haric, e2 = create_structured_stock_entry(
                s,
                {
                    "kategori": "BLOK",
                    "depo_id": str(ids["depo_blok_id"]),
                    "tedarikci_id": str(tedarikci.id),
                    "tas_cinsi_id": str(tas.id),
                    "blok_no": "MLD4577-HRC",
                    "fiyatlandirma_birimi": "TON",
                    "tonaj": "22,000",
                    "boy_cm": "285",
                    "yukseklik_cm": "180",
                    "genislik_cm": "170",
                    "birim_agirlik": "2,50",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "600,00",
                    "para_birimi": "USD",
                    "kdv_orani": "20",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                    "fatura_no": "GIB-VAT-02",
                    "fatura_tarihi": "2026-12-13",
                    "giris_tarihi": "2026-12-13",
                },
                firma_id=ids["firma_id"],
            )
            assert e2 == [] and len(b_haric) == 1
            blok_h = b_haric[0]
            assert blok_h.birim_maliyet == Decimal("600.00")
            landed_h = calculate_lot_landed_cost(s, blok_h)
            assert landed_h["alis_usd"] == Decimal("13200.00")
            alis_h = landed_h["alis_kalemleri"][0]
            assert alis_h.net_tutar == Decimal("13200.00")
            assert alis_h.brut_tutar == Decimal("15840.00")
            ch_h = s.get(CariHareketleri, alis_h.cari_hareket_id)
            assert ch_h is not None and ch_h.alacak == Decimal("15840.00")
            blok_d_id = blok_d.id

        # 3) KDV dahil bloktan 65 plaka kesim + KDV hariç fason faturası (10.160,64 USD %20 KDV hariç)
        r_new = client.post(
            "/uretim/yeni",
            data={
                "kaynak_blok_id": str(blok_d_id),
                "uretim_tipi": "FASON",
                "fason_cari_id": str(ids["fasoncu_id"]),
                "hedef_depo_id": str(ids["depo_plaka_id"]),
                "hedef_kalinlik_cm": "2,00",
                "hedef_yuzey": "HONLU",
                "baslangic_tarihi": "2026-12-13",
            },
            follow_redirects=False,
        )
        assert r_new.status_code == 302
        with TestSession() as s:
            em = s.scalar(select(UretimEmirleri).where(UretimEmirleri.kaynak_blok_id == blok_d_id))
            assert em is not None
            em_id = em.id

        r_comp = client.post(
            f"/uretim/{em_id}/tamamla",
            data={
                "tamamlanma_tarihi": "2026-12-13",
                "plaka_boy_cm[]": ["280", "280"],
                "plaka_yukseklik_cm[]": ["175", "174"],
                "plaka_kalinlik_cm[]": ["2,00", "2,00"],
                "plaka_adet[]": ["30", "35"],
                "fason_fatura_no": "MRM672891-T",
                "fason_tutar": "10.160,64",
                "fason_para_birimi": "USD",
                "fason_kdv_orani": "20",
                # fason_kdv_dahil işaretsiz (KDV hariç)
            },
            follow_redirects=True,
        )
        assert r_comp.status_code == 200

        with TestSession() as s:
            em = s.get(UretimEmirleri, em_id)
            assert em is not None
            # Blok net $13.200 + Fason net $10.160,64 = $23.360,64 (KDV kesinlikle dahil değil!)
            assert em.kaynak_blok_maliyet_usd == Decimal("13200.00")
            assert em.fason_net_usd == Decimal("10160.64")
            assert em.toplam_maliyet_usd == Decimal("23360.64")

            # Fasoncu carisine KDV dahil brüt $12.192,77 işlenmiş olmalı
            ch_fsn = s.get(CariHareketleri, em.cari_hareket_id)
            assert ch_fsn is not None
            assert ch_fsn.alacak == Decimal("12192.77")

            # En Büyük Kalan (Largest Remainder) dağıtımı: 65 plakanın tamamı 73,57 $/m², toplam tam $23.360,64
            slabs = list(
                s.scalars(
                    select(StokLotlari)
                    .where(StokLotlari.kaynak_lot_id == blok_d_id)
                    .order_by(StokLotlari.plaka_sira_no.asc())
                ).all()
            )
            assert len(slabs) == 65
            assert all(sl.birim_maliyet == Decimal("73.57") for sl in slabs)
            costs = list(
                s.scalars(
                    select(StokMaliyetKalemleri).where(
                        StokMaliyetKalemleri.stok_lot_id.in_([sl.id for sl in slabs])
                    )
                ).all()
            )
            assert sum((c.usd_karsiligi for c in costs), Decimal("0.00")) == Decimal("23360.64")

    def test_zero_start_and_excluded_broken_slabs_numbering_and_cost_allocation(
        self, uretim_env
    ) -> None:
        _, client, TestSession, ids = uretim_env

        # BUL901 bloğunu kesime ver (blok maliyeti: $3.500,00 USD)
        r_new = client.post(
            "/uretim/yeni",
            data={
                "kaynak_blok_id": str(ids["blok1_id"]),
                "uretim_tipi": "FASON",
                "fason_cari_id": str(ids["fasoncu_id"]),
                "hedef_depo_id": str(ids["depo_plaka_id"]),
                "hedef_kalinlik_cm": "2,00",
                "hedef_yuzey": "CİLALI",
                "baslangic_tarihi": "2026-12-13",
                "baslangic_plaka_no": "0",
            },
            follow_redirects=False,
        )
        assert r_new.status_code == 302
        with TestSession() as s:
            em = s.scalar(select(UretimEmirleri).where(UretimEmirleri.kaynak_blok_id == ids["blok1_id"]))
            assert em is not None
            assert em.baslangic_plaka_no == 0
            em_id = em.id

        # Detay ekranında başlangıç no ve hariç tutulan inputları görünmeli
        det_before = client.get(f"/uretim/{em_id}")
        assert det_before.status_code == 200
        assert "baslangic_plaka_no" in det_before.text
        assert "haric_plaka_nolari" in det_before.text
        assert "ucSlabNumberPreview" in det_before.text

        # Negatif başlangıç veya negatif hariç no reddedilmeli
        r_neg = client.post(
            f"/uretim/{em_id}/tamamla",
            data={
                "tamamlanma_tarihi": "2026-12-13",
                "baslangic_plaka_no": "-1",
                "haric_plaka_nolari": "5, -7",
                "plaka_boy_cm[]": ["295"],
                "plaka_yukseklik_cm[]": ["185"],
                "plaka_kalinlik_cm[]": ["2,00"],
                "plaka_adet[]": ["30"],
            },
            follow_redirects=True,
        )
        assert r_neg.status_code == 200
        with TestSession() as s:
            assert s.get(UretimEmirleri, em_id).durum == "KESİMDE"

        # Başlangıç No = 0, Hariç Tutulan = 5,7,8,21,25,26,31, Sağlam Adet = 30
        # Fason: 24.000 TRY %20 KDV dahil -> Net 20.000 TRY ($500 USD @ 40,0000)
        # Toplam maliyet: $3.500 + $500 = $4.000,00 USD -> yalnızca 30 sağlam plakaya dağıtılmalı
        r_ok = client.post(
            f"/uretim/{em_id}/tamamla",
            data={
                "tamamlanma_tarihi": "2026-12-13",
                "baslangic_plaka_no": "0",
                "haric_plaka_nolari": "5,7,8,21,25,26,31",
                "plaka_boy_cm[]": ["295"],
                "plaka_yukseklik_cm[]": ["185"],
                "plaka_kalinlik_cm[]": ["2,00"],
                "plaka_adet[]": ["30"],
                "fason_fatura_no": "FSN-SKIP-01",
                "fason_tutar": "24.000,00",
                "fason_para_birimi": "TRY",
                "fason_kdv_orani": "20",
                "fason_kdv_dahil": "on",
            },
            follow_redirects=True,
        )
        assert r_ok.status_code == 200
        assert "BUL901-00" in r_ok.text
        assert "BUL901-36" in r_ok.text
        assert "5, 7, 8, 21, 25, 26, 31" in r_ok.text

        excluded = {5, 7, 8, 21, 25, 26, 31}
        expected_nums = [n for n in range(0, 37) if n not in excluded]
        assert len(expected_nums) == 30

        with TestSession() as s:
            em = s.get(UretimEmirleri, em_id)
            assert em is not None
            assert em.durum == "TAMAMLANDI"
            assert em.baslangic_plaka_no == 0
            assert em.haric_plaka_nolari == "5, 7, 8, 21, 25, 26, 31"
            assert em.toplam_uretilen_adet == 30
            # 30 × 5,458 m² = 163,740 m²
            assert em.toplam_uretilen_m2 == Decimal("163.740")
            assert em.toplam_maliyet_usd == Decimal("4000.00")

            slabs = list(
                s.scalars(
                    select(StokLotlari)
                    .where(StokLotlari.kaynak_lot_id == ids["blok1_id"])
                    .order_by(StokLotlari.plaka_sira_no.asc())
                ).all()
            )
            assert len(slabs) == 30
            assert [sl.plaka_sira_no for sl in slabs] == expected_nums
            assert [sl.lot_no for sl in slabs] == [f"BUL901-{n:02d}" for n in expected_nums]
            assert slabs[0].display_code == "BUL901-00"
            for bad_n in excluded:
                assert f"BUL901-{bad_n:02d}" not in {sl.lot_no for sl in slabs}

            # Toplam $4.000,00 USD tam olarak 30 sağlam plakaya dağıtılmış olmalı
            costs = list(
                s.scalars(
                    select(StokMaliyetKalemleri).where(
                        StokMaliyetKalemleri.stok_lot_id.in_([sl.id for sl in slabs])
                    )
                ).all()
            )
            assert len(costs) == 30
            assert sum((c.usd_karsiligi for c in costs), Decimal("0.00")) == Decimal("4000.00")

            # Blok yaşam döngüsü hareketinde hariç tutulan numaralar kayıtlı olmalı
            tuketim = s.scalar(
                select(StokHareketleri).where(
                    StokHareketleri.lot_id == ids["blok1_id"],
                    StokHareketleri.hareket_tipi == "Üretim Tüketimi",
                )
            )
            assert tuketim is not None
            assert "5, 7, 8, 21, 25, 26, 31" in (tuketim.aciklama or "")

        # Blok detay zaman çizelgesinde hariç tutulan numaralar görünmeli
        blok_det = client.get(f"/stok/lot/{ids['blok1_id']}")
        assert blok_det.status_code == 200
        assert "BUL901-00" in blok_det.text
        assert "Hariç Tutulan: 5, 7, 8, 21, 25, 26, 31" in blok_det.text

        # Başlangıç numarası hariç tutulanların içindeyse otomatik bir sonraki uygun numaradan başlamalı
        r_new2 = client.post(
            "/uretim/yeni",
            data={
                "kaynak_blok_id": str(ids["blok2_id"]),
                "uretim_tipi": "KENDI_TESIS",
                "hedef_depo_id": str(ids["depo_plaka_id"]),
                "hedef_kalinlik_cm": "2,00",
                "hedef_yuzey": "HONLU",
                "baslangic_tarihi": "2026-12-13",
            },
            follow_redirects=False,
        )
        assert r_new2.status_code == 302
        with TestSession() as s:
            em2 = s.scalar(select(UretimEmirleri).where(UretimEmirleri.kaynak_blok_id == ids["blok2_id"]))
            assert em2 is not None
            em2_id = em2.id

        r_ok2 = client.post(
            f"/uretim/{em2_id}/tamamla",
            data={
                "tamamlanma_tarihi": "2026-12-13",
                "baslangic_plaka_no": "5",
                "haric_plaka_nolari": "5, 6",
                "plaka_boy_cm[]": ["250"],
                "plaka_yukseklik_cm[]": ["160"],
                "plaka_kalinlik_cm[]": ["2,00"],
                "plaka_adet[]": ["3"],
            },
            follow_redirects=True,
        )
        assert r_ok2.status_code == 200
        with TestSession() as s:
            slabs2 = list(
                s.scalars(
                    select(StokLotlari)
                    .where(StokLotlari.kaynak_lot_id == ids["blok2_id"])
                    .order_by(StokLotlari.plaka_sira_no.asc())
                ).all()
            )
            assert [sl.lot_no for sl in slabs2] == ["BUL902-07", "BUL902-08", "BUL902-09"]
