"""4 Adımlı Akıllı Excel'den Toplu Stok & Kesim Listesi İçe Aktarma testleri."""

from __future__ import annotations

import io
import json
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import Workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.excel_import import auto_map_columns, inspect_excel_workbook, parse_mapped_excel_rows
from core.models import (
    CariFirmaBakiyeleri,
    CariHareketleri,
    Cariler,
    Depolar,
    DovizKurlari,
    Firmalar,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from modules.stok.models import StokLotlari, StokMaliyetKalemleri
from modules.stok.services import create_structured_stock_entry
from modules.uretim.models import UretimEmirleri
from modules.uretim.services import create_cutting_order


def _make_xlsx_bytes(sheets: dict[str, list[list[object]]]) -> bytes:
    """Bellekte gerçek bir `.xlsx` dosyası üretir."""
    wb = Workbook()
    first = True
    for name, rows in sheets.items():
        if first:
            ws = wb.active
            ws.title = name
            first = False
        else:
            ws = wb.create_sheet(title=name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


@pytest.fixture()
def excel_env(monkeypatch):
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
                tarih=date(2026, 12, 13),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.7800"),
                eur_satis=Decimal("44.0000"),
            )
        )

        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-EXL",
            depo_adi="EXCEL ANA DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="TED-EXL-01",
            unvan="DENİZLİ OCAK & MERMER A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        fason_cari = Cariler(
            cari_kodu="FSN-EXL-01",
            unvan="EGE FASON KESİM FABRİKASI",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([depo, tedarikci, fason_cari])
        s.commit()

        env = {
            "Session": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "tas_trv_id": tas_trv.id,
            "yuzey_cilali_id": yuzey_cilali.id,
            "depo_id": depo.id,
            "tedarikci_id": tedarikci.id,
            "fason_cari_id": fason_cari.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    env["app"] = app
    return env


def _login_admin(client, firma_id: int, admin_id: int) -> None:
    _ = admin_id
    client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})


def test_excel_auto_mapping_and_summary_row_filtering():
    """Türkçe & İngilizce başlıkların otomatik eşleştiğini ve boş/toplam satırlarının filtrelendiğini doğrular."""
    blok_bytes = _make_xlsx_bytes(
        {
            "Sayfa1": [
                ["Block No", "Length (cm)", "Height", "Width", "Material", "Weight", "Price", "Note"],
                ["BLK-101", 300, 200, 150, "Traverten", 22.5, 1200, "1. kalite"],
                ["BLK-102", 280, 180, 140, "Traverten", 18.0, 1150, ""],
                ["", "", "", "", "", "", "", ""],
                ["TOPLAM", "", "", "", "", 40.5, "", ""],
                ["NOT: Ocak teslim fiyatıdır.", "", "", "", "", "", "", ""],
            ]
        }
    )

    info = inspect_excel_workbook(blok_bytes, "blok_listesi.xlsx", mode="stok")
    assert info["sheet_count"] == 1
    assert info["total_rows"] == 2
    auto_map = info["sheets"][0]["auto_mappings"]["BLOK"]
    assert auto_map["blok_no"] == 0
    assert auto_map["boy_cm"] == 1
    assert auto_map["yukseklik_cm"] == 2
    assert auto_map["en_cm"] == 3
    assert auto_map["cinsi"] == 4
    assert auto_map["tonaj"] == 5
    assert auto_map["alis_fiyati"] == 6
    assert auto_map["aciklama"] == 7

    parsed = parse_mapped_excel_rows(
        blok_bytes,
        "blok_listesi.xlsx",
        sheet_name="Sayfa1",
        kategori="BLOK",
        mapping=auto_map,
    )
    assert parsed["errors"] == []
    assert parsed["summary"]["valid_count"] == 2
    assert parsed["summary"]["skipped_count"] == 3
    assert parsed["summary"]["total_ton_raw"] == "40.500"

    # Türkçe PLAKA başlıkları
    plaka_map = auto_map_columns(
        ["Blok No", "Boy (cm)", "Yükseklik (cm)", "Kalınlık", "Özellik", "Cins", "Adet", "Fiyat", "Açıklama"],
        "PLAKA",
    )
    assert plaka_map["blok_no"] == 0
    assert plaka_map["boy_cm"] == 1
    assert plaka_map["yukseklik_cm"] == 2
    assert plaka_map["kalinlik_cm"] == 3
    assert plaka_map["yuzey_islemi"] == 4
    assert plaka_map["cinsi"] == 5
    assert plaka_map["adet"] == 6
    assert plaka_map["alis_fiyati"] == 7
    assert plaka_map["aciklama"] == 8


