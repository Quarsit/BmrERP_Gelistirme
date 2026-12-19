"""Kullanıcı tanımlı birim ağırlık, şirket kısaltması bazlı belge numarası (MLS26121301..15),
proforma revizyon (-Rev.1/-Rev.2) ve gerekçeli iptal + stok iadesi testleri.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import Cariler, Firmalar, Kullanicilar, TasCinsleri, YuzeyIslemleri
from modules.siparis.models import Siparisler
from modules.siparis.services import (
    build_packing_list_data,
    cancel_siparis_with_reason,
    create_siparis_revision,
    generate_next_siparis_no,
    get_siparis_by_id,
    validate_and_save_siparis,
)
from modules.stok.models import Depolar, StokLotlari
from modules.stok.services import create_structured_stock_entry


@pytest.fixture()
def field_env(monkeypatch):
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

        f1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert f1 is not None and admin is not None

        tas = TasCinsleri(ad="BAZALT SİYAH", ozgul_agirlik=Decimal("2.95"), aktif=True)
        yuzey = YuzeyIslemleri(ad="CİLALI ÖZEL", aktif=True)
        musteri = Cariler(
            cari_kodu="CRI-EXP99",
            unvan="ALPINE STONE GMBH",
            cari_tipi="MÜŞTERİ",
            ulke="ALMANYA",
            sehir="MÜNİH",
            para_birimi="EUR",
            aktif=True,
        )
        depo = Depolar(
            firma_id=f1.id,
            depo_kodu="DEP-01",
            depo_adi="ANA MERKEZ DEPO",
            depo_tipi="Merkez Depo",
            aktif=True,
        )
        s.add_all([tas, yuzey, musteri, depo])
        s.commit()

        ids = {
            "f1_id": f1.id,
            "admin_id": admin.id,
            "tas_id": tas.id,
            "yuzey_id": yuzey.id,
            "musteri_id": musteri.id,
            "depo_id": depo.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login_and_select_company(client, firma_id: int) -> None:
    client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})


class TestUserDefinedUnitWeight:
    def test_stock_entry_uses_user_birim_agirlik_and_rejects_empty_form_field(
        self, field_env
    ) -> None:
        _, TestSession, ids = field_env
        with TestSession() as s:
            # 1) Formda birim_agirlik boş gönderilirse reddedilmeli (sessizce 2.70 tahmin etmemeli!)
            lots_bad, errs_bad = create_structured_stock_entry(
                s,
                {
                    "kategori": "BLOK",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "blok_no": "BLK-BOS",
                    "birim_agirlik": "",
                    "boy_cm": "300",
                    "yukseklik_cm": "200",
                    "genislik_cm": "150",
                    "fiyatlandirma_birimi": "M3",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "250,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[],
                firma_id=ids["f1_id"],
            )
            assert lots_bad == []
            assert any("Birim Ağırlık" in e for e in errs_bad)

            # 2) BLOK: 300 × 200 × 150 cm = 9.000 m³ × 2.85 ton/m³ = 25.650 ton (25.650,00 kg)
            blok_lots, blok_errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "BLOK",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "blok_no": "BLK-285",
                    "birim_agirlik": "2,85",
                    "boy_cm": "300",
                    "yukseklik_cm": "200",
                    "genislik_cm": "150",
                    "tonaj": "",
                    "fiyatlandirma_birimi": "TON",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "180,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[],
                firma_id=ids["f1_id"],
            )
            assert blok_errs == [] and len(blok_lots) == 1
            assert blok_lots[0].birim_agirlik == Decimal("2.85")
            assert blok_lots[0].hacim_m3 == Decimal("9.000")
            assert blok_lots[0].tonaj == Decimal("25.650")
            assert blok_lots[0].agirlik_kg == Decimal("25650.00")

            # 3) PLAKA: 300 × 200 × 2 cm = 6.000 m² × 0.02 m = 0.12 m³ × 3.10 × 1000 = 372,00 kg/plaka
            plaka_lots, plaka_errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "PLAKA",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "yuzey_islemi_id": str(ids["yuzey_id"]),
                    "blok_no": "K900",
                    "birim_agirlik": "3,10",
                    "kaynak": "ÜRETİM",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "45,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[{"boy_cm": "300", "yukseklik_cm": "200", "kalinlik_cm": "2", "adet": "3"}],
                firma_id=ids["f1_id"],
            )
            assert plaka_errs == [] and len(plaka_lots) == 3
            assert all(p.birim_agirlik == Decimal("3.10") for p in plaka_lots)
            assert all(p.agirlik_kg == Decimal("372.00") for p in plaka_lots)

            # 4) EBATLI: 60 × 60 × 3 cm × 20 ad × 2 kasa = 14.400 m² × 0.03 m = 0.432 m³ × 2.50 × 1000 = 1080,00 kg
            ebatli_lots, ebatli_errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "EBATLI",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "yuzey_islemi_id": str(ids["yuzey_id"]),
                    "kasa_no": "KS-500",
                    "birim_agirlik": "2,50",
                    "kaynak": "ÜRETİM",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "35,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[
                    {
                        "boy_cm": "60",
                        "yukseklik_cm": "60",
                        "kalinlik_cm": "3",
                        "kasa_adedi": "2",
                        "kasa_ici_adet": "20",
                    }
                ],
                firma_id=ids["f1_id"],
            )
            assert ebatli_errs == [] and len(ebatli_lots) == 1
            assert ebatli_lots[0].birim_agirlik == Decimal("2.50")
            assert ebatli_lots[0].agirlik_kg == Decimal("1080.00")

    def test_universal_unit_based_birim_agirlik_kg_across_all_categories_and_units(
        self, field_env
    ) -> None:
        """Evrensel formül: Toplam Ağırlık (kg) = Miktar × Birim Ağırlık (kg)."""
        _, TestSession, ids = field_env
        with TestSession() as s:
            # 1) BLOK + TON: boş bırakılırsa otomatik 1000 kg -> 25,650 × 1000 = 25.650,00 kg
            # 2) BLOK + M3: 9,500 m³ × 2700 kg/m³ = 25.650,00 kg
            # 3) PLAKA + M2: 300,000 m² × 58 kg/m² = 17.400,00 kg
            # 4) EBATLI + M2: 300,000 m² × 58 kg/m² = 17.400,00 kg
            # 5) EBATLI + ADET: 100 adet × 80 kg/adet = 8.000,00 kg
            sip, errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "TASLAK",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-12-13",
                    "para_birimi": "EUR",
                    "tcmb_kuru": "42,0000",
                    "satis_turu": "IHRACAT",
                    "teslim_sekli": "FOB",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "birim": "TON",
                        "miktar": "25,650",
                        "birim_agirlik": "",
                        "birim_fiyat": "180,00",
                    },
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "birim": "M3",
                        "miktar": "9,500",
                        "birim_agirlik": "2700",
                        "birim_fiyat": "420,00",
                    },
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "boy_cm": "300",
                        "yukseklik_cm": "200",
                        "kalinlik_genislik_cm": "2",
                        "adet": "50",
                        "birim": "M2",
                        "birim_agirlik": "58",
                        "birim_fiyat": "40,00",
                    },
                    {
                        "kategori": "EBATLI",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "birim": "M2",
                        "miktar": "300",
                        "birim_agirlik": "58",
                        "birim_fiyat": "35,00",
                    },
                    {
                        "kategori": "EBATLI",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "birim": "ADET",
                        "miktar": "100",
                        "birim_agirlik": "80",
                        "birim_fiyat": "25,00",
                    },
                ],
            )
            assert errs == [] and sip is not None
            loaded = get_siparis_by_id(s, sip.id)
            assert loaded is not None
            assert len(loaded.kalemler) == 5

            # BLOK + TON otomatik 1000.000 kg olarak kaydedilmeli
            assert loaded.kalemler[0].birim_agirlik == Decimal("1000.000")
            assert loaded.kalemler[1].birim_agirlik == Decimal("2700.000")
            assert loaded.kalemler[2].birim_agirlik == Decimal("58.000")
            assert loaded.kalemler[3].birim_agirlik == Decimal("58.000")
            assert loaded.kalemler[4].birim == "ADET"
            assert loaded.kalemler[4].birim_agirlik == Decimal("80.000")

            pl = build_packing_list_data(s, loaded)
            b_weights = [r["weight_kg"] for r in pl["bundle_rows"]]
            assert b_weights == [
                Decimal("25650.00"),  # BLOK TON: 25.650 × 1000
                Decimal("25650.00"),  # BLOK M3:  9.500 × 2700
                Decimal("17400.00"),  # PLAKA M2: 300 × 58
                Decimal("17400.00"),  # EBATLI M2: 300 × 58
                Decimal("8000.00"),   # EBATLI ADET: 100 × 80
            ]
            # Genel toplam = 25650 + 25650 + 17400 + 17400 + 8000 = 94.100,00 kg
            assert pl["totally"]["weight_kg"] == Decimal("94100.00")


class TestCompanyShortCodeAndDateNumbering:
    def test_short_code_management_and_mls26121301_to_15_sequence(self, field_env) -> None:
        app, TestSession, ids = field_env
        client = app.test_client()
        _login_and_select_company(client, ids["f1_id"])

        # Tanımlamalar -> Şirket Kısaltmaları sekmesinden kısaltmayı MLS yap
        resp = client.post(
            "/tanimlamalar/firma-kisaltmalari/kaydet",
            data={"record_id": str(ids["f1_id"]), "kisa_kod": "mls"},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert "MLS" in resp.text

        # Firma düzenleme ekranında da MLS görünmeli
        firma_edit_html = client.get(f"/auth/firmalar/{ids['f1_id']}/duzenle").text
        assert 'value="MLS"' in firma_edit_html

        with TestSession() as s:
            target_day = date(2026, 12, 13)
            generated_codes: list[str] = []
            for _ in range(15):
                sip, errs = validate_and_save_siparis(
                    s,
                    {
                        "belge_tipi": "PROFORMA",
                        "durum": "TASLAK",
                        "cari_id": str(ids["musteri_id"]),
                        "siparis_tarihi": target_day.isoformat(),
                        "para_birimi": "USD",
                        "tcmb_kuru": "38,5000",
                        "satis_turu": "IHRACAT",
                    },
                    firma_id=ids["f1_id"],
                    user_id=ids["admin_id"],
                    items=[
                        {
                            "kategori": "BLOK",
                            "tas_cinsi_id": str(ids["tas_id"]),
                            "birim": "M3",
                            "miktar": "10",
                            "birim_fiyat": "200",
                        }
                    ],
                )
                assert errs == [] and sip is not None
                generated_codes.append(sip.siparis_no)

            assert generated_codes[0] == "MLS26121301"
            assert generated_codes[1] == "MLS26121302"
            assert generated_codes[14] == "MLS26121315"

            # Ertesi gün sıra 01'den sıfırlanmalı
            next_day_code = generate_next_siparis_no(
                s, firma_id=ids["f1_id"], belge_tarihi=date(2026, 12, 14)
            )
            assert next_day_code == "MLS26121401"


class TestRevisionAndReasonedCancellation:
    def test_revision_chain_preserves_reservations_and_cancel_releases_stock(
        self, field_env
    ) -> None:
        app, TestSession, ids = field_env
        client = app.test_client()
        _login_and_select_company(client, ids["f1_id"])

        # Firma kısaltmasını MLS yap ve 3 tekil plaka oluştur
        with TestSession() as s:
            f1 = s.get(Firmalar, ids["f1_id"])
            assert f1 is not None
            f1.kisa_kod = "MLS"
            s.commit()

            slabs, s_errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "PLAKA",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "yuzey_islemi_id": str(ids["yuzey_id"]),
                    "blok_no": "B700",
                    "birim_agirlik": "2,80",
                    "kaynak": "ÜRETİM",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "35,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[{"boy_cm": "300", "yukseklik_cm": "200", "kalinlik_cm": "2", "adet": "3"}],
                firma_id=ids["f1_id"],
            )
            assert s_errs == [] and len(slabs) == 3
            slab_ids = [sl.id for sl in slabs]

            # Kök belgeyi MLS26121315 olarak oluştur ve 3 plakayı bağla
            root_sip, errs = validate_and_save_siparis(
                s,
                {
                    "siparis_no": "MLS26121315",
                    "belge_tipi": "PROFORMA",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-12-13",
                    "para_birimi": "USD",
                    "tcmb_kuru": "38,5000",
                    "satis_turu": "IHRACAT",
                    "teslim_sekli": "FOB",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "birim": "M2",
                        "birim_fiyat": "55,00",
                        "plaka_json": json.dumps(
                            [{"lot_id": lid, "bundle_no": "1"} for lid in slab_ids]
                        ),
                    }
                ],
            )
            assert errs == [] and root_sip is not None
            root_id = root_sip.id

            # Gerekçesiz revizyon engellenmeli
            loaded_root = get_siparis_by_id(s, root_id)
            assert loaded_root is not None
            bad_rev, bad_errs = create_siparis_revision(
                s, loaded_root, gerekce="   ", user_id=ids["admin_id"]
            )
            assert bad_rev is None and bad_errs

        # Web POST ile 1. Revizyon -> MLS26121315-Rev.1 ve doğrudan düzenleme ekranına yönlendirme
        rev1_resp = client.post(
            f"/siparis/{root_id}/revizyon",
            data={"gerekce": "müşteri fiyat ve miktar güncellemesi talep etti"},
            follow_redirects=False,
        )
        assert rev1_resp.status_code == 302
        assert "/duzenle" in rev1_resp.headers["Location"]

        with TestSession() as s:
            root_after = s.get(Siparisler, root_id)
            rev1 = s.scalar(
                select(Siparisler).where(Siparisler.siparis_no == "MLS26121315-Rev.1")
            )
            assert root_after is not None and root_after.durum == "REVİZE EDİLDİ"
            assert rev1 is not None
            assert rev1.durum == "TASLAK"
            assert rev1.revizyon_no == 1
            assert rev1.ana_siparis_id == root_id
            assert "MÜŞTERİ FİYAT VE MİKTAR GÜNCELLEMESİ TALEP ETTİ" in (
                rev1.durum_aciklamasi or ""
            )

            # Plaka rezervasyonları boşa düşmeden yeni revizyona devredilmiş olmalı
            slabs_now = list(
                s.scalars(select(StokLotlari).where(StokLotlari.id.in_(slab_ids))).all()
            )
            assert all(sl.durum == "Rezerve" for sl in slabs_now)
            rev1_id = rev1.id

        # 2. Revizyon -> kök numara değişmeden MLS26121315-Rev.2 oluşmalı
        rev2_resp = client.post(
            f"/siparis/{rev1_id}/revizyon",
            data={"gerekce": "teslim limanı mersin olarak değiştirildi"},
            follow_redirects=False,
        )
        assert rev2_resp.status_code == 302

        with TestSession() as s:
            rev1_after = s.get(Siparisler, rev1_id)
            rev2 = s.scalar(
                select(Siparisler).where(Siparisler.siparis_no == "MLS26121315-Rev.2")
            )
            assert rev1_after is not None and rev1_after.durum == "REVİZE EDİLDİ"
            assert rev2 is not None
            assert rev2.revizyon_no == 2
            assert rev2.ana_siparis_id == root_id
            rev2_id = rev2.id

        # Detay ekranında tüm revizyon zinciri görünmeli
        detail_html = client.get(f"/siparis/{rev2_id}").text
        assert "MLS26121315" in detail_html
        assert "MLS26121315-Rev.1" in detail_html
        assert "MLS26121315-Rev.2" in detail_html

        # Gerekçesiz iptal engellenmeli
        with TestSession() as s:
            r2_loaded = get_siparis_by_id(s, rev2_id)
            assert r2_loaded is not None
            ok_empty, errs_empty = cancel_siparis_with_reason(s, r2_loaded, gerekce="")
            assert ok_empty is False and errs_empty

        # Gerekçeli iptal POST -> durum İPTAL, gerekçe kalıcı görünür, tüm plakalar Stokta!
        iptal_resp = client.post(
            f"/siparis/{rev2_id}/iptal",
            data={"gerekce": "müşteri teklifi reddetti / rakip fiyat"},
            follow_redirects=True,
        )
        assert iptal_resp.status_code == 200
        assert "İPTAL GEREKÇESİ:" in iptal_resp.text
        assert "MÜŞTERİ TEKLİFİ REDDETTİ / RAKİP FİYAT" in iptal_resp.text

        with TestSession() as s:
            rev2_final = s.get(Siparisler, rev2_id)
            assert rev2_final is not None and rev2_final.durum == "İPTAL"
            slabs_released = list(
                s.scalars(select(StokLotlari).where(StokLotlari.id.in_(slab_ids))).all()
            )
            assert all(sl.durum == "Stokta" and sl.bundle_no is None for sl in slabs_released)

    def test_revised_detail_no_redirect_loop_and_single_flash_dedup(self, field_env) -> None:
        app, TestSession, ids = field_env
        client = app.test_client()
        _login_and_select_company(client, ids["f1_id"])

        with TestSession() as s:
            root_sip, errs = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "TASLAK",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-12-13",
                    "para_birimi": "USD",
                    "tcmb_kuru": "38,5000",
                    "satis_turu": "IHRACAT",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "BLOK",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "birim": "M3",
                        "miktar": "8",
                        "birim_fiyat": "220",
                    }
                ],
            )
            assert errs == [] and root_sip is not None
            root_id = root_sip.id

        # Revizyon oluştur -> kök belge REVİZE EDİLDİ olur
        client.post(f"/siparis/{root_id}/revizyon", data={"gerekce": "fiyat revizyonu"})

        # Liste ekranındaki link ve Detay butonu doğrudan /siparis/<root_id> olmalı
        list_html = client.get("/siparis/").text
        assert f'href="/siparis/{root_id}"' in list_html
        assert f'href="/siparis/{root_id}/duzenle"' not in list_html

        # REVİZE EDİLDİ detay, yazdır ve packing-list doğrudan 200 OK dönmeli (yönlendirme yok!)
        detail_resp = client.get(f"/siparis/{root_id}", follow_redirects=False)
        assert detail_resp.status_code == 200
        assert "REVİZE EDİLMİŞ ESKİ SÜRÜM" in detail_resp.text
        assert client.get(f"/siparis/{root_id}/yazdir", follow_redirects=False).status_code == 200
        assert (
            client.get(f"/siparis/{root_id}/packing-list", follow_redirects=False).status_code
            == 200
        )

        # /duzenle rotası döngüye girmeden doğrudan /siparis/<root_id> sayfasına yönlendirmeli ve mesaj 1 kez görünmeli
        edit_resp = client.get(f"/siparis/{root_id}/duzenle", follow_redirects=False)
        assert edit_resp.status_code == 302
        assert edit_resp.headers["Location"].endswith(f"/siparis/{root_id}")

        followed = client.get(f"/siparis/{root_id}/duzenle", follow_redirects=True)
        assert followed.status_code == 200
        assert followed.text.count("Revize edilmiş eski belge düzenlenemez") == 1

        # Aynı flash mesajının oturum kuyruğunda tekilleştirildiğini doğrula
        from flask import session as flask_session

        from core.utils import flash_error

        with app.test_request_context("/"):
            flash_error("AYNI UYARI MESAJI")
            flash_error("AYNI UYARI MESAJI")
            flash_error("AYNI UYARI MESAJI")
            assert flask_session.get("_flashes") == [("negative", "AYNI UYARI MESAJI")]

    def test_stock_slab_selection_keeps_birim_agirlik_editable_and_drives_packing_list(
        self, field_env
    ) -> None:
        app, TestSession, ids = field_env
        client = app.test_client()
        _login_and_select_company(client, ids["f1_id"])

        # JS içinde item_birim_agirlik[] kilitli alanlar listesinde olmamalı
        js_text = client.get("/siparis/static/siparis/siparis.js").text
        lock_block = js_text.split("const SLAB_LOCKABLE_SELECTORS = [")[1].split("];")[0]
        assert "item_birim_agirlik[]" not in lock_block

        with TestSession() as s:
            # 3 tekil plaka: 300 × 200 × 2 cm, stok giriş birim ağırlığı 2,70 -> her biri 324,00 kg (toplam 972,00 kg)
            slabs, s_errs = create_structured_stock_entry(
                s,
                {
                    "kategori": "PLAKA",
                    "depo_id": str(ids["depo_id"]),
                    "tas_cinsi_id": str(ids["tas_id"]),
                    "yuzey_islemi_id": str(ids["yuzey_id"]),
                    "blok_no": "B880",
                    "birim_agirlik": "2,70",
                    "kaynak": "ÜRETİM",
                    "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                    "alis_fiyati": "35,00",
                    "para_birimi": "USD",
                    "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                },
                groups=[{"boy_cm": "300", "yukseklik_cm": "200", "kalinlik_cm": "2", "adet": "3"}],
                firma_id=ids["f1_id"],
            )
            assert s_errs == [] and len(slabs) == 3
            assert all(sl.agirlik_kg == Decimal("324.00") for sl in slabs)
            slab_ids = [sl.id for sl in slabs]

            # 1) Kalemde özel birim_agirlik = 60 kg/m² girildi -> Packing List 3 plaka × 6 m² × 60 kg/m² = 1.080,00 kg!
            sip_override, errs1 = validate_and_save_siparis(
                s,
                {
                    "belge_tipi": "PROFORMA",
                    "durum": "ONAYLANDI",
                    "cari_id": str(ids["musteri_id"]),
                    "siparis_tarihi": "2026-12-13",
                    "para_birimi": "USD",
                    "tcmb_kuru": "38,5000",
                    "satis_turu": "IHRACAT",
                    "teslim_sekli": "FOB",
                },
                firma_id=ids["f1_id"],
                user_id=ids["admin_id"],
                items=[
                    {
                        "kategori": "PLAKA",
                        "tas_cinsi_id": str(ids["tas_id"]),
                        "yuzey_islemi_id": str(ids["yuzey_id"]),
                        "birim": "M2",
                        "birim_agirlik": "60",
                        "birim_fiyat": "55,00",
                        "plaka_json": json.dumps(
                            [{"lot_id": lid, "bundle_no": "1"} for lid in slab_ids]
                        ),
                    }
                ],
            )
            assert errs1 == [] and sip_override is not None
            loaded = get_siparis_by_id(s, sip_override.id)
            assert loaded is not None
            assert loaded.kalemler[0].birim_agirlik == Decimal("60.000")

            pl_override = build_packing_list_data(s, loaded)
            assert pl_override["totally"]["weight_kg"] == Decimal("1080.00")
            assert pl_override["bundle_rows"][0]["bundle_weight_kg"] == Decimal("1080.00")

            # 2) Kalemde birim_agirlik boş bırakılırsa stoktaki kayıtlı 324,00 kg × 3 = 972,00 kg kullanılmalı
            loaded.kalemler[0].birim_agirlik = None
            s.commit()
            pl_default = build_packing_list_data(s, loaded)
            assert pl_default["totally"]["weight_kg"] == Decimal("972.00")
            assert pl_default["bundle_rows"][0]["bundle_weight_kg"] == Decimal("972.00")
