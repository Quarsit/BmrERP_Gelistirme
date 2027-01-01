"""Acil Kur & Güvenlik Paketi testleri: TCMB kur arama kuralları, kur türü (alış/satış), üretim güvenliği."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import Cariler, DovizKurlari, Firmalar, GcbKayitlari, Kullanicilar
from core.tcmb import (
    DesteklenmeyenParaBirimiError,
    KurBulunamadiError,
    get_tcmb_rate_for_date,
    get_usd_conversion_rate,
    normalize_kur_turu,
)
from modules.auth.services import change_user_password
from modules.fatura.models import Faturalar
from modules.fatura.services import create_sales_invoice, update_sales_invoice
from modules.gelen_fatura.models import GelenFaturalar  # noqa: F401  (tablo kaydı)
from modules.gelen_fatura.services import create_gelen_fatura

GBP_XML = (
    b'<Tarih_Date Tarih="15.12.2026">'
    b'<Currency CurrencyCode="GBP"><Unit>1</Unit>'
    b"<ForexBuying>50,1000</ForexBuying><ForexSelling>50,2500</ForexSelling></Currency>"
    b'<Currency CurrencyCode="JPY"><Unit>100</Unit>'
    b"<ForexBuying>26,0000</ForexBuying><ForexSelling>26,5000</ForexSelling></Currency>"
    b"</Tarih_Date>"
)


@pytest.fixture()
def kur_env(monkeypatch):
    from modules import register_all_modules

    register_all_modules()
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
        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 14),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )
        s.add(
            Cariler(
                cari_kodu="MUS-KUR-01",
                unvan="KUR TEST MUSTERI",
                cari_tipi="MÜŞTERİ",
                ulke="ABD",
                para_birimi="USD",
                aktif=True,
            )
        )
        s.commit()
    yield Session


# ---------------- TCMB kur arama kuralları ----------------


def test_rate_found_alis_and_satis(kur_env):
    with kur_env() as s:
        assert get_tcmb_rate_for_date(s, date(2026, 12, 14), "USD") == (Decimal("40.0000"), date(2026, 12, 14))
        assert get_tcmb_rate_for_date(s, date(2026, 12, 14), "USD", "alis")[0] == Decimal("39.8000")
        assert get_tcmb_rate_for_date(s, date(2026, 12, 14), "EUR", "satis")[0] == Decimal("44.0000")
        assert get_tcmb_rate_for_date(s, date(2026, 12, 14), "EUR", "alis")[0] == Decimal("43.7800")
        assert get_tcmb_rate_for_date(s, date(2026, 12, 14), "TRY") == (Decimal("1.0000"), date(2026, 12, 14))


def test_lookback_up_to_10_days_and_not_more(kur_env):
    with kur_env() as s:
        rate, day = get_tcmb_rate_for_date(s, date(2026, 12, 24), "USD")  # tam 10 gün sonra
        assert rate == Decimal("40.0000") and day == date(2026, 12, 14)
        with pytest.raises(KurBulunamadiError, match="TCMB kuru bulunamadı"):
            get_tcmb_rate_for_date(s, date(2026, 12, 25), "USD")  # 11 gün


def test_no_forward_dated_rate_and_no_silent_one(kur_env):
    with kur_env() as s:
        # Hedef günden önce kur yok: ileri tarihli (14.12.2026) kur alınmamalı, 1.0 dönmemeli
        with pytest.raises(KurBulunamadiError):
            get_tcmb_rate_for_date(s, date(2026, 12, 10), "USD")
        with pytest.raises(KurBulunamadiError):
            get_usd_conversion_rate(s, date(2026, 12, 10), "TRY")
        with pytest.raises(KurBulunamadiError):
            get_usd_conversion_rate(s, date(2027, 6, 1), "EUR")


def test_unsupported_currency_and_kur_turu_rejected(kur_env):
    with kur_env() as s:
        with pytest.raises(DesteklenmeyenParaBirimiError):
            get_tcmb_rate_for_date(s, date(2026, 12, 14), "XYZ")
        with pytest.raises(ValueError):
            get_tcmb_rate_for_date(s, date(2026, 12, 14), "USD", "orta")
    assert normalize_kur_turu(None) == "satis"


def test_gbp_supported_via_xml_and_not_found_raises(kur_env):
    calls: list[str] = []

    def fetcher(url: str) -> bytes:
        calls.append(url)
        return GBP_XML

    with kur_env() as s:
        # 15.12.2026 Salı
        assert get_tcmb_rate_for_date(s, date(2026, 12, 15), "GBP", "satis", fetcher=fetcher)[0] == Decimal("50.2500")
        assert get_tcmb_rate_for_date(s, date(2026, 12, 15), "GBP", "alis", fetcher=fetcher)[0] == Decimal("50.1000")
        # 100 JPY -> 1 JPY birim dönüşümü
        assert get_tcmb_rate_for_date(s, date(2026, 12, 15), "JPY", "satis", fetcher=fetcher)[0] == Decimal("0.2650")

        from core.tcmb import TcmbNotFoundError

        def not_found(url: str) -> bytes:
            raise TcmbNotFoundError(url)

        with pytest.raises(KurBulunamadiError):
            get_tcmb_rate_for_date(s, date(2026, 6, 10), "GBP", fetcher=not_found)


# ---------------- Satış faturası kur türü ----------------


def _form(cari_id: int, **extra) -> dict:
    base = {
        "fatura_tipi": "SATIS_IHRACAT",
        "cari_id": str(cari_id),
        "fatura_tarihi": "2026-12-14",
        "para_birimi": "USD",
    }
    base.update(extra)
    return base


LINES = [{"aciklama": "TRAVERTEN PLAKA", "miktar": "10", "birim": "M2", "birim_fiyat": "20"}]


def test_sales_invoice_freezes_selected_kur_turu_and_forces_alis_on_ihracat(kur_env):
    with kur_env() as s:
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        cari = s.scalar(select(Cariler).where(Cariler.cari_kodu == "MUS-KUR-01"))

        # 1) İhracat faturasında kur_turu="satis" (veya kur="40,0000" ile birlikte) gönderilse bile backend "alis" zorlar
        ihr_forced, errs = create_sales_invoice(
            s,
            _form(cari.id, fatura_tipi="SATIS_IHRACAT", kur_turu="satis", kur="40,0000", fatura_no="KT-IHR-FORCE"),
            lines=LINES,
            firma_id=firma.id,
        )
        assert not errs and ihr_forced is not None
        assert ihr_forced.kur_turu == "alis" and ihr_forced.kur == Decimal("39.8000")

        # 2) İhracat dışı (SATIS_YURTICI) faturada kullanıcının seçtiği "satis" ve "alis" kur türü korunur
        satis, errs = create_sales_invoice(
            s,
            _form(cari.id, fatura_tipi="SATIS_YURTICI", kur_turu="satis", fatura_no="KT-SATIS"),
            lines=LINES,
            firma_id=firma.id,
        )
        assert not errs and satis is not None
        assert satis.kur == Decimal("40.0000") and satis.kur_turu == "satis"

        alis, errs = create_sales_invoice(
            s,
            _form(cari.id, fatura_tipi="SATIS_YURTICI", kur_turu="alis", fatura_no="KT-ALIS"),
            lines=LINES,
            firma_id=firma.id,
        )
        assert not errs and alis is not None
        assert alis.kur == Decimal("39.8000") and alis.kur_turu == "alis"

        # Güncel kurlar değişse bile eski fatura donmuş kalır
        row = s.scalar(select(DovizKurlari))
        row.usd_alis = Decimal("45.0000")
        s.commit()
        s.refresh(alis)
        assert alis.kur == Decimal("39.8000")
        row.usd_alis = Decimal("39.8000")
        s.commit()

        # Yurt içi düzenlemede kur boşsa seçilen türe ("satis") göre yeniden getirilir
        ok_fatura, errs = update_sales_invoice(
            s,
            alis,
            _form(cari.id, fatura_tipi="SATIS_YURTICI", kur_turu="satis", fatura_no="KT-ALIS", kur=""),
            lines=LINES,
        )
        assert not errs
        assert ok_fatura.kur_turu == "satis" and ok_fatura.kur == Decimal("40.0000")

        # Yurt içi (satis=40,0000) taslak fatura İhracata çevrilirse otomatik TCMB Döviz Alış'a (39,8000) kilitlenir
        ok_ihr, errs = update_sales_invoice(
            s,
            ok_fatura,
            _form(cari.id, fatura_tipi="SATIS_IHRACAT", kur_turu="satis", fatura_no="KT-ALIS", kur="40,0000"),
            lines=LINES,
        )
        assert not errs
        assert ok_ihr.kur_turu == "alis" and ok_ihr.kur == Decimal("39.8000")

        # 3) Bağlı GÇB kapanış tarihi (fiili_ihrac_tarihi) varsa o günün TCMB Döviz Alış Kuru esas alınır
        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 18),
                usd_alis=Decimal("41.1500"),
                usd_satis=Decimal("41.3500"),
                eur_alis=Decimal("44.9000"),
                eur_satis=Decimal("45.1000"),
            )
        )
        gcb_kapali = GcbKayitlari(
            firma_id=firma.id,
            gcb_no="26350100EX111111",
            tescil_tarihi=date(2026, 12, 14),
            fiili_ihrac_tarihi=date(2026, 12, 18),
            doviz="USD",
            toplam_tutar=Decimal("200.00"),
            kapanis_kuru=Decimal("41.1500"),
            durum="KAPANDI",
        )
        gcb_acik = GcbKayitlari(
            firma_id=firma.id,
            gcb_no="26350100EX222222",
            tescil_tarihi=date(2026, 12, 14),
            fiili_ihrac_tarihi=None,
            doviz="USD",
            toplam_tutar=Decimal("200.00"),
            durum="TESCIL_EDILDI",
        )
        s.add_all([gcb_kapali, gcb_acik])
        s.commit()

        ftr_gcb_kapali, errs = create_sales_invoice(
            s,
            _form(
                cari.id,
                fatura_tipi="SATIS_IHRACAT",
                fatura_tarihi="2026-12-14",
                gcb_id=str(gcb_kapali.id),
                kur_turu="satis",
                fatura_no="KT-GCB-KAPALI",
            ),
            lines=LINES,
            firma_id=firma.id,
        )
        assert not errs and ftr_gcb_kapali is not None
        assert ftr_gcb_kapali.kur_turu == "alis"
        assert ftr_gcb_kapali.kur == Decimal("41.1500")

        # GÇB kapanışı henüz yoksa fatura tarihinin TCMB Döviz Alış Kuru (39.8000) dondurulur
        ftr_gcb_acik, errs = create_sales_invoice(
            s,
            _form(
                cari.id,
                fatura_tipi="SATIS_IHRACAT",
                fatura_tarihi="2026-12-14",
                gcb_id=str(gcb_acik.id),
                kur_turu="satis",
                fatura_no="KT-GCB-ACIK",
            ),
            lines=LINES,
            firma_id=firma.id,
        )
        assert not errs and ftr_gcb_acik is not None
        assert ftr_gcb_acik.kur_turu == "alis"
        assert ftr_gcb_acik.kur == Decimal("39.8000")


def test_sales_invoice_stops_when_no_tcmb_rate(kur_env):
    with kur_env() as s:
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        cari = s.scalar(select(Cariler).where(Cariler.cari_kodu == "MUS-KUR-01"))
        fatura, errs = create_sales_invoice(
            s, _form(cari.id, fatura_tarihi="2026-06-01", fatura_no="KT-YOK"), lines=LINES, firma_id=firma.id
        )
        assert fatura is None
        assert any("TCMB kuru bulunamadı" in e for e in errs)
        assert s.scalar(select(Faturalar).where(Faturalar.fatura_no == "KT-YOK")) is None


# ---------------- Gelen fatura ----------------


def _gelen_form(cari_id: int, **extra) -> dict:
    base = {
        "cari_id": str(cari_id),
        "fatura_no": "GF-KUR-1",
        "fatura_tarihi": "2026-12-14",
        "gider_tipi": "HAMMADDE_BLOK",
        "para_birimi": "USD",
        "matrah": "100,00",
        "kdv_orani": "0,00",
    }
    base.update(extra)
    return base


def test_gelen_fatura_invoice_kur_is_primary_and_empty_uses_tcmb_or_stops(kur_env):
    with kur_env() as s:
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        cari = s.scalar(select(Cariler).where(Cariler.cari_kodu == "MUS-KUR-01"))

        manuel, errs = create_gelen_fatura(
            s,
            _gelen_form(cari.id, kur="41,2500", gumruk_beyanname_tarihi="2026-12-14", gumruk_beyanname_kuru="40,0000"),
            firma_id=firma.id,
        )
        assert not errs and manuel is not None
        assert manuel.kur == Decimal("41.2500")
        assert manuel.gumruk_beyanname_tarihi == date(2026, 12, 14)
        assert manuel.gumruk_beyanname_kuru == Decimal("40.0000")

        otomatik, errs = create_gelen_fatura(s, _gelen_form(cari.id, fatura_no="GF-KUR-2", kur=""), firma_id=firma.id)
        assert not errs and otomatik is not None and otomatik.kur == Decimal("40.0000")

        yok, errs = create_gelen_fatura(
            s,
            _gelen_form(cari.id, fatura_no="GF-KUR-3", kur="", fatura_tarihi="2026-06-01"),
            firma_id=firma.id,
        )
        assert yok is None and any("TCMB kuru bulunamadı" in e for e in errs)


# ---------------- Üretim güvenliği / ilk giriş ----------------


def test_default_admin_must_change_password(kur_env):
    with kur_env() as s:
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert admin.sifre_degistir_zorunlu is True
        errs = change_user_password(
            s, admin, current_password="123456", new_password="123456", confirm_password="123456"
        )
        assert errs
        errs = change_user_password(
            s, admin, current_password="123456", new_password="GucluSifre!2026", confirm_password="GucluSifre!2026"
        )
        assert not errs
        s.refresh(admin)
        assert admin.sifre_degistir_zorunlu is False


def test_forced_password_change_redirect(kur_env):
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    app.config["ENFORCE_PASSWORD_CHANGE"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        with kur_env() as s:
            admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
            sess["user_id"] = admin.id
            sess["oturum_surum"] = admin.oturum_surum
    resp = client.get("/fatura/")
    assert resp.status_code == 302 and "/sifre-degistir" in resp.headers["Location"]
    assert client.get("/auth/sifre-degistir").status_code == 200

    # Yeni güçlü şifre belirlenince zorunluluk kalkar ve firma seçimine yönlendirir
    upd = client.post(
        "/auth/sifre-degistir",
        data={
            "mevcut_sifre": "123456",
            "yeni_sifre": "GucluSifre!2026",
            "yeni_sifre_tekrar": "GucluSifre!2026",
        },
        follow_redirects=False,
    )
    assert upd.status_code == 302 and "/auth/firma-sec" in upd.headers["Location"]


def test_production_env_aborts_startup_when_secret_key_missing_or_default(kur_env, monkeypatch):
    from app import create_app
    from core.config import Config

    monkeypatch.setenv("ORTAM", "uretim")
    monkeypatch.setenv("FLASK_SECRET_KEY", Config.DEFAULT_SECRET_KEY)
    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY"):
        create_app()

    monkeypatch.setenv("FLASK_SECRET_KEY", "")
    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY"):
        create_app()

    monkeypatch.delenv("ORTAM", raising=False)
    monkeypatch.setenv("FLASK_ENV", "production")
    monkeypatch.setenv("FLASK_SECRET_KEY", Config.DEFAULT_SECRET_KEY)
    with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY"):
        create_app()

    monkeypatch.setenv("FLASK_SECRET_KEY", "guclu-uretim-anahtari-" + ("a" * 40))
    prod_app = create_app()
    assert prod_app.config["ENV"] == "production"


def test_fatura_and_gelen_fatura_http_kur_endpoints_and_ui(kur_env):
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    client = app.test_client()

    # Satış faturası kur API: alış vs satış, ihracatta otomatik alış kilidi ve bulunamayan tarih için 404
    r_alis = client.get("/fatura/api/tcmb-kur?tarih=2026-12-14&para_birimi=USD&kur_turu=alis")
    assert r_alis.status_code == 200 and r_alis.get_json()["kur"] == "39,8000"
    r_satis = client.get("/fatura/api/tcmb-kur?tarih=2026-12-14&para_birimi=USD&kur_turu=satis&fatura_tipi=SATIS_YURTICI")
    assert r_satis.status_code == 200 and r_satis.get_json()["kur"] == "40,0000"
    r_ihr_lock = client.get("/fatura/api/tcmb-kur?tarih=2026-12-14&para_birimi=USD&kur_turu=satis&fatura_tipi=SATIS_IHRACAT")
    assert r_ihr_lock.status_code == 200
    assert r_ihr_lock.get_json()["kur_turu"] == "alis" and r_ihr_lock.get_json()["kur"] == "39,8000"
    r_404 = client.get("/fatura/api/tcmb-kur?tarih=2026-06-01&para_birimi=USD&kur_turu=satis")
    assert r_404.status_code == 404 and "TCMB kuru bulunamadı" in r_404.get_json()["hata"]

    form_html = client.get("/fatura/yeni").get_data(as_text=True)
    assert "TCMB Döviz Alış — Mevzuat Gereği Otomatik" in form_html
    assert "TCMB Döviz Alış" in form_html
    assert "TCMB Döviz Satış" in form_html

    gf_form_html = client.get("/gelen-faturalar/yeni").get_data(as_text=True)
    assert 'name="gumruk_beyanname_tarihi"' in gf_form_html
    assert 'name="gumruk_beyanname_kuru"' in gf_form_html


def test_postgres_idempotent_schema_upgrade_includes_new_columns(monkeypatch):
    executed: list[str] = []

    class _FakeConn:
        def execute(self, stmt):
            executed.append(str(stmt))

    class _FakeBegin:
        def __enter__(self):
            return _FakeConn()

        def __exit__(self, *args):
            return False

    class _FakeDialect:
        name = "postgresql"

    class _FakeEngine:
        dialect = _FakeDialect()

        def begin(self):
            return _FakeBegin()

    monkeypatch.setattr(core_db, "engine", _FakeEngine())
    core_db._upgrade_existing_postgres_schema()
    joined = "\n".join(executed)
    assert "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS kur_turu VARCHAR(10)" in joined
    assert "ALTER TABLE gelen_faturalar ADD COLUMN IF NOT EXISTS gumruk_beyanname_tarihi DATE" in joined
    assert "ALTER TABLE gelen_faturalar ADD COLUMN IF NOT EXISTS gumruk_beyanname_kuru NUMERIC(12, 4)" in joined
    assert "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS sifre_degistir_zorunlu BOOLEAN" in joined
    assert "CREATE TABLE IF NOT EXISTS gcb_kayitlari" in joined
    assert "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS gcb_id INTEGER REFERENCES gcb_kayitlari(id)" in joined
    assert "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS gcb_id INTEGER REFERENCES gcb_kayitlari(id)" in joined


# ---------------- Döviz Kurları tam liste, sayfalama ve tarih filtresi ----------------


def _seed_multi_year_rates(session) -> int:
    """2019..2026 arasına karışık ekleme sırasıyla >250 iş günü kuru ekler."""
    from datetime import timedelta

    existing = set(session.scalars(select(DovizKurlari.tarih)).all())
    target_dates: list[date] = [
        date(2019, 1, 2),
        date(2022, 11, 15),
        date(2023, 1, 20),
        date(2023, 1, 24),
        date(2023, 4, 26),
        date(2024, 1, 2),
        date(2024, 1, 3),
        date(2024, 1, 4),
        date(2024, 1, 5),
        date(2024, 1, 8),
        date(2024, 1, 9),
        date(2024, 1, 10),
        date(2025, 6, 18),
        date(2026, 8, 10),
        date(2026, 12, 25),
    ]
    # 2025-01-01'den itibaren ~250 hafta içi günü daha üret (toplam >260 kayıt, eski 200 limitini aşar)
    cursor = date(2025, 1, 2)
    while len(target_dates) < 260:
        if cursor.weekday() < 5 and cursor not in target_dates:
            target_dates.append(cursor)
        cursor += timedelta(days=1)

    # Karışık ID sırası oluşturmak için tek/çift indeksli tarihleri farklı sırayla ekle
    shuffled = target_dates[::2] + list(reversed(target_dates[1::2]))
    for idx, d in enumerate(shuffled, start=1):
        if d in existing:
            continue
        base_usd = Decimal("30.0000") + (Decimal(idx) * Decimal("0.0100"))
        base_eur = Decimal("33.0000") + (Decimal(idx) * Decimal("0.0100"))
        session.add(
            DovizKurlari(
                tarih=d,
                usd_alis=base_usd,
                usd_satis=base_usd + Decimal("0.0500"),
                eur_alis=base_eur,
                eur_satis=base_eur + Decimal("0.0600"),
            )
        )
        existing.add(d)
    session.commit()
    return len(existing)


def test_doviz_kurlari_no_artificial_limit_and_strict_desc_pagination(kur_env):
    from modules.master_data.services import list_doviz_kurlari, paginate_doviz_kurlari

    with kur_env() as s:
        total = _seed_multi_year_rates(s)
        assert total > 250

        all_rows = list_doviz_kurlari(s)
        assert len(all_rows) == total
        dates = [r.tarih for r in all_rows]
        assert dates == sorted(dates, reverse=True)
        assert dates[0] == date(2026, 12, 25)
        assert dates[-1] == date(2019, 1, 2)

        # Sayfalama üzerinden tüm sayfalar birleştirildiğinde hiçbir kayıt atlanmamalı veya tekrarlanmamalı
        collected: list[date] = []
        first_page = paginate_doviz_kurlari(s, page=1, per_page=50)
        assert first_page["total_count"] == total
        assert first_page["total_pages"] == (total + 49) // 50
        for p in range(1, first_page["total_pages"] + 1):
            page_data = paginate_doviz_kurlari(s, page=p, per_page=50)
            collected.extend(r.tarih for r in page_data["items"])
        assert collected == dates

        # Tarih aralığı filtresi (ISO ve GG.AA.YYYY)
        jan_2024 = paginate_doviz_kurlari(s, baslangic="2024-01-02", bitis="2024-01-10", page=1, per_page=50)
        assert jan_2024["total_count"] == 7
        assert [r.tarih for r in jan_2024["items"]] == [
            date(2024, 1, 10),
            date(2024, 1, 9),
            date(2024, 1, 8),
            date(2024, 1, 5),
            date(2024, 1, 4),
            date(2024, 1, 3),
            date(2024, 1, 2),
        ]
        jan_2024_tr = paginate_doviz_kurlari(s, baslangic="02.01.2024", bitis="10.01.2024", page=1, per_page=50)
        assert [r.tarih for r in jan_2024_tr["items"]] == [r.tarih for r in jan_2024["items"]]


def test_doviz_list_http_pagination_and_date_filter_ui(kur_env):
    from app import create_app

    with kur_env() as s:
        total = _seed_multi_year_rates(s)

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    client = app.test_client()

    # 1. Sayfa: varsayılan 100 kayıt, en yeni tarih (25.12.2026) üstte, sayfalama çubuğu görünür
    r1 = client.get("/master-data/doviz-kurlari")
    assert r1.status_code == 200
    html1 = r1.get_data(as_text=True)
    assert "25.12.2026" in html1
    assert f"Sayfa 1 / {(total + 99) // 100}" in html1
    assert "Sonraki" in html1

    # Son sayfa (eski 200 satır sınırının ötesindeki 20.01.2023 ve 02.01.2019 kayıtları görünür olmalı)
    last_page = (total + 99) // 100
    r_last = client.get(f"/master-data/doviz-kurlari?sayfa={last_page}")
    assert r_last.status_code == 200
    html_last = r_last.get_data(as_text=True)
    assert "20.01.2023" in html_last
    assert "02.01.2019" in html_last

    # Tarih aralığı filtresi: 2024-01-02 .. 2024-01-10
    r_flt = client.get("/master-data/doviz-kurlari?baslangic=2024-01-02&bitis=2024-01-10&adet=50")
    assert r_flt.status_code == 200
    html_flt = r_flt.get_data(as_text=True)
    assert "10.01.2024" in html_flt
    assert "02.01.2024" in html_flt
    assert html_flt.index("10.01.2024") < html_flt.index("02.01.2024")
    assert "25.12.2026" not in html_flt


def test_tcmb_sync_queues_newest_missing_weekdays_first(kur_env):
    from core.tcmb import sync_tcmb_rates

    requested_urls: list[str] = []

    def tracking_fetcher(url: str) -> bytes:
        requested_urls.append(url)
        return (
            b'<Tarih_Date Tarih="10.01.2024">'
            b'<Currency CurrencyCode="USD"><Unit>1</Unit>'
            b"<ForexBuying>30,0000</ForexBuying><ForexSelling>30,1000</ForexSelling></Currency>"
            b'<Currency CurrencyCode="EUR"><Unit>1</Unit>'
            b"<ForexBuying>33,0000</ForexBuying><ForexSelling>33,1000</ForexSelling></Currency>"
            b"</Tarih_Date>"
        )

    with kur_env() as s:
        sync_tcmb_rates(
            s,
            start_date=date(2024, 1, 8),
            end_date=date(2024, 1, 10),
            fetcher=tracking_fetcher,
            max_workers=1,
            use_today_ceiling=False,
        )

    # max_workers=1 iken istekler en yeniden en eskiye (10.01 -> 09.01 -> 08.01) gitmeli
    assert [u.rsplit("/", 1)[-1] for u in requested_urls] == [
        "10012024.xml",
        "09012024.xml",
        "08012024.xml",
    ]



