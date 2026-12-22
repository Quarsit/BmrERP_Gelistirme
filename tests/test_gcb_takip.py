"""GÇB (Gümrük Çıkış Beyannamesi) Takip Modülü, İhracat Kur Kilidi, Firma İzolasyonu ve KDV İade testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.config import Config
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.kdv import calculate_monthly_kdv_summary
from core.models import (
    BelgeEkleri,
    Cariler,
    DovizKurlari,
    Firmalar,
    KullaniciFirmaYetkileri,
    Kullanicilar,
    build_default_permissions,
)
from modules.fatura.services import approve_sales_invoice, create_sales_invoice
from modules.gcb.services import (
    close_gcb_kaydi,
    get_gcb_detail,
    link_invoice_to_gcb,
    save_gcb_kaydi,
)

MINIMAL_PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
LINES = [{"aciklama": "HONLU TRAVERTEN PLAKA 2CM", "miktar": "100,000", "birim": "M2", "birim_fiyat": "50,00"}]


@pytest.fixture()
def gcb_env(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path / "uploads")
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(core_db, "engine", engine)
    monkeypatch.setattr(core_db, "SessionLocal", Session)

    with Session() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)

        firma1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        firma2 = Firmalar(kod="FRM-002", kisa_kod="DGR", unvan="DİĞER MERMER A.Ş.", aktif=True)
        s.add(firma2)
        s.flush()

        izleyici = Kullanicilar(
            kullanici_adi="IZLEYICI_GCB",
            ad_soyad="Salt Okunur İzleyici",
            eposta="izleyici@mermererp.local",
            sifre_hash="",
            sistem_yoneticisi=False,
            aktif=True,
        )
        izleyici.set_password("GucluSifre!2026")
        s.add(izleyici)
        s.flush()

        yetki = KullaniciFirmaYetkileri(
            kullanici_id=izleyici.id,
            firma_id=firma1.id,
            rol_adi="İZLEYİCİ",
        )
        yetki.set_yetkiler(build_default_permissions("İZLEYİCİ"))
        s.add(yetki)

        s.add_all(
            [
                # Fatura kesim günü kuru: Alış = 39.8000, Satış = 40.0000
                DovizKurlari(
                    tarih=date(2026, 12, 10),
                    usd_alis=Decimal("39.8000"),
                    usd_satis=Decimal("40.0000"),
                    eur_alis=Decimal("43.5000"),
                    eur_satis=Decimal("43.7500"),
                ),
                # GÇB fiili ihraç (kapanış) günü kuru: Alış = 40.5000, Satış = 40.7000
                DovizKurlari(
                    tarih=date(2026, 12, 18),
                    usd_alis=Decimal("40.5000"),
                    usd_satis=Decimal("40.7000"),
                    eur_alis=Decimal("44.2000"),
                    eur_satis=Decimal("44.4500"),
                ),
            ]
        )

        cari1 = Cariler(
            firma_id=firma1.id,
            cari_kodu="MUS-GCB-01",
            unvan="HOUSTON NATURAL STONE INC.",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            para_birimi="USD",
            aktif=True,
        )
        cari_yurtici = Cariler(
            firma_id=firma1.id,
            cari_kodu="MUS-GCB-TR",
            unvan="EGE DIŞ TİCARET İHRACATÇI A.Ş.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            para_birimi="USD",
            aktif=True,
        )
        cari2 = Cariler(
            firma_id=firma2.id,
            cari_kodu="MUS-GCB-02",
            unvan="OTHER COMPANY BUYER LTD.",
            cari_tipi="MÜŞTERİ",
            ulke="ALMANYA",
            para_birimi="EUR",
            aktif=True,
        )
        s.add_all([cari1, cari_yurtici, cari2])
        s.commit()

        ids = {
            "firma1_id": firma1.id,
            "firma2_id": firma2.id,
            "cari1_id": cari1.id,
            "cari_tr_id": cari_yurtici.id,
            "cari2_id": cari2.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, Session, ids
    engine.dispose()


def _login(client, username: str, password: str, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": username, "sifre": password})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


def test_gcb_closing_freezes_tcmb_alis_rate_and_rejects_missing_rate(gcb_env):
    _, Session, ids = gcb_env
    with Session() as s:
        # 1) Tescil aşamasında kapanış tarihi yok -> kapanis_kuru None
        gcb, errs = save_gcb_kaydi(
            s,
            {
                "gcb_no": "26350100ex001001",
                "tescil_tarihi": "2026-12-10",
                "gumruk_idaresi": "İzmir Aliağa Gümrük Müd.",
                "gtip_ozet": "6802.21 — İşlenmiş Traverten",
                "teslim_sekli": "FOB",
                "doviz": "USD",
                "toplam_tutar": "5.000,00",
                "durum": "TESCIL_EDILDI",
            },
            firma_id=ids["firma1_id"],
        )
        assert not errs and gcb is not None
        assert gcb.gcb_no == "26350100EX001001"
        assert gcb.kapanis_kuru is None
        assert gcb.durum == "TESCIL_EDILDI"

        # Aynı firmada mükerrer GÇB numarası reddedilir, başka firmada aynı numara açılabilir
        dup, dup_errs = save_gcb_kaydi(
            s,
            {"gcb_no": "26350100EX001001", "doviz": "USD", "durum": "TASLAK"},
            firma_id=ids["firma1_id"],
        )
        assert dup is None and any("zaten kayıtlı" in e for e in dup_errs)

        other_co, other_errs = save_gcb_kaydi(
            s,
            {"gcb_no": "26350100EX001001", "doviz": "EUR", "durum": "TASLAK"},
            firma_id=ids["firma2_id"],
        )
        assert not other_errs and other_co is not None

        # 2) Kuru bulunmayan bir tarihte (2026-06-01) kapatma denemesi hata verir, asla 1.0 yazmaz!
        failed_close, close_errs = close_gcb_kaydi(s, gcb, fiili_ihrac_tarihi="2026-06-01")
        assert failed_close is None
        assert any("TCMB kuru bulunamadı" in e for e in close_errs)
        s.refresh(gcb)
        assert gcb.durum == "TESCIL_EDILDI" and gcb.kapanis_kuru is None

        # 3) Tescil tarihinden önce fiili ihraç tarihi girilemez
        bad_order, order_errs = close_gcb_kaydi(s, gcb, fiili_ihrac_tarihi="2026-12-09")
        assert bad_order is None and any("tescil tarihinden önce" in e for e in order_errs)

        # 4) Geçerli fiili ihraç tarihi (2026-12-18) girilince TCMB Döviz Alış (40.5000) dondurulur (Satış 40.7000 değil!)
        closed, ok_errs = close_gcb_kaydi(
            s, gcb, fiili_ihrac_tarihi="2026-12-18", notlar="VEDOP İntaç Onaylandı"
        )
        assert not ok_errs and closed is not None
        assert closed.durum == "KAPANDI"
        assert closed.fiili_ihrac_tarihi == date(2026, 12, 18)
        assert closed.kapanis_kuru == Decimal("40.5000")
        assert closed.tl_tutari == Decimal("202500.00")

        # 5) Sonradan DovizKurlari tablosu değişse bile sadece not güncellendiğinde donmuş kapanis_kuru bozulmaz
        kur_row = s.scalar(select(DovizKurlari).where(DovizKurlari.tarih == date(2026, 12, 18)))
        kur_row.usd_alis = Decimal("49.9999")
        s.commit()

        still_frozen, edit_errs = save_gcb_kaydi(
            s,
            {
                "gcb_no": closed.gcb_no,
                "tescil_tarihi": "2026-12-10",
                "fiili_ihrac_tarihi": "2026-12-18",
                "doviz": "USD",
                "toplam_tutar": "5.000,00",
                "durum": "KAPANDI",
                "notlar": "Sadece açıklama güncellendi",
            },
            gcb=closed,
        )
        assert not edit_errs and still_frozen is not None
        assert still_frozen.kapanis_kuru == Decimal("40.5000")


def test_multiple_invoices_on_gcb_and_informational_kur_farki_without_mutating_invoice(gcb_env):
    app, Session, ids = gcb_env
    with Session() as s:
        # 10.12.2026'da henüz GÇB kapanmadan kesilen 2 ihracat faturası (5.000 USD + 3.000 USD @ 39.8000 TCMB Alış)
        gcb, _ = save_gcb_kaydi(
            s,
            {
                "gcb_no": "26350100EX002002",
                "tescil_tarihi": "2026-12-10",
                "doviz": "USD",
                "toplam_tutar": "8.000,00",
                "durum": "TESCIL_EDILDI",
            },
            firma_id=ids["firma1_id"],
        )
        ftr1, e1 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari1_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "USD",
                "gcb_id": str(gcb.id),
                "fatura_no": "EXP-GCB-01",
            },
            lines=LINES,  # 100 * 50 = 5.000,00 USD
            firma_id=ids["firma1_id"],
        )
        ftr2, e2 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari1_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "USD",
                "gcb_id": str(gcb.id),
                "fatura_no": "EXP-GCB-02",
            },
            lines=[{"aciklama": "TRAVERTEN EBATLI", "miktar": "60,000", "birim": "M2", "birim_fiyat": "50,00"}],  # 3.000 USD
            firma_id=ids["firma1_id"],
        )
        assert not e1 and not e2 and ftr1 is not None and ftr2 is not None
        assert ftr1.kur == Decimal("39.8000") and ftr2.kur == Decimal("39.8000")
        ok1, _ = approve_sales_invoice(s, ftr1)
        ok2, _ = approve_sales_invoice(s, ftr2)
        assert ok1 and ok2

        # 18.12.2026'da GÇB kapandı -> kapanis_kuru = 40.5000
        closed, c_errs = close_gcb_kaydi(s, gcb, fiili_ihrac_tarihi="2026-12-18")
        assert not c_errs and closed is not None
        assert closed.kapanis_kuru == Decimal("40.5000")

        # Mevcut onaylı faturaların geçmiş kesim kuru (39.8000) sessizce DEĞİŞMEMİŞ olmalı!
        s.refresh(ftr1)
        s.refresh(ftr2)
        assert ftr1.kur == Decimal("39.8000")
        assert ftr2.kur == Decimal("39.8000")

        # Detay servisinde 8.000 USD * (40.5000 - 39.8000) = +5.600,00 TRY bilgi amaçlı kur farkı hesaplanmalı
        detail = get_gcb_detail(s, gcb.id)
        assert detail is not None
        assert len(detail["bagli_faturalar"]) == 2
        assert detail["fatura_ozet"]["toplam_kesim_tl"] == Decimal("318400.00")
        assert detail["fatura_ozet"]["toplam_kapanis_tl"] == Decimal("324000.00")
        assert detail["fatura_ozet"]["toplam_kur_farki_tl"] == Decimal("5600.00")
        gcb_id, ftr1_id = gcb.id, ftr1.id

    client = app.test_client()
    _login(client, "ADMIN", "123456", ids["firma1_id"])

    gcb_html = client.get(f"/gcb/{gcb_id}").get_data(as_text=True)
    assert "26350100EX002002" in gcb_html
    assert "EXP-GCB-01" in gcb_html and "EXP-GCB-02" in gcb_html
    assert "+5.600,00 TRY" in gcb_html

    ftr_html = client.get(f"/fatura/{ftr1_id}").get_data(as_text=True)
    assert "26350100EX002002" in ftr_html
    assert "+3.500,00 TRY" in ftr_html  # 5.000 USD * 0,70 = +3.500,00 TRY


def test_gcb_company_isolation_rbac_csrf_and_attachments(gcb_env):
    app, Session, ids = gcb_env
    with Session() as s:
        gcb_f1, _ = save_gcb_kaydi(
            s,
            {"gcb_no": "GCB-FIRMA-1", "tescil_tarihi": "2026-12-10", "doviz": "USD"},
            firma_id=ids["firma1_id"],
        )
        gcb_f2, _ = save_gcb_kaydi(
            s,
            {"gcb_no": "GCB-FIRMA-2", "tescil_tarihi": "2026-12-10", "doviz": "EUR"},
            firma_id=ids["firma2_id"],
        )
        ftr_f2, _ = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari2_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "EUR",
                "fatura_no": "FTR-FIRMA-2",
            },
            lines=LINES,
            firma_id=ids["firma2_id"],
        )
        assert gcb_f1 and gcb_f2 and ftr_f2

        # 1) Firma 1 faturasına Firma 2'nin GÇB'si bağlanamaz!
        bad_ftr, bad_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari1_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "USD",
                "gcb_id": str(gcb_f2.id),
                "fatura_no": "FTR-CROSS-FAIL",
            },
            lines=LINES,
            firma_id=ids["firma1_id"],
        )
        assert bad_ftr is None
        assert any("aktif firmaya ait değil" in e for e in bad_errs)

        # 2) Firma 1'in GÇB'sine Firma 2'nin faturası bağlanamaz!
        ok_link, link_errs = link_invoice_to_gcb(s, gcb_f1, ftr_f2.id)
        assert not ok_link and any("aktif firmaya ait değil" in e for e in link_errs)

        gcb_f1_id, gcb_f2_id = gcb_f1.id, gcb_f2.id

    # 3) Anonim erişim reddedilir
    anon = app.test_client()
    assert anon.get("/gcb/").status_code in (302, 401, 403)

    # 4) Salt-okunur İZLEYİCİ listeyi okuyabilir (200), ancak yazma/kapatma yapamaz (403)
    ro_client = app.test_client()
    _login(ro_client, "IZLEYICI_GCB", "GucluSifre!2026", ids["firma1_id"])
    assert ro_client.get("/gcb/").status_code == 200
    assert ro_client.get(f"/gcb/{gcb_f1_id}").status_code == 200
    assert ro_client.post("/gcb/yeni", data={"gcb_no": "YETKISIZ"}).status_code == 403
    assert ro_client.post(f"/gcb/{gcb_f1_id}/kapat", data={"fiili_ihrac_tarihi": "2026-12-18"}).status_code == 403

    # 5) Admin Firma 1 oturumunda Firma 2'nin GÇB kaydına erişemez (404)
    client = app.test_client()
    _login(client, "ADMIN", "123456", ids["firma1_id"])
    assert client.get(f"/gcb/{gcb_f2_id}").status_code == 404
    assert client.post(f"/gcb/{gcb_f2_id}/kapat", data={"fiili_ihrac_tarihi": "2026-12-18"}).status_code == 404

    # 6) Dijital Evrak (PDF) yükleme & indirme
    up_resp = client.post(
        f"/gcb/{gcb_f1_id}/evrak-yukle",
        data={
            "belge_turu": "GUMRUK_GCB",
            "aciklama": "Tescilli GÇB Nüshası",
            "dosya": (BytesIO(MINIMAL_PDF), "GCB_Beyanname.pdf"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert up_resp.status_code == 200 and "GCB_Beyanname.pdf" in up_resp.text
    with Session() as s:
        doc = s.scalar(
            select(BelgeEkleri).where(
                BelgeEkleri.kaynak_tip == "GCB",
                BelgeEkleri.kaynak_id == gcb_f1_id,
            )
        )
        assert doc is not None
        doc_id = doc.id
    dl = client.get(f"/gcb/{gcb_f1_id}/evrak/{doc_id}?download=1")
    assert dl.status_code == 200 and dl.data == MINIMAL_PDF

    # 7) CSRF koruması açıkken belirteçsiz POST 403 döner
    app.config["CSRF_ENABLED"] = True
    assert client.post("/gcb/yeni", data={"gcb_no": "CSRF-TEST"}).status_code == 403
    assert client.post(f"/gcb/{gcb_f1_id}/kapat", data={"fiili_ihrac_tarihi": "2026-12-18"}).status_code == 403
    app.config["CSRF_ENABLED"] = False


def test_kdv_iade_summary_export_and_ihrac_kayitli_remaining_days(gcb_env):
    app, Session, ids = gcb_env
    with Session() as s:
        # 1) Kapalı GÇB'ye bağlı doğrudan ihracat faturası (5.000 USD @ 40.5000 kapanış = 202.500,00 TRY)
        gcb_kapali, _ = save_gcb_kaydi(
            s,
            {
                "gcb_no": "26350100EX900001",
                "tescil_tarihi": "2026-12-10",
                "fiili_ihrac_tarihi": "2026-12-18",
                "doviz": "USD",
                "toplam_tutar": "5.000,00",
                "durum": "KAPANDI",
            },
            firma_id=ids["firma1_id"],
        )
        ftr_ihr, _ = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari1_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "USD",
                "gcb_id": str(gcb_kapali.id),
                "fatura_no": "KDV-IHR-01",
            },
            lines=LINES,
            firma_id=ids["firma1_id"],
        )
        assert ftr_ihr is not None
        approve_sales_invoice(s, ftr_ihr)

        # 2) GÇB'si henüz kapanmamış İhraç Kayıtlı satış faturası (3065/11-1c, %20 tecil KDV, kalan gün takibi)
        gcb_acik, _ = save_gcb_kaydi(
            s,
            {
                "gcb_no": "26350100EX900002",
                "tescil_tarihi": "2026-12-12",
                "doviz": "USD",
                "toplam_tutar": "5.000,00",
                "durum": "TESCIL_EDILDI",
            },
            firma_id=ids["firma1_id"],
        )
        ftr_ik, ik_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRAC_KAYITLI",
                "cari_id": str(ids["cari_tr_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "USD",
                "kur_turu": "satis",
                "kdv_orani": "20",
                "gcb_id": str(gcb_acik.id),
                "fatura_no": "KDV-IK-01",
            },
            lines=LINES,  # 5.000 USD matrah, 1.000 USD tecil KDV, alıcıya yansıyan genel_toplam = 5.000 USD
            firma_id=ids["firma1_id"],
        )
        assert not ik_errs and ftr_ik is not None
        assert ftr_ik.kur_turu == "satis" and ftr_ik.kur == Decimal("40.0000")
        assert ftr_ik.kdv_tutari == Decimal("1000.00")
        assert ftr_ik.genel_toplam == Decimal("5000.00")
        approve_sales_invoice(s, ftr_ik)

        summary = calculate_monthly_kdv_summary(
            s,
            firma_id=ids["firma1_id"],
            donem="2026-12",
            today=date(2026, 12, 22),
        )
        assert len(summary["gcb_faturalar"]) == 2
        assert len(summary["ihrac_kayitli_acik_faturalar"]) == 1
        ik_item = summary["ihrac_kayitli_acik_faturalar"][0]
        assert ik_item["fatura_no"] == "KDV-IK-01"
        assert ik_item["gcb_no"] == "26350100EX900002"
        # Aralık 2026 faturası için 3 aylık yasal süre sonu: 31.03.2027 (22.12.2026'dan 99 gün kaldı + 90 gün ek süre hakkı)
        assert ik_item["ihrac_kayitli_sure"]["yasal_son_tarih"] == date(2027, 3, 31)
        assert ik_item["ihrac_kayitli_sure"]["kalan_gun"] == 99
        assert ik_item["ihrac_kayitli_sure"]["ek_sure_hakki_gun"] == 90

    client = app.test_client()
    _login(client, "ADMIN", "123456", ids["firma1_id"])

    page = client.get("/kdv-iade?donem=2026-12")
    assert page.status_code == 200
    assert "26350100EX900001" in page.text
    assert "26350100EX900002" in page.text
    assert "40,5000" in page.text
    assert "202.500,00 TRY" in page.text

    api_json = client.get("/api/kdv-ozet?donem=2026-12").get_json()
    assert api_json["ok"] is True
    assert api_json["ihrac_kayitli_acik_sayisi"] == 1
    assert any(r["gcb_no"] == "26350100EX900001" and r["kapanis_kuru"] == "40.5000" for r in api_json["gcb_faturalar"])

    xls = client.get("/kdv-iade/export?donem=2026-12&format=excel")
    assert xls.status_code == 200
    assert "spreadsheetml" in xls.mimetype


def test_gcb_detail_link_and_unlink_workflow_without_fatura_form_gcb_selector(gcb_env):
    """Gerçek iş akışı: önce ihracat faturası (gcb_id seçicisiz) kesilir, sonra GÇB detayından bağlanır ve ayrılır."""
    from modules.fatura.models import Faturalar
    from modules.sevkiyat.models import Sevkiyatlar
    from modules.siparis.models import Siparisler

    app, Session, ids = gcb_env
    with Session() as s:
        ftr1, errs1 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari1_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "USD",
                "fatura_no": "EXP-FLOW-01",
            },
            lines=LINES,
            firma_id=ids["firma1_id"],
        )
        ftr_other_co, _ = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari2_id"]),
                "fatura_tarihi": "2026-12-10",
                "para_birimi": "EUR",
                "fatura_no": "EXP-OTHER-CO-99",
            },
            lines=LINES,
            firma_id=ids["firma2_id"],
        )
        assert not errs1 and ftr1 is not None and ftr1.gcb_id is None
        assert ftr_other_co is not None

        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert admin is not None
        sip = Siparisler(
            firma_id=ids["firma1_id"],
            olusturan_kullanici_id=admin.id,
            siparis_no="SIP-GCB-FLOW-01",
            belge_tipi="KESİN SİPARİŞ",
            durum="TAMAMLANDI",
            cari_id=ids["cari1_id"],
            siparis_tarihi=date(2026, 12, 10),
            para_birimi="USD",
            tcmb_kuru=Decimal("39.8000"),
            satis_turu="IHRACAT",
            kdv_orani=Decimal("0.00"),
            ara_toplam=Decimal("5000.00"),
            genel_toplam=Decimal("5000.00"),
            cari_borc_tutari=Decimal("5000.00"),
        )
        s.add(sip)
        s.flush()
        svk = Sevkiyatlar(
            firma_id=ids["firma1_id"],
            sevkiyat_no="SVK-FLOW-01",
            siparis_id=sip.id,
            cari_id=ids["cari1_id"],
            sevkiyat_tarihi=date(2026, 12, 10),
            tasima_tipi="KONTEYNER",
            konteyner_no="MSKU9090901",
            durum="SEVK_EDILDI",
        )
        s.add(svk)
        s.flush()

        gcb1, _ = save_gcb_kaydi(
            s,
            {"gcb_no": "26350100EX777001", "tescil_tarihi": "2026-12-12", "doviz": "USD"},
            firma_id=ids["firma1_id"],
        )
        gcb2, _ = save_gcb_kaydi(
            s,
            {"gcb_no": "26350100EX777002", "tescil_tarihi": "2026-12-13", "doviz": "USD"},
            firma_id=ids["firma1_id"],
        )
        s.commit()
        ftr1_id, ftr_other_id = ftr1.id, ftr_other_co.id
        svk_id = svk.id
        gcb1_id, gcb2_id = gcb1.id, gcb2.id

    client = app.test_client()
    _login(client, "ADMIN", "123456", ids["firma1_id"])

    # 1) Yeni fatura ve düzenleme ekranında gcb_id seçim alanı bulunmamalı
    new_form_html = client.get("/fatura/yeni").get_data(as_text=True)
    assert 'name="gcb_id"' not in new_form_html
    edit_form_html = client.get(f"/fatura/{ftr1_id}/duzenle").get_data(as_text=True)
    assert 'name="gcb_id"' not in edit_form_html

    # Bağlanmadan önce fatura detayında salt-okunur "Henüz GÇB'ye bağlanmadı" bilgisi görünmeli
    ftr_before_html = client.get(f"/fatura/{ftr1_id}").get_data(as_text=True)
    assert "Henüz GÇB&#39;ye bağlanmadı" in ftr_before_html or "Henüz GÇB'ye bağlanmadı" in ftr_before_html

    # 2) GÇB-1 detayında yalnızca aynı firmanın eşleşmemiş (gcb_id IS NULL) faturası ve sevkiyatı listelenmeli
    gcb1_html = client.get(f"/gcb/{gcb1_id}").get_data(as_text=True)
    assert "+ Fatura Bağla" in gcb1_html
    assert "+ Sevkiyat Bağla" in gcb1_html
    assert "EXP-FLOW-01" in gcb1_html
    assert "SVK-FLOW-01" in gcb1_html
    assert "EXP-OTHER-CO-99" not in gcb1_html  # Başka firmanın faturası asla listelenmez

    # 3) GÇB-1 detayından faturayı ve sevkiyatı bağla
    r_link_ftr = client.post(
        f"/gcb/{gcb1_id}/fatura-bagla",
        data={"fatura_id": str(ftr1_id)},
        follow_redirects=True,
    )
    assert r_link_ftr.status_code == 200
    assert "Bağı Kaldır" in r_link_ftr.text

    r_link_svk = client.post(
        f"/gcb/{gcb1_id}/sevkiyat-bagla",
        data={"sevkiyat_id": str(svk_id)},
        follow_redirects=True,
    )
    assert r_link_svk.status_code == 200
    assert "SVK-FLOW-01" in r_link_svk.text

    with Session() as s:
        assert s.get(Faturalar, ftr1_id).gcb_id == gcb1_id
        svk_db = s.get(Sevkiyatlar, svk_id)
        assert svk_db.gcb_id == gcb1_id and svk_db.gcb_no == "26350100EX777001"

    # Fatura detayında artık salt-okunur GÇB linki görünmeli ve taslak fatura düzenlendiğinde gcb_id silinmemeli
    ftr_after_html = client.get(f"/fatura/{ftr1_id}").get_data(as_text=True)
    assert "26350100EX777001" in ftr_after_html
    assert f"/gcb/{gcb1_id}" in ftr_after_html

    # 4) Zaten GÇB-1'e bağlı olan fatura/sevkiyat GÇB-2'nin seçicisinde görünmemeli ve POST ile bağlanamamalı
    gcb2_html = client.get(f"/gcb/{gcb2_id}").get_data(as_text=True)
    assert "EXP-FLOW-01" not in gcb2_html
    assert "SVK-FLOW-01" not in gcb2_html

    r_dup_ftr = client.post(
        f"/gcb/{gcb2_id}/fatura-bagla",
        data={"fatura_id": str(ftr1_id)},
        follow_redirects=True,
    )
    assert "zaten bir GÇB kaydına bağlıdır" in r_dup_ftr.text
    with Session() as s:
        assert s.get(Faturalar, ftr1_id).gcb_id == gcb1_id

    # Başka firmanın faturası POST ile zorla bağlanamaz
    r_cross = client.post(
        f"/gcb/{gcb1_id}/fatura-bagla",
        data={"fatura_id": str(ftr_other_id)},
        follow_redirects=True,
    )
    assert "aktif firmaya ait değil" in r_cross.text

    # CSRF açıkken belirteçsiz bağlama ve bağı kaldırma POST istekleri 403 dönmeli
    app.config["CSRF_ENABLED"] = True
    assert client.post(f"/gcb/{gcb2_id}/fatura-bagla", data={"fatura_id": str(ftr1_id)}).status_code == 403
    assert client.post(f"/gcb/{gcb1_id}/fatura-ayir/{ftr1_id}").status_code == 403
    app.config["CSRF_ENABLED"] = False

    # 5) "Bağı Kaldır" ile fatura ve sevkiyat bağlantısını kaldır (gcb_id = NULL)
    r_unlink_ftr = client.post(f"/gcb/{gcb1_id}/fatura-ayir/{ftr1_id}", follow_redirects=True)
    assert r_unlink_ftr.status_code == 200
    r_unlink_svk = client.post(f"/gcb/{gcb1_id}/sevkiyat-ayir/{svk_id}", follow_redirects=True)
    assert r_unlink_svk.status_code == 200

    with Session() as s:
        assert s.get(Faturalar, ftr1_id).gcb_id is None
        assert s.get(Sevkiyatlar, svk_id).gcb_id is None

    # Bağ kaldırıldıktan sonra fatura tekrar GÇB-2 seçicisinde görünür hale gelmeli
    gcb2_after_html = client.get(f"/gcb/{gcb2_id}").get_data(as_text=True)
    assert "EXP-FLOW-01" in gcb2_after_html
    assert "SVK-FLOW-01" in gcb2_after_html
