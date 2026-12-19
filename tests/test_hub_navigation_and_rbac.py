"""6 Ana Hub Launchpad, Hızlı Kısayol Çubukları, Müşteri Kilitli Cari, CRM Formu ve Birim/Kart RBAC testleri."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import Cariler, CariTemaslar, Firmalar, Kullanicilar
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici


@pytest.fixture()
def hub_env(monkeypatch):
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
        assert firma is not None

        musteri = Cariler(
            cari_kodu="CRI-M001",
            unvan="AKDENİZ MERMER İHRACAT LTD.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            sehir="ANTALYA",
            para_birimi="USD",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="CRI-T001",
            unvan="DENİZLİ OCAK TEDARİK A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="DENİZLİ",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([musteri, tedarikci])
        s.commit()

        ids = {
            "firma_id": firma.id,
            "musteri_id": musteri.id,
            "tedarikci_id": tedarikci.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login_and_select_firma(client, username: str, password: str, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": username, "sifre": password})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


class TestSixHubLaunchpadAndRemovedCards:
    def test_launchpad_renders_exactly_six_hubs_and_removes_three_legacy_cards(self, hub_env) -> None:
        app, _, ids = hub_env
        client = app.test_client()
        _login_and_select_firma(client, "ADMIN", "123456", ids["firma_id"])

        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text

        expected_hubs = [
            ("muhasebe-finans", "MUHASEBE &amp; FİNANS"),
            ("uretim-stok", "ÜRETİM &amp; STOK YÖNETİMİ"),
            ("pazarlama-satis", "PAZARLAMA &amp; SATIŞ"),
            ("sevkiyat", "SEVKİYAT"),
            ("yonetim-panosu", "YÖNETİM PANOSU"),
            ("admin-panosu", "ADMIN PANOSU"),
        ]
        assert html.count('data-hub-key="') == 6
        for slug, title in expected_hubs:
            assert f'data-hub-key="{slug}"' in html
            assert f"/hub/{slug}" in html
            assert title in html

        # Kaldırılan 3 kart ana sayfa/menü kartlarında görünmemeli
        assert "Merkezi Tanımlamalar" not in html
        assert "Excel Toplu Stok İçe Aktar" not in html
        assert "Yeni Kesim Emri" not in html

        # Ancak backend route'ları çalışmaya devam etmeli
        assert client.get("/uretim/yeni").status_code == 200
        assert client.get("/stok/excel-import", follow_redirects=False).status_code == 302
        assert client.get("/tanimlamalar/").status_code == 200
        assert client.get("/sevkiyat/yeni").status_code == 200

    def test_all_six_hub_pages_show_expected_quick_actions_dept_and_yonetim_cards(self, hub_env) -> None:
        app, _, ids = hub_env
        client = app.test_client()
        _login_and_select_firma(client, "ADMIN", "123456", ids["firma_id"])

        # 1. MUHASEBE & FİNANS
        r1 = client.get("/hub/muhasebe-finans")
        assert r1.status_code == 200
        for cls in (
            "fiori-qa-btn--blue",
            "fiori-qa-btn--emerald",
            "fiori-qa-btn--amber",
            "fiori-qa-btn--indigo",
        ):
            assert cls in r1.text, f"Anlamsal hızlı kısayol sınıfı eksik: {cls}"
        for txt in (
            "+ Yeni Cari Kartı",
            "+ Cari Hareket Ekle",
            "+ Yeni Satış Faturası",
            "+ Tahsilat / Ödeme Kaydet",
            "+ Yeni Çek / Senet",
            "Cari Hareketler",
            "Cari Kartları",
            "TCMB Döviz Kurları",
            "Satış Faturaları",
            "Tahsilat &amp; Ödeme",
            "Çek &amp; Senetler",
            "Stok Maliyetleri &amp; Gider Dökümü",
            "KDV Oranları",
            "Tevkifat Oranları",
            "Ödeme Şekilleri",
            "Şirket Kısaltmaları",
            "Teslim Şekilleri",
            "Depolar",
            "Kârlılık Analizi",
            "Kasa / Banka Tanımları",
        ):
            assert txt in r1.text, f"Muhasebe & Finans hub eksik: {txt}"

        # 2. ÜRETİM & STOK YÖNETİMİ
        r2 = client.get("/hub/uretim-stok")
        assert r2.status_code == 200
        for txt in (
            "+ Yeni Kesim Emri",
            "+ Excel Toplu Stok İçe Aktar",
            "+ Tekil Stok Girişi",
            "+ Stok Transferi",
            "Üretim &amp; Fason İmalat",
            "Stok &amp; Lot Yönetimi",
            "Stok Hareketleri &amp; Transfer",
            "Taş Cinsleri",
            "Yüzey İşlemleri",
        ):
            assert txt in r2.text, f"Üretim & Stok hub eksik: {txt}"
        assert "Üretim &amp; Fason İmalat" in client.get("/uretim/").text

        # 3. PAZARLAMA & SATIŞ
        r3 = client.get("/hub/pazarlama-satis")
        assert r3.status_code == 200
        for txt in (
            "+ Yeni Proforma",
            "+ Yeni Sipariş",
            "+ Yeni Müşteri Kartı",
            "+ CRM Temas Kaydı",
            "Sipariş &amp; Proforma",
            "CRM Formu",
            "Müşteri Kartları",
            "Taş Cinsleri",
            "Yüzey İşlemleri",
            "Teslim Şekilleri",
        ):
            assert txt in r3.text, f"Pazarlama & Satış hub eksik: {txt}"

        # 4. SEVKİYAT
        r4 = client.get("/hub/sevkiyat")
        assert r4.status_code == 200
        for txt in (
            "+ Yeni Sevkiyat Emri",
            "+ Konteyner / İrsaliye Oluştur",
            "+ Depo Transferi",
            "Depo &amp; Sahalar",
            "Sevkiyat &amp; Konteyner",
            "Depolar",
        ):
            assert txt in r4.text, f"Sevkiyat hub eksik: {txt}"

        # 5. YÖNETİM PANOSU
        r5 = client.get("/hub/yonetim-panosu")
        assert r5.status_code == 200
        for txt in (
            "KDV Oranları",
            "Tevkifat Oranları",
            "Ödeme Şekilleri",
            "Şirket Kısaltmaları",
            "Taş Cinsleri",
            "Yüzey İşlemleri",
            "Teslim Şekilleri",
            "Depolar",
            "Kârlılık Analizi",
            "Kasa / Banka Tanımları",
        ):
            assert txt in r5.text, f"Yönetim Panosu hub eksik: {txt}"

        # 6. ADMIN PANOSU
        r6 = client.get("/hub/admin-panosu")
        assert r6.status_code == 200
        for txt in (
            "+ Yeni Kullanıcı Ekle",
            "Rol &amp; Yetki Matrisi",
            "Denetim Kayıtları",
            "Kullanıcı &amp; Yetki Yönetimi",
            "Firma Tanımları",
            "Sistem Denetim Kayıtları",
            "Kârlılık Analizi",
        ):
            assert txt in r6.text, f"Admin Panosu hub eksik: {txt}"


class TestPazarlamaMusteriLockAndCrm:
    def test_musteri_kartlari_filters_only_musteri_and_locks_new_form(self, hub_env) -> None:
        app, TestSession, ids = hub_env
        client = app.test_client()
        _login_and_select_firma(client, "ADMIN", "123456", ids["firma_id"])

        # /pazarlama/musteriler -> /master-data/cariler?sadece_musteri=1
        r_list = client.get("/pazarlama/musteriler", follow_redirects=True)
        assert r_list.status_code == 200
        assert "AKDENİZ MERMER İHRACAT LTD." in r_list.text
        assert "DENİZLİ OCAK TEDARİK A.Ş." not in r_list.text
        assert "+ Yeni Müşteri Kartı" in r_list.text

        # Yeni Müşteri Kartı formu: MÜŞTERİ seçili ve disabled/readonly kilitli
        r_form = client.get("/master-data/cariler/yeni?sadece_musteri=1")
        assert r_form.status_code == 200
        assert "disabled readonly" in r_form.text
        assert 'name="sadece_musteri" value="1"' in r_form.text

        # Sunucu tarafı koruma: POST içinde TEDARİKÇİ gönderilse bile MÜŞTERİ olarak kaydedilir
        r_post = client.post(
            "/master-data/cariler/yeni?sadece_musteri=1",
            data={
                "sadece_musteri": "1",
                "cari_kodu": "CRI-M099",
                "unvan": "ROMA TRAVERTEN LTD.",
                "cari_rolleri": ["TEDARİKÇİ", "ÜRETİCİ"],
                "ulke": "İTALYA",
                "para_birimi": "EUR",
                "aktif": "on",
            },
            follow_redirects=True,
        )
        assert r_post.status_code == 200
        with TestSession() as s:
            created = s.scalar(select(Cariler).where(Cariler.cari_kodu == "CRI-M099"))
            assert created is not None
            assert created.roller == ["MÜŞTERİ"]

    def test_pazarlama_crm_create_and_list(self, hub_env) -> None:
        app, TestSession, ids = hub_env
        client = app.test_client()
        _login_and_select_firma(client, "ADMIN", "123456", ids["firma_id"])

        r_get = client.get("/pazarlama/crm")
        assert r_get.status_code == 200
        assert "CRM Formu" in r_get.text

        r_post = client.post(
            "/pazarlama/crm",
            data={
                "cari_id": str(ids["musteri_id"]),
                "kanal": "TOPLANTI",
                "tarih": "2026-12-16",
                "ozet": "FOB İzmir Honlu Traverten 2 cm teklif sunuldu.",
            },
            follow_redirects=True,
        )
        assert r_post.status_code == 200
        assert "FOB İzmir Honlu Traverten 2 cm teklif sunuldu." in r_post.text

        with TestSession() as s:
            cnt = len(s.scalars(select(CariTemaslar)).all())
            assert cnt == 1


class TestBirimHubAndCardRbacEnforcement:
    def test_restricted_user_sees_only_authorized_hub_and_cards_and_gets_403_elsewhere(
        self, hub_env
    ) -> None:
        app, TestSession, ids = hub_env

        # Yalnızca PAZARLAMA_SATIS birimi, pazarlama-satis Hub'ı ve musteri-kartlari + crm-formu kartlarına izinli kullanıcı
        with TestSession() as s:
            user, errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "PAZAR1",
                    "ad_soyad": "SELİN PAZARLAMA",
                    "sifre": "123456",
                    "birim": "PAZARLAMA_SATIS",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
                izinli_hublar=["pazarlama-satis"],
                izinli_kartlar=["musteri-kartlari", "crm-formu"],
            )
            assert errs == [] and user is not None
            yetki, y_errs = save_kullanici_firma_yetki(
                s,
                kullanici=user,
                firma_id=ids["firma_id"],
                rol_adi="OPERASYON",
                form={
                    "perm_master_data_okuma": "on",
                    "perm_master_data_yazma": "on",
                    "perm_siparis_okuma": "on",
                    "perm_siparis_yazma": "on",
                },
            )
            assert y_errs == [] and yetki is not None

            saved_u = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "PAZAR1"))
            assert saved_u is not None
            assert saved_u.birim == "PAZARLAMA_SATIS"
            assert saved_u.izinli_hublar_list == ["pazarlama-satis"]
            assert saved_u.izinli_kartlar_list == ["musteri-kartlari", "crm-formu"]

        client = app.test_client()
        _login_and_select_firma(client, "PAZAR1", "123456", ids["firma_id"])

        # Ana sayfada yalnızca PAZARLAMA & SATIŞ Hub'ını görmeli
        home = client.get("/")
        assert home.status_code == 200
        assert home.text.count('data-hub-key="') == 1
        assert 'data-hub-key="pazarlama-satis"' in home.text
        assert 'data-hub-key="muhasebe-finans"' not in home.text
        assert 'data-hub-key="admin-panosu"' not in home.text

        # Yetkili olduğu Hub sayfası açılır ve yalnızca izinli 2 alt kartı gösterir
        hub_ok = client.get("/hub/pazarlama-satis")
        assert hub_ok.status_code == 200
        assert 'data-card-key="musteri-kartlari"' in hub_ok.text
        assert 'data-card-key="crm-formu"' in hub_ok.text
        assert 'data-card-key="siparis-proforma"' not in hub_ok.text

        # Yetkisiz Hub URL'sine doğrudan erişimde 403
        assert client.get("/hub/muhasebe-finans").status_code == 403
        assert client.get("/hub/admin-panosu").status_code == 403

        # Yetkisiz kart URL'sine doğrudan erişimde 403, yetkili olana 200
        assert client.get("/siparis/").status_code == 403
        assert client.get("/pazarlama/crm").status_code == 200
        assert client.get("/master-data/cariler?sadece_musteri=1").status_code == 200

    def test_unified_form_pazarlama_plus_admin_panosu_karlilik_renders_and_opens_cleanly(
        self, hub_env
    ) -> None:
        """Tek birleşik formdan PAZARLAMA & SATIŞ + ADMIN PANOSU (yalnızca Kârlılık Analizi)
        yetkisi verilen kullanıcı /hub/admin-panosu içinde Kârlılık Analizi kartını görür ve /rapor/karlilik açar."""
        app, TestSession, ids = hub_env
        admin_client = app.test_client()
        _login_and_select_firma(admin_client, "ADMIN", "123456", ids["firma_id"])

        # Formda eski çift matris olmamalı; firma seçimi + genel işlem yetkisi tek formda olmalı
        form_page = admin_client.get("/auth/kullanicilar/yeni")
        assert form_page.status_code == 200
        assert "Yetkili Olduğu Firmalar" in form_page.text
        assert "Genel İşlem Yetkisi" in form_page.text
        assert "Firma Seçimi ve Modül Yetki Matrisi" not in form_page.text

        # Tek POST ile kullanıcı + firma erişimi + Hub & Kart yetkilerini oluştur
        create_resp = admin_client.post(
            "/auth/kullanicilar/yeni",
            data={
                "hub_matrix_submitted": "1",
                "kullanici_adi": "PAZKAR1",
                "ad_soyad": "DENİZ PAZARLAMA",
                "sifre": "123456",
                "birim": "PAZARLAMA_SATIS",
                "genel_islem_yetkisi": "SALT_OKUNUR",
                "yetkili_firma_ids": [str(ids["firma_id"])],
                "izinli_hublar": ["pazarlama-satis", "admin-panosu"],
                "izinli_kartlar": ["musteri-kartlari", "crm-formu", "karlilik-analizi"],
                "aktif": "on",
            },
            follow_redirects=True,
        )
        assert create_resp.status_code == 200
        assert "PAZKAR1" in create_resp.text

        # Yeni kullanıcı ile giriş yap
        user_client = app.test_client()
        _login_and_select_firma(user_client, "PAZKAR1", "123456", ids["firma_id"])

        # Ana sayfada yalnızca PAZARLAMA & SATIŞ ve ADMIN PANOSU görünmeli (MUHASEBE & FİNANS görünmemeli)
        home = user_client.get("/")
        assert home.status_code == 200
        assert home.text.count('data-hub-key="') == 2
        assert 'data-hub-key="pazarlama-satis"' in home.text
        assert 'data-hub-key="admin-panosu"' in home.text
        assert 'data-hub-key="muhasebe-finans"' not in home.text
        assert 'data-hub-key="yonetim-panosu"' not in home.text

        # /hub/admin-panosu açıldığında Kârlılık Analizi kartı görünmeli (boş pano uyarısı çıkmamalı!)
        admin_hub = user_client.get("/hub/admin-panosu")
        assert admin_hub.status_code == 200
        assert 'data-card-key="karlilik-analizi"' in admin_hub.text
        assert "Kârlılık Analizi" in admin_hub.text
        assert "Bu panoda yetkili olduğunuz kart bulunmuyor" not in admin_hub.text
        assert 'data-card-key="kullanici-yetki"' not in admin_hub.text

        # Kârlılık Analizi kartı tıklandığında /rapor/karlilik RBAC engeline takılmadan 200 dönmeli
        rapor_resp = user_client.get("/rapor/karlilik")
        assert rapor_resp.status_code == 200

        # Yetkisiz Hub 403 dönmeli
        assert user_client.get("/hub/muhasebe-finans").status_code == 403

        # SALT_OKUNUR modda okuma 200, yazma 403 olmalı
        assert user_client.get("/pazarlama/crm").status_code == 200
        post_crm = user_client.post(
            "/pazarlama/crm",
            data={
                "cari_id": str(ids["musteri_id"]),
                "kanal": "TELEFON",
                "tarih": "2026-12-16",
                "ozet": "Salt okunur kullanıcı yazamamalı",
            },
        )
        assert post_crm.status_code == 403


class TestStandardizedAnaSayfaAndParentHubNavigation:
    def test_no_launchpad_text_and_dual_nav_buttons_on_subpages(self, hub_env) -> None:
        app, _, ids = hub_env
        client = app.test_client()
        _login_and_select_firma(client, "ADMIN", "123456", ids["firma_id"])

        # 1) Hiçbir sayfada görünür 'Launchpad' metni kalmamalı
        for url in (
            "/",
            "/hub/yonetim-panosu",
            "/tanimlamalar/?tab=kdv",
            "/master-data/cariler",
            "/siparis/",
            "/rapor/karlilik",
            "/search",
        ):
            resp = client.get(url)
            assert resp.status_code == 200
            assert "Launchpad" not in resp.text, f"{url} sayfasında 'Launchpad' metni kaldı"

        # 2) Hub sayfasında yalnızca ← Ana Sayfa butonu olmalı (ikili üst menü çubuğu çıkmamalı)
        hub_r = client.get("/hub/muhasebe-finans")
        assert "&larr; Ana Sayfa" in hub_r.text
        assert "fiori-top-nav-actions" not in hub_r.text

        # 3) Alt sayfalarda sağ üstte hem ← {Üst Hub Adı} hem Ana Sayfa butonu olmalı
        sub_cases = [
            ("/master-data/cariler", "/hub/muhasebe-finans", "Muhasebe &amp; Finans"),
            ("/master-data/cariler?sadece_musteri=1", "/hub/pazarlama-satis", "Pazarlama &amp; Satış"),
            ("/stok/lotlar", "/hub/uretim-stok", "Üretim &amp; Stok Yönetimi"),
            ("/sevkiyat/", "/hub/sevkiyat", "Sevkiyat"),
            ("/tanimlamalar/?tab=kdv", "/hub/yonetim-panosu", "Yönetim Panosu"),
            ("/auth/kullanicilar", "/hub/admin-panosu", "Admin Panosu"),
        ]
        for url, hub_url, hub_label in sub_cases:
            r = client.get(url)
            assert r.status_code == 200
            assert "fiori-top-nav-actions" in r.text
            assert f'href="{hub_url}"' in r.text
            assert f"&larr; {hub_label}" in r.text
            assert ">Ana Sayfa</a>" in r.text

        # 4) Referer üzerinden Muhasebe & Finans'tan KDV Oranları'na gelindiyse üst Hub Muhasebe & Finans olmalı
        ref_r = client.get(
            "/tanimlamalar/?tab=kdv",
            headers={"Referer": "http://localhost/hub/muhasebe-finans"},
        )
        assert ref_r.status_code == 200
        assert "&larr; Muhasebe &amp; Finans" in ref_r.text
        assert 'href="/hub/muhasebe-finans"' in ref_r.text
