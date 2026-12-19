"""İhracat Operasyon & Gümrük Evrakları, Free Time Alarmı, Dijital Arşiv, Packing List ve E-Posta testleri."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.config import Config
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    BelgeEkleri,
    Cariler,
    CariTemaslar,
    DenetimKayitlari,
    Depolar,
    DovizKurlari,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from core.smtp_guvenlik import encrypt_smtp_password
from modules.sevkiyat.models import Sevkiyatlar
from modules.sevkiyat.services import build_packing_list_data, complete_shipment, create_shipment
from modules.siparis.models import SiparisKalemleri, SiparisKalemPlakalari, Siparisler
from modules.stok.services import create_structured_stock_entry

MINIMAL_PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
MINIMAL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture()
def export_env(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path / "uploads")
    test_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("ERP_SMTP_KEY", test_key)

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
        firma.kisa_kod = "MLS"
        firma.smtp_sunucu = "smtp.mermererp.test"
        firma.smtp_port = 587
        firma.smtp_guvenlik = "tls"
        firma.smtp_kullanici = "export@mermererp.test"
        firma.smtp_parola_enc = encrypt_smtp_password("secret-pass")
        firma.gonderen_ad = "MermerERP Export"
        firma.gonderen_adres = "export@mermererp.test"
        tas.ozgul_agirlik = Decimal("2.50")

        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 17),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )
        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-EXP",
            depo_adi="İHRACAT DEPOSU",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        musteri = Cariler(
            cari_kodu="MUS-USA-01",
            unvan="HOUSTON STONE IMPORT LLC",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            eposta="ops@houstonstone.test",
            para_birimi="USD",
            aktif=True,
        )
        s.add_all([depo, musteri])
        s.flush()

        slabs, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "blok_no": "EXP-200",
                "tas_cinsi_id": str(tas.id),
                "yuzey_islemi_id": str(yuzey.id),
                "depo_id": str(depo.id),
                "kaynak": "ÜRETİM",
                "birim_agirlik": "2,50",
                "alis_fiyati": "22,00",
                "para_birimi": "USD",
                "giris_tarihi": "2026-12-17",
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

        order = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="MLS-26121701",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=musteri.id,
            siparis_tarihi=date(2026, 12, 17),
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
            tas_cinsi_id=tas.id,
            yuzey_islemi_id=yuzey.id,
            adet=2,
            miktar=Decimal("6.000"),
            birim="M2",
            birim_fiyat=Decimal("50.00"),
            satir_toplam=Decimal("300.00"),
        )
        for sl in slabs:
            sl.durum = "Rezerve"
            sl.bundle_no = "BND-01"
            kalem.plakalar.append(SiparisKalemPlakalari(stok_lot_id=sl.id, bundle_no="BND-01"))
        order.kalemler.append(kalem)
        s.add(order)
        s.flush()

        svk, s_errs = create_shipment(
            s,
            {
                "siparis_id": str(order.id),
                "sevkiyat_tarihi": "2026-12-17",
                "tasima_tipi": "KONTEYNER",
                "konteyner_no": "MSKU5551112",
                "muhur_no": "SEAL-7788",
            },
            selected_lot_ids=[slabs[0].id, slabs[1].id],
            firma_id=firma.id,
            user_id=admin.id,
        )
        assert not s_errs and svk is not None
        ok, c_errs = complete_shipment(s, svk, user_id=admin.id)
        assert ok and not c_errs
        svk_id = svk.id

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True

    yield {
        "app": app,
        "session_factory": TestSession,
        "firma_id": firma.id,
        "admin_id": admin.id,
        "musteri_id": musteri.id,
        "order_id": order.id,
        "sevkiyat_id": svk_id,
    }
    test_engine.dispose()


def test_export_operation_fields_and_free_time_3_day_warning_badge(export_env):
    client = export_env["app"].test_client()
    svk_id = export_env["sevkiyat_id"]
    Session = export_env["session_factory"]

    today = date.today()
    etd = today - timedelta(days=10)
    eta = today + timedelta(days=1)
    free_time_3 = today + timedelta(days=3)

    # 1) Sevkiyata BL, GÇB, Gemi, Liman, ETD/ETA ve 3 gün kala Free Time kaydet
    resp = client.post(
        f"/sevkiyat/{svk_id}/operasyon",
        data={
            "bl_no": "MEDU98765432",
            "gcb_no": "26350100EX009999",
            "hat_acente": "MSC MEDITERRANEAN",
            "gemi_adi": "MSC ISTANBUL",
            "sefer_no": "VY-412W",
            "yukleme_limani": "İZMİR ALİAĞA",
            "varis_limani": "HOUSTON",
            "etd_tarihi": etd.isoformat(),
            "eta_tarihi": eta.isoformat(),
            "free_time_bitis": free_time_3.isoformat(),
            "konteyner_no": "MSKU5551112",
            "muhur_no": "SEAL-7788",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    detail_html = resp.get_data(as_text=True)
    assert "MEDU98765432" in detail_html
    assert "26350100EX009999" in detail_html
    assert "Free Time Riski (3 gün kaldı)" in detail_html
    assert "fiori-status--critical" in detail_html

    # DB doğrulaması
    with Session() as s:
        svk = s.get(Sevkiyatlar, svk_id)
        assert svk is not None
        assert svk.bl_no == "MEDU98765432"
        assert svk.gcb_no == "26350100EX009999"
        assert svk.etd_tarihi == etd
        assert svk.eta_tarihi == eta
        assert svk.free_time_bitis == free_time_3
        ft = svk.get_free_time_status(today=today)
        assert ft is not None and ft["is_risk"] is True and ft["kalan_gun"] == 3

    # 2) Liste ve İhracat Operasyon ekranlarında uyarı rozeti görünmeli
    list_html = client.get("/sevkiyat/").get_data(as_text=True)
    assert "Free Time Riski (3 gün kaldı)" in list_html

    ops_html = client.get("/sevkiyat/ihracat-operasyon").get_data(as_text=True)
    assert "MEDU98765432" in ops_html
    assert "26350100EX009999" in ops_html
    assert "Free Time Riski (3 gün kaldı)" in ops_html

    # 3) SEVKİYAT Hub altında İhracat Operasyon & Evrak kartı entegre olmalı
    hub_html = client.get("/hub/sevkiyat").get_data(as_text=True)
    assert "İhracat Operasyon &amp; Evrak" in hub_html
    assert "/sevkiyat/ihracat-operasyon" in hub_html


def test_attachment_upload_download_validation_and_delete(export_env):
    client = export_env["app"].test_client()
    svk_id = export_env["sevkiyat_id"]
    Session = export_env["session_factory"]

    # 1) PDF (BL) yükle
    r_pdf = client.post(
        f"/sevkiyat/{svk_id}/evrak-yukle",
        data={
            "belge_turu": "BL",
            "aciklama": "Orijinal Konşimento",
            "dosya": (BytesIO(MINIMAL_PDF), "Orijinal_BL_Türkçe.pdf"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert r_pdf.status_code == 200
    assert "Orijinal_BL_Turkce.pdf" in r_pdf.get_data(as_text=True)

    # 2) PNG (Yükleme Fotoğrafı) yükle
    r_png = client.post(
        f"/sevkiyat/{svk_id}/evrak-yukle",
        data={
            "belge_turu": "YUKLEME_FOTO",
            "aciklama": "Konteyner kapak mühür fotoğrafı",
            "dosya": (BytesIO(MINIMAL_PNG), "muhur_foto.png"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert r_png.status_code == 200
    assert "muhur_foto.png" in r_png.get_data(as_text=True)

    # 3) Geçersiz uzantı (.exe) reddedilmeli
    r_bad = client.post(
        f"/sevkiyat/{svk_id}/evrak-yukle",
        data={
            "belge_turu": "DIGER",
            "dosya": (BytesIO(b"MZ-bad-binary"), "zararli.exe"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert r_bad.status_code == 200
    assert "Yalnızca PDF, JPG, JPEG ve PNG" in r_bad.get_data(as_text=True)

    # 4) Önizleme & İndirme doğrulaması
    with Session() as s:
        docs = list(
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "SEVKIYAT",
                    BelgeEkleri.kaynak_id == svk_id,
                )
            ).all()
        )
        assert len(docs) == 2
        pdf_doc = next(d for d in docs if d.belge_turu == "BL")
        png_doc = next(d for d in docs if d.belge_turu == "YUKLEME_FOTO")
        pdf_id, png_id = pdf_doc.id, png_doc.id

    dl_pdf = client.get(f"/sevkiyat/{svk_id}/evrak/{pdf_id}?download=1")
    assert dl_pdf.status_code == 200
    assert dl_pdf.mimetype == "application/pdf"
    assert dl_pdf.data == MINIMAL_PDF

    prev_png = client.get(f"/sevkiyat/{svk_id}/evrak/{png_id}")
    assert prev_png.status_code == 200
    assert prev_png.mimetype == "image/png"
    assert prev_png.data == MINIMAL_PNG

    # 5) Silme doğrulaması
    del_resp = client.post(f"/sevkiyat/{svk_id}/evrak/{png_id}/sil", follow_redirects=True)
    assert del_resp.status_code == 200
    assert client.get(f"/sevkiyat/{svk_id}/evrak/{png_id}").status_code == 404


def test_packing_list_render_pdf_and_email_with_attachments(export_env, monkeypatch):
    client = export_env["app"].test_client()
    svk_id = export_env["sevkiyat_id"]
    Session = export_env["session_factory"]

    # Önce bir BL PDF yükle
    client.post(
        f"/sevkiyat/{svk_id}/evrak-yukle",
        data={
            "belge_turu": "BL",
            "dosya": (BytesIO(MINIMAL_PDF), "BL_12345.pdf"),
        },
        content_type="multipart/form-data",
    )
    with Session() as s:
        belge = s.scalar(
            select(BelgeEkleri).where(
                BelgeEkleri.kaynak_tip == "SEVKIYAT",
                BelgeEkleri.kaynak_id == svk_id,
            )
        )
        assert belge is not None
        belge_id = belge.id

        # Packing list hesaplama tutarlılığı (6.000 m² -> 64.58 sq.ft, 300.00 kg -> 661.39 lbs)
        pl_data = build_packing_list_data(s, svk_id)
        assert pl_data is not None
        assert pl_data["totals"]["adet"] == 2
        assert pl_data["totals"]["m2"] == Decimal("6.000")
        assert pl_data["totals"]["sqft"] == Decimal("64.58")
        assert pl_data["totals"]["brut_kg"] == Decimal("300.00")
        assert pl_data["totals"]["brut_lbs"] == Decimal("661.39")

    # Packing List HTML (EN & TR)
    pl_en = client.get(f"/sevkiyat/{svk_id}/packing-list?lang=en")
    assert pl_en.status_code == 200
    html_en = pl_en.get_data(as_text=True)
    assert "PACKING LIST" in html_en
    assert "BND-01" in html_en
    assert "64,58" in html_en
    assert "661,39" in html_en

    pl_tr = client.get(f"/sevkiyat/{svk_id}/packing-list?lang=tr")
    assert pl_tr.status_code == 200
    assert "ÇEKİ LİSTESİ" in pl_tr.get_data(as_text=True)

    # Packing List PDF
    pl_pdf = client.get(f"/sevkiyat/{svk_id}/packing-list?format=pdf")
    assert pl_pdf.status_code == 200
    assert pl_pdf.mimetype == "application/pdf"
    assert pl_pdf.data.startswith(b"%PDF-")

    # E-Posta gönderimi (Packing List PDF + seçili BL PDF)
    captured: dict[str, object] = {}

    def _fake_send(account, *, to_addrs, subject, body_text, attachments=None, timeout=15):
        captured["to"] = to_addrs
        captured["subject"] = subject
        captured["attachments"] = attachments or []
        return True, "E-posta başarıyla gönderildi.", [], {"durum": "denenmedi", "mesaj": ""}

    monkeypatch.setattr("modules.sevkiyat.routes.send_corporate_email", _fake_send)

    mail_resp = client.post(
        f"/sevkiyat/{svk_id}/eposta",
        json={
            "alici": "ops@houstonstone.test, forwarder@ship.test",
            "konu": "Export Docs",
            "metin": "Attached please find documents.",
            "include_packing_list": True,
            "packing_list_lang": "en",
            "belge_ids": [belge_id],
        },
    )
    assert mail_resp.status_code == 200
    data = mail_resp.get_json()
    assert data["ok"] is True
    assert data["ek_sayisi"] == 2
    assert captured["to"] == ["ops@houstonstone.test", "forwarder@ship.test"]
    att_names = [a[0] for a in captured["attachments"]]
    assert any(n.startswith("Packing_List_") and n.endswith(".pdf") for n in att_names)
    assert "BL_12345.pdf" in att_names

    # CRM temas & denetim izi yazılmış olmalı
    with Session() as s:
        temas = s.scalar(select(CariTemaslar).where(CariTemaslar.cari_id == export_env["musteri_id"]))
        assert temas is not None and "2 ek" in temas.ozet
        audit = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "EPOSTA",
                DenetimKayitlari.islem_turu == "ONAY",
            )
        )
        assert audit is not None
