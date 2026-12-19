"""Belge bazlı maliyet faturası düzenleme/gerekçeli silme, Cari belge linki ve sistem geneli navigasyon testleri."""

from __future__ import annotations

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
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from modules.stok.models import StokMaliyetKalemleri
from modules.stok.services import add_quick_stock_cost_items, create_structured_stock_entry


@pytest.fixture()
def doc_nav_env(monkeypatch):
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
        tas = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        yuzey = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "CİLALI"))
        assert firma and admin and tas and yuzey

        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-NAV",
            depo_adi="MERKEZ FABRİKA",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        nak1 = Cariler(
            cari_kodu="TED-NKL-01",
            unvan="ANADOLU LOJİSTİK A.Ş.",
            cari_tipi="TEDARİKÇİ",
            para_birimi="TRY",
            aktif=True,
        )
        nak2 = Cariler(
            cari_kodu="TED-NKL-02",
            unvan="EGE NAKLİYAT LTD.",
            cari_tipi="TEDARİKÇİ",
            para_birimi="EUR",
            aktif=True,
        )
        s.add_all([depo, nak1, nak2])
        s.flush()

        # 7 adet eşit ölçülü plaka üret (7'ye bölünmede En Büyük Kalan kuruş dağıtımını sınamak için ideal)
        slabs, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "NKL700",
                "tas_cinsi_id": str(tas.id),
                "yuzey_islemi_id": str(yuzey.id),
                "depo_id": str(depo.id),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "20,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-10",
            },
            groups=[{"boy_cm": "200", "yukseklik_cm": "150", "kalinlik_cm": "2", "adet": "7"}],
            firma_id=firma.id,
        )
        assert not errs and len(slabs) == 7

        # 7 plakaya toplu nakliye faturası: 10.000,00 TRY (KDV %0, Kur 40,0000 -> 250,00 USD)
        created_costs, _, c_errs = add_quick_stock_cost_items(
            s,
            slabs,
            {
                "maliyet_turu": "NAKLIYE",
                "belge_no": "NKL261215001",
                "islem_tarihi": "2026-12-15",
                "tutar": "10000,00",
                "para_birimi": "TRY",
                "kur_degeri": "40,0000",
                "kdv_orani": "0",
                "tedarikci_cari_id": str(nak1.id),
                "aciklama": "Ocak-Fabrika Nakliye",
            },
            user_id=admin.id,
        )
        assert not c_errs and len(created_costs) == 7
        anchor_id = created_costs[0].id
        ch_id = created_costs[0].cari_hareket_id
        assert ch_id is not None

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "nak1_id": nak1.id,
            "nak2_id": nak2.id,
            "slab_ids": [sl.id for sl in slabs],
            "anchor_id": anchor_id,
            "ch_id": ch_id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def test_cost_document_edit_largest_remainder_and_reasoned_delete(doc_nav_env):
    """Belge bazlı düzenlemede En Büyük Kalan ile kuruş farkı olmadan dağıtım + cari güncelleme ve gerekçeli atomik silme."""
    client = doc_nav_env["app"].test_client()
    Session = doc_nav_env["session_factory"]
    anchor_id = doc_nav_env["anchor_id"]
    nak1_id = doc_nav_env["nak1_id"]
    nak2_id = doc_nav_env["nak2_id"]

    # 1) /stok/maliyet-dokumu alias rotası 200 OK + belge bazlı aksiyon butonları
    doc_page = client.get("/stok/maliyet-dokumu")
    assert doc_page.status_code == 200
    doc_html = doc_page.get_data(as_text=True)
    assert "NKL261215001" in doc_html
    assert "Belgeyi Düzenle" in doc_html
    assert "Gerekçeli Sil" in doc_html

    # 2) Cari Kart Detayında 'Belge kaynaklı' yerine doğrudan 'Belgeye Git / Düzenle' linki olmalı
    cari_page = client.get(f"/cari/{nak1_id}")
    assert cari_page.status_code == 200
    cari_html = cari_page.get_data(as_text=True)
    assert "Belgeye Git / Düzenle" in cari_html
    assert "/stok/maliyet-dokumu" in cari_html
    assert f"edit_doc={anchor_id}" in cari_html

    # 3) Belgeyi düzenle: Yeni Evrak No, Tarih, Tedarikçi (nak2), EUR (kur 1,1000) ve Toplam Tutar 1.000,00 EUR
    edit_resp = client.post(
        f"/stok/maliyet-dokumu/belge/{anchor_id}/duzenle",
        data={
            "belge_no": "NKL261215999",
            "islem_tarihi": "2026-12-16",
            "maliyet_turu": "NAKLIYE",
            "tedarikci_cari_id": str(nak2_id),
            "para_birimi": "EUR",
            "kur_degeri": "1,1000",
            "kdv_orani": "0",
            "tutar": "1000,00",
            "aciklama": "Revize Nakliye Faturası",
        },
        follow_redirects=False,
    )
    assert edit_resp.status_code == 302

    with Session() as s:
        items = list(
            s.scalars(
                select(StokMaliyetKalemleri)
                .where(
                    StokMaliyetKalemleri.stok_lot_id.in_(doc_nav_env["slab_ids"]),
                    StokMaliyetKalemleri.maliyet_turu == "NAKLIYE",
                )
                .order_by(StokMaliyetKalemleri.id.asc())
            ).all()
        )
        assert len(items) == 7

        # En Büyük Kalan (Largest Remainder): 1000,00 / 7 = 142,8571... -> 5 kalem 142,86 + 2 kalem 142,85 = tam 1000,00
        shares = [Decimal(it.tutar) for it in items]
        assert sum(shares, Decimal("0.00")) == Decimal("1000.00")
        assert max(shares) - min(shares) <= Decimal("0.01")
        assert shares.count(Decimal("142.86")) == 5
        assert shares.count(Decimal("142.85")) == 2

        # USD karşılığı (1000 * 1.1000 = 1100.00 USD) de kuruş farkı olmadan dağılmalı
        usd_shares = [Decimal(it.usd_karsiligi) for it in items]
        assert sum(usd_shares, Decimal("0.00")) == Decimal("1100.00")
        assert all(it.belge_no == "NKL261215999" for it in items)
        assert all(it.para_birimi == "EUR" for it in items)
        assert all(it.tedarikci_cari_id == nak2_id for it in items)

        # Bağlı CariHareketleri atomik güncellenmiş olmalı
        ch = s.get(CariHareketleri, doc_nav_env["ch_id"])
        assert ch is not None and ch.aktif is True
        assert ch.cari_id == nak2_id
        assert ch.belge_no == "NKL261215999"
        assert ch.para_birimi == "EUR"
        assert Decimal(ch.alacak) == Decimal("1000.00")

        # Eski tedarikçinin (nak1) TRY bakiyesi 0,00; yeni tedarikçinin (nak2) EUR alacağı 1.000,00 olmalı
        b_nak1 = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.cari_id == nak1_id,
                CariFirmaBakiyeleri.para_birimi == "TRY",
            )
        )
        assert b_nak1 is None or b_nak1.net_bakiye == Decimal("0.00")

        b_nak2 = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.cari_id == nak2_id,
                CariFirmaBakiyeleri.para_birimi == "EUR",
            )
        )
        assert b_nak2 is not None
        assert Decimal(b_nak2.alacak_toplami) == Decimal("1000.00")

        # Denetim kaydı yazılmış olmalı
        edit_audit = s.scalar(
            select(DenetimKayitlari)
            .where(
                DenetimKayitlari.modul == "MALIYET",
                DenetimKayitlari.islem_turu == "GUNCELLEME",
                DenetimKayitlari.belge_kodu == "NKL261215999",
            )
            .order_by(DenetimKayitlari.id.desc())
        )
        assert edit_audit is not None

    # 4) Gerekçe 5 karakterden kısaysa belge silme reddedilmeli
    short_del = client.post(
        f"/stok/maliyet-dokumu/belge/{anchor_id}/sil",
        data={"gerekce": "yok"},
        follow_redirects=False,
    )
    assert short_del.status_code == 302
    with Session() as s:
        still_there = list(
            s.scalars(
                select(StokMaliyetKalemleri).where(
                    StokMaliyetKalemleri.stok_lot_id.in_(doc_nav_env["slab_ids"]),
                    StokMaliyetKalemleri.maliyet_turu == "NAKLIYE",
                )
            ).all()
        )
        assert len(still_there) == 7

    # 5) Geçerli gerekçe ile belge silindiğinde tüm 7 maliyet kalemi + cari hareketi atomik temizlenmeli ve denetim kaydı yazılmalı
    ok_del = client.post(
        f"/stok/maliyet-dokumu/belge/{anchor_id}/sil",
        data={"gerekce": "Mükerrer nakliye faturası iptal edildi"},
        follow_redirects=False,
    )
    assert ok_del.status_code == 302
    with Session() as s:
        remaining = list(
            s.scalars(
                select(StokMaliyetKalemleri).where(
                    StokMaliyetKalemleri.stok_lot_id.in_(doc_nav_env["slab_ids"]),
                    StokMaliyetKalemleri.maliyet_turu == "NAKLIYE",
                )
            ).all()
        )
        assert remaining == []

        ch_after = s.get(CariHareketleri, doc_nav_env["ch_id"])
        assert ch_after is not None and ch_after.aktif is False

        b_nak2_after = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.cari_id == nak2_id,
                CariFirmaBakiyeleri.para_birimi == "EUR",
            )
        )
        assert b_nak2_after is None or b_nak2_after.net_bakiye == Decimal("0.00")

        del_audit = s.scalar(
            select(DenetimKayitlari)
            .where(
                DenetimKayitlari.modul == "MALIYET",
                DenetimKayitlari.islem_turu == "SILME",
                DenetimKayitlari.belge_kodu == "NKL261215999",
            )
            .order_by(DenetimKayitlari.id.desc())
        )
        assert del_audit is not None
        assert "Mükerrer nakliye faturası iptal edildi" in (del_audit.gerekce or "")


