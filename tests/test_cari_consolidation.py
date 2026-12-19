"""Toplu Stok/Maliyet Tek Konsolide Cari Hareketi, Eski Parçalı Kayıt Gruplama ve Kalem Kırılımı testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.accounting import create_cari_hareket, get_cari_statement
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    CariFirmaBakiyeleri,
    CariHareketleri,
    Cariler,
    Depolar,
    DovizKurlari,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from modules.cari.services import get_cari_detail_context, list_all_cari_hareketleri
from modules.stok.models import StokMaliyetKalemleri
from modules.stok.services import (
    add_quick_stock_cost_items,
    create_structured_stock_entry,
    delete_stock_lots,
)


@pytest.fixture()
def cons_env(monkeypatch):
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

        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 10),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-CNS",
            depo_adi="FABRİKA DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        nakliyeci = Cariler(
            cari_kodu="TED-NAK-01",
            unvan="ANADOLU NAKLİYAT A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        ocak_ted = Cariler(
            cari_kodu="TED-OCK-01",
            unvan="BURDUR MERMER OCAK LTD.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="USD",
            aktif=True,
        )
        s.add_all([depo, nakliyeci, ocak_ted])
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "depo_id": depo.id,
            "tas_id": tas_trv.id,
            "yuzey_id": yuzey_cilali.id,
            "nakliyeci_id": nakliyeci.id,
            "ocak_ted_id": ocak_ted.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def test_30_slab_bulk_cost_creates_single_cari_hareket_and_partial_delete_adjusts_proportionally(
    cons_env,
):
    """30 plakaya toplu 120.000 TRY nakliye -> tek CariHareketleri; 2 plaka silinince 112.000 TRY'ye düşer."""
    Session = cons_env["session_factory"]

    with Session() as s:
        # 30 adet eşit (200x150 = 3 m²) MLS4591 plakası oluştur
        slabs, s_errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "MLS4591",
                "tas_cinsi_id": str(cons_env["tas_id"]),
                "yuzey_islemi_id": str(cons_env["yuzey_id"]),
                "depo_id": str(cons_env["depo_id"]),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "20,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-10",
            },
            groups=[{"boy_cm": "200", "yukseklik_cm": "150", "kalinlik_cm": "2", "adet": "30"}],
            firma_id=cons_env["firma_id"],
        )
        assert not s_errs and len(slabs) == 30
        slab_ids = [sl.id for sl in slabs]

        # 30 plakaya toplu 120.000,00 TRY (%20 KDV dahil -> 100.000 TRY net, plaka başı 4.000 TRY brüt) nakliye işle
        cost_items, _, c_errs = add_quick_stock_cost_items(
            s,
            slabs,
            {
                "maliyet_turu": "NAKLIYE",
                "belge_no": "NKL261210001",
                "islem_tarihi": "2026-12-10",
                "tutar": "120.000,00",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "kdv_dahil": "on",
                "tedarikci_cari_id": str(cons_env["nakliyeci_id"]),
                "dagitim_bazi": "auto",
            },
            user_id=cons_env["admin_id"],
        )
        assert not c_errs and len(cost_items) == 30

        # CariHareketleri tablosunda YALNIZCA 1 satır olmalı
        ch_rows = list(
            s.scalars(
                select(CariHareketleri).where(
                    CariHareketleri.cari_id == cons_env["nakliyeci_id"],
                    CariHareketleri.aktif.is_(True),
                )
            ).all()
        )
        assert len(ch_rows) == 1
        ch = ch_rows[0]
        assert ch.alacak == Decimal("120000.00")
        assert ch.belge_no == "NKL261210001"
        assert "MLS4591-01..30 (30 Plaka)" in ch.aciklama
        assert "Nakliye (Ocak-Fabrika)" in ch.aciklama
        assert "[Ftr: NKL261210001]" in ch.aciklama

        # Tüm 30 StokMaliyetKalemleri bu tek cari_hareket_id ile bağlı olmalı
        assert all(ci.cari_hareket_id == ch.id for ci in cost_items)
        assert sum((ci.brut_tutar for ci in cost_items), Decimal("0.00")) == Decimal("120000.00")
        ch_id = ch.id

        # Cari detay, genel liste ve ekstrede 1 satır ve 30 plaka kırılımı görünmeli
        nak = s.get(Cariler, cons_env["nakliyeci_id"])
        assert nak is not None
        det_ctx = get_cari_detail_context(s, nak, firma_id=cons_env["firma_id"])
        assert len(det_ctx["son_hareketler"]) == 1
        assert det_ctx["son_hareketler"][0]["tutar"] == Decimal("120000.00")
        assert det_ctx["son_hareketler"][0]["kalem_sayisi"] == 30
        assert det_ctx["son_hareketler"][0]["kalem_ozet"] == "30 Plaka"

    # Web ekranlarında Detay / Kalemler (30) ve plaka stok linki doğrulaması
    client = cons_env["app"].test_client()
    nak_id = cons_env["nakliyeci_id"]
    for url in (f"/cari/{nak_id}", f"/cari/hareketler?cari_id={nak_id}", f"/cari/{nak_id}/ekstre"):
        resp = client.get(url)
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "120.000,00 TRY" in html
        assert "Detay / Kalemler (30)" in html
        assert f"/stok/lot/{slab_ids[0]}" in html
        assert "MLS4591-01" in html

    # 30 plakadan 2'sini sil -> konsolide fatura 120.000 -> 112.000 TRY'ye oransal düşmeli
    with Session() as s:
        del_codes, del_errs = delete_stock_lots(
            s,
            slab_ids[:2],
            "Kırık çıkan 2 plaka stoktan düşüldü",
            firma_id=cons_env["firma_id"],
        )
        assert not del_errs and len(del_codes) == 2

        s.expire_all()
        ch_after_2 = s.get(CariHareketleri, ch_id)
        assert ch_after_2 is not None and ch_after_2.aktif is True
        assert ch_after_2.alacak == Decimal("112000.00")

        bak_after_2 = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cons_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cons_env["nakliyeci_id"],
                CariFirmaBakiyeleri.para_birimi == "TRY",
            )
        )
        assert bak_after_2 is not None and bak_after_2.alacak_toplami == Decimal("112000.00")

        # Kalan 28 plakayı da sil -> konsolide fatura tamamen İPTAL ve bakiye 0,00 TRY olmalı
        del_rest, rest_errs = delete_stock_lots(
            s,
            slab_ids[2:],
            "Kalan tüm hatalı parti silindi",
            firma_id=cons_env["firma_id"],
        )
        assert not rest_errs and len(del_rest) == 28

        s.expire_all()
        ch_final = s.get(CariHareketleri, ch_id)
        assert ch_final is not None and ch_final.aktif is False and ch_final.durum == "İPTAL"
        bak_final = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == cons_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == cons_env["nakliyeci_id"],
                CariFirmaBakiyeleri.para_birimi == "TRY",
            )
        )
        assert bak_final is not None and bak_final.alacak_toplami == Decimal("0.00")


