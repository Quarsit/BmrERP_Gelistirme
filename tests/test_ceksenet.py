"""Çek & Senet Yönetimi (modules/ceksenet/) kapsamlı entegrasyon testleri.

Doğrulanan iş kuralları:
1. 100 TL satış faturası + 100 TL alınan çek -> cari bakiye 0; çek KARŞILIKSIZ işaretlendiğinde
   müşteriye 100 TL BORÇ (Karşılıksız Çek) açılarak bakiye tekrar 100 TL Borçlu olur, ekstre & denetim izi yazılır.
2. Portföydeki çekin tedarikçiye CİRO edilmesi ve ciro edilen çek karşılıksız çıktığında
   hem müşterinin hem ciro edilen tedarikçinin bakiyelerinin atomik terslenmesi.
3. Vadesinde Tahsil Edildi / Ödendi yapıldığında Kasa/Banka bakiyesinin güncellenmesi (cari bakiye değişmeden,
   KMH korumasıyla), İade/İptal geri alımı, Cari Hareket modalından otomatik portföy kaydı,
   7-gün vade KPI'sı, Launchpad 3-gün uyarı bandı ve Excel/PDF dışa aktarım.
"""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.accounting import create_cari_hareket
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    CariFirmaBakiyeleri,
    CariHareketleri,
    Cariler,
    CekKocanlari,
    CekSenetHareketleri,
    CekSenetler,
    DenetimKayitlari,
    DovizKurlari,
    Firmalar,
    KasaBanka,
    Kullanicilar,
)
from modules.ceksenet.services import (
    compute_kocan_stats,
    create_cek_kocani,
    create_cek_senet,
    get_cek_senet_kpi_summary,
)


