"""Kapsamlı Cari Hesaplar (modules/cari/) test paketi.

Tüm 18 işlem alt tipinin BORC/ALACAK yönlerini, aynı/farklı döviz Kasa-Banka + Sözleşme Kuru
atomik eşleşmesini, Bakiye Transfer/Mahsup ters kaydını, düzenleme/gerekçeli iptal geri alımlarını,
DenetimKayitlari izini, Cari Detay + Kişiler/Temaslar + /cari/hareketler + Excel/PDF çıktısını doğrular.
"""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.accounting import get_invoice_paid_amount
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    CariFirmaBakiyeleri,
    CariHareketleri,
    CariKisiler,
    Cariler,
    CariTemaslar,
    DenetimKayitlari,
    DovizKurlari,
    Firmalar,
    KasaBanka,
    KasaBankaHareketleri,
    Kullanicilar,
)
from modules.cari.services import (
    cancel_cari_hareket_full,
    create_cari_hareket_full,
    create_cari_temas,
    get_cari_detail_context,
    list_all_cari_hareketleri,
    list_open_settlement_targets,
    save_cari_kisi,
    update_cari_hareket_full,
)
from modules.fatura.models import Faturalar
from modules.siparis.models import Siparisler


@pytest.fixture()
def cari_env(monkeypatch):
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
        assert firma and admin

        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 15),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        kasa_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KSA-TRY-C",
            hesap_adi="MERKEZ TL KASA",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("5000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        banka_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-TRY-C",
            hesap_adi="İŞ BANKASI TL",
            hesap_tipi="Banka",
            para_birimi="TRY",
            guncel_bakiye=Decimal("10000.00"),
            kmh_limiti=Decimal("5000.00"),
            aktif=True,
        )
        banka_usd = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-USD-C",
            hesap_adi="İŞ BANKASI USD",
            hesap_tipi="Banka",
            para_birimi="USD",
            guncel_bakiye=Decimal("2000.00"),
            kmh_limiti=Decimal("1000.00"),
            aktif=True,
        )
        musteri = Cariler(
            cari_kodu="CRI-MUS-01",
            unvan="APEX STONE USA LLC",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            sehir="NEW YORK",
            para_birimi="USD",
            telefon="+1 555 0100",
            eposta="billing@apexstone.test",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="CRI-TED-01",
            unvan="DENİZLİ TRAVERTEN OCAK A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="DENİZLİ",
            para_birimi="USD",
            telefon="0258 555 0000",
            eposta="muhasebe@denizliocak.test",
            aktif=True,
        )
        karsi_cari = Cariler(
            cari_kodu="CRI-KRS-01",
            unvan="EGE LOJİSTİK LTD.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="İZMİR",
            para_birimi="USD",
            aktif=True,
        )
        s.add_all([kasa_try, banka_try, banka_usd, musteri, tedarikci, karsi_cari])
        s.flush()

        siparis = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="MRM-26121501",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri.id,
            siparis_tarihi=date(2026, 12, 10),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
            ara_toplam=Decimal("1000.00"),
            genel_toplam=Decimal("1000.00"),
            cari_borc_tutari=Decimal("1000.00"),
        )
        s.add(siparis)
        s.flush()

        overdue_fatura = Faturalar(
            firma_id=firma.id,
            fatura_no="MRM-FTR-0001",
            fatura_tipi="SATIS_IHRACAT",
            cari_id=musteri.id,
            siparis_id=siparis.id,
            fatura_tarihi=date(2026, 11, 1),
            vade_tarihi=date.today() - timedelta(days=10),
            para_birimi="USD",
            kur=Decimal("40.0000"),
            ara_toplam=Decimal("1000.00"),
            kdv_orani=Decimal("0.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("1000.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )
        s.add(overdue_fatura)
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "kasa_try_id": kasa_try.id,
            "banka_try_id": banka_try.id,
            "banka_usd_id": banka_usd.id,
            "musteri_id": musteri.id,
            "tedarikci_id": tedarikci.id,
            "karsi_cari_id": karsi_cari.id,
            "siparis_id": siparis.id,
            "fatura_id": overdue_fatura.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def test_all_18_islem_alt_tipi_directions(cari_env):
    """Tüm 18 işlem alt tipinin eksiksiz doğru BORC / ALACAK yönünde işlendiğini doğrular."""
    Session = cari_env["session_factory"]
    expected_borc = [
        ("ACILIS_BORC", False, False),
        ("SATIS_FATURASI", False, False),
        ("ODEME", True, False),
        ("VERILEN_CEK", False, False),
        ("AVANS_ODEMESI", True, False),
        ("VADE_FARKI_BORC", False, False),
        ("KUR_FARKI_BORC", False, False),
        ("IADE_ALIS", False, False),
        ("BAKIYE_TRANSFER", False, True),
    ]
    expected_alacak = [
        ("ACILIS_ALACAK", False, False),
        ("ALIS_FATURASI", False, False),
        ("TAHSILAT", True, False),
        ("ALINAN_CEK", False, False),
        ("AVANS_TAHSILATI", True, False),
        ("VADE_FARKI_ALACAK", False, False),
        ("KUR_FARKI_ALACAK", False, False),
        ("IADE_SATIS", False, False),
        ("MAHSUP", False, False),
    ]

    with Session() as s:
        for alt_tip, needs_kb, needs_karsi in expected_borc:
            payload = {
                "cari_id": str(cari_env["musteri_id"]),
                "islem_alt_tipi": alt_tip,
                "tarih": "2026-12-15",
                "tutar": "100,00",
                "para_birimi": "USD",
                "belge_no": f"DOC-{alt_tip[:8]}",
            }
            if needs_kb:
                payload["kasa_banka_hesap_id"] = str(cari_env["banka_usd_id"])
            if needs_karsi:
                payload["karsi_cari_id"] = str(cari_env["karsi_cari_id"])

            hrk, errs = create_cari_hareket_full(
                s, payload, firma_id=cari_env["firma_id"], user_id=cari_env["admin_id"]
            )
            assert not errs and hrk is not None, f"{alt_tip} hata verdi: {errs}"
            assert hrk.islem_alt_tipi == alt_tip
            assert hrk.yon == "BORC"
            assert hrk.borc == Decimal("100.00")
            assert hrk.alacak == Decimal("0.00")
            assert (hrk.kasa_banka_hareket_id is not None) == needs_kb

        for alt_tip, needs_kb, _ in expected_alacak:
            payload = {
                "cari_id": str(cari_env["musteri_id"]),
                "islem_alt_tipi": alt_tip,
                "tarih": "2026-12-15",
                "tutar": "50,00",
                "para_birimi": "USD",
                "belge_no": f"DOC-{alt_tip[:8]}",
            }
            if needs_kb:
                payload["kasa_banka_hesap_id"] = str(cari_env["banka_usd_id"])

            hrk, errs = create_cari_hareket_full(
                s, payload, firma_id=cari_env["firma_id"], user_id=cari_env["admin_id"]
            )
            assert not errs and hrk is not None, f"{alt_tip} hata verdi: {errs}"
            assert hrk.islem_alt_tipi == alt_tip
            assert hrk.yon == "ALACAK"
            assert hrk.alacak == Decimal("50.00")
            assert hrk.borc == Decimal("0.00")
            assert (hrk.kasa_banka_hareket_id is not None) == needs_kb

        # Toplam 9 * 100 = 900 borç, 9 * 50 = 450 alacak -> Net = 450.00 USD BORÇLU
        bakiye = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cari_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cari_env["musteri_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye is not None
        assert bakiye.borc_toplami == Decimal("900.00")
        assert bakiye.alacak_toplami == Decimal("450.00")
        assert bakiye.net_bakiye == Decimal("450.00")

        # Bakiye Transfer karşı cariye 100 USD ALACAK yazmış olmalı
        karsi_bak = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cari_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cari_env["karsi_cari_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert karsi_bak is not None
        assert karsi_bak.alacak_toplami == Decimal("100.00")
        assert karsi_bak.net_bakiye == Decimal("-100.00")


def test_same_and_cross_currency_kb_contract_rate_and_limits(cari_env):
    """Aynı döviz, farklı döviz (TCMB & Sözleşme Kuru), fatura kapama ve Kasa/KMH koruması."""
    Session = cari_env["session_factory"]
    with Session() as s:
        # 1) Aynı döviz: 250 USD Tahsilat -> USD Banka (+250 USD), satış faturası kapama + sipariş bağlantısı
        h1, errs1 = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_env["musteri_id"]),
                "islem_alt_tipi": "TAHSILAT",
                "tarih": "2026-12-15",
                "tutar": "250,00",
                "para_birimi": "USD",
                "kasa_banka_hesap_id": str(cari_env["banka_usd_id"]),
                "kapatilacak_belge": f"FATURA:{cari_env['fatura_id']}",
                "bagli_siparis_id": str(cari_env["siparis_id"]),
                "belge_no": "THS-USD-01",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not errs1 and h1 is not None
        assert h1.sozlesme_kuru_mu is False
        assert h1.uygulanan_kur == Decimal("40.0000")
        assert h1.bagli_fatura_id == cari_env["fatura_id"]
        assert h1.bagli_siparis_id == cari_env["siparis_id"]
        banka_usd = s.get(KasaBanka, cari_env["banka_usd_id"])
        assert banka_usd is not None and banka_usd.guncel_bakiye == Decimal("2250.00")
        assert get_invoice_paid_amount(s, cari_env["fatura_id"]) == Decimal("250.00")

        # 2) Farklı döviz + Sözleşme Kuru: 100 USD Avans Ödemesi -> TRY Bankadan 4.150,00 TRY çıkar (Kur: 41,5000)
        h2, errs2 = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_env["tedarikci_id"]),
                "islem_alt_tipi": "AVANS_ODEMESI",
                "tarih": "2026-12-15",
                "tutar": "100,00",
                "para_birimi": "USD",
                "sozlesme_kuru_mu": "1",
                "uygulanan_kur": "41,5000",
                "kasa_banka_hesap_id": str(cari_env["banka_try_id"]),
                "belge_no": "AVN-01",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not errs2 and h2 is not None
        assert h2.sozlesme_kuru_mu is True
        assert h2.uygulanan_kur == Decimal("41.5000")
        banka_try = s.get(KasaBanka, cari_env["banka_try_id"])
        assert banka_try is not None and banka_try.guncel_bakiye == Decimal("5850.00")
        kbh2 = s.get(KasaBankaHareketleri, h2.kasa_banka_hareket_id)
        assert kbh2 is not None and kbh2.tutar == Decimal("4150.00") and kbh2.cari_tutar == Decimal("100.00")

        # 3) Kasa eksi bakiye koruması: Kasa 5.000 TRY iken 200 USD (8.000 TRY) ödeme reddedilmeli
        h_fail, errs_fail = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_env["tedarikci_id"]),
                "islem_alt_tipi": "ODEME",
                "tarih": "2026-12-15",
                "tutar": "200,00",
                "para_birimi": "USD",
                "kasa_banka_hesap_id": str(cari_env["kasa_try_id"]),
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert h_fail is None and any("Yetersiz bakiye" in e for e in errs_fail)
        kasa_try = s.get(KasaBanka, cari_env["kasa_try_id"])
        assert kasa_try is not None and kasa_try.guncel_bakiye == Decimal("5000.00")

        # 4) Çek ile fatura kapama da açık fatura kalanını azaltmalı (250 + 150 = 400 ödenen -> 600 kalan)
        h_cek, errs_cek = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_env["musteri_id"]),
                "islem_alt_tipi": "ALINAN_CEK",
                "tarih": "2026-12-15",
                "vade_tarihi": "2027-01-15",
                "tutar": "150,00",
                "para_birimi": "USD",
                "kapatilacak_belge": f"FATURA:{cari_env['fatura_id']}",
                "belge_no": "CEK-99",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not errs_cek and h_cek is not None
        assert get_invoice_paid_amount(s, cari_env["fatura_id"]) == Decimal("400.00")
        targets = list_open_settlement_targets(
            s, firma_id=cari_env["firma_id"], cari_id=cari_env["musteri_id"]
        )
        assert len(targets["satis_faturalari"]) == 1
        assert targets["satis_faturalari"][0]["kalan"] == Decimal("600.00")


