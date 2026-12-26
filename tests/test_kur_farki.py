"""Belge bazlı Kur Farkı Muafiyeti ve Otomatik Kur Farkı Hesaplama & Faturalandırma testleri."""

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
    DovizKurlari,
    Firmalar,
    KasaBanka,
    Kullanicilar,
)
from modules.cari.services import (
    calculate_kur_farki,
    create_cari_hareket_full,
)
from modules.fatura.models import Faturalar
from modules.fatura.services import approve_sales_invoice, create_sales_invoice


@pytest.fixture()
def kur_farki_env(monkeypatch):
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
        assert firma and admin

        for kur_dt in {date(2026, 12, 15), date.today()}:
            s.add(
                DovizKurlari(
                    tarih=kur_dt,
                    usd_alis=Decimal("43.4000"),
                    usd_satis=Decimal("43.5000"),
                    eur_alis=Decimal("46.8000"),
                    eur_satis=Decimal("47.0000"),
                )
            )

        banka_usd = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-USD-KF",
            hesap_adi="İŞ BANKASI USD",
            hesap_tipi="Banka",
            para_birimi="USD",
            guncel_bakiye=Decimal("5000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        ihracat_musteri = Cariler(
            cari_kodu="CRI-KF-EXP",
            unvan="GLOBAL STONE IMPORTS LLC",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            sehir="MIAMI",
            para_birimi="USD",
            aktif=True,
        )
        yurtici_musteri = Cariler(
            cari_kodu="CRI-KF-DOM",
            unvan="ANADOLU YAPI MERMER A.Ş.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            sehir="İSTANBUL",
            para_birimi="USD",
            aktif=True,
        )
        s.add_all([banka_usd, ihracat_musteri, yurtici_musteri])
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "banka_usd_id": banka_usd.id,
            "ihracat_id": ihracat_musteri.id,
            "yurtici_id": yurtici_musteri.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def _get_net(session, firma_id: int, cari_id: int, pb: str) -> Decimal:
    b = session.scalar(
        select(CariFirmaBakiyeleri).where(
            CariFirmaBakiyeleri.firma_id == firma_id,
            CariFirmaBakiyeleri.cari_id == cari_id,
            CariFirmaBakiyeleri.para_birimi == pb,
        )
    )
    return Decimal(b.net_bakiye) if b is not None else Decimal("0.00")


