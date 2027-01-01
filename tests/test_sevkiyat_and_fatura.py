"""Faz 4A — Konteyner Sevkiyat & Yükleme ve Satış Faturası entegrasyon testleri."""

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
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from modules.fatura.models import Faturalar
from modules.fatura.services import approve_sales_invoice, create_sales_invoice
from modules.sevkiyat.services import complete_shipment, create_shipment
from modules.siparis.models import SiparisKalemleri, SiparisKalemPlakalari, Siparisler
from modules.stok.models import StokHareketleri, StokLotlari
from modules.stok.services import create_structured_stock_entry, delete_stock_lots


@pytest.fixture()
def faz4a_env(monkeypatch):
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
        tas_trv.ozgul_agirlik = Decimal("2.50")

        for kur_tarih in {date(2026, 12, 14), date.today()}:
            s.add(
                DovizKurlari(
                    tarih=kur_tarih,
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
        musteri = Cariler(
            cari_kodu="MUS-EXP-01",
            unvan="ATLANTIC MARBLE CORP.",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            para_birimi="USD",
            aktif=True,
        )
        s.add_all([depo, musteri])
        s.flush()

        # 2 tekil plaka oluştur (her biri 200x150 = 3,000 m²)
        slabs, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "SHP-100",
                "tas_cinsi_id": str(tas_trv.id),
                "yuzey_islemi_id": str(yuzey_cilali.id),
                "depo_id": str(depo.id),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "20,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-14",
            },
            groups=[
                {
                    "boy_cm": "200",
                    "yukseklik_cm": "150",
                    "kalinlik_cm": "2",
                    "adet": "2",
                    "plaka_baslangic_no": "1",
                }
            ],
            firma_id=firma.id,
        )
        assert not errs and len(slabs) == 2

        # 1) Taslak PROFORMA (sevkiyata kapatılmalı)
        proforma = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="MLS-26121401",
            belge_tipi="PROFORMA",
            durum="TASLAK",
            cari_id=musteri.id,
            siparis_tarihi=date(2026, 12, 14),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
        )
        s.add(proforma)

        # 2) Onaylı KESİN SİPARİŞ (2 tekil plaka bağlı, birim fiyat 50 USD/m² -> her plaka 150 USD)
        order = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="MLS-26121402",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri.id,
            siparis_tarihi=date(2026, 12, 14),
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
            tas_cinsi_id=tas_trv.id,
            yuzey_islemi_id=yuzey_cilali.id,
            adet=2,
            miktar=Decimal("6.000"),
            birim="M2",
            birim_fiyat=Decimal("50.00"),
            satir_toplam=Decimal("300.00"),
        )
        for sl in slabs:
            sl.durum = "Rezerve"
            sl.bundle_no = "BND-1"
            kalem.plakalar.append(SiparisKalemPlakalari(stok_lot_id=sl.id, bundle_no="BND-1"))
        order.kalemler.append(kalem)
        s.add(order)
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "musteri_id": musteri.id,
            "proforma_id": proforma.id,
            "order_id": order.id,
            "slab1_id": slabs[0].id,
            "slab2_id": slabs[1].id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def test_proforma_rejected_for_shipment(faz4a_env):
    Session = faz4a_env["session_factory"]
    with Session() as s:
        svk, errs = create_shipment(
            s,
            {
                "siparis_id": str(faz4a_env["proforma_id"]),
                "sevkiyat_tarihi": "2026-12-14",
                "tasima_tipi": "KONTEYNER",
            },
            selected_lot_ids=[faz4a_env["slab1_id"]],
            firma_id=faz4a_env["firma_id"],
            user_id=faz4a_env["admin_id"],
        )
        assert svk is None
        assert any("KESİN SİPARİŞ" in e for e in errs)