def test_edit_and_cancel_reverses_kb_partner_and_writes_audit(cari_env):
    """Hareket düzenleme ve gerekçeli iptalde kasa/banka + karşı cari + denetim kaydını doğrular."""
    Session = cari_env["session_factory"]
    with Session() as s:
        # A) Ödeme oluştur -> düzenle -> iptal et
        h_pay, errs = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_env["tedarikci_id"]),
                "islem_alt_tipi": "ODEME",
                "tarih": "2026-12-15",
                "tutar": "100,00",
                "para_birimi": "USD",
                "kasa_banka_hesap_id": str(cari_env["banka_usd_id"]),
                "belge_no": "ODM-EDIT-1",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not errs and h_pay is not None
        assert s.get(KasaBanka, cari_env["banka_usd_id"]).guncel_bakiye == Decimal("1900.00")

        # Tutarı 100 USD -> 300 USD olarak düzenle
        h_upd, u_errs = update_cari_hareket_full(
            s,
            h_pay,
            {
                "cari_id": str(cari_env["tedarikci_id"]),
                "islem_alt_tipi": "ODEME",
                "tarih": "2026-12-15",
                "tutar": "300,00",
                "para_birimi": "USD",
                "kasa_banka_hesap_id": str(cari_env["banka_usd_id"]),
                "belge_no": "ODM-EDIT-1",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not u_errs and h_upd is not None
        assert s.get(KasaBanka, cari_env["banka_usd_id"]).guncel_bakiye == Decimal("1700.00")
        ted_bak = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cari_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cari_env["tedarikci_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert ted_bak is not None and ted_bak.net_bakiye == Decimal("300.00")

        # Kısa gerekçe reddedilmeli
        ok_bad, bad_errs = cancel_cari_hareket_full(s, h_upd, gerekce="yok")
        assert not ok_bad and bad_errs

        # Geçerli gerekçe ile iptal -> Banka 1700 -> 2000 USD, Tedarikçi 300 -> 0 USD
        ok_c, c_errs = cancel_cari_hareket_full(s, h_upd, gerekce="Hatalı dekont girişi iptal edildi")
        assert ok_c and not c_errs
        assert s.get(KasaBanka, cari_env["banka_usd_id"]).guncel_bakiye == Decimal("2000.00")
        s.expire_all()
        ted_bak_after = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cari_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cari_env["tedarikci_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert ted_bak_after is not None and ted_bak_after.net_bakiye == Decimal("0.00")

        # B) Bakiye Transfer oluştur -> düzenle -> iptal et (her iki caride tam geri alım)
        h_tr, t_errs = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_env["musteri_id"]),
                "islem_alt_tipi": "BAKIYE_TRANSFER",
                "tarih": "2026-12-15",
                "tutar": "400,00",
                "para_birimi": "USD",
                "karsi_cari_id": str(cari_env["karsi_cari_id"]),
                "belge_no": "VRM-01",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not t_errs and h_tr is not None
        assert h_tr.kaynak_modul == "cari_transfer" and h_tr.kaynak_id is not None

        # 400 -> 550 USD düzenle
        h_tr_upd, tu_errs = update_cari_hareket_full(
            s,
            h_tr,
            {
                "cari_id": str(cari_env["musteri_id"]),
                "islem_alt_tipi": "BAKIYE_TRANSFER",
                "tarih": "2026-12-15",
                "tutar": "550,00",
                "para_birimi": "USD",
                "karsi_cari_id": str(cari_env["karsi_cari_id"]),
                "belge_no": "VRM-01",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not tu_errs and h_tr_upd is not None
        karsi_bak = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cari_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cari_env["karsi_cari_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert karsi_bak is not None and karsi_bak.net_bakiye == Decimal("-550.00")

        ok_tc, tc_errs = cancel_cari_hareket_full(s, h_tr_upd, gerekce="Yanlış cariye yapılan virman iptali")
        assert ok_tc and not tc_errs
        s.expire_all()
        partner = s.get(CariHareketleri, h_tr_upd.kaynak_id)
        assert partner is not None and partner.aktif is False and partner.durum == "İPTAL"
        karsi_bak_after = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cari_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cari_env["karsi_cari_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert karsi_bak_after is not None and karsi_bak_after.net_bakiye == Decimal("0.00")

        # Denetim kayıtları OLUSTURMA, GUNCELLEME ve IPTAL olarak yazılmış olmalı
        aud_types = set(
            s.scalars(
                select(DenetimKayitlari.islem_turu).where(DenetimKayitlari.modul == "CARI")
            ).all()
        )
        assert {"OLUSTURMA", "GUNCELLEME", "IPTAL"}.issubset(aud_types)


def test_cari_detail_kisiler_temaslar_apis_and_hareketler_list_exports(cari_env):
    """Cari detay bakiye/vadesi geçen/kişiler/temaslar, API'ler, Launchpad kartı ve /cari/hareketler Excel/PDF."""
    Session = cari_env["session_factory"]
    with Session() as s:
        # Tedarikçiye fazla ödeme -> "tedarikçi borçlu (fazla ödeme / avans)" etiketi test edilsin
        h_av, errs = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_env["tedarikci_id"]),
                "islem_alt_tipi": "AVANS_ODEMESI",
                "tarih": "2026-12-15",
                "tutar": "250,00",
                "para_birimi": "USD",
                "sozlesme_kuru_mu": "1",
                "uygulanan_kur": "42,1500",
                "kasa_banka_hesap_id": str(cari_env["banka_usd_id"]),
                "belge_no": "AVN-TED-01",
                "aciklama": "Ocak blok avansı",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not errs and h_av is not None

        ted = s.get(Cariler, cari_env["tedarikci_id"])
        assert ted is not None
        kisi, k_errs = save_cari_kisi(
            s,
            ted,
            {
                "ad_soyad": "Mehmet Yılmaz",
                "unvan": "Fabrika Müdürü",
                "telefon": "0532 111 2233",
                "eposta": "mehmet@denizliocak.test",
            },
            firma_id=cari_env["firma_id"],
        )
        assert not k_errs and kisi is not None

        temas, tm_errs = create_cari_temas(
            s,
            ted,
            {
                "tarih": "2026-12-15",
                "kanal": "WHATSAPP",
                "ozet": "Blok sevkiyat planı ve avans mutabakatı yapıldı.",
            },
            firma_id=cari_env["firma_id"],
            user_id=cari_env["admin_id"],
        )
        assert not tm_errs and temas is not None

        ctx = get_cari_detail_context(s, ted, firma_id=cari_env["firma_id"])
        assert ctx["bakiyeler"][0]["durum_etiketi"] == "tedarikçi borçlu (fazla ödeme / avans)"
        assert len(ctx["kisiler"]) == 1
        assert len(ctx["temaslar"]) == 1

        # Müşterinin vadesi geçmiş 1.000 USD faturası detayda Vadesi Geçen olarak görünmeli
        mus = s.get(Cariler, cari_env["musteri_id"])
        assert mus is not None
        mus_ctx = get_cari_detail_context(s, mus, firma_id=cari_env["firma_id"])
        assert mus_ctx["vadesi_gecen"] == [{"para_birimi": "USD", "tutar": Decimal("1000.00")}]

        # Genel liste filtresi
        all_data = list_all_cari_hareketleri(
            s,
            firma_id=cari_env["firma_id"],
            cari_id=str(cari_env["tedarikci_id"]),
            islem_alt_tipi="AVANS_ODEMESI",
            para_birimi="USD",
            evrak_no="AVN-TED-01",
        )
        assert len(all_data["items"]) == 1

    client = cari_env["app"].test_client()

    # 1) Launchpad'de Muhasebe & Finans Hub'ı ve içinde Cari Hareketler kartı
    lp = client.get("/")
    assert lp.status_code == 200
    lp_html = lp.get_data(as_text=True)
    assert "MUHASEBE &amp; FİNANS" in lp_html
    assert "/hub/muhasebe-finans" in lp_html
    hub_fin = client.get("/hub/muhasebe-finans")
    assert hub_fin.status_code == 200
    hub_html = hub_fin.get_data(as_text=True)
    assert "Cari Hareketler" in hub_html
    assert "/cari/hareketler" in hub_html

    # 2) Cari Kart Detay sayfası (/cari/<id>)
    ted_id = cari_env["tedarikci_id"]
    det = client.get(f"/cari/{ted_id}")
    assert det.status_code == 200
    det_html = det.get_data(as_text=True)
    assert "+ Hareket Ekle" in det_html
    assert "Ekstre Yazdır" in det_html
    assert "Sipariş Ekstresi" in det_html
    assert "Bilgi Düzenle" in det_html
    assert "+ Proforma" in det_html
    assert "+ Fatura" in det_html
    assert "tedarikçi borçlu (fazla ödeme / avans)" in det_html
    assert "1 USD = 42,1500 ₺ · Sözleşme Kuru" in det_html
    assert "MEHMET YILMAZ" in det_html
    assert "BLOK SEVKİYAT PLANI" in det_html

    # 3) HTTP POST ile Kişi ve Temas ekleme
    r_kisi = client.post(
        f"/cari/{ted_id}/kisiler/kaydet",
        data={"ad_soyad": "Ayşe Demir", "unvan": "Finans Uzmanı", "telefon": "0533 000 1122"},
        follow_redirects=True,
    )
    assert r_kisi.status_code == 200 and "AYŞE DEMİR" in r_kisi.get_data(as_text=True)

    r_temas = client.post(
        f"/cari/{ted_id}/temaslar/ekle",
        data={"tarih": "2026-12-15", "kanal": "TELEFON", "ozet": "Yıllık fiyat listesi görüşüldü"},
        follow_redirects=True,
    )
    assert r_temas.status_code == 200 and "YILLIK FİYAT LİSTESİ" in r_temas.get_data(as_text=True)

    # 4) JSON API'ler
    api_kur = client.get("/cari/api/tcmb-kur?tarih=2026-12-15&para_birimi=USD")
    assert api_kur.status_code == 200
    assert api_kur.get_json()["kur"] == "40,0000"

    api_belge = client.get(f"/cari/api/cari-belgeler/{cari_env['musteri_id']}")
    assert api_belge.status_code == 200
    belge_json = api_belge.get_json()
    assert len(belge_json["satis_faturalari"]) == 1
    assert len(belge_json["siparisler"]) == 1

    # 5) /cari/hareketler listesi + Excel & PDF export
    lst = client.get("/cari/hareketler?evrak_no=AVN-TED-01")
    assert lst.status_code == 200
    lst_html = lst.get_data(as_text=True)
    assert "AVN-TED-01" in lst_html
    assert "Avans Ödemesi" in lst_html

    ex = client.get("/cari/hareketler/export?format=excel&evrak_no=AVN-TED-01")
    assert ex.status_code == 200 and "spreadsheetml" in ex.content_type
    wb = load_workbook(io.BytesIO(ex.data))
    ws = wb.active
    assert ws is not None
    cells = [str(c) for row in ws.iter_rows(values_only=True) for c in row if c is not None]
    assert any("AVN-TED-01" in c for c in cells)

    pf = client.get("/cari/hareketler/export?format=pdf&evrak_no=AVN-TED-01")
    assert pf.status_code == 200 and pf.data.startswith(b"%PDF-")

    # 6) Veritabanında kişi ve temas kayıtlarının oluştuğunu doğrula
    with Session() as s:
        assert s.scalar(select(CariKisiler).where(CariKisiler.ad_soyad == "AYŞE DEMİR")) is not None
        assert s.scalar(select(CariTemaslar).where(CariTemaslar.kanal == "TELEFON")) is not None
