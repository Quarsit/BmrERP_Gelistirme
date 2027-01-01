"""Master Data iş kuralları, sorgulama, doğrulama, dinamik tanımlar ve kayıt servisleri."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import Session

from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import lock_for_update, safe_commit
from core.i18n_docs import get_country_info, normalize_country_iso
from core.models import (
    CARI_ROLLERI,
    HESAP_TIPLERI,
    MONEY_QUANT,
    PARA_BIRIMLERI,
    URUN_BIRIMLERI,
    URUN_KATEGORILERI,
    Cariler,
    DovizKurlari,
    KasaBanka,
    TasCinsleri,
    Ulkeler,
    Urunler,
    YuzeyIslemleri,
)
from core.params import normalize_gtip_input
from core.utils import code_upper, is_checked, parse_decimal, tr_upper, tr_upper_opt


def _clean_email(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


# ============================================================================
# 1. CARİ KARTLARI (ÇOKLU ROL DESTEĞİ)
# ============================================================================

def list_cariler(
    session: Session,
    *,
    q: str = "",
    cari_tipi: str = "",
    para_birimi: str = "",
    ulke_kodu: str = "",
    durum: str = "",
    firma_id: int | None = None,
) -> list[Cariler]:
    """Aktif firmaya ait Cari kartlarını listeler (firma_id bazında izole)."""
    stmt = select(Cariler)
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                Cariler.cari_kodu.ilike(like),
                Cariler.unvan.ilike(like),
                Cariler.vergi_no.ilike(like),
                Cariler.sehir.ilike(like),
                Cariler.ulke.ilike(like),
                Cariler.ulke_kodu.ilike(like),
                Cariler.telefon.ilike(like),
            )
        )
    if cari_tipi:
        role_upper = tr_upper(cari_tipi.strip())
        stmt = stmt.where(Cariler.cari_tipi.ilike(f"%{role_upper}%"))
    if para_birimi:
        stmt = stmt.where(Cariler.para_birimi == tr_upper(para_birimi.strip()))
    if ulke_kodu:
        iso = code_upper(ulke_kodu)
        info = get_country_info(iso)
        if info:
            stmt = stmt.where(
                or_(
                    Cariler.ulke_kodu == iso,
                    and_(Cariler.ulke_kodu.is_(None), Cariler.ulke.ilike(f"%{info[1]}%")),
                )
            )
        else:
            stmt = stmt.where(Cariler.ulke_kodu == iso)
    if durum == "aktif":
        stmt = stmt.where(Cariler.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(Cariler.aktif.is_(False))

    stmt = stmt.order_by(Cariler.cari_kodu.asc())
    return list(session.scalars(stmt).all())


def validate_and_save_cari(
    session: Session,
    form: dict[str, Any],
    *,
    roles: list[str] | None = None,
    instance: Cariler | None = None,
    firma_id: int | None = None,
) -> tuple[Cariler | None, list[str]]:
    errors: list[str] = []

    cari_kodu = code_upper(form.get("cari_kodu"))
    unvan = tr_upper((form.get("unvan") or "").strip())
    para_birimi = code_upper(form.get("para_birimi") or "TRY")
    raw_ulke_kodu = code_upper(form.get("ulke_kodu"))
    raw_ulke = (form.get("ulke") or "").strip()
    aktif = is_checked(form.get("aktif"))

    ulke_kodu: str | None = None
    ulke = ""
    if raw_ulke_kodu:
        db_ulke = session.scalar(select(Ulkeler).where(Ulkeler.iso_kod == raw_ulke_kodu))
        if db_ulke is not None:
            ulke_kodu = db_ulke.iso_kod
            ulke = db_ulke.ad_tr
        else:
            info = get_country_info(raw_ulke_kodu)
            if info is not None:
                ulke_kodu = info[0]
                ulke = info[1]
            else:
                errors.append("Geçerli bir BM ülke kodu seçiniz.")
    elif raw_ulke:
        matched_iso = normalize_country_iso(raw_ulke)
        if matched_iso:
            db_ulke = session.scalar(select(Ulkeler).where(Ulkeler.iso_kod == matched_iso))
            info = get_country_info(matched_iso)
            ulke_kodu = matched_iso
            ulke = db_ulke.ad_tr if db_ulke is not None else (info[1] if info else tr_upper(raw_ulke))
        else:
            ulke_kodu = None
            ulke = tr_upper(raw_ulke)
    else:
        ulke_kodu = "TR"
        ulke = "Türkiye"

    # Çoklu rol: explicit roles listesi veya virgüllü cari_tipi / cari_rolleri
    raw_roles: list[str] = []
    if roles is not None:
        raw_roles = list(roles)
    else:
        raw_field = form.get("cari_rolleri") or form.get("cari_tipi") or ""
        if isinstance(raw_field, (list, tuple)):
            raw_roles = [str(r) for r in raw_field]
        elif str(raw_field).strip():
            raw_roles = [p.strip() for p in str(raw_field).split(",") if p.strip()]

    valid_roles: list[str] = []
    if not raw_roles:
        errors.append(f"En az bir cari rolü seçiniz ({', '.join(CARI_ROLLERI)}).")
    else:
        try:
            valid_roles = Cariler.normalize_roles(raw_roles)
            if not valid_roles:
                errors.append("En az bir geçerli cari rolü seçiniz.")
        except ValueError as exc:
            errors.append(str(exc))

    if not cari_kodu:
        errors.append("Cari kodu zorunludur.")
    if not unvan:
        errors.append("Cari ünvanı zorunludur.")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz.")
    if not ulke:
        errors.append("Ülke alanı boş bırakılamaz.")

    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if instance is not None and resolved_firma is not None and instance.firma_id != resolved_firma:
        return None, ["Bu cari kartı aktif firmaya ait olmadığı için güncellenemez."]

    if cari_kodu and resolved_firma is not None:
        dup_stmt = select(Cariler.id).where(
            Cariler.firma_id == resolved_firma,
            Cariler.cari_kodu == cari_kodu,
        )
        if instance is not None and instance.id is not None:
            dup_stmt = dup_stmt.where(Cariler.id != instance.id)
        if session.scalar(dup_stmt.limit(1)) is not None:
            errors.append(f"'{cari_kodu}' cari kodu bu firmada zaten kayıtlı. Lütfen farklı bir kod giriniz.")

    if errors:
        return None, errors

    is_new_cari = instance is None
    if instance is None:
        instance = Cariler()
        if resolved_firma is not None:
            instance.firma_id = resolved_firma
        session.add(instance)

    instance.cari_kodu = cari_kodu
    instance.unvan = unvan
    instance.cari_tipi = ",".join(valid_roles)
    instance.vergi_dairesi = tr_upper_opt(form.get("vergi_dairesi"))
    instance.vergi_no = tr_upper_opt(form.get("vergi_no"))
    instance.ulke_kodu = ulke_kodu
    instance.ulke = ulke
    instance.sehir = tr_upper_opt(form.get("sehir"))
    instance.para_birimi = para_birimi
    instance.telefon = tr_upper_opt(form.get("telefon"))
    # E-posta büyük harfe çevrilmez
    instance.eposta = _clean_email(form.get("eposta"))
    instance.aktif = aktif

    log_audit(
        session,
        modul="CARI",
        islem_turu="OLUSTURMA" if is_new_cari else "GUNCELLEME",
        belge_kodu=cari_kodu,
        gerekce=f"Cari kartı {'oluşturuldu' if is_new_cari else 'güncellendi'}: {unvan}",
        sonraki={"cari_kodu": cari_kodu, "unvan": unvan, "roller": valid_roles, "aktif": aktif},
        firma_id=instance.firma_id,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{cari_kodu}' cari kodu zaten kayıtlı. Lütfen farklı bir kod giriniz.",
    )
    if not ok:
        return None, [err or "Cari kaydı sırasında hata oluştu."]
    return instance, []


# ============================================================================
# 2. DİNAMİK TANIM LİSTELERİ (TAŞ CİNSLERİ & YÜZEY İŞLEMLERİ)
# ============================================================================

def list_tas_cinsleri(
    session: Session,
    *,
    q: str = "",
    durum: str = "",
) -> list[TasCinsleri]:
    stmt = select(TasCinsleri)
    if q:
        stmt = stmt.where(TasCinsleri.ad.ilike(f"%{tr_upper(q.strip())}%"))
    if durum == "aktif":
        stmt = stmt.where(TasCinsleri.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(TasCinsleri.aktif.is_(False))
    return list(session.scalars(stmt.order_by(TasCinsleri.ad.asc())).all())


def get_active_tas_cinsleri(session: Session) -> list[TasCinsleri]:
    return list(
        session.scalars(
            select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad.asc())
        ).all()
    )


def save_tas_cinsi(
    session: Session,
    form: dict[str, Any],
    *,
    instance: TasCinsleri | None = None,
) -> tuple[TasCinsleri | None, list[str]]:
    ad = tr_upper((form.get("ad") or "").strip())
    if not ad:
        return None, ["Taş cinsi / ürün adı zorunludur."]

    if instance is None:
        instance = TasCinsleri(ad=ad, aktif=True)
        session.add(instance)
    else:
        instance.ad = ad
        if "aktif" in form:
            instance.aktif = is_checked(form.get("aktif"))

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{ad}' taş cinsi zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Taş cinsi kaydedilemedi."]
    return instance, []


def toggle_tas_cinsi(session: Session, tas_id: int) -> tuple[TasCinsleri | None, str | None]:
    item = session.get(TasCinsleri, tas_id)
    if item is None:
        return None, "Taş cinsi kaydı bulunamadı."
    item.aktif = not item.aktif
    ok, err = safe_commit(session)
    if not ok:
        return None, err or "Durum güncellenemedi."
    return item, None


def list_yuzey_islemleri(
    session: Session,
    *,
    q: str = "",
    durum: str = "",
) -> list[YuzeyIslemleri]:
    stmt = select(YuzeyIslemleri)
    if q:
        stmt = stmt.where(YuzeyIslemleri.ad.ilike(f"%{tr_upper(q.strip())}%"))
    if durum == "aktif":
        stmt = stmt.where(YuzeyIslemleri.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(YuzeyIslemleri.aktif.is_(False))
    return list(session.scalars(stmt.order_by(YuzeyIslemleri.ad.asc())).all())


def get_active_yuzey_islemleri(session: Session) -> list[YuzeyIslemleri]:
    return list(
        session.scalars(
            select(YuzeyIslemleri)
            .where(YuzeyIslemleri.aktif.is_(True))
            .order_by(YuzeyIslemleri.ad.asc())
        ).all()
    )


def save_yuzey_islemi(
    session: Session,
    form: dict[str, Any],
    *,
    instance: YuzeyIslemleri | None = None,
) -> tuple[YuzeyIslemleri | None, list[str]]:
    ad = tr_upper((form.get("ad") or "").strip())
    if not ad:
        return None, ["Yüzey işlemi adı zorunludur."]

    if instance is None:
        instance = YuzeyIslemleri(ad=ad, aktif=True)
        session.add(instance)
    else:
        instance.ad = ad
        if "aktif" in form:
            instance.aktif = is_checked(form.get("aktif"))

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{ad}' yüzey işlemi zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Yüzey işlemi kaydedilemedi."]
    return instance, []


def toggle_yuzey_islemi(session: Session, yuzey_id: int) -> tuple[YuzeyIslemleri | None, str | None]:
    item = session.get(YuzeyIslemleri, yuzey_id)
    if item is None:
        return None, "Yüzey işlemi kaydı bulunamadı."
    item.aktif = not item.aktif
    ok, err = safe_commit(session)
    if not ok:
        return None, err or "Durum güncellenemedi."
    return item, None


# ============================================================================
# 3. ÜRÜN KARTLARI
# ============================================================================

def list_urunler(
    session: Session,
    *,
    q: str = "",
    kategori: str = "",
    yuzey_islemi: str = "",
    birim: str = "",
    durum: str = "",
    firma_id: int | None = None,
) -> list[Urunler]:
    """Aktif firmaya ait Ürün katalog kartlarını listeler (firma_id bazında izole)."""
    stmt = select(Urunler)
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(Urunler.firma_id == resolved_firma)
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                Urunler.urun_kodu.ilike(like),
                Urunler.urun_adi.ilike(like),
                Urunler.kalinlik_ebat.ilike(like),
            )
        )
    if kategori:
        stmt = stmt.where(Urunler.kategori.ilike(tr_upper(kategori.strip())))
    if yuzey_islemi:
        stmt = stmt.where(Urunler.yuzey_islemi.ilike(tr_upper(yuzey_islemi.strip())))
    if birim:
        stmt = stmt.where(Urunler.birim == birim.strip().lower())
    if durum == "aktif":
        stmt = stmt.where(Urunler.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(Urunler.aktif.is_(False))

    stmt = stmt.order_by(Urunler.urun_kodu.asc())
    return list(session.scalars(stmt).all())


def validate_and_save_urun(
    session: Session,
    form: dict[str, Any],
    *,
    instance: Urunler | None = None,
    firma_id: int | None = None,
) -> tuple[Urunler | None, list[str]]:
    errors: list[str] = []

    urun_kodu = code_upper(form.get("urun_kodu"))
    urun_adi = tr_upper((form.get("urun_adi") or "").strip())
    kategori = tr_upper((form.get("kategori") or "").strip())
    birim = (form.get("birim") or "").strip().lower()
    yuzey_islemi = tr_upper_opt(form.get("yuzey_islemi"))
    kalinlik_ebat = tr_upper_opt(form.get("kalinlik_ebat"))
    aktif = is_checked(form.get("aktif"))

    if not urun_kodu:
        errors.append("Ürün/Stok kodu zorunludur.")
    if not urun_adi:
        errors.append("Ürün adı / taş cinsi zorunludur.")
    if kategori not in URUN_KATEGORILERI:
        errors.append("Geçerli bir ürün kategorisi seçiniz.")
    if birim not in URUN_BIRIMLERI:
        errors.append("Geçerli bir ölçü birimi seçiniz.")

    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if instance is not None and resolved_firma is not None and instance.firma_id != resolved_firma:
        return None, ["Bu ürün kartı aktif firmaya ait olmadığı için güncellenemez."]

    if urun_kodu and resolved_firma is not None:
        dup_stmt = select(Urunler.id).where(
            Urunler.firma_id == resolved_firma,
            Urunler.urun_kodu == urun_kodu,
        )
        if instance is not None and instance.id is not None:
            dup_stmt = dup_stmt.where(Urunler.id != instance.id)
        if session.scalar(dup_stmt.limit(1)) is not None:
            errors.append(f"'{urun_kodu}' ürün kodu bu firmada zaten kayıtlı. Lütfen farklı bir kod giriniz.")

    if errors:
        return None, errors

    if instance is None:
        instance = Urunler()
        if resolved_firma is not None:
            instance.firma_id = resolved_firma
        session.add(instance)

    instance.urun_kodu = urun_kodu
    instance.urun_adi = urun_adi
    instance.kategori = kategori
    instance.birim = birim
    instance.yuzey_islemi = yuzey_islemi
    instance.kalinlik_ebat = kalinlik_ebat
    instance.gtip_kodu = normalize_gtip_input(form.get("gtip_kodu"))
    instance.aktif = aktif

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{urun_kodu}' ürün kodu zaten kayıtlı. Lütfen farklı bir kod giriniz.",
    )
    if not ok:
        return None, [err or "Ürün kaydı sırasında hata oluştu."]
    return instance, []


# ============================================================================
# 4. DÖVİZ KURLARI
# ============================================================================

DEFAULT_DOVIZ_PER_PAGE: int = 100
DOVIZ_PER_PAGE_OPTIONS: tuple[int, ...] = (50, 100, 250, 500)


def _parse_doviz_filter_date(raw: str | None) -> date | None:
    txt = (raw or "").strip()
    if not txt:
        return None
    try:
        return date.fromisoformat(txt)
    except ValueError:
        pass
    try:
        return datetime.strptime(txt, "%d.%m.%Y").date()
    except ValueError:
        return None


def _build_doviz_filter_conditions(baslangic: str = "", bitis: str = "") -> list[Any]:
    conds: list[Any] = []
    start_dt = _parse_doviz_filter_date(baslangic)
    end_dt = _parse_doviz_filter_date(bitis)
    if start_dt is not None:
        conds.append(DovizKurlari.tarih >= start_dt)
    if end_dt is not None:
        conds.append(DovizKurlari.tarih <= end_dt)
    return conds


def _build_page_window(current_page: int, total_pages: int, radius: int = 2) -> list[int | None]:
    if total_pages <= 1:
        return [1]
    pages: list[int | None] = []
    last_added = 0
    for p in range(1, total_pages + 1):
        if p == 1 or p == total_pages or (current_page - radius <= p <= current_page + radius):
            if last_added and p - last_added > 1:
                pages.append(None)
            pages.append(p)
            last_added = p
    return pages


def list_doviz_kurlari(
    session: Session,
    *,
    baslangic: str = "",
    bitis: str = "",
) -> list[DovizKurlari]:
    """Döviz kurlarını yapay satır sınırı olmaksızın en yeniden en eskiye (tarih DESC) döndürür."""
    conds = _build_doviz_filter_conditions(baslangic=baslangic, bitis=bitis)
    stmt = select(DovizKurlari)
    if conds:
        stmt = stmt.where(*conds)
    stmt = stmt.order_by(desc(DovizKurlari.tarih), desc(DovizKurlari.id))
    return list(session.scalars(stmt).all())


def paginate_doviz_kurlari(
    session: Session,
    *,
    baslangic: str = "",
    bitis: str = "",
    page: int = 1,
    per_page: int = DEFAULT_DOVIZ_PER_PAGE,
) -> dict[str, Any]:
    """Döviz kurlarını tarih aralığı filtresi ve sayfalama ile en yeniden en eskiye (tarih DESC) listeler."""
    safe_per_page = DEFAULT_DOVIZ_PER_PAGE if per_page <= 0 else min(per_page, 1000)
    conds = _build_doviz_filter_conditions(baslangic=baslangic, bitis=bitis)

    count_stmt = select(func.count(DovizKurlari.id))
    if conds:
        count_stmt = count_stmt.where(*conds)
    total_count = int(session.scalar(count_stmt) or 0)

    total_pages = max(1, (total_count + safe_per_page - 1) // safe_per_page)
    current_page = min(max(1, page), total_pages)
    offset = (current_page - 1) * safe_per_page

    stmt = select(DovizKurlari)
    if conds:
        stmt = stmt.where(*conds)
    stmt = (
        stmt.order_by(desc(DovizKurlari.tarih), desc(DovizKurlari.id))
        .offset(offset)
        .limit(safe_per_page)
    )
    items = list(session.scalars(stmt).all())

    start_index = (offset + 1) if total_count > 0 and items else 0
    end_index = (offset + len(items)) if total_count > 0 and items else 0

    return {
        "items": items,
        "page": current_page,
        "per_page": safe_per_page,
        "total_count": total_count,
        "total_pages": total_pages,
        "has_prev": current_page > 1,
        "has_next": current_page < total_pages,
        "prev_page": current_page - 1 if current_page > 1 else 1,
        "next_page": current_page + 1 if current_page < total_pages else total_pages,
        "start_index": start_index,
        "end_index": end_index,
        "page_numbers": _build_page_window(current_page, total_pages),
    }


def validate_and_save_doviz(
    session: Session,
    form: dict[str, Any],
    *,
    instance: DovizKurlari | None = None,
) -> tuple[DovizKurlari | None, list[str]]:
    errors: list[str] = []

    raw_tarih = (form.get("tarih") or "").strip()
    parsed_tarih: date | None = None
    if not raw_tarih:
        errors.append("Kur tarihi zorunludur.")
    else:
        try:
            parsed_tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz tarih formatı (YYYY-AA-GG bekleniyor).")

    rate_fields = [
        ("usd_alis", "USD Alış"),
        ("usd_satis", "USD Satış"),
        ("eur_alis", "EUR Alış"),
        ("eur_satis", "EUR Satış"),
    ]
    parsed_rates: dict[str, Decimal] = {}
    for key, label in rate_fields:
        try:
            val = parse_decimal(form.get(key), decimals=4, allow_negative=False)
            if val <= Decimal("0"):
                errors.append(f"{label} sıfırdan büyük olmalıdır.")
            else:
                parsed_rates[key] = val
        except ValueError as exc:
            errors.append(f"{label}: {exc}")

    if errors or parsed_tarih is None:
        return None, errors

    if instance is None:
        instance = DovizKurlari()
        session.add(instance)

    instance.tarih = parsed_tarih
    instance.usd_alis = parsed_rates["usd_alis"]
    instance.usd_satis = parsed_rates["usd_satis"]
    instance.eur_alis = parsed_rates["eur_alis"]
    instance.eur_satis = parsed_rates["eur_satis"]
    instance.validate_rates()

    ok, err = safe_commit(
        session,
        duplicate_message=f"{parsed_tarih.strftime('%d.%m.%Y')} tarihi için kur kaydı zaten mevcut.",
    )
    if not ok:
        return None, [err or "Döviz kuru kaydı sırasında hata oluştu."]
    return instance, []


# ============================================================================
# 5. KASA / BANKA TANIMLARI VE KMH LİMİT ÖZETLERİ
# ============================================================================

def list_kasabanka(
    session: Session,
    *,
    q: str = "",
    hesap_tipi: str = "",
    para_birimi: str = "",
    durum: str = "",
    firma_id: int | None = None,
) -> list[KasaBanka]:
    stmt = select(KasaBanka)
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(KasaBanka.firma_id == resolved_firma)
    if q:
        like = f"%{tr_upper(q.strip())}%"
        stmt = stmt.where(
            or_(
                KasaBanka.hesap_kodu.ilike(like),
                KasaBanka.hesap_adi.ilike(like),
            )
        )
    if hesap_tipi:
        stmt = stmt.where(KasaBanka.hesap_tipi == hesap_tipi)
    if para_birimi:
        stmt = stmt.where(KasaBanka.para_birimi == tr_upper(para_birimi.strip()))
    if durum == "aktif":
        stmt = stmt.where(KasaBanka.aktif.is_(True))
    elif durum == "pasif":
        stmt = stmt.where(KasaBanka.aktif.is_(False))

    stmt = stmt.order_by(KasaBanka.hesap_tipi.asc(), KasaBanka.hesap_kodu.asc())
    return list(session.scalars(stmt).all())


def summarize_kasabanka(hesaplar: list[KasaBanka]) -> dict[str, dict[str, Decimal]]:
    """Aktif kasa/banka hesaplarını para birimine göre bakiye, KMH limiti ve kullanılabilir limit olarak özetler."""
    totals: dict[str, dict[str, Decimal]] = {}
    for h in hesaplar:
        if not h.aktif:
            continue
        pb = (h.para_birimi or "TRY").upper()
        bucket = totals.setdefault(
            pb,
            {
                "bakiye": Decimal("0.00"),
                "kmh_limiti": Decimal("0.00"),
                "kullanilabilir": Decimal("0.00"),
            },
        )
        bakiye = (h.guncel_bakiye or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        kmh = (
            (h.kmh_limiti or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            if h.hesap_tipi == "Banka"
            else Decimal("0.00")
        )
        bucket["bakiye"] = (bucket["bakiye"] + bakiye).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        bucket["kmh_limiti"] = (bucket["kmh_limiti"] + kmh).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        bucket["kullanilabilir"] = (bucket["kullanilabilir"] + h.available_funds()).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
    return totals


def validate_and_save_kasabanka(
    session: Session,
    form: dict[str, Any],
    *,
    instance: KasaBanka | None = None,
    firma_id: int | None = None,
) -> tuple[KasaBanka | None, list[str]]:
    errors: list[str] = []

    hesap_kodu = code_upper(form.get("hesap_kodu"))
    hesap_adi = tr_upper((form.get("hesap_adi") or "").strip())
    hesap_tipi = (form.get("hesap_tipi") or "").strip()
    para_birimi = code_upper(form.get("para_birimi") or "TRY")
    aktif = is_checked(form.get("aktif"))

    if not hesap_kodu:
        errors.append("Hesap kodu zorunludur.")
    if not hesap_adi:
        errors.append("Hesap adı zorunludur.")
    if hesap_tipi not in HESAP_TIPLERI:
        errors.append("Geçerli bir hesap tipi seçiniz (Kasa veya Banka).")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz.")

    guncel_bakiye = Decimal("0.00")
    try:
        guncel_bakiye = parse_decimal(
            form.get("guncel_bakiye"),
            decimals=2,
            default=Decimal("0.00"),
            allow_negative=True,
        )
    except ValueError as exc:
        errors.append(f"Güncel Bakiye: {exc}")

    kmh_limiti = Decimal("0.00")
    banka_adi: str | None = None
    sube_adi: str | None = None
    sube_kodu: str | None = None
    hesap_no: str | None = None
    iban: str | None = None
    swift_kodu: str | None = None
    hesap_sahibi: str | None = None

    if hesap_tipi == "Banka":
        try:
            kmh_limiti = parse_decimal(
                form.get("kmh_limiti"),
                decimals=2,
                default=Decimal("0.00"),
                allow_negative=False,
            )
        except ValueError as exc:
            errors.append(f"KMH Limiti: {exc}")

        banka_adi = tr_upper_opt(form.get("banka_adi"))
        sube_adi = tr_upper_opt(form.get("sube_adi"))
        sube_kodu = code_upper(form.get("sube_kodu")) or None
        hesap_no = code_upper(form.get("hesap_no")) or None
        raw_iban = "".join(str(form.get("iban") or "").split()).upper()
        if raw_iban:
            if len(raw_iban) < 12 or len(raw_iban) > 34:
                errors.append("IBAN numarası 12 ile 34 karakter arasında olmalıdır.")
            else:
                iban = raw_iban
        raw_swift = "".join(str(form.get("swift_kodu") or "").split()).upper()
        if raw_swift:
            if len(raw_swift) < 8 or len(raw_swift) > 11:
                errors.append("SWIFT / BIC kodu 8 ile 11 karakter arasında olmalıdır.")
            else:
                swift_kodu = raw_swift
        hesap_sahibi = tr_upper_opt(form.get("hesap_sahibi"))

    if not errors:
        try:
            KasaBanka.validate_balance_values(
                hesap_tipi=hesap_tipi,
                guncel_bakiye=guncel_bakiye,
                kmh_limiti=kmh_limiti,
            )
        except (ValueError, TypeError) as exc:
            errors.append(str(exc))

    if errors:
        return None, errors

    is_new_kb = instance is None
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if instance is None:
        instance = KasaBanka()
        if resolved_firma is not None:
            instance.firma_id = resolved_firma
        session.add(instance)
    elif instance.id is not None:
        locked_instance = lock_for_update(session, KasaBanka, instance.id)
        if locked_instance is None:
            return None, ["Güncellenecek Kasa/Banka hesabı bulunamadı."]
        if resolved_firma is not None and locked_instance.firma_id != resolved_firma:
            session.rollback()
            return None, ["Güncellenecek Kasa/Banka hesabı aktif firmaya ait değil."]
        instance = locked_instance

    instance.hesap_kodu = hesap_kodu
    instance.hesap_adi = hesap_adi
    instance.hesap_tipi = hesap_tipi
    instance.para_birimi = para_birimi
    instance.guncel_bakiye = guncel_bakiye
    instance.kmh_limiti = kmh_limiti if hesap_tipi == "Banka" else Decimal("0.00")
    instance.banka_adi = banka_adi[:120] if banka_adi else None
    instance.sube_adi = sube_adi[:120] if sube_adi else None
    instance.sube_kodu = sube_kodu[:32] if sube_kodu else None
    instance.hesap_no = hesap_no[:64] if hesap_no else None
    instance.iban = iban[:40] if iban else None
    instance.swift_kodu = swift_kodu[:20] if swift_kodu else None
    instance.hesap_sahibi = hesap_sahibi[:160] if hesap_sahibi else None
    instance.cek_kullanimi_var = is_checked(form.get("cek_kullanimi_var")) if hesap_tipi == "Banka" else False
    instance.aktif = aktif

    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="OLUSTURMA" if is_new_kb else "GUNCELLEME",
        belge_kodu=hesap_kodu,
        gerekce=f"{hesap_tipi} hesabı {'oluşturuldu' if is_new_kb else 'güncellendi'}: {hesap_adi}",
        sonraki={
            "hesap_kodu": hesap_kodu,
            "hesap_tipi": hesap_tipi,
            "para_birimi": para_birimi,
            "guncel_bakiye": guncel_bakiye,
            "kmh_limiti": instance.kmh_limiti,
            "banka_adi": instance.banka_adi,
            "sube_adi": instance.sube_adi,
            "sube_kodu": instance.sube_kodu,
            "hesap_no": instance.hesap_no,
            "iban": instance.iban,
            "swift_kodu": instance.swift_kodu,
            "hesap_sahibi": instance.hesap_sahibi,
            "cek_kullanimi_var": instance.cek_kullanimi_var,
        },
        firma_id=instance.firma_id,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{hesap_kodu}' hesap kodu zaten kayıtlı. Lütfen farklı bir kod giriniz.",
    )
    if not ok:
        return None, [err or "Kasa/Banka kaydı sırasında hata oluştu."]
    return instance, []
