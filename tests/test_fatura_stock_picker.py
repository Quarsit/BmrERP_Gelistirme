"""Satış Faturası Çoklu Stok Seçici, Satır İçi Hızlı Arama ve Doğrudan Stoktan Onay Çıkışı testleri."""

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
    Cariler,
    Depolar,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from modules.fatura.models import Faturalar
from modules.fatura.services import approve_sales_invoice, cancel_sales_invoice
from modules.siparis.models import SiparisKalemleri, SiparisKalemPlakalari, Siparisler
from modules.stok.models import StokHareketleri, StokLotlari
from modules.stok.services import create_structured_stock_entry


@pytest.fixture()
def fatura_stock_env(monkeypatch):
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
        tas_bej = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "BEJ MERMER"))
        yuzey_cilali = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "CİLALI"))
        yuzey_honlu = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "HONLU"))
        assert firma and admin and tas_trv and tas_bej and yuzey_cilali and yuzey_honlu

        depo_a = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-A",
            depo_adi="MERKEZ FABRİKA",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        depo_b = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-B",
            depo_adi="LİMAN DEPO",
            depo_tipi="Liman/Serbest Bölge",
            aktif=True,
        )
        musteri_1 = Cariler(
            cari_kodu="MUS-FSP-01",
            unvan="ROMA MARBLE SRL",
            cari_tipi="MÜŞTERİ",
            ulke="İTALYA",
            para_birimi="USD",
            aktif=True,
        )
        musteri_2 = Cariler(
            cari_kodu="MUS-FSP-02",
            unvan="BERLIN STONE GMBH",
            cari_tipi="MÜŞTERİ",
            ulke="ALMANYA",
            para_birimi="EUR",
            aktif=True,
        )
        s.add_all([depo_a, depo_b, musteri_1, musteri_2])
        s.flush()

        # 1) K6490 bloğundan 3 adet TRAVERTEN CİLALI plaka (200x150 = 3,000 m² her biri), Depo A
        slabs_k6490, errs1 = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "K6490",
                "tas_cinsi_id": str(tas_trv.id),
                "yuzey_islemi_id": str(yuzey_cilali.id),
                "depo_id": str(depo_a.id),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "18,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-10",
            },
            groups=[{"boy_cm": "200", "yukseklik_cm": "150", "kalinlik_cm": "2", "adet": "3"}],
            firma_id=firma.id,
        )
        assert not errs1 and len(slabs_k6490) == 3

        # 2) B8800 bloğundan 1 adet BEJ MERMER HONLU plaka (Depo B)
        slabs_b8800, errs2 = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "B8800",
                "tas_cinsi_id": str(tas_bej.id),
                "yuzey_islemi_id": str(yuzey_honlu.id),
                "depo_id": str(depo_b.id),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,70",
                "alis_fiyati": "22,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-10",
            },
            groups=[{"boy_cm": "250", "yukseklik_cm": "160", "kalinlik_cm": "2", "adet": "1"}],
            firma_id=firma.id,
        )
        assert not errs2 and len(slabs_b8800) == 1

        # 3) MLS5000 ham BLOK (Depo A)
        blocks_mls, errs3 = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "blok_no": "MLS5000",
                "tas_cinsi_id": str(tas_trv.id),
                "depo_id": str(depo_a.id),
                "kaynak": "SATINALMA",
                "fiyatlandirma_birimi": "TON",
                "boy_cm": "250",
                "yukseklik_cm": "150",
                "en_cm": "140",
                "tonaj": "14,250",
                "alis_fiyati": "150,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-10",
            },
            firma_id=firma.id,
        )
        assert not errs3 and len(blocks_mls) == 1

        # 4) K6490-03 plakasını musteri_1 siparişine Rezerve et
        order_m1 = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="MRM-26121599",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri_1.id,
            siparis_tarihi=date(2026, 12, 12),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
            ara_toplam=Decimal("150.00"),
            genel_toplam=Decimal("150.00"),
            cari_borc_tutari=Decimal("150.00"),
        )
        kalem_m1 = SiparisKalemleri(
            sira_no=1,
            kategori="PLAKA",
            tas_cinsi_id=tas_trv.id,
            yuzey_islemi_id=yuzey_cilali.id,
            adet=1,
            miktar=Decimal("3.000"),
            birim="M2",
            birim_fiyat=Decimal("50.00"),
            satir_toplam=Decimal("150.00"),
        )
        slabs_k6490[2].durum = "Rezerve"
        kalem_m1.plakalar.append(SiparisKalemPlakalari(stok_lot_id=slabs_k6490[2].id, bundle_no="1"))
        order_m1.kalemler.append(kalem_m1)
        s.add(order_m1)
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "tas_trv_id": tas_trv.id,
            "tas_bej_id": tas_bej.id,
            "yuzey_cilali_id": yuzey_cilali.id,
            "yuzey_honlu_id": yuzey_honlu.id,
            "depo_a_id": depo_a.id,
            "depo_b_id": depo_b.id,
            "musteri_1_id": musteri_1.id,
            "musteri_2_id": musteri_2.id,
            "order_m1_id": order_m1.id,
            "k6490_ids": [sl.id for sl in slabs_k6490],
            "b8800_id": slabs_b8800[0].id,
            "block_id": blocks_mls[0].id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def test_filtered_stock_api_kategori_cins_yuzey_depo_blok_and_reserve_visibility(fatura_stock_env):
    """Filtreli stok API'si kategori, cins, yüzey, depo, blok kodu ve cari rezervasyonuna göre doğru lotları döndürür."""
    client = fatura_stock_env["app"].test_client()

    # 1) Cari seçili değilken: yalnızca 'Stokta' olan 4 lot (K6490-01, K6490-02, B8800-01, MLS5000) dönmeli; Rezerve K6490-03 dönmemeli
    r_all = client.get("/fatura/api/stok-lotlari")
    assert r_all.status_code == 200
    all_ids = {lot["id"] for lot in r_all.get_json()["lots"]}
    assert fatura_stock_env["k6490_ids"][0] in all_ids
    assert fatura_stock_env["k6490_ids"][1] in all_ids
    assert fatura_stock_env["k6490_ids"][2] not in all_ids
    assert fatura_stock_env["b8800_id"] in all_ids
    assert fatura_stock_env["block_id"] in all_ids

    # 2) Musteri 1 seçildiğinde kendi rezerve plakası (K6490-03) da görünmeli; Musteri 2 seçildiğinde görünmemeli
    r_m1 = client.get(f"/fatura/api/stok-lotlari?cari_id={fatura_stock_env['musteri_1_id']}&q=K6490")
    m1_lots = r_m1.get_json()["lots"]
    assert len(m1_lots) == 3
    assert {lot["id"] for lot in m1_lots} == set(fatura_stock_env["k6490_ids"])

    r_m2 = client.get(f"/fatura/api/stok-lotlari?cari_id={fatura_stock_env['musteri_2_id']}&q=K6490")
    m2_lots = r_m2.get_json()["lots"]
    assert len(m2_lots) == 2
    assert fatura_stock_env["k6490_ids"][2] not in {lot["id"] for lot in m2_lots}

    # 3) Kategori=BLOK filtresi
    r_blk = client.get("/fatura/api/stok-lotlari?kategori=BLOK")
    blk_lots = r_blk.get_json()["lots"]
    assert len(blk_lots) == 1
    assert blk_lots[0]["id"] == fatura_stock_env["block_id"]
    assert blk_lots[0]["birim"] == "TON"
    assert blk_lots[0]["lot_kodu"] == "MLS5000"

    # 4) Taş cinsi + Yüzey + Depo kombine filtresi (BEJ MERMER + HONLU + Depo B)
    r_combo = client.get(
        f"/fatura/api/stok-lotlari?kategori=PLAKA"
        f"&tas_cinsi_id={fatura_stock_env['tas_bej_id']}"
        f"&yuzey_islemi_id={fatura_stock_env['yuzey_honlu_id']}"
        f"&depo_id={fatura_stock_env['depo_b_id']}"
    )
    combo_lots = r_combo.get_json()["lots"]
    assert len(combo_lots) == 1
    assert combo_lots[0]["id"] == fatura_stock_env["b8800_id"]
    assert "BEJ MERMER" in combo_lots[0]["aciklama"]
    assert "HONLU" in combo_lots[0]["aciklama"]
    assert combo_lots[0]["miktar_str"] == "4,000"