@pytest.fixture()
def ceksenet_env(monkeypatch):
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

        s.add(
            DovizKurlari(
                tarih=date.today(),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        banka_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-TRY-CS",
            hesap_adi="GARANTİ BBVA TL",
            hesap_tipi="Banka",
            para_birimi="TRY",
            banka_adi="GARANTİ BBVA",
            sube_adi="DENİZLİ TİCARİ",
            sube_kodu="0412",
            hesap_no="6298741",
            iban="TR320006200041200006298741",
            guncel_bakiye=Decimal("1000.00"),
            kmh_limiti=Decimal("500.00"),
            cek_kullanimi_var=True,
            aktif=True,
        )
        banka_no_cek = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-EUR-NOCEK",
            hesap_adi="AKBANK EUR (ÇEKSİZ)",
            hesap_tipi="Banka",
            para_birimi="EUR",
            banka_adi="AKBANK",
            sube_adi="DENİZLİ",
            guncel_bakiye=Decimal("500.00"),
            kmh_limiti=Decimal("0.00"),
            cek_kullanimi_var=False,
            aktif=True,
        )
        kasa_try = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KSA-TRY-CS",
            hesap_adi="MERKEZ TL KASA",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("200.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        musteri = Cariler(
            cari_kodu="CRI-CS-MUS",
            unvan="ANADOLU MERMER İNŞAAT A.Ş.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            sehir="DENİZLİ",
            para_birimi="TRY",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="CRI-CS-TED",
            unvan="EGE BLOK OCAKÇILIK LTD.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="AFYON",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([banka_try, banka_no_cek, kasa_try, musteri, tedarikci])
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "banka_try_id": banka_try.id,
            "banka_no_cek_id": banka_no_cek.id,
            "kasa_try_id": kasa_try.id,
            "musteri_id": musteri.id,
            "tedarikci_id": tedarikci.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def _get_net_balance(session, firma_id: int, cari_id: int, pb: str = "TRY") -> Decimal:
    row = session.scalar(
        select(CariFirmaBakiyeleri).where(
            CariFirmaBakiyeleri.firma_id == firma_id,
            CariFirmaBakiyeleri.cari_id == cari_id,
            CariFirmaBakiyeleri.para_birimi == pb,
        )
    )
    return Decimal(row.net_bakiye) if row is not None else Decimal("0.00")


def test_invoice_check_and_bounced_check_restores_customer_debt(ceksenet_env):
    """100 TL satış faturası + 100 TL alınan çek = 0; Karşılıksız -> müşteri tekrar 100 TL BORÇLU."""
    Session = ceksenet_env["session_factory"]
    firma_id = ceksenet_env["firma_id"]
    musteri_id = ceksenet_env["musteri_id"]
    admin_id = ceksenet_env["admin_id"]
    today = date.today()

    with Session() as s:
        # 1) 100,00 TRY Satış Faturası (Müşteri 100,00 TRY Borçlu)
        create_cari_hareket(
            s,
            firma_id=firma_id,
            cari_id=musteri_id,
            tarih=today,
            hareket_tipi="SATIS_FATURASI",
            islem_alt_tipi="SATIS_FATURASI",
            yon="BORC",
            belge_no="FTR-2026-100",
            aciklama="Satış Faturası #FTR-2026-100",
            para_birimi="TRY",
            borc=Decimal("100.00"),
            alacak=Decimal("0.00"),
            olusturan_id=admin_id,
        )
        s.commit()
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("100.00")

        # 2) 100,00 TRY Alınan Çek -> Müşteri bakiyesi 0,00 TRY olur
        cek, errs = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "ALINAN",
                "belge_no": "CHK-100100",
                "kesideci_cari_id": str(musteri_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=15)).isoformat(),
                "tutar": "100,00",
                "para_birimi": "TRY",
                "banka_adi": "İŞ BANKASI",
                "sube_adi": "DENİZLİ",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs and cek is not None
        assert cek.durum == "PORTFOYDE"
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("0.00")
        cek_id = cek.id

    # 3) HTTP POST ile Karşılıksız İşaretle
    client = ceksenet_env["app"].test_client()
    # Kısa gerekçe reddedilmeli
    resp_short = client.post(
        f"/ceksenet/{cek_id}/karsiliksiz",
        data={"gerekce": "yok"},
        follow_redirects=True,
    )
    assert resp_short.status_code == 200
    assert "en az 5 karakter" in resp_short.get_data(as_text=True)

    resp_ok = client.post(
        f"/ceksenet/{cek_id}/karsiliksiz",
        data={"gerekce": "Banka hesabında bakiye yetersiz, karşılıksız kaşesi vuruldu"},
        follow_redirects=True,
    )
    assert resp_ok.status_code == 200
    assert "KARŞILIKSIZ" in resp_ok.get_data(as_text=True)

    with Session() as s:
        cek_after = s.get(CekSenetler, cek_id)
        assert cek_after is not None and cek_after.durum == "KARSILIKSIZ"
        # Müşteri bakiyesi tekrar 100,00 TRY BORÇLU olmalı!
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("100.00")

        bounce_ch = s.scalar(
            select(CariHareketleri).where(
                CariHareketleri.cari_id == musteri_id,
                CariHareketleri.islem_alt_tipi == "KARSILIKSIZ_CEK",
            )
        )
        assert bounce_ch is not None
        assert bounce_ch.yon == "BORC"
        assert bounce_ch.borc == Decimal("100.00")
        assert "Karşılıksız Çek: CHK-100100 - İŞ BANKASI" in bounce_ch.aciklama

        # Tarihçe ve Denetim kaydı yazılmış olmalı
        hist_states = [
            h.yeni_durum
            for h in s.scalars(
                select(CekSenetHareketleri).where(CekSenetHareketleri.cek_senet_id == cek_id)
            ).all()
        ]
        assert "PORTFOYDE" in hist_states and "KARSILIKSIZ" in hist_states

        audit = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "CEK_SENET",
                DenetimKayitlari.islem_turu == "KARSILIKSIZ",
                DenetimKayitlari.belge_kodu == cek_after.portfoy_no,
            )
        )
        assert audit is not None

    # 4) Cari Ekstrede karşılıksız çek satırı görünmeli
    ekstre_resp = client.get(f"/cari/{musteri_id}/ekstre")
    assert ekstre_resp.status_code == 200
    ekstre_html = ekstre_resp.get_data(as_text=True)
    assert "CHK-100100" in ekstre_html
    assert "Karşılıksız Çek" in ekstre_html


