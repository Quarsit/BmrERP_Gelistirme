"""İş Ortaklıkları modülü kabul testleri: saf hesap çekirdeği, anapara yöntemleri, zarar/vergi, maliyet katkısı,
atomik iş bağlama (409), Cariye İşle/Geri Al, TCMB 10 gün kur araması ve Fail-Closed RBAC."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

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
    DenetimKayitlari,
    Depolar,
    DovizKurlari,
    Firmalar,
    TasCinsleri,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.ortaklik.models import OrtaklikIsleri, Ortakliklar
from modules.ortaklik.services import (
    add_dagitim,
    add_sermaye,
    add_vergi,
    delete_ortaklik,
    ortaklik_hesap,
    post_dagitim_to_cari,
    revert_dagitim_from_cari,
    save_ortaklik,
)
from modules.stok.services import check_lot_delete_blockers, create_structured_stock_entry


@pytest.fixture()
def ortaklik_env(monkeypatch):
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
        tas = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert firma is not None and tas is not None

        ortak_cari = Cariler(
            cari_kodu="CRI-ORT1",
            unvan="EGE ORTAK YATIRIM A.Ş.",
            cari_tipi="DİĞER",
            ulke="TÜRKİYE",
            para_birimi="USD",
            aktif=True,
        )
        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-ORT",
            depo_adi="ORTAKLIK DEPOSU",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        # 10 gün arama testi için 2026-11-05 TCMB kuru
        kur = DovizKurlari(
            tarih=date(2026, 11, 5),
            usd_alis=Decimal("35.0000"),
            usd_satis=Decimal("35.1000"),
            eur_alis=Decimal("38.5000"),
            eur_satis=Decimal("38.6000"),
        )
        s.add_all([ortak_cari, depo, kur])
        s.flush()

        lots1, errs1 = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "blok_no": "BLK-O1",
                "fiyatlandirma_birimi": "TON",
                "tonaj": "20,000",
                "boy_cm": "250",
                "yukseklik_cm": "150",
                "genislik_cm": "150",
                "birim_agirlik": "2,70",
                "alis_fiyati": "100,00",
                "para_birimi": "USD",
            },
            firma_id=firma.id,
        )
        lots2, errs2 = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "depo_id": str(depo.id),
                "tas_cinsi_id": str(tas.id),
                "blok_no": "BLK-O2",
                "fiyatlandirma_birimi": "TON",
                "tonaj": "15,000",
                "boy_cm": "220",
                "yukseklik_cm": "140",
                "genislik_cm": "140",
                "birim_agirlik": "2,70",
                "alis_fiyati": "100,00",
                "para_birimi": "USD",
            },
            firma_id=firma.id,
        )
        assert not errs1 and not errs2
        s.commit()

        ids = {
            "firma_id": firma.id,
            "ortak_cari_id": ortak_cari.id,
            "lot1_id": lots1[0].id,
            "lot2_id": lots2[0].id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login(client, username: str, password: str, firma_id: int) -> None:
    assert client.post("/auth/login", data={"kullanici_adi": username, "sifre": password}).status_code == 302
    assert client.post("/auth/firma-sec", data={"firma_id": str(firma_id)}).status_code == 302


class TestOrtaklikPureMathAcceptance:
    def test_1_basic_settlement_calculation(self, ortaklik_env) -> None:
        """1) 48.000 ciro, 30.300 maliyet, %60/%40, önce iade, %25 kâr vergisi + 850 sabit
        -> Net kâr 12.425, ortağa ödenecek 35.270, 10.000 dağıtımdan sonra bakiye 25.270."""
        _, TestSession, ids = ortaklik_env
        with TestSession() as s:
            ort, errs = save_ortaklik(
                s,
                {
                    "ad": "Temel Hesap Ortaklığı",
                    "ortak_cari_id": str(ids["ortak_cari_id"]),
                    "bizim_pay": "60",
                    "ortak_pay": "40",
                    "doviz": "USD",
                    "anapara_yontemi": "once_iade",
                    "baslangic": "2026-11-05",
                },
                firma_id=ids["firma_id"],
            )
            assert not errs and ort is not None

            # Ortak 30.300 anapara koydu
            _, s_err, _ = add_sermaye(
                s, ort, {"taraf": "ortak", "yon": "koydu", "tutar": "30300,00", "doviz": "USD", "tarih": "2026-11-05"}
            )
            assert s_err is None
            # %25 kâr vergisi + 850 sabit vergi
            _, v1_err = add_vergi(s, ort, {"ad": "Kurumlar Vergisi", "matrah_tipi": "kar", "oran": "25", "durum": "kesinlesti"})
            _, v2_err = add_vergi(s, ort, {"ad": "Damga / Sabit", "matrah_tipi": "sabit", "tutar": "850,00", "durum": "odendi"})
            assert v1_err is None and v2_err is None
            # 10.000 dağıtım
            _, d_err, _ = add_dagitim(
                s, ort, {"taraf": "ortak", "tutar": "10000,00", "doviz": "USD", "tarih": "2026-11-05"}
            )
            assert d_err is None

            reloaded = s.get(Ortakliklar, ort.id)
            assert reloaded is not None
            h = ortaklik_hesap(
                s,
                reloaded,
                override_ciro=Decimal("48000.00"),
                override_maliyet=Decimal("30300.00"),
            )
            assert h["brut_kar"] == Decimal("17700.00")
            assert h["toplam_vergi"] == Decimal("5275.00")
            assert h["net_kar"] == Decimal("12425.00")
            assert h["ortak_kar_payi"] == Decimal("4970.00")
            assert h["ortak_odenecek"] == Decimal("35270.00")
            assert h["ortak_dagitilan"] == Decimal("10000.00")
            assert h["ortak_bakiye"] == Decimal("25270.00")

    def test_2_principal_method_does_not_change_net_profit(self, ortaklik_env) -> None:
        """2) 10.000 ciro, 6.000 maliyet, %50/%50, ortak 6.000 -> Ayrı: 2.000, Önce iade: 8.000, Net kâr her ikisinde 4.000."""
        _, TestSession, ids = ortaklik_env
        with TestSession() as s:
            ort, errs = save_ortaklik(
                s,
                {
                    "ad": "Anapara Yöntemi Testi",
                    "ortak_ad": "ALİ ORTAK",
                    "bizim_pay": "50",
                    "ortak_pay": "50",
                    "doviz": "USD",
                    "anapara_yontemi": "ayri",
                },
                firma_id=ids["firma_id"],
            )
            assert not errs and ort is not None
            add_sermaye(s, ort, {"taraf": "ortak", "yon": "koydu", "tutar": "6000,00", "doviz": "USD", "tarih": "2026-11-05"})

            reloaded = s.get(Ortakliklar, ort.id)
            assert reloaded is not None
            h_ayri = ortaklik_hesap(s, reloaded, override_ciro=Decimal("10000.00"), override_maliyet=Decimal("6000.00"))
            assert h_ayri["net_kar"] == Decimal("4000.00")
            assert h_ayri["ortak_odenecek"] == Decimal("2000.00")

            reloaded.anapara_yontemi = "once_iade"
            h_iade = ortaklik_hesap(s, reloaded, override_ciro=Decimal("10000.00"), override_maliyet=Decimal("6000.00"))
            assert h_iade["net_kar"] == Decimal("4000.00")
            assert h_iade["ortak_odenecek"] == Decimal("8000.00")

    def test_3_no_profit_tax_on_loss_and_shared_loss(self, ortaklik_env) -> None:
        """3) 4.000 ciro, 7.000 maliyet -> Vergi 0, Net kâr -3.000, ortak payı -1.500."""
        _, TestSession, ids = ortaklik_env
        with TestSession() as s:
            ort, _ = save_ortaklik(
                s,
                {
                    "ad": "Zarar Testi",
                    "ortak_ad": "VELİ ORTAK",
                    "bizim_pay": "50",
                    "ortak_pay": "50",
                    "doviz": "USD",
                    "anapara_yontemi": "ayri",
                },
                firma_id=ids["firma_id"],
            )
            assert ort is not None
            add_vergi(s, ort, {"ad": "Kâr Vergisi", "matrah_tipi": "kar", "oran": "25", "durum": "tahmini"})
            reloaded = s.get(Ortakliklar, ort.id)
            assert reloaded is not None
            h = ortaklik_hesap(s, reloaded, override_ciro=Decimal("4000.00"), override_maliyet=Decimal("7000.00"))
            assert h["toplam_vergi"] == Decimal("0.00")
            assert h["net_kar"] == Decimal("-3000.00")
            assert h["ortak_kar_payi"] == Decimal("-1500.00")
            assert any("Tahmini" in u for u in h["uyarilar"])

    def test_4_cost_contribution_and_cash_identity(self, ortaklik_env) -> None:
        """4) 50.000 ciro, 32.000 maliyet içinde 12.000 Milestone fasonu, ortak 20.000 -> Ortak 29.000, Milestone 21.000."""
        _, TestSession, ids = ortaklik_env
        with TestSession() as s:
            ort, _ = save_ortaklik(
                s,
                {
                    "ad": "Maliyet Katkısı & Nakit Denkliği",
                    "ortak_ad": "ORTAK X",
                    "bizim_pay": "50",
                    "ortak_pay": "50",
                    "doviz": "USD",
                    "anapara_yontemi": "once_iade",
                },
                firma_id=ids["firma_id"],
            )
            assert ort is not None
            add_sermaye(s, ort, {"taraf": "ortak", "yon": "koydu", "tutar": "20000,00", "doviz": "USD", "tarih": "2026-11-05"})
            add_sermaye(
                s,
                ort,
                {
                    "taraf": "biz",
                    "yon": "koydu",
                    "kaynak_tip": "MALIYET",
                    "tutar": "12000,00",
                    "doviz": "USD",
                    "tarih": "2026-11-05",
                    "aciklama": "Milestone Fason Katkısı",
                },
            )
            reloaded = s.get(Ortakliklar, ort.id)
            assert reloaded is not None
            h = ortaklik_hesap(s, reloaded, override_ciro=Decimal("50000.00"), override_maliyet=Decimal("32000.00"))
            assert h["ortak_odenecek"] == Decimal("29000.00")
            assert h["biz_odenecek"] == Decimal("21000.00")
            # Nakit denkliği: taraflarin_katkilari + brut_kar + maliyetin_katki_disi_kalani == ciro
            assert (
                h["taraflarin_katkilari"] + h["brut_kar"] + h["maliyetin_katki_disi_kalani"]
                == h["ciro"]
            )


class TestOrtaklikAtomicityCariTcmbAndRbac:
    def test_5_double_link_409_atomic_batch_and_lot_delete_protection(self, ortaklik_env) -> None:
        """5) Çift bağlama (409), toplu bağlamada tek sorunlu (409, hiçbiri bağlanmaz) ve bağlı lot silme koruması."""
        app, TestSession, ids = ortaklik_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        o1 = client.post(
            "/api/ortaklik",
            json={"ad": "Ortaklık A", "ortak_ad": "A", "bizim_pay": "50", "ortak_pay": "50", "doviz": "USD"},
        ).get_json()["ortaklik"]["id"]
        o2 = client.post(
            "/api/ortaklik",
            json={"ad": "Ortaklık B", "ortak_ad": "B", "bizim_pay": "50", "ortak_pay": "50", "doviz": "USD"},
        ).get_json()["ortaklik"]["id"]

        # lot1 -> Ortaklık A'ya bağlanır (201)
        r_ok = client.post(
            f"/api/ortaklik/{o1}/is",
            json={"items": [{"kaynak_tip": "BLOK", "kaynak_id": ids["lot1_id"]}]},
        )
        assert r_ok.status_code == 201

        # lot1 tekrar Ortaklık B'ye bağlanamaz (409)
        r_dup = client.post(
            f"/api/ortaklik/{o2}/is",
            json={"items": [{"kaynak_tip": "BLOK", "kaynak_id": ids["lot1_id"]}]},
        )
        assert r_dup.status_code == 409

        # Toplu bağlama: lot2 (temiz) + lot1 (çakışmalı) -> 409 ve lot2 de bağlanmamalı (atomik red!)
        r_batch = client.post(
            f"/api/ortaklik/{o2}/is",
            json={
                "items": [
                    {"kaynak_tip": "BLOK", "kaynak_id": ids["lot2_id"]},
                    {"kaynak_tip": "BLOK", "kaynak_id": ids["lot1_id"]},
                ]
            },
        )
        assert r_batch.status_code == 409
        assert len(r_batch.get_json()["sorunlular"]) == 1

        with TestSession() as s:
            o2_jobs = list(s.scalars(select(OrtaklikIsleri).where(OrtaklikIsleri.ortaklik_id == o2)).all())
            assert o2_jobs == []

            # Bağlı lot silme koruması devreye girmeli
            from modules.stok.models import StokLotlari

            lot1 = s.get(StokLotlari, ids["lot1_id"])
            assert lot1 is not None
            blockers = check_lot_delete_blockers(s, lot1)
            assert any("iş ortaklığına bağlı" in b for b in blockers)

    def test_6_cari_post_revert_and_delete_protection_409(self, ortaklik_env) -> None:
        """6) Cariye İşle -> alacak kaydı & bakiye artışı; silme koruması 409; Geri Al -> CariHareketleri iptal (pasif) edilir."""
        _, TestSession, ids = ortaklik_env
        with TestSession() as s:
            ort, _ = save_ortaklik(
                s,
                {
                    "ad": "Cari Entegrasyon Ortaklığı",
                    "ortak_cari_id": str(ids["ortak_cari_id"]),
                    "bizim_pay": "50",
                    "ortak_pay": "50",
                    "doviz": "USD",
                },
                firma_id=ids["firma_id"],
            )
            assert ort is not None
            dag, err, _ = add_dagitim(
                s, ort, {"taraf": "ortak", "tutar": "5000,00", "doviz": "USD", "tarih": "2026-11-05"}
            )
            assert err is None and dag is not None

            ok_p, _, st_p = post_dagitim_to_cari(s, ort, dag.id)
            assert ok_p is True and st_p == 200
            assert dag.cari_hareket_id is not None
            hrk_id = dag.cari_hareket_id

            # CariHareketleri ve CariFirmaBakiyeleri oluşmuş olmalı
            hrk = s.get(CariHareketleri, hrk_id)
            assert hrk is not None and hrk.alacak == Decimal("5000.00")
            bak = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["ortak_cari_id"],
                    CariFirmaBakiyeleri.para_birimi == "USD",
                )
            )
            assert bak is not None and bak.alacak_toplami == Decimal("5000.00")

            # Cariye işlenmiş dağıtımı olan ortaklık silinemez (409)
            reloaded = s.get(Ortakliklar, ort.id)
            assert reloaded is not None
            ok_del, _, st_del = delete_ortaklik(s, reloaded)
            assert ok_del is False and st_del == 409

            # Geri Al -> CariHareketleri fiziksel silinmez, pasif/İPTAL yapılır ve bakiye sıfırlanır
            ok_rev, _, st_rev = revert_dagitim_from_cari(s, reloaded, dag.id)
            assert ok_rev is True and st_rev == 200
            hrk_rev = s.get(CariHareketleri, hrk_id)
            assert hrk_rev is not None and hrk_rev.aktif is False and hrk_rev.durum == "İPTAL"
            assert dag.cari_hareket_id is None
            s.refresh(bak)
            assert bak.alacak_toplami == Decimal("0.00")

            # Denetim kayıtları oluşmuş olmalı
            audits = list(
                s.scalars(select(DenetimKayitlari).where(DenetimKayitlari.modul == "ORTAKLIK")).all()
            )
            assert len(audits) >= 3

    def test_7_tcmb_10_day_lookback_and_missing_rate_error(self, ortaklik_env) -> None:
        """7) Geçmiş tarihli EUR sermaye 10 günlük TCMB kurunu bulur; 10 günden uzaksa hata döner (1.0000 varsaymaz)."""
        _, TestSession, ids = ortaklik_env
        with TestSession() as s:
            ort, _ = save_ortaklik(
                s,
                {"ad": "TCMB Test Ortaklığı", "ortak_ad": "EUR ORTAK", "bizim_pay": "50", "ortak_pay": "50", "doviz": "USD"},
                firma_id=ids["firma_id"],
            )
            assert ort is not None

            # 2026-11-10 -> 5 gün önce (2026-11-05) TCMB kuru var: EUR=38.50 / USD=35.00 = 1.1000
            rec, err, status = add_sermaye(
                s, ort, {"taraf": "ortak", "yon": "koydu", "tutar": "1000,00", "doviz": "EUR", "tarih": "2026-11-10"}
            )
            assert err is None and status == 201 and rec is not None
            assert rec.kur == Decimal("1.1000")

            # 2026-08-01 -> 10 gün içinde hiç TCMB kuru yok -> HATA dönmeli (1.0000 varsayılmaz!)
            rec_bad, err_bad, status_bad = add_sermaye(
                s, ort, {"taraf": "ortak", "yon": "koydu", "tutar": "1000,00", "doviz": "EUR", "tarih": "2026-08-01"}
            )
            assert rec_bad is None and status_bad == 400 and err_bad is not None
            assert "TCMB" in err_bad

    def test_8_rbac_blocks_user_without_karlilik_permission_and_hub_renders_card(
        self, ortaklik_env
    ) -> None:
        """8) Kârlılık yetkisi olmayan kullanıcı /ortaklik ve /api/ortaklik erişiminde 403 alır; ADMIN tam erişir."""
        app, TestSession, ids = ortaklik_env

        with TestSession() as s:
            u, errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "DEPO_NO_KAR",
                    "ad_soyad": "DEPO KULLANICISI",
                    "sifre": "123456",
                    "birim": "SEVKIYAT",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
                izinli_hublar=["sevkiyat"],
                izinli_kartlar=["sevkiyat-konteyner"],
            )
            assert not errs and u is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=u,
                firma_id=ids["firma_id"],
                rol_adi="DEPO",
                form={"perm_stok_okuma": "on", "perm_sevkiyat_okuma": "on"},
            )

        # Kısıtlı kullanıcı -> 403
        c_user = app.test_client()
        _login(c_user, "DEPO_NO_KAR", "123456", ids["firma_id"])
        assert c_user.get("/ortaklik").status_code == 403
        assert c_user.get("/api/ortaklik").status_code == 403

        # ADMIN -> Yönetim Panosu + /ortaklik + Sermaye modal metinleri + Excel export + Ekstre 200
        c_admin = app.test_client()
        _login(c_admin, "ADMIN", "123456", ids["firma_id"])
        assert "İş Ortaklıkları" in c_admin.get("/hub/yonetim-panosu").text
        idx_html = c_admin.get("/ortaklik").text
        assert "Sermaye hareketi" in idx_html
        assert "Kim koydu, kim geri aldı." in idx_html
        assert "Biz (Milestone)" in idx_html
        assert "Geri aldı" in idx_html
        assert "o günün TCMB kuruyla" in idx_html

        exp = c_admin.get("/ortaklik/export?format=excel")
        assert exp.status_code == 200 and "spreadsheetml" in exp.content_type

        # Ekstre sayfasında mikro-açıklama, Geri aldı ve orijinal tutar + TCMB kuru görünmeli
        ort_id = c_admin.post(
            "/api/ortaklik",
            json={"ad": "Ekstre FX Ortaklığı", "ortak_ad": "FX ORTAK", "bizim_pay": "50", "ortak_pay": "50", "doviz": "USD"},
        ).get_json()["ortaklik"]["id"]
        c_admin.post(
            f"/api/ortaklik/{ort_id}/sermaye",
            json={"taraf": "biz", "yon": "iade", "tutar": "1000,00", "doviz": "EUR", "tarih": "2026-11-10"},
        )
        eks_html = c_admin.get(f"/ortaklik/{ort_id}/ekstre").text
        assert "KATKILAR — SERMAYE VE ÖDENEN GİDERLER" in eks_html
        assert "kimden çıktığını" in eks_html
        assert "Geri aldı" in eks_html
        assert "Girilen:" in eks_html
        assert "1,1000" in eks_html
