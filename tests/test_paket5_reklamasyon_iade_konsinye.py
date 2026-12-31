"""Paket 5 Testleri: Satıştan İade (IADE_GIRIS), Reklamasyon (Credit Note) Mahsubu & Konsinye Takibi."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.cashflow import build_cashflow_projection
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
    Reklamasyonlar,
    TasCinsleri,
    Urunler,
)
from modules.fatura.services import (
    approve_sales_invoice,
    cancel_sales_invoice,
    create_sales_invoice,
)
from modules.reklamasyon.services import (
    cancel_satis_iadesi,
    create_konsinye,
    create_reklamasyon,
    create_satis_iadesi,
    settle_konsinye_sale,
)
from modules.siparis.services import cancel_siparis_with_reason, validate_and_save_siparis
from modules.stok.models import StokHareketleri, StokLotlari


@pytest.fixture()
def paket5_env(monkeypatch, tmp_path):
    from core.config import Config

    monkeypatch.setattr(Config, "UPLOAD_DIR", str(tmp_path / "uploads"))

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
                tarih=date.today(),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert firma is not None and admin is not None

        musteri_us = Cariler(
            firma_id=firma.id,
            cari_kodu="MUS-US-01",
            unvan="APEX STONE USA LLC",
            cari_tipi="MÜŞTERİ",
            ulke_kodu="US",
            ulke="Amerika Birleşik Devletleri",
            para_birimi="USD",
            aktif=True,
        )
        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-MRK",
            depo_adi="Merkez Fabrika Deposu",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        urun = Urunler(
            firma_id=firma.id,
            urun_kodu="URN-PLK-01",
            urun_adi="CREMA MARFIL",
            kategori="PLAKA",
            birim="m2",
            aktif=True,
        )
        s.add_all([musteri_us, depo, urun])
        s.flush()

        lot = StokLotlari(
            firma_id=firma.id,
            lot_no="LOT-RET-01",
            urun_id=urun.id,
            depo_id=depo.id,
            kategori="PLAKA",
            cinsi="CREMA MARFIL",
            mevcut_miktar=Decimal("50.000"),
            adet=10,
            birim_maliyet=Decimal("40.00"),
            para_birimi="USD",
            durum="Stokta",
        )
        s.add(lot)
        s.commit()

        tas = s.scalar(select(TasCinsleri).limit(1))
        assert tas is not None

        ids = {
            "firma_id": firma.id,
            "admin_id": admin.id,
            "cari_id": musteri_us.id,
            "depo_id": depo.id,
            "lot_id": lot.id,
            "tas_id": tas.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    r1 = client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})
    assert r2.status_code == 302

    return TestSession, client, ids


def test_satistan_iade_and_cancel_atomic_reversal(paket5_env):
    """Satıştan iadede cari ALACAK + IADE_GIRIS stok artışı ve iptalde ikisinin de geri alınması."""
    TestSession, _client, ids = paket5_env

    with TestSession() as s:
        iade, errs = create_satis_iadesi(
            s,
            {
                "cari_id": str(ids["cari_id"]),
                "depo_id": str(ids["depo_id"]),
                "stok_lot_id": str(ids["lot_id"]),
                "iade_tarihi": date.today().isoformat(),
                "miktar": "25,000",
                "birim": "M2",
                "adet": "5",
                "birim_fiyat": "60,00",
                "para_birimi": "USD",
                "aciklama": "Müşteri renk tonu iadesi",
            },
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not errs
        assert iade is not None
        assert iade.durum == "ONAYLANDI"
        assert iade.tutar == Decimal("1500.00")

        # 1) Cari ALACAK işlendi mi?
        ch = s.get(CariHareketleri, iade.cari_hareket_id)
        assert ch is not None and ch.aktif is True
        assert ch.alacak == Decimal("1500.00")
        bakiye = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                CariFirmaBakiyeleri.cari_id == ids["cari_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye is not None
        assert bakiye.alacak_toplami == Decimal("1500.00")

        # 2) Depo/lota IADE_GIRIS ile miktar eklendi mi?
        hrk = s.get(StokHareketleri, iade.stok_hareket_id)
        assert hrk is not None
        assert hrk.hareket_tipi == "IADE_GIRIS"
        assert hrk.miktar == Decimal("25.000")
        lot = s.get(StokLotlari, ids["lot_id"])
        assert lot is not None
        assert lot.mevcut_miktar == Decimal("75.000")
        assert lot.adet == 15

        # 3) İade iptal edildiğinde hem cari hareketi hem stok girişi atomik geri alınır
        ok, cancel_errs = cancel_satis_iadesi(s, iade, gerekce="Yanlış lot iadesi iptal")
        assert ok and not cancel_errs
        assert iade.durum == "IPTAL"

        s.refresh(ch)
        assert ch.aktif is False
        assert ch.durum == "İPTAL"

        s.refresh(bakiye)
        assert bakiye.alacak_toplami == Decimal("0.00")

        s.refresh(lot)
        assert lot.mevcut_miktar == Decimal("50.000")
        assert lot.adet == 10

        iptal_hrk = s.get(StokHareketleri, iade.iptal_stok_hareket_id)
        assert iptal_hrk is not None
        assert iptal_hrk.hareket_tipi == "IADE_IPTAL_CIKIS"
        assert iptal_hrk.miktar == Decimal("-25.000")

        # Denetim izi kontrolü
        audit_rows = s.scalars(
            select(DenetimKayitlari).where(DenetimKayitlari.belge_kodu == iade.iade_no)
        ).all()
        assert len(audit_rows) >= 2


def test_reklamasyon_credit_offset_proforma_and_invoice_tr_en_outputs(paket5_env):
    """PIMLS373746 / CI446772 kaynaklı 1.000,00 USD reklamasyon kredisinin Proforma & Fatura TR/EN çıktılarında açıkça basılması."""
    TestSession, client, ids = paket5_env

    with TestSession() as s:
        cn, errs = create_reklamasyon(
            s,
            {
                "cari_id": str(ids["cari_id"]),
                "reklamasyon_no": "CN-2026-0001",
                "kaynak_proforma_no": "PIMLS373746",
                "kaynak_fatura_no": "CI446772",
                "tarih": date.today().isoformat(),
                "para_birimi": "USD",
                "tutar": "1000,00",
                "gerekce": "TON_FARKI",
                "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
                "aciklama": "Ton farkı mutabakat indirimi",
            },
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not errs and cn is not None
        assert cn.kalan_tutar == Decimal("1000.00")
        assert cn.durum == "ONAYLANDI"
        cn_id = cn.id

        # 1) Yeni Proforma keserken 1.000,00 USD reklamasyon kredisi mahsup et
        sip, sip_errs = validate_and_save_siparis(
            s,
            {
                "belge_tipi": "PROFORMA",
                "durum": "ONAYLANDI",
                "cari_id": str(ids["cari_id"]),
                "siparis_tarihi": date.today().isoformat(),
                "para_birimi": "USD",
                "tcmb_kuru": "35,0000",
                "satis_turu": "IHRACAT",
                "kdv_orani": "0",
                "reklamasyon_mahsup_id[]": [str(cn_id)],
                "reklamasyon_mahsup_tutar[]": ["1000,00"],
            },
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
            items=[
                {
                    "kategori": "PLAKA",
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "miktar": "100,000",
                    "birim": "M2",
                    "birim_fiyat": "50,00",
                }
            ],
        )
        assert not sip_errs and sip is not None
        assert sip.ara_toplam == Decimal("5000.00")
        assert sip.reklamasyon_indirim_tutari == Decimal("1000.00")
        assert sip.cari_borc_tutari == Decimal("4000.00")
        sip_id = sip.id

        s.refresh(cn)
        assert cn.kullanilan_tutar == Decimal("1000.00")
        assert cn.kalan_tutar == Decimal("0.00")
        assert cn.durum == "KAPALI"

    # Proforma A4 Print — TR ve EN açık kaynak yazısı doğrulaması
    resp_tr = client.get(f"/siparis/{sip_id}/yazdir?lang=tr")
    assert resp_tr.status_code == 200
    html_tr = resp_tr.get_data(as_text=True)
    assert "Reklamasyon İndirimi (Kaynak: PI PIMLS373746 / Fatura CI446772 — CN-2026-0001)" in html_tr
    assert "-1.000,00 USD" in html_tr

    resp_en = client.get(f"/siparis/{sip_id}/yazdir?lang=en")
    assert resp_en.status_code == 200
    html_en = resp_en.get_data(as_text=True)
    assert "Claim / Credit Note Discount (Ref: PI PIMLS373746 / CI CI446772 — CN-2026-0001)" in html_en
    assert "-1,000.00 USD" in html_en

    # Proforma Excel Export — EN çıktısında açık kaynak satırı doğrulaması
    resp_xlsx = client.get(f"/siparis/{sip_id}/export?format=excel&lang=en")
    assert resp_xlsx.status_code == 200
    wb = load_workbook(BytesIO(resp_xlsx.data))
    ws = wb.active
    assert ws is not None
    all_cells = " ".join(str(c.value or "") for row in ws.iter_rows() for c in row)
    assert "Claim / Credit Note Discount (Ref: PI PIMLS373746 / CI CI446772 — CN-2026-0001): -1,000.00 USD" in all_cells

    # Proforma iptal edilince kredi otomatik geri iade edilir
    with TestSession() as s:
        sip_obj = s.get(type(sip), sip_id)
        assert sip_obj is not None
        ok_c, errs_c = cancel_siparis_with_reason(s, sip_obj, gerekce="Müşteri revize istedi")
        assert ok_c and not errs_c
        cn_ref = s.get(Reklamasyonlar, cn_id)
        assert cn_ref is not None
        assert cn_ref.kalan_tutar == Decimal("1000.00")
        assert cn_ref.durum == "ONAYLANDI"

        # 2) Şimdi Satış Faturası keserken 600,00 USD kısmi kredi kullan
        fatura, f_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari_id"]),
                "fatura_tarihi": date.today().isoformat(),
                "para_birimi": "USD",
                "kur": "35,0000",
                "kdv_orani": "0",
                "reklamasyon_mahsup_id[]": [str(cn_id)],
                "reklamasyon_mahsup_tutar[]": ["600,00"],
            },
            lines=[
                {
                    "aciklama": "CREMA MARFIL PLAKA",
                    "miktar": "100,000",
                    "birim": "M2",
                    "birim_fiyat": "50,00",
                }
            ],
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not f_errs and fatura is not None
        assert fatura.ara_toplam == Decimal("5000.00")
        assert fatura.reklamasyon_indirim_tutari == Decimal("600.00")
        assert fatura.genel_toplam == Decimal("4400.00")
        fatura_id = fatura.id

        s.refresh(cn_ref)
        assert cn_ref.kullanilan_tutar == Decimal("600.00")
        assert cn_ref.kalan_tutar == Decimal("400.00")
        assert cn_ref.durum == "KISMI_KULLANILDI"

    # Fatura A4 Print — TR ve EN doğrulaması
    f_tr = client.get(f"/fatura/{fatura_id}/yazdir?lang=tr")
    assert f_tr.status_code == 200
    assert "Reklamasyon İndirimi (Kaynak: PI PIMLS373746 / Fatura CI446772 — CN-2026-0001)" in f_tr.get_data(as_text=True)
    assert "-600,00 USD" in f_tr.get_data(as_text=True)

    f_en = client.get(f"/fatura/{fatura_id}/yazdir?lang=en")
    assert f_en.status_code == 200
    assert "Claim / Credit Note Discount (Ref: PI PIMLS373746 / CI CI446772 — CN-2026-0001)" in f_en.get_data(as_text=True)
    assert "-600.00 USD" in f_en.get_data(as_text=True)

    # Credit Note yazdırma: ABD müşterisi için otomatik EN, ?lang=tr ile TR
    cn_auto = client.get(f"/reklamasyon/{cn_id}/yazdir")
    assert cn_auto.status_code == 200
    assert "CREDIT NOTE" in cn_auto.get_data(as_text=True)
    cn_tr = client.get(f"/reklamasyon/{cn_id}/yazdir?lang=tr")
    assert cn_tr.status_code == 200
    assert "ALACAK DEKONTU / REKLAMASYON" in cn_tr.get_data(as_text=True)

    # Fatura iptal edildiğinde 600 USD kredi geri iade edilir -> kalan 1.000,00 USD
    with TestSession() as s:
        ftr_obj = s.get(type(fatura), fatura_id)
        assert ftr_obj is not None
        ok_fc, errs_fc = cancel_sales_invoice(s, ftr_obj, gerekce="Hatalı fatura kesildi")
        assert ok_fc and not errs_fc
        cn_ref = s.get(Reklamasyonlar, cn_id)
        assert cn_ref is not None
        assert cn_ref.kalan_tutar == Decimal("1000.00")
        assert cn_ref.durum == "ONAYLANDI"


def test_konsinye_excludes_from_cashflow_projection_and_settles(paket5_env):
    """Konsinye kaydının nakit akışı projeksiyonunu şişirmediğini ve mutabakatı doğrular."""
    TestSession, client, ids = paket5_env
    today = date.today()
    due_date = today + timedelta(days=10)

    with TestSession() as s:
        fatura, f_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari_id"]),
                "fatura_tarihi": today.isoformat(),
                "vade_tarihi": due_date.isoformat(),
                "para_birimi": "USD",
                "kur": "35,0000",
                "kdv_orani": "0",
            },
            lines=[
                {
                    "aciklama": "TRAVERTEN PLAKA",
                    "miktar": "200,000",
                    "birim": "M2",
                    "birim_fiyat": "50,00",
                }
            ],
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not f_errs and fatura is not None
        ok_app, app_errs = approve_sales_invoice(s, fatura, user_id=ids["admin_id"])
        assert ok_app and not app_errs

        # Konsinye öncesi nakit akışı: 10.000,00 USD giriş bekleniyor
        cf_before = build_cashflow_projection(
            s, firma_id=ids["firma_id"], ufuk="30", para_birimi="USD", today=today
        )
        assert cf_before["period_giris"]["USD"] == Decimal("10000.00")

        # 120 m² × 50 USD = 6.000,00 USD'lik kısmı konsinyeye al
        kns, k_errs = create_konsinye(
            s,
            {
                "cari_id": str(ids["cari_id"]),
                "kaynak_fatura_id": str(fatura.id),
                "tarih": today.isoformat(),
                "lot_no": "BND-KNS-01",
                "miktar": "120,000",
                "birim": "M2",
                "birim_fiyat": "50,00",
                "para_birimi": "USD",
            },
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not k_errs and kns is not None
        assert kns.kalan_tutar == Decimal("6000.00")

        # Konsinye sonrası nakit akışı: 10.000 - 6.000 = 4.000,00 USD (şişirme yok!)
        cf_after = build_cashflow_projection(
            s, firma_id=ids["firma_id"], ufuk="30", para_birimi="USD", today=today
        )
        assert cf_after["period_giris"]["USD"] == Decimal("4000.00")

        # Konsinye satış mutabakatı: 120 m²'nin tamamı 45 USD'den satıldı (600 USD fiyat farkı -> otomatik CN)
        res, m_errs = settle_konsinye_sale(
            s,
            kns,
            {
                "satilan_miktar": "120,000",
                "gerceklesen_birim_fiyat": "45,00",
                "fark_reklamasyon_olustur": "1",
            },
            user_id=ids["admin_id"],
        )
        assert not m_errs and res is not None
        assert res["gerceklesen_tutar"] == Decimal("5400.00")
        assert res["fiyat_farki"] == Decimal("600.00")
        assert res["created_cn_no"] is not None
        assert kns.durum == "KAPALI"
        assert kns.kalan_tutar == Decimal("0.00")

        # Mutabakat sonrası nakit akışı: Y7 gereği REKLAMASYON_KREDI fatura kapama toplamına girmediği için 10.000,00 USD
        cf_settled = build_cashflow_projection(
            s, firma_id=ids["firma_id"], ufuk="30", para_birimi="USD", today=today
        )
        assert cf_settled["period_giris"]["USD"] == Decimal("10000.00")

    # Hub kartı ve 3 sekme UI kontrolü
    r_hub = client.get("/hub/muhasebe-finans")
    assert r_hub.status_code == 200
    assert "İade, Reklamasyon &amp; Konsinye" in r_hub.get_data(as_text=True)

    for tab_name in ("reklamasyon", "iade", "konsinye"):
        r_tab = client.get(f"/reklamasyon/?tab={tab_name}")
        assert r_tab.status_code == 200


def test_reklamasyon_indirim_onay_rbac_and_approval_flow(paket5_env):
    """Kullanıcı bazlı `reklamasyon_indirim_onay` yetkisi, ONAY_BEKLIYOR akışı, 403 ve Sevkiyat kısıtı."""
    from core.reklamasyon import list_available_reklamasyon_credits
    from modules.auth.services import validate_and_save_kullanici

    TestSession, client, ids = paket5_env

    # 3 farklı kullanıcı oluştur:
    # 1) Yetkisiz muhasebe/satış uzmanı (reklamasyon_indirim_onay=False)
    # 2) Pazarlama & Satış Müdürü (reklamasyon_indirim_onay=True, sistem_yoneticisi=False)
    # 3) Sevkiyat personeli (birim=SEVKIYAT)
    with TestSession() as s:
        u_uzman, e1 = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "MUH_UZMAN",
                "ad_soyad": "MUHASEBE UZMANI",
                "sifre": "123456",
                "birim": "MUHASEBE_FINANS",
                "aktif": "on",
            },
            izinli_hublar=["muhasebe-finans"],
            izinli_kartlar=["iade-reklamasyon-konsinye", "satis-faturalari"],
            yetkili_firma_ids=[ids["firma_id"]],
            genel_islem_yetkisi="TAM_YETKI",
        )
        assert not e1 and u_uzman is not None
        assert u_uzman.reklamasyon_indirim_onay is False

        u_mudur, e2 = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "SATIS_MUDURU",
                "ad_soyad": "PAZARLAMA SATIŞ MÜDÜRÜ",
                "sifre": "123456",
                "birim": "PAZARLAMA_SATIS",
                "reklamasyon_indirim_onay": "on",
                "aktif": "on",
            },
            izinli_hublar=["pazarlama-satis", "muhasebe-finans"],
            izinli_kartlar=["siparis-proforma", "iade-reklamasyon-konsinye"],
            yetkili_firma_ids=[ids["firma_id"]],
            genel_islem_yetkisi="TAM_YETKI",
        )
        assert not e2 and u_mudur is not None
        assert u_mudur.reklamasyon_indirim_onay is True
        assert u_mudur.sistem_yoneticisi is False

        u_sevk, e3 = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "SEVK_PERSONEL",
                "ad_soyad": "SEVKİYAT SORUMLUSU",
                "sifre": "123456",
                "birim": "SEVKIYAT",
                "aktif": "on",
            },
            izinli_hublar=["sevkiyat"],
            izinli_kartlar=["sevkiyat-konteyner"],
            yetkili_firma_ids=[ids["firma_id"]],
            genel_islem_yetkisi="TAM_YETKI",
        )
        assert not e3 and u_sevk is not None

    def _login_as(username: str):
        c = client.application.test_client()
        r_l = c.post("/auth/login", data={"kullanici_adi": username, "sifre": "123456"})
        assert r_l.status_code == 302
        r_f = c.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})
        assert r_f.status_code == 302
        return c

    # 1) Yetkisiz kullanıcı talep girer -> ONAY_BEKLIYOR oluşur, onaylayamaz (403)
    c_uzman = _login_as("MUH_UZMAN")
    r_create = c_uzman.post(
        "/reklamasyon/yeni",
        data={
            "cari_id": str(ids["cari_id"]),
            "reklamasyon_no": "CN-2026-PENDING",
            "kaynak_proforma_no": "PI-TEST-01",
            "tarih": date.today().isoformat(),
            "para_birimi": "USD",
            "tutar": "750,00",
            "gerekce": "CATLAK",
            "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
            "aciklama": "Onay bekleyen kredi talebi",
        },
        follow_redirects=True,
    )
    assert r_create.status_code == 200
    assert "Yönetici / Yetkili Onayı Bekliyor" in r_create.get_data(as_text=True)

    with TestSession() as s:
        cn_pending = s.scalar(
            select(Reklamasyonlar).where(Reklamasyonlar.reklamasyon_no == "CN-2026-PENDING")
        )
        assert cn_pending is not None
        assert cn_pending.durum == "ONAY_BEKLIYOR"
        assert cn_pending.cari_hareket_id is None
        assert cn_pending.kalan_tutar == Decimal("0.00")
        pending_id = cn_pending.id

        # Onaylanmadan proforma/faturada kullanılamaz!
        avail = list_available_reklamasyon_credits(
            s, firma_id=ids["firma_id"], cari_id=ids["cari_id"], para_birimi="USD"
        )
        assert all(c["id"] != pending_id for c in avail)

    # Yetkisiz kullanıcı doğrudan onay endpoint'ine POST atarsa 403 alır
    r_unauth_approve = c_uzman.post(f"/reklamasyon/{pending_id}/onayla")
    assert r_unauth_approve.status_code == 403

    # 2) Sevkiyat rolü reklamasyon ekranlarını ve API'sini göremez (403)
    c_sevk = _login_as("SEVK_PERSONEL")
    assert c_sevk.get("/reklamasyon/").status_code == 403
    assert c_sevk.get(f"/reklamasyon/{pending_id}").status_code == 403
    assert c_sevk.post(f"/reklamasyon/{pending_id}/onayla").status_code == 403
    assert c_sevk.get(f"/reklamasyon/api/cari-kredileri?cari_id={ids['cari_id']}").status_code == 403

    # 3) Pazarlama & Satış Müdürü (`reklamasyon_indirim_onay=True`) onaylar -> ONAYLANDI + cari ALACAK + DenetimKayitlari
    c_mudur = _login_as("SATIS_MUDURU")
    r_approve = c_mudur.post(f"/reklamasyon/{pending_id}/onayla", follow_redirects=True)
    assert r_approve.status_code == 200

    with TestSession() as s:
        cn_approved = s.get(Reklamasyonlar, pending_id)
        assert cn_approved is not None
        assert cn_approved.durum == "ONAYLANDI"
        assert cn_approved.kalan_tutar == Decimal("750.00")
        assert cn_approved.onaylayan_id is not None
        assert cn_approved.onay_tarihi is not None
        assert cn_approved.cari_hareket_id is not None

        ch = s.get(CariHareketleri, cn_approved.cari_hareket_id)
        assert ch is not None and ch.alacak == Decimal("750.00")

        audit = s.scalar(
            select(DenetimKayitlari)
            .where(
                DenetimKayitlari.modul == "REKLAMASYON",
                DenetimKayitlari.islem_turu == "ONAY",
                DenetimKayitlari.belge_kodu == "CN-2026-PENDING",
            )
            .limit(1)
        )
        assert audit is not None
        assert "SATIS_MUDURU" in (audit.sonraki_ozet or "")
        assert "750.00" in (audit.sonraki_ozet or "")

        # Onaylandıktan sonra kullanılabilir krediler listesinde görünür!
        avail_after = list_available_reklamasyon_credits(
            s, firma_id=ids["firma_id"], cari_id=ids["cari_id"], para_birimi="USD"
        )
        assert any(c["id"] == pending_id for c in avail_after)

    # 4) Pazarlama & Satış Müdürü yeni reklamasyon açtığında doğrudan ONAYLANDI oluşur
    r_direct = c_mudur.post(
        "/reklamasyon/yeni",
        data={
            "cari_id": str(ids["cari_id"]),
            "reklamasyon_no": "CN-2026-DIRECT",
            "tarih": date.today().isoformat(),
            "para_birimi": "USD",
            "tutar": "250,00",
            "gerekce": "TON_FARKI",
            "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
        },
        follow_redirects=True,
    )
    assert r_direct.status_code == 200
    with TestSession() as s:
        cn_dir = s.scalar(
            select(Reklamasyonlar).where(Reklamasyonlar.reklamasyon_no == "CN-2026-DIRECT")
        )
        assert cn_dir is not None
        assert cn_dir.durum == "ONAYLANDI"
        assert cn_dir.kalan_tutar == Decimal("250.00")
        assert cn_dir.onaylayan_id is not None


def test_konsinye_partial_sales_history_button_and_delete_rollback(paket5_env):
    """ODENDI & ODENMEDI konsinye senaryoları: parçalı satış geçmişi, fiyat farkı yönlendirme, orijinal fatura koruması ve Kaydet butonu."""
    from core.accounting import create_cari_hareket, get_invoice_paid_amount
    from core.models import KonsinyeKayitlari, KonsinyeSatislari
    from core.reklamasyon import list_available_reklamasyon_credits

    TestSession, client, ids = paket5_env
    today = date.today()

    # 1) ODENMEDI senaryosu: 200 m² x 50 USD = 10.000,00 USD açık fatura
    with TestSession() as s:
        ftr, f_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari_id"]),
                "fatura_tarihi": today.isoformat(),
                "para_birimi": "USD",
                "kur": "35,0000",
                "kdv_orani": "0",
            },
            lines=[
                {
                    "aciklama": "CREMA MARFIL 2CM",
                    "miktar": "200,000",
                    "birim": "M2",
                    "birim_fiyat": "50,00",
                }
            ],
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not f_errs and ftr is not None
        ok_a, a_errs = approve_sales_invoice(s, ftr, user_id=ids["admin_id"])
        assert ok_a and not a_errs
        assert ftr.genel_toplam == Decimal("10000.00")

        kns_open, e_open = create_konsinye(
            s,
            {
                "cari_id": str(ids["cari_id"]),
                "kaynak_fatura_id": str(ftr.id),
                "tarih": today.isoformat(),
                "lot_no": "BND-ODENMEDI",
                "miktar": "200,000",
                "birim": "M2",
                "birim_fiyat": "50,00",
                "para_birimi": "USD",
            },
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not e_open and kns_open is not None
        # Açık fatura için otomatik ODENMEDI önerilir
        assert kns_open.kaynak_odeme_durumu == "ODENMEDI"

        # 50 m² @ 45 USD satış: 2.250 USD satış, 250 USD fiyat farkı
        res_open, eo1 = settle_konsinye_sale(
            s,
            kns_open,
            {
                "tarih": today.isoformat(),
                "satilan_miktar": "50,000",
                "gerceklesen_birim_fiyat": "45,00",
                "fark_reklamasyon_olustur": "1",
            },
            user_id=ids["admin_id"],
        )
        assert not eo1 and res_open is not None
        assert res_open["gerceklesen_tutar"] == Decimal("2250.00")
        assert res_open["fiyat_farki"] == Decimal("250.00")
        assert res_open["created_cn_no"] is not None

        # 250 USD fark FATURADAN_DUS olmalı ve yeni proforma kredi seçicisinde GÖRÜNMEMELİ!
        cn_open = s.scalar(
            select(Reklamasyonlar).where(Reklamasyonlar.reklamasyon_no == res_open["created_cn_no"])
        )
        assert cn_open is not None
        assert cn_open.uygulama_tipi == "FATURADAN_DUS"
        assert cn_open.kalan_tutar == Decimal("0.00")

        avail_before_odendi = list_available_reklamasyon_credits(
            s, firma_id=ids["firma_id"], cari_id=ids["cari_id"], para_birimi="USD"
        )
        assert all(c["id"] != cn_open.id for c in avail_before_odendi)

        # 2.250 USD tahsilat faturaya işlendiğinde:
        # Orijinal fatura genel_toplam = 10.000,00 USD korunur;
        # Y7 gereği REKLAMASYON_KREDI get_invoice_paid_amount toplamına girmediği için
        # ödenen = 2.250,00 USD, kalan = 7.750,00 USD!
        create_cari_hareket(
            s,
            firma_id=ids["firma_id"],
            cari_id=ids["cari_id"],
            tarih=today,
            hareket_tipi="TAHSILAT",
            islem_alt_tipi="TAHSILAT",
            yon="ALACAK",
            belge_no="TAH-2250",
            aciklama="Konsinye 50 m2 tahsilatı",
            para_birimi="USD",
            alacak=Decimal("2250.00"),
            bagli_fatura_id=ftr.id,
        )
        s.commit()

        s.refresh(ftr)
        assert ftr.genel_toplam == Decimal("10000.00")
        paid_total = get_invoice_paid_amount(s, ftr.id)
        assert paid_total == Decimal("2250.00")
        assert (ftr.genel_toplam - paid_total) == Decimal("7750.00")

    # 2) ODENDI senaryosu: 100 m² @ 50 USD ödenmiş konsinyeye 20@48 ve 35@50 satışları
    with TestSession() as s:
        kns, errs = create_konsinye(
            s,
            {
                "cari_id": str(ids["cari_id"]),
                "kaynak_odeme_durumu": "ODENDI",
                "tarih": today.isoformat(),
                "lot_no": "BND-HIST-01",
                "miktar": "100,000",
                "birim": "M2",
                "birim_fiyat": "50,00",
                "para_birimi": "USD",
            },
            firma_id=ids["firma_id"],
            user_id=ids["admin_id"],
        )
        assert not errs and kns is not None
        assert kns.kaynak_odeme_durumu == "ODENDI"
        kns_id = kns.id

        # 1. Parçalı satış: 20 m² @ 48 USD (960 USD, hedefe göre fark -40 USD)
        res1, e1 = settle_konsinye_sale(
            s,
            kns,
            {
                "tarih": today.isoformat(),
                "satilan_miktar": "20,000",
                "gerceklesen_birim_fiyat": "48,00",
                "fark_reklamasyon_olustur": "1",
                "aciklama": "İlk parti showroom satışı",
            },
            user_id=ids["admin_id"],
        )
        assert not e1 and res1 is not None
        assert res1["gerceklesen_tutar"] == Decimal("960.00")
        assert res1["fiyat_farki"] == Decimal("40.00")
        satis1_id = res1["satis_id"]

        # 40 USD fark ODENDI olduğu için SONRAKI_SIPARISE_KREDI açılır ve proforma seçicisinde görünür!
        cn_paid = s.scalar(
            select(Reklamasyonlar).where(Reklamasyonlar.reklamasyon_no == res1["created_cn_no"])
        )
        assert cn_paid is not None
        assert cn_paid.uygulama_tipi == "SONRAKI_SIPARISE_KREDI"
        assert cn_paid.kalan_tutar == Decimal("40.00")
        avail_after_odendi = list_available_reklamasyon_credits(
            s, firma_id=ids["firma_id"], cari_id=ids["cari_id"], para_birimi="USD"
        )
        assert any(c["id"] == cn_paid.id and c["kalan_tutar"] == Decimal("40.00") for c in avail_after_odendi)

        # 2. Parçalı satış: 35 m² @ 50 USD (1.750 USD, fark 0 USD)
        res2, e2 = settle_konsinye_sale(
            s,
            kns,
            {
                "tarih": today.isoformat(),
                "satilan_miktar": "35,000",
                "gerceklesen_birim_fiyat": "50,00",
                "fark_reklamasyon_olustur": "1",
                "aciklama": "İkinci parti satış",
            },
            user_id=ids["admin_id"],
        )
        assert not e2 and res2 is not None
        assert res2["gerceklesen_tutar"] == Decimal("1750.00")
        assert res2["fiyat_farki"] == Decimal("0.00")

        s.refresh(kns)
        assert kns.kalan_miktar == Decimal("45.000")
        assert kns.durum == "KISMI_SATILDI"

        sales_rows = list(
            s.scalars(
                select(KonsinyeSatislari)
                .where(KonsinyeSatislari.konsinye_id == kns_id)
                .order_by(KonsinyeSatislari.id.asc())
            ).all()
        )
        assert len(sales_rows) == 2
        assert sales_rows[0].satis_tutari == Decimal("960.00")
        assert sales_rows[0].fiyat_farki_tutari == Decimal("40.00")
        assert sales_rows[0].hedefe_gore_fark == Decimal("-40.00")
        assert sales_rows[1].satis_tutari == Decimal("1750.00")
        assert sales_rows[1].fiyat_farki_tutari == Decimal("0.00")
        assert sales_rows[1].hedefe_gore_fark == Decimal("0.00")

    # UI Kontrolü: 2 satış rozeti, satış geçmişi satırları, ortak modal (#konsinyeSatisModal), data-action / data-odeme-durumu ve "Kaydet" / "Vazgeç" butonları
    r_ui = client.get("/reklamasyon/?tab=konsinye")
    assert r_ui.status_code == 200
    html = r_ui.get_data(as_text=True)
    assert "2 satış" in html
    assert "Satış Geçmişi" in html
    assert "960,00 USD" in html
    assert "-40,00 USD" in html
    assert "1.750,00 USD" in html
    assert "0,00 USD" in html
    assert "45,000 M2" in html
    assert 'id="konsinyeSatisModal"' in html
    assert f'data-action="/reklamasyon/konsinye/{kns_id}/mutabakat"' in html
    assert 'data-odeme-durumu="ODENDI"' in html
    assert 'data-odeme-durumu="ODENMEDI"' in html
    assert 'data-para-birimi="USD"' in html
    assert ">Vazgeç</button>" in html
    assert ">Kaydet</button>" in html
    assert "Mutabakatı Onayla" not in html
    assert "orijinal fatura tutarı değişmez" in html

    # Modal POST gönderimi (Kaydet) doğrulaması
    r_modal_post = client.post(
        f"/reklamasyon/konsinye/{kns_id}/mutabakat",
        data={
            "tarih": today.isoformat(),
            "satilan_miktar": "5,000",
            "gerceklesen_birim_fiyat": "50,00",
            "fark_reklamasyon_olustur": "1",
            "aciklama": "Modal üzerinden test satışı",
        },
        follow_redirects=True,
    )
    assert r_modal_post.status_code == 200
    with TestSession() as s:
        kns_post = s.get(KonsinyeKayitlari, kns_id)
        assert kns_post is not None
        assert kns_post.kalan_miktar == Decimal("40.000")

    # Geri Alma (Güvenli Silme): 1. satış (20 m²) silinince kalan 40 -> 60 m² olur ve DenetimKayitlari yazılır
    r_del = client.post(
        f"/reklamasyon/konsinye/{kns_id}/satis/{satis1_id}/sil",
        follow_redirects=True,
    )
    assert r_del.status_code == 200

    with TestSession() as s:
        kns_after = s.get(KonsinyeKayitlari, kns_id)
        assert kns_after is not None
        assert kns_after.kalan_miktar == Decimal("60.000")
        assert kns_after.durum == "KISMI_SATILDI"
        assert kns_after.satilan_tutar == Decimal("2000.00")

        audit_del = s.scalar(
            select(DenetimKayitlari)
            .where(
                DenetimKayitlari.modul == "REKLAMASYON",
                DenetimKayitlari.islem_turu == "SILME",
                DenetimKayitlari.belge_kodu == kns_after.konsinye_no,
            )
            .limit(1)
        )
        assert audit_del is not None


