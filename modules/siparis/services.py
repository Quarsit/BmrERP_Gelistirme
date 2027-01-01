"""Faz 2 — Sipariş & Proforma Yönetimi iş kuralları, hesaplama ve stok lot rezervasyon servisleri."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from flask import url_for
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, selectinload

from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import Base, lock_for_update, safe_commit
from core.document_flow import build_document_flow
from core.inventory import get_lots_by_ids, sync_lot_reservations
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    Cariler,
    Firmalar,
    KasaBanka,
    KdvOranlari,
    OdemeSekilleri,
    Reklamasyonlar,
    TasCinsleri,
    TeslimSekilleri,
    TevkifatOranlari,
    YuzeyIslemleri,
)
from core.params import normalize_gtip_input, normalize_port_input
from core.reklamasyon import (
    list_mahsuplar_for_target,
    parse_mahsup_selections_from_form,
    release_target_reklamasyon_mahsuplari,
    sync_target_reklamasyon_mahsuplari,
)
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date
from core.utils import (
    code_upper,
    format_currency,
    format_tr_date,
    format_tr_number,
    parse_decimal,
    tr_upper,
    tr_upper_opt,
)
from modules.siparis.models import (
    ACIK_SIPARIS_DURUMLARI,
    BELGE_TIPLERI,
    BLOK_BIRIMLERI,
    EBATLI_BIRIMLERI,
    KDV_ORANLARI,
    ODEME_SEKILLERI,
    QTY_QUANT,
    RESERVATION_ACTIVE_DURUMLAR,
    SATIS_TURU_KODLARI,
    SIPARIS_BIRIMLERI,
    SIPARIS_DURUMLARI,
    SIPARIS_KATEGORILERI,
    TESLIM_SEKILLERI,
    TEVKIFAT_ORANLARI,
    SiparisKalemleri,
    SiparisKalemPlakalari,
    Siparisler,
)


def _parse_optional_date(raw: str | None, label: str, errors: list[str]) -> date | None:
    txt = (raw or "").strip()
    if not txt:
        return None
    try:
        return date.fromisoformat(txt)
    except ValueError:
        errors.append(f"Geçersiz tarih formatı ({label}): '{txt}'.")
        return None


def _parse_int(raw: str | None, *, default: int = 0) -> int:
    txt = (raw or "").strip()
    if not txt:
        return default
    try:
        return int(txt.replace(".", "").replace(",", ""))
    except ValueError:
        return -1


def list_musteri_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    """Aktif firmaya ait aktif ve MÜŞTERİ rolü taşıyan carileri döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    all_active = list(session.scalars(stmt).all())
    return [c for c in all_active if c.has_role("MÜŞTERİ")]


def list_active_tas_cinsleri(session: Session) -> list[TasCinsleri]:
    return list(
        session.scalars(
            select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad.asc())
        ).all()
    )


def list_active_yuzey_islemleri(session: Session) -> list[YuzeyIslemleri]:
    return list(
        session.scalars(
            select(YuzeyIslemleri)
            .where(YuzeyIslemleri.aktif.is_(True))
            .order_by(YuzeyIslemleri.ad.asc())
        ).all()
    )


def list_active_kdv_oranlari(session: Session) -> list[KdvOranlari]:
    return list(
        session.scalars(
            select(KdvOranlari)
            .where(KdvOranlari.aktif.is_(True))
            .order_by(KdvOranlari.sira_no.asc(), KdvOranlari.oran.desc())
        ).all()
    )


def list_active_tevkifat_oranlari(session: Session) -> list[TevkifatOranlari]:
    return list(
        session.scalars(
            select(TevkifatOranlari)
            .where(TevkifatOranlari.aktif.is_(True))
            .order_by(TevkifatOranlari.sira_no.asc(), TevkifatOranlari.pay.asc())
        ).all()
    )


def list_active_teslim_sekilleri(session: Session) -> list[TeslimSekilleri]:
    return list(
        session.scalars(
            select(TeslimSekilleri)
            .where(TeslimSekilleri.aktif.is_(True))
            .order_by(TeslimSekilleri.sira_no.asc(), TeslimSekilleri.kod.asc())
        ).all()
    )


def list_active_odeme_sekilleri(session: Session) -> list[OdemeSekilleri]:
    return list(
        session.scalars(
            select(OdemeSekilleri)
            .where(OdemeSekilleri.aktif.is_(True))
            .order_by(OdemeSekilleri.sira_no.asc(), OdemeSekilleri.ad.asc())
        ).all()
    )


_REV_SUFFIX_RE = re.compile(r"-Rev\.\d+$", re.IGNORECASE)


def _strip_rev_suffix(siparis_no: str) -> str:
    return _REV_SUFFIX_RE.sub("", (siparis_no or "").strip())


