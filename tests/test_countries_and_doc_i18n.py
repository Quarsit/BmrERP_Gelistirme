"""BM 193 Ülke Referans Tablosu, Cari Ülke Dropdown ve Otomatik TR/EN Belge Dili Motoru testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import (
    Base,
    backfill_cari_ulke_kodlari,
    seed_default_company_and_admin,
    seed_default_definitions,
    seed_ulkeler,
)
from core.i18n_docs import (
    UN_COUNTRIES,
    build_doc_email_template,
    get_active_countries,
    normalize_country_iso,
    resolve_cari_doc_lang,
    resolve_doc_lang,
)
from core.models import Cariler, Firmalar, Kullanicilar, TasCinsleri, Ulkeler
from modules.fatura.models import FaturaKalemleri, Faturalar
from modules.ortaklik.models import Ortakliklar
from modules.sevkiyat.models import Sevkiyatlar
from modules.siparis.models import SiparisKalemleri, Siparisler


@pytest.fixture()
def isolated_env(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(core_db, "engine", engine)
    monkeypatch.setattr(core_db, "SessionLocal", TestingSessionLocal)

    app = create_app()
    app.config["TESTING"] = True
    Base.metadata.create_all(bind=engine)

    with TestingSessionLocal() as db:
        seed_default_definitions(session=db)
        firma_id = seed_default_company_and_admin(session=db)
        db.commit()
        admin = db.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert admin is not None

    client = app.test_client()
    assert client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"}).status_code == 302
    assert client.post("/auth/firma-sec", data={"firma_id": str(firma_id)}).status_code == 302

    yield app, client, TestingSessionLocal, firma_id

    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def test_un_countries_seed_is_193_and_idempotent(isolated_env):
    _, _, SessionLocal, _ = isolated_env
    assert len(UN_COUNTRIES) == 193

    with SessionLocal() as db:
        count1 = db.scalar(select(func.count()).select_from(Ulkeler))
        assert count1 == 193

        # Tekrar çalıştırıldığında mükerrer kayıt oluşturmamalı
        added = seed_ulkeler(session=db)
        db.commit()
        assert added == 0
        count2 = db.scalar(select(func.count()).select_from(Ulkeler))
        assert count2 == 193

        ordered = get_active_countries(db)
        assert len(ordered) == 193
        assert ordered[0].iso_kod == "TR"
        assert ordered[0].ad_tr == "Türkiye"


def test_country_normalization_and_legacy_backfill(isolated_env):
    _, _, SessionLocal, firma_id = isolated_env
    assert normalize_country_iso("TURKEY") == "TR"
    assert normalize_country_iso("TÜRKİYE") == "TR"
    assert normalize_country_iso("Türkiye") == "TR"
    assert normalize_country_iso("TR") == "TR"
    assert normalize_country_iso("USA") == "US"
    assert normalize_country_iso("ABD") == "US"
    assert normalize_country_iso("United States") == "US"
    assert normalize_country_iso("Almanya") == "DE"
    assert normalize_country_iso("BİLİNMEYEN YER") is None

    with SessionLocal() as db:
        c_tr = Cariler(
            firma_id=firma_id, cari_kodu="CRI-LEG-1", unvan="ESKİ TR", cari_tipi="MÜŞTERİ",
            ulke="TURKEY", ulke_kodu=None, para_birimi="TRY",
        )
        c_us = Cariler(
            firma_id=firma_id, cari_kodu="CRI-LEG-2", unvan="ESKİ ABD", cari_tipi="MÜŞTERİ",
            ulke="USA", ulke_kodu=None, para_birimi="USD",
        )
        c_unk = Cariler(
            firma_id=firma_id, cari_kodu="CRI-LEG-3", unvan="ESKİ BİLİNMEYEN", cari_tipi="MÜŞTERİ",
            ulke="ATLANTIS", ulke_kodu=None, para_birimi="USD",
        )
        db.add_all([c_tr, c_us, c_unk])
        db.commit()

        updated = backfill_cari_ulke_kodlari(session=db)
        db.commit()
        assert updated >= 2

        db.refresh(c_tr)
        db.refresh(c_us)
        db.refresh(c_unk)
        assert c_tr.ulke_kodu == "TR"
        assert c_us.ulke_kodu == "US"
        assert c_unk.ulke_kodu is None
        assert c_unk.ulke == "ATLANTIS"

        assert resolve_cari_doc_lang(c_tr) == "tr"
        assert resolve_cari_doc_lang(c_us) == "en"
        assert resolve_cari_doc_lang(c_unk) == "en"
        assert resolve_doc_lang(c_us, "tr") == "tr"
        assert resolve_doc_lang(c_tr, "en") == "en"


def test_cari_form_dropdown_and_country_filter(isolated_env):
    _, client, SessionLocal, _ = isolated_env

    # Yeni cari formunda ulke_kodu select dropdown ve 193 ülke olmalı
    resp = client.get("/master-data/cariler/yeni")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'id="ulke_kodu"' in html
    assert 'name="ulke_kodu"' in html
    assert "Türkiye (TR)" in html
    assert "Amerika Birleşik Devletleri (US)" in html

    # US seçili yeni cari oluştur
    post_resp = client.post(
        "/master-data/cariler/yeni",
        data={
            "cari_kodu": "CRI-US-01",
            "unvan": "AMERICAN STONE LLC",
            "cari_rolleri": ["MÜŞTERİ"],
            "para_birimi": "USD",
            "ulke_kodu": "US",
            "sehir": "MIAMI",
            "eposta": "buyer@americanstone.com",
            "aktif": "on",
        },
        follow_redirects=True,
    )
    assert post_resp.status_code == 200

    with SessionLocal() as db:
        cari = db.scalar(select(Cariler).where(Cariler.cari_kodu == "CRI-US-01"))
        assert cari is not None
        assert cari.ulke_kodu == "US"
        assert cari.ulke == "Amerika Birleşik Devletleri"
        assert resolve_cari_doc_lang(cari) == "en"

    # Ülke filtresi ile listeleme
    flt_resp = client.get("/master-data/cariler?ulke_kodu=US")
    assert flt_resp.status_code == 200
    flt_html = flt_resp.get_data(as_text=True)
    assert "AMERICAN STONE LLC" in flt_html


def test_auto_tr_en_documents_and_manual_override(isolated_env):
    _, client, SessionLocal, firma_id = isolated_env

    with SessionLocal() as db:
        firma = db.get(Firmalar, firma_id)
        assert firma is not None
        firma.vergi_dairesi = "PAMUKKALE"
        firma.vergi_no = "1234567890"

        tas = db.scalar(select(TasCinsleri).limit(1))
        assert tas is not None

        cari_us = Cariler(
            firma_id=firma_id,
            cari_kodu="CRI-US-DOC",
            unvan="GLOBAL MARBLE INC.",
            cari_tipi="MÜŞTERİ",
            ulke_kodu="US",
            ulke="Amerika Birleşik Devletleri",
            sehir="NEW YORK",
            para_birimi="USD",
            eposta="orders@globalmarble.com",
            aktif=True,
        )
        cari_tr = Cariler(
            firma_id=firma_id,
            cari_kodu="CRI-TR-DOC",
            unvan="ANADOLU MERMER A.Ş.",
            cari_tipi="MÜŞTERİ",
            ulke_kodu="TR",
            ulke="Türkiye",
            sehir="DENİZLİ",
            para_birimi="TRY",
            eposta="satis@anadolumermer.com.tr",
            aktif=True,
        )
        db.add_all([cari_us, cari_tr])
        db.flush()

        admin = db.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert admin is not None

        sip_us = Siparisler(
            firma_id=firma_id,
            olusturan_kullanici_id=admin.id,
            siparis_no="PRF-2026-0001",
            belge_tipi="PROFORMA",
            durum="ONAYLANDI",
            cari_id=cari_us.id,
            siparis_tarihi=date(2026, 12, 17),
            para_birimi="USD",
            satis_turu="IHRACAT",
            teslim_sekli="FOB",
            ara_toplam=Decimal("10000.00"),
            kdv_matrahi=Decimal("10000.00"),
            genel_toplam=Decimal("10000.00"),
            cari_borc_tutari=Decimal("10000.00"),
        )
        db.add(sip_us)
        db.flush()
        db.add(
            SiparisKalemleri(
                siparis_id=sip_us.id,
                sira_no=1,
                kategori="PLAKA",
                tas_cinsi_id=tas.id,
                miktar=Decimal("200.000"),
                birim="m2",
                birim_fiyat=Decimal("50.00"),
                satir_toplam=Decimal("10000.00"),
            )
        )

        ftr_us = Faturalar(
            firma_id=firma_id,
            fatura_no="INV-2026-0001",
            fatura_tipi="IHRACAT",
            durum="ONAYLI",
            cari_id=cari_us.id,
            siparis_id=sip_us.id,
            fatura_tarihi=date(2026, 12, 17),
            para_birimi="USD",
            kur=Decimal("38.5000"),
            ara_toplam=Decimal("10000.00"),
            kdv_orani=Decimal("0.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("10000.00"),
        )
        db.add(ftr_us)
        db.flush()
        db.add(
            FaturaKalemleri(
                fatura_id=ftr_us.id,
                sira_no=1,
                stok_kodu="BLK-01",
                aciklama="TRAVERTINE POLISHED SLABS",
                miktar=Decimal("200.000"),
                birim="m2",
                birim_fiyat=Decimal("50.00"),
                satir_tutari=Decimal("10000.00"),
            )
        )

        svk_us = Sevkiyatlar(
            firma_id=firma_id,
            sevkiyat_no="SVK-2026-0001",
            durum="SEVK_EDILDI",
            cari_id=cari_us.id,
            siparis_id=sip_us.id,
            sevkiyat_tarihi=date(2026, 12, 17),
            konteyner_no="MSCU1234567",
            muhur_no="SEAL999",
        )
        ort_us = Ortakliklar(
            firma_id=firma_id,
            ad="US JOINT VENTURE",
            ortak_cari_id=cari_us.id,
            bizim_pay=Decimal("50.00"),
            ortak_pay=Decimal("50.00"),
            doviz="USD",
            anapara_yontemi="ayri",
            durum="aktif",
            baslangic=date(2026, 1, 1),
        )
        db.add_all([svk_us, ort_us])
        db.commit()

        ids = {
            "cari_us": cari_us.id,
            "cari_tr": cari_tr.id,
            "sip_us": sip_us.id,
            "ftr_us": ftr_us.id,
            "svk_us": svk_us.id,
            "ort_us": ort_us.id,
        }

    # 1) Cari Ekstre: US -> arayüz %100 Türkçe, belge çıktısı/baskı/export otomatik EN, segmented toggle EN aktif
    r_soa_en = client.get(f"/cari/{ids['cari_us']}/ekstre")
    assert r_soa_en.status_code == 200
    soa_en_html = r_soa_en.get_data(as_text=True)
    # ERP arayüz kontrolleri her zaman Türkçe kalmalı
    assert "Cari Hesap Ekstresi" in soa_en_html
    assert "Yazdır / PDF" in soa_en_html
    assert "Excel Ekstre" in soa_en_html
    assert "PDF Ekstre" in soa_en_html
    assert "Sipariş Ekstresi" in soa_en_html
    assert "Cari Kartı" in soa_en_html
    assert "Cari Listesi" in soa_en_html
    assert "Başlangıç Tarihi" in soa_en_html
    assert "Bitiş Tarihi" in soa_en_html
    assert "Para Birimi" in soa_en_html
    assert "İşlem Türü" in soa_en_html
    assert "Cari Hareketler" in soa_en_html
    assert "Cari hareket bulunamadı" in soa_en_html
    assert "Seçilen tarih veya filtre aralığında aktif hareket bulunamadı." in soa_en_html
    # Belge Dili segmented toggle: EN aktif (mavi), TR pasif (gri)
    assert "Belge Dili:" in soa_en_html
    assert 'class="doc-lang-btn doc-lang-btn--active"' in soa_en_html
    assert 'class="doc-lang-btn doc-lang-btn--inactive"' in soa_en_html
    # Baskı/belge bloğu İngilizce
    assert "STATEMENT OF ACCOUNT (SOA)" in soa_en_html

    # Excel ve PDF export otomatik EN
    r_soa_xlsx = client.get(f"/cari/{ids['cari_us']}/ekstre/export?format=excel")
    assert r_soa_xlsx.status_code == 200 and "spreadsheetml" in r_soa_xlsx.content_type
    r_soa_pdf = client.get(f"/cari/{ids['cari_us']}/ekstre/export?format=pdf")
    assert r_soa_pdf.status_code == 200 and r_soa_pdf.data.startswith(b"%PDF-")

    # ?lang=tr -> manuel TR geçişi (baskı bloğu CARİ HESAP EKSTRESİ)
    r_soa_tr = client.get(f"/cari/{ids['cari_us']}/ekstre?lang=tr")
    assert r_soa_tr.status_code == 200
    soa_tr_html = r_soa_tr.get_data(as_text=True)
    assert "CARİ HESAP EKSTRESİ" in soa_tr_html
    assert "STATEMENT OF ACCOUNT (SOA)" not in soa_tr_html

    r_tr_auto = client.get(f"/cari/{ids['cari_tr']}/ekstre")
    assert r_tr_auto.status_code == 200
    assert "CARİ HESAP EKSTRESİ" in r_tr_auto.get_data(as_text=True)

    # 2) Proforma: US -> otomatik EN, ?lang=tr -> manuel TR
    r_prf_en = client.get(f"/siparis/{ids['sip_us']}/yazdir")
    assert r_prf_en.status_code == 200
    prf_en_html = r_prf_en.get_data(as_text=True)
    assert "PROFORMA INVOICE" in prf_en_html
    assert "Incoterms:" in prf_en_html
    assert "Tax Office / Tax ID:" in prf_en_html

    r_prf_tr = client.get(f"/siparis/{ids['sip_us']}/yazdir?lang=tr")
    assert r_prf_tr.status_code == 200
    assert "PROFORMA FATURA" in r_prf_tr.get_data(as_text=True)

    # 3) Satış Faturası: US -> otomatik EN (COMMERCIAL INVOICE), ?lang=tr -> manuel TR
    r_inv_en = client.get(f"/fatura/{ids['ftr_us']}/yazdir")
    assert r_inv_en.status_code == 200
    inv_en_html = r_inv_en.get_data(as_text=True)
    assert "COMMERCIAL INVOICE" in inv_en_html
    assert "Container / Seal No:" in inv_en_html
    assert "HS Code:" in inv_en_html

    r_inv_tr = client.get(f"/fatura/{ids['ftr_us']}/yazdir?lang=tr")
    assert r_inv_tr.status_code == 200
    assert "SATIŞ FATURASI" in r_inv_tr.get_data(as_text=True)

    # 4) Packing List: US -> otomatik EN, ?lang=tr -> manuel TR
    r_pl_en = client.get(f"/sevkiyat/{ids['svk_us']}/packing-list")
    assert r_pl_en.status_code == 200
    assert "PACKING LIST" in r_pl_en.get_data(as_text=True)

    r_pl_tr = client.get(f"/sevkiyat/{ids['svk_us']}/packing-list?lang=tr")
    assert r_pl_tr.status_code == 200
    assert "ÇEKİ LİSTESİ" in r_pl_tr.get_data(as_text=True)

    # 5) Sipariş Ekstresi & Ortaklık Ekstresi: US -> otomatik EN, ?lang=tr -> manuel TR
    r_ord_en = client.get(f"/cari/{ids['cari_us']}/siparis-ekstresi")
    assert r_ord_en.status_code == 200
    assert "ORDER STATEMENT" in r_ord_en.get_data(as_text=True)

    r_ord_tr = client.get(f"/cari/{ids['cari_us']}/siparis-ekstresi?lang=tr")
    assert r_ord_tr.status_code == 200
    assert "Sipariş Ekstresi" in r_ord_tr.get_data(as_text=True)

    r_ort_en = client.get(f"/ortaklik/{ids['ort_us']}/ekstre")
    assert r_ort_en.status_code == 200
    assert "PARTNERSHIP STATEMENT" in r_ort_en.get_data(as_text=True)

    r_ort_tr = client.get(f"/ortaklik/{ids['ort_us']}/ekstre?lang=tr")
    assert r_ort_tr.status_code == 200
    assert "Ortaklık Hesap Ekstresi" in r_ort_tr.get_data(as_text=True)

    # 6) E-Posta şablonları: US -> EN, TR -> TR
    with SessionLocal() as db:
        c_us = db.get(Cariler, ids["cari_us"])
        c_tr = db.get(Cariler, ids["cari_tr"])
        mail_en = build_doc_email_template("fatura", cari=c_us, doc_no="INV-2026-0001")
        mail_tr = build_doc_email_template("fatura", cari=c_tr, doc_no="FAT-2026-0001")
        assert mail_en["lang"] == "en"
        assert "Commercial Invoice" in mail_en["subject"]
        assert "Dear" in mail_en["body"]
        assert mail_tr["lang"] == "tr"
        assert "Satış Faturası" in mail_tr["subject"]
        assert "Sayın" in mail_tr["body"]

    # 7) 3 Adımlı Cari Ekstre: Cari Kartında Ekstre Seçenekleri modalı
    r_det = client.get(f"/cari/{ids['cari_us']}")
    assert r_det.status_code == 200
    det_html = r_det.get_data(as_text=True)
    assert "Ekstre Yazdır" in det_html
    assert "Ekstre Seçenekleri" in det_html
    assert "Belge Dili:" in det_html
    assert "Bu ay" in det_html
    assert "Geçen ay" in det_html
    assert "Bu yıl" in det_html
    assert "Tümü" in det_html
    assert "Tümünü seç" in det_html
    assert "Seçili döviz dışındaki hareketler işlem günü kuruyla çevrilir." in det_html
    assert "Vazgeç" in det_html
    assert "Excel indir" in det_html
    assert "Ekstreyi Aç" in det_html

    # 8) Temiz A4 Yatay (Landscape) Ekstre sayfası (/cari/<id>/ekstre/yazdir): ERP menüsü yok, US -> otomatik EN, sağ alt yüzen buton var
    r_print_en = client.get(f"/cari/{ids['cari_us']}/ekstre/yazdir")
    assert r_print_en.status_code == 200
    p_en = r_print_en.get_data(as_text=True)
    assert "fiori-shellbar" not in p_en
    assert "fiori-breadcrumb" not in p_en
    assert "size: A4 landscape" in p_en
    assert "portrait" not in p_en
    assert "STATEMENT OF ACCOUNT (SOA)" in p_en
    assert "CURRENT BALANCE" in p_en
    assert "floating-print-btn" in p_en
    assert "Sayfayı Yazdır / PDF Olarak Kaydet" in p_en

    r_print_pdf = client.get(f"/cari/{ids['cari_us']}/ekstre/yazdir?format=pdf")
    assert r_print_pdf.status_code == 200 and r_print_pdf.data.startswith(b"%PDF-")

    r_print_tr = client.get(f"/cari/{ids['cari_us']}/ekstre/yazdir?lang=tr")
    assert r_print_tr.status_code == 200
    p_tr = r_print_tr.get_data(as_text=True)
    assert "fiori-shellbar" not in p_tr
    assert "size: A4 landscape" in p_tr
    assert "portrait" not in p_tr
    assert "Cari Ekstre" in p_tr
    assert "GÜNCEL BAKİYE" in p_tr
    assert "Müşteri Onayı / Kaşe &amp; İmza" in p_tr