def test_excel_import_blok_with_kdv_dahil_and_cari(excel_env):
    """Blok .xlsx içe aktarmada KDV dahil fiyattan net maliyet ayrıştırma ve cari hareketi doğrulaması."""
    app = excel_env["app"]
    Session = excel_env["Session"]

    # 2 blok: toplam 30 ton × 1.200 TRY/ton (KDV %20 dahil) = 36.000 TRY brüt -> 30.000 TRY net, 6.000 TRY KDV
    xlsx_bytes = _make_xlsx_bytes(
        {
            "Bloklar": [
                ["Blok No", "Boy (cm)", "Yükseklik (cm)", "En (cm)", "Tonaj", "Açıklama"],
                ["EXBLK-01", 300, 200, 150, 20, "Ocak A"],
                ["EXBLK-02", 250, 160, 100, 10, "Ocak B"],
                ["TOPLAM", "", "", "", 30, ""],
            ]
        }
    )

    with app.test_client() as client:
        _login_admin(client, excel_env["firma_id"], excel_env["admin_id"])

        # Liste sayfasında buton & modal görünür
        page = client.get("/stok/lotlar")
        assert page.status_code == 200
        assert "Excel&#39;den İçe Aktar" in page.get_data(as_text=True) or "Excel'den İçe Aktar" in page.get_data(as_text=True)

        # Adım 1: Inspect API
        resp_insp = client.post(
            "/stok/api/excel-inspect",
            data={"excel_file": (io.BytesIO(xlsx_bytes), "bloklar.xlsx")},
            content_type="multipart/form-data",
        )
        assert resp_insp.status_code == 200
        insp_data = resp_insp.get_json()
        assert insp_data["ok"] is True
        assert insp_data["total_rows"] == 2
        auto_map = insp_data["sheets"][0]["auto_mappings"]["BLOK"]

        # Adım 3: Preview API
        resp_prev = client.post(
            "/stok/api/excel-preview",
            data={
                "excel_file": (io.BytesIO(xlsx_bytes), "bloklar.xlsx"),
                "sheet_name": "Bloklar",
                "kategori": "BLOK",
                "mapping_json": json.dumps(auto_map),
            },
            content_type="multipart/form-data",
        )
        assert resp_prev.status_code == 200
        prev_data = resp_prev.get_json()
        assert prev_data["ok"] is True
        assert prev_data["summary"]["valid_count"] == 2
        assert prev_data["summary"]["total_ton_raw"] == "30.000"

        # Adım 4: Atomik İçe Aktarma (Yurt içi KDV %20 dahil)
        resp_commit = client.post(
            "/stok/lotlar/excel-ice-aktar",
            data={
                "excel_file": (io.BytesIO(xlsx_bytes), "bloklar.xlsx"),
                "sheet_name": "Bloklar",
                "kategori": "BLOK",
                "mapping_json": json.dumps(auto_map),
                "kaynak": "SATIN ALMA",
                "depo_id": str(excel_env["depo_id"]),
                "konum": "SAHA-A1",
                "tas_cinsi_id": str(excel_env["tas_trv_id"]),
                "tedarikci_id": str(excel_env["tedarikci_id"]),
                "para_birimi": "TRY",
                "alis_fiyati": "1200,00",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT_ICI_KDVLI",
                "fatura_durumu": "FATURALI",
                "fatura_no": "FTR-BLK-2026-01",
                "kdv_orani": "20",
                "kdv_dahil": "on",
                "giris_tarihi": "2026-12-13",
                "fatura_tarihi": "2026-12-13",
                "ajax": "1",
            },
            content_type="multipart/form-data",
        )
        assert resp_commit.status_code == 200
        commit_data = resp_commit.get_json()
        assert commit_data["ok"] is True
        assert commit_data["count"] == 2

    with Session() as s:
        lots = list(
            s.scalars(select(StokLotlari).where(StokLotlari.blok_no.in_(["EXBLK-01", "EXBLK-02"])).order_by(StokLotlari.blok_no)).all()
        )
        assert len(lots) == 2
        # 1200 TRY KDV %20 dahil -> stoğun birim maliyeti KDV hariç 1000,00 TRY olmalı
        assert lots[0].birim_maliyet == Decimal("1000.00")
        assert lots[1].birim_maliyet == Decimal("1000.00")
        assert "KONUM: SAHA-A1" in (lots[0].notlar or "")

        costs = list(
            s.scalars(select(StokMaliyetKalemleri).where(StokMaliyetKalemleri.stok_lot_id.in_([lt.id for lt in lots]))).all()
        )
        assert len(costs) == 2
        assert sum((c.net_tutar for c in costs), Decimal("0.00")) == Decimal("30000.00")
        assert sum((c.kdv_tutari for c in costs), Decimal("0.00")) == Decimal("6000.00")
        assert sum((c.brut_tutar for c in costs), Decimal("0.00")) == Decimal("36000.00")
        # USD karşılığı (30.000 TRY / 40 = 750.00 USD — KDV hariç!)
        assert sum((c.usd_karsiligi for c in costs), Decimal("0.00")) == Decimal("750.00")

        # Tedarikçi carisine KDV dahil brüt 36.000,00 TRY alacak işlenmiş olmalı
        hareketler = list(
            s.scalars(select(CariHareketleri).where(CariHareketleri.cari_id == excel_env["tedarikci_id"])).all()
        )
        assert len(hareketler) == 1
        assert hareketler[0].alacak == Decimal("36000.00")
        assert hareketler[0].belge_no == "FTR-BLK-2026-01"

        bakiye = s.scalar(
            select(CariFirmaBakiyeleri).where(
                CariFirmaBakiyeleri.cari_id == excel_env["tedarikci_id"],
                CariFirmaBakiyeleri.para_birimi == "TRY",
            )
        )
        assert bakiye is not None
        assert bakiye.alacak_toplami == Decimal("36000.00")