def test_endorsement_and_bounced_endorsed_check_reverses_both_caris(ceksenet_env):
    """Portföydeki çekin tedarikçiye cirosu ve ciro edilen çek karşılıksız çıktığında her iki carinin terslenmesi."""
    Session = ceksenet_env["session_factory"]
    firma_id = ceksenet_env["firma_id"]
    musteri_id = ceksenet_env["musteri_id"]
    tedarikci_id = ceksenet_env["tedarikci_id"]
    admin_id = ceksenet_env["admin_id"]
    today = date.today()

    with Session() as s:
        # Tedarikçiye 500 TRY borcumuz var (ALACAK -> net -500)
        create_cari_hareket(
            s,
            firma_id=firma_id,
            cari_id=tedarikci_id,
            tarih=today,
            hareket_tipi="ALIS_FATURASI",
            islem_alt_tipi="ALIS_FATURASI",
            yon="ALACAK",
            belge_no="ALS-500",
            aciklama="Blok alış faturası",
            para_birimi="TRY",
            borc=Decimal("0.00"),
            alacak=Decimal("500.00"),
            olusturan_id=admin_id,
        )
        s.commit()
        assert _get_net_balance(s, firma_id, tedarikci_id, "TRY") == Decimal("-500.00")

        # Müşteriden 500 TRY alınan çek -> müşteri net -500
        cek, errs = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "ALINAN",
                "belge_no": "CHK-CIRO-500",
                "kesideci_cari_id": str(musteri_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=20)).isoformat(),
                "tutar": "500,00",
                "para_birimi": "TRY",
                "banka_adi": "AKBANK",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs and cek is not None
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("-500.00")
        cek_id = cek.id

    client = ceksenet_env["app"].test_client()

    # 1) Çeki tedarikçiye ciro et -> tedarikçi borcumuz 0 olmalı
    r_ciro = client.post(
        f"/ceksenet/{cek_id}/ciro",
        data={"ciro_cari_id": str(tedarikci_id), "aciklama": "Ocak borcuna mahsuben ciro"},
        follow_redirects=True,
    )
    assert r_ciro.status_code == 200
    with Session() as s:
        cek_ciro = s.get(CekSenetler, cek_id)
        assert cek_ciro is not None and cek_ciro.durum == "CIRO_EDILDI"
        assert cek_ciro.ciro_cari_id == tedarikci_id
        assert _get_net_balance(s, firma_id, tedarikci_id, "TRY") == Decimal("0.00")

    # 2) Ciro edilen çek karşılıksız çıkınca:
    #    - Müşteriye +500 BORÇ -> müşteri net -500 + 500 = 0,00
    #    - Tedarikçiye +500 ALACAK -> tedarikçi net 0 - 500 = -500,00 (borcumuz geri yüklenir)
    r_bounce = client.post(
        f"/ceksenet/{cek_id}/karsiliksiz",
        data={"gerekce": "Ciro edilen müşteri çeki bankadan karşılıksız döndü"},
        follow_redirects=True,
    )
    assert r_bounce.status_code == 200
    with Session() as s:
        cek_b = s.get(CekSenetler, cek_id)
        assert cek_b is not None and cek_b.durum == "KARSILIKSIZ"
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("0.00")
        assert _get_net_balance(s, firma_id, tedarikci_id, "TRY") == Decimal("-500.00")

        ciro_rev = s.scalar(
            select(CariHareketleri).where(
                CariHareketleri.cari_id == tedarikci_id,
                CariHareketleri.islem_alt_tipi == "CIRO_CEK_IADE",
            )
        )
        assert ciro_rev is not None and ciro_rev.alacak == Decimal("500.00")


