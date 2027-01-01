"""Faz 4A — Satış Faturası iş kuralları (sevkiyat/sipariş entegrasyonu + cari borç işleme + iptal)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import cancel_cari_hareket, create_cari_hareket, get_invoice_paid_amount
from core.attachments import stage_delete_attachments_for_source, unlink_attachment_files
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import lock_for_update, safe_commit
from core.gcb import (
    calculate_invoice_gcb_kur_farki_info,
    compute_ihrac_kayitli_sure_bilgisi,
    get_company_gcb,
)
from core.inventory import (
    get_lots_by_ids,
    get_order_detail_for_shipment,
    get_order_snapshot,
    get_shipment_detail_for_invoice,
    list_invoiceable_shipments,
    list_shippable_orders_for_company,
    search_sellable_stock_lots_with_facets,
    update_lot_status_and_record_movement,
)
from core.kdv import KdvDonemKilitliError, assert_kdv_donemi_acik
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    CariHareketleri,
    Cariler,
    Depolar,
    Firmalar,
    GcbKayitlari,
    KasaBanka,
    KdvOranlari,
    KonsinyeKayitlari,
    Reklamasyonlar,
    SatisIadeleri,
    TasCinsleri,
    YuzeyIslemleri,
)
from core.params import normalize_gtip_input, normalize_port_input
from core.reklamasyon import (
    build_mahsup_display_rows,
    list_mahsuplar_for_target,
    parse_mahsup_selections_from_form,
    release_target_reklamasyon_mahsuplari,
    sync_target_reklamasyon_mahsuplari,
)
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date, normalize_kur_turu
from core.utils import code_upper, code_upper_opt, is_checked, parse_decimal, tr_upper, tr_upper_opt
from modules.fatura.models import (
    FATURA_DURUM_KODLARI,
    FATURA_TIPI_KODLARI,
    FaturaKalemleri,
    Faturalar,
)

QTY_QUANT = Decimal("0.001")


def _compute_invoice_totals(
    ara_toplam: Decimal,
    kdv_orani: Decimal,
    fatura_tipi: str,
    applied_discount: Decimal = Decimal("0.00"),
) -> tuple[Decimal, Decimal]:
    """KDV matrahından (ara_toplam - reklamasyon_indirimi) kdv_tutari ve genel_toplam hesaplar."""
    kdv_matrahi = max(
        Decimal("0.00"),
        (ara_toplam - applied_discount).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
    )
    kdv_tutari = (kdv_matrahi * kdv_orani / Decimal("100")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    # 3065/11-1c İhraç Kayıtlı satışta KDV hesaplanır (tecil edilir) fakat alıcıdan tahsil edilmez
    if fatura_tipi == "SATIS_IHRAC_KAYITLI":
        genel_toplam = kdv_matrahi
    else:
        genel_toplam = (kdv_matrahi + kdv_tutari).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return kdv_tutari, genel_toplam


def _resolve_gcb_for_invoice(
    session: Session,
    raw_gcb_id: Any,
    resolved_firma: int,
    errors: list[str],
) -> GcbKayitlari | None:
    """Formdan gelen opsiyonel `gcb_id` değerini firma izolasyonunu doğrulayarak çözümler."""
    clean = str(raw_gcb_id or "").strip()
    if not clean:
        return None
    if not clean.isdigit():
        errors.append("Geçersiz GÇB seçimi.")
        return None
    gcb = get_company_gcb(session, int(clean), resolved_firma)
    if gcb is None:
        errors.append("Seçilen GÇB kaydı bulunamadı veya aktif firmaya ait değil.")
        return None
    return gcb


def _resolve_fatura_kur(
    session: Session,
    form: dict[str, Any],
    para_birimi: str,
    fatura_tarihi: date,
    errors: list[str],
    *,
    fatura_tipi: str = "SATIS_YURTICI",
    gcb: GcbKayitlari | None = None,
    force_refetch: bool = False,
) -> tuple[Decimal, str]:
    """Fatura kurunu ve kur türünü (``alis`` / ``satis``) belirler.

    - İhracat faturalarında (``SATIS_IHRACAT``) formdan ne gelirse gelsin ``kur_turu = "alis"`` zorlanır.
    - İhracat faturasına bağlı GÇB'nin ``fiili_ihrac_tarihi`` (kapanış tarihi) varsa o tarihin
      TCMB Döviz Alış Kuru esas alınır; yoksa fatura tarihinin TCMB Döviz Alış Kuru çekilip dondurulur.
    - Kur bulunamazsa ``KurBulunamadiError`` ile işlem durdurulur (sessiz ``1.0`` yazılmaz).
    - İhracat dışı satışlarda kullanıcının seçtiği ``alis`` / ``satis`` kur türü korunur.
    """
    is_ihracat = (fatura_tipi or "").upper() == "SATIS_IHRACAT"
    raw_submitted_turu = str(form.get("kur_turu") or "").strip().lower()

    if is_ihracat:
        kur_turu = "alis"
    else:
        try:
            kur_turu = normalize_kur_turu(str(form.get("kur_turu") or "satis"))
        except ValueError as exc:
            errors.append(str(exc))
            kur_turu = "satis"

    if para_birimi == "TRY":
        return Decimal("1.0000"), kur_turu
    if para_birimi not in PARA_BIRIMLERI:
        return Decimal("1.0000"), kur_turu

    if is_ihracat:
        # 1) Bağlı GÇB kapanış tarihi (fiili_ihrac_tarihi) varsa her zaman o günün TCMB Döviz Alış Kuru
        if gcb is not None and gcb.fiili_ihrac_tarihi is not None:
            try:
                kur, _ = get_tcmb_rate_for_date(
                    session, gcb.fiili_ihrac_tarihi, para_birimi, "alis"
                )
            except KurBulunamadiError as exc:
                errors.append(str(exc))
                return Decimal("1.0000"), "alis"
            return kur, "alis"

        # 2) GÇB kapanışı henüz yoksa: kur_turu="satis" ile müdahale edildiyse veya kur boşsa TCMB Alış çek
        tampered_satis = raw_submitted_turu in ("satis", "satış", "döviz satış")
        raw_kur = str(form.get("kur") or "").strip()
        if raw_kur and not tampered_satis and not force_refetch:
            try:
                kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            except ValueError as exc:
                errors.append(f"Döviz Kuru: {exc}")
                return Decimal("1.0000"), "alis"
            if kur <= Decimal("0.0000"):
                errors.append("Döviz kuru sıfırdan büyük olmalıdır.")
            return kur, "alis"

        try:
            kur, _ = get_tcmb_rate_for_date(session, fatura_tarihi, para_birimi, "alis")
        except KurBulunamadiError as exc:
            errors.append(str(exc))
            return Decimal("1.0000"), "alis"
        return kur, "alis"

    raw_kur = str(form.get("kur") or "").strip()
    if raw_kur and not force_refetch:
        try:
            kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
        except ValueError as exc:
            errors.append(f"Döviz Kuru: {exc}")
            return Decimal("1.0000"), kur_turu
        if kur <= Decimal("0.0000"):
            errors.append("Döviz kuru sıfırdan büyük olmalıdır.")
        return kur, kur_turu
    try:
        kur, _ = get_tcmb_rate_for_date(session, fatura_tarihi, para_birimi, kur_turu)
    except KurBulunamadiError as exc:
        errors.append(str(exc))
        return Decimal("1.0000"), kur_turu
    return kur, kur_turu


def generate_next_fatura_no(
    session: Session,
    *,
    firma_id: int,
    fatura_tarihi: date | None = None,
) -> str:
    """Şirket kısaltmalı ve tarih bazlı fatura no üretir ({KISA}-FTR-{YY}{MM}{DD}{NN})."""
    firma = session.get(Firmalar, firma_id)
    kisa = firma.resolved_kisa_kod if firma is not None else "MRM"
    dt = fatura_tarihi or date.today()
    prefix = f"{kisa}-FTR-{dt.strftime('%y%m%d')}"

    existing = session.scalars(
        select(Faturalar.fatura_no).where(
            Faturalar.firma_id == firma_id,
            Faturalar.fatura_no.like(f"{prefix}%"),
        )
    ).all()
    max_seq = 0
    for code in existing:
        tail = (code or "")[len(prefix) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:02d}"


def list_faturalar(
    session: Session,
    *,
    q: str = "",
    durum: str = "",
    fatura_tipi: str = "",
    para_birimi: str = "",
    baslangic: str = "",
    bitis: str = "",
    firma_id: int | None = None,
) -> list[Faturalar]:
    stmt = (
        select(Faturalar)
        .join(Cariler, Faturalar.cari_id == Cariler.id)
        .options(
            joinedload(Faturalar.cari),
            joinedload(Faturalar.gcb),
            joinedload(Faturalar.olusturan),
            joinedload(Faturalar.kalemler),
        )
    )
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(Faturalar.firma_id == resolved_firma)

    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                Faturalar.fatura_no.ilike(like_raw),
                Faturalar.aciklama.ilike(like_up),
                Cariler.unvan.ilike(like_up),
                Cariler.cari_kodu.ilike(like_raw),
            )
        )
    if durum and durum in FATURA_DURUM_KODLARI:
        stmt = stmt.where(Faturalar.durum == durum)
    if fatura_tipi and fatura_tipi.upper() in FATURA_TIPI_KODLARI:
        stmt = stmt.where(Faturalar.fatura_tipi == fatura_tipi.upper())
    if para_birimi and para_birimi.upper() in PARA_BIRIMLERI:
        stmt = stmt.where(Faturalar.para_birimi == para_birimi.upper())
    if baslangic:
        try:
            stmt = stmt.where(Faturalar.fatura_tarihi >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(Faturalar.fatura_tarihi <= date.fromisoformat(bitis))
        except ValueError:
            pass

    stmt = stmt.order_by(desc(Faturalar.fatura_tarihi), desc(Faturalar.id))
    return list(session.scalars(stmt).unique().all())


def get_fatura_kpi_summary(
    session: Session,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Faturalar)
    if resolved_firma is not None:
        stmt = stmt.where(Faturalar.firma_id == resolved_firma)
    all_rows = list(session.scalars(stmt).all())

    taslak = sum(1 for r in all_rows if r.durum == "TASLAK")
    onayli = sum(1 for r in all_rows if r.durum == "ONAYLANDI")
    totals_by_pb: dict[str, Decimal] = {}
    for r in all_rows:
        if r.durum == "ONAYLANDI":
            pb = (r.para_birimi or "USD").upper()
            totals_by_pb[pb] = (
                totals_by_pb.get(pb, Decimal("0.00")) + Decimal(r.genel_toplam or Decimal("0.00"))
            ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    return {
        "toplam_count": len(all_rows),
        "taslak_count": taslak,
        "onayli_count": onayli,
        "totals_by_pb": totals_by_pb,
    }


def list_active_kdv_oranlari(session: Session) -> list[KdvOranlari]:
    return list(
        session.scalars(
            select(KdvOranlari)
            .where(KdvOranlari.aktif.is_(True))
            .order_by(KdvOranlari.sira_no.asc(), KdvOranlari.oran.desc())
        ).all()
    )


def list_customer_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    return list(session.scalars(stmt).all())


def list_invoice_sources(
    session: Session,
    *,
    firma_id: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    return (
        list_invoiceable_shipments(session, resolved_firma),
        list_shippable_orders_for_company(session, resolved_firma),
    )


def list_stock_picker_filters(
    session: Session,
    *,
    firma_id: int | None = None,
) -> tuple[list[TasCinsleri], list[YuzeyIslemleri], list[Depolar]]:
    """Çoklu stok seçici modalı için aktif taş cinsleri, yüzey işlemleri ve firma depolarını döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    tas_cinsleri = list(
        session.scalars(
            select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad.asc())
        ).all()
    )
    yuzeyler = list(
        session.scalars(
            select(YuzeyIslemleri)
            .where(YuzeyIslemleri.aktif.is_(True))
            .order_by(YuzeyIslemleri.ad.asc())
        ).all()
    )
    depo_stmt = select(Depolar).where(Depolar.aktif.is_(True)).order_by(Depolar.depo_adi.asc())
    if resolved_firma is not None:
        depo_stmt = depo_stmt.where(Depolar.firma_id == resolved_firma)
    depolar = list(session.scalars(depo_stmt).all())
    return tas_cinsleri, yuzeyler, depolar


