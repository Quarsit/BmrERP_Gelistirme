"""Stok & Depo Yönetimi iş kuralları: BLOK/PLAKA/EBATLI çoklu grup girişi, atomik transferler ve özetler."""

from __future__ import annotations

import logging
import re
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, func, or_, select, text
from sqlalchemy.orm import Session, joinedload

from core.accounting import (
    calculate_tax_breakdown,
    cancel_cari_hareket,
    create_cari_hareket,
    update_cari_hareket,
)
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import apply_for_update, lock_for_update, safe_commit
from core.excel_import import (
    normalize_header_text,
    parse_excluded_slab_numbers_csv,
    parse_mapped_excel_rows,
    parse_optional_start_slab_number,
)
from core.inventory import get_lot_cutting_history, get_lot_order_history
from core.models import (
    PARA_BIRIMLERI,
    URUN_KATEGORILERI,
    CariHareketleri,
    Cariler,
    KdvOranlari,
    Kullanicilar,
    TasCinsleri,
    Urunler,
    YuzeyIslemleri,
)
from core.params import normalize_gtip_input
from core.tcmb import KurBulunamadiError, convert_amount_to_usd, get_usd_conversion_rate
from core.utils import (
    code_upper,
    code_upper_opt,
    format_currency,
    format_input_decimal,
    format_tr_number,
    generate_next_code,
    is_checked,
    parse_decimal,
    tr_upper,
    tr_upper_opt,
)
from modules.stok.models import (
    ALIS_TIPLERI,
    DEPO_TIPLERI,
    FATURA_BEKLEYEN_DURUM,
    FATURA_DURUMLARI,
    FIRE_GEREKCE_ETIKETLERI,
    FIRE_GEREKCE_KODLARI,
    FIYATLANDIRMA_BIRIMLERI,
    HAREKET_TIPLERI,
    LOT_DURUMLARI,
    MALIYET_TURU_ETIKETLERI,
    MALIYET_TURU_KODLARI,
    MONEY_QUANT,
    QTY_QUANT,
    RATE_QUANT,
    STOK_KATEGORILERI,
    STOK_KAYNAKLARI,
    Depolar,
    StokHareketleri,
    StokLotlari,
    StokMaliyetKalemleri,
)

logger = logging.getLogger(__name__)


def list_uretici_tedarikci_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    """Aktif firmaya ait aktif ÜRETİCİ veya TEDARİKÇİ rolüne sahip carileri döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    active_cariler = list(session.scalars(stmt).all())
    filtered = [c for c in active_cariler if c.has_role("ÜRETİCİ") or c.has_role("TEDARİKÇİ")]
    return [c for c in filtered if c.has_role("ÜRETİCİ")] + [
        c for c in filtered if not c.has_role("ÜRETİCİ")
    ]


def list_cost_supplier_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    """Ek maliyet modalı için aktif firma carilerini (tedarikçi/üretici/nakliyeci üstte) döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    active_cariler = list(session.scalars(stmt).all())

    def _is_priority(cari: Cariler) -> bool:
        if cari.has_role("TEDARİKÇİ") or cari.has_role("ÜRETİCİ"):
            return True
        unvan_up = tr_upper(cari.unvan or "")
        return any(kw in unvan_up for kw in ("NAKLİY", "LOJİSTİK", "GÜMRÜK", "FASON"))

    priority = [c for c in active_cariler if _is_priority(c)]
    others = [c for c in active_cariler if not _is_priority(c)]
    return priority + others


def list_active_kdv_oranlari(session: Session) -> list[KdvOranlari]:
    """Merkezi Tanımlamalardaki aktif KDV oranlarını küçükten büyüğe (%0, %1, %10, %20) döndürür."""
    stmt = (
        select(KdvOranlari)
        .where(KdvOranlari.aktif.is_(True))
        .order_by(KdvOranlari.oran.asc(), KdvOranlari.sira_no.asc())
    )
    return list(session.scalars(stmt).all())


def _parse_optional_int(raw: Any, label: str, *, allow_negative: bool = False) -> int:
    text = (str(raw) if raw is not None else "").strip()
    if not text:
        return 0
    try:
        val = int(text)
    except ValueError as exc:
        raise ValueError(f"{label} geçerli bir tam sayı olmalıdır.") from exc
    if not allow_negative and val < 0:
        raise ValueError(f"{label} negatif olamaz.")
    return val


