"""Sipariş Avansı Kaydırma, Sipariş Bazlı Cari Ekstre ve Eksiksiz Banka Hesabı -> Proforma/Fatura Çıktısı testleri."""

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
    Cariler,
    DenetimKayitlari,
    DovizKurlari,
    Firmalar,
    KasaBanka,
    Kullanicilar,
    TasCinsleri,
)
from modules.cari.services import create_cari_hareket_full, get_cari_order_statement
from modules.fatura.models import Faturalar
from modules.siparis.models import Siparisler


@pytest.fixture()
def trade_env(monkeypatch):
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
        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 15),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        tas = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert firma and admin and tas

        musteri = Cariler(
            cari_kodu="MUS-AVN-01",
            unvan="MILANO STONE IMPORT SRL",
            cari_tipi="MÜŞTERİ",
            ulke="İTALYA",
            para_birimi="USD",
            aktif=True,
        )
        usd_banka = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-USD-01",
            hesap_adi="İŞ BANKASI USD TİCARİ",
            hesap_tipi="Banka",
            para_birimi="USD",
            guncel_bakiye=Decimal("10000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        s.add_all([musteri, usd_banka])
        s.flush()

        sip_eski = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="MRM-26120101",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri.id,
            siparis_tarihi=date(2026, 12, 1),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
            ara_toplam=Decimal("10000.00"),
            genel_toplam=Decimal("10000.00"),
            cari_borc_tutari=Decimal("10000.00"),
        )
        sip_yeni = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="MRM-26121502",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri.id,
            siparis_tarihi=date(2026, 12, 15),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
            ara_toplam=Decimal("12000.00"),
            genel_toplam=Decimal("12000.00"),
            cari_borc_tutari=Decimal("12000.00"),
        )
        s.add_all([sip_eski, sip_yeni])
        s.flush()

        # Eski siparişe 4.000,00 USD avans tahsilatı işle, ardından eski siparişi iptal et
        adv_h, adv_errs = create_cari_hareket_full(
            s,
            {
                "cari_id": str(musteri.id),
                "islem_alt_tipi": "AVANS_TAHSILATI",
                "tarih": "2026-12-02",
                "tutar": "4000,00",
                "para_birimi": "USD",
                "sozlesme_kuru_mu": "1",
                "uygulanan_kur": "40,0000",
                "kasa_banka_hesap_id": str(usd_banka.id),
                "bagli_siparis_id": str(sip_eski.id),
                "belge_no": "DKT-AVN-01",
                "aciklama": "İlk sipariş avansı",
            },
            firma_id=firma.id,
            user_id=admin.id,
        )
        assert not adv_errs and adv_h is not None

        sip_eski.durum = "İPTAL"
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "tas_id": tas.id,
            "musteri_id": musteri.id,
            "sip_eski_id": sip_eski.id,
            "sip_yeni_id": sip_yeni.id,
            "adv_id": adv_h.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def test_cancelled_order_advance_reassignment_and_order_statement(trade_env):
    """İptal edilen siparişteki avans yeni siparişe kaydırılır; genel bakiye korunur, Genel Ekstre ve Sipariş Ekstresi mutabıktır."""
    client = trade_env["app"].test_client()
    Session = trade_env["session_factory"]
    musteri_id = trade_env["musteri_id"]
    sip_eski_id = trade_env["sip_eski_id"]
    sip_yeni_id = trade_env["sip_yeni_id"]
    adv_id = trade_env["adv_id"]

    # 1) Cari Detay sayfasında 'Siparişe Kaydır' ve 'Sipariş Ekstresi' linkleri görünmeli
    det_resp = client.get(f"/cari/{musteri_id}")
    assert det_resp.status_code == 200
    det_html = det_resp.get_data(as_text=True)
    assert "Siparişe Kaydır" in det_html
    assert f"/cari/{musteri_id}/siparis-ekstresi" in det_html
    assert "Sipariş Avans Aktarımı" in det_html

    # 2) Önce hareket satırından kısmi 1.500,00 USD kaydır
    r1 = client.post(
        f"/cari/hareket/{adv_id}/siparise-kaydir",
        data={
            "hedef_siparis_id": str(sip_yeni_id),
            "tutar": "1500,00",
            "tarih": "2026-12-15",
            "aciklama": "Kısmi avans aktarımı",
        },
        follow_redirects=False,
    )
    assert r1.status_code == 302

    # 3) Kalan 2.500,00 USD'yi modaldaki 'Sipariş Avans Aktarımı' işlemiyle kaydır
    r2 = client.post(
        "/cari/hareket/kaydet",
        data={
            "cari_id": str(musteri_id),
            "islem_alt_tipi": "SIPARIS_AVANS_AKTARIM",
            "kaynak_siparis_id": str(sip_eski_id),
            "hedef_siparis_id": str(sip_yeni_id),
            "tutar": "2500,00",
            "para_birimi": "USD",
            "tarih": "2026-12-15",
            "aciklama": "Kalan avans mahsubu",
        },
        follow_redirects=False,
    )
    assert r2.status_code == 302

    # 4) Genel cari döviz bakiyesi bozulmamış olmalı (-4.000,00 USD ALACAKLI) + Denetim kaydı yazılmalı
    with Session() as s:
        bal = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.cari_id == musteri_id,
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bal is not None
        assert bal.net_bakiye == Decimal("-4000.00")

        audits = list(
            s.scalars(
                select(DenetimKayitlari).where(
                    DenetimKayitlari.modul == "CARI",
                    DenetimKayitlari.islem_turu == "AVANS_KAYDIRMA",
                )
            ).all()
        )
        assert len(audits) == 2

        musteri = s.get(Cariler, musteri_id)
        assert musteri is not None

        # Eski (iptal) sipariş ekstresi: avans sıfırlanmış, kalan 0,00
        st_eski = get_cari_order_statement(
            s, musteri, firma_id=trade_env["firma_id"], siparis_id=sip_eski_id
        )
        assert st_eski["selected_order"]["siparis_tutari"] == Decimal("0.00")
        assert st_eski["selected_order"]["alinan_avans_tahsilat"] == Decimal("0.00")
        assert st_eski["selected_order"]["kalan_bakiye"] == Decimal("0.00")

        # Yeni sipariş ekstresi: 12.000,00 sipariş, 4.000,00 avans, 8.000,00 kalan bakiye
        st_yeni = get_cari_order_statement(
            s, musteri, firma_id=trade_env["firma_id"], siparis_id=sip_yeni_id
        )
        assert st_yeni["selected_order"]["siparis_tutari"] == Decimal("12000.00")
        assert st_yeni["selected_order"]["alinan_avans_tahsilat"] == Decimal("4000.00")
        assert st_yeni["selected_order"]["kalan_bakiye"] == Decimal("8000.00")
        assert len(st_yeni["entries"]) == 2
        assert all("MRM-26120101 → MRM-26121502" in e["hareket"].aciklama for e in st_yeni["entries"])

    # 5) Genel Cari Ekstrede sipariş no rozetleri ve avans kaydırma metni görünmeli (İTALYA carisi -> otomatik EN; ?lang=tr -> TR)
    ekstre_resp = client.get(f"/cari/{musteri_id}/ekstre")
    assert ekstre_resp.status_code == 200
    ekstre_html = ekstre_resp.get_data(as_text=True)
    assert "Avans Kaydırma: MRM-26120101 → MRM-26121502" in ekstre_html
    assert "Order: MRM-26120101" in ekstre_html
    assert "Order: MRM-26121502" in ekstre_html

    ekstre_tr = client.get(f"/cari/{musteri_id}/ekstre?lang=tr")
    assert ekstre_tr.status_code == 200
    ekstre_tr_html = ekstre_tr.get_data(as_text=True)
    assert "Sipariş: MRM-26120101" in ekstre_tr_html
    assert "Sipariş: MRM-26121502" in ekstre_tr_html

    # 6) Sipariş Ekstresi ekranı ve Excel / PDF indirme uç noktaları 200 OK
    se_all = client.get(f"/cari/{musteri_id}/siparis-ekstresi")
    assert se_all.status_code == 200
    assert "MRM-26121502" in se_all.get_data(as_text=True)

    se_one = client.get(f"/cari/{musteri_id}/siparis-ekstresi?siparis_id={sip_yeni_id}")
    assert se_one.status_code == 200
    se_html = se_one.get_data(as_text=True)
    assert "12,000.00 USD" in se_html
    assert "4,000.00 USD" in se_html
    assert "8,000.00 USD" in se_html

    exp_xlsx = client.get(
        f"/cari/{musteri_id}/siparis-ekstresi/export?format=excel&siparis_id={sip_yeni_id}"
    )
    assert exp_xlsx.status_code == 200
    assert "spreadsheetml" in exp_xlsx.headers.get("Content-Type", "")

    exp_pdf = client.get(
        f"/cari/{musteri_id}/siparis-ekstresi/export?format=pdf&siparis_id={sip_yeni_id}"
    )
    assert exp_pdf.status_code == 200
    assert exp_pdf.data.startswith(b"%PDF")


