"""Paket 3A — KDV Dönem Kilidi, İhraç Kayıtlı 90+90 Gün Sayacı ve Yüklenilen KDV Paylaştırma testleri."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.config import Config
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.gcb import compute_ihrac_kayitli_sure_bilgisi
from core.kdv import (
    OTOMATIK_KDV_KILIT_GUNU,
    KdvDonemKilitliError,
    assert_kdv_donemi_acik,
    calculate_monthly_kdv_summary,
    create_yuklenilen_kdv_kalemi,
    delete_yuklenilen_kdv_kalemi,
    format_kdv_donem_kilit_mesaji,
    is_donem_otomatik_kilit_kapsaminda,
    is_kdv_donemi_kilitli,
    list_ihrac_kayitli_uyarilar,
    list_kdv_donem_kilitleri,
    list_yuklenilen_kdv_kalemleri,
    set_kdv_donem_kilidi,
    sync_otomatik_kdv_donem_kilitleri,
)
from core.models import (
    Cariler,
    DovizKurlari,
    Firmalar,
    KdvDonemKilitleri,
    KullaniciFirmaYetkileri,
    Kullanicilar,
    YuklenilenKdvKalemleri,
    build_default_permissions,
)
from modules.fatura.services import (
    approve_sales_invoice,
    cancel_sales_invoice,
    create_sales_invoice,
    delete_sales_invoice,
    toggle_ihrac_kayitli_ek_sure,
    update_sales_invoice,
)
from modules.gcb.services import close_gcb_kaydi, save_gcb_kaydi
from modules.gelen_fatura.services import (
    approve_gelen_fatura,
    cancel_gelen_fatura,
    create_gelen_fatura,
    delete_gelen_fatura,
    update_gelen_fatura,
)

LINES = [
    {
        "aciklama": "CILALI MERMER PLAKA 2CM",
        "miktar": "100,000",
        "birim": "M2",
        "birim_fiyat": "50,00",
    }
]


@pytest.fixture()
def p3a_env(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path / "uploads")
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

        firma1 = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        firma2 = Firmalar(kod="FRM-002", kisa_kod="DGR", unvan="DİĞER TAŞ A.Ş.", aktif=True)
        s.add(firma2)
        s.flush()

        muhasebe_user = Kullanicilar(
            kullanici_adi="MUHASEBE_P3A",
            ad_soyad="Muhasebe Uzmanı",
            eposta="muhasebe@mermererp.local",
            sifre_hash="",
            birim="MUHASEBE",
            sistem_yoneticisi=False,
            aktif=True,
        )
        muhasebe_user.set_password("GucluSifre!2026")
        s.add(muhasebe_user)
        s.flush()

        yetki = KullaniciFirmaYetkileri(
            kullanici_id=muhasebe_user.id,
            firma_id=firma1.id,
            rol_adi="OPERATÖR",
        )
        yetki.set_yetkiler(build_default_permissions("OPERATÖR"))
        s.add(yetki)

        s.add_all(
            [
                DovizKurlari(
                    tarih=date(2026, 11, 10),
                    usd_alis=Decimal("39.2000"),
                    usd_satis=Decimal("39.4000"),
                    eur_alis=Decimal("42.8000"),
                    eur_satis=Decimal("43.0000"),
                ),
                DovizKurlari(
                    tarih=date(2026, 12, 10),
                    usd_alis=Decimal("39.8000"),
                    usd_satis=Decimal("40.0000"),
                    eur_alis=Decimal("43.5000"),
                    eur_satis=Decimal("43.7500"),
                ),
                DovizKurlari(
                    tarih=date(2026, 12, 20),
                    usd_alis=Decimal("40.5000"),
                    usd_satis=Decimal("40.7000"),
                    eur_alis=Decimal("44.1000"),
                    eur_satis=Decimal("44.3000"),
                ),
                DovizKurlari(
                    tarih=date.today(),
                    usd_alis=Decimal("40.6000"),
                    usd_satis=Decimal("40.8000"),
                    eur_alis=Decimal("44.2000"),
                    eur_satis=Decimal("44.4000"),
                ),
            ]
        )

        musteri1 = Cariler(
            firma_id=firma1.id,
            cari_kodu="MUS-P3A-01",
            unvan="EGE İHRACATÇI DIŞ TİCARET A.Ş.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            para_birimi="USD",
            aktif=True,
        )
        tedarikci1 = Cariler(
            firma_id=firma1.id,
            cari_kodu="TED-P3A-01",
            unvan="AFYON MERMER OCAKLARI A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        musteri2 = Cariler(
            firma_id=firma2.id,
            cari_kodu="MUS-P3A-02",
            unvan="DİĞER FİRMA MÜŞTERİSİ LTD.",
            cari_tipi="MÜŞTERİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        tedarikci2 = Cariler(
            firma_id=firma2.id,
            cari_kodu="TED-P3A-02",
            unvan="DİĞER FİRMA TEDARİKÇİSİ A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            para_birimi="TRY",
            aktif=True,
        )
        s.add_all([musteri1, tedarikci1, musteri2, tedarikci2])
        s.commit()

        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        ids = {
            "firma1_id": firma1.id,
            "firma2_id": firma2.id,
            "admin_id": admin.id,
            "musteri1_id": musteri1.id,
            "tedarikci1_id": tedarikci1.id,
            "musteri2_id": musteri2.id,
            "tedarikci2_id": tedarikci2.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login(client, username: str, password: str, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": username, "sifre": password})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


# ============================================================================
# 1. KDV DÖNEM KİLİDİ TESTLERİ
# ============================================================================


def test_kdv_period_lock_blocks_sales_and_incoming_invoice_mutations_and_allows_open_period(
    p3a_env,
) -> None:
    _, Session, ids = p3a_env
    fid = ids["firma1_id"]

    today = date.today()
    # Çalışma zamanında otomatik KDV kilidi dışında kalan iki güvenli dönem:
    # Kilitlenecek dönem = içinde bulunulan ay, açık kalacak dönem = bir sonraki ay.
    lock_year, lock_month = today.year, today.month
    open_year, open_month = (lock_year + 1, 1) if lock_month == 12 else (lock_year, lock_month + 1)
    lock_label = f"{lock_month:02d}/{lock_year}"

    def _lock_date(day: int) -> str:
        return date(lock_year, lock_month, day).isoformat()

    def _open_date(day: int) -> str:
        return date(open_year, open_month, day).isoformat()

    with Session() as s:
        # Kilitlenecek dönem açıkken taslak + onaylı satış ve gelen fatura oluştur
        sf_taslak, err1 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": _lock_date(10),
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "fatura_no": "SF-KASIM-TASLAK",
            },
            lines=LINES,
            firma_id=fid,
        )
        assert not err1 and sf_taslak is not None

        sf_onayli, err2 = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": _lock_date(12),
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "fatura_no": "SF-KASIM-ONAYLI",
            },
            lines=LINES,
            firma_id=fid,
        )
        assert not err2 and sf_onayli is not None
        ok_sf, _ = approve_sales_invoice(s, sf_onayli)
        assert ok_sf

        gf_taslak, err3 = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-KASIM-TASLAK",
                "fatura_tarihi": _lock_date(15),
                "gider_tipi": "HAMMADDE_BLOK",
                "para_birimi": "TRY",
                "matrah": "10.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert not err3 and gf_taslak is not None

        gf_onayli, err4 = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-KASIM-ONAYLI",
                "fatura_tarihi": _lock_date(18),
                "gider_tipi": "NAKLIYE",
                "para_birimi": "TRY",
                "matrah": "5.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert not err4 and gf_onayli is not None
        ok_gf, _ = approve_gelen_fatura(s, gf_onayli)
        assert ok_gf

        # KDV dönemini kilitle
        kilit_rec, k_errs = set_kdv_donem_kilidi(
            s,
            firma_id=fid,
            yil=lock_year,
            ay=lock_month,
            kilitli=True,
            kullanici_id=ids["admin_id"],
            aciklama=f"{lock_label} KDV Beyannamesi Tahakkuk Etti",
        )
        assert not k_errs and kilit_rec is not None and kilit_rec.kilitli is True

        expected_msg = (
            f"Kilitli döneme ({lock_label}) kayıt yapmaya çalışıyorsunuz. "
            "İşlem yapabilmek için önce KDV İadesi (/kdv-iade) ekranından dönem kilidini açın."
        )

        # Merkezi yardımcı doğrulaması (her iki çağrı imzası)
        with pytest.raises(KdvDonemKilitliError) as exc_info:
            assert_kdv_donemi_acik(s, fid, date(lock_year, lock_month, 25))
        assert str(exc_info.value) == expected_msg

        with pytest.raises(KdvDonemKilitliError):
            assert_kdv_donemi_acik(fid, date(lock_year, lock_month, 1), session=s)

        # Açık dönem ve başka firma hata fırlatmaz
        assert_kdv_donemi_acik(s, fid, date(open_year, open_month, 10))
        assert_kdv_donemi_acik(s, ids["firma2_id"], date(lock_year, lock_month, 10))

        # 1) Kilitli döneme YENİ satış faturası ve gelen fatura eklenemez
        blocked_sf, b_sf_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": _lock_date(20),
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "fatura_no": "SF-KASIM-YENI-FAIL",
            },
            lines=LINES,
            firma_id=fid,
        )
        assert blocked_sf is None and expected_msg in b_sf_errs

        blocked_gf, b_gf_errs = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-KASIM-YENI-FAIL",
                "fatura_tarihi": _lock_date(22),
                "gider_tipi": "GENEL_GIDER",
                "para_birimi": "TRY",
                "matrah": "2.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert blocked_gf is None and expected_msg in b_gf_errs

        # 2) Kilitli dönemdeki satış ve gelen faturaların tarih/tutar değişikliği ve onayı engellenir
        upd_sf, u_sf_errs = update_sales_invoice(
            s,
            sf_taslak,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": _open_date(10),  # açık döneme taşımaya çalışsa bile engellenir
                "para_birimi": "TRY",
                "kdv_orani": "20",
            },
            lines=LINES,
        )
        assert upd_sf is None and expected_msg in u_sf_errs

        ok_ap_sf, ap_sf_errs = approve_sales_invoice(s, sf_taslak)
        assert not ok_ap_sf and expected_msg in ap_sf_errs

        upd_gf, u_gf_errs = update_gelen_fatura(
            s,
            gf_taslak,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-KASIM-TASLAK",
                "fatura_tarihi": _lock_date(15),
                "gider_tipi": "HAMMADDE_BLOK",
                "para_birimi": "TRY",
                "matrah": "99.000,00",
                "kdv_orani": "20",
            },
        )
        assert upd_gf is None and expected_msg in u_gf_errs

        ok_ap_gf, ap_gf_errs = approve_gelen_fatura(s, gf_taslak)
        assert not ok_ap_gf and expected_msg in ap_gf_errs

        # 3) Kilitli dönemdeki faturaların iptali ve silinmesi engellenir
        ok_cn_sf, cn_sf_errs = cancel_sales_invoice(s, sf_onayli, gerekce="Düzeltme denemesi")
        assert not ok_cn_sf and expected_msg in cn_sf_errs

        ok_dl_sf, dl_sf_errs = delete_sales_invoice(s, sf_taslak, gerekce="Taslak silme denemesi")
        assert not ok_dl_sf and expected_msg in dl_sf_errs

        ok_cn_gf, cn_gf_errs = cancel_gelen_fatura(s, gf_onayli, gerekce="Düzeltme denemesi")
        assert not ok_cn_gf and expected_msg in cn_gf_errs

        ok_dl_gf, dl_gf_errs = delete_gelen_fatura(s, gf_taslak, gerekce="Taslak silme denemesi")
        assert not ok_dl_gf and expected_msg in dl_gf_errs

        # 4) Açık döneme fatura eklenebilir, ancak tarihi kilitli döneme çekilemez
        sf_acik, acik_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": _open_date(10),
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "fatura_no": "SF-ARALIK-ACIK",
            },
            lines=LINES,
            firma_id=fid,
        )
        assert not acik_errs and sf_acik is not None

        move_to_locked, move_errs = update_sales_invoice(
            s,
            sf_acik,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": _lock_date(28),
                "para_birimi": "TRY",
                "kdv_orani": "20",
            },
            lines=LINES,
        )
        assert move_to_locked is None and expected_msg in move_errs

        # Açık dönemde güncelleme ve silme serbesttir
        upd_open, upd_open_errs = update_sales_invoice(
            s,
            sf_acik,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": _open_date(15),
                "para_birimi": "TRY",
                "kdv_orani": "20",
            },
            lines=LINES,
        )
        assert not upd_open_errs and upd_open is not None
        ok_del_open, del_open_errs = delete_sales_invoice(s, upd_open)
        assert ok_del_open and not del_open_errs

        # 5) Gerekçesiz kilit açma reddedilir; geçerli gerekçeyle kilit kaldırıldığında taslak silinebilir
        no_reason, no_reason_errs = set_kdv_donem_kilidi(
            s,
            firma_id=fid,
            yil=lock_year,
            ay=lock_month,
            kilitli=False,
            kullanici_id=ids["admin_id"],
        )
        assert no_reason is None and any("10 karakter" in e for e in no_reason_errs)

        unlocked, un_errs = set_kdv_donem_kilidi(
            s,
            firma_id=fid,
            yil=lock_year,
            ay=lock_month,
            kilitli=False,
            kullanici_id=ids["admin_id"],
            aciklama=f"{lock_label} KDV düzeltme beyannamesi için geçici açılış",
        )
        assert not un_errs and unlocked is not None and unlocked.kilitli is False
        ok_after_unlock, _ = delete_gelen_fatura(s, gf_taslak)
        assert ok_after_unlock


def test_kdv_period_lock_ui_rbac_and_csrf(p3a_env) -> None:
    app, _, ids = p3a_env

    # Admin olmayan (OPERATÖR) kullanıcı dönemi kilitleyemez -> 403
    op_client = app.test_client()
    _login(op_client, "MUHASEBE_P3A", "GucluSifre!2026", ids["firma1_id"])
    assert op_client.get("/kdv-iade?donem=2026-11").status_code == 200
    assert op_client.post("/kdv-iade/donem-kilitle", data={"donem": "2026-11"}).status_code == 403
    assert op_client.post("/kdv-iade/donem-kilit-ac", data={"donem": "2026-11"}).status_code == 403

    # Admin kullanıcı kilitleyebilir ve kilidi açabilir
    admin_client = app.test_client()
    _login(admin_client, "ADMIN", "123456", ids["firma1_id"])
    r_lock = admin_client.post(
        "/kdv-iade/donem-kilitle",
        data={"donem": "2026-11", "aciklama": "Kasım kapanışı"},
        follow_redirects=True,
    )
    assert r_lock.status_code == 200
    assert "11/2026" in r_lock.text and "Dönem Kilitli (2026-11)" in r_lock.text

    # CSRF açıkken belirteçsiz kilit POST isteği 403 döner
    app.config["CSRF_ENABLED"] = True
    assert admin_client.post("/kdv-iade/donem-kilit-ac", data={"donem": "2026-11"}).status_code == 403
    app.config["CSRF_ENABLED"] = False

    r_unlock = admin_client.post(
        "/kdv-iade/donem-kilit-ac",
        data={
            "donem": "2026-11",
            "aciklama": "Kasım 2026 düzeltme beyannamesi kontrolü",
        },
        follow_redirects=True,
    )
    assert r_unlock.status_code == 200
    assert "Dönem Açık (2026-11)" in r_unlock.text


# ============================================================================
# 2. İHRAÇ KAYITLI (3065/11-1c) 90 + 90 GÜN SAYACI VE UYARI TESTLERİ
# ============================================================================


def test_ihrac_kayitli_90_plus_90_counter_tiers_and_dashboard_alerts(p3a_env) -> None:
    app, Session, ids = p3a_env
    fid = ids["firma1_id"]

    # 1) Birim seviyesi: Aralık 2026 faturası -> ilk yasal son tarih 31.03.2027
    f_tarih = date(2026, 12, 10)
    # Normal (>30 gün): 20.02.2027 -> 39 gün kaldı
    s_normal = compute_ihrac_kayitli_sure_bilgisi(f_tarih, today=date(2027, 2, 20))
    assert s_normal["kalan_gun"] == 39
    assert s_normal["uyari_seviyesi"] == "NORMAL"
    assert s_normal["dikkat_listesinde_mi"] is False
    assert s_normal["toplam_sure_gun"] == 90

    # 30 gün uyarısı: 06.03.2027 -> 25 gün kaldı
    s_30 = compute_ihrac_kayitli_sure_bilgisi(f_tarih, today=date(2027, 3, 6))
    assert s_30["kalan_gun"] == 25
    assert s_30["uyari_seviyesi"] == "UYARI_30"
    assert s_30["rozet_sinifi"] == "fiori-status--info"
    assert s_30["dikkat_listesinde_mi"] is True

    # 15 gün uyarısı: 19.03.2027 -> 12 gün kaldı
    s_15 = compute_ihrac_kayitli_sure_bilgisi(f_tarih, today=date(2027, 3, 19))
    assert s_15["kalan_gun"] == 12
    assert s_15["uyari_seviyesi"] == "UYARI_15"
    assert s_15["rozet_sinifi"] == "fiori-status--critical"
    assert s_15["dikkat_listesinde_mi"] is True

    # 7 gün kritik uyarısı: 26.03.2027 -> 5 gün kaldı
    s_7 = compute_ihrac_kayitli_sure_bilgisi(f_tarih, today=date(2027, 3, 26))
    assert s_7["kalan_gun"] == 5
    assert s_7["uyari_seviyesi"] == "UYARI_7"
    assert s_7["rozet_sinifi"] == "fiori-status--negative"
    assert s_7["dikkat_listesinde_mi"] is True

    # Gecikmiş (<0 gün): 05.04.2027 -> -5 gün (5 gün gecikti)
    s_late = compute_ihrac_kayitli_sure_bilgisi(f_tarih, today=date(2027, 4, 5))
    assert s_late["kalan_gun"] == -5
    assert s_late["uyari_seviyesi"] == "GECIKMIS"
    assert s_late["durum"] == "SURESI_GECTI"
    assert s_late["rozet_sinifi"] == "fiori-status--negative"
    assert s_late["dikkat_listesinde_mi"] is True

    # +90 gün ek süre bayrağı aktif (toplam 180 gün): 31.03.2027 + 90 gün = 29.06.2027 -> 05.04.2027'de 85 gün kalır!
    s_ext = compute_ihrac_kayitli_sure_bilgisi(f_tarih, ek_sure=True, today=date(2027, 4, 5))
    assert s_ext["ek_sure_alindi"] is True
    assert s_ext["toplam_sure_gun"] == 180
    assert s_ext["ek_sure_hakki_gun"] == 0
    assert s_ext["yasal_son_tarih"] == date(2027, 3, 31) + timedelta(days=90)
    assert s_ext["kalan_gun"] == 85
    assert s_ext["uyari_seviyesi"] == "NORMAL"
    assert s_ext["dikkat_listesinde_mi"] is False

    # GÇB fiili ihraç tarihi girilip KAPANDI olduğunda -> "Tamamlandı"
    s_closed = compute_ihrac_kayitli_sure_bilgisi(
        f_tarih,
        fiili_ihrac_tarihi=date(2027, 2, 15),
        gcb_durum="KAPANDI",
        today=date(2027, 4, 5),
    )
    assert s_closed["kapandi_mi"] is True
    assert s_closed["durum"] == "TAMAMLANDI"
    assert s_closed["etiket"] == "Tamamlandı"
    assert s_closed["rozet_sinifi"] == "fiori-status--positive"
    assert s_closed["dikkat_listesinde_mi"] is False

    # 2) Entegrasyon & Dashboard / KDV İadesi görünümü:
    # Bugünün tarihine göre gecikmiş ve <=15 gün kalmış ihraç kayıtlı faturalar oluştur
    today = date.today()
    # 5 ay önce kesilen ihraç kayıtlı fatura -> gecikmiş (< 0 gün)
    old_month_year = today.year if today.month > 5 else today.year - 1
    old_month = today.month - 5 if today.month > 5 else today.month + 7
    gecikmis_tarih = date(old_month_year, old_month, 5)

    with Session() as s:
        s.add(
            DovizKurlari(
                tarih=gecikmis_tarih,
                usd_alis=Decimal("38.0000"),
                usd_satis=Decimal("38.2000"),
                eur_alis=Decimal("41.0000"),
                eur_satis=Decimal("41.2000"),
            )
        )
        s.commit()

        gcb_open, _ = save_gcb_kaydi(
            s,
            {
                "gcb_no": "26350100EX333001",
                "tescil_tarihi": gecikmis_tarih.isoformat(),
                "doviz": "USD",
                "toplam_tutar": "5.000,00",
                "durum": "TESCIL_EDILDI",
            },
            firma_id=fid,
        )
        assert gcb_open is not None

        # 5 ay önceki otomatik kilitli geçmiş döneme test faturası girebilmek için önce kilidi geçici aç
        unlocked_old, un_old_errs = set_kdv_donem_kilidi(
            s,
            firma_id=fid,
            yil=gecikmis_tarih.year,
            ay=gecikmis_tarih.month,
            kilitli=False,
            kullanici_id=ids["admin_id"],
            aciklama="Geçmiş ihraç kayıtlı test kaydı için geçici açıldı",
        )
        assert not un_old_errs and unlocked_old is not None and unlocked_old.durum == "kilidi_acildi"

        ftr_ik, ik_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_IHRAC_KAYITLI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": gecikmis_tarih.isoformat(),
                "para_birimi": "USD",
                "kur_turu": "satis",
                "kdv_orani": "20",
                "gcb_id": str(gcb_open.id),
                "fatura_no": "IK-GECIKMIS-01",
            },
            lines=LINES,
            firma_id=fid,
        )
        assert not ik_errs and ftr_ik is not None
        ok_ap, _ = approve_sales_invoice(s, ftr_ik)
        assert ok_ap

        uyari_before = list_ihrac_kayitli_uyarilar(s, firma_id=fid, today=today)
        assert uyari_before["uyari_toplam"] == 1
        assert uyari_before["gecikmis_sayisi"] == 1
        ftr_ik_id, gcb_open_id = ftr_ik.id, gcb_open.id

    client = app.test_client()
    _login(client, "ADMIN", "123456", fid)

    # Hem Dashboard ('/') hem de KDV İadesi ('/kdv-iade') ekranında uyarı kartı ve renkli rozet görünmeli
    dash_html = client.get("/").get_data(as_text=True)
    assert "İhraç Kayıtlı (3065/11-1c) Süre Uyarısı" in dash_html
    assert "IK-GECIKMIS-01" in dash_html
    assert "fiori-status--negative" in dash_html

    kdv_html = client.get("/kdv-iade").get_data(as_text=True)
    assert "İhraç Kayıtlı (3065/11-1c) 90+90 Gün Süre Uyarıları" in kdv_html
    assert "IK-GECIKMIS-01" in kdv_html

    # +90 gün ek süre tanımlama testi
    with Session() as s:
        ftr_db = s.get(type(ftr_ik), ftr_ik_id)
        ok_ext, ext_errs = toggle_ihrac_kayitli_ek_sure(s, ftr_db, ek_sure=True)
        assert ok_ext and not ext_errs
        assert ftr_db.ihrac_kayitli_ek_sure is True

        # GÇB fiili ihraç tarihi girilerek kapatıldığında sayaç "Tamamlandı" olur ve uyarı listesinden düşer
        gcb_db = s.get(type(gcb_open), gcb_open_id)
        closed_gcb, close_errs = close_gcb_kaydi(
            s,
            gcb_db,
            fiili_ihrac_tarihi=today.isoformat(),
        )
        assert not close_errs and closed_gcb is not None and closed_gcb.durum == "KAPANDI"

        uyari_after = list_ihrac_kayitli_uyarilar(s, firma_id=fid, today=today)
        assert uyari_after["uyari_toplam"] == 0

    dash_after_html = client.get("/").get_data(as_text=True)
    assert "IK-GECIKMIS-01" not in dash_after_html

    donem_str = f"{today.year:04d}-{today.month:02d}"
    kdv_after_html = client.get(f"/kdv-iade?donem={donem_str}").get_data(as_text=True)
    assert "Tamamlandı" in kdv_after_html


# ============================================================================
# 3. YÜKLENİLEN KDV PAYLAŞTIRMA (`yuklenilen_kdv_kalemleri`) TESTLERİ
# ============================================================================


def test_yuklenilen_kdv_split_across_two_gcbs_cap_validation_isolation_and_export(
    p3a_env,
) -> None:
    app, Session, ids = p3a_env
    fid = ids["firma1_id"]
    fid2 = ids["firma2_id"]

    with Session() as s:
        # Firma 1'de 10.000,00 TRY matrah + %20 KDV = 2.000,00 TRY KDV'li alış faturası
        gf1, gf_errs = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "ALIS-BLOK-2026-01",
                "fatura_tarihi": "2026-12-05",
                "gider_tipi": "HAMMADDE_BLOK",
                "para_birimi": "TRY",
                "matrah": "10.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert not gf_errs and gf1 is not None
        assert gf1.kdv_tutari == Decimal("2000.00")
        approve_gelen_fatura(s, gf1)

        # Firma 2'de alış faturası ve GÇB (izolasyon testi için)
        gf_other, _ = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci2_id"]),
                "fatura_no": "ALIS-DIGER-99",
                "fatura_tarihi": "2026-12-05",
                "gider_tipi": "GENEL_GIDER",
                "para_birimi": "TRY",
                "matrah": "5.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid2,
        )
        assert gf_other is not None
        approve_gelen_fatura(s, gf_other)

        gcb1, _ = save_gcb_kaydi(
            s,
            {"gcb_no": "26350100EX500001", "tescil_tarihi": "2026-12-10", "doviz": "USD"},
            firma_id=fid,
        )
        gcb2, _ = save_gcb_kaydi(
            s,
            {"gcb_no": "26350100EX500002", "tescil_tarihi": "2026-12-12", "doviz": "USD"},
            firma_id=fid,
        )
        gcb_other, _ = save_gcb_kaydi(
            s,
            {"gcb_no": "26350100EX999999", "tescil_tarihi": "2026-12-10", "doviz": "EUR"},
            firma_id=fid2,
        )
        assert gcb1 and gcb2 and gcb_other

        # 1) Firma izolasyonu: Firma 1'e Firma 2'nin gelen faturası veya GÇB'si bağlanamaz
        cross_gf, cross_gf_errs = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2026-12",
                "gelen_fatura_id": str(gf_other.id),
                "gcb_id": str(gcb1.id),
                "yuklenilen_kdv_tutari": "500,00",
            },
            firma_id=fid,
        )
        assert cross_gf is None
        assert any("aktif firmaya ait değil" in e for e in cross_gf_errs)

        cross_gcb, cross_gcb_errs = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2026-12",
                "gelen_fatura_id": str(gf1.id),
                "gcb_id": str(gcb_other.id),
                "yuklenilen_kdv_tutari": "500,00",
            },
            firma_id=fid,
        )
        assert cross_gcb is None
        assert any("aktif firmaya ait değil" in e for e in cross_gcb_errs)

        # 2) Aynı alış faturasını iki farklı GÇB'ye böl: 1.250,00 TRY (GÇB-1) + 750,00 TRY (GÇB-2) = 2.000,00 TRY
        yk1, e1 = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2026-12",
                "gelen_fatura_id": str(gf1.id),
                "gcb_id": str(gcb1.id),
                "yuklenilen_kdv_tutari": "1.250,00",
                "aciklama": "1. Konteyner Blok Bünye Payı",
            },
            firma_id=fid,
        )
        assert not e1 and yk1 is not None
        assert yk1.yuklenilen_kdv_tutari == Decimal("1250.00")

        yk2, e2 = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2026-12",
                "gelen_fatura_id": str(gf1.id),
                "gcb_id": str(gcb2.id),
                "yuklenilen_kdv_tutari": "750,00",
                "aciklama": "2. Konteyner Blok Bünye Payı",
            },
            firma_id=fid,
        )
        assert not e2 and yk2 is not None
        assert yk2.yuklenilen_kdv_tutari == Decimal("750.00")

        # 3) Toplam KDV (2.000,00 TRY) dolduktan sonra farklı bir döneme bile 0,01 TRY eklenemez!
        exceed, exceed_errs = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2027-01",
                "gelen_fatura_id": str(gf1.id),
                "yuklenilen_kdv_tutari": "0,01",
            },
            firma_id=fid,
        )
        assert exceed is None
        assert any("toplam KDV tutarını" in err and "aşamaz" in err for err in exceed_errs)

        # Dağıtımı olan gelen fatura doğrudan iptal edilemez
        ok_cancel_gf, cancel_gf_errs = cancel_gelen_fatura(s, gf1, gerekce="Test iptal")
        assert not ok_cancel_gf
        assert any("Yüklenilen KDV dağıtımı" in err for err in cancel_gf_errs)

        listed = list_yuklenilen_kdv_kalemleri(
            s,
            firma_id=fid,
            donem_yil=2026,
            donem_ay=12,
        )
        assert len(listed["rows"]) == 2
        assert listed["toplam_yuklenilen_kdv"] == Decimal("2000.00")

        sm = calculate_monthly_kdv_summary(s, firma_id=fid, donem="2026-12")
        assert sm["yuklenilen_kdv_toplam"] == Decimal("2000.00")

        # Firma 2'de bir kayıt açıp Firma 1 oturumundan silinemediğini (404) doğrula
        yk_other, e_other = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2026-12",
                "gelen_fatura_id": str(gf_other.id),
                "gcb_id": str(gcb_other.id),
                "yuklenilen_kdv_tutari": "400,00",
            },
            firma_id=fid2,
        )
        assert not e_other and yk_other is not None
        yk2_id, yk_other_id, gf1_id, gcb2_id = yk2.id, yk_other.id, gf1.id, gcb2.id

    client = app.test_client()
    _login(client, "ADMIN", "123456", fid)

    # KDV İadesi ekranında Yüklenilen KDV Dağıtımı bölümü görünür
    page = client.get("/kdv-iade?donem=2026-12")
    assert page.status_code == 200
    assert "Yüklenilen KDV Dağıtımı" in page.text
    assert "ALIS-BLOK-2026-01" in page.text
    assert "26350100EX500001" in page.text
    assert "26350100EX500002" in page.text
    assert "1.250,00 TRY" in page.text

    # Başka firmanın yüklenilen KDV kaydını silme girişimi -> 404
    assert client.post(f"/kdv-iade/yuklenilen/{yk_other_id}/sil").status_code == 404

    # Excel dışa aktarımda "Yüklenilen KDV Listesi" sayfası ve verileri bulunmalı
    xls_resp = client.get("/kdv-iade/export?donem=2026-12&format=excel")
    assert xls_resp.status_code == 200
    wb = load_workbook(BytesIO(xls_resp.data))
    assert "Yüklenilen KDV Listesi" in wb.sheetnames
    ws_yk = wb["Yüklenilen KDV Listesi"]
    sheet_values = [
        cell
        for row in ws_yk.iter_rows(values_only=True)
        for cell in row
        if cell is not None
    ]
    assert "ALIS-BLOK-2026-01" in sheet_values
    assert "26350100EX500001" in sheet_values

    # PDF dışa aktarım da 200 ve geçerli PDF dönmeli
    pdf_resp = client.get("/kdv-iade/export?donem=2026-12&format=pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.data.startswith(b"%PDF")

    # CSRF açıkken belirteçsiz ekleme/silme 403 döner
    app.config["CSRF_ENABLED"] = True
    assert client.post("/kdv-iade/yuklenilen/yeni", data={"donem": "2026-12"}).status_code == 403
    assert client.post(f"/kdv-iade/yuklenilen/{yk2_id}/sil").status_code == 403
    app.config["CSRF_ENABLED"] = False

    # 2. kalemi (750 TRY) silip UI üzerinden 750 TRY yeniden ekleyebildiğimizi doğrula
    r_del = client.post(f"/kdv-iade/yuklenilen/{yk2_id}/sil", follow_redirects=True)
    assert r_del.status_code == 200

    r_add = client.post(
        "/kdv-iade/yuklenilen/yeni",
        data={
            "donem": "2026-12",
            "gelen_fatura_id": str(gf1_id),
            "gcb_id": str(gcb2_id),
            "yuklenilen_kdv_tutari": "750,00",
            "aciklama": "UI üzerinden yeniden eklendi",
        },
        follow_redirects=True,
    )
    assert r_add.status_code == 200
    assert "UI üzerinden yeniden eklendi" in r_add.text

    with Session() as s:
        kalemler = s.scalars(
            select(YuklenilenKdvKalemleri).where(YuklenilenKdvKalemleri.firma_id == fid)
        ).all()
        assert len(kalemler) == 2
        ok_del_svc, _ = delete_yuklenilen_kdv_kalemi(s, kalemler[0])
        assert ok_del_svc


def test_yuklenilen_kdv_select_and_table_kalan_kdv_visual_states(p3a_env) -> None:
    """Alış/Hizmet Faturası <select> ve Yüklenilen KDV tablosundaki KALAN KDV renk/önek kodlamasını doğrular."""
    app, Session, ids = p3a_env
    fid = ids["firma1_id"]

    with Session() as s:
        # 1) Tükendi faturası: 1.000,00 TRY KDV -> 1.000,00 TRY dağıtılmış (Kalan = 0)
        gf_tukendi, _ = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-VIS-TUKENDI",
                "fatura_tarihi": "2026-12-02",
                "gider_tipi": "HAMMADDE_BLOK",
                "para_birimi": "TRY",
                "matrah": "5.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert gf_tukendi is not None
        approve_gelen_fatura(s, gf_tukendi)

        # 2) Kısmen kullanılmış fatura: 2.000,00 TRY KDV -> 750,00 TRY dağıtılmış (Kalan = 1.250,00)
        gf_kismen, _ = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-VIS-KISMEN",
                "fatura_tarihi": "2026-12-03",
                "gider_tipi": "NAKLIYE",
                "para_birimi": "TRY",
                "matrah": "10.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert gf_kismen is not None
        approve_gelen_fatura(s, gf_kismen)

        # 3) Hiç kullanılmamış fatura: 3.000,00 TRY KDV -> 0,00 TRY dağıtılmış (Kalan = Toplam)
        gf_tam, _ = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-VIS-TAM",
                "fatura_tarihi": "2026-12-04",
                "gider_tipi": "FASON_KESIM",
                "para_birimi": "TRY",
                "matrah": "15.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert gf_tam is not None
        approve_gelen_fatura(s, gf_tam)

        yk_full, e_full = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2026-12",
                "gelen_fatura_id": str(gf_tukendi.id),
                "yuklenilen_kdv_tutari": "1.000,00",
            },
            firma_id=fid,
        )
        assert not e_full and yk_full is not None

        yk_part, e_part = create_yuklenilen_kdv_kalemi(
            s,
            {
                "donem": "2026-12",
                "gelen_fatura_id": str(gf_kismen.id),
                "yuklenilen_kdv_tutari": "750,00",
            },
            firma_id=fid,
        )
        assert not e_part and yk_part is not None

    client = app.test_client()
    _login(client, "ADMIN", "123456", fid)

    resp = client.get("/kdv-iade?donem=2026-12")
    assert resp.status_code == 200
    html = resp.text

    # <select> seçeneklerindeki önek, CSS sınıfı ve disabled kontrolleri
    assert "[TÜKENDİ] GF-VIS-TUKENDI" in html
    assert 'class="kdv-gf-opt kdv-gf-opt--tukendi"' in html
    assert 'data-kdv-state="tukendi"' in html
    assert "disabled" in html

    assert "[KISMEN] GF-VIS-KISMEN" in html
    assert 'class="kdv-gf-opt kdv-gf-opt--kismen"' in html
    assert 'data-kdv-state="kismen"' in html

    assert "[TAM] GF-VIS-TAM" in html
    assert 'class="kdv-gf-opt kdv-gf-opt--tam"' in html
    assert 'data-kdv-state="tam"' in html

    # Tablo "KALAN KDV" sütunu rozet/renk sınıfı kontrolleri
    assert 'class="kdv-kalan-badge kdv-kalan-badge--tukendi"' in html
    assert 'class="kdv-kalan-badge kdv-kalan-badge--kismen"' in html

    # CSS dosyasındaki renk kodlarının doğrulaması (#b45309/#fffbeb ve #15803d/#f0fdf4)
    css_resp = client.get("/static/css/fiori.css")
    assert css_resp.status_code == 200
    css_text = css_resp.get_data(as_text=True).lower()
    assert "#b45309" in css_text and "#fffbeb" in css_text
    assert "#15803d" in css_text and "#f0fdf4" in css_text


# ============================================================================
# 4. OTOMATİK KDV DÖNEM KİLİDİ (BEYANNAME TAKVİMİ, kilidi_acildi İSTİSNASI & ROZETLER)
# ============================================================================


def test_automatic_kdv_period_lock_calendar_rule_and_configurable_cutoff_day(
    p3a_env, monkeypatch
) -> None:
    _, Session, ids = p3a_env
    fid = ids["firma1_id"]

    assert OTOMATIK_KDV_KILIT_GUNU == 29

    # 1) Takip eden ayın 28'inde (gun == 28 < 29) önceki ay (11/2026) AÇIK, 2+ ay önceki dönemler (10/2026, 06/2025) OTOMATİK KİLİTLİ
    assert is_donem_otomatik_kilit_kapsaminda(2026, 12, today=date(2026, 12, 28)) is False
    assert is_donem_otomatik_kilit_kapsaminda(2026, 11, today=date(2026, 12, 28)) is False
    assert is_donem_otomatik_kilit_kapsaminda(2026, 10, today=date(2026, 12, 28)) is True
    assert is_donem_otomatik_kilit_kapsaminda(2026, 10, today=date(2026, 12, 1)) is True
    assert is_donem_otomatik_kilit_kapsaminda(2025, 6, today=date(2026, 12, 1)) is True

    # 2) Takip eden ayın 28'i geçildiğinde (29 Aralık -> gun >= 29) önceki ay (11/2026) OTOMATİK KİLİTLİ
    assert is_donem_otomatik_kilit_kapsaminda(2026, 11, today=date(2026, 12, 29)) is True
    assert is_donem_otomatik_kilit_kapsaminda(2026, 12, today=date(2027, 1, 28)) is False
    assert is_donem_otomatik_kilit_kapsaminda(2026, 12, today=date(2027, 1, 29)) is True

    # 3) Yapılandırılabilir OTOMATIK_KDV_KILIT_GUNU desteği (ör. 27)
    import core.kdv as kdv_mod

    monkeypatch.setattr(kdv_mod, "OTOMATIK_KDV_KILIT_GUNU", 27)
    assert is_donem_otomatik_kilit_kapsaminda(2026, 11, today=date(2026, 12, 26)) is False
    assert is_donem_otomatik_kilit_kapsaminda(2026, 11, today=date(2026, 12, 27)) is True
    monkeypatch.setattr(kdv_mod, "OTOMATIK_KDV_KILIT_GUNU", 29)

    with Session() as s:
        # Veritabanında hiç kilit satırı yokken bile 2+ ay önceki dönemler otomatik kilitli kabul edilir
        assert is_kdv_donemi_kilitli(s, fid, date(2026, 10, 15), today=date(2026, 12, 23)) is True
        assert is_kdv_donemi_kilitli(s, fid, date(2025, 8, 10), today=date(2026, 12, 23)) is True
        assert is_kdv_donemi_kilitli(s, fid, date(2026, 11, 15), today=date(2026, 12, 28)) is False
        assert is_kdv_donemi_kilitli(s, fid, date(2026, 11, 15), today=date(2026, 12, 29)) is True

        # İdempotent otomatik kilitleme yardımcısı: 29 Aralık'ta 10/2026 ve 11/2026 için OTOMATIK kayıt oluşturur
        created_first = sync_otomatik_kdv_donem_kilitleri(
            s, firma_id=fid, today=date(2026, 12, 29)
        )
        created_months = {(r.yil, r.ay) for r in created_first}
        assert (2026, 11) in created_months and (2026, 10) in created_months
        assert all(r.otomatik_mi and r.kilitli and r.durum == "kilitli" for r in created_first)

        # Tekrar çağrıldığında idempotenttir, yeni satır üretmez
        created_second = sync_otomatik_kdv_donem_kilitleri(
            s, firma_id=fid, today=date(2026, 12, 29)
        )
        assert created_second == []

        locked_rows = list_kdv_donem_kilitleri(s, firma_id=fid, sadece_kilitli=True)
        assert {(r.yil, r.ay): r.kilit_tipi_etiketi for r in locked_rows} == {
            (2026, 11): "Otomatik",
            (2026, 10): "Otomatik",
        }


def test_auto_locked_period_blocks_invoices_with_exact_warning_and_respects_muhasebe_unlock_exception(
    p3a_env,
) -> None:
    app, Session, ids = p3a_env
    fid = ids["firma1_id"]

    with Session() as s:
        # Yetkili MUHASEBE rolüne sahip kullanıcı oluştur (`rol_adi="MUHASEBE"`)
        muh_yetkili = Kullanicilar(
            kullanici_adi="MUHASEBE_YETKILI",
            ad_soyad="Baş Muhasebeci",
            eposta="basmuhasebe@mermererp.local",
            sifre_hash="",
            birim="MUHASEBE_FINANS",
            sistem_yoneticisi=False,
            aktif=True,
        )
        muh_yetkili.set_password("GucluSifre!2026")
        s.add(muh_yetkili)
        s.flush()

        muh_perm = KullaniciFirmaYetkileri(
            kullanici_id=muh_yetkili.id,
            firma_id=fid,
            rol_adi="MUHASEBE",
        )
        muh_perm.set_yetkiler(build_default_permissions("MUHASEBE"))
        s.add(muh_perm)
        s.add(
            DovizKurlari(
                tarih=date(2026, 10, 15),
                usd_alis=Decimal("38.9000"),
                usd_satis=Decimal("39.1000"),
                eur_alis=Decimal("42.1000"),
                eur_satis=Decimal("42.3000"),
            )
        )
        s.commit()

        expected_oct_msg = format_kdv_donem_kilit_mesaji(2026, 10)
        assert expected_oct_msg == (
            "Kilitli döneme (10/2026) kayıt yapmaya çalışıyorsunuz. "
            "İşlem yapabilmek için önce KDV İadesi (/kdv-iade) ekranından dönem kilidini açın."
        )

        # 1) 10/2026 dönemi otomatik kilitli olduğu için yeni satış ve gelen fatura engellenir
        sf_blocked, sf_errs = create_sales_invoice(
            s,
            {
                "fatura_tipi": "SATIS_YURTICI",
                "cari_id": str(ids["musteri1_id"]),
                "fatura_tarihi": "2026-10-15",
                "para_birimi": "TRY",
                "kdv_orani": "20",
                "fatura_no": "SF-EKIM-OTOKILIT-01",
            },
            lines=LINES,
            firma_id=fid,
        )
        assert sf_blocked is None and expected_oct_msg in sf_errs

        gf_blocked, gf_errs = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-EKIM-OTOKILIT-01",
                "fatura_tarihi": "2026-10-15",
                "gider_tipi": "GENEL_GIDER",
                "para_birimi": "TRY",
                "matrah": "4.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert gf_blocked is None and expected_oct_msg in gf_errs

    # 2) UI doğrulaması: /faturalar/yeni üzerinden otomatik kilitli döneme kayıt denendiğinde flash uyarı gösterilir
    muh_client = app.test_client()
    _login(muh_client, "MUHASEBE_YETKILI", "GucluSifre!2026", fid)

    r_blocked_ui = muh_client.post(
        "/gelen-faturalar/yeni",
        data={
            "cari_id": str(ids["tedarikci1_id"]),
            "fatura_no": "GF-UI-EKIM-FAIL",
            "fatura_tarihi": "2026-10-15",
            "gider_tipi": "GENEL_GIDER",
            "para_birimi": "TRY",
            "kur": "1,0000",
            "matrah": "1.500,00",
            "kdv_orani": "20",
        },
        follow_redirects=True,
    )
    assert r_blocked_ui.status_code == 200
    assert (
        "Kilitli döneme (10/2026) kayıt yapmaya çalışıyorsunuz. "
        "İşlem yapabilmek için önce KDV İadesi (/kdv-iade) ekranından dönem kilidini açın."
    ) in r_blocked_ui.text

    # 3) /kdv-iade ekranında 10/2026 otomatik kilidi "Otomatik" rozetiyle, manuel kilit "Manuel" rozetiyle görünür
    r_manual_lock = muh_client.post(
        "/kdv-iade/donem-kilitle",
        data={"donem": "2026-11", "aciklama": "Kasım KDV beyannamesi manuel kapatıldı"},
        follow_redirects=True,
    )
    assert r_manual_lock.status_code == 200
    kdv_page = muh_client.get("/kdv-iade?donem=2026-10")
    assert kdv_page.status_code == 200
    assert "Dönem Kilitli (2026-10)" in kdv_page.text
    assert ">Otomatik<" in kdv_page.text
    assert ">Manuel<" in kdv_page.text

    # 4) İstisna: Muhasebe kullanıcısı gerekçe notuyla 10/2026 dönemini `kilidi_acildi` (geçici açık) durumuna alır
    r_unlock_oct = muh_client.post(
        "/kdv-iade/donem-kilit-ac",
        data={
            "donem": "2026-10",
            "aciklama": "Unutulan Ekim alış faturası düzeltme girişi",
        },
        follow_redirects=True,
    )
    assert r_unlock_oct.status_code == 200
    assert "Dönem Açık (2026-10)" in r_unlock_oct.text
    assert "Geçici Açık" in r_unlock_oct.text

    # Otomatik kilit senkronizasyonu tekrar çalışsa bile `kilidi_acildi` dönemini tekrar kilitlemez!
    with Session() as s:
        rec_oct = s.scalar(
            select(KdvDonemKilitleri).where(
                KdvDonemKilitleri.firma_id == fid,
                KdvDonemKilitleri.yil == 2026,
                KdvDonemKilitleri.ay == 10,
            )
        )
        assert rec_oct is not None
        assert rec_oct.kilitli is False
        assert rec_oct.durum == "kilidi_acildi"
        assert rec_oct.aciklama == "Unutulan Ekim alış faturası düzeltme girişi"

        sync_otomatik_kdv_donem_kilitleri(s, firma_id=fid, today=date(2026, 12, 30))
        assert is_kdv_donemi_kilitli(s, fid, date(2026, 10, 15), today=date(2026, 12, 30)) is False

        # Geçici açık dönemde fatura ekleme, güncelleme ve silme serbesttir
        gf_ok, gf_ok_errs = create_gelen_fatura(
            s,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-EKIM-GECICI-ACIK",
                "fatura_tarihi": "2026-10-15",
                "gider_tipi": "GENEL_GIDER",
                "para_birimi": "TRY",
                "matrah": "4.000,00",
                "kdv_orani": "20",
            },
            firma_id=fid,
        )
        assert not gf_ok_errs and gf_ok is not None

        gf_upd, gf_upd_errs = update_gelen_fatura(
            s,
            gf_ok,
            {
                "cari_id": str(ids["tedarikci1_id"]),
                "fatura_no": "GF-EKIM-GECICI-ACIK",
                "fatura_tarihi": "2026-10-16",
                "gider_tipi": "GENEL_GIDER",
                "para_birimi": "TRY",
                "matrah": "4.500,00",
                "kdv_orani": "20",
            },
        )
        assert not gf_upd_errs and gf_upd is not None
        ok_del, del_errs = delete_gelen_fatura(s, gf_upd, gerekce="Test temizliği")
        assert ok_del and not del_errs

    # İşlem bittikten sonra muhasebe/admin dönemi tekrar manuel kilitleyebilir
    r_relock = muh_client.post(
        "/kdv-iade/donem-kilitle",
        data={"donem": "2026-10", "aciklama": "Düzeltme tamamlandı, dönem yeniden kapatıldı"},
        follow_redirects=True,
    )
    assert r_relock.status_code == 200
    assert "Dönem Kilitli (2026-10)" in r_relock.text
