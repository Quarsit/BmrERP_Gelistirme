"""Merkezi Tanımlamalar paneli, dinamik KDV/Tevkifat/Incoterms/Ödeme bağlantısı ve kompakt form testleri."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    Cariler,
    DenetimKayitlari,
    Depolar,
    Firmalar,
    KdvOranlari,
    Kullanicilar,
    OdemeSekilleri,
    TasCinsleri,
    TeslimSekilleri,
    TevkifatOranlari,
    YuzeyIslemleri,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.siparis.services import validate_and_save_siparis
from modules.stok.services import create_structured_stock_entry

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def tanim_env(monkeypatch):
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
        tas = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert f1 is not None and admin is not None and tas is not None

        musteri = Cariler(
            cari_kodu="CRI-TR1",
            unvan="ANADOLU MERMER İNŞAAT A.Ş.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            sehir="İSTANBUL",
            para_birimi="TRY",
            aktif=True,
        )
        s.add(musteri)
        s.commit()

        ids = {
            "f1_id": f1.id,
            "admin_id": admin.id,
            "musteri_id": musteri.id,
            "tas_id": tas.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


class TestFioriUxAuditSkillAndFormOrder:
    def test_fiori_ux_audit_skill_exists_and_referenced_in_agents(self) -> None:
        skill_path = PROJECT_ROOT / ".agent" / "skills" / "fiori-ux-audit" / "SKILL.md"
        assert skill_path.exists()
        skill_text = skill_path.read_text(encoding="utf-8")
        assert "SAP Fiori Compact Density" in skill_text
        agents_text = (PROJECT_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        assert "fiori-ux-audit" in agents_text

    def test_siparis_form_uses_compact_density_and_1_2_3_4_workflow_order(self, tanim_env) -> None:
        app, _, ids = tanim_env
        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        resp = client.get("/siparis/yeni")
        assert resp.status_code == 200
        html = resp.text

        assert 'class="fiori-compact"' in html
        pos1 = html.index("1. Belge Bilgileri ve Müşteri Seçimi")
        pos2 = html.index("2. Sipariş Kalemleri")
        pos3 = html.index("3. Finansal Toplamlar, Vergi / Satış Rejimi ve Ödeme Koşulları")
        pos4 = html.index("4. İhracat &amp; Lojistik Şartları")
        assert pos1 < pos2 < pos3 < pos4

        # Ödeme Şekli ve Genel Notlar 3. bölüm içinde (4. bölümden önce) olmalı
        pos_odeme = html.index('id="odeme_sekli"')
        pos_notlar = html.index('id="genel_notlar"')
        pos_ihracat_sec = html.index('id="ihracatLojistikSection"')
        assert pos3 < pos_odeme < pos_ihracat_sec
        assert pos3 < pos_notlar < pos_ihracat_sec
        assert pos_ihracat_sec < html.index('id="teslim_sekli"')


class TestCentralizedTanimlamalarAndDynamicSiparisIntegration:
    def test_seed_defaults_and_all_6_tabs_render(self, tanim_env) -> None:
        app, TestSession, ids = tanim_env
        with TestSession() as s:
            assert len(s.scalars(select(KdvOranlari)).all()) >= 4
            assert len(s.scalars(select(TevkifatOranlari)).all()) >= 6
            assert len(s.scalars(select(TeslimSekilleri)).all()) >= 6
            assert len(s.scalars(select(OdemeSekilleri)).all()) >= 4

        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        for tab in ("kdv", "tevkifat", "tas-cinsleri", "yuzey-islemleri", "teslim-sekilleri", "odeme-sekilleri"):
            r = client.get(f"/tanimlamalar/?tab={tab}")
            assert r.status_code == 200
            assert "Merkezi Parametre" in r.text

    def test_custom_dynamic_rates_work_in_siparis_and_passive_preserves_history(
        self, tanim_env
    ) -> None:
        app, TestSession, ids = tanim_env
        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        # 1) Yeni %18 KDV, 8/10 Tevkifat, DAP Incoterm ve 30 GÜN VADELİ ödeme ekle
        assert (
            client.post(
                "/tanimlamalar/kdv/kaydet",
                data={"oran": "18,00", "aciklama": "%18 ÖZEL KDV", "sira_no": "15"},
                follow_redirects=True,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/tanimlamalar/tevkifat/kaydet",
                data={"kesir_kodu": "8/10", "pay": "8", "payda": "10", "aciklama": "8/10 ÖZEL TEVKİFAT"},
                follow_redirects=True,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/tanimlamalar/teslim-sekilleri/kaydet",
                data={"kod": "DAP", "aciklama": "DELIVERED AT PLACE"},
                follow_redirects=True,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/tanimlamalar/odeme-sekilleri/kaydet",
                data={"ad": "30 GÜN VADELİ", "aciklama": "FATURA TARİHİNDEN 30 GÜN"},
                follow_redirects=True,
            ).status_code
            == 200
        )

        # Yeni sipariş formu tüm bu yeni dinamik parametreleri göstermeli
        form_html = client.get("/siparis/yeni").text
        assert "%18 ÖZEL KDV" in form_html
        assert "8/10" in form_html
        assert "DAP" in form_html
        assert "30 GÜN VADELİ" in form_html

        # 2) Yeni dinamik %18 KDV + 8/10 Tevkifat ile sipariş oluştur
        with TestSession() as s:
            sip, errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "KESİN SİPARİŞ",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "TRY",
                    "satis_turu": "TEVKIFATLI",
                    "kdv_orani": "18",
                    "tevkifat_orani": "8/10",
                    "odeme_sekli": "30 GÜN VADELİ",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "boy_cm": "250",
                        "yukseklik_cm": "200",
                        "adet": "20",  # 100 m²
                        "birim": "M2",
                        "birim_fiyat": "100,00",  # matrah = 10.000
                    }
                ],
            )
            assert errs == [] and sip is not None
            # 10.000 * 18% = 1.800; 8/10 tevkif = 1.440; cariye yansıyan KDV = 360; cari borç = 10.360
            assert sip.hesaplanan_kdv == Decimal("1800.00")
            assert sip.tevkif_edilen_kdv == Decimal("1440.00")
            assert sip.cariye_yansiyan_kdv == Decimal("360.00")
            assert sip.cari_borc_tutari == Decimal("10360.00")
            sip_id = sip.id

            kdv18 = s.scalar(select(KdvOranlari).where(KdvOranlari.oran == Decimal("18.00")))
            assert kdv18 is not None
            kdv18_id = kdv18.id

        # 3) %18 KDV'yi pasife al -> yeni formda GİZLENİR, ancak geçmiş siparişin düzenleme ekranı bozulmaz!
        client.post(f"/tanimlamalar/kdv/{kdv18_id}/durum", follow_redirects=True)
        assert "%18 ÖZEL KDV" not in client.get("/siparis/yeni").text
        edit_html = client.get(f"/siparis/{sip_id}/duzenle").text
        assert "(Pasif)" in edit_html

    def test_tanimlamalar_rbac_blocks_readonly_and_unauthorized_users(self, tanim_env) -> None:
        app, TestSession, ids = tanim_env
        with TestSession() as s:
            ro_u, _ = validate_and_save_kullanici(
                s,
                {"kullanici_adi": "TANIM_OKU", "ad_soyad": "TANIM İZLEYİCİ", "sifre": "1234", "aktif": "on"},
                can_grant_sysadmin=False,
            )
            assert ro_u is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=ro_u,
                firma_id=ids["f1_id"],
                rol_adi="İZLEYİCİ",
                form={"perm_master_data_okuma": "on"},
            )
            no_u, _ = validate_and_save_kullanici(
                s,
                {"kullanici_adi": "TANIM_YOK", "ad_soyad": "YETKİSİZ", "sifre": "1234", "aktif": "on"},
                can_grant_sysadmin=False,
            )
            assert no_u is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=no_u,
                firma_id=ids["f1_id"],
                rol_adi="DEPO",
                form={"perm_stok_okuma": "on"},
            )

        c_ro = app.test_client()
        c_ro.post("/auth/login", data={"kullanici_adi": "TANIM_OKU", "sifre": "1234"})
        c_ro.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})
        assert c_ro.get("/tanimlamalar/").status_code == 200
        assert c_ro.post("/tanimlamalar/kdv/kaydet", data={"oran": "5", "aciklama": "X"}).status_code == 403

        c_no = app.test_client()
        c_no.post("/auth/login", data={"kullanici_adi": "TANIM_YOK", "sifre": "1234"})
        c_no.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})
        assert c_no.get("/tanimlamalar/").status_code == 403

    def test_smart_protected_delete_allows_unused_and_blocks_used_definitions(
        self, tanim_env
    ) -> None:
        app, TestSession, ids = tanim_env
        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        # 1) Tüm sekmelerde 'Sil' butonu ve onay diyalogu görünür olmalı
        for tab_code in (
            "kdv",
            "tevkifat",
            "tas-cinsleri",
            "yuzey-islemleri",
            "teslim-sekilleri",
            "odeme-sekilleri",
            "firma-kisaltmalari",
        ):
            page = client.get(f"/tanimlamalar/?tab={tab_code}")
            assert page.status_code == 200
            assert "Bu tanım kalıcı olarak silinecek, onaylıyor musunuz?" in page.text

        # 2) Hiç kullanılmamış Taş Cinsi ve Yüzey İşlemi oluştur ve kalıcı sil -> DenetimKayitlari'na yazılmalı
        with TestSession() as s:
            unused_tas = TasCinsleri(ad="GEÇİCİ TEST TAŞI", ozgul_agirlik=Decimal("2.65"), aktif=True)
            unused_yuzey = YuzeyIslemleri(ad="GEÇİCİ TEST YÜZEYİ", aktif=True)
            depo = Depolar(
                firma_id=ids["f1_id"],
                depo_kodu="DEP-T1",
                depo_adi="TEST DEPO",
                depo_tipi="Merkez Depo",
                aktif=True,
            )
            s.add_all([unused_tas, unused_yuzey, depo])
            s.flush()
            unused_tas_id = unused_tas.id
            unused_yuzey_id = unused_yuzey.id

            # TRAVERTEN (ids["tas_id"]) stokta kullanılmış olsun
            lots, errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "BLOK",
                    "depo_id": str(depo.id),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "blok_no": "BLK-DEL-01",
                    "fiyatlandirma_birimi": "TON",
                    "tonaj": "20,000",
                    "boy_cm": "250",
                    "yukseklik_cm": "150",
                    "genislik_cm": "150",
                    "birim_agirlik": "2,70",
                    "alis_fiyati": "100,00",
                    "para_birimi": "USD",
                },
                firma_id=ids["f1_id"],
            )
            assert errs == [] and len(lots) == 1
            s.commit()

        del_tas = client.post(
            f"/tanimlamalar/tas-cinsleri/{unused_tas_id}/sil",
            follow_redirects=True,
        )
        assert del_tas.status_code == 200
        assert "kalıcı olarak silindi" in del_tas.text

        del_yuzey = client.post(
            f"/tanimlamalar/yuzey-islemleri/{unused_yuzey_id}/sil",
            follow_redirects=True,
        )
        assert del_yuzey.status_code == 200
        assert "kalıcı olarak silindi" in del_yuzey.text

        with TestSession() as s:
            assert s.get(TasCinsleri, unused_tas_id) is None
            assert s.get(YuzeyIslemleri, unused_yuzey_id) is None
            audit_rows = list(
                s.scalars(
                    select(DenetimKayitlari).where(
                        DenetimKayitlari.modul == "TANIMLAMALAR",
                        DenetimKayitlari.islem_turu == "SILME",
                    )
                ).all()
            )
            assert len(audit_rows) == 2

        # 3) Stokta kullanılan TRAVERTEN taş cinsi silinememeli ve uyarı mesajı dönmeli
        blocked = client.post(
            f"/tanimlamalar/tas-cinsleri/{ids['tas_id']}/sil",
            follow_redirects=True,
        )
        assert blocked.status_code == 200
        assert "adet aktif/geçmiş kayıtta kullanıldığı için silinemez" in blocked.text
        assert "Pasife Al" in blocked.text

        with TestSession() as s:
            assert s.get(TasCinsleri, ids["tas_id"]) is not None