def _parse_optional_fk(raw: Any) -> int | None:
    text = (str(raw) if raw is not None else "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _parse_optional_dim(raw: Any, label: str) -> Decimal | None:
    text = (str(raw) if raw is not None else "").strip()
    if not text:
        return None
    val = parse_decimal(text, decimals=2, allow_negative=False)
    if val <= Decimal("0.00"):
        raise ValueError(f"{label} sıfırdan büyük olmalıdır.")
    return val


def _parse_optional_date(raw: Any, label: str) -> date | None:
    text = (str(raw) if raw is not None else "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} için geçersiz tarih formatı.") from exc


def _resolve_or_create_urun(
    session: Session,
    *,
    kategori: str,
    cinsi: str,
    birim: str,
    yuzey_islemi: str | None = None,
    firma_id: int | None = None,
) -> Urunler:
    """Seçilen (kategori, cinsi, yüzey işlemi, birim) kombinasyonuna ait firma Urunler kartını bulur veya oluşturur."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    kat_upper = tr_upper(kategori)
    cins_upper = tr_upper(cinsi)
    yuzey_upper = tr_upper_opt(yuzey_islemi)
    birim_lower = birim.strip().lower()

    stmt = select(Urunler).where(
        Urunler.kategori == kat_upper,
        Urunler.urun_adi == cins_upper,
        Urunler.birim == birim_lower,
    )
    if resolved_firma is not None:
        stmt = stmt.where(Urunler.firma_id == resolved_firma)
    if yuzey_upper is None:
        stmt = stmt.where(Urunler.yuzey_islemi.is_(None))
    else:
        stmt = stmt.where(Urunler.yuzey_islemi == yuzey_upper)

    existing = session.scalar(stmt.limit(1))
    if existing is not None:
        return existing

    new_code = generate_next_code(
        session, Urunler, "urun_kodu", "URN", width=4, firma_id=resolved_firma
    )
    urun = Urunler(
        firma_id=resolved_firma,
        urun_kodu=new_code,
        urun_adi=cins_upper,
        kategori=kat_upper,
        birim=birim_lower,
        yuzey_islemi=yuzey_upper,
        aktif=True,
    )
    session.add(urun)
    session.flush()
    return urun


# ============================================================================
# 1. DEPO / LOKASYON TANIMLARI
# ============================================================================

def list_depolar(
    session: Session,
    *,
    q: str = "",
    depo_tipi: str = "",
    durum: str = "",
    firma_id: int | None = None,
) -> list[Depolar]:
    stmt = select(Depolar).options(joinedload(Depolar.cari))
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(Depolar.firma_id == resolved_firma)
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                Depolar.depo_kodu.ilike(like),
                Depolar.depo_adi.ilike(like),
            )
        )
    if depo_tipi:
        stmt = stmt.where(Depolar.depo_tipi == depo_tipi)
    if durum == "aktif":
        stmt = stmt.where(Depolar.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(Depolar.aktif.is_(False))

    stmt = stmt.order_by(Depolar.depo_kodu.asc())
    return list(session.scalars(stmt).all())


def validate_and_save_depo(
    session: Session,
    form: dict[str, Any],
    *,
    instance: Depolar | None = None,
    firma_id: int | None = None,
) -> tuple[Depolar | None, list[str]]:
    errors: list[str] = []

    depo_kodu = code_upper(form.get("depo_kodu"))
    depo_adi = tr_upper((form.get("depo_adi") or "").strip())
    depo_tipi = (form.get("depo_tipi") or "").strip()
    cari_id = _parse_optional_fk(form.get("cari_id"))
    aktif = is_checked(form.get("aktif"))

    resolved_firma = (
        firma_id
        if firma_id is not None
        else (instance.firma_id if instance is not None and instance.firma_id is not None else get_active_firma_id())
    )
    if not depo_kodu:
        errors.append("Depo kodu zorunludur.")
    if not depo_adi:
        errors.append("Depo adı zorunludur.")
    if depo_tipi not in DEPO_TIPLERI:
        errors.append("Geçerli bir depo tipi seçiniz.")
    if cari_id is not None:
        cari_obj = session.get(Cariler, cari_id)
        if cari_obj is None:
            errors.append("Seçilen ilişkili cari bulunamadı.")
        elif resolved_firma is not None and cari_obj.firma_id not in (None, resolved_firma):
            errors.append("Seçilen ilişkili cari aktif firmaya ait değil.")

    if errors:
        return None, errors

    if instance is None:
        instance = Depolar()
        if resolved_firma is not None:
            instance.firma_id = resolved_firma
        session.add(instance)

    instance.depo_kodu = depo_kodu
    instance.depo_adi = depo_adi
    instance.depo_tipi = depo_tipi
    instance.cari_id = cari_id
    instance.aktif = aktif

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{depo_kodu}' depo kodu zaten kayıtlı. Lütfen farklı bir kod giriniz.",
    )
    if not ok:
        return None, [err or "Depo kaydı sırasında hata oluştu."]
    return instance, []


# ============================================================================
# 2. STOK LOTLARI — LİSTELEME, KATEGORİ BAZLI ÇOKLU GRUP GİRİŞİ VE DÜZENLEME
# ============================================================================

def list_lotlar(
    session: Session,
    *,
    q: str = "",
    kategori: str = "",
    tas_cinsi_id: str = "",
    depo_id: str = "",
    durum: str = "",
    fatura_durumu: str = "",
    firma_id: int | None = None,
) -> list[StokLotlari]:
    stmt = (
        select(StokLotlari)
        .join(Urunler, StokLotlari.urun_id == Urunler.id)
        .join(Depolar, StokLotlari.depo_id == Depolar.id)
        .options(
            joinedload(StokLotlari.urun),
            joinedload(StokLotlari.depo),
            joinedload(StokLotlari.tedarikci),
        )
    )
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(StokLotlari.firma_id == resolved_firma)
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                StokLotlari.lot_no.ilike(like),
                StokLotlari.ana_lot_kodu.ilike(like),
                StokLotlari.blok_no.ilike(like),
                StokLotlari.bundle_no.ilike(like),
                StokLotlari.kasa_no.ilike(like),
                StokLotlari.cinsi.ilike(like),
                StokLotlari.mense.ilike(like),
                StokLotlari.fatura_no.ilike(like),
                StokLotlari.seleksiyon.ilike(like),
                Urunler.urun_kodu.ilike(like),
                Urunler.urun_adi.ilike(like),
                Depolar.depo_adi.ilike(like),
            )
        )
    if kategori:
        kat_u = tr_upper(kategori.strip())
        stmt = stmt.where(
            or_(StokLotlari.kategori.ilike(kat_u), Urunler.kategori.ilike(kat_u))
        )
    if tas_cinsi_id:
        parsed_tas = _parse_optional_fk(tas_cinsi_id)
        if parsed_tas is not None:
            stmt = stmt.where(StokLotlari.tas_cinsi_id == parsed_tas)
    if depo_id:
        parsed_depo = _parse_optional_fk(depo_id)
        if parsed_depo is not None:
            stmt = stmt.where(StokLotlari.depo_id == parsed_depo)
    if durum:
        stmt = stmt.where(StokLotlari.durum == durum)
    if fatura_durumu:
        fd_clean = fatura_durumu.strip()
        if fd_clean.lower() == "fatura_bekliyor":
            stmt = stmt.where(StokLotlari.fatura_durumu == FATURA_BEKLEYEN_DURUM)
        else:
            stmt = stmt.where(StokLotlari.fatura_durumu == tr_upper(fd_clean))

    stmt = stmt.order_by(desc(StokLotlari.id))
    return list(session.scalars(stmt).all())


def _reserve_next_lot_number(session: Session) -> int:
    """LOT-XXXX dizisi için mevcut en yüksek sıra numarasını (PostgreSQL'de transaction kilidiyle) döndürür."""
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": "seq:stok_lotlari:lot_no:LOT"},
        )
    pattern = re.compile(r"^LOT-(\d+)$", re.IGNORECASE)
    existing = session.scalars(select(StokLotlari.lot_no).where(StokLotlari.lot_no.ilike("LOT-%"))).all()
    max_num = 0
    for code in existing:
        if not code:
            continue
        match = pattern.match(code.strip())
        if match:
            num = int(match.group(1))
            if num > max_num:
                max_num = num
    return max_num


def create_structured_stock_entry(
    session: Session,
    form: dict[str, Any],
    *,
    groups: list[dict[str, Any]] | None = None,
    firma_id: int | None = None,
) -> tuple[list[StokLotlari], list[str]]:
    """Kategori bazlı (BLOK, PLAKA, EBATLI) akıllı stok girişi.

    PLAKA ve EBATLI kategorilerinde birden fazla ölçü/kasa satırını tek atomik transaction
    içinde stoğa ve stok hareketlerine kaydeder.
    """
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()

    kategori = tr_upper((form.get("kategori") or "").strip())
    if kategori not in STOK_KATEGORILERI:
        errors.append("Geçerli bir stok kategorisi seçiniz (BLOK, PLAKA veya EBATLI).")

    depo_id = _parse_optional_fk(form.get("depo_id"))
    depo = session.get(Depolar, depo_id) if depo_id is not None else None
    if depo is None:
        errors.append("Depo seçimi zorunludur.")
    elif resolved_firma is not None and depo.firma_id not in (None, resolved_firma):
        errors.append("Seçilen depo aktif firmaya ait değil.")

    uretici_id = _parse_optional_fk(form.get("uretici_id") or form.get("tedarikci_id"))
    if uretici_id is not None:
        uretici_cari = session.get(Cariler, uretici_id)
        if uretici_cari is None:
            errors.append("Seçilen üretici / tedarikçi carisi bulunamadı.")
        elif resolved_firma is not None and uretici_cari.firma_id not in (None, resolved_firma):
            errors.append("Seçilen üretici / tedarikçi carisi aktif firmaya ait değil.")
        elif not (uretici_cari.has_role("ÜRETİCİ") or uretici_cari.has_role("TEDARİKÇİ")):
            errors.append("Seçilen cari ÜRETİCİ veya TEDARİKÇİ rolüne sahip olmalıdır.")

    # Dinamik Taş Cinsi
    tas_cinsi_id = _parse_optional_fk(form.get("tas_cinsi_id"))
    tas_cinsi_obj = session.get(TasCinsleri, tas_cinsi_id) if tas_cinsi_id is not None else None
    cinsi = tas_cinsi_obj.ad if tas_cinsi_obj is not None else tr_upper((form.get("cinsi") or "").strip())
    if not cinsi:
        errors.append("Taş cinsi seçimi zorunludur.")

    # Dinamik Yüzey İşlemi (PLAKA & EBATLI için)
    yuzey_id = _parse_optional_fk(form.get("yuzey_islemi_id"))
    yuzey_obj = session.get(YuzeyIslemleri, yuzey_id) if yuzey_id is not None else None
    yuzey_ad = (
        yuzey_obj.ad
        if yuzey_obj is not None
        else tr_upper_opt(form.get("yuzey_islemi"))
    )
    if kategori in ("PLAKA", "EBATLI") and not yuzey_ad:
        errors.append(f"{kategori} girişi için Özellik (Yüzey İşlemi) seçimi zorunludur.")

    mense = tr_upper_opt(form.get("mense"))
    blok_no = code_upper_opt(form.get("blok_no"))
    kasa_no = code_upper_opt(form.get("kasa_no"))
    seleksiyon = tr_upper_opt(form.get("seleksiyon"))
    gtip_kodu = normalize_gtip_input(form.get("gtip_kodu"))
    notlar = tr_upper_opt(form.get("notlar"))

    alis_tipi = tr_upper((form.get("alis_tipi") or "YURT İÇİ (KDV'Lİ)").strip())
    if alis_tipi not in ALIS_TIPLERI:
        errors.append("Geçerli bir alış tipi seçiniz.")

    para_birimi = code_upper(form.get("para_birimi") or "TRY")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir döviz cinsi seçiniz.")

    fatura_durumu = tr_upper((form.get("fatura_durumu") or FATURA_DURUMLARI[0]).strip())
    if fatura_durumu not in FATURA_DURUMLARI:
        errors.append("Geçerli bir fatura durumu seçiniz.")

    fatura_no = code_upper_opt(form.get("fatura_no"))
    fatura_tarihi: date | None = None
    try:
        fatura_tarihi = _parse_optional_date(form.get("fatura_tarihi"), "Fatura Tarihi")
    except ValueError as exc:
        errors.append(str(exc))

    giris_tarihi = date.today()
    try:
        parsed_giris = _parse_optional_date(form.get("giris_tarihi"), "Giriş Tarihi")
        if parsed_giris is not None:
            giris_tarihi = parsed_giris
    except ValueError as exc:
        errors.append(str(exc))

    alis_fiyati = Decimal("0.00")
    try:
        alis_fiyati = parse_decimal(
            form.get("alis_fiyati") if form.get("alis_fiyati") is not None else form.get("birim_maliyet"),
            decimals=2,
            default=Decimal("0.00"),
            allow_negative=False,
        )
    except ValueError as exc:
        errors.append(f"Alış Fiyatı: {exc}")

    nakliye_dahil = is_checked(form.get("nakliye_dahil"))
    kdv_dahil = is_checked(form.get("kdv_dahil"))

    # Yurt içi KDV'li alışlarda KDV oranını belirle (KDV dahilse stoğa yalnızca KDV hariç net tutar işlenir)
    if alis_tipi == "YURT İÇİ (KDV'Lİ)":
        raw_kdv_oran = (
            str(form.get("kdv_orani")) if form.get("kdv_orani") is not None else ""
        ).strip()
        if raw_kdv_oran != "":
            try:
                alis_kdv_orani = parse_decimal(raw_kdv_oran, decimals=2, allow_negative=False)
                if alis_kdv_orani < Decimal("0.00") or alis_kdv_orani > Decimal("100.00"):
                    errors.append("KDV oranı %0 ile %100 arasında olmalıdır.")
                    alis_kdv_orani = Decimal("20.00")
            except ValueError as exc:
                errors.append(f"KDV Oranı: {exc}")
                alis_kdv_orani = Decimal("20.00")
        else:
            default_kdv_obj = session.scalar(
                select(KdvOranlari)
                .where(KdvOranlari.aktif.is_(True), KdvOranlari.varsayilan.is_(True))
                .limit(1)
            )
            alis_kdv_orani = (
                Decimal(default_kdv_obj.oran).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                if default_kdv_obj is not None
                else Decimal("20.00")
            )
    else:
        alis_kdv_orani = Decimal("0.00")
        kdv_dahil = False

    # Stoğun birim maliyetine her zaman KDV hariç net birim fiyat işlenir
    if alis_fiyati > Decimal("0.00") and kdv_dahil and alis_kdv_orani > Decimal("0.00"):
        net_alis_fiyati, _, _ = calculate_tax_breakdown(
            alis_fiyati,
            alis_kdv_orani,
            kdv_dahil=True,
        )
    else:
        net_alis_fiyati = alis_fiyati

    kaynak: str | None = None
    if kategori in ("PLAKA", "EBATLI"):
        kaynak = tr_upper((form.get("kaynak") or "SATIN ALMA").strip())
        if kaynak not in STOK_KAYNAKLARI:
            errors.append("Geçerli bir kaynak seçiniz (ÜRETİM veya SATIN ALMA).")

    if errors or depo is None:
        return [], errors

    # Kullanıcı tanımlı Birim Ağırlık (Ton/m³): formda gönderildiyse zorunlu (> 0);
    # sessizce sabit bir katsayı tahmin edilmez.
    birim_agirlik: Decimal | None = None
    if "birim_agirlik" in form:
        raw_ba = str(form.get("birim_agirlik") or "").strip()
        if not raw_ba:
            errors.append("Birim Ağırlık (Ton/m³) zorunludur; boş bırakılamaz.")
        else:
            try:
                birim_agirlik = parse_decimal(raw_ba, decimals=2, allow_negative=False)
                if birim_agirlik <= Decimal("0.00"):
                    errors.append("Birim Ağırlık (Ton/m³) sıfırdan büyük olmalıdır.")
            except ValueError as exc:
                errors.append(f"Birim Ağırlık (Ton/m³): {exc}")
    elif (
        tas_cinsi_obj is not None
        and tas_cinsi_obj.ozgul_agirlik is not None
        and Decimal(tas_cinsi_obj.ozgul_agirlik) > Decimal("0.00")
    ):
        birim_agirlik = Decimal(tas_cinsi_obj.ozgul_agirlik).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    if errors:
        return [], errors

    batch_alis_items: list[tuple[StokLotlari, StokMaliyetKalemleri]] = []

    # Yeni/güncellenen lot için ALIS maliyet satırını (KDV hariç net maliyet + konsolide cari hazırlığı) oluşturan yardımcı
    def _record_initial_alis_cost(lot_obj: StokLotlari, tx_date: date) -> None:
        raw_total = (alis_fiyati * (lot_obj.mevcut_miktar or Decimal("0.000"))).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if raw_total <= Decimal("0.00"):
            return
        net_tutar, kdv_tutari, brut_tutar = calculate_tax_breakdown(
            raw_total,
            alis_kdv_orani,
            kdv_dahil=kdv_dahil,
        )
        eff_date = lot_obj.effective_alis_fatura_tarihi or tx_date
        kur_val, _ = get_usd_conversion_rate(session, eff_date, lot_obj.para_birimi)
        # Stoğun giydirilmiş maliyetine YALNIZCA KDV hariç net_tutar yansır
        usd_val = convert_amount_to_usd(net_tutar, lot_obj.para_birimi, kur_val)

        cost_item = StokMaliyetKalemleri(
            firma_id=lot_obj.firma_id,
            stok_lot_id=lot_obj.id,
            maliyet_turu="ALIS",
            aciklama=f"{lot_obj.kategori or 'STOK'} ALIŞ MALİYETİ ({lot_obj.display_code})",
            belge_no=lot_obj.effective_alis_fatura_no or lot_obj.display_code,
            islem_tarihi=eff_date,
            tutar=raw_total,
            para_birimi=lot_obj.para_birimi,
            kur_degeri=kur_val,
            usd_karsiligi=usd_val,
            tedarikci_cari_id=lot_obj.tedarikci_cari_id or lot_obj.tedarikci_id,
            kdv_orani=alis_kdv_orani,
            kdv_dahil=kdv_dahil,
            net_tutar=net_tutar,
            kdv_tutari=kdv_tutari,
            brut_tutar=brut_tutar,
            cari_hareket_id=None,
        )
        session.add(cost_item)
        session.flush()
        batch_alis_items.append((lot_obj, cost_item))

    def _finalize_batch_alis_cari() -> None:
        """Toplu stok girişindeki tüm alış kalemleri için tedarikçi carisine TEK konsolide hareket yazar."""
        if not batch_alis_items or kaynak == "ÜRETİM":
            return
        first_lot, first_ci = batch_alis_items[0]
        supplier_id = first_lot.tedarikci_cari_id or first_lot.tedarikci_id
        if supplier_id is None or first_lot.fatura_durumu == FATURA_BEKLEYEN_DURUM:
            return
        total_brut = sum(
            (Decimal(ci.brut_tutar or Decimal("0.00")) for _, ci in batch_alis_items),
            Decimal("0.00"),
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if total_brut <= Decimal("0.00"):
            return

        lots_in_batch = [lot_obj for lot_obj, _ in batch_alis_items]
        range_summary = _format_lot_range_summary(lots_in_batch)
        ftr_ref = first_lot.effective_alis_fatura_no
        ftr_part = f" [Ftr: {ftr_ref}]" if ftr_ref else ""
        kat_lbl = first_lot.kategori or "STOK"
        ch = create_cari_hareket(
            session,
            firma_id=first_lot.firma_id,
            cari_id=supplier_id,
            tarih=first_ci.islem_tarihi,
            hareket_tipi="ALIS_FATURASI",
            belge_no=ftr_ref or first_lot.display_code,
            aciklama=f"{range_summary} - {kat_lbl} Alış Faturası{ftr_part}"[:300],
            para_birimi=first_lot.para_birimi,
            borc=Decimal("0.00"),
            alacak=total_brut,
            kur_degeri=first_ci.kur_degeri,
            kaynak_modul="stok_alis",
            kaynak_id=first_ci.id,
        )
        for _, ci in batch_alis_items:
            ci.cari_hareket_id = ch.id
        session.flush()

    created_lots: list[StokLotlari] = []
    hareket_tipi = "Üretim Girişi" if kaynak == "ÜRETİM" else "Giriş / Satınalma"

    try:
        next_lot_seq = _reserve_next_lot_number(session)

        if kategori == "BLOK":
            fiyat_birimi = tr_upper((form.get("fiyatlandirma_birimi") or "TON").strip())
            if fiyat_birimi not in FIYATLANDIRMA_BIRIMLERI:
                errors.append("Blok için geçerli bir fiyatlandırma birimi seçiniz (TON, M3, ADET).")

            tonaj: Decimal | None = None
            raw_tonaj = (form.get("tonaj") or "").strip()
            if raw_tonaj:
                try:
                    tonaj = parse_decimal(raw_tonaj, decimals=3, allow_negative=False)
                except ValueError as exc:
                    errors.append(f"Tonaj: {exc}")

            boy_cm: Decimal | None = None
            yukseklik_cm: Decimal | None = None
            genislik_cm: Decimal | None = None
            for field_key, label in (
                ("boy_cm", "Boy (cm)"),
                ("yukseklik_cm", "Yükseklik (cm)"),
                ("genislik_cm", "Genişlik (cm)"),
            ):
                try:
                    val = _parse_optional_dim(form.get(field_key), label)
                    if field_key == "boy_cm":
                        boy_cm = val
                    elif field_key == "yukseklik_cm":
                        yukseklik_cm = val
                    else:
                        genislik_cm = val
                except ValueError as exc:
                    errors.append(str(exc))

            hacim_m3: Decimal | None = None
            if boy_cm is not None and yukseklik_cm is not None and genislik_cm is not None:
                hacim_m3 = StokLotlari.calculate_blok_volume_m3(boy_cm, yukseklik_cm, genislik_cm)
            elif (form.get("hacim_m3") or "").strip():
                try:
                    hacim_m3 = parse_decimal(form.get("hacim_m3"), decimals=3, allow_negative=False)
                except ValueError as exc:
                    errors.append(f"Hacim (m³): {exc}")

            # Kullanıcı tonaj girmediyse hacim × kullanıcı birim ağırlığından otomatik hesapla
            if tonaj is None and hacim_m3 is not None and birim_agirlik is not None:
                tonaj = (hacim_m3 * birim_agirlik).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

            blok_agirlik_kg: Decimal | None = None
            if tonaj is not None and tonaj > Decimal("0.000"):
                blok_agirlik_kg = (tonaj * Decimal("1000")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            elif hacim_m3 is not None and birim_agirlik is not None:
                blok_agirlik_kg = (hacim_m3 * birim_agirlik * Decimal("1000")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )

            if fiyat_birimi == "TON":
                unit_code = "ton"
                miktar = tonaj if tonaj is not None else Decimal("0.000")
                if miktar <= Decimal("0.000"):
                    errors.append("Fiyatlandırma birimi TON seçildiğinde geçerli bir Tonaj girilmelidir.")
            elif fiyat_birimi == "M3":
                unit_code = "m3"
                miktar = hacim_m3 if hacim_m3 is not None else Decimal("0.000")
                if miktar <= Decimal("0.000"):
                    errors.append("Fiyatlandırma birimi M3 seçildiğinde Boy, Yükseklik ve Genişlik girilmelidir.")
            else:
                unit_code = "adet"
                miktar = Decimal("1.000")

            if errors:
                return [], errors

            urun = _resolve_or_create_urun(
                session,
                kategori="BLOK",
                cinsi=cinsi,
                birim=unit_code,
                yuzey_islemi="HAM",
                firma_id=resolved_firma,
            )
            next_lot_seq += 1
            lot_no = f"LOT-{next_lot_seq:04d}"

            lot = StokLotlari(
                firma_id=resolved_firma,
                lot_no=lot_no,
                urun_id=urun.id,
                depo_id=depo.id,
                tedarikci_id=uretici_id,
                tedarikci_cari_id=uretici_id,
                kategori="BLOK",
                cinsi=cinsi,
                tas_cinsi_id=tas_cinsi_obj.id if tas_cinsi_obj else None,
                yuzey_islemi="HAM",
                mense=mense,
                mensei=mense[:80] if mense else None,
                blok_no=blok_no,
                alis_tipi=alis_tipi,
                fiyatlandirma_birimi=fiyat_birimi,
                seleksiyon=seleksiyon,
                gtip_kodu=gtip_kodu,
                en_cm=genislik_cm,
                boy_cm=boy_cm,
                yukseklik_cm=yukseklik_cm,
                tonaj=tonaj,
                hacim_m3=hacim_m3,
                birim_agirlik=birim_agirlik,
                agirlik_kg=blok_agirlik_kg,
                adet=1,
                mevcut_miktar=miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
                birim_maliyet=net_alis_fiyati,
                para_birimi=para_birimi,
                fatura_durumu=fatura_durumu,
                fatura_no=fatura_no,
                fatura_tarihi=fatura_tarihi,
                alis_fatura_no=fatura_no,
                alis_fatura_tarihi=fatura_tarihi,
                nakliye_dahil=nakliye_dahil,
                kdv_dahil=kdv_dahil,
                durum="Stokta",
                notlar=notlar,
            )
            lot.validate_quantity_constraints()
            session.add(lot)
            session.flush()
            _record_initial_alis_cost(lot, giris_tarihi)

            session.add(
                StokHareketleri(
                    firma_id=resolved_firma,
                    tarih=giris_tarihi,
                    hareket_tipi="Giriş / Satınalma",
                    lot_id=lot.id,
                    urun_id=urun.id,
                    kaynak_depo_id=None,
                    hedef_depo_id=depo.id,
                    miktar=lot.mevcut_miktar,
                    birim_fiyat=net_alis_fiyati,
                    aciklama=f"BLOK GİRİŞİ ({blok_no or lot_no})",
                )
            )
            created_lots.append(lot)

        elif kategori == "PLAKA":
            row_list = groups or []
            if not row_list:
                errors.append("En az bir plaka ölçü grubu satırı giriniz.")

            parsed_rows: list[dict[str, Any]] = []
            for idx, row in enumerate(row_list, start=1):
                try:
                    boy = parse_decimal(row.get("boy_cm"), decimals=2, allow_negative=False)
                    yuk = parse_decimal(row.get("yukseklik_cm"), decimals=2, allow_negative=False)
                    kal = parse_decimal(row.get("kalinlik_cm"), decimals=2, allow_negative=False)
                    adet = _parse_optional_int(row.get("adet"), f"Satır {idx} Adet")
                    m2 = StokLotlari.calculate_plaka_m2(boy, yuk, adet)
                    if kal <= Decimal("0.00"):
                        raise ValueError("Kalınlık sıfırdan büyük olmalıdır.")
                    parsed_rows.append(
                        {
                            "boy_cm": boy,
                            "yukseklik_cm": yuk,
                            "kalinlik_cm": kal,
                            "adet": adet,
                            "plaka_baslangic_no": tr_upper_opt(row.get("plaka_baslangic_no")),
                            "miktar_m2": m2,
                        }
                    )
                except (ValueError, TypeError) as exc:
                    errors.append(f"Plaka Satırı #{idx}: {exc}")

            if errors:
                return [], errors

            urun = _resolve_or_create_urun(
                session,
                kategori="PLAKA",
                cinsi=cinsi,
                birim="m2",
                yuzey_islemi=yuzey_ad,
                firma_id=resolved_firma,
            )

            # Seri tekil plaka üretimi (K6490-01 .. K6490-11, her biri adet=1)
            def _extract_start_seq(raw_val: str | None) -> int | None:
                if not raw_val:
                    return None
                m = re.search(r"(\d+)$", str(raw_val).strip())
                return int(m.group(1)) if m and int(m.group(1)) > 0 else None

            global_start = _extract_start_seq(form.get("plaka_baslangic_no"))
            if global_start is None and parsed_rows:
                global_start = _extract_start_seq(parsed_rows[0].get("plaka_baslangic_no"))
            seq = global_start if global_start is not None else 1

            if blok_no:
                ana_lot_kodu = blok_no
            else:
                next_lot_seq += 1
                ana_lot_kodu = f"LOT-{next_lot_seq:04d}"

            total_slabs = sum(int(r["adet"]) for r in parsed_rows)
            pad = max(2, len(str(seq + total_slabs - 1)))
            existing_codes = set(
                session.scalars(
                    select(StokLotlari.lot_no).where(
                        StokLotlari.lot_no.ilike(f"{ana_lot_kodu}-%")
                    )
                ).all()
            )

            for r in parsed_rows:
                single_m2 = StokLotlari.calculate_plaka_m2(r["boy_cm"], r["yukseklik_cm"], 1)
                single_kg = (
                    StokLotlari.calculate_slab_weight_kg(
                        r["boy_cm"], r["yukseklik_cm"], r["kalinlik_cm"], birim_agirlik
                    )
                    if birim_agirlik is not None
                    else None
                )
                for _ in range(int(r["adet"])):
                    while f"{ana_lot_kodu}-{seq:0{pad}d}" in existing_codes:
                        seq += 1
                    lot_no = f"{ana_lot_kodu}-{seq:0{pad}d}"
                    existing_codes.add(lot_no)

                    lot = StokLotlari(
                        firma_id=resolved_firma,
                        lot_no=lot_no,
                        ana_lot_kodu=ana_lot_kodu,
                        plaka_sira_no=seq,
                        urun_id=urun.id,
                        depo_id=depo.id,
                        tedarikci_id=uretici_id,
                        tedarikci_cari_id=uretici_id,
                        kategori="PLAKA",
                        cinsi=cinsi,
                        tas_cinsi_id=tas_cinsi_obj.id if tas_cinsi_obj else None,
                        yuzey_islemi=yuzey_ad,
                        yuzey_islemi_id=yuzey_obj.id if yuzey_obj else None,
                        mense=mense,
                        mensei=mense[:80] if mense else None,
                        blok_no=blok_no,
                        plaka_baslangic_no=r["plaka_baslangic_no"] or str(seq),
                        kaynak=kaynak,
                        alis_tipi=alis_tipi,
                        fiyatlandirma_birimi="M2",
                        seleksiyon=seleksiyon,
                gtip_kodu=gtip_kodu,
                        boy_cm=r["boy_cm"],
                        yukseklik_cm=r["yukseklik_cm"],
                        kalinlik_cm=r["kalinlik_cm"],
                        adet=1,
                        mevcut_miktar=single_m2,
                        birim_agirlik=birim_agirlik,
                        agirlik_kg=single_kg,
                        birim_maliyet=net_alis_fiyati,
                        para_birimi=para_birimi,
                        fatura_durumu=fatura_durumu,
                        fatura_no=fatura_no,
                        fatura_tarihi=fatura_tarihi,
                        alis_fatura_no=fatura_no,
                        alis_fatura_tarihi=fatura_tarihi,
                        nakliye_dahil=nakliye_dahil,
                        kdv_dahil=kdv_dahil,
                        durum="Stokta",
                        notlar=notlar,
                    )
                    lot.validate_quantity_constraints()
                    session.add(lot)
                    session.flush()
                    _record_initial_alis_cost(lot, giris_tarihi)

                    session.add(
                        StokHareketleri(
                            firma_id=resolved_firma,
                            tarih=giris_tarihi,
                            hareket_tipi=hareket_tipi,
                            lot_id=lot.id,
                            urun_id=urun.id,
                            kaynak_depo_id=None,
                            hedef_depo_id=depo.id,
                            miktar=lot.mevcut_miktar,
                            birim_fiyat=net_alis_fiyati,
                            aciklama=f"TEKİL PLAKA GİRİŞİ ({lot_no})",
                        )
                    )
                    created_lots.append(lot)
                    seq += 1

        elif kategori == "EBATLI":
            row_list = groups or []
            if not row_list:
                errors.append("En az bir ebatlı kasa grubu satırı giriniz.")

            parsed_rows = []
            for idx, row in enumerate(row_list, start=1):
                try:
                    boy = parse_decimal(row.get("boy_cm"), decimals=2, allow_negative=False)
                    yuk = parse_decimal(row.get("yukseklik_cm"), decimals=2, allow_negative=False)
                    kal = parse_decimal(row.get("kalinlik_cm"), decimals=2, allow_negative=False)
                    kasa_adedi = _parse_optional_int(row.get("kasa_adedi"), f"Satır {idx} Kasa Adedi")
                    kasa_ici_adet = _parse_optional_int(
                        row.get("kasa_ici_adet"), f"Satır {idx} Kasa İçi Adet"
                    )
                    m2 = StokLotlari.calculate_ebatli_m2(boy, yuk, kasa_ici_adet, kasa_adedi)
                    if kal <= Decimal("0.00"):
                        raise ValueError("Kalınlık sıfırdan büyük olmalıdır.")
                    parsed_rows.append(
                        {
                            "boy_cm": boy,
                            "yukseklik_cm": yuk,
                            "kalinlik_cm": kal,
                            "kasa_adedi": kasa_adedi,
                            "kasa_ici_adet": kasa_ici_adet,
                            "toplam_adet": kasa_adedi * kasa_ici_adet,
                            "miktar_m2": m2,
                        }
                    )
                except (ValueError, TypeError) as exc:
                    errors.append(f"Ebatlı Satırı #{idx}: {exc}")

            if errors:
                return [], errors

            urun = _resolve_or_create_urun(
                session,
                kategori="EBATLI",
                cinsi=cinsi,
                birim="m2",
                yuzey_islemi=yuzey_ad,
                firma_id=resolved_firma,
            )

            for r in parsed_rows:
                next_lot_seq += 1
                lot_no = f"LOT-{next_lot_seq:04d}"
                ebat_kg = (
                    (
                        r["miktar_m2"]
                        * (r["kalinlik_cm"] / Decimal("100"))
                        * birim_agirlik
                        * Decimal("1000")
                    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    if birim_agirlik is not None
                    else None
                )
                lot = StokLotlari(
                    firma_id=resolved_firma,
                    lot_no=lot_no,
                    urun_id=urun.id,
                    depo_id=depo.id,
                    tedarikci_id=uretici_id,
                    tedarikci_cari_id=uretici_id,
                    kategori="EBATLI",
                    cinsi=cinsi,
                    tas_cinsi_id=tas_cinsi_obj.id if tas_cinsi_obj else None,
                    yuzey_islemi=yuzey_ad,
                    yuzey_islemi_id=yuzey_obj.id if yuzey_obj else None,
                    mense=mense,
                    mensei=mense[:80] if mense else None,
                    kasa_no=kasa_no,
                    kaynak=kaynak,
                    alis_tipi=alis_tipi,
                    fiyatlandirma_birimi="M2",
                    seleksiyon=seleksiyon,
                gtip_kodu=gtip_kodu,
                    boy_cm=r["boy_cm"],
                    yukseklik_cm=r["yukseklik_cm"],
                    kalinlik_cm=r["kalinlik_cm"],
                    adet=r["toplam_adet"],
                    kasa_adedi=r["kasa_adedi"],
                    kasa_ici_adet=r["kasa_ici_adet"],
                    mevcut_miktar=r["miktar_m2"],
                    birim_agirlik=birim_agirlik,
                    agirlik_kg=ebat_kg,
                    birim_maliyet=net_alis_fiyati,
                    para_birimi=para_birimi,
                    fatura_durumu=fatura_durumu,
                    fatura_no=fatura_no,
                    fatura_tarihi=fatura_tarihi,
                    alis_fatura_no=fatura_no,
                    alis_fatura_tarihi=fatura_tarihi,
                    nakliye_dahil=nakliye_dahil,
                    kdv_dahil=kdv_dahil,
                    durum="Stokta",
                    notlar=notlar,
                )
                lot.validate_quantity_constraints()
                session.add(lot)
                session.flush()
                _record_initial_alis_cost(lot, giris_tarihi)

                session.add(
                    StokHareketleri(
                        firma_id=resolved_firma,
                        tarih=giris_tarihi,
                        hareket_tipi=hareket_tipi,
                        lot_id=lot.id,
                        urun_id=urun.id,
                        kaynak_depo_id=None,
                        hedef_depo_id=depo.id,
                        miktar=lot.mevcut_miktar,
                        birim_fiyat=net_alis_fiyati,
                        aciklama=f"EBATLI GİRİŞİ ({kasa_no or lot_no} / {r['kasa_adedi']} KASA)",
                    )
                )
                created_lots.append(lot)

        _finalize_batch_alis_cari()
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        return [], [str(exc)]

    try:
        if created_lots:
            log_audit(
                session,
                modul="STOK",
                islem_turu="OLUSTURMA",
                belge_kodu=(
                    created_lots[0].display_code
                    if len(created_lots) == 1
                    else f"{created_lots[0].display_code} .. {created_lots[-1].display_code}"
                ),
                gerekce=f"{kategori} stok girişi ({len(created_lots)} kayıt)",
                sonraki={
                    "kategori": kategori,
                    "adet": len(created_lots),
                    "depo": depo.depo_adi if depo else None,
                    "cinsi": cinsi,
                },
            )
    except ValueError as exc:
        logger.warning("Stok girişi denetim kaydı yazılamadı: %s", exc)

    ok, err = safe_commit(session)
    if not ok:
        return [], [err or "Stok girişi kaydedilemedi."]
    return created_lots, []


def validate_and_save_lot(
    session: Session,
    form: dict[str, Any],
    *,
    instance: StokLotlari | None = None,
) -> tuple[StokLotlari | None, list[str]]:
    """Tekil lot oluşturur veya mevcut lot kartını günceller (geriye dönük uyumlu + TR büyük harf)."""
    errors: list[str] = []

    lot_no = code_upper(form.get("lot_no"))
    urun_id = _parse_optional_fk(form.get("urun_id"))
    depo_id = _parse_optional_fk(form.get("depo_id"))
    tedarikci_id = _parse_optional_fk(form.get("tedarikci_id"))
    seleksiyon = tr_upper_opt(form.get("seleksiyon"))
    para_birimi = tr_upper((form.get("para_birimi") or "TRY").strip())
    durum = (form.get("durum") or "Stokta").strip()
    notlar = tr_upper_opt(form.get("notlar"))

    if not lot_no:
        errors.append("Lot / Blok / Kasa numarası zorunludur.")

    resolved_firma = (
        instance.firma_id
        if instance is not None and instance.firma_id is not None
        else get_active_firma_id()
    )

    urun = session.get(Urunler, urun_id) if urun_id is not None else None
    if urun is None:
        errors.append("Geçerli bir ürün kartı seçiniz.")
    elif resolved_firma is not None and urun.firma_id not in (None, resolved_firma):
        errors.append("Seçilen ürün kartı aktif firmaya ait değil.")

    depo = session.get(Depolar, depo_id) if depo_id is not None else None
    if depo is None:
        errors.append("Geçerli bir depo seçiniz.")
    elif resolved_firma is not None and depo.firma_id not in (None, resolved_firma):
        errors.append("Seçilen depo aktif firmaya ait değil.")

    if tedarikci_id is not None:
        tedarikci_cari = session.get(Cariler, tedarikci_id)
        if tedarikci_cari is None:
            errors.append("Seçilen üretici / tedarikçi carisi bulunamadı.")
        elif resolved_firma is not None and tedarikci_cari.firma_id not in (None, resolved_firma):
            errors.append("Seçilen üretici / tedarikçi carisi aktif firmaya ait değil.")
        elif not (tedarikci_cari.has_role("ÜRETİCİ") or tedarikci_cari.has_role("TEDARİKÇİ")):
            errors.append("Seçilen cari ÜRETİCİ veya TEDARİKÇİ rolüne sahip olmalıdır.")

    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz.")
    if durum not in LOT_DURUMLARI:
        errors.append("Geçerli bir stok durumu seçiniz.")

    en_cm: Decimal | None = None
    boy_cm: Decimal | None = None
    yukseklik_cm: Decimal | None = None
    kalinlik_cm: Decimal | None = None
    for key, label in (
        ("en_cm", "En / Genişlik (cm)"),
        ("boy_cm", "Boy (cm)"),
        ("yukseklik_cm", "Yükseklik (cm)"),
        ("kalinlik_cm", "Kalınlık (cm)"),
    ):
        try:
            val = _parse_optional_dim(form.get(key), label)
            if key == "en_cm":
                en_cm = val
            elif key == "boy_cm":
                boy_cm = val
            elif key == "yukseklik_cm":
                yukseklik_cm = val
            else:
                kalinlik_cm = val
        except ValueError as exc:
            errors.append(str(exc))

    adet = 0
    try:
        adet = _parse_optional_int(form.get("adet"), "Plaka / Parça Adedi")
    except ValueError as exc:
        errors.append(str(exc))

    mevcut_miktar = Decimal("0.000")
    try:
        mevcut_miktar = parse_decimal(
            form.get("mevcut_miktar"),
            decimals=3,
            allow_negative=True,
        )
        StokLotlari.validate_quantity_value(mevcut_miktar)
    except (ValueError, TypeError) as exc:
        errors.append(f"Mevcut Miktar: {exc}")

    birim_maliyet = Decimal("0.00")
    try:
        birim_maliyet = parse_decimal(
            form.get("birim_maliyet"),
            decimals=2,
            default=Decimal("0.00"),
            allow_negative=False,
        )
    except ValueError as exc:
        errors.append(f"Birim Maliyet: {exc}")

    acilis_tipi = (form.get("acilis_hareket_tipi") or "Giriş / Satınalma").strip()
    if acilis_tipi not in ("Giriş / Satınalma", "Üretim Girişi"):
        acilis_tipi = "Giriş / Satınalma"

    giris_tarihi = date.today()
    try:
        parsed_giris = _parse_optional_date(form.get("giris_tarihi"), "Giriş Tarihi")
        if parsed_giris is not None:
            giris_tarihi = parsed_giris
    except ValueError as exc:
        errors.append(str(exc))

    fatura_tarihi: date | None = None
    try:
        fatura_tarihi = _parse_optional_date(form.get("fatura_tarihi"), "Fatura Tarihi")
    except ValueError as exc:
        errors.append(str(exc))

    if errors or urun is None or depo is None:
        return None, errors

    is_new = instance is None
    if not is_new and instance is not None:
        locked_instance = lock_for_update(session, StokLotlari, instance.id)
        if locked_instance is None:
            session.rollback()
            return None, ["Stok lot kaydı bulunamadı."]
        instance = locked_instance
    old_miktar = (
        instance.mevcut_miktar
        if (instance is not None and instance.mevcut_miktar is not None)
        else Decimal("0.000")
    )

    if is_new:
        instance = StokLotlari()
        resolved_firma = get_active_firma_id()
        if resolved_firma is not None:
            instance.firma_id = resolved_firma
        session.add(instance)

    instance.lot_no = lot_no
    instance.urun_id = urun.id
    instance.depo_id = depo.id
    instance.tedarikci_id = tedarikci_id
    instance.tedarikci_cari_id = tedarikci_id
    instance.kategori = tr_upper(urun.kategori)
    instance.cinsi = tr_upper(form.get("cinsi") or urun.urun_adi)
    instance.yuzey_islemi = tr_upper_opt(form.get("yuzey_islemi") or urun.yuzey_islemi)
    mense_clean = tr_upper_opt(form.get("mense") or form.get("mensei"))
    instance.mense = mense_clean
    instance.mensei = mense_clean[:80] if mense_clean else None
    instance.blok_no = code_upper_opt(form.get("blok_no"))
    instance.kasa_no = code_upper_opt(form.get("kasa_no"))
    instance.plaka_baslangic_no = code_upper_opt(form.get("plaka_baslangic_no"))
    instance.fatura_durumu = tr_upper_opt(form.get("fatura_durumu"))
    fatura_no_clean = code_upper_opt(form.get("fatura_no") or form.get("alis_fatura_no"))
    instance.fatura_no = fatura_no_clean
    instance.alis_fatura_no = fatura_no_clean
    instance.fatura_tarihi = fatura_tarihi
    instance.alis_fatura_tarihi = fatura_tarihi
    if form.get("alis_tipi"):
        alis_tipi_val = tr_upper(form.get("alis_tipi", "").strip())
        if alis_tipi_val in ALIS_TIPLERI:
            instance.alis_tipi = alis_tipi_val
    if "nakliye_dahil" in form or not is_new:
        instance.nakliye_dahil = is_checked(form.get("nakliye_dahil"))
    if "kdv_dahil" in form or not is_new:
        instance.kdv_dahil = is_checked(form.get("kdv_dahil"))
    if "fatura_islendi" in form or not is_new:
        instance.fatura_islendi = is_checked(form.get("fatura_islendi"))
    instance.seleksiyon = seleksiyon
    if "gtip_kodu" in form:
        instance.gtip_kodu = normalize_gtip_input(form.get("gtip_kodu"))
    instance.en_cm = en_cm
    instance.boy_cm = boy_cm
    instance.yukseklik_cm = yukseklik_cm
    instance.kalinlik_cm = kalinlik_cm
    instance.adet = adet
    instance.mevcut_miktar = mevcut_miktar
    instance.birim_maliyet = birim_maliyet
    instance.para_birimi = para_birimi
    instance.durum = durum
    instance.notlar = notlar

    try:
        instance.validate_quantity_constraints()
        session.flush()

        if is_new and mevcut_miktar > Decimal("0.000"):
            session.add(
                StokHareketleri(
                    firma_id=instance.firma_id,
                    tarih=giris_tarihi,
                    hareket_tipi=acilis_tipi,
                    lot_id=instance.id,
                    urun_id=urun.id,
                    kaynak_depo_id=None,
                    hedef_depo_id=depo.id,
                    miktar=mevcut_miktar,
                    birim_fiyat=birim_maliyet,
                    aciklama=f"LOT AÇILIŞ GİRİŞİ ({lot_no})",
                )
            )
        elif not is_new and mevcut_miktar != old_miktar:
            delta = (mevcut_miktar - old_miktar).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            session.add(
                StokHareketleri(
                    firma_id=instance.firma_id,
                    tarih=date.today(),
                    hareket_tipi="Sayım Düzeltme",
                    lot_id=instance.id,
                    urun_id=urun.id,
                    kaynak_depo_id=depo.id if delta < Decimal("0.000") else None,
                    hedef_depo_id=depo.id if delta > Decimal("0.000") else None,
                    miktar=delta,
                    birim_fiyat=birim_maliyet,
                    aciklama=f"LOT KARTI ÜZERİNDEN MİKTAR DÜZELTMESİ ({lot_no})",
                )
            )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{lot_no}' lot numarası zaten kayıtlı. Lütfen benzersiz bir numara giriniz.",
    )
    if not ok:
        return None, [err or "Stok lot kaydı sırasında hata oluştu."]
    return instance, []


# ============================================================================
# 3. STOK HAREKETLERİ & DEPOLAR ARASI TRANSFER / FASON GÖNDERİM
# ============================================================================

def _generate_split_lot_no(session: Session, parent_lot_no: str) -> str:
    """Kısmi transferlerde benzersiz alt-lot numarası üretir (ör. LOT-0001-T1, LOT-0001-T2)."""
    base = tr_upper(parent_lot_no.strip())
    pattern = re.compile(rf"^{re.escape(base)}-T(\d+)$", re.IGNORECASE)
    existing = session.scalars(
        select(StokLotlari.lot_no).where(StokLotlari.lot_no.ilike(f"{base}-T%"))
    ).all()

    max_idx = 0
    for code in existing:
        match = pattern.match((code or "").strip())
        if match:
            idx = int(match.group(1))
            if idx > max_idx:
                max_idx = idx
    return f"{base}-T{max_idx + 1}"


def list_hareketler(
    session: Session,
    *,
    q: str = "",
    hareket_tipi: str = "",
    depo_id: str = "",
    baslangic: str = "",
    bitis: str = "",
    firma_id: int | None = None,
) -> list[StokHareketleri]:
    stmt = (
        select(StokHareketleri)
        .join(StokLotlari, StokHareketleri.lot_id == StokLotlari.id)
        .join(Urunler, StokHareketleri.urun_id == Urunler.id)
        .options(
            joinedload(StokHareketleri.lot),
            joinedload(StokHareketleri.urun),
            joinedload(StokHareketleri.kaynak_depo),
            joinedload(StokHareketleri.hedef_depo),
        )
    )
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(StokHareketleri.firma_id == resolved_firma)
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                StokLotlari.lot_no.ilike(like),
                StokLotlari.blok_no.ilike(like),
                StokLotlari.ana_lot_kodu.ilike(like),
                StokLotlari.kasa_no.ilike(like),
                StokHareketleri.belge_no.ilike(like),
                Urunler.urun_kodu.ilike(like),
                Urunler.urun_adi.ilike(like),
                StokHareketleri.aciklama.ilike(like),
            )
        )
    if hareket_tipi:
        stmt = stmt.where(StokHareketleri.hareket_tipi == hareket_tipi)
    if depo_id:
        parsed_depo = _parse_optional_fk(depo_id)
        if parsed_depo is not None:
            stmt = stmt.where(
                or_(
                    StokHareketleri.kaynak_depo_id == parsed_depo,
                    StokHareketleri.hedef_depo_id == parsed_depo,
                )
            )
    if baslangic:
        try:
            stmt = stmt.where(StokHareketleri.tarih >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(StokHareketleri.tarih <= date.fromisoformat(bitis))
        except ValueError:
            pass

    stmt = stmt.order_by(desc(StokHareketleri.tarih), desc(StokHareketleri.id))
    return list(session.scalars(stmt).all())


def create_stok_hareketi(
    session: Session,
    form: dict[str, Any],
    *,
    allow_cost_override: bool = True,
) -> tuple[StokHareketleri | None, StokLotlari | None, list[str]]:
    """Stok hareketini ve lot güncellemesini (kısmi transfer alt-lotu dahil) tek transaction içinde yürütür."""
    errors: list[str] = []

    hareket_tipi = (form.get("hareket_tipi") or "").strip()
    if hareket_tipi not in HAREKET_TIPLERI:
        errors.append("Geçerli bir stok hareket tipi seçiniz.")

    raw_tarih = (form.get("tarih") or "").strip()
    tarih = date.today()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz hareket tarihi formatı.")

    resolved_firma = get_active_firma_id()
    lot_id = _parse_optional_fk(form.get("lot_id"))
    lot = lock_for_update(session, StokLotlari, lot_id) if lot_id is not None else None
    if lot is None:
        errors.append("Geçerli bir stok lotu seçiniz.")
    elif resolved_firma is not None and lot.firma_id not in (None, resolved_firma):
        errors.append("Seçilen stok lotu aktif firmaya ait değil.")
    elif (
        hareket_tipi in ("Çıkış / Sevkiyat", "Depolar Arası Transfer", "Fasona Gönderim")
        and lot.durum in ("Sevk Edildi", "Tükendi (Kesildi)", "Tükendi (Fire)", "Kesimde", "Rezerve")
    ):
        errors.append(
            f"'{lot.durum}' durumundaki lot üzerinde '{hareket_tipi}' işlemi yapılamaz."
        )

    allow_neg_input = hareket_tipi == "Sayım Düzeltme"
    miktar = Decimal("0.000")
    try:
        miktar = parse_decimal(form.get("miktar"), decimals=3, allow_negative=allow_neg_input)
        if miktar == Decimal("0.000"):
            errors.append("Hareket miktarı sıfır olamaz.")
        elif not allow_neg_input and miktar <= Decimal("0.000"):
            errors.append("Hareket miktarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Miktar: {exc}")

    birim_fiyat = Decimal("0.00")
    is_inbound = hareket_tipi in ("Giriş / Satınalma", "Üretim Girişi")
    try:
        raw_fiyat = form.get("birim_fiyat")
        if allow_cost_override and is_inbound and raw_fiyat is not None and str(raw_fiyat).strip() != "":
            birim_fiyat = parse_decimal(raw_fiyat, decimals=2, allow_negative=False)
        elif lot is not None:
            birim_fiyat = lot.birim_maliyet
    except ValueError as exc:
        errors.append(f"Birim Fiyat: {exc}")

    transfer_adet = 0
    try:
        transfer_adet = _parse_optional_int(form.get("transfer_adet"), "Transfer Adedi")
    except ValueError as exc:
        errors.append(str(exc))

    hedef_depo: Depolar | None = None
    is_transfer = hareket_tipi in ("Depolar Arası Transfer", "Fasona Gönderim")
    if is_transfer:
        hedef_depo_id = _parse_optional_fk(form.get("hedef_depo_id"))
        hedef_depo = session.get(Depolar, hedef_depo_id) if hedef_depo_id is not None else None
        if hedef_depo is None:
            errors.append("Transfer ve fason gönderimi için hedef depo seçilmesi zorunludur.")
        elif not hedef_depo.aktif:
            errors.append("Pasif bir depoya transfer yapılamaz.")
        elif resolved_firma is not None and hedef_depo.firma_id not in (None, resolved_firma):
            errors.append("Seçilen hedef depo aktif firmaya ait değil.")
        elif lot is not None and hedef_depo.id == lot.depo_id:
            errors.append("Kaynak depo ile hedef depo aynı olamaz.")

    aciklama = tr_upper_opt(form.get("aciklama"))
    belge_no = code_upper_opt(form.get("belge_no"))

    if errors or lot is None:
        return None, None, errors

    kaynak_depo_id: int | None = None
    hedef_depo_id_val: int | None = None
    child_lot: StokLotlari | None = None

    try:
        if hareket_tipi in ("Giriş / Satınalma", "Üretim Girişi"):
            hedef_depo_id_val = lot.depo_id
            lot.apply_quantity_change(miktar)
            if lot.durum == "Sevk Edildi" and lot.mevcut_miktar > Decimal("0.000"):
                lot.durum = "Stokta"

        elif hareket_tipi == "Çıkış / Sevkiyat":
            kaynak_depo_id = lot.depo_id
            lot.apply_quantity_change(-miktar)
            if lot.mevcut_miktar == Decimal("0.000"):
                lot.durum = "Sevk Edildi"

        elif hareket_tipi == "Sayım Düzeltme":
            lot.apply_quantity_change(miktar)
            if miktar > Decimal("0.000"):
                hedef_depo_id_val = lot.depo_id
                if lot.durum == "Sevk Edildi":
                    lot.durum = "Stokta"
            else:
                kaynak_depo_id = lot.depo_id
                if lot.mevcut_miktar == Decimal("0.000"):
                    lot.durum = "Sevk Edildi"

        elif is_transfer and hedef_depo is not None:
            kaynak_depo_id = lot.depo_id
            hedef_depo_id_val = hedef_depo.id

            if miktar > lot.mevcut_miktar:
                raise ValueError(
                    f"Transfer miktarı ({miktar}) mevcut lot miktarını ({lot.mevcut_miktar}) aşamaz."
                )

            target_status = (
                "Fason Kesimde"
                if (hareket_tipi == "Fasona Gönderim" or hedef_depo.depo_tipi == "Fason Atölye")
                else "Stokta"
            )

            if miktar == lot.mevcut_miktar:
                lot.depo_id = hedef_depo.id
                lot.durum = target_status
            else:
                if transfer_adet > lot.adet:
                    raise ValueError(
                        f"Transfer adedi ({transfer_adet}) mevcut lot adedini ({lot.adet}) aşamaz."
                    )
                lot.apply_quantity_change(-miktar)
                if transfer_adet > 0:
                    lot.adet -= transfer_adet

                split_code = _generate_split_lot_no(session, lot.lot_no)
                child_lot = StokLotlari(
                    firma_id=lot.firma_id,
                    lot_no=split_code,
                    urun_id=lot.urun_id,
                    depo_id=hedef_depo.id,
                    tedarikci_id=lot.tedarikci_id,
                    kategori=lot.kategori,
                    cinsi=lot.cinsi,
                    tas_cinsi_id=lot.tas_cinsi_id,
                    yuzey_islemi=lot.yuzey_islemi,
                    yuzey_islemi_id=lot.yuzey_islemi_id,
                    mense=lot.mense,
                    blok_no=lot.blok_no,
                    kasa_no=lot.kasa_no,
                    plaka_baslangic_no=lot.plaka_baslangic_no,
                    kaynak=lot.kaynak,
                    alis_tipi=lot.alis_tipi,
                    fiyatlandirma_birimi=lot.fiyatlandirma_birimi,
                    seleksiyon=lot.seleksiyon,
                    en_cm=lot.en_cm,
                    boy_cm=lot.boy_cm,
                    yukseklik_cm=lot.yukseklik_cm,
                    kalinlik_cm=lot.kalinlik_cm,
                    adet=transfer_adet,
                    mevcut_miktar=miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
                    birim_maliyet=lot.birim_maliyet,
                    para_birimi=lot.para_birimi,
                    fatura_durumu=lot.fatura_durumu,
                    fatura_no=lot.fatura_no,
                    fatura_tarihi=lot.fatura_tarihi,
                    nakliye_dahil=lot.nakliye_dahil,
                    kdv_dahil=lot.kdv_dahil,
                    durum=target_status,
                    notlar=f"KAYNAK LOT: {lot.lot_no}" + (f" — {aciklama}" if aciklama else ""),
                )
                child_lot.validate_quantity_constraints()
                session.add(child_lot)
                session.flush()

                split_note = f"KISMİ TRANSFER -> ALT LOT: {split_code}"
                aciklama = f"{aciklama} ({split_note})" if aciklama else split_note

        hareket = StokHareketleri(
            firma_id=lot.firma_id,
            tarih=tarih,
            belge_no=belge_no,
            hareket_tipi=hareket_tipi,
            lot_id=lot.id,
            urun_id=lot.urun_id,
            kaynak_depo_id=kaynak_depo_id,
            hedef_depo_id=hedef_depo_id_val,
            miktar=miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
            birim_fiyat=birim_fiyat.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            aciklama=aciklama,
        )
        session.add(hareket)
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, None, [err or "Stok hareketi kaydedilemedi."]
    return hareket, child_lot, []


_HAREKET_BELGE_PREFIXES: dict[str, str] = {
    "Depolar Arası Transfer": "TRN",
    "Fasona Gönderim": "FSN",
    "Çıkış / Sevkiyat": "SVK",
    "Giriş / Satınalma": "GRS",
    "Üretim Girişi": "URT",
    "Sayım Düzeltme": "SYM",
    "FIRE": "FIR",
}


def generate_next_hareket_belge_no(
    session: Session,
    *,
    hareket_tipi: str,
    tarih: date | None = None,
    firma_id: int | None = None,
) -> str:
    """Çok kalemli sevkiyat/transfer işlemleri için günlük sıralı belge no üretir (örn. TRN-20261213-01)."""
    prefix = _HAREKET_BELGE_PREFIXES.get(hareket_tipi, "HRK")
    target_date = tarih or date.today()
    stem = f"{prefix}-{target_date.strftime('%Y%m%d')}-"

    stmt = select(StokHareketleri.belge_no).where(StokHareketleri.belge_no.ilike(f"{stem}%"))
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(StokHareketleri.firma_id == resolved_firma)

    existing = session.scalars(stmt).all()
    max_seq = 0
    for code in existing:
        if not code:
            continue
        cleaned = code.strip().upper()
        if not cleaned.startswith(stem):
            continue
        tail = cleaned[len(stem) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{stem}{max_seq + 1:02d}"


def create_bulk_stock_movements(
    session: Session,
    form: dict[str, Any],
    *,
    items: list[dict[str, Any]],
    firma_id: int | None = None,
    allow_cost_override: bool = True,
) -> tuple[list[StokHareketleri], list[StokLotlari], str, list[str]]:
    """Birden fazla kategori ve lotu tek ortak belge_no ile atomik transaction içinde işler.

    Herhangi bir satırda bakiye, depo veya durum hatası oluşursa tüm işlem rollback edilir.
    """
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()

    hareket_tipi = (form.get("hareket_tipi") or "").strip()
    if hareket_tipi not in HAREKET_TIPLERI:
        errors.append("Geçerli bir stok hareket tipi seçiniz.")

    raw_tarih = (form.get("tarih") or "").strip()
    tarih = date.today()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz işlem tarihi formatı.")

    kaynak_depo_id = _parse_optional_fk(form.get("kaynak_depo_id"))
    kaynak_depo: Depolar | None = None
    if kaynak_depo_id is not None:
        kaynak_depo = session.get(Depolar, kaynak_depo_id)
        if kaynak_depo is None:
            errors.append("Seçilen kaynak depo bulunamadı.")
        elif (
            resolved_firma is not None
            and kaynak_depo.firma_id is not None
            and kaynak_depo.firma_id != resolved_firma
        ):
            errors.append("Seçilen kaynak depo aktif firmaya ait değil.")

    is_transfer = hareket_tipi in ("Depolar Arası Transfer", "Fasona Gönderim")
    hedef_depo: Depolar | None = None
    if is_transfer:
        hedef_depo_id = _parse_optional_fk(form.get("hedef_depo_id"))
        hedef_depo = session.get(Depolar, hedef_depo_id) if hedef_depo_id is not None else None
        if hedef_depo is None:
            errors.append("Transfer ve fason gönderimi için hedef depo seçilmesi zorunludur.")
        elif not hedef_depo.aktif:
            errors.append("Pasif bir depoya transfer yapılamaz.")
        elif (
            resolved_firma is not None
            and hedef_depo.firma_id is not None
            and hedef_depo.firma_id != resolved_firma
        ):
            errors.append("Seçilen hedef depo aktif firmaya ait değil.")
        elif kaynak_depo is not None and hedef_depo.id == kaynak_depo.id:
            errors.append("Kaynak depo ile hedef depo aynı olamaz.")

    if not items:
        errors.append("Sevkiyat / hareket listesine en az bir stok kalemi eklemelisiniz.")

    belge_no_custom = code_upper_opt(form.get("belge_no"))
    base_aciklama = tr_upper_opt(form.get("aciklama"))
    allow_neg_input = hareket_tipi == "Sayım Düzeltme"

    if errors:
        return [], [], "", errors

    belge_no = belge_no_custom or generate_next_hareket_belge_no(
        session,
        hareket_tipi=hareket_tipi,
        tarih=tarih,
        firma_id=resolved_firma,
    )

    # 1. Aşama: Tüm kalemleri ön-doğrula (hiçbir mutasyon yapmadan)
    prepared: list[dict[str, Any]] = []
    seen_lot_ids: set[int] = set()

    for idx, raw_item in enumerate(items, start=1):
        lot_id = _parse_optional_fk(raw_item.get("lot_id"))
        lot = session.get(StokLotlari, lot_id) if lot_id is not None else None
        if lot is None:
            errors.append(f"Kalem #{idx}: Seçilen stok lotu bulunamadı.")
            continue
        if lot.id in seen_lot_ids:
            errors.append(
                f"Kalem #{idx} ({lot.lot_no}): Aynı stok lotu sevkiyat listesinde birden fazla kez yer alamaz."
            )
            continue
        seen_lot_ids.add(lot.id)

        if (
            resolved_firma is not None
            and lot.firma_id is not None
            and lot.firma_id != resolved_firma
        ):
            errors.append(f"Kalem #{idx} ({lot.lot_no}): Stok lotu aktif firmaya ait değil.")
            continue

        if (
            kaynak_depo is not None
            and hareket_tipi in ("Depolar Arası Transfer", "Fasona Gönderim", "Çıkış / Sevkiyat")
            and lot.depo_id != kaynak_depo.id
        ):
            errors.append(
                f"Kalem #{idx} ({lot.lot_no}): Lot seçili kaynak depoda ({kaynak_depo.depo_adi}) değil."
            )
            continue

        if is_transfer and hedef_depo is not None and lot.depo_id == hedef_depo.id:
            errors.append(
                f"Kalem #{idx} ({lot.lot_no}): Kaynak depo ile hedef depo aynı olamaz."
            )
            continue

        is_single_slab = (lot.kategori or "").upper() == "PLAKA" and int(lot.adet or 0) == 1
        raw_miktar = raw_item.get("miktar")
        miktar = Decimal("0.000")
        if (raw_miktar is None or str(raw_miktar).strip() == "") and is_single_slab:
            miktar = (lot.mevcut_miktar or Decimal("0.000")).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )
        else:
            try:
                miktar = parse_decimal(raw_miktar, decimals=3, allow_negative=allow_neg_input)
            except ValueError as exc:
                errors.append(f"Kalem #{idx} ({lot.lot_no}) Miktar: {exc}")
                continue

        if miktar == Decimal("0.000"):
            errors.append(f"Kalem #{idx} ({lot.lot_no}): Hareket miktarı sıfır olamaz.")
            continue
        if not allow_neg_input and miktar <= Decimal("0.000"):
            errors.append(f"Kalem #{idx} ({lot.lot_no}): Hareket miktarı sıfırdan büyük olmalıdır.")
            continue

        cur_qty = (lot.mevcut_miktar or Decimal("0.000")).quantize(
            QTY_QUANT, rounding=ROUND_HALF_UP
        )
        if is_single_slab and hareket_tipi in (
            "Depolar Arası Transfer",
            "Fasona Gönderim",
            "Çıkış / Sevkiyat",
        ):
            if miktar != cur_qty:
                errors.append(
                    f"Kalem #{idx} ({lot.lot_no}): Tekil plaka kısmi bölünemez; tam miktar ({cur_qty}) taşınmalıdır."
                )
                continue

        if is_transfer and miktar > cur_qty:
            errors.append(
                f"Kalem #{idx} ({lot.lot_no}): Transfer miktarı ({miktar}) mevcut lot miktarını ({cur_qty}) aşamaz."
            )
            continue
        if hareket_tipi == "Çıkış / Sevkiyat" and miktar > cur_qty:
            errors.append(
                f"Kalem #{idx} ({lot.lot_no}): Çıkış miktarı ({miktar}) mevcut lot miktarını ({cur_qty}) aşamaz."
            )
            continue
        if hareket_tipi == "Sayım Düzeltme" and (cur_qty + miktar) < Decimal("0.000"):
            errors.append(
                f"Kalem #{idx} ({lot.lot_no}): Stok lot miktarı sıfırın altına düşemez."
            )
            continue

        transfer_adet = 0
        try:
            transfer_adet = _parse_optional_int(
                raw_item.get("transfer_adet"), f"Kalem #{idx} Transfer Adedi"
            )
        except ValueError as exc:
            errors.append(f"Kalem #{idx} ({lot.lot_no}): {exc}")
            continue
        if is_transfer and miktar < cur_qty and transfer_adet > int(lot.adet or 0):
            errors.append(
                f"Kalem #{idx} ({lot.lot_no}): Transfer adedi ({transfer_adet}) mevcut adedi ({lot.adet}) aşamaz."
            )
            continue

        birim_fiyat = lot.birim_maliyet or Decimal("0.00")
        is_inbound = hareket_tipi in ("Giriş / Satınalma", "Üretim Girişi")
        raw_fiyat = raw_item.get("birim_fiyat")
        if (
            allow_cost_override
            and is_inbound
            and raw_fiyat is not None
            and str(raw_fiyat).strip() != ""
        ):
            try:
                birim_fiyat = parse_decimal(raw_fiyat, decimals=2, allow_negative=False)
            except ValueError as exc:
                errors.append(f"Kalem #{idx} ({lot.lot_no}) Birim Fiyat: {exc}")
                continue

        prepared.append(
            {
                "lot": lot,
                "miktar": miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
                "transfer_adet": transfer_adet,
                "birim_fiyat": birim_fiyat.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            }
        )

    if errors or not prepared:
        return [], [], "", errors or ["Geçerli hareket kalemi bulunamadı."]

    # 2. Aşama: Tek atomik veritabanı transaction'ı içinde tüm kalemleri uygula
    created_hareketler: list[StokHareketleri] = []
    created_children: list[StokLotlari] = []

    try:
        locked_lots: dict[int, StokLotlari] = {}
        for lid in sorted({int(entry["lot"].id) for entry in prepared}):
            locked = lock_for_update(session, StokLotlari, lid)
            if locked is None:
                raise ValueError(f"Stok lotu (ID: {lid}) bulunamadı.")
            locked_lots[lid] = locked

        for entry in prepared:
            lot = locked_lots[int(entry["lot"].id)]
            miktar = entry["miktar"]
            transfer_adet = entry["transfer_adet"]
            birim_fiyat = entry["birim_fiyat"]

            # Faz 2: kilit altında depo_id, durum, adet ve is_single_slab kurallarını yeniden doğrula
            if (
                kaynak_depo is not None
                and hareket_tipi in ("Depolar Arası Transfer", "Fasona Gönderim", "Çıkış / Sevkiyat")
                and lot.depo_id != kaynak_depo.id
            ):
                raise ValueError(
                    f"({lot.lot_no}): Lot seçili kaynak depoda ({kaynak_depo.depo_adi}) değil."
                )
            if (
                hareket_tipi in ("Çıkış / Sevkiyat", "Depolar Arası Transfer", "Fasona Gönderim")
                and lot.durum in ("Sevk Edildi", "Tükendi (Kesildi)", "Tükendi (Fire)", "Kesimde", "Rezerve")
            ):
                raise ValueError(
                    f"({lot.lot_no}): '{lot.durum}' durumundaki lot üzerinde '{hareket_tipi}' işlemi yapılamaz."
                )
            cur_qty = (lot.mevcut_miktar or Decimal("0.000")).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )
            is_single_slab = (lot.kategori or "").upper() == "PLAKA" and int(lot.adet or 0) == 1
            if is_transfer and hedef_depo is not None and lot.depo_id == hedef_depo.id:
                raise ValueError(
                    f"({lot.lot_no}): Kaynak depo ile hedef depo aynı olamaz."
                )
            if (
                is_single_slab
                and hareket_tipi
                in ("Depolar Arası Transfer", "Fasona Gönderim", "Çıkış / Sevkiyat")
                and miktar != cur_qty
            ):
                raise ValueError(
                    f"({lot.lot_no}): Tekil plaka kısmi bölünemez; tam miktar ({cur_qty}) taşınmalıdır."
                )
            if is_transfer and miktar > cur_qty:
                raise ValueError(
                    f"({lot.lot_no}): Transfer miktarı ({miktar}) mevcut lot miktarını ({cur_qty}) aşamaz."
                )
            if hareket_tipi == "Çıkış / Sevkiyat" and miktar > cur_qty:
                raise ValueError(
                    f"({lot.lot_no}): Çıkış miktarı ({miktar}) mevcut lot miktarını ({cur_qty}) aşamaz."
                )
            if hareket_tipi == "Sayım Düzeltme" and (cur_qty + miktar) < Decimal("0.000"):
                raise ValueError(
                    f"({lot.lot_no}): Stok lot miktarı sıfırın altına düşemez."
                )
            if is_transfer and miktar < cur_qty and transfer_adet > int(lot.adet or 0):
                raise ValueError(
                    f"({lot.lot_no}): Transfer adedi ({transfer_adet}) mevcut adedi ({lot.adet}) aşamaz."
                )

            item_kaynak_depo_id: int | None = None
            item_hedef_depo_id: int | None = None
            item_aciklama = base_aciklama

            if hareket_tipi in ("Giriş / Satınalma", "Üretim Girişi"):
                item_hedef_depo_id = lot.depo_id
                lot.apply_quantity_change(miktar)
                if lot.durum == "Sevk Edildi" and lot.mevcut_miktar > Decimal("0.000"):
                    lot.durum = "Stokta"

            elif hareket_tipi == "Çıkış / Sevkiyat":
                item_kaynak_depo_id = lot.depo_id
                lot.apply_quantity_change(-miktar)
                if lot.mevcut_miktar == Decimal("0.000"):
                    lot.durum = "Sevk Edildi"

            elif hareket_tipi == "Sayım Düzeltme":
                lot.apply_quantity_change(miktar)
                if miktar > Decimal("0.000"):
                    item_hedef_depo_id = lot.depo_id
                    if lot.durum == "Sevk Edildi":
                        lot.durum = "Stokta"
                else:
                    item_kaynak_depo_id = lot.depo_id
                    if lot.mevcut_miktar == Decimal("0.000"):
                        lot.durum = "Sevk Edildi"

            elif is_transfer and hedef_depo is not None:
                item_kaynak_depo_id = lot.depo_id
                item_hedef_depo_id = hedef_depo.id
                target_status = (
                    "Fason Kesimde"
                    if (
                        hareket_tipi == "Fasona Gönderim"
                        or hedef_depo.depo_tipi == "Fason Atölye"
                    )
                    else "Stokta"
                )

                if miktar == lot.mevcut_miktar:
                    lot.depo_id = hedef_depo.id
                    lot.durum = target_status
                else:
                    lot.apply_quantity_change(-miktar)
                    if transfer_adet > 0:
                        lot.adet -= transfer_adet

                    split_code = _generate_split_lot_no(session, lot.lot_no)
                    child_lot = StokLotlari(
                        firma_id=lot.firma_id,
                        lot_no=split_code,
                        urun_id=lot.urun_id,
                        depo_id=hedef_depo.id,
                        tedarikci_id=lot.tedarikci_id,
                        kategori=lot.kategori,
                        cinsi=lot.cinsi,
                        tas_cinsi_id=lot.tas_cinsi_id,
                        yuzey_islemi=lot.yuzey_islemi,
                        yuzey_islemi_id=lot.yuzey_islemi_id,
                        mense=lot.mense,
                        blok_no=lot.blok_no,
                        kasa_no=lot.kasa_no,
                        plaka_baslangic_no=lot.plaka_baslangic_no,
                        kaynak=lot.kaynak,
                        alis_tipi=lot.alis_tipi,
                        fiyatlandirma_birimi=lot.fiyatlandirma_birimi,
                        seleksiyon=lot.seleksiyon,
                        en_cm=lot.en_cm,
                        boy_cm=lot.boy_cm,
                        yukseklik_cm=lot.yukseklik_cm,
                        kalinlik_cm=lot.kalinlik_cm,
                        adet=transfer_adet,
                        mevcut_miktar=miktar,
                        birim_maliyet=lot.birim_maliyet,
                        para_birimi=lot.para_birimi,
                        fatura_durumu=lot.fatura_durumu,
                        fatura_no=lot.fatura_no,
                        fatura_tarihi=lot.fatura_tarihi,
                        nakliye_dahil=lot.nakliye_dahil,
                        kdv_dahil=lot.kdv_dahil,
                        durum=target_status,
                        notlar=f"KAYNAK LOT: {lot.lot_no}"
                        + (f" — {base_aciklama}" if base_aciklama else ""),
                    )
                    child_lot.validate_quantity_constraints()
                    session.add(child_lot)
                    session.flush()
                    created_children.append(child_lot)

                    split_note = f"KISMİ TRANSFER -> ALT LOT: {split_code}"
                    item_aciklama = (
                        f"{base_aciklama} ({split_note})" if base_aciklama else split_note
                    )

            hareket = StokHareketleri(
                firma_id=lot.firma_id,
                tarih=tarih,
                belge_no=belge_no,
                hareket_tipi=hareket_tipi,
                lot_id=lot.id,
                urun_id=lot.urun_id,
                kaynak_depo_id=item_kaynak_depo_id,
                hedef_depo_id=item_hedef_depo_id,
                miktar=miktar,
                birim_fiyat=birim_fiyat,
                aciklama=item_aciklama,
            )
            session.add(hareket)
            created_hareketler.append(hareket)

        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return [], [], "", [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return [], [], "", [err or "Toplu stok hareketi kaydedilemedi."]
    return created_hareketler, created_children, belge_no, []


# ============================================================================
# 4. KATEGORİ, ÜRÜN VE DEPO BAZLI STOK ÖZETLERİ
# ============================================================================

def get_stock_summary(
    session: Session,
    lotlar: list[StokLotlari] | None = None,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    """Stoktaki aktif lotlar üzerinden kategori ve depo bazlı m², ton, m³, adet ve maliyet özetini hesaplar."""
    if lotlar is None:
        stmt = (
            select(StokLotlari)
            .options(joinedload(StokLotlari.urun), joinedload(StokLotlari.depo))
            .where(
                StokLotlari.mevcut_miktar > Decimal("0.000"),
                StokLotlari.durum.notin_(("Sevk Edildi", "Tükendi (Kesildi)")),
            )
        )
        resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
        if resolved_firma is not None:
            stmt = stmt.where(StokLotlari.firma_id == resolved_firma)
        lotlar = list(session.scalars(stmt).all())
    else:
        lotlar = [
            lot
            for lot in lotlar
            if (lot.mevcut_miktar or Decimal("0.000")) > Decimal("0.000")
            and lot.durum not in ("Sevk Edildi", "Tükendi (Kesildi)")
        ]

    total_m2 = Decimal("0.000")
    total_ton = Decimal("0.000")
    total_m3 = Decimal("0.000")
    total_adet = 0
    total_value_by_currency: dict[str, Decimal] = {}

    by_category: dict[str, dict[str, Any]] = {
        kat: {
            "lots": 0,
            "m2": Decimal("0.000"),
            "ton": Decimal("0.000"),
            "m3": Decimal("0.000"),
            "adet": 0,
            "value_by_currency": {},
        }
        for kat in URUN_KATEGORILERI
    }
    by_depo_map: dict[int, dict[str, Any]] = {}

    for lot in lotlar:
        qty = (lot.mevcut_miktar or Decimal("0.000")).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        val = lot.toplam_maliyet
        birim = lot.urun.birim if lot.urun else ""
        kat = tr_upper(lot.kategori or (lot.urun.kategori if lot.urun else "DİĞER"))
        pb = (lot.para_birimi or "TRY").upper()
        lot_adet = int(lot.adet or 0)

        total_adet += lot_adet
        total_value_by_currency[pb] = (
            total_value_by_currency.get(pb, Decimal("0.00")) + val
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        if birim == "m2":
            total_m2 = (total_m2 + qty).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        elif birim == "ton":
            total_ton = (total_ton + qty).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        elif birim == "m3":
            total_m3 = (total_m3 + qty).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

        if kat not in by_category:
            by_category[kat] = {
                "lots": 0,
                "m2": Decimal("0.000"),
                "ton": Decimal("0.000"),
                "m3": Decimal("0.000"),
                "adet": 0,
                "value_by_currency": {},
            }
        cat_bucket = by_category[kat]
        cat_bucket["lots"] += 1
        cat_bucket["adet"] += lot_adet
        if birim in ("m2", "ton", "m3"):
            cat_bucket[birim] = (cat_bucket[birim] + qty).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        cat_bucket["value_by_currency"][pb] = (
            cat_bucket["value_by_currency"].get(pb, Decimal("0.00")) + val
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        if lot.depo is not None:
            depo_bucket = by_depo_map.setdefault(
                lot.depo.id,
                {
                    "depo_id": lot.depo.id,
                    "depo_kodu": lot.depo.depo_kodu,
                    "depo_adi": lot.depo.depo_adi,
                    "depo_tipi": lot.depo.depo_tipi,
                    "lots": 0,
                    "m2": Decimal("0.000"),
                    "ton": Decimal("0.000"),
                    "m3": Decimal("0.000"),
                    "adet": 0,
                    "value_by_currency": {},
                },
            )
            depo_bucket["lots"] += 1
            depo_bucket["adet"] += lot_adet
            if birim in ("m2", "ton", "m3"):
                depo_bucket[birim] = (depo_bucket[birim] + qty).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                )
            depo_bucket["value_by_currency"][pb] = (
                depo_bucket["value_by_currency"].get(pb, Decimal("0.00")) + val
            ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    fatura_bekleyen_count = sum(1 for lot in lotlar if lot.fatura_bekliyor)

    return {
        "total_lots": len(lotlar),
        "fatura_bekleyen_count": fatura_bekleyen_count,
        "total_m2": total_m2,
        "total_ton": total_ton,
        "total_m3": total_m3,
        "total_adet": total_adet,
        "total_value_by_currency": total_value_by_currency,
        "by_category": by_category,
        "by_depo": sorted(by_depo_map.values(), key=lambda d: d["depo_kodu"]),
    }


# ============================================================================
# 5. STOK DETAY, GİYDİRİLMİŞ MALİYET (LANDED COST) & YAŞAM DÖNGÜSÜ GEÇMİŞİ
# ============================================================================


def get_lot_detail_by_id(session: Session, lot_id: int) -> StokLotlari | None:
    """Tek bir stok lotunu tüm ilişkileri (tedarikçi, kaynak zinciri, maliyet kalemleri) ile yükler."""
    return session.scalar(
        select(StokLotlari)
        .options(
            joinedload(StokLotlari.urun),
            joinedload(StokLotlari.depo),
            joinedload(StokLotlari.tedarikci),
            joinedload(StokLotlari.tedarikci_cari),
            joinedload(StokLotlari.tas_cinsi_ref),
            joinedload(StokLotlari.yuzey_islemi_ref),
            joinedload(StokLotlari.kaynak_lot),
            joinedload(StokLotlari.tureyen_lotlar),
            joinedload(StokLotlari.maliyet_kalemleri).joinedload(StokMaliyetKalemleri.olusturan),
            joinedload(StokLotlari.maliyet_kalemleri).joinedload(
                StokMaliyetKalemleri.tedarikci_cari
            ),
            joinedload(StokLotlari.maliyet_kalemleri).joinedload(StokMaliyetKalemleri.cari_hareket),
        )
        .where(StokLotlari.id == lot_id)
    )


def list_sibling_lots_for_lineage(session: Session, lot: StokLotlari) -> list[StokLotlari]:
    """Aynı ana blok / ana_lot_kodu altında kesilmiş kardeş plakaları döndürür."""
    ana_kod = (lot.ana_lot_kodu or "").strip()
    if not ana_kod:
        return []
    stmt = (
        select(StokLotlari)
        .options(joinedload(StokLotlari.depo))
        .where(
            StokLotlari.ana_lot_kodu == ana_kod,
            StokLotlari.id != lot.id,
        )
        .order_by(StokLotlari.plaka_sira_no.asc(), StokLotlari.lot_no.asc())
        .limit(40)
    )
    if lot.firma_id is not None:
        stmt = stmt.where(StokLotlari.firma_id == lot.firma_id)
    return list(session.scalars(stmt).all())


def calculate_lot_landed_cost(session: Session, lot: StokLotlari) -> dict[str, Any]:
    """Lotun alış maliyeti, ek giderleri ve giydirilmiş birim maliyetini (USD bazlı) hesaplar.

    Giydirilmiş Birim Maliyet = (Alış USD + Ek Maliyetler USD) / Miktar
    """
    kalemler = list(
        session.scalars(
            select(StokMaliyetKalemleri)
            .options(
                joinedload(StokMaliyetKalemleri.olusturan),
                joinedload(StokMaliyetKalemleri.tedarikci_cari),
                joinedload(StokMaliyetKalemleri.cari_hareket),
            )
            .where(StokMaliyetKalemleri.stok_lot_id == lot.id)
            .order_by(StokMaliyetKalemleri.islem_tarihi.asc(), StokMaliyetKalemleri.id.asc())
        ).all()
    )

    alis_kalemleri = [k for k in kalemler if k.maliyet_turu == "ALIS"]
    ek_kalemleri = [k for k in kalemler if k.maliyet_turu != "ALIS"]

    kur_uyarisi: str | None = None
    if alis_kalemleri:
        alis_usd = sum(
            (Decimal(k.usd_karsiligi or Decimal("0.00")) for k in alis_kalemleri),
            Decimal("0.00"),
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    else:
        raw_total = lot.toplam_maliyet
        if raw_total > Decimal("0.00"):
            tx_date = (
                lot.effective_alis_fatura_tarihi
                or (lot.created_at.date() if lot.created_at else date.today())
            )
            try:
                kur_val, _ = get_usd_conversion_rate(session, tx_date, lot.para_birimi)
                alis_usd = convert_amount_to_usd(raw_total, lot.para_birimi, kur_val)
            except KurBulunamadiError as exc:
                alis_usd = Decimal("0.00")
                kur_uyarisi = str(exc)
        else:
            alis_usd = Decimal("0.00")

    ek_maliyet_usd = sum(
        (Decimal(k.usd_karsiligi or Decimal("0.00")) for k in ek_kalemleri),
        Decimal("0.00"),
    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    toplam_usd = (alis_usd + ek_maliyet_usd).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    miktar = (lot.mevcut_miktar or Decimal("0.000")).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

    if miktar > Decimal("0.000"):
        alis_birim_usd = (alis_usd / miktar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        ek_birim_usd = (ek_maliyet_usd / miktar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        giydirilmis_birim_usd = (toplam_usd / miktar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    else:
        alis_birim_usd = Decimal("0.00")
        ek_birim_usd = Decimal("0.00")
        giydirilmis_birim_usd = Decimal("0.00")

    birim = lot.urun.birim if lot.urun else ""
    return {
        "kalemler": kalemler,
        "alis_kalemleri": alis_kalemleri,
        "ek_kalemleri": ek_kalemleri,
        "ek_kalem_sayisi": len(ek_kalemleri),
        "alis_orijinal": lot.toplam_maliyet,
        "alis_birim_orijinal": (lot.birim_maliyet or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        ),
        "alis_para_birimi": (lot.para_birimi or "TRY").upper(),
        "alis_usd": alis_usd,
        "ek_maliyet_usd": ek_maliyet_usd,
        "toplam_usd": toplam_usd,
        "alis_birim_usd": alis_birim_usd,
        "ek_birim_usd": ek_birim_usd,
        "giydirilmis_birim_usd": giydirilmis_birim_usd,
        "miktar": miktar,
        "birim": birim,
        "kur_uyarisi": kur_uyarisi,
    }


def calculate_cost_tax_breakdown(
    tutar: Decimal,
    kdv_orani: Decimal,
    *,
    kdv_dahil: bool,
) -> tuple[Decimal, Decimal, Decimal]:
    """Maliyet tutarı ve KDV oranından (net_tutar, kdv_tutari, brut_tutar) üçlüsünü Decimal olarak hesaplar."""
    if isinstance(tutar, float) or not isinstance(tutar, Decimal):
        raise TypeError("Tutar kesinlikle Decimal tipinde olmalıdır.")
    if isinstance(kdv_orani, float) or not isinstance(kdv_orani, Decimal):
        raise TypeError("KDV oranı kesinlikle Decimal tipinde olmalıdır.")

    tutar_q = tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    oran_q = kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if tutar_q <= Decimal("0.00"):
        raise ValueError("Maliyet tutarı sıfırdan büyük olmalıdır.")
    if oran_q < Decimal("0.00") or oran_q > Decimal("100.00"):
        raise ValueError("KDV oranı 0 ile 100 arasında olmalıdır.")

    if oran_q == Decimal("0.00"):
        return tutar_q, Decimal("0.00"), tutar_q

    if kdv_dahil:
        factor = Decimal("1") + (oran_q / Decimal("100"))
        brut_tutar = tutar_q
        net_tutar = (brut_tutar / factor).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        kdv_tutari = (brut_tutar - net_tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    else:
        net_tutar = tutar_q
        kdv_tutari = (net_tutar * (oran_q / Decimal("100"))).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        brut_tutar = (net_tutar + kdv_tutari).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return net_tutar, kdv_tutari, brut_tutar


def _format_lot_range_summary(lots: list[StokLotlari]) -> str:
    """Çoklu lot grubunu kısa özet metne dönüştürür (örn. MLS4591-01..30 (30 Plaka))."""
    if not lots:
        return "0 Stok"
    if len(lots) == 1:
        return lots[0].display_code

    codes = [lot.display_code for lot in lots]
    first_code = codes[0]
    last_code = codes[-1]

    range_str = f"{first_code}..{last_code}"
    if "-" in first_code and "-" in last_code:
        f_prefix, f_suffix = first_code.rsplit("-", 1)
        l_prefix, l_suffix = last_code.rsplit("-", 1)
        if f_prefix == l_prefix and f_suffix.isdigit() and l_suffix.isdigit():
            range_str = f"{first_code}..{l_suffix}"

    kats = {(lot.kategori or "").upper() for lot in lots}
    if kats == {"PLAKA"}:
        unit_lbl = "Plaka"
    elif kats == {"BLOK"}:
        unit_lbl = "Blok"
    elif kats == {"EBATLI"}:
        unit_lbl = "Kasa"
    else:
        unit_lbl = "Stok"
    return f"{range_str} ({len(lots)} {unit_lbl})"


def _build_cost_cari_aciklama(
    lot: StokLotlari,
    maliyet_turu: str,
    belge_no: str | None,
) -> str:
    """Tedarikçi cari hareketi için standart açıklamayı üretir (örn. BUL901 - Nakliye (Ocak-Fabrika) [Ftr: NKL-2026-001])."""
    tur_lbl = MALIYET_TURU_ETIKETLERI.get(maliyet_turu, maliyet_turu)
    desc = f"{lot.display_code} - {tur_lbl}"
    if belge_no:
        desc = f"{desc} [Ftr: {belge_no}]"
    return desc[:300]


def _build_bulk_cost_cari_aciklama(
    lots: list[StokLotlari],
    maliyet_turu: str,
    belge_no: str | None,
) -> str:
    """Çoklu lot dağıtımında tek konsolide fatura açıklamasını üretir."""
    tur_lbl = MALIYET_TURU_ETIKETLERI.get(maliyet_turu, maliyet_turu)
    range_summary = _format_lot_range_summary(lots)
    desc = f"{range_summary} - {tur_lbl}"
    if belge_no:
        desc = f"{desc} [Ftr: {belge_no}]"
    return desc[:300]


def _parse_and_validate_cost_form(
    session: Session,
    form: dict[str, Any],
    *,
    existing_supplier_id: int | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Ek maliyet ekleme/güncelleme formunu doğrular, KDV ve net USD karşılığını hesaplar."""
    errors: list[str] = []

    maliyet_turu = code_upper(form.get("maliyet_turu") or "")
    if maliyet_turu not in MALIYET_TURU_KODLARI:
        errors.append("Geçerli bir maliyet tipi seçiniz.")

    raw_aciklama = (form.get("aciklama") or "").strip()
    aciklama = raw_aciklama or MALIYET_TURU_ETIKETLERI.get(maliyet_turu, maliyet_turu)

    belge_no = code_upper_opt(form.get("belge_no") or form.get("fatura_no"))

    islem_tarihi = date.today()
    raw_tarih = (form.get("islem_tarihi") or "").strip()
    if raw_tarih:
        try:
            islem_tarihi = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz işlem tarihi formatı.")

    para_birimi = code_upper(form.get("para_birimi") or "TRY")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz (TRY, USD, EUR).")

    tutar = Decimal("0.00")
    try:
        tutar = parse_decimal(form.get("tutar"), decimals=2, allow_negative=False)
        if tutar <= Decimal("0.00"):
            errors.append("Maliyet tutarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Tutar: {exc}")

    kdv_orani = Decimal("0.00")
    try:
        kdv_orani = parse_decimal(
            form.get("kdv_orani"),
            decimals=2,
            default=Decimal("0.00"),
            allow_negative=False,
        )
        if kdv_orani < Decimal("0.00") or kdv_orani > Decimal("100.00"):
            errors.append("KDV oranı %0 ile %100 arasında olmalıdır.")
    except ValueError as exc:
        errors.append(f"KDV Oranı: {exc}")

    kdv_dahil = is_checked(form.get("kdv_dahil"))

    tedarikci_cari_id = _parse_optional_fk(form.get("tedarikci_cari_id"))
    if tedarikci_cari_id is not None:
        resolved_firma = get_active_firma_id()
        cari = session.get(Cariler, tedarikci_cari_id)
        if cari is None:
            errors.append("Seçilen tedarikçi carisi bulunamadı.")
        elif resolved_firma is not None and cari.firma_id not in (None, resolved_firma):
            errors.append("Seçilen tedarikçi carisi aktif firmaya ait değil.")
        elif not cari.aktif and tedarikci_cari_id != existing_supplier_id:
            errors.append("Pasif bir cari tedarikçi olarak seçilemez.")

    kur_degeri = Decimal("1.0000")
    raw_kur = (form.get("kur_degeri") or "").strip()
    if para_birimi == "USD":
        kur_degeri = Decimal("1.0000")
    elif raw_kur:
        try:
            kur_degeri = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if kur_degeri <= Decimal("0.0000"):
                errors.append("Kur değeri sıfırdan büyük olmalıdır.")
        except ValueError as exc:
            errors.append(f"Kur Değeri: {exc}")
    else:
        try:
            kur_degeri, _ = get_usd_conversion_rate(session, islem_tarihi, para_birimi)
        except KurBulunamadiError as exc:
            errors.append(str(exc))
            kur_degeri = Decimal("1.0000")

    if errors:
        return None, errors

    try:
        net_tutar, kdv_tutari, brut_tutar = calculate_cost_tax_breakdown(
            tutar,
            kdv_orani,
            kdv_dahil=kdv_dahil,
        )
        # Stoğun giydirilmiş maliyetine YALNIZCA KDV hariç net_tutar yansır
        usd_karsiligi = convert_amount_to_usd(net_tutar, para_birimi, kur_degeri)
    except (ValueError, TypeError) as exc:
        return None, [str(exc)]

    return {
        "maliyet_turu": maliyet_turu,
        "aciklama": aciklama[:240],
        "belge_no": belge_no[:60] if belge_no else None,
        "islem_tarihi": islem_tarihi,
        "tutar": tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        "para_birimi": para_birimi,
        "kur_degeri": kur_degeri.quantize(RATE_QUANT, rounding=ROUND_HALF_UP),
        "kdv_orani": kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        "kdv_dahil": kdv_dahil,
        "net_tutar": net_tutar,
        "kdv_tutari": kdv_tutari,
        "brut_tutar": brut_tutar,
        "usd_karsiligi": usd_karsiligi,
        "tedarikci_cari_id": tedarikci_cari_id,
        "kur_farkina_tabi": (
            is_checked(form.get("kur_farkina_tabi"))
            if ("kur_farkina_tabi" in form or "kur_farkina_tabi_present" in form)
            else True
        ),
    }, []


def add_stok_maliyet_kalemi(
    session: Session,
    lot: StokLotlari,
    form: dict[str, Any],
    *,
    user_id: int | None = None,
    commit: bool = True,
) -> tuple[StokMaliyetKalemleri | None, list[str]]:
    """Stok lotuna ek maliyet kalemi ekler; tedarikçi seçildiyse KDV dahil cari hareketini atomik oluşturur."""
    parsed, errors = _parse_and_validate_cost_form(session, form)
    if errors or parsed is None:
        return None, errors

    resolved_firma = lot.firma_id if lot.firma_id is not None else get_active_firma_id()

    try:
        item = StokMaliyetKalemleri(
            firma_id=resolved_firma,
            stok_lot_id=lot.id,
            maliyet_turu=parsed["maliyet_turu"],
            aciklama=parsed["aciklama"],
            belge_no=parsed["belge_no"],
            islem_tarihi=parsed["islem_tarihi"],
            tutar=parsed["tutar"],
            para_birimi=parsed["para_birimi"],
            kur_degeri=parsed["kur_degeri"],
            usd_karsiligi=parsed["usd_karsiligi"],
            tedarikci_cari_id=parsed["tedarikci_cari_id"],
            kdv_orani=parsed["kdv_orani"],
            kdv_dahil=parsed["kdv_dahil"],
            net_tutar=parsed["net_tutar"],
            kdv_tutari=parsed["kdv_tutari"],
            brut_tutar=parsed["brut_tutar"],
            cari_hareket_id=None,
            kur_farkina_tabi=parsed["kur_farkina_tabi"],
            olusturan_id=user_id,
        )
        session.add(item)
        session.flush()

        if parsed["tedarikci_cari_id"] is not None:
            hareket = create_cari_hareket(
                session,
                firma_id=resolved_firma,
                cari_id=parsed["tedarikci_cari_id"],
                tarih=parsed["islem_tarihi"],
                hareket_tipi="MASRAF_FATURASI",
                belge_no=parsed["belge_no"],
                aciklama=_build_cost_cari_aciklama(
                    lot, parsed["maliyet_turu"], parsed["belge_no"]
                ),
                para_birimi=parsed["para_birimi"],
                borc=Decimal("0.00"),
                alacak=parsed["brut_tutar"],
                kur_degeri=parsed["kur_degeri"],
                kaynak_modul="stok_maliyet",
                kaynak_id=item.id,
                kur_farkina_tabi=parsed["kur_farkina_tabi"],
                olusturan_id=user_id,
            )
            item.cari_hareket_id = hareket.id
            session.flush()
    except (ValueError, TypeError) as exc:
        if commit:
            session.rollback()
        return None, [str(exc)]

    log_audit(
        session,
        modul="MALIYET",
        islem_turu="OLUSTURMA",
        belge_kodu=lot.display_code,
        gerekce=f"{MALIYET_TURU_ETIKETLERI.get(parsed['maliyet_turu'], parsed['maliyet_turu'])} maliyeti eklendi",
        sonraki={
            "maliyet_turu": parsed["maliyet_turu"],
            "belge_no": parsed["belge_no"],
            "tutar": parsed["tutar"] if "tutar" in parsed else None,
            "para_birimi": parsed["para_birimi"],
            "net_tutar": parsed["net_tutar"],
            "brut_tutar": parsed["brut_tutar"],
            "cari_hareket_id": item.cari_hareket_id,
        },
        firma_id=lot.firma_id,
    )

    if not commit:
        return item, []

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Maliyet kalemi kaydedilemedi."]
    return item, []


# İngilizce isimlendirme uyumluluğu için servis takma adı
add_stock_cost_item = add_stok_maliyet_kalemi


def _get_lot_weight_kg_for_allocation(lot: StokLotlari) -> Decimal:
    """Lotun dağıtım için ağırlığını (kg) kesin Decimal olarak döndürür."""
    if lot.agirlik_kg is not None and Decimal(lot.agirlik_kg) > Decimal("0"):
        return Decimal(lot.agirlik_kg)
    if lot.tonaj is not None and Decimal(lot.tonaj) > Decimal("0"):
        return Decimal(lot.tonaj) * Decimal("1000")
    birim = (lot.urun.birim if lot.urun else "").lower()
    if birim == "ton" and lot.mevcut_miktar is not None and Decimal(lot.mevcut_miktar) > Decimal("0"):
        return Decimal(lot.mevcut_miktar) * Decimal("1000")
    return Decimal("0")


def _get_lot_area_m2_for_allocation(lot: StokLotlari) -> Decimal:
    """Lotun dağıtım için alanını (m²) kesin Decimal olarak döndürür."""
    birim = (lot.urun.birim if lot.urun else "").lower()
    if birim == "m2" and lot.mevcut_miktar is not None and Decimal(lot.mevcut_miktar) > Decimal("0"):
        return Decimal(lot.mevcut_miktar)
    if lot.hesaplanan_m2 is not None and Decimal(lot.hesaplanan_m2) > Decimal("0"):
        return Decimal(lot.hesaplanan_m2)
    return Decimal("0")


def _resolve_allocation_weights(
    lots: list[StokLotlari],
    dagitim_bazi: str = "auto",
) -> tuple[list[Decimal], str]:
    """Seçilen stok lotları için ağırlık (kg/ton), alan (m²) veya eşit dağıtım katsayılarını hesaplar."""
    basis = (dagitim_bazi or "auto").strip().lower()
    weights_kg = [_get_lot_weight_kg_for_allocation(lot) for lot in lots]
    areas_m2 = [_get_lot_area_m2_for_allocation(lot) for lot in lots]
    qtys = [
        Decimal(lot.mevcut_miktar) if (lot.mevcut_miktar and Decimal(lot.mevcut_miktar) > 0) else Decimal("0")
        for lot in lots
    ]

    if basis == "agirlik" and all(w > Decimal("0") for w in weights_kg):
        return weights_kg, "Ağırlık (kg/ton)"
    if basis == "alan" and all(a > Decimal("0") for a in areas_m2):
        return areas_m2, "Alan (m²)"
    if basis == "esit":
        return [Decimal("1") for _ in lots], "Eşit"

    # Otomatik seçim: önce tüm seçilenlerde ağırlık varsa ağırlık, yoksa alan, yoksa miktar, yoksa eşit
    if all(w > Decimal("0") for w in weights_kg):
        return weights_kg, "Ağırlık (kg/ton)"
    if all(a > Decimal("0") for a in areas_m2):
        return areas_m2, "Alan (m²)"
    if all(q > Decimal("0") for q in qtys):
        return qtys, "Miktar"
    return [Decimal("1") for _ in lots], "Eşit"


def _split_decimal_by_weights(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Toplam Decimal tutarı verilen ağırlıklara göre En Büyük Kalan (Largest Remainder) yöntemiyle kuruş farkı bırakmadan böler."""
    total_q = total.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if not weights:
        return []
    if len(weights) == 1:
        return [total_q]
    weight_sum = sum(weights, Decimal("0"))
    if weight_sum <= Decimal("0"):
        weights = [Decimal("1") for _ in weights]
        weight_sum = Decimal(len(weights))

    sign = -1 if total_q < Decimal("0.00") else 1
    abs_cents = int((abs(total_q) * 100).to_integral_value(rounding=ROUND_HALF_UP))

    floors: list[int] = []
    remainders: list[tuple[Decimal, int]] = []
    for idx, w in enumerate(weights):
        exact_cents = (Decimal(abs_cents) * w) / weight_sum
        fl = int(exact_cents.to_integral_value(rounding=ROUND_FLOOR))
        floors.append(fl)
        remainders.append((exact_cents - Decimal(fl), idx))

    leftover = abs_cents - sum(floors)
    if leftover > 0:
        remainders.sort(key=lambda pair: (-pair[0], pair[1]))
        for _, idx in remainders[:leftover]:
            floors[idx] += 1

    return [
        (Decimal(sign * cents) / Decimal("100")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        for cents in floors
    ]


def add_quick_stock_cost_items(
    session: Session,
    lots: list[StokLotlari],
    form: dict[str, Any],
    *,
    user_id: int | None = None,
) -> tuple[list[StokMaliyetKalemleri], str, list[str]]:
    """Tek veya çoklu stok lotuna hızlı maliyet işler; çoklu seçimde tutarı ağırlık/alan oranına göre atomik dağıtır."""
    if not lots:
        return [], "", ["Maliyet işlemek için en az bir stok / blok / plaka seçmelisiniz."]

    if len(lots) == 1:
        item, errors = add_stock_cost_item(session, lots[0], form, user_id=user_id, commit=True)
        if errors or item is None:
            return [], "", errors
        return [item], "Tek Stok", []

    parsed, errors = _parse_and_validate_cost_form(session, form)
    if errors or parsed is None:
        return [], "", errors

    dagitim_bazi = (form.get("dagitim_bazi") or "auto").strip().lower()
    weights, used_basis_label = _resolve_allocation_weights(lots, dagitim_bazi)

    tutar_shares = _split_decimal_by_weights(parsed["tutar"], weights)
    net_shares = _split_decimal_by_weights(parsed["net_tutar"], weights)
    kdv_shares = _split_decimal_by_weights(parsed["kdv_tutari"], weights)
    brut_shares = _split_decimal_by_weights(parsed["brut_tutar"], weights)
    usd_shares = _split_decimal_by_weights(parsed["usd_karsiligi"], weights)

    created_items: list[StokMaliyetKalemleri] = []
    consolidated_ch_id: int | None = None
    try:
        for idx, lot in enumerate(lots):
            resolved_firma = lot.firma_id if lot.firma_id is not None else get_active_firma_id()
            item = StokMaliyetKalemleri(
                firma_id=resolved_firma,
                stok_lot_id=lot.id,
                maliyet_turu=parsed["maliyet_turu"],
                aciklama=parsed["aciklama"],
                belge_no=parsed["belge_no"],
                islem_tarihi=parsed["islem_tarihi"],
                tutar=tutar_shares[idx],
                para_birimi=parsed["para_birimi"],
                kur_degeri=parsed["kur_degeri"],
                usd_karsiligi=usd_shares[idx],
                tedarikci_cari_id=parsed["tedarikci_cari_id"],
                kdv_orani=parsed["kdv_orani"],
                kdv_dahil=parsed["kdv_dahil"],
                net_tutar=net_shares[idx],
                kdv_tutari=kdv_shares[idx],
                brut_tutar=brut_shares[idx],
                cari_hareket_id=None,
                kur_farkina_tabi=parsed["kur_farkina_tabi"],
                olusturan_id=user_id,
            )
            session.add(item)
            session.flush()
            created_items.append(item)

        # Tüm lotların toplam KDV dahil fatura tutarı için YALNIZCA 1 konsolide CariHareketleri yaz
        if parsed["tedarikci_cari_id"] is not None and created_items:
            total_brut = sum(
                (Decimal(ci.brut_tutar or Decimal("0.00")) for ci in created_items),
                Decimal("0.00"),
            ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            if total_brut > Decimal("0.00"):
                first_firma = (
                    lots[0].firma_id if lots[0].firma_id is not None else get_active_firma_id()
                )
                hareket = create_cari_hareket(
                    session,
                    firma_id=first_firma,
                    cari_id=parsed["tedarikci_cari_id"],
                    tarih=parsed["islem_tarihi"],
                    hareket_tipi="MASRAF_FATURASI",
                    belge_no=parsed["belge_no"],
                    aciklama=_build_bulk_cost_cari_aciklama(
                        lots, parsed["maliyet_turu"], parsed["belge_no"]
                    ),
                    para_birimi=parsed["para_birimi"],
                    borc=Decimal("0.00"),
                    alacak=total_brut,
                    kur_degeri=parsed["kur_degeri"],
                    kaynak_modul="stok_maliyet",
                    kaynak_id=created_items[0].id,
                    kur_farkina_tabi=parsed["kur_farkina_tabi"],
                    olusturan_id=user_id,
                )
                consolidated_ch_id = hareket.id
                for ci in created_items:
                    ci.cari_hareket_id = hareket.id
                session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return [], "", [str(exc)]

    if created_items:
        log_audit(
            session,
            modul="MALIYET",
            islem_turu="OLUSTURMA",
            belge_kodu=parsed["belge_no"] or f"{len(created_items)} stok",
            gerekce="Hızlı / çoklu maliyet dağıtımı (konsolide cari hareket)",
            sonraki={
                "maliyet_turu": parsed["maliyet_turu"],
                "belge_no": parsed["belge_no"],
                "para_birimi": parsed["para_birimi"],
                "kalem_adedi": len(created_items),
                "cari_hareket_id": consolidated_ch_id,
                "toplam_net": sum((c.net_tutar for c in created_items), Decimal("0.00")),
                "toplam_brut": sum((c.brut_tutar for c in created_items), Decimal("0.00")),
            },
        )

    ok, err = safe_commit(session)
    if not ok:
        return [], "", [err or "Çoklu maliyet kalemleri kaydedilemedi."]
    return created_items, used_basis_label, []


def update_stok_maliyet_kalemi(
    session: Session,
    lot: StokLotlari,
    maliyet_id: int,
    form: dict[str, Any],
    *,
    user_id: int | None = None,
) -> tuple[StokMaliyetKalemleri | None, list[str]]:
    """Mevcut ek maliyet kalemini ve bağlı tedarikçi cari hareketini tek transaction'da günceller."""
    item = lock_for_update(session, StokMaliyetKalemleri, maliyet_id)
    if item is None or item.stok_lot_id != lot.id:
        return None, ["Maliyet kalemi bulunamadı."]
    if item.maliyet_turu == "ALIS":
        return None, ["Ana alış maliyeti kalemi bu ekrandan düzenlenemez."]

    parsed, errors = _parse_and_validate_cost_form(
        session,
        form,
        existing_supplier_id=item.tedarikci_cari_id,
    )
    if errors or parsed is None:
        return None, errors
    if parsed["maliyet_turu"] == "ALIS":
        return None, ["Ek maliyet kalemi alış türüne çevrilemez."]

    resolved_firma = (
        item.firma_id
        if item.firma_id is not None
        else (lot.firma_id if lot.firma_id is not None else get_active_firma_id())
    )

    old_brut = Decimal(item.effective_brut_tutar or Decimal("0.00")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    old_ch_id = item.cari_hareket_id
    sibling_count = (
        int(
            session.scalar(
                select(func.count(StokMaliyetKalemleri.id)).where(
                    StokMaliyetKalemleri.cari_hareket_id == old_ch_id,
                    StokMaliyetKalemleri.id != item.id,
                )
            )
            or 0
        )
        if old_ch_id is not None
        else 0
    )

    try:
        item.maliyet_turu = parsed["maliyet_turu"]
        item.aciklama = parsed["aciklama"]
        item.belge_no = parsed["belge_no"]
        item.islem_tarihi = parsed["islem_tarihi"]
        item.tutar = parsed["tutar"]
        item.para_birimi = parsed["para_birimi"]
        item.kur_degeri = parsed["kur_degeri"]
        item.usd_karsiligi = parsed["usd_karsiligi"]
        item.tedarikci_cari_id = parsed["tedarikci_cari_id"]
        item.kdv_orani = parsed["kdv_orani"]
        item.kdv_dahil = parsed["kdv_dahil"]
        item.net_tutar = parsed["net_tutar"]
        item.kdv_tutari = parsed["kdv_tutari"]
        item.brut_tutar = parsed["brut_tutar"]

        cari_aciklama = _build_cost_cari_aciklama(
            lot, parsed["maliyet_turu"], parsed["belge_no"]
        )

        if sibling_count > 0 and old_ch_id is not None:
            # Konsolide (paylaşımlı) cari harekette yalnızca bu satırın pay farkını yansıt
            shared_ch = lock_for_update(session, CariHareketleri, old_ch_id)
            if shared_ch is not None and shared_ch.aktif:
                mevcut = Decimal(shared_ch.alacak or Decimal("0.00"))
                same_target = (
                    parsed["tedarikci_cari_id"] == shared_ch.cari_id
                    and parsed["para_birimi"] == shared_ch.para_birimi
                )
                if same_target:
                    yeni_toplam = (mevcut - old_brut + parsed["brut_tutar"]).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                    if yeni_toplam <= Decimal("0.00"):
                        cancel_cari_hareket(session, old_ch_id)
                    else:
                        update_cari_hareket(
                            session,
                            shared_ch,
                            cari_id=shared_ch.cari_id,
                            tarih=shared_ch.tarih,
                            hareket_tipi=shared_ch.hareket_tipi,
                            islem_alt_tipi=shared_ch.islem_alt_tipi,
                            yon=shared_ch.yon,
                            belge_no=shared_ch.belge_no,
                            aciklama=shared_ch.aciklama,
                            para_birimi=shared_ch.para_birimi,
                            borc=Decimal(shared_ch.borc or Decimal("0.00")),
                            alacak=yeni_toplam,
                            kur_degeri=Decimal(shared_ch.kur_degeri or Decimal("1.0000")),
                            vade_tarihi=shared_ch.vade_tarihi,
                        )
                else:
                    kalan = (mevcut - old_brut).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    if kalan <= Decimal("0.00"):
                        cancel_cari_hareket(session, old_ch_id)
                    else:
                        update_cari_hareket(
                            session,
                            shared_ch,
                            cari_id=shared_ch.cari_id,
                            tarih=shared_ch.tarih,
                            hareket_tipi=shared_ch.hareket_tipi,
                            islem_alt_tipi=shared_ch.islem_alt_tipi,
                            yon=shared_ch.yon,
                            belge_no=shared_ch.belge_no,
                            aciklama=shared_ch.aciklama,
                            para_birimi=shared_ch.para_birimi,
                            borc=Decimal(shared_ch.borc or Decimal("0.00")),
                            alacak=kalan,
                            kur_degeri=Decimal(shared_ch.kur_degeri or Decimal("1.0000")),
                            vade_tarihi=shared_ch.vade_tarihi,
                        )
                    item.cari_hareket_id = None
                    if parsed["tedarikci_cari_id"] is not None:
                        new_ch = create_cari_hareket(
                            session,
                            firma_id=resolved_firma,
                            cari_id=parsed["tedarikci_cari_id"],
                            tarih=parsed["islem_tarihi"],
                            hareket_tipi="MASRAF_FATURASI",
                            belge_no=parsed["belge_no"],
                            aciklama=cari_aciklama,
                            para_birimi=parsed["para_birimi"],
                            borc=Decimal("0.00"),
                            alacak=parsed["brut_tutar"],
                            kur_degeri=parsed["kur_degeri"],
                            kaynak_modul="stok_maliyet",
                            kaynak_id=item.id,
                            olusturan_id=user_id,
                        )
                        item.cari_hareket_id = new_ch.id
        elif parsed["tedarikci_cari_id"] is None:
            if item.cari_hareket_id is not None:
                cancel_cari_hareket(session, item.cari_hareket_id)
                item.cari_hareket_id = None
        else:
            existing_ch = (
                lock_for_update(session, CariHareketleri, item.cari_hareket_id)
                if item.cari_hareket_id is not None
                else None
            )
            if existing_ch is not None:
                update_cari_hareket(
                    session,
                    existing_ch,
                    cari_id=parsed["tedarikci_cari_id"],
                    tarih=parsed["islem_tarihi"],
                    hareket_tipi="MASRAF_FATURASI",
                    belge_no=parsed["belge_no"],
                    aciklama=cari_aciklama,
                    para_birimi=parsed["para_birimi"],
                    borc=Decimal("0.00"),
                    alacak=parsed["brut_tutar"],
                    kur_degeri=parsed["kur_degeri"],
                )
            else:
                new_ch = create_cari_hareket(
                    session,
                    firma_id=resolved_firma,
                    cari_id=parsed["tedarikci_cari_id"],
                    tarih=parsed["islem_tarihi"],
                    hareket_tipi="MASRAF_FATURASI",
                    belge_no=parsed["belge_no"],
                    aciklama=cari_aciklama,
                    para_birimi=parsed["para_birimi"],
                    borc=Decimal("0.00"),
                    alacak=parsed["brut_tutar"],
                    kur_degeri=parsed["kur_degeri"],
                    kaynak_modul="stok_maliyet",
                    kaynak_id=item.id,
                    olusturan_id=user_id,
                )
                item.cari_hareket_id = new_ch.id
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Maliyet kalemi güncellenemedi."]
    return item, []


def delete_stok_maliyet_kalemi(
    session: Session,
    lot: StokLotlari,
    maliyet_id: int,
) -> tuple[bool, str]:
    """Lot üzerindeki ek maliyet kalemini siler ve varsa bağlı cari hareketi atomik iptal eder."""
    item = lock_for_update(session, StokMaliyetKalemleri, maliyet_id)
    if item is None or item.stok_lot_id != lot.id:
        return False, "Maliyet kalemi bulunamadı."
    if item.maliyet_turu == "ALIS":
        return False, "Ana alış maliyeti kalemi silinemez."

    had_cari = item.cari_hareket_id is not None
    snapshot = {
        "maliyet_turu": item.maliyet_turu,
        "belge_no": item.belge_no,
        "tutar": item.tutar,
        "para_birimi": item.para_birimi,
        "net_tutar": item.net_tutar,
        "brut_tutar": item.brut_tutar,
        "cari_hareket_id": item.cari_hareket_id,
    }
    try:
        if item.cari_hareket_id is not None:
            sibling_count = int(
                session.scalar(
                    select(func.count(StokMaliyetKalemleri.id)).where(
                        StokMaliyetKalemleri.cari_hareket_id == item.cari_hareket_id,
                        StokMaliyetKalemleri.id != item.id,
                    )
                )
                or 0
            )
            if sibling_count > 0:
                shared_ch = lock_for_update(session, CariHareketleri, item.cari_hareket_id)
                if shared_ch is not None and shared_ch.aktif:
                    mevcut = Decimal(shared_ch.alacak or Decimal("0.00"))
                    kalan = (
                        mevcut - Decimal(item.effective_brut_tutar or Decimal("0.00"))
                    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    if kalan <= Decimal("0.00"):
                        cancel_cari_hareket(session, item.cari_hareket_id)
                    else:
                        update_cari_hareket(
                            session,
                            shared_ch,
                            cari_id=shared_ch.cari_id,
                            tarih=shared_ch.tarih,
                            hareket_tipi=shared_ch.hareket_tipi,
                            islem_alt_tipi=shared_ch.islem_alt_tipi,
                            yon=shared_ch.yon,
                            aciklama=shared_ch.aciklama,
                            para_birimi=shared_ch.para_birimi,
                            borc=Decimal(shared_ch.borc or Decimal("0.00")),
                            alacak=kalan,
                            belge_no=shared_ch.belge_no,
                            kur_degeri=Decimal(shared_ch.kur_degeri or Decimal("1.0000")),
                            vade_tarihi=shared_ch.vade_tarihi,
                        )
            else:
                cancel_cari_hareket(session, item.cari_hareket_id)
        log_audit(
            session,
            modul="MALIYET",
            islem_turu="SILME",
            belge_kodu=lot.display_code,
            gerekce="Ek maliyet kalemi silindi",
            onceki=snapshot,
            firma_id=lot.firma_id,
        )
        session.delete(item)
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, str(exc)

    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Maliyet kalemi silinemedi."
    if had_cari:
        return True, "Ek maliyet kalemi silindi, bağlı tedarikçi cari hareketi iptal edildi ve giydirilmiş maliyet güncellendi."
    return True, "Ek maliyet kalemi silindi ve giydirilmiş maliyet güncellendi."


def _cost_document_group_key(item: StokMaliyetKalemleri) -> tuple[Any, ...]:
    """Aynı belgeye/faturaya ait maliyet kalemlerini gruplamak için deterministik anahtar üretir."""
    evrak = (item.belge_no or "").strip().upper()
    if evrak:
        return (
            "DOC",
            item.firma_id,
            item.maliyet_turu,
            evrak,
            item.islem_tarihi,
            item.tedarikci_cari_id,
            (item.para_birimi or "TRY").upper(),
        )
    if item.cari_hareket_id is not None:
        return ("CH", item.firma_id, item.maliyet_turu, item.cari_hareket_id)
    return ("SINGLE", item.id)


def _format_doc_lot_codes_preview(items: list[StokMaliyetKalemleri]) -> str:
    codes = sorted(
        {
            it.stok_lot.display_code
            for it in items
            if it.stok_lot is not None and it.stok_lot.display_code
        }
    )
    if not codes:
        return f"{len(items)} Lot"
    if len(codes) == 1:
        return codes[0]
    first_c, last_c = codes[0], codes[-1]
    if "-" in first_c and "-" in last_c and first_c.rsplit("-", 1)[0] == last_c.rsplit("-", 1)[0]:
        rng = f"{first_c}..{last_c.rsplit('-', 1)[1]}"
    else:
        rng = f"{first_c}..{last_c}"
    return f"{rng} ({len(codes)} Lot)"


def resolve_cost_document_items(
    session: Session,
    anchor_id: int,
    *,
    firma_id: int | None = None,
) -> list[StokMaliyetKalemleri]:
    """Verilen maliyet kalemi ID'sine ait aynı belge/fatura grubundaki tüm maliyet satırlarını döndürür."""
    anchor = session.scalar(
        select(StokMaliyetKalemleri)
        .options(
            joinedload(StokMaliyetKalemleri.stok_lot).joinedload(StokLotlari.urun),
            joinedload(StokMaliyetKalemleri.tedarikci_cari),
            joinedload(StokMaliyetKalemleri.cari_hareket),
            joinedload(StokMaliyetKalemleri.olusturan),
        )
        .where(StokMaliyetKalemleri.id == anchor_id)
    )
    if anchor is None:
        return []
    if firma_id is not None and anchor.firma_id != firma_id:
        return []
    if anchor.maliyet_turu == "ALIS":
        return [anchor]

    evrak = (anchor.belge_no or "").strip().upper()
    from sqlalchemy import and_ as sa_and

    match_clauses = [StokMaliyetKalemleri.id == anchor.id]
    if anchor.cari_hareket_id is not None:
        match_clauses.append(StokMaliyetKalemleri.cari_hareket_id == anchor.cari_hareket_id)
    if evrak:
        evrak_conds = [
            StokMaliyetKalemleri.maliyet_turu == anchor.maliyet_turu,
            func.upper(StokMaliyetKalemleri.belge_no) == evrak,
            StokMaliyetKalemleri.islem_tarihi == anchor.islem_tarihi,
            StokMaliyetKalemleri.para_birimi == anchor.para_birimi,
        ]
        if anchor.tedarikci_cari_id is not None:
            evrak_conds.append(StokMaliyetKalemleri.tedarikci_cari_id == anchor.tedarikci_cari_id)
        else:
            evrak_conds.append(StokMaliyetKalemleri.tedarikci_cari_id.is_(None))
        match_clauses.append(sa_and(*evrak_conds))

    stmt = (
        select(StokMaliyetKalemleri)
        .options(
            joinedload(StokMaliyetKalemleri.stok_lot).joinedload(StokLotlari.urun),
            joinedload(StokMaliyetKalemleri.tedarikci_cari),
            joinedload(StokMaliyetKalemleri.cari_hareket),
            joinedload(StokMaliyetKalemleri.olusturan),
        )
        .where(
            StokMaliyetKalemleri.firma_id == anchor.firma_id,
            StokMaliyetKalemleri.maliyet_turu != "ALIS",
            or_(*match_clauses),
        )
        .order_by(StokMaliyetKalemleri.id.asc())
    )
    return list(session.scalars(stmt).unique().all())


def build_cost_document_groups(
    kalemler: list[StokMaliyetKalemleri],
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    """Maliyet kalemlerini belge/fatura bazında gruplayarak özet liste ve kalem->belge haritası döndürür."""
    grouped: dict[tuple[Any, ...], list[StokMaliyetKalemleri]] = {}
    group_order: list[tuple[Any, ...]] = []

    for item in kalemler:
        if item.maliyet_turu == "ALIS":
            continue
        gkey = _cost_document_group_key(item)
        if gkey not in grouped:
            grouped[gkey] = []
            group_order.append(gkey)
        grouped[gkey].append(item)

    documents: list[dict[str, Any]] = []
    item_to_doc: dict[int, dict[str, Any]] = {}

    for gkey in group_order:
        items = sorted(grouped[gkey], key=lambda x: x.id)
        rep = items[0]
        toplam_tutar = sum(
            (Decimal(it.tutar or Decimal("0.00")) for it in items), Decimal("0.00")
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        toplam_net = sum(
            (Decimal(it.effective_net_tutar or Decimal("0.00")) for it in items), Decimal("0.00")
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        toplam_brut = sum(
            (Decimal(it.effective_brut_tutar or Decimal("0.00")) for it in items), Decimal("0.00")
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        toplam_usd = sum(
            (Decimal(it.usd_karsiligi or Decimal("0.00")) for it in items), Decimal("0.00")
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        lot_preview = _format_doc_lot_codes_preview(items)
        modal_data = {
            "anchor_id": rep.id,
            "maliyet_turu": rep.maliyet_turu,
            "tur_etiketi": rep.tur_etiketi,
            "belge_no": rep.belge_no or "",
            "islem_tarihi": rep.islem_tarihi.isoformat() if rep.islem_tarihi else date.today().isoformat(),
            "tedarikci_cari_id": str(rep.tedarikci_cari_id) if rep.tedarikci_cari_id else "",
            "para_birimi": (rep.para_birimi or "TRY").upper(),
            "kur_degeri": format_input_decimal(Decimal(rep.kur_degeri or Decimal("1.0000")), 4),
            "tutar": format_input_decimal(toplam_tutar, 2),
            "kdv_orani": str(int(Decimal(rep.kdv_orani or Decimal("0.00")))),
            "kdv_dahil": bool(rep.kdv_dahil),
            "aciklama": rep.aciklama or "",
            "lot_count": len(items),
            "lot_preview": lot_preview,
        }
        doc_info = {
            "anchor_id": rep.id,
            "maliyet_turu": rep.maliyet_turu,
            "tur_etiketi": rep.tur_etiketi,
            "belge_no": rep.belge_no or "",
            "islem_tarihi": rep.islem_tarihi,
            "tedarikci_cari": rep.tedarikci_cari,
            "para_birimi": (rep.para_birimi or "TRY").upper(),
            "kur_degeri": Decimal(rep.kur_degeri or Decimal("1.0000")),
            "kdv_orani": Decimal(rep.kdv_orani or Decimal("0.00")),
            "kdv_dahil": bool(rep.kdv_dahil),
            "aciklama": rep.aciklama or "",
            "olusturan": rep.olusturan,
            "lot_count": len(items),
            "lot_preview": lot_preview,
            "toplam_tutar": toplam_tutar,
            "toplam_net": toplam_net,
            "toplam_brut": toplam_brut,
            "toplam_usd": toplam_usd,
            "has_cari": any(it.cari_hareket_id is not None for it in items),
            "item_ids": [it.id for it in items],
            "modal_data": modal_data,
        }
        documents.append(doc_info)
        for it in items:
            item_to_doc[it.id] = doc_info

    return documents, item_to_doc


def update_cost_document(
    session: Session,
    anchor_id: int,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[list[StokMaliyetKalemleri], list[str]]:
    """Belge/fatura bazında ek maliyet kalemlerini En Büyük Kalan yöntemiyle yeniden dağıtır ve bağlı cari hareketi atomik günceller."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    doc_items = resolve_cost_document_items(session, anchor_id, firma_id=resolved_firma)
    if not doc_items:
        return [], ["Güncellenecek maliyet belgesi bulunamadı."]
    locked_doc_items: list[StokMaliyetKalemleri] = []
    for it_id in sorted({it.id for it in doc_items}):
        locked_it = lock_for_update(session, StokMaliyetKalemleri, it_id)
        if locked_it is not None:
            locked_doc_items.append(locked_it)
    if not locked_doc_items:
        return [], ["Güncellenecek maliyet belgesi bulunamadı."]
    doc_items = locked_doc_items
    if any(it.maliyet_turu == "ALIS" for it in doc_items):
        return [], ["Ana alış maliyeti belgeleri bu ekrandan düzenlenemez."]

    rep = doc_items[0]
    merged_form = dict(form)
    if not (merged_form.get("maliyet_turu") or "").strip():
        merged_form["maliyet_turu"] = rep.maliyet_turu
    if not (merged_form.get("aciklama") or "").strip():
        merged_form["aciklama"] = rep.aciklama or ""

    parsed, errors = _parse_and_validate_cost_form(
        session,
        merged_form,
        existing_supplier_id=rep.tedarikci_cari_id,
    )
    if errors or parsed is None:
        return [], errors
    if parsed["maliyet_turu"] == "ALIS":
        return [], ["Ek maliyet belgesi alış türüne çevrilemez."]

    # Mevcut lot pay oranlarını koru (En Büyük Kalan ile kuruş farkı olmadan yeniden dağıtım için)
    lots = [it.stok_lot for it in doc_items if it.stok_lot is not None]
    existing_weights = [
        Decimal(it.effective_net_tutar or it.tutar or Decimal("0.00")) for it in doc_items
    ]
    if all(w > Decimal("0.00") for w in existing_weights):
        weights = existing_weights
    elif len(lots) == len(doc_items):
        weights, _ = _resolve_allocation_weights(lots, "auto")
    else:
        weights = [Decimal("1") for _ in doc_items]

    tutar_shares = _split_decimal_by_weights(parsed["tutar"], weights)
    net_shares = _split_decimal_by_weights(parsed["net_tutar"], weights)
    kdv_shares = _split_decimal_by_weights(parsed["kdv_tutari"], weights)
    brut_shares = _split_decimal_by_weights(parsed["brut_tutar"], weights)
    usd_shares = _split_decimal_by_weights(parsed["usd_karsiligi"], weights)

    doc_item_ids = {it.id for it in doc_items}
    old_ch_ids = sorted({int(it.cari_hareket_id) for it in doc_items if it.cari_hareket_id})
    old_snapshot = {
        "belge_no": rep.belge_no,
        "islem_tarihi": rep.islem_tarihi.isoformat() if rep.islem_tarihi else None,
        "maliyet_turu": rep.maliyet_turu,
        "tedarikci_cari_id": rep.tedarikci_cari_id,
        "para_birimi": rep.para_birimi,
        "kur_degeri": rep.kur_degeri,
        "lot_sayisi": len(doc_items),
        "toplam_tutar": sum((Decimal(it.tutar or Decimal("0.00")) for it in doc_items), Decimal("0.00")),
        "toplam_brut": sum(
            (Decimal(it.effective_brut_tutar or Decimal("0.00")) for it in doc_items),
            Decimal("0.00"),
        ),
        "toplam_usd": sum(
            (Decimal(it.usd_karsiligi or Decimal("0.00")) for it in doc_items), Decimal("0.00")
        ),
        "cari_hareket_ids": old_ch_ids,
    }

    doc_firma = rep.firma_id if rep.firma_id is not None else resolved_firma

    try:
        for idx, it in enumerate(doc_items):
            it.maliyet_turu = parsed["maliyet_turu"]
            it.aciklama = parsed["aciklama"]
            it.belge_no = parsed["belge_no"]
            it.islem_tarihi = parsed["islem_tarihi"]
            it.tutar = tutar_shares[idx]
            it.para_birimi = parsed["para_birimi"]
            it.kur_degeri = parsed["kur_degeri"]
            it.usd_karsiligi = usd_shares[idx]
            it.tedarikci_cari_id = parsed["tedarikci_cari_id"]
            it.kdv_orani = parsed["kdv_orani"]
            it.kdv_dahil = parsed["kdv_dahil"]
            it.net_tutar = net_shares[idx]
            it.kdv_tutari = kdv_shares[idx]
            it.brut_tutar = brut_shares[idx]

        cari_aciklama = (
            _build_bulk_cost_cari_aciklama(lots, parsed["maliyet_turu"], parsed["belge_no"])
            if len(lots) > 1
            else (
                _build_cost_cari_aciklama(lots[0], parsed["maliyet_turu"], parsed["belge_no"])
                if lots
                else parsed["aciklama"]
            )
        )

        # Sadece bu belgeye ait olan eski CariHareketleri kayıtlarını ayır
        exclusive_old_chs: list[CariHareketleri] = []
        for ch_id in old_ch_ids:
            ext_count = int(
                session.scalar(
                    select(func.count(StokMaliyetKalemleri.id)).where(
                        StokMaliyetKalemleri.cari_hareket_id == ch_id,
                        StokMaliyetKalemleri.id.notin_(doc_item_ids),
                    )
                )
                or 0
            )
            ch_obj = lock_for_update(session, CariHareketleri, ch_id)
            if ch_obj is not None and ch_obj.aktif and ext_count == 0:
                exclusive_old_chs.append(ch_obj)

        new_ch_id: int | None = None
        if parsed["tedarikci_cari_id"] is not None and parsed["brut_tutar"] > Decimal("0.00"):
            if exclusive_old_chs:
                primary_ch = exclusive_old_chs[0]
                for extra_ch in exclusive_old_chs[1:]:
                    cancel_cari_hareket(session, extra_ch.id)
                update_cari_hareket(
                    session,
                    primary_ch,
                    cari_id=parsed["tedarikci_cari_id"],
                    tarih=parsed["islem_tarihi"],
                    hareket_tipi="MASRAF_FATURASI",
                    islem_alt_tipi="MASRAF_FATURASI",
                    yon="ALACAK",
                    aciklama=cari_aciklama,
                    para_birimi=parsed["para_birimi"],
                    borc=Decimal("0.00"),
                    alacak=parsed["brut_tutar"],
                    belge_no=parsed["belge_no"],
                    kur_degeri=parsed["kur_degeri"],
                )
                new_ch_id = primary_ch.id
            else:
                new_ch = create_cari_hareket(
                    session,
                    firma_id=doc_firma,
                    cari_id=parsed["tedarikci_cari_id"],
                    tarih=parsed["islem_tarihi"],
                    hareket_tipi="MASRAF_FATURASI",
                    belge_no=parsed["belge_no"],
                    aciklama=cari_aciklama,
                    para_birimi=parsed["para_birimi"],
                    borc=Decimal("0.00"),
                    alacak=parsed["brut_tutar"],
                    kur_degeri=parsed["kur_degeri"],
                    kaynak_modul="stok_maliyet",
                    kaynak_id=rep.id,
                    olusturan_id=user_id,
                )
                new_ch_id = new_ch.id
            for it in doc_items:
                it.cari_hareket_id = new_ch_id
        else:
            for ch_obj in exclusive_old_chs:
                cancel_cari_hareket(session, ch_obj.id)
            for it in doc_items:
                it.cari_hareket_id = None

        log_audit(
            session,
            modul="MALIYET",
            islem_turu="GUNCELLEME",
            belge_kodu=parsed["belge_no"] or _format_doc_lot_codes_preview(doc_items),
            gerekce="Belge bazlı maliyet faturası güncellendi ve lotlara yeniden dağıtıldı",
            onceki=old_snapshot,
            sonraki={
                "belge_no": parsed["belge_no"],
                "islem_tarihi": parsed["islem_tarihi"].isoformat(),
                "maliyet_turu": parsed["maliyet_turu"],
                "tedarikci_cari_id": parsed["tedarikci_cari_id"],
                "para_birimi": parsed["para_birimi"],
                "kur_degeri": parsed["kur_degeri"],
                "lot_sayisi": len(doc_items),
                "toplam_tutar": parsed["tutar"],
                "toplam_brut": parsed["brut_tutar"],
                "toplam_usd": parsed["usd_karsiligi"],
                "cari_hareket_id": new_ch_id,
            },
            firma_id=doc_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return [], [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return [], [err or "Maliyet belgesi güncellenemedi."]
    return doc_items, []


def delete_cost_document(
    session: Session,
    anchor_id: int,
    gerekce: str,
    *,
    firma_id: int | None = None,
) -> tuple[bool, str]:
    """Belge/fatura bazında tüm bağlı maliyet kalemlerini ve cari hareketini zorunlu gerekçeyle atomik siler."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, "Belge silme işlemi için en az 5 karakter uzunluğunda gerekçe girmelisiniz."

    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    doc_items = resolve_cost_document_items(session, anchor_id, firma_id=resolved_firma)
    if not doc_items:
        return False, "Silinecek maliyet belgesi bulunamadı."
    locked_doc_items: list[StokMaliyetKalemleri] = []
    for it_id in sorted({it.id for it in doc_items}):
        locked_it = lock_for_update(session, StokMaliyetKalemleri, it_id)
        if locked_it is not None:
            locked_doc_items.append(locked_it)
    if not locked_doc_items:
        return False, "Silinecek maliyet belgesi bulunamadı."
    doc_items = locked_doc_items
    if any(it.maliyet_turu == "ALIS" for it in doc_items):
        return False, "Ana alış maliyeti belgeleri silinemez."

    rep = doc_items[0]
    doc_firma = rep.firma_id if rep.firma_id is not None else resolved_firma
    doc_item_ids = {it.id for it in doc_items}
    ch_ids = sorted({int(it.cari_hareket_id) for it in doc_items if it.cari_hareket_id})
    belge_kodu = rep.belge_no or _format_doc_lot_codes_preview(doc_items)
    lot_count = len(doc_items)

    snapshot = {
        "belge_no": rep.belge_no,
        "islem_tarihi": rep.islem_tarihi.isoformat() if rep.islem_tarihi else None,
        "maliyet_turu": rep.maliyet_turu,
        "tedarikci_cari_id": rep.tedarikci_cari_id,
        "para_birimi": rep.para_birimi,
        "lot_sayisi": lot_count,
        "toplam_tutar": sum((Decimal(it.tutar or Decimal("0.00")) for it in doc_items), Decimal("0.00")),
        "toplam_brut": sum(
            (Decimal(it.effective_brut_tutar or Decimal("0.00")) for it in doc_items),
            Decimal("0.00"),
        ),
        "toplam_usd": sum(
            (Decimal(it.usd_karsiligi or Decimal("0.00")) for it in doc_items), Decimal("0.00")
        ),
        "cari_hareket_ids": ch_ids,
    }

    cancelled_chs = 0
    try:
        for ch_id in ch_ids:
            ext_count = int(
                session.scalar(
                    select(func.count(StokMaliyetKalemleri.id)).where(
                        StokMaliyetKalemleri.cari_hareket_id == ch_id,
                        StokMaliyetKalemleri.id.notin_(doc_item_ids),
                    )
                )
                or 0
            )
            if ext_count == 0:
                if cancel_cari_hareket(session, ch_id):
                    cancelled_chs += 1
            else:
                shared_ch = lock_for_update(session, CariHareketleri, ch_id)
                if shared_ch is not None and shared_ch.aktif:
                    deduct = sum(
                        (
                            Decimal(it.effective_brut_tutar or Decimal("0.00"))
                            for it in doc_items
                            if it.cari_hareket_id == ch_id
                        ),
                        Decimal("0.00"),
                    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    kalan = (
                        Decimal(shared_ch.alacak or Decimal("0.00")) - deduct
                    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    if kalan <= Decimal("0.00"):
                        if cancel_cari_hareket(session, ch_id):
                            cancelled_chs += 1
                    else:
                        update_cari_hareket(
                            session,
                            shared_ch,
                            cari_id=shared_ch.cari_id,
                            tarih=shared_ch.tarih,
                            hareket_tipi=shared_ch.hareket_tipi,
                            islem_alt_tipi=shared_ch.islem_alt_tipi,
                            yon=shared_ch.yon,
                            aciklama=shared_ch.aciklama,
                            para_birimi=shared_ch.para_birimi,
                            borc=Decimal(shared_ch.borc or Decimal("0.00")),
                            alacak=kalan,
                            belge_no=shared_ch.belge_no,
                            kur_degeri=Decimal(shared_ch.kur_degeri or Decimal("1.0000")),
                            vade_tarihi=shared_ch.vade_tarihi,
                        )

        for it in doc_items:
            session.delete(it)

        log_audit(
            session,
            modul="MALIYET",
            islem_turu="SILME",
            belge_kodu=belge_kodu,
            gerekce=clean_reason,
            onceki=snapshot,
            sonraki={"silinen_kalem": lot_count, "iptal_cari_hareket": cancelled_chs},
            firma_id=doc_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, str(exc)

    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Maliyet belgesi silinemedi."
    if cancelled_chs > 0:
        return (
            True,
            f"'{belge_kodu}' maliyet belgesine ait {lot_count} lot kalemi ve bağlı cari hareketi atomik silindi.",
        )
    return True, f"'{belge_kodu}' maliyet belgesine ait {lot_count} lot kalemi silindi."


def list_maliyet_kullanicilar(
    session: Session,
    *,
    firma_id: int | None = None,
) -> list[Kullanicilar]:
    """Maliyet dökümü filtresi için aktif veya maliyet kaydı oluşturmuş kullanıcıları döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    creator_stmt = select(StokMaliyetKalemleri.olusturan_id).where(
        StokMaliyetKalemleri.olusturan_id.is_not(None)
    )
    if resolved_firma is not None:
        creator_stmt = creator_stmt.where(StokMaliyetKalemleri.firma_id == resolved_firma)
    creator_ids = set(session.scalars(creator_stmt).all())

    stmt = select(Kullanicilar).where(
        or_(Kullanicilar.aktif.is_(True), Kullanicilar.id.in_(creator_ids))
        if creator_ids
        else Kullanicilar.aktif.is_(True)
    )
    return list(session.scalars(stmt.order_by(Kullanicilar.ad_soyad.asc())).all())


def list_maliyet_kalemleri(
    session: Session,
    *,
    q: str = "",
    maliyet_turu: str = "",
    tedarikci_cari_id: str = "",
    olusturan_id: str = "",
    baslangic: str = "",
    bitis: str = "",
    firma_id: int | None = None,
) -> list[StokMaliyetKalemleri]:
    """Aktif firmaya ait tüm stok maliyet kalemlerini arama, tür, cari, kullanıcı ve tarih filtresiyle döndürür."""
    stmt = (
        select(StokMaliyetKalemleri)
        .join(StokLotlari, StokMaliyetKalemleri.stok_lot_id == StokLotlari.id)
        .outerjoin(Cariler, StokMaliyetKalemleri.tedarikci_cari_id == Cariler.id)
        .options(
            joinedload(StokMaliyetKalemleri.stok_lot).joinedload(StokLotlari.urun),
            joinedload(StokMaliyetKalemleri.stok_lot).joinedload(StokLotlari.depo),
            joinedload(StokMaliyetKalemleri.tedarikci_cari),
            joinedload(StokMaliyetKalemleri.cari_hareket),
            joinedload(StokMaliyetKalemleri.olusturan),
        )
    )

    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(StokMaliyetKalemleri.firma_id == resolved_firma)

    if q:
        like = f"%{q.strip()}%"
        like_up = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                StokLotlari.lot_no.ilike(like),
                StokLotlari.blok_no.ilike(like),
                StokLotlari.ana_lot_kodu.ilike(like),
                StokLotlari.kasa_no.ilike(like),
                StokLotlari.cinsi.ilike(like_up),
                StokMaliyetKalemleri.belge_no.ilike(like),
                StokMaliyetKalemleri.aciklama.ilike(like),
                StokMaliyetKalemleri.aciklama.ilike(like_up),
                Cariler.unvan.ilike(like_up),
            )
        )

    if maliyet_turu:
        tur_code = code_upper(maliyet_turu)
        if tur_code in MALIYET_TURU_KODLARI:
            stmt = stmt.where(StokMaliyetKalemleri.maliyet_turu == tur_code)

    if tedarikci_cari_id:
        parsed_cari = _parse_optional_fk(tedarikci_cari_id)
        if parsed_cari is not None:
            stmt = stmt.where(StokMaliyetKalemleri.tedarikci_cari_id == parsed_cari)

    if olusturan_id:
        parsed_user = _parse_optional_fk(olusturan_id)
        if parsed_user is not None:
            stmt = stmt.where(StokMaliyetKalemleri.olusturan_id == parsed_user)

    if baslangic:
        try:
            stmt = stmt.where(StokMaliyetKalemleri.islem_tarihi >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(StokMaliyetKalemleri.islem_tarihi <= date.fromisoformat(bitis))
        except ValueError:
            pass

    stmt = stmt.order_by(
        desc(StokMaliyetKalemleri.islem_tarihi),
        desc(StokMaliyetKalemleri.id),
    )
    return list(session.scalars(stmt).all())


def get_maliyet_summary(kalemler: list[StokMaliyetKalemleri]) -> dict[str, Any]:
    """Filtrelenmiş maliyet kalemleri üzerinden canlı KPI özetini kesin Decimal hassasiyetinde hesaplar."""
    alis_usd = Decimal("0.00")
    ek_maliyet_usd = Decimal("0.00")
    alis_kayit = 0
    ek_kayit = 0

    for item in kalemler:
        usd_val = Decimal(item.usd_karsiligi or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if item.maliyet_turu == "ALIS":
            alis_usd = (alis_usd + usd_val).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            alis_kayit += 1
        else:
            ek_maliyet_usd = (ek_maliyet_usd + usd_val).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            ek_kayit += 1

    toplam_net_usd = (alis_usd + ek_maliyet_usd).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return {
        "toplam_net_usd": toplam_net_usd,
        "alis_usd": alis_usd,
        "ek_maliyet_usd": ek_maliyet_usd,
        "toplam_kayit": len(kalemler),
        "alis_kayit": alis_kayit,
        "ek_kayit": ek_kayit,
    }


def build_lot_lifecycle_timeline(
    session: Session,
    lot: StokLotlari,
    *,
    include_costs: bool = True,
) -> list[dict[str, Any]]:
    """Stok lotunun tüm yaşam döngüsü olaylarını (giriş, maliyet, transfer, rezervasyon, üretim) kronolojik derler."""
    events: list[dict[str, Any]] = []
    birim = lot.urun.birim if lot.urun else ""

    # 1) Stok Hareketleri (Giriş, Transfer, Fason/Kesim, Sevkiyat, Sayım)
    hareketler = list(
        session.scalars(
            select(StokHareketleri)
            .options(
                joinedload(StokHareketleri.kaynak_depo),
                joinedload(StokHareketleri.hedef_depo),
            )
            .where(StokHareketleri.lot_id == lot.id)
            .order_by(StokHareketleri.tarih.asc(), StokHareketleri.id.asc())
        ).all()
    )

    for h in hareketler:
        if h.hareket_tipi in ("Giriş / Satınalma", "Üretim Girişi"):
            title = "Stok Girişi" if h.hareket_tipi == "Giriş / Satınalma" else "Üretim Girişi"
            tone = "positive"
            hedef = h.hedef_depo.depo_adi if h.hedef_depo else "-"
            detail = f"{format_tr_number(h.miktar, 3)} {birim} • Hedef: {hedef}"
        elif h.hareket_tipi == "Depolar Arası Transfer":
            title = "Depo Transferi"
            tone = "info"
            kaynak = h.kaynak_depo.depo_adi if h.kaynak_depo else "-"
            hedef = h.hedef_depo.depo_adi if h.hedef_depo else "-"
            detail = f"{kaynak} → {hedef} ({format_tr_number(h.miktar, 3)} {birim})"
        elif h.hareket_tipi in ("Fasona Gönderim", "Kesime Verildi"):
            title = "Kesime / Fasona Verildi"
            tone = "critical"
            hedef = h.hedef_depo.depo_adi if h.hedef_depo else "-"
            detail = f"{h.hareket_tipi}: {hedef} ({format_tr_number(h.miktar, 3)} {birim})"
        elif h.hareket_tipi == "Üretim Tüketimi":
            title = "Blok Kesimle Tüketildi"
            tone = "positive"
            detail = f"Kesim tamamlandı ({format_tr_number(h.miktar, 3)} {birim})"
        elif h.hareket_tipi == "Üretim İptali":
            title = "Kesim Emri İptal Edildi"
            tone = "neutral"
            detail = f"Blok tekrar stoğa alındı ({format_tr_number(h.miktar, 3)} {birim})"
        elif h.hareket_tipi in ("Çıkış / Sevkiyat", "Sevkiyat Çıkışı"):
            title = "Konteyner / Sevkiyat Çıkışı" if h.hareket_tipi == "Sevkiyat Çıkışı" else "Çıkış / Sevkiyat"
            tone = "negative"
            kaynak = h.kaynak_depo.depo_adi if h.kaynak_depo else "-"
            detail = f"{kaynak} çıkışı ({format_tr_number(h.miktar, 3)} {birim})"
        elif h.hareket_tipi == "FIRE":
            title = "Fire / Kırık / Sayım Farkı Düşümü"
            tone = "negative"
            kaynak = h.kaynak_depo.depo_adi if h.kaynak_depo else "-"
            detail = f"{kaynak} — {format_tr_number(h.miktar, 3)} {birim} düşüldü"
        else:
            title = h.hareket_tipi
            tone = "neutral"
            detail = f"Miktar: {format_tr_number(h.miktar, 3)} {birim}"

        if h.aciklama:
            detail = f"{detail} — {h.aciklama}"

        events.append(
            {
                "sort_date": h.tarih,
                "sort_seq": h.id,
                "kind": "hareket",
                "tone": tone,
                "title": title,
                "detail": detail,
                "ref_code": h.belge_no or "",
                "siparis_id": None,
            }
        )

    # Hareket kaydı olmayan eski lotlar için temel oluşturulma olayı
    if not hareketler and lot.created_at is not None:
        events.append(
            {
                "sort_date": lot.created_at.date(),
                "sort_seq": 0,
                "kind": "giris",
                "tone": "positive",
                "title": "Stok Kartı Oluşturuldu",
                "detail": f"{lot.display_code} • {format_tr_number(lot.mevcut_miktar, 3)} {birim}",
                "ref_code": lot.effective_alis_fatura_no or "",
                "siparis_id": None,
            }
        )

    # 2) Maliyet Kalemleri (Yalnızca yetkili rollere gösterilir)
    if include_costs:
        maliyetler = list(
            session.scalars(
                select(StokMaliyetKalemleri)
                .options(joinedload(StokMaliyetKalemleri.tedarikci_cari))
                .where(StokMaliyetKalemleri.stok_lot_id == lot.id)
                .order_by(StokMaliyetKalemleri.islem_tarihi.asc(), StokMaliyetKalemleri.id.asc())
            ).all()
        )
        for m in maliyetler:
            tur_lbl = MALIYET_TURU_ETIKETLERI.get(m.maliyet_turu, m.maliyet_turu)
            title = "Alış Maliyeti Kaydedildi" if m.maliyet_turu == "ALIS" else f"Maliyet Eklendi ({tur_lbl})"
            net_str = format_currency(m.effective_net_tutar, m.para_birimi)
            usd_str = format_currency(m.usd_karsiligi, "USD")
            detail = (
                f"{m.aciklama} • Net: {net_str}"
                if m.para_birimi == "USD"
                else f"{m.aciklama} • Net: {net_str} ({usd_str})"
            )
            if m.tedarikci_cari is not None and m.cari_hareket_id is not None:
                brut_str = format_currency(m.effective_brut_tutar, m.para_birimi)
                detail = f"{detail} • Cari ({m.tedarikci_cari.unvan}): {brut_str}"
            events.append(
                {
                    "sort_date": m.islem_tarihi,
                    "sort_seq": 100000 + m.id,
                    "kind": "maliyet",
                    "tone": "critical" if m.maliyet_turu != "ALIS" else "info",
                    "title": title,
                    "detail": detail,
                    "ref_code": m.belge_no or "",
                    "siparis_id": None,
                }
            )

    # 3) Sipariş / Proforma Bağlantıları & Rezervasyonlar
    for idx, o in enumerate(get_lot_order_history(session, lot.id, firma_id=lot.firma_id), start=1):
        durum = o["durum"]
        if durum in ("ONAYLANDI", "ÜRETİMDE", "SEVKİYATA HAZIR"):
            title = "Siparişe Rezerve Edildi"
            tone = "info"
        elif durum == "SEVK EDİLDİ":
            title = "Siparişle Sevk Edildi"
            tone = "positive"
        elif durum in ("İPTAL", "REVİZE EDİLDİ"):
            title = "Rezervasyon İptal / Revize"
            tone = "negative"
        else:
            title = "Proforma Bağlantısı (Taslak)"
            tone = "neutral"

        bundle_txt = f" • Bundle {o['bundle_no']}" if o["bundle_no"] else ""
        detail = f"{o['belge_tipi']} • Müşteri: {o['cari_unvan']}{bundle_txt} [{durum}]"
        if o["durum_aciklamasi"]:
            detail = f"{detail} — {o['durum_aciklamasi']}"

        events.append(
            {
                "sort_date": o["siparis_tarihi"] or date.today(),
                "sort_seq": 200000 + idx,
                "kind": "siparis",
                "tone": tone,
                "title": title,
                "detail": detail,
                "ref_code": o["siparis_no"],
                "siparis_id": o["siparis_id"],
            }
        )

    # 4) Kesim / Fason Üretim Emirleri & Türeyen Ürünler (Kaynak Zinciri)
    for idx, c_ord in enumerate(
        get_lot_cutting_history(
            session,
            lot.id,
            kaynak_lot_id=lot.kaynak_lot_id,
            firma_id=lot.firma_id,
        ),
        start=1,
    ):
        c_durum = c_ord["durum"]
        tip_txt = "Fason İmalat" if c_ord["uretim_tipi"] == "FASON" else "Kendi Tesis Kesimi"
        fason_txt = f" • {c_ord['fason_cari_unvan']}" if c_ord.get("fason_cari_unvan") else ""
        if c_durum == "TAMAMLANDI":
            c_title = f"Kesim Tamamlandı ({tip_txt})"
            c_tone = "positive"
            c_detail = (
                f"{c_ord['toplam_uretilen_adet']} plaka / "
                f"{format_tr_number(c_ord['toplam_uretilen_m2'], 3)} m² "
                f"({c_ord['hedef_yuzey']} {format_tr_number(c_ord['hedef_kalinlik_cm'], 1)} cm)"
            )
            if c_ord.get("fire_orani_yuzde") is not None:
                c_detail = f"{c_detail} • Fire: %{format_tr_number(c_ord['fire_orani_yuzde'], 2)}"
            if c_ord.get("haric_plaka_nolari"):
                c_detail = f"{c_detail} • Hariç Tutulan: {c_ord['haric_plaka_nolari']}"
            c_detail = f"{c_detail}{fason_txt}"
            c_date = c_ord.get("tamamlanma_tarihi") or c_ord["baslangic_tarihi"]
        elif c_durum == "İPTAL":
            c_title = f"Kesim Emri İptal ({tip_txt})"
            c_tone = "negative"
            c_detail = f"Emir iptal edildi{fason_txt}"
            c_date = c_ord["baslangic_tarihi"]
        else:
            c_title = f"Kesimde ({tip_txt})"
            c_tone = "critical"
            c_detail = (
                f"Hedef: {c_ord['hedef_yuzey']} {format_tr_number(c_ord['hedef_kalinlik_cm'], 1)} cm"
                f"{fason_txt}"
            )
            c_date = c_ord["baslangic_tarihi"]

        events.append(
            {
                "sort_date": c_date or date.today(),
                "sort_seq": 250000 + idx,
                "kind": "uretim_emri",
                "tone": c_tone,
                "title": c_title,
                "detail": c_detail,
                "ref_code": c_ord["emri_no"],
                "siparis_id": None,
                "uretim_id": c_ord["id"],
            }
        )

    if lot.tureyen_lotlar:
        total_child_m2 = sum(
            (Decimal(c.mevcut_miktar or Decimal("0.000")) for c in lot.tureyen_lotlar),
            Decimal("0.000"),
        )
        first_dt = min(
            (c.created_at.date() for c in lot.tureyen_lotlar if c.created_at is not None),
            default=date.today(),
        )
        events.append(
            {
                "sort_date": first_dt,
                "sort_seq": 300000,
                "kind": "uretim",
                "tone": "positive",
                "title": "Kesimden Ürün Üretildi",
                "detail": (
                    f"{len(lot.tureyen_lotlar)} türeyen lot / plaka "
                    f"(Toplam {format_tr_number(total_child_m2, 3)})"
                ),
                "ref_code": lot.display_code,
                "siparis_id": None,
            }
        )

    events.sort(key=lambda e: (e["sort_date"], e["sort_seq"]), reverse=True)
    return events


# ============================================================================
# 10. EXCEL'DEN AKILLI TOPLU STOK İÇE AKTARMA (BLOK / PLAKA / EBATLI)
# ============================================================================


def _normalize_excel_alis_tipi(raw_val: str | None) -> str:
    txt = tr_upper((raw_val or "").strip())
    if not txt or txt in ("YURT_ICI_KDVLI", "YURT İÇİ — KDV'Lİ", "YURT İÇİ (KDV'Lİ)"):
        return "YURT İÇİ (KDV'Lİ)"
    if txt in ("YURT_ICI_KDVSIZ", "YURT İÇİ — KDV'SİZ", "YURT İÇİ (KDV'SİZ)", "İSTİSNA / MUAF"):
        return "İSTİSNA / MUAF"
    if txt in ("İTHALAT", "ITHALAT"):
        return "İTHALAT"
    if txt in ALIS_TIPLERI:
        return txt
    return "YURT İÇİ (KDV'Lİ)"


def _normalize_excel_fatura_durumu(raw_val: str | None) -> str:
    txt = tr_upper((raw_val or "").strip())
    if not txt or txt in ("FATURALI", "FATURALI — MAL + FATURA BİRLİKTE", FATURA_DURUMLARI[0]):
        return FATURA_DURUMLARI[0]
    if txt in ("FATURA_BEKLENIYOR", "FATURA BEKLENİYOR", FATURA_BEKLEYEN_DURUM):
        return FATURA_BEKLEYEN_DURUM
    if txt in FATURA_DURUMLARI:
        return txt
    return FATURA_DURUMLARI[0]


def _normalize_excel_kaynak(raw_val: str | None) -> str:
    txt = tr_upper((raw_val or "").strip())
    if txt in ("ÜRETİM", "URETIM", "KENDI_URETIM", "KENDİ ÜRETİM / STOK GİRİŞİ"):
        return "ÜRETİM"
    return "SATIN ALMA"


def _normalize_excel_fiyat_birimi(raw_val: str | None, kategori: str) -> str:
    txt = tr_upper((raw_val or "").strip()).replace("²", "2").replace("³", "3")
    if txt in ("M2", "TON", "ADET", "M3"):
        return txt
    return "TON" if kategori == "BLOK" else "M2"


def _resolve_existing_block_slab_sequence(
    session: Session,
    ana_lot_kodu: str,
) -> tuple[set[str], int]:
    """Bir blok/parti kodu altında mevcut tekil plaka kodlarını ve en yüksek sıra numarasını döndürür."""
    rows = session.execute(
        select(StokLotlari.lot_no, StokLotlari.plaka_sira_no).where(
            or_(
                StokLotlari.lot_no.ilike(f"{ana_lot_kodu}-%"),
                StokLotlari.ana_lot_kodu == ana_lot_kodu,
            )
        )
    ).all()
    existing_codes: set[str] = set()
    max_seq = -1
    prefix_re = re.compile(rf"^{re.escape(ana_lot_kodu)}-(\d+)$", re.IGNORECASE)
    for lot_no, sira_no in rows:
        if lot_no:
            existing_codes.add(lot_no.upper())
            m = prefix_re.match(lot_no.strip())
            if m:
                n = int(m.group(1))
                if n > max_seq:
                    max_seq = n
        if sira_no is not None and int(sira_no) > max_seq:
            max_seq = int(sira_no)
    return existing_codes, max_seq


def import_stock_rows_from_excel(
    session: Session,
    *,
    file_bytes: bytes,
    filename: str,
    form: dict[str, Any],
    mapping: dict[str, Any],
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[list[StokLotlari], dict[str, Any], list[str]]:
    """Excel dosyasından BLOK, PLAKA veya EBATLI stoklarını tek atomik transaction ile içeri alır.

    KDV ayrıştırma kuralı birebir uygulanır: `kdv_dahil=True` ise stoğun birim maliyetine ve
    `ALIS` maliyet satırına yalnızca KDV hariç `net_tutar` yansır; tedarikçi carisi seçili ve
    faturalıysa cari hesabına KDV dahil `brut_tutar` işlenir.
    """
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()

    kategori = tr_upper((form.get("kategori") or "PLAKA").strip())
    if kategori not in STOK_KATEGORILERI:
        return [], {}, ["Geçerli bir ürün tipi seçiniz (BLOK, PLAKA veya EBATLI)."]

    sheet_name = (form.get("sheet_name") or "").strip()

    # Ortak Adım 4 alanları
    depo_id = _parse_optional_fk(form.get("depo_id"))
    depo = session.get(Depolar, depo_id) if depo_id is not None else None
    if depo is None or not depo.aktif:
        errors.append("Hedef Depo seçimi zorunludur.")
    elif resolved_firma is not None and depo.firma_id not in (None, resolved_firma):
        errors.append("Seçilen hedef depo aktif firmaya ait değil.")

    kaynak = _normalize_excel_kaynak(form.get("kaynak"))
    konum = tr_upper_opt(form.get("konum"))
    ortak_blok_no = code_upper_opt(form.get("ortak_blok_no") or form.get("blok_no"))
    ortak_aciklama = tr_upper_opt(form.get("aciklama"))

    tedarikci_id = _parse_optional_fk(form.get("tedarikci_id"))
    if tedarikci_id is not None:
        tedarikci_obj = session.get(Cariler, tedarikci_id)
        if tedarikci_obj is None or not tedarikci_obj.aktif:
            errors.append("Seçilen tedarikçi / üretici carisi bulunamadı veya pasif.")
        elif resolved_firma is not None and tedarikci_obj.firma_id not in (None, resolved_firma):
            errors.append("Seçilen tedarikçi / üretici carisi aktif firmaya ait değil.")

    para_birimi = code_upper(form.get("para_birimi") or "USD")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir döviz cinsi seçiniz (USD, EUR, TRY).")

    common_alis_fiyati = Decimal("0.00")
    raw_fiyat = (str(form.get("alis_fiyati") or "")).strip()
    if raw_fiyat:
        try:
            common_alis_fiyati = parse_decimal(raw_fiyat, decimals=2, allow_negative=False)
        except ValueError as exc:
            errors.append(f"Alış Fiyatı (ortak): {exc}")

    fiyat_birimi = _normalize_excel_fiyat_birimi(form.get("fiyatlandirma_birimi"), kategori)
    alis_tipi = _normalize_excel_alis_tipi(form.get("alis_tipi"))
    fatura_durumu = _normalize_excel_fatura_durumu(form.get("fatura_durumu"))
    fatura_no = code_upper_opt(form.get("fatura_no"))
    kdv_dahil = is_checked(form.get("kdv_dahil"))

    if alis_tipi == "YURT İÇİ (KDV'Lİ)":
        raw_kdv = (str(form.get("kdv_orani")) if form.get("kdv_orani") is not None else "").strip()
        if raw_kdv != "":
            try:
                alis_kdv_orani = parse_decimal(raw_kdv, decimals=2, allow_negative=False)
                if alis_kdv_orani < Decimal("0.00") or alis_kdv_orani > Decimal("100.00"):
                    errors.append("KDV oranı %0 ile %100 arasında olmalıdır.")
                    alis_kdv_orani = Decimal("20.00")
            except ValueError as exc:
                errors.append(f"KDV Oranı: {exc}")
                alis_kdv_orani = Decimal("20.00")
        else:
            alis_kdv_orani = Decimal("20.00")
    else:
        alis_kdv_orani = Decimal("0.00")
        kdv_dahil = False

    giris_tarihi = date.today()
    try:
        parsed_giris = _parse_optional_date(form.get("giris_tarihi"), "Giriş Tarihi")
        if parsed_giris is not None:
            giris_tarihi = parsed_giris
    except ValueError as exc:
        errors.append(str(exc))

    fatura_tarihi: date | None = None
    try:
        fatura_tarihi = _parse_optional_date(form.get("fatura_tarihi"), "Alış / Fatura Tarihi")
    except ValueError as exc:
        errors.append(str(exc))

    default_kalinlik = Decimal("2.00")
    raw_kal = (str(form.get("kalinlik_cm") or "")).strip()
    if raw_kal:
        try:
            default_kalinlik = parse_decimal(raw_kal, decimals=2, allow_negative=False)
            if default_kalinlik <= Decimal("0.00"):
                errors.append("Ortak kalınlık (cm) sıfırdan büyük olmalıdır.")
        except ValueError as exc:
            errors.append(f"Ortak Kalınlık (cm): {exc}")

    baslangic_plaka_no, start_errs = parse_optional_start_slab_number(form.get("baslangic_plaka_no"))
    errors.extend(start_errs)
    haric_plaka_set, haric_plaka_str, excl_errs = parse_excluded_slab_numbers_csv(
        form.get("haric_plaka_nolari")
    )
    errors.extend(excl_errs)

    # Taş Cinsi & Yüzey İşlemi sözlükleri
    all_tas = list(
        session.scalars(select(TasCinsleri).where(TasCinsleri.aktif.is_(True))).all()
    )
    tas_by_norm = {normalize_header_text(t.ad): t for t in all_tas}
    all_yuzey = list(
        session.scalars(select(YuzeyIslemleri).where(YuzeyIslemleri.aktif.is_(True))).all()
    )
    yuzey_by_norm = {normalize_header_text(y.ad): y for y in all_yuzey}

    common_tas_id = _parse_optional_fk(form.get("tas_cinsi_id"))
    common_tas_obj = session.get(TasCinsleri, common_tas_id) if common_tas_id is not None else None
    common_cinsi_text = tr_upper((form.get("cinsi") or "").strip())
    if common_tas_obj is None and common_cinsi_text:
        common_tas_obj = tas_by_norm.get(normalize_header_text(common_cinsi_text))

    common_yuzey_id = _parse_optional_fk(form.get("yuzey_islemi_id"))
    common_yuzey_obj = (
        session.get(YuzeyIslemleri, common_yuzey_id) if common_yuzey_id is not None else None
    )
    common_yuzey_text = tr_upper((form.get("yuzey_islemi") or "").strip())
    if common_yuzey_obj is None and common_yuzey_text:
        common_yuzey_obj = yuzey_by_norm.get(normalize_header_text(common_yuzey_text))

    default_birim_agirlik: Decimal | None = None
    if (
        common_tas_obj is not None
        and common_tas_obj.ozgul_agirlik is not None
        and Decimal(common_tas_obj.ozgul_agirlik) > Decimal("0.00")
    ):
        default_birim_agirlik = Decimal(common_tas_obj.ozgul_agirlik).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    # Excel satırlarını ayrıştır
    try:
        parsed = parse_mapped_excel_rows(
            file_bytes,
            filename,
            sheet_name=sheet_name,
            kategori=kategori,
            mapping=mapping,
            default_kalinlik_cm=default_kalinlik,
            default_birim_agirlik=default_birim_agirlik,
            mode="stok",
        )
    except ValueError as exc:
        return [], {}, [str(exc)]

    errors.extend(parsed["errors"])
    rows = parsed["rows"]
    if not rows and not errors:
        errors.append("Excel dosyasında içe aktarılacak geçerli veri satırı bulunamadı.")

    # Satır bazlı Taş Cinsi / Yüzey / Tonaj ön doğrulaması (atomik garanti)
    prepared_rows: list[dict[str, Any]] = []
    for r in rows:
        excel_row = r["excel_row"]
        row_cinsi_raw = (r.get("cinsi") or "").strip()
        row_tas_obj = (
            tas_by_norm.get(normalize_header_text(row_cinsi_raw))
            if row_cinsi_raw
            else common_tas_obj
        )
        row_cinsi = (
            row_tas_obj.ad
            if row_tas_obj is not None
            else (tr_upper(row_cinsi_raw) if row_cinsi_raw else (common_tas_obj.ad if common_tas_obj else common_cinsi_text))
        )
        if not row_cinsi:
            errors.append(
                f"Satır {excel_row}: Taş cinsi belirlenemedi (Excel'de Cins sütunu eşleştirin veya Adım 4'te ortak cins seçin)."
            )
            continue

        row_yuzey_obj = None
        row_yuzey = "HAM"
        if kategori in ("PLAKA", "EBATLI"):
            row_yuzey_raw = (r.get("yuzey_islemi") or "").strip()
            row_yuzey_obj = (
                yuzey_by_norm.get(normalize_header_text(row_yuzey_raw))
                if row_yuzey_raw
                else common_yuzey_obj
            )
            row_yuzey = (
                row_yuzey_obj.ad
                if row_yuzey_obj is not None
                else (
                    tr_upper(row_yuzey_raw)
                    if row_yuzey_raw
                    else (common_yuzey_obj.ad if common_yuzey_obj else common_yuzey_text)
                )
            )
            if not row_yuzey:
                errors.append(
                    f"Satır {excel_row}: {kategori} için Özellik / Yüzey işlemi belirlenemedi (Excel'den eşleştirin veya Adım 4'te ortak yüzey seçin)."
                )
                continue

        row_birim_agirlik: Decimal | None = None
        if (
            row_tas_obj is not None
            and row_tas_obj.ozgul_agirlik is not None
            and Decimal(row_tas_obj.ozgul_agirlik) > Decimal("0.00")
        ):
            row_birim_agirlik = Decimal(row_tas_obj.ozgul_agirlik).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        elif default_birim_agirlik is not None:
            row_birim_agirlik = default_birim_agirlik

        if kategori == "BLOK":
            row_blok_code = code_upper_opt(r.get("blok_no")) or ortak_blok_no
            if not row_blok_code:
                errors.append(
                    f"Satır {excel_row}: Blok No bulunamadı; Blok No sütununu eşleştirin veya Ortak Blok / Parti No girin."
                )
                continue
            r["resolved_blok_no"] = row_blok_code
            row_tonaj = r.get("tonaj")
            if row_tonaj is None and row_birim_agirlik is not None:
                row_tonaj = (r["hacim_m3"] * row_birim_agirlik).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                )
            if fiyat_birimi == "TON" and (row_tonaj is None or row_tonaj <= Decimal("0.000")):
                errors.append(
                    f"Satır {excel_row}: Fiyat birimi 'ton' seçili ancak Tonaj hesaplanamadı "
                    "(Excel'de Tonaj sütunu eşleştirin veya taş cinsine özgül ağırlık tanımlayın)."
                )
                continue
            r["resolved_tonaj"] = row_tonaj
        elif kategori == "PLAKA":
            # Excel satırından gelen Blok No her zaman birincil; Adım 4 ortak blok yalnızca yedektir
            row_blok_code = code_upper_opt(r.get("blok_no")) or ortak_blok_no
            if not row_blok_code:
                errors.append(
                    f"Satır {excel_row}: Blok No bulunamadı; Blok No sütununu eşleştirin veya Ortak Blok / Parti No girin."
                )
                continue
            r["resolved_blok_no"] = row_blok_code

        r["resolved_tas_obj"] = row_tas_obj
        r["resolved_cinsi"] = row_cinsi
        r["resolved_yuzey_obj"] = row_yuzey_obj
        r["resolved_yuzey"] = row_yuzey
        r["resolved_birim_agirlik"] = row_birim_agirlik
        prepared_rows.append(r)

    if errors or depo is None:
        # Tüm PLAKA satırlarında Blok No eksikse kullanıcıya tek net özet uyarı göster
        if (
            kategori in ("PLAKA", "BLOK")
            and rows
            and not ortak_blok_no
            and all(not code_upper_opt(r.get("blok_no")) for r in rows)
        ):
            non_blok_errs = [e for e in errors if "Blok No bulunamadı" not in e]
            return (
                [],
                {},
                ["Blok No sütununu eşleştirin veya Ortak Blok / Parti No girin.", *non_blok_errs],
            )
        return [], {}, errors

    eff_cost_date = fatura_tarihi or giris_tarihi
    try:
        kur_val, _ = get_usd_conversion_rate(session, eff_cost_date, para_birimi)
    except KurBulunamadiError as exc:
        session.rollback()
        return [], {}, [str(exc)]

    def _merge_notes(row_note: str | None) -> str | None:
        parts: list[str] = []
        if konum:
            parts.append(f"KONUM: {konum}")
        if ortak_aciklama:
            parts.append(ortak_aciklama)
        if row_note:
            clean_rn = tr_upper(row_note.strip())
            if clean_rn and clean_rn not in parts:
                parts.append(clean_rn)
        return " | ".join(parts) if parts else None

    created_lots: list[StokLotlari] = []
    created_cost_items: list[StokMaliyetKalemleri] = []
    batch_total_net = Decimal("0.00")
    batch_total_kdv = Decimal("0.00")
    batch_total_brut = Decimal("0.00")
    hareket_tipi = "Üretim Girişi" if kaynak == "ÜRETİM" else "Giriş / Satınalma"

    def _record_lot_alis_cost(
        lot_obj: StokLotlari,
        raw_unit_price: Decimal,
        price_qty: Decimal,
    ) -> None:
        nonlocal batch_total_net, batch_total_kdv, batch_total_brut
        raw_total = (raw_unit_price * price_qty).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if raw_total <= Decimal("0.00"):
            return
        net_tutar, kdv_tutari, brut_tutar = calculate_tax_breakdown(
            raw_total,
            alis_kdv_orani,
            kdv_dahil=kdv_dahil,
        )
        usd_val = convert_amount_to_usd(net_tutar, para_birimi, kur_val)

        # Stoğun birim maliyeti KDV hariç net tutara göre güncellenir
        if lot_obj.mevcut_miktar and lot_obj.mevcut_miktar > Decimal("0.000"):
            if price_qty == lot_obj.mevcut_miktar:
                net_unit, _, _ = calculate_tax_breakdown(
                    raw_unit_price,
                    alis_kdv_orani,
                    kdv_dahil=kdv_dahil,
                )
                lot_obj.birim_maliyet = net_unit
            else:
                lot_obj.birim_maliyet = (net_tutar / lot_obj.mevcut_miktar).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )

        cost_item = StokMaliyetKalemleri(
            firma_id=lot_obj.firma_id,
            stok_lot_id=lot_obj.id,
            maliyet_turu="ALIS",
            aciklama=f"{lot_obj.kategori or 'STOK'} ALIŞ MALİYETİ (EXCEL - {lot_obj.display_code})",
            belge_no=lot_obj.effective_alis_fatura_no or lot_obj.display_code,
            islem_tarihi=eff_cost_date,
            tutar=raw_total,
            para_birimi=para_birimi,
            kur_degeri=kur_val,
            usd_karsiligi=usd_val,
            tedarikci_cari_id=tedarikci_id,
            kdv_orani=alis_kdv_orani,
            kdv_dahil=kdv_dahil,
            net_tutar=net_tutar,
            kdv_tutari=kdv_tutari,
            brut_tutar=brut_tutar,
            cari_hareket_id=None,
            olusturan_id=user_id,
        )
        session.add(cost_item)
        session.flush()
        created_cost_items.append(cost_item)
        batch_total_net = (batch_total_net + net_tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        batch_total_kdv = (batch_total_kdv + kdv_tutari).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        batch_total_brut = (batch_total_brut + brut_tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    try:
        next_lot_seq = _reserve_next_lot_number(session)

        if kategori == "BLOK":
            for r in prepared_rows:
                blok_no = code_upper(r["blok_no"])
                hacim_m3: Decimal = r["hacim_m3"]
                tonaj: Decimal | None = r.get("resolved_tonaj")
                row_ba: Decimal | None = r.get("resolved_birim_agirlik")
                row_tas_obj = r.get("resolved_tas_obj")
                row_cinsi: str = r["resolved_cinsi"]
                row_price = r["alis_fiyati"] if r.get("alis_fiyati") is not None else common_alis_fiyati

                blok_kg: Decimal | None = None
                if tonaj is not None and tonaj > Decimal("0.000"):
                    blok_kg = (tonaj * Decimal("1000")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                elif row_ba is not None:
                    blok_kg = (hacim_m3 * row_ba * Decimal("1000")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )

                if fiyat_birimi == "TON":
                    unit_code = "ton"
                    miktar = tonaj if tonaj is not None else hacim_m3
                    price_qty = miktar
                elif fiyat_birimi == "M3":
                    unit_code = "m3"
                    miktar = hacim_m3
                    price_qty = hacim_m3
                elif fiyat_birimi == "ADET":
                    unit_code = "adet"
                    miktar = Decimal("1.000")
                    price_qty = Decimal("1.000")
                else:
                    unit_code = "ton" if tonaj is not None else "m3"
                    miktar = tonaj if tonaj is not None else hacim_m3
                    price_qty = miktar

                urun = _resolve_or_create_urun(
                    session,
                    kategori="BLOK",
                    cinsi=row_cinsi,
                    birim=unit_code,
                    yuzey_islemi="HAM",
                    firma_id=resolved_firma,
                )
                next_lot_seq += 1
                lot_no = f"LOT-{next_lot_seq:04d}"

                lot = StokLotlari(
                    firma_id=resolved_firma,
                    lot_no=lot_no,
                    urun_id=urun.id,
                    depo_id=depo.id,
                    tedarikci_id=tedarikci_id,
                    tedarikci_cari_id=tedarikci_id,
                    kategori="BLOK",
                    cinsi=row_cinsi,
                    tas_cinsi_id=row_tas_obj.id if row_tas_obj else None,
                    yuzey_islemi="HAM",
                    blok_no=blok_no,
                    kaynak=kaynak,
                    alis_tipi=alis_tipi,
                    fiyatlandirma_birimi=fiyat_birimi if fiyat_birimi in FIYATLANDIRMA_BIRIMLERI else "TON",
                    en_cm=r["en_cm"],
                    boy_cm=r["boy_cm"],
                    yukseklik_cm=r["yukseklik_cm"],
                    tonaj=tonaj,
                    hacim_m3=hacim_m3,
                    birim_agirlik=row_ba,
                    agirlik_kg=blok_kg,
                    adet=1,
                    mevcut_miktar=miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
                    birim_maliyet=Decimal("0.00"),
                    para_birimi=para_birimi,
                    fatura_durumu=fatura_durumu,
                    fatura_no=fatura_no,
                    fatura_tarihi=fatura_tarihi,
                    alis_fatura_no=fatura_no,
                    alis_fatura_tarihi=fatura_tarihi,
                    kdv_dahil=kdv_dahil,
                    durum="Stokta",
                    notlar=_merge_notes(r.get("aciklama")),
                )
                lot.validate_quantity_constraints()
                session.add(lot)
                session.flush()
                _record_lot_alis_cost(lot, row_price, price_qty)

                session.add(
                    StokHareketleri(
                        firma_id=resolved_firma,
                        tarih=giris_tarihi,
                        hareket_tipi=hareket_tipi,
                        lot_id=lot.id,
                        urun_id=urun.id,
                        kaynak_depo_id=None,
                        hedef_depo_id=depo.id,
                        miktar=lot.mevcut_miktar,
                        birim_fiyat=lot.birim_maliyet,
                        aciklama=f"EXCEL TOPLU BLOK GİRİŞİ ({blok_no})",
                    )
                )
                created_lots.append(lot)

        elif kategori == "PLAKA":
            # Her ana blok kodu için ayrı sıra numarası ve mevcut kod önbelleği tut
            block_seq_state: dict[str, dict[str, Any]] = {}

            def _get_block_state(ana_kod: str) -> dict[str, Any]:
                if ana_kod not in block_seq_state:
                    existing_codes, max_existing = _resolve_existing_block_slab_sequence(
                        session, ana_kod
                    )
                    if baslangic_plaka_no is not None:
                        start_seq = baslangic_plaka_no
                    else:
                        start_seq = (max_existing + 1) if max_existing >= 0 else 1
                    block_seq_state[ana_kod] = {
                        "existing_codes": existing_codes,
                        "current_seq": start_seq,
                    }
                return block_seq_state[ana_kod]

            for r in prepared_rows:
                row_blok = r["resolved_blok_no"]
                ana_lot_kodu = row_blok

                st = _get_block_state(ana_lot_kodu)
                row_tas_obj = r.get("resolved_tas_obj")
                row_yuzey_obj = r.get("resolved_yuzey_obj")
                row_cinsi = r["resolved_cinsi"]
                row_yuzey = r["resolved_yuzey"]
                row_ba: Decimal | None = r.get("resolved_birim_agirlik")
                row_price = r["alis_fiyati"] if r.get("alis_fiyati") is not None else common_alis_fiyati

                urun = _resolve_or_create_urun(
                    session,
                    kategori="PLAKA",
                    cinsi=row_cinsi,
                    birim="m2",
                    yuzey_islemi=row_yuzey,
                    firma_id=resolved_firma,
                )

                single_m2: Decimal = r["single_m2"]
                single_kg = (
                    StokLotlari.calculate_slab_weight_kg(
                        r["boy_cm"], r["yukseklik_cm"], r["kalinlik_cm"], row_ba
                    )
                    if row_ba is not None
                    else None
                )
                row_adet = int(r["adet"])

                for _ in range(row_adet):
                    seq = int(st["current_seq"])
                    while True:
                        if seq in haric_plaka_set:
                            seq += 1
                            continue
                        pad = max(2, len(str(seq)))
                        cand_code = f"{ana_lot_kodu}-{seq:0{pad}d}"
                        if cand_code.upper() in st["existing_codes"]:
                            seq += 1
                            continue
                        break

                    lot_no = f"{ana_lot_kodu}-{seq:0{max(2, len(str(seq)))}d}"
                    st["existing_codes"].add(lot_no.upper())
                    st["current_seq"] = seq + 1

                    if fiyat_birimi == "ADET":
                        price_qty = Decimal("1.000")
                    elif fiyat_birimi == "TON" and single_kg is not None:
                        price_qty = (single_kg / Decimal("1000")).quantize(
                            QTY_QUANT, rounding=ROUND_HALF_UP
                        )
                    else:
                        price_qty = single_m2

                    lot = StokLotlari(
                        firma_id=resolved_firma,
                        lot_no=lot_no,
                        ana_lot_kodu=ana_lot_kodu,
                        plaka_sira_no=seq,
                        urun_id=urun.id,
                        depo_id=depo.id,
                        tedarikci_id=tedarikci_id,
                        tedarikci_cari_id=tedarikci_id,
                        kategori="PLAKA",
                        cinsi=row_cinsi,
                        tas_cinsi_id=row_tas_obj.id if row_tas_obj else None,
                        yuzey_islemi=row_yuzey,
                        yuzey_islemi_id=row_yuzey_obj.id if row_yuzey_obj else None,
                        blok_no=row_blok,
                        plaka_baslangic_no=str(seq),
                        kaynak=kaynak,
                        alis_tipi=alis_tipi,
                        fiyatlandirma_birimi=fiyat_birimi,
                        boy_cm=r["boy_cm"],
                        yukseklik_cm=r["yukseklik_cm"],
                        kalinlik_cm=r["kalinlik_cm"],
                        adet=1,
                        mevcut_miktar=single_m2,
                        birim_agirlik=row_ba,
                        agirlik_kg=single_kg,
                        birim_maliyet=Decimal("0.00"),
                        para_birimi=para_birimi,
                        fatura_durumu=fatura_durumu,
                        fatura_no=fatura_no,
                        fatura_tarihi=fatura_tarihi,
                        alis_fatura_no=fatura_no,
                        alis_fatura_tarihi=fatura_tarihi,
                        kdv_dahil=kdv_dahil,
                        durum="Stokta",
                        notlar=_merge_notes(r.get("aciklama")),
                    )
                    lot.validate_quantity_constraints()
                    session.add(lot)
                    session.flush()
                    _record_lot_alis_cost(lot, row_price, price_qty)

                    session.add(
                        StokHareketleri(
                            firma_id=resolved_firma,
                            tarih=giris_tarihi,
                            hareket_tipi=hareket_tipi,
                            lot_id=lot.id,
                            urun_id=urun.id,
                            kaynak_depo_id=None,
                            hedef_depo_id=depo.id,
                            miktar=lot.mevcut_miktar,
                            birim_fiyat=lot.birim_maliyet,
                            aciklama=f"EXCEL TOPLU PLAKA GİRİŞİ ({lot_no})",
                        )
                    )
                    created_lots.append(lot)

        elif kategori == "EBATLI":
            for r in prepared_rows:
                row_tas_obj = r.get("resolved_tas_obj")
                row_yuzey_obj = r.get("resolved_yuzey_obj")
                row_cinsi = r["resolved_cinsi"]
                row_yuzey = r["resolved_yuzey"]
                row_ba: Decimal | None = r.get("resolved_birim_agirlik")
                row_price = r["alis_fiyati"] if r.get("alis_fiyati") is not None else common_alis_fiyati
                kasa_no = code_upper_opt(r.get("kasa_no")) or ortak_blok_no
                row_m2: Decimal = r["row_m2"]
                row_adet = int(r["adet"])

                ebat_kg = (
                    (
                        row_m2
                        * (r["kalinlik_cm"] / Decimal("100"))
                        * row_ba
                        * Decimal("1000")
                    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    if row_ba is not None
                    else None
                )

                urun = _resolve_or_create_urun(
                    session,
                    kategori="EBATLI",
                    cinsi=row_cinsi,
                    birim="m2",
                    yuzey_islemi=row_yuzey,
                    firma_id=resolved_firma,
                )
                next_lot_seq += 1
                lot_no = f"LOT-{next_lot_seq:04d}"

                if fiyat_birimi == "ADET":
                    price_qty = Decimal(row_adet)
                elif fiyat_birimi == "TON" and ebat_kg is not None:
                    price_qty = (ebat_kg / Decimal("1000")).quantize(
                        QTY_QUANT, rounding=ROUND_HALF_UP
                    )
                else:
                    price_qty = row_m2

                lot = StokLotlari(
                    firma_id=resolved_firma,
                    lot_no=lot_no,
                    urun_id=urun.id,
                    depo_id=depo.id,
                    tedarikci_id=tedarikci_id,
                    tedarikci_cari_id=tedarikci_id,
                    kategori="EBATLI",
                    cinsi=row_cinsi,
                    tas_cinsi_id=row_tas_obj.id if row_tas_obj else None,
                    yuzey_islemi=row_yuzey,
                    yuzey_islemi_id=row_yuzey_obj.id if row_yuzey_obj else None,
                    kasa_no=kasa_no,
                    kaynak=kaynak,
                    alis_tipi=alis_tipi,
                    fiyatlandirma_birimi=fiyat_birimi,
                    boy_cm=r["boy_cm"],
                    en_cm=r["en_cm"],
                    yukseklik_cm=r["en_cm"],
                    kalinlik_cm=r["kalinlik_cm"],
                    adet=row_adet,
                    kasa_adedi=1,
                    kasa_ici_adet=row_adet,
                    mevcut_miktar=row_m2,
                    birim_agirlik=row_ba,
                    agirlik_kg=ebat_kg,
                    birim_maliyet=Decimal("0.00"),
                    para_birimi=para_birimi,
                    fatura_durumu=fatura_durumu,
                    fatura_no=fatura_no,
                    fatura_tarihi=fatura_tarihi,
                    alis_fatura_no=fatura_no,
                    alis_fatura_tarihi=fatura_tarihi,
                    kdv_dahil=kdv_dahil,
                    durum="Stokta",
                    notlar=_merge_notes(r.get("aciklama")),
                )
                lot.validate_quantity_constraints()
                session.add(lot)
                session.flush()
                _record_lot_alis_cost(lot, row_price, price_qty)

                session.add(
                    StokHareketleri(
                        firma_id=resolved_firma,
                        tarih=giris_tarihi,
                        hareket_tipi=hareket_tipi,
                        lot_id=lot.id,
                        urun_id=urun.id,
                        kaynak_depo_id=None,
                        hedef_depo_id=depo.id,
                        miktar=lot.mevcut_miktar,
                        birim_fiyat=lot.birim_maliyet,
                        aciklama=f"EXCEL TOPLU EBATLI GİRİŞİ ({kasa_no or lot_no})",
                    )
                )
                created_lots.append(lot)

        # Tedarikçi (cari) seçildiyse ve faturalıysa KDV dahil toplam fatura tutarını tek cari hareket olarak işle
        cari_hareket_id: int | None = None
        if (
            tedarikci_id is not None
            and kaynak != "ÜRETİM"
            and fatura_durumu != FATURA_BEKLEYEN_DURUM
            and batch_total_brut > Decimal("0.00")
            and created_lots
        ):
            first_code = created_lots[0].display_code
            last_code = created_lots[-1].display_code
            range_ref = first_code if len(created_lots) == 1 else f"{first_code}..{last_code}"
            ftr_part = f" [Ftr: {fatura_no}]" if fatura_no else ""
            ch = create_cari_hareket(
                session,
                firma_id=resolved_firma,
                cari_id=tedarikci_id,
                tarih=eff_cost_date,
                hareket_tipi="ALIS_FATURASI",
                belge_no=fatura_no or first_code,
                aciklama=f"{range_ref} ({len(created_lots)} {kategori}) - Excel Alış Faturası{ftr_part}",
                para_birimi=para_birimi,
                borc=Decimal("0.00"),
                alacak=batch_total_brut,
                kur_degeri=kur_val,
                kaynak_modul="stok_excel_import",
                kaynak_id=created_lots[0].id,
                olusturan_id=user_id,
            )
            cari_hareket_id = ch.id
            for ci in created_cost_items:
                ci.cari_hareket_id = ch.id
            session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return [], {}, [str(exc)]
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        return [], {}, [f"Excel içe aktarma sırasında beklenmeyen hata: {exc}"]

    log_audit(
        session,
        modul="STOK",
        islem_turu="EXCEL_ICE_AKTAR",
        belge_kodu=(
            created_lots[0].display_code
            if len(created_lots) == 1
            else f"{created_lots[0].display_code} .. {created_lots[-1].display_code}"
        ),
        gerekce=f"Excel'den {len(created_lots)} adet {kategori} içe aktarıldı ({filename})",
        sonraki={
            "kategori": kategori,
            "adet": len(created_lots),
            "dosya": filename,
            "toplam_net": batch_total_net,
            "toplam_brut": batch_total_brut,
            "para_birimi": para_birimi,
            "cari_hareket_id": cari_hareket_id,
        },
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(session)
    if not ok:
        return [], {}, [err or "Excel içe aktarma kaydedilemedi."]

    meta = {
        "kategori": kategori,
        "count": len(created_lots),
        "skipped_count": parsed["skipped_count"],
        "total_net": batch_total_net,
        "total_kdv": batch_total_kdv,
        "total_brut": batch_total_brut,
        "para_birimi": para_birimi,
        "cari_hareket_id": cari_hareket_id,
        "haric_plaka_nolari": haric_plaka_str,
        "first_code": created_lots[0].display_code if created_lots else "",
        "last_code": created_lots[-1].display_code if created_lots else "",
    }
    return created_lots, meta, []


import_stock_from_excel = import_stock_rows_from_excel



# ============================================================================
# 11. GEREKÇELİ & DENETİM İZLİ TEKİL / TOPLU STOK SİLME
# ============================================================================

MIN_DELETE_REASON_LENGTH = 5
_ENTRY_MOVEMENT_TYPES: tuple[str, ...] = ("Giriş / Satınalma", "Üretim Girişi")


def _build_lot_delete_snapshot(session: Session, lot: StokLotlari) -> dict[str, Any]:
    """Silinecek stoğun kimlik, ölçü, maliyet ve cari bilgilerinin denetim anlık görüntüsünü üretir."""
    cost_rows = [
        {
            "maliyet_turu": c.maliyet_turu,
            "belge_no": c.belge_no,
            "tutar": str(c.tutar),
            "para_birimi": c.para_birimi,
            "net_tutar": str(c.net_tutar) if c.net_tutar is not None else None,
            "brut_tutar": str(c.brut_tutar) if c.brut_tutar is not None else None,
            "usd_karsiligi": str(c.usd_karsiligi) if c.usd_karsiligi is not None else None,
            "cari_hareket_id": c.cari_hareket_id,
        }
        for c in lot.maliyet_kalemleri
    ]
    return {
        "stok_kodu": lot.display_code,
        "lot_no": lot.lot_no,
        "kategori": lot.kategori,
        "cinsi": lot.cinsi,
        "yuzey_islemi": lot.yuzey_islemi,
        "blok_no": lot.blok_no,
        "ana_lot_kodu": lot.ana_lot_kodu,
        "plaka_sira_no": lot.plaka_sira_no,
        "kasa_no": lot.kasa_no,
        "depo": lot.depo.depo_adi if lot.depo else None,
        "tedarikci": lot.effective_tedarikci.unvan if lot.effective_tedarikci else None,
        "boy_cm": lot.boy_cm,
        "yukseklik_cm": lot.yukseklik_cm,
        "en_cm": lot.en_cm,
        "kalinlik_cm": lot.kalinlik_cm,
        "adet": lot.adet,
        "mevcut_miktar": lot.mevcut_miktar,
        "birim_maliyet": lot.birim_maliyet,
        "para_birimi": lot.para_birimi,
        "fatura_no": lot.effective_alis_fatura_no,
        "durum": lot.durum,
        "maliyet_kalemleri": cost_rows,
    }


def check_lot_delete_blockers(session: Session, lot: StokLotlari) -> list[str]:
    """Bir stoğun silinmesini engelleyen durum / sipariş / kesim / hareket bağımlılıklarını döndürür."""
    reasons: list[str] = []
    code = lot.display_code
    if lot.durum != "Stokta":
        reasons.append(f"'{lot.durum}' durumunda (yalnızca 'Stokta' durumundaki stoklar silinebilir)")

    orders = get_lot_order_history(session, lot.id, firma_id=None)
    if orders:
        order_nos = ", ".join(sorted({str(o["siparis_no"]) for o in orders}))
        reasons.append(f"sipariş / proforma kaydına bağlı ({order_nos})")

    cutting = get_lot_cutting_history(session, lot.id, firma_id=None)
    if cutting:
        reasons.append(
            "kesim emrine girmiş (" + ", ".join(sorted({str(c["emri_no"]) for c in cutting})) + ")"
        )
    if lot.kaynak_lot_id is not None:
        reasons.append("kesim / üretimden türemiş (kaynak bloğa bağlı) plaka")
    child_count = int(
        session.scalar(select(func.count(StokLotlari.id)).where(StokLotlari.kaynak_lot_id == lot.id))
        or 0
    )
    if child_count:
        reasons.append(f"kendisinden türeyen {child_count} stok kaydı var")

    other_moves = int(
        session.scalar(
            select(func.count(StokHareketleri.id)).where(
                StokHareketleri.lot_id == lot.id,
                StokHareketleri.hareket_tipi.notin_(_ENTRY_MOVEMENT_TYPES),
            )
        )
        or 0
    )
    if other_moves:
        reasons.append(f"transfer / çıkış / düzeltme hareketi görmüş ({other_moves} hareket)")

    from core.inventory import find_ortaklik_link_for_source

    linked_ort = find_ortaklik_link_for_source(session, ("BLOK", "PLAKA", "EBATLI"), lot.id)
    if linked_ort:
        reasons.append(f"iş ortaklığına bağlı ({linked_ort})")

    return [f"{code}: {r}" for r in reasons]


def delete_stock_lots(
    session: Session,
    lot_ids: list[int],
    gerekce: str,
    *,
    firma_id: int | None = None,
) -> tuple[list[str], list[str]]:
    """Seçili stokları zorunlu gerekçeyle atomik siler; denetim kaydı, maliyet ve cari temizliğini yapar.

    Döndürür: (silinen_stok_kodları, hatalar). Hata varsa hiçbir stok silinmez (hep ya da hiç).
    """
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < MIN_DELETE_REASON_LENGTH:
        return [], [
            f"Silme gerekçesi zorunludur (en az {MIN_DELETE_REASON_LENGTH} karakter)."
        ]
    clean_ids = sorted({int(i) for i in lot_ids if i})
    if not clean_ids:
        return [], ["Silinecek en az bir stok seçiniz."]

    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    lock_stmt = select(StokLotlari.id).where(StokLotlari.id.in_(clean_ids)).order_by(StokLotlari.id)
    if resolved_firma is not None:
        lock_stmt = lock_stmt.where(StokLotlari.firma_id == resolved_firma)
    # Outer-join FOR UPDATE PostgreSQL kısıtını aşmak için önce lot satırlarını artan ID sırasıyla kilitle
    locked_ids = list(session.scalars(apply_for_update(session, lock_stmt)).all())
    if len(locked_ids) != len(clean_ids):
        return [], ["Seçilen stoklardan bazıları bulunamadı veya aktif firmaya ait değil."]

    stmt = (
        select(StokLotlari)
        .options(
            joinedload(StokLotlari.depo),
            joinedload(StokLotlari.tedarikci),
            joinedload(StokLotlari.tedarikci_cari),
            joinedload(StokLotlari.maliyet_kalemleri),
        )
        .where(StokLotlari.id.in_(clean_ids))
    )
    if resolved_firma is not None:
        stmt = stmt.where(StokLotlari.firma_id == resolved_firma)
    lots = list(session.scalars(stmt.execution_options(populate_existing=True)).unique().all())
    if len(lots) != len(clean_ids):
        return [], ["Seçilen stoklardan bazıları bulunamadı veya aktif firmaya ait değil."]

    errors: list[str] = []
    for lot in lots:
        errors.extend(check_lot_delete_blockers(session, lot))
    if errors:
        return [], errors

    deleted_codes: list[str] = []
    try:
        snapshots = {lot.id: _build_lot_delete_snapshot(session, lot) for lot in lots}

        # Kanonik kilit sırası: StokLotlari -> StokMaliyetKalemleri -> CariHareketleri
        locked_maliyetler = list(
            session.scalars(
                apply_for_update(
                    session,
                    select(StokMaliyetKalemleri)
                    .where(StokMaliyetKalemleri.stok_lot_id.in_(clean_ids))
                    .order_by(StokMaliyetKalemleri.id),
                )
            ).all()
        )

        # Bağlı cari hareketler: paylaşımlı (Excel toplu fatura) hareketlerde yalnızca silinen pay düşülür
        deleted_by_hareket: dict[int, Decimal] = {}
        for item in locked_maliyetler:
            if item.cari_hareket_id is not None:
                pay = item.effective_brut_tutar
                deleted_by_hareket[item.cari_hareket_id] = (
                    deleted_by_hareket.get(item.cari_hareket_id, Decimal("0.00"))
                    + Decimal(pay or Decimal("0.00"))
                )

        cari_effects: list[dict[str, Any]] = []
        for hareket_id, pay_total in sorted(deleted_by_hareket.items()):
            hareket = lock_for_update(session, CariHareketleri, hareket_id)
            if hareket is None or not hareket.aktif:
                continue
            mevcut = Decimal(hareket.alacak or Decimal("0.00"))
            kalan = (mevcut - pay_total).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            if kalan <= Decimal("0.00"):
                cancel_cari_hareket(session, hareket_id)
                cari_effects.append({"cari_hareket_id": hareket_id, "islem": "IPTAL", "tutar": mevcut})
            else:
                update_cari_hareket(
                    session,
                    hareket,
                    cari_id=hareket.cari_id,
                    tarih=hareket.tarih,
                    hareket_tipi=hareket.hareket_tipi,
                    islem_alt_tipi=hareket.islem_alt_tipi,
                    yon=hareket.yon,
                    aciklama=hareket.aciklama,
                    para_birimi=hareket.para_birimi,
                    borc=Decimal(hareket.borc or Decimal("0.00")),
                    alacak=kalan,
                    belge_no=hareket.belge_no,
                    kur_degeri=Decimal(hareket.kur_degeri or Decimal("1.0000")),
                    vade_tarihi=hareket.vade_tarihi,
                )
                cari_effects.append(
                    {
                        "cari_hareket_id": hareket_id,
                        "islem": "DUZELTME",
                        "onceki_tutar": mevcut,
                        "yeni_tutar": kalan,
                    }
                )

        for lot in lots:
            snap = snapshots[lot.id]
            deleted_codes.append(lot.display_code)
            log_audit(
                session,
                modul="STOK",
                islem_turu="SILME",
                belge_kodu=lot.display_code,
                gerekce=clean_reason,
                onceki=snap,
                sonraki={
                    "durum": "SİLİNDİ",
                    "toplu_silme_adedi": len(lots),
                    "cari_etkileri": cari_effects,
                },
                firma_id=lot.firma_id,
            )
            for hareket in session.scalars(
                select(StokHareketleri).where(StokHareketleri.lot_id == lot.id)
            ).all():
                session.delete(hareket)
            session.delete(lot)  # maliyet kalemleri cascade ile silinir
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return [], [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return [], [err or "Stok silme işlemi kaydedilemedi."]
    return deleted_codes, []


def deduct_stock_fire(
    session: Session,
    lot: StokLotlari,
    form_data: dict[str, Any],
) -> tuple[StokHareketleri | None, list[str]]:
    """Stok/lot kartından fire, kırık, çatlak, sayım eksiği veya numune kesimi düşümü yapar.

    Tek atomik transaction içinde:
    1) Lot miktarını (ve girildiyse adedini) düşer, sıfırlanırsa durumu 'Tükendi (Fire)' yapar.
    2) StokHareketleri tablosuna hareket_tipi='FIRE' kaydı ekler.
    3) DenetimKayitlari tablosuna kullanıcı/tarih/gerekçe ve önceki/sonraki özet işler.
    """
    errors: list[str] = []

    gerekce_kodu = (str(form_data.get("gerekce") or "")).strip().upper()
    if gerekce_kodu not in FIRE_GEREKCE_KODLARI:
        errors.append("Geçerli bir fire / sayım farkı gerekçesi seçiniz (KIRIK, CATLAK, SAYIM_EKSIGI, NUMUNE_KESIMI).")

    raw_miktar = form_data.get("miktar")
    try:
        miktar = parse_decimal(raw_miktar, decimals=3, allow_negative=False)
    except (ValueError, TypeError) as exc:
        miktar = None
        errors.append(f"Miktar geçersiz: {exc}")

    if miktar is None or miktar <= Decimal("0.000"):
        errors.append("Düşülecek fire miktarı sıfırdan büyük olmalıdır.")

    raw_tarih = (str(form_data.get("tarih") or "")).strip()
    islem_tarihi = date.today()
    if raw_tarih:
        try:
            islem_tarihi = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçerli bir işlem tarihi giriniz.")

    raw_adet = (str(form_data.get("adet") or "")).strip()
    dusulen_adet = 0
    if raw_adet:
        try:
            dusulen_adet = int(raw_adet)
            if dusulen_adet < 0:
                errors.append("Düşülecek adet negatif olamaz.")
        except ValueError:
            errors.append("Düşülecek adet tam sayı olmalıdır.")

    not_metni = (str(form_data.get("aciklama") or "")).strip()

    locked_lot = lock_for_update(session, StokLotlari, lot.id)
    if locked_lot is None:
        return None, ["Stok/lot kaydı bulunamadı."]
    lot = locked_lot

    if lot.durum in ("Rezerve", "Kesimde", "Fason Kesimde", "Sevk Edildi", "Tükendi (Kesildi)"):
        session.rollback()
        return None, [f"'{lot.durum}' durumundaki stok lotundan fire düşülemez."]

    mevcut_onceki = (
        lot.mevcut_miktar if lot.mevcut_miktar is not None else Decimal("0.000")
    ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

    if miktar is not None and miktar > mevcut_onceki:
        errors.append(
            f"Düşülecek miktar ({format_tr_number(miktar, 3)}) mevcut stok miktarını "
            f"({format_tr_number(mevcut_onceki, 3)}) aşamaz."
        )
    if dusulen_adet > (lot.adet or 0):
        errors.append(
            f"Düşülecek adet ({dusulen_adet}) mevcut lot adedini ({lot.adet or 0}) aşamaz."
        )

    if errors or miktar is None:
        return None, errors

    gerekce_etiket = FIRE_GEREKCE_ETIKETLERI.get(gerekce_kodu, gerekce_kodu)
    full_aciklama = f"{gerekce_kodu} ({gerekce_etiket})"
    if not_metni:
        full_aciklama = f"{full_aciklama} — {not_metni}"

    onceki_snapshot = {
        "lot_no": lot.lot_no,
        "display_code": lot.display_code,
        "mevcut_miktar": str(mevcut_onceki),
        "adet": int(lot.adet or 0),
        "durum": lot.durum,
    }

    try:
        yeni_miktar = lot.apply_quantity_change(-miktar)
        if dusulen_adet > 0:
            lot.adet = max(0, int(lot.adet or 0) - dusulen_adet)
        elif yeni_miktar == Decimal("0.000"):
            lot.adet = 0
        if yeni_miktar == Decimal("0.000"):
            lot.durum = "Tükendi (Fire)"

        belge_no = generate_next_hareket_belge_no(
            session,
            hareket_tipi="FIRE",
            tarih=islem_tarihi,
            firma_id=lot.firma_id,
        )
        hareket = StokHareketleri(
            firma_id=lot.firma_id,
            tarih=islem_tarihi,
            belge_no=belge_no,
            hareket_tipi="FIRE",
            lot_id=lot.id,
            urun_id=lot.urun_id,
            kaynak_depo_id=lot.depo_id,
            hedef_depo_id=None,
            miktar=miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
            birim_fiyat=lot.birim_maliyet or Decimal("0.00"),
            aciklama=full_aciklama,
        )
        session.add(hareket)
        session.flush()

        log_audit(
            session,
            modul="STOK",
            islem_turu="FIRE",
            belge_kodu=lot.display_code,
            gerekce=full_aciklama,
            onceki=onceki_snapshot,
            sonraki={
                "belge_no": belge_no,
                "gerekce_kodu": gerekce_kodu,
                "dusulen_miktar": str(miktar),
                "dusulen_adet": dusulen_adet,
                "mevcut_miktar": str(yeni_miktar),
                "adet": int(lot.adet or 0),
                "durum": lot.durum,
                "islem_tarihi": islem_tarihi.isoformat(),
            },
            firma_id=lot.firma_id,
        )
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Fire düşümü kaydedilemedi."]
    return hareket, []



def build_lot_label_data(lot: StokLotlari, *, dara_kg: Decimal | None = None) -> dict[str, Any]:
    """Kasa / Plaka / Bandıl etiketi için lot verilerini Decimal hassasiyetiyle hazırlar.

    Net ağırlık: lot ağırlığı (kg) -> tonaj -> hacim × yoğunluk sırasıyla türetilir.
    Brüt ağırlık = net + dara (dara girilmezse net'e eşittir).
    """
    zero2 = Decimal("0.00")
    kategori = (lot.kategori or (lot.urun.kategori if lot.urun else "") or "").upper()
    kat_etiket = {
        "BLOK": "BLOK",
        "PLAKA": "PLAKA",
        "EBATLI": "EBATLI",
    }.get(kategori, kategori or "STOK")

    adet = int(lot.adet or 0)
    en = Decimal(lot.en_cm) if lot.en_cm is not None else None
    boy = Decimal(lot.boy_cm) if lot.boy_cm is not None else None
    kalinlik = Decimal(lot.kalinlik_cm) if lot.kalinlik_cm is not None else None
    yukseklik = Decimal(lot.yukseklik_cm) if lot.yukseklik_cm is not None else None

    birim = (lot.urun.birim if lot.urun else "") or ""
    if birim.lower() in ("m2", "m²"):
        m2 = Decimal(lot.mevcut_miktar or Decimal("0.000"))
    elif en and boy and adet:
        m2 = (en * boy * Decimal(adet) / Decimal("10000"))
    else:
        m2 = Decimal("0.000")
    m2 = m2.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    parcalar = [x for x in (en, boy, yukseklik if kategori == "BLOK" else kalinlik) if x]
    ebat = " x ".join(format_tr_number(x, 0 if x == x.to_integral() else 2) for x in parcalar) or "-"

    if lot.agirlik_kg:
        net = Decimal(lot.agirlik_kg)
    elif lot.tonaj:
        net = Decimal(lot.tonaj) * Decimal("1000")
    elif lot.hacim_m3:
        yogunluk = Decimal(lot.tas_cinsi_ref.ozgul_agirlik) if lot.tas_cinsi_ref and lot.tas_cinsi_ref.ozgul_agirlik else Decimal("2.70")
        net = Decimal(lot.hacim_m3) * yogunluk * Decimal("1000")
    else:
        net = zero2
    net = net.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    dara = (dara_kg if dara_kg is not None else zero2).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    brut = (net + dara).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    return {
        "kod": lot.display_code,
        "lot_no": lot.lot_no,
        "blok_no": lot.blok_no,
        "kasa_no": lot.kasa_no,
        "bundle_no": lot.bundle_no,
        "kategori": kategori,
        "kategori_etiket": kat_etiket,
        "cinsi": lot.cinsi or (lot.urun.urun_adi if lot.urun else ""),
        "yuzey": lot.yuzey_islemi or "",
        "seleksiyon": lot.seleksiyon or "",
        "mensei": lot.effective_mensei or "",
        "ebat": ebat,
        "adet": adet,
        "m2": m2,
        "net_kg": net,
        "brut_kg": brut,
    }
