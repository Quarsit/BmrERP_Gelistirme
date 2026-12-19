"""Sistem geneli Auto-Filter, Depo Tanımları'nın Tanımlamalar'a taşınması ve Excel/PDF raporlama testleri."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    Cariler,
    Depolar,
    Firmalar,
    KasaBanka,
    Kullanicilar,
    TasCinsleri,
    YuzeyIslemleri,
)
from core.reporting import EXCEL_MIME, PDF_MIME
from core.utils import resolve_stock_display_code
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.siparis.services import validate_and_save_siparis
from modules.stok.models import StokHareketleri, StokLotlari
from modules.stok.services import create_bulk_stock_movements, create_structured_stock_entry

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _extract_sheet_text(xlsx_bytes: bytes) -> list[list[object]]:
    wb = load_workbook(BytesIO(xlsx_bytes), data_only=False)
    ws = wb.active
    assert ws is not None
    return [list(row) for row in ws.iter_rows(values_only=True)]


def _flatten_str(rows: list[list[object]]) -> str:
    parts: list[str] = []
    for row in rows:
        for cell in row:
            if cell is not None:
                parts.append(str(cell))
    return "\n".join(parts)


@pytest.fixture()
def reporting_env(monkeypatch):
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
        tas_bej = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "BEJ MERMER"))
        yuzey_cilali = s.scalar(select(YuzeyIslemleri).where(YuzeyIslemleri.ad == "CİLALI"))
        assert firma and admin and tas_trv and tas_bej and yuzey_cilali

        depo_merkez = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-01",
            depo_adi="MERKEZ FABRİKA DEPOSU",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        depo_ocak = Depolar(
            firma_id=firma.id,
            depo_kodu="DEP-02",
            depo_adi="DENİZLİ OCAK SAHASI",
            depo_tipi="Ocak Sahası",
            aktif=True,
        )
        s.add_all([depo_merkez, depo_ocak])

        musteri = Cariler(
            cari_kodu="CRI-MUS1",
            unvan="AKDENİZ DOĞAL TAŞ İHRACAT LTD.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            sehir="ANTALYA",
            para_birimi="USD",
            aktif=True,
        )
        tedarikci = Cariler(
            cari_kodu="CRI-TED1",
            unvan="EGE OCAK MADENCİLİK A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="DENİZLİ",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([musteri, tedarikci])

        kasa = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="KSA-0001",
            hesap_adi="MERKEZ TL KASA",
            hesap_tipi="Kasa",
            para_birimi="TRY",
            guncel_bakiye=Decimal("45000.00"),
            kmh_limiti=Decimal("0.00"),
            aktif=True,
        )
        banka = KasaBanka(
            firma_id=firma.id,
            hesap_kodu="BNK-0001",
            hesap_adi="GARANTİ USD TİCARİ",
            hesap_tipi="Banka",
            para_birimi="USD",
            guncel_bakiye=Decimal("12500.50"),
            kmh_limiti=Decimal("5000.00"),
            aktif=True,
        )
        s.add_all([kasa, banka])
        s.commit()

        # 1) BLOK stok girişi
        blok_lots, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "BLOK",
                "depo_id": str(depo_ocak.id),
                "tas_cinsi_id": str(tas_bej.id),
                "blok_no": "BLK-901",
                "fiyatlandirma_birimi": "TON",
                "tonaj": "25,500",
                "boy_cm": "280",
                "yukseklik_cm": "180",
                "genislik_cm": "160",
                "birim_agirlik": "2,70",
                "alis_fiyati": "150,00",
                "para_birimi": "USD",
            },
            firma_id=firma.id,
        )
        assert errs == [] and len(blok_lots) == 1

        # 2) PLAKA stok girişi (2 tekil plaka)
        plaka_lots, errs = create_structured_stock_entry(
            s,
            {
                "kategori": "PLAKA",
                "depo_id": str(depo_merkez.id),
                "tas_cinsi_id": str(tas_trv.id),
                "yuzey_islemi_id": str(yuzey_cilali.id),
                "blok_no": "TRV-55",
                "birim_agirlik": "2,60",
                "alis_fiyati": "30,00",
                "para_birimi": "USD",
            },
            groups=[
                {
                    "boy_cm": "250",
                    "yukseklik_cm": "200",
                    "kalinlik_cm": "2",
                    "adet": "2",
                }
            ],
            firma_id=firma.id,
        )
        assert errs == [] and len(plaka_lots) == 2

        # 3) PROFORMA (USD İhracat)
        prof, errs = validate_and_save_siparis(
            s,
            {
                "belge_tipi": "PROFORMA",
                "durum": "TASLAK",
                "cari_id": str(musteri.id),
                "siparis_tarihi": "2026-12-10",
                "para_birimi": "USD",
                "tcmb_kuru": "35,0000",
                "satis_turu": "IHRACAT",
                "teslim_sekli": "FOB",
                "odeme_sekli": "PEŞİN",
            },
            firma_id=firma.id,
            user_id=admin.id,
            items=[
                {
                    "kategori": "PLAKA",
                    "tas_cinsi_id": str(tas_trv.id),
                    "yuzey_islemi_id": str(yuzey_cilali.id),
                    "boy_cm": "250",
                    "yukseklik_cm": "200",
                    "adet": "10",
                    "birim": "M2",
                    "birim_fiyat": "40,00",
                }
            ],
        )
        assert errs == [] and prof is not None

        # 4) KESİN SİPARİŞ (TRY Yurt İçi KDV'li)
        kesin, errs = validate_and_save_siparis(
            s,
            {
                "belge_tipi": "KESİN SİPARİŞ",
                "durum": "ONAYLANDI",
                "cari_id": str(musteri.id),
                "siparis_tarihi": "2026-12-11",
                "para_birimi": "TRY",
                "tcmb_kuru": "1,0000",
                "satis_turu": "YURT_ICI_KDVLI",
                "kdv_orani": "20",
                "odeme_sekli": "PEŞİN",
            },
            firma_id=firma.id,
            user_id=admin.id,
            items=[
                {
                    "kategori": "PLAKA",
                    "tas_cinsi_id": str(tas_bej.id),
                    "yuzey_islemi_id": str(yuzey_cilali.id),
                    "boy_cm": "200",
                    "yukseklik_cm": "150",
                    "adet": "10",
                    "birim": "M2",
                    "birim_fiyat": "1000,00",
                }
            ],
        )
        assert errs == [] and kesin is not None

        ids = {
            "firma_id": firma.id,
            "firma_unvan": firma.unvan,
            "depo_merkez_id": depo_merkez.id,
            "depo_ocak_id": depo_ocak.id,
            "musteri_id": musteri.id,
            "blok_lot_no": blok_lots[0].lot_no,
            "blok_display_code": blok_lots[0].display_code,
            "plaka_lot_no": plaka_lots[0].lot_no,
            "plaka_display_code": plaka_lots[0].display_code,
            "proforma_no": prof.siparis_no,
            "kesin_no": kesin.siparis_no,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False

    client = app.test_client()
    client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})

    yield app, client, TestSession, ids
    test_engine.dispose()


class TestDepolarMovedToTanimlamalar:
    def test_launchpad_and_nav_do_not_show_separate_depo_tanimlari_card(self, reporting_env) -> None:
        _, client, _, _ = reporting_env
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text

        assert "launchpad-hub-grid" in html
        assert "launchpad-ops-strip" in html
        assert "fiori-tile-category" in html
        assert "Merkezi Tanımlamalar" not in html
        assert "/hub/sevkiyat" in html
        assert "/hub/yonetim-panosu" in html

        sev_hub = client.get("/hub/sevkiyat")
        assert sev_hub.status_code == 200
        assert "Depo &amp; Sahalar" in sev_hub.text
        assert "/stok/depolar" in sev_hub.text

    def test_depolar_tab_under_tanimlamalar_crud_and_legacy_route_work(self, reporting_env) -> None:
        _, client, TestSession, _ = reporting_env

        # Tanımlamalar -> Depolar sekmesi açılır ve mevcut depoları listeler
        r = client.get("/tanimlamalar/?tab=depolar")
        assert r.status_code == 200
        assert "MERKEZ FABRİKA DEPOSU" in r.text
        assert "DENİZLİ OCAK SAHASI" in r.text

        # Yeni depo oluşturma
        post_resp = client.post(
            "/tanimlamalar/depolar/kaydet",
            data={
                "depo_kodu": "DEP-03",
                "depo_adi": "İZMİR LİMAN SAHASI",
                "depo_tipi": "Liman/Serbest Bölge",
            },
            follow_redirects=True,
        )
        assert post_resp.status_code == 200
        assert "İZMİR LİMAN SAHASI" in post_resp.text

        with TestSession() as s:
            depo3 = s.scalar(select(Depolar).where(Depolar.depo_kodu == "DEP-03"))
            assert depo3 is not None and depo3.aktif is True
            depo3_id = depo3.id

        # Durum pasife alma
        toggle_resp = client.post(
            f"/tanimlamalar/depolar/{depo3_id}/durum",
            follow_redirects=True,
        )
        assert toggle_resp.status_code == 200
        with TestSession() as s:
            depo3 = s.get(Depolar, depo3_id)
            assert depo3 is not None and depo3.aktif is False

        # Eski /stok/depolar rotası bozulmadan çalışmaya devam etmeli
        legacy = client.get("/stok/depolar")
        assert legacy.status_code == 200
        assert "İZMİR LİMAN SAHASI" in legacy.text

    def test_tanimlamalar_has_no_cross_module_import_from_stok(self) -> None:
        tanim_dir = PROJECT_ROOT / "modules" / "tanimlamalar"
        for py_file in tanim_dir.glob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            assert "modules.stok" not in content


class TestAutoFilterAndSimplifiedFilterBars:
    @pytest.mark.parametrize(
        ("url", "filtered_url"),
        [
            ("/stok/lotlar", "/stok/lotlar?kategori=PLAKA"),
            ("/siparis/", "/siparis/?belge_tipi=PROFORMA"),
            ("/master-data/cariler", "/master-data/cariler?durum=aktif"),
            ("/master-data/kasa-banka", "/master-data/kasa-banka?hesap_tipi=Banka"),
        ],
    )
    def test_list_screens_have_autofilter_no_filtrele_btn_and_conditional_clear(
        self, reporting_env, url: str, filtered_url: str
    ) -> None:
        _, client, _, _ = reporting_env

        r_plain = client.get(url)
        assert r_plain.status_code == 200
        html_plain = r_plain.text
        assert 'data-auto-filter="true"' in html_plain
        assert ">Filtrele<" not in html_plain
        assert "Filtreleri Temizle" not in html_plain
        assert "Excel İndir" in html_plain
        assert "PDF İndir" in html_plain

        r_filt = client.get(filtered_url)
        assert r_filt.status_code == 200
        html_filt = r_filt.text
        assert "Filtreleri Temizle" in html_filt

    def test_fiori_js_contains_350ms_debounce_and_focus_restoration(self) -> None:
        js_text = (PROJECT_ROOT / "static" / "js" / "fiori.js").read_text(encoding="utf-8")
        assert "AUTO_FILTER_DEBOUNCE_MS = 350" in js_text
        assert "restoreAutoFilterFocus" in js_text
        assert "setSelectionRange" in js_text


class TestFilterAwareExcelAndPdfExports:
    def test_stok_lotlar_export_excel_unfiltered_and_filtered(self, reporting_env) -> None:
        _, client, _, ids = reporting_env

        # 1) Filtresiz Excel
        r_all = client.get("/stok/lotlar/export?format=excel")
        assert r_all.status_code == 200
        assert r_all.mimetype == EXCEL_MIME
        rows_all = _extract_sheet_text(r_all.data)
        text_all = _flatten_str(rows_all)
        assert ids["firma_unvan"] in text_all
        assert ids["blok_display_code"] in text_all
        assert ids["plaka_display_code"] in text_all
        assert "GENEL TOPLAM" in text_all or "MİKTAR TOPLAMI" in text_all

        # 2) Kategori=PLAKA Filtreli Excel
        r_plaka = client.get("/stok/lotlar/export?format=excel&kategori=PLAKA")
        assert r_plaka.status_code == 200
        assert r_plaka.mimetype == EXCEL_MIME
        rows_plaka = _extract_sheet_text(r_plaka.data)
        text_plaka = _flatten_str(rows_plaka)
        assert "Kategori: PLAKA" in text_plaka
        assert ids["plaka_display_code"] in text_plaka
        assert ids["blok_display_code"] not in text_plaka

    def test_stok_lotlar_export_pdf_unfiltered_and_filtered(self, reporting_env) -> None:
        _, client, _, ids = reporting_env

        for qs in ("format=pdf", f"format=pdf&kategori=PLAKA&depo_id={ids['depo_merkez_id']}"):
            resp = client.get(f"/stok/lotlar/export?{qs}")
            assert resp.status_code == 200
            assert resp.mimetype == PDF_MIME
            assert resp.data.startswith(b"%PDF-")
            assert resp.data.rstrip().endswith(b"%%EOF")
            assert len(resp.data) > 1500

    def test_siparis_export_excel_and_pdf_unfiltered_and_filtered(self, reporting_env) -> None:
        _, client, _, ids = reporting_env

        # 1) Filtresiz Excel
        r_all = client.get("/siparis/export?format=excel")
        assert r_all.status_code == 200
        assert r_all.mimetype == EXCEL_MIME
        text_all = _flatten_str(_extract_sheet_text(r_all.data))
        assert ids["firma_unvan"] in text_all
        assert ids["proforma_no"] in text_all
        assert ids["kesin_no"] in text_all
        assert "GENEL TL TOPLAMI" in text_all

        # 2) Belge Tipi = PROFORMA Filtreli Excel
        r_prof = client.get("/siparis/export?format=excel&belge_tipi=PROFORMA")
        assert r_prof.status_code == 200
        assert r_prof.mimetype == EXCEL_MIME
        text_prof = _flatten_str(_extract_sheet_text(r_prof.data))
        assert "Belge Tipi: PROFORMA" in text_prof
        assert ids["proforma_no"] in text_prof
        assert ids["kesin_no"] not in text_prof

        # 3) PDF (Filtresiz ve Filtreli)
        for qs in ("format=pdf", "format=pdf&belge_tipi=PROFORMA"):
            resp = client.get(f"/siparis/export?{qs}")
            assert resp.status_code == 200
            assert resp.mimetype == PDF_MIME
            assert resp.data.startswith(b"%PDF-")
            assert resp.data.rstrip().endswith(b"%%EOF")
            assert len(resp.data) > 1500

    def test_cari_kasabanka_and_stok_hareketleri_exports(self, reporting_env) -> None:
        _, client, _, _ = reporting_env

        endpoints = [
            "/master-data/cariler/export",
            "/master-data/cariler/export?cari_tipi=MÜŞTERİ",
            "/master-data/kasa-banka/export",
            "/master-data/kasa-banka/export?hesap_tipi=Banka",
            "/stok/hareketler/export",
        ]
        for base_ep in endpoints:
            sep = "&" if "?" in base_ep else "?"
            r_xl = client.get(f"{base_ep}{sep}format=excel")
            assert r_xl.status_code == 200
            assert r_xl.mimetype == EXCEL_MIME
            assert len(_extract_sheet_text(r_xl.data)) >= 5

            r_pdf = client.get(f"{base_ep}{sep}format=pdf")
            assert r_pdf.status_code == 200
            assert r_pdf.mimetype == PDF_MIME
            assert r_pdf.data.startswith(b"%PDF-")
            assert r_pdf.data.rstrip().endswith(b"%%EOF")

    def test_stok_excel_has_separate_numeric_uzunluk_yukseklik_kalinlik_columns(
        self, reporting_env
    ) -> None:
        _, client, _, ids = reporting_env

        resp = client.get("/stok/lotlar/export?format=excel")
        assert resp.status_code == 200
        assert resp.mimetype == EXCEL_MIME

        rows = _extract_sheet_text(resp.data)
        # Satır 5 (index 4) tablo başlığıdır
        headers = rows[4]
        assert "Ölçü (cm)" not in headers
        assert "Uzunluk" in headers
        assert "Yükseklik" in headers
        assert "Kalınlık" in headers

        idx_lot = headers.index("Stok Kodu")
        idx_uz = headers.index("Uzunluk")
        idx_yuk = headers.index("Yükseklik")
        idx_kal = headers.index("Kalınlık")
        assert idx_yuk == idx_uz + 1 and idx_kal == idx_yuk + 1

        # Hücre tiplerini ve number_format'ı doğrudan openpyxl hücreleri üzerinden doğrula
        wb = load_workbook(BytesIO(resp.data), data_only=False)
        ws = wb.active
        assert ws is not None
        row_index_by_lot = {
            str(ws.cell(row=r_i, column=idx_lot + 1).value): r_i
            for r_i in range(6, ws.max_row + 1)
            if ws.cell(row=r_i, column=idx_lot + 1).value
        }

        plaka_r = row_index_by_lot[ids["plaka_display_code"]]
        for col_idx, expected_int in ((idx_uz, 250), (idx_yuk, 200), (idx_kal, 2)):
            cell = ws.cell(row=plaka_r, column=col_idx + 1)
            assert isinstance(cell.value, int) and not isinstance(cell.value, bool)
            assert cell.value == expected_int
            assert cell.number_format == "General"

        blok_r = row_index_by_lot[ids["blok_display_code"]]
        for col_idx, expected_int in ((idx_uz, 280), (idx_yuk, 180), (idx_kal, 160)):
            cell = ws.cell(row=blok_r, column=col_idx + 1)
            assert isinstance(cell.value, int) and not isinstance(cell.value, bool)
            assert cell.value == expected_int
            assert cell.number_format == "General"


class TestBulkMultiCategoryStockMovements:
    def test_multi_category_plaka_and_blok_atomic_transfer_under_shared_belge_no(
        self, reporting_env
    ) -> None:
        import json

        _, client, TestSession, ids = reporting_env

        # Hedef depo ve aynı kaynak depoda (DEP-01) 1 ek BLOK oluştur
        with TestSession() as s:
            depo_liman = Depolar(
                firma_id=ids["firma_id"],
                depo_kodu="DEP-05",
                depo_adi="MERSİN LİMAN SAHASI",
                depo_tipi="Liman/Serbest Bölge",
                aktif=True,
            )
            s.add(depo_liman)
            tas_bej = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "BEJ MERMER"))
            assert tas_bej is not None
            s.commit()

            blok_in_merkez, b_errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "BLOK",
                    "depo_id": str(ids["depo_merkez_id"]),
                    "tas_cinsi_id": str(tas_bej.id),
                    "blok_no": "BLK-TRN-1",
                    "fiyatlandirma_birimi": "TON",
                    "tonaj": "22,000",
                    "boy_cm": "260",
                    "yukseklik_cm": "170",
                    "genislik_cm": "150",
                    "birim_agirlik": "2,70",
                    "alis_fiyati": "140,00",
                    "para_birimi": "USD",
                },
                firma_id=ids["firma_id"],
            )
            assert b_errs == [] and len(blok_in_merkez) == 1
            blok_lot = blok_in_merkez[0]

            plaka_lots = list(
                s.scalars(
                    select(StokLotlari).where(
                        StokLotlari.depo_id == ids["depo_merkez_id"],
                        StokLotlari.kategori == "PLAKA",
                    )
                ).all()
            )
            assert len(plaka_lots) == 2

            depo_liman_id = depo_liman.id
            blok_id = blok_lot.id
            plaka_ids = [p.id for p in plaka_lots]
            plaka_qty_str = str(plaka_lots[0].mevcut_miktar).replace(".", ",")

        # 1) Yeni hareket formu çoklu seçici ve sepet yapısını render etmeli
        form_resp = client.get("/stok/hareketler/yeni")
        assert form_resp.status_code == 200
        assert "bulkMovementForm" in form_resp.text
        assert "Seçilenleri Sevkiyat Listesine Ekle" in form_resp.text
        assert "Sevkiyat Kalemleri Listesi" in form_resp.text

        # 2) 2 PLAKA + 1 BLOK = 3 kalem tek sevkiyatta (boş belge_no -> otomatik TRN-...) gönderilir
        payload_items = [
            {"lot_id": str(plaka_ids[0]), "miktar": plaka_qty_str, "transfer_adet": "", "birim_fiyat": "30,00"},
            {"lot_id": str(plaka_ids[1]), "miktar": plaka_qty_str, "transfer_adet": "", "birim_fiyat": "30,00"},
            {"lot_id": str(blok_id), "miktar": "22,000", "transfer_adet": "1", "birim_fiyat": "140,00"},
        ]
        post_resp = client.post(
            "/stok/hareketler/yeni",
            data={
                "bulk_mode": "1",
                "hareket_tipi": "Depolar Arası Transfer",
                "tarih": "2026-12-13",
                "kaynak_depo_id": str(ids["depo_merkez_id"]),
                "hedef_depo_id": str(depo_liman_id),
                "belge_no": "",
                "aciklama": "34 MER 01 TIR SEVKİYATI",
                "items_json": json.dumps(payload_items),
            },
            follow_redirects=True,
        )
        assert post_resp.status_code == 200
        assert "TRN-20261213-01" in post_resp.text

        with TestSession() as s:
            trn_moves = list(
                s.scalars(
                    select(StokHareketleri).where(StokHareketleri.belge_no == "TRN-20261213-01")
                ).all()
            )
            assert len(trn_moves) == 3
            assert {m.lot_id for m in trn_moves} == {plaka_ids[0], plaka_ids[1], blok_id}
            assert all(m.kaynak_depo_id == ids["depo_merkez_id"] for m in trn_moves)
            assert all(m.hedef_depo_id == depo_liman_id for m in trn_moves)

            # Tüm 3 lotun deposu hedef depoya (LİMAN SAHASI) güncellenmiş olmalı
            for lid in [*plaka_ids, blok_id]:
                lot_obj = s.get(StokLotlari, lid)
                assert lot_obj is not None
                assert lot_obj.depo_id == depo_liman_id

        # 3) Atomik rollback testi: 1 geçerli PLAKA + 1 hatalı (aşırı miktar) BLOK birlikte gönderilir -> HİÇBİRİ değişmemeli
        with TestSession() as s:
            before_count = len(s.scalars(select(StokHareketleri)).all())
            moves, _, _, errs = create_bulk_stock_movements(
                s,
                {
                    "hareket_tipi": "Depolar Arası Transfer",
                    "tarih": "2026-12-13",
                    "kaynak_depo_id": str(depo_liman_id),
                    "hedef_depo_id": str(ids["depo_merkez_id"]),
                    "belge_no": "TRN-FAIL-99",
                },
                items=[
                    {"lot_id": str(plaka_ids[0]), "miktar": plaka_qty_str},
                    {"lot_id": str(blok_id), "miktar": "999,000"},  # Mevcut 22,000 -> HATA
                ],
                firma_id=ids["firma_id"],
            )
            assert moves == []
            assert any("aşamaz" in e for e in errs)
            assert len(s.scalars(select(StokHareketleri)).all()) == before_count
            # İlk geçerli plakanın deposu bile değişmemiş olmalı
            p0 = s.get(StokLotlari, plaka_ids[0])
            assert p0 is not None and p0.depo_id == depo_liman_id

    def test_rbac_unit_cost_hidden_for_depo_role_and_readonly_on_transfer(
        self, reporting_env
    ) -> None:
        import json

        app, admin_client, TestSession, ids = reporting_env

        with TestSession() as s:
            depo_user, errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "DEPO_SEVK",
                    "ad_soyad": "DEPO SEVKİYAT SORUMLUSU",
                    "sifre": "1234",
                    "aktif": "on",
                },
                can_grant_sysadmin=False,
            )
            assert errs == [] and depo_user is not None
            save_kullanici_firma_yetki(
                s,
                kullanici=depo_user,
                firma_id=ids["firma_id"],
                rol_adi="DEPO",
                form={
                    "perm_stok_okuma": "on",
                    "perm_stok_yazma": "on",
                },
            )
            plaka = s.scalar(
                select(StokLotlari).where(StokLotlari.lot_no == ids["plaka_lot_no"])
            )
            assert plaka is not None
            plaka_id = plaka.id
            plaka_qty_str = str(plaka.mevcut_miktar).replace(".", ",")
            plaka_cost = plaka.birim_maliyet

        # 1) Standart DEPO kullanıcısı: Birim Fiyat sütunu HTML'de hiç görünmemeli
        depo_client = app.test_client()
        depo_client.post("/auth/login", data={"kullanici_adi": "DEPO_SEVK", "sifre": "1234"})
        depo_client.post("/auth/firma-sec", data={"firma_id": str(ids["firma_id"])})

        depo_form = depo_client.get("/stok/hareketler/yeni")
        assert depo_form.status_code == 200
        assert 'data-can-see-cost="false"' in depo_form.text
        assert "Birim Fiyat" not in depo_form.text
        assert '"birim_maliyet": ""' in depo_form.text

        # DEPO kullanıcısı birim_fiyat göndermeden (veya manipüle etse dahi) sevkiyat kaydedebilmeli
        # ve lotun orijinal birim maliyeti korunmalı
        depo_post = depo_client.post(
            "/stok/hareketler/yeni",
            data={
                "bulk_mode": "1",
                "hareket_tipi": "Depolar Arası Transfer",
                "tarih": "2026-12-13",
                "kaynak_depo_id": str(ids["depo_merkez_id"]),
                "hedef_depo_id": str(ids["depo_ocak_id"]),
                "belge_no": "TRN-DEPO-01",
                "items_json": json.dumps(
                    [{"lot_id": str(plaka_id), "miktar": plaka_qty_str, "birim_fiyat": "9999,00"}]
                ),
            },
            follow_redirects=True,
        )
        assert depo_post.status_code == 200
        assert "TRN-DEPO-01" in depo_post.text

        with TestSession() as s:
            mv = s.scalar(select(StokHareketleri).where(StokHareketleri.belge_no == "TRN-DEPO-01"))
            assert mv is not None
            assert mv.birim_fiyat == plaka_cost
            lot_after = s.get(StokLotlari, plaka_id)
            assert lot_after is not None and lot_after.depo_id == ids["depo_ocak_id"]

        # 2) Yönetici kullanıcısı: Birim Fiyat sütunu görünür, ancak Transferde salt-okunur;
        # yalnızca Giriş hareketinde düzenlenebilir
        admin_form = admin_client.get("/stok/hareketler/yeni")
        assert admin_form.status_code == 200
        assert 'data-can-see-cost="true"' in admin_form.text
        assert "Birim Fiyat" in admin_form.text

        # Yetkili kullanıcı Transferde farklı fiyat gönderse bile mevcut maliyet korunur
        admin_client.post(
            "/stok/hareketler/yeni",
            data={
                "bulk_mode": "1",
                "hareket_tipi": "Depolar Arası Transfer",
                "tarih": "2026-12-13",
                "kaynak_depo_id": str(ids["depo_ocak_id"]),
                "hedef_depo_id": str(ids["depo_merkez_id"]),
                "belge_no": "TRN-ADM-01",
                "items_json": json.dumps(
                    [{"lot_id": str(plaka_id), "miktar": plaka_qty_str, "birim_fiyat": "8888,00"}]
                ),
            },
            follow_redirects=True,
        )
        with TestSession() as s:
            mv_tr = s.scalar(select(StokHareketleri).where(StokHareketleri.belge_no == "TRN-ADM-01"))
            assert mv_tr is not None and mv_tr.birim_fiyat == plaka_cost

        # Yetkili kullanıcı Giriş / Satınalma hareketinde birim fiyatı düzenleyebilir
        admin_client.post(
            "/stok/hareketler/yeni",
            data={
                "bulk_mode": "1",
                "hareket_tipi": "Giriş / Satınalma",
                "tarih": "2026-12-13",
                "belge_no": "GRS-ADM-01",
                "items_json": json.dumps(
                    [{"lot_id": str(plaka_id), "miktar": "1,000", "birim_fiyat": "42,50"}]
                ),
            },
            follow_redirects=True,
        )
        with TestSession() as s:
            mv_in = s.scalar(select(StokHareketleri).where(StokHareketleri.belge_no == "GRS-ADM-01"))
            assert mv_in is not None and mv_in.birim_fiyat == Decimal("42.50")

        js_text = (PROJECT_ROOT / "modules" / "stok" / "static" / "stok" / "stok.js").read_text(
            encoding="utf-8"
        )
        assert "isInboundType" in js_text
        assert "readonly" in js_text


class TestFieldStockCodesCompactTablesAndLaunchpad:
    def test_resolve_stock_display_code_rules(self) -> None:
        # BLOK: doğrudan blok_no
        assert resolve_stock_display_code(lot_no="LOT-0001", kategori="BLOK", blok_no="MLS4591") == "MLS4591"
        assert resolve_stock_display_code(lot_no="LOT-0001", kategori="BLOK", blok_no=None) == "LOT-0001"
        # PLAKA: BLOK_NO-01 formatı (eski LOT-0002-30 kayıtlarında dahi blok_no ön planda)
        assert (
            resolve_stock_display_code(
                lot_no="K6490-01", kategori="PLAKA", blok_no="K6490", plaka_sira_no=1
            )
            == "K6490-01"
        )
        assert (
            resolve_stock_display_code(
                lot_no="LOT-0002-30", kategori="PLAKA", blok_no="MLS4591", plaka_sira_no=30
            )
            == "MLS4591-30"
        )
        # EBATLI: doğrudan kasa_no (yoksa lot_no)
        assert resolve_stock_display_code(lot_no="LOT-0010", kategori="EBATLI", kasa_no="KS-44") == "KS-44"
        assert resolve_stock_display_code(lot_no="LOT-0010", kategori="EBATLI", kasa_no=None) == "LOT-0010"

    def test_stok_and_cari_lists_use_field_codes_and_compact_dual_line_tables(
        self, reporting_env
    ) -> None:
        _, client, _, ids = reporting_env

        stok_resp = client.get("/stok/lotlar")
        assert stok_resp.status_code == 200
        stok_html = stok_resp.text
        assert "<th>Stok Kodu</th>" in stok_html
        assert "<th>Kategori</th>" not in stok_html
        assert 'name="kategori"' in stok_html
        assert "fiori-table--compact" in stok_html
        assert ids["blok_display_code"] == "BLK-901"
        assert "BLK-901" in stok_html
        assert "TRV-55-01" in stok_html
        # BLOK satırında teknik LOT-0001 kodu ön planda tekrar gösterilmemeli
        assert f'<div class="code-cell">{ids["blok_lot_no"]}</div>' not in stok_html

        css_text = (PROJECT_ROOT / "static" / "css" / "fiori.css").read_text(encoding="utf-8")
        assert "border-collapse: separate;" in css_text
        assert "border-spacing: 0 5px;" in css_text
        assert "#f8fafc" in css_text
        assert "#f1f5f9" in css_text

        skill_text = (
            PROJECT_ROOT / ".agent" / "skills" / "fiori-ux-audit" / "SKILL.md"
        ).read_text(encoding="utf-8")
        assert "border-spacing: 0 5px" in skill_text

        cari_resp = client.get("/master-data/cariler")
        assert cari_resp.status_code == 200
        cari_html = cari_resp.text
        assert "fiori-table--compact" in cari_html
        assert "<th>Cari Kodu</th>" not in cari_html
        assert "AKDENİZ DOĞAL TAŞ İHRACAT LTD." in cari_html
        assert '<div class="cell-sub cell-sub--code">CRI-MUS1</div>' in cari_html

    def test_launchpad_unified_grid_includes_tanimlamalar_and_system_tiles(
        self, reporting_env
    ) -> None:
        _, client, _, _ = reporting_env
        resp = client.get("/")
        assert resp.status_code == 200
        html = resp.text

        assert 'class="launchpad-hub-grid"' in html
        assert 'class="launchpad-ops-strip"' in html
        assert "Açık / Taslak Proformalar" in html
        assert "Rezerve Plaka / Lot" in html
        assert "Toplam Aktif Stok" in html
        assert "YÖNETİM PANOSU" in html
        assert "ADMIN PANOSU" in html

        admin_hub = client.get("/hub/admin-panosu")
        assert admin_hub.status_code == 200
        assert "Kullanıcı &amp; Yetki Yönetimi" in admin_hub.text
        assert "Firma Tanımları" in admin_hub.text

    def test_shellbar_module_switcher_is_contextual(self, reporting_env) -> None:
        _, client, _, _ = reporting_env

        def _extract_switcher(html: str) -> tuple[str, str]:
            btn_start = html.index('id="moduleSwitcherBtn"')
            btn_end = html.index("</button>", btn_start)
            menu_start = html.index('id="moduleSwitcherMenu"')
            menu_end = html.index("</nav>", menu_start)
            return html[btn_start:btn_end], html[menu_start:menu_end]

        # 1) Ana Sayfa (/): buton "Ana Sayfa", menüde sadece ana hub panoları
        home_resp = client.get("/")
        assert home_resp.status_code == 200
        home_btn, home_menu = _extract_switcher(home_resp.text)
        assert "Ana Sayfa" in home_btn
        assert "/hub/muhasebe-finans" in home_menu
        assert "/hub/uretim-stok" in home_menu
        assert 'href="/fatura/"' not in home_menu
        assert 'href="/uretim/"' not in home_menu

        # 2) Departman Hub'ı (/hub/muhasebe-finans): buton aktif departman,
        #    menüde üstte Ana Sayfa ve sadece aktif departman alt öğeleri
        hub_resp = client.get("/hub/muhasebe-finans")
        assert hub_resp.status_code == 200
        hub_btn, hub_menu = _extract_switcher(hub_resp.text)
        assert "MUHASEBE &amp; FİNANS" in hub_btn
        assert "Ana Sayfa" in hub_menu
        assert 'href="/fatura/"' in hub_menu
        assert "/hub/uretim-stok" not in hub_menu
        assert 'href="/uretim/"' not in hub_menu

        # 3) Departman Alt Sayfası (/fatura/): buton yine aktif departman adını gösterir
        sub_resp = client.get("/fatura/")
        assert sub_resp.status_code == 200
        sub_btn, sub_menu = _extract_switcher(sub_resp.text)
        assert "MUHASEBE &amp; FİNANS" in sub_btn
        assert "Ana Sayfa" in sub_menu
        assert 'href="/fatura/"' in sub_menu
        assert "/hub/uretim-stok" not in sub_menu
        assert 'href="/uretim/"' not in sub_menu

        # 4) "Tüm İşlemler" mega-menü butonu, arama kutusu ve çok sütunlu yetkili liste
        assert 'id="allActionsBtn"' in home_resp.text
        assert "Tüm İşlemler" in home_resp.text
        assert 'id="allActionsMenu"' in home_resp.text
        assert 'id="allActionsSearch"' in home_resp.text
        mega_start = home_resp.text.index('id="allActionsMenu"')
        mega_end = home_resp.text.index("</nav>", mega_start)
        mega_html = home_resp.text[mega_start:mega_end]
        assert "all-actions-grid" in mega_html
        assert 'href="/fatura/"' in mega_html
        assert 'href="/uretim/"' in mega_html
