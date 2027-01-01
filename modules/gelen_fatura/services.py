"""Gelen Faturalar (Alış Faturaları & Gider Onayı) iş kuralları, KDV/Tevkifat ve cari entegrasyonu."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import cancel_cari_hareket, create_cari_hareket
from core.attachments import (
    stage_delete_attachments_for_source,
    unlink_attachment_files,
)
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import lock_for_update, safe_commit
from core.inventory import get_order_snapshot, get_shipment_detail_for_invoice
from core.kdv import (
    KdvDonemKilitliError,
    assert_kdv_donemi_acik,
    get_gelen_fatura_dagitilan_kdv_toplami,
)
from core.kmh_gecmis import validate_gecmis_tarihli_cikis
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    CariHareketleri,
    Cariler,
    KasaBanka,
    KasaBankaHareketleri,
    KdvOranlari,
    TevkifatOranlari,
)
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date
from core.utils import (
    code_upper,
    code_upper_opt,
    format_tr_number,
    is_checked,
    parse_decimal,
    tr_upper,
    tr_upper_opt,
)
from modules.gelen_fatura.models import (
    GELEN_FATURA_DURUM_KODLARI,
    GIDER_TIPI_KODLARI,
    GelenFaturalar,
)


def parse_tevkifat_fraction(raw: str | None) -> tuple[str | None, Decimal]:
    """Tevkifat kesir kodunu (ör. '5/10', '7/10', '9/10') kesin Decimal orana çevirir.

    Geçersiz formatta ValueError yükseltir; boş değerde (None, Decimal('0')) döndürür.
    """
    text = (raw or "").strip()
    if not text or text in ("0", "0/10", "YOK", "-"):
        return None, Decimal("0")

    if "/" not in text:
        raise ValueError("Tevkifat oranı 'pay/payda' kesir biçiminde olmalıdır (ör. 5/10, 7/10).")

    parts = text.split("/", 1)
    try:
        pay = int(parts[0].strip())
        payda = int(parts[1].strip())
    except ValueError as exc:
        raise ValueError("Tevkifat kesir değeri tam sayı olmalıdır (ör. 5/10).") from exc

    if payda <= 0 or pay < 0 or pay > payda:
        raise ValueError("Tevkifat kesri 0 ile 1 arasında olmalıdır (ör. 2/10 – 9/10).")
    if pay == 0:
        return None, Decimal("0")

    return f"{pay}/{payda}", Decimal(pay) / Decimal(payda)


def calculate_incoming_invoice_totals(
    *,
    matrah: Decimal,
    kdv_orani: Decimal,
    tevkifat_orani: str | None = None,
) -> dict[str, Any]:
    """Alış faturası için KDV, Tevkifat ve Tedarikçiye Ödenecek Genel Toplam hesaplar (saf Decimal).

    - ``kdv_tutari = round(matrah * kdv_orani / 100, 2)``
    - ``tevkifat_tutari = round(kdv_tutari * (pay / payda), 2)``
    - ``genel_toplam = matrah + kdv_tutari - tevkifat_tutari`` (tedarikçi carisine ALACAK yazılan tutar)
    """
    if isinstance(matrah, float) or not isinstance(matrah, Decimal):
        raise TypeError("Matrah kesinlikle Decimal olmalıdır.")
    if isinstance(kdv_orani, float) or not isinstance(kdv_orani, Decimal):
        raise TypeError("KDV oranı kesinlikle Decimal olmalıdır.")

    matrah_q = matrah.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    kdv_oran_q = kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if matrah_q <= Decimal("0.00"):
        raise ValueError("Matrah sıfırdan büyük olmalıdır.")
    if kdv_oran_q < Decimal("0.00") or kdv_oran_q > Decimal("100.00"):
        raise ValueError("KDV oranı %0 ile %100 arasında olmalıdır.")

    kdv_tutari = (matrah_q * kdv_oran_q / Decimal("100")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    tev_code, tev_ratio = parse_tevkifat_fraction(tevkifat_orani)
    if kdv_tutari == Decimal("0.00") or tev_code is None:
        tev_code = None
        tevkifat_tutari = Decimal("0.00")
    else:
        tevkifat_tutari = (kdv_tutari * tev_ratio).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    genel_toplam = (matrah_q + kdv_tutari - tevkifat_tutari).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    return {
        "matrah": matrah_q,
        "kdv_orani": kdv_oran_q,
        "kdv_tutari": kdv_tutari,
        "tevkifat_orani": tev_code,
        "tevkifat_tutari": tevkifat_tutari,
        "genel_toplam": genel_toplam,
    }


def list_supplier_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    """Aktif firmaya ait aktif tedarikçi/üretici/diğer carileri (tedarikçiler üstte) döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    rows = list(session.scalars(stmt).all())
    rows.sort(
        key=lambda c: (
            0
            if any(r in (c.cari_tipi or "") for r in ("TEDARİKÇİ", "ÜRETİCİ", "DİĞER"))
            else 1,
            c.unvan or "",
        )
    )
    return rows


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