def test_kur_farki_10000_usd_favorable_invoice_and_duplicate_protection(kur_farki_env):
    """10.000 USD (42,0000) satış faturası + 10.000 USD (43,5000) tahsilat -> 15.000,00 TRY lehte kur farkı faturası + mükerrer engel."""
    Session = kur_farki_env["session_factory"]
    firma_id = kur_farki_env["firma_id"]
    admin_id = kur_farki_env["admin_id"]
    cari_id = kur_farki_env["ihracat_id"]
    banka_usd_id = kur_farki_env["banka_usd_id"]

    with Session() as s:
        # 1) 10.000 USD satış faturası @ 42,0000 kur
        ftr, errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(cari_id),
                "fatura_tarihi": "2026-12-01",
                "para_birimi": "USD",
                "kur": "42,0000",
                "kur_farkina_tabi": "1",
            },
            lines=[
                {
                    "aciklama": "PLAKA - TRAVERTEN CİLALI",
                    "miktar": "200,000",
                    "birim": "M2",
                    "birim_fiyat": "50,0000",
                }
            ],
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs and ftr is not None
        ok_app, app_errs = approve_sales_invoice(s, ftr, user_id=admin_id)
        assert ok_app and not app_errs
        ftr_id = ftr.id

        # 2) 10.000 USD tahsilat @ 43,5000 kur (Sözleşme / fiili tahsilat kuru)
        hrk, h_errs = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_id),
                "islem_alt_tipi": "TAHSILAT",
                "tarih": "2026-12-15",
                "tutar": "10000,00",
                "para_birimi": "USD",
                "sozlesme_kuru_mu": "1",
                "uygulanan_kur": "43,5000",
                "kasa_banka_hesap_id": str(banka_usd_id),
                "kapatilacak_belge": f"FATURA:{ftr_id}",
                "belge_no": "THS-10000",
                "kur_farkina_tabi": "1",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not h_errs and hrk is not None
        hrk_id = hrk.id

        # 3) Kur farkı hesaplaması: (43,5000 - 42,0000) * 10.000 = +15.000,00 TRY (BIZ_KESERIZ)
        cari = s.get(Cariler, cari_id)
        calc = calculate_kur_farki(
            s,
            firma_id=firma_id,
            cari=cari,
            para_birimi="USD",
            yontem="KAPANAN",
        )
        assert len(calc["rows"]) == 1
        row = calc["rows"][0]
        assert row["fark_try"] == Decimal("15000.00")
        assert calc["net_fark_try"] == Decimal("15000.00")
        assert calc["genel_try"] == Decimal("15000.00")
        assert calc["yon_karari"] == "BIZ_KESERIZ"
        row_key = row["row_key"]

    client = kur_farki_env["app"].test_client()

    # 4) Kur farkı ekranı 200 OK ve 15.000,00 TRY tutarını göstermeli
    kf_page = client.get(f"/cari/{cari_id}/kur-farki?para_birimi=USD&yontem=KAPANAN")
    assert kf_page.status_code == 200
    assert "15.000,00 TRY" in kf_page.get_data(as_text=True)

    # 5) Tek tıkla Kur Farkı Faturası oluştur & onayla
    post_resp = client.post(
        "/cari/kur-farki/uygula",
        data={
            "cari_id": str(cari_id),
            "para_birimi": "USD",
            "yontem": "KAPANAN",
            "selected_rows": [row_key],
            "fatura_tarihi": "2026-12-15",
            "onay_modu": "ONAYLI",
            "kdv_orani": "0",
            "kdv_modu": "HARIC",
        },
        follow_redirects=True,
    )
    assert post_resp.status_code == 200
    assert "Kur Farkı Faturası" in post_resp.get_data(as_text=True)

    with Session() as s:
        # KUR_FARKI satış faturası oluşmuş olmalı
        kf_ftr = s.scalar(select(Faturalar).where(Faturalar.fatura_tipi == "KUR_FARKI"))
        assert kf_ftr is not None
        assert kf_ftr.para_birimi == "TRY"
        assert kf_ftr.genel_toplam == Decimal("15000.00")
        assert kf_ftr.durum == "ONAYLANDI"
        assert kf_ftr.kur_farkina_tabi is False

        # Müşterinin TRY bakiyesi 15.000,00 TRY BORÇLU olmalı
        assert _get_net(s, firma_id, cari_id, "TRY") == Decimal("15000.00")

        # Kaynak tahsilat kur_farki_islendi=True olmalı -> tekrar hesaplanmamalı!
        src_hrk = s.get(CariHareketleri, hrk_id)
        assert src_hrk is not None and src_hrk.kur_farki_islendi is True

        cari = s.get(Cariler, cari_id)
        calc_again = calculate_kur_farki(
            s,
            firma_id=firma_id,
            cari=cari,
            para_birimi="USD",
            yontem="KAPANAN",
        )
        assert len(calc_again["rows"]) == 0
        assert calc_again["net_fark_try"] == Decimal("0.00")

        # Denetim kaydı yazılmış olmalı
        aud = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "CARI",
                DenetimKayitlari.belge_kodu == kf_ftr.fatura_no,
            )
        )
        assert aud is not None