def test_bulk_structured_purchase_creates_single_cari_hareket(cons_env):
    """Toplu faturalı plaka satın alma girişi tek konsolide ALIS_FATURASI cari hareketi oluşturur."""
    Session = cons_env["session_factory"]
    with Session() as s:
        slabs, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "ALS800",
                "tas_cinsi_id": str(cons_env["tas_id"]),
                "yuzey_islemi_id": str(cons_env["yuzey_id"]),
                "depo_id": str(cons_env["depo_id"]),
                "uretici_id": str(cons_env["ocak_ted_id"]),
                "kaynak": "SATIN ALMA",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_kdv_orani": "20",
                "birim_agirlik": "2,50",
                "alis_fiyati": "50,00",  # 2 m² * 50 = 100 net + %20 KDV = 120 brüt x 5 plaka = 600 USD
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "fatura_no": "ALS-2026-800",
                "giris_tarihi": "2026-12-10",
            },
            groups=[{"boy_cm": "200", "yukseklik_cm": "100", "kalinlik_cm": "2", "adet": "5"}],
            firma_id=cons_env["firma_id"],
        )
        assert not errs and len(slabs) == 5

        ch_rows = list(
            s.scalars(
                select(CariHareketleri).where(
                    CariHareketleri.cari_id == cons_env["ocak_ted_id"],
                    CariHareketleri.aktif.is_(True),
                )
            ).all()
        )
        assert len(ch_rows) == 1
        assert ch_rows[0].alacak == Decimal("600.00")
        assert ch_rows[0].belge_no == "ALS-2026-800"
        assert "ALS800-01..05 (5 Plaka)" in ch_rows[0].aciklama