def generate_next_siparis_no(
    session: Session,
    *,
    firma_id: int,
    belge_tipi: str = "PROFORMA",
    belge_tarihi: date | None = None,
    yil: int | None = None,
) -> str:
    """Firma kısaltması ve belge tarihine göre günlük sıralı belge numarası üretir.

    Format: ``{FIRMA_KISA_KOD}{YY}{MM}{DD}{SIRA_2_HANE}`` (örn. ``MLS26121301``, ``MLS26121315``).
    """
    _ = belge_tipi  # Belge numarası şirket kısaltması + tarih bazlıdır
    firma = session.get(Firmalar, firma_id)
    prefix = firma.resolved_kisa_kod if firma is not None else "FRM"

    if belge_tarihi is not None:
        target_date = belge_tarihi
    elif yil is not None:
        today = date.today()
        try:
            target_date = today.replace(year=yil)
        except ValueError:
            target_date = date(yil, 12, 31)
    else:
        target_date = date.today()

    stem = f"{prefix}{target_date.strftime('%y%m%d')}"

    existing = session.scalars(
        select(Siparisler.siparis_no).where(
            Siparisler.firma_id == firma_id,
            Siparisler.siparis_no.like(f"{stem}%"),
        )
    ).all()

    max_seq = 0
    for code in existing:
        base_code = _strip_rev_suffix(code or "")
        if not base_code.startswith(stem):
            continue
        tail = base_code[len(stem) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{stem}{max_seq + 1:02d}"


def _find_siparis_ids_by_fatura_no(
    session: Session,
    q: str,
    *,
    firma_id: int | None = None,
) -> set[int]:
    """Arama metniyle eşleşen satış faturalarının bağlı olduğu sipariş ID'lerini döndürür."""
    term = (q or "").strip()
    if not term:
        return set()
    fatura_tbl = Base.metadata.tables.get("faturalar")
    if fatura_tbl is None:
        return set()
    like_term = f"%{term}%"
    f_stmt = select(fatura_tbl.c.siparis_id, fatura_tbl.c.sevkiyat_id).where(
        fatura_tbl.c.fatura_no.ilike(like_term)
    )
    if firma_id is not None and "firma_id" in fatura_tbl.c:
        f_stmt = f_stmt.where(fatura_tbl.c.firma_id == int(firma_id))

    siparis_ids: set[int] = set()
    sevkiyat_ids: set[int] = set()
    for row in session.execute(f_stmt).all():
        if row.siparis_id:
            siparis_ids.add(int(row.siparis_id))
        if row.sevkiyat_id:
            sevkiyat_ids.add(int(row.sevkiyat_id))

    if sevkiyat_ids:
        sevkiyat_tbl = Base.metadata.tables.get("sevkiyatlar")
        if sevkiyat_tbl is not None:
            s_stmt = select(sevkiyat_tbl.c.siparis_id).where(
                sevkiyat_tbl.c.id.in_(sevkiyat_ids),
                sevkiyat_tbl.c.siparis_id.is_not(None),
            )
            if firma_id is not None and "firma_id" in sevkiyat_tbl.c:
                s_stmt = s_stmt.where(sevkiyat_tbl.c.firma_id == int(firma_id))
            for row in session.execute(s_stmt).all():
                if row.siparis_id:
                    siparis_ids.add(int(row.siparis_id))

    return siparis_ids


def list_siparisler(
    session: Session,
    *,
    firma_id: int | None,
    q: str = "",
    belge_tipi: str = "",
    durum: str = "",
    cari_id: int | None = None,
) -> list[Siparisler]:
    """Aktif firmaya ait sipariş ve proformaları filtreli olarak listeler."""
    stmt = (
        select(Siparisler)
        .options(
            selectinload(Siparisler.cari),
            selectinload(Siparisler.olusturan_kullanici),
            selectinload(Siparisler.kalemler).selectinload(SiparisKalemleri.tas_cinsi),
            selectinload(Siparisler.kalemler).selectinload(SiparisKalemleri.yuzey_islemi),
            selectinload(Siparisler.kalemler).selectinload(SiparisKalemleri.plakalar),
        )
        .join(Cariler, Siparisler.cari_id == Cariler.id)
    )
    if firma_id is not None:
        stmt = stmt.where(Siparisler.firma_id == firma_id)
    if belge_tipi:
        stmt = stmt.where(Siparisler.belge_tipi == belge_tipi)
    if durum:
        stmt = stmt.where(Siparisler.durum == durum)
    if cari_id:
        stmt = stmt.where(Siparisler.cari_id == cari_id)
    if q:
        q_clean = q.strip()
        like_term = f"%{q_clean}%"
        conds = [
            Siparisler.siparis_no.ilike(like_term),
            Cariler.unvan.ilike(like_term),
            Cariler.cari_kodu.ilike(like_term),
            Siparisler.yukleme_limani.ilike(like_term),
            Siparisler.varis_limani.ilike(like_term),
        ]
        matched_sip_ids = _find_siparis_ids_by_fatura_no(session, q_clean, firma_id=firma_id)
        if matched_sip_ids:
            conds.append(Siparisler.id.in_(matched_sip_ids))
        stmt = stmt.where(or_(*conds))
    return list(
        session.scalars(
            stmt.order_by(desc(Siparisler.siparis_tarihi), desc(Siparisler.id))
        ).all()
    )


def get_siparis_by_id(session: Session, siparis_id: int) -> Siparisler | None:
    """Tek bir sipariş/proformayı ilişkili kalem, firma ve müşteri bilgileriyle yükler."""
    return session.scalar(
        select(Siparisler)
        .options(
            selectinload(Siparisler.firma),
            selectinload(Siparisler.cari),
            selectinload(Siparisler.banka_hesabi),
            selectinload(Siparisler.olusturan_kullanici),
            selectinload(Siparisler.kalemler).selectinload(SiparisKalemleri.tas_cinsi),
            selectinload(Siparisler.kalemler).selectinload(SiparisKalemleri.yuzey_islemi),
            selectinload(Siparisler.kalemler).selectinload(SiparisKalemleri.plakalar),
        )
        .where(Siparisler.id == siparis_id)
    )


def get_siparis_kpi_summary(session: Session, *, firma_id: int | None) -> dict[str, Any]:
    """Liste üst şeridi ve Launchpad için firma bazlı açık sipariş / proforma KPI özetini hesaplar."""
    stmt = select(Siparisler)
    if firma_id is not None:
        stmt = stmt.where(Siparisler.firma_id == firma_id)
    all_orders = list(session.scalars(stmt).all())

    acik_sayisi = 0
    acik_tutar_by_pb: dict[str, Decimal] = {}
    acik_tl_toplam = Decimal("0.00")
    bekleyen_proforma = 0
    uretimde_sayisi = 0

    for s in all_orders:
        if s.durum in ACIK_SIPARIS_DURUMLARI:
            acik_sayisi += 1
            pb = s.para_birimi or "USD"
            tutar = Decimal(
                s.cari_borc_tutari if s.cari_borc_tutari is not None else (s.genel_toplam or Decimal("0.00"))
            )
            acik_tutar_by_pb[pb] = (acik_tutar_by_pb.get(pb, Decimal("0.00")) + tutar).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            acik_tl_toplam = (acik_tl_toplam + s.tl_karsiligi).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
        if s.belge_tipi == "PROFORMA" and s.durum in ACIK_SIPARIS_DURUMLARI:
            bekleyen_proforma += 1
        if s.durum == "ÜRETİMDE":
            uretimde_sayisi += 1

    return {
        "toplam_kayit": len(all_orders),
        "acik_siparis_sayisi": acik_sayisi,
        "acik_tutar_by_pb": acik_tutar_by_pb,
        "acik_tl_toplam": acik_tl_toplam,
        "bekleyen_proforma": bekleyen_proforma,
        "uretimde_sayisi": uretimde_sayisi,
    }


def count_open_siparisler_for_firma(session: Session, firma_id: int | None) -> int:
    stmt = select(func.count(Siparisler.id)).where(Siparisler.durum.in_(ACIK_SIPARIS_DURUMLARI))
    if firma_id is not None:
        stmt = stmt.where(Siparisler.firma_id == firma_id)
    return int(session.scalar(stmt) or 0)


def parse_kalemler_from_form(form: Any) -> list[dict[str, str]]:
    """HTML formundan çoklu sipariş kalemi satır listesini çıkarır."""
    if hasattr(form, "getlist"):
        kategoriler = form.getlist("item_kategori[]")
        tas_ids = form.getlist("item_tas_cinsi_id[]")
        yuzey_ids = form.getlist("item_yuzey_islemi_id[]")
        boylar = form.getlist("item_boy_cm[]")
        yukseklikler = form.getlist("item_yukseklik_cm[]")
        kalinliklar = form.getlist("item_kalinlik_genislik_cm[]")
        adetler = form.getlist("item_adet[]")
        kasa_adetleri = form.getlist("item_kasa_adedi[]")
        kasa_ici_adetler = form.getlist("item_kasa_ici_adet[]")
        birimler = form.getlist("item_birim[]")
        miktarlar = form.getlist("item_miktar[]")
        birim_agirliklar = form.getlist("item_birim_agirlik[]")
        fiyatlar = form.getlist("item_birim_fiyat[]")
        lot_ids = form.getlist("item_rezerve_lot_id[]")
        plaka_jsons = form.getlist("item_plaka_json[]")
    else:
        return []

    row_count = max(
        len(kategoriler),
        len(tas_ids),
        len(fiyatlar),
        len(miktarlar),
        len(plaka_jsons),
        0,
    )

    def _at(lst: list[str], idx: int, default: str = "") -> str:
        return lst[idx].strip() if idx < len(lst) and lst[idx] is not None else default

    rows: list[dict[str, str]] = []
    for i in range(row_count):
        row = {
            "kategori": _at(kategoriler, i, "PLAKA"),
            "tas_cinsi_id": _at(tas_ids, i),
            "yuzey_islemi_id": _at(yuzey_ids, i),
            "boy_cm": _at(boylar, i),
            "yukseklik_cm": _at(yukseklikler, i),
            "kalinlik_genislik_cm": _at(kalinliklar, i),
            "adet": _at(adetler, i),
            "kasa_adedi": _at(kasa_adetleri, i),
            "kasa_ici_adet": _at(kasa_ici_adetler, i),
            "birim": _at(birimler, i, "M2"),
            "miktar": _at(miktarlar, i),
            "birim_agirlik": _at(birim_agirliklar, i),
            "birim_fiyat": _at(fiyatlar, i),
            "rezerve_lot_id": _at(lot_ids, i),
            "plaka_json": _at(plaka_jsons, i),
        }
        # Tamamen boş kalmış satırı atla
        if any(
            row[k]
            for k in (
                "tas_cinsi_id",
                "boy_cm",
                "yukseklik_cm",
                "miktar",
                "birim_fiyat",
                "rezerve_lot_id",
                "plaka_json",
            )
        ):
            rows.append(row)
    return rows


def validate_and_save_siparis(
    session: Session,
    form: Mapping[str, Any],
    *,
    firma_id: int,
    user_id: int,
    items: list[dict[str, Any]],
    instance: Siparisler | None = None,
) -> tuple[Siparisler | None, list[str]]:
    """Proforma / Sipariş başlık ve kalemlerini doğrular, lot rezervasyonlarıyla tek transaction'da kaydeder."""
    errors: list[str] = []

    belge_tipi = tr_upper(str(form.get("belge_tipi", "PROFORMA")).strip())
    if belge_tipi not in BELGE_TIPLERI:
        errors.append("Geçersiz belge tipi (PROFORMA veya KESİN SİPARİŞ seçilmelidir).")

    durum = tr_upper(str(form.get("durum", "TASLAK")).strip())
    if durum not in SIPARIS_DURUMLARI:
        errors.append("Geçersiz sipariş durumu.")

    # Müşteri kontrolü (yalnızca aktif ve MÜŞTERİ rolü taşıyan cari)
    cari_id_raw = str(form.get("cari_id", "")).strip()
    cari: Cariler | None = None
    if not cari_id_raw.isdigit():
        errors.append("Müşteri seçimi zorunludur.")
    else:
        cari = session.get(Cariler, int(cari_id_raw))
        if cari is None or not cari.aktif or (cari.firma_id is not None and cari.firma_id != firma_id):
            cari = None
            errors.append("Seçilen müşteri bulunamadı veya pasif durumda.")
        elif not cari.has_role("MÜŞTERİ"):
            errors.append(
                f"'{cari.unvan}' carisinin MÜŞTERİ rolü bulunmadığı için sipariş oluşturulamaz."
            )

    # Tarihler
    siparis_tarihi = _parse_optional_date(str(form.get("siparis_tarihi", "")), "Sipariş Tarihi", errors)
    if siparis_tarihi is None and not errors:
        siparis_tarihi = date.today()
    tahmini_sevk_tarihi = _parse_optional_date(
        str(form.get("tahmini_sevk_tarihi", "")), "Tahmini Sevk Tarihi", errors
    )
    gecerlilik_tarihi = _parse_optional_date(
        str(form.get("gecerlilik_tarihi", "")), "Geçerlilik Tarihi", errors
    )

    # Para birimi ve TCMB Kuru (4 ondalık)
    para_birimi = code_upper(str(form.get("para_birimi", "USD")).strip())
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçersiz para birimi.")

    kur_raw = str(form.get("tcmb_kuru", "")).strip()
    tcmb_kuru: Decimal | None = None
    if para_birimi == "TRY":
        tcmb_kuru = Decimal("1.0000")
    elif not kur_raw:
        try:
            tcmb_kuru, _ = get_tcmb_rate_for_date(
                session, siparis_tarihi or date.today(), para_birimi
            )
        except KurBulunamadiError as exc:
            errors.append(str(exc))
    else:
        try:
            tcmb_kuru = parse_decimal(kur_raw, decimals=4)
            if tcmb_kuru <= Decimal("0.0000"):
                errors.append("TCMB kuru sıfırdan büyük olmalıdır.")
                tcmb_kuru = None
        except ValueError as exc:
            errors.append(f"TCMB Kuru: {exc}")
            tcmb_kuru = None

    # Ek masraf tutarı (boş ise 0,00)
    ek_masraf_raw = str(form.get("ek_masraf_tutari", "")).strip()
    try:
        ek_masraf_tutari = parse_decimal(ek_masraf_raw, decimals=2) if ek_masraf_raw else Decimal("0.00")
        if ek_masraf_tutari < Decimal("0.00"):
            errors.append("Ek masraf tutarı negatif olamaz.")
    except ValueError as exc:
        errors.append(f"Ek Masraf Tutarı: {exc}")
        ek_masraf_tutari = Decimal("0.00")

    # Satış Türü & KDV / Tevkifat doğrulaması (merkezi dinamik tanımlamalardan beslenir)
    satis_turu = code_upper(str(form.get("satis_turu", "IHRACAT")).strip()) or "IHRACAT"
    if satis_turu not in SATIS_TURU_KODLARI:
        errors.append("Geçersiz satış türü seçimi.")

    active_kdv_set = {
        Decimal(k.oran).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        for k in list_active_kdv_oranlari(session)
    } or set(KDV_ORANLARI)
    if instance is not None and instance.kdv_orani is not None:
        active_kdv_set.add(Decimal(instance.kdv_orani).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP))

    kdv_raw = str(form.get("kdv_orani", "")).strip()
    if satis_turu in ("IHRACAT", "KDV_MUAF"):
        kdv_orani = Decimal("0.00")
    else:
        try:
            kdv_orani = parse_decimal(kdv_raw, decimals=2) if kdv_raw else Decimal("0.00")
            if kdv_orani not in active_kdv_set:
                errors.append("Seçilen KDV oranı aktif KDV tanımları arasında bulunamadı.")
        except ValueError as exc:
            errors.append(f"KDV Oranı: {exc}")
            kdv_orani = Decimal("0.00")

    active_tev_set = {t.kesir_kodu for t in list_active_tevkifat_oranlari(session)} or set(
        TEVKIFAT_ORANLARI
    )
    if instance is not None and instance.tevkifat_orani:
        active_tev_set.add(instance.tevkifat_orani)

    tevkifat_raw = str(form.get("tevkifat_orani", "")).strip()
    tevkifat_orani: str | None = None
    if satis_turu == "TEVKIFATLI":
        if tevkifat_raw not in active_tev_set:
            errors.append(
                "Tevkifatlı KDV satış türünde geçerli ve aktif bir tevkifat oranı seçilmelidir."
            )
        else:
            tevkifat_orani = tevkifat_raw

    # Ticari & İhracat şartları (dinamik teslim / ödeme şekilleri + TR BÜYÜK HARF)
    active_teslim_set = {t.kod for t in list_active_teslim_sekilleri(session)} or set(
        TESLIM_SEKILLERI
    )
    if instance is not None and instance.teslim_sekli:
        active_teslim_set.add(instance.teslim_sekli)

    active_odeme_set = {o.ad for o in list_active_odeme_sekilleri(session)} or set(
        ODEME_SEKILLERI
    )
    if instance is not None and instance.odeme_sekli:
        active_odeme_set.add(instance.odeme_sekli)

    is_export_flow = satis_turu in ("IHRACAT", "IHRAC_KAYITLI")
    teslim_sekli = (
        code_upper(str(form.get("teslim_sekli", "")).strip()) or None if is_export_flow else None
    )
    if teslim_sekli and teslim_sekli not in active_teslim_set:
        errors.append("Seçilen teslim şekli aktif Incoterms tanımları arasında bulunamadı.")

    odeme_sekli = tr_upper_opt(str(form.get("odeme_sekli", "")))
    if odeme_sekli and odeme_sekli not in active_odeme_set:
        errors.append("Seçilen ödeme şekli aktif ödeme tanımları arasında bulunamadı.")

    yukleme_limani = (
        normalize_port_input(session, form.get("yukleme_limani")) if is_export_flow else None
    )
    varis_limani = (
        normalize_port_input(session, form.get("varis_limani")) if is_export_flow else None
    )
    gtip_kodu = normalize_gtip_input(form.get("gtip_kodu"))
    kasa_konteyner_notu = (
        tr_upper_opt(str(form.get("kasa_konteyner_notu", ""))) if is_export_flow else None
    )
    genel_notlar = tr_upper_opt(str(form.get("genel_notlar", "")))

    banka_hesap_id: int | None = None
    raw_banka_id = str(form.get("banka_hesap_id", "")).strip()
    if raw_banka_id:
        if raw_banka_id.isdigit():
            banka_obj = session.get(KasaBanka, int(raw_banka_id))
            if (
                banka_obj is None
                or banka_obj.hesap_tipi != "Banka"
                or (banka_obj.firma_id is not None and banka_obj.firma_id != firma_id)
            ):
                errors.append("Seçilen banka hesabı aktif firmada geçerli bir banka hesabı değil.")
            else:
                banka_hesap_id = banka_obj.id
        else:
            errors.append("Geçersiz banka hesabı seçimi.")

    # Kalem satırlarını doğrula ve hesapla
    if not items:
        errors.append("En az bir sipariş / proforma kalemi eklemelisiniz.")

    valid_tas_ids = set(session.scalars(select(TasCinsleri.id)).all())
    valid_yuzey_ids = set(session.scalars(select(YuzeyIslemleri.id)).all())

    prepared_kalemler: list[SiparisKalemleri] = []
    seen_lot_ids: set[int] = set()
    plaka_lot_ids_all: set[int] = set()
    lot_bundle_map: dict[int, str] = {}
    ara_toplam = Decimal("0.00")

    def _parse_plaka_selections(raw_row: dict[str, Any], row_idx: int) -> list[tuple[int, str]]:
        raw_list = raw_row.get("plakalar")
        if raw_list is None:
            raw_json = str(raw_row.get("plaka_json", "")).strip()
            if not raw_json:
                return []
            try:
                raw_list = json.loads(raw_json)
            except (ValueError, TypeError):
                errors.append(f"Satır {row_idx}: Plaka seçim verisi geçersiz.")
                return []
        if not isinstance(raw_list, list):
            return []
        parsed: list[tuple[int, str]] = []
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            lid_raw = str(entry.get("lot_id") or entry.get("stok_lot_id") or "").strip()
            if not lid_raw.isdigit():
                continue
            lid = int(lid_raw)
            bno = tr_upper(str(entry.get("bundle_no") or "1").strip()) or "1"
            parsed.append((lid, bno))
        return parsed

    for idx, row in enumerate(items, start=1):
        kat = tr_upper(str(row.get("kategori", "PLAKA")).strip())
        if kat not in SIPARIS_KATEGORILERI:
            errors.append(f"Satır {idx}: Geçersiz kategori ({kat}).")
            continue

        plaka_selections = _parse_plaka_selections(row, idx) if kat == "PLAKA" else []
        selected_plaka_map: dict[int, dict[str, Any]] = {}
        if plaka_selections:
            req_ids = {lid for lid, _ in plaka_selections}
            selected_plaka_map = get_lots_by_ids(session, req_ids)
            for lid, bno in plaka_selections:
                if lid in seen_lot_ids:
                    errors.append(f"Satır {idx}: Aynı tekil plaka bir siparişte birden fazla kez seçilemez.")
                    continue
                linfo = selected_plaka_map.get(lid)
                if linfo is None:
                    errors.append(f"Satır {idx}: Seçilen plaka (ID: {lid}) stokta bulunamadı.")
                    continue
                if linfo.get("firma_id") != firma_id:
                    errors.append(f"Satır {idx}: Plaka ({linfo['lot_no']}) aktif firmaya ait değil.")
                    continue
                if (linfo.get("kategori") or "").upper() != "PLAKA":
                    errors.append(f"Satır {idx}: '{linfo['lot_no']}' kaydı PLAKA kategorisinde değil.")
                    continue
                seen_lot_ids.add(lid)
                plaka_lot_ids_all.add(lid)
                lot_bundle_map[lid] = bno

        tas_raw = str(row.get("tas_cinsi_id", "")).strip()
        if not tas_raw and plaka_selections and selected_plaka_map:
            first_lot = selected_plaka_map.get(plaka_selections[0][0])
            if first_lot and first_lot.get("tas_cinsi_id"):
                tas_raw = str(first_lot["tas_cinsi_id"])
        if not tas_raw.isdigit() or int(tas_raw) not in valid_tas_ids:
            errors.append(f"Satır {idx}: Geçerli bir taş cinsi seçilmelidir.")
            continue
        tas_id = int(tas_raw)

        yuzey_raw = str(row.get("yuzey_islemi_id", "")).strip()
        if not yuzey_raw and plaka_selections and selected_plaka_map:
            first_lot = selected_plaka_map.get(plaka_selections[0][0])
            if first_lot and first_lot.get("yuzey_islemi_id"):
                yuzey_raw = str(first_lot["yuzey_islemi_id"])
        yuzey_id: int | None = None
        if kat == "BLOK":
            # BLOK kategorisinde yüzey işlemi uygulanmaz
            yuzey_id = None
        elif yuzey_raw:
            if not yuzey_raw.isdigit() or int(yuzey_raw) not in valid_yuzey_ids:
                errors.append(f"Satır {idx}: Geçersiz yüzey işlemi seçimi.")
                continue
            yuzey_id = int(yuzey_raw)

        birim = code_upper(str(row.get("birim", "M2")).strip())
        if kat == "PLAKA":
            birim = "M2"
        elif kat == "EBATLI":
            if birim not in EBATLI_BIRIMLERI:
                errors.append(
                    f"Satır {idx}: EBATLI kategorisinde birim yalnızca M2 veya ADET olabilir."
                )
                continue
        elif kat == "BLOK":
            if birim not in BLOK_BIRIMLERI:
                errors.append(
                    f"Satır {idx}: BLOK kategorisinde birim yalnızca M3 veya TON olabilir."
                )
                continue
        elif birim not in SIPARIS_BIRIMLERI:
            errors.append(f"Satır {idx}: Geçersiz birim ({birim}).")
            continue

        def _opt_dim(field: str, label: str, _row: dict[str, Any] = row, _idx: int = idx) -> Decimal | None:
            raw_v = str(_row.get(field, "")).strip()
            if not raw_v:
                return None
            try:
                val = parse_decimal(raw_v, decimals=2)
                if val < Decimal("0.00"):
                    errors.append(f"Satır {_idx}: {label} negatif olamaz.")
                    return None
                return val if val > Decimal("0.00") else None
            except ValueError as exc:
                errors.append(f"Satır {_idx}: {label} ({exc}).")
                return None

        boy_cm = _opt_dim("boy_cm", "Boy (cm)")
        yukseklik_cm = _opt_dim("yukseklik_cm", "Yükseklik (cm)")
        kal_gen_cm = _opt_dim("kalinlik_genislik_cm", "Kalınlık/Genişlik (cm)")

        adet = 0 if kat == "BLOK" else _parse_int(str(row.get("adet", "")), default=0)
        kasa_adedi = 0 if kat == "BLOK" else _parse_int(str(row.get("kasa_adedi", "")), default=0)
        kasa_ici_adet = (
            0 if kat == "BLOK" else _parse_int(str(row.get("kasa_ici_adet", "")), default=0)
        )
        if adet < 0 or kasa_adedi < 0 or kasa_ici_adet < 0:
            errors.append(f"Satır {idx}: Adet / kasa sayıları negatif olamaz.")
            continue

        manual_miktar: Decimal | None = None
        miktar_raw = str(row.get("miktar", "")).strip()
        if miktar_raw:
            try:
                manual_miktar = parse_decimal(miktar_raw, decimals=3)
                if manual_miktar < Decimal("0.000"):
                    errors.append(f"Satır {idx}: Miktar negatif olamaz.")
                    continue
            except ValueError as exc:
                errors.append(f"Satır {idx}: Miktar ({exc}).")
                continue

        if plaka_selections and selected_plaka_map:
            # Çoklu tekil plaka seçiminden toplam PCS ve m² kesin Decimal hesaplanır
            adet = len(plaka_selections)
            miktar = sum(
                (
                    Decimal(selected_plaka_map[lid].get("mevcut_miktar") or Decimal("0.000"))
                    for lid, _ in plaka_selections
                    if lid in selected_plaka_map
                ),
                Decimal("0.000"),
            ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            first_lot = selected_plaka_map.get(plaka_selections[0][0])
            if first_lot and kal_gen_cm is None and first_lot.get("kalinlik_cm"):
                kal_gen_cm = Decimal(first_lot["kalinlik_cm"])
        else:
            miktar = SiparisKalemleri.calculate_miktar(
                kat,
                birim=birim,
                boy_cm=boy_cm,
                yukseklik_cm=yukseklik_cm,
                kalinlik_genislik_cm=kal_gen_cm,
                adet=adet,
                kasa_adedi=kasa_adedi,
                kasa_ici_adet=kasa_ici_adet,
                manual_miktar=manual_miktar,
            )
        if miktar <= Decimal("0.000"):
            errors.append(
                f"Satır {idx}: Ölçü/adet veya miktar sıfırdan büyük olmalıdır."
            )
            continue

        birim_agirlik_raw = str(row.get("birim_agirlik", "")).strip()
        birim_agirlik_val: Decimal | None = None
        if birim_agirlik_raw:
            try:
                birim_agirlik_val = parse_decimal(birim_agirlik_raw, decimals=3)
                if birim_agirlik_val <= Decimal("0.000"):
                    errors.append(f"Satır {idx}: Birim Ağırlık (kg) sıfırdan büyük olmalıdır.")
                    continue
            except ValueError as exc:
                errors.append(f"Satır {idx}: Birim Ağırlık (kg) ({exc}).")
                continue
        elif kat == "BLOK" and birim == "TON":
            # BLOK + TON seçiliyse 1 ton = 1000 kg varsayılan birim ağırlık atanır
            birim_agirlik_val = Decimal("1000.000")

        fiyat_raw = str(row.get("birim_fiyat", "")).strip()
        try:
            birim_fiyat = parse_decimal(fiyat_raw, decimals=2) if fiyat_raw else Decimal("0.00")
            if birim_fiyat < Decimal("0.00"):
                errors.append(f"Satır {idx}: Birim fiyat negatif olamaz.")
                continue
        except ValueError as exc:
            errors.append(f"Satır {idx}: Birim Fiyat ({exc}).")
            continue

        lot_raw = str(row.get("rezerve_lot_id", "")).strip()
        rezerve_lot_id: int | None = None
        if lot_raw and not plaka_selections:
            if not lot_raw.isdigit():
                errors.append(f"Satır {idx}: Geçersiz stok lot seçimi.")
                continue
            rezerve_lot_id = int(lot_raw)
            if rezerve_lot_id in seen_lot_ids:
                errors.append(f"Satır {idx}: Aynı stok lotu bir siparişte birden fazla kaleme bağlanamaz.")
                continue
            seen_lot_ids.add(rezerve_lot_id)

        satir_toplam = SiparisKalemleri.calculate_satir_toplam(miktar, birim_fiyat)
        ara_toplam = (ara_toplam + satir_toplam).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        kalem_obj = SiparisKalemleri(
            sira_no=len(prepared_kalemler) + 1,
            kategori=kat,
            tas_cinsi_id=tas_id,
            yuzey_islemi_id=yuzey_id,
            boy_cm=boy_cm,
            yukseklik_cm=yukseklik_cm,
            kalinlik_genislik_cm=kal_gen_cm,
            adet=adet,
            kasa_adedi=kasa_adedi,
            kasa_ici_adet=kasa_ici_adet,
            miktar=miktar.quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
            birim=birim,
            birim_agirlik=birim_agirlik_val,
            birim_fiyat=birim_fiyat.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            satir_toplam=satir_toplam,
            rezerve_lot_id=rezerve_lot_id,
        )
        for lid, bno in plaka_selections:
            kalem_obj.plakalar.append(
                SiparisKalemPlakalari(stok_lot_id=lid, bundle_no=bno)
            )
        prepared_kalemler.append(kalem_obj)

    if errors:
        return None, errors

    # Bağlı stok lotlarının firma ve kategori uyumu doğrulanmalı
    if seen_lot_ids:
        selected_lots_map = get_lots_by_ids(session, seen_lot_ids)
        for kalem in prepared_kalemler:
            if kalem.rezerve_lot_id:
                lot_info = selected_lots_map.get(kalem.rezerve_lot_id)
                if lot_info is None:
                    errors.append(
                        f"Satır {kalem.sira_no}: Seçilen stok lotu (ID: {kalem.rezerve_lot_id}) stokta bulunamadı."
                    )
                    continue
                if lot_info.get("firma_id") != firma_id:
                    errors.append(
                        f"Satır {kalem.sira_no}: Seçilen stok lotu ({lot_info['lot_no']}) aktif firmaya ait değil."
                    )
                    continue
                lot_kat = (lot_info.get("kategori") or "").upper()
                if lot_kat and lot_kat != kalem.kategori:
                    errors.append(
                        f"Satır {kalem.sira_no}: Seçilen stok lotu ({lot_info['lot_no']}) "
                        f"'{lot_kat}' kategorisinde; '{kalem.kategori}' kalemine bağlanamaz."
                    )
        if errors:
            return None, errors

    tax = Siparisler.calculate_tax_breakdown(
        ara_toplam=ara_toplam,
        ek_masraf_tutari=ek_masraf_tutari,
        satis_turu=satis_turu,
        kdv_orani=kdv_orani,
        tevkifat_orani=tevkifat_orani,
    )
    sip_date = siparis_tarihi or date.today()

    # Belge numarası: yeni kayıtta şirket kısaltması + tarih bazlı (MLS26121301); düzenlemede korunur
    if instance is None:
        siparis_no_raw = code_upper(str(form.get("siparis_no", "")).strip())
        siparis_no = siparis_no_raw or generate_next_siparis_no(
            session, firma_id=firma_id, belge_tipi=belge_tipi, belge_tarihi=sip_date
        )
        prev_linked_lots: set[int] = set()
        record = Siparisler(
            firma_id=firma_id,
            olusturan_kullanici_id=user_id,
            siparis_no=siparis_no,
        )
        session.add(record)
    else:
        locked_record = lock_for_update(session, Siparisler, instance.id)
        if locked_record is None:
            session.rollback()
            return None, ["Sipariş/proforma kaydı bulunamadı."]
        if locked_record.durum in ("REVİZE EDİLDİ", "İPTAL"):
            session.rollback()
            return None, [f"'{locked_record.durum}' durumundaki bir belge düzenlenemez."]
        record = locked_record
        prev_linked_lots = {k.rezerve_lot_id for k in record.kalemler if k.rezerve_lot_id}
        for k in record.kalemler:
            for p in k.plakalar:
                prev_linked_lots.add(p.stok_lot_id)

    record.belge_tipi = belge_tipi
    record.durum = durum
    record.cari_id = cari.id  # type: ignore[union-attr]
    record.siparis_tarihi = sip_date
    record.tahmini_sevk_tarihi = tahmini_sevk_tarihi
    record.gecerlilik_tarihi = gecerlilik_tarihi
    record.para_birimi = para_birimi
    record.tcmb_kuru = tcmb_kuru.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    record.teslim_sekli = teslim_sekli
    record.odeme_sekli = odeme_sekli
    record.yukleme_limani = yukleme_limani
    record.varis_limani = varis_limani
    record.gtip_kodu = gtip_kodu
    record.kasa_konteyner_notu = kasa_konteyner_notu
    record.genel_notlar = genel_notlar
    record.banka_hesap_id = banka_hesap_id
    record.satis_turu = str(tax["satis_turu"])
    record.kdv_orani = Decimal(tax["kdv_orani"])  # type: ignore[arg-type]
    record.tevkifat_orani = tax["tevkifat_orani"]  # type: ignore[assignment]
    record.ara_toplam = ara_toplam
    record.ek_masraf_tutari = ek_masraf_tutari
    record.kdv_matrahi = Decimal(tax["kdv_matrahi"])  # type: ignore[arg-type]
    record.hesaplanan_kdv = Decimal(tax["hesaplanan_kdv"])  # type: ignore[arg-type]
    record.tevkif_edilen_kdv = Decimal(tax["tevkif_edilen_kdv"])  # type: ignore[arg-type]
    record.cariye_yansiyan_kdv = Decimal(tax["cariye_yansiyan_kdv"])  # type: ignore[arg-type]
    brut_genel = Decimal(tax["genel_toplam"])  # type: ignore[arg-type]
    brut_cari_borc = Decimal(tax["cari_borc_tutari"])  # type: ignore[arg-type]
    record.genel_toplam = brut_genel
    record.cari_borc_tutari = brut_cari_borc
    record.reklamasyon_indirim_tutari = Decimal("0.00")
    record.validate_monetary_fields()

    # Kalemleri yenile
    record.kalemler.clear()
    session.flush()
    for kalem in prepared_kalemler:
        record.kalemler.append(kalem)
    session.flush()

    # Paket 5: Reklamasyon kredisi mahsubu (varsa)
    try:
        mahsup_selections = parse_mahsup_selections_from_form(form)
    except ValueError as exc:
        session.rollback()
        return None, [f"Reklamasyon Mahsubu: {exc}"]

    if durum == "İPTAL":
        release_target_reklamasyon_mahsuplari(
            session,
            hedef_tip="PROFORMA",
            hedef_id=record.id,
        )
        applied_discount = Decimal("0.00")
    else:
        applied_discount, mahsup_errors = sync_target_reklamasyon_mahsuplari(
            session,
            firma_id=firma_id,
            hedef_tip="PROFORMA",
            hedef_id=record.id,
            hedef_no=record.siparis_no,
            cari_id=record.cari_id,
            para_birimi=record.para_birimi,
            tarih=record.siparis_tarihi,
            selections=mahsup_selections,
            max_applicable_total=brut_cari_borc,
            user_id=user_id,
        )
        if mahsup_errors:
            session.rollback()
            return None, mahsup_errors

    record.reklamasyon_indirim_tutari = applied_discount
    if applied_discount > Decimal("0.00"):
        record.genel_toplam = max(
            Decimal("0.00"),
            (brut_genel - applied_discount).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        )
        record.cari_borc_tutari = max(
            Decimal("0.00"),
            (brut_cari_borc - applied_discount).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        )

    # Stok lot rezervasyon senkronizasyonu (tek atomik transaction içinde!)
    new_single_lots = {k.rezerve_lot_id for k in prepared_kalemler if k.rezerve_lot_id}
    new_all_lots = new_single_lots | plaka_lot_ids_all

    if durum in RESERVATION_ACTIVE_DURUMLAR:
        to_reserve = new_all_lots
        to_release = prev_linked_lots - new_all_lots
    elif durum == "İPTAL":
        to_reserve = set()
        to_release = prev_linked_lots | new_all_lots
    elif durum == "TASLAK":
        # Çoklu tekil plaka seçimi yapılan proformada seçili plakalar çifte rezervasyonu önlemek için
        # anında Rezerve edilir; tekli lot bağı (BLOK/EBATLI) onayda rezerve edilir.
        to_reserve = plaka_lot_ids_all
        to_release = (prev_linked_lots | new_single_lots) - plaka_lot_ids_all
    else:  # SEVK EDİLDİ
        to_reserve = set()
        to_release = prev_linked_lots - new_all_lots

    lot_errors = sync_lot_reservations(
        session,
        firma_id=firma_id,
        lot_ids_to_reserve=to_reserve,
        lot_ids_to_release=to_release,
        currently_linked_lot_ids=prev_linked_lots,
        lot_bundle_map=lot_bundle_map,
    )
    is_new_siparis = instance is None
    if lot_errors:
        session.rollback()
        return None, lot_errors

    log_audit(
        session,
        modul="SIPARIS",
        islem_turu="OLUSTURMA" if is_new_siparis else "GUNCELLEME",
        belge_kodu=record.siparis_no,
        gerekce=f"{record.belge_tipi} kaydedildi ({record.durum})",
        sonraki={
            "siparis_no": record.siparis_no,
            "belge_tipi": record.belge_tipi,
            "durum": record.durum,
            "genel_toplam": record.genel_toplam,
            "para_birimi": record.para_birimi,
        },
        firma_id=firma_id,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{record.siparis_no}' belge numarası bu firmada zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Sipariş kaydedilirken beklenmeyen bir veritabanı hatası oluştu."]
    return record, []


def convert_proforma_to_order(
    session: Session,
    siparis: Siparisler,
) -> tuple[bool, list[str]]:
    """Bir Proformayı tek tıkla Kesin Siparişe (ONAYLANDI) dönüştürür, belge numarasını korur ve lotları rezerve eder."""
    locked_siparis = lock_for_update(session, Siparisler, siparis.id)
    if locked_siparis is None:
        return False, ["Sipariş/proforma kaydı bulunamadı."]
    siparis = locked_siparis

    if siparis.belge_tipi != "PROFORMA":
        return False, ["Bu kayıt zaten Kesin Sipariş durumundadır."]
    if siparis.durum in ("İPTAL", "REVİZE EDİLDİ"):
        return False, [f"'{siparis.durum}' durumundaki bir proforma kesin siparişe dönüştürülemez."]

    linked_lots = {k.rezerve_lot_id for k in siparis.kalemler if k.rezerve_lot_id}
    lot_bundle_map: dict[int, str] = {}
    for k in siparis.kalemler:
        for p in k.plakalar:
            linked_lots.add(p.stok_lot_id)
            lot_bundle_map[p.stok_lot_id] = p.bundle_no
    lot_errors = sync_lot_reservations(
        session,
        firma_id=siparis.firma_id,
        lot_ids_to_reserve=linked_lots,
        lot_ids_to_release=set(),
        currently_linked_lot_ids=linked_lots,
        lot_bundle_map=lot_bundle_map,
    )
    if lot_errors:
        session.rollback()
        return False, lot_errors

    prev_belge_tipi = siparis.belge_tipi
    prev_durum = siparis.durum
    siparis.belge_tipi = "KESİN SİPARİŞ"
    siparis.durum = "ONAYLANDI"

    log_audit(
        session,
        modul="SIPARIS",
        islem_turu="GUNCELLEME",
        belge_kodu=siparis.siparis_no,
        gerekce="Proforma kesin siparişe dönüştürüldü",
        onceki={"belge_tipi": prev_belge_tipi, "durum": prev_durum},
        sonraki={"belge_tipi": siparis.belge_tipi, "durum": siparis.durum},
        firma_id=siparis.firma_id,
    )

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Proforma kesin siparişe dönüştürülemedi."]
    return True, []


def list_siparis_revisions(session: Session, siparis: Siparisler) -> list[Siparisler]:
    """Bir belgenin tüm revizyon zincirini (kök + -Rev.1, -Rev.2 ...) revizyon sırasına göre döndürür."""
    root_id = siparis.ana_siparis_id or siparis.id
    return list(
        session.scalars(
            select(Siparisler)
            .where(
                Siparisler.firma_id == siparis.firma_id,
                or_(Siparisler.id == root_id, Siparisler.ana_siparis_id == root_id),
            )
            .order_by(Siparisler.revizyon_no.asc(), Siparisler.id.asc())
        ).all()
    )


def _find_active_shipment_or_invoice_for_siparis(
    session: Session,
    siparis_id: int,
) -> tuple[str | None, str | None]:
    """Siparişe bağlı iptal edilmemiş sevkiyat veya fatura belgesinin numarasını döndürür."""
    active_svk: str | None = None
    active_ftr: str | None = None
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    if svk_tbl is not None and "siparis_id" in svk_tbl.c:
        active_svk = session.scalar(
            select(svk_tbl.c.sevkiyat_no)
            .where(svk_tbl.c.siparis_id == siparis_id, svk_tbl.c.durum != "İPTAL")
            .limit(1)
        )
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is not None and "siparis_id" in ftr_tbl.c:
        active_ftr = session.scalar(
            select(ftr_tbl.c.fatura_no)
            .where(ftr_tbl.c.siparis_id == siparis_id, ftr_tbl.c.durum != "IPTAL")
            .limit(1)
        )
    return (str(active_svk) if active_svk else None), (str(active_ftr) if active_ftr else None)


def create_siparis_revision(
    session: Session,
    siparis: Siparisler,
    *,
    gerekce: str,
    user_id: int,
) -> tuple[Siparisler | None, list[str]]:
    """Mevcut belgeyi `REVİZE EDİLDİ` durumuna çekip `-Rev.N` yeni taslak revizyon açar ve rezervasyonları devreder."""
    clean_reason = tr_upper((gerekce or "").strip())
    if not clean_reason:
        return None, ["Revizyon oluşturmak için revizyon nedeni girilmesi zorunludur."]

    root_hint_id = siparis.ana_siparis_id or siparis.id
    lock_ids = sorted({int(siparis.id), int(root_hint_id)})
    locked_map = {lid: lock_for_update(session, Siparisler, lid) for lid in lock_ids}
    locked_siparis = locked_map.get(int(siparis.id))
    if locked_siparis is None:
        session.rollback()
        return None, ["Sipariş/proforma kaydı bulunamadı."]
    siparis = locked_siparis

    if siparis.durum in ("İPTAL", "REVİZE EDİLDİ", "SEVK EDİLDİ", "KISMİ SEVK", "TAMAMLANDI"):
        session.rollback()
        return None, [f"'{siparis.durum}' durumundaki belge için yeni revizyon oluşturulamaz."]

    active_svk, active_ftr = _find_active_shipment_or_invoice_for_siparis(session, siparis.id)
    if active_svk:
        session.rollback()
        return None, [
            f"Bu siparişe bağlı aktif sevkiyat ('{active_svk}') bulunduğu için revizyon oluşturulamaz."
        ]
    if active_ftr:
        session.rollback()
        return None, [
            f"Bu siparişe bağlı aktif fatura ('{active_ftr}') bulunduğu için revizyon oluşturulamaz."
        ]

    root_id = siparis.ana_siparis_id or siparis.id
    root_record = locked_map.get(int(root_id)) or session.get(Siparisler, root_id) or siparis
    root_no = _strip_rev_suffix(root_record.siparis_no)

    max_rev = session.scalar(
        select(func.max(Siparisler.revizyon_no)).where(
            Siparisler.firma_id == siparis.firma_id,
            or_(Siparisler.id == root_id, Siparisler.ana_siparis_id == root_id),
        )
    )
    next_rev = int(max_rev or 0) + 1
    new_no = f"{root_no}-Rev.{next_rev}"

    # Önceki versiyonu REVİZE EDİLDİ durumuna çek
    old_durum = siparis.durum
    today_str = format_tr_date(date.today())
    siparis.durum = "REVİZE EDİLDİ"
    siparis.durum_aciklamasi = f"{today_str} — {new_no} REVİZYONU AÇILDI: {clean_reason}"

    new_record = Siparisler(
        firma_id=siparis.firma_id,
        olusturan_kullanici_id=user_id,
        siparis_no=new_no,
        belge_tipi=siparis.belge_tipi,
        durum="TASLAK",
        revizyon_no=next_rev,
        ana_siparis_id=root_id,
        durum_aciklamasi=f"{today_str} — REVİZYON NEDENİ: {clean_reason}",
        cari_id=siparis.cari_id,
        siparis_tarihi=siparis.siparis_tarihi,
        tahmini_sevk_tarihi=siparis.tahmini_sevk_tarihi,
        gecerlilik_tarihi=siparis.gecerlilik_tarihi,
        para_birimi=siparis.para_birimi,
        tcmb_kuru=siparis.tcmb_kuru,
        teslim_sekli=siparis.teslim_sekli,
        odeme_sekli=siparis.odeme_sekli,
        yukleme_limani=siparis.yukleme_limani,
        varis_limani=siparis.varis_limani,
        gtip_kodu=siparis.gtip_kodu,
        kasa_konteyner_notu=siparis.kasa_konteyner_notu,
        genel_notlar=siparis.genel_notlar,
        banka_hesap_id=siparis.banka_hesap_id,
        satis_turu=siparis.satis_turu,
        kdv_orani=siparis.kdv_orani,
        tevkifat_orani=siparis.tevkifat_orani,
        ara_toplam=siparis.ara_toplam,
        ek_masraf_tutari=siparis.ek_masraf_tutari,
        kdv_matrahi=siparis.kdv_matrahi,
        hesaplanan_kdv=siparis.hesaplanan_kdv,
        tevkif_edilen_kdv=siparis.tevkif_edilen_kdv,
        cariye_yansiyan_kdv=siparis.cariye_yansiyan_kdv,
        genel_toplam=siparis.genel_toplam,
        cari_borc_tutari=siparis.cari_borc_tutari,
        reklamasyon_indirim_tutari=siparis.reklamasyon_indirim_tutari,
    )
    session.add(new_record)
    session.flush()

    # Kanonik kilit sırası: Siparisler -> Reklamasyonlar -> stok_lotlari
    # Eski siparişe bağlı reklamasyon mahsuplarını krediyi boşa çıkarmadan yeni revizyona devret.
    existing_mahsuplar = list_mahsuplar_for_target(
        session,
        hedef_tip="PROFORMA",
        hedef_id=siparis.id,
    )
    if existing_mahsuplar:
        for cn_id in sorted({int(m.reklamasyon_id) for m in existing_mahsuplar}):
            lock_for_update(session, Reklamasyonlar, cn_id)
        for m in existing_mahsuplar:
            m.hedef_id = new_record.id
            m.hedef_no = new_record.siparis_no
        siparis.reklamasyon_indirim_tutari = Decimal("0.00")
        session.flush()

    all_linked: set[int] = set()
    plaka_linked: set[int] = set()
    lot_bundle_map: dict[int, str] = {}

    for k in siparis.kalemler:
        cloned_kalem = SiparisKalemleri(
            sira_no=k.sira_no,
            kategori=k.kategori,
            tas_cinsi_id=k.tas_cinsi_id,
            yuzey_islemi_id=k.yuzey_islemi_id,
            boy_cm=k.boy_cm,
            yukseklik_cm=k.yukseklik_cm,
            kalinlik_genislik_cm=k.kalinlik_genislik_cm,
            adet=k.adet,
            kasa_adedi=k.kasa_adedi,
            kasa_ici_adet=k.kasa_ici_adet,
            miktar=k.miktar,
            birim=k.birim,
            birim_agirlik=k.birim_agirlik,
            birim_fiyat=k.birim_fiyat,
            satir_toplam=k.satir_toplam,
            rezerve_lot_id=k.rezerve_lot_id,
        )
        if k.rezerve_lot_id:
            all_linked.add(k.rezerve_lot_id)
        for p in k.plakalar:
            cloned_kalem.plakalar.append(
                SiparisKalemPlakalari(stok_lot_id=p.stok_lot_id, bundle_no=p.bundle_no)
            )
            all_linked.add(p.stok_lot_id)
            plaka_linked.add(p.stok_lot_id)
            lot_bundle_map[p.stok_lot_id] = p.bundle_no
        new_record.kalemler.append(cloned_kalem)

    # Plaka ve aktif rezervasyonları boşa çıkarmadan yeni revizyona devret
    to_keep_reserved = all_linked if old_durum in RESERVATION_ACTIVE_DURUMLAR else plaka_linked
    if to_keep_reserved:
        lot_errors = sync_lot_reservations(
            session,
            firma_id=siparis.firma_id,
            lot_ids_to_reserve=to_keep_reserved,
            lot_ids_to_release=set(),
            currently_linked_lot_ids=all_linked,
            lot_bundle_map=lot_bundle_map,
        )
        if lot_errors:
            session.rollback()
            return None, lot_errors

    log_audit(
        session,
        modul="SIPARIS",
        islem_turu="REVIZYON",
        belge_kodu=new_no,
        gerekce=f"{siparis.siparis_no} belgesinden yeni revizyon oluşturuldu",
        onceki={"siparis_no": siparis.siparis_no, "revizyon_no": siparis.revizyon_no},
        sonraki={"siparis_no": new_no, "revizyon_no": new_record.revizyon_no},
        firma_id=siparis.firma_id,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{new_no}' revizyon numarası zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Revizyon oluşturulurken veritabanı hatası oluştu."]
    return new_record, []


def cancel_siparis_with_reason(
    session: Session,
    siparis: Siparisler,
    *,
    gerekce: str,
) -> tuple[bool, list[str]]:
    """Belgeyi gerekçesi ve tarihiyle birlikte `İPTAL` durumuna alır ve tüm stok/plaka rezervasyonlarını boşa çıkarır."""
    clean_reason = tr_upper((gerekce or "").strip())
    if not clean_reason:
        return False, ["İptal işlemi için iptal nedeni girilmesi zorunludur."]

    locked_siparis = lock_for_update(session, Siparisler, siparis.id)
    if locked_siparis is None:
        return False, ["Sipariş/proforma kaydı bulunamadı."]
    siparis = locked_siparis

    if siparis.durum == "İPTAL":
        return False, ["Bu belge zaten İPTAL durumundadır."]
    if siparis.durum in ("SEVK EDİLDİ", "KISMİ SEVK", "TAMAMLANDI"):
        session.rollback()
        return False, [f"'{siparis.durum}' durumundaki bir sipariş doğrudan iptal edilemez."]
    if siparis.durum == "REVİZE EDİLDİ":
        return False, ["Revize edilmiş (eski versiyon) bir belge iptal edilemez; güncel revizyonu kullanın."]

    active_svk, active_ftr = _find_active_shipment_or_invoice_for_siparis(session, siparis.id)
    if active_svk:
        session.rollback()
        return False, [
            f"Bu siparişe bağlı aktif sevkiyat ('{active_svk}') bulunduğu için iptal edilemez."
        ]
    if active_ftr:
        session.rollback()
        return False, [
            f"Bu siparişe bağlı aktif fatura ('{active_ftr}') bulunduğu için iptal edilemez."
        ]

    from core.inventory import find_ortaklik_link_for_source

    linked_ort = find_ortaklik_link_for_source(session, ("SIPARIS", "PROFORMA"), siparis.id)
    if linked_ort:
        return False, [
            f"Bu belge '{linked_ort}' iş ortaklığına bağlı olduğu için iptal edilemez / silinemez; "
            f"önce ortaklıktan bağını kaldırınız."
        ]

    prev_durum = siparis.durum
    # Kanonik kilit sırası: Siparisler -> Reklamasyonlar -> stok_lotlari
    release_target_reklamasyon_mahsuplari(
        session,
        hedef_tip="PROFORMA",
        hedef_id=siparis.id,
    )
    siparis.reklamasyon_indirim_tutari = Decimal("0.00")

    linked_lots = {k.rezerve_lot_id for k in siparis.kalemler if k.rezerve_lot_id}
    for k in siparis.kalemler:
        for p in k.plakalar:
            linked_lots.add(p.stok_lot_id)

    lot_errors = sync_lot_reservations(
        session,
        firma_id=siparis.firma_id,
        lot_ids_to_reserve=set(),
        lot_ids_to_release=linked_lots,
        currently_linked_lot_ids=linked_lots,
    )
    if lot_errors:
        session.rollback()
        return False, lot_errors

    siparis.durum = "İPTAL"
    siparis.durum_aciklamasi = f"{format_tr_date(date.today())} — {clean_reason}"
    log_audit(
        session,
        modul="SIPARIS",
        islem_turu="IPTAL",
        belge_kodu=siparis.siparis_no,
        gerekce=clean_reason,
        onceki={"durum": prev_durum},
        sonraki={"durum": "İPTAL"},
        firma_id=siparis.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Belge iptal edilirken veritabanı hatası oluştu."]
    return True, []


def update_siparis_durum(
    session: Session,
    siparis: Siparisler,
    yeni_durum: str,
) -> tuple[bool, list[str]]:
    """Sipariş durumunu günceller ve bağlı stok lotlarının rezervasyon/serbest bırakma geçişini yürütür."""
    hedef = tr_upper((yeni_durum or "").strip())
    if hedef not in SIPARIS_DURUMLARI:
        return False, [f"Geçersiz sipariş durumu: '{yeni_durum}'."]

    locked_siparis = lock_for_update(session, Siparisler, siparis.id)
    if locked_siparis is None:
        return False, ["Sipariş/proforma kaydı bulunamadı."]
    siparis = locked_siparis

    prev_durum = siparis.durum
    if prev_durum == "REVİZE EDİLDİ" and hedef != "REVİZE EDİLDİ":
        return False, [
            "Revize edilmiş (eski versiyon) bir belgenin durumu değiştirilemez; güncel revizyonu kullanın."
        ]
    if prev_durum == "İPTAL" and hedef != "İPTAL":
        return False, ["İptal edilmiş bir belgenin durumu değiştirilemez."]

    if hedef == "İPTAL":
        if prev_durum == "İPTAL":
            return False, ["Bu belge zaten İPTAL durumundadır."]
        if prev_durum in ("SEVK EDİLDİ", "KISMİ SEVK", "TAMAMLANDI"):
            session.rollback()
            return False, [f"'{prev_durum}' durumundaki bir sipariş doğrudan iptal edilemez."]

        active_svk, active_ftr = _find_active_shipment_or_invoice_for_siparis(session, siparis.id)
        if active_svk:
            session.rollback()
            return False, [
                f"Bu siparişe bağlı aktif sevkiyat ('{active_svk}') bulunduğu için iptal edilemez."
            ]
        if active_ftr:
            session.rollback()
            return False, [
                f"Bu siparişe bağlı aktif fatura ('{active_ftr}') bulunduğu için iptal edilemez."
            ]

        from core.inventory import find_ortaklik_link_for_source

        linked_ort = find_ortaklik_link_for_source(session, ("SIPARIS", "PROFORMA"), siparis.id)
        if linked_ort:
            return False, [
                f"Bu belge '{linked_ort}' iş ortaklığına bağlı olduğu için iptal edilemez / silinemez; "
                f"önce ortaklıktan bağını kaldırınız."
            ]

    linked_lots = {k.rezerve_lot_id for k in siparis.kalemler if k.rezerve_lot_id}
    lot_bundle_map: dict[int, str] = {}
    for k in siparis.kalemler:
        for p in k.plakalar:
            linked_lots.add(p.stok_lot_id)
            lot_bundle_map[p.stok_lot_id] = p.bundle_no
    if hedef in RESERVATION_ACTIVE_DURUMLAR:
        to_reserve = linked_lots
        to_release: set[int] = set()
    elif hedef in ("İPTAL", "TASLAK"):
        to_reserve = set()
        to_release = linked_lots
    else:
        to_reserve = set()
        to_release = set()

    # Kanonik kilit sırası: Siparisler -> Reklamasyonlar -> stok_lotlari
    if hedef == "İPTAL":
        release_target_reklamasyon_mahsuplari(
            session,
            hedef_tip="PROFORMA",
            hedef_id=siparis.id,
        )
        siparis.reklamasyon_indirim_tutari = Decimal("0.00")

    lot_errors = sync_lot_reservations(
        session,
        firma_id=siparis.firma_id,
        lot_ids_to_reserve=to_reserve,
        lot_ids_to_release=to_release,
        currently_linked_lot_ids=linked_lots,
        lot_bundle_map=lot_bundle_map,
    )
    if lot_errors:
        session.rollback()
        return False, lot_errors

    siparis.durum = hedef
    if hedef == "İPTAL":
        log_audit(
            session,
            modul="SIPARIS",
            islem_turu="IPTAL",
            belge_kodu=siparis.siparis_no,
            gerekce="Durum değişikliği ile iptal edildi",
            onceki={"durum": prev_durum},
            sonraki={"durum": "İPTAL"},
            firma_id=siparis.firma_id,
        )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Sipariş durumu güncellenemedi."]
    return True, []


def search_siparisler_for_global_search(
    session: Session,
    query: str,
    firma_id: int | None,
) -> dict[str, Any] | None:
    """Üst Shell Bar global araması için aktif firmanın eşleşen sipariş/proforma kayıtlarını döndürür."""
    matches = list_siparisler(session, firma_id=firma_id, q=query)[:25]
    if not matches:
        return None

    status_badge_map = {
        "TASLAK": "fiori-status fiori-status--neutral",
        "ONAYLANDI": "fiori-status fiori-status--positive",
        "ÜRETİMDE": "fiori-status fiori-status--info",
        "SEVKİYATA HAZIR": "fiori-status fiori-status--warning",
        "SEVK EDİLDİ": "fiori-status fiori-status--positive",
        "REVİZE EDİLDİ": "fiori-status fiori-status--neutral",
        "İPTAL": "fiori-status fiori-status--negative",
    }

    rows = []
    for item in matches:
        rows.append(
            {
                "cells": [
                    {"text": item.siparis_no, "css_class": "code-cell"},
                    {
                        "text": item.belge_tipi,
                        "badge": (
                            "fiori-status fiori-status--info"
                            if item.belge_tipi == "PROFORMA"
                            else "fiori-status fiori-status--positive"
                        ),
                    },
                    {"text": item.cari.unvan if item.cari else "-", "css_class": "primary-cell"},
                    {"text": format_tr_date(item.siparis_tarihi), "css_class": "muted-cell"},
                    {
                        "text": format_currency(item.genel_toplam, item.para_birimi),
                        "css_class": "num",
                    },
                    {
                        "text": item.durum,
                        "badge": status_badge_map.get(
                            item.durum, "fiori-status fiori-status--neutral"
                        ),
                    },
                ],
                "action_url": url_for("siparis.siparis_detail", siparis_id=item.id),
                "action_label": "Detay",
            }
        )

    return {
        "title": "Sipariş & Proforma",
        "list_url": url_for("siparis.siparisler_list", q=query),
        "columns": [
            {"label": "Belge No", "numeric": False},
            {"label": "Belge Tipi", "numeric": False},
            {"label": "Müşteri", "numeric": False},
            {"label": "Tarih", "numeric": False},
            {"label": "Genel Toplam", "numeric": True},
            {"label": "Durum", "numeric": False},
        ],
        "rows": rows,
    }


DEFAULT_STONE_DENSITY_TON_M3 = Decimal("2.70")
CRATE_TARE_TON = Decimal("0.050")
KG_QUANT = Decimal("1")


def _bundle_sort_key(bundle_no: str) -> tuple[int, int, str]:
    txt = (bundle_no or "").strip()
    if txt.isdigit():
        return (0, int(txt), txt)
    return (1, 0, txt)


def build_packing_list_data(session: Session, siparis: Siparisler) -> dict[str, Any]:
    """İhracat standardında Bundle bazlı (rowspan Bundle Weight + TOTALLY) Packing List verisi üretir.

    - Aynı BUNDLE NO içindeki plakalar BLOCK NO + TAŞ CİNSİ + YÜZEY İŞLEMİ + BOY × YÜKSEKLİK × KALINLIK
      bazında otomatik gruplanır; PCS, SQM (m²) ve WEIGHT (kg) toplanır.
    - Fiyat / tutar bilgisi kesinlikle içermez.
    - Tüm alan, hacim ve ağırlık hesapları kesin `Decimal` (ROUND_HALF_UP) ile yürütülür.
    """
    lot_ids: set[int] = set()
    for k in siparis.kalemler:
        if k.rezerve_lot_id:
            lot_ids.add(k.rezerve_lot_id)
        for p in k.plakalar:
            lot_ids.add(p.stok_lot_id)
    lot_map = {
        lid: info
        for lid, info in get_lots_by_ids(session, lot_ids).items()
        if info.get("firma_id") == siparis.firma_id
    }

    rows: list[dict[str, Any]] = []
    # Bundle gruplama ara haritası: key -> aggregated dict
    grouped_map: dict[tuple[Any, ...], dict[str, Any]] = {}

    toplam_paket = 0
    toplam_parca = 0
    toplam_m2 = Decimal("0.000")
    toplam_m3 = Decimal("0.000")
    toplam_net_ton = Decimal("0.000")
    toplam_brut_ton = Decimal("0.000")

    def _add_bundle_entry(
        *,
        bundle_no: str,
        block_no: str,
        description: str,
        surface_spec: str,
        boy_cm: Decimal | None,
        yukseklik_cm: Decimal | None,
        kalinlik_cm: Decimal | None,
        pcs: int,
        sqm: Decimal,
        birim: str,
        weight_kg: Decimal,
    ) -> None:
        b_key = (
            bundle_no,
            block_no,
            description,
            surface_spec,
            boy_cm,
            yukseklik_cm,
            kalinlik_cm,
            birim,
        )
        if b_key not in grouped_map:
            grouped_map[b_key] = {
                "bundle_no": bundle_no,
                "block_no": block_no,
                "description": description,
                "surface_spec": surface_spec,
                "boy_cm": boy_cm,
                "yukseklik_cm": yukseklik_cm,
                "kalinlik_cm": kalinlik_cm,
                "pcs": 0,
                "sqm": Decimal("0.000"),
                "birim": birim,
                "weight_kg": Decimal("0.00"),
            }
        entry = grouped_map[b_key]
        entry["pcs"] += pcs
        entry["sqm"] = (entry["sqm"] + sqm).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        entry["weight_kg"] = (entry["weight_kg"] + weight_kg).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    for k in siparis.kalemler:
        kat = (k.kategori or "PLAKA").upper()
        tas_ad = k.tas_cinsi.ad if k.tas_cinsi else "-"
        yuzey_ad = k.yuzey_islemi.ad if (k.yuzey_islemi and kat != "BLOK") else ""
        # Evrensel Birim Ağırlık (kg): Toplam Ağırlık (kg) = Miktar × Birim Ağırlık (kg)
        user_unit_kg: Decimal | None = (
            Decimal(k.birim_agirlik)
            if k.birim_agirlik is not None and Decimal(k.birim_agirlik) > 0
            else None
        )
        raw_density = getattr(k.tas_cinsi, "ozgul_agirlik", None) if k.tas_cinsi else None
        density = (
            Decimal(str(raw_density))
            if raw_density is not None and Decimal(str(raw_density)) > 0
            else DEFAULT_STONE_DENSITY_TON_M3
        )

        # Çoklu tekil plaka + Bundle bağlı PLAKA kalemi
        if k.plakalar:
            bundle_set_line: set[str] = set()
            line_pcs = 0
            line_m2 = Decimal("0.000")
            line_kg = Decimal("0.00")

            for p in k.plakalar:
                linfo = lot_map.get(p.stok_lot_id)
                if not linfo:
                    continue
                bno = (p.bundle_no or "1").strip()
                bundle_set_line.add(bno)
                blk = (linfo.get("blok_no") or linfo.get("ana_lot_kodu") or linfo["lot_no"]).strip()
                desc = (linfo.get("cinsi") or tas_ad).strip()
                surf = (linfo.get("yuzey_islemi") or yuzey_ad or "-").strip()
                boy = Decimal(linfo["boy_cm"]) if linfo.get("boy_cm") is not None else k.boy_cm
                yuk = (
                    Decimal(linfo["yukseklik_cm"])
                    if linfo.get("yukseklik_cm") is not None
                    else k.yukseklik_cm
                )
                kal = (
                    Decimal(linfo["kalinlik_cm"])
                    if linfo.get("kalinlik_cm") is not None
                    else (k.kalinlik_genislik_cm or Decimal("2.00"))
                )
                m2 = Decimal(linfo.get("mevcut_miktar") or Decimal("0.000")).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                )
                if user_unit_kg is not None:
                    # Birim Bazlı evrensel kural: plaka_m2 × kalem.birim_agirlik (kg/m²)
                    w_kg = (m2 * user_unit_kg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                elif linfo.get("agirlik_kg") is not None and Decimal(linfo["agirlik_kg"]) > 0:
                    w_kg = Decimal(linfo["agirlik_kg"]).quantize(
                        MONEY_QUANT, rounding=ROUND_HALF_UP
                    )
                else:
                    w_kg = (
                        m2 * (kal / Decimal("100")) * density * Decimal("1000")
                    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

                _add_bundle_entry(
                    bundle_no=bno,
                    block_no=blk,
                    description=desc,
                    surface_spec=surf,
                    boy_cm=boy,
                    yukseklik_cm=yuk,
                    kalinlik_cm=kal,
                    pcs=1,
                    sqm=m2,
                    birim="m²",
                    weight_kg=w_kg,
                )
                line_pcs += 1
                line_m2 = (line_m2 + m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                line_kg = (line_kg + w_kg).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

            net_ton = (line_kg / Decimal("1000")).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            brut_ton = (
                net_ton + CRATE_TARE_TON * Decimal(max(1, len(bundle_set_line)))
            ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            toplam_paket += max(1, len(bundle_set_line))
            toplam_parca += line_pcs
            toplam_m2 = (toplam_m2 + line_m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            toplam_net_ton = (toplam_net_ton + net_ton).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            toplam_brut_ton = (toplam_brut_ton + brut_ton).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )
            rows.append(
                {
                    "sira_no": k.sira_no,
                    "ref_no": f"{len(bundle_set_line)} BUNDLE / {line_pcs} PCS",
                    "kategori": kat,
                    "aciklama": f"{tas_ad} — {yuzey_ad} ({kat})" if yuzey_ad else f"{tas_ad} ({kat})",
                    "ebat_str": f"{format_tr_number(k.kalinlik_genislik_cm, 0)} cm"
                    if k.kalinlik_genislik_cm
                    else "-",
                    "paket_sayisi": max(1, len(bundle_set_line)),
                    "parca_adedi": line_pcs,
                    "adet_kasa_tr": f"{line_pcs} Plaka ({len(bundle_set_line)} Bundle)",
                    "adet_kasa_en": f"{line_pcs} Slabs ({len(bundle_set_line)} Bundles)",
                    "net_miktar": line_m2,
                    "net_birim": "m²",
                    "net_ton": net_ton,
                    "brut_ton": brut_ton,
                    "net_kg": line_kg.quantize(KG_QUANT, rounding=ROUND_HALF_UP),
                    "brut_kg": (brut_ton * Decimal("1000")).quantize(
                        KG_QUANT, rounding=ROUND_HALF_UP
                    ),
                }
            )
            continue

        # Tekli lot veya manuel kalem (BLOK / EBATLI / tekil PLAKA)
        lot = lot_map.get(k.rezerve_lot_id) if k.rezerve_lot_id else None
        if lot:
            ref_extra = (lot.get("blok_no") or lot.get("kasa_no") or "").strip()
            ref_no = f"{lot['lot_no']} / {ref_extra}" if ref_extra else str(lot["lot_no"])
            block_no = ref_no
        else:
            ref_no = f"#{k.sira_no}"
            block_no = ref_no

        aciklama = f"{tas_ad} — {yuzey_ad} ({kat})" if yuzey_ad else f"{tas_ad} ({kat})"

        if k.boy_cm or k.yukseklik_cm or k.kalinlik_genislik_cm:
            b_s = format_tr_number(k.boy_cm, 2) if k.boy_cm else "-"
            y_s = format_tr_number(k.yukseklik_cm, 2) if k.yukseklik_cm else "-"
            g_s = format_tr_number(k.kalinlik_genislik_cm, 2) if k.kalinlik_genislik_cm else "-"
            ebat_str = f"{b_s} × {y_s} × {g_s}"
        else:
            ebat_str = "-"

        if kat == "BLOK":
            paket_sayisi = 1
            parca_adedi = 1
            adet_kasa_tr = "1 Blok"
            adet_kasa_en = "1 Block"
        elif kat == "EBATLI":
            kasa_ad = int(k.kasa_adedi or 0)
            kasa_ici = int(k.kasa_ici_adet or 0)
            paket_sayisi = kasa_ad if kasa_ad > 0 else 1
            if kasa_ad > 0 and kasa_ici > 0:
                parca_adedi = kasa_ad * kasa_ici
            elif (k.birim or "").upper() == "ADET" and k.miktar and Decimal(k.miktar) > 0:
                parca_adedi = int(Decimal(k.miktar).to_integral_value(rounding=ROUND_HALF_UP))
            else:
                parca_adedi = 0
            adet_kasa_tr = (
                f"{kasa_ad} Kasa × {kasa_ici} Ad."
                if (kasa_ad > 0 and kasa_ici > 0)
                else (
                    f"{kasa_ad} Kasa"
                    if kasa_ad > 0
                    else (f"{parca_adedi} Adet" if parca_adedi > 0 else "-")
                )
            )
            adet_kasa_en = (
                f"{kasa_ad} Crates × {kasa_ici} Pcs"
                if (kasa_ad > 0 and kasa_ici > 0)
                else (
                    f"{kasa_ad} Crates"
                    if kasa_ad > 0
                    else (f"{parca_adedi} Pcs" if parca_adedi > 0 else "-")
                )
            )
        else:
            plaka_ad = int(k.adet or 0)
            paket_sayisi = 1
            parca_adedi = plaka_ad
            adet_kasa_tr = f"{plaka_ad} Plaka" if plaka_ad > 0 else "-"
            adet_kasa_en = f"{plaka_ad} Slabs" if plaka_ad > 0 else "-"

        lot_hacim = (
            Decimal(lot["hacim_m3"])
            if lot and lot.get("hacim_m3") is not None and Decimal(lot["hacim_m3"]) > 0
            else None
        )
        lot_tonaj = (
            Decimal(lot["tonaj"])
            if lot and lot.get("tonaj") is not None and Decimal(lot["tonaj"]) > 0
            else None
        )
        kalem_miktar = Decimal(k.miktar or Decimal("0.000")).quantize(
            QTY_QUANT, rounding=ROUND_HALF_UP
        )

        if kat == "BLOK":
            if (k.birim or "").upper() == "M3" and kalem_miktar > 0:
                vol_m3 = kalem_miktar
            elif lot_hacim is not None:
                vol_m3 = lot_hacim.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            elif k.boy_cm and k.yukseklik_cm and k.kalinlik_genislik_cm:
                vol_m3 = (
                    (Decimal(k.boy_cm) * Decimal(k.yukseklik_cm) * Decimal(k.kalinlik_genislik_cm))
                    / Decimal("1000000")
                ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            elif (k.birim or "").upper() == "TON" and kalem_miktar > 0:
                vol_m3 = (kalem_miktar / density).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            else:
                vol_m3 = Decimal("0.000")

            net_miktar = vol_m3
            net_birim = "m³"
            toplam_m3 = (toplam_m3 + vol_m3).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

            if user_unit_kg is not None:
                # Evrensel formül: Miktar × Birim Ağırlık (kg)
                net_kg_exact = (kalem_miktar * user_unit_kg).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                net_ton = (net_kg_exact / Decimal("1000")).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                )
            elif lot_tonaj is not None:
                net_ton = lot_tonaj.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                net_kg_exact = (net_ton * Decimal("1000")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
            elif (k.birim or "").upper() == "TON" and kalem_miktar > 0:
                net_ton = kalem_miktar
                net_kg_exact = (net_ton * Decimal("1000")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
            else:
                net_ton = (vol_m3 * density).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                net_kg_exact = (net_ton * Decimal("1000")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
            brut_ton = net_ton
        else:
            is_adet_unit = (k.birim or "").upper() == "ADET"
            if is_adet_unit:
                net_miktar = kalem_miktar
                net_birim = "ad."
            else:
                area_m2 = kalem_miktar
                net_miktar = area_m2
                net_birim = "m²"
                toplam_m2 = (toplam_m2 + area_m2).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

            if user_unit_kg is not None:
                # Evrensel formül: Miktar × Birim Ağırlık (kg)
                net_kg_exact = (kalem_miktar * user_unit_kg).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                net_ton = (net_kg_exact / Decimal("1000")).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                )
            elif lot_tonaj is not None:
                net_ton = lot_tonaj.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                net_kg_exact = (net_ton * Decimal("1000")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
            elif lot and lot.get("agirlik_kg") is not None and Decimal(lot["agirlik_kg"]) > 0:
                net_kg_exact = Decimal(lot["agirlik_kg"]).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                net_ton = (net_kg_exact / Decimal("1000")).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                )
            elif not is_adet_unit:
                kalinlik_cm = (
                    Decimal(k.kalinlik_genislik_cm)
                    if k.kalinlik_genislik_cm and Decimal(k.kalinlik_genislik_cm) > 0
                    else Decimal("2.00")
                )
                vol_m3 = (kalem_miktar * (kalinlik_cm / Decimal("100"))).quantize(
                    Decimal("0.0001"), rounding=ROUND_HALF_UP
                )
                net_ton = (vol_m3 * density).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
                net_kg_exact = (net_ton * Decimal("1000")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
            else:
                net_ton = Decimal("0.000")
                net_kg_exact = Decimal("0.00")

            tare_ton = (CRATE_TARE_TON * Decimal(paket_sayisi)).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            )
            brut_ton = (net_ton + tare_ton).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

        net_kg = net_kg_exact.quantize(KG_QUANT, rounding=ROUND_HALF_UP)
        brut_kg = (brut_ton * Decimal("1000")).quantize(KG_QUANT, rounding=ROUND_HALF_UP)

        _add_bundle_entry(
            bundle_no=(lot.get("bundle_no") if lot and lot.get("bundle_no") else str(k.sira_no)),
            block_no=block_no,
            description=tas_ad,
            surface_spec="-" if kat == "BLOK" else (yuzey_ad or "-"),
            boy_cm=k.boy_cm,
            yukseklik_cm=k.yukseklik_cm,
            kalinlik_cm=k.kalinlik_genislik_cm,
            pcs=parca_adedi if parca_adedi > 0 else 1,
            sqm=net_miktar,
            birim=net_birim,
            weight_kg=net_kg_exact,
        )

        toplam_paket += paket_sayisi
        toplam_parca += parca_adedi
        toplam_net_ton = (toplam_net_ton + net_ton).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        toplam_brut_ton = (toplam_brut_ton + brut_ton).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)

        rows.append(
            {
                "sira_no": k.sira_no,
                "ref_no": ref_no,
                "kategori": kat,
                "aciklama": aciklama,
                "ebat_str": ebat_str,
                "paket_sayisi": paket_sayisi,
                "parca_adedi": parca_adedi,
                "adet_kasa_tr": adet_kasa_tr,
                "adet_kasa_en": adet_kasa_en,
                "net_miktar": net_miktar,
                "net_birim": net_birim,
                "net_ton": net_ton,
                "brut_ton": brut_ton,
                "net_kg": net_kg,
                "brut_kg": brut_kg,
            }
        )

    # Bundle bazlı sıralama ve rowspan hesaplaması
    bundles_dict: dict[str, list[dict[str, Any]]] = {}
    for entry in grouped_map.values():
        bundles_dict.setdefault(entry["bundle_no"], []).append(entry)

    bundle_rows: list[dict[str, Any]] = []
    totally_pcs = 0
    totally_sqm = Decimal("0.000")
    totally_m3 = Decimal("0.000")
    totally_weight_kg = Decimal("0.00")

    for bno in sorted(bundles_dict.keys(), key=_bundle_sort_key):
        b_items = sorted(
            bundles_dict[bno],
            key=lambda x: (
                x["block_no"],
                x["description"],
                x["surface_spec"],
                x["boy_cm"] or Decimal("0"),
                x["yukseklik_cm"] or Decimal("0"),
                x["kalinlik_cm"] or Decimal("0"),
            ),
        )
        bundle_total_kg = sum((it["weight_kg"] for it in b_items), Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        for idx_in_b, it in enumerate(b_items):
            totally_pcs += it["pcs"]
            if it["birim"] == "m³":
                totally_m3 = (totally_m3 + it["sqm"]).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            else:
                totally_sqm = (totally_sqm + it["sqm"]).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
            totally_weight_kg = (totally_weight_kg + it["weight_kg"]).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            bundle_rows.append(
                {
                    "bundle_no": it["bundle_no"],
                    "block_no": it["block_no"],
                    "description": it["description"],
                    "surface_spec": it["surface_spec"],
                    "boy_cm": it["boy_cm"],
                    "yukseklik_cm": it["yukseklik_cm"],
                    "kalinlik_cm": it["kalinlik_cm"],
                    "pcs": it["pcs"],
                    "sqm": it["sqm"],
                    "birim": it["birim"],
                    "weight_kg": it["weight_kg"],
                    "bundle_weight_kg": bundle_total_kg,
                    "bundle_rowspan": len(b_items) if idx_in_b == 0 else 0,
                    "is_first_in_bundle": idx_in_b == 0,
                }
            )

    toplam_net_kg = (toplam_net_ton * Decimal("1000")).quantize(KG_QUANT, rounding=ROUND_HALF_UP)
    toplam_brut_kg = (toplam_brut_ton * Decimal("1000")).quantize(KG_QUANT, rounding=ROUND_HALF_UP)

    return {
        "rows": rows,
        "bundle_rows": bundle_rows,
        "totally": {
            "toplam_bundle": len(bundles_dict),
            "pcs": totally_pcs,
            "sqm": totally_sqm,
            "m3": totally_m3,
            "weight_kg": totally_weight_kg,
            "weight_ton": (totally_weight_kg / Decimal("1000")).quantize(
                QTY_QUANT, rounding=ROUND_HALF_UP
            ),
        },
        "totals": {
            "toplam_paket": toplam_paket,
            "toplam_parca": toplam_parca,
            "toplam_m2": toplam_m2,
            "toplam_m3": toplam_m3,
            "toplam_net_ton": toplam_net_ton,
            "toplam_brut_ton": toplam_brut_ton,
            "toplam_net_kg": toplam_net_kg,
            "toplam_brut_kg": toplam_brut_kg,
        },
    }


def build_sales_profitability_report(
    session: Session,
    *,
    firma_id: int | None,
    baslangic: str = "",
    bitis: str = "",
    cari_id: int | None = None,
    q: str = "",
) -> dict[str, Any]:
    """Aktif/onaylı satış siparişleri için build_sales_file_pnl bazlı kârlılık raporu üretir."""
    stmt = (
        select(Siparisler)
        .options(selectinload(Siparisler.cari))
        .outerjoin(Cariler, Siparisler.cari_id == Cariler.id)
        .where(
            ~Siparisler.durum.in_(("İPTAL", "IPTAL", "REVİZE EDİLDİ", "REVIZE EDILDI"))
        )
    )
    if firma_id is not None:
        stmt = stmt.where(Siparisler.firma_id == firma_id)
    if cari_id:
        stmt = stmt.where(Siparisler.cari_id == cari_id)
    if baslangic:
        try:
            stmt = stmt.where(Siparisler.siparis_tarihi >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(Siparisler.siparis_tarihi <= date.fromisoformat(bitis))
        except ValueError:
            pass
    q_clean = (q or "").strip()
    if q_clean:
        like_term = f"%{q_clean}%"
        q_conds = [
            Siparisler.siparis_no.ilike(like_term),
            Cariler.unvan.ilike(like_term),
            Cariler.cari_kodu.ilike(like_term),
        ]
        matched_sip_ids = _find_siparis_ids_by_fatura_no(session, q_clean, firma_id=firma_id)
        if matched_sip_ids:
            q_conds.append(Siparisler.id.in_(matched_sip_ids))
        stmt = stmt.where(or_(*q_conds))

    orders = list(
        session.scalars(
            stmt.order_by(desc(Siparisler.siparis_tarihi), desc(Siparisler.id))
        ).all()
    )

    rows: list[dict[str, Any]] = []
    tot_gelir = Decimal("0.00")
    tot_iade = Decimal("0.00")
    tot_urun = Decimal("0.00")
    tot_gider = Decimal("0.00")
    tot_net = Decimal("0.00")

    for sip in orders:
        flow = build_document_flow(
            session,
            firma_id=firma_id,
            siparis_id=sip.id,
        )
        pnl = flow["pnl"]
        fatura_items = [
            {
                "id": f.get("id"),
                "fatura_no": f.get("belge_no"),
                "url": f.get("detail_url"),
            }
            for f in flow.get("faturalar", [])
            if f.get("belge_no")
        ]
        fatura_nolar = [it["fatura_no"] for it in fatura_items]
        fatura_no_ozeti = ", ".join(fatura_nolar)

        gelir = Decimal(pnl["satis_geliri_try"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        iade = Decimal(pnl["iade_reklamasyon_try"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        urun = Decimal(pnl["urun_maliyeti_try"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        gider = Decimal(pnl["dogrudan_gider_try"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        net = Decimal(pnl["net_kar_try"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        marj = Decimal(pnl["kar_marji_yuzde"]).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        tot_gelir = (tot_gelir + gelir).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tot_iade = (tot_iade + iade).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tot_urun = (tot_urun + urun).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tot_gider = (tot_gider + gider).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tot_net = (tot_net + net).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

        rows.append(
            {
                "siparis_id": sip.id,
                "siparis_no": sip.siparis_no,
                "fatura_items": fatura_items,
                "fatura_nolar": fatura_nolar,
                "fatura_no_ozeti": fatura_no_ozeti,
                "tarih": sip.siparis_tarihi,
                "durum": sip.durum,
                "cari_unvan": sip.cari.unvan if sip.cari else "-",
                "satis_geliri_try": gelir,
                "iade_reklamasyon_try": iade,
                "urun_maliyeti_try": urun,
                "dogrudan_gider_try": gider,
                "net_kar_try": net,
                "kar_marji_yuzde": marj,
                "gider_sayisi": pnl["gider_sayisi"],
            }
        )

    tot_marj = (
        (tot_net / tot_gelir * Decimal("100")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if tot_gelir > Decimal("0.00")
        else Decimal("0.00")
    )

    return {
        "rows": rows,
        "count": len(rows),
        "totals": {
            "satis_geliri_try": tot_gelir,
            "iade_reklamasyon_try": tot_iade,
            "urun_maliyeti_try": tot_urun,
            "dogrudan_gider_try": tot_gider,
            "net_kar_try": tot_net,
            "kar_marji_yuzde": tot_marj,
        },
    }