def test_excel_import_plaka_start_zero_excluded_and_continuation(excel_env):
    """Plaka .xlsx içe aktarmada 0'dan başlatma, hariç tutulan numaraları atlama, devam numaralama ve KDV hariç/cari brüt doğrulaması."""
    app = excel_env["app"]
    Session = excel_env["Session"]

    # 10 tekil plaka satırı (her biri 250 × 200 cm = 5,000 m² -> toplam 50,000 m²)
    rows_batch1: list[list[object]] = [["Boy", "Yükseklik", "Kalınlık"]]
    for _ in range(10):
        rows_batch1.append([250, 200, 2])
    rows_batch1.append(["GENEL TOPLAM", "", ""])
    xlsx_batch1 = _make_xlsx_bytes({"Sayfa1": rows_batch1})

    with app.test_client() as client:
        _login_admin(client, excel_env["firma_id"], excel_env["admin_id"])

        # Başlangıç No = 0, Hariç Tutulanlar = 5, 7, 8 -> 10 plaka: 00,01,02,03,04,06,09,10,11,12
        # Fiyat = 100 USD/m² (KDV %20 hariç) -> Net 5.000 USD, KDV 1.000 USD, Cariye Brüt 6.000 USD
        resp1 = client.post(
            "/stok/lotlar/excel-ice-aktar",
            data={
                "excel_file": (io.BytesIO(xlsx_batch1), "K6572.xlsx"),
                "sheet_name": "Sayfa1",
                "kategori": "PLAKA",
                "kaynak": "SATIN ALMA",
                "depo_id": str(excel_env["depo_id"]),
                "ortak_blok_no": "K6572",
                "tas_cinsi_id": str(excel_env["tas_trv_id"]),
                "yuzey_islemi_id": str(excel_env["yuzey_cilali_id"]),
                "tedarikci_id": str(excel_env["tedarikci_id"]),
                "para_birimi": "USD",
                "alis_fiyati": "100,00",
                "fiyatlandirma_birimi": "M2",
                "alis_tipi": "YURT_ICI_KDVLI",
                "fatura_durumu": "FATURALI",
                "fatura_no": "FTR-PLK-01",
                "kdv_orani": "20",
                "giris_tarihi": "2026-12-13",
                "fatura_tarihi": "2026-12-13",
                "baslangic_plaka_no": "0",
                "haric_plaka_nolari": "5, 7, 8",
                "ajax": "1",
            },
            content_type="multipart/form-data",
        )
        assert resp1.status_code == 200
        assert resp1.get_json()["count"] == 10

        # Aynı bloğa Başlangıç No boş bırakılarak 2 ek plaka daha yükle -> 13 ve 14 olarak devam etmeli!
        xlsx_batch2 = _make_xlsx_bytes(
            {
                "Sayfa1": [
                    ["Length", "Height"],
                    [250, 200],
                    [250, 200],
                ]
            }
        )
        resp2 = client.post(
            "/stok/lotlar/excel-ice-aktar",
            data={
                "excel_file": (io.BytesIO(xlsx_batch2), "K6572_ek.xlsx"),
                "sheet_name": "Sayfa1",
                "kategori": "PLAKA",
                "kaynak": "ÜRETİM",
                "depo_id": str(excel_env["depo_id"]),
                "ortak_blok_no": "K6572",
                "tas_cinsi_id": str(excel_env["tas_trv_id"]),
                "yuzey_islemi_id": str(excel_env["yuzey_cilali_id"]),
                "giris_tarihi": "2026-12-13",
                "baslangic_plaka_no": "",
                "ajax": "1",
            },
            content_type="multipart/form-data",
        )
        assert resp2.status_code == 200
        assert resp2.get_json()["count"] == 2

    with Session() as s:
        slabs = list(
            s.scalars(
                select(StokLotlari)
                .where(StokLotlari.ana_lot_kodu == "K6572")
                .order_by(StokLotlari.plaka_sira_no.asc())
            ).all()
        )
        assert len(slabs) == 12
        seq_nums = [sl.plaka_sira_no for sl in slabs]
        assert seq_nums == [0, 1, 2, 3, 4, 6, 9, 10, 11, 12, 13, 14]
        assert slabs[0].display_code == "K6572-00"
        assert slabs[-1].display_code == "K6572-14"
        for skipped in (5, 7, 8):
            assert skipped not in seq_nums

        # İlk 10 plakanın toplam net maliyeti 5.000 USD, tedarikçi carisi brüt 6.000 USD
        costs = list(
            s.scalars(select(StokMaliyetKalemleri).where(StokMaliyetKalemleri.stok_lot_id.in_([sl.id for sl in slabs[:10]]))).all()
        )
        assert sum((c.net_tutar for c in costs), Decimal("0.00")) == Decimal("5000.00")
        assert sum((c.brut_tutar for c in costs), Decimal("0.00")) == Decimal("6000.00")

        ch = s.scalar(
            select(CariHareketleri).where(
                CariHareketleri.cari_id == excel_env["tedarikci_id"],
                CariHareketleri.belge_no == "FTR-PLK-01",
            )
        )
        assert ch is not None
        assert ch.alacak == Decimal("6000.00")
        assert ch.para_birimi == "USD"


