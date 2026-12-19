"""Nakit Akışı & Vade Projeksiyonu (/finans/nakit-akisi) servis, UI, Excel ve Hub/RBAC testleri."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.cashflow import build_cashflow_projection
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    Cariler,
    CekSenetler,
    Firmalar,
    KasaBanka,
    KasaBankaHareketleri,
    Kullanicilar,
)
from modules.auth.services import validate_and_save_kullanici
from modules.fatura.models import Faturalar
from modules.gelen_fatura.models import GelenFaturalar
from modules.siparis.models import Siparisler


@pytest.fixture()
def cashflow_env(monkeypatch):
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

    today = date.today()
    with TestSession() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)

        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert firma is not None and admin is not None

        musteri = Cariler(
            cari_kodu="CRI-CF-M01",
            unvan="EGE MERMER MÜŞTERİ LTD.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            sehir="İZMİR",
            para_birimi="TRY",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="CRI-CF-T01",
            unvan="AFYON OCAK TEDARİK A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="AFYON",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([musteri, tedarikci])
        s.flush()

        # Başlangıç Kasa/Banka Bakiyeleri: TRY=10.000,00 | USD=5.000,00 | EUR=2.000,00
        kb_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KB-CF-TRY",
            hesap_adi="Merkez TL Bankası",
            hesap_tipi="Banka",
            para_birimi="TRY",
            guncel_bakiye=Decimal("10000.00"),
            kmh_limiti=Decimal("5000.00"),
            aktif=True,
        )
        kb_usd = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KB-CF-USD",
            hesap_adi="İhracat USD Bankası",
            hesap_tipi="Banka",
            para_birimi="USD",
            guncel_bakiye=Decimal("5000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        kb_eur = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KB-CF-EUR",
            hesap_adi="Avrupa EUR Kasası",
            hesap_tipi="Kasa",
            para_birimi="EUR",
            guncel_bakiye=Decimal("2000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        s.add_all([kb_try, kb_usd, kb_eur])
        s.flush()

        # 1) Açık Satış Faturası (TRY, +10 gün): 25.000 TL ama 5.000 TL kısmi tahsil edilmiş -> 20.000 TL açık
        sf_acik = Faturalar(
            firma_id=firma.id,
            fatura_no="SF-CF-001",
            fatura_tipi="SATIS_YURTICI",
            cari_id=musteri.id,
            fatura_tarihi=today,
            vade_tarihi=today + timedelta(days=10),
            para_birimi="TRY",
            kur=Decimal("1.0000"),
            ara_toplam=Decimal("25000.00"),
            kdv_orani=Decimal("0.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("25000.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )
        # Taslak fatura projeksiyona girmemeli
        sf_taslak = Faturalar(
            firma_id=firma.id,
            fatura_no="SF-CF-TASLAK",
            fatura_tipi="SATIS_YURTICI",
            cari_id=musteri.id,
            fatura_tarihi=today,
            vade_tarihi=today + timedelta(days=6),
            para_birimi="TRY",
            kur=Decimal("1.0000"),
            ara_toplam=Decimal("99000.00"),
            kdv_orani=Decimal("0.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("99000.00"),
            durum="TASLAK",
            olusturan_id=admin.id,
        )
        s.add_all([sf_acik, sf_taslak])
        s.flush()

        # Kısmi tahsilat (5.000 TRY) -> SF-CF-001 kalanı 20.000 TRY olmalı
        s.add(
            KasaBankaHareketleri(
                firma_id=firma.id,
                kasa_banka_id=kb_try.id,
                cari_id=musteri.id,
                fatura_id=sf_acik.id,
                tarih=today,
                islem_turu="TAHSILAT",
                belge_no="THS-CF-01",
                aciklama="Kısmi tahsilat",
                tutar=Decimal("5000.00"),
                para_birimi="TRY",
                cari_tutar=Decimal("5000.00"),
                cari_para_birimi="TRY",
                kur_degeri=Decimal("1.0000"),
                durum="AKTİF",
                aktif=True,
                olusturan_id=admin.id,
            )
        )

        # 2) Portföydeki Alınan Çek (TRY, +15 gün): +12.000 TL giriş
        cek_alinan = CekSenetler(
            firma_id=firma.id,
            portfoy_no="CS-AL-001",
            evrak_turu="CEK",
            yon="ALINAN",
            belge_no="CEK-M-1001",
            kesideci_cari_id=musteri.id,
            duzenleme_tarihi=today,
            vade_tarihi=today + timedelta(days=15),
            tutar=Decimal("12000.00"),
            para_birimi="TRY",
            uygulanan_kur=Decimal("1.0000"),
            durum="PORTFOYDE",
            olusturan_id=admin.id,
        )
        # Tahsil edilmiş çek projeksiyona girmemeli
        cek_kapali = CekSenetler(
            firma_id=firma.id,
            portfoy_no="CS-AL-KAPALI",
            evrak_turu="CEK",
            yon="ALINAN",
            belge_no="CEK-M-1002",
            kesideci_cari_id=musteri.id,
            duzenleme_tarihi=today,
            vade_tarihi=today + timedelta(days=12),
            tutar=Decimal("50000.00"),
            para_birimi="TRY",
            uygulanan_kur=Decimal("1.0000"),
            durum="TAHSIL_EDILDI",
            olusturan_id=admin.id,
        )

        # 3) Açık Gelen Fatura (TRY, +5 gün): -18.000 TL çıkış -> 10.000 - 18.000 = -8.000 (EKSİ UYARI!)
        gf_acik = GelenFaturalar(
            firma_id=firma.id,
            cari_id=tedarikci.id,
            fatura_no="GF-CF-001",
            fatura_tarihi=today,
            vade_tarihi=today + timedelta(days=5),
            gider_tipi="HAMMADDE_BLOK",
            para_birimi="TRY",
            kur=Decimal("1.0000"),
            matrah=Decimal("15000.00"),
            kdv_orani=Decimal("20.00"),
            kdv_tutari=Decimal("3000.00"),
            genel_toplam=Decimal("18000.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )
        # Ödenmiş gelen fatura projeksiyona girmemeli
        gf_odendi = GelenFaturalar(
            firma_id=firma.id,
            cari_id=tedarikci.id,
            fatura_no="GF-CF-ODENDI",
            fatura_tarihi=today,
            vade_tarihi=today + timedelta(days=7),
            gider_tipi="NAKLIYE",
            para_birimi="TRY",
            kur=Decimal("1.0000"),
            matrah=Decimal("10000.00"),
            kdv_orani=Decimal("20.00"),
            kdv_tutari=Decimal("2000.00"),
            genel_toplam=Decimal("12000.00"),
            durum="ODENDI",
            olusturan_id=admin.id,
        )

        # 4) Verilen Çek (TRY, +20 gün): -15.000 TL çıkış
        cek_verilen = CekSenetler(
            firma_id=firma.id,
            portfoy_no="CS-VR-001",
            evrak_turu="CEK",
            yon="VERILEN",
            belge_no="CEK-K-2001",
            kesideci_cari_id=tedarikci.id,
            duzenleme_tarihi=today,
            vade_tarihi=today + timedelta(days=20),
            tutar=Decimal("15000.00"),
            para_birimi="TRY",
            uygulanan_kur=Decimal("1.0000"),
            durum="PORTFOYDE",
            olusturan_id=admin.id,
        )

        # 5) 45 gün vadeli USD satış faturası (30 günde görünmez, 60 günde görünür)
        sf_usd_45 = Faturalar(
            firma_id=firma.id,
            fatura_no="SF-CF-USD45",
            fatura_tipi="SATIS_IHRACAT",
            cari_id=musteri.id,
            fatura_tarihi=today,
            vade_tarihi=today + timedelta(days=45),
            para_birimi="USD",
            kur=Decimal("38.0000"),
            ara_toplam=Decimal("8500.00"),
            kdv_orani=Decimal("0.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("8500.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )

        # 6) Kesinleşmiş Sipariş (USD, +18 gün): opsiyonel filtreyle dahil edilir
        sip_kesin = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="SIP-CF-001",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri.id,
            siparis_tarihi=today,
            tahmini_sevk_tarihi=today + timedelta(days=18),
            para_birimi="USD",
            tcmb_kuru=Decimal("38.0000"),
            ara_toplam=Decimal("4000.00"),
            genel_toplam=Decimal("4000.00"),
            cari_borc_tutari=Decimal("4000.00"),
        )

        s.add_all([cek_alinan, cek_kapali, gf_acik, gf_odendi, cek_verilen, sf_usd_45, sip_kesin])
        s.commit()

        ids = {
            "firma_id": firma.id,
            "sf_acik_id": sf_acik.id,
            "gf_acik_id": gf_acik.id,
            "cek_alinan_id": cek_alinan.id,
            "cek_verilen_id": cek_verilen.id,
            "sip_kesin_id": sip_kesin.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids, today
    test_engine.dispose()


def _login_and_select_firma(client, username: str, password: str, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": username, "sifre": password})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


class TestCashflowProjectionCore:
    def test_30_day_projection_exact_math_and_negative_day_warning(self, cashflow_env) -> None:
        _, TestSession, ids, today = cashflow_env
        with TestSession() as s:
            proj = build_cashflow_projection(
                s,
                firma_id=ids["firma_id"],
                ufuk="30",
                today=today,
            )

        by_pb = {c["para_birimi"]: c for c in proj["currency_summary"]}

        # TRY: Başlangıç 10.000
        # +5g Gelen Fatura -18.000 -> Kümülatif -8.000 (EKSİ UYARI!)
        # +10g Satış Faturası (25.000 - 5.000 kısmi) +20.000 -> Kümülatif +12.000
        # +15g Alınan Çek +12.000 -> Kümülatif +24.000
        # +20g Verilen Çek -15.000 -> Kümülatif +9.000
        assert by_pb["TRY"]["baslangic"] == Decimal("10000.00")
        assert by_pb["TRY"]["giris"] == Decimal("32000.00")
        assert by_pb["TRY"]["cikis"] == Decimal("33000.00")
        assert by_pb["TRY"]["projeksiyon"] == Decimal("9000.00")
        assert by_pb["TRY"]["min_bakiye"] == Decimal("-8000.00")
        assert by_pb["TRY"]["eksi_uyari"] is True
        assert by_pb["TRY"]["ilk_eksi_tarih"] == today + timedelta(days=5)
        assert proj["has_negative_warning"] is True

        # Taslak fatura, ödenen gelen fatura ve tahsil edilen çek hariç tutulmalı
        belge_nolar = {it.belge_no for it in proj["period_items"]}
        assert "SF-CF-001" in belge_nolar
        assert "CS-AL-001" in belge_nolar
        assert "GF-CF-001" in belge_nolar
        assert "CS-VR-001" in belge_nolar
        assert "SF-CF-TASLAK" not in belge_nolar
        assert "GF-CF-ODENDI" not in belge_nolar
        assert "CS-AL-KAPALI" not in belge_nolar
        assert "SF-CF-USD45" not in belge_nolar  # 45 gün -> 30 günlük ufuk dışı
        assert "SIP-CF-001" not in belge_nolar  # siparis_dahil=False

        # Günlük yürüyen bakiye sırası doğrulaması
        day_map = {d["tarih"]: d for d in proj["daily_rows"]}
        assert day_map[today + timedelta(days=5)]["kumulatif"]["TRY"] == Decimal("-8000.00")
        assert day_map[today + timedelta(days=5)]["eksi_uyari"] is True
        assert day_map[today + timedelta(days=10)]["kumulatif"]["TRY"] == Decimal("12000.00")
        assert day_map[today + timedelta(days=15)]["kumulatif"]["TRY"] == Decimal("24000.00")
        assert day_map[today + timedelta(days=20)]["kumulatif"]["TRY"] == Decimal("9000.00")

    def test_60_day_horizon_and_optional_confirmed_orders(self, cashflow_env) -> None:
        _, TestSession, ids, today = cashflow_env
        with TestSession() as s:
            proj = build_cashflow_projection(
                s,
                firma_id=ids["firma_id"],
                ufuk="60",
                siparis_dahil=True,
                today=today,
            )

        by_pb = {c["para_birimi"]: c for c in proj["currency_summary"]}
        # USD: Başlangıç 5.000 + Sipariş 4.000 (+18g) + Satış Faturası 8.500 (+45g) = 17.500
        assert by_pb["USD"]["baslangic"] == Decimal("5000.00")
        assert by_pb["USD"]["giris"] == Decimal("12500.00")
        assert by_pb["USD"]["projeksiyon"] == Decimal("17500.00")

        belge_nolar = {it.belge_no for it in proj["period_items"]}
        assert "SF-CF-USD45" in belge_nolar
        assert "SIP-CF-001" in belge_nolar


class TestCashflowRoutesExcelAndRbac:
    def test_cashflow_views_links_and_excel_export(self, cashflow_env) -> None:
        app, _, ids, today = cashflow_env
        client = app.test_client()
        _login_and_select_firma(client, "ADMIN", "123456", ids["firma_id"])

        # Günlük görünüm + eksi uyarı + belge detay linkleri
        r_daily = client.get("/finans/nakit-akisi?ufuk=30&gorunum=gunluk&siparis_dahil=1")
        assert r_daily.status_code == 200
        html = r_daily.text
        assert "Nakit Akışı &amp; Vade Projeksiyonu" in html
        assert "Eksi Nakit Uyarısı:" in html
        assert f'/fatura/{ids["sf_acik_id"]}' in html
        assert f'/gelen-faturalar/{ids["gf_acik_id"]}' in html
        assert f'/ceksenet/{ids["cek_alinan_id"]}' in html
        assert f'/ceksenet/{ids["cek_verilen_id"]}' in html
        assert f'/siparis/{ids["sip_kesin_id"]}' in html

        # Haftalık ve Takvim görünümleri + Özel tarih aralığı
        r_weekly = client.get("/finans/nakit-akisi?ufuk=60&gorunum=haftalik")
        assert r_weekly.status_code == 200
        assert "Haftalık Vade Özeti" in r_weekly.text

        r_cal = client.get("/finans/nakit-akisi?ufuk=30&gorunum=takvim")
        assert r_cal.status_code == 200
        assert "Vade Takvimi" in r_cal.text

        bas = today.isoformat()
        bit = (today + timedelta(days=90)).isoformat()
        r_custom = client.get(f"/finans/nakit-akisi?ufuk=ozel&baslangic={bas}&bitis={bit}&para_birimi=TRY")
        assert r_custom.status_code == 200
        assert "SF-CF-001" in r_custom.text

        # Excel (.xlsx) dışa aktarma
        r_xlsx = client.get("/finans/nakit-akisi/export?ufuk=30")
        assert r_xlsx.status_code == 200
        assert (
            r_xlsx.mimetype
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        wb = load_workbook(BytesIO(r_xlsx.data))
        ws = wb.active
        assert ws is not None
        all_text = " ".join(
            str(cell.value)
            for row in ws.iter_rows(values_only=False)
            for cell in row
            if cell.value is not None
        )
        assert "NAKİT AKIŞI" in all_text
        assert "SF-CF-001" in all_text
        assert "CS-AL-001" in all_text
        assert "GF-CF-001" in all_text
        assert "CS-VR-001" in all_text

    def test_muhasebe_hub_quick_access_and_rbac_matrix(self, cashflow_env) -> None:
        app, TestSession, ids, _ = cashflow_env
        client = app.test_client()
        _login_and_select_firma(client, "ADMIN", "123456", ids["firma_id"])

        # Muhasebe & Finans Hub kartı ve üst bar hızlı erişimi
        r_hub = client.get("/hub/muhasebe-finans")
        assert r_hub.status_code == 200
        assert "Nakit Akışı &amp; Vade Projeksiyonu" in r_hub.text
        assert "Nakit Akışı &amp; Vade" in r_hub.text
        assert "/finans/nakit-akisi" in r_hub.text

        # RBAC: nakit-akisi kartı OLMAYAN muhasebe kullanıcısı -> 403
        with TestSession() as s:
            u_no, errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "FINANS_KISITLI",
                    "ad_soyad": "Kısıtlı Finans",
                    "sifre": "123456",
                    "birim": "MUHASEBE_FINANS",
                    "aktif": "1",
                },
                izinli_hublar=["muhasebe-finans"],
                izinli_kartlar=["tahsilat-odeme"],
                yetkili_firma_ids=[ids["firma_id"]],
                genel_islem_yetkisi="OKUMA",
            )
            assert not errs and u_no is not None

            # nakit-akisi kartı OLAN kullanıcı -> 200
            u_ok, errs2 = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "FINANS_NAKIT",
                    "ad_soyad": "Nakit Akışı Uzmanı",
                    "sifre": "123456",
                    "birim": "MUHASEBE_FINANS",
                    "aktif": "1",
                },
                izinli_hublar=["muhasebe-finans"],
                izinli_kartlar=["nakit-akisi"],
                yetkili_firma_ids=[ids["firma_id"]],
                genel_islem_yetkisi="OKUMA",
            )
            assert not errs2 and u_ok is not None

        c_no = app.test_client()
        _login_and_select_firma(c_no, "FINANS_KISITLI", "123456", ids["firma_id"])
        assert c_no.get("/finans/nakit-akisi").status_code == 403
        assert c_no.get("/finans/nakit-akisi/export").status_code == 403

        c_ok = app.test_client()
        _login_and_select_firma(c_ok, "FINANS_NAKIT", "123456", ids["firma_id"])
        assert c_ok.get("/finans/nakit-akisi").status_code == 200
        assert c_ok.get("/finans/nakit-akisi/export").status_code == 200
