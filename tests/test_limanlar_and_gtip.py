"""Merkezi Limanlar (POL/POD) ve GTİP / HS Kodları entegrasyon testleri."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions, seed_ulkeler
from core.models import ONERILEN_GTIP_KODLARI, Cariler, Firmalar, GtipKodu, Liman
from core.params import list_active_limanlar, save_liman_record


@pytest.fixture()
def params_env(monkeypatch, tmp_path):
    db_file = tmp_path / "test_liman_gtip.sqlite3"
    engine = create_engine(f"sqlite:///{db_file}", future=True)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    import core.database as db_mod
    import modules.fatura.models  # noqa: F401
    import modules.sevkiyat.models  # noqa: F401
    import modules.siparis.models  # noqa: F401
    import modules.stok.models  # noqa: F401

    monkeypatch.setattr(db_mod, "engine", engine)
    monkeypatch.setattr(db_mod, "SessionLocal", TestSession)
    Base.metadata.create_all(bind=engine)

    with TestSession() as s:
        seed_default_company_and_admin(session=s)
        seed_default_definitions(session=s)
        seed_ulkeler(session=s)
        firma = s.scalar(select(Firmalar).order_by(Firmalar.id.asc()))
        assert firma is not None
        firma_id = firma.id
        musteri = Cariler(
            firma_id=firma_id,
            cari_kodu="CRI-EXP-01",
            unvan="GLOBAL STONE IMPORTS LLC",
            cari_tipi="Müşteri",
            ulke_kodu="US",
            ulke="Amerika Birleşik Devletleri",
            para_birimi="USD",
            aktif=True,
        )
        s.add(musteri)
        s.commit()
        musteri_id = musteri.id

    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})

    yield {
        "app": app,
        "client": client,
        "Session": TestSession,
        "firma_id": firma_id,
        "musteri_id": musteri_id,
    }
    engine.dispose()


def test_liman_validation_pol_pod_filtering_and_api(params_env) -> None:
    client = params_env["client"]
    Session = params_env["Session"]

    # 1) En az bir POL/POD kutucuğu zorunlu olmalı (servis & API)
    with Session() as s:
        rec, errs = save_liman_record(s, {"ad": "Boş Liman", "ulke": "Türkiye"})
        assert rec is None
        assert any("En az bir liman türü" in e for e in errs)

    bad_api = client.post(
        "/api/limanlar",
        json={"ad": "Eksik Liman", "ulke": "Türkiye", "yukleme_limani": False, "bosaltma_limani": False},
    )
    assert bad_api.status_code == 400
    assert bad_api.get_json()["ok"] is False

    # 2) POST /api/limanlar ile POL, POD ve çift yönlü liman ekleme
    r_pol = client.post(
        "/api/limanlar",
        json={
            "ad": "İzmir Alsancak Port",
            "ulke": "Türkiye",
            "yukleme_limani": True,
            "bosaltma_limani": False,
        },
    )
    assert r_pol.status_code == 201
    pol_data = r_pol.get_json()["liman"]
    assert pol_data["display_label"] == "İzmir Alsancak Port (Türkiye)"

    r_pod = client.post(
        "/api/limanlar",
        json={
            "ad": "Houston Port",
            "ulke": "Amerika Birleşik Devletleri",
            "yukleme_limani": False,
            "bosaltma_limani": True,
        },
    )
    assert r_pod.status_code == 201
    pod_data = r_pod.get_json()["liman"]
    assert pod_data["display_label"] == "Houston Port (Amerika Birleşik Devletleri)"

    r_both = client.post(
        "/api/limanlar",
        json={
            "ad": "Ambarlı Port",
            "ulke": "Türkiye",
            "yukleme_limani": True,
            "bosaltma_limani": True,
        },
    )
    assert r_both.status_code == 201

    # 3) Türe göre filtreleme (POL vs POD)
    with Session() as s:
        pol_list = [p.display_label for p in list_active_limanlar(s, yukleme_only=True)]
        pod_list = [p.display_label for p in list_active_limanlar(s, bosaltma_only=True)]
        assert "İzmir Alsancak Port (Türkiye)" in pol_list
        assert "Ambarlı Port (Türkiye)" in pol_list
        assert "Houston Port (Amerika Birleşik Devletleri)" not in pol_list

        assert "Houston Port (Amerika Birleşik Devletleri)" in pod_list
        assert "Ambarlı Port (Türkiye)" in pod_list
        assert "İzmir Alsancak Port (Türkiye)" not in pod_list

    # 4) GET /api/limanlar?tur=pol|pod kontrolü
    api_pol = client.get("/api/limanlar?tur=pol").get_json()
    api_pod = client.get("/api/limanlar?tur=pod").get_json()
    assert {x["ad"] for x in api_pol["limanlar"]} == {"İzmir Alsancak Port", "Ambarlı Port"}
    assert {x["ad"] for x in api_pod["limanlar"]} == {"Houston Port", "Ambarlı Port"}

    # 5) Pasif yapılan liman aktif listelerden düşmeli
    toggle_resp = client.post(
        f"/tanimlamalar/limanlar/{pol_data['id']}/durum", follow_redirects=True
    )
    assert toggle_resp.status_code == 200
    with Session() as s:
        pol_after = [p.ad for p in list_active_limanlar(s, yukleme_only=True)]
        assert "İzmir Alsancak Port" not in pol_after
        assert "Ambarlı Port" in pol_after


def test_gtip_recommended_seed_forms_and_print_templates(params_env) -> None:
    client = params_env["client"]
    Session = params_env["Session"]

    # 1) Hub ve Tanımlamalar sekmeleri görünmeli
    yonetim_resp = client.get("/hub/yonetim-panosu")
    assert yonetim_resp.status_code == 200
    assert "Limanlar" in yonetim_resp.text
    assert "GTİP / HS Kodları" in yonetim_resp.text

    # 2) Önerilen 5 GTİP değerini ekle (idempotent)
    r1 = client.post("/tanimlamalar/gtip-kodlari/onerilen-ekle", follow_redirects=True)
    assert r1.status_code == 200
    assert "5 adet önerilen GTİP / HS kodu" in r1.text

    r2 = client.post("/tanimlamalar/gtip-kodlari/onerilen-ekle", follow_redirects=True)
    assert r2.status_code == 200
    assert "tamamı zaten kayıtlı" in r2.text

    with Session() as s:
        codes = {g.kod: g.aciklama for g in s.scalars(select(GtipKodu)).all()}
        for kod, aciklama in ONERILEN_GTIP_KODLARI:
            assert codes[kod] == aciklama

        # Liman ve bir taş cinsi id alalım
        from core.models import TasCinsleri

        tas = s.scalar(select(TasCinsleri).order_by(TasCinsleri.id.asc()))
        assert tas is not None
        tas_id = tas.id
        s.add(
            Liman(
                ad="İzmir Alsancak Port",
                ulke="Türkiye",
                yukleme_limani=True,
                bosaltma_limani=False,
                aktif=True,
            )
        )
        s.add(
            Liman(
                ad="Houston Port",
                ulke="Amerika Birleşik Devletleri",
                yukleme_limani=False,
                bosaltma_limani=True,
                aktif=True,
            )
        )
        s.commit()

    # 3) Formlarda POL/POD dropdown + "+ Yeni Liman Ekle" + GTİP seçicisi + modal varsayılan gizli
    for url in ("/siparis/yeni", "/sevkiyat/yeni", "/fatura/yeni"):
        resp = client.get(url)
        assert resp.status_code == 200
        assert "İzmir Alsancak Port (Türkiye)" in resp.text
        assert "Houston Port (Amerika Birleşik Devletleri)" in resp.text
        assert "+ Yeni Liman Ekle" in resp.text
        assert "6802.21 — İşlenmiş mermer, traverten" in resp.text
        assert 'id="quickLimanModal"' in resp.text
        assert 'hidden style="display:none;"' in resp.text

    # 4) Proforma oluştur -> TR ve EN yazdırma çıktısında GTİP / HS Code görünmeli
    from modules.siparis.models import Siparisler

    post_sip = client.post(
        "/siparis/yeni",
        data={
            "belge_tipi": "PROFORMA",
            "durum": "TASLAK",
            "cari_id": str(params_env["musteri_id"]),
            "siparis_tarihi": "2026-12-18",
            "para_birimi": "USD",
            "tcmb_kuru": "35,0000",
            "satis_turu": "IHRACAT",
            "teslim_sekli": "FOB",
            "odeme_sekli": "CAD - VESAİK MUKABİLİ",
            "yukleme_limani": "İzmir Alsancak Port (Türkiye)",
            "varis_limani": "Houston Port (Amerika Birleşik Devletleri)",
            "gtip_kodu": "6802.21",
            "item_kategori[]": ["PLAKA"],
            "item_tas_cinsi_id[]": [str(tas_id)],
            "item_yuzey_islemi_id[]": [""],
            "item_boy_cm[]": ["200"],
            "item_yukseklik_cm[]": ["100"],
            "item_kalinlik_genislik_cm[]": ["2"],
            "item_adet[]": ["10"],
            "item_birim[]": ["M2"],
            "item_miktar[]": ["20,000"],
            "item_birim_fiyat[]": ["45,00"],
        },
        follow_redirects=True,
    )
    assert post_sip.status_code == 200

    with Session() as s:
        sip = s.scalar(select(Siparisler).order_by(Siparisler.id.desc()))
        assert sip is not None
        assert sip.yukleme_limani == "İzmir Alsancak Port (Türkiye)"
        assert sip.varis_limani == "Houston Port (Amerika Birleşik Devletleri)"
        assert sip.gtip_kodu == "6802.21"
        sip_id = sip.id

    pr_tr = client.get(f"/siparis/{sip_id}/yazdir?lang=tr")
    assert pr_tr.status_code == 200
    assert "GTİP:</strong> 6802.21" in pr_tr.text

    pr_en = client.get(f"/siparis/{sip_id}/yazdir?lang=en")
    assert pr_en.status_code == 200
    assert "HS Code:</strong> 6802.21" in pr_en.text

    pl_en = client.get(f"/siparis/{sip_id}/packing-list?lang=en")
    assert pl_en.status_code == 200
    assert "HS Code:</strong> 6802.21" in pl_en.text