def test_excel_import_atomic_rollback_on_row_error(excel_env):
    """Herhangi bir satırda geçersiz ölçü varsa satır numarasıyla uyarı verip tüm işlemi geri aldığını doğrular."""
    app = excel_env["app"]
    Session = excel_env["Session"]

    # Satır 4'te (1-tabanlı Excel satırı) geçersiz En = 0 var!
    bad_xlsx = _make_xlsx_bytes(
        {
            "Ebatli": [
                ["Kasa No", "Boy (cm)", "En (cm)", "Kalınlık", "Adet"],
                ["KS-01", 60, 30, 2, 100],
                ["KS-02", 60, 60, 2, 50],
                ["KS-03", 60, 0, 2, 40],
            ]
        }
    )

    with app.test_client() as client:
        _login_admin(client, excel_env["firma_id"], excel_env["admin_id"])

        resp = client.post(
            "/stok/lotlar/excel-ice-aktar",
            data={
                "excel_file": (io.BytesIO(bad_xlsx), "ebatli_hatali.xlsx"),
                "sheet_name": "Ebatli",
                "kategori": "EBATLI",
                "kaynak": "SATIN ALMA",
                "depo_id": str(excel_env["depo_id"]),
                "tas_cinsi_id": str(excel_env["tas_trv_id"]),
                "yuzey_islemi_id": str(excel_env["yuzey_cilali_id"]),
                "giris_tarihi": "2026-12-13",
                "ajax": "1",
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400
        body = resp.get_json()
        assert body["ok"] is False
        assert any("Satır 4" in err for err in body["errors"])

    # Atomik rollback: KS-01 ve KS-02 dahil hiçbir kayıt DB'ye yazılmamış olmalı!
    with Session() as s:
        count = len(list(s.scalars(select(StokLotlari).where(StokLotlari.kasa_no.in_(["KS-01", "KS-02", "KS-03"]))).all()))
        assert count == 0


def test_uretim_cutting_order_completion_from_excel(excel_env):
    """Üretim & Fason kesim detay ekranından Excel kesim listesiyle tamamlama, fire ve giydirilmiş maliyet dağıtımı."""
    app = excel_env["app"]
    Session = excel_env["Session"]

    # 1) 300×200×150 cm = 9.000 m³ blok, 1.000 USD alış maliyeti
    with Session() as s:
        lots, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "depo_id": str(excel_env["depo_id"]),
                "tas_cinsi_id": str(excel_env["tas_trv_id"]),
                "blok_no": "EXCUT900",
                "boy_cm": "300",
                "yukseklik_cm": "200",
                "genislik_cm": "150",
                "birim_agirlik": "2,50",
                "fiyatlandirma_birimi": "ADET",
                "alis_fiyati": "1000,00",
                "para_birimi": "USD",
                "alis_tipi": "İTHALAT",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "giris_tarihi": "2026-12-13",
            },
            firma_id=excel_env["firma_id"],
        )
        assert not errs and len(lots) == 1
        blok_id = lots[0].id

        emir, c_errs = create_cutting_order(
            s,
            {
                "kaynak_blok_id": str(blok_id),
                "uretim_tipi": "FASON",
                "fason_cari_id": str(excel_env["fason_cari_id"]),
                "hedef_depo_id": str(excel_env["depo_id"]),
                "hedef_kalinlik_cm": "2,00",
                "hedef_yuzey": "CİLALI",
                "baslangic_tarihi": "2026-12-13",
            },
            firma_id=excel_env["firma_id"],
            user_id=excel_env["admin_id"],
        )
        assert not c_errs and emir is not None
        emir_id = emir.id

    # 2) 5 tekil plaka satırı içeren fabrika kesim Excel dosyası (her biri 250×200 cm = 5,000 m² -> toplam 25,000 m²)
    cutting_xlsx = _make_xlsx_bytes(
        {
            "KesimListesi": [
                ["Length (cm)", "Height (cm)", "Thickness"],
                [250, 200, 2],
                [250, 200, 2],
                [250, 200, 2],
                [250, 200, 2],
                [250, 200, 2],
                ["TOTAL", "", ""],
            ]
        }
    )

    with app.test_client() as client:
        _login_admin(client, excel_env["firma_id"], excel_env["admin_id"])

        # Detay ekranında Excel Kesim Listesi butonu mevcut
        detail_page = client.get(f"/uretim/{emir_id}")
        assert detail_page.status_code == 200
        assert "Excel&#39;den Kesim Listesi Yükle" in detail_page.get_data(as_text=True) or "Excel'den Kesim Listesi Yükle" in detail_page.get_data(as_text=True)

        # Preview API (tahmini fire hesaplaması dahil)
        prev_resp = client.post(
            f"/uretim/{emir_id}/api/excel-preview",
            data={
                "excel_file": (io.BytesIO(cutting_xlsx), "EXCUT900_kesim.xlsx"),
                "sheet_name": "KesimListesi",
            },
            content_type="multipart/form-data",
        )
        assert prev_resp.status_code == 200
        prev_json = prev_resp.get_json()
        assert prev_json["ok"] is True
        assert prev_json["summary"]["total_adet"] == 5
        assert prev_json["summary"]["total_m2_raw"] == "25.000"
        assert "fire_orani" in prev_json["summary"]

        # Tamamlama: Fason 9.600 TRY KDV %20 dahil -> Net 8.000 TRY / 40 = 200 USD; Blok 1.000 USD -> Toplam 1.200 USD
        # Başlangıç = 0, Hariç = 2, 4 -> 5 plaka: 00, 01, 03, 05, 06
        comp_resp = client.post(
            f"/uretim/{emir_id}/excel-tamamla",
            data={
                "excel_file": (io.BytesIO(cutting_xlsx), "EXCUT900_kesim.xlsx"),
                "sheet_name": "KesimListesi",
                "tamamlanma_tarihi": "2026-12-13",
                "baslangic_plaka_no": "0",
                "haric_plaka_nolari": "2, 4",
                "fason_fatura_no": "FSN-EXL-900",
                "fason_tutar": "9600,00",
                "fason_para_birimi": "TRY",
                "fason_kdv_orani": "20",
                "fason_kdv_dahil": "on",
                "fason_kur_degeri": "40,0000",
                "ajax": "1",
            },
            content_type="multipart/form-data",
        )
        assert comp_resp.status_code == 200
        assert comp_resp.get_json()["ok"] is True
        assert comp_resp.get_json()["count"] == 5

    with Session() as s:
        emir_db = s.get(UretimEmirleri, emir_id)
        assert emir_db is not None
        assert emir_db.durum == "TAMAMLANDI"
        assert emir_db.toplam_uretilen_adet == 5
        assert emir_db.toplam_uretilen_m2 == Decimal("25.000")
        assert emir_db.fason_net_usd == Decimal("200.00")
        assert emir_db.toplam_maliyet_usd == Decimal("1200.00")

        slabs = list(
            s.scalars(
                select(StokLotlari)
                .where(StokLotlari.kaynak_lot_id == blok_id)
                .order_by(StokLotlari.plaka_sira_no.asc())
            ).all()
        )
        assert len(slabs) == 5
        assert [sl.display_code for sl in slabs] == [
            "EXCUT900-00",
            "EXCUT900-01",
            "EXCUT900-03",
            "EXCUT900-05",
            "EXCUT900-06",
        ]
        # 1.200 USD / 25 m² = 48.00 USD/m² (KDV hariç!)
        for sl in slabs:
            assert sl.birim_maliyet == Decimal("48.00")

        # Fason carisine KDV dahil brüt 9.600,00 TRY alacak işlenmiş olmalı
        fason_ch = s.get(CariHareketleri, emir_db.cari_hareket_id)
        assert fason_ch is not None
        assert fason_ch.alacak == Decimal("9600.00")
        assert fason_ch.para_birimi == "TRY"