def test_full_bank_account_form_and_proforma_invoice_print_bank_details(trade_env):
    """Yeni banka formunda Şube, Hesap No, IBAN ve SWIFT kaydedilir; Proforma ve Fatura çıktılarına otomatik basılır."""
    client = trade_env["app"].test_client()
    Session = trade_env["session_factory"]

    # 1) Yeni banka hesabı formu tüm yeni alanları render etmeli ve eksiksiz kaydetmeli
    kb_form = client.get("/master-data/kasa-banka/yeni")
    assert kb_form.status_code == 200
    kb_html = kb_form.get_data(as_text=True)
    for field in ("banka_adi", "sube_adi", "sube_kodu", "hesap_no", "iban", "swift_kodu", "hesap_sahibi", "kmh_limiti"):
        assert f'name="{field}"' in kb_html

    post_kb = client.post(
        "/master-data/kasa-banka/yeni",
        data={
            "hesap_tipi": "Banka",
            "hesap_kodu": "BNK-GAR-USD",
            "hesap_adi": "GARANTİ BBVA DENİZLİ USD",
            "para_birimi": "USD",
            "guncel_bakiye": "25000,00",
            "kmh_limiti": "50000,00",
            "banka_adi": "GARANTİ BBVA",
            "sube_adi": "DENİZLİ TİCARİ ŞUBESİ",
            "sube_kodu": "0458",
            "hesap_no": "6298741",
            "iban": "TR33 0006 2000 4580 0006 2987 41",
            "swift_kodu": "TGBATRISXXX",
            "hesap_sahibi": "MERMER ERP DIŞ TİCARET A.Ş.",
            "aktif": "on",
        },
        follow_redirects=False,
    )
    assert post_kb.status_code == 302

    with Session() as s:
        bank = s.scalar(select(KasaBanka).where(KasaBanka.hesap_kodu == "BNK-GAR-USD"))
        assert bank is not None
        assert bank.banka_adi == "GARANTİ BBVA"
        assert bank.sube_adi == "DENİZLİ TİCARİ ŞUBESİ"
        assert bank.sube_kodu == "0458"
        assert bank.hesap_no == "6298741"
        assert bank.iban == "TR330006200045800006298741"
        assert bank.swift_kodu == "TGBATRISXXX"
        assert bank.hesap_sahibi == "MERMER ERP DIŞ TİCARET A.Ş."
        assert bank.kmh_limiti == Decimal("50000.00")
        bank_id = bank.id

    # 2) Proforma oluştururken banka seç -> siparis_print.html çıktısına eksiksiz basılmalı
    post_pf = client.post(
        "/siparis/yeni",
        data={
            "belge_tipi": "PROFORMA",
            "cari_id": str(trade_env["musteri_id"]),
            "siparis_tarihi": "2026-12-15",
            "para_birimi": "USD",
            "tcmb_kuru": "40,0000",
            "satis_turu": "IHRACAT",
            "kdv_orani": "0",
            "banka_hesap_id": str(bank_id),
            "item_kategori[]": ["PLAKA"],
            "item_tas_cinsi_id[]": [str(trade_env["tas_id"])],
            "item_yuzey_islemi_id[]": [""],
            "item_boy_cm[]": ["200"],
            "item_yukseklik_cm[]": ["150"],
            "item_kalinlik_genislik_cm[]": ["2"],
            "item_adet[]": ["10"],
            "item_birim[]": ["M2"],
            "item_miktar[]": ["30,000"],
            "item_birim_fiyat[]": ["50,00"],
            "item_rezerve_lot_id[]": [""],
            "item_plaka_json[]": [""],
        },
        follow_redirects=False,
    )
    assert post_pf.status_code == 302

    with Session() as s:
        pf = s.scalar(select(Siparisler).order_by(Siparisler.id.desc()))
        assert pf is not None and pf.banka_hesap_id == bank_id
        pf_id = pf.id

    pf_print = client.get(f"/siparis/{pf_id}/yazdir?lang=en")
    assert pf_print.status_code == 200
    pf_html = pf_print.get_data(as_text=True)
    for token in (
        "BANK DETAILS",
        "GARANTİ BBVA",
        "DENİZLİ TİCARİ ŞUBESİ",
        "0458",
        "6298741",
        "TR330006200045800006298741",
        "TGBATRISXXX",
        "MERMER ERP DIŞ TİCARET A.Ş.",
    ):
        assert token in pf_html

    # 3) Satış Faturası oluştururken banka seç -> fatura_print.html (Commercial Invoice) çıktısına eksiksiz basılmalı
    post_ftr = client.post(
        "/fatura/yeni",
        data={
            "fatura_tipi": "SATIS_IHRACAT",
            "cari_id": str(trade_env["musteri_id"]),
            "fatura_tarihi": "2026-12-15",
            "para_birimi": "USD",
            "kur": "40,0000",
            "kdv_orani": "0",
            "banka_hesap_id": str(bank_id),
            "line_stok_lot_id[]": [""],
            "line_stok_kodu[]": ["TRV-01"],
            "line_aciklama[]": ["TRAVERTEN CILALI PLAKA"],
            "line_miktar[]": ["100,000"],
            "line_birim[]": ["M2"],
            "line_birim_fiyat[]": ["45,00"],
        },
        follow_redirects=False,
    )
    assert post_ftr.status_code == 302

    with Session() as s:
        ftr = s.scalar(select(Faturalar).order_by(Faturalar.id.desc()))
        assert ftr is not None and ftr.banka_hesap_id == bank_id
        ftr_id = ftr.id

    ftr_print = client.get(f"/fatura/{ftr_id}/yazdir?lang=en")
    assert ftr_print.status_code == 200
    ftr_html = ftr_print.get_data(as_text=True)
    for token in (
        "BANK DETAILS",
        "GARANTİ BBVA",
        "DENİZLİ TİCARİ ŞUBESİ",
        "0458",
        "6298741",
        "TR330006200045800006298741",
        "TGBATRISXXX",
        "MERMER ERP DIŞ TİCARET A.Ş.",
    ):
        assert token in ftr_html