def test_settle_collected_paid_return_cari_modal_kpis_and_launchpad_alert(ceksenet_env):
    """Tahsil/Ödeme banka bakiyesi & KMH koruması, İade geri alımı, Cari modal bağlantısı, KPI ve Launchpad uyarısı."""
    Session = ceksenet_env["session_factory"]
    firma_id = ceksenet_env["firma_id"]
    musteri_id = ceksenet_env["musteri_id"]
    tedarikci_id = ceksenet_env["tedarikci_id"]
    banka_try_id = ceksenet_env["banka_try_id"]
    admin_id = ceksenet_env["admin_id"]
    today = date.today()

    client = ceksenet_env["app"].test_client()

    # 1) Vadesi 2 gün sonra olan Alınan Çek (7 gün KPI + Launchpad 3 gün uyarısına girmeli)
    with Session() as s:
        cek_soon, errs = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "ALINAN",
                "belge_no": "CHK-SOON-300",
                "kesideci_cari_id": str(musteri_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=2)).isoformat(),
                "tutar": "300,00",
                "para_birimi": "TRY",
                "banka_adi": "YAPI KREDİ",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs and cek_soon is not None
        soon_id = cek_soon.id

        # KPI kontrolü
        kpi = get_cek_senet_kpi_summary(s, firma_id=firma_id, today=today)
        assert kpi["portfoy_alinan_count"] == 1
        assert kpi["portfoy_alinan"]["TRY"] == Decimal("300.00")
        assert kpi["yaklasan_7_count"] == 1
        assert kpi["yaklasan_3_count"] == 1

    # Launchpad'de 3 gün içi uyarı bandı, Muhasebe & Finans Hub'ında Çek & Senetler kartı görünmeli
    lp = client.get("/")
    assert lp.status_code == 200
    lp_html = lp.get_data(as_text=True)
    assert "Çek &amp; Senet Vade Hatırlatması" in lp_html
    hub_muh = client.get("/hub/muhasebe-finans")
    assert hub_muh.status_code == 200
    hub_muh_html = hub_muh.get_data(as_text=True)
    assert "Çek &amp; Senetler" in hub_muh_html or "Çek & Senetler" in hub_muh_html

    # Bankaya Tahsile Ver -> Tahsil Et (Banka 1000 -> 1300 TRY, müşteri cari bakiyesi -300 değişmez)
    r_bank = client.post(
        f"/ceksenet/{soon_id}/bankaya-ver",
        data={"kasa_banka_hesap_id": str(banka_try_id)},
        follow_redirects=True,
    )
    assert r_bank.status_code == 200
    r_settle = client.post(
        f"/ceksenet/{soon_id}/tahsil-ode",
        data={"kasa_banka_hesap_id": str(banka_try_id)},
        follow_redirects=True,
    )
    assert r_settle.status_code == 200

    with Session() as s:
        assert s.get(CekSenetler, soon_id).durum == "TAHSIL_EDILDI"
        assert s.get(KasaBanka, banka_try_id).guncel_bakiye == Decimal("1300.00")
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("-300.00")

    # 2) Verilen Senet (1600 TRY -> Banka 1300 + KMH 500 = 1800 limit içinde ödenebilir)
    with Session() as s:
        verilen, errs_v = create_cek_senet(
            s,
            {
                "evrak_turu": "SENET",
                "yon": "VERILEN",
                "belge_no": "SNT-VER-1600",
                "kesideci_cari_id": str(tedarikci_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=5)).isoformat(),
                "tutar": "1600,00",
                "para_birimi": "TRY",
                "kasa_banka_hesap_id": str(banka_try_id),
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs_v and verilen is not None
        verilen_id = verilen.id
        assert _get_net_balance(s, firma_id, tedarikci_id, "TRY") == Decimal("1600.00")

    r_pay = client.post(
        f"/ceksenet/{verilen_id}/tahsil-ode",
        data={"kasa_banka_hesap_id": str(banka_try_id)},
        follow_redirects=True,
    )
    assert r_pay.status_code == 200
    with Session() as s:
        assert s.get(CekSenetler, verilen_id).durum == "ODENDI"
        assert s.get(KasaBanka, banka_try_id).guncel_bakiye == Decimal("-300.00")

    # 3) Cari Hareket modalından ALINAN_CEK girişi otomatik CekSenetler kaydı açmalı + İade geri alımı
    r_cari = client.post(
        "/cari/hareket/kaydet",
        data={
            "cari_id": str(musteri_id),
            "islem_alt_tipi": "ALINAN_CEK",
            "tarih": today.isoformat(),
            "vade_tarihi": (today + timedelta(days=25)).isoformat(),
            "tutar": "250,00",
            "para_birimi": "TRY",
            "belge_no": "CHK-CARI-250",
            "cek_evrak_turu": "CEK",
            "cek_banka_adi": "ZİRAAT BANKASI",
            "cek_sube_adi": "MERKEZ",
        },
        follow_redirects=True,
    )
    assert r_cari.status_code == 200
    with Session() as s:
        auto_cek = s.scalar(select(CekSenetler).where(CekSenetler.belge_no == "CHK-CARI-250"))
        assert auto_cek is not None
        assert auto_cek.durum == "PORTFOYDE"
        assert auto_cek.banka_adi == "ZİRAAT BANKASI"
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("-550.00")
        auto_cek_id = auto_cek.id

    # İade / İptal ile ilk cari hareket geri alınmalı (-550 -> -300)
    r_ret = client.post(
        f"/ceksenet/{auto_cek_id}/iptal-iade",
        data={"hedef_durum": "IADE_EDILDI", "gerekce": "Müşterinin talebiyle evrak iade edildi"},
        follow_redirects=True,
    )
    assert r_ret.status_code == 200
    with Session() as s:
        assert s.get(CekSenetler, auto_cek_id).durum == "IADE_EDILDI"
        assert _get_net_balance(s, firma_id, musteri_id, "TRY") == Decimal("-300.00")

    # 4) Liste, Yeni, Detay, Excel ve PDF sayfaları 200 OK dönmeli
    assert client.get("/ceksenet/").status_code == 200
    assert client.get("/ceksenet/yeni").status_code == 200
    assert client.get(f"/ceksenet/{soon_id}").status_code == 200

    ex = client.get("/ceksenet/export?format=excel")
    assert ex.status_code == 200 and "spreadsheetml" in ex.content_type
    wb = load_workbook(io.BytesIO(ex.data))
    ws = wb.active
    assert ws is not None
    cells = [str(c) for row in ws.iter_rows(values_only=True) for c in row if c is not None]
    assert any("CHK-SOON-300" in c for c in cells)

    pf = client.get("/ceksenet/export?format=pdf")
    assert pf.status_code == 200 and pf.data.startswith(b"%PDF-")


def test_form_dynamic_bank_rules_verilen_cek_alinan_cek_and_senet(ceksenet_env):
    """Verilen Çek kendi banka hesabından otomatik doldurma, Alınan Çek zorunlu banka ve Senet bankasız kayıt."""
    Session = ceksenet_env["session_factory"]
    firma_id = ceksenet_env["firma_id"]
    musteri_id = ceksenet_env["musteri_id"]
    tedarikci_id = ceksenet_env["tedarikci_id"]
    banka_try_id = ceksenet_env["banka_try_id"]
    kasa_try_id = ceksenet_env["kasa_try_id"]
    admin_id = ceksenet_env["admin_id"]
    today = date.today()

    client = ceksenet_env["app"].test_client()

    # 1) Yeni Çek/Senet formu HTML kontrolleri
    form_resp = client.get("/ceksenet/yeni")
    assert form_resp.status_code == 200
    form_html = form_resp.get_data(as_text=True)
    assert "Alınan Cari (Müşteri / Borçlu)" in form_html
    assert "Çekin Kesildiği Kendi Bankamız" in form_html
    assert 'name="hesap_no"' not in form_html
    assert "/ceksenet/static/ceksenet/ceksenet.js" in form_html
    # Kendi banka seçicisinde yalnızca çek kullanımı açık banka listelenmeli (Kasa ve çeksiz banka hariç)
    assert "GARANTİ BBVA TL" in form_html
    assert "MERKEZ TL KASA" not in form_html
    assert "AKBANK EUR (ÇEKSİZ)" not in form_html

    with Session() as s:
        # 2) Verilen Çek: Kasa seçilirse veya banka seçilmezse reddedilmeli
        bad_kasa, errs_kasa = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "VERILEN",
                "belge_no": "CHK-VER-BAD1",
                "kesideci_cari_id": str(tedarikci_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=30)).isoformat(),
                "tutar": "400,00",
                "para_birimi": "TRY",
                "kasa_banka_hesap_id": str(kasa_try_id),
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert bad_kasa is None and any("banka hesabınızı" in e for e in errs_kasa)

        # Verilen Çek: Koçan olmadan kesilemez
        no_koc, errs_nk = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "VERILEN",
                "belge_no": "CHK-VER-NOKOC",
                "kesideci_cari_id": str(tedarikci_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=30)).isoformat(),
                "tutar": "400,00",
                "para_birimi": "TRY",
                "kasa_banka_hesap_id": str(banka_try_id),
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert no_koc is None and any("çek koçanı" in e for e in errs_nk)

        # Banka için TRY koçanı tanımla ve Verilen Çek kes -> banka/şube/hesap no otomatik dolmalı
        koc_try, errs_kt = create_cek_kocani(
            s,
            {
                "kasa_banka_hesap_id": str(banka_try_id),
                "kocan_adi": "TEST TRY KOÇANI",
                "para_birimi": "TRY",
                "baslangic_no": "0001001",
                "yaprak_sayisi": "10",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs_kt and koc_try is not None

        ver_cek, errs_vc = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "VERILEN",
                "belge_no": "0001001",
                "kesideci_cari_id": str(tedarikci_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=30)).isoformat(),
                "tutar": "400,00",
                "para_birimi": "TRY",
                "kasa_banka_hesap_id": str(banka_try_id),
                "kocan_id": str(koc_try.id),
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs_vc and ver_cek is not None
        assert ver_cek.kasa_banka_hesap_id == banka_try_id
        assert ver_cek.kocan_id == koc_try.id
        assert ver_cek.banka_adi == "GARANTİ BBVA"
        assert ver_cek.sube_adi == "DENİZLİ TİCARİ"
        assert ver_cek.hesap_no == "6298741"

        # 3) Alınan Çek: banka_adi boşsa reddedilmeli; doluysa kendi banka hesabı olmadan kaydedilmeli
        bad_al, errs_al = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "ALINAN",
                "belge_no": "CHK-AL-BAD1",
                "kesideci_cari_id": str(musteri_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=20)).isoformat(),
                "tutar": "250,00",
                "para_birimi": "TRY",
                "banka_adi": "",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert bad_al is None and any("çek bankası zorunludur" in e for e in errs_al)

        ok_al, errs_al_ok = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "ALINAN",
                "belge_no": "CHK-AL-OK1",
                "kesideci_cari_id": str(musteri_id),
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=20)).isoformat(),
                "tutar": "250,00",
                "para_birimi": "TRY",
                "banka_adi": "VAKIFBANK",
                "sube_adi": "ÇINAR",
                "kasa_banka_hesap_id": str(banka_try_id),  # Alınan çekte yok sayılmalı
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert not errs_al_ok and ok_al is not None
        assert ok_al.banka_adi == "VAKIFBANK"
        assert ok_al.sube_adi == "ÇINAR"
        assert ok_al.kasa_banka_hesap_id is None
        assert ok_al.hesap_no is None

        # 4) Senet (Alınan & Verilen): banka alanları olmadan hatasız kaydedilmeli
        for snt_yon, snt_cari, snt_no in [
            ("ALINAN", musteri_id, "SNT-AL-1"),
            ("VERILEN", tedarikci_id, "SNT-VER-1"),
        ]:
            snt, errs_s = create_cek_senet(
                s,
                {
                    "evrak_turu": "SENET",
                    "yon": snt_yon,
                    "belge_no": snt_no,
                    "kesideci_cari_id": str(snt_cari),
                    "duzenleme_tarihi": today.isoformat(),
                    "vade_tarihi": (today + timedelta(days=45)).isoformat(),
                    "tutar": "150,00",
                    "para_birimi": "TRY",
                    "banka_adi": "YOKSAYILMALI",
                    "kasa_banka_hesap_id": str(banka_try_id),
                },
                firma_id=firma_id,
                user_id=admin_id,
            )
            assert not errs_s and snt is not None
            assert snt.banka_adi is None
            assert snt.sube_adi is None
            assert snt.hesap_no is None
            assert snt.kasa_banka_hesap_id is None