def list_gelen_faturalar(
    session: Session,
    *,
    firma_id: int | None = None,
    q: str = "",
    durum: str = "",
    gider_tipi: str = "",
    para_birimi: str = "",
    cari_id: int | None = None,
    baslangic: str = "",
    bitis: str = "",
) -> list[GelenFaturalar]:
    """Filtrelenmiş gelen fatura (alış & gider) listesini yeniden eskiye döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = (
        select(GelenFaturalar)
        .options(
            joinedload(GelenFaturalar.cari),
            joinedload(GelenFaturalar.olusturan),
            joinedload(GelenFaturalar.onaylayan),
        )
        .outerjoin(Cariler, Cariler.id == GelenFaturalar.cari_id)
    )
    if resolved_firma is not None:
        stmt = stmt.where(GelenFaturalar.firma_id == resolved_firma)
    if durum and durum.strip().upper() in GELEN_FATURA_DURUM_KODLARI:
        stmt = stmt.where(GelenFaturalar.durum == durum.strip().upper())
    if gider_tipi and gider_tipi.strip().upper() in GIDER_TIPI_KODLARI:
        stmt = stmt.where(GelenFaturalar.gider_tipi == gider_tipi.strip().upper())
    if para_birimi and para_birimi.strip().upper() in PARA_BIRIMLERI:
        stmt = stmt.where(GelenFaturalar.para_birimi == para_birimi.strip().upper())
    if cari_id:
        stmt = stmt.where(GelenFaturalar.cari_id == cari_id)
    if baslangic:
        try:
            stmt = stmt.where(GelenFaturalar.fatura_tarihi >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(GelenFaturalar.fatura_tarihi <= date.fromisoformat(bitis))
        except ValueError:
            pass
    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                GelenFaturalar.fatura_no.ilike(like_raw),
                GelenFaturalar.aciklama.ilike(like_raw),
                Cariler.unvan.ilike(like_raw),
                Cariler.cari_kodu.ilike(like_raw),
                func.upper(GelenFaturalar.fatura_no).like(like_up),
                func.upper(Cariler.unvan).like(like_up),
            )
        )

    stmt = stmt.order_by(desc(GelenFaturalar.fatura_tarihi), desc(GelenFaturalar.id))
    return list(session.scalars(stmt).unique().all())


def summarize_gelen_faturalar_kdv(records: list[GelenFaturalar]) -> dict[str, Any]:
    """Listelenen (dönem/filtre bazlı) gelen faturalar için KDV, Tevkifat ve Alış/Gider özeti üretir.

    Yalnızca onaylanmış ve ödenmiş (ONAYLANDI, ODENDI) faturalar mali toplamlara dahil edilir;
    TASLAK ve IPTAL kayıtlar hariç tutulur. Dövizli faturalar fatura kuru üzerinden TRY karşılığına da toplanır.
    """
    toplam_count = len(records)
    taslak_count = sum(1 for r in records if r.durum == "TASLAK")
    onayli_count = sum(1 for r in records if r.durum == "ONAYLANDI")
    odendi_count = sum(1 for r in records if r.durum == "ODENDI")
    iptal_count = sum(1 for r in records if r.durum == "IPTAL")

    indirilecek_kdv_try = Decimal("0.00")
    tevkifat_try = Decimal("0.00")
    toplam_alis_try = Decimal("0.00")
    matrah_try = Decimal("0.00")

    kdv_by_pb: dict[str, Decimal] = {}
    tevkifat_by_pb: dict[str, Decimal] = {}
    alis_by_pb: dict[str, Decimal] = {}

    for r in records:
        if r.durum not in ("ONAYLANDI", "KISMI_ODENDI", "ODENDI"):
            continue
        pb = (r.para_birimi or "TRY").upper()
        if pb == "TRY":
            kur = Decimal("1.0000")
        else:
            if r.kur is None:
                raise ValueError(
                    f"{r.fatura_no or r.id} numaralı {pb} faturası için geçerli döviz kuru tanımlı değil."
                )
            kur = Decimal(r.kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            if kur <= Decimal("0.0000"):
                raise ValueError(
                    f"{r.fatura_no or r.id} numaralı {pb} faturası için geçersiz döviz kuru: {kur}."
                )
        matrah_val = Decimal(r.matrah or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        kdv_val = Decimal(r.kdv_tutari or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        tev_val = Decimal(r.tevkifat_tutari or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        gt_val = Decimal(r.genel_toplam or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

        kdv_by_pb[pb] = (kdv_by_pb.get(pb, Decimal("0.00")) + kdv_val).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        tevkifat_by_pb[pb] = (tevkifat_by_pb.get(pb, Decimal("0.00")) + tev_val).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        alis_by_pb[pb] = (alis_by_pb.get(pb, Decimal("0.00")) + gt_val).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

        matrah_try = (matrah_try + (matrah_val * kur)).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        indirilecek_kdv_try = (indirilecek_kdv_try + (kdv_val * kur)).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        tevkifat_try = (tevkifat_try + (tev_val * kur)).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        toplam_alis_try = (toplam_alis_try + (gt_val * kur)).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    return {
        "toplam_count": toplam_count,
        "taslak_count": taslak_count,
        "onayli_count": onayli_count,
        "odendi_count": odendi_count,
        "iptal_count": iptal_count,
        "matrah_try": matrah_try,
        "indirilecek_kdv_try": indirilecek_kdv_try,
        "tevkifat_try": tevkifat_try,
        "toplam_alis_try": toplam_alis_try,
        "kdv_by_pb": kdv_by_pb,
        "tevkifat_by_pb": tevkifat_by_pb,
        "alis_by_pb": alis_by_pb,
    }


def get_gelen_fatura_kpi_summary(
    session: Session,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    """Launchpad Tile ve Hub özetleri için aktif firma gelen fatura sayıları."""
    rows = list_gelen_faturalar(session, firma_id=firma_id)
    return summarize_gelen_faturalar_kdv(rows)


def _validate_and_parse_form(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None,
) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    if firma_id is None:
        return None, ["Aktif firma oturumu bulunamadı."]

    raw_cari_id = str(form.get("cari_id") or "").strip()
    cari: Cariler | None = None
    if not raw_cari_id or not raw_cari_id.isdigit():
        errors.append("Tedarikçi / Cari seçimi zorunludur.")
    else:
        cari = session.get(Cariler, int(raw_cari_id))
        if cari is None or not cari.aktif or (cari.firma_id is not None and cari.firma_id != firma_id):
            cari = None
            errors.append("Seçilen tedarikçi cari kartı bulunamadı veya pasif.")

    fatura_no = code_upper_opt(form.get("fatura_no"))
    if not fatura_no:
        errors.append("Fatura numarası zorunludur.")
    elif len(fatura_no) > 60:
        errors.append("Fatura numarası en fazla 60 karakter olabilir.")

    raw_tarih = str(form.get("fatura_tarihi") or "").strip()
    try:
        fatura_tarihi = date.fromisoformat(raw_tarih) if raw_tarih else date.today()
    except ValueError:
        errors.append("Geçersiz fatura tarihi.")
        fatura_tarihi = date.today()

    raw_vade = str(form.get("vade_tarihi") or "").strip()
    vade_tarihi: date | None = None
    if raw_vade:
        try:
            vade_tarihi = date.fromisoformat(raw_vade)
        except ValueError:
            errors.append("Geçersiz vade tarihi.")

    gider_tipi = code_upper(form.get("gider_tipi") or "GENEL_GIDER")
    if gider_tipi not in GIDER_TIPI_KODLARI:
        errors.append("Geçersiz gider tipi seçimi.")

    para_birimi = code_upper(form.get("para_birimi") or "TRY")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçersiz para birimi seçimi.")
        para_birimi = "TRY"

    raw_kur = str(form.get("kur") or "").strip()
    kur = Decimal("1.0000")
    if para_birimi == "TRY":
        kur = Decimal("1.0000")
    elif raw_kur:
        # Faturanın üzerindeki kur birincil kaynaktır
        try:
            kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if kur <= Decimal("0.0000"):
                errors.append("Döviz kuru sıfırdan büyük olmalıdır.")
        except (ValueError, TypeError) as exc:
            errors.append(f"Kur değeri geçersiz: {exc}")
            kur = Decimal("1.0000")
    elif para_birimi in PARA_BIRIMLERI:
        # Kur boş bırakıldıysa TCMB'den çek; kur yoksa işlem durur (sessiz 1.0 yazılmaz)
        try:
            kur, _ = get_tcmb_rate_for_date(session, fatura_tarihi, para_birimi, "satis")
        except KurBulunamadiError as exc:
            errors.append(str(exc))

    gumruk_tarihi: date | None = None
    raw_gtarih = str(form.get("gumruk_beyanname_tarihi") or "").strip()
    if raw_gtarih:
        try:
            gumruk_tarihi = date.fromisoformat(raw_gtarih)
        except ValueError:
            errors.append("Geçersiz gümrük beyanname tarihi.")
    gumruk_kuru: Decimal | None = None
    raw_gkur = str(form.get("gumruk_beyanname_kuru") or "").strip()
    if raw_gkur:
        try:
            gumruk_kuru = parse_decimal(raw_gkur, decimals=4, allow_negative=False)
            if gumruk_kuru <= Decimal("0.0000"):
                errors.append("Gümrük beyanname kuru sıfırdan büyük olmalıdır.")
        except (ValueError, TypeError) as exc:
            errors.append(f"Gümrük beyanname kuru geçersiz: {exc}")
            gumruk_kuru = None

    try:
        matrah = parse_decimal(form.get("matrah"), decimals=2, allow_negative=False)
        if matrah <= Decimal("0.00"):
            errors.append("Matrah tutarı sıfırdan büyük olmalıdır.")
    except (ValueError, TypeError) as exc:
        errors.append(f"Matrah tutarı geçersiz: {exc}")
        matrah = Decimal("0.00")

    raw_kdv = str(form.get("kdv_orani") if form.get("kdv_orani") is not None else "20").strip()
    try:
        kdv_orani = (
            parse_decimal(raw_kdv, decimals=2, allow_negative=False)
            if raw_kdv != ""
            else Decimal("0.00")
        )
        if kdv_orani > Decimal("100.00"):
            errors.append("KDV oranı %100'ü aşamaz.")
    except (ValueError, TypeError) as exc:
        errors.append(f"KDV oranı geçersiz: {exc}")
        kdv_orani = Decimal("0.00")

    tevkifat_raw = str(form.get("tevkifat_orani") or "").strip()
    totals: dict[str, Any] | None = None
    if not errors:
        try:
            totals = calculate_incoming_invoice_totals(
                matrah=matrah,
                kdv_orani=kdv_orani,
                tevkifat_orani=tevkifat_raw or None,
            )
        except (ValueError, TypeError) as exc:
            errors.append(str(exc))

    if errors or totals is None or cari is None or not fatura_no:
        return None, errors

    if "kur_farkina_tabi" in form or "kur_farkina_tabi_present" in form:
        kur_farkina_tabi = is_checked(form.get("kur_farkina_tabi"))
    else:
        kur_farkina_tabi = True

    def _opt_int(key: str) -> int | None:
        raw = str(form.get(key) or "").strip()
        if not raw:
            return None
        try:
            val = int(raw)
            return val if val > 0 else None
        except ValueError:
            return None

    siparis_id = _opt_int("siparis_id")
    if siparis_id is not None:
        ord_snap = get_order_snapshot(session, siparis_id)
        if ord_snap is None or ord_snap.get("firma_id") != firma_id:
            errors.append("Seçilen sipariş bulunamadı veya aktif firmaya ait değil.")
            siparis_id = None

    sevkiyat_id = _opt_int("sevkiyat_id")
    if sevkiyat_id is not None:
        svk_snap = get_shipment_detail_for_invoice(session, sevkiyat_id)
        if svk_snap is None or svk_snap.get("firma_id") != firma_id:
            errors.append("Seçilen sevkiyat bulunamadı veya aktif firmaya ait değil.")
            sevkiyat_id = None

    if errors:
        return None, errors

    return {
        "firma_id": firma_id,
        "cari": cari,
        "cari_id": cari.id,
        "fatura_no": fatura_no[:60],
        "fatura_tarihi": fatura_tarihi,
        "vade_tarihi": vade_tarihi,
        "gider_tipi": gider_tipi,
        "para_birimi": para_birimi,
        "kur": kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP),
        "gumruk_beyanname_tarihi": gumruk_tarihi,
        "gumruk_beyanname_kuru": (
            gumruk_kuru.quantize(RATE_QUANT, rounding=ROUND_HALF_UP) if gumruk_kuru is not None else None
        ),
        "matrah": totals["matrah"],
        "kdv_orani": totals["kdv_orani"],
        "kdv_tutari": totals["kdv_tutari"],
        "tevkifat_orani": totals["tevkifat_orani"],
        "tevkifat_tutari": totals["tevkifat_tutari"],
        "genel_toplam": totals["genel_toplam"],
        "kur_farkina_tabi": kur_farkina_tabi,
        "siparis_id": siparis_id,
        "sevkiyat_id": sevkiyat_id,
        "gider_turu": code_upper_opt(form.get("gider_turu")),
        "aciklama": tr_upper_opt(form.get("aciklama")),
    }, []


def create_gelen_fatura(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[GelenFaturalar | None, list[str]]:
    """Yeni gelen (alış/gider) faturasını TASLAK durumunda oluşturur."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    parsed, errors = _validate_and_parse_form(session, form, firma_id=resolved_firma)
    raw_tarih = str(form.get("fatura_tarihi") or "").strip()
    if raw_tarih:
        try:
            cand_tarih = date.fromisoformat(raw_tarih)
            assert_kdv_donemi_acik(session, resolved_firma, cand_tarih)
        except ValueError as exc:
            if isinstance(exc, KdvDonemKilitliError):
                if errors:
                    if str(exc) not in errors:
                        errors.append(str(exc))
                else:
                    return None, [str(exc)]

    if errors or parsed is None:
        return None, errors

    try:
        assert_kdv_donemi_acik(session, resolved_firma, parsed["fatura_tarihi"])
    except KdvDonemKilitliError as exc:
        return None, [str(exc)]

    cari = parsed.pop("cari")
    fatura = GelenFaturalar(
        **parsed,
        durum="TASLAK",
        olusturan_id=user_id,
    )
    session.add(fatura)
    session.flush()

    log_audit(
        session,
        modul="FATURA",
        islem_turu="OLUSTURMA",
        belge_kodu=fatura.fatura_no,
        gerekce=f"Taslak gelen fatura oluşturuldu ({cari.unvan} • {fatura.gider_tipi_etiketi})",
        sonraki={
            "fatura_id": fatura.id,
            "cari_id": fatura.cari_id,
            "gider_tipi": fatura.gider_tipi,
            "matrah": fatura.matrah,
            "kdv_tutari": fatura.kdv_tutari,
            "tevkifat_tutari": fatura.tevkifat_tutari,
            "genel_toplam": fatura.genel_toplam,
            "para_birimi": fatura.para_birimi,
        },
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=(
            f"Bu tedarikçi için '{fatura.fatura_no}' numaralı gelen fatura zaten kayıtlı."
        ),
    )
    if not ok:
        return None, [err or "Gelen fatura kaydedilemedi."]
    return fatura, []