def test_global_back_button_and_module_subnav_across_all_modules(doc_nav_env):
    """Üst barda '← Geri' butonu, modül içi hızlı geçiş sekmeleri ve kısa yol URL'leri tüm ana modüllerde hatasız render edilir."""
    client = doc_nav_env["app"].test_client()

    # Kısa yol yönlendirmeleri
    assert client.get("/cari", follow_redirects=False).status_code in (301, 302, 308)
    assert client.get("/stok", follow_redirects=False).status_code in (301, 302, 308)
    r_ex = client.get("/stok/excel-import", follow_redirects=False)
    assert r_ex.status_code == 302 and "open_excel=1" in r_ex.headers["Location"]

    module_checks = [
        ("/master-data/cariler", ["Cari Kartları", "Tüm Cari Hareketler"]),
        ("/cari/hareketler", ["Cari Kartları", "Tüm Cari Hareketler"]),
        ("/stok/lotlar", ["Stok &amp; Lot Listesi", "Excel İçe Aktar", "Merkezi Maliyet Dökümü"]),
        ("/stok/maliyet-dokumu", ["Stok &amp; Lot Listesi", "Excel İçe Aktar", "Merkezi Maliyet Dökümü"]),
        ("/uretim/", ["Kesim Emirleri", "Yeni Kesim Emri"]),
        ("/uretim/yeni", ["Kesim Emirleri", "Yeni Kesim Emri"]),
        ("/siparis/", ["Proforma &amp; Siparişler", "Sevkiyat &amp; Konteyner", "Satış Faturaları"]),
        ("/sevkiyat/", ["Proforma &amp; Siparişler", "Sevkiyat &amp; Konteyner", "Satış Faturaları"]),
        ("/fatura/", ["Proforma &amp; Siparişler", "Sevkiyat &amp; Konteyner", "Satış Faturaları"]),
        ("/master-data/kasa-banka", ["Kasa &amp; Banka", "Tahsilat &amp; Ödeme", "Kârlılık Analizi"]),
        ("/finans/hareketler", ["Kasa &amp; Banka", "Tahsilat &amp; Ödeme", "Kârlılık Analizi"]),
        ("/rapor/karlilik", ["Kasa &amp; Banka", "Tahsilat &amp; Ödeme", "Kârlılık Analizi"]),
    ]

    for path, expected_tabs in module_checks:
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} başarısız: {resp.status_code}"
        html = resp.get_data(as_text=True)
        assert 'id="shellBackBtn"' in html, f"{path} sayfasında ← Geri butonu eksik"
        assert 'title="Geri Dön (Esc)"' in html, f"{path} sayfasında Geri Dön (Esc) ipucu eksik"
        assert "fiori-subnav" in html, f"{path} sayfasında modül sekme çubuğu eksik"
        assert "fiori-subnav-tab is-active active" in html, f"{path} sayfasında aktif sekme vurgusu eksik"
        for tab_label in expected_tabs:
            assert tab_label in html, f"{path} sayfasında '{tab_label}' sekmesi eksik"