def test_multilot_invoice_creation_approval_marks_shipped_and_cancel_restores(fatura_stock_env):
    """Çoklu seçilen lotların faturaya aktarımı, onayda Sevk Edildi + StokHareketi çıkışı ve iptalde iadesi."""
    client = fatura_stock_env["app"].test_client()
    Session = fatura_stock_env["session_factory"]

    # 1) Yeni fatura ekranı UI bileşenleri
    form_resp = client.get("/fatura/yeni")
    assert form_resp.status_code == 200
    form_html = form_resp.get_data(as_text=True)
    assert "+ Stoktan Seç (Çoklu)" in form_html
    assert "+ Satır Ekle" in form_html
    assert "faturaStokDatalist" in form_html
    assert "Seçilenlere Ortak Birim Fiyat Uygula" in form_html
    assert "Seçilenleri Faturaya Ekle" in form_html
    assert "faturaLiveGenelToplam" in form_html

    # 2) Çoklu seçilen 2 plaka (K6490-01 + K6490-02, her biri 3,000 m² x 55,00 USD = 165,00 USD -> toplam 330,00 USD)
    lot_1, lot_2 = fatura_stock_env["k6490_ids"][0], fatura_stock_env["k6490_ids"][1]
    post_resp = client.post(
        "/fatura/yeni",
        data={
            "fatura_tipi": "SATIS_IHRACAT",
            "cari_id": str(fatura_stock_env["musteri_1_id"]),
            "fatura_tarihi": "2026-12-15",
            "para_birimi": "USD",
            "kur": "40,0000",
            "kdv_orani": "0",
            "line_stok_lot_id[]": [str(lot_1), str(lot_2)],
            "line_stok_kodu[]": ["K6490-01", "K6490-02"],
            "line_aciklama[]": [
                "PLAKA - TRAVERTEN (CİLALI) · 200×150×2 cm",
                "PLAKA - TRAVERTEN (CİLALI) · 200×150×2 cm",
            ],
            "line_miktar[]": ["3,000", "3,000"],
            "line_birim[]": ["M2", "M2"],
            "line_birim_fiyat[]": ["55,00", "55,00"],
        },
        follow_redirects=False,
    )
    assert post_resp.status_code == 302

    with Session() as s:
        fatura = s.scalar(select(Faturalar).order_by(Faturalar.id.desc()))
        assert fatura is not None
        assert fatura.sevkiyat_id is None
        assert fatura.durum == "TASLAK"
        assert fatura.ara_toplam == Decimal("330.00")
        assert fatura.genel_toplam == Decimal("330.00")
        assert len(fatura.kalemler) == 2
        assert {k.stok_lot_id for k in fatura.kalemler} == {lot_1, lot_2}

        # Taslak aşamasında lotlar hâlâ Stokta olmalı
        assert s.get(StokLotlari, lot_1).durum == "Stokta"
        assert s.get(StokLotlari, lot_2).durum == "Stokta"
        fatura_id = fatura.id

        # 3) Faturayı onayla -> bağlı lotlar 'Sevk Edildi' ve StokHareketleri 'SATIS_FATURASI_CIKIS' yazılmalı
        ok, errs = approve_sales_invoice(s, fatura, user_id=fatura_stock_env["admin_id"])
        assert ok and not errs

        s.expire_all()
        assert s.get(StokLotlari, lot_1).durum == "Sevk Edildi"
        assert s.get(StokLotlari, lot_2).durum == "Sevk Edildi"

        exit_moves = list(
            s.scalars(
                select(StokHareketleri).where(
                    StokHareketleri.hareket_tipi == "SATIS_FATURASI_CIKIS",
                    StokHareketleri.lot_id.in_([lot_1, lot_2]),
                )
            ).all()
        )
        assert len(exit_moves) == 2

    # 4) Onaylanan plakalar artık /fatura/api/stok-lotlari listesinde görünmemeli
    r_after = client.get("/fatura/api/stok-lotlari?q=K6490")
    after_ids = {lot["id"] for lot in r_after.get_json()["lots"]}
    assert lot_1 not in after_ids
    assert lot_2 not in after_ids

    # 5) Onaylı fatura iptal edildiğinde lotlar tekrar 'Stokta' statüsüne geri dönmeli
    with Session() as s:
        fatura_reload = s.get(Faturalar, fatura_id)
        assert fatura_reload is not None
        ok_c, c_errs = cancel_sales_invoice(
            s, fatura_reload, gerekce="Müşteri siparişi erteledi, fatura iptal"
        )
        assert ok_c and not c_errs
        s.expire_all()
        assert s.get(StokLotlari, lot_1).durum == "Stokta"
        assert s.get(StokLotlari, lot_2).durum == "Stokta"