def update_gelen_fatura(
    session: Session,
    fatura: GelenFaturalar,
    form: dict[str, Any],
) -> tuple[GelenFaturalar | None, list[str]]:
    """Yalnızca TASLAK durumundaki gelen faturayı günceller."""
    locked_fatura = lock_for_update(session, GelenFaturalar, fatura.id)
    if locked_fatura is None:
        return None, ["Gelen fatura bulunamadı."]
    fatura = locked_fatura

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return None, [str(exc)]

    if fatura.durum != "TASLAK":
        return None, [
            f"Yalnızca 'TASLAK' durumundaki gelen faturalar düzenlenebilir (Mevcut: {fatura.durum_etiketi})."
        ]

    parsed, errors = _validate_and_parse_form(session, form, firma_id=fatura.firma_id)
    if errors or parsed is None:
        return None, errors

    new_tarih: date = parsed["fatura_tarihi"]
    if new_tarih.year != fatura.fatura_tarihi.year or new_tarih.month != fatura.fatura_tarihi.month:
        try:
            assert_kdv_donemi_acik(session, fatura.firma_id, new_tarih)
        except KdvDonemKilitliError as exc:
            return None, [str(exc)]

    dagitilan_kdv = get_gelen_fatura_dagitilan_kdv_toplami(session, fatura.id)
    if dagitilan_kdv > Decimal("0.00"):
        yeni_pb = parsed["para_birimi"]
        yeni_kur = Decimal("1.0000") if yeni_pb == "TRY" else parsed["kur"]
        yeni_kdv_try = (parsed["kdv_tutari"] * yeni_kur).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if yeni_kdv_try < dagitilan_kdv:
            return None, [
                f"Bu faturadan {format_tr_number(dagitilan_kdv, 2)} TRY yüklenilen KDV dağıtımı yapılmıştır; "
                f"fatura KDV tutarı ({format_tr_number(yeni_kdv_try, 2)} TRY) dağıtılan tutarın altına düşürülemez."
            ]

    cari = parsed.pop("cari")
    parsed.pop("firma_id", None)
    prev_snapshot = {
        "fatura_no": fatura.fatura_no,
        "matrah": fatura.matrah,
        "kdv_tutari": fatura.kdv_tutari,
        "tevkifat_tutari": fatura.tevkifat_tutari,
        "genel_toplam": fatura.genel_toplam,
    }
    for k, v in parsed.items():
        setattr(fatura, k, v)
    session.flush()

    log_audit(
        session,
        modul="FATURA",
        islem_turu="GUNCELLEME",
        belge_kodu=fatura.fatura_no,
        gerekce=f"Taslak gelen fatura güncellendi ({cari.unvan})",
        onceki=prev_snapshot,
        sonraki={
            "fatura_no": fatura.fatura_no,
            "matrah": fatura.matrah,
            "kdv_tutari": fatura.kdv_tutari,
            "tevkifat_tutari": fatura.tevkifat_tutari,
            "genel_toplam": fatura.genel_toplam,
        },
        firma_id=fatura.firma_id,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=(
            f"Bu tedarikçi için '{fatura.fatura_no}' numaralı gelen fatura zaten kayıtlı."
        ),
    )
    if not ok:
        return None, [err or "Gelen fatura güncellenemedi."]
    return fatura, []


