"""Faz 4B — Tahsilat & Ödeme, Detaylı Cari Ekstre ve Gerçek Kârlılık Analizi testleri."""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.accounting import create_cari_hareket, get_cari_statement, get_invoice_paid_amount
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.inventory import list_profitability_rows
from core.models import (
    CariFirmaBakiyeleri,
    Cariler,
    DenetimKayitlari,
    Depolar,
    DovizKurlari,
    Firmalar,
    KasaBanka,
    KullaniciFirmaYetkileri,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
    build_default_permissions,
)
from modules.fatura.services import approve_sales_invoice, create_draft_invoice_from_shipment
from modules.finans.services import cancel_cari_payment, record_cari_payment
from modules.sevkiyat.services import complete_shipment, create_shipment
from modules.siparis.models import SiparisKalemleri, SiparisKalemPlakalari, Siparisler
from modules.stok.services import add_stock_cost_item, create_structured_stock_entry


@pytest.fixture()
def faz4b_env(monkeypatch):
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
        yuzey_cilali = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "CİLALI"))
        assert firma and admin and tas_trv and yuzey_cilali
        firma.kisa_kod = "MLS"

        for kur_dt in {date(2026, 12, 15), date.today()}:
            s.add(
                DovizKurlari(
                    tarih=kur_dt,
                    usd_alis=Decimal("39.8000"),
                    usd_satis=Decimal("40.0000"),
                    eur_alis=Decimal("43.7800"),
                    eur_satis=Decimal("44.0000"),
                )
            )

        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-01",
            depo_adi="ANA DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        kasa_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KSA-TRY",
            hesap_adi="MERKEZ TL KASA",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("500.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        banka_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-TRY",
            hesap_adi="GARANTİ TL HESABI",
            hesap_tipi="Banka",
            para_birimi="TRY",
            guncel_bakiye=Decimal("1000.00"),
            kmh_limiti=Decimal("2000.00"),
            aktif=True,
        )
        musteri = Cariler(
            cari_kodu="MUS-4B-01",
            unvan="MEDITERRANEAN STONE INC.",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            para_birimi="USD",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="TED-4B-01",
            unvan="AFYON OCAK LTD.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        depo_user = Kullanicilar(
            kullanici_adi="DEPO4B",
            ad_soyad="Depo Sorumlusu",
            eposta="depo4b@mermererp.local",
            sifre_hash="",
            sistem_yoneticisi=False,
            aktif=True,
        )
        depo_user.set_password("123456")
        s.add_all([depo, kasa_try, banka_try, musteri, tedarikci, depo_user])
        s.flush()

        depo_yetki = KullaniciFirmaYetkileri(
            kullanici_id=depo_user.id,
            firma_id=firma.id,
            rol_adi="DEPO",
        )
        depo_yetki.set_yetkiler(build_default_permissions("DEPO"))
        s.add(depo_yetki)
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "depo_user_id": depo_user.id,
            "depo_id": depo.id,
            "tas_id": tas_trv.id,
            "yuzey_id": yuzey_cilali.id,
            "kasa_try_id": kasa_try.id,
            "banka_try_id": banka_try.id,
            "musteri_id": musteri.id,
            "tedarikci_id": tedarikci.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def test_tahsilat_multicurrency_updates_bank_cari_invoice_and_cancel_reverses(faz4b_env):
    Session = faz4b_env["session_factory"]
    with Session() as s:
        # 2 plaka (6 m² toplam) -> sevkiyat -> 300 USD fatura -> onayla
        slabs, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "FIN-100",
                "tas_cinsi_id": str(faz4b_env["tas_id"]),
                "yuzey_islemi_id": str(faz4b_env["yuzey_id"]),
                "depo_id": str(faz4b_env["depo_id"]),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "20,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-15",
            },
            groups=[{"boy_cm": "200", "yukseklik_cm": "150", "kalinlik_cm": "2", "adet": "2"}],
            firma_id=faz4b_env["firma_id"],
        )
        assert not errs and len(slabs) == 2

        order = Siparisler(
            firma_id=faz4b_env["firma_id"],
            olusturan_kullanici_id=faz4b_env["admin_id"],
            siparis_no="MLS-26121501",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=faz4b_env["musteri_id"],
            siparis_tarihi=date(2026, 12, 15),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
            ara_toplam=Decimal("300.00"),
            genel_toplam=Decimal("300.00"),
            cari_borc_tutari=Decimal("300.00"),
        )
        kalem = SiparisKalemleri(
            sira_no=1,
            kategori="PLAKA",
            tas_cinsi_id=faz4b_env["tas_id"],
            yuzey_islemi_id=faz4b_env["yuzey_id"],
            adet=2,
            miktar=Decimal("6.000"),
            birim="M2",
            birim_fiyat=Decimal("50.00"),
            satir_toplam=Decimal("300.00"),
        )
        for sl in slabs:
            sl.durum = "Rezerve"
            kalem.plakalar.append(SiparisKalemPlakalari(stok_lot_id=sl.id, bundle_no="1"))
        order.kalemler.append(kalem)
        s.add(order)
        s.commit()

        svk, s_errs = create_shipment(
            s,
            {"siparis_id": str(order.id), "sevkiyat_tarihi": "2026-12-15", "tasima_tipi": "KONTEYNER"},
            selected_lot_ids=[sl.id for sl in slabs],
            firma_id=faz4b_env["firma_id"],
            user_id=faz4b_env["admin_id"],
        )
        assert not s_errs and svk is not None
        ok_s, _ = complete_shipment(s, svk, user_id=faz4b_env["admin_id"])
        assert ok_s

        ftr, f_errs = create_draft_invoice_from_shipment(
            s, svk.id, firma_id=faz4b_env["firma_id"], user_id=faz4b_env["admin_id"]
        )
        assert not f_errs and ftr is not None
        ok_f, _ = approve_sales_invoice(s, ftr, user_id=faz4b_env["admin_id"])
        assert ok_f
        ftr_id = ftr.id

        # 4.000 TRY banka tahsilatı -> 40,0000 kur ile 100 USD müşteri cari alacağı (borcu 300 -> 200 USD)
        kbh, p_errs = record_cari_payment(
            s,
            {
                "islem_turu": "TAHSILAT",
                "cari_id": str(faz4b_env["musteri_id"]),
                "kasa_banka_id": str(faz4b_env["banka_try_id"]),
                "fatura_id": str(ftr_id),
                "tarih": "2026-12-15",
                "tutar": "4000,00",
                "cari_para_birimi": "USD",
                "kur_degeri": "40,0000",
                "belge_no": "DKT-001",
            },
            firma_id=faz4b_env["firma_id"],
            user_id=faz4b_env["admin_id"],
        )
        assert not p_errs and kbh is not None
        assert kbh.tutar == Decimal("4000.00")
        assert kbh.cari_tutar == Decimal("100.00")

        banka = s.get(KasaBanka, faz4b_env["banka_try_id"])
        assert banka is not None and banka.guncel_bakiye == Decimal("5000.00")

        bakiye = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == faz4b_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == faz4b_env["musteri_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye is not None and bakiye.net_bakiye == Decimal("200.00")
        assert get_invoice_paid_amount(s, ftr_id) == Decimal("100.00")

        # Denetim izi yazılmış olmalı
        aud = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "KASA_BANKA",
                DenetimKayitlari.islem_turu == "TAHSILAT",
                DenetimKayitlari.belge_kodu == "DKT-001",
            )
        )
        assert aud is not None

        # Fatura detayında Ödenen / Kalan ve + Tahsilat Kaydet görünmeli
        client = faz4b_env["app"].test_client()
        html = client.get(f"/fatura/{ftr_id}").get_data(as_text=True)
        assert "+ Tahsilat Kaydet" in html
        assert "100,00 USD" in html
        assert "200,00 USD" in html

        # Gerekçeli iptal -> banka 5000 -> 1000 TRY, cari borç 200 -> 300 USD, fatura ödenen 0
        ok_c, c_errs = cancel_cari_payment(s, kbh, gerekce="Yanlış hesaba işlenen dekont iptali")
        assert ok_c and not c_errs

        s.expire_all()
        banka_after = s.get(KasaBanka, faz4b_env["banka_try_id"])
        assert banka_after is not None and banka_after.guncel_bakiye == Decimal("1000.00")
        bakiye_after = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == faz4b_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == faz4b_env["musteri_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye_after is not None and bakiye_after.net_bakiye == Decimal("300.00")
        assert get_invoice_paid_amount(s, ftr_id) == Decimal("0.00")


def test_kasa_negative_protection_and_banka_kmh_overdraft_limit(faz4b_env):
    Session = faz4b_env["session_factory"]
    with Session() as s:
        # 1) Kasa bakiyesi 500 TRY -> 600 TRY ödeme reddedilmeli
        rec1, errs1 = record_cari_payment(
            s,
            {
                "islem_turu": "ODEME",
                "cari_id": str(faz4b_env["tedarikci_id"]),
                "kasa_banka_id": str(faz4b_env["kasa_try_id"]),
                "tarih": "2026-12-15",
                "tutar": "600,00",
            },
            firma_id=faz4b_env["firma_id"],
            user_id=faz4b_env["admin_id"],
        )
        assert rec1 is None and any("Yetersiz bakiye" in e for e in errs1)
        kasa = s.get(KasaBanka, faz4b_env["kasa_try_id"])
        assert kasa is not None and kasa.guncel_bakiye == Decimal("500.00")

        # 2) Banka bakiyesi 1.000 TRY + 2.000 TRY KMH (= 3.000 TRY limit) -> 2.500 TRY ödeme onaylanmalı
        rec2, errs2 = record_cari_payment(
            s,
            {
                "islem_turu": "ODEME",
                "cari_id": str(faz4b_env["tedarikci_id"]),
                "kasa_banka_id": str(faz4b_env["banka_try_id"]),
                "tarih": "2026-12-15",
                "tutar": "2500,00",
            },
            firma_id=faz4b_env["firma_id"],
            user_id=faz4b_env["admin_id"],
        )
        assert not errs2 and rec2 is not None
        banka = s.get(KasaBanka, faz4b_env["banka_try_id"])
        assert banka is not None and banka.guncel_bakiye == Decimal("-1500.00")

        # 3) Kalan KMH limiti 500 TRY -> 600 TRY ek ödeme reddedilmeli
        rec3, errs3 = record_cari_payment(
            s,
            {
                "islem_turu": "ODEME",
                "cari_id": str(faz4b_env["tedarikci_id"]),
                "kasa_banka_id": str(faz4b_env["banka_try_id"]),
                "tarih": "2026-12-15",
                "tutar": "600,00",
            },
            firma_id=faz4b_env["firma_id"],
            user_id=faz4b_env["admin_id"],
        )
        assert rec3 is None and any("Yetersiz bakiye" in e for e in errs3)


def test_cari_statement_opening_running_balance_and_exports(faz4b_env):
    Session = faz4b_env["session_factory"]
    with Session() as s:
        create_cari_hareket(
            s,
            firma_id=faz4b_env["firma_id"],
            cari_id=faz4b_env["musteri_id"],
            tarih=date(2026, 12, 1),
            hareket_tipi="SATIS_FATURASI",
            belge_no="FTR-01",
            aciklama="Aralık başı satış",
            para_birimi="USD",
            borc=Decimal("500.00"),
        )
        create_cari_hareket(
            s,
            firma_id=faz4b_env["firma_id"],
            cari_id=faz4b_env["musteri_id"],
            tarih=date(2026, 12, 10),
            hareket_tipi="TAHSILAT",
            belge_no="DKT-10",
            aciklama="Kısmi tahsilat",
            para_birimi="USD",
            alacak=Decimal("200.00"),
        )
        create_cari_hareket(
            s,
            firma_id=faz4b_env["firma_id"],
            cari_id=faz4b_env["musteri_id"],
            tarih=date(2026, 12, 15),
            hareket_tipi="SATIS_FATURASI",
            belge_no="FTR-15",
            aciklama="İkinci satış",
            para_birimi="USD",
            borc=Decimal("100.00"),
        )
        s.commit()

        stmt = get_cari_statement(
            s,
            cari_id=faz4b_env["musteri_id"],
            firma_id=faz4b_env["firma_id"],
            baslangic="2026-12-10",
            bitis="2026-12-15",
            para_birimi="USD",
        )
        assert stmt["opening_by_pb"]["USD"] == Decimal("500.00")
        assert len(stmt["entries"]) == 2
        assert stmt["entries"][0]["yuruyen_bakiye"] == Decimal("300.00")
        assert stmt["entries"][1]["yuruyen_bakiye"] == Decimal("400.00")
        assert stmt["closing_by_pb"]["USD"] == Decimal("400.00")

    client = faz4b_env["app"].test_client()
    cid = faz4b_env["musteri_id"]
    # Yurt dışı müşteri -> otomatik EN (Statement of Account); ?lang=tr -> TR
    resp = client.get(f"/cari/{cid}/ekstre?baslangic=2026-12-10&bitis=2026-12-15&para_birimi=USD")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Opening Balance" in html
    assert "500.00 USD" in html
    assert "400.00 USD" in html

    resp_tr = client.get(f"/cari/{cid}/ekstre?baslangic=2026-12-10&bitis=2026-12-15&para_birimi=USD&lang=tr")
    assert resp_tr.status_code == 200
    html_tr = resp_tr.get_data(as_text=True)
    assert "DEVREDEN BAKİYE" in html_tr
    assert "500,00 USD" in html_tr
    assert "400,00 USD" in html_tr

    ex = client.get(f"/cari/{cid}/ekstre/export?format=excel&baslangic=2026-12-10&para_birimi=USD")
    assert ex.status_code == 200 and "spreadsheetml" in ex.content_type
    wb = load_workbook(io.BytesIO(ex.data))
    ws = wb.active
    assert ws is not None
    cells = [str(c) for row in ws.iter_rows(values_only=True) for c in row if c is not None]
    assert any("Opening Balance" in c for c in cells)

    pf = client.get(f"/cari/{cid}/ekstre/export?format=pdf&baslangic=2026-12-10&para_birimi=USD")
    assert pf.status_code == 200 and pf.data.startswith(b"%PDF-")


def test_profitability_report_landed_cost_margin_and_rbac(faz4b_env):
    Session = faz4b_env["session_factory"]
    with Session() as s:
        # 2 plaka (6 m² toplam): Alış 20 USD/m² = 120 USD + Nakliye 30 USD = 150 USD giydirilmiş maliyet
        slabs, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "PRF-200",
                "tas_cinsi_id": str(faz4b_env["tas_id"]),
                "yuzey_islemi_id": str(faz4b_env["yuzey_id"]),
                "depo_id": str(faz4b_env["depo_id"]),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "20,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-15",
            },
            groups=[{"boy_cm": "200", "yukseklik_cm": "150", "kalinlik_cm": "2", "adet": "2"}],
            firma_id=faz4b_env["firma_id"],
        )
        assert not errs and len(slabs) == 2

        _, c_errs = add_stock_cost_item(
            s,
            slabs[0],
            {
                "maliyet_turu": "NAKLIYE",
                "tutar": "30,00",
                "para_birimi": "USD",
                "kdv_orani": "0",
                "islem_tarihi": "2026-12-15",
                "aciklama": "Liman nakliye",
            },
            user_id=faz4b_env["admin_id"],
        )
        assert not c_errs

        # Satış: 6 m² * 50 USD = 300 USD -> Brüt Kâr = 150 USD -> Marj = %50,00
        order = Siparisler(
            firma_id=faz4b_env["firma_id"],
            olusturan_kullanici_id=faz4b_env["admin_id"],
            siparis_no="MLS-26121502",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=faz4b_env["musteri_id"],
            siparis_tarihi=date(2026, 12, 15),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
            ara_toplam=Decimal("300.00"),
            genel_toplam=Decimal("300.00"),
            cari_borc_tutari=Decimal("300.00"),
        )
        kalem = SiparisKalemleri(
            sira_no=1,
            kategori="PLAKA",
            tas_cinsi_id=faz4b_env["tas_id"],
            yuzey_islemi_id=faz4b_env["yuzey_id"],
            adet=2,
            miktar=Decimal("6.000"),
            birim="M2",
            birim_fiyat=Decimal("50.00"),
            satir_toplam=Decimal("300.00"),
        )
        for sl in slabs:
            sl.durum = "Rezerve"
            kalem.plakalar.append(SiparisKalemPlakalari(stok_lot_id=sl.id, bundle_no="1"))
        order.kalemler.append(kalem)
        s.add(order)
        s.commit()

        svk, _ = create_shipment(
            s,
            {"siparis_id": str(order.id), "sevkiyat_tarihi": "2026-12-15", "tasima_tipi": "KONTEYNER"},
            selected_lot_ids=[sl.id for sl in slabs],
            firma_id=faz4b_env["firma_id"],
            user_id=faz4b_env["admin_id"],
        )
        assert svk is not None
        ok_s, _ = complete_shipment(s, svk, user_id=faz4b_env["admin_id"])
        assert ok_s

        prof = list_profitability_rows(s, firma_id=faz4b_env["firma_id"])
        assert len(prof["rows"]) == 1
        row = prof["rows"][0]
        assert row["net_satis_usd"] == Decimal("300.00")
        assert row["maliyet_usd"] == Decimal("150.00")
        assert row["brut_kar_usd"] == Decimal("150.00")
        assert row["kar_marji_yuzde"] == Decimal("50.00")

    # Admin görünümü, Hub kartları ve Excel/PDF dışa aktarım
    client = faz4b_env["app"].test_client()
    assert "/rapor/karlilik" in client.get("/hub/yonetim-panosu").get_data(as_text=True)
    assert "/finans/" in client.get("/hub/muhasebe-finans").get_data(as_text=True)

    rep_resp = client.get("/rapor/karlilik")
    assert rep_resp.status_code == 200
    assert "%50,00" in rep_resp.get_data(as_text=True)

    ex = client.get("/rapor/karlilik/export?format=excel")
    assert ex.status_code == 200 and "spreadsheetml" in ex.content_type
    pf = client.get("/rapor/karlilik/export?format=pdf")
    assert pf.status_code == 200 and pf.data.startswith(b"%PDF-")

    # Maliyet yetkisi olmayan DEPO rolüne 403 dönmeli
    app = faz4b_env["app"]
    app.config["TEST_BYPASS_AUTH"] = False
    depo_client = app.test_client()
    with depo_client.session_transaction() as sess:
        sess["user_id"] = faz4b_env["depo_user_id"]
        sess["aktif_firma_id"] = faz4b_env["firma_id"]

    assert depo_client.get("/rapor/karlilik").status_code == 403
    assert depo_client.get("/rapor/karlilik/export?format=excel").status_code == 403