def test_partial_and_full_shipment_updates_stock_order_and_audit(faz4a_env):
    Session = faz4a_env["session_factory"]
    with Session() as s:
        # 1) Kısmi sevkiyat: yalnızca 1. plaka
        svk1, errs1 = create_shipment(
            s,
            {
                "siparis_id": str(faz4a_env["order_id"]),
                "sevkiyat_tarihi": "2026-12-14",
                "tasima_tipi": "KONTEYNER",
                "konteyner_no": "MSKU1234567",
                "muhur_no": "SEAL-01",
            },
            selected_lot_ids=[faz4a_env["slab1_id"]],
            firma_id=faz4a_env["firma_id"],
            user_id=faz4a_env["admin_id"],
        )
        assert not errs1 and svk1 is not None
        assert svk1.sevkiyat_no.startswith("MLS-SVK-")
        assert svk1.toplam_m2 == Decimal("3.000")
        assert svk1.toplam_adet == 1

        ok, comp_errs = complete_shipment(s, svk1, user_id=faz4a_env["admin_id"])
        assert ok and not comp_errs

        # 1. plaka "Sevk Edildi" oldu, 2. plaka hala "Rezerve", sipariş "KISMİ SEVK"
        s.expire_all()
        sl1 = s.get(StokLotlari, faz4a_env["slab1_id"])
        sl2 = s.get(StokLotlari, faz4a_env["slab2_id"])
        ord1 = s.get(Siparisler, faz4a_env["order_id"])
        assert sl1 is not None and sl1.durum == "Sevk Edildi"
        assert sl2 is not None and sl2.durum == "Rezerve"
        assert ord1 is not None and ord1.durum == "KISMİ SEVK"

        # StokHareketleri'ne Sevkiyat Çıkışı işlenmiş olmalı
        hrk = s.scalar(
            select(StokHareketleri).where(
                StokHareketleri.lot_id == faz4a_env["slab1_id"],
                StokHareketleri.hareket_tipi == "Sevkiyat Çıkışı",
            )
        )
        assert hrk is not None
        assert "MSKU1234567" in (hrk.aciklama or "")

        # Sevk Edildi durumundaki plaka silinemez
        del_codes, del_errs = delete_stock_lots(
            s, [faz4a_env["slab1_id"]], "Sevk edilmiş stok silme denemesi", firma_id=faz4a_env["firma_id"]
        )
        assert del_codes == [] and del_errs

        # 2) Kalan 2. plaka ile ikinci sevkiyat -> sipariş TAMAMLANDI
        svk2, errs2 = create_shipment(
            s,
            {
                "siparis_id": str(faz4a_env["order_id"]),
                "sevkiyat_tarihi": "2026-12-14",
                "tasima_tipi": "KONTEYNER",
                "konteyner_no": "MSKU7654321",
            },
            selected_lot_ids=[faz4a_env["slab2_id"]],
            firma_id=faz4a_env["firma_id"],
            user_id=faz4a_env["admin_id"],
        )
        assert not errs2 and svk2 is not None
        ok2, comp_errs2 = complete_shipment(s, svk2, user_id=faz4a_env["admin_id"])
        assert ok2 and not comp_errs2

        s.expire_all()
        ord2 = s.get(Siparisler, faz4a_env["order_id"])
        assert ord2 is not None and ord2.durum == "TAMAMLANDI"

        # Denetim kayıtlarına SEVKIYAT / SEVK_ET yazılmış olmalı
        audit_cnt = len(
            s.scalars(
                select(DenetimKayitlari).where(
                    DenetimKayitlari.modul == "SEVKIYAT",
                    DenetimKayitlari.islem_turu == "SEVK_ET",
                )
            ).all()
        )
        assert audit_cnt == 2


