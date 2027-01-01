"""P2 bağımsız denetim bulguları için hedefli regresyon testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from flask import Flask, g
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from core.audit import compute_audit_content_hash, log_audit, verify_audit_content_hash
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.inventory import list_company_sales_invoices_brief, list_profitability_rows
from core.models import (
    Cariler,
    DenetimKayitlari,
    Depolar,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    Urunler,
)
from modules.fatura.models import FaturaKalemleri, Faturalar
from modules.sevkiyat.models import SevkiyatKalemleri, Sevkiyatlar
from modules.siparis.models import SiparisKalemleri, Siparisler
from modules.stok.models import StokLotlari


@pytest.fixture()
def p2_env(monkeypatch):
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
        s.commit()
    return TestSession


def test_gtip_kodu_columns_exist_on_line_models():
    sip_col = SiparisKalemleri.__table__.columns.get("gtip_kodu")
    ftr_col = FaturaKalemleri.__table__.columns.get("gtip_kodu")
    assert sip_col is not None
    assert sip_col.type.length == 32
    assert sip_col.nullable is True
    assert ftr_col is not None
    assert ftr_col.type.length == 32
    assert ftr_col.nullable is True


def test_before_flush_rejects_missing_firma_id_in_request_without_active_firma(p2_env):
    app = Flask(__name__)
    TestSession = p2_env
    with app.app_context(), app.test_request_context("/test"):
        assert getattr(g, "active_firma_id", None) is None
        with TestSession() as s:
            s.add(
                Cariler(
                    cari_kodu="CARI-NO-FRM-REQ",
                    unvan="BAĞLAMSIZ CARİ",
                    cari_tipi="MÜŞTERİ",
                    ulke="TÜRKİYE",
                    sehir="BURDUR",
                    para_birimi="TRY",
                )
            )
            with pytest.raises(ValueError, match="firma_id eksik"):
                s.flush()


def test_before_flush_rejects_missing_firma_id_with_multiple_firms(p2_env):
    TestSession = p2_env
    with TestSession() as s:
        s.add(Firmalar(kod="FRM-002", unvan="İKİNCİ FİRMA A.Ş.", aktif=True))
        s.commit()

    with TestSession() as s:
        s.add(
            Cariler(
                cari_kodu="CARI-NO-FRM-MULTI",
                unvan="BELİRSİZ FİRMA CARİ",
                cari_tipi="MÜŞTERİ",
                ulke="TÜRKİYE",
                sehir="BURDUR",
                para_birimi="TRY",
            )
        )
        with pytest.raises(ValueError, match="firma_id eksik"):
            s.flush()


def test_sales_invoices_and_profitability_exclude_taslak_and_iptal(p2_env):
    TestSession = p2_env
    with TestSession() as s:
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        tas = s.scalar(select(TasCinsleri).limit(1))
        assert firma is not None and admin is not None and tas is not None

        cari = Cariler(
            firma_id=firma.id,
            cari_kodu="CARI-P2",
            unvan="P2 MÜŞTERİ LTD.",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            sehir="MIAMI",
            para_birimi="USD",
        )
        s.add(cari)
        s.flush()

        sip = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="SIP-P2-001",
            belge_tipi="SIPARIS",
            cari_id=cari.id,
            siparis_tarihi=date(2026, 12, 1),
            para_birimi="USD",
            tcmb_kuru=Decimal("35.0000"),
            durum="TAMAMLANDI",
        )
        s.add(sip)
        s.flush()

        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-P2",
            depo_adi="P2 DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        urun = Urunler(
            firma_id=firma.id,
            urun_kodu="URN-P2-001",
            urun_adi="P2 PLAKA",
            kategori="Plaka",
            birim="m2",
            aktif=True,
        )
        s.add_all([depo, urun])
        s.flush()

        lot = StokLotlari(
            firma_id=firma.id,
            lot_no="LOT-P2-001",
            urun_id=urun.id,
            depo_id=depo.id,
            kategori="PLAKA",
            cinsi=tas.ad,
            tas_cinsi_id=tas.id,
            mevcut_miktar=Decimal("10.000"),
            durum="Sevk Edildi",
        )
        s.add(lot)
        s.flush()

        svk = Sevkiyatlar(
            firma_id=firma.id,
            sevkiyat_no="SVK-P2-001",
            siparis_id=sip.id,
            cari_id=cari.id,
            sevkiyat_tarihi=date(2026, 12, 10),
            toplam_m2=Decimal("10.000"),
            toplam_adet=1,
            durum="SEVK_EDILDI",
        )
        s.add(svk)
        s.flush()

        s.add(
            SevkiyatKalemleri(
                sevkiyat_id=svk.id,
                stok_lot_id=lot.id,
                miktar_m2=Decimal("10.000"),
                adet=1,
                birim_fiyat=Decimal("50.0000"),
                satir_tutari=Decimal("500.00"),
            )
        )

        # Sadece TASLAK ve İPTAL fatura ekle -> kârlılık sevkiyat kalem tutarını (500.00) kullanmalı, brief liste boş olmalı
        f_taslak = Faturalar(
            firma_id=firma.id,
            fatura_no="FTR-P2-TASLAK",
            cari_id=cari.id,
            siparis_id=sip.id,
            sevkiyat_id=svk.id,
            fatura_tarihi=date(2026, 12, 11),
            para_birimi="USD",
            kur=Decimal("35.0000"),
            ara_toplam=Decimal("999.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("999.00"),
            durum="TASLAK",
        )
        f_iptal = Faturalar(
            firma_id=firma.id,
            fatura_no="FTR-P2-IPTAL",
            cari_id=cari.id,
            siparis_id=sip.id,
            sevkiyat_id=svk.id,
            fatura_tarihi=date(2026, 12, 12),
            para_birimi="USD",
            kur=Decimal("35.0000"),
            ara_toplam=Decimal("888.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("888.00"),
            durum="İPTAL",
        )
        s.add_all([f_taslak, f_iptal])
        s.commit()

        brief_before = list_company_sales_invoices_brief(s, firma.id)
        assert brief_before == []

        prof_before = list_profitability_rows(s, firma_id=firma.id)
        assert len(prof_before["rows"]) == 1
        assert prof_before["rows"][0]["fatura_no"] is None
        assert prof_before["rows"][0]["net_satis_usd"] == Decimal("500.00")

        # ONAYLANDI fatura eklendiğinde hem brief hem kârlılık bunu görmeli
        f_ok = Faturalar(
            firma_id=firma.id,
            fatura_no="FTR-P2-ONAYLI",
            cari_id=cari.id,
            siparis_id=sip.id,
            sevkiyat_id=svk.id,
            fatura_tarihi=date(2026, 12, 13),
            para_birimi="USD",
            kur=Decimal("35.0000"),
            ara_toplam=Decimal("750.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("750.00"),
            durum="ONAYLANDI",
        )
        s.add(f_ok)
        s.commit()

        brief_after = list_company_sales_invoices_brief(s, firma.id)
        assert [r["fatura_no"] for r in brief_after] == ["FTR-P2-ONAYLI"]

        prof_after = list_profitability_rows(s, firma_id=firma.id)
        assert len(prof_after["rows"]) == 1
        assert prof_after["rows"][0]["fatura_no"] == "FTR-P2-ONAYLI"
        assert prof_after["rows"][0]["net_satis_usd"] == Decimal("750.00")


def test_denetim_kayitlari_is_append_only(p2_env):
    TestSession = p2_env
    with TestSession() as s:
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        assert firma is not None
        entry = log_audit(
            s,
            modul="SISTEM",
            islem_turu="OLUSTURMA",
            belge_kodu="TEST-AUDIT-1",
            gerekce="Append-only testi",
            onceki=None,
            sonraki={"durum": "OK"},
            firma_id=firma.id,
        )
        s.commit()
        entry_id = entry.id

    with TestSession() as s:
        loaded = s.get(DenetimKayitlari, entry_id)
        assert loaded is not None
        loaded.gerekce = "Degistirilmeye calisildi"
        with pytest.raises(ValueError, match="güncellenemez"):
            s.flush()
        s.rollback()

    with TestSession() as s:
        loaded = s.get(DenetimKayitlari, entry_id)
        assert loaded is not None
        s.delete(loaded)
        with pytest.raises(ValueError, match="silinemez"):
            s.flush()
        s.rollback()


def test_audit_content_hash_deterministic_and_verifies(p2_env):
    TestSession = p2_env
    with TestSession() as s:
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        assert firma is not None
        entry = log_audit(
            s,
            modul="CARI",
            islem_turu="GUNCELLEME",
            belge_kodu="CARI-001",
            gerekce="Adres guncelleme",
            onceki={"sehir": "BURDUR"},
            sonraki={"sehir": "ANTALYA"},
            firma_id=firma.id,
        )
        s.commit()

        digest = compute_audit_content_hash(entry)
        assert len(digest) == 64
        assert digest == compute_audit_content_hash(entry)
        assert verify_audit_content_hash(entry, digest) is True
        assert verify_audit_content_hash(entry, "0" * 64) is False
        assert verify_audit_content_hash(entry, "") is False

        # Bellek içi değişiklik özeti bozmalıdır (flush etmeden kontrol)
        entry.gerekce = "Kurcalanmis gerekce"
        assert verify_audit_content_hash(entry, digest) is False
        s.rollback()