def search_sellable_lots_with_facets(
    session: Session,
    *,
    firma_id: int | None = None,
    kategori: str = "",
    tas_cinsi_id: str = "",
    yuzey_islemi_id: str = "",
    depo_id: str = "",
    q: str = "",
    cari_id: int | None = None,
    siparis_id: int | None = None,
    include_lot_ids: set[int] | None = None,
    limit: int = 300,
) -> dict[str, Any]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    return search_sellable_stock_lots_with_facets(
        session,
        firma_id=resolved_firma,
        kategori=kategori,
        tas_cinsi_id=tas_cinsi_id,
        yuzey_islemi_id=yuzey_islemi_id,
        depo_id=depo_id,
        q=q,
        cari_id=cari_id,
        siparis_id=siparis_id,
        include_lot_ids=include_lot_ids,
        limit=limit,
    )


def create_sales_invoice(
    session: Session,
    form: dict[str, Any],
    *,
    lines: list[dict[str, Any]],
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[Faturalar | None, list[str]]:
    """Yeni taslak satış faturası oluşturur (ihracatta otomatik %0 KDV, yurt içinde seçilen KDV)."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    fatura_tipi = code_upper(form.get("fatura_tipi") or "SATIS_IHRACAT")
    if fatura_tipi not in FATURA_TIPI_KODLARI:
        errors.append("Geçerli bir fatura tipi seçiniz (SATIS_IHRACAT veya SATIS_YURTICI).")

    raw_cari_id = str(form.get("cari_id") or "").strip()
    cari = session.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        cari = None
        errors.append("Geçerli bir müşteri carisi seçiniz.")

    fatura_tarihi = date.today()
    tarih_gecerli = True
    raw_tarih = str(form.get("fatura_tarihi") or "").strip()
    if raw_tarih:
        try:
            fatura_tarihi = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz fatura tarihi formatı.")
            tarih_gecerli = False

    if tarih_gecerli:
        try:
            assert_kdv_donemi_acik(session, resolved_firma, fatura_tarihi)
        except KdvDonemKilitliError as exc:
            errors.append(str(exc))

    vade_tarihi: date | None = None
    raw_vade = str(form.get("vade_tarihi") or "").strip()
    if raw_vade:
        try:
            vade_tarihi = date.fromisoformat(raw_vade)
        except ValueError:
            errors.append("Geçersiz vade tarihi formatı.")

    para_birimi = code_upper(form.get("para_birimi") or "USD")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz (USD, EUR, TRY).")

    gcb = _resolve_gcb_for_invoice(session, form.get("gcb_id"), resolved_firma, errors)

    kur, kur_turu = _resolve_fatura_kur(
        session,
        form,
        para_birimi,
        fatura_tarihi,
        errors,
        fatura_tipi=fatura_tipi,
        gcb=gcb,
    )

    # İhracat faturalarında KDV otomatik %0
    if fatura_tipi == "SATIS_IHRACAT":
        kdv_orani = Decimal("0.00")
    else:
        raw_kdv = str(form.get("kdv_orani") if form.get("kdv_orani") is not None else "20").strip()
        try:
            kdv_orani = parse_decimal(raw_kdv or "0", decimals=2, allow_negative=False)
            if kdv_orani < Decimal("0.00") or kdv_orani > Decimal("100.00"):
                errors.append("KDV oranı %0 ile %100 arasında olmalıdır.")
        except ValueError as exc:
            errors.append(f"KDV Oranı: {exc}")
            kdv_orani = Decimal("0.00")

    siparis_id = int(form["siparis_id"]) if str(form.get("siparis_id") or "").isdigit() else None
    if siparis_id is not None:
        ord_snap = get_order_snapshot(session, siparis_id)
        if (
            ord_snap is None
            or ord_snap.get("firma_id") != resolved_firma
            or (cari is not None and ord_snap.get("cari_id") != cari.id)
        ):
            errors.append("Seçilen sipariş bulunamadı, aktif firmaya veya seçili cariye ait değil.")
            siparis_id = None
    sevkiyat_id = int(form["sevkiyat_id"]) if str(form.get("sevkiyat_id") or "").isdigit() else None
    if sevkiyat_id is not None:
        svk_snap = get_shipment_detail_for_invoice(session, sevkiyat_id)
        if (
            svk_snap is None
            or svk_snap.get("firma_id") != resolved_firma
            or (cari is not None and svk_snap.get("cari_id") != cari.id)
        ):
            errors.append("Seçilen sevkiyat bulunamadı, aktif firmaya veya seçili cariye ait değil.")
            sevkiyat_id = None
    gcb_id = gcb.id if gcb is not None else None

    parsed_lines: list[dict[str, Any]] = []
    seen_lot_ids: set[int] = set()
    for idx, ln in enumerate(lines or [], start=1):
        aciklama = str(ln.get("aciklama") or "").strip()
        if not aciklama:
            continue
        try:
            miktar = parse_decimal(ln.get("miktar"), decimals=3, allow_negative=False)
            birim_fiyat = parse_decimal(ln.get("birim_fiyat"), decimals=4, allow_negative=False)
            if miktar <= Decimal("0.000"):
                raise ValueError("Miktar sıfırdan büyük olmalıdır.")
            satir_tutari = (miktar * birim_fiyat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            raw_lot_id = str(ln.get("stok_lot_id") or "").strip()
            stok_lot_id = int(raw_lot_id) if raw_lot_id.isdigit() else None
            if stok_lot_id is not None:
                if stok_lot_id in seen_lot_ids:
                    raise ValueError("Aynı stok lotu aynı faturaya birden fazla kez eklenemez.")
                seen_lot_ids.add(stok_lot_id)
            parsed_lines.append(
                {
                    "sira_no": len(parsed_lines) + 1,
                    "stok_lot_id": stok_lot_id,
                    "stok_kodu": code_upper_opt(ln.get("stok_kodu")),
                    "aciklama": aciklama[:240],
                    "miktar": miktar,
                    "birim": code_upper(ln.get("birim") or "M2")[:16],
                    "birim_fiyat": birim_fiyat,
                    "satir_tutari": satir_tutari,
                }
            )
        except (ValueError, TypeError) as exc:
            errors.append(f"Fatura Satırı #{idx}: {exc}")

    if seen_lot_ids and sevkiyat_id is None:
        lot_map = get_lots_by_ids(session, seen_lot_ids)
        for lid in sorted(seen_lot_ids):
            linfo = lot_map.get(lid)
            if linfo is None:
                errors.append(f"Seçilen stok lotu (ID: {lid}) bulunamadı.")
            elif linfo.get("firma_id") is not None and linfo.get("firma_id") != resolved_firma:
                errors.append(f"Stok lotu ({linfo.get('display_code')}) aktif firmaya ait değil.")
            elif linfo.get("durum") in ("Sevk Edildi", "Tükendi (Kesildi)"):
                errors.append(
                    f"Stok lotu ({linfo.get('display_code')}) '{linfo.get('durum')}' durumunda olduğu için faturalanamaz."
                )

    if not parsed_lines:
        errors.append("Faturada en az bir geçerli satır kalemi bulunmalıdır.")

    if errors or cari is None:
        return None, errors

    ara_toplam = sum(
        (ln["satir_tutari"] for ln in parsed_lines),
        Decimal("0.00"),
    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    kdv_tutari, genel_toplam = _compute_invoice_totals(ara_toplam, kdv_orani, fatura_tipi)

    fatura_no = code_upper_opt(form.get("fatura_no")) or generate_next_fatura_no(
        session,
        firma_id=resolved_firma,
        fatura_tarihi=fatura_tarihi,
    )

    banka_hesap_id: int | None = None
    raw_banka_id = str(form.get("banka_hesap_id") or "").strip()
    if raw_banka_id:
        if raw_banka_id.isdigit():
            banka_obj = session.get(KasaBanka, int(raw_banka_id))
            if (
                banka_obj is None
                or banka_obj.hesap_tipi != "Banka"
                or (banka_obj.firma_id is not None and banka_obj.firma_id != resolved_firma)
            ):
                return None, ["Seçilen banka hesabı aktif firmada geçerli bir banka hesabı değil."]
            banka_hesap_id = banka_obj.id
        else:
            return None, ["Geçersiz banka hesabı seçimi."]

    kur_farkina_tabi = (
        False
        if fatura_tipi == "KUR_FARKI"
        else (
            is_checked(form.get("kur_farkina_tabi"))
            if ("kur_farkina_tabi" in form or "kur_farkina_tabi_present" in form)
            else True
        )
    )

    ihrac_kayitli_ek_sure = (
        is_checked(form.get("ihrac_kayitli_ek_sure"))
        if fatura_tipi == "SATIS_IHRAC_KAYITLI"
        else False
    )

    fatura = Faturalar(
        firma_id=resolved_firma,
        fatura_no=fatura_no[:40],
        fatura_tipi=fatura_tipi,
        cari_id=cari.id,
        siparis_id=siparis_id,
        sevkiyat_id=sevkiyat_id,
        gcb_id=gcb_id,
        banka_hesap_id=banka_hesap_id,
        fatura_tarihi=fatura_tarihi,
        vade_tarihi=vade_tarihi,
        para_birimi=para_birimi,
        kur=kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP),
        kur_turu=kur_turu,
        ara_toplam=ara_toplam,
        kdv_orani=kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        kdv_tutari=kdv_tutari,
        yukleme_limani=normalize_port_input(session, form.get("yukleme_limani")),
        varis_limani=normalize_port_input(session, form.get("varis_limani")),
        gtip_kodu=normalize_gtip_input(form.get("gtip_kodu")),
        genel_toplam=genel_toplam,
        durum="TASLAK",
        kur_farkina_tabi=kur_farkina_tabi,
        kur_farki_islendi=(fatura_tipi == "KUR_FARKI"),
        ihrac_kayitli_ek_sure=ihrac_kayitli_ek_sure,
        aciklama=tr_upper_opt(form.get("aciklama")),
        olusturan_id=user_id,
    )
    for ln in parsed_lines:
        fatura.kalemler.append(FaturaKalemleri(**ln))

    session.add(fatura)
    session.flush()

    try:
        mahsup_selections = parse_mahsup_selections_from_form(form)
    except ValueError as exc:
        session.rollback()
        return None, [f"Reklamasyon Mahsubu: {exc}"]

    if mahsup_selections:
        applied_discount, mahsup_errors = sync_target_reklamasyon_mahsuplari(
            session,
            firma_id=resolved_firma,
            hedef_tip="FATURA",
            hedef_id=fatura.id,
            hedef_no=fatura.fatura_no,
            cari_id=fatura.cari_id,
            para_birimi=fatura.para_birimi,
            tarih=fatura.fatura_tarihi,
            selections=mahsup_selections,
            max_applicable_total=ara_toplam,
            user_id=user_id,
        )
        if mahsup_errors:
            session.rollback()
            return None, mahsup_errors
        fatura.reklamasyon_indirim_tutari = applied_discount
        fatura.kdv_tutari, fatura.genel_toplam = _compute_invoice_totals(
            ara_toplam, kdv_orani, fatura_tipi, applied_discount
        )
        session.flush()

    log_audit(
        session,
        modul="FATURA",
        islem_turu="OLUSTURMA",
        belge_kodu=fatura.fatura_no,
        gerekce=f"{fatura.fatura_tipi_etiketi} taslağı oluşturuldu ({cari.unvan})",
        sonraki={
            "fatura_no": fatura.fatura_no,
            "fatura_tipi": fatura.fatura_tipi,
            "cari": cari.unvan,
            "ara_toplam": fatura.ara_toplam,
            "kdv_tutari": fatura.kdv_tutari,
            "genel_toplam": fatura.genel_toplam,
            "para_birimi": fatura.para_birimi,
            "durum": fatura.durum,
        },
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{fatura.fatura_no}' fatura numarası zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Satış faturası kaydedilemedi."]
    return fatura, []


def update_sales_invoice(
    session: Session,
    fatura: Faturalar,
    form: dict[str, Any],
    *,
    lines: list[dict[str, Any]],
) -> tuple[Faturalar | None, list[str]]:
    """TASLAK durumundaki satış faturasını günceller."""
    locked_fatura = lock_for_update(session, Faturalar, fatura.id)
    if locked_fatura is None:
        return None, ["Satış faturası bulunamadı."]
    fatura = locked_fatura

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return None, [str(exc)]

    if fatura.durum != "TASLAK":
        return None, ["Yalnızca 'TASLAK' durumundaki satış faturaları düzenlenebilir."]

    errors: list[str] = []
    resolved_firma = fatura.firma_id

    fatura_tipi = code_upper(form.get("fatura_tipi") or fatura.fatura_tipi)
    if fatura_tipi not in FATURA_TIPI_KODLARI:
        errors.append("Geçerli bir fatura tipi seçiniz (SATIS_IHRACAT veya SATIS_YURTICI).")

    raw_cari_id = str(form.get("cari_id") or "").strip()
    cari = session.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        cari = None
        errors.append("Geçerli bir müşteri carisi seçiniz.")

    fatura_tarihi = fatura.fatura_tarihi
    tarih_gecerli = True
    raw_tarih = str(form.get("fatura_tarihi") or "").strip()
    if raw_tarih:
        try:
            fatura_tarihi = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz fatura tarihi formatı.")
            tarih_gecerli = False

    if tarih_gecerli and (
        fatura_tarihi.year != fatura.fatura_tarihi.year
        or fatura_tarihi.month != fatura.fatura_tarihi.month
    ):
        try:
            assert_kdv_donemi_acik(session, resolved_firma, fatura_tarihi)
        except KdvDonemKilitliError as exc:
            errors.append(str(exc))

    vade_tarihi: date | None = None
    raw_vade = str(form.get("vade_tarihi") or "").strip()
    if raw_vade:
        try:
            vade_tarihi = date.fromisoformat(raw_vade)
        except ValueError:
            errors.append("Geçersiz vade tarihi formatı.")

    para_birimi = code_upper(form.get("para_birimi") or fatura.para_birimi)
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz (USD, EUR, TRY).")

    if "gcb_id" in form:
        gcb = _resolve_gcb_for_invoice(session, form.get("gcb_id"), resolved_firma, errors)
    else:
        gcb = get_company_gcb(session, fatura.gcb_id, resolved_firma)

    switched_to_ihracat = fatura_tipi == "SATIS_IHRACAT" and fatura.kur_turu != "alis"
    kur, kur_turu = _resolve_fatura_kur(
        session,
        form,
        para_birimi,
        fatura_tarihi,
        errors,
        fatura_tipi=fatura_tipi,
        gcb=gcb,
        force_refetch=switched_to_ihracat,
    )

    if fatura_tipi == "SATIS_IHRACAT":
        kdv_orani = Decimal("0.00")
    else:
        raw_kdv = str(form.get("kdv_orani") if form.get("kdv_orani") is not None else "20").strip()
        try:
            kdv_orani = parse_decimal(raw_kdv or "0", decimals=2, allow_negative=False)
            if kdv_orani < Decimal("0.00") or kdv_orani > Decimal("100.00"):
                errors.append("KDV oranı %0 ile %100 arasında olmalıdır.")
        except ValueError as exc:
            errors.append(f"KDV Oranı: {exc}")
            kdv_orani = Decimal("0.00")

    siparis_id = int(form["siparis_id"]) if str(form.get("siparis_id") or "").isdigit() else None
    if siparis_id is not None:
        ord_snap = get_order_snapshot(session, siparis_id)
        if (
            ord_snap is None
            or ord_snap.get("firma_id") != resolved_firma
            or (cari is not None and ord_snap.get("cari_id") != cari.id)
        ):
            errors.append("Seçilen sipariş bulunamadı, aktif firmaya veya seçili cariye ait değil.")
            siparis_id = None
    sevkiyat_id = int(form["sevkiyat_id"]) if str(form.get("sevkiyat_id") or "").isdigit() else None
    if sevkiyat_id is not None:
        svk_snap = get_shipment_detail_for_invoice(session, sevkiyat_id)
        if (
            svk_snap is None
            or svk_snap.get("firma_id") != resolved_firma
            or (cari is not None and svk_snap.get("cari_id") != cari.id)
        ):
            errors.append("Seçilen sevkiyat bulunamadı, aktif firmaya veya seçili cariye ait değil.")
            sevkiyat_id = None
    gcb_id = gcb.id if gcb is not None else None

    parsed_lines: list[dict[str, Any]] = []
    seen_lot_ids: set[int] = set()
    for idx, ln in enumerate(lines or [], start=1):
        aciklama = str(ln.get("aciklama") or "").strip()
        if not aciklama:
            continue
        try:
            miktar = parse_decimal(ln.get("miktar"), decimals=3, allow_negative=False)
            birim_fiyat = parse_decimal(ln.get("birim_fiyat"), decimals=4, allow_negative=False)
            if miktar <= Decimal("0.000"):
                raise ValueError("Miktar sıfırdan büyük olmalıdır.")
            satir_tutari = (miktar * birim_fiyat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            raw_lot_id = str(ln.get("stok_lot_id") or "").strip()
            stok_lot_id = int(raw_lot_id) if raw_lot_id.isdigit() else None
            if stok_lot_id is not None:
                if stok_lot_id in seen_lot_ids:
                    raise ValueError("Aynı stok lotu aynı faturaya birden fazla kez eklenemez.")
                seen_lot_ids.add(stok_lot_id)
            parsed_lines.append(
                {
                    "sira_no": len(parsed_lines) + 1,
                    "stok_lot_id": stok_lot_id,
                    "stok_kodu": code_upper_opt(ln.get("stok_kodu")),
                    "aciklama": aciklama[:240],
                    "miktar": miktar,
                    "birim": code_upper(ln.get("birim") or "M2")[:16],
                    "birim_fiyat": birim_fiyat,
                    "satir_tutari": satir_tutari,
                }
            )
        except (ValueError, TypeError) as exc:
            errors.append(f"Fatura Satırı #{idx}: {exc}")

    if not parsed_lines:
        errors.append("Faturada en az bir geçerli satır kalemi bulunmalıdır.")

    if seen_lot_ids and sevkiyat_id is None:
        lot_map = get_lots_by_ids(session, seen_lot_ids)
        for lid in sorted(seen_lot_ids):
            linfo = lot_map.get(lid)
            if linfo is None:
                errors.append(f"Seçilen stok lotu (ID: {lid}) bulunamadı.")
            elif linfo.get("firma_id") is not None and linfo.get("firma_id") != resolved_firma:
                errors.append(f"Stok lotu ({linfo.get('display_code')}) aktif firmaya ait değil.")
            elif linfo.get("durum") in ("Sevk Edildi", "Tükendi (Kesildi)"):
                errors.append(
                    f"Stok lotu ({linfo.get('display_code')}) '{linfo.get('durum')}' durumunda olduğu için faturalanamaz."
                )

    if errors or cari is None:
        return None, errors

    ara_toplam = sum(
        (ln["satir_tutari"] for ln in parsed_lines),
        Decimal("0.00"),
    ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    kdv_tutari, genel_toplam = _compute_invoice_totals(ara_toplam, kdv_orani, fatura_tipi)

    fatura_no = code_upper_opt(form.get("fatura_no")) or fatura.fatura_no
    prev_total = fatura.genel_toplam

    banka_hesap_id: int | None = None
    raw_banka_id = str(form.get("banka_hesap_id") or "").strip()
    if raw_banka_id:
        if raw_banka_id.isdigit():
            banka_obj = session.get(KasaBanka, int(raw_banka_id))
            if (
                banka_obj is None
                or banka_obj.hesap_tipi != "Banka"
                or (banka_obj.firma_id is not None and banka_obj.firma_id != resolved_firma)
            ):
                return None, ["Seçilen banka hesabı aktif firmada geçerli bir banka hesabı değil."]
            banka_hesap_id = banka_obj.id
        else:
            return None, ["Geçersiz banka hesabı seçimi."]

    fatura.fatura_no = fatura_no[:40]
    fatura.fatura_tipi = fatura_tipi
    fatura.cari_id = cari.id
    fatura.siparis_id = siparis_id
    fatura.sevkiyat_id = sevkiyat_id
    fatura.gcb_id = gcb_id
    fatura.banka_hesap_id = banka_hesap_id
    fatura.fatura_tarihi = fatura_tarihi
    fatura.vade_tarihi = vade_tarihi
    fatura.para_birimi = para_birimi
    fatura.kur = kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    fatura.kur_turu = kur_turu
    fatura.ara_toplam = ara_toplam
    fatura.kdv_orani = kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    fatura.kdv_tutari = kdv_tutari
    fatura.genel_toplam = genel_toplam
    if fatura_tipi == "KUR_FARKI":
        fatura.kur_farkina_tabi = False
    elif "kur_farkina_tabi" in form or "kur_farkina_tabi_present" in form:
        fatura.kur_farkina_tabi = is_checked(form.get("kur_farkina_tabi"))
    if fatura_tipi != "SATIS_IHRAC_KAYITLI":
        fatura.ihrac_kayitli_ek_sure = False
    elif "ihrac_kayitli_ek_sure" in form or "ihrac_kayitli_ek_sure_present" in form:
        fatura.ihrac_kayitli_ek_sure = is_checked(form.get("ihrac_kayitli_ek_sure"))
    fatura.aciklama = tr_upper_opt(form.get("aciklama"))
    if "yukleme_limani" in form:
        fatura.yukleme_limani = normalize_port_input(session, form.get("yukleme_limani"))
    if "varis_limani" in form:
        fatura.varis_limani = normalize_port_input(session, form.get("varis_limani"))
    if "gtip_kodu" in form:
        fatura.gtip_kodu = normalize_gtip_input(form.get("gtip_kodu"))

    fatura.kalemler.clear()
    session.flush()
    for ln in parsed_lines:
        fatura.kalemler.append(FaturaKalemleri(**ln))
    session.flush()

    try:
        mahsup_selections = parse_mahsup_selections_from_form(form)
    except ValueError as exc:
        session.rollback()
        return None, [f"Reklamasyon Mahsubu: {exc}"]

    applied_discount, mahsup_errors = sync_target_reklamasyon_mahsuplari(
        session,
        firma_id=resolved_firma,
        hedef_tip="FATURA",
        hedef_id=fatura.id,
        hedef_no=fatura.fatura_no,
        cari_id=fatura.cari_id,
        para_birimi=fatura.para_birimi,
        tarih=fatura.fatura_tarihi,
        selections=mahsup_selections,
        max_applicable_total=ara_toplam,
    )
    if mahsup_errors:
        session.rollback()
        return None, mahsup_errors
    fatura.reklamasyon_indirim_tutari = applied_discount
    fatura.kdv_tutari, fatura.genel_toplam = _compute_invoice_totals(
        ara_toplam, kdv_orani, fatura_tipi, applied_discount
    )
    session.flush()

    log_audit(
        session,
        modul="FATURA",
        islem_turu="GUNCELLEME",
        belge_kodu=fatura.fatura_no,
        gerekce=f"Taslak satış faturası güncellendi ({cari.unvan})",
        onceki={"genel_toplam": prev_total},
        sonraki={"genel_toplam": fatura.genel_toplam, "satir_sayisi": len(parsed_lines)},
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{fatura.fatura_no}' fatura numarası zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Satış faturası güncellenemedi."]
    return fatura, []


def create_draft_invoice_from_shipment(
    session: Session,
    sevkiyat_id: int,
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[Faturalar | None, list[str]]:
    """Tamamlanmış (SEVK_EDILDI) sevkiyattan tek tıkla taslak satış faturası üretir."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    svk = get_shipment_detail_for_invoice(session, sevkiyat_id)
    if svk is None or (resolved_firma is not None and svk.get("firma_id") != resolved_firma):
        return None, ["Sevkiyat kaydı bulunamadı veya aktif firmaya ait değil."]
    if svk.get("durum") != "SEVK_EDILDI":
        return None, [
            f"Yalnızca 'SEVK_EDILDI' durumundaki sevkiyatlardan fatura kesilebilir (Mevcut: {svk.get('durum')})."
        ]

    satis_turu = str(svk.get("siparis_satis_turu") or "IHRACAT").upper()
    if satis_turu == "IHRACAT":
        fatura_tipi = "SATIS_IHRACAT"
    elif satis_turu == "IHRAC_KAYITLI":
        fatura_tipi = "SATIS_IHRAC_KAYITLI"
    else:
        fatura_tipi = "SATIS_YURTICI"
    kdv_orani = (
        Decimal("0.00")
        if fatura_tipi == "SATIS_IHRACAT"
        else Decimal(svk.get("siparis_kdv_orani") or Decimal("20.00"))
    )
    para_birimi = str(svk.get("siparis_para_birimi") or "USD").upper()
    raw_sip_kur = svk.get("siparis_tcmb_kuru")
    kur_str = (
        ""
        if fatura_tipi == "SATIS_IHRACAT"
        else (
            str(Decimal(raw_sip_kur))
            if raw_sip_kur is not None and Decimal(raw_sip_kur) > Decimal("0")
            else ""
        )
    )

    lines: list[dict[str, Any]] = []
    for it in svk.get("kalemler", []):
        yuzey = f" ({it['yuzey_islemi']})" if it.get("yuzey_islemi") else ""
        bnd = f" [BND:{it['bundle_no']}]" if it.get("bundle_no") else ""
        lines.append(
            {
                "stok_lot_id": str(it["stok_lot_id"]) if it.get("stok_lot_id") else "",
                "stok_kodu": it.get("display_code"),
                "aciklama": f"{it.get('kategori', 'PLAKA')} - {it.get('cinsi', '-')}{yuzey}{bnd}",
                "miktar": str(it.get("miktar_m2") or Decimal("0.000")),
                "birim": "M2",
                "birim_fiyat": str(it.get("birim_fiyat") or Decimal("0.0000")),
            }
        )

    konteyner = svk.get("konteyner_no") or svk.get("arac_plaka") or ""
    note = f"SEVKİYAT: {svk['sevkiyat_no']}" + (f" • KONTEYNER: {konteyner}" if konteyner else "")

    return create_sales_invoice(
        session,
        {
            "fatura_tipi": fatura_tipi,
            "cari_id": str(svk["cari_id"]),
            "siparis_id": str(svk["siparis_id"]) if svk.get("siparis_id") else "",
            "sevkiyat_id": str(svk["id"]),
            "gcb_id": str(svk["gcb_id"]) if svk.get("gcb_id") else "",
            "fatura_tarihi": date.today().isoformat(),
            "para_birimi": para_birimi,
            "kur": kur_str,
            "kur_turu": "alis" if fatura_tipi == "SATIS_IHRACAT" else "satis",
            "kdv_orani": str(kdv_orani),
            "aciklama": note,
        },
        lines=lines,
        firma_id=int(svk["firma_id"]),
        user_id=user_id,
    )


def approve_sales_invoice(
    session: Session,
    fatura: Faturalar,
    *,
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Satış faturasını ONAYLANDI yapar, cari borç işler ve doğrudan stoktan kesildiyse lotları Sevk Edildi yapar."""
    locked_fatura = lock_for_update(session, Faturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Satış faturası kaydı bulunamadı."]
    fatura = locked_fatura

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    if fatura.durum != "TASLAK":
        return False, [
            f"Yalnızca 'TASLAK' durumundaki faturalar onaylanabilir (Mevcut: {fatura.durum})."
        ]
    if Decimal(fatura.genel_toplam or Decimal("0.00")) <= Decimal("0.00"):
        return False, ["Genel toplamı sıfır olan bir fatura onaylanamaz."]

    direct_lot_ids: list[int] = []
    if fatura.sevkiyat_id is None:
        direct_lot_ids = sorted({int(k.stok_lot_id) for k in fatura.kalemler if k.stok_lot_id})
        if direct_lot_ids:
            lot_map = get_lots_by_ids(session, set(direct_lot_ids))
            lot_errors: list[str] = []
            for lid in direct_lot_ids:
                linfo = lot_map.get(lid)
                if linfo is None:
                    lot_errors.append(f"Faturaya bağlı stok lotu (ID: {lid}) bulunamadı.")
                elif linfo.get("firma_id") is not None and linfo.get("firma_id") != fatura.firma_id:
                    lot_errors.append(
                        f"Stok lotu ({linfo.get('display_code')}) aktif firmaya ait değil."
                    )
                elif linfo.get("durum") in ("Sevk Edildi", "Tükendi (Kesildi)"):
                    lot_errors.append(
                        f"Stok lotu ({linfo.get('display_code')}) zaten '{linfo.get('durum')}' durumunda; tekrar satılamaz."
                    )
            if lot_errors:
                return False, lot_errors

    cari_obj = session.get(Cariler, fatura.cari_id)
    cari_unvan = cari_obj.unvan if cari_obj is not None else f"Cari #{fatura.cari_id}"

    try:
        pb = (fatura.para_birimi or "TRY").upper()
        if pb == "TRY":
            fatura_kur = Decimal("1.0000")
        else:
            fatura_kur = (
                Decimal(fatura.kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
                if fatura.kur is not None
                else Decimal("0.0000")
            )
            if fatura_kur <= Decimal("0.0000"):
                raise ValueError(
                    f"Satış faturası {fatura.fatura_no} ({pb}) için geçerli bir kur değeri tanımlı olmalıdır."
                )

        ch_tip = "KUR_FARKI_BORC" if fatura.fatura_tipi == "KUR_FARKI" else "SATIS_FATURASI"
        hareket = create_cari_hareket(
            session,
            firma_id=fatura.firma_id,
            cari_id=fatura.cari_id,
            tarih=fatura.fatura_tarihi,
            hareket_tipi=ch_tip,
            islem_alt_tipi=ch_tip,
            yon="BORC",
            belge_no=fatura.fatura_no,
            aciklama=f"{fatura.fatura_no} - {fatura.fatura_tipi_etiketi}",
            para_birimi=fatura.para_birimi,
            borc=Decimal(fatura.genel_toplam).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            alacak=Decimal("0.00"),
            kur_degeri=fatura_kur,
            vade_tarihi=fatura.vade_tarihi,
            kaynak_modul="fatura",
            kaynak_id=fatura.id,
            kur_farkina_tabi=bool(fatura.kur_farkina_tabi and fatura.fatura_tipi != "KUR_FARKI"),
            kur_farki_islendi=(fatura.fatura_tipi == "KUR_FARKI"),
            olusturan_id=user_id,
        )
        fatura.cari_hareket_id = hareket.id
        fatura.durum = "ONAYLANDI"

        # Reklamasyon kredisi kullanıldıysa, daha önce işlenen ALACAK kredisini dengelemek için mahsup kaydı yaz
        rek_ind = Decimal(fatura.reklamasyon_indirim_tutari or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if rek_ind > Decimal("0.00"):
            create_cari_hareket(
                session,
                firma_id=fatura.firma_id,
                cari_id=fatura.cari_id,
                tarih=fatura.fatura_tarihi,
                hareket_tipi="REKLAMASYON_KULLANIM",
                islem_alt_tipi="REKLAMASYON_KULLANIM",
                yon="BORC",
                belge_no=fatura.fatura_no,
                aciklama=f"{fatura.fatura_no} - Reklamasyon Kredisi Mahsubu",
                para_birimi=fatura.para_birimi,
                borc=rek_ind,
                alacak=Decimal("0.00"),
                kur_degeri=fatura_kur,
                bagli_fatura_id=fatura.id,
                kaynak_modul="fatura_reklamasyon",
                kaynak_id=fatura.id,
                kur_farkina_tabi=False,
                olusturan_id=user_id,
            )

        # Sevkiyat bağlantısı olmadan doğrudan stoktan kesilen fatura -> bağlı lotları kilit altında kontrol edip Sevk Edildi yap + StokHareketi yaz
        for lid in direct_lot_ids:
            update_lot_status_and_record_movement(
                session,
                lot_id=lid,
                new_status="Sevk Edildi",
                hareket_tipi="SATIS_FATURASI_CIKIS",
                tarih=fatura.fatura_tarihi,
                belge_no=fatura.fatura_no,
                aciklama=f"SATIŞ FATURASI ÇIKIŞI ({fatura.fatura_no}) — {cari_unvan}"[:300],
                disallow_statuses=("Sevk Edildi", "Tükendi (Kesildi)"),
            )

        log_audit(
            session,
            modul="FATURA",
            islem_turu="ONAY",
            belge_kodu=fatura.fatura_no,
            gerekce=f"Satış faturası onaylandı ve müşteri carisine {fatura.genel_toplam} {fatura.para_birimi} borç işlendi",
            onceki={"durum": "TASLAK"},
            sonraki={
                "durum": "ONAYLANDI",
                "cari_hareket_id": hareket.id,
                "genel_toplam": fatura.genel_toplam,
                "para_birimi": fatura.para_birimi,
                "sevk_edilen_lot_ids": direct_lot_ids,
            },
            firma_id=fatura.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Fatura onayı kaydedilemedi."]
    return True, []


def cancel_sales_invoice(
    session: Session,
    fatura: Faturalar,
    *,
    gerekce: str,
) -> tuple[bool, list[str]]:
    """Satış faturasını zorunlu gerekçeyle iptal eder; onaylıysa bağlı cari borç ve doğrudan stok çıkışlarını geri alır."""
    locked_fatura = lock_for_update(session, Faturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Satış faturası kaydı bulunamadı."]
    fatura = locked_fatura

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]
    if fatura.durum == "İPTAL":
        return False, ["Bu fatura zaten İPTAL durumundadır."]

    paid_amount = get_invoice_paid_amount(session, fatura.id)
    if paid_amount > Decimal("0.00"):
        return False, [
            f"Bu satış faturasına bağlı aktif tahsilat/kapama ({paid_amount} {fatura.para_birimi}) bulunduğu için "
            "doğrudan iptal edilemez. Önce bağlı tahsilatları iptal ediniz."
        ]

    if fatura.sevkiyat_id is not None:
        return False, [
            "Bu satış faturası bir sevkiyata bağlı olduğu için doğrudan iptal edilemez. "
            "Önce ilgili sevkiyatın ve lot çıkışlarının geri alınması gerekmektedir."
        ]

    active_iade_no = session.scalar(
        select(SatisIadeleri.iade_no)
        .where(
            SatisIadeleri.firma_id == fatura.firma_id,
            SatisIadeleri.kaynak_fatura_id == fatura.id,
            SatisIadeleri.durum != "IPTAL",
        )
        .limit(1)
    )
    if active_iade_no is not None:
        return False, [
            f"Bu satış faturasına bağlı aktif satıştan iade ({active_iade_no}) bulunduğu için iptal edilemez. "
            "Önce bağlı iade kaydını iptal ediniz."
        ]

    active_rek_no = session.scalar(
        select(Reklamasyonlar.reklamasyon_no)
        .where(
            Reklamasyonlar.firma_id == fatura.firma_id,
            Reklamasyonlar.kaynak_fatura_id == fatura.id,
            Reklamasyonlar.uygulama_tipi == "FATURADAN_DUS",
            Reklamasyonlar.durum != "IPTAL",
        )
        .limit(1)
    )
    if active_rek_no is not None:
        return False, [
            f"Bu satış faturasına bağlı aktif 'Faturadan Düş' reklamasyonu ({active_rek_no}) bulunduğu için iptal edilemez. "
            "Önce bağlı reklamasyon kaydını iptal ediniz."
        ]

    active_konsinye_no = session.scalar(
        select(KonsinyeKayitlari.konsinye_no)
        .where(
            KonsinyeKayitlari.firma_id == fatura.firma_id,
            KonsinyeKayitlari.kaynak_fatura_id == fatura.id,
            KonsinyeKayitlari.durum != "IPTAL",
        )
        .limit(1)
    )
    if active_konsinye_no is not None:
        return False, [
            f"Bu satış faturasına bağlı aktif konsinye kaydı ({active_konsinye_no}) bulunduğu için iptal edilemez. "
            "Önce bağlı konsinye kaydını iptal ediniz."
        ]

    prev_durum = fatura.durum
    restored_lot_ids: list[int] = []
    try:
        cancelled_ch_id = None
        if fatura.cari_hareket_id is not None:
            cancel_cari_hareket(session, fatura.cari_hareket_id)
            cancelled_ch_id = fatura.cari_hareket_id

        # Reklamasyon kredisi mahsup cari hareketlerini ve mahsup kayıtlarını geri al
        rek_ch_rows = session.scalars(
            select(CariHareketleri).where(
                CariHareketleri.kaynak_modul == "fatura_reklamasyon",
                CariHareketleri.kaynak_id == fatura.id,
                CariHareketleri.aktif.is_(True),
            )
        ).all()
        for rch in rek_ch_rows:
            cancel_cari_hareket(session, rch.id)
        release_target_reklamasyon_mahsuplari(
            session,
            hedef_tip="FATURA",
            hedef_id=fatura.id,
        )
        fatura.reklamasyon_indirim_tutari = Decimal("0.00")

        # Doğrudan stoktan onaylanmış fatura iptalinde Sevk Edildi lotları tekrar Stokta durumuna döndür
        if prev_durum == "ONAYLANDI" and fatura.sevkiyat_id is None:
            direct_lot_ids = sorted({int(k.stok_lot_id) for k in fatura.kalemler if k.stok_lot_id})
            if direct_lot_ids:
                lot_map = get_lots_by_ids(session, set(direct_lot_ids))
                for lid in direct_lot_ids:
                    linfo = lot_map.get(lid)
                    if linfo is not None and linfo.get("durum") == "Sevk Edildi":
                        update_lot_status_and_record_movement(
                            session,
                            lot_id=lid,
                            new_status="Stokta",
                            hareket_tipi="SATIS_FATURASI_IPTAL",
                            tarih=date.today(),
                            belge_no=fatura.fatura_no,
                            aciklama=f"SATIŞ FATURASI İPTALİ ({fatura.fatura_no}): {tr_upper(clean_reason)}"[:300],
                        )
                        restored_lot_ids.append(lid)

        fatura.durum = "İPTAL"
        note = f"İPTAL GEREKÇESİ: {tr_upper(clean_reason)}"
        fatura.aciklama = f"{fatura.aciklama} | {note}" if fatura.aciklama else note

        log_audit(
            session,
            modul="FATURA",
            islem_turu="IPTAL",
            belge_kodu=fatura.fatura_no,
            gerekce=clean_reason,
            onceki={"durum": prev_durum, "cari_hareket_id": cancelled_ch_id},
            sonraki={
                "durum": "İPTAL",
                "cari_hareket_iptal": bool(cancelled_ch_id),
                "iade_edilen_lot_ids": restored_lot_ids,
            },
            firma_id=fatura.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Fatura iptal edilemedi."]
    return True, []


def delete_sales_invoice(
    session: Session,
    fatura: Faturalar,
    *,
    gerekce: str = "",
) -> tuple[bool, list[str]]:
    """Yalnızca TASLAK durumundaki satış faturasını kalıcı siler (ONAYLANDI/KESILDI/İPTAL belgelerde ve kilitli KDV döneminde engellenir)."""
    locked_fatura = lock_for_update(session, Faturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Satış faturası bulunamadı."]
    fatura = locked_fatura

    if fatura.durum != "TASLAK" or fatura.cari_hareket_id is not None:
        if fatura.durum in ("İPTAL", "IPTAL"):
            return False, [
                "İptal edilmiş satış faturası ve ekleri VUK muhafaza ve sıra numarası bütünlüğü gereği fiziksel olarak silinemez; yalnızca TASLAK kayıtlar silinebilir."
            ]
        return False, [
            "Onaylı veya kesilmiş satış faturası doğrudan silinemez; yalnızca hiç onaylanmamış TASLAK kayıtlar silinebilir."
        ]

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    fatura_no = fatura.fatura_no
    firma_id = fatura.firma_id
    prev_snapshot = {
        "fatura_id": fatura.id,
        "fatura_no": fatura.fatura_no,
        "durum": fatura.durum,
        "genel_toplam": fatura.genel_toplam,
        "para_birimi": fatura.para_birimi,
    }

    release_target_reklamasyon_mahsuplari(
        session,
        hedef_tip="FATURA",
        hedef_id=fatura.id,
    )
    deleted_ekler, paths_to_unlink = stage_delete_attachments_for_source(
        session,
        firma_id=firma_id,
        kaynak_tip="FATURA",
        kaynak_id=fatura.id,
    )
    session.delete(fatura)
    clean_reason = (gerekce or "").strip()
    log_audit(
        session,
        modul="FATURA",
        islem_turu="SILME",
        belge_kodu=fatura_no,
        gerekce=f"Satış faturası kalıcı silindi{': ' + clean_reason if clean_reason else ''}",
        onceki=prev_snapshot,
        sonraki={"silinen_ekler": deleted_ekler},
        firma_id=firma_id,
    )
    session.flush()
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Satış faturası silinemedi."]
    if paths_to_unlink:
        unlink_attachment_files(paths_to_unlink)
    return True, []


def toggle_ihrac_kayitli_ek_sure(
    session: Session,
    fatura: Faturalar,
    *,
    ek_sure: bool | None = None,
) -> tuple[bool, list[str]]:
    """İhraç kayıtlı (3065/11-1c) satış faturasında +90 gün vergi dairesi ek süre bayrağını günceller."""
    locked_fatura = lock_for_update(session, Faturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Fatura bulunamadı."]
    fatura = locked_fatura
    if fatura.fatura_tipi != "SATIS_IHRAC_KAYITLI":
        return False, ["Yalnızca İhraç Kayıtlı (3065/11-1c) faturalara +90 gün ek süre tanımlanabilir."]
    new_flag = (not bool(fatura.ihrac_kayitli_ek_sure)) if ek_sure is None else bool(ek_sure)
    fatura.ihrac_kayitli_ek_sure = new_flag
    log_audit(
        session,
        modul="FATURA",
        islem_turu="GUNCELLEME",
        belge_kodu=fatura.fatura_no,
        gerekce=(
            "İhraç kayıtlı faturaya +90 gün ek süre (toplam 180 gün) tanımlandı"
            if new_flag
            else "İhraç kayıtlı fatura +90 gün ek süre bayrağı kaldırıldı"
        ),
        sonraki={"ihrac_kayitli_ek_sure": new_flag},
        firma_id=fatura.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Ek süre bayrağı güncellenemedi."]
    return True, []


def get_fatura_detail(session: Session, fatura_id: int) -> dict[str, Any] | None:
    fatura = session.scalar(
        select(Faturalar)
        .options(
            joinedload(Faturalar.firma),
            joinedload(Faturalar.cari),
            joinedload(Faturalar.gcb),
            joinedload(Faturalar.banka_hesabi),
            joinedload(Faturalar.olusturan),
            joinedload(Faturalar.kalemler),
        )
        .where(Faturalar.id == fatura_id)
    )
    if fatura is None:
        return None
    siparis = get_order_snapshot(session, fatura.siparis_id) if fatura.siparis_id else None
    sevkiyat = (
        get_shipment_detail_for_invoice(session, fatura.sevkiyat_id)
        if fatura.sevkiyat_id
        else None
    )
    mahsuplar = list_mahsuplar_for_target(
        session,
        hedef_tip="FATURA",
        hedef_id=fatura.id,
    )
    fatura_pb = (fatura.para_birimi or "TRY").strip().upper()
    raw_fatura_kur = fatura.kur
    fatura_kur_val = Decimal(raw_fatura_kur) if raw_fatura_kur is not None else Decimal("0.0000")
    if fatura_pb != "TRY" and fatura_kur_val <= Decimal("0.0000"):
        raise ValueError(
            f"Fatura {fatura.fatura_no} ({fatura_pb}) için geçerli döviz kuru bulunamadı."
        )
    if fatura_pb == "TRY" and fatura_kur_val <= Decimal("0.0000"):
        fatura_kur_val = Decimal("1.0000")
    gcb_kur_farki = (
        calculate_invoice_gcb_kur_farki_info(
            doviz_tutari=Decimal(fatura.ara_toplam or Decimal("0.00")),
            fatura_para_birimi=fatura.para_birimi,
            fatura_kuru=fatura_kur_val,
            gcb_doviz=fatura.gcb.doviz,
            gcb_kapanis_kuru=fatura.gcb.kapanis_kuru,
        )
        if fatura.gcb is not None
        else None
    )
    is_ihrac_kayitli = fatura.fatura_tipi == "SATIS_IHRAC_KAYITLI" or (
        siparis is not None and str(siparis.get("satis_turu") or "").upper() == "IHRAC_KAYITLI"
    )
    ihrac_kayitli_sure = (
        compute_ihrac_kayitli_sure_bilgisi(
            fatura.fatura_tarihi,
            fiili_ihrac_tarihi=fatura.gcb.fiili_ihrac_tarihi if fatura.gcb is not None else None,
            ek_sure=bool(fatura.ihrac_kayitli_ek_sure),
            gcb_durum=fatura.gcb.durum if fatura.gcb is not None else None,
        )
        if is_ihrac_kayitli
        else None
    )
    return {
        "fatura": fatura,
        "siparis": siparis,
        "sevkiyat": sevkiyat,
        "gcb": fatura.gcb,
        "gcb_kur_farki": gcb_kur_farki,
        "ihrac_kayitli_sure": ihrac_kayitli_sure,
        "reklamasyon_mahsuplari": mahsuplar,
        "reklamasyon_indirim_satirlari_tr": build_mahsup_display_rows(
            mahsuplar, fatura.para_birimi, lang="tr"
        ),
        "reklamasyon_indirim_satirlari_en": build_mahsup_display_rows(
            mahsuplar, fatura.para_birimi, lang="en"
        ),
    }


def build_prefill_from_source(
    session: Session,
    *,
    sevkiyat_id: int | None = None,
    siparis_id: int | None = None,
    firma_id: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Yeni fatura formunu seçilen sevkiyat veya siparişten ön-doldurur."""
    if sevkiyat_id:
        svk = get_shipment_detail_for_invoice(session, sevkiyat_id)
        if svk and (firma_id is None or svk.get("firma_id") == firma_id):
            satis_turu = str(svk.get("siparis_satis_turu") or "IHRACAT").upper()
            if satis_turu == "IHRACAT":
                ftip = "SATIS_IHRACAT"
            elif satis_turu == "IHRAC_KAYITLI":
                ftip = "SATIS_IHRAC_KAYITLI"
            else:
                ftip = "SATIS_YURTICI"
            kdv = (
                "0"
                if ftip == "SATIS_IHRACAT"
                else str(int(Decimal(svk.get("siparis_kdv_orani") or Decimal("20"))))
            )
            lines = [
                {
                    "stok_lot_id": str(it["stok_lot_id"]) if it.get("stok_lot_id") else "",
                    "stok_kodu": it.get("display_code") or "",
                    "aciklama": f"{it.get('kategori', 'PLAKA')} - {it.get('cinsi', '-')}",
                    "miktar": str(it.get("miktar_m2") or "0").replace(".", ","),
                    "birim": "M2",
                    "birim_fiyat": str(it.get("birim_fiyat") or "0").replace(".", ","),
                }
                for it in svk.get("kalemler", [])
            ]
            return (
                {
                    "fatura_tipi": ftip,
                    "cari_id": str(svk["cari_id"]),
                    "siparis_id": str(svk["siparis_id"]) if svk.get("siparis_id") else "",
                    "sevkiyat_id": str(svk["id"]),
                    "gcb_id": str(svk["gcb_id"]) if svk.get("gcb_id") else "",
                    "para_birimi": str(svk.get("siparis_para_birimi") or "USD").upper(),
                    "kur": (
                        ""
                        if ftip == "SATIS_IHRACAT"
                        else (
                            str(svk["siparis_tcmb_kuru"]).replace(".", ",")
                            if svk.get("siparis_tcmb_kuru")
                            else ""
                        )
                    ),
                    "kur_turu": "alis" if ftip == "SATIS_IHRACAT" else "satis",
                    "kdv_orani": kdv,
                    "aciklama": f"SEVKİYAT: {svk['sevkiyat_no']}",
                },
                lines,
            )

    if siparis_id:
        ord_d = get_order_detail_for_shipment(session, siparis_id)
        if ord_d and (firma_id is None or ord_d.get("firma_id") == firma_id):
            satis_turu = str(ord_d.get("satis_turu") or "IHRACAT").upper()
            if satis_turu == "IHRACAT":
                ftip = "SATIS_IHRACAT"
            elif satis_turu == "IHRAC_KAYITLI":
                ftip = "SATIS_IHRAC_KAYITLI"
            else:
                ftip = "SATIS_YURTICI"
            kdv = (
                "0"
                if ftip == "SATIS_IHRACAT"
                else str(int(Decimal(ord_d.get("kdv_orani") or Decimal("20"))))
            )
            lines = [
                {
                    "stok_kodu": "",
                    "aciklama": k["aciklama"],
                    "miktar": str(k["miktar"]).replace(".", ","),
                    "birim": k["birim"],
                    "birim_fiyat": str(k["birim_fiyat"]).replace(".", ","),
                }
                for k in ord_d.get("kalemler", [])
            ]
            return (
                {
                    "fatura_tipi": ftip,
                    "cari_id": str(ord_d["cari_id"]),
                    "siparis_id": str(ord_d["id"]),
                    "sevkiyat_id": "",
                    "gcb_id": "",
                    "para_birimi": str(ord_d.get("para_birimi") or "USD").upper(),
                    "kur": (
                        ""
                        if ftip == "SATIS_IHRACAT"
                        else (
                            str(ord_d["tcmb_kuru"]).replace(".", ",")
                            if ord_d.get("tcmb_kuru")
                            else ""
                        )
                    ),
                    "kur_turu": "alis" if ftip == "SATIS_IHRACAT" else "satis",
                    "kdv_orani": kdv,
                    "aciklama": f"SİPARİŞ: {ord_d['siparis_no']}",
                },
                lines,
            )

    return {}, []


def search_fatura_for_global_search(
    session: Session,
    query: str,
    firma_id: int | None = None,
) -> dict[str, Any] | None:
    matches = list_faturalar(session, q=query, firma_id=firma_id)[:10]
    if not matches:
        return None
    rows = []
    for f in matches:
        cari_ad = f.cari.unvan if f.cari else "-"
        rows.append(
            {
                "code": f.fatura_no,
                "title": f"{cari_ad} • {f.genel_toplam} {f.para_birimi}",
                "subtitle": f"{f.fatura_tipi_etiketi} • {f.durum_etiketi}",
                "endpoint": "fatura.fatura_detail",
                "params": {"fatura_id": f.id},
            }
        )
    return {"title": "Satış Faturaları", "rows": rows}
