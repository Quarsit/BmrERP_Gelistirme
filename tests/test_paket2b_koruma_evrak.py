"""Paket 2B — Yinelenen İstek Kalkanı, geçmiş tarihli KMH, sistem sağlığı, Commercial Invoice & etiket testleri."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core import sistem_sagligi
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.idempotency import claim_request
from core.kmh_gecmis import validate_gecmis_tarihli_cikis
from core.models import (
    CariFirmaBakiyeleri,
    Cariler,
    Firmalar,
    IstekIzi,
    KasaBanka,
    KasaBankaHareketleri,
    Urunler,
)
from modules.fatura.models import FaturaKalemleri, Faturalar
from modules.finans import services as finans_services
from modules.stok.models import Depolar, StokLotlari

BUGUN = date.today()


@pytest.fixture()
def p2b_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MERMER_BACKUP_DIR", str(tmp_path / "yedek"))
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=test_engine)
    TestSession = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    monkeypatch.setattr(core_db, "engine", test_engine)
    monkeypatch.setattr(core_db, "SessionLocal", TestSession)

    with TestSession() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        firma2 = Firmalar(kod="FRM-002", kisa_kod="DGR", unvan="DİĞER FİRMA A.Ş.", aktif=True)
        s.add(firma2)
        s.flush()
        musteri = Cariler(
            firma_id=firma.id,
            cari_kodu="CRI-P2B-M", unvan="MÜŞTERİ LTD.", cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE", sehir="İZMİR", para_birimi="TRY", aktif=True,
        )
        musteri2 = Cariler(
            firma_id=firma2.id,
            cari_kodu="CRI-P2B-X", unvan="BAŞKA FİRMA MÜŞTERİSİ", cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE", sehir="BURSA", para_birimi="TRY", aktif=True,
        )
        s.add_all([musteri, musteri2])
        s.flush()
        kasa = KasaBanka(
            firma_id=firma.id, hesap_kodu="KSA-P2B", hesap_adi="TEST KASA", hesap_tipi="Kasa",
            para_birimi="TRY", guncel_bakiye=Decimal("5000.00"), kmh_limiti=Decimal("0.00"), aktif=True,
        )
        banka = KasaBanka(
            firma_id=firma.id, hesap_kodu="BNK-P2B", hesap_adi="TEST BANKA", hesap_tipi="Banka",
            para_birimi="TRY", guncel_bakiye=Decimal("0.00"), kmh_limiti=Decimal("1000.00"), aktif=True,
        )
        s.add_all([kasa, banka])
        s.commit()
        ids = {
            "firma_id": firma.id,
            "firma2_id": firma2.id,
            "musteri_id": musteri.id,
            "musteri2_id": musteri2.id,
            "kasa_id": kasa.id,
            "banka_id": banka.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login(client, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": "ADMIN", "sifre": "123456"})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


def _kb_hareket(s, ids, hesap_id, gun_farki, tur, tutar):
    h = KasaBankaHareketleri(
        firma_id=ids["firma_id"], kasa_banka_id=hesap_id, tarih=BUGUN + timedelta(days=gun_farki),
        islem_turu=tur, aciklama="TEST", tutar=Decimal(tutar), para_birimi="TRY",
        cari_tutar=Decimal(tutar), cari_para_birimi="TRY", kur_degeri=Decimal("1.0000"),
    )
    s.add(h)
    s.flush()
    return h


def _banka_defteri(s, ids):
    """-10: +1000, -2: -1300, -1: +500 => güncel bakiye 200, KMH limiti 1000."""
    banka = s.get(KasaBanka, ids["banka_id"])
    h_gir = _kb_hareket(s, ids, banka.id, -10, "TAHSILAT", "1000.00")
    h_cik = _kb_hareket(s, ids, banka.id, -2, "ODEME", "1300.00")
    _kb_hareket(s, ids, banka.id, -1, "TAHSILAT", "500.00")
    banka.guncel_bakiye = Decimal("200.00")
    s.commit()
    return banka, h_gir, h_cik


# ---------------------------------------------------------------------------
# 1. Idempotency
# ---------------------------------------------------------------------------


def test_idempotency_cift_gonderim_tek_kayit(p2b_env) -> None:
    app, Session, ids = p2b_env
    client = app.test_client()
    _login(client, ids["firma_id"])
    data = {
        "islem_turu": "TAHSILAT", "cari_id": str(ids["musteri_id"]), "kasa_banka_id": str(ids["kasa_id"]),
        "tarih": BUGUN.isoformat(), "tutar": "250,00", "_idem": "anahtar-12345678-abc",
    }
    r1 = client.post("/finans/yeni", data=data)
    assert r1.status_code == 302
    r2 = client.post("/finans/yeni", data=data)  # çift tıklama / ağ tekrarı
    assert r2.status_code == 303

    with Session() as s:
        assert s.scalar(select(func.count(KasaBankaHareketleri.id))) == 1
        assert s.get(KasaBanka, ids["kasa_id"]).guncel_bakiye == Decimal("5250.00")
        iz = s.scalar(select(IstekIzi))
        assert iz is not None and iz.durum_kodu == 302 and iz.firma_id == ids["firma_id"]

    # Yeni anahtar -> yeni geçerli işlem; anahtarsız istek -> kalkan devre dışı (geriye uyumlu)
    data["_idem"] = "anahtar-yeni-87654321"
    assert client.post("/finans/yeni", data=data).status_code == 302
    data.pop("_idem")
    assert client.post("/finans/yeni", data=data).status_code == 302
    with Session() as s:
        assert s.scalar(select(func.count(KasaBankaHareketleri.id))) == 3


def test_idempotency_hatali_istek_anahtari_serbest_birakir(p2b_env) -> None:
    app, Session, ids = p2b_env
    client = app.test_client()
    _login(client, ids["firma_id"])
    bad = {
        "islem_turu": "TAHSILAT", "cari_id": str(ids["musteri_id"]), "kasa_banka_id": str(ids["kasa_id"]),
        "tarih": BUGUN.isoformat(), "tutar": "0", "_idem": "hatali-anahtar-1234",
    }
    assert client.post("/finans/yeni", data=bad).status_code == 200  # doğrulama hatası (form yeniden)
    with Session() as s:
        assert s.scalar(select(func.count(IstekIzi.id))) == 0
    bad["tutar"] = "100,00"
    assert client.post("/finans/yeni", data=bad).status_code == 302  # düzeltilmiş istek aynı anahtarla geçer


def test_idempotency_kapsam_firma_ve_kullanici_izole(p2b_env) -> None:
    _, Session, ids = p2b_env
    with Session() as s:
        assert claim_request(s, anahtar="ortak-anahtar-123", uc_nokta="x.y", firma_id=ids["firma_id"], kullanici_id=1)
        assert not claim_request(s, anahtar="ortak-anahtar-123", uc_nokta="x.y", firma_id=ids["firma_id"], kullanici_id=1)
        # Başka firma / kullanıcı / uç nokta aynı anahtarı bağımsız kullanabilir
        assert claim_request(s, anahtar="ortak-anahtar-123", uc_nokta="x.y", firma_id=ids["firma2_id"], kullanici_id=1)
        assert claim_request(s, anahtar="ortak-anahtar-123", uc_nokta="x.y", firma_id=ids["firma_id"], kullanici_id=2)
        assert claim_request(s, anahtar="ortak-anahtar-123", uc_nokta="x.z", firma_id=ids["firma_id"], kullanici_id=1)


def test_idempotency_fatura_onay_ve_json_409(p2b_env) -> None:
    app, Session, ids = p2b_env
    client = app.test_client()
    _login(client, ids["firma_id"])
    r1 = client.post("/finans/yeni", data={
        "islem_turu": "TAHSILAT", "cari_id": str(ids["musteri_id"]), "kasa_banka_id": str(ids["kasa_id"]),
        "tarih": BUGUN.isoformat(), "tutar": "10,00",
    }, headers={"X-Idempotency-Key": "header-anahtar-9999"})
    assert r1.status_code == 302
    r2 = client.post("/finans/yeni", data={
        "islem_turu": "TAHSILAT", "cari_id": str(ids["musteri_id"]), "kasa_banka_id": str(ids["kasa_id"]),
        "tarih": BUGUN.isoformat(), "tutar": "10,00",
    }, headers={"X-Idempotency-Key": "header-anahtar-9999"})
    assert r2.status_code == 409 and r2.get_json()["duplicate"] is True


# ---------------------------------------------------------------------------
# 1b. Geçmiş tarihli KMH
# ---------------------------------------------------------------------------


def test_gecmis_tarihli_cikis_ara_gun_kmh_asimi_reddedilir(p2b_env) -> None:
    _, Session, ids = p2b_env
    with Session() as s:
        banka, _, _ = _banka_defteri(s, ids)
        # Anlık bakiye (200 - 1100 = -900) KMH içinde ama 2 gün önceki gün sonu -1400 olurdu
        with pytest.raises(ValueError) as exc:
            validate_gecmis_tarihli_cikis(
                s, banka, tarih=BUGUN - timedelta(days=5), tutar=Decimal("1100.00")
            )
        assert "Geçmiş tarihli çıkış reddedildi" in str(exc.value)
        assert "KMH limitini" in str(exc.value)
        # Kabul: tüm ara günler limit içinde
        validate_gecmis_tarihli_cikis(
            s, banka, tarih=BUGUN - timedelta(days=5), tutar=Decimal("650.00")
        )
        # Bugün/ileri tarih -> bu kontrol devreye girmez
        validate_gecmis_tarihli_cikis(s, banka, tarih=BUGUN, tutar=Decimal("99999.00"))
        with pytest.raises(TypeError):
            validate_gecmis_tarihli_cikis(
                s, banka, tarih=BUGUN - timedelta(days=5), tutar=100.0  # type: ignore[arg-type]
            )


def test_gecmis_tarihli_cikis_guncelleme_eski_hareketi_haric_tutar(p2b_env) -> None:
    _, Session, ids = p2b_env
    with Session() as s:
        banka, _, h_cik = _banka_defteri(s, ids)
        # Mevcut -2 gün çıkışı (1300) 5 gün öncesine çekilirse: ara günler -300..-300 -> kabul
        validate_gecmis_tarihli_cikis(
            s, banka, tarih=BUGUN - timedelta(days=5), tutar=Decimal("1300.00"), haric_hareket_id=h_cik.id
        )
        # Tutar 2100'e çıkarılırsa 5 gün önce 1000-2100=-1100 -> red
        with pytest.raises(ValueError):
            validate_gecmis_tarihli_cikis(
                s, banka, tarih=BUGUN - timedelta(days=5), tutar=Decimal("2100.00"),
                haric_hareket_id=h_cik.id,
            )


def test_gecmis_tarihli_odeme_servis_uzerinden_red_ve_kabul(p2b_env) -> None:
    _, Session, ids = p2b_env
    with Session() as s:
        _banka_defteri(s, ids)
    base = {
        "islem_turu": "ODEME", "cari_id": str(ids["musteri_id"]), "kasa_banka_id": str(ids["banka_id"]),
        "tarih": (BUGUN - timedelta(days=5)).isoformat(),
    }
    with Session() as s:
        rec, errors = finans_services.record_cari_payment(
            s, {**base, "tutar": "1.100,00"}, firma_id=ids["firma_id"]
        )
        assert rec is None and errors and "Geçmiş tarihli" in errors[0]
        assert s.get(KasaBanka, ids["banka_id"]).guncel_bakiye == Decimal("200.00")
        n_before = s.scalar(select(func.count(KasaBankaHareketleri.id)))

    with Session() as s:
        rec, errors = finans_services.record_cari_payment(
            s, {**base, "tutar": "650,00"}, firma_id=ids["firma_id"]
        )
        assert not errors and rec is not None
        assert s.get(KasaBanka, ids["banka_id"]).guncel_bakiye == Decimal("-450.00")
        assert s.scalar(select(func.count(KasaBankaHareketleri.id))) == n_before + 1


# ---------------------------------------------------------------------------
# 2. Sistem sağlığı
# ---------------------------------------------------------------------------


def _saglik_verisi(s, ids):
    s.add_all([
        CariFirmaBakiyeleri(
            firma_id=ids["firma_id"], cari_id=ids["musteri_id"], para_birimi="TRY",
            borc_toplami=Decimal("100.00"), alacak_toplami=Decimal("0.00"),
        ),
        CariFirmaBakiyeleri(
            firma_id=ids["firma2_id"], cari_id=ids["musteri2_id"], para_birimi="TRY",
            borc_toplami=Decimal("777.00"), alacak_toplami=Decimal("0.00"),
        ),
    ])
    s.add(Faturalar(
        firma_id=ids["firma_id"], fatura_no="FTR-SAGLIK-1", cari_id=ids["musteri_id"],
        fatura_tarihi=BUGUN, para_birimi="USD", genel_toplam=Decimal("10.00"), durum="ONAYLANDI",
    ))
    s.add(Faturalar(
        firma_id=ids["firma2_id"], fatura_no="FTR-DIGER-FIRMA", cari_id=ids["musteri2_id"],
        fatura_tarihi=BUGUN, para_birimi="USD", genel_toplam=Decimal("10.00"), durum="ONAYLANDI",
    ))
    s.commit()


def test_sistem_sagligi_tarayici_firma_izole_ve_salt_okunur(p2b_env) -> None:
    _, Session, ids = p2b_env
    with Session() as s:
        _banka_defteri(s, ids)
        _saglik_verisi(s, ids)
        tablo_sayilari = {
            t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables
        }
        simdi = datetime.now()
        rapor = sistem_sagligi.tara(s, ids["firma_id"], yedekler=[{"filename": "x.sql", "created_at": simdi}], simdi=simdi)

        # Salt-okunur: bekleyen değişiklik yok ve hiçbir tablo değişmedi
        assert not s.new and not s.dirty and not s.deleted
        assert tablo_sayilari == {
            t.name: s.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables
        }

        mesajlar = " ".join(f"{b.kayit} {b.mesaj}" for b in rapor.bulgular)
        kontroller = {b.kontrol for b in rapor.bulgular}
        assert "cari_bakiye" in kontroller and "fatura_baglanti" in kontroller
        assert "CRI-P2B-M" in mesajlar and "FTR-SAGLIK-1" in mesajlar
        # Diğer firmanın verisi sızmaz
        assert "CRI-P2B-X" not in mesajlar and "FTR-DIGER-FIRMA" not in mesajlar and "777" not in mesajlar
        assert rapor.sorun_sayisi >= 2 and rapor.rozet_sayisi >= rapor.sorun_sayisi
        assert not rapor.saglikli

        rapor2 = sistem_sagligi.tara(s, ids["firma2_id"], yedekler=[{"filename": "x", "created_at": simdi}], simdi=simdi)
        m2 = " ".join(f"{b.kayit} {b.mesaj}" for b in rapor2.bulgular)
        assert "CRI-P2B-X" in m2 and "CRI-P2B-M" not in m2


def test_sistem_sagligi_yedek_yasi_esikleri_ve_maskeleme() -> None:
    simdi = datetime(2026, 12, 20, 12, 0)
    assert sistem_sagligi.kontrol_yedek_yasi([{"filename": "a", "created_at": simdi - timedelta(days=1)}], simdi=simdi) == []
    uyari = sistem_sagligi.kontrol_yedek_yasi([{"filename": "a", "created_at": simdi - timedelta(days=10)}], simdi=simdi)
    assert uyari[0].seviye == sistem_sagligi.SEVIYE_UYARI
    kritik = sistem_sagligi.kontrol_yedek_yasi([{"filename": "a", "created_at": simdi - timedelta(days=45)}], simdi=simdi)
    assert kritik[0].seviye == sistem_sagligi.SEVIYE_KRITIK
    assert sistem_sagligi.kontrol_yedek_yasi([], simdi=simdi)[0].seviye == sistem_sagligi.SEVIYE_KRITIK

    gizli = sistem_sagligi.maskele("DATABASE_URL=postgresql://admin:Sifre123@localhost/mermer_erp ve password: abc")
    assert "Sifre123" not in gizli and "abc" not in gizli and "admin:" not in gizli


def test_sistem_sagligi_ekrani_rbac_ve_maskeleme(p2b_env) -> None:
    app, Session, ids = p2b_env
    anon = app.test_client()
    assert anon.get("/sistem/saglik").status_code in (302, 401, 403)

    client = app.test_client()
    _login(client, ids["firma_id"])
    with Session() as s:
        _saglik_verisi(s, ids)
    resp = client.get("/sistem/saglik")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Sistem Sağlığı" in html and "FTR-SAGLIK-1" in html
    assert "DATABASE_URL" not in html and "postgresql://" not in html
    assert "FTR-DIGER-FIRMA" not in html


# ---------------------------------------------------------------------------
# 3. Commercial Invoice & Etiket
# ---------------------------------------------------------------------------


def _fatura(s, ids):
    f = Faturalar(
        firma_id=ids["firma_id"], fatura_no="FTR-CI-001", cari_id=ids["musteri_id"], fatura_tarihi=BUGUN,
        para_birimi="USD", kur=Decimal("1.0000"), ara_toplam=Decimal("1250.50"), kdv_orani=Decimal("0.00"),
        kdv_tutari=Decimal("0.00"), genel_toplam=Decimal("1250.50"), durum="ONAYLANDI", gtip_kodu="6802.21",
        yukleme_limani="IZMIR", varis_limani="HAMBURG",
    )
    f.kalemler.append(FaturaKalemleri(
        sira_no=1, stok_kodu="PLK-1", aciklama="CLASSIC TRAVERTINE SLAB 2CM", miktar=Decimal("100.000"),
        birim="M2", birim_fiyat=Decimal("12.5050"), satir_tutari=Decimal("1250.50"),
    ))
    s.add(f)
    s.commit()
    return f.id


def test_commercial_invoice_render_tr_en(p2b_env) -> None:
    app, Session, ids = p2b_env
    client = app.test_client()
    _login(client, ids["firma_id"])
    with Session() as s:
        fid = _fatura(s, ids)

    en = client.get(f"/fatura/{fid}/commercial-invoice")
    assert en.status_code == 200
    html = en.get_data(as_text=True)
    assert "COMMERCIAL INVOICE" in html and "FTR-CI-001" in html
    assert "Country of Origin" in html and "HAMBURG" in html and "CLASSIC TRAVERTINE SLAB 2CM" in html
    assert "1,250.50" in html

    tr = client.get(f"/fatura/{fid}/commercial-invoice?lang=tr")
    assert tr.status_code == 200
    assert "TİCARİ FATURA" in tr.get_data(as_text=True) and "1.250,50" in tr.get_data(as_text=True)

    assert client.get("/fatura/99999/commercial-invoice").status_code == 404
    # Detay ekranında tek tıkla bağlantı
    assert f"/fatura/{fid}/commercial-invoice" in client.get(f"/fatura/{fid}").get_data(as_text=True)
    # Sevkiyata bağlı fatura yoksa detaya geri yönlendirir
    assert client.get("/fatura/sevkiyattan-commercial-invoice/12345").status_code == 302


def test_commercial_invoice_baska_firma_erisemez(p2b_env) -> None:
    app, Session, ids = p2b_env
    with Session() as s:
        s.add(Faturalar(
            firma_id=ids["firma2_id"], fatura_no="FTR-F2", cari_id=ids["musteri2_id"], fatura_tarihi=BUGUN,
            para_birimi="USD", genel_toplam=Decimal("1.00"), durum="ONAYLANDI",
        ))
        s.commit()
        diger_id = s.scalar(select(Faturalar.id).where(Faturalar.fatura_no == "FTR-F2"))
    client = app.test_client()
    _login(client, ids["firma_id"])
    assert client.get(f"/fatura/{diger_id}/commercial-invoice").status_code == 404


def _lot(s, ids):
    urun = Urunler(
        firma_id=ids["firma_id"],
        urun_kodu="URN-P2B",
        urun_adi="Classic Traverten Plaka 2 cm",
        kategori="Plaka",
        birim="m2",
        aktif=True,
    )
    depo = Depolar(firma_id=ids["firma_id"], depo_kodu="DP-P2B", depo_adi="ANA DEPO", depo_tipi="Depo", aktif=True)
    s.add_all([urun, depo])
    s.flush()
    lot = StokLotlari(
        firma_id=ids["firma_id"], lot_no="LOT-P2B-1", urun_id=urun.id, depo_id=depo.id, kategori="PLAKA",
        cinsi="CLASSIC TRAVERTEN", yuzey_islemi="Honlu", blok_no="BLK-77", bundle_no="B-12",
        en_cm=Decimal("180.00"), boy_cm=Decimal("300.00"), kalinlik_cm=Decimal("2.00"), adet=10,
        agirlik_kg=Decimal("2916.00"), mevcut_miktar=Decimal("54.000"), durum="Stokta",
    )
    s.add(lot)
    s.commit()
    return lot.id


def test_kasa_plaka_etiketi_render_ve_decimal_hesap(p2b_env) -> None:
    app, Session, ids = p2b_env
    client = app.test_client()
    _login(client, ids["firma_id"])
    with Session() as s:
        lid = _lot(s, ids)

    resp = client.get(f"/stok/lot/{lid}/etiket?kopya=2&dara_kg=84,00")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "KASA / PLAKA ETİKETİ" in html and "CLASSIC TRAVERTEN" in html and "LOT-P2B-1" in html
    assert html.count('class="label"') == 2
    assert "2.916,00" in html and "3.000,00" in html  # net / brüt (dara 84 kg)
    assert "54,000" in html  # metraj m2
    assert "180 x 300 x 2" in html

    en = client.get(f"/stok/lot/{lid}/etiket?lang=en")
    assert "Net Weight (kg)" in en.get_data(as_text=True)
    assert client.get("/stok/lot/99999/etiket").status_code == 404
    assert f"/stok/lot/{lid}/etiket" in client.get(f"/stok/lot/{lid}").get_data(as_text=True)
