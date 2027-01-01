"""Mevzuat Uyumluluk Denetimi P0-1, P0-2, P0-3 ve P0-7 Entegrasyon & Birim Testleri."""

from __future__ import annotations

import os
import shutil
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from werkzeug.datastructures import FileStorage

import core.attachments as core_attachments
import core.backup as core_backup
import core.database as core_db
from app import create_app
from core.accounting import create_cari_hareket
from core.attachments import delete_attachment, resolve_attachment_abs_path, save_attachment
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.inventory import create_kur_farki_sales_invoice_core
from core.kdv import (
    KdvDonemKilitliError,
    create_yuklenilen_kdv_kalemi,
    delete_yuklenilen_kdv_kalemi,
    set_kdv_donem_kilidi,
)
from core.models import (
    BelgeEkleri,
    Cariler,
    CekSenetler,
    DenetimKayitlari,
    Depolar,
    DovizKurlari,
    Firmalar,
    KasaBanka,
    KonsinyeKayitlari,
    KullaniciFirmaYetkileri,
    Kullanicilar,
    Reklamasyonlar,
    SatisIadeleri,
    Urunler,
    build_default_permissions,
)
from modules.cari.services import execute_kur_farki_islem
from modules.fatura.models import Faturalar
from modules.fatura.services import (
    approve_sales_invoice,
    cancel_sales_invoice,
    create_sales_invoice,
    delete_sales_invoice,
)
from modules.gelen_fatura.services import (
    approve_gelen_fatura,
    cancel_gelen_fatura,
    create_gelen_fatura,
    delete_gelen_fatura,
)
from modules.reklamasyon.services import (
    approve_reklamasyon,
    cancel_reklamasyon,
    cancel_satis_iadesi,
    create_konsinye,
    create_reklamasyon,
    create_satis_iadesi,
    delete_konsinye_satisi,
    settle_konsinye_sale,
)
from modules.sevkiyat.models import Sevkiyatlar
from modules.siparis.models import Siparisler
from modules.stok.models import StokLotlari
from modules.uretim.models import UretimEmirleri
from scripts.auto_backup import run_auto_backup

MINIMAL_PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