def test_checkbook_numbering_zayi_and_verilen_cek_workflow(ceksenet_env):
    """Banka çek kullanımı onayı, 25 yapraklı koçan (0003850), Verilen Çek kesiminde 24/0003851 ve zayi yaprak."""
    Session = ceksenet_env["session_factory"]
    firma_id = ceksenet_env["firma_id"]
    tedarikci_id = ceksenet_env["tedarikci_id"]
    banka_try_id = ceksenet_env["banka_try_id"]
    banka_no_cek_id = ceksenet_env["banka_no_cek_id"]
    admin_id = ceksenet_env["admin_id"]
    today = date.today()

    client = ceksenet_env["app"].test_client()

    # 1) Kasa/Banka listesinde çek kullanımı aktif bankada "Çek Karneli" rozeti görünmeli
    kb_list_resp = client.get("/master-data/kasa-banka")
    assert kb_list_resp.status_code == 200
    assert "Çek Karneli" in kb_list_resp.get_data(as_text=True)

    # Çek kullanımı kapalı bankada koçan tanımlama reddedilmeli
    with Session() as s:
        bad_koc, bad_errs = create_cek_kocani(
            s,
            {
                "kasa_banka_hesap_id": str(banka_no_cek_id),
                "kocan_adi": "ÇEKSİZ BANKA KOÇANI",
                "baslangic_no": "0001000",
                "yaprak_sayisi": "10",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert bad_koc is None and any("Çek kullanımı var" in e for e in bad_errs)

    # 2) Çek kullanımı aktif bankaya 25 yapraklı USD (0003850) çek koçanı tanımla
    r_koc = client.post(
        "/ceksenet/kocanlar",
        data={
            "kasa_banka_hesap_id": str(banka_try_id),
            "kocan_adi": "GARANTİ TİCARİ USD 25 YAPRAK - 2026/1",
            "para_birimi": "USD",
            "seri_oneki": "",
            "baslangic_no": "0003850",
            "yaprak_sayisi": "25",
            "teslim_alma_tarihi": today.isoformat(),
        },
        follow_redirects=True,
    )
    assert r_koc.status_code == 200
    koc_html = r_koc.get_data(as_text=True)
    assert "GARANTİ TİCARİ USD 25 YAPRAK" in koc_html
    assert "USD" in koc_html

    with Session() as s:
        kocan = s.scalar(select(CekKocanlari).where(CekKocanlari.baslangic_no == "0003850"))
        assert kocan is not None
        assert kocan.para_birimi == "USD"
        st0 = compute_kocan_stats(s, kocan)
        assert st0["toplam_yaprak"] == 25
        assert st0["kalan_yaprak"] == 25
        assert st0["siradaki_yaprak_no"] == "0003850"
        assert st0["son_yaprak_no"] == "0003874"
        kocan_id = kocan.id

    # 3) VERILEN + CEK formu kontrolleri: Para Birimi serbest, belge_no readonly, kaskad Banka + Koçan JSON'u
    v_form = client.get(f"/ceksenet/yeni?evrak_turu=CEK&yon=VERILEN&banka_id={banka_try_id}&kocan_id={kocan_id}")
    assert v_form.status_code == 200
    v_html = v_form.get_data(as_text=True)
    assert "Verilen Cari (Tedarikçi / Alacaklı)" in v_html
    assert "Verilen Evrakı Kaydet" in v_html
    assert "readonly" in v_html
    assert 'id="csBankaData"' in v_html
    assert 'id="csKocanData"' in v_html
    assert '"para_birimi": "USD"' in v_html
    assert "0003850" in v_html
    assert "GARANTİ BBVA TL" in v_html
    assert "AKBANK EUR (ÇEKSİZ)" not in v_html

    # Aynı bankaya bir de TRY koçanı tanımla -> kaskad her iki döviz için ayrı koçan verisi taşımalı
    r_koc_try = client.post(
        "/ceksenet/kocanlar",
        data={
            "kasa_banka_hesap_id": str(banka_try_id),
            "kocan_adi": "GARANTİ TİCARİ TRY 10 YAPRAK - 2026/1",
            "para_birimi": "TRY",
            "seri_oneki": "",
            "baslangic_no": "0009001",
            "yaprak_sayisi": "10",
            "teslim_alma_tarihi": today.isoformat(),
        },
        follow_redirects=True,
    )
    assert r_koc_try.status_code == 200
    with Session() as s:
        kocan_try = s.scalar(select(CekKocanlari).where(CekKocanlari.baslangic_no == "0009001"))
        assert kocan_try is not None and kocan_try.para_birimi == "TRY"
        kocan_try_id = kocan_try.id

    # Sıradaki yaprak dışındaki numara (örn. 0003855) backend tarafından reddedilmeli
    with Session() as s:
        skip_cek, skip_errs = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "VERILEN",
                "kesideci_cari_id": str(tedarikci_id),
                "kasa_banka_hesap_id": str(banka_try_id),
                "kocan_id": str(kocan_id),
                "belge_no": "0003855",
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=30)).isoformat(),
                "tutar": "750,00",
                "para_birimi": "USD",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert skip_cek is None and any("0003850" in e for e in skip_errs)

        # Döviz uyuşmazlığı (form TRY, seçilen koçan USD) sunucu tarafında KESİN reddedilmeli!
        mismatch_cek, mismatch_errs = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "VERILEN",
                "kesideci_cari_id": str(tedarikci_id),
                "kasa_banka_hesap_id": str(banka_try_id),
                "kocan_id": str(kocan_id),
                "belge_no": "0003850",
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=30)).isoformat(),
                "tutar": "750,00",
                "para_birimi": "TRY",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert mismatch_cek is None and any("USD döviz cinsindedir" in e for e in mismatch_errs)

    # 4) USD koçandan USD çek kes (0003850) -> USD koçanı 24/0003851, TRY koçanı 10/0009001 kalmalı
    r_cut = client.post(
        "/ceksenet/yeni",
        data={
            "evrak_turu": "CEK",
            "yon": "VERILEN",
            "kesideci_cari_id": str(tedarikci_id),
            "kasa_banka_hesap_id": str(banka_try_id),
            "kocan_id": str(kocan_id),
            "belge_no": "0003850",
            "duzenleme_tarihi": today.isoformat(),
            "vade_tarihi": (today + timedelta(days=30)).isoformat(),
            "tutar": "750,00",
            "para_birimi": "USD",
        },
        follow_redirects=True,
    )
    assert r_cut.status_code == 200

    # TRY koçandan TRY çek kes (0009001) -> TRY koçanı 9/0009002 olmalı
    r_cut_try = client.post(
        "/ceksenet/yeni",
        data={
            "evrak_turu": "CEK",
            "yon": "VERILEN",
            "kesideci_cari_id": str(tedarikci_id),
            "kasa_banka_hesap_id": str(banka_try_id),
            "kocan_id": str(kocan_try_id),
            "belge_no": "0009001",
            "duzenleme_tarihi": today.isoformat(),
            "vade_tarihi": (today + timedelta(days=30)).isoformat(),
            "tutar": "1200,00",
            "para_birimi": "TRY",
        },
        follow_redirects=True,
    )
    assert r_cut_try.status_code == 200

    with Session() as s:
        cut_cek = s.scalar(select(CekSenetler).where(CekSenetler.belge_no == "0003850"))
        assert cut_cek is not None
        assert cut_cek.para_birimi == "USD"
        assert cut_cek.uygulanan_kur == Decimal("40.0000")

        cut_try_cek = s.scalar(select(CekSenetler).where(CekSenetler.belge_no == "0009001"))
        assert cut_try_cek is not None and cut_try_cek.para_birimi == "TRY"

        kocan = s.get(CekKocanlari, kocan_id)
        assert kocan is not None
        st1 = compute_kocan_stats(s, kocan)
        assert st1["kesilen_yaprak"] == 1
        assert st1["kalan_yaprak"] == 24
        assert st1["siradaki_yaprak_no"] == "0003851"

        st_try = compute_kocan_stats(s, s.get(CekKocanlari, kocan_try_id))
        assert st_try["kalan_yaprak"] == 9
        assert st_try["siradaki_yaprak_no"] == "0009002"

        # Aynı yaprağı tekrar kesmeye çalışmak reddedilmeli (sıradaki artık 0003851)
        dup_cek, dup_errs = create_cek_senet(
            s,
            {
                "evrak_turu": "CEK",
                "yon": "VERILEN",
                "kesideci_cari_id": str(tedarikci_id),
                "kasa_banka_hesap_id": str(banka_try_id),
                "kocan_id": str(kocan_id),
                "belge_no": "0003850",
                "duzenleme_tarihi": today.isoformat(),
                "vade_tarihi": (today + timedelta(days=30)).isoformat(),
                "tutar": "100,00",
                "para_birimi": "USD",
            },
            firma_id=firma_id,
            user_id=admin_id,
        )
        assert dup_cek is None and any("0003851" in e for e in dup_errs)

    # 5) 0003851 yaprağını Zayi / İptal olarak işaretle -> kalan 23, sıradaki 0003852 olmalı
    r_zayi = client.post(
        f"/ceksenet/kocanlar/{kocan_id}/zayi",
        data={
            "yaprak_no": "0003851",
            "gerekce": "Yazım hatası nedeniyle çek yaprağı iptal edildi",
            "tarih": today.isoformat(),
        },
        follow_redirects=True,
    )
    assert r_zayi.status_code == 200
    assert "Zayi / İptal Yaprak" in r_zayi.get_data(as_text=True)

    with Session() as s:
        kocan = s.get(CekKocanlari, kocan_id)
        st2 = compute_kocan_stats(s, kocan)
        assert st2["kesilen_yaprak"] == 1
        assert st2["zayi_yaprak"] == 1
        assert st2["kalan_yaprak"] == 23
        assert st2["siradaki_yaprak_no"] == "0003852"

    # Koçan detay sayfası 200 OK dönmeli
    det_k = client.get(f"/ceksenet/kocanlar/{kocan_id}")
    assert det_k.status_code == 200
    det_html = det_k.get_data(as_text=True)
    assert "0003850" in det_html
    assert "0003851" in det_html
    assert "0003852" in det_html