def test_launchpad_displays_all_module_tiles_and_links_open_cleanly(doc_nav_env):
    """Ana sayfa (Launchpad) 6 Ana Hub kartını gösterir ve tüm Hub + alt ekran linkleri hatasız açılır."""
    client = doc_nav_env["app"].test_client()
    lp = client.get("/")
    assert lp.status_code == 200
    html = lp.get_data(as_text=True)

    hub_urls = [
        ("MUHASEBE &amp; FİNANS", "/hub/muhasebe-finans"),
        ("ÜRETİM &amp; STOK YÖNETİMİ", "/hub/uretim-stok"),
        ("PAZARLAMA &amp; SATIŞ", "/hub/pazarlama-satis"),
        ("SEVKİYAT", "/hub/sevkiyat"),
        ("YÖNETİM PANOSU", "/hub/yonetim-panosu"),
        ("ADMIN PANOSU", "/hub/admin-panosu"),
    ]
    for title, url in hub_urls:
        assert title in html, f"Launchpad'de '{title}' Hub kartı eksik"
        assert f'href="{url}"' in html, f"Launchpad'de '{url}' bağlantısı eksik"
        r_hub = client.get(url)
        assert r_hub.status_code == 200, f"Hub '{title}' ({url}) açılırken hata: {r_hub.status_code}"

    # Tüm alt ekran URL'leri hatasız açılmaya devam etmeli
    module_urls = [
        "/stok/lotlar",
        "/stok/excel-import",
        "/stok/maliyet-dokumu",
        "/stok/hareketler",
        "/stok/depolar",
        "/uretim/",
        "/uretim/yeni",
        "/siparis/",
        "/sevkiyat/",
        "/fatura/",
        "/master-data/cariler",
        "/master-data/cariler?sadece_musteri=1",
        "/pazarlama/crm",
        "/cari/hareketler",
        "/master-data/kasa-banka",
        "/finans/hareketler",
        "/rapor/karlilik",
        "/master-data/doviz-kurlari",
        "/tanimlamalar/?tab=kdv",
        "/tanimlamalar/?tab=tas-cinsleri",
        "/tanimlamalar/?tab=yuzey-islemleri",
        "/sistem/denetim-kayitlari",
        "/auth/kullanicilar",
        "/auth/firmalar",
    ]
    for url in module_urls:
        r = client.get(url, follow_redirects=True)
        assert r.status_code == 200, f"Alt ekran ({url}) açılırken hata: {r.status_code}"