def _make_merged_k6572_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sayfa1"
    ws.append(["Block No", "Bundle No", "Length", "Height", "Thickness", "Qty"])
    qtys = [7, 8, 7, 8, 7, 8, 7, 8, 7, 8]
    for i, q in enumerate(qtys):
        ws.append(
            [
                "K6572" if i == 0 else None,
                f"B{i // 3 + 1}" if i % 3 == 0 else None,
                250,
                180,
                2,
                q,
            ]
        )
    ws.append(["TOTAL", None, None, None, None, 75])
    ws.merge_cells("A2:A11")
    ws.merge_cells("B3:B4")
    ws.merge_cells("B6:B7")
    ws.merge_cells("B9:B10")
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_excel_merged_cells_propagate_block_no_and_import_75_slabs(excel_env):
    app = excel_env["app"]
    Session = excel_env["Session"]
    xlsx = _make_merged_k6572_xlsx()

    info = inspect_excel_workbook(xlsx, "K6572.xlsx", mode="stok")
    auto_map = info["sheets"][0]["auto_mappings"]["PLAKA"]
    parsed = parse_mapped_excel_rows(
        xlsx, "K6572.xlsx", sheet_name="Sayfa1", kategori="PLAKA", mapping=auto_map
    )
    assert parsed["errors"] == []
    assert parsed["summary"]["valid_count"] == 10
    assert parsed["summary"]["total_adet"] == 75
    assert all(r["blok_no"] == "K6572" for r in parsed["rows"])
    assert parsed["summary"]["single_blok_no"] == "K6572"
    assert all(p["kod"] == "K6572" for p in parsed["preview_rows"])

    with app.test_client() as client:
        _login_admin(client, excel_env["firma_id"], excel_env["admin_id"])
        resp = client.post(
            "/stok/lotlar/excel-ice-aktar",
            data={
                "excel_file": (io.BytesIO(xlsx), "K6572.xlsx"),
                "sheet_name": "Sayfa1",
                "kategori": "PLAKA",
                "mapping_json": json.dumps(auto_map),
                "kaynak": "ÜRETİM",
                "depo_id": str(excel_env["depo_id"]),
                "tas_cinsi_id": str(excel_env["tas_trv_id"]),
                "yuzey_islemi_id": str(excel_env["yuzey_cilali_id"]),
                "giris_tarihi": "2026-12-13",
                "ajax": "1",
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200, resp.get_json()
        assert resp.get_json()["count"] == 75

    with Session() as s:
        slabs = list(
            s.scalars(
                select(StokLotlari)
                .where(StokLotlari.ana_lot_kodu == "K6572")
                .order_by(StokLotlari.plaka_sira_no)
            ).all()
        )
        assert [x.plaka_sira_no for x in slabs] == list(range(1, 76))
        assert slabs[0].display_code == "K6572-01"
        assert slabs[-1].display_code == "K6572-75"
        assert not list(
            s.scalars(select(StokLotlari).where(StokLotlari.lot_no.like("LOT-%"))).all()
        )


def test_excel_plaka_without_block_no_is_rejected(excel_env):
    app = excel_env["app"]
    Session = excel_env["Session"]
    xlsx = _make_xlsx_bytes({"Sayfa1": [["Length", "Height", "Thickness"], [250, 180, 2]]})
    with app.test_client() as client:
        _login_admin(client, excel_env["firma_id"], excel_env["admin_id"])
        resp = client.post(
            "/stok/lotlar/excel-ice-aktar",
            data={
                "excel_file": (io.BytesIO(xlsx), "x.xlsx"),
                "sheet_name": "Sayfa1",
                "kategori": "PLAKA",
                "kaynak": "ÜRETİM",
                "depo_id": str(excel_env["depo_id"]),
                "tas_cinsi_id": str(excel_env["tas_trv_id"]),
                "yuzey_islemi_id": str(excel_env["yuzey_cilali_id"]),
                "giris_tarihi": "2026-12-13",
                "ajax": "1",
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 400
        assert any("Blok No sütununu eşleştirin" in e for e in resp.get_json()["errors"])
    with Session() as s:
        assert not list(s.scalars(select(StokLotlari)).all())