@pytest.fixture()
def p0_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    upload_dir = tmp_path / "uploads" / "belgeler"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(core_attachments.Config, "UPLOAD_DIR", upload_dir)

    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    TestSession = sessionmaker(
        bind=test_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(core_db, "engine", test_engine)
    monkeypatch.setattr(core_db, "SessionLocal", TestSession)

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    app.config["CSRF_ENABLED"] = False
    app.config["FORCE_DEFAULT_ADMIN_PASSWORD_CHANGE"] = False
    Base.metadata.create_all(bind=test_engine)

    with TestSession() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)
        f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        assert f1 is not None
        f2 = Firmalar(
            kod="FRM-002",
            kisa_kod="ANK",
            unvan="ANKA MERMER İHRACAT A.Ş.",
            varsayilan_para_birimi="USD",
            aktif=True,
        )
        s.add(f2)
        s.flush()

        today = date.today()
        open_d10 = today.replace(day=10)
        open_d20 = today.replace(day=20)
        for dt_val, usd_a, usd_s in (
            (date(2026, 11, 10), Decimal("38.0000"), Decimal("38.2000")),
            (date(2026, 11, 20), Decimal("39.0000"), Decimal("39.2500")),
            (date(2026, 12, 15), Decimal("39.4000"), Decimal("39.5000")),
            (open_d10, Decimal("38.0000"), Decimal("38.2000")),
            (open_d20, Decimal("39.0000"), Decimal("39.2500")),
        ):
            if s.scalar(select(DovizKurlari).where(DovizKurlari.tarih == dt_val)) is None:
                s.add(
                    DovizKurlari(
                        tarih=dt_val,
                        usd_alis=usd_a,
                        usd_satis=usd_s,
                        eur_alis=Decimal("41.0000"),
                        eur_satis=Decimal("41.2000"),
                    )
                )

        cari_a = Cariler(
            firma_id=f1.id,
            cari_kodu="CRI-0001",
            unvan="FİRMA A MÜŞTERİ TEDARİKÇİ LTD.",
            cari_tipi="MÜŞTERİ,TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="DENİZLİ",
            para_birimi="USD",
            aktif=True,
        )
        cari_b = Cariler(
            firma_id=f2.id,
            cari_kodu="CRI-0001",
            unvan="FİRMA B ÖZEL MÜŞTERİ LTD.",
            cari_tipi="MÜŞTERİ,TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="AFYON",
            para_birimi="USD",
            aktif=True,
        )
        urun_a = Urunler(
            firma_id=f1.id,
            urun_kodu="URN-0001",
            urun_adi="AFYON BEYAZ PLAKA",
            kategori="PLAKA",
            birim="m2",
            yuzey_islemi="CİLALI",
            aktif=True,
        )
        urun_b = Urunler(
            firma_id=f2.id,
            urun_kodu="URN-0001",
            urun_adi="BURDUR BEJ PLAKA",
            kategori="PLAKA",
            birim="m2",
            yuzey_islemi="HONLU",
            aktif=True,
        )
        depo_a = Depolar(
            firma_id=f1.id,
            depo_kodu="DEP-01",
            depo_adi="FİRMA A MERKEZ DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        depo_b = Depolar(
            firma_id=f2.id,
            depo_kodu="DEP-01",
            depo_adi="FİRMA B MERKEZ DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        s.add_all([cari_a, cari_b, urun_a, urun_b, depo_a, depo_b])
        s.flush()

        # Sistem yöneticisi olmayan Firma B yöneticisi (denetim logu izolasyonu testi için)
        mgr_b = Kullanicilar(
            kullanici_adi="MGR_FIRMA_B",
            ad_soyad="FİRMA B YÖNETİCİSİ",
            sifre_hash="",
            sistem_yoneticisi=False,
            aktif=True,
        )
        mgr_b.set_password("GucluSifre!2026")
        s.add(mgr_b)
        s.flush()
        yetki_b = KullaniciFirmaYetkileri(
            kullanici_id=mgr_b.id,
            firma_id=f2.id,
            rol_adi="YÖNETİCİ",
        )
        yetki_b.set_yetkiler(build_default_permissions("YÖNETİCİ"))
        s.add(yetki_b)

        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert admin is not None
        s.commit()

        ids = {
            "f1_id": f1.id,
            "f2_id": f2.id,
            "cari_a_id": cari_a.id,
            "cari_b_id": cari_b.id,
            "urun_a_id": urun_a.id,
            "urun_b_id": urun_b.id,
            "depo_a_id": depo_a.id,
            "depo_b_id": depo_b.id,
            "admin_id": admin.id,
        }

    yield app, TestSession, ids
    test_engine.dispose()


def _login(client, username: str, password: str, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": username, "sifre": password})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


# ============================================================================
# P0-1: BELGE BÜTÜNLÜĞÜ (IPTAL / ONAYLANDI BELGE VE EK SİLME YASAĞI)
# ============================================================================


def test_p0_1_sales_and_incoming_invoices_allow_only_taslak_delete(p0_env) -> None:
    app, TestSession, ids = p0_env
    lines = [
        {
            "aciklama": "CİLALI TRAVERTEN PLAKA",
            "miktar": "25,000",
            "birim": "m2",
            "birim_fiyat": "40,00",
        }
    ]

    with TestSession() as s:
        # 1) TASLAK satış faturası + eki silinebilir
        ftr_draft, errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["cari_a_id"]),
                "fatura_tarihi": "2026-12-15",
                "para_birimi": "TRY",
                "kdv_orani": "20",
            },
            lines=lines,
            firma_id=ids["f1_id"],
            user_id=ids["admin_id"],
        )
        assert not errs and ftr_draft is not None
        ek_draft, ek_errs = save_attachment(
            s,
            firma_id=ids["f1_id"],
            kaynak_tip="FATURA",
            kaynak_id=ftr_draft.id,
            belge_turu="DIGER",
            file_storage=FileStorage(stream=BytesIO(MINIMAL_PDF), filename="taslak_fatura.pdf"),
            belge_kodu=ftr_draft.fatura_no,
        )
        assert not ek_errs and ek_draft is not None
        draft_path = resolve_attachment_abs_path(ek_draft)
        assert draft_path is not None and draft_path.is_file()

        ok_del_draft, del_draft_errs = delete_sales_invoice(s, ftr_draft, gerekce="Taslak temizliği")
        assert ok_del_draft and not del_draft_errs
        assert not draft_path.exists()

        # 2) ONAYLANDI ve İPTAL satış faturası + eki kesinlikle silinemez
        ftr_live, errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["cari_a_id"]),
                "fatura_tarihi": "2026-12-15",
                "para_birimi": "TRY",
                "kdv_orani": "20",
            },
            lines=lines,
            firma_id=ids["f1_id"],
            user_id=ids["admin_id"],
        )
        assert not errs and ftr_live is not None
        ek_live, _ = save_attachment(
            s,
            firma_id=ids["f1_id"],
            kaynak_tip="FATURA",
            kaynak_id=ftr_live.id,
            belge_turu="DIGER",
            file_storage=FileStorage(stream=BytesIO(MINIMAL_PDF), filename="resmi_fatura.pdf"),
            belge_kodu=ftr_live.fatura_no,
        )
        assert ek_live is not None
        live_path = resolve_attachment_abs_path(ek_live)
        assert live_path is not None and live_path.is_file()

        ok_app, app_errs = approve_sales_invoice(s, ftr_live, user_id=ids["admin_id"])
        assert ok_app and not app_errs

        # ONAYLANDI durumunda ne fatura ne de ek silinebilir
        ok_del_onay, err_onay = delete_sales_invoice(s, ftr_live)
        assert not ok_del_onay and any("TASLAK" in e for e in err_onay)
        ok_att_onay, err_att_onay = delete_attachment(s, ek_live)
        assert not ok_att_onay and any("VUK" in e for e in err_att_onay)

        # İPTAL edildikten sonra da ne fatura ne de ek silinebilir!
        ok_can, can_errs = cancel_sales_invoice(
            s, ftr_live, gerekce="Fiyat düzeltmesi nedeniyle iptal"
        )
        assert ok_can and not can_errs and ftr_live.durum == "İPTAL"

        ok_del_iptal, err_iptal = delete_sales_invoice(s, ftr_live)
        assert not ok_del_iptal and any("VUK" in e for e in err_iptal)
        ok_att_iptal, err_att_iptal = delete_attachment(s, ek_live)
        assert not ok_att_iptal and any("VUK" in e for e in err_att_iptal)
        assert s.get(Faturalar, ftr_live.id) is not None
        assert s.get(BelgeEkleri, ek_live.id) is not None
        assert live_path.is_file()

        # 3) Gelen Fatura: ONAYLANDI ve IPTAL durumunda ne fatura ne ek silinebilir
        gf, gf_errs = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["cari_a_id"]),
                "fatura_no": "GIB-P01-001",
                "fatura_tarihi": "2026-12-15",
                "gider_tipi": "NAKLIYE",
                "para_birimi": "TRY",
                "matrah": "5000,00",
                "kdv_orani": "20",
            },
            firma_id=ids["f1_id"],
            user_id=ids["admin_id"],
        )
        assert not gf_errs and gf is not None
        ok_gf_app, gf_app_errs = approve_gelen_fatura(s, gf, user_id=ids["admin_id"])
        assert ok_gf_app and not gf_app_errs and gf.durum == "ONAYLANDI"
        ek_gf, _ = save_attachment(
            s,
            firma_id=ids["f1_id"],
            kaynak_tip="GELEN_FATURA",
            kaynak_id=gf.id,
            belge_turu="DIGER",
            file_storage=FileStorage(stream=BytesIO(MINIMAL_PDF), filename="gelen_fatura.pdf"),
            belge_kodu=gf.fatura_no,
        )
        assert ek_gf is not None
        gf_path = resolve_attachment_abs_path(ek_gf)
        assert gf_path is not None and gf_path.is_file()

        ok_can_del_att, err_can_del_att = cancel_gelen_fatura(
            s, gf, gerekce="İptal denemesi", delete_attachments=True
        )
        assert not ok_can_del_att and any("VUK" in e for e in err_can_del_att)

        ok_can_gf, err_can_gf = cancel_gelen_fatura(
            s, gf, gerekce="Tedarikçi iptal faturası", delete_attachments=False
        )
        assert ok_can_gf and not err_can_gf and gf.durum == "IPTAL"

        ok_del_gf, err_del_gf = delete_gelen_fatura(s, gf)
        assert not ok_del_gf and any("VUK" in e for e in err_del_gf)
        ok_del_gf_att, err_del_gf_att = delete_attachment(s, ek_gf)
        assert not ok_del_gf_att and any("VUK" in e for e in err_del_gf_att)
        assert gf_path.is_file()

    # Detay HTML ekranlarında İPTAL faturada 'Kalıcı Olarak Sil' formu görünmemeli
    client = app.test_client()
    _login(client, "ADMIN", "123456", ids["f1_id"])
    r_sales_detail = client.get(f"/fatura/{ftr_live.id}")
    assert r_sales_detail.status_code == 200
    assert f"/fatura/{ftr_live.id}/sil" not in r_sales_detail.text

    r_gf_detail = client.get(f"/gelen-faturalar/{gf.id}")
    assert r_gf_detail.status_code == 200
    assert f"/gelen-faturalar/{gf.id}/sil" not in r_gf_detail.text


