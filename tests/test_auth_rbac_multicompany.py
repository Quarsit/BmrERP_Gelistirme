"""Faz 1.5 — Zorunlu Firma Seçimi, Ortak Cari + Firma Bazlı İzole Bakiye/Stok/Kasa ve RBAC testleri."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.accounting import apply_cari_firma_bakiye_delta
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    Cariler,
    Firmalar,
    KasaBanka,
    KullaniciFirmaYetkileri,
    build_default_permissions,
)
from modules.auth.services import (
    save_kullanici_firma_yetki,
    validate_and_save_firma,
    validate_and_save_kullanici,
)
from modules.stok.models import Depolar


@pytest.fixture()
def auth_app(monkeypatch):
    """Gerçek kimlik doğrulama akışını (TEST_BYPASS_AUTH=False) bellek içi SQLite ile test eder."""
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
        s.commit()

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession
    test_engine.dispose()


class TestMandatoryCompanySelectionFlow:
    def test_unauthenticated_redirects_to_login(self, auth_app) -> None:
        app, _ = auth_app
        client = app.test_client()

        resp = client.get("/")
        assert resp.status_code == 302
        assert "/auth/login" in resp.headers["Location"]

    def test_single_company_still_redirects_to_firma_sec_and_shows_admin_actions(
        self, auth_app
    ) -> None:
        app, TestSession = auth_app
        client = app.test_client()

        # Yanlış şifre 401
        bad = client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "yanlis"})
        assert bad.status_code == 401

        # Doğru şifre -> tek firma bile olsa otomatik seçilmeden /auth/firma-sec ekranına yönlenir
        login_resp = client.post(
            "/auth/login",
            data={"kullanici_adi": "admin", "sifre": "123456"},
            follow_redirects=False,
        )
        assert login_resp.status_code == 302
        assert "/auth/firma-sec" in login_resp.headers["Location"]

        # Firma seçilmeden doğrudan / istenirse yine /auth/firma-sec'e döner
        assert "/auth/firma-sec" in client.get("/").headers["Location"]

        # Firma Seçim ekranı firma kartını ve sistem yöneticisi hızlı aksiyonlarını göstermeli
        picker = client.get("/auth/firma-sec")
        assert picker.status_code == 200
        assert "MERMER ERP A.Ş." in picker.text
        assert "Seçili Firma ile Devam Et" in picker.text
        assert "+ Yeni Firma Ekle" in picker.text
        assert "Kullanıcı &amp; Yetki Yönetimi" in picker.text

        with TestSession() as s:
            f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
            assert f1 is not None
            f1_id = f1.id

        # Kullanıcı firmayı seçip devam eder -> Launchpad açılır
        ok = client.post("/auth/firma-sec", data={"firma_id": str(f1_id)}, follow_redirects=True)
        assert ok.status_code == 200
        assert "MERMER ERP A.Ş." in ok.text
        assert "SİSTEM YÖNETİCİSİ" in ok.text
        assert "Modüler Blueprint Mimarisi" not in ok.text
        # Üst Shell Bar rozeti /auth/firma-sec bağlantısı taşımalı
        assert "/auth/firma-sec" in ok.text
        # Ana Sayfa üst menüsünde sadece ana Hub panoları, Muhasebe & Finans Hub'ında ise Döviz Kurları görünmelidir
        nav_end = ok.text.index("</header>")
        assert "MUHASEBE &amp; FİNANS" in ok.text[:nav_end]
        assert "Döviz Kurları" not in ok.text[:nav_end]
        assert "MUHASEBE &amp; FİNANS" in ok.text[nav_end:]
        hub_fin = client.get("/hub/muhasebe-finans")
        assert hub_fin.status_code == 200
        hub_nav_end = hub_fin.text.index("</header>")
        assert "Döviz Kurları" in hub_fin.text[:hub_nav_end]
        assert "Döviz Kurları" in hub_fin.text[hub_nav_end:]

    def test_creating_new_company_auto_grants_yonetici_to_creator(self, auth_app) -> None:
        app, TestSession = auth_app
        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})

        # Sistem yöneticisi firma seçim penceresinden doğrudan yeni firma ekleyebilir
        resp = client.post(
            "/auth/firmalar/yeni",
            data={
                "kod": "FRM-002",
                "unvan": "ANADOLU DIŞ TİCARET A.Ş.",
                "vergi_dairesi": "PAMUKKALE",
                "vergi_no": "9988776655",
                "varsayilan_para_birimi": "EUR",
                "aktif": "on",
            },
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert "ANADOLU DIŞ TİCARET A.Ş." in resp.text

        with TestSession() as s:
            f2 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-002"))
            assert f2 is not None
            yetki = s.scalar(
                select(KullaniciFirmaYetkileri).where(KullaniciFirmaYetkileri.firma_id == f2.id)
            )
            assert yetki is not None and yetki.rol_adi == "YÖNETİCİ"
            assert yetki.can("stok", "yazma") is True

        # Firma seçim ekranında anında görünmeli
        picker = client.get("/auth/firma-sec")
        assert "ANADOLU DIŞ TİCARET A.Ş." in picker.text
        assert "PAMUKKALE" in picker.text


class TestIsolatedCariAndCompanyBalancesAndOps:
    def test_cari_kasa_and_depo_are_strictly_isolated_with_composite_uniqueness(
        self, auth_app
    ) -> None:
        """P0-2: Cariler, KasaBanka ve Depolar firma_id bazında tamamen izole olmalı;
        aynı cari_kodu ('CRI-ANKA') iki farklı firmada bağımsız bakiye ile açılabilmelidir."""
        app, TestSession = auth_app
        with TestSession() as s:
            f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
            f2, _ = validate_and_save_firma(
                s,
                {
                    "kod": "FRM-002",
                    "unvan": "B FİRMASI DIŞ TİCARET A.Ş.",
                    "varsayilan_para_birimi": "TRY",
                    "aktif": "on",
                },
            )
            assert f1 is not None and f2 is not None
            f1_id, f2_id = f1.id, f2.id

        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(f1_id)})

        # Firma A seçiliyken ANKA MERMER carisini aç
        r_cari = client.post(
            "/master-data/cariler/yeni",
            data={
                "cari_kodu": "CRI-ANKA",
                "unvan": "ANKA MERMER SAN. TİC. A.Ş.",
                "cari_rolleri": ["MÜŞTERİ", "TEDARİKÇİ"],
                "ulke": "TÜRKİYE",
                "sehir": "DENİZLİ",
                "para_birimi": "USD",
                "aktif": "on",
            },
            follow_redirects=True,
        )
        assert r_cari.status_code == 200
        assert "ANKA MERMER SAN. TİC. A.Ş." in r_cari.text

        # Firma A altında bir Kasa ve bir Depo oluştur (bunlar izole olmalı!)
        client.post(
            "/master-data/kasa-banka/yeni",
            data={
                "hesap_kodu": "KSA-FA",
                "hesap_adi": "FİRMA A ÖZEL KASASI",
                "hesap_tipi": "Kasa",
                "para_birimi": "USD",
                "guncel_bakiye": "5.000,00",
                "aktif": "on",
            },
        )
        client.post(
            "/stok/depolar/yeni",
            data={
                "depo_kodu": "DEP-FA",
                "depo_adi": "FİRMA A MERKEZ DEPO",
                "depo_tipi": "Merkez Depo",
                "aktif": "on",
            },
        )

        # Firma B'ye geç -> Firma A'nın CRI-ANKA carisi görünmemeli ve aynı CRI-ANKA kodu Firma B'de açılabilmeli!
        client.post("/auth/firma-sec", data={"firma_id": str(f2_id)})
        assert "ANKA MERMER SAN. TİC. A.Ş." not in client.get("/master-data/cariler").text

        r_cari_b = client.post(
            "/master-data/cariler/yeni",
            data={
                "cari_kodu": "CRI-ANKA",
                "unvan": "ANKA MERMER B FİRMASI CARİSİ",
                "cari_rolleri": ["MÜŞTERİ", "TEDARİKÇİ"],
                "ulke": "TÜRKİYE",
                "sehir": "AFYON",
                "para_birimi": "TRY",
                "aktif": "on",
            },
            follow_redirects=True,
        )
        assert r_cari_b.status_code == 200
        assert "ANKA MERMER B FİRMASI CARİSİ" in r_cari_b.text

        with TestSession() as s:
            anka_a = s.scalar(
                select(Cariler).where(Cariler.firma_id == f1_id, Cariler.cari_kodu == "CRI-ANKA")
            )
            anka_b = s.scalar(
                select(Cariler).where(Cariler.firma_id == f2_id, Cariler.cari_kodu == "CRI-ANKA")
            )
            kasa_a = s.scalar(select(KasaBanka).where(KasaBanka.hesap_kodu == "KSA-FA"))
            depo_a = s.scalar(select(Depolar).where(Depolar.depo_kodu == "DEP-FA"))
            assert (
                anka_a is not None
                and anka_b is not None
                and anka_a.id != anka_b.id
                and kasa_a is not None
                and depo_a is not None
            )
            anka_a_id, kasa_a_id, depo_a_id = anka_a.id, kasa_a.id, depo_a.id

            bal_a = apply_cari_firma_bakiye_delta(
                s,
                firma_id=f1_id,
                cari_id=anka_a.id,
                para_birimi="USD",
                borc=Decimal("10000.00"),
            )
            bal_b = apply_cari_firma_bakiye_delta(
                s,
                firma_id=f2_id,
                cari_id=anka_b.id,
                para_birimi="TRY",
                alacak=Decimal("230000.00"),
            )
            s.commit()

            assert bal_a.net_bakiye == Decimal("10000.00") and bal_a.bakiye_yonu == "BORÇLU"
            assert bal_b.net_bakiye == Decimal("-230000.00") and bal_b.bakiye_yonu == "ALACAKLI"

        # 1) FİRMA A seçiliyken: yalnızca Firma A carisi ve 10.000,00 USD BORÇLU görünmeli
        client.post("/auth/firma-sec", data={"firma_id": str(f1_id)})
        list_a = client.get("/master-data/cariler")
        assert "ANKA MERMER SAN. TİC. A.Ş." in list_a.text
        assert "ANKA MERMER B FİRMASI CARİSİ" not in list_a.text
        assert "10.000,00 USD" in list_a.text
        assert "BORÇLU" in list_a.text
        assert "230.000,00 TRY" not in list_a.text
        assert "FİRMA A ÖZEL KASASI" in client.get("/master-data/kasa-banka").text
        assert "FİRMA A MERKEZ DEPO" in client.get("/stok/depolar").text

        # 2) FİRMA B'ye geç: yalnızca Firma B carisi (230.000,00 TRY ALACAKLI) görünür; Firma A Cari/Kasa/Depo 404!
        client.post("/auth/firma-sec", data={"firma_id": str(f2_id)})
        list_b = client.get("/master-data/cariler")
        assert "ANKA MERMER B FİRMASI CARİSİ" in list_b.text
        assert "ANKA MERMER SAN. TİC. A.Ş." not in list_b.text
        assert "230.000,00 TRY" in list_b.text
        assert "ALACAKLI" in list_b.text
        assert "10.000,00 USD" not in list_b.text

        # Firma A'nın Cari, Kasa ve Deposu Firma B'de düzenleme/detay URL'lerinde 404 dönmeli
        assert client.get(f"/master-data/cariler/{anka_a_id}/duzenle").status_code == 404
        assert client.get(f"/cari/{anka_a_id}").status_code == 404
        assert "FİRMA A ÖZEL KASASI" not in client.get("/master-data/kasa-banka").text
        assert client.get(f"/master-data/kasa-banka/{kasa_a_id}/duzenle").status_code == 404
        assert "FİRMA A MERKEZ DEPO" not in client.get("/stok/depolar").text
        assert client.get(f"/stok/depolar/{depo_a_id}/duzenle").status_code == 404


class TestRbacReadWritePermissions:
    def test_readonly_user_can_view_cannot_write_and_blocked_from_unauthorized_modules(
        self, auth_app
    ) -> None:
        app, TestSession = auth_app
        with TestSession() as s:
            f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
            assert f1 is not None
            f1_id = f1.id
            user, u_errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "IZLEYICI1",
                    "ad_soyad": "ALİ VELİ",
                    "sifre": "pass1234",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
            )
            assert u_errs == [] and user is not None

            yetki, y_errs = save_kullanici_firma_yetki(
                s,
                kullanici=user,
                firma_id=f1_id,
                rol_adi="İZLEYİCİ",
                form={
                    "perm_master_data_okuma": "on",
                    "perm_stok_okuma": "on",
                },
            )
            assert y_errs == [] and yetki is not None

        client = app.test_client()
        # Giriş sonrası zorunlu Firma Seçimi ekranına gider
        login_resp = client.post(
            "/auth/login",
            data={"kullanici_adi": "IZLEYICI1", "sifre": "pass1234"},
            follow_redirects=False,
        )
        assert login_resp.status_code == 302 and "/auth/firma-sec" in login_resp.headers["Location"]

        # Firma seçip Launchpad'e geçer: sadece yetkili olduğu Hub'lar görünür
        lp_resp = client.post("/auth/firma-sec", data={"firma_id": str(f1_id)}, follow_redirects=True)
        assert lp_resp.status_code == 200
        assert "MUHASEBE &amp; FİNANS" in lp_resp.text
        assert "ÜRETİM &amp; STOK" in lp_resp.text
        assert "ADMIN PANOSU" not in lp_resp.text

        muh_hub = client.get("/hub/muhasebe-finans")
        assert muh_hub.status_code == 200
        assert "Cari Kartları" in muh_hub.text
        assert "Kasa / Banka Tanımları" not in muh_hub.text
        assert "Kullanıcı &amp; Yetki Yönetimi" not in muh_hub.text

        stok_hub = client.get("/hub/uretim-stok")
        assert stok_hub.status_code == 200
        assert "Stok &amp; Lot Yönetimi" in stok_hub.text

        # Okuma izni olan ekran açılır ama yazma butonları gizlidir
        cari_list = client.get("/master-data/cariler")
        assert cari_list.status_code == 200
        assert "+ Yeni Cari Kartı" not in cari_list.text

        stok_list = client.get("/stok/lotlar")
        assert stok_list.status_code == 200
        assert "+ Yeni Stok Girişi" not in stok_list.text

        # Yazma URL'leri ve POST istekleri sunucu tarafından 403 ile engellenir
        assert client.get("/master-data/cariler/yeni").status_code == 403
        assert client.post("/master-data/cariler/yeni", data={"cari_kodu": "X"}).status_code == 403
        assert client.post("/master-data/tas-cinsleri", data={"ad": "TEST"}).status_code == 403
        assert client.get("/stok/lotlar/yeni").status_code == 403

        # Yetkisiz modül ve Sistem Yönetimi 403 döner
        r_kb = client.get("/master-data/kasa-banka")
        assert r_kb.status_code == 403 and "Yetkisiz Erişim" in r_kb.text
        assert client.get("/auth/kullanicilar").status_code == 403
        assert client.get("/auth/firmalar").status_code == 403

    def test_role_default_permissions_matrix_sanity(self) -> None:
        yon = build_default_permissions("YÖNETİCİ")
        izl = build_default_permissions("İZLEYİCİ")
        muh = build_default_permissions("MUHASEBE")
        assert yon["stok"] == {"okuma": True, "yazma": True}
        assert izl["stok"] == {"okuma": True, "yazma": False}
        assert muh["kasa_banka"] == {"okuma": True, "yazma": True}
        assert muh["stok"] == {"okuma": True, "yazma": False}
        y = KullaniciFirmaYetkileri(kullanici_id=1, firma_id=1, rol_adi="DEPO")
        y.set_yetkiler({"stok": {"okuma": False, "yazma": True}})
        assert y.can("stok", "okuma") is True
        assert y.can("stok", "yazma") is True

    def test_yetki_matrisi_unified_in_single_user_form(self, auth_app) -> None:
        """Eski ayrı 'Firma Seçimi ve Modül Yetki Matrisi' kaldırılıp tek birleşik kullanıcı formunda birleştirilmiştir."""
        app, TestSession = auth_app
        with TestSession() as s:
            f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
            user, _ = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "OP1",
                    "ad_soyad": "OPERASYON KULLANICISI",
                    "sifre": "1234",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
            )
            assert f1 is not None and user is not None
            f1_id, user_id = f1.id, user.id

        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(f1_id)})

        # Eski /yetkiler URL'si tek birleşik düzenleme formuna yönlenir
        redir = client.get(f"/auth/kullanicilar/{user_id}/yetkiler", follow_redirects=False)
        assert redir.status_code == 302
        assert f"/auth/kullanicilar/{user_id}/duzenle" in redir.headers["Location"]

        # Birleşik kullanıcı düzenleme formunda firma seçimi + genel yetki + Hub/Kart matrisi tek formdadır
        edit_view = client.get(f"/auth/kullanicilar/{user_id}/duzenle")
        assert edit_view.status_code == 200
        assert "Yetkili Olduğu Firmalar" in edit_view.text
        assert "Genel İşlem Yetkisi" in edit_view.text
        assert "Ana Hub &amp; Alt Kart Erişim Matrisi" in edit_view.text
        assert "Firma Seçimi ve Modül Yetki Matrisi" not in edit_view.text
        assert "Yetki Matrisini Kaydet" not in edit_view.text

        # Tek POST ile firma erişimi + alt kartlar kaydedilip arka planda otomatik senkronize edilir
        saved = client.post(
            f"/auth/kullanicilar/{user_id}/duzenle",
            data={
                "hub_matrix_submitted": "1",
                "kullanici_adi": "OP1",
                "ad_soyad": "OPERASYON KULLANICISI",
                "birim": "URETIM_STOK",
                "genel_islem_yetkisi": "TAM_YETKI",
                "yetkili_firma_ids": [str(f1_id)],
                "izinli_hublar": ["uretim-stok"],
                "izinli_kartlar": ["stok-lot-yonetimi"],
                "aktif": "on",
            },
            follow_redirects=True,
        )
        assert saved.status_code == 200
        with TestSession() as s:
            yetki = s.scalar(
                select(KullaniciFirmaYetkileri).where(
                    KullaniciFirmaYetkileri.kullanici_id == user_id,
                    KullaniciFirmaYetkileri.firma_id == f1_id,
                )
            )
            assert yetki is not None
            assert yetki.can("stok", "okuma") is True
            assert yetki.can("stok", "yazma") is True


class TestP0SecurityFixes:
    def test_require_admin_blocks_non_system_admin_manager(self, auth_app) -> None:
        """SEC-RBAC-01: Tek firma YÖNETİCİ rolü (sistem_yoneticisi=False) @require_admin rotalarına erişememeli."""
        app, TestSession = auth_app
        with TestSession() as s:
            f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
            assert f1 is not None
            f1_id = f1.id
            mgr, _ = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "FIRMA_YONETICI",
                    "ad_soyad": "FİRMA YÖNETİCİSİ",
                    "sifre": "GucluSifre123!",
                    "sifre_tekrar": "GucluSifre123!",
                    "aktif": "on",
                },
            )
            assert mgr is not None
            assert mgr.sistem_yoneticisi is False
            save_kullanici_firma_yetki(
                s,
                kullanici=mgr,
                firma_id=f1_id,
                rol_adi="YÖNETİCİ",
                form={
                    f"perm_{m}_{a}": "on"
                    for m, acts in build_default_permissions("YÖNETİCİ").items()
                    for a, val in acts.items()
                    if val
                },
            )

        client = app.test_client()
        client.post(
            "/auth/login",
            data={"kullanici_adi": "FIRMA_YONETICI", "sifre": "GucluSifre123!"},
        )
        client.post("/auth/firma-sec", data={"firma_id": str(f1_id)})

        assert client.get("/auth/kullanicilar").status_code == 403
        assert client.get("/admin/yedekleme").status_code == 403

    def test_firma_kisaltmalari_enforces_company_ownership(self, auth_app) -> None:
        """SEC-IDOR-02/03: Başka firmanın firma-kisaltmalari kaydına düzenleme/kaydetme/silme 403 dönmeli."""
        app, TestSession = auth_app
        with TestSession() as s:
            f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
            f2, _ = validate_and_save_firma(
                s,
                {
                    "kod": "FRM-002",
                    "unvan": "B FİRMASI A.Ş.",
                    "varsayilan_para_birimi": "TRY",
                    "aktif": "on",
                },
            )
            assert f1 is not None and f2 is not None
            f1_id, f2_id = f1.id, f2.id
            f2_old_kisa = f2.kisa_kod
            mgr, _ = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "FIRMA_A_MGR",
                    "ad_soyad": "FİRMA A YÖNETİCİSİ",
                    "sifre": "GucluSifre123!",
                    "sifre_tekrar": "GucluSifre123!",
                    "aktif": "on",
                },
            )
            assert mgr is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=mgr,
                firma_id=f1_id,
                rol_adi="YÖNETİCİ",
                form={
                    f"perm_{m}_{a}": "on"
                    for m, acts in build_default_permissions("YÖNETİCİ").items()
                    for a, val in acts.items()
                    if val
                },
            )

        client = app.test_client()
        client.post(
            "/auth/login",
            data={"kullanici_adi": "FIRMA_A_MGR", "sifre": "GucluSifre123!"},
        )
        client.post("/auth/firma-sec", data={"firma_id": str(f1_id)})

        # Liste yalnızca kendi firmasını göstermeli
        list_resp = client.get("/tanimlamalar/?tab=firma-kisaltmalari")
        assert list_resp.status_code == 200
        assert "B FİRMASI A.Ş." not in list_resp.text

        # Başka firmayı düzenleme ekranında açma -> 403
        assert (
            client.get(f"/tanimlamalar/?tab=firma-kisaltmalari&edit_id={f2_id}").status_code == 403
        )
        # Başka firmanın kısaltmasını POST ile güncelleme -> 403
        assert (
            client.post(
                "/tanimlamalar/firma-kisaltmalari/kaydet",
                data={"record_id": str(f2_id), "kisa_kod": "HACK"},
            ).status_code
            == 403
        )
        # Başka firmayı silme -> 403
        assert client.post(f"/tanimlamalar/firma-kisaltmalari/{f2_id}/sil").status_code == 403

        # Kendi firmasının kısaltmasını güncelleme -> başarılı
        own_resp = client.post(
            "/tanimlamalar/firma-kisaltmalari/kaydet",
            data={"record_id": str(f1_id), "kisa_kod": "MRM1"},
            follow_redirects=False,
        )
        assert own_resp.status_code == 302

        with TestSession() as s:
            f1_db = s.get(Firmalar, f1_id)
            f2_db = s.get(Firmalar, f2_id)
            assert f1_db is not None and f1_db.kisa_kod == "MRM1"
            assert f2_db is not None and f2_db.kisa_kod == f2_old_kisa
