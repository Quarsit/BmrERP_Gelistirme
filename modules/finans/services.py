"""Faz 4B — Kasa/Banka Tahsilat & Ödeme iş kuralları (atomik çoklu döviz + KMH/eksi bakiye koruması)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import cancel_cari_hareket, create_cari_hareket
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import safe_commit
from core.inventory import get_sales_invoice_snapshot, list_open_sales_invoices_for_payment
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    Cariler,
    KasaBanka,
    KasaBankaHareketleri,
)
from core.tcmb import get_usd_conversion_rate
from core.utils import code_upper, code_upper_opt, parse_decimal, tr_upper, tr_upper_opt

FINANS_ISLEM_TURLERI: tuple[tuple[str, str], ...] = (
    ("TAHSILAT", "Tahsilat (Giriş)"),
    ("ODEME", "Ödeme (Çıkış)"),
)
FINANS_ISLEM_KODLARI: tuple[str, ...] = tuple(k for k, _ in FINANS_ISLEM_TURLERI)
FINANS_ISLEM_ETIKETLERI: dict[str, str] = dict(FINANS_ISLEM_TURLERI)


def _resolve_cross_conversion(
    session: Session,
    *,
    tarih: date,
    source_amount: Decimal,
    source_pb: str,
    target_pb: str,
    manual_rate: Decimal | None = None,
) -> tuple[Decimal, Decimal]:
    """Kaynak hesap dövizinden hedef cari dövizine kesin Decimal tutar ve kur döndürür."""
    src = source_pb.upper()
    dst = target_pb.upper()
    if src == dst:
        return source_amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP), Decimal("1.0000")

    if manual_rate is not None and manual_rate > Decimal("0.0000"):
        rate = manual_rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        # TRY -> yabancı döviz bölünür (ör. 40.000 TRY / 40,0000 = 1.000 USD); yabancı -> TRY çarpılır
        if src == "TRY" and dst in ("USD", "EUR"):
            converted = (source_amount / rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        elif src in ("USD", "EUR") and dst == "TRY":
            converted = (source_amount * rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        else:
            # EUR <-> USD: kullanıcı kuru doğrudan çarpım katsayısıdır
            converted = (source_amount * rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return converted, rate

    # TCMB üzerinden otomatik çapraz kur
    if src == "TRY" and dst == "USD":
        usd_try, _ = get_usd_conversion_rate(session, tarih, "TRY")
        converted = (source_amount / usd_try).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return converted, usd_try.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    if src == "USD" and dst == "TRY":
        usd_try, _ = get_usd_conversion_rate(session, tarih, "TRY")
        converted = (source_amount * usd_try).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        return converted, usd_try.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)

    # Genel durum: önce USD'ye çevir, sonra hedef dövize dönüştür
    src_to_usd_rate, _ = get_usd_conversion_rate(session, tarih, src)
    dst_to_usd_rate, _ = get_usd_conversion_rate(session, tarih, dst)
    if src == "TRY":
        usd_amt = source_amount / src_to_usd_rate
    elif src == "EUR":
        usd_amt = source_amount * src_to_usd_rate
    else:
        usd_amt = source_amount

    if dst == "TRY":
        converted = (usd_amt * dst_to_usd_rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    elif dst == "EUR":
        converted = (usd_amt / dst_to_usd_rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    else:
        converted = usd_amt.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    eff_rate = (
        (converted / source_amount).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        if source_amount > Decimal("0.00")
        else Decimal("1.0000")
    )
    return converted, eff_rate


def record_cari_payment(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[KasaBankaHareketleri | None, list[str]]:
    """Kasa/Banka tahsilat veya ödeme kaydını atomik olarak hem hesaba hem cari ekstresine işler."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    islem_turu = code_upper(form.get("islem_turu") or "TAHSILAT")
    if islem_turu not in FINANS_ISLEM_KODLARI:
        errors.append("Geçerli bir işlem türü seçiniz (TAHSILAT veya ODEME).")

    raw_cari = str(form.get("cari_id") or "").strip()
    cari = session.get(Cariler, int(raw_cari)) if raw_cari.isdigit() else None
    if cari is None:
        errors.append("Geçerli bir cari hesap seçiniz.")

    raw_kb = str(form.get("kasa_banka_id") or "").strip()
    hesap = session.get(KasaBanka, int(raw_kb)) if raw_kb.isdigit() else None
    if hesap is None or not hesap.aktif:
        errors.append("Geçerli ve aktif bir Kasa veya Banka hesabı seçiniz.")
    elif hesap.firma_id is not None and hesap.firma_id != resolved_firma:
        errors.append("Seçilen Kasa/Banka hesabı aktif firmaya ait değil.")

    tarih = date.today()
    raw_tarih = str(form.get("tarih") or "").strip()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz işlem tarihi formatı.")

    tutar = Decimal("0.00")
    try:
        tutar = parse_decimal(form.get("tutar"), decimals=2, allow_negative=False)
        if tutar <= Decimal("0.00"):
            errors.append("İşlem tutarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Tutar: {exc}")

    fatura_id: int | None = None
    fatura_snap: dict[str, Any] | None = None
    raw_fatura = str(form.get("fatura_id") or "").strip()
    if raw_fatura.isdigit():
        fatura_snap = get_sales_invoice_snapshot(session, int(raw_fatura))
        if fatura_snap is None or fatura_snap.get("firma_id") != resolved_firma:
            errors.append("İlişkilendirilen satış faturası bulunamadı veya aktif firmaya ait değil.")
        elif fatura_snap.get("durum") != "ONAYLANDI":
            errors.append("Yalnızca ONAYLANDI durumundaki satış faturalarına tahsilat bağlanabilir.")
        else:
            fatura_id = int(fatura_snap["id"])

    manual_rate: Decimal | None = None
    raw_kur = str(form.get("kur_degeri") or "").strip()
    if raw_kur:
        try:
            manual_rate = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if manual_rate <= Decimal("0.0000"):
                errors.append("İşlem kuru sıfırdan büyük olmalıdır.")
        except ValueError as exc:
            errors.append(f"İşlem Kuru: {exc}")

    if errors or cari is None or hesap is None:
        return None, errors

    hesap_pb = (hesap.para_birimi or "TRY").upper()
    raw_cari_pb = code_upper(form.get("cari_para_birimi") or "")
    if raw_cari_pb in PARA_BIRIMLERI:
        cari_pb = raw_cari_pb
    elif fatura_snap is not None:
        cari_pb = str(fatura_snap.get("para_birimi") or hesap_pb).upper()
    else:
        cari_pb = hesap_pb

    cari_tutar, used_rate = _resolve_cross_conversion(
        session,
        tarih=tarih,
        source_amount=tutar,
        source_pb=hesap_pb,
        target_pb=cari_pb,
        manual_rate=manual_rate,
    )

    belge_no = code_upper_opt(form.get("belge_no"))
    raw_aciklama = tr_upper_opt(form.get("aciklama"))
    default_desc = (
        f"{hesap.hesap_adi} — {'TAHSİLAT' if islem_turu == 'TAHSILAT' else 'ÖDEME'}"
        + (f" [{fatura_snap['fatura_no']}]" if fatura_snap else "")
    )
    aciklama = raw_aciklama or default_desc

    try:
        # 1) Kasa / Banka bakiyesini doğrula ve güncelle (Kasa < 0 yasak, Banka KMH limiti zorunlu)
        if islem_turu == "TAHSILAT":
            hesap.apply_balance_change(tutar)
        else:
            hesap.check_and_withdraw(tutar)

        # 2) Cari hareket oluştur (TAHSILAT -> cari alacak, ODEME -> cari borç)
        cari_hrk = create_cari_hareket(
            session,
            firma_id=resolved_firma,
            cari_id=cari.id,
            tarih=tarih,
            hareket_tipi=islem_turu,
            belge_no=belge_no or (fatura_snap["fatura_no"] if fatura_snap else None),
            aciklama=aciklama,
            para_birimi=cari_pb,
            borc=cari_tutar if islem_turu == "ODEME" else Decimal("0.00"),
            alacak=cari_tutar if islem_turu == "TAHSILAT" else Decimal("0.00"),
            kur_degeri=used_rate,
            kaynak_modul="finans",
            kaynak_id=hesap.id,
            olusturan_id=user_id,
        )

        # 3) KasaBankaHareketleri kaydı
        kb_hrk = KasaBankaHareketleri(
            firma_id=resolved_firma,
            kasa_banka_id=hesap.id,
            cari_id=cari.id,
            cari_hareket_id=cari_hrk.id,
            fatura_id=fatura_id,
            tarih=tarih,
            islem_turu=islem_turu,
            belge_no=belge_no,
            aciklama=aciklama[:300],
            tutar=tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            para_birimi=hesap_pb,
            cari_tutar=cari_tutar,
            cari_para_birimi=cari_pb,
            kur_degeri=used_rate,
            durum="AKTİF",
            aktif=True,
            olusturan_id=user_id,
        )
        session.add(kb_hrk)
        session.flush()

        cari_hrk.kasa_banka_hesap_id = hesap.id
        cari_hrk.kasa_banka_hareket_id = kb_hrk.id
        cari_hrk.bagli_fatura_id = fatura_id
        session.flush()

        # 4) Merkezi Denetim İzi
        log_audit(
            session,
            modul="KASA_BANKA",
            islem_turu=islem_turu,
            belge_kodu=belge_no or f"KBH-{kb_hrk.id}",
            gerekce=f"{cari.unvan} • {hesap.hesap_adi} ({tutar} {hesap_pb})",
            sonraki={
                "islem_turu": islem_turu,
                "hesap": hesap.hesap_kodu,
                "tutar": tutar,
                "para_birimi": hesap_pb,
                "cari": cari.cari_kodu,
                "cari_tutar": cari_tutar,
                "cari_para_birimi": cari_pb,
                "kur_degeri": used_rate,
                "fatura_id": fatura_id,
                "yeni_hesap_bakiyesi": hesap.guncel_bakiye,
            },
            firma_id=resolved_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Tahsilat/ödeme kaydı veritabanına işlenemedi."]
    return kb_hrk, []


def cancel_cari_payment(
    session: Session,
    hareket: KasaBankaHareketleri,
    *,
    gerekce: str,
) -> tuple[bool, list[str]]:
    """Tahsilat/ödeme kaydını zorunlu gerekçeyle atomik iptal eder (kasa/banka + cari bakiyeyi geri alır)."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]
    if not hareket.aktif or hareket.durum == "İPTAL":
        return False, ["Bu finans hareketi zaten iptal edilmiş."]

    hesap = session.get(KasaBanka, hareket.kasa_banka_id)
    if hesap is None:
        return False, ["Bağlı Kasa/Banka hesabı bulunamadı."]

    tutar = Decimal(hareket.tutar or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    try:
        # Ters bakiye etkisi: TAHSILAT iptalinde hesaptan düş, ODEME iptalinde hesaba iade et
        delta = -tutar if hareket.islem_turu == "TAHSILAT" else tutar
        hesap.apply_balance_change(delta)

        if hareket.cari_hareket_id is not None:
            cancel_cari_hareket(session, hareket.cari_hareket_id)

        hareket.aktif = False
        hareket.durum = "İPTAL"
        note = f"İPTAL: {tr_upper(clean_reason)}"
        hareket.aciklama = f"{hareket.aciklama} | {note}"[:300]

        log_audit(
            session,
            modul="KASA_BANKA",
            islem_turu="IPTAL",
            belge_kodu=hareket.belge_no or f"KBH-{hareket.id}",
            gerekce=clean_reason,
            onceki={
                "islem_turu": hareket.islem_turu,
                "tutar": tutar,
                "para_birimi": hareket.para_birimi,
                "cari_tutar": hareket.cari_tutar,
                "cari_para_birimi": hareket.cari_para_birimi,
            },
            sonraki={
                "durum": "İPTAL",
                "yeni_hesap_bakiyesi": hesap.guncel_bakiye,
            },
            firma_id=hareket.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Finans hareketi iptal edilemedi."]
    return True, []


def list_finans_hareketleri(
    session: Session,
    *,
    q: str = "",
    islem_turu: str = "",
    kasa_banka_id: str = "",
    cari_id: str = "",
    durum: str = "",
    baslangic: str = "",
    bitis: str = "",
    firma_id: int | None = None,
) -> list[KasaBankaHareketleri]:
    stmt = (
        select(KasaBankaHareketleri)
        .outerjoin(Cariler, KasaBankaHareketleri.cari_id == Cariler.id)
        .join(KasaBanka, KasaBankaHareketleri.kasa_banka_id == KasaBanka.id)
        .options(
            joinedload(KasaBankaHareketleri.kasa_banka),
            joinedload(KasaBankaHareketleri.cari),
            joinedload(KasaBankaHareketleri.olusturan),
        )
    )
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is not None:
        stmt = stmt.where(KasaBankaHareketleri.firma_id == resolved_firma)

    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                KasaBankaHareketleri.belge_no.ilike(like_raw),
                KasaBankaHareketleri.aciklama.ilike(like_up),
                Cariler.unvan.ilike(like_up),
                KasaBanka.hesap_adi.ilike(like_up),
            )
        )
    if islem_turu and islem_turu.upper() in FINANS_ISLEM_KODLARI:
        stmt = stmt.where(KasaBankaHareketleri.islem_turu == islem_turu.upper())
    if kasa_banka_id and str(kasa_banka_id).strip().isdigit():
        stmt = stmt.where(KasaBankaHareketleri.kasa_banka_id == int(str(kasa_banka_id).strip()))
    if cari_id and str(cari_id).strip().isdigit():
        stmt = stmt.where(KasaBankaHareketleri.cari_id == int(str(cari_id).strip()))
    if durum == "AKTİF":
        stmt = stmt.where(KasaBankaHareketleri.aktif.is_(True))
    elif durum == "İPTAL":
        stmt = stmt.where(KasaBankaHareketleri.aktif.is_(False))
    if baslangic:
        try:
            stmt = stmt.where(KasaBankaHareketleri.tarih >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(KasaBankaHareketleri.tarih <= date.fromisoformat(bitis))
        except ValueError:
            pass

    stmt = stmt.order_by(desc(KasaBankaHareketleri.tarih), desc(KasaBankaHareketleri.id))
    return list(session.scalars(stmt).unique().all())


def get_finans_kpi_summary(
    session: Session,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(KasaBankaHareketleri).where(KasaBankaHareketleri.aktif.is_(True))
    if resolved_firma is not None:
        stmt = stmt.where(KasaBankaHareketleri.firma_id == resolved_firma)
    rows = list(session.scalars(stmt).all())

    tahsilat_cnt = sum(1 for r in rows if r.islem_turu == "TAHSILAT")
    odeme_cnt = sum(1 for r in rows if r.islem_turu == "ODEME")
    return {
        "toplam_count": len(rows),
        "tahsilat_count": tahsilat_cnt,
        "odeme_count": odeme_cnt,
    }


def list_form_options(
    session: Session,
    *,
    firma_id: int | None = None,
    cari_id: int | None = None,
) -> tuple[list[KasaBanka], list[Cariler], list[dict[str, Any]]]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    kb_stmt = select(KasaBanka).where(KasaBanka.aktif.is_(True)).order_by(KasaBanka.hesap_kodu.asc())
    if resolved_firma is not None:
        kb_stmt = kb_stmt.where(KasaBanka.firma_id == resolved_firma)
    hesaplar = list(session.scalars(kb_stmt).all())
    cariler = list(
        session.scalars(select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())).all()
    )
    faturalar = list_open_sales_invoices_for_payment(session, resolved_firma, cari_id=cari_id)
    return hesaplar, cariler, faturalar