def test_kur_farki_exempt_flag_excludes_invoice_and_payment_and_shows_badge(kur_farki_env):
    """kur_farkina_tabi=False işaretli fatura veya tahsilat hesaplamaya girmez ve 'Kur Farkı Muaf' rozeti gösterir."""
    Session = kur_farki_env["session_factory"]
    firma_id = kur_farki_env["firma_id"]
    admin_id = kur_farki_env["admin_id"]
    cari_id = kur_farki_env["ihracat_id"]
    banka_usd_id = kur_farki_env["banka_usd_id"]

    with Session() as s:
        # 1) Kur farkından MUAF fatura (kur_farkina_tabi=False) + normal tahsilat
        ftr_muaf, errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(cari_id),
                "fatura_tarihi": "2026-12-01",
                "para_birimi": "USD",
                "kur": "40,0000",
                "kur_farkina_tabi_present": "1",
                # kur_farkina_tabi işaretlenmedi -> False
            },
            lines=[
                {"aciklama": "MUAF PLAKA", "miktar": "100,000", "birim": "M2", "birim_fiyat": "50,0000"}
            ],
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs and ftr_muaf is not None and ftr_muaf.kur_farkina_tabi is False
        ok_a, _ = approve_sales_invoice(s, ftr_muaf, user_id=admin_id)
        assert ok_a

        hrk1, e1 = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_id),
                "islem_alt_tipi": "TAHSILAT",
                "tarih": "2026-12-15",
                "tutar": "5000,00",
                "para_birimi": "USD",
                "sozlesme_kuru_mu": "1",
                "uygulanan_kur": "44,0000",
                "kasa_banka_hesap_id": str(banka_usd_id),
                "kapatilacak_belge": f"FATURA:{ftr_muaf.id}",
                "kur_farkina_tabi": "1",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not e1 and hrk1 is not None

        # 2) Kur farkına TABİ fatura + kur farkından MUAF tahsilat
        ftr_tabi, e2 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(cari_id),
                "fatura_tarihi": "2026-12-02",
                "para_birimi": "USD",
                "kur": "40,0000",
                "kur_farkina_tabi": "1",
            },
            lines=[
                {"aciklama": "NORMAL PLAKA", "miktar": "100,000", "birim": "M2", "birim_fiyat": "40,0000"}
            ],
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not e2 and ftr_tabi is not None and ftr_tabi.kur_farkina_tabi is True
        ok_b, _ = approve_sales_invoice(s, ftr_tabi, user_id=admin_id)
        assert ok_b

        hrk_muaf, e3 = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_id),
                "islem_alt_tipi": "TAHSILAT",
                "tarih": "2026-12-15",
                "tutar": "4000,00",
                "para_birimi": "USD",
                "sozlesme_kuru_mu": "1",
                "uygulanan_kur": "44,0000",
                "kasa_banka_hesap_id": str(banka_usd_id),
                "kapatilacak_belge": f"FATURA:{ftr_tabi.id}",
                "kur_farkina_tabi_present": "1",
                # kur_farkina_tabi işaretlenmedi -> False
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not e3 and hrk_muaf is not None and hrk_muaf.kur_farkina_tabi is False

        # Her iki eşleşme de muaf olduğu için 0 satır dönmeli!
        cari = s.get(Cariler, cari_id)
        calc = calculate_kur_farki(
            s,
            firma_id=firma_id,
            cari=cari,
            para_birimi="USD",
            yontem="KAPANAN",
        )
        assert len(calc["rows"]) == 0
        assert calc["exempt_invoice_count"] == 1
        assert calc["exempt_hareket_count"] >= 1

    # Liste ekranlarında "Kur Farkı Muaf" rozeti görünmeli
    client = kur_farki_env["app"].test_client()
    assert "Kur Farkı Muaf" in client.get("/fatura/").get_data(as_text=True)
    assert "Kur Farkı Muaf" in client.get(f"/cari/{cari_id}").get_data(as_text=True)