def test_legacy_fragmented_records_group_into_single_row_with_item_breakdown(cons_env):
    """Daha önce aynı evrak no ile parça parça yazılmış eski kayıtlar detay, liste ve ekstrede tek satırda gruplanır."""
    Session = cons_env["session_factory"]

    with Session() as s:
        slabs, s_errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "ESK100",
                "tas_cinsi_id": str(cons_env["tas_id"]),
                "yuzey_islemi_id": str(cons_env["yuzey_id"]),
                "depo_id": str(cons_env["depo_id"]),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "20,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-10",
            },
            groups=[{"boy_cm": "200", "yukseklik_cm": "150", "kalinlik_cm": "2", "adet": "5"}],
            firma_id=cons_env["firma_id"],
        )
        assert not s_errs and len(slabs) == 5

        # Eski sistem gibi aynı evrak no (ESKI-NKL-001) ile 5 ayrı CariHareketleri + StokMaliyetKalemleri simüle et
        for sl in slabs:
            ch = create_cari_hareket(
                s,
                firma_id=cons_env["firma_id"],
                cari_id=cons_env["nakliyeci_id"],
                tarih=date(2026, 12, 10),
                hareket_tipi="MASRAF_FATURASI",
                belge_no="ESKI-NKL-001",
                aciklama=f"{sl.display_code} - Nakliye (Ocak-Fabrika) [Ftr: ESKI-NKL-001]",
                para_birimi="TRY",
                borc=Decimal("0.00"),
                alacak=Decimal("2000.00"),
                kur_degeri=Decimal("40.0000"),
                kaynak_modul="stok_maliyet",
            )
            s.add(
                StokMaliyetKalemleri(
                    firma_id=cons_env["firma_id"],
                    stok_lot_id=sl.id,
                    maliyet_turu="NAKLIYE",
                    aciklama="Eski parçalı nakliye",
                    belge_no="ESKI-NKL-001",
                    islem_tarihi=date(2026, 12, 10),
                    tutar=Decimal("2000.00"),
                    para_birimi="TRY",
                    kur_degeri=Decimal("40.0000"),
                    usd_karsiligi=Decimal("50.00"),
                    tedarikci_cari_id=cons_env["nakliyeci_id"],
                    kdv_orani=Decimal("0.00"),
                    kdv_dahil=False,
                    net_tutar=Decimal("2000.00"),
                    kdv_tutari=Decimal("0.00"),
                    brut_tutar=Decimal("2000.00"),
                    cari_hareket_id=ch.id,
                )
            )
        s.commit()

        # DB'de gerçekten 5 ayrı CariHareketleri var
        raw_cnt = len(
            s.scalars(
                select(CariHareketleri).where(CariHareketleri.belge_no == "ESKI-NKL-001")
            ).all()
        )
        assert raw_cnt == 5

        # 1) Cari Detay: 1 satır, 10.000,00 TRY, 5 Plaka kırılımı
        nak = s.get(Cariler, cons_env["nakliyeci_id"])
        assert nak is not None
        det = get_cari_detail_context(s, nak, firma_id=cons_env["firma_id"])
        assert len(det["son_hareketler"]) == 1
        row_det = det["son_hareketler"][0]
        assert row_det["is_grouped"] is True
        assert row_det["tutar"] == Decimal("10000.00")
        assert row_det["kalem_sayisi"] == 5
        assert row_det["kalem_ozet"] == "5 Plaka"
        assert "ESK100-01..05 (5 Plaka)" in row_det["display_aciklama"]

        # 2) Genel Cari Hareketler: 1 satır, 10.000,00 TRY
        all_lst = list_all_cari_hareketleri(
            s, firma_id=cons_env["firma_id"], evrak_no="ESKI-NKL-001"
        )
        assert len(all_lst["items"]) == 1
        assert all_lst["items"][0]["alacak"] == Decimal("10000.00")
        assert all_lst["items"][0]["kalem_sayisi"] == 5

        # 3) Cari Ekstre: 1 satır, 10.000,00 TRY ve doğru yürüyen bakiye (-10.000,00)
        stmt = get_cari_statement(
            s,
            cari_id=cons_env["nakliyeci_id"],
            firma_id=cons_env["firma_id"],
            para_birimi="TRY",
        )
        assert len(stmt["entries"]) == 1
        assert stmt["entries"][0]["alacak"] == Decimal("10000.00")
        assert stmt["entries"][0]["yuruyen_bakiye"] == Decimal("-10000.00")
        assert stmt["entries"][0]["kalem_sayisi"] == 5
        assert len(stmt["entries"][0]["kalemler"]) == 5

    # HTTP kontrolü: Detay ve Ekstre ekranlarında 10.000,00 TRY + Detay / Kalemler (5)
    client = cons_env["app"].test_client()
    nak_id = cons_env["nakliyeci_id"]
    for url in (f"/cari/{nak_id}", f"/cari/{nak_id}/ekstre", "/cari/hareketler?evrak_no=ESKI-NKL-001"):
        r = client.get(url)
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        assert "10.000,00 TRY" in html
        assert "Detay / Kalemler (5)" in html
        assert "ESK100-01" in html