# ============================================================================
# P0-2: ÇOKLU FİRMA BİLEŞİK TEKİLLİK & CARİ/ÜRÜN/DENETİM İZOLASYONU
# ============================================================================


def test_p0_2_composite_unique_constraints_and_strict_company_isolation(p0_env) -> None:
    app, TestSession, ids = p0_env
    f1_id, f2_id = ids["f1_id"], ids["f2_id"]

    with TestSession() as s:
        # Aynı firmada aynı cari_kodu / urun_kodu IntegrityError fırlatmalı
        s.add(
            Cariler(
                firma_id=f1_id,
                cari_kodu="CRI-0001",
                unvan="MÜKERRER CARİ",
                cari_tipi="MÜŞTERİ",
                ulke="TÜRKİYE",
                para_birimi="TRY",
                aktif=True,
            )
        )
        with pytest.raises(IntegrityError):
            s.flush()
        s.rollback()

        s.add(
            Urunler(
                firma_id=f1_id,
                urun_kodu="URN-0001",
                urun_adi="MÜKERRER ÜRÜN",
                kategori="PLAKA",
                birim="m2",
                aktif=True,
            )
        )
        with pytest.raises(IntegrityError):
            s.flush()
        s.rollback()

        # Farklı iki firmada (f1 ve f2) aynı belge numaraları çakışmadan kaydedilebilmeli!
        sip1 = Siparisler(
            firma_id=f1_id,
            olusturan_kullanici_id=ids["admin_id"],
            siparis_no="DUP-SIP-2026-01",
            belge_tipi="SIPARIS",
            cari_id=ids["cari_a_id"],
            siparis_tarihi=date(2026, 12, 15),
            para_birimi="USD",
            durum="ONAYLANDI",
        )
        sip2 = Siparisler(
            firma_id=f2_id,
            olusturan_kullanici_id=ids["admin_id"],
            siparis_no="DUP-SIP-2026-01",
            belge_tipi="SIPARIS",
            cari_id=ids["cari_b_id"],
            siparis_tarihi=date(2026, 12, 15),
            para_birimi="USD",
            durum="ONAYLANDI",
        )
        s.add_all([sip1, sip2])
        s.flush()

        for fid, cid, uid, did, sid in (
            (f1_id, ids["cari_a_id"], ids["urun_a_id"], ids["depo_a_id"], sip1.id),
            (f2_id, ids["cari_b_id"], ids["urun_b_id"], ids["depo_b_id"], sip2.id),
        ):
            kb = KasaBanka(
                firma_id=fid,
                hesap_kodu="KSA-ORTAK-01",
                hesap_adi="MERKEZ KASA",
                hesap_tipi="Kasa",
                para_birimi="TRY",
                guncel_bakiye=Decimal("100.00"),
                kmh_limiti=Decimal("0.00"),
                aktif=True,
            )
            cek = CekSenetler(
                firma_id=fid,
                portfoy_no="CEK-2026-0001",
                evrak_turu="CEK",
                yon="ALINAN",
                belge_no="CHK-99",
                kesideci_cari_id=cid,
                duzenleme_tarihi=date(2026, 12, 15),
                vade_tarihi=date(2027, 1, 15),
                tutar=Decimal("500.00"),
                para_birimi="USD",
            )
            cn = Reklamasyonlar(
                firma_id=fid,
                cari_id=cid,
                reklamasyon_no="CN-2026-0001",
                tarih=date(2026, 12, 15),
                para_birimi="USD",
                tutar=Decimal("100.00"),
            )
            iade = SatisIadeleri(
                firma_id=fid,
                iade_no="IADE-2026-0001",
                cari_id=cid,
                iade_tarihi=date(2026, 12, 15),
                depo_id=did,
                miktar=Decimal("5.000"),
                birim="M2",
                tutar=Decimal("200.00"),
            )
            kns = KonsinyeKayitlari(
                firma_id=fid,
                konsinye_no="KNS-2026-0001",
                cari_id=cid,
                tarih=date(2026, 12, 15),
                miktar=Decimal("10.000"),
                kalan_miktar=Decimal("10.000"),
                birim_fiyat=Decimal("25.0000"),
                toplam_tutar=Decimal("250.00"),
                kalan_tutar=Decimal("250.00"),
            )
            ftr = Faturalar(
                firma_id=fid,
                fatura_no="FTR-2026-0001",
                fatura_tipi="SATIS_IHRACAT",
                cari_id=cid,
                fatura_tarihi=date(2026, 12, 15),
                para_birimi="USD",
            )
            svk = Sevkiyatlar(
                firma_id=fid,
                sevkiyat_no="SVK-2026-0001",
                siparis_id=sid,
                cari_id=cid,
                sevkiyat_tarihi=date(2026, 12, 15),
            )
            lot = StokLotlari(
                firma_id=fid,
                lot_no="LOT-2026-0001",
                urun_id=uid,
                depo_id=did,
                kategori="BLOK",
                mevcut_miktar=Decimal("20.000"),
            )
            s.add_all([kb, cek, cn, iade, kns, ftr, svk, lot])
            s.flush()
            ue = UretimEmirleri(
                firma_id=fid,
                emri_no="KSM-2026-0001",
                kaynak_blok_id=lot.id,
                hedef_depo_id=did,
            )
            s.add(ue)
            s.flush()

        # Global (firma_id=None) denetim kaydı oluştur -> Firma B yöneticisi görmemeli!
        s.add(
            DenetimKayitlari(
                firma_id=None,
                kullanici_adi="ADMIN",
                modul="SISTEM",
                islem_turu="YEDEKLEME",
                belge_kodu="GLOBAL-SISTEM-YEDEGI.SQL",
                gerekce="Global sistem yedeği",
            )
        )

        # Şirket kısaltmalı yıllık sayaç izolasyonu (MRM-CN-2026-0001 vs ANK-CN-2026-0001)
        cn_f1, e1 = create_reklamasyon(
            s,
            {
                "cari_id": str(ids["cari_a_id"]),
                "tarih": "2026-12-15",
                "para_birimi": "USD",
                "tutar": "50,00",
                "gerekce": "TON_FARKI",
                "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
            },
            firma_id=f1_id,
            user_id=ids["admin_id"],
        )
        cn_f2, e2 = create_reklamasyon(
            s,
            {
                "cari_id": str(ids["cari_b_id"]),
                "tarih": "2026-12-15",
                "para_birimi": "USD",
                "tutar": "75,00",
                "gerekce": "TON_FARKI",
                "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
            },
            firma_id=f2_id,
            user_id=ids["admin_id"],
        )
        assert not e1 and cn_f1 is not None and cn_f1.reklamasyon_no == "MRM-CN-2026-0001"
        assert not e2 and cn_f2 is not None and cn_f2.reklamasyon_no == "ANK-CN-2026-0001"

        # Firma B carisiyle Firma A adına satış faturası kesme denemesi engellenmeli
        cross_ftr, cross_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRACAT",
                "cari_id": str(ids["cari_b_id"]),
                "fatura_tarihi": "2026-12-15",
                "para_birimi": "USD",
            },
            lines=[
                {
                    "aciklama": "PLAKA",
                    "miktar": "10,000",
                    "birim": "m2",
                    "birim_fiyat": "30,00",
                }
            ],
            firma_id=f1_id,
        )
        assert cross_ftr is None and any("müşteri carisi" in e for e in cross_errs)
        s.commit()

    # HTTP üzerinden Firma B yöneticisi: Firma A'nın Cari, Ürün ve Global Denetim kayıtlarına erişememeli
    client_b = app.test_client()
    _login(client_b, "MGR_FIRMA_B", "GucluSifre!2026", f2_id)

    assert "FİRMA B ÖZEL MÜŞTERİ LTD." in client_b.get("/master-data/cariler").text
    assert "FİRMA A MÜŞTERİ TEDARİKÇİ LTD." not in client_b.get("/master-data/cariler").text
    assert "BURDUR BEJ PLAKA" in client_b.get("/master-data/urunler").text
    assert "AFYON BEYAZ PLAKA" not in client_b.get("/master-data/urunler").text

    # Global arama (/search) hem Cariler hem Urunler için firma_id izole olmalı
    r_search = client_b.get("/search?q=0001")
    assert r_search.status_code == 200
    assert "FİRMA B ÖZEL MÜŞTERİ LTD." in r_search.text
    assert "BURDUR BEJ PLAKA" in r_search.text
    assert "FİRMA A MÜŞTERİ TEDARİKÇİ LTD." not in r_search.text
    assert "AFYON BEYAZ PLAKA" not in r_search.text

    # Doğrudan ID ile Firma A Cari & Ürün erişimleri 404 dönmeli
    assert client_b.get(f"/master-data/cariler/{ids['cari_a_id']}/duzenle").status_code == 404
    assert client_b.get(f"/master-data/urunler/{ids['urun_a_id']}/duzenle").status_code == 404
    assert client_b.get(f"/cari/{ids['cari_a_id']}").status_code == 404
    assert client_b.get(f"/cari/{ids['cari_a_id']}/ekstre").status_code == 404
    assert client_b.get(f"/cari/api/cari-belgeler/{ids['cari_a_id']}").status_code == 404

    # Sistem yöneticisi olmayan Firma B yöneticisi denetim kayıtlarına erişememeli (403)
    r_audit_b = client_b.get("/sistem/denetim-kayitlari")
    assert r_audit_b.status_code == 403


