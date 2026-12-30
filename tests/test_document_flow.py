"""Satış Siparişi ve Satış Faturası Belge Akışı (Document Flow) regresyon testi."""

from __future__ import annotations

import hashlib
import io
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from werkzeug.datastructures import FileStorage

import core.database as core_db
from app import create_app
from core.attachments import save_attachment
from core.config import Config
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.document_flow import build_document_flow
from core.models import (
    CariHareketleri,
    Cariler,
    Depolar,
    Firmalar,
    Kullanicilar,
    Reklamasyonlar,
    SatisIadeleri,
)
from modules.fatura.models import Faturalar
from modules.sevkiyat.models import Sevkiyatlar
from modules.siparis.models import Siparisler


@pytest.fixture()
def doc_flow_env(monkeypatch, tmp_path):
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
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert firma and admin

        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-DF",
            depo_adi="DF DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        cari = Cariler(
            firma_id=firma.id,
            cari_kodu="MUS-DF-01",
            unvan="DOC FLOW STONE LLC",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            para_birimi="USD",
            aktif=True,
        )
        s.add_all([depo, cari])
        s.flush()

        sip = Siparisler(
            firma_id=firma.id,
            olusturan_kullanici_id=admin.id,
            siparis_no="SIP-DF-2026-0001",
            belge_tipi="KESİN SİPARİŞ",
            durum="ONAYLANDI",
            cari_id=cari.id,
            siparis_tarihi=date(2026, 12, 1),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            ara_toplam=Decimal("1000.00"),
            genel_toplam=Decimal("1000.00"),
            cari_borc_tutari=Decimal("1000.00"),
        )
        s.add(sip)
        s.flush()

        svk = Sevkiyatlar(
            firma_id=firma.id,
            sevkiyat_no="SVK-DF-2026-0001",
            siparis_id=sip.id,
            cari_id=cari.id,
            sevkiyat_tarihi=date(2026, 12, 3),
            konteyner_no="MSCU1234567",
            durum="SEVK_EDILDI",
            olusturan_id=admin.id,
        )
        s.add(svk)
        s.flush()

        ftr = Faturalar(
            firma_id=firma.id,
            fatura_no="FTR-DF-2026-0001",
            fatura_tipi="SATIS_IHRACAT",
            cari_id=cari.id,
            siparis_id=sip.id,
            sevkiyat_id=svk.id,
            fatura_tarihi=date(2026, 12, 4),
            para_birimi="USD",
            kur=Decimal("40.0000"),
            ara_toplam=Decimal("1000.00"),
            kdv_orani=Decimal("0.00"),
            kdv_tutari=Decimal("0.00"),
            genel_toplam=Decimal("1000.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )
        s.add(ftr)
        s.flush()

        tahsilat = CariHareketleri(
            firma_id=firma.id,
            cari_id=cari.id,
            tarih=date(2026, 12, 10),
            hareket_tipi="TAHSILAT",
            islem_alt_tipi="TAHSILAT",
            yon="ALACAK",
            belge_no="TAH-DF-001",
            aciklama="Havale tahsilatı",
            para_birimi="USD",
            borc=Decimal("0.00"),
            alacak=Decimal("600.00"),
            kur_degeri=Decimal("40.0000"),
            bagli_fatura_id=ftr.id,
            bagli_siparis_id=sip.id,
            durum="AKTİF",
            aktif=True,
            olusturan_id=admin.id,
        )
        iade = SatisIadeleri(
            firma_id=firma.id,
            iade_no="IADE-DF-001",
            cari_id=cari.id,
            kaynak_fatura_id=ftr.id,
            kaynak_fatura_no=ftr.fatura_no,
            kaynak_sevkiyat_id=svk.id,
            kaynak_sevkiyat_no=svk.sevkiyat_no,
            iade_tarihi=date(2026, 12, 12),
            depo_id=depo.id,
            miktar=Decimal("2.000"),
            birim="M2",
            para_birimi="USD",
            kur=Decimal("40.0000"),
            tutar=Decimal("100.00"),
            durum="ONAYLANDI",
            olusturan_id=admin.id,
        )
        rek = Reklamasyonlar(
            firma_id=firma.id,
            cari_id=cari.id,
            reklamasyon_no="CN-DF-2026-0001",
            kaynak_proforma_id=sip.id,
            kaynak_proforma_no=sip.siparis_no,
            kaynak_fatura_id=ftr.id,
            kaynak_fatura_no=ftr.fatura_no,
            tarih=date(2026, 12, 15),
            para_birimi="USD",
            kur=Decimal("40.0000"),
            tutar=Decimal("50.00"),
            kalan_tutar=Decimal("50.00"),
            gerekce="KIRIK_HASAR",
            durum="ACIK",
            olusturan_id=admin.id,
        )
        s.add_all([tahsilat, iade, rek])
        s.commit()

        pdf_bytes = b"%PDF-1.4\n%test-doc-flow\n"
        belge_svk, errs1 = save_attachment(
            s,
            firma_id=firma.id,
            kaynak_tip="SEVKIYAT",
            kaynak_id=svk.id,
            belge_turu="BL",
            file_storage=FileStorage(
                stream=io.BytesIO(pdf_bytes), filename="konsimento_df.pdf"
            ),
            yukleyen_id=admin.id,
        )
        assert not errs1 and belge_svk is not None

        belge_ftr, errs2 = save_attachment(
            s,
            firma_id=firma.id,
            kaynak_tip="FATURA",
            kaynak_id=ftr.id,
            belge_turu="DIGER",
            file_storage=FileStorage(
                stream=io.BytesIO(pdf_bytes), filename="fatura_imzali.pdf"
            ),
            yukleyen_id=admin.id,
        )
        assert not errs2 and belge_ftr is not None
        assert belge_ftr.sha256 == hashlib.sha256(pdf_bytes).hexdigest()

        ids = {
            "firma_id": firma.id,
            "admin_id": admin.id,
            "siparis_id": sip.id,
            "fatura_id": ftr.id,
            "belge_ftr_id": belge_ftr.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app, TestSession, ids


def test_document_flow_service_and_detail_pages(doc_flow_env):
    app, TestSession, ids = doc_flow_env
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = ids["admin_id"]
        sess["aktif_firma_id"] = ids["firma_id"]

    # Servis katmanı kontrolü (hem sipariş hem fatura kökünden)
    with app.test_request_context():
        with TestSession() as s:
            flow_sip = build_document_flow(
                s, firma_id=ids["firma_id"], siparis_id=ids["siparis_id"]
            )
            flow_ftr = build_document_flow(
                s, firma_id=ids["firma_id"], fatura_id=ids["fatura_id"]
            )

    for flow in (flow_sip, flow_ftr):
        assert len(flow["siparisler"]) == 1
        assert len(flow["sevkiyatlar"]) == 1
        assert len(flow["faturalar"]) == 1
        assert len(flow["cari_hareketler"]) == 1
        assert len(flow["iadeler"]) == 1
        assert len(flow["reklamasyonlar"]) == 1
        assert flow["toplam_belge_sayisi"] == 6
        assert flow["toplam_ek_sayisi"] == 2
        assert all(ek["sha256_durum"] == "DOGRULANDI" for ek in flow["ekler"])
        assert all(ek["download_url"] and ek["preview_url"] for ek in flow["ekler"])

    # Sipariş detay HTML doğrulaması
    resp_sip = client.get(f"/siparis/{ids['siparis_id']}")
    assert resp_sip.status_code == 200
    html_sip = resp_sip.get_data(as_text=True)
    for token in (
        "Belge Akışı / Tüm Evraklar",
        "SVK-DF-2026-0001",
        "FTR-DF-2026-0001",
        "TAH-DF-001",
        "IADE-DF-001",
        "CN-DF-2026-0001",
        "konsimento_df.pdf",
        "fatura_imzali.pdf",
        "Doğrulandı",
    ):
        assert token in html_sip

    # Fatura detay HTML doğrulaması
    resp_ftr = client.get(f"/fatura/{ids['fatura_id']}")
    assert resp_ftr.status_code == 200
    html_ftr = resp_ftr.get_data(as_text=True)
    for token in (
        "Belge Akışı / Tüm Evraklar",
        "SIP-DF-2026-0001",
        "SVK-DF-2026-0001",
        "TAH-DF-001",
        "IADE-DF-001",
        "CN-DF-2026-0001",
        "konsimento_df.pdf",
        "fatura_imzali.pdf",
    ):
        assert token in html_ftr

    # Fatura eki indirme/önizleme ucu doğrulaması
    resp_dl = client.get(f"/fatura/{ids['fatura_id']}/evrak/{ids['belge_ftr_id']}?download=1")
    assert resp_dl.status_code == 200
    assert resp_dl.data.startswith(b"%PDF")