def _extract_select_html(page_html: str, select_id: str) -> str:
    marker = f'id="{select_id}"'
    start = page_html.find(marker)
    assert start != -1, f"Select #{select_id} HTML içinde bulunamadı"
    end = page_html.find("</select>", start)
    assert end != -1
    return page_html[start:end]


def test_cascading_stock_facets_exclude_zero_stock_and_narrow_downstream(fatura_stock_env):
    """Yalnızca satılabilir stoğu bulunan seçenekler adetleriyle döner; üst filtre alt filtreleri daraltır ve geçersiz seçimi sıfırlar."""
    Session = fatura_stock_env["session_factory"]
    with Session() as s:
        # Stokta hiç lotu bulunmayan taş cinsi, yüzey işlemi ve depo ekle (LİMRİ de seed'den 0 stoklu gelir)
        s.add_all(
            [
                TasCinsleri(ad="ZÜMRA MERMER", aktif=True),
                YuzeyIslemleri(ad="PATİNALI", aktif=True),
                Depolar(
                    firma_id=fatura_stock_env["firma_id"],
                    depo_kodu="DEP-BOS",
                    depo_adi="BOŞ DEPO",
                    depo_tipi="Merkez Depo",
                    aktif=True,
                ),
            ]
        )
        s.commit()

    client = fatura_stock_env["app"].test_client()

    # 1) Filtresiz açılış: sıfır stoklu kategori/taş/yüzey/depo seçeneklerde hiç olmamalı
    r0 = client.get("/fatura/api/stok-lotlari")
    assert r0.status_code == 200
    d0 = r0.get_json()
    f0 = d0["facets"]

    assert [(x["value"], x["count"]) for x in f0["kategoriler"]] == [
        ("BLOK", 1),
        ("PLAKA", 3),
    ]
    assert {(x["label"], x["count"]) for x in f0["tas_cinsleri"]} == {
        ("BEJ MERMER", 1),
        ("TRAVERTEN", 3),
    }
    assert "LİMRİ" not in {x["label"] for x in f0["tas_cinsleri"]}
    assert "ZÜMRA MERMER" not in {x["label"] for x in f0["tas_cinsleri"]}
    assert {(x["label"], x["count"]) for x in f0["yuzey_islemleri"]} == {
        ("CİLALI", 2),
        ("HONLU", 1),
    }
    assert "PATİNALI" not in {x["label"] for x in f0["yuzey_islemleri"]}
    assert {(x["label"], x["count"]) for x in f0["depolar"]} == {
        ("LİMAN DEPO", 1),
        ("MERKEZ FABRİKA", 3),
    }
    assert "BOŞ DEPO" not in {x["label"] for x in f0["depolar"]}

    # 2) Kategori=BLOK seçilince + geçersiz alt seçimler (BEJ MERMER / HONLU / LİMAN DEPO) gönderilince:
    # alt filtreler daralmalı ve geçersiz alt seçimler otomatik "" (Tümü) sıfırlanmalı
    r_blk = client.get(
        f"/fatura/api/stok-lotlari?kategori=BLOK"
        f"&tas_cinsi_id={fatura_stock_env['tas_bej_id']}"
        f"&yuzey_islemi_id={fatura_stock_env['yuzey_honlu_id']}"
        f"&depo_id={fatura_stock_env['depo_b_id']}"
    )
    d_blk = r_blk.get_json()
    assert d_blk["applied_filters"]["kategori"] == "BLOK"
    assert d_blk["applied_filters"]["tas_cinsi_id"] == ""
    assert d_blk["applied_filters"]["yuzey_islemi_id"] == ""
    assert d_blk["applied_filters"]["depo_id"] == ""
    assert [(x["label"], x["count"]) for x in d_blk["facets"]["tas_cinsleri"]] == [("TRAVERTEN", 1)]
    assert d_blk["facets"]["yuzey_islemleri"] == []
    assert [(x["label"], x["count"]) for x in d_blk["facets"]["depolar"]] == [
        ("MERKEZ FABRİKA", 1)
    ]
    assert len(d_blk["lots"]) == 1
    assert d_blk["lots"][0]["id"] == fatura_stock_env["block_id"]

    # 3) Kategori=PLAKA + Taş Cinsi=TRAVERTEN seçilince: Yüzey yalnızca CİLALI (2), Depo yalnızca MERKEZ FABRİKA (2)
    r_trv = client.get(
        f"/fatura/api/stok-lotlari?kategori=PLAKA"
        f"&tas_cinsi_id={fatura_stock_env['tas_trv_id']}"
        f"&yuzey_islemi_id={fatura_stock_env['yuzey_honlu_id']}"
        f"&depo_id={fatura_stock_env['depo_b_id']}"
    )
    d_trv = r_trv.get_json()
    assert d_trv["applied_filters"]["kategori"] == "PLAKA"
    assert d_trv["applied_filters"]["tas_cinsi_id"] == str(fatura_stock_env["tas_trv_id"])
    assert d_trv["applied_filters"]["yuzey_islemi_id"] == ""
    assert d_trv["applied_filters"]["depo_id"] == ""
    assert [(x["label"], x["count"]) for x in d_trv["facets"]["yuzey_islemleri"]] == [
        ("CİLALI", 2)
    ]
    assert [(x["label"], x["count"]) for x in d_trv["facets"]["depolar"]] == [
        ("MERKEZ FABRİKA", 2)
    ]

    # 4) Kategori=PLAKA + Yüzey=HONLU seçilince: Depo yalnızca LİMAN DEPO (1)
    r_hon = client.get(
        f"/fatura/api/stok-lotlari?kategori=PLAKA"
        f"&yuzey_islemi_id={fatura_stock_env['yuzey_honlu_id']}"
    )
    d_hon = r_hon.get_json()
    assert [(x["label"], x["count"]) for x in d_hon["facets"]["depolar"]] == [("LİMAN DEPO", 1)]

    # 5) Müşteri 1 seçiliyse kendi rezerve plakası (K6490-03) facet adetlerine dahil edilmeli
    r_m1 = client.get(f"/fatura/api/stok-lotlari?cari_id={fatura_stock_env['musteri_1_id']}")
    f_m1 = r_m1.get_json()["facets"]
    assert {(x["label"], x["count"]) for x in f_m1["kategoriler"]} == {
        ("BLOK", 1),
        ("PLAKA", 4),
    }
    assert {(x["label"], x["count"]) for x in f_m1["yuzey_islemleri"]} == {
        ("CİLALI", 3),
        ("HONLU", 1),
    }

    # 6) Fatura formu ilk render HTML'inde yalnızca stoklu seçenekler adetleriyle yer almalı
    fatura_html = client.get("/fatura/yeni").get_data(as_text=True)
    kat_sel = _extract_select_html(fatura_html, "fsp_kategori")
    tas_sel = _extract_select_html(fatura_html, "fsp_tas_cinsi")
    yuz_sel = _extract_select_html(fatura_html, "fsp_yuzey")
    dep_sel = _extract_select_html(fatura_html, "fsp_depo")

    assert "PLAKA (3)" in kat_sel and "BLOK (1)" in kat_sel and "EBATLI" not in kat_sel
    assert "TRAVERTEN (3)" in tas_sel and "BEJ MERMER (1)" in tas_sel and "LİMRİ" not in tas_sel
    assert "CİLALI (2)" in yuz_sel and "HONLU (1)" in yuz_sel and "PATİNALI" not in yuz_sel
    assert "MERKEZ FABRİKA (3)" in dep_sel and "LİMAN DEPO (1)" in dep_sel and "BOŞ DEPO" not in dep_sel

    # 7) Sipariş/Proforma plaka seçici modalında da yalnızca satılabilir plaka seçenekleri adetleriyle görünmeli
    siparis_html = client.get("/siparis/yeni").get_data(as_text=True)
    s_tas = _extract_select_html(siparis_html, "modalFilterTas")
    s_yuz = _extract_select_html(siparis_html, "modalFilterYuzey")
    s_dep = _extract_select_html(siparis_html, "modalFilterDepo")

    assert "TRAVERTEN (2)" in s_tas and "BEJ MERMER (1)" in s_tas and "LİMRİ" not in s_tas
    assert "CİLALI (2)" in s_yuz and "HONLU (1)" in s_yuz and "PATİNALI" not in s_yuz
    assert "MERKEZ FABRİKA (2)" in s_dep and "LİMAN DEPO (1)" in s_dep and "BOŞ DEPO" not in s_dep