def test_sales_invoice_from_shipment_debits_customer_cari_and_cancel_reverses(faz4a_env):
    Session = faz4a_env["session_factory"]
    with Session() as s:
        svk, errs = create_shipment(
            s,
            {
                "siparis_id": str(faz4a_env["order_id"]),
                "sevkiyat_tarihi": "2026-12-14",
                "tasima_tipi": "KONTEYNER",
                "konteyner_no": "MSKU9998887",
            },
            selected_lot_ids=[faz4a_env["slab1_id"], faz4a_env["slab2_id"]],
            firma_id=faz4a_env["firma_id"],
            user_id=faz4a_env["admin_id"],
        )
        assert not errs and svk is not None
        ok, comp_errs = complete_shipment(s, svk, user_id=faz4a_env["admin_id"])
        assert ok and not comp_errs
        svk_id = svk.id

    client = faz4a_env["app"].test_client()

    # Sevkiyattan tek tıkla taslak fatura kes
    resp = client.post(f"/fatura/sevkiyattan-olustur/{svk_id}", follow_redirects=True)
    assert resp.status_code == 200
    assert "taslak satış faturası oluşturuldu" in resp.get_data(as_text=True)

    with Session() as s:
        ftr = s.scalar(select(Faturalar).where(Faturalar.sevkiyat_id == svk_id))
        assert ftr is not None
        assert ftr.fatura_tipi == "SATIS_IHRACAT"
        assert ftr.kdv_orani == Decimal("0.00")
        assert ftr.kdv_tutari == Decimal("0.00")
        assert ftr.genel_toplam == Decimal("300.00")
        assert ftr.para_birimi == "USD"
        assert ftr.durum == "TASLAK"
        ftr_id = ftr.id

    # Faturayı onayla -> müşteri carisine 300,00 USD SATIS_FATURASI borç işlenmeli
    resp_ok = client.post(f"/fatura/{ftr_id}/onayla", follow_redirects=True)
    assert resp_ok.status_code == 200
    assert "borç işlendi" in resp_ok.get_data(as_text=True)

    with Session() as s:
        ftr = s.get(Faturalar, ftr_id)
        assert ftr is not None and ftr.durum == "ONAYLANDI" and ftr.cari_hareket_id is not None

        ch = s.get(CariHareketleri, ftr.cari_hareket_id)
        assert ch is not None
        assert ch.hareket_tipi == "SATIS_FATURASI"
        assert ch.borc == Decimal("300.00")
        assert ch.alacak == Decimal("0.00")
        assert ch.para_birimi == "USD"

        bakiye = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == faz4a_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == faz4a_env["musteri_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye is not None and bakiye.borc_toplami == Decimal("300.00")

    # Sevkiyata bağlı fatura doğrudan iptal edilemez (Paket 1 / K2 koruması)
    resp_cancel = client.post(
        f"/fatura/{ftr_id}/iptal",
        data={"gerekce": "Müşteri fatura tutar revizyonu talebi"},
        follow_redirects=True,
    )
    assert resp_cancel.status_code == 200
    assert "sevkiyata bağlı olduğu için doğrudan iptal edilemez" in resp_cancel.get_data(as_text=True)

    with Session() as s:
        ftr = s.get(Faturalar, ftr_id)
        assert ftr is not None and ftr.durum == "ONAYLANDI"
        ch = s.get(CariHareketleri, ftr.cari_hareket_id)
        assert ch is not None and ch.aktif
        bakiye = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == faz4a_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == faz4a_env["musteri_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye is not None and bakiye.borc_toplami == Decimal("300.00")


def test_domestic_invoice_kdv_and_ui_routes_prints_exports(faz4a_env):
    Session = faz4a_env["session_factory"]
    with Session() as s:
        ftr, errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(faz4a_env["musteri_id"]),
                "fatura_tarihi": "2026-12-14",
                "para_birimi": "TRY",
                "kur": "1,0000",
                "kdv_orani": "20",
            },
            lines=[
                {
                    "stok_kodu": "SHP-100-01",
                    "aciklama": "PLAKA - TRAVERTEN",
                    "miktar": "10,000",
                    "birim": "M2",
                    "birim_fiyat": "1000,00",
                }
            ],
            firma_id=faz4a_env["firma_id"],
            user_id=faz4a_env["admin_id"],
        )
        assert not errs and ftr is not None
        assert ftr.ara_toplam == Decimal("10000.00")
        assert ftr.kdv_tutari == Decimal("2000.00")
        assert ftr.genel_toplam == Decimal("12000.00")
        ok, app_errs = approve_sales_invoice(s, ftr, user_id=faz4a_env["admin_id"])
        assert ok and not app_errs
        ftr_id = ftr.id

        svk, s_errs = create_shipment(
            s,
            {
                "siparis_id": str(faz4a_env["order_id"]),
                "sevkiyat_tarihi": "2026-12-14",
                "tasima_tipi": "TIR_KAMYON",
                "arac_plaka": "35 ABC 123",
            },
            selected_lot_ids=[faz4a_env["slab1_id"]],
            firma_id=faz4a_env["firma_id"],
            user_id=faz4a_env["admin_id"],
        )
        assert not s_errs and svk is not None
        svk_id = svk.id

    client = faz4a_env["app"].test_client()

    # Departman Hub kartları
    assert "/sevkiyat/" in client.get("/hub/sevkiyat").get_data(as_text=True)
    assert "/fatura/" in client.get("/hub/muhasebe-finans").get_data(as_text=True)

    # Sipariş detayda + Sevkiyat / Konteyner Oluştur butonu
    sip_html = client.get(f"/siparis/{faz4a_env['order_id']}").get_data(as_text=True)
    assert "+ Sevkiyat / Konteyner Oluştur" in sip_html

    # Liste, detay ve TR/EN yazdırma sayfaları
    assert client.get("/sevkiyat/").status_code == 200
    assert client.get(f"/sevkiyat/{svk_id}").status_code == 200
    assert client.get(f"/sevkiyat/{svk_id}/yazdir?lang=tr").status_code == 200
    assert client.get(f"/sevkiyat/{svk_id}/yazdir?lang=en").status_code == 200
    assert client.get("/fatura/").status_code == 200
    assert client.get(f"/fatura/{ftr_id}").status_code == 200
    assert client.get(f"/fatura/{ftr_id}/yazdir?lang=tr").status_code == 200
    assert client.get(f"/fatura/{ftr_id}/yazdir?lang=en").status_code == 200

    # Excel ve PDF dışa aktarımlar
    for ep in ("/sevkiyat/export", "/fatura/export"):
        ex = client.get(f"{ep}?format=excel")
        assert ex.status_code == 200 and "spreadsheetml" in ex.content_type
        pf = client.get(f"{ep}?format=pdf")
        assert pf.status_code == 200 and pf.data.startswith(b"%PDF-")
