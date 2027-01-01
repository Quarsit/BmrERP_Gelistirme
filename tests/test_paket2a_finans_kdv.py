"""Paket 2A — Sabit Giderler, Nakit Plan Kalemleri, KDV İade Dosyaları & Aylık KDV Özeti testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.cashflow import build_cashflow_projection
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.kdv import calculate_monthly_kdv_summary
from core.models import (
    Cariler,
    DovizKurlari,
    Firmalar,
    KasaBanka,
    KasaBankaHareketleri,
    KdvIadeDosyalari,
    Kullanicilar,
    NakitPlanKalemleri,
    SabitGiderler,
)
from modules.fatura.models import Faturalar
from modules.finans import services
from modules.gelen_fatura.models import GelenFaturalar


@pytest.fixture()
def p2a_env(monkeypatch):
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=test_engine)
    TestSession = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    monkeypatch.setattr(core_db, "engine", test_engine)
    monkeypatch.setattr(core_db, "SessionLocal", TestSession)

    with TestSession() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        firma2 = Firmalar(kod="FRM-002", kisa_kod="DGR", unvan="DİĞER FİRMA A.Ş.", aktif=True)
        s.add(firma2)
        musteri = Cariler(
            cari_kodu="CRI-P2A-M", unvan="MÜŞTERİ LTD.", cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE", sehir="İZMİR", para_birimi="TRY", aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="CRI-P2A-T", unvan="TEDARİKÇİ A.Ş.", cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE", sehir="AFYON", para_birimi="TRY", aktif=True,
        )
        s.add_all([musteri, tedarikci])
        s.commit()
        ids = {
            "firma_id": firma.id,
            "firma2_id": firma2.id,
            "musteri_id": musteri.id,
            "tedarikci_id": tedarikci.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login(client, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


# ---------------------------------------------------------------------------
# Servis CRUD & doğrulama
# ---------------------------------------------------------------------------


def test_sabit_gider_service_crud_and_validation(p2a_env) -> None:
    _, Session, ids = p2a_env
    with Session() as s:
        rec, errors = services.save_sabit_gider(
            s,
            {"ad": "Ofis Kirası", "kategori": "KIRA", "tutar": "12.500,50",
             "para_birimi": "TRY", "odeme_gunu": "5", "kdv_orani": "20", "aktif": "1"},
            firma_id=ids["firma_id"],
        )
        assert not errors and rec is not None
        assert rec.tutar == Decimal("12500.50")
        assert isinstance(rec.tutar, Decimal)
        assert rec.kdv_orani == Decimal("20.00")

        # Geçersiz günler / tutar / döviz
        for bad in (
            {"ad": "X", "tutar": "10", "odeme_gunu": "0"},
            {"ad": "X", "tutar": "10", "odeme_gunu": "32"},
            {"ad": "X", "tutar": "0", "odeme_gunu": "5"},
            {"ad": "", "tutar": "10", "odeme_gunu": "5"},
            {"ad": "X", "tutar": "10", "odeme_gunu": "5", "para_birimi": "GBP"},
        ):
            bad.setdefault("kategori", "DIGER")
            bad_rec, errs = services.save_sabit_gider(s, bad, firma_id=ids["firma_id"])
            assert bad_rec is None and errs

        upd, errors = services.save_sabit_gider(
            s,
            {"ad": "Ofis Kirası", "kategori": "KIRA", "tutar": "13000", "para_birimi": "USD",
             "odeme_gunu": "10", "aktif": "0"},
            gider=rec,
        )
        assert not errors and upd is not None
        assert upd.aktif is False and upd.para_birimi == "USD" and upd.odeme_gunu == 10
        assert upd.kdv_orani is None

        ok, _ = services.toggle_sabit_gider_aktif(s, upd)
        assert ok and upd.aktif is True
        ok, _ = services.delete_sabit_gider(s, upd)
        assert ok
        assert s.scalar(select(SabitGiderler).where(SabitGiderler.id == rec.id)) is None


def test_nakit_plan_and_kdv_iade_service_crud(p2a_env) -> None:
    _, Session, ids = p2a_env
    with Session() as s:
        kalem, errors = services.save_nakit_plan_kalemi(
            s,
            {"tarih": "2026-12-25", "yon": "GIRIS", "aciklama": "Beklenen avans",
             "tutar": "1.000,25", "para_birimi": "EUR"},
            firma_id=ids["firma_id"],
        )
        assert not errors and kalem is not None
        assert kalem.tutar == Decimal("1000.25") and kalem.gerceklesti is False

        _, errs = services.save_nakit_plan_kalemi(
            s, {"tarih": "bozuk", "yon": "XX", "aciklama": "", "tutar": "-5"},
            firma_id=ids["firma_id"],
        )
        assert errs

        ok, _ = services.toggle_nakit_plan_gerceklesti(s, kalem)
        assert not ok and kalem.gerceklesti is False  # kasa/banka seçmeden gerçekleşemez

        dosya, errors = services.save_kdv_iade_dosyasi(
            s,
            {"donem": "2026-11", "tur": "IHRACAT", "tutar": "50.000,00",
             "durum": "VERGI_DAIRESINDE", "basvuru_tarihi": "2026-12-01"},
            firma_id=ids["firma_id"],
        )
        assert not errors and dosya is not None
        assert dosya.tutar == Decimal("50000.00")

        _, errs = services.save_kdv_iade_dosyasi(
            s, {"donem": "2026-13", "tur": "IHRACAT", "tutar": "10", "durum": "ODENDI"},
            firma_id=ids["firma_id"],
        )
        assert errs
        _, errs = services.save_kdv_iade_dosyasi(
            s,
            {"donem": "2026-11", "tur": "DIGER", "tutar": "10", "durum": "ODENDI",
             "basvuru_tarihi": "2026-12-10", "odeme_tarihi": "2026-12-01"},
            firma_id=ids["firma_id"],
        )
        assert errs

        ok, _ = services.delete_kdv_iade_dosyasi(s, dosya)
        assert ok is False

        dosya, errors = services.save_kdv_iade_dosyasi(
            s,
            {"donem": "2026-11", "tur": "IHRACAT", "tutar": "50.000,00",
             "durum": "HAZIRLANIYOR", "basvuru_tarihi": "2026-12-01"},
            dosya=dosya,
        )
        assert not errors and dosya is not None
        ok, _ = services.delete_kdv_iade_dosyasi(s, dosya)
        assert ok is True
        ok, _ = services.delete_nakit_plan_kalemi(s, kalem)
        assert ok


# ---------------------------------------------------------------------------
# Nakit akışı projeksiyonu
# ---------------------------------------------------------------------------


def test_cashflow_includes_sabit_giderler_and_manual_plan(p2a_env) -> None:
    _, Session, ids = p2a_env
    fid = ids["firma_id"]
    with Session() as s:
        s.add_all(
            [
                SabitGiderler(firma_id=fid, ad="Kira", kategori="KIRA", tutar=Decimal("1000.00"),
                              para_birimi="TRY", odeme_gunu=15, aktif=True),
                SabitGiderler(firma_id=fid, ad="Maaş", kategori="MAAS", tutar=Decimal("500.00"),
                              para_birimi="TRY", odeme_gunu=5, aktif=True),
                SabitGiderler(firma_id=fid, ad="Pasif Gider", kategori="DIGER",
                              tutar=Decimal("9999.00"), para_birimi="TRY", odeme_gunu=12, aktif=False),
                SabitGiderler(firma_id=ids["firma2_id"], ad="Başka Firma", kategori="DIGER",
                              tutar=Decimal("7777.00"), para_birimi="TRY", odeme_gunu=12, aktif=True),
                SabitGiderler(firma_id=fid, ad="Ayın 31'i", kategori="DIGER",
                              tutar=Decimal("100.00"), para_birimi="USD", odeme_gunu=31, aktif=True),
                NakitPlanKalemleri(firma_id=fid, tarih=date(2026, 11, 20), yon="GIRIS",
                                   aciklama="Beklenen tahsilat", tutar=Decimal("2500.00"),
                                   para_birimi="TRY", gerceklesti=False),
                NakitPlanKalemleri(firma_id=fid, tarih=date(2026, 11, 21), yon="CIKIS",
                                   aciklama="Gerçekleşmiş çıkış", tutar=Decimal("8888.00"),
                                   para_birimi="TRY", gerceklesti=True),
            ]
        )
        s.commit()

        proj = build_cashflow_projection(
            s, firma_id=fid, ufuk="30", today=date(2026, 11, 10), para_birimi="TRY"
        )
        # 10 Kas – 10 Ara: Kira 15 Kas, Maaş 5 Ara (Maaş 5 Kas dönem dışı; 5 Ara dönem içi)
        kaynaklar = [(it.kaynak_turu, it.vade_tarihi, it.tutar) for it in proj["period_items"]]
        assert ("SABIT_GIDER", date(2026, 11, 15), Decimal("1000.00")) in kaynaklar
        assert ("SABIT_GIDER", date(2026, 12, 5), Decimal("500.00")) in kaynaklar
        assert ("NAKIT_PLAN", date(2026, 11, 20), Decimal("2500.00")) in kaynaklar
        tutarlar = [k[2] for k in kaynaklar]
        assert Decimal("9999.00") not in tutarlar
        assert Decimal("7777.00") not in tutarlar
        assert Decimal("8888.00") not in tutarlar
        sg_sayisi = sum(1 for k in kaynaklar if k[0] == "SABIT_GIDER")
        assert sg_sayisi == 2

        cs = next(c for c in proj["currency_summary"] if c["para_birimi"] == "TRY")
        assert cs["giris"] == Decimal("2500.00")
        assert cs["cikis"] == Decimal("1500.00")

        # Ayın 31. günü kısa aylarda ayın son gününe kayar (USD, 30 Kas)
        proj_usd = build_cashflow_projection(
            s, firma_id=fid, ufuk="30", today=date(2026, 11, 10), para_birimi="USD"
        )
        usd_dates = [it.vade_tarihi for it in proj_usd["period_items"] if it.kaynak_turu == "SABIT_GIDER"]
        assert usd_dates == [date(2026, 11, 30)]


def test_nakit_akisi_page_renders_new_sources(p2a_env) -> None:
    app, Session, ids = p2a_env
    with Session() as s:
        s.add(
            NakitPlanKalemleri(firma_id=ids["firma_id"], tarih=date.today(), yon="GIRIS",
                               aciklama="SAYFA-TESTI-PLAN", tutar=Decimal("321.00"),
                               para_birimi="TRY", gerceklesti=False)
        )
        s.commit()
    client = app.test_client()
    _login(client, ids["firma_id"])
    resp = client.get("/finans/nakit-akisi")
    assert resp.status_code == 200
    assert "SAYFA-TESTI-PLAN" in resp.text
    assert "Konsolide TL Özet" in resp.text


def test_cashflow_consolidated_try_with_rates_and_missing_warning(p2a_env) -> None:
    _, Session, ids = p2a_env
    fid = ids["firma_id"]
    with Session() as s:
        s.add_all(
            [
                KasaBanka(
                    firma_id=fid, hesap_kodu="KSA-TRY-K", hesap_adi="TL KASA",
                    hesap_tipi="Kasa", para_birimi="TRY", guncel_bakiye=Decimal("1000.00"), aktif=True,
                ),
                KasaBanka(
                    firma_id=fid, hesap_kodu="BNK-USD-K", hesap_adi="USD BANKA",
                    hesap_tipi="Banka", para_birimi="USD", guncel_bakiye=Decimal("100.00"), aktif=True,
                ),
                NakitPlanKalemleri(
                    firma_id=fid, tarih=date(2026, 11, 15), yon="GIRIS",
                    aciklama="USD giriş", tutar=Decimal("50.00"), para_birimi="USD", gerceklesti=False,
                ),
                NakitPlanKalemleri(
                    firma_id=fid, tarih=date(2026, 11, 16), yon="CIKIS",
                    aciklama="TRY çıkış", tutar=Decimal("200.00"), para_birimi="TRY", gerceklesti=False,
                ),
            ]
        )
        s.commit()

        # Kur yokken sessizce 0 saymamalı, uyarı üretmeli
        proj_missing = build_cashflow_projection(
            s, firma_id=fid, ufuk="30", today=date(2026, 11, 10)
        )
        kt_missing = proj_missing["konsolide_try"]
        assert kt_missing["tam_konsolide"] is False
        assert "USD" in kt_missing["eksik_kurlar"]
        assert kt_missing["uyari"] is not None
        assert kt_missing["acilis"] == Decimal("1000.00")
        assert kt_missing["donem_cikis"] == Decimal("200.00")
        assert kt_missing["kapanis"] == Decimal("800.00")

        # TCMB kuru eklendiğinde tam konsolide TL karşılığı hesaplanmalı
        s.add(
            DovizKurlari(
                tarih=date(2026, 11, 9),
                usd_alis=Decimal("39.5000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("42.5000"),
                eur_satis=Decimal("43.0000"),
            )
        )
        s.commit()

        proj = build_cashflow_projection(
            s, firma_id=fid, ufuk="30", today=date(2026, 11, 10)
        )
        kt = proj["konsolide_try"]
        assert kt["tam_konsolide"] is True
        assert kt["eksik_kurlar"] == []
        assert kt["uyari"] is None
        assert kt["kurlar"]["USD"] == Decimal("40.0000")
        assert kt["acilis"] == Decimal("5000.00")
        assert kt["donem_giris"] == Decimal("2000.00")
        assert kt["donem_cikis"] == Decimal("200.00")
        assert kt["net"] == Decimal("1800.00")
        assert kt["kapanis"] == Decimal("6800.00")

        # 10 günden eski kurda fallback kullanılmalı ve uyarı verilmeli
        proj_stale = build_cashflow_projection(
            s, firma_id=fid, ufuk="30", today=date(2026, 12, 1)
        )
        kt_stale = proj_stale["konsolide_try"]
        assert kt_stale["tam_konsolide"] is True
        assert "USD" in kt_stale["eski_kurlar"]
        assert kt_stale["kurlar"]["USD"] == Decimal("40.0000")
        assert kt_stale["uyari"] is not None


# ---------------------------------------------------------------------------
# Aylık KDV özeti
# ---------------------------------------------------------------------------


def _seed_kdv_invoices(Session, ids) -> None:
    with Session() as s:
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        fid = ids["firma_id"]

        def sf(no, tip, tarih, pb, kur, ara, kdv, durum="ONAYLANDI", firma=fid):
            return Faturalar(
                firma_id=firma, fatura_no=no, fatura_tipi=tip, cari_id=ids["musteri_id"],
                fatura_tarihi=tarih, para_birimi=pb, kur=kur, ara_toplam=ara,
                kdv_orani=Decimal("20.00"), kdv_tutari=kdv, genel_toplam=ara + kdv,
                durum=durum, olusturan_id=admin.id,
            )

        s.add_all(
            [
                sf("KDV-S1", "SATIS_YURTICI", date(2026, 11, 5), "TRY", Decimal("1.0000"),
                   Decimal("10000.00"), Decimal("2000.00")),
                sf("KDV-S2", "SATIS_YURTICI", date(2026, 11, 28), "USD", Decimal("40.0000"),
                   Decimal("100.00"), Decimal("20.00")),
                sf("KDV-S3", "SATIS_IHRACAT", date(2026, 11, 10), "USD", Decimal("40.0000"),
                   Decimal("1000.00"), Decimal("0.00")),
                sf("KDV-TASLAK", "SATIS_YURTICI", date(2026, 11, 6), "TRY", Decimal("1.0000"),
                   Decimal("5000.00"), Decimal("1000.00"), durum="TASLAK"),
                sf("KDV-DONEM-DISI", "SATIS_YURTICI", date(2026, 10, 31), "TRY", Decimal("1.0000"),
                   Decimal("5000.00"), Decimal("1000.00")),
                sf("KDV-DIGER-FIRMA", "SATIS_YURTICI", date(2026, 11, 7), "TRY", Decimal("1.0000"),
                   Decimal("5000.00"), Decimal("1000.00"), firma=ids["firma2_id"]),
            ]
        )

        def gf(no, tarih, matrah, kdv, durum="ONAYLANDI", pb="TRY", kur=Decimal("1.0000")):
            return GelenFaturalar(
                firma_id=fid, cari_id=ids["tedarikci_id"], fatura_no=no, fatura_tarihi=tarih,
                gider_tipi="GENEL_GIDER", para_birimi=pb, kur=kur, matrah=matrah,
                kdv_orani=Decimal("20.00"), kdv_tutari=kdv, tevkifat_tutari=Decimal("0.00"),
                genel_toplam=matrah + kdv, durum=durum,
            )

        s.add_all(
            [
                gf("GF-1", date(2026, 11, 3), Decimal("6000.00"), Decimal("1200.00")),
                gf("GF-2", date(2026, 11, 12), Decimal("500.00"), Decimal("100.00"), durum="ODENDI"),
                gf("GF-TASLAK", date(2026, 11, 8), Decimal("9000.00"), Decimal("1800.00"), durum="TASLAK"),
            ]
        )
        s.commit()


def test_monthly_kdv_summary_decimal_math(p2a_env) -> None:
    _, Session, ids = p2a_env
    _seed_kdv_invoices(Session, ids)
    with Session() as s:
        sm = calculate_monthly_kdv_summary(s, firma_id=ids["firma_id"], donem="2026-11")
        # Hesaplanan: 2000 + 20*40 = 2800; İndirilecek: 1200 + 100 = 1300
        assert sm["hesaplanan_kdv"] == Decimal("2800.00")
        assert sm["indirilecek_kdv"] == Decimal("1300.00")
        assert sm["odenecek_kdv"] == Decimal("1500.00")
        assert sm["devreden_iade_kdv"] == Decimal("0.00")
        assert sm["satis_fatura_sayisi"] == 3 and sm["gelen_fatura_sayisi"] == 2
        assert sm["ihracat_matrah"] == Decimal("40000.00")
        assert sm["satis_matrah"] == Decimal("54000.00")

        # İhracat ağırlıklı boş dönem -> devreden KDV
        s.add(
            GelenFaturalar(
                firma_id=ids["firma_id"], cari_id=ids["tedarikci_id"], fatura_no="GF-ARALIK",
                fatura_tarihi=date(2026, 12, 2), gider_tipi="GENEL_GIDER", para_birimi="TRY",
                kur=Decimal("1.0000"), matrah=Decimal("1000.00"), kdv_orani=Decimal("20.00"),
                kdv_tutari=Decimal("200.00"), tevkifat_tutari=Decimal("0.00"),
                genel_toplam=Decimal("1200.00"), durum="ONAYLANDI",
            )
        )
        s.commit()
        aralik = calculate_monthly_kdv_summary(s, firma_id=ids["firma_id"], donem="2026-12")
        assert aralik["hesaplanan_kdv"] == Decimal("0.00")
        assert aralik["devreden_iade_kdv"] == Decimal("200.00")
        assert aralik["odenecek_kdv"] == Decimal("0.00")

        with pytest.raises(ValueError):
            calculate_monthly_kdv_summary(s, firma_id=ids["firma_id"], donem="2026/11")


def test_kdv_summary_includes_refund_file_totals(p2a_env) -> None:
    _, Session, ids = p2a_env
    fid = ids["firma_id"]
    with Session() as s:
        s.add_all(
            [
                KdvIadeDosyalari(firma_id=fid, donem="2026-11", tur="IHRACAT",
                                 tutar=Decimal("1000.00"), durum="ODENDI"),
                KdvIadeDosyalari(firma_id=fid, donem="2026-11", tur="DIGER",
                                 tutar=Decimal("400.00"), durum="YMM_INCELEMEDE"),
                KdvIadeDosyalari(firma_id=fid, donem="2026-11", tur="DIGER",
                                 tutar=Decimal("300.00"), durum="REDDEDILDI"),
                KdvIadeDosyalari(firma_id=ids["firma2_id"], donem="2026-11", tur="DIGER",
                                 tutar=Decimal("5000.00"), durum="ODENDI"),
            ]
        )
        s.commit()
        sm = calculate_monthly_kdv_summary(s, firma_id=fid, donem="2026-11")
        assert sm["iade_dosya_sayisi"] == 3
        assert sm["iade_talep_toplam"] == Decimal("1400.00")
        assert sm["iade_odenen_toplam"] == Decimal("1000.00")
        assert sm["iade_bekleyen_toplam"] == Decimal("400.00")


# ---------------------------------------------------------------------------
# Rotalar: CRUD, firma izolasyonu, API, RBAC / CSRF
# ---------------------------------------------------------------------------


def test_routes_crud_and_company_isolation(p2a_env) -> None:
    app, Session, ids = p2a_env
    with Session() as s:
        diger = SabitGiderler(firma_id=ids["firma2_id"], ad="DIGER-FIRMA-GIDER", kategori="DIGER",
                              tutar=Decimal("10.00"), para_birimi="TRY", odeme_gunu=1, aktif=True)
        diger_np = NakitPlanKalemleri(firma_id=ids["firma2_id"], tarih=date(2026, 12, 1),
                                      yon="CIKIS", aciklama="DIGER-FIRMA-PLAN",
                                      tutar=Decimal("5.00"), para_birimi="TRY")
        diger_kdv = KdvIadeDosyalari(firma_id=ids["firma2_id"], donem="2026-11", tur="DIGER",
                                     tutar=Decimal("5.00"), durum="HAZIRLANIYOR")
        s.add_all([diger, diger_np, diger_kdv])
        s.commit()
        diger_id, diger_np_id, diger_kdv_id = diger.id, diger_np.id, diger_kdv.id

    client = app.test_client()
    _login(client, ids["firma_id"])

    # Sabit gider oluştur
    r = client.post("/finans/sabit-giderler/yeni", data={
        "ad": "Elektrik", "kategori": "ENERJI", "tutar": "750,00", "para_birimi": "TRY",
        "odeme_gunu": "20"})
    assert r.status_code == 302
    page = client.get("/finans/sabit-giderler")
    assert page.status_code == 200
    assert "Elektrik" in page.text and "DIGER-FIRMA-GIDER" not in page.text

    with Session() as s:
        eid = s.scalar(select(SabitGiderler.id).where(SabitGiderler.ad == "Elektrik"))
    assert eid is not None
    assert client.post(f"/finans/sabit-giderler/{eid}/durum").status_code == 302
    with Session() as s:
        assert s.get(SabitGiderler, eid).aktif is False

    # Başka firma kayıtlarına erişim -> 404
    assert client.post(f"/finans/sabit-giderler/{diger_id}/sil").status_code == 404
    assert client.post(f"/finans/sabit-giderler/{diger_id}/durum").status_code == 404
    assert client.post(f"/finans/nakit-plan/{diger_np_id}/sil").status_code == 404
    assert client.post(f"/finans/nakit-plan/{diger_np_id}/gerceklesti").status_code == 404
    assert client.post(f"/kdv-iade/{diger_kdv_id}/sil").status_code == 404
    assert client.post(f"/kdv-iade/{diger_kdv_id}/guncelle", data={"donem": "2026-11"}).status_code == 404

    assert client.post(f"/finans/sabit-giderler/{eid}/sil").status_code == 302
    with Session() as s:
        assert s.get(SabitGiderler, eid) is None

    # Nakit plan
    r = client.post("/finans/nakit-plan/yeni", data={
        "tarih": "2026-12-30", "yon": "GIRIS", "aciklama": "Ek tahsilat", "tutar": "99,50",
        "para_birimi": "USD"})
    assert r.status_code == 302
    page = client.get("/finans/nakit-plan")
    assert "Ek tahsilat" in page.text and "DIGER-FIRMA-PLAN" not in page.text

    # KDV iade
    r = client.post("/kdv-iade/yeni", data={
        "donem": "2026-11", "tur": "TEVKIFAT", "tutar": "1.234,56", "durum": "HAZIRLANIYOR"})
    assert r.status_code == 302
    page = client.get("/kdv-iade?donem=2026-11")
    assert page.status_code == 200
    assert "1.234,56" in page.text
    with Session() as s:
        kayit = s.scalar(select(KdvIadeDosyalari).where(KdvIadeDosyalari.firma_id == ids["firma_id"]))
        assert kayit.tutar == Decimal("1234.56")


def test_kdv_api_and_rbac_csrf(p2a_env) -> None:
    app, Session, ids = p2a_env
    _seed_kdv_invoices(Session, ids)

    anon = app.test_client()
    assert anon.get("/api/kdv-ozet?donem=2026-11").status_code in (302, 401, 403)
    assert anon.get("/kdv-iade").status_code in (302, 401, 403)
    assert anon.get("/finans/sabit-giderler").status_code in (302, 401, 403)

    client = app.test_client()
    _login(client, ids["firma_id"])
    resp = client.get("/api/kdv-ozet?donem=2026-11")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["ok"] is True
    assert data["hesaplanan_kdv"] == "2800.00"
    assert data["indirilecek_kdv"] == "1300.00"
    assert data["odenecek_kdv"] == "1500.00"
    assert data["devreden_iade_kdv"] == "0.00"

    bad = client.get("/api/kdv-ozet?donem=abc")
    assert bad.status_code == 400 and bad.get_json()["ok"] is False

    # CSRF: etkinleştirildiğinde belirteçsiz POST reddedilmeli
    app.config["CSRF_ENABLED"] = True
    forged = client.post("/finans/sabit-giderler/yeni", data={
        "ad": "CSRF", "tutar": "1", "odeme_gunu": "1"})
    assert forged.status_code == 403
    forged2 = client.post("/kdv-iade/yeni", data={"donem": "2026-11", "tutar": "1"})
    assert forged2.status_code == 403
    app.config["CSRF_ENABLED"] = False
    with Session() as s:
        assert s.scalar(select(SabitGiderler).where(SabitGiderler.ad == "CSRF")) is None

# ---------------------------------------------------------------------------
# Nakit plan "Gerçekleşti" <-> Kasa/Banka entegrasyonu
# ---------------------------------------------------------------------------


def _np_seed(Session, ids, *, yon="CIKIS", tutar="250.00", pb="TRY", firma_key="firma_id",
             hesaplar=True):
    with Session() as s:
        kalem = NakitPlanKalemleri(firma_id=ids[firma_key], tarih=date(2026, 12, 30), yon=yon,
                                   aciklama="PLAN-KALEM", tutar=Decimal(tutar), para_birimi=pb)
        s.add(kalem)
        out = {}
        if hesaplar:
            kasa = KasaBanka(firma_id=ids["firma_id"], hesap_kodu="KSA-NP1", hesap_adi="ANA KASA",
                             hesap_tipi="Kasa", para_birimi="TRY", guncel_bakiye=Decimal("1000.00"),
                             aktif=True)
            diger = KasaBanka(firma_id=ids["firma2_id"], hesap_kodu="KSA-NP2", hesap_adi="DIGER KASA",
                              hesap_tipi="Kasa", para_birimi="TRY", guncel_bakiye=Decimal("500.00"),
                              aktif=True)
            s.add_all([kasa, diger])
            s.flush()
            out.update(kasa_id=kasa.id, diger_kasa_id=diger.id)
        s.commit()
        out["kalem_id"] = kalem.id
        return out


def test_nakit_plan_gerceklesti_requires_kasa_banka(p2a_env) -> None:
    app, Session, ids = p2a_env
    seed = _np_seed(Session, ids, hesaplar=False)
    client = app.test_client()
    _login(client, ids["firma_id"])

    # Hesap tanımı yok -> reddedilir, /finans yönlendirmesi içerir
    r = client.post(f"/finans/nakit-plan/{seed['kalem_id']}/gerceklesti", data={})
    assert r.status_code == 302
    page = client.get("/finans/nakit-plan")
    assert "/finans" in page.text and "Kasa/Banka hesabı bulunmuyor" in page.text

    with Session() as s:
        assert s.get(NakitPlanKalemleri, seed["kalem_id"]).gerceklesti is False
        assert s.scalar(select(KasaBankaHareketleri.id)) is None

    # Hesap var ama seçilmedi -> reddedilir
    seed2 = _np_seed(Session, ids)
    r = client.post(f"/finans/nakit-plan/{seed2['kalem_id']}/gerceklesti", data={})
    assert r.status_code == 302
    with Session() as s:
        assert s.get(NakitPlanKalemleri, seed2["kalem_id"]).gerceklesti is False
        assert s.scalar(select(KasaBankaHareketleri.id)) is None

    # Düzenleme formu üzerinden gerceklesti=1 gönderilerek bypass edilemez
    client.post(f"/finans/nakit-plan/{seed2['kalem_id']}/guncelle", data={
        "tarih": "2026-12-30", "yon": "CIKIS", "aciklama": "X", "tutar": "250,00",
        "para_birimi": "TRY", "gerceklesti": "1"})
    with Session() as s:
        assert s.get(NakitPlanKalemleri, seed2["kalem_id"]).gerceklesti is False


def test_nakit_plan_gerceklesti_updates_balance_and_ledger(p2a_env) -> None:
    app, Session, ids = p2a_env
    cikis = _np_seed(Session, ids, yon="CIKIS", tutar="250.00")
    client = app.test_client()
    _login(client, ids["firma_id"])

    r = client.post(f"/finans/nakit-plan/{cikis['kalem_id']}/gerceklesti", data={
        "kasa_banka_id": str(cikis["kasa_id"]), "tarih": "2026-12-30", "aciklama": "Kira ödemesi"})
    assert r.status_code == 302
    with Session() as s:
        kalem = s.get(NakitPlanKalemleri, cikis["kalem_id"])
        kasa = s.get(KasaBanka, cikis["kasa_id"])
        hrk = s.get(KasaBankaHareketleri, kalem.kasa_hareket_id)
        assert kalem.gerceklesti is True and kalem.kasa_banka_id == kasa.id
        assert kasa.guncel_bakiye == Decimal("750.00")
        assert hrk.islem_turu == "ODEME" and hrk.tutar == Decimal("250.00")
        assert hrk.firma_id == ids["firma_id"] and hrk.aciklama == "Kira ödemesi"

    # Tekrar gönderim (çift tıklama) bakiyeyi ikinci kez düşürmez
    client.post(f"/finans/nakit-plan/{cikis['kalem_id']}/gerceklesti", data={
        "kasa_banka_id": str(cikis["kasa_id"])})
    with Session() as s:
        assert s.get(KasaBanka, cikis["kasa_id"]).guncel_bakiye == Decimal("750.00")
        assert len(s.scalars(select(KasaBankaHareketleri)).all()) == 1

    # Bekliyor Yap -> hareket iptal, bakiye geri yüklenir
    client.post(f"/finans/nakit-plan/{cikis['kalem_id']}/bekliyor")
    with Session() as s:
        kalem = s.get(NakitPlanKalemleri, cikis["kalem_id"])
        assert kalem.gerceklesti is False and kalem.kasa_hareket_id is None
        assert s.get(KasaBanka, cikis["kasa_id"]).guncel_bakiye == Decimal("1000.00")

    # GIRIS -> TAHSILAT
    giris = _np_seed(Session, ids, yon="GIRIS", tutar="100.50", hesaplar=False)
    with Session() as s:
        kasa_id = s.scalar(select(KasaBanka.id).where(KasaBanka.hesap_kodu == "KSA-NP1"))
    client.post(f"/finans/nakit-plan/{giris['kalem_id']}/gerceklesti", data={
        "kasa_banka_id": str(kasa_id)})
    with Session() as s:
        assert s.get(KasaBanka, kasa_id).guncel_bakiye == Decimal("1100.50")

    # Yetersiz bakiye -> rollback, kalem bekliyor kalır
    buyuk = _np_seed(Session, ids, yon="CIKIS", tutar="99999.00", hesaplar=False)
    client.post(f"/finans/nakit-plan/{buyuk['kalem_id']}/gerceklesti", data={
        "kasa_banka_id": str(kasa_id)})
    with Session() as s:
        assert s.get(NakitPlanKalemleri, buyuk["kalem_id"]).gerceklesti is False
        assert s.get(KasaBanka, kasa_id).guncel_bakiye == Decimal("1100.50")


def test_nakit_plan_gerceklesti_company_isolation(p2a_env) -> None:
    app, Session, ids = p2a_env
    seed = _np_seed(Session, ids)
    diger = _np_seed(Session, ids, firma_key="firma2_id", hesaplar=False)
    client = app.test_client()
    _login(client, ids["firma_id"])

    # Başka firmanın kasası seçilemez
    client.post(f"/finans/nakit-plan/{seed['kalem_id']}/gerceklesti", data={
        "kasa_banka_id": str(seed["diger_kasa_id"])})
    with Session() as s:
        assert s.get(NakitPlanKalemleri, seed["kalem_id"]).gerceklesti is False
        assert s.get(KasaBanka, seed["diger_kasa_id"]).guncel_bakiye == Decimal("500.00")

    # Başka firmanın kalemi -> 404
    r = client.post(f"/finans/nakit-plan/{diger['kalem_id']}/gerceklesti", data={
        "kasa_banka_id": str(seed["kasa_id"])})
    assert r.status_code == 404

    # Para birimi uyuşmayan hesap reddedilir
    usd = _np_seed(Session, ids, pb="USD", hesaplar=False)
    client.post(f"/finans/nakit-plan/{usd['kalem_id']}/gerceklesti", data={
        "kasa_banka_id": str(seed["kasa_id"])})
    with Session() as s:
        assert s.get(NakitPlanKalemleri, usd["kalem_id"]).gerceklesti is False
        assert s.get(KasaBanka, seed["kasa_id"]).guncel_bakiye == Decimal("1000.00")


def test_mali_musavir_paketi_xlsx_and_endpoint(p2a_env) -> None:
    from io import BytesIO

    from openpyxl import load_workbook

    from modules.finans.mali_musavir_export import EXCEL_MIME, build_mali_musavir_paketi_xlsx

    app, Session, ids = p2a_env
    with Session() as s:
        s.add(
            Faturalar(
                firma_id=ids["firma_id"],
                fatura_no="MM-SAT-001",
                fatura_tipi="SATIS_YURTICI",
                cari_id=ids["musteri_id"],
                fatura_tarihi=date(2026, 11, 10),
                para_birimi="USD",
                kur=Decimal("35.1250"),
                ara_toplam=Decimal("1000.00"),
                kdv_orani=Decimal("20.00"),
                kdv_tutari=Decimal("200.00"),
                genel_toplam=Decimal("1200.00"),
                durum="ONAYLANDI",
            )
        )
        s.add(
            GelenFaturalar(
                firma_id=ids["firma_id"],
                fatura_no="MM-GLN-001",
                cari_id=ids["tedarikci_id"],
                fatura_tarihi=date(2026, 11, 12),
                gider_tipi="SARF_MALZEME",
                para_birimi="TRY",
                kur=Decimal("1.0000"),
                matrah=Decimal("500.00"),
                kdv_orani=Decimal("20.00"),
                kdv_tutari=Decimal("100.00"),
                genel_toplam=Decimal("600.00"),
                durum="ODENDI",
            )
        )
        kb = KasaBanka(
            firma_id=ids["firma_id"],
            hesap_kodu="KSA-MM1",
            hesap_adi="Merkez TL Kasa",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("1000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        s.add(kb)
        s.flush()
        s.add(
            KasaBankaHareketleri(
                firma_id=ids["firma_id"],
                kasa_banka_id=kb.id,
                cari_id=ids["musteri_id"],
                tarih=date(2026, 11, 15),
                islem_turu="TAHSILAT",
                aciklama="Test tahsilat",
                tutar=Decimal("250.00"),
                para_birimi="TRY",
                cari_tutar=Decimal("250.00"),
                cari_para_birimi="TRY",
                kur_degeri=Decimal("1.0000"),
                durum="ONAYLANDI",
                aktif=True,
            )
        )
        s.commit()

        buf = build_mali_musavir_paketi_xlsx(s, firma_id=ids["firma_id"], yil=2026, ay=11)
        wb_srv = load_workbook(buf)
        assert wb_srv.sheetnames == [
            "Ozet_KDV",
            "Satis_Faturalari",
            "Gelen_Faturalar",
            "Kasa_Banka_Tahsilat",
            "Satis_Iadeleri",
        ]
        ws_satis = wb_srv["Satis_Faturalari"]
        assert ws_satis["A2"].value == "MM-SAT-001"
        assert ws_satis["G2"].data_type == "n"
        assert ws_satis["G2"].number_format == "0.0000"
        assert ws_satis["L2"].data_type == "n"
        assert ws_satis["L2"].number_format == "#,##0.00"

    client = app.test_client()
    # Yetkisiz erişim giriş sayfasına yönlendirilir
    r_unauth = client.get("/finans/mali-musavir-paket?yil=2026&ay=11")
    assert r_unauth.status_code in (302, 401, 403)

    _login(client, ids["firma_id"])
    r = client.get("/finans/mali-musavir-paket?yil=2026&ay=11")
    assert r.status_code == 200
    assert EXCEL_MIME in r.content_type
    wb = load_workbook(BytesIO(r.data))
    assert wb.sheetnames == [
        "Ozet_KDV",
        "Satis_Faturalari",
        "Gelen_Faturalar",
        "Kasa_Banka_Tahsilat",
        "Satis_Iadeleri",
    ]
    assert wb["Gelen_Faturalar"]["A2"].value == "MM-GLN-001"
    assert wb["Gelen_Faturalar"]["I2"].value == 0
    assert wb["Gelen_Faturalar"]["J2"].value == 600
    assert wb["Gelen_Faturalar"]["L2"].value == "Ödeme kaydı bulunamadı"
    assert wb["Kasa_Banka_Tahsilat"]["D2"].value == 250