# ============================================================================
# P0-3: EKSİK KDV DÖNEM KİLİTLERİ (KUR FARKI, İADE, REKLAMASYON, YÜKLENİLEN KDV)
# ============================================================================


def test_p0_3_vat_period_lock_blocks_fx_returns_claims_consignment_and_allocated_vat(
    p0_env,
) -> None:
    _, TestSession, ids = p0_env
    fid = ids["f1_id"]
    cid = ids["cari_a_id"]
    did = ids["depo_a_id"]

    today = date.today()
    open_year, open_month = today.year, today.month
    open_donem = f"{open_year:04d}-{open_month:02d}"
    d10 = date(open_year, open_month, 10)
    d12 = date(open_year, open_month, 12)
    d14 = date(open_year, open_month, 14)
    d15 = date(open_year, open_month, 15)
    d16 = date(open_year, open_month, 16)
    d17 = date(open_year, open_month, 17)
    d18 = date(open_year, open_month, 18)
    d20 = date(open_year, open_month, 20)
    d22 = date(open_year, open_month, 22)
    d23 = date(open_year, open_month, 23)
    d24 = date(open_year, open_month, 24)
    d25 = date(open_year, open_month, 25)

    with TestSession() as s:
        # Açık dönem (date.today() ayı) içindeyken kur farkı doğuracak USD satış faturası + tahsilat ve bir iade/reklamasyon/yüklenilen KDV hazırla
        ftr_nov, ftr_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(cid),
                "fatura_tarihi": d10.isoformat(),
                "para_birimi": "USD",
                "kur": "38,2000",
                "kdv_orani": "20",
            },
            lines=[
                {
                    "aciklama": "USD SATIŞ",
                    "miktar": "10,000",
                    "birim": "m2",
                    "birim_fiyat": "100,00",
                }
            ],
            firma_id=fid,
            user_id=ids["admin_id"],
        )
        assert not ftr_errs and ftr_nov is not None
        ok_app, _ = approve_sales_invoice(s, ftr_nov, user_id=ids["admin_id"])
        assert ok_app

        # 20. günde daha yüksek kurla tahsilat -> pozitif kur farkı doğurur
        create_cari_hareket(
            s,
            firma_id=fid,
            cari_id=cid,
            tarih=d20,
            hareket_tipi="TAHSILAT",
            islem_alt_tipi="TAHSILAT",
            yon="ALACAK",
            belge_no="THS-NOV-01",
            aciklama="USD Tahsilat",
            para_birimi="USD",
            borc=Decimal("0.00"),
            alacak=Decimal("1200.00"),
            kur_degeri=Decimal("39.2500"),
            bagli_fatura_id=ftr_nov.id,
        )

        # Açık dönem içinde iade, bekleyen reklamasyon, onaylı reklamasyon, konsinye satış ve yüklenilen KDV oluştur
        iade_nov, iade_errs = create_satis_iadesi(
            s,
            {
                "cari_id": str(cid),
                "depo_id": str(did),
                "iade_tarihi": d15.isoformat(),
                "para_birimi": "USD",
                "miktar": "5,000",
                "birim": "M2",
                "birim_fiyat": "40,00",
                "lot_no": "IADE-LOT-NOV",
            },
            firma_id=fid,
            user_id=ids["admin_id"],
        )
        assert not iade_errs and iade_nov is not None

        cn_pending, _ = create_reklamasyon(
            s,
            {
                "cari_id": str(cid),
                "tarih": d16.isoformat(),
                "para_birimi": "USD",
                "tutar": "80,00",
                "gerekce": "CATLAK",
                "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
            },
            firma_id=fid,
            user_id=ids["admin_id"],
            can_approve=False,
        )
        cn_approved, _ = create_reklamasyon(
            s,
            {
                "cari_id": str(cid),
                "tarih": d17.isoformat(),
                "para_birimi": "USD",
                "tutar": "90,00",
                "gerekce": "TON_FARKI",
                "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
            },
            firma_id=fid,
            user_id=ids["admin_id"],
            can_approve=True,
        )
        assert cn_pending is not None and cn_approved is not None

        kns_nov, _ = create_konsinye(
            s,
            {
                "cari_id": str(cid),
                "tarih": d12.isoformat(),
                "para_birimi": "USD",
                "miktar": "20,000",
                "birim_fiyat": "50,00",
            },
            firma_id=fid,
            user_id=ids["admin_id"],
        )
        assert kns_nov is not None
        kns_sale_res, kns_sale_errs = settle_konsinye_sale(
            s,
            kns_nov,
            {
                "tarih": d18.isoformat(),
                "satilan_miktar": "5,000",
                "gerceklesen_birim_fiyat": "45,00",
                "fark_reklamasyon_olustur": "1",
            },
            user_id=ids["admin_id"],
        )
        assert not kns_sale_errs and kns_sale_res is not None

        gf_nov, gf_errs = create_gelen_fatura(
            s,
            {
                "cari_id": str(cid),
                "fatura_no": "GF-NOV-2026-01",
                "fatura_tarihi": d14.isoformat(),
                "gider_tipi": "NAKLIYE",
                "para_birimi": "TRY",
                "matrah": "10000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
            user_id=ids["admin_id"],
        )
        assert not gf_errs and gf_nov is not None
        ok_gf_nov, _ = approve_gelen_fatura(s, gf_nov, user_id=ids["admin_id"])
        assert ok_gf_nov

        ykdv_nov, ykdv_errs = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": open_donem,
                "gelen_fatura_id": str(gf_nov.id),
                "yuklenilen_kdv_tutari": "500,00",
            },
            firma_id=fid,
            kullanici_id=ids["admin_id"],
        )
        assert not ykdv_errs and ykdv_nov is not None

        # ŞİMDİ AÇIK DÖNEMİ KİLİTLE!
        lock_rec, lock_errs = set_kdv_donem_kilidi(
            s,
            firma_id=fid,
            yil=open_year,
            ay=open_month,
            kilitli=True,
            kullanici_id=ids["admin_id"],
            aciklama=f"{open_donem} KDV Beyannamesi verildi",
        )
        assert not lock_errs and lock_rec is not None and lock_rec.kilitli is True

        # 1) Kur Farkı Faturası (hem core hem execute_kur_farki_islem) kilitli dönemde engellenmeli!
        with pytest.raises(KdvDonemKilitliError):
            create_kur_farki_sales_invoice_core(
                s,
                firma_id=fid,
                cari_id=cid,
                fatura_tarihi=d25,
                ara_toplam_try=Decimal("1000.00"),
                kdv_orani=Decimal("20.00"),
                kdv_tutari_try=Decimal("200.00"),
                genel_toplam_try=Decimal("1200.00"),
                aciklama="TEST KRF",
                line_items=[{"kod": "KUR-FARKI", "aciklama": "TEST", "tutar": Decimal("1000.00")}],
            )

        from modules.cari.services import calculate_kur_farki

        calc = calculate_kur_farki(
            s,
            firma_id=fid,
            cari=s.get(Cariler, cid),
            para_birimi="USD",
            yontem="KAPANAN",
            degerleme_tarihi=d25,
        )
        row_keys = [r["row_key"] for r in calc["rows"]]
        assert len(row_keys) >= 1
        krf_res, krf_errs = execute_kur_farki_islem(
            s,
            firma_id=fid,
            cari_id=cid,
            para_birimi="USD",
            yontem="KAPANAN",
            selected_row_keys=row_keys,
            degerleme_tarihi=d25,
            fatura_tarihi=d25,
        )
        assert krf_res is None and any("Kilitli döneme" in e for e in krf_errs)

        # 2) Satıştan İade oluşturma ve iptali kilitli dönemde engellenmeli!
        new_iade, new_iade_errs = create_satis_iadesi(
            s,
            {
                "cari_id": str(cid),
                "depo_id": str(did),
                "iade_tarihi": d22.isoformat(),
                "para_birimi": "USD",
                "miktar": "2,000",
                "birim": "M2",
                "birim_fiyat": "40,00",
            },
            firma_id=fid,
        )
        assert new_iade is None and any("Kilitli döneme" in e for e in new_iade_errs)

        ok_can_iade, can_iade_errs = cancel_satis_iadesi(
            s, iade_nov, gerekce="Kilitli dönem iptal denemesi"
        )
        assert not ok_can_iade and any("Kilitli döneme" in e for e in can_iade_errs)

        # 3) Reklamasyon oluşturma, onaylama, iptal ve Konsinye mutabakat ekleme/silme engellenmeli!
        new_cn, new_cn_errs = create_reklamasyon(
            s,
            {
                "cari_id": str(cid),
                "tarih": d23.isoformat(),
                "para_birimi": "USD",
                "tutar": "60,00",
                "gerekce": "KIRIK",
                "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
            },
            firma_id=fid,
        )
        assert new_cn is None and any("Kilitli döneme" in e for e in new_cn_errs)

        ok_app_cn, app_cn_errs = approve_reklamasyon(s, cn_pending)
        assert not ok_app_cn and any("Kilitli döneme" in e for e in app_cn_errs)

        ok_can_cn, can_cn_errs = cancel_reklamasyon(
            s, cn_approved, gerekce="Kilitli dönem reklamasyon iptali"
        )
        assert not ok_can_cn and any("Kilitli döneme" in e for e in can_cn_errs)

        kns_locked_res, kns_locked_errs = settle_konsinye_sale(
            s,
            kns_nov,
            {
                "tarih": d24.isoformat(),
                "satilan_miktar": "2,000",
                "gerceklesen_birim_fiyat": "45,00",
            },
        )
        assert kns_locked_res is None and any("Kilitli döneme" in e for e in kns_locked_errs)

        ok_del_kns, del_kns_errs = delete_konsinye_satisi(
            s, kns_nov, int(kns_sale_res["satis_id"])
        )
        assert not ok_del_kns and any("Kilitli döneme" in e for e in del_kns_errs)

        # 4) Yüklenilen KDV dağıtım ekleme ve silme kilitli dönemde engellenmeli!
        ykdv_locked, ykdv_locked_errs = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": open_donem,
                "gelen_fatura_id": str(gf_nov.id),
                "yuklenilen_kdv_tutari": "250,00",
            },
            firma_id=fid,
        )
        assert ykdv_locked is None and any("Kilitli döneme" in e for e in ykdv_locked_errs)

        ok_del_ykdv, del_ykdv_errs = delete_yuklenilen_kdv_kalemi(s, ykdv_nov)
        assert not ok_del_ykdv and any("Kilitli döneme" in e for e in del_ykdv_errs)

        # 5) En az 10 karakter gerekçe ile kilit açıldığında işlemler yapılabilmeli
        short_unlock, short_errs = set_kdv_donem_kilidi(
            s,
            firma_id=fid,
            yil=open_year,
            ay=open_month,
            kilitli=False,
            aciklama="kısa",
        )
        assert short_unlock is None and any("10 karakter" in e for e in short_errs)

        unlocked, un_errs = set_kdv_donem_kilidi(
            s,
            firma_id=fid,
            yil=open_year,
            ay=open_month,
            kilitli=False,
            kullanici_id=ids["admin_id"],
            aciklama="Düzeltme beyannamesi için muhasebe müdürü onayıyla açıldı",
        )
        assert not un_errs and unlocked is not None and not unlocked.kilitli

        ok_del_ykdv_after, _ = delete_yuklenilen_kdv_kalemi(s, ykdv_nov)
        assert ok_del_ykdv_after


