"""MermerERP Tam Sistem Sıfırlama ve Uçtan Uca Senaryo Demo Verisi Oluşturma Betiği.

Canlıya geçiş öncesi tüm modülleri, RBAC rollerini, çok firmalı izolasyonu, stok/üretim/fire
zincirini, yurt içi / doğrudan ihracat / ihraç kayıtlı (3065/11-1c) / konsinye satış akışlarını,
GÇB & yüklenilen KDV dağıtımını, KDV dönem kilidini ve kasa/banka/KMH/avans/çek/kur farkı
senaryolarını servis katmanı üzerinden idempotent olarak sıfırdan kurar.

Kullanım:
    .venv\\Scripts\\python.exe scripts\\seed_full_demo.py
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

# Proje kök dizinini sys.path içine ekle
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from alembic.config import Config as AlembicConfig  # noqa: E402
from sqlalchemy import func, inspect, select, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from alembic import command  # noqa: E402
from app import create_app  # noqa: E402
from core.config import BASE_DIR  # noqa: E402
from core.database import Base, SessionLocal, engine, init_db, safe_commit  # noqa: E402
from core.kdv import create_yuklenilen_kdv_kalemi, set_kdv_donem_kilidi  # noqa: E402
from core.models import (  # noqa: E402
    RATE_QUANT,
    CariFirmaBakiyeleri,
    CariHareketleri,
    CariKisiler,
    Cariler,
    CariTemaslar,
    CekKocanlari,
    CekSenetler,
    DenetimKayitlari,
    Depolar,
    DovizKurlari,
    Firmalar,
    GcbKayitlari,
    KasaBanka,
    KasaBankaHareketleri,
    KdvDonemKilitleri,
    KdvIadeDosyalari,
    KonsinyeKayitlari,
    KonsinyeSatislari,
    Kullanicilar,
    Liman,
    NakitPlanKalemleri,
    NumuneGonderimleri,
    NumuneKalemleri,
    Reklamasyonlar,
    SabitGiderler,
    SatisIadeleri,
    TasCinsleri,
    Urunler,
    YuklenilenKdvKalemleri,
    YuzeyIslemleri,
    build_default_permissions,
)
from core.navigation import ALL_CARD_KEYS, ALL_HUB_KEYS, HUB_MAP  # noqa: E402
from core.params import save_liman_record, seed_onerilen_gtip_kodlari  # noqa: E402
from modules import register_all_modules  # noqa: E402
from modules.auth.services import (  # noqa: E402
    change_user_password,
    save_kullanici_firma_yetki,
    validate_and_save_firma,
    validate_and_save_kullanici,
)
from modules.cari.services import (  # noqa: E402
    calculate_kur_farki,
    create_cari_hareket_full,
    execute_kur_farki_islem,
)
from modules.ceksenet.services import create_cek_kocani, create_cek_senet  # noqa: E402
from modules.fatura.models import Faturalar  # noqa: E402
from modules.fatura.services import (  # noqa: E402
    approve_sales_invoice,
    create_sales_invoice,
    toggle_ihrac_kayitli_ek_sure,
)
from modules.finans.services import (  # noqa: E402
    gerceklestir_nakit_plan_kalemi,
    record_cari_payment,
    save_kdv_iade_dosyasi,
    save_nakit_plan_kalemi,
    save_sabit_gider,
)
from modules.gcb.services import (  # noqa: E402
    close_gcb_kaydi,
    link_invoice_to_gcb,
    link_shipment_to_gcb,
    save_gcb_kaydi,
)
from modules.gelen_fatura.models import GelenFaturalar  # noqa: E402
from modules.gelen_fatura.services import approve_gelen_fatura, create_gelen_fatura  # noqa: E402
from modules.master_data.services import (  # noqa: E402
    validate_and_save_cari,
    validate_and_save_doviz,
    validate_and_save_kasabanka,
)
from modules.reklamasyon.services import (  # noqa: E402
    create_konsinye,
    create_reklamasyon,
    create_satis_iadesi,
    settle_konsinye_sale,
)
from modules.sevkiyat.models import Sevkiyatlar  # noqa: E402
from modules.sevkiyat.services import complete_shipment, create_shipment  # noqa: E402
from modules.siparis.models import Siparisler  # noqa: E402
from modules.siparis.services import validate_and_save_siparis  # noqa: E402
from modules.stok.models import StokHareketleri, StokLotlari, StokMaliyetKalemleri  # noqa: E402
from modules.stok.services import (  # noqa: E402
    add_stok_maliyet_kalemi,
    create_structured_stock_entry,
    validate_and_save_depo,
)
from modules.uretim.models import UretimEmirleri  # noqa: E402
from modules.uretim.services import complete_cutting_order, create_cutting_order  # noqa: E402

# Demo kullanıcı şifre tanımları (.env üzerinden DEMO_ADMIN_PASSWORD tanımlıysa öncelik verilir)
DEMO_PASSWORDS: dict[str, str] = {
    "admin": os.getenv("DEMO_ADMIN_PASSWORD") or "Admin!Bmr2026",
    "muhasebe": "Muhasebe!2026",
    "satis": "Satis!2026",
    "depo": "Depo!2026",
    "izleyici": "Izleyici!2026",
}


def _assert_ok(errors: list[str], context: str) -> None:
    if errors:
        joined = "; ".join(str(e) for e in errors)
        raise RuntimeError(f"[{context}] doğrulama/kayıt hatası: {joined}")


def _fmt_dec(val: Decimal | str, decimals: int = 2) -> str:
    d = val if isinstance(val, Decimal) else Decimal(str(val))
    quant = Decimal("1").scaleb(-decimals)
    q = d.quantize(quant, rounding=ROUND_HALF_UP)
    return str(q).replace(".", ",")


def _prev_month(ref: date) -> tuple[int, int]:
    if ref.month == 1:
        return ref.year - 1, 12
    return ref.year, ref.month - 1


def _three_months_ago_date(ref: date, day: int = 18) -> date:
    total = (ref.year * 12 + (ref.month - 1)) - 3
    yr = total // 12
    mo = (total % 12) + 1
    return date(yr, mo, min(day, 28))


def _two_months_ago_date(ref: date, day: int = 12) -> date:
    total = (ref.year * 12 + (ref.month - 1)) - 2
    yr = total // 12
    mo = (total % 12) + 1
    return date(yr, mo, min(day, 28))


def _perm_form_from_matrix(matrix: dict[str, dict[str, bool]]) -> dict[str, str]:
    form: dict[str, str] = {}
    for mod_key, flags in matrix.items():
        if flags.get("okuma"):
            form[f"perm_{mod_key}_okuma"] = "1"
        if flags.get("yazma"):
            form[f"perm_{mod_key}_yazma"] = "1"
    return form


# ============================================================================
# ADIM 1: VERİTABANI TEMİZLİĞİ VE ALEMBIC / INIT-DB BASELINE KORUMASI
# ============================================================================


def reset_database_preserve_baseline() -> list[str]:
    """alembic_version dışındaki tüm uygulama tablolarını TRUNCATE ... RESTART IDENTITY CASCADE ile sıfırlar."""
    register_all_modules()

    inspector = inspect(engine)
    existing_tables = [
        t for t in inspector.get_table_names() if t != "alembic_version"
    ]

    if existing_tables:
        if engine.dialect.name == "postgresql":
            quoted = ", ".join(f'"{tbl}"' for tbl in existing_tables)
            with engine.begin() as conn:
                conn.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
        else:
            with engine.begin() as conn:
                for tbl in reversed(Base.metadata.sorted_tables):
                    if tbl.name in existing_tables:
                        conn.execute(tbl.delete())

    # init_db() ile şema yükseltmeleri, 193 BM ülkesi, temel parametreler ve başlangıç ADMIN kaydını kur
    tables = init_db()

    # Alembic baseline (0001_baseline / head) damgasını koru / doğrula
    alembic_ini = BASE_DIR / "alembic.ini"
    if alembic_ini.is_file():
        cfg = AlembicConfig(str(alembic_ini))
        cfg.set_main_option("script_location", str(BASE_DIR / "alembic"))
        cfg.set_main_option("sqlalchemy.url", str(engine.url.render_as_string(hide_password=False)))
        cfg.attributes["skip_logging_config"] = True
        command.stamp(cfg, "head")

    return tables


# ============================================================================
# ADIM 2: FİRMALAR VE ROL BAZLI KULLANICILAR
# ============================================================================


def setup_companies_and_users(db: Session) -> dict[str, Any]:
    """2 aktif firmayı ve 5 farklı rol kullanıcısını servis katmanı üzerinden oluşturur."""
    admin = db.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
    if admin is None:
        raise RuntimeError("Başlangıç ADMIN kullanıcısı bulunamadı.")

    # Başlangıç şifresini (123456) güçlü şifreye servis üzerinden güncelle (sifre_degistir_zorunlu=False olur)
    if admin.check_password("123456"):
        pw_errs = change_user_password(
            db,
            admin,
            current_password="123456",
            new_password=DEMO_PASSWORDS["admin"],
            confirm_password=DEMO_PASSWORDS["admin"],
        )
        _assert_ok(pw_errs, "Admin Şifre Güncelleme")
    else:
        admin.set_password(DEMO_PASSWORDS["admin"])
        admin.sifre_degistir_zorunlu = False
        safe_commit(db)

    admin.ad_soyad = "SİSTEM YÖNETİCİSİ (ADMIN)"
    admin.eposta = "admin@bmrmermer.com.tr"
    admin.reklamasyon_indirim_onay = True
    admin.set_izinli_hublar(list(ALL_HUB_KEYS))
    admin.set_izinli_kartlar(list(ALL_CARD_KEYS))
    safe_commit(db)

    # 1. Ana Firma (FRM-001 -> BMR) güncellemesi
    firma_ana = db.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
    firma_ana, f1_errs = validate_and_save_firma(
        db,
        {
            "kod": "FRM-001",
            "kisa_kod": "BMR",
            "unvan": "BMR DOĞAL TAŞ VE MERMER SAN. TİC. A.Ş.",
            "vergi_dairesi": "KOCATEPE VERGİ DAİRESİ",
            "vergi_no": "1780945612",
            "adres": "İSCEHİSAR MERMER İHTİSAS OSB 3. CAD. NO: 18 İSCEHİSAR / AFYONKARAHİSAR",
            "varsayilan_para_birimi": "USD",
            "aktif": "1",
        },
        instance=firma_ana,
        creator_user=admin,
    )
    _assert_ok(f1_errs, "Ana Firma Kaydı")
    assert firma_ana is not None

    # 2. İkinci Test Firması (FRM-002 -> EGE) firma izolasyon testi için
    firma_iki, f2_errs = validate_and_save_firma(
        db,
        {
            "kod": "FRM-002",
            "kisa_kod": "EGE",
            "unvan": "EGE TRAVERTEN MADENCİLİK DIŞ TİC. LTD. ŞTİ.",
            "vergi_dairesi": "GÖKPINAR VERGİ DAİRESİ",
            "vergi_no": "3250814976",
            "adres": "HONAZ ORGANİZE SANAYİ BÖLGESİ MERMER BULVARI NO: 42 HONAZ / DENİZLİ",
            "varsayilan_para_birimi": "USD",
            "aktif": "1",
        },
        creator_user=admin,
    )
    _assert_ok(f2_errs, "İkinci Firma Kaydı")
    assert firma_iki is not None

    # Rol bazlı diğer 4 kullanıcıyı oluştur
    muhasebe_cards = list(
        dict.fromkeys(
            (*HUB_MAP["muhasebe-finans"].all_card_keys, *HUB_MAP["yonetim-panosu"].all_card_keys)
        )
    )
    u_muhasebe, errs = validate_and_save_kullanici(
        db,
        {
            "kullanici_adi": "muhasebe",
            "ad_soyad": "AYŞE KAYA (MUHASEBE & FİNANS)",
            "eposta": "muhasebe@bmrmermer.com.tr",
            "sifre": DEMO_PASSWORDS["muhasebe"],
            "birim": "MUHASEBE_FINANS",
            "aktif": "1",
            "sistem_yoneticisi": "0",
            "reklamasyon_indirim_onay": "1",
            "genel_islem_yetkisi": "TAM_YETKI",
        },
        izinli_hublar=["muhasebe-finans", "yonetim-panosu"],
        izinli_kartlar=muhasebe_cards,
        yetkili_firma_ids=[firma_ana.id],
    )
    _assert_ok(errs, "Muhasebe Kullanıcısı")
    assert u_muhasebe is not None
    _, y_errs = save_kullanici_firma_yetki(
        db,
        kullanici=u_muhasebe,
        firma_id=firma_ana.id,
        rol_adi="MUHASEBE",
        form=_perm_form_from_matrix(build_default_permissions("MUHASEBE")),
    )
    _assert_ok(y_errs, "Muhasebe Rol Matrisi")

    satis_cards = list(
        dict.fromkeys(
            (
                *HUB_MAP["pazarlama-satis"].all_card_keys,
                "sevkiyat-konteyner",
                "ihracat-operasyon",
                "gcb-takip",
                "stok-lot-yonetimi",
            )
        )
    )
    u_satis, errs = validate_and_save_kullanici(
        db,
        {
            "kullanici_adi": "satis",
            "ad_soyad": "KEREM DEMİR (SATIŞ & İHRACAT)",
            "eposta": "satis@bmrmermer.com.tr",
            "sifre": DEMO_PASSWORDS["satis"],
            "birim": "PAZARLAMA_SATIS",
            "aktif": "1",
            "sistem_yoneticisi": "0",
            "reklamasyon_indirim_onay": "0",
            "genel_islem_yetkisi": "TAM_YETKI",
        },
        izinli_hublar=["pazarlama-satis", "sevkiyat"],
        izinli_kartlar=satis_cards,
        yetkili_firma_ids=[firma_ana.id],
    )
    _assert_ok(errs, "Satış Kullanıcısı")
    assert u_satis is not None
    _, y_errs = save_kullanici_firma_yetki(
        db,
        kullanici=u_satis,
        firma_id=firma_ana.id,
        rol_adi="OPERASYON",
        form=_perm_form_from_matrix(build_default_permissions("OPERASYON")),
    )
    _assert_ok(y_errs, "Satış Rol Matrisi")

    depo_cards = list(
        dict.fromkeys(
            (
                *HUB_MAP["uretim-stok"].all_card_keys,
                "depo-sahalar",
                "sevkiyat-konteyner",
                "tanim-depolar",
            )
        )
    )
    u_depo, errs = validate_and_save_kullanici(
        db,
        {
            "kullanici_adi": "depo",
            "ad_soyad": "MUSTAFA ÇELİK (DEPO & ÜRETİM)",
            "eposta": "depo@bmrmermer.com.tr",
            "sifre": DEMO_PASSWORDS["depo"],
            "birim": "URETIM_STOK",
            "aktif": "1",
            "sistem_yoneticisi": "0",
            "reklamasyon_indirim_onay": "0",
            "genel_islem_yetkisi": "TAM_YETKI",
        },
        izinli_hublar=["uretim-stok", "sevkiyat"],
        izinli_kartlar=depo_cards,
        yetkili_firma_ids=[firma_ana.id],
    )
    _assert_ok(errs, "Depo Kullanıcısı")
    assert u_depo is not None
    _, y_errs = save_kullanici_firma_yetki(
        db,
        kullanici=u_depo,
        firma_id=firma_ana.id,
        rol_adi="DEPO",
        form=_perm_form_from_matrix(build_default_permissions("DEPO")),
    )
    _assert_ok(y_errs, "Depo Rol Matrisi")

    izleyici_cards = [
        ck
        for h_key in ("muhasebe-finans", "uretim-stok", "pazarlama-satis", "sevkiyat")
        for ck in HUB_MAP[h_key].all_card_keys
        if ck not in ("stok-maliyetleri", "karlilik-analizi", "ortakliklar")
    ]
    izleyici_cards = list(dict.fromkeys(izleyici_cards))
    u_izleyici, errs = validate_and_save_kullanici(
        db,
        {
            "kullanici_adi": "izleyici",
            "ad_soyad": "ZEYNEP ARSLAN (SALT OKUNUR DENETÇİ)",
            "eposta": "izleyici@bmrmermer.com.tr",
            "sifre": DEMO_PASSWORDS["izleyici"],
            "birim": "YONETIM",
            "aktif": "1",
            "sistem_yoneticisi": "0",
            "reklamasyon_indirim_onay": "0",
            "genel_islem_yetkisi": "SALT_OKUNUR",
        },
        izinli_hublar=["muhasebe-finans", "uretim-stok", "pazarlama-satis", "sevkiyat"],
        izinli_kartlar=izleyici_cards,
        yetkili_firma_ids=[firma_ana.id],
        genel_islem_yetkisi="SALT_OKUNUR",
    )
    _assert_ok(errs, "İzleyici Kullanıcısı")
    assert u_izleyici is not None
    _, y_errs = save_kullanici_firma_yetki(
        db,
        kullanici=u_izleyici,
        firma_id=firma_ana.id,
        rol_adi="İZLEYİCİ",
        form=_perm_form_from_matrix(build_default_permissions("İZLEYİCİ")),
    )
    _assert_ok(y_errs, "İzleyici Rol Matrisi")

    return {
        "firma_ana": firma_ana,
        "firma_iki": firma_iki,
        "users": {
            "admin": admin,
            "muhasebe": u_muhasebe,
            "satis": u_satis,
            "depo": u_depo,
            "izleyici": u_izleyici,
        },
    }


# ============================================================================
# ADIM 3.1: DÖVİZ KURLARI, LİMANLAR, GTİP, TAŞ CİNSLERİ, KASA/BANKA & CARİLER
# ============================================================================


def seed_rates_and_master_data(
    db: Session,
    *,
    firma_ana: Firmalar,
    firma_iki: Firmalar,
    admin_id: int,
    ref_today: date,
) -> dict[str, Any]:
    """Son 135 gün için kademeli gerçekçi TCMB kurları, limanlar, taşlar, depolar, kasalar ve carileri kurar."""
    # 1) GTİP Kodları & Limanlar (POL / POD)
    _, gtip_errs = seed_onerilen_gtip_kodlari(db)
    _assert_ok(gtip_errs, "GTİP Kodları")

    port_defs = [
        {"ad": "İzmir Aliağa Nemport", "ulke": "TR", "yukleme_limani": True, "bosaltma_limani": False},
        {"ad": "Mersin Uluslararası Limanı", "ulke": "TR", "yukleme_limani": True, "bosaltma_limani": False},
        {"ad": "Gemlik Limanı", "ulke": "TR", "yukleme_limani": True, "bosaltma_limani": False},
        {"ad": "Port of Houston", "ulke": "US", "yukleme_limani": False, "bosaltma_limani": True},
        {"ad": "Port of New York / Newark", "ulke": "US", "yukleme_limani": False, "bosaltma_limani": True},
        {"ad": "Port of Montreal", "ulke": "CA", "yukleme_limani": False, "bosaltma_limani": True},
    ]
    ports: dict[str, Liman] = {}
    for pdef in port_defs:
        lim, p_errs = save_liman_record(db, pdef)
        _assert_ok(p_errs, f"Liman ({pdef['ad']})")
        assert lim is not None
        ports[pdef["ad"]] = lim

    # 2) Doğal Taş Cinsleri (gerçekçi özgül ağırlık ton/m³ ile)
    stone_specs = [
        ("AFYON BEYAZ MERMER", Decimal("2.72")),
        ("DENİZLİ KLASİK TRAVERTEN", Decimal("2.48")),
        ("BURDUR BEJ MERMER", Decimal("2.70")),
        ("GÜMÜŞ (SILVER) TRAVERTEN", Decimal("2.52")),
    ]
    stones: dict[str, TasCinsleri] = {}
    for ad, density in stone_specs:
        existing = db.scalar(select(TasCinsleri).where(TasCinsleri.ad == ad))
        if existing is None:
            existing = TasCinsleri(ad=ad, ozgul_agirlik=density, aktif=True)
            db.add(existing)
        else:
            existing.ozgul_agirlik = density
            existing.aktif = True
        db.flush()
        stones[ad] = existing
    safe_commit(db)

    yuzey_map = {
        y.ad: y for y in db.scalars(select(YuzeyIslemleri).where(YuzeyIslemleri.aktif.is_(True))).all()
    }

    # 3) Kademeli TCMB Döviz Kurları (son 135 takvim günü boyunca gerçekçi yükselen trend)
    # Böylece 3 ay önceki ihraç kayıtlı fatura, geçen ayki GÇB kapanışı ve bugünkü tahsilat arasında gerçek kur farkı doğar.
    start_rate_day = ref_today - timedelta(days=135)
    total_span = 135
    for offset in range(total_span + 1):
        cur_day = start_rate_day + timedelta(days=offset)
        # USD Alış: 36.8500 -> 39.1500; USD Satış: +0.0800 spread
        progress = Decimal(offset) / Decimal(total_span)
        usd_alis = (Decimal("36.8500") + (Decimal("2.3000") * progress)).quantize(
            RATE_QUANT, rounding=ROUND_HALF_UP
        )
        usd_satis = (usd_alis + Decimal("0.0800")).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        eur_alis = (Decimal("40.1500") + (Decimal("2.6500") * progress)).quantize(
            RATE_QUANT, rounding=ROUND_HALF_UP
        )
        eur_satis = (eur_alis + Decimal("0.0950")).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)

        _, r_errs = validate_and_save_doviz(
            db,
            {
                "tarih": cur_day.isoformat(),
                "usd_alis": _fmt_dec(usd_alis, 4),
                "usd_satis": _fmt_dec(usd_satis, 4),
                "eur_alis": _fmt_dec(eur_alis, 4),
                "eur_satis": _fmt_dec(eur_satis, 4),
            },
        )
        _assert_ok(r_errs, f"Döviz Kuru ({cur_day.isoformat()})")

    # 4) Cariler (Yurtdışı ABD & Kanada, Yurtiçi Müşteriler, Ocak, Fason Kesim, Nakliye/Gümrük)
    cari_defs = [
        (
            "usa_buyer",
            {
                "cari_kodu": "MUS-USA-01",
                "unvan": "ATLANTIC STONE & TILE IMPORTS LLC",
                "ulke_kodu": "US",
                "sehir": "HOUSTON, TX",
                "para_birimi": "USD",
                "vergi_no": "US-76-0849120",
                "telefon": "+1 713 555 0194",
                "eposta": "purchasing@atlanticstone.example.com",
                "aktif": "1",
            },
            ["MÜŞTERİ"],
        ),
        (
            "canada_buyer",
            {
                "cari_kodu": "MUS-CAN-01",
                "unvan": "MAPLE LEAF ARCHITECTURAL MARBLE INC.",
                "ulke_kodu": "CA",
                "sehir": "TORONTO, ON",
                "para_birimi": "USD",
                "vergi_no": "CA-891402551",
                "telefon": "+1 416 555 0148",
                "eposta": "imports@mapleleafmarble.example.ca",
                "aktif": "1",
            },
            ["MÜŞTERİ"],
        ),
        (
            "tr_ihracatci",
            {
                "cari_kodu": "MUS-TR-01",
                "unvan": "ANADOLU YAPI VE DIŞ TİCARET A.Ş.",
                "ulke_kodu": "TR",
                "sehir": "İSTANBUL",
                "vergi_dairesi": "BÜYÜK MÜKELLEFLER",
                "vergi_no": "0680541298",
                "para_birimi": "TRY",
                "telefon": "+90 212 555 44 10",
                "eposta": "ihracat@anadoluyapidisticaret.com.tr",
                "aktif": "1",
            },
            ["MÜŞTERİ"],
        ),
        (
            "tr_proje_musteri",
            {
                "cari_kodu": "MUS-TR-02",
                "unvan": "AKDENİZ LÜKS KONUT VE TURİZM İNŞAAT A.Ş.",
                "ulke_kodu": "TR",
                "sehir": "ANTALYA",
                "vergi_dairesi": "KURUMLAR VERGİ DAİRESİ",
                "vergi_no": "0190774315",
                "para_birimi": "USD",
                "telefon": "+90 242 555 80 20",
                "eposta": "satinalma@akdenizlukskonut.com.tr",
                "aktif": "1",
            },
            ["MÜŞTERİ"],
        ),
        (
            "ocak_tedarikci",
            {
                "cari_kodu": "TED-OCK-01",
                "unvan": "TOROS DOĞALTAŞ MADENCİLİK VE OCAK İŞLETMELERİ A.Ş.",
                "ulke_kodu": "TR",
                "sehir": "BURDUR",
                "vergi_dairesi": "BURDUR VERGİ DAİRESİ",
                "vergi_no": "8590412367",
                "para_birimi": "TRY",
                "telefon": "+90 248 555 12 90",
                "eposta": "satis@torosdogaltas.com.tr",
                "aktif": "1",
            },
            ["ÜRETİCİ", "TEDARİKÇİ"],
        ),
        (
            "fason_fabrika",
            {
                "cari_kodu": "TED-FSN-01",
                "unvan": "İSCEHİSAR HASSAS KATRAK VE FASON KESİM SAN. LTD. ŞTİ.",
                "ulke_kodu": "TR",
                "sehir": "AFYONKARAHİSAR",
                "vergi_dairesi": "KOCATEPE VERGİ DAİRESİ",
                "vergi_no": "4810629540",
                "para_birimi": "TRY",
                "telefon": "+90 272 555 66 30",
                "eposta": "operasyon@iscehisarkatrak.com.tr",
                "aktif": "1",
            },
            ["TEDARİKÇİ"],
        ),
        (
            "nakliye_gumruk",
            {
                "cari_kodu": "TED-LOJ-01",
                "unvan": "EGE LİMAN GÜMRÜKLEME VE KONTEYNER LOJİSTİK A.Ş.",
                "ulke_kodu": "TR",
                "sehir": "İZMİR",
                "vergi_dairesi": "KORDON VERGİ DAİRESİ",
                "vergi_no": "3250998412",
                "para_birimi": "TRY",
                "telefon": "+90 232 555 91 00",
                "eposta": "gumruk@egelimanlojistik.com.tr",
                "aktif": "1",
            },
            ["TEDARİKÇİ"],
        ),
    ]
    cariler: dict[str, Cariler] = {}
    for key, cform, croles in cari_defs:
        c_obj, c_errs = validate_and_save_cari(db, cform, roles=croles, firma_id=firma_ana.id)
        _assert_ok(c_errs, f"Cari ({cform['cari_kodu']})")
        assert c_obj is not None
        cariler[key] = c_obj

    # CRM Yetkili Kişiler, Görüşme Temasları ve Numune Gönderimi
    db.add_all(
        [
            CariKisiler(
                firma_id=firma_ana.id,
                cari_id=cariler["usa_buyer"].id,
                ad_soyad="MICHAEL REYNOLDS",
                unvan="VP OF STONE PROCUREMENT",
                telefon="+1 713 555 0199",
                eposta="m.reynolds@atlanticstone.example.com",
                notlar="Houston depo sevkiyatlarında 2 cm Honlu Traverten tercih ediyor.",
            ),
            CariKisiler(
                firma_id=firma_ana.id,
                cari_id=cariler["canada_buyer"].id,
                ad_soyad="SOPHIE TREMBLAY",
                unvan="IMPORT DIRECTOR",
                telefon="+1 416 555 0155",
                eposta="stremblay@mapleleafmarble.example.ca",
                notlar="Toronto showroom konsinye plaka ve ebatlı anlaşması sorumlusu.",
            ),
            CariTemaslar(
                firma_id=firma_ana.id,
                cari_id=cariler["usa_buyer"].id,
                tarih=ref_today - timedelta(days=20),
                kanal="TOPLANTI",
                ozet="2027 Q1 Houston otel projesi için 2 konteyner Denizli Traverten ve Burdur Bej plaka fiyat mutabakatı sağlandı.",
                olusturan_id=admin_id,
            ),
            CariTemaslar(
                firma_id=firma_ana.id,
                cari_id=cariler["canada_buyer"].id,
                tarih=ref_today - timedelta(days=9),
                kanal="EPOSTA",
                ozet="Toronto konsinye ebatlı kasalarının ilk parti showroom satış raporu (50 m²) alındı.",
                olusturan_id=admin_id,
            ),
        ]
    )
    numune = NumuneGonderimleri(
        firma_id=firma_ana.id,
        cari_id=cariler["usa_buyer"].id,
        tas_cinsi="DENİZLİ KLASİK TRAVERTEN",
        yuzey_islemi="HONLU",
        ebat_adet="30x30x2 cm (4 Adet Kutu)",
        gonderim_tarihi=ref_today - timedelta(days=25),
        kargo_firmasi="DHL EXPRESS",
        takip_no="DHL-9948210574",
        durum="ONAYLANDI",
        aciklama="Houston proje mimarı damar ve ton seçimini onayladı.",
        olusturan_id=admin_id,
    )
    numune.kalemler.append(
        NumuneKalemleri(
            firma_id=firma_ana.id,
            tas_cinsi="DENİZLİ KLASİK TRAVERTEN",
            yuzey_islemi="HONLU",
            ebat_adet="30x30x2 cm (2 Adet)",
            aciklama="Vein-cut dolgusuz honlu numune",
        )
    )
    numune.kalemler.append(
        NumuneKalemleri(
            firma_id=firma_ana.id,
            tas_cinsi="BURDUR BEJ MERMER",
            yuzey_islemi="CİLALI",
            ebat_adet="30x30x2 cm (2 Adet)",
            aciklama="1. Kalite ekstra seleksiyon cilalı numune",
        )
    )
    db.add(numune)
    safe_commit(db)

    # 5) Depolar (Ana Firma + İkinci Test Firması)
    depo_defs = [
        (
            "merkez",
            {
                "depo_kodu": "DEP-MRK-01",
                "depo_adi": "İSCEHİSAR MERKEZ FABRİKA & PLAKA SAHASI",
                "depo_tipi": "Merkez Depo",
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "ocak",
            {
                "depo_kodu": "DEP-OCK-01",
                "depo_adi": "BURDUR / AFYON HAM BLOK STOK SAHASI",
                "depo_tipi": "Ocak Sahası",
                "cari_id": str(cariler["ocak_tedarikci"].id),
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "fason",
            {
                "depo_kodu": "DEP-FSN-01",
                "depo_adi": "İSCEHİSAR FASON KESİM ATÖLYESİ SAHASI",
                "depo_tipi": "Fason Atölye",
                "cari_id": str(cariler["fason_fabrika"].id),
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "liman",
            {
                "depo_kodu": "DEP-LMN-01",
                "depo_adi": "ALİAĞA NEMPORT LİMAN GEÇİCİ SAHASI",
                "depo_tipi": "Liman/Serbest Bölge",
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "firma2_merkez",
            {
                "depo_kodu": "EGE-DEP-01",
                "depo_adi": "EGE HONAZ MERKEZ TRAVERTEN SAHASI",
                "depo_tipi": "Merkez Depo",
                "aktif": "1",
            },
            firma_iki.id,
        ),
    ]
    depolar: dict[str, Depolar] = {}
    for key, dform, fid in depo_defs:
        d_obj, d_errs = validate_and_save_depo(db, dform, firma_id=fid)
        _assert_ok(d_errs, f"Depo ({dform['depo_kodu']})")
        assert d_obj is not None
        depolar[key] = d_obj

    # 6) Kasa ve Banka Hesapları (Sistem Sağlığı bakiye=hareket mutabakatı için 0,00 açılıp hareketle fonlanır)
    kb_defs = [
        (
            "tl_kasa",
            {
                "hesap_kodu": "KSA-TRY-01",
                "hesap_adi": "MERKEZ TL NAKİT KASA",
                "hesap_tipi": "Kasa",
                "para_birimi": "TRY",
                "guncel_bakiye": "0,00",
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "usd_kasa",
            {
                "hesap_kodu": "KSA-USD-01",
                "hesap_adi": "İHRACAT USD DÖVİZ KASASI",
                "hesap_tipi": "Kasa",
                "para_birimi": "USD",
                "guncel_bakiye": "0,00",
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "eur_banka",
            {
                "hesap_kodu": "BNK-EUR-01",
                "hesap_adi": "GARANTİ BBVA EUR İHRACAT HESABI",
                "hesap_tipi": "Banka",
                "para_birimi": "EUR",
                "guncel_bakiye": "0,00",
                "kmh_limiti": "0,00",
                "banka_adi": "TÜRKİYE GARANTİ BANKASI A.Ş.",
                "sube_adi": "AFYONKARAHİSAR TİCARİ ŞUBE",
                "sube_kodu": "452",
                "hesap_no": "6298410",
                "iban": "TR440006200045200006298410",
                "swift_kodu": "TGBATRISXXX",
                "hesap_sahibi": "BMR DOĞAL TAŞ VE MERMER SAN. TİC. A.Ş.",
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "tl_kmh_banka",
            {
                "hesap_kodu": "BNK-TRY-01",
                "hesap_adi": "İŞ BANKASI TL TİCARİ HESAP (KMH LİMİTLİ)",
                "hesap_tipi": "Banka",
                "para_birimi": "TRY",
                "guncel_bakiye": "0,00",
                "kmh_limiti": "500000,00",
                "banka_adi": "TÜRKİYE İŞ BANKASI A.Ş.",
                "sube_adi": "İSCEHİSAR ŞUBESİ",
                "sube_kodu": "4118",
                "hesap_no": "0884129",
                "iban": "TR720006400000141180884129",
                "swift_kodu": "ISBKTRISXXX",
                "hesap_sahibi": "BMR DOĞAL TAŞ VE MERMER SAN. TİC. A.Ş.",
                "cek_kullanimi_var": "1",
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "usd_banka",
            {
                "hesap_kodu": "BNK-USD-01",
                "hesap_adi": "ZİRAAT BANKASI USD DIŞ TİCARET HESABI",
                "hesap_tipi": "Banka",
                "para_birimi": "USD",
                "guncel_bakiye": "0,00",
                "kmh_limiti": "0,00",
                "banka_adi": "T.C. ZİRAAT BANKASI A.Ş.",
                "sube_adi": "AFYONKARAHİSAR KURUMSAL ŞUBE",
                "sube_kodu": "1940",
                "hesap_no": "50019842",
                "iban": "TR190001001940500198425002",
                "swift_kodu": "TCZBTR2AXXX",
                "hesap_sahibi": "BMR DOĞAL TAŞ VE MERMER SAN. TİC. A.Ş.",
                "aktif": "1",
            },
            firma_ana.id,
        ),
        (
            "firma2_banka",
            {
                "hesap_kodu": "EGE-BNK-USD",
                "hesap_adi": "VAKIFBANK DENİZLİ USD İHRACAT HESABI",
                "hesap_tipi": "Banka",
                "para_birimi": "USD",
                "guncel_bakiye": "0,00",
                "kmh_limiti": "0,00",
                "banka_adi": "TÜRKİYE VAKIFLAR BANKASI T.A.O.",
                "sube_adi": "DENİZLİ TİCARİ ŞUBE",
                "iban": "TR550001500158048019283746",
                "swift_kodu": "TVBATR2AXXX",
                "hesap_sahibi": "EGE TRAVERTEN MADENCİLİK DIŞ TİC. LTD. ŞTİ.",
                "aktif": "1",
            },
            firma_iki.id,
        ),
    ]
    kasalar: dict[str, KasaBanka] = {}
    for key, kform, fid in kb_defs:
        kb_obj, k_errs = validate_and_save_kasabanka(db, kform, firma_id=fid)
        _assert_ok(k_errs, f"Kasa/Banka ({kform['hesap_kodu']})")
        assert kb_obj is not None
        kasalar[key] = kb_obj

    # Başlangıç işletme sermayesi girişlerini Nakit Plan -> Gerçekleştir servisiyle işle
    # (Böylece hem KasaBankaHareketleri oluşur hem Sistem Sağlığı 'fark = 0,00' olur!)
    opening_funds = [
        (kasalar["tl_kasa"], "185000,00", "DÖNEM BAŞI MERKEZ TL KASA NAKİT SERMAYE GİRİŞİ"),
        (kasalar["usd_kasa"], "12000,00", "DÖNEM BAŞI İHRACAT USD KASA NAKİT FONLAMASI"),
        (kasalar["eur_banka"], "28500,00", "GARANTİ BBVA EUR İHRACAT HESABI AÇILIŞ BAKİYESİ"),
        (kasalar["tl_kmh_banka"], "250000,00", "İŞ BANKASI TL TİCARİ HESAP AÇILIŞ MEVDUATI"),
        (kasalar["usd_banka"], "45000,00", "ZİRAAT BANKASI USD HESABI İHRACAT AÇILIŞ FONU"),
        (kasalar["firma2_banka"], "30000,00", "EGE TRAVERTEN DÖNEM BAŞI BANKA MEVDUATI"),
    ]
    opening_date = (ref_today - timedelta(days=90)).isoformat()
    for kb_acc, amt_str, desc_txt in opening_funds:
        np_item, np_errs = save_nakit_plan_kalemi(
            db,
            {
                "tarih": opening_date,
                "yon": "GIRIS",
                "aciklama": desc_txt,
                "tutar": amt_str,
                "para_birimi": kb_acc.para_birimi,
            },
            firma_id=kb_acc.firma_id,
        )
        _assert_ok(np_errs, f"Açılış Nakit Planı ({kb_acc.hesap_kodu})")
        assert np_item is not None
        ok_np, g_errs = gerceklestir_nakit_plan_kalemi(
            db,
            np_item,
            {
                "kasa_banka_id": str(kb_acc.id),
                "tarih": opening_date,
                "aciklama": desc_txt,
            },
            user_id=admin_id,
        )
        if not ok_np:
            _assert_ok(g_errs, f"Açılış Gerçekleştirme ({kb_acc.hesap_kodu})")

    # 7) Örnek Banka Kredisi (Sabit Giderler 'KREDI' tanımı + Gerçekleşen Taksit + Bekleyen Gelecek Taksit)
    kredi_gider, sg_errs = save_sabit_gider(
        db,
        {
            "ad": "ZİRAAT BANKASI TİCARİ İŞLETME & MAKİNE KREDİSİ (24 AY - KRD-2026-4410)",
            "kategori": "KREDI",
            "tutar": "95000,00",
            "para_birimi": "TRY",
            "odeme_gunu": "15",
            "aktif": "1",
            "aciklama": "Katrak revizyonu ve işletme sermayesi banka kredisi aylık anapara + faiz taksiti",
        },
        firma_id=firma_ana.id,
    )
    _assert_ok(sg_errs, "Banka Kredisi Sabit Gider Tanımı")

    # Ek bir sabit gider (Fabrika Elektrik & OSB Enerji)
    _, sg2_errs = save_sabit_gider(
        db,
        {
            "ad": "İSCEHİSAR OSB FABRİKA ENERJİ & ELEKTRİK ABONELİĞİ",
            "kategori": "ENERJI",
            "tutar": "68000,00",
            "para_birimi": "TRY",
            "odeme_gunu": "20",
            "kdv_orani": "20,00",
            "aktif": "1",
            "aciklama": "Katrak ve cila hattı aylık ortalama elektrik tüketimi",
        },
        firma_id=firma_ana.id,
    )
    _assert_ok(sg2_errs, "Fabrika Enerji Sabit Gideri")

    # Banka kredisinin bu ayki gerçekleşmiş taksit ödemesi (KMH'li TL Banka hesabından çıkış)
    paid_loan_date = (ref_today - timedelta(days=8)).isoformat()
    np_kredi_paid, np_k_errs = save_nakit_plan_kalemi(
        db,
        {
            "tarih": paid_loan_date,
            "yon": "CIKIS",
            "aciklama": "ZİRAAT BANKASI TİCARİ İŞLETME KREDİSİ 4. TAKSİT ÖDEMESİ (ANAPARA + FAİZ)",
            "tutar": "95000,00",
            "para_birimi": "TRY",
        },
        firma_id=firma_ana.id,
    )
    _assert_ok(np_k_errs, "Banka Kredisi Ödenen Taksit Planı")
    assert np_kredi_paid is not None
    ok_loan, loan_errs = gerceklestir_nakit_plan_kalemi(
        db,
        np_kredi_paid,
        {
            "kasa_banka_id": str(kasalar["tl_kmh_banka"].id),
            "tarih": paid_loan_date,
            "aciklama": "ZİRAAT BANKASI İŞLETME KREDİSİ 4. TAKSİT ÖDEMESİ (KRD-2026-4410)",
        },
        user_id=admin_id,
    )
    if not ok_loan:
        _assert_ok(loan_errs, "Banka Kredisi Taksit Ödemesi")

    # Gelecek ay bekleyen kredi taksit planı (Nakit Akışı projeksiyonunda görünsün)
    _, np_next_errs = save_nakit_plan_kalemi(
        db,
        {
            "tarih": (ref_today + timedelta(days=22)).isoformat(),
            "yon": "CIKIS",
            "aciklama": "ZİRAAT BANKASI TİCARİ İŞLETME KREDİSİ 5. TAKSİT ÖDEMESİ (KRD-2026-4410)",
            "tutar": "95000,00",
            "para_birimi": "TRY",
        },
        firma_id=firma_ana.id,
    )
    _assert_ok(np_next_errs, "Banka Kredisi Gelecek Taksit Planı")

    return {
        "ports": ports,
        "stones": stones,
        "yuzeyler": yuzey_map,
        "cariler": cariler,
        "depolar": depolar,
        "kasalar": kasalar,
        "kredi_gider": kredi_gider,
    }


# ============================================================================
# ADIM 3.2: STOK (BLOK, PLAKA, BUNDLE, EBATLI) & ÜRETİM / KESİM / FİRE
# ============================================================================


def seed_stock_and_production(
    db: Session,
    *,
    firma_ana: Firmalar,
    firma_iki: Firmalar,
    master: dict[str, Any],
    depo_user_id: int,
    ref_today: date,
) -> dict[str, Any]:
    """Ham blok girişlerini, kendi tesis & fason kesim emirlerini (fire/verim ile), tekil plaka/bundle ve ebatlı üretimi kurar."""
    stones = master["stones"]
    yuzeyler = master["yuzeyler"]
    depolar = master["depolar"]
    cariler = master["cariler"]

    # Fatura durumunu "FATURASIZ - MAL GELDİ, FATURA BEKLENİYOR" seçiyoruz ki tedarikçi faturalarını
    # Gelen Faturalar modülü üzerinden resmî KDV/Tevkifat ile onayladığımızda mükerrer cari alacak oluşmasın,
    # ancak tüm blokların ALIS maliyet kalemi (StokMaliyetKalemleri) tam olarak işlensin.
    fatura_bekleyen = "FATURASIZ - MAL GELDİ, FATURA BEKLENİYOR"

    # 1) 4 farklı mermer/traverten ham blok (Ana Firma) + 1 blok (İkinci Test Firması)
    blok_specs = [
        (
            "blok_traverten_kesim",
            {
                "kategori": "BLOK",
                "depo_id": str(depolar["merkez"].id),
                "uretici_id": str(cariler["ocak_tedarikci"].id),
                "tas_cinsi_id": str(stones["DENİZLİ KLASİK TRAVERTEN"].id),
                "blok_no": "BLK-TRV-201",
                "mense": "DENİZLİ / KAKLIK",
                "seleksiyon": "1. KALİTE VEIN-CUT",
                "gtip_kodu": "2515.11",
                "boy_cm": "290",
                "yukseklik_cm": "175",
                "genislik_cm": "160",
                "birim_agirlik": "2,48",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "8500,00",
                "para_birimi": "TRY",
                "fatura_durumu": fatura_bekleyen,
                "giris_tarihi": (ref_today - timedelta(days=55)).isoformat(),
                "notlar": "Kendi katrak tesisimizde 2 cm Honlu plaka kesimine ayrılan blok",
            },
            firma_ana.id,
        ),
        (
            "blok_bej_fason",
            {
                "kategori": "BLOK",
                "depo_id": str(depolar["fason"].id),
                "uretici_id": str(cariler["ocak_tedarikci"].id),
                "tas_cinsi_id": str(stones["BURDUR BEJ MERMER"].id),
                "blok_no": "BLK-BRJ-202",
                "mense": "BURDUR / KARAMANLI",
                "seleksiyon": "EKSTRA AÇIK BEJ",
                "gtip_kodu": "2515.11",
                "boy_cm": "310",
                "yukseklik_cm": "185",
                "genislik_cm": "170",
                "birim_agirlik": "2,70",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "11200,00",
                "para_birimi": "TRY",
                "fatura_durumu": fatura_bekleyen,
                "giris_tarihi": (ref_today - timedelta(days=48)).isoformat(),
                "notlar": "Fason kesim fabrikasında 2 cm Cilalı ihracat plakası kesilecek blok",
            },
            firma_ana.id,
        ),
        (
            "blok_afyon_aktif_kesimde",
            {
                "kategori": "BLOK",
                "depo_id": str(depolar["merkez"].id),
                "uretici_id": str(cariler["ocak_tedarikci"].id),
                "tas_cinsi_id": str(stones["AFYON BEYAZ MERMER"].id),
                "blok_no": "BLK-AFY-203",
                "mense": "AFYON / İSCEHİSAR",
                "seleksiyon": "1. KALİTE ŞEKER BEYAZ",
                "gtip_kodu": "2515.11",
                "boy_cm": "295",
                "yukseklik_cm": "170",
                "genislik_cm": "155",
                "birim_agirlik": "2,72",
                "fiyatlandirma_birimi": "M3",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "34500,00",
                "para_birimi": "TRY",
                "fatura_durumu": fatura_bekleyen,
                "giris_tarihi": (ref_today - timedelta(days=12)).isoformat(),
                "notlar": "Şu an katrakta aktif kesimde olan Afyon Beyaz bloğu",
            },
            firma_ana.id,
        ),
        (
            "blok_silver_stokta",
            {
                "kategori": "BLOK",
                "depo_id": str(depolar["ocak"].id),
                "uretici_id": str(cariler["ocak_tedarikci"].id),
                "tas_cinsi_id": str(stones["GÜMÜŞ (SILVER) TRAVERTEN"].id),
                "blok_no": "BLK-SLV-204",
                "mense": "AFYON / EMİRDAĞ",
                "seleksiyon": "SILVER PREMIUM",
                "gtip_kodu": "2515.11",
                "boy_cm": "285",
                "yukseklik_cm": "168",
                "genislik_cm": "152",
                "birim_agirlik": "2,52",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "9800,00",
                "para_birimi": "TRY",
                "fatura_durumu": fatura_bekleyen,
                "giris_tarihi": (ref_today - timedelta(days=10)).isoformat(),
                "notlar": "Ocak sahasında doğrudan blok ihracatı veya özel sipariş için bekleyen stok",
            },
            firma_ana.id,
        ),
        (
            "firma2_blok",
            {
                "kategori": "BLOK",
                "depo_id": str(depolar["firma2_merkez"].id),
                "uretici_id": str(cariler["ocak_tedarikci"].id),
                "tas_cinsi_id": str(stones["DENİZLİ KLASİK TRAVERTEN"].id),
                "blok_no": "EGE-BLK-901",
                "mense": "DENİZLİ / HONAZ",
                "seleksiyon": "TİCARİ",
                "gtip_kodu": "2515.11",
                "boy_cm": "280",
                "yukseklik_cm": "165",
                "genislik_cm": "150",
                "birim_agirlik": "2,48",
                "fiyatlandirma_birimi": "TON",
                "alis_tipi": "YURT İÇİ (KDV'Lİ)",
                "alis_fiyati": "7900,00",
                "para_birimi": "TRY",
                "fatura_durumu": fatura_bekleyen,
                "giris_tarihi": (ref_today - timedelta(days=15)).isoformat(),
                "notlar": "İkinci test firmasına (FRM-002) izole blok kaydı",
            },
            firma_iki.id,
        ),
    ]

    blocks: dict[str, StokLotlari] = {}
    for key, bform, fid in blok_specs:
        created, b_errs = create_structured_stock_entry(db, bform, firma_id=fid)
        _assert_ok(b_errs, f"Blok Girişi ({bform['blok_no']})")
        assert len(created) == 1
        blocks[key] = created[0]

    # Blok #1 üzerine Ocak -> Fabrika Nakliye ek maliyeti (Landed Cost) ekle
    _, cost_errs = add_stok_maliyet_kalemi(
        db,
        blocks["blok_traverten_kesim"],
        {
            "maliyet_turu": "NAKLIYE",
            "aciklama": "DENİZLİ OCAK -> İSCEHİSAR FABRİKA LOWBED BLOK NAKLİYESİ",
            "belge_no": "IRS-NAK-2026-88",
            "islem_tarihi": (ref_today - timedelta(days=54)).isoformat(),
            "tutar": "18500,00",
            "para_birimi": "TRY",
            "kdv_orani": "20,00",
            "kdv_dahil": "0",
        },
        user_id=depo_user_id,
    )
    _assert_ok(cost_errs, "Blok Nakliye Landed Cost")

    # 2) KESİM EMRİ #1: Kendi Tesisimizde Blok -> Honlu Tekil Plaka Üretimi (TAMAMLANDI + Fire Hesabı)
    emir1, e1_errs = create_cutting_order(
        db,
        {
            "kaynak_blok_id": str(blocks["blok_traverten_kesim"].id),
            "uretim_tipi": "KENDI_TESIS",
            "hedef_depo_id": str(depolar["merkez"].id),
            "hedef_kalinlik_cm": "2,00",
            "hedef_yuzey": "HONLU",
            "baslangic_tarihi": (ref_today - timedelta(days=50)).isoformat(),
            "baslangic_plaka_no": "1",
            "haric_plaka_nolari": "6, 15",
            "aciklama": "ABD Houston siparişi ve iç piyasa için 2 cm Honlu Traverten kesimi",
        },
        firma_id=firma_ana.id,
        user_id=depo_user_id,
    )
    _assert_ok(e1_errs, "Kesim Emri #1 Açılış")
    assert emir1 is not None

    emir1, traverten_slabs, c1_errs = complete_cutting_order(
        db,
        emir1,
        {
            "tamamlanma_tarihi": (ref_today - timedelta(days=46)).isoformat(),
            "baslangic_plaka_no": "1",
            "haric_plaka_nolari": "6, 15",
            "tamamlama_notu": "2 plaka doğal kılcal damar boşluğu nedeniyle fireye ayrıldı.",
        },
        slab_groups=[
            {"boy_cm": "285", "yukseklik_cm": "170", "kalinlik_cm": "2,00", "adet": "16"},
            {"boy_cm": "285", "yukseklik_cm": "166", "kalinlik_cm": "2,00", "adet": "12"},
        ],
        user_id=depo_user_id,
    )
    _assert_ok(c1_errs, "Kesim Emri #1 Tamamlama")
    assert emir1 is not None and len(traverten_slabs) == 28

    # 3) KESİM EMRİ #2: Fason Kesim Fabrikasında Blok -> Cilalı Tekil Plaka Üretimi (TAMAMLANDI + Fire & Maliyet Dağıtımı)
    emir2, e2_errs = create_cutting_order(
        db,
        {
            "kaynak_blok_id": str(blocks["blok_bej_fason"].id),
            "uretim_tipi": "FASON",
            "fason_cari_id": str(cariler["fason_fabrika"].id),
            "hedef_depo_id": str(depolar["merkez"].id),
            "hedef_kalinlik_cm": "2,00",
            "hedef_yuzey": "CİLALI",
            "baslangic_tarihi": (ref_today - timedelta(days=44)).isoformat(),
            "baslangic_plaka_no": "1",
            "haric_plaka_nolari": "11",
            "aciklama": "Fason epoksi + file + 2 cm tam cila kesim emri",
        },
        firma_id=firma_ana.id,
        user_id=depo_user_id,
    )
    _assert_ok(e2_errs, "Kesim Emri #2 Açılış")
    assert emir2 is not None

    # Not: Fason faturasını Gelen Faturalar üzerinden 5/10 tevkifatlı olarak resmî onaylayacağımız için
    # burada fason_tutar=0 bırakıyoruz veya cari mükerrerliği önlüyoruz; ek fason işçilik maliyetini
    # doğrudan plakalara yansıtmak için fason_cari_id olmadan saf üretim maliyeti veya Gelen Fatura kullanıyoruz.
    emir2, bej_slabs, c2_errs = complete_cutting_order(
        db,
        emir2,
        {
            "tamamlanma_tarihi": (ref_today - timedelta(days=39)).isoformat(),
            "baslangic_plaka_no": "1",
            "haric_plaka_nolari": "11",
            "tamamlama_notu": "Epoksi-fileli 1. sınıf cila kalitesinde merkez sahaya teslim alındı.",
        },
        slab_groups=[
            {"boy_cm": "305", "yukseklik_cm": "180", "kalinlik_cm": "2,00", "adet": "24"},
        ],
        user_id=depo_user_id,
    )
    _assert_ok(c2_errs, "Kesim Emri #2 Tamamlama")
    assert emir2 is not None and len(bej_slabs) == 24

    # 4) KESİM EMRİ #3: Şu an aktif "KESİMDE" olan blok emri (Launchpad ve Üretim KPI'ında aktif görünmesi için)
    emir3, e3_errs = create_cutting_order(
        db,
        {
            "kaynak_blok_id": str(blocks["blok_afyon_aktif_kesimde"].id),
            "uretim_tipi": "FASON",
            "fason_cari_id": str(cariler["fason_fabrika"].id),
            "hedef_depo_id": str(depolar["merkez"].id),
            "hedef_kalinlik_cm": "3,00",
            "hedef_yuzey": "CİLALI",
            "baslangic_tarihi": (ref_today - timedelta(days=3)).isoformat(),
            "baslangic_plaka_no": "1",
            "aciklama": "Mutfak tezgahı ihracat siparişi için 3 cm Afyon Beyaz kesimi devam ediyor",
        },
        firma_id=firma_ana.id,
        user_id=depo_user_id,
    )
    _assert_ok(e3_errs, "Kesim Emri #3 (Kesimde)")
    assert emir3 is not None

    # Sahadaki serbest tekil plakalara saha Bundle (Demet) numaraları da ata (sipariş rezervasyonu da ayrıca atayacak)
    traverten_slab_ids = [int(s["id"]) for s in traverten_slabs]
    bej_slab_ids = [int(s["id"]) for s in bej_slabs]
    for idx, lid in enumerate(traverten_slab_ids):
        lot_obj = db.get(StokLotlari, lid)
        if lot_obj is not None:
            lot_obj.bundle_no = f"BND-TRV-{(idx // 7) + 1:02d}"
            lot_obj.gtip_kodu = "6802.21"
    for idx, lid in enumerate(bej_slab_ids):
        lot_obj = db.get(StokLotlari, lid)
        if lot_obj is not None:
            lot_obj.bundle_no = f"BND-BEJ-{(idx // 8) + 1:02d}"
            lot_obj.gtip_kodu = "6802.91"
    safe_commit(db)

    # 5) Ebatlı (Cut-to-Size) Kasa Üretim Girişleri (ÜRETİM kaynaklı)
    ebatli_defs = [
        (
            "cts_kanada_konsinye",
            {
                "kategori": "EBATLI",
                "kaynak": "ÜRETİM",
                "depo_id": str(depolar["merkez"].id),
                "tas_cinsi_id": str(stones["DENİZLİ KLASİK TRAVERTEN"].id),
                "yuzey_islemi_id": str(yuzeyler["HONLU"].id),
                "kasa_no": "KSA-EXP-101",
                "mense": "DENİZLİ",
                "seleksiyon": "1. KALİTE",
                "gtip_kodu": "6802.21",
                "birim_agirlik": "2,48",
                "alis_tipi": "İSTİSNA / MUAF",
                "alis_fiyati": "26,50",
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "giris_tarihi": (ref_today - timedelta(days=35)).isoformat(),
                "notlar": "Kanada Toronto konsinye sevkiyatı için 60x60x2 cm ISPM-15 ahşap kasalı üretim",
            },
            [{"boy_cm": "60", "yukseklik_cm": "60", "kalinlik_cm": "2,00", "kasa_adedi": "12", "kasa_ici_adet": "28"}],
        ),
        (
            "cts_ihrac_kayitli_1_kapali",
            {
                "kategori": "EBATLI",
                "kaynak": "ÜRETİM",
                "depo_id": str(depolar["merkez"].id),
                "tas_cinsi_id": str(stones["BURDUR BEJ MERMER"].id),
                "yuzey_islemi_id": str(yuzeyler["CİLALI"].id),
                "kasa_no": "KSA-IK-201",
                "mense": "BURDUR",
                "seleksiyon": "1. KALİTE",
                "gtip_kodu": "6802.91",
                "birim_agirlik": "2,70",
                "alis_tipi": "İSTİSNA / MUAF",
                "alis_fiyati": "29,00",
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "giris_tarihi": (ref_today - timedelta(days=52)).isoformat(),
                "notlar": "İhraç kayıtlı satış #1 (GÇB kapandı) için ebatlı mermer kasaları",
            },
            [{"boy_cm": "60", "yukseklik_cm": "60", "kalinlik_cm": "2,00", "kasa_adedi": "15", "kasa_ici_adet": "28"}],
        ),
        (
            "cts_ihrac_kayitli_2_kritik15",
            {
                "kategori": "EBATLI",
                "kaynak": "ÜRETİM",
                "depo_id": str(depolar["merkez"].id),
                "tas_cinsi_id": str(stones["DENİZLİ KLASİK TRAVERTEN"].id),
                "yuzey_islemi_id": str(yuzeyler["HONLU"].id),
                "kasa_no": "KSA-IK-202",
                "mense": "DENİZLİ",
                "seleksiyon": "1. KALİTE",
                "gtip_kodu": "6802.21",
                "birim_agirlik": "2,48",
                "alis_tipi": "İSTİSNA / MUAF",
                "alis_fiyati": "25,00",
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "giris_tarihi": (_three_months_ago_date(ref_today, 14)).isoformat(),
                "notlar": "İhraç kayıtlı satış #2 (<=15 gün kritik uyarı) için ebatlı traverten kasaları",
            },
            [{"boy_cm": "30", "yukseklik_cm": "60", "kalinlik_cm": "2,00", "kasa_adedi": "16", "kasa_ici_adet": "50"}],
        ),
        (
            "cts_ihrac_kayitli_3_eksure",
            {
                "kategori": "EBATLI",
                "kaynak": "ÜRETİM",
                "depo_id": str(depolar["merkez"].id),
                "tas_cinsi_id": str(stones["AFYON BEYAZ MERMER"].id),
                "yuzey_islemi_id": str(yuzeyler["CİLALI"].id),
                "kasa_no": "KSA-IK-203",
                "mense": "AFYON",
                "seleksiyon": "EKSTRA BEYAZ",
                "gtip_kodu": "6802.91",
                "birim_agirlik": "2,72",
                "alis_tipi": "İSTİSNA / MUAF",
                "alis_fiyati": "42,00",
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "giris_tarihi": (_two_months_ago_date(ref_today, 8)).isoformat(),
                "notlar": "İhraç kayıtlı satış #3 (+90 gün ek süreli) ebatlı Afyon Beyaz kasaları",
            },
            [{"boy_cm": "60", "yukseklik_cm": "120", "kalinlik_cm": "2,00", "kasa_adedi": "10", "kasa_ici_adet": "18"}],
        ),
        (
            "cts_yurtici_tl",
            {
                "kategori": "EBATLI",
                "kaynak": "ÜRETİM",
                "depo_id": str(depolar["merkez"].id),
                "tas_cinsi_id": str(stones["BURDUR BEJ MERMER"].id),
                "yuzey_islemi_id": str(yuzeyler["CİLALI"].id),
                "kasa_no": "KSA-TR-301",
                "mense": "BURDUR",
                "seleksiyon": "1. KALİTE",
                "gtip_kodu": "6802.91",
                "birim_agirlik": "2,70",
                "alis_tipi": "İSTİSNA / MUAF",
                "alis_fiyati": "950,00",
                "para_birimi": "TRY",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "giris_tarihi": (ref_today - timedelta(days=20)).isoformat(),
                "notlar": "Yurtiçi TL KDV'li otel projesi sevkiyatı kasaları",
            },
            [{"boy_cm": "60", "yukseklik_cm": "60", "kalinlik_cm": "2,00", "kasa_adedi": "10", "kasa_ici_adet": "28"}],
        ),
        (
            "cts_stokta_hazir",
            {
                "kategori": "EBATLI",
                "kaynak": "ÜRETİM",
                "depo_id": str(depolar["merkez"].id),
                "tas_cinsi_id": str(stones["GÜMÜŞ (SILVER) TRAVERTEN"].id),
                "yuzey_islemi_id": str(yuzeyler["FIRÇALI"].id),
                "kasa_no": "KSA-STK-401",
                "mense": "AFYON",
                "seleksiyon": "1. KALİTE FRENCH PATTERN",
                "gtip_kodu": "6802.21",
                "birim_agirlik": "2,52",
                "alis_tipi": "İSTİSNA / MUAF",
                "alis_fiyati": "31,00",
                "para_birimi": "USD",
                "fatura_durumu": "FATURALI - FATURA VE MAL BİRLİKTE",
                "giris_tarihi": (ref_today - timedelta(days=5)).isoformat(),
                "notlar": "Depoda satışa hazır French Pattern fırçalı traverten sandıkları",
            },
            [{"boy_cm": "40", "yukseklik_cm": "60", "kalinlik_cm": "3,00", "kasa_adedi": "14", "kasa_ici_adet": "20"}],
        ),
    ]

    ebatli_lots: dict[str, StokLotlari] = {}
    for key, eform, egroups in ebatli_defs:
        created, e_errs = create_structured_stock_entry(
            db, eform, groups=egroups, firma_id=firma_ana.id
        )
        _assert_ok(e_errs, f"Ebatlı Girişi ({eform['kasa_no']})")
        assert len(created) == 1
        ebatli_lots[key] = created[0]

    return {
        "blocks": blocks,
        "traverten_slab_ids": traverten_slab_ids,
        "bej_slab_ids": bej_slab_ids,
        "ebatli_lots": ebatli_lots,
        "emirler": [emir1, emir2, emir3],
    }


# ============================================================================
# ADIM 3.3 & 3.4: SİPARİŞ, PROFORMA, SEVKİYAT, FATURALAR, KONSİNYE, GÇB & KDV
# ============================================================================


def _build_invoice_lines_from_lots(
    db: Session,
    lot_ids: list[int],
    birim_fiyat_str: str,
    *,
    attach_lot_id: bool = False,
) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for lid in lot_ids:
        lot = db.get(StokLotlari, lid)
        assert lot is not None
        bnd = f" [{lot.bundle_no}]" if lot.bundle_no else ""
        yuzey = f" ({lot.yuzey_islemi})" if lot.yuzey_islemi else ""
        lines.append(
            {
                "stok_lot_id": str(lot.id) if attach_lot_id else "",
                "stok_kodu": lot.display_code,
                "aciklama": f"{lot.kategori} - {lot.cinsi}{yuzey}{bnd}",
                "miktar": _fmt_dec(Decimal(lot.mevcut_miktar or Decimal("0.000")), 3),
                "birim": "M2",
                "birim_fiyat": birim_fiyat_str,
            }
        )
    return lines


def seed_sales_shipments_invoices_gcb_and_kdv(
    db: Session,
    *,
    firma_ana: Firmalar,
    firma_iki: Firmalar,
    master: dict[str, Any],
    stock: dict[str, Any],
    satis_user_id: int,
    muhasebe_user_id: int,
    admin_id: int,
    ref_today: date,
) -> dict[str, Any]:
    """Tüm sipariş, proforma, sevkiyat, satış/gelen fatura, konsinye, GÇB, yüklenilen KDV ve dönem kilidi akışlarını kurar."""
    stones = master["stones"]
    yuzeyler = master["yuzeyler"]
    cariler = master["cariler"]
    kasalar = master["kasalar"]
    depolar = master["depolar"]
    trav_ids: list[int] = stock["traverten_slab_ids"]
    bej_ids: list[int] = stock["bej_slab_ids"]
    ebatli: dict[str, StokLotlari] = stock["ebatli_lots"]

    prev_yr, prev_mo = _prev_month(ref_today)
    locked_month_date_1 = date(prev_yr, prev_mo, 6)
    locked_month_date_2 = date(prev_yr, prev_mo, 14)
    locked_month_gcb_close = date(prev_yr, prev_mo, 21)

    # ------------------------------------------------------------------------
    # A) DOĞRUDAN İHRACAT AKIŞI (SATIS_IHRACAT — ABD Alıcısı, 2 Bundle = 14 Tekil Plaka, TCMB Alış Kur Kilidi)
    # ------------------------------------------------------------------------
    usa_slab_ids = trav_ids[:14]
    usa_plakalar = [
        {"lot_id": lid, "bundle_no": "BND-EXP-01" if idx < 7 else "BND-EXP-02"}
        for idx, lid in enumerate(usa_slab_ids)
    ]
    ihracat_date = ref_today - timedelta(days=16)

    sip_ihracat, errs = validate_and_save_siparis(
        db,
        {
            "belge_tipi": "KESİN SİPARİŞ",
            "durum": "ONAYLANDI",
            "cari_id": str(cariler["usa_buyer"].id),
            "siparis_tarihi": (ihracat_date - timedelta(days=4)).isoformat(),
            "tahmini_sevk_tarihi": ihracat_date.isoformat(),
            "para_birimi": "USD",
            "satis_turu": "IHRACAT",
            "teslim_sekli": "FOB",
            "odeme_sekli": "CAD - VESAİK MUKABİLİ",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of Houston (Amerika Birleşik Devletleri)",
            "gtip_kodu": "6802.21",
            "banka_hesap_id": str(kasalar["usd_banka"].id),
            "kasa_konteyner_notu": "1x20 DC Ağır Tonaj Konteyner — 2 Ahşap A-Frame Bundle",
            "genel_notlar": "Houston Otel Lobisi Denizli Klasik Traverten 2 cm Honlu Plaka İhracatı",
        },
        firma_id=firma_ana.id,
        user_id=satis_user_id,
        items=[
            {
                "kategori": "PLAKA",
                "tas_cinsi_id": str(stones["DENİZLİ KLASİK TRAVERTEN"].id),
                "yuzey_islemi_id": str(yuzeyler["HONLU"].id),
                "birim": "M2",
                "birim_fiyat": "48,50",
                "plakalar": usa_plakalar,
            }
        ],
    )
    _assert_ok(errs, "Doğrudan İhracat Siparişi")
    assert sip_ihracat is not None

    svk_ihracat, errs = create_shipment(
        db,
        {
            "siparis_id": str(sip_ihracat.id),
            "sevkiyat_tarihi": ihracat_date.isoformat(),
            "irsaliye_no": "BMR-IRS-2026-101",
            "tasima_tipi": "KONTEYNER",
            "konteyner_no": "MSCU8492014",
            "muhur_no": "TR-994120",
            "bl_no": "MEDU7748102",
            "gemi_adi": "MSC ANATOLIA",
            "sefer_no": "451W",
            "hat_acente": "MSC MEDITERRANEAN SHIPPING",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of Houston (Amerika Birleşik Devletleri)",
            "gtip_kodu": "6802.21",
            "etd_tarihi": (ihracat_date + timedelta(days=1)).isoformat(),
            "eta_tarihi": (ihracat_date + timedelta(days=24)).isoformat(),
            "free_time_bitis": (ref_today + timedelta(days=14)).isoformat(),
            "aciklama": "Aliağa Nemport liman teslimi tamamlandı.",
        },
        selected_lot_ids=usa_slab_ids,
        firma_id=firma_ana.id,
        user_id=satis_user_id,
    )
    _assert_ok(errs, "Doğrudan İhracat Sevkiyatı")
    assert svk_ihracat is not None
    ok_svk, errs = complete_shipment(db, svk_ihracat, user_id=satis_user_id)
    _assert_ok(errs, "Doğrudan İhracat Sevkiyat Onayı")
    assert ok_svk

    # kur_turu="satis" gönderilse bile SATIS_IHRACAT otomatik olarak TCMB Döviz Alış ("alis") kuruna kilitler!
    ftr_ihracat, errs = create_sales_invoice(
        db,
        {
            "fatura_tipi": "SATIS_IHRACAT",
            "cari_id": str(cariler["usa_buyer"].id),
            "siparis_id": str(sip_ihracat.id),
            "sevkiyat_id": str(svk_ihracat.id),
            "banka_hesap_id": str(kasalar["usd_banka"].id),
            "fatura_tarihi": ihracat_date.isoformat(),
            "vade_tarihi": (ihracat_date + timedelta(days=30)).isoformat(),
            "para_birimi": "USD",
            "kur_turu": "alis",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of Houston (Amerika Birleşik Devletleri)",
            "gtip_kodu": "6802.21",
            "aciklama": "FOB ALİAĞA -> HOUSTON DOĞRUDAN İHRACAT FATURASI (TCMB ALIŞ KUR KİLİTLİ)",
        },
        lines=_build_invoice_lines_from_lots(db, usa_slab_ids, "48,50"),
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Doğrudan İhracat Faturası")
    assert ftr_ihracat is not None and ftr_ihracat.kur_turu == "alis"
    ok_f, errs = approve_sales_invoice(db, ftr_ihracat, user_id=muhasebe_user_id)
    _assert_ok(errs, "Doğrudan İhracat Faturası Onayı")
    assert ok_f

    # ------------------------------------------------------------------------
    # B) YURTİÇİ TL SATIŞ FATURASI (%20 KDV'li — Açık Dönemde + 1 Adet Kilitlenecek Geçmiş Dönemde)
    # ------------------------------------------------------------------------
    yurtici_tl_lot = ebatli["cts_yurtici_tl"]
    sip_yurtici_tl, errs = validate_and_save_siparis(
        db,
        {
            "belge_tipi": "KESİN SİPARİŞ",
            "durum": "ONAYLANDI",
            "cari_id": str(cariler["tr_ihracatci"].id),
            "siparis_tarihi": (ref_today - timedelta(days=11)).isoformat(),
            "para_birimi": "TRY",
            "satis_turu": "YURT_ICI_KDVLI",
            "kdv_orani": "20,00",
            "odeme_sekli": "VADELİ",
            "gtip_kodu": "6802.91",
            "banka_hesap_id": str(kasalar["tl_kmh_banka"].id),
            "genel_notlar": "İstanbul Merkez Ofis Lobi Projesi Yurt İçi KDV'li Ebatlı Mermer Satışı",
        },
        firma_id=firma_ana.id,
        user_id=satis_user_id,
        items=[
            {
                "kategori": "EBATLI",
                "tas_cinsi_id": str(stones["BURDUR BEJ MERMER"].id),
                "yuzey_islemi_id": str(yuzeyler["CİLALI"].id),
                "boy_cm": "60",
                "yukseklik_cm": "60",
                "kalinlik_genislik_cm": "2",
                "kasa_adedi": "10",
                "kasa_ici_adet": "28",
                "birim": "M2",
                "birim_fiyat": "1650,00",
                "rezerve_lot_id": str(yurtici_tl_lot.id),
            }
        ],
    )
    _assert_ok(errs, "Yurtiçi TL Sipariş")
    assert sip_yurtici_tl is not None

    svk_yurtici_tl, errs = create_shipment(
        db,
        {
            "siparis_id": str(sip_yurtici_tl.id),
            "sevkiyat_tarihi": (ref_today - timedelta(days=10)).isoformat(),
            "irsaliye_no": "BMR-IRS-2026-102",
            "tasima_tipi": "TIR_KAMYON",
            "arac_plaka": "03 BMR 418",
            "sofor_bilgisi": "HASAN YILMAZ",
            "aciklama": "İstanbul şantiye adresine karayolu tır sevkiyatı",
        },
        selected_lot_ids=[yurtici_tl_lot.id],
        firma_id=firma_ana.id,
        user_id=satis_user_id,
    )
    _assert_ok(errs, "Yurtiçi TL Sevkiyat")
    assert svk_yurtici_tl is not None
    ok_svk, errs = complete_shipment(db, svk_yurtici_tl, user_id=satis_user_id)
    _assert_ok(errs, "Yurtiçi TL Sevkiyat Onayı")

    ftr_yurtici_tl, errs = create_sales_invoice(
        db,
        {
            "fatura_tipi": "SATIS_YURTICI",
            "cari_id": str(cariler["tr_ihracatci"].id),
            "siparis_id": str(sip_yurtici_tl.id),
            "sevkiyat_id": str(svk_yurtici_tl.id),
            "banka_hesap_id": str(kasalar["tl_kmh_banka"].id),
            "fatura_tarihi": (ref_today - timedelta(days=10)).isoformat(),
            "vade_tarihi": (ref_today + timedelta(days=20)).isoformat(),
            "para_birimi": "TRY",
            "kdv_orani": "20,00",
            "aciklama": "YURT İÇİ %20 KDV'Lİ BURDUR BEJ EBATLI MERMER SATIŞ FATURASI",
        },
        lines=[
            {
                "stok_kodu": yurtici_tl_lot.display_code,
                "aciklama": "EBATLI - BURDUR BEJ MERMER 60x60x2 CM CİLALI (10 KASA)",
                "miktar": _fmt_dec(yurtici_tl_lot.mevcut_miktar, 3),
                "birim": "M2",
                "birim_fiyat": "1650,00",
            }
        ],
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Yurtiçi TL Satış Faturası")
    assert ftr_yurtici_tl is not None
    ok_f, errs = approve_sales_invoice(db, ftr_yurtici_tl, user_id=muhasebe_user_id)
    _assert_ok(errs, "Yurtiçi TL Satış Faturası Onayı")

    # ------------------------------------------------------------------------
    # C) YURTİÇİ DÖVİZLİ SATIŞ FATURASI (MANUEL KUR SEÇİMİYLE — Kur Farkı Senaryosu İçin!)
    # ------------------------------------------------------------------------
    dovizli_slab_ids = bej_ids[:10]
    ftr_yurtici_doviz, errs = create_sales_invoice(
        db,
        {
            "fatura_tipi": "SATIS_YURTICI",
            "cari_id": str(cariler["tr_proje_musteri"].id),
            "banka_hesap_id": str(kasalar["usd_banka"].id),
            "fatura_tarihi": (ref_today - timedelta(days=18)).isoformat(),
            "vade_tarihi": (ref_today + timedelta(days=12)).isoformat(),
            "para_birimi": "USD",
            "kur": "38,4500",  # Manuel sözleşme/fatura kuru seçimi
            "kur_turu": "satis",
            "kdv_orani": "20,00",
            "kur_farkina_tabi": "1",
            "aciklama": "ANTALYA RESORT PROJESİ DÖVİZ ENDEKSLİ MANUEL KURLU (%20 KDV) PLAKA SATIŞI",
        },
        lines=_build_invoice_lines_from_lots(
            db, dovizli_slab_ids, "54,00", attach_lot_id=True
        ),
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Yurtiçi Dövizli Manuel Kur Faturası")
    assert ftr_yurtici_doviz is not None and ftr_yurtici_doviz.kur == Decimal("38.4500")
    ok_f, errs = approve_sales_invoice(db, ftr_yurtici_doviz, user_id=muhasebe_user_id)
    _assert_ok(errs, "Yurtiçi Dövizli Fatura Onayı")

    # ------------------------------------------------------------------------
    # D) 3 FARKLI İHRAÇ KAYITLI SATIŞ FATURASI (SATIS_IHRAC_KAYITLI — 3065/11-1c)
    #   1) GÇB'si Kapanmış -> "Tamamlandı" (Geçmiş ay - daha sonra dönem kilidine girecek!)
    #   2) Henüz Kapanmamış ve <=15 gün kalmış -> Dashboard & KDV İadesi renkli uyarı rozeti!
    #   3) Ek Süre (+90 gün) işaretlenmiş -> 180 gün yasal süreli!
    # ------------------------------------------------------------------------

    def _create_ihrac_kayitli_chain(
        *,
        lot_obj: StokLotlari,
        fatura_dt: date,
        birim_fiyat: str,
        irsaliye_no: str,
        arac_plaka: str,
        note: str,
        ek_sure: bool = False,
    ) -> tuple[Siparisler, Sevkiyatlar, Faturalar]:
        # Demo verisi üretilirken geçmiş dönem kilitlerini geçici aç, seed sonunda kilitlenecek
        set_kdv_donem_kilidi(
            db,
            firma_id=firma_ana.id,
            yil=fatura_dt.year,
            ay=fatura_dt.month,
            kilitli=False,
            kullanici_id=admin_id,
            aciklama="Demo veri yüklemesi için geçici açık",
        )
        tas_id = lot_obj.tas_cinsi_id or stones["BURDUR BEJ MERMER"].id
        yuz_id = lot_obj.yuzey_islemi_id or yuzeyler["CİLALI"].id
        sip, s_errs = validate_and_save_siparis(
            db,
            {
                "belge_tipi": "KESİN SİPARİŞ",
                "durum": "ONAYLANDI",
                "cari_id": str(cariler["tr_ihracatci"].id),
                "siparis_tarihi": (fatura_dt - timedelta(days=2)).isoformat(),
                "para_birimi": "USD",
                "satis_turu": "IHRAC_KAYITLI",
                "kdv_orani": "20,00",
                "teslim_sekli": "FOB",
                "odeme_sekli": "VADELİ",
                "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
                "gtip_kodu": lot_obj.gtip_kodu or "6802.21",
                "genel_notlar": note,
            },
            firma_id=firma_ana.id,
            user_id=satis_user_id,
            items=[
                {
                    "kategori": "EBATLI",
                    "tas_cinsi_id": str(tas_id),
                    "yuzey_islemi_id": str(yuz_id),
                    "boy_cm": _fmt_dec(lot_obj.boy_cm or Decimal("60"), 2),
                    "yukseklik_cm": _fmt_dec(lot_obj.yukseklik_cm or Decimal("60"), 2),
                    "kalinlik_genislik_cm": _fmt_dec(lot_obj.kalinlik_cm or Decimal("2"), 2),
                    "kasa_adedi": str(lot_obj.kasa_adedi),
                    "kasa_ici_adet": str(lot_obj.kasa_ici_adet),
                    "birim": "M2",
                    "birim_fiyat": birim_fiyat,
                    "rezerve_lot_id": str(lot_obj.id),
                }
            ],
        )
        _assert_ok(s_errs, f"İhraç Kayıtlı Sipariş ({irsaliye_no})")
        assert sip is not None

        svk, sv_errs = create_shipment(
            db,
            {
                "siparis_id": str(sip.id),
                "sevkiyat_tarihi": fatura_dt.isoformat(),
                "irsaliye_no": irsaliye_no,
                "tasima_tipi": "KONTEYNER",
                "konteyner_no": arac_plaka,
                "muhur_no": f"TR-{fatura_dt.strftime('%m%d')}88",
                "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
                "gtip_kodu": lot_obj.gtip_kodu or "6802.21",
                "free_time_bitis": (ref_today + timedelta(days=3)).isoformat(),
                "aciklama": note,
            },
            selected_lot_ids=[lot_obj.id],
            firma_id=firma_ana.id,
            user_id=satis_user_id,
        )
        _assert_ok(sv_errs, f"İhraç Kayıtlı Sevkiyat ({irsaliye_no})")
        assert svk is not None
        ok_s, sv_c_errs = complete_shipment(db, svk, user_id=satis_user_id)
        _assert_ok(sv_c_errs, f"İhraç Kayıtlı Sevkiyat Onayı ({irsaliye_no})")
        assert ok_s

        ftr, f_errs = create_sales_invoice(
            db,
            {
                "fatura_tipi": "SATIS_IHRAC_KAYITLI",
                "cari_id": str(cariler["tr_ihracatci"].id),
                "siparis_id": str(sip.id),
                "sevkiyat_id": str(svk.id),
                "fatura_tarihi": fatura_dt.isoformat(),
                "vade_tarihi": (fatura_dt + timedelta(days=45)).isoformat(),
                "para_birimi": "USD",
                "kdv_orani": "20,00",
                "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
                "gtip_kodu": lot_obj.gtip_kodu or "6802.21",
                "aciklama": note,
            },
            lines=[
                {
                    "stok_kodu": lot_obj.display_code,
                    "aciklama": f"3065/11-1c İHRAÇ KAYITLI {lot_obj.cinsi} ({lot_obj.kasa_adedi} KASA)",
                    "miktar": _fmt_dec(lot_obj.mevcut_miktar, 3),
                    "birim": "M2",
                    "birim_fiyat": birim_fiyat,
                }
            ],
            firma_id=firma_ana.id,
            user_id=muhasebe_user_id,
        )
        _assert_ok(f_errs, f"İhraç Kayıtlı Fatura ({irsaliye_no})")
        assert ftr is not None
        ok_fa, fa_errs = approve_sales_invoice(db, ftr, user_id=muhasebe_user_id)
        _assert_ok(fa_errs, f"İhraç Kayıtlı Fatura Onayı ({irsaliye_no})")
        assert ok_fa

        if ek_sure:
            ok_ek, ek_errs = toggle_ihrac_kayitli_ek_sure(db, ftr, ek_sure=True)
            _assert_ok(ek_errs, "İhraç Kayıtlı +90 Gün Ek Süre")
            assert ok_ek

        return sip, svk, ftr

    # 1) İhraç Kayıtlı #1: Geçmiş ayda kesilmiş, GÇB'si kapanmış ("Tamamlandı")
    _, svk_ik_kapali, ftr_ik_kapali = _create_ihrac_kayitli_chain(
        lot_obj=ebatli["cts_ihrac_kayitli_1_kapali"],
        fatura_dt=locked_month_date_1,
        birim_fiyat="44,00",
        irsaliye_no="BMR-IRS-2026-081",
        arac_plaka="CMAU5510294",
        note="3065/11-1c İHRAÇ KAYITLI SATIŞ #1 (SÜRESİNDE İHRAÇ EDİLDİ / GÇB KAPANDI)",
    )

    # 2) İhraç Kayıtlı #2: 3 ay önce kesilmiş, GÇB henüz kapanmamış -> <=15 gün kalmış kritik uyarı!
    kritik_15_dt = _three_months_ago_date(ref_today, 18)
    _, svk_ik_kritik15, ftr_ik_kritik15 = _create_ihrac_kayitli_chain(
        lot_obj=ebatli["cts_ihrac_kayitli_2_kritik15"],
        fatura_dt=kritik_15_dt,
        birim_fiyat="39,50",
        irsaliye_no="BMR-IRS-2026-054",
        arac_plaka="HLXU3391840",
        note="3065/11-1c İHRAÇ KAYITLI SATIŞ #2 (90 GÜN DOLMAK ÜZERE — <=15 GÜN KRİTİK UYARI)",
    )

    # 3) İhraç Kayıtlı #3: 2 ay önce kesilmiş ve vergi dairesinden +90 gün ek süre alınmış
    ek_sure_dt = _two_months_ago_date(ref_today, 12)
    _, svk_ik_eksure, ftr_ik_eksure = _create_ihrac_kayitli_chain(
        lot_obj=ebatli["cts_ihrac_kayitli_3_eksure"],
        fatura_dt=ek_sure_dt,
        birim_fiyat="62,00",
        irsaliye_no="BMR-IRS-2026-069",
        arac_plaka="MSKU7182935",
        note="3065/11-1c İHRAÇ KAYITLI SATIŞ #3 (+90 GÜN EK SÜRE TANIMLI - TOPLAM 180 GÜN)",
        ek_sure=True,
    )

    # ------------------------------------------------------------------------
    # E) KONSİNYE SATIŞ + KISMİ KESİN SATIŞ / REKLAMASYON + SATIŞTAN İADE + AÇIK PROFORMA
    # ------------------------------------------------------------------------
    konsinye_lot = ebatli["cts_kanada_konsinye"]
    konsinye_dt = ref_today - timedelta(days=24)
    sip_konsinye, errs = validate_and_save_siparis(
        db,
        {
            "belge_tipi": "KESİN SİPARİŞ",
            "durum": "ONAYLANDI",
            "cari_id": str(cariler["canada_buyer"].id),
            "siparis_tarihi": (konsinye_dt - timedelta(days=3)).isoformat(),
            "para_birimi": "USD",
            "satis_turu": "IHRACAT",
            "teslim_sekli": "CIF",
            "odeme_sekli": "VADELİ",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of Montreal (Kanada)",
            "gtip_kodu": "6802.21",
            "banka_hesap_id": str(kasalar["usd_banka"].id),
            "genel_notlar": "Toronto Showroom Konsinye Ebatlı Traverten Sevkiyatı",
        },
        firma_id=firma_ana.id,
        user_id=satis_user_id,
        items=[
            {
                "kategori": "EBATLI",
                "tas_cinsi_id": str(stones["DENİZLİ KLASİK TRAVERTEN"].id),
                "yuzey_islemi_id": str(yuzeyler["HONLU"].id),
                "boy_cm": "60",
                "yukseklik_cm": "60",
                "kalinlik_genislik_cm": "2",
                "kasa_adedi": "12",
                "kasa_ici_adet": "28",
                "birim": "M2",
                "birim_fiyat": "55,00",
                "rezerve_lot_id": str(konsinye_lot.id),
            }
        ],
    )
    _assert_ok(errs, "Konsinye Siparişi")
    assert sip_konsinye is not None

    svk_konsinye, errs = create_shipment(
        db,
        {
            "siparis_id": str(sip_konsinye.id),
            "sevkiyat_tarihi": konsinye_dt.isoformat(),
            "irsaliye_no": "BMR-IRS-2026-095",
            "tasima_tipi": "KONTEYNER",
            "konteyner_no": "HAPU6094128",
            "muhur_no": "TR-883401",
            "bl_no": "HLCU9102844",
            "gemi_adi": "HAPAG MONTREAL EXPRESS",
            "sefer_no": "118E",
            "hat_acente": "HAPAG-LLOYD",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of Montreal (Kanada)",
            "gtip_kodu": "6802.21",
            "etd_tarihi": (konsinye_dt + timedelta(days=1)).isoformat(),
            "eta_tarihi": (konsinye_dt + timedelta(days=19)).isoformat(),
            "aciklama": "Toronto depo konsinye teslimatı",
        },
        selected_lot_ids=[konsinye_lot.id],
        firma_id=firma_ana.id,
        user_id=satis_user_id,
    )
    _assert_ok(errs, "Konsinye Sevkiyatı")
    assert svk_konsinye is not None
    ok_svk, errs = complete_shipment(db, svk_konsinye, user_id=satis_user_id)
    _assert_ok(errs, "Konsinye Sevkiyat Onayı")

    ftr_konsinye, errs = create_sales_invoice(
        db,
        {
            "fatura_tipi": "SATIS_IHRACAT",
            "cari_id": str(cariler["canada_buyer"].id),
            "siparis_id": str(sip_konsinye.id),
            "sevkiyat_id": str(svk_konsinye.id),
            "banka_hesap_id": str(kasalar["usd_banka"].id),
            "fatura_tarihi": konsinye_dt.isoformat(),
            "vade_tarihi": (konsinye_dt + timedelta(days=90)).isoformat(),
            "para_birimi": "USD",
            "kur_turu": "alis",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of Montreal (Kanada)",
            "gtip_kodu": "6802.21",
            "aciklama": "KANADA TORONTO KONSİNYE SHOWROOM İHRACAT FATURASI",
        },
        lines=[
            {
                "stok_kodu": konsinye_lot.display_code,
                "aciklama": "EBATLI - DENİZLİ KLASİK TRAVERTEN 60x60x2 CM HONLU (12 KASA)",
                "miktar": _fmt_dec(konsinye_lot.mevcut_miktar, 3),
                "birim": "M2",
                "birim_fiyat": "55,00",
            }
        ],
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Konsinye Faturası")
    assert ftr_konsinye is not None
    ok_f, errs = approve_sales_invoice(db, ftr_konsinye, user_id=muhasebe_user_id)
    _assert_ok(errs, "Konsinye Faturası Onayı")

    # Konsinye kaydına çek ve 50 m²'sini kesin satışa + fiyat farkı reklamasyonuna dönüştür
    kns_rec, errs = create_konsinye(
        db,
        {
            "cari_id": str(cariler["canada_buyer"].id),
            "kaynak_fatura_id": str(ftr_konsinye.id),
            "kaynak_sevkiyat_id": str(svk_konsinye.id),
            "kaynak_odeme_durumu": "ODENMEDI",
            "tarih": (konsinye_dt + timedelta(days=2)).isoformat(),
            "lot_no": konsinye_lot.display_code,
            "birim": "M2",
            "miktar": _fmt_dec(konsinye_lot.mevcut_miktar, 3),
            "birim_fiyat": "55,00",
            "para_birimi": "USD",
            "aciklama": "Toronto showroom konsinye stok takibi (satıldıkça mutabakat yapılır)",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Konsinye Kaydı")
    assert kns_rec is not None

    _, errs = settle_konsinye_sale(
        db,
        kns_rec,
        {
            "satilan_miktar": "50,000",
            "gerceklesen_birim_fiyat": "52,00",
            "tarih": (ref_today - timedelta(days=7)).isoformat(),
            "fark_reklamasyon_olustur": "1",
            "aciklama": "1. parti 50 m² kesin satış mutabakatı (3 USD/m² kampanya fiyat farkı alacak dekontu işlendi)",
        },
        user_id=admin_id,
    )
    _assert_ok(errs, "Konsinye Kısmi Kesin Satış Mutabakatı")

    # Ayrıca ABD müşterisi için gelecek siparişte kullanılabilir açık Credit Note ve yurtiçi 1 Satıştan İade (IADE_GIRIS)
    _, errs = create_reklamasyon(
        db,
        {
            "cari_id": str(cariler["usa_buyer"].id),
            "kaynak_fatura_id": str(ftr_ihracat.id),
            "tarih": (ref_today - timedelta(days=5)).isoformat(),
            "para_birimi": "USD",
            "tutar": "320,00",
            "gerekce": "KIRIK",
            "uygulama_tipi": "SONRAKI_SIPARISE_KREDI",
            "aciklama": "Konteyner tahliyesinde 1 plaka köşe kırığı nedeniyle sonraki siparişe mahsup kredisi",
        },
        firma_id=firma_ana.id,
        user_id=admin_id,
        can_approve=True,
    )
    _assert_ok(errs, "Reklamasyon Kredisi")

    _, errs = create_satis_iadesi(
        db,
        {
            "cari_id": str(cariler["tr_ihracatci"].id),
            "kaynak_fatura_id": str(ftr_yurtici_tl.id),
            "kaynak_sevkiyat_id": str(svk_yurtici_tl.id),
            "iade_tarihi": (ref_today - timedelta(days=6)).isoformat(),
            "depo_id": str(depolar["merkez"].id),
            "lot_no": "IADE-BRJ-60X60",
            "urun_aciklama": "BURDUR BEJ 60x60x2 CM CİLALI FAZLA SEVK İADESİ (1 KASA)",
            "miktar": "10,080",
            "birim": "M2",
            "adet": "28",
            "birim_fiyat": "1650,00",
            "para_birimi": "TRY",
            "aciklama": "Şantiye metraj fazlası 1 kasa salim olarak merkez depoya geri alındı.",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Satıştan İade (IADE_GIRIS)")

    # Dashboard'da "Açık Proforma" ve "Rezerve Plaka" göstergeleri için 1 açık İhracat Proforması (6 plaka rezerve)
    open_pi_slabs = [
        {"lot_id": lid, "bundle_no": "BND-PI-01"} for lid in bej_ids[10:16]
    ]
    proforma_acik, errs = validate_and_save_siparis(
        db,
        {
            "belge_tipi": "PROFORMA",
            "durum": "ONAYLANDI",
            "cari_id": str(cariler["usa_buyer"].id),
            "siparis_tarihi": (ref_today - timedelta(days=2)).isoformat(),
            "tahmini_sevk_tarihi": (ref_today + timedelta(days=15)).isoformat(),
            "gecerlilik_tarihi": (ref_today + timedelta(days=20)).isoformat(),
            "para_birimi": "USD",
            "satis_turu": "IHRACAT",
            "teslim_sekli": "CIF",
            "odeme_sekli": "PEŞİN",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of New York / Newark (Amerika Birleşik Devletleri)",
            "gtip_kodu": "6802.91",
            "banka_hesap_id": str(kasalar["usd_banka"].id),
            "genel_notlar": "New York Showroom Yeni Sezon Burdur Bej Plaka Proforması",
        },
        firma_id=firma_ana.id,
        user_id=satis_user_id,
        items=[
            {
                "kategori": "PLAKA",
                "tas_cinsi_id": str(stones["BURDUR BEJ MERMER"].id),
                "yuzey_islemi_id": str(yuzeyler["CİLALI"].id),
                "birim": "M2",
                "birim_fiyat": "58,00",
                "plakalar": open_pi_slabs,
            }
        ],
    )
    _assert_ok(errs, "Açık İhracat Proforması")
    assert proforma_acik is not None

    # Firma 2 (EGE) için izole bir Proforma (firma izolasyonunu Sipariş ekranında da görmek için)
    _, f2_s_errs = validate_and_save_siparis(
        db,
        {
            "belge_tipi": "PROFORMA",
            "durum": "TASLAK",
            "cari_id": str(cariler["canada_buyer"].id),
            "siparis_tarihi": (ref_today - timedelta(days=3)).isoformat(),
            "para_birimi": "USD",
            "satis_turu": "IHRACAT",
            "teslim_sekli": "FOB",
            "odeme_sekli": "PEŞİN",
            "yukleme_limani": "İzmir Aliağa Nemport (Türkiye)",
            "varis_limani": "Port of Montreal (Kanada)",
            "gtip_kodu": "2515.11",
            "banka_hesap_id": str(kasalar["firma2_banka"].id),
            "genel_notlar": "FRM-002 (Ege Traverten) firma izolasyon test proforması",
        },
        firma_id=firma_iki.id,
        user_id=admin_id,
        items=[
            {
                "kategori": "BLOK",
                "tas_cinsi_id": str(stones["DENİZLİ KLASİK TRAVERTEN"].id),
                "birim": "TON",
                "miktar": _fmt_dec(stock["blocks"]["firma2_blok"].mevcut_miktar, 3),
                "birim_fiyat": "260,00",
            }
        ],
    )
    _assert_ok(f2_s_errs, "Firma 2 İzole Proforma")

    # ------------------------------------------------------------------------
    # F) ALIŞ VE HİZMET FATURALARI (GELEN FATURA MODÜLÜ — Blok, Fason Kesim, Nakliye/Gümrük)
    #   Not: Kilitlenecek geçmiş dönem faturası kilit vurulmadan ÖNCE onaylanır!
    # ------------------------------------------------------------------------
    gelen_defs = [
        # 1) Geçmiş ay (kilitlenecek dönem) Blok Alım Faturası
        (
            "gf_blok_kilitli_ay",
            {
                "cari_id": str(cariler["ocak_tedarikci"].id),
                "fatura_no": "TRS2026000418",
                "fatura_tarihi": locked_month_date_2.isoformat(),
                "vade_tarihi": (locked_month_date_2 + timedelta(days=30)).isoformat(),
                "gider_tipi": "HAMMADDE_BLOK",
                "para_birimi": "TRY",
                "matrah": "480000,00",
                "kdv_orani": "20,00",
                "aciklama": "DENİZLİ & BURDUR HAM BLOK 1. PARTİ OCAK ALIŞ FATURASI (KASIM DÖNEMİ)",
            },
        ),
        # 2) Açık dönem Blok Alım Faturası (130.000,00 TRY KDV -> İki farklı GÇB'ye bölüştürülecek!)
        (
            "gf_blok_acik_ay",
            {
                "cari_id": str(cariler["ocak_tedarikci"].id),
                "fatura_no": "TRS2026000509",
                "fatura_tarihi": (ref_today - timedelta(days=19)).isoformat(),
                "vade_tarihi": (ref_today + timedelta(days=15)).isoformat(),
                "gider_tipi": "HAMMADDE_BLOK",
                "para_birimi": "TRY",
                "matrah": "650000,00",
                "kdv_orani": "20,00",
                "aciklama": "AFYON & GÜMÜŞ TRAVERTEN HAM BLOK 2. PARTİ ALIŞ FATURASI",
            },
        ),
        # 3) Fason Kesim Hizmet Faturası (5/10 Tevkifatlı)
        (
            "gf_fason",
            {
                "cari_id": str(cariler["fason_fabrika"].id),
                "fatura_no": "ISC2026000294",
                "fatura_tarihi": (ref_today - timedelta(days=15)).isoformat(),
                "vade_tarihi": (ref_today + timedelta(days=10)).isoformat(),
                "gider_tipi": "FASON_KESIM",
                "para_birimi": "TRY",
                "matrah": "185000,00",
                "kdv_orani": "20,00",
                "tevkifat_orani": "5/10",
                "aciklama": "BLK-BRJ-202 KATRAK KESİM, EPOKSİ-FİLE VE TAM CİLA FASON İŞÇİLİK FATURASI",
            },
        ),
        # 4) Nakliye & Gümrük / Liman Hizmet Faturası
        (
            "gf_nakliye_gumruk",
            {
                "cari_id": str(cariler["nakliye_gumruk"].id),
                "fatura_no": "EGL2026000871",
                "fatura_tarihi": (ref_today - timedelta(days=13)).isoformat(),
                "vade_tarihi": (ref_today + timedelta(days=17)).isoformat(),
                "gider_tipi": "GUMRUK_LIMAN",
                "para_birimi": "TRY",
                "matrah": "125000,00",
                "kdv_orani": "20,00",
                "aciklama": "ALİAĞA NEMPORT KONTEYNER İÇ NAKLİYE, THC, GÜMRÜKLEME VE FÜMİGASYON HİZMETİ",
            },
        ),
    ]

    gelen_faturalar: dict[str, GelenFaturalar] = {}
    for key, gfform in gelen_defs:
        gf, gf_errs = create_gelen_fatura(
            db, gfform, firma_id=firma_ana.id, user_id=muhasebe_user_id
        )
        _assert_ok(gf_errs, f"Gelen Fatura ({gfform['fatura_no']})")
        assert gf is not None
        ok_gf, app_errs = approve_gelen_fatura(db, gf, user_id=admin_id)
        _assert_ok(app_errs, f"Gelen Fatura Onayı ({gfform['fatura_no']})")
        assert ok_gf
        gelen_faturalar[key] = gf

    # ------------------------------------------------------------------------
    # G) GÇB TAKİBİ (Kapalı GÇB'ler + Açık GÇB — Fatura ve Sevkiyat Bağlantıları GÇB Detay Servisinden!)
    # ------------------------------------------------------------------------
    # GÇB #1: Doğrudan İhracat GÇB'si (Önce tescil et, fatura & sevkiyatı bağla, ardından fiili_ihrac_tarihi ile kapat!)
    gcb_1, errs = save_gcb_kaydi(
        db,
        {
            "gcb_no": "26350100EX004815",
            "tescil_tarihi": ihracat_date.isoformat(),
            "gumruk_idaresi": "ALİAĞA GÜMRÜK MÜDÜRLÜĞÜ",
            "gtip_ozet": "6802.21 - İŞLENMİŞ TRAVERTEN PLAKA",
            "teslim_sekli": "FOB",
            "doviz": "USD",
            "toplam_tutar": _fmt_dec(ftr_ihracat.ara_toplam, 2),
            "durum": "TESCIL_EDILDI",
            "notlar": "ABD Houston MSCU8492014 konteyner ihracat beyannamesi",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "GÇB #1 Tescil")
    assert gcb_1 is not None
    ok_l, errs = link_invoice_to_gcb(db, gcb_1, ftr_ihracat.id)
    _assert_ok(errs, "GÇB #1 Fatura Bağlama")
    ok_s, errs = link_shipment_to_gcb(db, gcb_1, svk_ihracat.id)
    _assert_ok(errs, "GÇB #1 Sevkiyat Bağlama")
    gcb_1, errs = close_gcb_kaydi(
        db,
        gcb_1,
        fiili_ihrac_tarihi=(ihracat_date + timedelta(days=5)),
        notlar="Gemi kalkışı sonrası intaç kapandı; TCMB Döviz Alış kapanış kuru donduruldu.",
    )
    _assert_ok(errs, "GÇB #1 İntaç Kapanışı")
    assert gcb_1 is not None

    # GÇB #2: İhraç Kayıtlı #1 Faturasını kapatan GÇB ("Tamamlandı" rozetini üretir!)
    gcb_2, errs = save_gcb_kaydi(
        db,
        {
            "gcb_no": "26350100EX004390",
            "tescil_tarihi": (locked_month_date_1 + timedelta(days=4)).isoformat(),
            "gumruk_idaresi": "ALİAĞA GÜMRÜK MÜDÜRLÜĞÜ",
            "gtip_ozet": "6802.91 - İŞLENMİŞ MERMER EBATLI KASA",
            "teslim_sekli": "FOB",
            "doviz": "USD",
            "toplam_tutar": _fmt_dec(ftr_ik_kapali.ara_toplam, 2),
            "durum": "TESCIL_EDILDI",
            "notlar": "Anadolu Yapı aracı ihracatçı 3065/11-1c ihraç kayıtlı beyannamesi",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "GÇB #2 Tescil")
    assert gcb_2 is not None
    ok_l, errs = link_invoice_to_gcb(db, gcb_2, ftr_ik_kapali.id)
    _assert_ok(errs, "GÇB #2 Fatura Bağlama")
    ok_s, errs = link_shipment_to_gcb(db, gcb_2, svk_ik_kapali.id)
    _assert_ok(errs, "GÇB #2 Sevkiyat Bağlama")
    gcb_2, errs = close_gcb_kaydi(
        db,
        gcb_2,
        fiili_ihrac_tarihi=locked_month_gcb_close,
        notlar="Yasal 90 günlük süre içinde fiili ihraç gerçekleşti; tecil KDV terkin edildi.",
    )
    _assert_ok(errs, "GÇB #2 İntaç Kapanışı")
    assert gcb_2 is not None

    # GÇB #3: Açık GÇB (fiili_ihrac_tarihi henüz girilmemiş -> İhraç Kayıtlı #2'de <=15 gün uyarı rozeti yanar!)
    gcb_3_acik, errs = save_gcb_kaydi(
        db,
        {
            "gcb_no": "26350100EX005214",
            "tescil_tarihi": (ref_today - timedelta(days=4)).isoformat(),
            "gumruk_idaresi": "ALİAĞA GÜMRÜK MÜDÜRLÜĞÜ",
            "gtip_ozet": "6802.21 - HONLU TRAVERTEN EBATLI KASA",
            "teslim_sekli": "FOB",
            "doviz": "USD",
            "toplam_tutar": _fmt_dec(ftr_ik_kritik15.ara_toplam, 2),
            "durum": "TESCIL_EDILDI",
            "notlar": "Liman gümrük muayenesinde; gemi yükleme ve intaç kapanışı bekleniyor!",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "GÇB #3 (Açık GÇB) Tescil")
    assert gcb_3_acik is not None
    ok_l, errs = link_invoice_to_gcb(db, gcb_3_acik, ftr_ik_kritik15.id)
    _assert_ok(errs, "GÇB #3 Fatura Bağlama")
    ok_s, errs = link_shipment_to_gcb(db, gcb_3_acik, svk_ik_kritik15.id)
    _assert_ok(errs, "GÇB #3 Sevkiyat Bağlama")

    # ------------------------------------------------------------------------
    # H) YÜKLENİLEN KDV DAĞITIMI (Aynı Alış Faturasının KDV'sinin İki Farklı GÇB'ye Bölüştürülmesi!)
    # ------------------------------------------------------------------------
    cur_donem = f"{ref_today.year:04d}-{ref_today.month:02d}"
    gf_blok_acik = gelen_faturalar["gf_blok_acik_ay"]  # Toplam KDV: 130.000,00 TRY

    # Aynı faturadan (TRS2026000509) Pay #1 -> GÇB #1 (75.000,00 TRY)
    _, errs = create_yuklenilen_kdv_kalemi(
        db,
        {
            "donem": cur_donem,
            "gelen_fatura_id": str(gf_blok_acik.id),
            "gcb_id": str(gcb_1.id),
            "yuklenilen_kdv_tutari": "75000,00",
            "aciklama": "TRS2026000509 blok alım faturası KDV'sinin 1. payı (ABD ihracat GÇB payı)",
        },
        firma_id=firma_ana.id,
        kullanici_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Yüklenilen KDV Pay #1")

    # Aynı faturadan (TRS2026000509) Pay #2 -> GÇB #2 (40.000,00 TRY) — Kalan dağıtılabilir: 15.000,00 TRY
    _, errs = create_yuklenilen_kdv_kalemi(
        db,
        {
            "donem": cur_donem,
            "gelen_fatura_id": str(gf_blok_acik.id),
            "gcb_id": str(gcb_2.id),
            "yuklenilen_kdv_tutari": "40000,00",
            "aciklama": "TRS2026000509 blok alım faturası KDV'sinin 2. payı (İhraç kayıtlı GÇB payı)",
        },
        firma_id=firma_ana.id,
        kullanici_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Yüklenilen KDV Pay #2")

    # Nakliye/Gümrük faturasından (EGL2026000871 - 25.000,00 TRY KDV) GÇB #1'e tam dağıtım
    _, errs = create_yuklenilen_kdv_kalemi(
        db,
        {
            "donem": cur_donem,
            "gelen_fatura_id": str(gelen_faturalar["gf_nakliye_gumruk"].id),
            "gcb_id": str(gcb_1.id),
            "yuklenilen_kdv_tutari": "25000,00",
            "aciklama": "Aliağa liman ve gümrükleme hizmet faturası doğrudan ihracat yüklenilen KDV payı",
        },
        firma_id=firma_ana.id,
        kullanici_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Yüklenilen KDV Pay #3 (Lojistik)")

    # KDV İade Dosyası kaydı
    _, errs = save_kdv_iade_dosyasi(
        db,
        {
            "donem": cur_donem,
            "tur": "IHRACAT",
            "tutar": "140000,00",
            "durum": "VERGI_DAIRESINDE",
            "basvuru_tarihi": (ref_today - timedelta(days=2)).isoformat(),
            "aciklama": "İhracat ve ihraç kayıtlı teslimler yüklenilen KDV mahsup/iade dosyası (GEKSİS kontrolünde)",
        },
        firma_id=firma_ana.id,
    )
    _assert_ok(errs, "KDV İade Dosyası")

    # ------------------------------------------------------------------------
    # I) KDV DÖNEM KİLİDİ (Önceki Ayı Kilitle!)
    # ------------------------------------------------------------------------
    kilit_rec, errs = set_kdv_donem_kilidi(
        db,
        firma_id=firma_ana.id,
        yil=prev_yr,
        ay=prev_mo,
        kilitli=True,
        kullanici_id=admin_id,
        aciklama=f"{prev_mo:02d}/{prev_yr:04d} KDV-1 ve KDV-2 beyannameleri onaylandı; dönem kilitlendi.",
    )
    _assert_ok(errs, "KDV Dönem Kilidi")
    assert kilit_rec is not None

    return {
        "ftr_ihracat": ftr_ihracat,
        "ftr_yurtici_tl": ftr_yurtici_tl,
        "ftr_yurtici_doviz": ftr_yurtici_doviz,
        "ftr_ik_kapali": ftr_ik_kapali,
        "ftr_ik_kritik15": ftr_ik_kritik15,
        "ftr_ik_eksure": ftr_ik_eksure,
        "ftr_konsinye": ftr_konsinye,
        "proforma_acik": proforma_acik,
        "gelen_faturalar": gelen_faturalar,
        "gcbler": [gcb_1, gcb_2, gcb_3_acik],
        "kilit_rec": kilit_rec,
    }


# ============================================================================
# ADIM 3.5: FİNANS, AVANS, AVANS İADESİ, KMH KULLANIMI, ÇEK/SENET & KUR FARKI
# ============================================================================


def seed_finance_advance_checks_and_fx_diff(
    db: Session,
    *,
    firma_ana: Firmalar,
    master: dict[str, Any],
    sales: dict[str, Any],
    muhasebe_user_id: int,
    admin_id: int,
    ref_today: date,
) -> dict[str, Any]:
    """Avans tahsilatı, avans iadesi, kısmi fatura tahsilatları, KMH'li banka ödemeleri, çek/senet ve kur farkını kurar."""
    cariler = master["cariler"]
    kasalar = master["kasalar"]

    # 1) MÜŞTERİDEN AVANS TAHSİLATI (USD Kasa -> Cariyi Alacaklandırır / Avans Yükümlülüğü Oluşturur)
    avans_tahsilat, errs = create_cari_hareket_full(
        db,
        {
            "cari_id": str(cariler["usa_buyer"].id),
            "islem_alt_tipi": "AVANS_TAHSILATI",
            "tarih": (ref_today - timedelta(days=4)).isoformat(),
            "tutar": "15000,00",
            "para_birimi": "USD",
            "kasa_banka_hesap_id": str(kasalar["usd_kasa"].id),
            "bagli_siparis_id": str(sales["proforma_acik"].id),
            "belge_no": "AVN-THS-2026-01",
            "aciklama": "NEW YORK SHOWROOM PROFORMASI SİPARİŞ ÖN AVANS TAHSİLATI",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Müşteri Avans Tahsilatı")
    assert avans_tahsilat is not None

    # 2) KISMİ AVANS İADESİ (Alınan 15.000 USD avansın 3.500 USD'lik kısmının USD Kasa'dan müşteriye iadesi)
    avans_iadesi, errs = create_cari_hareket_full(
        db,
        {
            "cari_id": str(cariler["usa_buyer"].id),
            "islem_alt_tipi": "AVANS_ODEMESI",
            "tarih": (ref_today - timedelta(days=1)).isoformat(),
            "tutar": "3500,00",
            "para_birimi": "USD",
            "kasa_banka_hesap_id": str(kasalar["usd_kasa"].id),
            "bagli_siparis_id": str(sales["proforma_acik"].id),
            "belge_no": "AVN-IADE-2026-01",
            "aciklama": "MÜŞTERİ METRAJ REVİZYONU NEDENİYLE ALINAN AVANSIN KISMİ İADESİ (AVANS İADESİ)",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Müşteri Kısmi Avans İadesi")
    assert avans_iadesi is not None

    # 3) KISMİ FATURA TAHSİLATLARI (TL Kasa & USD Kasa)
    # 3a) Yurtiçi TL Satış Faturasına TL Kasa'dan kısmi nakit tahsilat
    _, errs = record_cari_payment(
        db,
        {
            "islem_turu": "TAHSILAT",
            "cari_id": str(cariler["tr_ihracatci"].id),
            "kasa_banka_id": str(kasalar["tl_kasa"].id),
            "fatura_id": str(sales["ftr_yurtici_tl"].id),
            "tarih": (ref_today - timedelta(days=5)).isoformat(),
            "tutar": "150000,00",
            "belge_no": "TAH-TL-2026-01",
            "aciklama": "YURT İÇİ BURDUR BEJ SATIŞ FATURASI KISMİ NAKİT TAHSİLATI",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Yurtiçi TL Fatura Kısmi Tahsilatı")

    # 3b) Yurtiçi Dövizli Satış Faturasına (kesim kuru: 38,4500) USD Kasa'dan güncel yüksek kurla kısmi tahsilat
    # -> Bu eşleşmeden gerçek Kur Farkı doğacak!
    _, errs = record_cari_payment(
        db,
        {
            "islem_turu": "TAHSILAT",
            "cari_id": str(cariler["tr_proje_musteri"].id),
            "kasa_banka_id": str(kasalar["usd_kasa"].id),
            "fatura_id": str(sales["ftr_yurtici_doviz"].id),
            "tarih": ref_today.isoformat(),
            "tutar": "10000,00",
            "belge_no": "TAH-USD-2026-02",
            "aciklama": "ANTALYA RESORT DÖVİZLİ FATURA 10.000 USD KISMİ TAHSİLATI",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Yurtiçi Dövizli Fatura Kısmi Tahsilatı")
    # Not: Kasa=USD ve Cari=USD aynı döviz olduğunda record_cari_payment cari hareket kurunu 1.0000 yazar;
    # TL bazlı Kur Farkı motorunun tahsilat günkü gerçek TCMB kurunu (39,2300) baz alması için hareket kurunu güncelliyoruz:
    latest_ch = db.scalar(
        select(CariHareketleri)
        .where(CariHareketleri.belge_no == "TAH-USD-2026-02")
        .order_by(CariHareketleri.id.desc())
    )
    today_rate_row = db.scalar(select(DovizKurlari).where(DovizKurlari.tarih == ref_today))
    if latest_ch is not None and today_rate_row is not None:
        latest_ch.kur_degeri = today_rate_row.usd_satis
        latest_ch.uygulanan_kur = today_rate_row.usd_satis
        safe_commit(db)

    # 4) TEDARİKÇİ ÖDEMELERİ (TL Kasa & KMH Limitli TL Banka — KMH Eksi Bakiye Kullanımını Tetikler!)
    # 4a) TL Kasa'dan Nakliye/Gümrük tedarikçisine kısmi ödeme
    _, errs = record_cari_payment(
        db,
        {
            "islem_turu": "ODEME",
            "cari_id": str(cariler["nakliye_gumruk"].id),
            "kasa_banka_id": str(kasalar["tl_kasa"].id),
            "tarih": (ref_today - timedelta(days=3)).isoformat(),
            "tutar": "85000,00",
            "belge_no": "ODM-KSA-2026-01",
            "aciklama": "ALİAĞA LİMAN GÜMRÜKLEME VE İÇ NAKLİYE KISMİ NAKİT ÖDEMESİ",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "TL Kasa Tedarikçi Ödemesi")

    # 4b) KMH Limitli İş Bankası TL Hesabından (Açılış 250.000 - Kredi Taksiti 95.000 = +155.000 bakiye)
    # Ocak tedarikçisine 300.000 TRY ödeme yaparak bakiyeyi -145.000,00 TRY'ye (500.000 TRY KMH limiti içinde!) çek
    _, errs = record_cari_payment(
        db,
        {
            "islem_turu": "ODEME",
            "cari_id": str(cariler["ocak_tedarikci"].id),
            "kasa_banka_id": str(kasalar["tl_kmh_banka"].id),
            "tarih": (ref_today - timedelta(days=2)).isoformat(),
            "tutar": "300000,00",
            "belge_no": "EFT-KMH-2026-01",
            "aciklama": "TOROS DOĞALTAŞ HAM BLOK ALIŞI BANKA HAVALESİ (KMH LİMİT KULLANIMLI)",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "KMH Limitli Banka Tedarikçi Ödemesi")

    # 5) ÇEK KOÇANI VE ALINAN / VERİLEN ÇEK-SENET KAYITLARI
    kocan, errs = create_cek_kocani(
        db,
        {
            "kasa_banka_hesap_id": str(kasalar["tl_kmh_banka"].id),
            "kocan_adi": "İŞ BANKASI İSCEHİSAR 2026 TİCARİ ÇEK KARNESİ",
            "para_birimi": "TRY",
            "seri_oneki": "ISB",
            "baslangic_no": "0004501",
            "yaprak_sayisi": "25",
            "teslim_alma_tarihi": (ref_today - timedelta(days=60)).isoformat(),
            "aciklama": "Tedarikçi vadeli ödemeleri için 25 yapraklı TL çek koçanı",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Çek Koçanı")
    assert kocan is not None

    # 5a) Alınan Müşteri Çeki (vadesine 2 gün kalmış -> Dashboard yaklaşan çek/senet vade uyarısını tetikler!)
    cek_alinan, errs = create_cek_senet(
        db,
        {
            "evrak_turu": "CEK",
            "yon": "ALINAN",
            "belge_no": "AKB-7784120",
            "kesideci_cari_id": str(cariler["tr_ihracatci"].id),
            "banka_adi": "AKBANK T.A.Ş.",
            "sube_adi": "LEVENT TİCARİ ŞUBE",
            "duzenleme_tarihi": (ref_today - timedelta(days=10)).isoformat(),
            "vade_tarihi": (ref_today + timedelta(days=2)).isoformat(),
            "tutar": "220000,00",
            "para_birimi": "TRY",
            "aciklama": "ANADOLU YAPI YURT İÇİ MERMER SATIŞI MÜŞTERİ ÇEKİ (YAKLAŞAN VADE)",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Alınan Müşteri Çeki")
    assert cek_alinan is not None

    # 5b) Verilen Kendi Çekimiz (Koçandan otomatik sıradaki yaprak ISB0004501)
    cek_verilen, errs = create_cek_senet(
        db,
        {
            "evrak_turu": "CEK",
            "yon": "VERILEN",
            "kasa_banka_hesap_id": str(kasalar["tl_kmh_banka"].id),
            "kocan_id": str(kocan.id),
            "kesideci_cari_id": str(cariler["fason_fabrika"].id),
            "duzenleme_tarihi": (ref_today - timedelta(days=5)).isoformat(),
            "vade_tarihi": (ref_today + timedelta(days=18)).isoformat(),
            "tutar": "165000,00",
            "para_birimi": "TRY",
            "aciklama": "FASON KESİM VE CİLA FATURASI KARŞILIĞI VERİLEN ÇEKİMİZ",
        },
        firma_id=firma_ana.id,
        user_id=muhasebe_user_id,
    )
    _assert_ok(errs, "Verilen Kendi Çekimiz")
    assert cek_verilen is not None

    # 6) KUR FARKI HESAPLAMA VE OTOMATİK KUR FARKI FATURASI KESİMİ
    kf_calc = calculate_kur_farki(
        db,
        firma_id=firma_ana.id,
        cari=cariler["tr_proje_musteri"],
        para_birimi="USD",
        yontem="KAPANAN",
        degerleme_tarihi=ref_today,
        kdv_orani=Decimal("20.00"),
        kdv_modu="HARIC",
    )
    selected_keys = [r["row_key"] for r in kf_calc["rows"]]
    if not selected_keys:
        raise RuntimeError("Kur farkı hesaplamasında eşleşen satır oluşmadı.")

    kf_result, kf_errs = execute_kur_farki_islem(
        db,
        firma_id=firma_ana.id,
        cari_id=cariler["tr_proje_musteri"].id,
        para_birimi="USD",
        yontem="KAPANAN",
        selected_row_keys=selected_keys,
        degerleme_tarihi=ref_today,
        kdv_orani=Decimal("20.00"),
        kdv_modu="HARIC",
        fatura_tarihi=ref_today,
        approve_immediately=True,
        aciklama="10.000,00 USD KISMİ TAHSİLAT LEHTE KUR FARKI FATURASI (38,4500 -> GÜNCEL TCMB)",
        user_id=admin_id,
    )
    _assert_ok(kf_errs, "Kur Farkı Faturası İşleme")
    assert kf_result is not None

    return {
        "avans_tahsilat": avans_tahsilat,
        "avans_iadesi": avans_iadesi,
        "cek_alinan": cek_alinan,
        "cek_verilen": cek_verilen,
        "kur_farki": kf_result,
    }


# ============================================================================
# ÖZET RAPORLAMA VE ANA ÇALIŞTIRICI
# ============================================================================


def collect_record_counts(db: Session) -> dict[str, int]:
    """Her modülde oluşturulan kayıt sayılarını doğrular ve sözlük olarak döndürür."""
    return {
        "Firmalar": int(db.scalar(select(func.count(Firmalar.id))) or 0),
        "Kullanıcılar (RBAC)": int(db.scalar(select(func.count(Kullanicilar.id))) or 0),
        "Döviz Kurları (TCMB)": int(db.scalar(select(func.count(DovizKurlari.id))) or 0),
        "Cariler": int(db.scalar(select(func.count(Cariler.id))) or 0),
        "Depolar": int(db.scalar(select(func.count(Depolar.id))) or 0),
        "Ürün Katalog Kartları": int(db.scalar(select(func.count(Urunler.id))) or 0),
        "Stok Lotları (Blok + Tekil Plaka + Ebatlı)": int(
            db.scalar(select(func.count(StokLotlari.id))) or 0
        ),
        "Stok Hareketleri": int(db.scalar(select(func.count(StokHareketleri.id))) or 0),
        "Stok Maliyet Kalemleri (Landed Cost)": int(
            db.scalar(select(func.count(StokMaliyetKalemleri.id))) or 0
        ),
        "Üretim & Fason Kesim Emirleri": int(
            db.scalar(select(func.count(UretimEmirleri.id))) or 0
        ),
        "Sipariş & Proforma": int(db.scalar(select(func.count(Siparisler.id))) or 0),
        "Sevkiyat & Konteyner": int(db.scalar(select(func.count(Sevkiyatlar.id))) or 0),
        "Satış Faturaları (İhracat/Yurtiçi/İhraç Kayıtlı/Kur Farkı)": int(
            db.scalar(select(func.count(Faturalar.id))) or 0
        ),
        "Gelen Faturalar (Alış & Hizmet)": int(
            db.scalar(select(func.count(GelenFaturalar.id))) or 0
        ),
        "GÇB Kayıtları": int(db.scalar(select(func.count(GcbKayitlari.id))) or 0),
        "Yüklenilen KDV Dağıtım Kalemleri": int(
            db.scalar(select(func.count(YuklenilenKdvKalemleri.id))) or 0
        ),
        "KDV İade Dosyaları": int(db.scalar(select(func.count(KdvIadeDosyalari.id))) or 0),
        "KDV Dönem Kilitleri": int(db.scalar(select(func.count(KdvDonemKilitleri.id))) or 0),
        "Konsinye Kayıtları": int(db.scalar(select(func.count(KonsinyeKayitlari.id))) or 0),
        "Konsinye Kesin Satış Mutabakatları": int(
            db.scalar(select(func.count(KonsinyeSatislari.id))) or 0
        ),
        "Reklamasyon / Credit Note": int(db.scalar(select(func.count(Reklamasyonlar.id))) or 0),
        "Satıştan İade (IADE_GIRIS)": int(db.scalar(select(func.count(SatisIadeleri.id))) or 0),
        "Kasa & Banka Hesapları": int(db.scalar(select(func.count(KasaBanka.id))) or 0),
        "Kasa & Banka Hareketleri": int(
            db.scalar(select(func.count(KasaBankaHareketleri.id))) or 0
        ),
        "Sabit Giderler & Banka Kredisi Tanımı": int(
            db.scalar(select(func.count(SabitGiderler.id))) or 0
        ),
        "Nakit Planlama Kalemleri": int(
            db.scalar(select(func.count(NakitPlanKalemleri.id))) or 0
        ),
        "Avans Tahsilatı": int(
            db.scalar(
                select(func.count(CariHareketleri.id)).where(
                    CariHareketleri.islem_alt_tipi == "AVANS_TAHSILATI"
                )
            )
            or 0
        ),
        "Avans İadesi": int(
            db.scalar(
                select(func.count(CariHareketleri.id)).where(
                    CariHareketleri.islem_alt_tipi == "AVANS_ODEMESI"
                )
            )
            or 0
        ),
        "Çek Koçanları": int(db.scalar(select(func.count(CekKocanlari.id))) or 0),
        "Çek & Senetler": int(db.scalar(select(func.count(CekSenetler.id))) or 0),
        "Kur Farkı Kayıtları": int(
            db.scalar(
                select(func.count(Faturalar.id)).where(Faturalar.fatura_tipi == "KUR_FARKI")
            )
            or 0
        ),
        "Cari Hareketler (Toplam)": int(db.scalar(select(func.count(CariHareketleri.id))) or 0),
        "Cari Firma Bakiyeleri": int(db.scalar(select(func.count(CariFirmaBakiyeleri.id))) or 0),
        "Denetim İzi (Audit Log)": int(db.scalar(select(func.count(DenetimKayitlari.id))) or 0),
    }


def seed_full_demo(*, ref_today: date | None = None) -> dict[str, Any]:
    """Veritabanını temizleyip tüm uçtan uca demo senaryolarını oluşturur."""
    today = ref_today or date.today()
    app = create_app()

    reset_database_preserve_baseline()

    with app.app_context():
        db = SessionLocal()
        try:
            auth_info = setup_companies_and_users(db)
            firma_ana: Firmalar = auth_info["firma_ana"]
            firma_iki: Firmalar = auth_info["firma_iki"]
            users: dict[str, Kullanicilar] = auth_info["users"]

            master = seed_rates_and_master_data(
                db,
                firma_ana=firma_ana,
                firma_iki=firma_iki,
                admin_id=users["admin"].id,
                ref_today=today,
            )

            stock = seed_stock_and_production(
                db,
                firma_ana=firma_ana,
                firma_iki=firma_iki,
                master=master,
                depo_user_id=users["depo"].id,
                ref_today=today,
            )

            sales = seed_sales_shipments_invoices_gcb_and_kdv(
                db,
                firma_ana=firma_ana,
                firma_iki=firma_iki,
                master=master,
                stock=stock,
                satis_user_id=users["satis"].id,
                muhasebe_user_id=users["muhasebe"].id,
                admin_id=users["admin"].id,
                ref_today=today,
            )

            finance = seed_finance_advance_checks_and_fx_diff(
                db,
                firma_ana=firma_ana,
                master=master,
                sales=sales,
                muhasebe_user_id=users["muhasebe"].id,
                admin_id=users["admin"].id,
                ref_today=today,
            )

            counts = collect_record_counts(db)
            kmh_acc = db.get(KasaBanka, master["kasalar"]["tl_kmh_banka"].id)
            tl_kasa = db.get(KasaBanka, master["kasalar"]["tl_kasa"].id)
            usd_kasa = db.get(KasaBanka, master["kasalar"]["usd_kasa"].id)
            eur_banka = db.get(KasaBanka, master["kasalar"]["eur_banka"].id)

            summary = {
                "ref_today": today.isoformat(),
                "firma_ana": f"{firma_ana.kod} ({firma_ana.kisa_kod}) - {firma_ana.unvan}",
                "firma_iki": f"{firma_iki.kod} ({firma_iki.kisa_kod}) - {firma_iki.unvan}",
                "users": [
                    {
                        "username": uname,
                        "db_username": users[uname].kullanici_adi,
                        "ad_soyad": users[uname].ad_soyad,
                        "password": DEMO_PASSWORDS[uname],
                    }
                    for uname in ("admin", "muhasebe", "satis", "depo", "izleyici")
                ],
                "counts": counts,
                "balances": {
                    "tl_kasa": str(tl_kasa.guncel_bakiye) if tl_kasa else "0.00",
                    "usd_kasa": str(usd_kasa.guncel_bakiye) if usd_kasa else "0.00",
                    "eur_banka": str(eur_banka.guncel_bakiye) if eur_banka else "0.00",
                    "tl_kmh_bakiye": str(kmh_acc.guncel_bakiye) if kmh_acc else "0.00",
                    "tl_kmh_limit": str(kmh_acc.kmh_limiti) if kmh_acc else "0.00",
                    "tl_kmh_kullanilabilir": str(kmh_acc.available_funds()) if kmh_acc else "0.00",
                },
                "kilitli_donem": sales["kilit_rec"].donem_etiketi,
                "kur_farki_fatura_no": finance["kur_farki"]["belge_no"],
            }
            return summary
        finally:
            db.close()


def _print_summary(summary: dict[str, Any]) -> None:
    print("\n" + "=" * 78)
    print(" MERMER ERP — TAM SİSTEM SIFIRLAMA & UÇTAN UCA DEMO VERİSİ HAZIR")
    print("=" * 78)
    print(f" Referans Tarih : {summary['ref_today']}")
    print(f" Ana Firma      : {summary['firma_ana']}")
    print(f" 2. Test Firması: {summary['firma_iki']}")
    print("-" * 78)
    print(" KULLANICILAR VE ŞİFRELER:")
    for u in summary["users"]:
        print(f"  - {u['username']:<10} | {u['password']:<16} | {u['ad_soyad']}")
    print("-" * 78)
    print(" OLUŞTURULAN KAYIT SAYILARI:")
    for label, cnt in summary["counts"].items():
        print(f"  - {label:<58}: {cnt:>4}")
    print("-" * 78)
    bal = summary["balances"]
    print(f"  TL Kasa Güncel Bakiye          : {bal['tl_kasa']} TRY")
    print(f"  USD Kasa Güncel Bakiye         : {bal['usd_kasa']} USD")
    print(f"  EUR Banka Güncel Bakiye        : {bal['eur_banka']} EUR")
    print(
        f"  TL Banka (KMH'li) Bakiye       : {bal['tl_kmh_bakiye']} TRY "
        f"(KMH: {bal['tl_kmh_limit']} TRY | Kullanılabilir: {bal['tl_kmh_kullanilabilir']} TRY)"
    )
    print(f"  Kilitli KDV Dönemi             : {summary['kilitli_donem']}")
    print(f"  Üretilen Kur Farkı Faturası    : {summary['kur_farki_fatura_no']}")
    print("=" * 78 + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="MermerERP veritabanını temizler ve uçtan uca gerçekçi demo verisi yükler."
    )
    parser.add_argument(
        "--ref-date",
        default=None,
        help="Opsiyonel referans tarih (YYYY-AA-GG). Boş bırakılırsa bugünün tarihi kullanılır.",
    )
    args = parser.parse_args(argv)
    ref_dt = date.fromisoformat(args.ref_date) if args.ref_date else None
    summary = seed_full_demo(ref_today=ref_dt)
    _print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
