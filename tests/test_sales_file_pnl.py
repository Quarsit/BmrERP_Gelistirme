"""Satış Dosyası Gider & Kârlılık (Order-Level P&L) regresyon testi."""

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
from core.document_flow import build_document_flow
from core.models import (
    Cariler,
    Firmalar,
    KasaBanka,
    KasaBankaHareketleri,
    Kullanicilar,
    Reklamasyonlar,
)
from modules.fatura.models import Faturalar
from modules.gelen_fatura.models import GelenFaturalar
from modules.sevkiyat.models import Sevkiyatlar
from modules.siparis.models import Siparisler


@pytest.fixture()
def pnl_env(monkeypatch):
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

        musteri = Cariler(
            firma_id=firma.id,
            cari_kodu="MUS-PNL-01",
            unvan="PNL STONE LLC",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            para_birimi="USD",
            aktif=True,
        )
        tedarikci = Cariler(
            firma_id=firma.id,
            cari_kodu="TED-PNL-01",
            unvan="LOJISTIK AS",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="USD",
            aktif=True,
        )
        kasa = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KASA-TL-PNL",
            hesap_adi="Merkez TL Kasa",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("10000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        s.add_all([musteri, tedarikci, kasa])
        s.flush()

        sip = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="SIP-PNL-2026-0001",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri.id,
            siparis_tarihi=date(2026, 12, 1),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            ara_toplam=Decimal("1000.00"),
            kdv_matrahi=Decimal("1000.00"),
            genel_toplam=Decimal("1000.00"),
            cari_borc_tutari=Decimal("1000.00"),
        )
        s.add(sip)
        s.flush()

        svk = Sevkiyatlar(
            firma_id=firma.id,
            sevkiyat_no="SVK-PNL-2026-0001",
            siparis_id=sip.id,
            cari_id=musteri.id,
            sevkiyat_tarihi=date(2026, 12, 3),
            durum="SEVK_EDILDI",
            olusturan_id=admin.id,
        )
        s.add(svk)
        s.flush()

        ftr = Faturalar(
            firma_id=firma.id,
            fatura_no="FTR-PNL-2026-0001",
            fatura_tipi="SATIS_IHRACAT",
            cari_id=musteri.id,
            siparis_id=sip.id,
            sevkiyat_id=svk.id,
            fatura_tarihi=date(2026, 12, 4),
            para_birimi="USD",
            kur=Decimal("40.0000"),
            ara_toplam=Decimal("1000.00"),
            genel_toplam=Decimal("1000.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )
        s.add(ftr)
        s.flush()

        krf = Faturalar(
            firma_id=firma.id,
            fatura_no="BMR-KRF-26122301",
            fatura_tipi="KUR_FARKI",
            cari_id=musteri.id,
            siparis_id=None,
            sevkiyat_id=None,
            fatura_tarihi=date(2026, 12, 23),
            para_birimi="TRY",
            kur=Decimal("1.0000"),
            ara_toplam=Decimal("5000.00"),
            genel_toplam=Decimal("5000.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )
        s.add(krf)
        s.flush()

        s.add(
            Reklamasyonlar(
                firma_id=firma.id,
                reklamasyon_no="CN-PNL-2026-0001",
                cari_id=musteri.id,
                kaynak_fatura_id=ftr.id,
                tarih=date(2026, 12, 6),
                gerekce="KIRIK",
                tutar=Decimal("100.00"),
                para_birimi="USD",
                durum="ACIK",
            )
        )
        s.add(
            GelenFaturalar(
                firma_id=firma.id,
                cari_id=tedarikci.id,
                fatura_no="GF-PNL-001",
                fatura_tarihi=date(2026, 12, 5),
                gider_tipi="NAKLIYE",
                gider_turu="NAVLUN",
                siparis_id=sip.id,
                para_birimi="USD",
                kur=Decimal("40.0000"),
                matrah=Decimal("200.00"),
                kdv_orani=Decimal("0.00"),
                kdv_tutari=Decimal("0.00"),
                genel_toplam=Decimal("200.00"),
                durum="ONAYLANDI",
                olusturan_id=admin.id,
            )
        )
        s.add(
            KasaBankaHareketleri(
                firma_id=firma.id,
                kasa_banka_id=kasa.id,
                siparis_id=sip.id,
                sevkiyat_id=svk.id,
                gider_turu="LIMAN",
                tarih=date(2026, 12, 5),
                islem_turu="ODEME",
                belge_no="DKT-001",
                aciklama="IZMIR LIMAN THC",
                tutar=Decimal("3000.00"),
                para_birimi="TRY",
                cari_tutar=Decimal("3000.00"),
                cari_para_birimi="TRY",
                kur_degeri=Decimal("1.0000"),
                durum="AKTİF",
                aktif=True,
                olusturan_id=admin.id,
            )
        )
        s.commit()

        return {
            "TestSession": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "siparis_id": sip.id,
            "sevkiyat_id": svk.id,
            "fatura_id": ftr.id,
            "krf_id": krf.id,
            "kasa_id": kasa.id,
        }


def test_sales_file_pnl_calculation(pnl_env):
    with pnl_env["TestSession"]() as s:
        flow = build_document_flow(
            s,
            firma_id=pnl_env["firma_id"],
            siparis_id=pnl_env["siparis_id"],
        )
        pnl = flow["pnl"]
        assert pnl["satis_geliri_try"] == Decimal("40000.00")
        assert pnl["iade_reklamasyon_try"] == Decimal("4000.00")
        assert pnl["dogrudan_gider_try"] == Decimal("11000.00")
        assert pnl["gider_sayisi"] == 2
        assert pnl["net_kar_try"] == Decimal("25000.00")
        assert pnl["kar_marji_yuzde"] == Decimal("62.50")


def test_siparis_quick_expense_route(pnl_env):
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = pnl_env["admin_id"]
        sess["aktif_firma_id"] = pnl_env["firma_id"]

    resp = client.post(
        f"/siparis/{pnl_env['siparis_id']}/satis-gideri-ekle",
        data={
            "gider_turu": "KOMISYON",
            "kasa_banka_id": str(pnl_env["kasa_id"]),
            "tarih": "2026-12-07",
            "tutar": "1.000,00",
            "belge_no": "KOM-01",
            "aciklama": "Acente komisyonu",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Satış Dosyası Giderleri ve Net Kârlılık" in body
    assert "KOM-01" in body

    with pnl_env["TestSession"]() as s:
        kasa = s.get(KasaBanka, pnl_env["kasa_id"])
        assert kasa is not None
        assert kasa.guncel_bakiye == Decimal("9000.00")


def test_sales_profitability_report_and_exports(pnl_env):
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = pnl_env["admin_id"]
        sess["aktif_firma_id"] = pnl_env["firma_id"]

    resp = client.get("/siparis/karlilik-raporu?baslangic=2026-12-01&bitis=2026-12-31")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Satış Dosyası Kârlılık Raporu" in body
    assert "SIP-PNL-2026-0001" in body
    assert "40.000,00 TRY" in body
    assert "11.000,00 TRY" in body
    assert "25.000,00 TRY" in body
    assert "62,50" in body

    xlsx_resp = client.get("/siparis/karlilik-raporu/export?format=excel")
    assert xlsx_resp.status_code == 200
    assert (
        "spreadsheetml.sheet" in xlsx_resp.content_type
        or xlsx_resp.content_type.startswith("application/vnd.")
    )
    assert len(xlsx_resp.data) > 0

    pdf_resp = client.get("/siparis/karlilik-raporu/export?format=pdf")
    assert pdf_resp.status_code == 200
    assert "application/pdf" in pdf_resp.content_type
    assert pdf_resp.data.startswith(b"%PDF")


def test_invoice_no_search_and_fatura_detail_pnl(pnl_env):
    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = pnl_env["admin_id"]
        sess["aktif_firma_id"] = pnl_env["firma_id"]

    # Sipariş listesi fatura no ile arama
    resp_list = client.get("/siparis/?q=FTR-PNL-2026-0001")
    assert resp_list.status_code == 200
    assert "SIP-PNL-2026-0001" in resp_list.get_data(as_text=True)

    # Kârlılık raporu fatura no ile arama ve sütun gösterimi
    resp_kr = client.get("/siparis/karlilik-raporu?q=FTR-PNL-2026-0001")
    assert resp_kr.status_code == 200
    kr_html = resp_kr.get_data(as_text=True)
    assert "SIP-PNL-2026-0001" in kr_html
    assert "FTR-PNL-2026-0001" in kr_html

    # Kârlılık raporu Excel/PDF fatura no filtreli export
    for fmt in ("excel", "pdf"):
        exp_resp = client.get(f"/siparis/karlilik-raporu/export?format={fmt}&q=FTR-PNL-2026-0001")
        assert exp_resp.status_code == 200
        assert len(exp_resp.data) > 0

    # Siparişe bağlı fatura detayında P&L özeti
    resp_ftr = client.get(f"/fatura/{pnl_env['fatura_id']}")
    assert resp_ftr.status_code == 200
    ftr_html = resp_ftr.get_data(as_text=True)
    assert "Satış Dosyası Giderleri ve Net Kârlılık" in ftr_html
    assert "40.000,00 TRY" in ftr_html
    assert "25.000,00 TRY" in ftr_html

    # Doğrudan kesilmiş (siparis_id=None) Kur Farkı Faturası detayında P&L özeti
    resp_krf = client.get(f"/fatura/{pnl_env['krf_id']}")
    assert resp_krf.status_code == 200
    krf_html = resp_krf.get_data(as_text=True)
    assert "Satış Dosyası Giderleri ve Net Kârlılık" in krf_html
    assert "5.000,00 TRY" in krf_html
    assert "100,00" in krf_html