# ============================================================================
# P0-7: 5–10 YILLIK GPG ŞİFRELİ YASAL ARŞİV KATMANI (backups/arsiv/)
# ============================================================================


def test_p0_7_gpg_encrypted_archive_layer_isolation_retention_and_restore(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    backup_dir = tmp_path / "backups"
    uploads_dir = tmp_path / "uploads"
    (uploads_dir / "belgeler").mkdir(parents=True, exist_ok=True)
    sample_pdf = uploads_dir / "belgeler" / "vuk_arsiv_fatura.pdf"
    sample_pdf.write_bytes(MINIMAL_PDF)

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "app.py").write_text("print('mermer')\n", encoding="utf-8")

    # sahte pg_dump + restore simülasyonu
    def _fake_pg_dump(*, target_sql_path: Path, database_url: str | None = None):
        _ = database_url
        target_sql_path.write_text("-- MermerERP PostgreSQL Archive Dump\nSELECT 1;\n", encoding="utf-8")
        return "mermer_erp", None

    monkeypatch.setattr(core_backup, "_run_pg_dump_to_file", _fake_pg_dump)

    # 1) Fail-Closed: GPG tanımlı değilken arşiv üretimi kesinlikle reddedilmeli ve arsiv/ boş kalmalı
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.delenv("BACKUP_GPG_RECIPIENT", raising=False)
    no_gpg_res, no_gpg_err = core_backup.create_archive_backup(
        period="aylik",
        backup_dir=backup_dir,
        uploads_dir=uploads_dir,
        project_root=proj_dir,
        upload_cloud=False,
    )
    assert no_gpg_res is None
    assert no_gpg_err is not None and "GPG şifrelemesi" in no_gpg_err
    assert not list((backup_dir / "arsiv").glob("*")) if (backup_dir / "arsiv").exists() else True

    # 2) GPG şifreleme + çözme kancasını etkinleştir (XOR/ters çevirme ile gerçek şifreli içerik simülasyonu)
    fake_gpg_exe = tmp_path / "fake_gpg.exe"
    fake_gpg_exe.write_bytes(b"MZ")
    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "CokGucluYasalArsivParolasi!2026")
    monkeypatch.setattr(core_backup, "find_gpg_binary", lambda: str(fake_gpg_exe))

    def _mock_encrypt_with_gpg(source_path: Path, *, output_dir: Path | None = None):
        dest = (output_dir or source_path.parent) / f"{source_path.name}.gpg"
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = source_path.read_bytes()
        dest.write_bytes(b"GPG_AES256_HEADER::" + bytes(b ^ 0x5A for b in raw))
        return dest, None

    def _mock_decrypt_gpg(encrypted_path: Path, *, output_path: Path | None = None):
        out = output_path or encrypted_path.with_name(encrypted_path.name[: -len(".gpg")])
        payload = encrypted_path.read_bytes()
        assert payload.startswith(b"GPG_AES256_HEADER::")
        enc_body = payload[len(b"GPG_AES256_HEADER::") :]
        out.write_bytes(bytes(b ^ 0x5A for b in enc_body))
        return out, None

    monkeypatch.setattr(core_backup, "encrypt_file_with_gpg", _mock_encrypt_with_gpg)
    monkeypatch.setattr(core_backup, "decrypt_gpg_file", _mock_decrypt_gpg)

    ref_dt = datetime(2026, 12, 26, 3, 0, 0)
    arch_info, arch_err = core_backup.create_archive_backup(
        period="aylik",
        ref_date=ref_dt,
        backup_dir=backup_dir,
        uploads_dir=uploads_dir,
        project_root=proj_dir,
        upload_cloud=False,
    )
    assert arch_err is None and arch_info is not None and arch_info["skipped"] is False
    db_gpg = Path(arch_info["db"]["path"])
    up_gpg = Path(arch_info["uploads"]["path"])
    sys_gpg = Path(arch_info["system"]["path"])
    for p in (db_gpg, up_gpg, sys_gpg):
        assert p.is_file() and p.parent.name == "arsiv" and p.name.endswith(".gpg")
        assert p.read_bytes().startswith(b"GPG_AES256_HEADER::")
        sha_state, _ = core_backup.verify_sha256(p)
        assert sha_state == "valid"

    # Aynı ay için skip_if_period_exists=True tekrar çağrıldığında mükerrer üretmeden atlamalı
    skipped_info, skipped_err = core_backup.create_archive_backup(
        period="aylik",
        ref_date=ref_dt,
        backup_dir=backup_dir,
        uploads_dir=uploads_dir,
        project_root=proj_dir,
        upload_cloud=False,
        skip_if_period_exists=True,
    )
    assert skipped_err is None and skipped_info is not None and skipped_info["skipped"] is True

    # 3) 30 günlük operasyonel rotasyon 45 günlük veri/ yedeğini silmeli ama 800 günlük arsiv/ yedeğine DOKUNMAMALI!
    auto_res = run_auto_backup(
        upload_cloud=False,
        auto_archive=True,
        backup_dir=backup_dir,
        uploads_dir=uploads_dir,
        project_root=proj_dir,
    )
    assert auto_res["ok"] is True
    daily_db = Path(auto_res["data"]["db"]["path"])
    old_45d = (datetime.now() - timedelta(days=45)).timestamp()
    old_800d = (datetime.now() - timedelta(days=800)).timestamp()
    os.utime(daily_db, (old_45d, old_45d))
    core_backup._clear_file_immutable(db_gpg)
    os.utime(db_gpg, (old_800d, old_800d))
    core_backup._mark_file_immutable(db_gpg)

    ret_30 = core_backup.apply_retention_policy(retention_days=30, backup_dir=backup_dir)
    assert f"veri/{daily_db.name}" in ret_30["deleted_files"]
    assert not daily_db.exists()
    # 800 günlük arşiv dosyası 30 günlük temizlikten sağ çıkmalı!
    assert db_gpg.is_file()

    # 4) Yasal arşiv saklama süresi 5 yılın (1825 gün) altına düşürülemez
    saved_bad, bad_err = core_backup.save_backup_settings(
        cloud_enabled=False,
        rclone_remote="",
        retention_days=30,
        archive_retention_days=365,
        backup_dir=backup_dir,
    )
    assert saved_bad is None and bad_err is not None and "1825" in bad_err
    with pytest.raises(ValueError, match="1825"):
        core_backup.apply_archive_retention_policy(
            archive_retention_days=900,
            backup_dir=backup_dir,
        )

    # 800 günlük arşiv 10 yıllık (3650 gün) arşiv temizliğinde korunmalı
    arch_ret_keep = core_backup.apply_archive_retention_policy(
        archive_retention_days=3650,
        backup_dir=backup_dir,
    )
    assert arch_ret_keep["deleted_count"] == 0
    assert db_gpg.is_file()

    # 5) Geri Yükleme (Restore): GPG şifreli arşiv DB + eşleşen GPG şifreli arşiv Uploads doğrudan geri yüklenebilmeli!
    restored_sql_holder: list[str] = []

    def _fake_restore_db(backup_path: Path, *, database_url: str | None = None):
        _ = database_url
        import gzip as _gz

        with _gz.open(backup_path, "rt", encoding="utf-8") as fh:
            restored_sql_holder.append(fh.read())
        return True, None

    monkeypatch.setattr(core_backup, "restore_database_file", _fake_restore_db)
    # uploads klasörünü silip arşivden geri geldiğini doğrula
    shutil.rmtree(uploads_dir)
    restore_res, restore_err = core_backup.restore_backup(
        source="local",
        rel_path=f"arsiv/{db_gpg.name}",
        backup_dir=backup_dir,
        uploads_dir=uploads_dir,
        restore_matching_uploads=True,
    )
    assert restore_err is None and restore_res is not None
    assert restore_res["gpg_decrypted"] is True
    assert restore_res["db_restored"] is True
    assert restore_res["paired_uploads_file"] == up_gpg.name
    assert restore_res["uploads_restored_count"] == 1
    assert "MermerERP PostgreSQL Archive Dump" in restored_sql_holder[0]
    assert (uploads_dir / "belgeler" / "vuk_arsiv_fatura.pdf").read_bytes() == MINIMAL_PDF

    # 6) 11 yıllık (4000 gün) süresi dolmuş arşiv 10 yıllık (3650 gün) rotasyonda salt-okunur kilidi kaldırılarak temizlenmeli
    old_4000d = (datetime.now() - timedelta(days=4000)).timestamp()
    for p in (db_gpg, up_gpg, sys_gpg):
        core_backup._clear_file_immutable(p)
        os.utime(p, (old_4000d, old_4000d))
        core_backup._mark_file_immutable(p)

    arch_ret_del = core_backup.apply_archive_retention_policy(
        archive_retention_days=3650,
        backup_dir=backup_dir,
    )
    assert arch_ret_del["deleted_count"] == 3
    assert not db_gpg.exists() and not up_gpg.exists() and not sys_gpg.exists()
