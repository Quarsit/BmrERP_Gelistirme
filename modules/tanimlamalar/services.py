"""Merkezi Tanımlamalar (KDV, Tevkifat, Taş Cinsleri, Yüzey İşlemleri, Teslim & Ödeme Şekilleri) servisleri."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from core.audit import log_audit
from core.auth import get_active_firma_id, get_current_user
from core.database import Base, safe_commit
from core.models import (
    DEPO_TIPLERI,
    Cariler,
    Depolar,
    Firmalar,
    GtipKodu,
    KdvOranlari,
    Liman,
    OdemeSekilleri,
    TasCinsleri,
    TeslimSekilleri,
    TevkifatOranlari,
    YuzeyIslemleri,
)
from core.params import (
    list_all_gtip_kodlari,
    list_all_limanlar,
    save_gtip_record,
    save_liman_record,
    seed_onerilen_gtip_kodlari,
)
from core.utils import code_upper, is_checked, parse_decimal, tr_upper, tr_upper_opt

TANIM_SEKMELERI: tuple[tuple[str, str], ...] = (
    ("kdv", "KDV Oranları"),
    ("tevkifat", "Tevkifat Oranları"),
    ("tas-cinsleri", "Taş Cinsleri"),
    ("yuzey-islemleri", "Yüzey İşlemleri"),
    ("teslim-sekilleri", "Teslim Şekilleri (Incoterms)"),
    ("odeme-sekilleri", "Ödeme Şekilleri"),
    ("limanlar", "Limanlar"),
    ("gtip-kodlari", "GTİP / HS Kodları"),
    ("depolar", "Depolar"),
    ("firma-kisaltmalari", "Şirket Kısaltmaları"),
)
TANIM_SEKME_KODLARI: tuple[str, ...] = tuple(k for k, _ in TANIM_SEKMELERI)


def _parse_int_field(raw: Any, default: int = 10) -> int:
    txt = str(raw or "").strip()
    if not txt:
        return default
    try:
        return int(txt)
    except ValueError:
        return -1


# --- Listeleme Yardımcıları ---


def list_kdv_oranlari(session: Session) -> list[KdvOranlari]:
    return list(
        session.scalars(
            select(KdvOranlari).order_by(KdvOranlari.sira_no.asc(), KdvOranlari.oran.desc())
        ).all()
    )


def list_tevkifat_oranlari(session: Session) -> list[TevkifatOranlari]:
    return list(
        session.scalars(
            select(TevkifatOranlari).order_by(
                TevkifatOranlari.sira_no.asc(), TevkifatOranlari.pay.asc()
            )
        ).all()
    )


def list_tas_cinsleri(session: Session) -> list[TasCinsleri]:
    return list(session.scalars(select(TasCinsleri).order_by(TasCinsleri.ad.asc())).all())


def list_yuzey_islemleri(session: Session) -> list[YuzeyIslemleri]:
    return list(session.scalars(select(YuzeyIslemleri).order_by(YuzeyIslemleri.ad.asc())).all())


def list_teslim_sekilleri(session: Session) -> list[TeslimSekilleri]:
    return list(
        session.scalars(
            select(TeslimSekilleri).order_by(TeslimSekilleri.sira_no.asc(), TeslimSekilleri.kod.asc())
        ).all()
    )


def list_odeme_sekilleri(session: Session) -> list[OdemeSekilleri]:
    return list(
        session.scalars(
            select(OdemeSekilleri).order_by(OdemeSekilleri.sira_no.asc(), OdemeSekilleri.ad.asc())
        ).all()
    )


def list_limanlar(session: Session) -> list[Liman]:
    return list_all_limanlar(session)


def list_gtip_kodlari(session: Session) -> list[GtipKodu]:
    return list_all_gtip_kodlari(session)


def save_liman(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: Liman | None = None,
) -> tuple[Liman | None, list[str]]:
    return save_liman_record(session, form, instance=instance)


def save_gtip_kodu(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: GtipKodu | None = None,
) -> tuple[GtipKodu | None, list[str]]:
    return save_gtip_record(session, form, instance=instance)


def add_recommended_gtip_codes(session: Session) -> tuple[int, list[str]]:
    return seed_onerilen_gtip_kodlari(session)


def list_firmalar_for_tanim(session: Session) -> list[Firmalar]:
    stmt = select(Firmalar)
    user = get_current_user()
    active_firma = get_active_firma_id()
    if active_firma is not None and (user is None or not user.sistem_yoneticisi):
        stmt = stmt.where(Firmalar.id == active_firma)
    return list(session.scalars(stmt.order_by(Firmalar.kod.asc())).all())


def list_depolar_for_tanim(
    session: Session,
    *,
    firma_id: int | None = None,
) -> list[Depolar]:
    stmt = select(Depolar).options(joinedload(Depolar.cari))
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(Depolar.firma_id == resolved_firma)
    return list(session.scalars(stmt.order_by(Depolar.depo_kodu.asc())).all())


def list_active_cariler_for_tanim(session: Session, firma_id: int | None = None) -> list[Cariler]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.cari_kodu.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    return list(session.scalars(stmt).all())


def save_depo_tanim(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: Depolar | None = None,
    firma_id: int | None = None,
) -> tuple[Depolar | None, list[str]]:
    errors: list[str] = []
    depo_kodu = code_upper(form.get("depo_kodu"))
    depo_adi = tr_upper(str(form.get("depo_adi") or "").strip())
    depo_tipi = str(form.get("depo_tipi") or "").strip()
    cari_id_raw = str(form.get("cari_id") or "").strip()
    cari_id = int(cari_id_raw) if cari_id_raw.isdigit() else None
    aktif = is_checked(form.get("aktif")) if instance is not None else True

    if not depo_kodu:
        errors.append("Depo kodu zorunludur.")
    if not depo_adi:
        errors.append("Depo adı zorunludur.")
    if depo_tipi not in DEPO_TIPLERI:
        errors.append("Geçerli bir depo tipi seçiniz.")
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if cari_id is not None:
        rel_cari = session.get(Cariler, cari_id)
        if rel_cari is None or (
            resolved_firma is not None
            and rel_cari.firma_id is not None
            and rel_cari.firma_id != resolved_firma
        ):
            errors.append("Seçilen ilişkili cari bulunamadı.")
    if (
        instance is not None
        and resolved_firma is not None
        and instance.firma_id is not None
        and instance.firma_id != resolved_firma
    ):
        errors.append("Bu depo aktif firmaya ait değil; düzenlenemez.")

    if errors:
        return None, errors

    rec = instance or Depolar()
    if instance is None:
        if resolved_firma is not None:
            rec.firma_id = resolved_firma
        session.add(rec)

    rec.depo_kodu = depo_kodu
    rec.depo_adi = depo_adi
    rec.depo_tipi = depo_tipi
    rec.cari_id = cari_id
    rec.aktif = aktif

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{depo_kodu}' depo kodu zaten kayıtlı. Lütfen farklı bir kod giriniz.",
    )
    if not ok:
        return None, [err or "Depo kaydı kaydedilemedi."]
    return rec, []


def save_firma_kisa_kod(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: Firmalar | None = None,
) -> tuple[Firmalar | None, list[str]]:
    if instance is None:
        return None, ["Kısaltma güncellemek için listeden bir firma seçiniz."]
    active_firma = get_active_firma_id()
    user = get_current_user()
    if (
        active_firma is not None
        and (user is None or not user.sistem_yoneticisi)
        and instance.id != active_firma
    ):
        return None, ["Bu firma aktif oturuma ait değil; düzenlenemez."]
    raw_kisa = str(form.get("kisa_kod") or "").strip()
    tr_map = str.maketrans("ÇĞİÖŞÜçğıöşü", "CGIOSUCGIOSU")
    cleaned = "".join(ch for ch in raw_kisa.translate(tr_map).upper() if ch.isalnum())[:10]
    if not cleaned:
        return None, ["Şirket kısaltması en az 1 harf/rakam içermelidir (örn. MLS, MRM)."]
    instance.kisa_kod = cleaned
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Şirket kısaltması güncellenemedi."]
    return instance, []


# --- Kaydetme & Güncelleme Servisleri ---


def save_kdv_orani(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: KdvOranlari | None = None,
) -> tuple[KdvOranlari | None, list[str]]:
    errors: list[str] = []
    oran_raw = str(form.get("oran", "")).strip()
    try:
        oran = parse_decimal(oran_raw, decimals=2)
        if oran < Decimal("0.00") or oran > Decimal("100.00"):
            errors.append("KDV oranı %0 ile %100 arasında olmalıdır.")
    except ValueError as exc:
        errors.append(f"KDV Oranı: {exc}")
        oran = Decimal("0.00")

    aciklama = tr_upper(str(form.get("aciklama", "")).strip())
    if not aciklama:
        errors.append("KDV açıklaması zorunludur.")

    sira_no = _parse_int_field(form.get("sira_no"), default=10)
    if sira_no < 0:
        errors.append("Sıra no sıfır veya pozitif tam sayı olmalıdır.")

    varsayilan = is_checked(form.get("varsayilan"))
    aktif = is_checked(form.get("aktif")) if instance is not None else True

    if errors:
        return None, errors

    if varsayilan:
        session.execute(update(KdvOranlari).values(varsayilan=False))

    rec = instance or KdvOranlari()
    rec.oran = oran.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    rec.aciklama = aciklama
    rec.varsayilan = varsayilan
    rec.sira_no = sira_no
    rec.aktif = aktif
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"%{rec.oran_str} KDV oranı zaten kayıtlı.")
    if not ok:
        return None, [err or "KDV oranı kaydedilemedi."]
    return rec, []


def save_tevkifat_orani(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: TevkifatOranlari | None = None,
) -> tuple[TevkifatOranlari | None, list[str]]:
    errors: list[str] = []
    pay = _parse_int_field(form.get("pay"), default=-1)
    payda = _parse_int_field(form.get("payda"), default=10)
    if pay <= 0 or payda <= 0 or pay >= payda:
        errors.append("Tevkifat payı 0'dan büyük ve paydadan küçük olmalıdır (örn. 7 / 10).")

    kesir_raw = code_upper(str(form.get("kesir_kodu", "")).strip())
    kesir_kodu = kesir_raw or (f"{pay}/{payda}" if pay > 0 and payda > 0 else "")
    if not kesir_kodu or "/" not in kesir_kodu:
        errors.append("Kesir kodu '7/10' biçiminde olmalıdır.")

    aciklama = tr_upper_opt(str(form.get("aciklama", "")))
    sira_no = _parse_int_field(form.get("sira_no"), default=10)
    if sira_no < 0:
        errors.append("Sıra no negatif olamaz.")
    aktif = is_checked(form.get("aktif")) if instance is not None else True

    if errors:
        return None, errors

    rec = instance or TevkifatOranlari()
    rec.kesir_kodu = kesir_kodu
    rec.pay = pay
    rec.payda = payda
    rec.aciklama = aciklama or f"{kesir_kodu} KDV TEVKİFATI"
    rec.sira_no = sira_no
    rec.aktif = aktif
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"'{kesir_kodu}' tevkifat oranı zaten kayıtlı.")
    if not ok:
        return None, [err or "Tevkifat oranı kaydedilemedi."]
    return rec, []


def save_tas_cinsi(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: TasCinsleri | None = None,
) -> tuple[TasCinsleri | None, list[str]]:
    errors: list[str] = []
    ad = tr_upper(str(form.get("ad", "")).strip())
    if not ad:
        errors.append("Taş cinsi adı zorunludur.")

    ozgul_raw = str(form.get("ozgul_agirlik", "")).strip()
    ozgul: Decimal | None = Decimal("2.70")
    if ozgul_raw:
        try:
            ozgul = parse_decimal(ozgul_raw, decimals=2)
            if ozgul <= Decimal("0.00"):
                errors.append("Özgül ağırlık (ton/m³) sıfırdan büyük olmalıdır.")
        except ValueError as exc:
            errors.append(f"Özgül Ağırlık: {exc}")

    aktif = is_checked(form.get("aktif")) if instance is not None else True
    if errors:
        return None, errors

    rec = instance or TasCinsleri()
    rec.ad = ad
    rec.ozgul_agirlik = ozgul
    rec.aktif = aktif
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"'{ad}' taş cinsi zaten kayıtlı.")
    if not ok:
        return None, [err or "Taş cinsi kaydedilemedi."]
    return rec, []


def save_yuzey_islemi(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: YuzeyIslemleri | None = None,
) -> tuple[YuzeyIslemleri | None, list[str]]:
    ad = tr_upper(str(form.get("ad", "")).strip())
    if not ad:
        return None, ["Yüzey işlemi adı zorunludur."]

    aktif = is_checked(form.get("aktif")) if instance is not None else True
    rec = instance or YuzeyIslemleri()
    rec.ad = ad
    rec.aktif = aktif
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"'{ad}' yüzey işlemi zaten kayıtlı.")
    if not ok:
        return None, [err or "Yüzey işlemi kaydedilemedi."]
    return rec, []


def save_teslim_sekli(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: TeslimSekilleri | None = None,
) -> tuple[TeslimSekilleri | None, list[str]]:
    errors: list[str] = []
    kod = code_upper(str(form.get("kod", "")).strip())
    if not kod:
        errors.append("Teslim şekli kodu (örn. FOB, CIF) zorunludur.")

    aciklama = tr_upper_opt(str(form.get("aciklama", "")))
    sira_no = _parse_int_field(form.get("sira_no"), default=10)
    if sira_no < 0:
        errors.append("Sıra no negatif olamaz.")
    aktif = is_checked(form.get("aktif")) if instance is not None else True

    if errors:
        return None, errors

    rec = instance or TeslimSekilleri()
    rec.kod = kod
    rec.aciklama = aciklama
    rec.sira_no = sira_no
    rec.aktif = aktif
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"'{kod}' teslim şekli zaten kayıtlı.")
    if not ok:
        return None, [err or "Teslim şekli kaydedilemedi."]
    return rec, []


def save_odeme_sekli(
    session: Session,
    form: Mapping[str, Any],
    *,
    instance: OdemeSekilleri | None = None,
) -> tuple[OdemeSekilleri | None, list[str]]:
    errors: list[str] = []
    ad = tr_upper(str(form.get("ad", "")).strip())
    if not ad:
        errors.append("Ödeme şekli adı zorunludur.")

    aciklama = tr_upper_opt(str(form.get("aciklama", "")))
    sira_no = _parse_int_field(form.get("sira_no"), default=10)
    if sira_no < 0:
        errors.append("Sıra no negatif olamaz.")
    aktif = is_checked(form.get("aktif")) if instance is not None else True

    if errors:
        return None, errors

    rec = instance or OdemeSekilleri()
    rec.ad = ad
    rec.aciklama = aciklama
    rec.sira_no = sira_no
    rec.aktif = aktif
    if instance is None:
        session.add(rec)

    ok, err = safe_commit(session, duplicate_message=f"'{ad}' ödeme şekli zaten kayıtlı.")
    if not ok:
        return None, [err or "Ödeme şekli kaydedilemedi."]
    return rec, []


def toggle_tanim_status(session: Session, tab: str, record_id: int) -> tuple[bool, str]:
    """İlgili tanım kaydını aktif/pasif arasında değiştirir (fiziksel silme yapılmaz)."""
    model_map = {
        "kdv": KdvOranlari,
        "tevkifat": TevkifatOranlari,
        "tas-cinsleri": TasCinsleri,
        "yuzey-islemleri": YuzeyIslemleri,
        "teslim-sekilleri": TeslimSekilleri,
        "odeme-sekilleri": OdemeSekilleri,
        "limanlar": Liman,
        "gtip-kodlari": GtipKodu,
        "depolar": Depolar,
    }
    model_cls = model_map.get(tab)
    if model_cls is None:
        return False, "Geçersiz tanım sekmesi."

    rec = session.get(model_cls, record_id)
    if rec is None:
        return False, "Kayıt bulunamadı."

    if tab == "depolar":
        active_firma = get_active_firma_id()
        if active_firma is not None and rec.firma_id is not None and rec.firma_id != active_firma:
            return False, "Bu depo aktif firmaya ait değil."

    rec.aktif = not bool(rec.aktif)
    log_audit(
        session,
        modul="TANIMLAMALAR",
        islem_turu="GUNCELLEME",
        belge_kodu=f"{tab.upper()}#{record_id}",
        gerekce=f"Tanım durumu '{'Aktif' if rec.aktif else 'Pasif'}' olarak değiştirildi",
        sonraki={"sekme": tab, "id": record_id, "aktif": rec.aktif},
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Durum güncellenemedi."
    durum_txt = "Aktif" if rec.aktif else "Pasif"
    return True, f"Kayıt '{durum_txt}' durumuna alındı."


def _count_table_rows(session: Session, table_name: str, *conditions: Any) -> int:
    tbl = Base.metadata.tables.get(table_name)
    if tbl is None or not conditions:
        return 0
    return int(session.scalar(select(func.count(tbl.c.id)).where(*conditions)) or 0)


def count_tanim_usage(session: Session, tab: str, rec: Any) -> int:
    """Tanım kaydının stok, hareket, sipariş, fatura, üretim veya cari tablolarındaki kullanım sayısını hesaplar."""
    total = 0
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    hrk_tbl = Base.metadata.tables.get("stok_hareketleri")
    urun_tbl = Base.metadata.tables.get("urunler")
    sip_tbl = Base.metadata.tables.get("siparisler")
    sip_k_tbl = Base.metadata.tables.get("siparis_kalemleri")
    fat_tbl = Base.metadata.tables.get("faturalar")
    ur_tbl = Base.metadata.tables.get("uretim_emirleri")
    sv_tbl = Base.metadata.tables.get("sevkiyatlar")
    mal_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")

    if tab == "tas-cinsleri":
        ad_up = tr_upper(rec.ad or "")
        if lot_tbl is not None:
            conds = [lot_tbl.c.tas_cinsi_id == rec.id]
            if ad_up and "cinsi" in lot_tbl.c:
                conds.append(func.upper(lot_tbl.c.cinsi) == ad_up)
            total += _count_table_rows(session, "stok_lotlari", or_(*conds))
        if sip_k_tbl is not None and "tas_cinsi_id" in sip_k_tbl.c:
            total += _count_table_rows(session, "siparis_kalemleri", sip_k_tbl.c.tas_cinsi_id == rec.id)
        if urun_tbl is not None and ad_up and "urun_adi" in urun_tbl.c:
            total += _count_table_rows(session, "urunler", func.upper(urun_tbl.c.urun_adi) == ad_up)

    elif tab == "yuzey-islemleri":
        ad_up = tr_upper(rec.ad or "")
        if lot_tbl is not None:
            conds = [lot_tbl.c.yuzey_islemi_id == rec.id]
            if ad_up and "yuzey_islemi" in lot_tbl.c:
                conds.append(func.upper(lot_tbl.c.yuzey_islemi) == ad_up)
            total += _count_table_rows(session, "stok_lotlari", or_(*conds))
        if sip_k_tbl is not None and "yuzey_islemi_id" in sip_k_tbl.c:
            total += _count_table_rows(
                session, "siparis_kalemleri", sip_k_tbl.c.yuzey_islemi_id == rec.id
            )
        if ur_tbl is not None and ad_up and "hedef_yuzey" in ur_tbl.c:
            total += _count_table_rows(
                session, "uretim_emirleri", func.upper(ur_tbl.c.hedef_yuzey) == ad_up
            )
        if urun_tbl is not None and ad_up and "yuzey_islemi" in urun_tbl.c:
            total += _count_table_rows(
                session, "urunler", func.upper(urun_tbl.c.yuzey_islemi) == ad_up
            )

    elif tab == "teslim-sekilleri":
        kod_up = code_upper(rec.kod or "")
        if sip_tbl is not None and kod_up and "teslim_sekli" in sip_tbl.c:
            total += _count_table_rows(
                session, "siparisler", func.upper(sip_tbl.c.teslim_sekli) == kod_up
            )
        if fat_tbl is not None and kod_up and "teslim_sekli" in fat_tbl.c:
            total += _count_table_rows(
                session, "faturalar", func.upper(fat_tbl.c.teslim_sekli) == kod_up
            )

    elif tab == "odeme-sekilleri":
        ad_up = tr_upper(rec.ad or "")
        if sip_tbl is not None and ad_up and "odeme_sekli" in sip_tbl.c:
            total += _count_table_rows(
                session, "siparisler", func.upper(sip_tbl.c.odeme_sekli) == ad_up
            )
        if fat_tbl is not None and ad_up and "odeme_sekli" in fat_tbl.c:
            total += _count_table_rows(
                session, "faturalar", func.upper(fat_tbl.c.odeme_sekli) == ad_up
            )

    elif tab == "limanlar":
        lbl_low = (rec.display_label or "").strip().lower()
        ad_low = (rec.ad or "").strip().lower()
        for tbl_name, tbl in (("siparisler", sip_tbl), ("sevkiyatlar", sv_tbl), ("faturalar", fat_tbl)):
            if tbl is None:
                continue
            conds = []
            for col_name in ("yukleme_limani", "varis_limani"):
                if col_name in tbl.c:
                    if lbl_low:
                        conds.append(func.lower(tbl.c[col_name]) == lbl_low)
                    if ad_low:
                        conds.append(func.lower(tbl.c[col_name]) == ad_low)
            if conds:
                total += _count_table_rows(session, tbl_name, or_(*conds))

    elif tab == "gtip-kodlari":
        kod_up = code_upper(rec.kod or "")
        for tbl_name, tbl in (
            ("urunler", urun_tbl),
            ("stok_lotlari", lot_tbl),
            ("siparisler", sip_tbl),
            ("siparis_kalemleri", sip_k_tbl),
            ("faturalar", fat_tbl),
            ("fatura_kalemleri", Base.metadata.tables.get("fatura_kalemleri")),
            ("sevkiyatlar", sv_tbl),
        ):
            if tbl is not None and kod_up and "gtip_kodu" in tbl.c:
                total += _count_table_rows(session, tbl_name, func.upper(tbl.c.gtip_kodu) == kod_up)

    elif tab == "kdv":
        if sip_tbl is not None and "kdv_orani" in sip_tbl.c:
            total += _count_table_rows(session, "siparisler", sip_tbl.c.kdv_orani == rec.oran)
        if fat_tbl is not None and "kdv_orani" in fat_tbl.c:
            total += _count_table_rows(session, "faturalar", fat_tbl.c.kdv_orani == rec.oran)
        if mal_tbl is not None and "kdv_orani" in mal_tbl.c:
            total += _count_table_rows(
                session, "stok_maliyet_kalemleri", mal_tbl.c.kdv_orani == rec.oran
            )

    elif tab == "tevkifat":
        kod_up = code_upper(rec.kesir_kodu or "")
        if sip_tbl is not None and kod_up and "tevkifat_orani" in sip_tbl.c:
            total += _count_table_rows(
                session, "siparisler", func.upper(sip_tbl.c.tevkifat_orani) == kod_up
            )
        if fat_tbl is not None and kod_up and "tevkifat_orani" in fat_tbl.c:
            total += _count_table_rows(
                session, "faturalar", func.upper(fat_tbl.c.tevkifat_orani) == kod_up
            )

    elif tab == "depolar":
        if lot_tbl is not None and "depo_id" in lot_tbl.c:
            total += _count_table_rows(session, "stok_lotlari", lot_tbl.c.depo_id == rec.id)
        if hrk_tbl is not None:
            conds = []
            if "kaynak_depo_id" in hrk_tbl.c:
                conds.append(hrk_tbl.c.kaynak_depo_id == rec.id)
            if "hedef_depo_id" in hrk_tbl.c:
                conds.append(hrk_tbl.c.hedef_depo_id == rec.id)
            if conds:
                total += _count_table_rows(session, "stok_hareketleri", or_(*conds))
        if ur_tbl is not None and "hedef_depo_id" in ur_tbl.c:
            total += _count_table_rows(session, "uretim_emirleri", ur_tbl.c.hedef_depo_id == rec.id)
        if sv_tbl is not None and "depo_id" in sv_tbl.c:
            total += _count_table_rows(session, "sevkiyatlar", sv_tbl.c.depo_id == rec.id)

    elif tab == "firma-kisaltmalari":
        if get_active_firma_id() == rec.id:
            total += 1
        for tbl_name in (
            "cariler",
            "stok_lotlari",
            "stok_hareketleri",
            "siparisler",
            "faturalar",
            "sevkiyatlar",
            "uretim_emirleri",
            "kasa_banka",
            "depolar",
            "cari_hareketleri",
            "kullanici_firma_yetkileri",
        ):
            tbl = Base.metadata.tables.get(tbl_name)
            if tbl is not None and "firma_id" in tbl.c:
                total += _count_table_rows(session, tbl_name, tbl.c.firma_id == rec.id)

    return total


def _describe_tanim_record(tab: str, rec: Any) -> str:
    if tab == "kdv":
        return f"%{rec.oran} ({rec.aciklama})"
    if tab == "tevkifat":
        return f"{rec.kesir_kodu} ({rec.aciklama or ''})".strip()
    if tab in ("tas-cinsleri", "yuzey-islemleri", "odeme-sekilleri"):
        return str(rec.ad)
    if tab == "teslim-sekilleri":
        return str(rec.kod)
    if tab == "limanlar":
        return rec.display_label
    if tab == "gtip-kodlari":
        return rec.display_label
    if tab == "depolar":
        return f"{rec.depo_kodu} - {rec.depo_adi}"
    if tab == "firma-kisaltmalari":
        return f"{rec.kod} ({rec.resolved_kisa_kod}) - {rec.unvan}"
    return f"#{rec.id}"


def delete_tanim_item(session: Session, tab: str, record_id: int) -> tuple[bool, str, bool]:
    """Kullanım kontrolü yaparak tanım kaydını kalıcı siler veya pasife alma uyarısıyla engeller.

    Dönüş: (basarili_mi, mesaj, kullanim_uyarisi_mi)
    """
    model_map = {
        "kdv": KdvOranlari,
        "tevkifat": TevkifatOranlari,
        "tas-cinsleri": TasCinsleri,
        "yuzey-islemleri": YuzeyIslemleri,
        "teslim-sekilleri": TeslimSekilleri,
        "odeme-sekilleri": OdemeSekilleri,
        "limanlar": Liman,
        "gtip-kodlari": GtipKodu,
        "depolar": Depolar,
        "firma-kisaltmalari": Firmalar,
    }
    model_cls = model_map.get(tab)
    if model_cls is None:
        return False, "Geçersiz tanım sekmesi.", False

    rec = session.get(model_cls, record_id)
    if rec is None:
        return False, "Kayıt bulunamadı.", False

    if tab == "depolar":
        active_firma = get_active_firma_id()
        if active_firma is not None and rec.firma_id is not None and rec.firma_id != active_firma:
            return False, "Bu depo aktif firmaya ait değil.", False

    if tab == "firma-kisaltmalari":
        active_firma = get_active_firma_id()
        user = get_current_user()
        if (
            active_firma is not None
            and (user is None or not user.sistem_yoneticisi)
            and rec.id != active_firma
        ):
            return False, "Bu firma aktif oturuma ait değil.", False

    usage_count = count_tanim_usage(session, tab, rec)
    if usage_count > 0:
        return (
            False,
            f"Bu tanım {usage_count} adet aktif/geçmiş kayıtta kullanıldığı için silinemez; "
            f"bunun yerine 'Pasife Al' seçeneğini kullanabilirsiniz.",
            True,
        )

    label = _describe_tanim_record(tab, rec)
    session.delete(rec)
    log_audit(
        session,
        modul="TANIMLAMALAR",
        islem_turu="SILME",
        belge_kodu=f"{tab.upper()}#{record_id}",
        gerekce=f"Kullanılmayan tanım kaydı kalıcı olarak silindi: {label}",
        onceki={"sekme": tab, "id": record_id, "tanim": label},
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Tanım kaydı silinemedi.", False
    return True, f"'{label}' tanımı kalıcı olarak silindi.", False
