"""Faz 4A — Konteyner Sevkiyat & Yükleme iş kuralları (atomik stok çıkışı + sipariş durumu + denetim izi)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from io import BytesIO
from typing import Any

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from core.attachments import count_attachments_by_source, list_attachments
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import Base, lock_for_update, safe_commit
from core.gcb import get_company_gcb
from core.inventory import (
    SHIPPABLE_ORDER_STATUSES,
    get_already_shipped_lot_ids,
    get_lots_by_ids,
    get_order_detail_for_shipment,
    get_order_snapshot,
    list_shippable_orders_for_company,
    update_lot_status_and_record_movement,
    update_order_status_after_shipment,
)
from core.models import MONEY_QUANT, RATE_QUANT, BelgeEkleri, Cariler, Firmalar
from core.params import normalize_gtip_input, normalize_port_input
from core.reporting import ReportColumn, export_table_to_pdf
from core.utils import code_upper, code_upper_opt, format_tr_date, format_tr_number, tr_upper, tr_upper_opt
from modules.sevkiyat.models import (
    SEVKIYAT_DURUM_KODLARI,
    TASIMA_TIPI_KODLARI,
    SevkiyatKalemleri,
    Sevkiyatlar,
)

QTY_QUANT = Decimal("0.001")
M2_TO_SQFT = Decimal("10.7639")
KG_TO_LBS = Decimal("2.20462")
FREE_TIME_RISK_DAYS = 5


def _parse_optional_date(raw: Any, label: str, errors: list[str]) -> date | None:
    text_val = str(raw or "").strip()
    if not text_val:
        return None
    try:
        return date.fromisoformat(text_val)
    except ValueError:
        errors.append(f"Geçersiz {label} tarih formatı.")
        return None


def generate_next_sevkiyat_no(
    session: Session,
    *,
    firma_id: int,
    sevkiyat_tarihi: date | None = None,
) -> str:
    """Şirket kısaltmalı ve tarih bazlı sevkiyat no üretir ({KISA}-SVK-{YY}{MM}{DD}{NN})."""
    firma = session.get(Firmalar, firma_id)
    kisa = firma.resolved_kisa_kod if firma is not None else "MRM"
    dt = sevkiyat_tarihi or date.today()
    prefix = f"{kisa}-SVK-{dt.strftime('%y%m%d')}"

    existing = session.scalars(
        select(Sevkiyatlar.sevkiyat_no).where(
            Sevkiyatlar.firma_id == firma_id,
            Sevkiyatlar.sevkiyat_no.like(f"{prefix}%"),
        )
    ).all()
    max_seq = 0
    for code in existing:
        tail = (code or "")[len(prefix) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:02d}"


def list_sevkiyatlar(
    session: Session,
    *,
    q: str = "",
    durum: str = "",
    tasima_tipi: str = "",
    baslangic: str = "",
    bitis: str = "",
    free_time_risk: bool = False,
    firma_id: int | None = None,
) -> list[dict[str, Any]]:
    """Aktif firmaya ait sevkiyatları filtreleyerek sipariş özeti, Free Time riski ve evrak sayısıyla döndürür."""
    stmt = (
        select(Sevkiyatlar)
        .join(Cariler, Sevkiyatlar.cari_id == Cariler.id)
        .options(
            joinedload(Sevkiyatlar.cari),
            joinedload(Sevkiyatlar.gcb),
            joinedload(Sevkiyatlar.olusturan),
            joinedload(Sevkiyatlar.kalemler),
        )
    )
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(Sevkiyatlar.firma_id == resolved_firma)

    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                Sevkiyatlar.sevkiyat_no.ilike(like_raw),
                Sevkiyatlar.konteyner_no.ilike(like_raw),
                Sevkiyatlar.muhur_no.ilike(like_raw),
                Sevkiyatlar.arac_plaka.ilike(like_raw),
                Sevkiyatlar.irsaliye_no.ilike(like_raw),
                Sevkiyatlar.bl_no.ilike(like_raw),
                Sevkiyatlar.gcb_no.ilike(like_raw),
                Sevkiyatlar.gemi_adi.ilike(like_up),
                Sevkiyatlar.hat_acente.ilike(like_up),
                Sevkiyatlar.yukleme_limani.ilike(like_up),
                Sevkiyatlar.varis_limani.ilike(like_up),
                Cariler.unvan.ilike(like_up),
                Cariler.cari_kodu.ilike(like_raw),
            )
        )
    if durum and durum in SEVKIYAT_DURUM_KODLARI:
        stmt = stmt.where(Sevkiyatlar.durum == durum)
    if tasima_tipi and tasima_tipi.upper() in TASIMA_TIPI_KODLARI:
        stmt = stmt.where(Sevkiyatlar.tasima_tipi == tasima_tipi.upper())
    if baslangic:
        try:
            stmt = stmt.where(Sevkiyatlar.sevkiyat_tarihi >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(Sevkiyatlar.sevkiyat_tarihi <= date.fromisoformat(bitis))
        except ValueError:
            pass
    if free_time_risk:
        risk_cutoff = date.today() + timedelta(days=FREE_TIME_RISK_DAYS)
        stmt = stmt.where(
            Sevkiyatlar.durum != "İPTAL",
            Sevkiyatlar.free_time_bitis.is_not(None),
            Sevkiyatlar.free_time_bitis <= risk_cutoff,
        )

    stmt = stmt.order_by(desc(Sevkiyatlar.sevkiyat_tarihi), desc(Sevkiyatlar.id))
    rows = list(session.scalars(stmt).unique().all())

    evrak_counts = count_attachments_by_source(
        session,
        firma_id=resolved_firma,
        kaynak_tip="SEVKIYAT",
        kaynak_ids=[svk.id for svk in rows],
    )

    result: list[dict[str, Any]] = []
    order_cache: dict[int, dict[str, Any] | None] = {}
    for svk in rows:
        if svk.siparis_id not in order_cache:
            order_cache[svk.siparis_id] = get_order_snapshot(session, svk.siparis_id)
        result.append(
            {
                "sevkiyat": svk,
                "siparis": order_cache[svk.siparis_id],
                "evrak_sayisi": evrak_counts.get(svk.id, 0),
                "free_time": svk.free_time_status,
            }
        )
    return result


def get_sevkiyat_kpi_summary(
    session: Session,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    """Launchpad ve liste üstü için canlı sevkiyat KPI özetini döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Sevkiyatlar)
    if resolved_firma is not None:
        stmt = stmt.where(Sevkiyatlar.firma_id == resolved_firma)
    all_rows = list(session.scalars(stmt).all())

    hazirlaniyor = sum(1 for r in all_rows if r.durum == "HAZIRLANIYOR")
    sevk_edildi = sum(1 for r in all_rows if r.durum == "SEVK_EDILDI")
    toplam_m2 = sum(
        (Decimal(r.toplam_m2 or Decimal("0.000")) for r in all_rows if r.durum == "SEVK_EDILDI"),
        Decimal("0.000"),
    ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
    toplam_kg = sum(
        (
            Decimal(r.toplam_brut_kg or Decimal("0.00"))
            for r in all_rows
            if r.durum == "SEVK_EDILDI"
        ),
        Decimal("0.00"),
    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    free_time_risk_count = sum(
        1
        for r in all_rows
        if (r.free_time_status or {}).get("is_risk") is True
    )
    bl_gcb_eksik_count = sum(
        1
        for r in all_rows
        if r.durum != "İPTAL" and (not (r.bl_no or "").strip() or not (r.gcb_no or "").strip())
    )
    evrak_stmt = select(func.count(BelgeEkleri.id)).where(BelgeEkleri.kaynak_tip == "SEVKIYAT")
    if resolved_firma is not None:
        evrak_stmt = evrak_stmt.where(BelgeEkleri.firma_id == resolved_firma)
    toplam_evrak_count = int(session.scalar(evrak_stmt) or 0)

    return {
        "toplam_count": len(all_rows),
        "hazirlaniyor_count": hazirlaniyor,
        "sevk_edildi_count": sevk_edildi,
        "toplam_m2": toplam_m2,
        "toplam_kg": toplam_kg,
        "free_time_risk_count": free_time_risk_count,
        "bl_gcb_eksik_count": bl_gcb_eksik_count,
        "toplam_evrak_count": toplam_evrak_count,
    }


def get_sevkiyat_detail(session: Session, sevkiyat_id: int) -> dict[str, Any] | None:
    """Sevkiyat detayını bağlı sipariş, müşteri ve zenginleştirilmiş stok lot bilgileriyle döndürür."""
    svk = session.scalar(
        select(Sevkiyatlar)
        .options(
            joinedload(Sevkiyatlar.firma),
            joinedload(Sevkiyatlar.cari),
            joinedload(Sevkiyatlar.gcb),
            joinedload(Sevkiyatlar.olusturan),
            joinedload(Sevkiyatlar.kalemler),
        )
        .where(Sevkiyatlar.id == sevkiyat_id)
    )
    if svk is None:
        return None

    siparis = get_order_detail_for_shipment(session, svk.siparis_id)
    lot_ids = {k.stok_lot_id for k in svk.kalemler}
    lot_map = get_lots_by_ids(session, lot_ids)

    enriched_items: list[dict[str, Any]] = []
    for k in svk.kalemler:
        linfo = lot_map.get(k.stok_lot_id, {})
        enriched_items.append(
            {
                "kalem": k,
                "display_code": linfo.get("display_code") or f"LOT#{k.stok_lot_id}",
                "lot_no": linfo.get("lot_no") or "",
                "kasa_no": linfo.get("kasa_no") or "",
                "kategori": linfo.get("kategori") or "PLAKA",
                "cinsi": linfo.get("cinsi") or "-",
                "yuzey_islemi": linfo.get("yuzey_islemi") or "",
                "en_cm": linfo.get("en_cm"),
                "boy_cm": linfo.get("boy_cm"),
                "yukseklik_cm": linfo.get("yukseklik_cm"),
                "kalinlik_cm": linfo.get("kalinlik_cm"),
                "durum": linfo.get("durum") or "-",
            }
        )

    evraklar = list_attachments(
        session,
        firma_id=svk.firma_id,
        kaynak_tip="SEVKIYAT",
        kaynak_id=svk.id,
    )

    return {
        "sevkiyat": svk,
        "siparis": siparis,
        "kalemler": enriched_items,
        "evraklar": evraklar,
        "free_time": svk.free_time_status,
    }


def list_shippable_orders(session: Session, *, firma_id: int | None = None) -> list[dict[str, Any]]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    return list_shippable_orders_for_company(session, resolved_firma)


def create_shipment(
    session: Session,
    form: dict[str, Any],
    *,
    selected_lot_ids: list[int],
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[Sevkiyatlar | None, list[str]]:
    """Onaylı KESİN SİPARİŞ üzerinden konteyner/tır sevkiyatı oluşturur (kısmi sevkiyat destekli)."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    raw_siparis_id = str(form.get("siparis_id") or "").strip()
    if not raw_siparis_id.isdigit():
        return None, ["Sevkiyat oluşturmak için onaylı bir Kesin Sipariş seçiniz."]
    siparis_id = int(raw_siparis_id)

    order = get_order_detail_for_shipment(session, siparis_id)
    if order is None or order.get("firma_id") != resolved_firma:
        return None, ["Seçilen sipariş bulunamadı veya aktif firmaya ait değil."]

    if order.get("belge_tipi") != "KESİN SİPARİŞ":
        return None, [
            "Yalnızca 'KESİN SİPARİŞ' türündeki belgelerden sevkiyat oluşturulabilir. "
            "Taslak Proforma belgeleri önce Kesin Siparişe dönüştürülmelidir."
        ]

    if order.get("durum") not in SHIPPABLE_ORDER_STATUSES:
        return None, [
            f"'{order.get('durum')}' durumundaki siparişten sevkiyat açılamaz "
            f"(izin verilenler: {', '.join(SHIPPABLE_ORDER_STATUSES)})."
        ]

    sevkiyat_tarihi = date.today()
    raw_tarih = str(form.get("sevkiyat_tarihi") or "").strip()
    if raw_tarih:
        try:
            sevkiyat_tarihi = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz sevkiyat tarihi formatı.")

    tasima_tipi = code_upper(form.get("tasima_tipi") or "KONTEYNER")
    if tasima_tipi not in TASIMA_TIPI_KODLARI:
        errors.append("Geçerli bir taşıma tipi seçiniz (KONTEYNER, TIR_KAMYON, PARSIYEL).")

    clean_lot_ids = list(dict.fromkeys(int(i) for i in selected_lot_ids if i))
    if not clean_lot_ids:
        errors.append("Sevkiyata eklenecek en az bir stok lotu / plaka seçiniz.")

    available_map = {
        int(it["stok_lot_id"]): it
        for it in order.get("shippable_items", [])
        if not it.get("already_shipped")
    }
    chosen_items: list[dict[str, Any]] = []
    for lid in clean_lot_ids:
        match = available_map.get(lid)
        if match is None:
            errors.append(
                f"Seçilen stok (ID: {lid}) bu siparişe bağlı değil veya zaten sevk edilmiş/hazırlanıyor."
            )
        else:
            chosen_items.append(match)

    etd_tarihi = _parse_optional_date(form.get("etd_tarihi"), "ETD", errors)
    eta_tarihi = _parse_optional_date(form.get("eta_tarihi"), "ETA", errors)
    free_time_bitis = _parse_optional_date(form.get("free_time_bitis"), "Free Time Bitiş", errors)

    linked_gcb = None
    raw_gcb_id = str(form.get("gcb_id") or "").strip()
    if raw_gcb_id:
        if not raw_gcb_id.isdigit():
            errors.append("Geçersiz GÇB seçimi.")
        else:
            linked_gcb = get_company_gcb(session, int(raw_gcb_id), resolved_firma)
            if linked_gcb is None:
                errors.append("Seçilen GÇB kaydı bulunamadı veya aktif firmaya ait değil.")

    if errors:
        return None, errors

    sevkiyat_no = code_upper_opt(form.get("sevkiyat_no")) or generate_next_sevkiyat_no(
        session,
        firma_id=resolved_firma,
        sevkiyat_tarihi=sevkiyat_tarihi,
    )

    toplam_m2 = Decimal("0.000")
    toplam_adet = 0
    toplam_brut_kg = Decimal("0.00")

    svk = Sevkiyatlar(
        firma_id=resolved_firma,
        sevkiyat_no=sevkiyat_no[:32],
        siparis_id=siparis_id,
        cari_id=int(order["cari_id"]),
        sevkiyat_tarihi=sevkiyat_tarihi,
        irsaliye_no=code_upper_opt(form.get("irsaliye_no")),
        tasima_tipi=tasima_tipi,
        konteyner_no=code_upper_opt(form.get("konteyner_no")),
        muhur_no=code_upper_opt(form.get("muhur_no")),
        arac_plaka=code_upper_opt(form.get("arac_plaka")),
        sofor_bilgisi=tr_upper_opt(form.get("sofor_bilgisi")),
        gemi_acente=tr_upper_opt(form.get("gemi_acente")),
        gcb_id=linked_gcb.id if linked_gcb is not None else None,
        gcb_no=linked_gcb.gcb_no if linked_gcb is not None else code_upper_opt(form.get("gcb_no")),
        bl_no=code_upper_opt(form.get("bl_no")),
        gemi_adi=tr_upper_opt(form.get("gemi_adi")),
        sefer_no=code_upper_opt(form.get("sefer_no")),
        yukleme_limani=normalize_port_input(session, form.get("yukleme_limani")),
        varis_limani=normalize_port_input(session, form.get("varis_limani")),
        gtip_kodu=normalize_gtip_input(form.get("gtip_kodu")),
        etd_tarihi=etd_tarihi,
        eta_tarihi=eta_tarihi,
        free_time_bitis=free_time_bitis,
        hat_acente=tr_upper_opt(form.get("hat_acente")),
        durum="HAZIRLANIYOR",
        aciklama=tr_upper_opt(form.get("aciklama")),
        olusturan_id=user_id,
    )

    for it in chosen_items:
        m2 = Decimal(it["miktar_m2"]).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        adet = int(it["adet"] or 1)
        kg = Decimal(it["agirlik_kg"] or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        bf = Decimal(it["birim_fiyat"] or Decimal("0.0000")).quantize(
            RATE_QUANT, rounding=ROUND_HALF_UP
        )
        tutar = (m2 * bf).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        svk.kalemler.append(
            SevkiyatKalemleri(
                siparis_kalem_id=it.get("siparis_kalem_id"),
                stok_lot_id=int(it["stok_lot_id"]),
                bundle_no=it.get("bundle_no") or None,
                miktar_m2=m2,
                adet=adet,
                agirlik_kg=kg,
                birim_fiyat=bf,
                satir_tutari=tutar,
            )
        )
        toplam_m2 = (toplam_m2 + m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        toplam_adet += adet
        toplam_brut_kg = (toplam_brut_kg + kg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    svk.toplam_m2 = toplam_m2
    svk.toplam_adet = toplam_adet
    svk.toplam_brut_kg = toplam_brut_kg

    session.add(svk)
    session.flush()

    log_audit(
        session,
        modul="SEVKIYAT",
        islem_turu="OLUSTURMA",
        belge_kodu=svk.sevkiyat_no,
        gerekce=f"{order['siparis_no']} için sevkiyat oluşturuldu ({len(svk.kalemler)} kalem)",
        sonraki={
            "sevkiyat_no": svk.sevkiyat_no,
            "siparis_no": order["siparis_no"],
            "konteyner_no": svk.konteyner_no,
            "toplam_m2": svk.toplam_m2,
            "toplam_adet": svk.toplam_adet,
            "durum": svk.durum,
        },
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{svk.sevkiyat_no}' sevkiyat numarası zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Sevkiyat kaydedilemedi."]
    return svk, []


def complete_shipment(
    session: Session,
    sevkiyat: Sevkiyatlar,
    *,
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Sevkiyatı SEVK_EDILDI onaylar: stok lotlarını 'Sevk Edildi' yapar, hareket ve sipariş durumunu atomik günceller."""
    _ = user_id
    locked_svk = lock_for_update(session, Sevkiyatlar, sevkiyat.id)
    if locked_svk is None:
        return False, ["Sevkiyat kaydı bulunamadı."]
    sevkiyat = locked_svk
    if sevkiyat.durum != "HAZIRLANIYOR":
        return False, [
            f"Yalnızca 'HAZIRLANIYOR' durumundaki sevkiyatlar onaylanabilir (Mevcut: {sevkiyat.durum})."
        ]
    if not sevkiyat.kalemler:
        return False, ["Kalemi olmayan bir sevkiyat onaylanamaz."]

    # Kanonik kilit sırası: Sevkiyatlar -> Siparisler -> stok_lotlari
    order_info = get_order_detail_for_shipment(
        session, sevkiyat.siparis_id, for_update=True
    )

    lot_ids = {k.stok_lot_id for k in sevkiyat.kalemler}
    lot_map = get_lots_by_ids(session, lot_ids)
    for k in sevkiyat.kalemler:
        info = lot_map.get(k.stok_lot_id)
        if info is None:
            session.rollback()
            return False, [f"Sevkiyat kalemindeki stok lotu (ID: {k.stok_lot_id}) bulunamadı."]
        if info.get("durum") in ("Sevk Edildi", "Tükendi (Kesildi)"):
            session.rollback()
            return False, [f"'{info['display_code']}' stoğu zaten '{info.get('durum')}' durumunda."]

    container_ref = sevkiyat.konteyner_no or sevkiyat.arac_plaka or "-"
    try:
        for k in sorted(sevkiyat.kalemler, key=lambda item: item.stok_lot_id):
            update_lot_status_and_record_movement(
                session,
                lot_id=k.stok_lot_id,
                new_status="Sevk Edildi",
                hareket_tipi="Sevkiyat Çıkışı",
                tarih=sevkiyat.sevkiyat_tarihi,
                belge_no=sevkiyat.sevkiyat_no,
                aciklama=f"Sevkiyat Çıkışı ({sevkiyat.sevkiyat_no} - Konteyner: {container_ref})",
                disallow_statuses=("Sevk Edildi", "Tükendi (Kesildi)"),
            )

        sevkiyat.durum = "SEVK_EDILDI"
        session.flush()

        # Siparişin tüm bağlı lotları sevk edildiyse TAMAMLANDI, aksi halde KISMİ SEVK
        new_order_status = "TAMAMLANDI"
        if order_info is not None:
            all_order_lot_ids = {int(it["stok_lot_id"]) for it in order_info.get("shippable_items", [])}
            shipped_lot_ids = get_already_shipped_lot_ids(session, sevkiyat.siparis_id)
            if all_order_lot_ids and not all_order_lot_ids.issubset(shipped_lot_ids):
                new_order_status = "KISMİ SEVK"
        update_order_status_after_shipment(session, sevkiyat.siparis_id, new_order_status)

        log_audit(
            session,
            modul="SEVKIYAT",
            islem_turu="SEVK_ET",
            belge_kodu=sevkiyat.sevkiyat_no,
            gerekce=f"Sevkiyat onaylandı ({len(sevkiyat.kalemler)} stok 'Sevk Edildi', Sipariş: {new_order_status})",
            onceki={"durum": "HAZIRLANIYOR"},
            sonraki={
                "durum": "SEVK_EDILDI",
                "siparis_durumu": new_order_status,
                "konteyner_no": sevkiyat.konteyner_no,
                "toplam_m2": sevkiyat.toplam_m2,
                "toplam_adet": sevkiyat.toplam_adet,
            },
            firma_id=sevkiyat.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Sevkiyat onayı kaydedilemedi."]
    return True, []


def cancel_shipment(
    session: Session,
    sevkiyat: Sevkiyatlar,
    *,
    gerekce: str,
) -> tuple[bool, list[str]]:
    """Henüz sevk edilmemiş (HAZIRLANIYOR) sevkiyatı zorunlu gerekçeyle iptal eder."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]
    locked_svk = lock_for_update(session, Sevkiyatlar, sevkiyat.id)
    if locked_svk is None:
        return False, ["Sevkiyat kaydı bulunamadı."]
    sevkiyat = locked_svk
    if sevkiyat.durum != "HAZIRLANIYOR":
        return False, [
            f"Yalnızca 'HAZIRLANIYOR' durumundaki sevkiyatlar iptal edilebilir (Mevcut: {sevkiyat.durum})."
        ]

    # Sessiz veri kopukluğunu önle: bağlı fatura veya sevk edilmiş stok hareketi varsa iptali engelle.
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is not None:
        linked_invoice = session.execute(
            select(ftr_tbl.c.id, ftr_tbl.c.fatura_no, ftr_tbl.c.durum)
            .where(
                ftr_tbl.c.sevkiyat_id == sevkiyat.id,
                ftr_tbl.c.durum != "İPTAL",
            )
            .limit(1)
        ).first()
        if linked_invoice is not None:
            session.rollback()
            return False, [
                f"'{sevkiyat.sevkiyat_no}' sevkiyatına bağlı aktif fatura "
                f"({linked_invoice.fatura_no}, durum: {linked_invoice.durum}) bulunduğundan iptal edilemez."
            ]

    stk_tbl = Base.metadata.tables.get("stok_hareketleri")
    if stk_tbl is not None:
        conds = [
            stk_tbl.c.belge_no == sevkiyat.sevkiyat_no,
            stk_tbl.c.hareket_tipi == "Sevkiyat Çıkışı",
        ]
        if "firma_id" in stk_tbl.c:
            conds.append(stk_tbl.c.firma_id == sevkiyat.firma_id)
        shipped_move = session.execute(
            select(stk_tbl.c.id, stk_tbl.c.belge_no).where(*conds).limit(1)
        ).first()
        if shipped_move is not None:
            session.rollback()
            return False, [
                f"'{sevkiyat.sevkiyat_no}' sevkiyatına ait sevk edilmiş stok hareketi "
                f"(ID: {shipped_move.id}) bulunduğundan iptal edilemez."
            ]

    sevkiyat.durum = "İPTAL"
    note = f"İPTAL GEREKÇESİ: {tr_upper(clean_reason)}"
    sevkiyat.aciklama = f"{sevkiyat.aciklama} | {note}" if sevkiyat.aciklama else note

    log_audit(
        session,
        modul="SEVKIYAT",
        islem_turu="IPTAL",
        belge_kodu=sevkiyat.sevkiyat_no,
        gerekce=clean_reason,
        onceki={"durum": "HAZIRLANIYOR"},
        sonraki={"durum": "İPTAL"},
        firma_id=sevkiyat.firma_id,
    )

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Sevkiyat iptal edilemedi."]
    return True, []


def search_sevkiyat_for_global_search(
    session: Session,
    query: str,
    firma_id: int | None = None,
) -> dict[str, Any] | None:
    """Global Shell Bar araması için sevkiyat sonuçlarını döndürür."""
    matches = list_sevkiyatlar(session, q=query, firma_id=firma_id)[:10]
    if not matches:
        return None
    rows = []
    for entry in matches:
        svk: Sevkiyatlar = entry["sevkiyat"]
        cari_ad = svk.cari.unvan if svk.cari else "-"
        rows.append(
            {
                "code": svk.sevkiyat_no,
                "title": f"{cari_ad} • {svk.konteyner_no or svk.arac_plaka or svk.tasima_tipi_etiketi}",
                "subtitle": f"{svk.durum_etiketi} • {svk.toplam_adet} parça / {svk.toplam_m2} m²",
                "endpoint": "sevkiyat.sevkiyat_detail",
                "params": {"sevkiyat_id": svk.id},
            }
        )
    return {"title": "Sevkiyat & Konteyner", "rows": rows}


def update_shipment_export_info(
    session: Session,
    sevkiyat: Sevkiyatlar,
    form: dict[str, Any],
) -> tuple[bool, list[str]]:
    """Sevkiyatın konşimento (BL), GÇB, gemi/sefer, liman, ETD/ETA, Free Time ve lojistik alanlarını günceller."""
    locked_svk = lock_for_update(session, Sevkiyatlar, sevkiyat.id)
    if locked_svk is None:
        return False, ["Sevkiyat kaydı bulunamadı."]
    sevkiyat = locked_svk
    if sevkiyat.durum == "İPTAL":
        return False, ["İptal edilmiş sevkiyatın ihracat operasyon bilgileri güncellenemez."]

    errors: list[str] = []
    etd_tarihi = _parse_optional_date(form.get("etd_tarihi"), "ETD", errors)
    eta_tarihi = _parse_optional_date(form.get("eta_tarihi"), "ETA", errors)
    free_time_bitis = _parse_optional_date(form.get("free_time_bitis"), "Free Time Bitiş", errors)

    if etd_tarihi and eta_tarihi and eta_tarihi < etd_tarihi:
        errors.append("ETA (Tahmini Varış) tarihi, ETD (Tahmini Kalkış) tarihinden önce olamaz.")

    has_gcb_id_field = "gcb_id" in form
    linked_gcb = None
    if has_gcb_id_field:
        raw_gcb_id = str(form.get("gcb_id") or "").strip()
        if raw_gcb_id:
            if not raw_gcb_id.isdigit():
                errors.append("Geçersiz GÇB seçimi.")
            else:
                linked_gcb = get_company_gcb(session, int(raw_gcb_id), sevkiyat.firma_id)
                if linked_gcb is None:
                    errors.append("Seçilen GÇB kaydı bulunamadı veya aktif firmaya ait değil.")

    if errors:
        return False, errors

    onceki = {
        "bl_no": sevkiyat.bl_no,
        "gcb_no": sevkiyat.gcb_no,
        "gemi_adi": sevkiyat.gemi_adi,
        "sefer_no": sevkiyat.sefer_no,
        "yukleme_limani": sevkiyat.yukleme_limani,
        "varis_limani": sevkiyat.varis_limani,
        "etd_tarihi": sevkiyat.etd_tarihi.isoformat() if sevkiyat.etd_tarihi else None,
        "eta_tarihi": sevkiyat.eta_tarihi.isoformat() if sevkiyat.eta_tarihi else None,
        "free_time_bitis": sevkiyat.free_time_bitis.isoformat() if sevkiyat.free_time_bitis else None,
        "hat_acente": sevkiyat.hat_acente,
    }

    sevkiyat.bl_no = code_upper_opt(form.get("bl_no"))
    if has_gcb_id_field:
        sevkiyat.gcb_id = linked_gcb.id if linked_gcb is not None else None
        if linked_gcb is not None:
            sevkiyat.gcb_no = linked_gcb.gcb_no
        else:
            sevkiyat.gcb_no = code_upper_opt(form.get("gcb_no"))
    else:
        if sevkiyat.gcb is not None:
            sevkiyat.gcb_no = sevkiyat.gcb.gcb_no
        else:
            sevkiyat.gcb_no = code_upper_opt(form.get("gcb_no"))
    sevkiyat.gemi_adi = tr_upper_opt(form.get("gemi_adi"))
    sevkiyat.sefer_no = code_upper_opt(form.get("sefer_no"))
    sevkiyat.yukleme_limani = normalize_port_input(session, form.get("yukleme_limani"))
    sevkiyat.varis_limani = normalize_port_input(session, form.get("varis_limani"))
    if "gtip_kodu" in form:
        sevkiyat.gtip_kodu = normalize_gtip_input(form.get("gtip_kodu"))
    sevkiyat.etd_tarihi = etd_tarihi
    sevkiyat.eta_tarihi = eta_tarihi
    sevkiyat.free_time_bitis = free_time_bitis
    sevkiyat.hat_acente = tr_upper_opt(form.get("hat_acente"))

    if "konteyner_no" in form:
        sevkiyat.konteyner_no = code_upper_opt(form.get("konteyner_no"))
    if "muhur_no" in form:
        sevkiyat.muhur_no = code_upper_opt(form.get("muhur_no"))
    if "irsaliye_no" in form:
        sevkiyat.irsaliye_no = code_upper_opt(form.get("irsaliye_no"))
    if "gemi_acente" in form:
        sevkiyat.gemi_acente = tr_upper_opt(form.get("gemi_acente"))
    if "aciklama" in form:
        sevkiyat.aciklama = tr_upper_opt(form.get("aciklama"))

    sonraki = {
        "bl_no": sevkiyat.bl_no,
        "gcb_no": sevkiyat.gcb_no,
        "gemi_adi": sevkiyat.gemi_adi,
        "sefer_no": sevkiyat.sefer_no,
        "yukleme_limani": sevkiyat.yukleme_limani,
        "varis_limani": sevkiyat.varis_limani,
        "etd_tarihi": sevkiyat.etd_tarihi.isoformat() if sevkiyat.etd_tarihi else None,
        "eta_tarihi": sevkiyat.eta_tarihi.isoformat() if sevkiyat.eta_tarihi else None,
        "free_time_bitis": sevkiyat.free_time_bitis.isoformat() if sevkiyat.free_time_bitis else None,
        "hat_acente": sevkiyat.hat_acente,
    }

    log_audit(
        session,
        modul="SEVKIYAT",
        islem_turu="GUNCELLEME",
        belge_kodu=sevkiyat.sevkiyat_no,
        gerekce="İhracat operasyon & gümrük evrak bilgileri güncellendi",
        onceki=onceki,
        sonraki=sonraki,
        firma_id=sevkiyat.firma_id,
    )

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Operasyon bilgileri kaydedilemedi."]
    return True, []


def _format_dimensions_cm(item: dict[str, Any]) -> str:
    """Lot ölçülerinden okunabilir boyut metni (cm) üretir."""
    dims: list[str] = []
    for key in ("en_cm", "boy_cm", "yukseklik_cm", "kalinlik_cm"):
        val = item.get(key)
        if val is not None and Decimal(val) > Decimal("0"):
            d = Decimal(val)
            dims.append(str(int(d)) if d == int(d) else format_tr_number(d, 1))
    if not dims:
        return "-"
    return " × ".join(dims) + " cm"


def build_packing_list_data(session: Session, sevkiyat_id: int) -> dict[str, Any] | None:
    """Packing List (Çeki Listesi) için kasalama/bundle/plaka/ebatlı dökümü ile m²/sq.ft ve kg/lbs toplamlarını üretir."""
    detail = get_sevkiyat_detail(session, sevkiyat_id)
    if detail is None:
        return None

    svk: Sevkiyatlar = detail["sevkiyat"]
    rows: list[dict[str, Any]] = []
    bundle_keys: set[str] = set()

    tot_adet = 0
    tot_m2 = Decimal("0.000")
    tot_sqft = Decimal("0.00")
    tot_net_kg = Decimal("0.00")
    tot_brut_kg = Decimal("0.00")

    for idx, item in enumerate(detail["kalemler"], start=1):
        k: SevkiyatKalemleri = item["kalem"]
        kasa_bundle = (
            (k.bundle_no or "").strip()
            or (item.get("kasa_no") or "").strip()
            or item["display_code"]
        )
        bundle_keys.add(kasa_bundle)

        adet = int(k.adet or 0)
        m2 = Decimal(k.miktar_m2 or Decimal("0.000")).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        sqft = (m2 * M2_TO_SQFT).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        net_kg = Decimal(k.agirlik_kg or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        brut_kg = net_kg
        net_lbs = (net_kg * KG_TO_LBS).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        brut_lbs = (brut_kg * KG_TO_LBS).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        tot_adet += adet
        tot_m2 = (tot_m2 + m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        tot_sqft = (tot_sqft + sqft).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tot_net_kg = (tot_net_kg + net_kg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tot_brut_kg = (tot_brut_kg + brut_kg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        rows.append(
            {
                "sira": idx,
                "kasa_bundle_no": kasa_bundle,
                "display_code": item["display_code"],
                "cinsi": item["cinsi"],
                "kategori": item["kategori"],
                "yuzey_islemi": item["yuzey_islemi"] or "-",
                "olculer": _format_dimensions_cm(item),
                "adet": adet,
                "miktar_m2": m2,
                "miktar_sqft": sqft,
                "net_kg": net_kg,
                "net_lbs": net_lbs,
                "brut_kg": brut_kg,
                "brut_lbs": brut_lbs,
            }
        )

    tot_net_lbs = (tot_net_kg * KG_TO_LBS).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    tot_brut_lbs = (tot_brut_kg * KG_TO_LBS).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    tot_ton = (tot_brut_kg / Decimal("1000")).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

    return {
        "sevkiyat": svk,
        "siparis": detail["siparis"],
        "rows": rows,
        "totals": {
            "kasa_bundle_sayisi": len(bundle_keys),
            "adet": tot_adet,
            "m2": tot_m2,
            "sqft": tot_sqft,
            "net_kg": tot_net_kg,
            "net_lbs": tot_net_lbs,
            "brut_kg": tot_brut_kg,
            "brut_lbs": tot_brut_lbs,
            "ton": tot_ton,
        },
    }


def generate_packing_list_pdf(packing_data: dict[str, Any], *, lang: str = "en") -> BytesIO:
    """Packing List (Çeki Listesi) verilerinden ReportLab PDF dosyası üretir."""
    svk: Sevkiyatlar = packing_data["sevkiyat"]
    sip = packing_data.get("siparis")
    is_en = lang.strip().lower() == "en"

    title = (
        f"PACKING LIST — {svk.sevkiyat_no}"
        if is_en
        else f"ÇEKİ LİSTESİ (PACKING LIST) — {svk.sevkiyat_no}"
    )

    meta_parts = [
        f"{'Consignee' if is_en else 'Alıcı'}: {svk.cari.unvan if svk.cari else '-'}",
        f"{'Date' if is_en else 'Tarih'}: {format_tr_date(svk.sevkiyat_tarihi)}",
    ]
    if sip:
        meta_parts.append(f"{'Order' if is_en else 'Sipariş'}: {sip['siparis_no']}")
    if svk.konteyner_no:
        meta_parts.append(f"{'Container' if is_en else 'Konteyner'}: {svk.konteyner_no}")
    if svk.muhur_no:
        meta_parts.append(f"{'Seal' if is_en else 'Mühür'}: {svk.muhur_no}")
    if svk.bl_no:
        meta_parts.append(f"B/L: {svk.bl_no}")
    if svk.gcb_no:
        meta_parts.append(f"{'Customs Decl.' if is_en else 'GÇB'}: {svk.gcb_no}")
    if svk.gemi_adi:
        vessel = f"{svk.gemi_adi} / {svk.sefer_no}" if svk.sefer_no else svk.gemi_adi
        meta_parts.append(f"{'Vessel' if is_en else 'Gemi'}: {vessel}")
    if svk.yukleme_limani or svk.varis_limani:
        meta_parts.append(f"POL/POD: {svk.yukleme_limani or '-'} -> {svk.varis_limani or '-'}")

    columns = [
        ReportColumn("Bundle / Crate" if is_en else "Kasa / Bundle", align="left", weight=11),
        ReportColumn("Material" if is_en else "Ürün / Cins", align="left", weight=15),
        ReportColumn("Finish" if is_en else "Yüzey", align="left", weight=9),
        ReportColumn("Dimensions" if is_en else "Ölçüler", align="center", weight=11),
        ReportColumn("Pcs" if is_en else "Adet", align="right", weight=5),
        ReportColumn("m²", align="right", pdf_decimals=3, weight=8),
        ReportColumn("sq.ft", align="right", pdf_decimals=2, weight=8),
        ReportColumn("Net (kg)", align="right", pdf_decimals=2, weight=9),
        ReportColumn("Gross (kg)", align="right", pdf_decimals=2, weight=9),
        ReportColumn("Gross (lbs)", align="right", pdf_decimals=2, weight=9),
    ]

    pdf_rows = [
        [
            r["kasa_bundle_no"],
            f"{r['cinsi']} ({r['display_code']})",
            r["yuzey_islemi"],
            r["olculer"],
            r["adet"],
            r["miktar_m2"],
            r["miktar_sqft"],
            r["net_kg"],
            r["brut_kg"],
            r["brut_lbs"],
        ]
        for r in packing_data["rows"]
    ]
    tot = packing_data["totals"]
    totals_row = [
        "TOTAL" if is_en else "TOPLAM",
        f"{tot['kasa_bundle_sayisi']} {'Bundles/Crates' if is_en else 'Kasa/Bundle'}",
        "",
        f"{format_tr_number(tot['ton'], 3)} t",
        tot["adet"],
        tot["m2"],
        tot["sqft"],
        tot["net_kg"],
        tot["brut_kg"],
        tot["brut_lbs"],
    ]

    return export_table_to_pdf(
        title=title,
        columns=columns,
        rows=pdf_rows or [["-", "-", "-", "-", 0, Decimal("0.000"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00")]],
        totals_row=totals_row,
        company_name=svk.firma.unvan if svk.firma else None,
        filter_summary="  |  ".join(meta_parts),
        orientation="landscape",
    )
