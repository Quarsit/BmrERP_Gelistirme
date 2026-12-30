"""P1 bağımsız denetim bulguları için hedefli regresyon testleri."""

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
from core.kdv import _to_try, calculate_monthly_kdv_summary
from core.models import (
    CariHareketleri,
    Cariler,
    Firmalar,
    KasaBanka,
    KasaBankaHareketleri,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.fatura.models import Faturalar
from modules.gelen_fatura.models import GelenFaturalar
from modules.gelen_fatura.services import approve_gelen_fatura, mark_gelen_fatura_paid


@pytest.fixture()
def p1_env(monkeypatch):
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
        assert firma is not None

        cari = Cariler(
            cari_kodu="CARI-P1",
            unvan="P1 TEST TEDARIKCI LTD.",
            cari_tipi="MÜŞTERİ, TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="BURDUR",
            para_birimi="TRY",
            aktif=True,
        )
        kasa = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KASA-P1",
            hesap_adi="MERKEZ KASA P1",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("5000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        s.add_all([cari, kasa])
        s.commit()
        ids = {"firma_id": firma.id, "cari_id": cari.id, "kasa_id": kasa.id}

    app = create_app()
    app.config.update(TESTING=True, CSRF_ENABLED=False)
    return app, TestSession, ids


def test_to_try_rejects_invalid_fx_rate() -> None:
    assert _to_try(Decimal("100.00"), "TRY", None) == Decimal("100.00")
    assert _to_try(Decimal("0.00"), "USD", None) == Decimal("0.00")
    for bad_rate in (None, "", "abc", Decimal("0.0000"), Decimal("-38.5000")):
        with pytest.raises(ValueError):
            _to_try(Decimal("100.00"), "USD", bad_rate)


def test_kdv_summary_ihrac_kayitli_and_tevkifat(p1_env) -> None:
    _, Session, ids = p1_env
    fid = ids["firma_id"]
    cid = ids["cari_id"]

    with Session() as s:
        s.add_all(
            [
                Faturalar(
                    firma_id=fid,
                    cari_id=cid,
                    fatura_no="S-YURT-1",
                    fatura_tipi="SATIS_YURTICI",
                    fatura_tarihi=date(2026, 11, 5),
                    para_birimi="TRY",
                    kur=Decimal("1.0000"),
                    ara_toplam=Decimal("10000.00"),
                    kdv_orani=Decimal("20.00"),
                    kdv_tutari=Decimal("2000.00"),
                    genel_toplam=Decimal("12000.00"),
                    durum="ONAYLANDI",
                ),
                Faturalar(
                    firma_id=fid,
                    cari_id=cid,
                    fatura_no="S-IK-1",
                    fatura_tipi="SATIS_IHRAC_KAYITLI",
                    fatura_tarihi=date(2026, 11, 6),
                    para_birimi="TRY",
                    kur=Decimal("1.0000"),
                    ara_toplam=Decimal("5000.00"),
                    kdv_orani=Decimal("20.00"),
                    kdv_tutari=Decimal("1000.00"),
                    genel_toplam=Decimal("5000.00"),
                    durum="ONAYLANDI",
                ),
                GelenFaturalar(
                    firma_id=fid,
                    cari_id=cid,
                    fatura_no="GF-TEV-1",
                    fatura_tarihi=date(2026, 11, 7),
                    gider_tipi="FASON_KESIM",
                    para_birimi="TRY",
                    kur=Decimal("1.0000"),
                    matrah=Decimal("5000.00"),
                    kdv_orani=Decimal("20.00"),
                    kdv_tutari=Decimal("1000.00"),
                    tevkifat_orani="5/10",
                    tevkifat_tutari=Decimal("500.00"),
                    genel_toplam=Decimal("5500.00"),
                    durum="ONAYLANDI",
                ),
            ]
        )
        s.commit()

        sm = calculate_monthly_kdv_summary(s, firma_id=fid, donem="2026-11")
        assert sm["hesaplanan_kdv"] == Decimal("2000.00")
        assert sm["ihrac_kayitli_kdv"] == Decimal("1000.00")
        assert sm["indirilecek_kdv"] == Decimal("1000.00")
        assert sm["tevkifat_kdv"] == Decimal("500.00")
        # net_fark = hesaplanan (2000) + tevkifat (500) - indirilecek (1000) = 1500
        assert sm["net_fark"] == Decimal("1500.00")
        assert sm["odenecek_kdv"] == Decimal("1500.00")


def test_mark_gelen_fatura_paid_atomic_movements(p1_env) -> None:
    _, Session, ids = p1_env
    fid = ids["firma_id"]
    cid = ids["cari_id"]
    kid = ids["kasa_id"]

    with Session() as s:
        gf = GelenFaturalar(
            firma_id=fid,
            cari_id=cid,
            fatura_no="GF-PAY-1",
            fatura_tarihi=date.today(),
            gider_tipi="GENEL_GIDER",
            para_birimi="TRY",
            kur=Decimal("1.0000"),
            matrah=Decimal("1000.00"),
            kdv_orani=Decimal("20.00"),
            kdv_tutari=Decimal("200.00"),
            tevkifat_tutari=Decimal("0.00"),
            genel_toplam=Decimal("1200.00"),
            durum="TASLAK",
        )
        s.add(gf)
        s.commit()

        ok_app, errs_app = approve_gelen_fatura(s, gf)
        assert ok_app and not errs_app

        # Ödeme hesabı seçilmeden ödenemez
        ok_no_acct, errs_no_acct = mark_gelen_fatura_paid(s, gf)
        assert not ok_no_acct and errs_no_acct
        assert gf.durum == "ONAYLANDI"

        # Geçerli hesap ile atomik ödeme + kasa çıkışı + cari BORÇ
        ok_paid, errs_paid = mark_gelen_fatura_paid(
            s,
            gf,
            kasa_banka_id=kid,
            odeme_tarihi=date.today(),
        )
        assert ok_paid and not errs_paid
        assert gf.durum == "ODENDI"

        kasa = s.get(KasaBanka, kid)
        assert kasa is not None and kasa.guncel_bakiye == Decimal("3800.00")

        kh = s.scalar(
            select(KasaBankaHareketleri).where(
                KasaBankaHareketleri.kasa_banka_id == kid,
                KasaBankaHareketleri.belge_no == "GF-PAY-1",
            )
        )
        assert kh is not None
        assert kh.islem_turu == "ODEME"
        assert kh.tutar == Decimal("1200.00")

        ch = s.scalar(
            select(CariHareketleri).where(
                CariHareketleri.cari_id == cid,
                CariHareketleri.belge_no == "GF-PAY-1",
                CariHareketleri.yon == "BORC",
            )
        )
        assert ch is not None
        assert ch.borc == Decimal("1200.00")
        assert kh.cari_hareket_id == ch.id


def test_api_cari_kredileri_rbac_json(p1_env) -> None:
    app, Session, ids = p1_env
    fid = ids["firma_id"]
    cid = ids["cari_id"]

    with Session() as s:
        firma = s.get(Firmalar, fid)
        assert firma is not None
        sip_user, errs1 = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "sip_reader",
                "ad_soyad": "SİPARİŞ OKUYUCU",
                "sifre": "Pass1234",
                "birim": "URETIM_STOK",
                "aktif": "1",
            },
        )
        assert not errs1 and sip_user is not None
        ok_y1, errs_y1 = save_kullanici_firma_yetki(
            s,
            kullanici=sip_user,
            firma_id=fid,
            rol_adi="DEPO",
            form={"perm_siparis_okuma": "1"},
        )
        assert ok_y1 is not None and not errs_y1

        no_perm_user, errs2 = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "no_perm_usr",
                "ad_soyad": "YETKİSİZ KULLANICI",
                "sifre": "Pass1234",
                "birim": "URETIM_STOK",
                "aktif": "1",
            },
        )
        assert not errs2 and no_perm_user is not None
        ok_y2, errs_y2 = save_kullanici_firma_yetki(
            s,
            kullanici=no_perm_user,
            firma_id=fid,
            rol_adi="DEPO",
            form={"use_role_template": "1"},
        )
        assert ok_y2 is not None and not errs_y2

    client = app.test_client()
    r_login = client.post(
        "/auth/login",
        data={"kullanici_adi": "sip_reader", "sifre": "Pass1234"},
        follow_redirects=False,
    )
    assert r_login.status_code in (302, 303)
    assert client.post("/auth/firma-sec", data={"firma_id": str(fid)}).status_code in (302, 303)
    resp = client.get(f"/reklamasyon/api/cari-kredileri?cari_id={cid}&para_birimi=TRY")
    assert resp.status_code == 200
    assert resp.is_json
    assert resp.get_json() == {"credits": []}

    client2 = app.test_client()
    r_login2 = client2.post(
        "/auth/login",
        data={"kullanici_adi": "no_perm_usr", "sifre": "Pass1234"},
        follow_redirects=False,
    )
    assert r_login2.status_code in (302, 303)
    assert client2.post("/auth/firma-sec", data={"firma_id": str(fid)}).status_code in (302, 303)
    resp2 = client2.get(f"/reklamasyon/api/cari-kredileri?cari_id={cid}&para_birimi=TRY")
    assert resp2.status_code == 403
    assert resp2.is_json
    body = resp2.get_json()
    assert body is not None and "error" in body and body["credits"] == []