def test_kur_farki_unfavorable_counterparty_kdv_and_open_balance_valuation(kur_farki_env):
    """Aleyhte kur farkında (yurt içi %20 KDV) karşı taraf alacağı + dönem sonu açık bakiye değerlemesi."""
    Session = kur_farki_env["session_factory"]
    firma_id = kur_farki_env["firma_id"]
    admin_id = kur_farki_env["admin_id"]
    cari_id = kur_farki_env["yurtici_id"]
    banka_usd_id = kur_farki_env["banka_usd_id"]

    with Session() as s:
        # 1) 5.000 USD yurt içi fatura @ 43,0000 + 5.000 USD tahsilat @ 41,0000 -> -10.000 TRY (KARSI_KESER)
        ftr1, e1 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(cari_id),
                "fatura_tarihi": "2026-12-01",
                "para_birimi": "USD",
                "kur": "43,0000",
                "kdv_orani": "0",
            },
            lines=[{"aciklama": "BLOK", "miktar": "100,000", "birim": "M2", "birim_fiyat": "50,0000"}],
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not e1 and ftr1 is not None
        approve_sales_invoice(s, ftr1, user_id=admin_id)

        hrk, e2 = create_cari_hareket_full(
            s,
            {
                "cari_id": str(cari_id),
                "islem_alt_tipi": "TAHSILAT",
                "tarih": "2026-12-10",
                "tutar": "5000,00",
                "para_birimi": "USD",
                "sozlesme_kuru_mu": "1",
                "uygulanan_kur": "41,0000",
                "kasa_banka_hesap_id": str(banka_usd_id),
                "kapatilacak_belge": f"FATURA:{ftr1.id}",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not e2 and hrk is not None

        # 2) Ayrıca açık kalan 2.000 USD fatura @ 42,0000 (dönem sonu değerleme testi için)
        ftr_open, e3 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(cari_id),
                "fatura_tarihi": "2026-12-05",
                "para_birimi": "USD",
                "kur": "42,0000",
                "kdv_orani": "0",
            },
            lines=[{"aciklama": "AÇIK PLAKA", "miktar": "40,000", "birim": "M2", "birim_fiyat": "50,0000"}],
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not e3 and ftr_open is not None
        approve_sales_invoice(s, ftr_open, user_id=admin_id)

        cari = s.get(Cariler, cari_id)
        calc_kpn = calculate_kur_farki(
            s,
            firma_id=firma_id,
            cari=cari,
            para_birimi="USD",
            yontem="KAPANAN",
            kdv_orani=Decimal("20.00"),
            kdv_modu="HARIC",
        )
        assert calc_kpn["yon_karari"] == "KARSI_KESER"
        assert calc_kpn["net_fark_try"] == Decimal("-10000.00")
        assert calc_kpn["matrah_try"] == Decimal("10000.00")
        assert calc_kpn["kdv_try"] == Decimal("2000.00")
        assert calc_kpn["genel_try"] == Decimal("12000.00")
        kpn_key = calc_kpn["rows"][0]["row_key"]

        # Dönem sonu açık bakiye değerlemesi @ 44,0000 -> (44 - 42) * 2000 = +4.000,00 TRY
        calc_open = calculate_kur_farki(
            s,
            firma_id=firma_id,
            cari=cari,
            para_birimi="USD",
            yontem="ACIK_BAKIYE",
            manuel_kur=Decimal("44.0000"),
            kdv_orani=Decimal("0.00"),
        )
        assert len(calc_open["rows"]) == 1
        assert calc_open["net_fark_try"] == Decimal("4000.00")

    client = kur_farki_env["app"].test_client()
    assert client.get("/cari/kur-farki").status_code == 200

    # Karşı taraf faturasını işle -> cariye 12.000,00 TRY ALACAK (KUR_FARKI_ALACAK) yazılmalı
    r_karsi = client.post(
        "/cari/kur-farki/uygula",
        data={
            "cari_id": str(cari_id),
            "para_birimi": "USD",
            "yontem": "KAPANAN",
            "selected_rows": [kpn_key],
            "kdv_orani": "20",
            "kdv_modu": "HARIC",
            "fatura_tarihi": "2026-12-15",
            "karsi_fatura_no": "GIB202600001",
        },
        follow_redirects=True,
    )
    assert r_karsi.status_code == 200
    with Session() as s:
        assert _get_net(s, firma_id, cari_id, "TRY") == Decimal("-12000.00")
        ch_al = s.scalar(
            select(CariHareketleri).where(
                CariHareketleri.cari_id == cari_id,
                CariHareketleri.islem_alt_tipi == "KUR_FARKI_ALACAK",
            )
        )
        assert ch_al is not None and ch_al.belge_no == "GIB202600001" and ch_al.alacak == Decimal("12000.00")
