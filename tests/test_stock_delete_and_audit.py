"""Gerekçeli & Denetim İzli Tekil/Toplu Stok Silme ve Merkezi Sistem Denetim Raporu testleri."""

from __future__ import annotations

import io
import json
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook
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
    Depolar,
    DovizKurlari,
    Firmalar,
    KullaniciFirmaYetkileri,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
    build_default_permissions,
)
from modules.siparis.models import SiparisKalemleri, Siparisler
from modules.stok.models import StokHareketleri, StokLotlari, StokMaliyetKalemleri
from modules.stok.services import (
    add_stock_cost_item,
    create_stok_hareketi,
    create_structured_stock_entry,
    delete_stock_lots,
    import_stock_rows_from_excel,
)
from modules.uretim.services import complete_cutting_order, create_cutting_order


def _make_xlsx_bytes(rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "PLAKA"
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


@pytest.fixture()
def audit_env(monkeypatch):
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
        tas_trv = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        yuzey_cilali = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "CİLALI"))
        assert firma and admin and tas_trv and yuzey_cilali
        firma.kisa_kod = "MLS"
        tas_trv.ozgul_agirlik = Decimal("2.50")

        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 14),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        depo1 = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-01",
            depo_adi="ANA DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        depo2 = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-02",
            depo_adi="ŞUBE DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="TED-001",
            unvan="DENİZLİ OCAK A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        musteri = Cariler(
            cari_kodu="MUS-001",
            unvan="GLOBAL STONE LTD.",
            cari_tipi="MÜŞTERİ",
            ulke="ABD",
            para_birimi="USD",
            aktif=True,
        )
        op_user = Kullanicilar(
            kullanici_adi="OPERASYON1",
            ad_soyad="Saha Operasyon",
            eposta="op@mermererp.local",
            sifre_hash="",
            sistem_yoneticisi=False,
            aktif=True,
        )
        op_user.set_password("123456")
        s.add_all([depo1, depo2, tedarikci, musteri, op_user])
        s.flush()

        op_yetki = KullaniciFirmaYetkileri(
            kullanici_id=op_user.id,
            firma_id=firma.id,
            rol_adi="OPERASYON",
        )
        op_yetki.set_yetkiler(build_default_permissions("OPERASYON"))
        s.add(op_yetki)
        s.commit()

        env = {
            "session_factory": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "op_user_id": op_user.id,
            "tas_id": tas_trv.id,
            "yuzey_id": yuzey_cilali.id,
            "depo1_id": depo1.id,
            "depo2_id": depo2.id,
            "tedarikci_id": tedarikci.id,
            "musteri_id": musteri.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = True
    env["app"] = app
    return env


def _create_block(session, env, blok_no: str, *, alis_fiyati: str = "100,00") -> StokLotlari:
    lots, errs = create_structured_stock_entry(
        session,
        {
            "kategori": "BLOK",
            "blok_no": blok_no,
            "tas_cinsi_id": str(env["tas_id"]),
            "depo_id": str(env["depo1_id"]),
            "uretici_id": str(env["tedarikci_id"]),
            "kaynak": "SATIN ALMA",
            "alis_tipi": "YURT İÇİ (KDV'Lİ)",
            "alis_kdv_orani": "20",
            "fiyatlandirma_birimi": "TON",
            "boy_cm": "200",
            "yukseklik_cm": "150",
            "genislik_cm": "100",
            "tonaj": "10,000",
            "alis_fiyati": alis_fiyati,
            "para_birimi": "USD",
            "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
            "fatura_no": f"FTR-{blok_no}",
            "giris_tarihi": "2026-12-14",
        },
        firma_id=env["firma_id"],
    )
    assert not errs, errs
    assert len(lots) == 1
    return lots[0]


def test_single_stock_delete_rolls_back_costs_and_cari_and_writes_audit(audit_env):
    Session = audit_env["session_factory"]
    with Session() as s:
        lot = _create_block(s, audit_env, "BLK-DEL-01", alis_fiyati="100,00")
        lot_id = lot.id

        # Ek nakliye maliyeti ekle (tedarikçi cariye 240,00 USD brüt işlenir)
        item, errs = add_stock_cost_item(
            s,
            lot,
            {
                "maliyet_turu": "NAKLIYE",
                "tutar": "200,00",
                "para_birimi": "USD",
                "kdv_orani": "20",
                "kdv_dahil": "",
                "tedarikci_cari_id": str(audit_env["tedarikci_id"]),
                "belge_no": "NKL-01",
                "islem_tarihi": "2026-12-14",
                "aciklama": "Ocak nakliye",
            },
            user_id=audit_env["admin_id"],
        )
        assert not errs and item is not None

        bakiye_before = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == audit_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == audit_env["tedarikci_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        # Alış: 10 ton * 100 USD = 1.000 net + %20 KDV = 1.200 USD; Nakliye: 200 net + %20 KDV = 240 USD -> 1.440 USD
        assert bakiye_before is not None
        assert bakiye_before.alacak_toplami == Decimal("1440.00")

    # Kısa gerekçe reddedilmeli
    client = audit_env["app"].test_client()
    resp_short = client.post(
        f"/stok/lot/{lot_id}/sil",
        data={"gerekce": "abc"},
        follow_redirects=True,
    )
    assert resp_short.status_code == 200
    assert "en az 5 karakter" in resp_short.get_data(as_text=True)

    with Session() as s:
        assert s.get(StokLotlari, lot_id) is not None

    # Geçerli gerekçeyle sil
    resp_ok = client.post(
        f"/stok/lot/{lot_id}/sil",
        data={"gerekce": "Yanlış blok numarası ve hatalı ölçü ile girildi"},
        follow_redirects=True,
    )
    assert resp_ok.status_code == 200
    assert "denetim kaydı oluşturularak silindi" in resp_ok.get_data(as_text=True)

    with Session() as s:
        assert s.get(StokLotlari, lot_id) is None
        assert s.scalars(select(StokHareketleri).where(StokHareketleri.lot_id == lot_id)).all() == []
        assert (
            s.scalars(
                select(StokMaliyetKalemleri).where(StokMaliyetKalemleri.stok_lot_id == lot_id)
            ).all()
            == []
        )

        # Cari hareketleri iptal edilmiş ve firma cari bakiyesi sıfırlanmış olmalı
        hareketler = s.scalars(
            select(CariHareketleri).where(CariHareketleri.cari_id == audit_env["tedarikci_id"])
        ).all()
        assert len(hareketler) == 2
        assert all(h.durum == "İPTAL" and not h.aktif for h in hareketler)

        bakiye_after = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == audit_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == audit_env["tedarikci_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye_after is not None
        assert bakiye_after.alacak_toplami == Decimal("0.00")

        # Denetim kaydı yazılmış ve tam anlık görüntü saklanmış olmalı
        audit_row = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "STOK",
                DenetimKayitlari.islem_turu == "SILME",
                DenetimKayitlari.belge_kodu == "BLK-DEL-01",
            )
        )
        assert audit_row is not None
        assert "Yanlış blok numarası" in (audit_row.gerekce or "")
        snap = json.loads(audit_row.onceki_ozet or "{}")
        assert snap["stok_kodu"] == "BLK-DEL-01"
        assert len(snap["maliyet_kalemleri"]) == 2


def test_delete_dependency_protection_and_atomic_bulk_rollback(audit_env):
    Session = audit_env["session_factory"]
    with Session() as s:
        clean_blk = _create_block(s, audit_env, "BLK-CLEAN-01")
        reserved_blk = _create_block(s, audit_env, "BLK-RES-01")
        transferred_blk = _create_block(s, audit_env, "BLK-TRN-01")
        cut_blk = _create_block(s, audit_env, "BLK-CUT-01")
        ordered_blk = _create_block(s, audit_env, "BLK-ORD-01")

        # 1) Rezerve durumu
        reserved_blk.durum = "Rezerve"
        s.commit()

        # 2) Depo transfer hareketi görmüş stok
        _, _, trn_errs = create_stok_hareketi(
            s,
            {
                "hareket_tipi": "Depolar Arası Transfer",
                "tarih": "2026-12-14",
                "lot_id": str(transferred_blk.id),
                "miktar": "10,000",
                "hedef_depo_id": str(audit_env["depo2_id"]),
                "aciklama": "Şube transferi",
            },
        )
        assert not trn_errs

        # 3) Kesim emrine girmiş blok ve kesimden türeyen plaka
        emir, cut_errs = create_cutting_order(
            s,
            {
                "kaynak_blok_id": str(cut_blk.id),
                "uretim_tipi": "KENDI_TESIS",
                "hedef_depo_id": str(audit_env["depo1_id"]),
                "hedef_kalinlik_cm": "2",
                "hedef_yuzey": "CİLALI",
                "baslangic_tarihi": "2026-12-14",
            },
            firma_id=audit_env["firma_id"],
            user_id=audit_env["admin_id"],
        )
        assert not cut_errs and emir is not None
        _, created_slabs, comp_errs = complete_cutting_order(
            s,
            emir,
            {"tamamlanma_tarihi": "2026-12-14"},
            slab_groups=[{"boy_cm": "200", "yukseklik_cm": "150", "kalinlik_cm": "2", "adet": "2"}],
            user_id=audit_env["admin_id"],
        )
        assert not comp_errs and created_slabs
        derived_slab_id = created_slabs[0]["id"]

        # 4) Sipariş kalemine bağlı blok (Stokta görünse bile siparişe bağlı)
        sip = Siparisler(
            firma_id=audit_env["firma_id"],
            olusturan_kullanici_id=audit_env["admin_id"],
            siparis_no="MLS-2026-0001",
            belge_tipi="PROFORMA",
            durum="TASLAK",
            cari_id=audit_env["musteri_id"],
            siparis_tarihi=date(2026, 12, 14),
            para_birimi="USD",
            tcmb_kuru=Decimal("40.0000"),
            satis_turu="IHRACAT",
        )
        sip.kalemler.append(
            SiparisKalemleri(
                sira_no=1,
                kategori="BLOK",
                tas_cinsi_id=audit_env["tas_id"],
                miktar=Decimal("10.000"),
                birim="TON",
                birim_fiyat=Decimal("200.00"),
                satir_toplam=Decimal("2000.00"),
                rezerve_lot_id=ordered_blk.id,
            )
        )
        s.add(sip)
        s.commit()

        # Her bağımlılık türü ayrı ayrı reddedilmeli
        for target_id, expected_hint in (
            (reserved_blk.id, "Rezerve"),
            (transferred_blk.id, "hareketi görmüş"),
            (cut_blk.id, "kesim emrine girmiş"),
            (derived_slab_id, "kesim / üretimden türemiş"),
            (ordered_blk.id, "MLS-2026-0001"),
        ):
            deleted, errs = delete_stock_lots(
                s,
                [target_id],
                "Bağımlılık kontrolü testi",
                firma_id=audit_env["firma_id"],
            )
            assert deleted == []
            assert any(expected_hint in e for e in errs), f"Expected '{expected_hint}' in {errs}"

        # Atomik hep-ya-da-hiç: 1 temiz + 1 engelli stok toplu silinmek istenirse HİÇBİRİ silinmemeli
        deleted, errs = delete_stock_lots(
            s,
            [clean_blk.id, reserved_blk.id],
            "Toplu silme atomiklik testi",
            firma_id=audit_env["firma_id"],
        )
        assert deleted == []
        assert errs
        assert s.get(StokLotlari, clean_blk.id) is not None
        assert s.get(StokLotlari, reserved_blk.id) is not None


def test_bulk_delete_reduces_shared_excel_cari_hareket_proportionally(audit_env):
    Session = audit_env["session_factory"]
    xlsx_bytes = _make_xlsx_bytes(
        [
            ["Blok No", "Boy", "Yükseklik", "Kalınlık", "Adet"],
            ["EXB-100", 200, 100, 2, 2],  # 2 tekil plaka, her biri 2,000 m²
        ]
    )
    with Session() as s:
        lots, meta, errs = import_stock_rows_from_excel(
            s,
            file_bytes=xlsx_bytes,
            filename="plakalar.xlsx",
            form={
                "kategori": "PLAKA",
                "depo_id": str(audit_env["depo1_id"]),
                "tas_cinsi_id": str(audit_env["tas_id"]),
                "yuzey_islemi_id": str(audit_env["yuzey_id"]),
                "tedarikci_id": str(audit_env["tedarikci_id"]),
                "kaynak": "SATIN ALMA",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "kdv_orani": "20",
                "alis_fiyati": "50,00",  # 2 m² * 50 USD = 100 net, 120 brüt per slab -> toplam 240 brüt
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "fatura_no": "FTR-EXL-100",
                "giris_tarihi": "2026-12-14",
            },
            mapping={"blok_no": 0, "boy_cm": 1, "yukseklik_cm": 2, "kalinlik_cm": 3, "adet": 4},
            firma_id=audit_env["firma_id"],
            user_id=audit_env["admin_id"],
        )
        assert not errs and len(lots) == 2
        ch_id = meta["cari_hareket_id"]
        assert ch_id is not None
        lot1_id, lot2_id = lots[0].id, lots[1].id

        ch_before = s.get(CariHareketleri, ch_id)
        assert ch_before is not None and ch_before.alacak == Decimal("240.00")

        # İlk plakayı sil -> paylaşımlı cari hareket 240 -> 120 USD'ye düşmeli (iptal edilmeden)
        deleted1, errs1 = delete_stock_lots(
            s,
            [lot1_id],
            "Hatalı ilk plaka temizlendi",
            firma_id=audit_env["firma_id"],
        )
        assert not errs1 and len(deleted1) == 1
        s.expire_all()
        ch_mid = s.get(CariHareketleri, ch_id)
        assert ch_mid is not None and ch_mid.aktif and ch_mid.alacak == Decimal("120.00")

        bakiye_mid = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == audit_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == audit_env["tedarikci_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye_mid is not None and bakiye_mid.alacak_toplami == Decimal("120.00")

    # İkinci plakayı toplu silme rotası üzerinden sil -> paylaşımlı cari hareket tamamen İPTAL olmalı
    client = audit_env["app"].test_client()
    resp = client.post(
        "/stok/lotlar/toplu-sil",
        data={"lot_ids": [str(lot2_id)], "gerekce": "Kalan hatalı plaka toplu silindi"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "denetim izi oluşturularak silindi" in resp.get_data(as_text=True)

    with Session() as s:
        ch_end = s.get(CariHareketleri, ch_id)
        assert ch_end is not None and not ch_end.aktif and ch_end.durum == "İPTAL"
        bakiye_end = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.firma_id == audit_env["firma_id"],
                CariFirmaBakiyeleri.cari_id == audit_env["tedarikci_id"],
                CariFirmaBakiyeleri.para_birimi == "USD",
            )
        )
        assert bakiye_end is not None and bakiye_end.alacak_toplami == Decimal("0.00")


def test_rbac_blocks_non_admin_from_delete_and_audit_report(audit_env):
    Session = audit_env["session_factory"]
    with Session() as s:
        lot = _create_block(s, audit_env, "BLK-RBAC-01")
        lot_id = lot.id

    app = audit_env["app"]
    app.config["TEST_BYPASS_AUTH"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = audit_env["op_user_id"]
        sess["aktif_firma_id"] = audit_env["firma_id"]

    assert client.post(f"/stok/lot/{lot_id}/sil", data={"gerekce": "Yetkisiz deneme"}).status_code == 403
    assert client.post("/stok/lotlar/toplu-sil", data={"lot_ids": [str(lot_id)], "gerekce": "Yetkisiz deneme"}).status_code == 403
    assert client.get("/sistem/denetim-kayitlari").status_code == 403
    assert client.get("/sistem/denetim-kayitlari/export?format=excel").status_code == 403
    assert client.get("/sistem/denetim-kayitlari/export?format=pdf").status_code == 403

    with Session() as s:
        assert s.get(StokLotlari, lot_id) is not None


def test_central_audit_log_report_filters_and_excel_pdf_exports(audit_env):
    Session = audit_env["session_factory"]
    with Session() as s:
        lot = _create_block(s, audit_env, "BLK-AUD-99")
        deleted, errs = delete_stock_lots(
            s,
            [lot.id],
            "Denetim raporu filtre ve dışa aktarım testi",
            firma_id=audit_env["firma_id"],
        )
        assert not errs and deleted == ["BLK-AUD-99"]

    client = audit_env["app"].test_client()

    # Admin Panosu üzerinde Sistem Denetim Kayıtları kartı görünmeli
    admin_hub_resp = client.get("/hub/admin-panosu")
    assert admin_hub_resp.status_code == 200
    assert "/sistem/denetim-kayitlari" in admin_hub_resp.get_data(as_text=True)

    # Liste ekranı ve filtreler
    today_iso = date.today().isoformat()
    resp = client.get(
        f"/sistem/denetim-kayitlari?modul=STOK&islem_turu=SILME&q=BLK-AUD-99&baslangic={today_iso}&bitis={today_iso}"
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "BLK-AUD-99" in html
    assert "Denetim raporu filtre ve dışa aktarım testi" in html

    # Excel dışa aktarımı
    xlsx_resp = client.get(
        "/sistem/denetim-kayitlari/export?format=excel&modul=STOK&islem_turu=SILME&q=BLK-AUD-99"
    )
    assert xlsx_resp.status_code == 200
    assert "spreadsheetml" in xlsx_resp.content_type
    wb = load_workbook(io.BytesIO(xlsx_resp.data))
    ws = wb.active
    assert ws is not None
    all_values = [
        str(cell)
        for row in ws.iter_rows(values_only=True)
        for cell in row
        if cell is not None
    ]
    assert any("BLK-AUD-99" in v for v in all_values)
    assert any("Denetim raporu filtre ve dışa aktarım testi" in v for v in all_values)

    # PDF dışa aktarımı
    pdf_resp = client.get(
        "/sistem/denetim-kayitlari/export?format=pdf&modul=STOK&islem_turu=SILME&q=BLK-AUD-99"
    )
    assert pdf_resp.status_code == 200
    assert pdf_resp.content_type == "application/pdf"
    assert pdf_resp.data.startswith(b"%PDF-")