def approve_gelen_fatura(
    session: Session,
    fatura: GelenFaturalar,
    *,
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Gelen faturayı ONAYLANDI yapar ve tedarikçi carisine atomik ALACAK kaydı işler."""
    locked_fatura = lock_for_update(session, GelenFaturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Gelen fatura kaydı bulunamadı."]
    fatura = locked_fatura

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    if fatura.durum != "TASLAK":
        return False, [
            f"Yalnızca 'TASLAK' durumundaki gelen faturalar onaylanabilir (Mevcut: {fatura.durum_etiketi})."
        ]
    genel_toplam = Decimal(fatura.genel_toplam or Decimal("0.00")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    if genel_toplam <= Decimal("0.00"):
        return False, ["Genel toplamı sıfır olan bir gelen fatura onaylanamaz."]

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
                    f"Gelen fatura {fatura.fatura_no} ({pb}) için geçerli bir kur değeri tanımlı olmalıdır."
                )

        desc_parts = [fatura.fatura_no, fatura.gider_tipi_etiketi]
        if fatura.tevkifat_orani:
            desc_parts.append(f"Tevkifat {fatura.tevkifat_orani}")
        hareket = create_cari_hareket(
            session,
            firma_id=fatura.firma_id,
            cari_id=fatura.cari_id,
            tarih=fatura.fatura_tarihi,
            hareket_tipi="ALIS_FATURASI",
            islem_alt_tipi="ALIS_FATURASI",
            yon="ALACAK",
            belge_no=fatura.fatura_no,
            aciklama=" - ".join(desc_parts)[:300],
            para_birimi=fatura.para_birimi,
            borc=Decimal("0.00"),
            alacak=genel_toplam,
            kur_degeri=fatura_kur,
            vade_tarihi=fatura.vade_tarihi,
            kaynak_modul="gelen_fatura",
            kaynak_id=fatura.id,
            kur_farkina_tabi=bool(fatura.kur_farkina_tabi),
            olusturan_id=user_id,
        )
        fatura.cari_hareket_id = hareket.id
        fatura.durum = "ONAYLANDI"
        fatura.onaylayan_id = user_id
        fatura.onay_tarihi = datetime.now()

        log_audit(
            session,
            modul="FATURA",
            islem_turu="ONAY",
            belge_kodu=fatura.fatura_no,
            gerekce=(
                f"Gelen fatura onaylandı ve tedarikçi ({cari_unvan}) carisine "
                f"{genel_toplam} {fatura.para_birimi} ALACAK işlendi"
            ),
            onceki={"durum": "TASLAK"},
            sonraki={
                "durum": "ONAYLANDI",
                "cari_hareket_id": hareket.id,
                "matrah": fatura.matrah,
                "kdv_tutari": fatura.kdv_tutari,
                "tevkifat_orani": fatura.tevkifat_orani,
                "tevkifat_tutari": fatura.tevkifat_tutari,
                "genel_toplam": genel_toplam,
                "para_birimi": fatura.para_birimi,
            },
            firma_id=fatura.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Gelen fatura onayı kaydedilemedi."]
    return True, []


def get_gelen_fatura_odenen_tutar(
    session: Session,
    fatura: GelenFaturalar | int,
    *,
    firma_id: int | None = None,
) -> Decimal:
    """Gelen faturaya daha önce yapılmış aktif ödeme toplamını kesin Decimal olarak döndürür.

    `KasaBankaHareketleri` içindeki `GF#<fatura_id>` izi ve `CariHareketleri`
    (`kaynak_modul='gelen_fatura'`, `kaynak_id=fatura_id`, `hareket_tipi='ODEME'`)
    üzerinden hesaplanır; çifte sayımı önlemek için iki kaynaktan büyük olanı alınır.
    """
    if isinstance(fatura, GelenFaturalar):
        fatura_id = fatura.id
        resolved_firma = firma_id if firma_id is not None else fatura.firma_id
        resolved_cari = fatura.cari_id
    else:
        fatura_id = int(fatura)
        resolved_firma = firma_id
        resolved_cari: int | None = None
        gf_obj = session.get(GelenFaturalar, fatura_id)
        if gf_obj is not None:
            if resolved_firma is None:
                resolved_firma = gf_obj.firma_id
            resolved_cari = gf_obj.cari_id

    kb_conds = [
        KasaBankaHareketleri.aktif.is_(True),
        KasaBankaHareketleri.islem_turu == "ODEME",
        KasaBankaHareketleri.aciklama.like(f"%(GF#{fatura_id})%"),
    ]
    ch_conds = [
        CariHareketleri.aktif.is_(True),
        CariHareketleri.kaynak_modul == "gelen_fatura",
        CariHareketleri.kaynak_id == fatura_id,
        CariHareketleri.hareket_tipi == "ODEME",
    ]
    if resolved_firma is not None:
        kb_conds.append(KasaBankaHareketleri.firma_id == resolved_firma)
        ch_conds.append(CariHareketleri.firma_id == resolved_firma)
    if resolved_cari is not None:
        kb_conds.append(KasaBankaHareketleri.cari_id == resolved_cari)

    kb_total = session.scalar(
        select(
            func.coalesce(
                func.sum(
                    func.coalesce(KasaBankaHareketleri.cari_tutar, KasaBankaHareketleri.tutar)
                ),
                Decimal("0.00"),
            )
        ).where(*kb_conds)
    )
    ch_total = session.scalar(
        select(func.coalesce(func.sum(CariHareketleri.borc), Decimal("0.00"))).where(*ch_conds)
    )
    kb_dec = Decimal(kb_total or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    ch_dec = Decimal(ch_total or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return max(kb_dec, ch_dec)


def mark_gelen_fatura_paid(
    session: Session,
    fatura: GelenFaturalar,
    *,
    kasa_banka_id: int | None = None,
    odeme_tarihi: date | None = None,
    odenen_tutar: Decimal | str | None = None,
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Onaylı/kısmi ödenmiş gelen faturaya atomik kasa/banka çıkışı ve cari BORÇ hareketi işler.

    ``odenen_tutar`` verilmezse kalan bakiyenin tamamı ödenir ve durum ``ODENDI`` olur.
    Kısmi ödeme yapıldığında durum ``KISMI_ODENDI`` olarak güncellenir.
    """
    locked_fatura = lock_for_update(session, GelenFaturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Gelen fatura kaydı bulunamadı."]
    fatura = locked_fatura

    if fatura.durum not in ("ONAYLANDI", "KISMI_ODENDI"):
        return False, [
            f"Yalnızca 'ONAYLANDI' veya 'KISMI_ODENDI' durumundaki faturalar ödenebilir (Mevcut: {fatura.durum_etiketi})."
        ]
    genel_toplam = Decimal(fatura.genel_toplam or Decimal("0.00")).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    if genel_toplam <= Decimal("0.00"):
        return False, ["Genel toplamı sıfır olan bir gelen fatura ödenemez."]

    onceki_odenen = get_gelen_fatura_odenen_tutar(session, fatura.id)
    kalan_bakiye = (genel_toplam - onceki_odenen).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    if kalan_bakiye <= Decimal("0.00"):
        return False, ["Bu gelen faturanın kalan ödenecek bakiyesi bulunmamaktadır."]

    if odenen_tutar is None or (isinstance(odenen_tutar, str) and not odenen_tutar.strip()):
        pay_amount = kalan_bakiye
    elif isinstance(odenen_tutar, Decimal):
        pay_amount = odenen_tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    elif isinstance(odenen_tutar, float):
        return False, ["Ödeme tutarı float olamaz; Decimal veya metin gönderilmelidir."]
    else:
        try:
            pay_amount = parse_decimal(odenen_tutar, decimals=2, allow_negative=False)
        except (ValueError, TypeError) as exc:
            return False, [f"Ödeme tutarı geçersiz: {exc}"]

    if pay_amount <= Decimal("0.00"):
        return False, ["Ödeme tutarı sıfırdan büyük olmalıdır."]
    if pay_amount > kalan_bakiye:
        return False, [
            f"Ödeme tutarı ({format_tr_number(pay_amount, 2)} {fatura.para_birimi}) "
            f"kalan fatura bakiyesini ({format_tr_number(kalan_bakiye, 2)} {fatura.para_birimi}) aşamaz."
        ]

    if kasa_banka_id is None:
        return False, ["Ödeme için geçerli bir kasa/banka hesabı seçilmelidir."]

    hesap = lock_for_update(session, KasaBanka, kasa_banka_id)
    if hesap is None or not hesap.aktif:
        return False, ["Seçilen kasa/banka hesabı bulunamadı veya pasif durumda."]
    if hesap.firma_id is not None and fatura.firma_id is not None and hesap.firma_id != fatura.firma_id:
        return False, ["Seçilen kasa/banka hesabı bu firmaya ait değil."]
    if (hesap.para_birimi or "").upper() != (fatura.para_birimi or "").upper():
        return False, [
            f"Ödeme hesabı para birimi ({hesap.para_birimi}) ile fatura para birimi "
            f"({fatura.para_birimi}) aynı olmalıdır."
        ]

    pay_date = odeme_tarihi or date.today()
    yeni_kalan = (kalan_bakiye - pay_amount).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    prev_durum = fatura.durum
    new_durum = "ODENDI" if yeni_kalan == Decimal("0.00") else "KISMI_ODENDI"
    odeme_etiketi = "Gelen Fatura Ödemesi" if new_durum == "ODENDI" else "Gelen Fatura Kısmi Ödemesi"

    try:
        pb = (fatura.para_birimi or "TRY").upper()
        if pb == "TRY":
            kur_degeri = Decimal("1.0000")
        else:
            kur_degeri = (
                Decimal(fatura.kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
                if fatura.kur is not None
                else Decimal("0.0000")
            )
            if kur_degeri <= Decimal("0.0000"):
                raise ValueError(
                    f"Gelen fatura {fatura.fatura_no} ({pb}) için geçerli bir kur değeri tanımlı olmalıdır."
                )

        validate_gecmis_tarihli_cikis(
            session,
            hesap,
            tarih=pay_date,
            tutar=pay_amount,
        )
        hesap.check_and_withdraw(pay_amount)

        cari_hareket = create_cari_hareket(
            session,
            firma_id=fatura.firma_id,
            cari_id=fatura.cari_id,
            tarih=pay_date,
            hareket_tipi="ODEME",
            islem_alt_tipi="ODEME",
            yon="BORC",
            belge_no=fatura.fatura_no,
            aciklama=f"{fatura.fatura_no} - {odeme_etiketi} ({hesap.hesap_adi})"[:300],
            para_birimi=fatura.para_birimi,
            borc=pay_amount,
            alacak=Decimal("0.00"),
            kur_degeri=kur_degeri,
            kaynak_modul="gelen_fatura",
            kaynak_id=fatura.id,
            olusturan_id=user_id,
        )

        kasa_hareket = KasaBankaHareketleri(
            firma_id=fatura.firma_id,
            kasa_banka_id=hesap.id,
            cari_id=fatura.cari_id,
            cari_hareket_id=cari_hareket.id,
            fatura_id=None,
            tarih=pay_date,
            islem_turu="ODEME",
            belge_no=fatura.fatura_no,
            aciklama=f"{fatura.fatura_no} - {odeme_etiketi} (GF#{fatura.id})"[:300],
            tutar=pay_amount,
            para_birimi=hesap.para_birimi,
            cari_tutar=pay_amount,
            cari_para_birimi=fatura.para_birimi,
            kur_degeri=kur_degeri,
            durum="AKTİF",
            aktif=True,
            olusturan_id=user_id,
        )
        session.add(kasa_hareket)
        session.flush()

        fatura.durum = new_durum
        durum_gerekce = (
            f"Gelen fatura {hesap.hesap_adi} hesabından ödenerek ÖDENDİ durumuna alındı"
            if new_durum == "ODENDI"
            else (
                f"Gelen faturaya {hesap.hesap_adi} hesabından {format_tr_number(pay_amount, 2)} "
                f"{fatura.para_birimi} kısmi ödeme yapıldı (Kalan: {format_tr_number(yeni_kalan, 2)} {fatura.para_birimi})"
            )
        )
        log_audit(
            session,
            modul="FATURA",
            islem_turu="ODEME",
            belge_kodu=fatura.fatura_no,
            gerekce=durum_gerekce,
            onceki={"durum": prev_durum, "kalan_bakiye": kalan_bakiye},
            sonraki={
                "durum": new_durum,
                "genel_toplam": genel_toplam,
                "odenen_tutar": pay_amount,
                "kalan_bakiye": yeni_kalan,
                "kasa_banka_id": hesap.id,
                "kasa_hareket_id": kasa_hareket.id,
                "cari_hareket_id": cari_hareket.id,
                "odeme_tarihi": pay_date.isoformat(),
            },
            firma_id=fatura.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Fatura ödemesi kaydedilemedi."]
    return True, []


def cancel_gelen_fatura(
    session: Session,
    fatura: GelenFaturalar,
    *,
    gerekce: str,
    delete_attachments: bool = False,
) -> tuple[bool, list[str]]:
    """Gelen faturayı zorunlu gerekçeyle iptal eder; bağlı cari ALACAK hareketini tersler (belge ekleri VUK gereği korunur)."""
    if delete_attachments:
        return False, [
            "Fatura iptal edilirken bağlı belge ekleri VUK muhafaza yükümlülüğü gereği fiziksel olarak silinemez."
        ]

    locked_fatura = lock_for_update(session, GelenFaturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Gelen fatura kaydı bulunamadı."]
    fatura = locked_fatura

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    if get_gelen_fatura_dagitilan_kdv_toplami(session, fatura.id) > Decimal("0.00"):
        return False, [
            "Bu gelen faturadan Yüklenilen KDV dağıtımı yapılmıştır; iptal etmeden önce KDV İadesi ekranından dağıtım kalemlerini kaldırınız."
        ]

    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]
    if fatura.durum in ("IPTAL", "İPTAL"):
        return False, ["Bu gelen fatura zaten İPTAL durumundadır."]
    odenen_tutar = get_gelen_fatura_odenen_tutar(session, fatura)
    if odenen_tutar > Decimal("0.00"):
        return False, [
            f"Ödeme yapılmış ('{fatura.durum}', Ödenen: {format_tr_number(odenen_tutar, 2)} {fatura.para_birimi}) "
            "gelen fatura doğrudan iptal edilemez. "
            "Önce ilgili ödeme (kasa/banka ve cari) hareketini iptal ediniz veya tersleyiniz."
        ]

    prev_durum = fatura.durum
    cancelled_ch_id: int | None = None
    try:
        if fatura.cari_hareket_id is not None:
            cancelled_ch_id = fatura.cari_hareket_id
            cancel_cari_hareket(session, fatura.cari_hareket_id)
            fatura.cari_hareket_id = None

        fatura.durum = "IPTAL"
        log_audit(
            session,
            modul="FATURA",
            islem_turu="IPTAL",
            belge_kodu=fatura.fatura_no,
            gerekce=f"Gelen fatura iptal edildi: {clean_reason}",
            onceki={
                "durum": prev_durum,
                "cari_hareket_id": cancelled_ch_id,
                "genel_toplam": fatura.genel_toplam,
                "para_birimi": fatura.para_birimi,
            },
            sonraki={
                "durum": "IPTAL",
                "iptal_cari_hareket_id": cancelled_ch_id,
            },
            firma_id=fatura.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Gelen fatura iptal edilemedi."]

    return True, []


def delete_gelen_fatura(
    session: Session,
    fatura: GelenFaturalar,
    *,
    gerekce: str = "",
) -> tuple[bool, list[str]]:
    """Yalnızca TASLAK durumundaki gelen faturayı ve bağlı tüm BelgeEkleri dosyalarını kalıcı siler."""
    locked_fatura = lock_for_update(session, GelenFaturalar, fatura.id)
    if locked_fatura is None:
        return False, ["Gelen fatura bulunamadı."]
    fatura = locked_fatura

    if (
        fatura.durum != "TASLAK"
        or fatura.cari_hareket_id is not None
        or fatura.onay_tarihi is not None
    ):
        if fatura.durum in ("IPTAL", "İPTAL"):
            return False, [
                "İptal edilmiş gelen fatura ve ekleri VUK muhafaza yükümlülüğü gereği fiziksel olarak silinemez; yalnızca hiç onaylanmamış TASLAK kayıtlar silinebilir."
            ]
        return False, [
            "Onaylı veya ödenmiş gelen fatura doğrudan silinemez; yalnızca hiç onaylanmamış TASLAK kayıtlar silinebilir."
        ]

    try:
        assert_kdv_donemi_acik(session, fatura.firma_id, fatura.fatura_tarihi)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    if get_gelen_fatura_dagitilan_kdv_toplami(session, fatura.id) > Decimal("0.00"):
        return False, [
            "Bu gelen faturadan Yüklenilen KDV dağıtımı yapılmıştır; silmeden önce KDV İadesi ekranından dağıtım kalemlerini kaldırınız."
        ]

    fatura_no = fatura.fatura_no
    firma_id = fatura.firma_id
    prev_snapshot = {
        "fatura_id": fatura.id,
        "fatura_no": fatura.fatura_no,
        "durum": fatura.durum,
        "genel_toplam": fatura.genel_toplam,
        "para_birimi": fatura.para_birimi,
    }

    deleted_ekler, paths_to_unlink = stage_delete_attachments_for_source(
        session,
        firma_id=firma_id,
        kaynak_tip="GELEN_FATURA",
        kaynak_id=fatura.id,
    )
    session.delete(fatura)
    clean_reason = (gerekce or "").strip()
    ek_note = f" ({len(deleted_ekler)} belge eki temizlendi)" if deleted_ekler else ""
    log_audit(
        session,
        modul="FATURA",
        islem_turu="SILME",
        belge_kodu=fatura_no,
        gerekce=f"Gelen fatura kalıcı silindi{': ' + clean_reason if clean_reason else ''}{ek_note}",
        onceki=prev_snapshot,
        sonraki={"silinen_ekler": deleted_ekler},
        firma_id=firma_id,
    )
    session.flush()

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Gelen fatura silinemedi."]

    if paths_to_unlink:
        unlink_attachment_files(paths_to_unlink)
    return True, []


def search_gelen_fatura_for_global_search(
    session: Session,
    query: str,
    firma_id: int | None,
) -> dict[str, Any] | None:
    """Global Shell Bar araması için gelen fatura sonuçlarını döndürür."""
    rows = list_gelen_faturalar(session, firma_id=firma_id, q=query)[:8]
    if not rows:
        return None
    return {
        "title": "Gelen Faturalar (Alış & Gider)",
        "rows": [
            {
                "title": f"{r.fatura_no} — {r.cari.unvan if r.cari else '-'}",
                "subtitle": f"{r.gider_tipi_etiketi} • {r.genel_toplam} {r.para_birimi} ({r.durum_etiketi})",
                "url": f"/gelen-faturalar/{r.id}",
            }
            for r in rows
        ],
    }
