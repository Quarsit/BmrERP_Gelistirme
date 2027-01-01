"""Faz 2 — Sipariş & Proforma Yönetimi, Lot Rezervasyonu, Çoklu Firma, RBAC ve MermerERP testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Numeric, create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    Cariler,
    DovizKurlari,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    Urunler,
    YuzeyIslemleri,
)
from modules.auth.services import (
    save_kullanici_firma_yetki,
    validate_and_save_firma,
    validate_and_save_kullanici,
)
from modules.siparis.models import SiparisKalemleri, Siparisler
from modules.siparis.services import (
    build_packing_list_data,
    convert_proforma_to_order,
    generate_next_siparis_no,
    get_siparis_by_id,
    update_siparis_durum,
    validate_and_save_siparis,
)
from modules.stok.models import Depolar, StokLotlari


@pytest.fixture()
def siparis_env(monkeypatch):
    """Bellegiçi SQLite üzerinde gerçek auth ve çoklu firma ile Faz 2 test ortamı."""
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
        f2, _ = validate_and_save_firma(
            s,
            {
                "kod": "FRM-002",
                "unvan": "EGE DOĞAL TAŞ İHRACAT A.Ş.",
                "vergi_dairesi": "DENİZLİ",
                "vergi_no": "1234567890",
                "varsayilan_para_birimi": "EUR",
                "aktif": "on",
            },
        )
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert f1 is not None and f2 is not None and admin is not None

        # Müşteri ve yalnızca Tedarikçi cariler
        musteri = Cariler(
            firma_id=f1.id,
            cari_kodu="CRI-MUS1",
            unvan="GLOBAL STONE IMPORTS LLC",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            sehir="NEW YORK",
            para_birimi="USD",
            aktif=True,
        )
        tedarikci = Cariler(
            firma_id=f1.id,
            cari_kodu="CRI-TED1",
            unvan="TOROS OCAK MADENCİLİK A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="BURDUR",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([musteri, tedarikci])

        # TCMB kur verisi (Cuma günü kuru; hafta sonu sorgusunda buraya düşmeli)
        s.add(
            DovizKurlari(
                tarih=date(2026, 4, 10),
                usd_alis=Decimal("38.4000"),
                usd_satis=Decimal("38.5250"),
                eur_alis=Decimal("41.6000"),
                eur_satis=Decimal("41.7825"),
            )
        )

        # Firma 1 ve Firma 2 için depolar
        depo1 = Depolar(
            firma_id=f1.id,
            depo_kodu="DEP-F1",
            depo_adi="FİRMA 1 MERKEZ DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        depo2 = Depolar(
            firma_id=f2.id,
            depo_kodu="DEP-F2",
            depo_adi="FİRMA 2 MERKEZ DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        s.add_all([depo1, depo2])
        s.commit()

        tas = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        yuzey = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "HONLU"))
        assert tas is not None and yuzey is not None

        urun = Urunler(
            firma_id=f1.id,
            urun_kodu="URN-TRV-01",
            urun_adi="TRAVERTEN PLAKA",
            kategori="PLAKA",
            birim="m2",
            yuzey_islemi="HONLU",
            aktif=True,
        )
        s.add(urun)
        s.flush()

        # Firma 1 ve Firma 2 için stok lotları
        lot1 = StokLotlari(
            firma_id=f1.id,
            lot_no="LOT-F1-001",
            urun_id=urun.id,
            depo_id=depo1.id,
            tedarikci_id=tedarikci.id,
            kategori="PLAKA",
            cinsi="TRAVERTEN",
            tas_cinsi_id=tas.id,
            yuzey_islemi="HONLU",
            yuzey_islemi_id=yuzey.id,
            blok_no="BLK-101",
            boy_cm=Decimal("300.00"),
            yukseklik_cm=Decimal("200.00"),
            kalinlik_cm=Decimal("2.00"),
            adet=20,
            mevcut_miktar=Decimal("120.000"),
            birim_maliyet=Decimal("22.50"),
            para_birimi="USD",
            durum="Stokta",
        )
        lot2 = StokLotlari(
            firma_id=f2.id,
            lot_no="LOT-F2-001",
            urun_id=urun.id,
            depo_id=depo2.id,
            tedarikci_id=tedarikci.id,
            kategori="PLAKA",
            cinsi="TRAVERTEN",
            tas_cinsi_id=tas.id,
            yuzey_islemi="HONLU",
            yuzey_islemi_id=yuzey.id,
            blok_no="BLK-202",
            boy_cm=Decimal("280.00"),
            yukseklik_cm=Decimal("180.00"),
            kalinlik_cm=Decimal("2.00"),
            adet=15,
            mevcut_miktar=Decimal("75.600"),
            birim_maliyet=Decimal("25.00"),
            para_birimi="EUR",
            durum="Stokta",
        )
        s.add_all([lot1, lot2])
        s.commit()

        ids = {
            "f1_id": f1.id,
            "f2_id": f2.id,
            "admin_id": admin.id,
            "musteri_id": musteri.id,
            "tedarikci_id": tedarikci.id,
            "tas_id": tas.id,
            "yuzey_id": yuzey.id,
            "lot1_id": lot1.id,
            "lot2_id": lot2.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


class TestRebrandAndSeedCleanup:
    def test_default_brand_and_seed_upgrade_clears_legacy_pii(self, siparis_env) -> None:
        app, TestSession, ids = siparis_env
        with TestSession() as s:
            admin = s.get(Kullanicilar, ids["admin_id"])
            f1 = s.get(Firmalar, ids["f1_id"])
            assert admin is not None and f1 is not None
            assert admin.ad_soyad == "SİSTEM YÖNETİCİSİ"
            assert admin.eposta == "admin@mermererp.local"
            assert f1.unvan == "MERMER ERP A.Ş."

            # Eski kişisel kayıt simülasyonu -> seed_default_company_and_admin temizlemeli
            admin.ad_soyad = "ESKİ KİŞİSEL AD"
            admin.eposta = "eski@local"
            f1.unvan = ""
            s.commit()

            seed_default_company_and_admin(s)
            s.commit()
            s.refresh(admin)
            s.refresh(f1)
            assert admin.ad_soyad == "SİSTEM YÖNETİCİSİ"
            assert admin.eposta == "admin@mermererp.local"
            assert f1.unvan == "MERMER ERP A.Ş."

        client = app.test_client()
        login_page = client.get("/auth/login")
        assert login_page.status_code == 200
        assert "MermerERP" in login_page.text
        assert "Bmr" + "ERP" not in login_page.text


class TestSiparisPrecisionAndDomainCalc:
    def test_schema_numeric_precision_and_float_rejection(self) -> None:
        kur_col = Siparisler.__table__.columns["tcmb_kuru"]
        assert isinstance(kur_col.type, Numeric)
        assert kur_col.type.precision == 12 and kur_col.type.scale == 4

        for col_name in ("ara_toplam", "ek_masraf_tutari", "genel_toplam"):
            col = Siparisler.__table__.columns[col_name]
            assert isinstance(col.type, Numeric)
            assert col.type.precision == 15 and col.type.scale == 2

        with pytest.raises(TypeError, match="Decimal"):
            SiparisKalemleri.calculate_miktar("PLAKA", birim="M2", boy_cm=300.0, yukseklik_cm=Decimal("200"), adet=10)  # type: ignore[arg-type]

        with pytest.raises(TypeError, match="Decimal"):
            SiparisKalemleri.calculate_satir_toplam(Decimal("10.000"), 25.5)  # type: ignore[arg-type]

    def test_blok_plaka_ebatli_exact_decimal_calculations(self) -> None:
        # PLAKA: 300 × 200 × 20 / 10.000 = 120.000 m²
        assert SiparisKalemleri.calculate_miktar(
            "PLAKA",
            birim="M2",
            boy_cm=Decimal("300"),
            yukseklik_cm=Decimal("200"),
            adet=20,
        ) == Decimal("120.000")

        # EBATLI: 60 × 60 × 40 × 5 / 10.000 = 72.000 m²
        assert SiparisKalemleri.calculate_miktar(
            "EBATLI",
            birim="M2",
            boy_cm=Decimal("60"),
            yukseklik_cm=Decimal("60"),
            kasa_ici_adet=40,
            kasa_adedi=5,
        ) == Decimal("72.000")

        # BLOK (m³): 300 × 200 × 165 / 1.000.000 = 9.900 m³
        assert SiparisKalemleri.calculate_miktar(
            "BLOK",
            birim="M3",
            boy_cm=Decimal("300"),
            yukseklik_cm=Decimal("200"),
            kalinlik_genislik_cm=Decimal("165"),
        ) == Decimal("9.900")

        assert SiparisKalemleri.calculate_satir_toplam(
            Decimal("120.000"), Decimal("45.25")
        ) == Decimal("5430.00")


class TestSiparisWorkflowAndLotReservation:
    def test_rejects_non_musteri_cari_and_cross_company_lot(self, siparis_env) -> None:
        _, TestSession, ids = siparis_env
        with TestSession() as s:
            # 1) Sadece TEDARİKÇİ rolü olan cari reddedilmeli
            rec, errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "TASLAK",
                    "cari_id": str(ids["tedarikci_id"]),
                    "siparis_tarihi": "2026-04-11",
                    "para_birimi": "USD",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "adet": "10",
                        "birim": "M2",
                        "birim_fiyat": "40,00",
                    }
                ],
            )
            assert rec is None
            assert any("MÜŞTERİ rolü" in e for e in errs)

            # 2) Başka firmanın stok lotunu (lot2_id) Firma 1 siparişine rezerve etmeye çalışmak reddedilmeli
            rec2, errs2 = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "KESİN SİPARİŞ",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-11",
                    "para_birimi": "USD",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "adet": "10",
                        "birim": "M2",
                        "birim_fiyat": "40,00",
                        "rezerve_lot_id": str(ids["lot2_id"]),
                    }
                ],
            )
            assert rec2 is None
            assert any("aktif firmaya ait değil" in e for e in errs2)
            # Lot 2'nin durumu bozulmamış olmalı
            lot2 = s.get(StokLotlari, ids["lot2_id"])
            assert lot2 is not None and lot2.durum == "Stokta"

    def test_proforma_to_order_conversion_and_lot_reservation_lifecycle(self, siparis_env) -> None:
        _, TestSession, ids = siparis_env
        with TestSession() as s:
            # Firma kısaltması + tarih bazlı sıralı numara (MRM + 260412 + 01)
            assert (
                generate_next_siparis_no(
                    s,
                    firma_id=ids["f1_id"],
                    belge_tipi="PROFORMA",
                    belge_tarihi=date(2026, 4, 12),
                )
                == "MRM26041201"
            )

            # 1) TASLAK Proforma oluştur (Hafta sonu 2026-04-12 seçilince 10.04.2026 TCMB kuru otomatik gelmeli)
            sip, errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "TASLAK",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "USD",
                    "teslim_sekli": "FOB",
                    "odeme_sekli": "CAD - VESAİK MUKABİLİ",
                    "yukleme_limani": "izmir aliağa",
                    "varis_limani": "new york",
                    "ek_masraf_tutari": "450,00",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "kalinlik_genislik_cm": "2",
                        "adet": "20",
                        "birim": "M2",
                        "birim_fiyat": "42,50",
                        "rezerve_lot_id": str(ids["lot1_id"]),
                    },
                    {
                        "kategori": "EBATLI",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "boy_cm": "60",
                        "yukseklik_cm": "60",
                        "kalinlik_genislik_cm": "2",
                        "kasa_adedi": "5",
                        "kasa_ici_adet": "40",
                        "birim": "M2",
                        "birim_fiyat": "35,00",
                    },
                ],
            )
            assert errs == [] and sip is not None
            assert sip.siparis_no == "MRM26041201"
            assert sip.tcmb_kuru == Decimal("38.5250")
            assert sip.yukleme_limani == "İZMİR ALİAĞA"
            assert sip.varis_limani == "NEW YORK"
            # 120 * 42.50 = 5100.00 + 72 * 35.00 = 2520.00 -> ara_toplam = 7620.00; + 450 = 8070.00
            assert sip.ara_toplam == Decimal("7620.00")
            assert sip.genel_toplam == Decimal("8070.00")

            # TASLAK durumda lot henüz Rezerve olmamış (Stokta) olmalı
            lot1 = s.get(StokLotlari, ids["lot1_id"])
            assert lot1 is not None and lot1.durum == "Stokta"

            # 2) Proformayı tek tıkla Kesin Siparişe Dönüştür -> mevcut numara korunur + ONAYLANDI + Lot Rezerve!
            ok, c_errs = convert_proforma_to_order(s, sip)
            assert ok is True and c_errs == []
            assert sip.belge_tipi == "KESİN SİPARİŞ"
            assert sip.durum == "ONAYLANDI"
            assert sip.siparis_no == "MRM26041201"

            s.refresh(lot1)
            assert lot1.durum == "Rezerve"

            # 3) İPTAL edilince lot rezervasyonu otomatik kaldırılıp tekrar Stokta olmalı
            ok_ipt, ipt_errs = update_siparis_durum(s, sip, "İPTAL")
            assert ok_ipt is True and ipt_errs == []
            s.refresh(lot1)
            assert lot1.durum == "Stokta"


class TestSiparisWebRbacPrintAndGlobalSearch:
    def test_web_flow_company_isolation_print_and_global_search(self, siparis_env) -> None:
        app, TestSession, ids = siparis_env
        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        # Launchpad'de Pazarlama & Satış Hub'ı ve içinde Sipariş & Proforma kartı görünmeli
        lp = client.get("/")
        assert lp.status_code == 200
        assert "PAZARLAMA &amp; SATIŞ" in lp.text
        assert "/hub/pazarlama-satis" in lp.text
        hub_ps = client.get("/hub/pazarlama-satis")
        assert hub_ps.status_code == 200
        assert "Sipariş &amp; Proforma" in hub_ps.text

        # Yeni form boş fiyat/ölçü alanları ve placeholder="0,00" ile gelmeli
        form_resp = client.get("/siparis/yeni")
        assert form_resp.status_code == 200
        assert 'placeholder="0,00"' in form_resp.text
        assert "GLOBAL STONE IMPORTS LLC" in form_resp.text
        assert "TOROS OCAK MADENCİLİK A.Ş." not in form_resp.text

        # TCMB kur API'si
        api_resp = client.get("/siparis/api/tcmb-kur?tarih=2026-04-12&para_birimi=USD")
        assert api_resp.status_code == 200
        assert api_resp.get_json()["kur"] == "38,5250"

        # Yeni proforma kaydı POST
        create_resp = client.post(
            "/siparis/yeni",
            data={
                "belge_tipi": "PROFORMA",
                "durum": "ONAYLANDI",
                "cari_id": str(ids["musteri_id"]),
                "siparis_tarihi": "2026-04-12",
                "para_birimi": "USD",
                "tcmb_kuru": "38,5250",
                "teslim_sekli": "FOB",
                "odeme_sekli": "PEŞİN",
                "yukleme_limani": "İZMİR ALİAĞA",
                "varis_limani": "HOUSTON",
                "ek_masraf_tutari": "250,00",
                "item_kategori[]": ["PLAKA"],
                "item_tas_cinsi_id[]": [str(ids["tas_id"])],
                "item_yuzey_islemi_id[]": [str(ids["yuzey_id"])],
                "item_boy_cm[]": ["300"],
                "item_yukseklik_cm[]": ["200"],
                "item_kalinlik_genislik_cm[]": ["2"],
                "item_adet[]": ["10"],
                "item_kasa_adedi[]": [""],
                "item_kasa_ici_adet[]": [""],
                "item_birim[]": ["M2"],
                "item_miktar[]": [""],
                "item_birim_fiyat[]": ["50,00"],
                "item_rezerve_lot_id[]": [str(ids["lot1_id"])],
            },
            follow_redirects=True,
        )
        assert create_resp.status_code == 200
        assert "MRM26041201" in create_resp.text
        assert "3.250,00 USD" in create_resp.text
        assert "Rezerve" in create_resp.text

        with TestSession() as s:
            created = s.scalar(select(Siparisler).where(Siparisler.siparis_no == "MRM26041201"))
            assert created is not None
            sip_id = created.id

        # Yazdırılabilir Proforma (EN & TR)
        print_en = client.get(f"/siparis/{sip_id}/yazdir?lang=en")
        assert print_en.status_code == 200
        assert "PROFORMA INVOICE" in print_en.text
        assert "MERMER ERP A.Ş." in print_en.text
        assert "GLOBAL STONE IMPORTS LLC" in print_en.text

        print_tr = client.get(f"/siparis/{sip_id}/yazdir?lang=tr")
        assert print_tr.status_code == 200
        assert "PROFORMA FATURA" in print_tr.text

        # Global arama (belge no ve müşteri adı ile)
        srch = client.get("/search?q=MRM26041201")
        assert srch.status_code == 200
        assert "Sipariş &amp; Proforma" in srch.text
        assert "MRM26041201" in srch.text

        # Firma 2'ye geç -> Firma 1 siparişi listede gizli, detay/yazdır 404 dönmeli
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f2_id"])})
        assert "MRM26041201" not in client.get("/siparis/").text
        assert client.get(f"/siparis/{sip_id}").status_code == 404
        assert client.get(f"/siparis/{sip_id}/yazdir").status_code == 404

    def test_siparis_rbac_readonly_and_unauthorized_guards(self, siparis_env) -> None:
        app, TestSession, ids = siparis_env
        with TestSession() as s:
            # Sadece siparis okuma yetkili kullanıcı
            ro_user, _ = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "SIP_OKU",
                    "ad_soyad": "SİPARİŞ İZLEYİCİ",
                    "sifre": "pass1234",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
            )
            assert ro_user is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=ro_user,
                firma_id=ids["f1_id"],
                rol_adi="İZLEYİCİ",
                form={"perm_siparis_okuma": "on"},
            )
            # Sipariş yetkisi hiç olmayan kullanıcı
            no_user, _ = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "SIP_YOK",
                    "ad_soyad": "DEPO KULLANICI",
                    "sifre": "pass1234",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
            )
            assert no_user is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=no_user,
                firma_id=ids["f1_id"],
                rol_adi="DEPO",
                form={"perm_stok_okuma": "on"},
            )

        # Read-only kullanıcı
        c1 = app.test_client()
        c1.post("/auth/login", data={"kullanici_adi": "SIP_OKU", "sifre": "pass1234"})
        c1.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})
        lst = c1.get("/siparis/")
        assert lst.status_code == 200
        assert "+ Yeni Proforma / Sipariş" not in lst.text
        assert c1.get("/siparis/yeni").status_code == 403
        assert c1.post("/siparis/yeni", data={}).status_code == 403

        # Yetkisiz kullanıcı
        c2 = app.test_client()
        c2.post("/auth/login", data={"kullanici_adi": "SIP_YOK", "sifre": "pass1234"})
        c2.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})
        assert c2.get("/siparis/").status_code == 403


class TestLotAutoFillMetadataAndBlokConstraints:
    def test_lot_dropdown_embeds_all_autofill_data_attributes_for_blok_and_plaka(
        self, siparis_env
    ) -> None:
        app, TestSession, ids = siparis_env
        with TestSession() as s:
            depo1 = s.scalar(select(Depolar).where(Depolar.depo_kodu == "DEP-F1"))
            urun = s.scalar(select(Urunler).where(Urunler.urun_kodu == "URN-TRV-01"))
            assert depo1 is not None and urun is not None
            blok_lot = StokLotlari(
                firma_id=ids["f1_id"],
                lot_no="LOT-BLK-99",
                urun_id=urun.id,
                depo_id=depo1.id,
                tedarikci_id=ids["tedarikci_id"],
                kategori="BLOK",
                cinsi="TRAVERTEN",
                tas_cinsi_id=ids["tas_id"],
                yuzey_islemi=None,
                yuzey_islemi_id=None,
                blok_no="BLK-999",
                boy_cm=Decimal("300.00"),
                yukseklik_cm=Decimal("200.00"),
                en_cm=Decimal("165.00"),
                hacim_m3=Decimal("9.900"),
                tonaj=Decimal("26.730"),
                fiyatlandirma_birimi="TON",
                mevcut_miktar=Decimal("26.730"),
                birim_maliyet=Decimal("180.00"),
                para_birimi="USD",
                durum="Stokta",
            )
            s.add(blok_lot)
            s.commit()

        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        resp = client.get("/siparis/yeni")
        assert resp.status_code == 200
        html = resp.text
        # BLOK lotu data-* özellikleri eksiksiz gömülü olmalı
        assert 'data-kategori="BLOK"' in html
        assert 'data-boy="300,00"' in html
        assert 'data-yukseklik="200,00"' in html
        assert 'data-genislik="165,00"' in html
        assert 'data-hacim="9,900"' in html
        assert 'data-tonaj="26,730"' in html
        assert 'data-birim="TON"' in html
        # PLAKA lotu alan/adet/yüzey özellikleri gömülü olmalı
        assert 'data-kategori="PLAKA"' in html
        assert f'data-yuzey-islemi-id="{ids["yuzey_id"]}"' in html
        assert 'data-adet="20"' in html
        assert 'data-alan="120,000"' in html
        assert 'js-field-yuzey' in html

    def test_server_side_blok_forces_null_yuzey_and_restricts_unit_to_m3_or_ton(
        self, siparis_env
    ) -> None:
        _, TestSession, ids = siparis_env
        with TestSession() as s:
            # 1) BLOK için M2 veya ADET gönderilirse sunucu kesinlikle reddetmeli
            for bad_unit in ("M2", "ADET"):
                rec, errs = validate_and_save_siparis(
                    s,
                    {
                        "belge_tipi": "PROFORMA",
                        "durum": "TASLAK",
                        "cari_id": str(ids["musteri_id"]),
                        "siparis_tarihi": "2026-04-12",
                        "para_birimi": "USD",
                    },
                    firma_id=ids["f1_id"],
                    user_id=ids["admin_id"],
                    items=[
                        {
                            "kategori": "BLOK",
                            "tas_cinsi_id": str(ids["tas_id"]),
                            "yuzey_islemi_id": str(ids["yuzey_id"]),
                            "boy_cm": "300",
                            "yukseklik_cm": "200",
                            "kalinlik_genislik_cm": "165",
                            "birim": bad_unit,
                            "miktar": "10",
                            "birim_fiyat": "250,00",
                        }
                    ],
                )
                assert rec is None
                assert any("yalnızca M3 veya TON" in e for e in errs)

            # 2) BLOK için TON ve M3 kabul edilmeli, gönderilen yuzey_islemi_id zorla None yapılmalı
            rec_ok, errs_ok = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "TASLAK",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "USD",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "kalinlik_genislik_cm": "165",
                        "adet": "99",
                        "birim": "M3",
                        "birim_fiyat": "300,00",
                    },
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "kalinlik_genislik_cm": "165",
                        "birim": "TON",
                        "miktar": "26,730",
                        "birim_fiyat": "150,00",
                    },
                ],
            )
            assert errs_ok == [] and rec_ok is not None
            assert len(rec_ok.kalemler) == 2
            k1, k2 = rec_ok.kalemler
            assert k1.yuzey_islemi_id is None and k1.adet == 0
            assert k1.birim == "M3" and k1.miktar == Decimal("9.900")
            assert k1.satir_toplam == Decimal("2970.00")
            assert k2.yuzey_islemi_id is None and k2.birim == "TON"
            assert k2.miktar == Decimal("26.730") and k2.satir_toplam == Decimal("4009.50")


class TestExportPackingListAndCombinedPrint:
    def test_packing_list_calculations_and_routes_exclude_prices(self, siparis_env) -> None:
        app, TestSession, ids = siparis_env
        with TestSession() as s:
            depo1 = s.scalar(select(Depolar).where(Depolar.depo_kodu == "DEP-F1"))
            urun = s.scalar(select(Urunler).where(Urunler.urun_kodu == "URN-TRV-01"))
            assert depo1 is not None and urun is not None
            blok_lot = StokLotlari(
                firma_id=ids["f1_id"],
                lot_no="LOT-0001",
                urun_id=urun.id,
                depo_id=depo1.id,
                tedarikci_id=ids["tedarikci_id"],
                kategori="BLOK",
                cinsi="TRAVERTEN",
                tas_cinsi_id=ids["tas_id"],
                blok_no="MLS261",
                boy_cm=Decimal("300.00"),
                yukseklik_cm=Decimal("200.00"),
                en_cm=Decimal("165.00"),
                hacim_m3=Decimal("9.900"),
                tonaj=Decimal("26.730"),
                fiyatlandirma_birimi="M3",
                mevcut_miktar=Decimal("9.900"),
                birim_maliyet=Decimal("180.00"),
                para_birimi="USD",
                durum="Stokta",
            )
            s.add(blok_lot)
            s.commit()

            sip, errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "USD",
                    "teslim_sekli": "FOB",
                    "odeme_sekli": "PEŞİN",
                    "yukleme_limani": "İZMİR ALİAĞA",
                    "varis_limani": "NEW YORK",
                    "kasa_konteyner_notu": "1 X 20' OT KONTEYNER",
                    "ek_masraf_tutari": "350,00",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "kalinlik_genislik_cm": "165",
                        "birim": "M3",
                        "birim_fiyat": "310,00",
                        "rezerve_lot_id": str(blok_lot.id),
                    },
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "kalinlik_genislik_cm": "2",
                        "adet": "20",
                        "birim": "M2",
                        "birim_fiyat": "48,50",
                    },
                ],
            )
            assert errs == [] and sip is not None
            sip_loaded = get_siparis_by_id(s, sip.id)
            assert sip_loaded is not None

            packing = build_packing_list_data(s, sip_loaded)
            assert len(packing["rows"]) == 2
            r_blok, r_plaka = packing["rows"]

            # 1) Blok satırı: LOT-0001 / MLS261, yüzey işlemi yok, lot tonajı 26.730
            assert r_blok["ref_no"] == "LOT-0001 / MLS261"
            assert "HONLU" not in r_blok["aciklama"]
            assert r_blok["net_miktar"] == Decimal("9.900")
            assert r_blok["net_ton"] == Decimal("26.730")
            assert r_blok["brut_ton"] == Decimal("26.730")

            # 2) Plaka satırı: 120 m² * 0.02 m * 2.70 = 6.480 ton net, + 0.050 dara = 6.530 ton brüt
            assert r_plaka["ref_no"] == "#2"
            assert "HONLU" in r_plaka["aciklama"]
            assert r_plaka["net_miktar"] == Decimal("120.000")
            assert r_plaka["net_ton"] == Decimal("6.480")
            assert r_plaka["brut_ton"] == Decimal("6.530")

            # Alt toplamlar
            tot = packing["totals"]
            assert tot["toplam_paket"] == 2
            assert tot["toplam_parca"] == 21
            assert tot["toplam_m2"] == Decimal("120.000")
            assert tot["toplam_m3"] == Decimal("9.900")
            assert tot["toplam_net_ton"] == Decimal("33.210")
            assert tot["toplam_brut_ton"] == Decimal("33.260")
            assert tot["toplam_net_kg"] == Decimal("33210")
            assert tot["toplam_brut_kg"] == Decimal("33260")

            # Fiyat alanları kesinlikle bulunmamalı
            for row_dict in packing["rows"]:
                assert "birim_fiyat" not in row_dict
                assert "satir_toplam" not in row_dict
            sip_id = sip.id

        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        # Detay ekranı yeni yazdırma butonlarını içermeli
        detail = client.get(f"/siparis/{sip_id}")
        assert detail.status_code == 200
        assert "Packing List (TR)" in detail.text
        assert "Packing List (EN)" in detail.text
        assert "Proforma + Packing List (EN)" in detail.text

        # Tekil Packing List (EN & TR) -> HTTP 200 ve SIFIR fiyat/tutar!
        pl_en = client.get(f"/siparis/{sip_id}/packing-list?lang=en")
        assert pl_en.status_code == 200
        assert "PACKING LIST" in pl_en.text
        assert "LOT-0001 / MLS261" in pl_en.text
        assert "MERMER ERP A.Ş." in pl_en.text
        assert "GLOBAL STONE IMPORTS LLC" in pl_en.text
        assert "33,260 ton" in pl_en.text
        assert "33.260 kg" in pl_en.text
        assert "Unit Price" not in pl_en.text
        assert "GRAND TOTAL" not in pl_en.text
        assert "310,00 USD" not in pl_en.text
        assert "48,50 USD" not in pl_en.text

        pl_tr = client.get(f"/siparis/{sip_id}/packing-list?lang=tr")
        assert pl_tr.status_code == 200
        assert "ÇEKİ LİSTESİ (PACKING LIST)" in pl_tr.text
        assert "Birim Fiyat" not in pl_tr.text
        assert "GENEL TOPLAM" not in pl_tr.text

        # Birleşik Proforma + Packing List (EN & TR) -> tek çıktıda page-break ile ikisi birden
        combo_en = client.get(f"/siparis/{sip_id}/yazdir?lang=en&paket=1")
        assert combo_en.status_code == 200
        assert "PROFORMA INVOICE" in combo_en.text
        assert "page-break" in combo_en.text
        assert "PACKING LIST" in combo_en.text
        assert "LOT-0001 / MLS261" in combo_en.text

        combo_tr = client.get(f"/siparis/{sip_id}/yazdir?lang=tr&paket=1")
        assert combo_tr.status_code == 200
        assert "PROFORMA FATURA" in combo_tr.text
        assert "ÇEKİ LİSTESİ (PACKING LIST)" in combo_tr.text

        # Çoklu firma izolasyonu: Firma 2 bu Packing List'i göremez (404)
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f2_id"])})
        assert client.get(f"/siparis/{sip_id}/packing-list").status_code == 404


class TestSalesRegimesVatWithholdingAndCategoryLotFilter:
    def test_all_five_sales_regimes_vat_and_cari_borc_tutari(self, siparis_env) -> None:
        """5 satış türünün tamamı (IHRACAT, YURT_ICI_KDVLI, IHRAC_KAYITLI, TEVKIFATLI, KDV_MUAF)
        için KDV matrahı, hesaplanan KDV, tevkifat ve cari_borc_tutari kesin Decimal doğrulanır."""
        app, TestSession, ids = siparis_env
        # Kalem: 100 m² × 100,00 = 10.000,00 + Ek masraf 2.000,00 => Matrah = 12.000,00
        base_item = [
            {
                "kategori": "PLAKA",
                "tas_cinsi_id": str(ids["tas_id"]),
                "yuzey_islemi_id": str(ids["yuzey_id"]),
                "boy_cm": "250",
                "yukseklik_cm": "200",
                "kalinlik_genislik_cm": "2",
                "adet": "20",  # 250 * 200 * 20 / 10000 = 100.000 m²
                "birim": "M2",
                "birim_fiyat": "100,00",
            }
        ]

        with TestSession() as s:
            # 1) IHRACAT (%0 istisna)
            s_ihr, e1 = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "TASLAK",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "USD",
                    "ek_masraf_tutari": "2.000,00",
                    "satis_turu": "IHRACAT",
                    "kdv_orani": "20",  # IHRACAT'ta zorla 0 olmalı
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=base_item,
            )
            assert e1 == [] and s_ihr is not None
            assert s_ihr.kdv_orani == Decimal("0.00")
            assert s_ihr.kdv_matrahi == Decimal("12000.00")
            assert s_ihr.hesaplanan_kdv == Decimal("0.00")
            assert s_ihr.cariye_yansiyan_kdv == Decimal("0.00")
            assert s_ihr.cari_borc_tutari == Decimal("12000.00")

            # 2) YURT_ICI_KDVLI (%20 KDV)
            s_kdv, e2 = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "KESİN SİPARİŞ",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "TRY",
                    "ek_masraf_tutari": "2.000,00",
                    "satis_turu": "YURT_ICI_KDVLI",
                    "kdv_orani": "20",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=base_item,
            )
            assert e2 == [] and s_kdv is not None
            assert s_kdv.kdv_orani == Decimal("20.00")
            assert s_kdv.kdv_matrahi == Decimal("12000.00")
            assert s_kdv.hesaplanan_kdv == Decimal("2400.00")
            assert s_kdv.tevkif_edilen_kdv == Decimal("0.00")
            assert s_kdv.cariye_yansiyan_kdv == Decimal("2400.00")
            assert s_kdv.genel_toplam == Decimal("14400.00")
            assert s_kdv.cari_borc_tutari == Decimal("14400.00")

            # 3) IHRAC_KAYITLI (3065/11-1c, %20 KDV hesaplanır ama tahsil edilmez -> cari borç = matrah)
            s_ik, e3 = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "KESİN SİPARİŞ",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "TRY",
                    "ek_masraf_tutari": "2.000,00",
                    "satis_turu": "IHRAC_KAYITLI",
                    "kdv_orani": "20",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=base_item,
            )
            assert e3 == [] and s_ik is not None
            assert s_ik.kdv_matrahi == Decimal("12000.00")
            assert s_ik.hesaplanan_kdv == Decimal("2400.00")
            assert s_ik.cariye_yansiyan_kdv == Decimal("0.00")
            assert s_ik.genel_toplam == Decimal("14400.00")
            assert s_ik.cari_borc_tutari == Decimal("12000.00")
            ik_id = s_ik.id

            # 4) TEVKIFATLI (%20 KDV, 7/10 tevkifat -> 2400 * 7/10 = 1680 tevkif, 720 cariye yansır -> 12720)
            s_tev, e4 = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "KESİN SİPARİŞ",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "TRY",
                    "ek_masraf_tutari": "2.000,00",
                    "satis_turu": "TEVKIFATLI",
                    "kdv_orani": "20",
                    "tevkifat_orani": "7/10",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=base_item,
            )
            assert e4 == [] and s_tev is not None
            assert s_tev.tevkifat_orani == "7/10"
            assert s_tev.hesaplanan_kdv == Decimal("2400.00")
            assert s_tev.tevkif_edilen_kdv == Decimal("1680.00")
            assert s_tev.cariye_yansiyan_kdv == Decimal("720.00")
            assert s_tev.cari_borc_tutari == Decimal("12720.00")
            tev_id = s_tev.id

            # 5) KDV_MUAF (%0 muafiyet)
            s_muaf, e5 = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "TASLAK",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "TRY",
                    "ek_masraf_tutari": "2.000,00",
                    "satis_turu": "KDV_MUAF",
                    "kdv_orani": "10",  # KDV_MUAF'ta zorla 0 olmalı
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=base_item,
            )
            assert e5 == [] and s_muaf is not None
            assert s_muaf.kdv_orani == Decimal("0.00")
            assert s_muaf.hesaplanan_kdv == Decimal("0.00")
            assert s_muaf.cariye_yansiyan_kdv == Decimal("0.00")
            assert s_muaf.cari_borc_tutari == Decimal("12000.00")

        # Detay ve yazdırma ekranlarında İhraç Kayıtlı kanun ibaresi ve Tevkifat kırılımı görünmeli
        client = app.test_client()
        client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
        client.post("/auth/firma-sec", data={"firma_id": str(ids["f1_id"])})

        det_ik = client.get(f"/siparis/{ik_id}")
        assert det_ik.status_code == 200
        assert "3065 Sayılı KDV Kanunu 11/1-c Maddesi" in det_ik.text
        assert "12.000,00 TRY" in det_ik.text
        assert "2.400,00 TRY" in det_ik.text

        prt_ik = client.get(f"/siparis/{ik_id}/yazdir?lang=tr")
        assert prt_ik.status_code == 200
        assert "3065 Sayılı KDV Kanunu 11/1-c" in prt_ik.text
        assert "CARİYE YANSIYACAK NET TUTAR" in prt_ik.text

        det_tev = client.get(f"/siparis/{tev_id}")
        assert det_tev.status_code == 200
        assert "7/10" in det_tev.text
        assert "1.680,00 TRY" in det_tev.text
        assert "720,00 TRY" in det_tev.text
        assert "12.720,00 TRY" in det_tev.text

    def test_category_lot_mismatch_is_rejected_by_server(self, siparis_env) -> None:
        """PLAKA kategorisindeki lotun BLOK kalemine bağlanması sunucu tarafında reddedilmelidir."""
        _, TestSession, ids = siparis_env
        with TestSession() as s:
            rec, errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-04-12",
                    "para_birimi": "USD",
                    "satis_turu": "IHRACAT",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "kalinlik_genislik_cm": "165",
                        "birim": "M3",
                        "birim_fiyat": "250,00",
                        "rezerve_lot_id": str(ids["lot1_id"]),  # lot1 PLAKA kategorisinde!
                    }
                ],
            )
            assert rec is None
            assert any("kategorisinde" in e for e in errs)
