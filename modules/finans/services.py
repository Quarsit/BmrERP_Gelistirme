"""Faz 4B — Kasa/Banka Tahsilat & Ödeme iş kuralları (atomik çoklu döviz + KMH/eksi bakiye koruması)."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, or_, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import (
    cancel_cari_hareket,
    convert_payment_amount_to_invoice_currency,
    create_cari_hareket,
    get_invoice_paid_amount,
)
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import lock_for_update, safe_commit
from core.inventory import (
    get_order_snapshot,
    get_sales_invoice_snapshot,
    get_shipment_detail_for_invoice,
    list_open_sales_invoices_for_payment,
)
from core.kdv import parse_donem
from core.kmh_gecmis import validate_gecmis_tarihli_cikis
from core.models import (
    KDV_IADE_DURUM_KODLARI,
    KDV_IADE_TUR_KODLARI,
    MONEY_QUANT,
    NAKIT_PLAN_YON_KODLARI,
    PARA_BIRIMLERI,
    RATE_QUANT,
    SABIT_GIDER_KATEGORI_KODLARI,
    SATIS_GIDER_TURU_KODLARI,
    CariHareketleri,
    Cariler,
    KasaBanka,
    KasaBankaHareketleri,
    KdvIadeDosyalari,
    NakitPlanKalemleri,
    SabitGiderler,
)
from core.tcmb import get_tcmb_rate_for_date, get_usd_conversion_rate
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
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        cari = None
        errors.append("Geçerli bir cari hesap seçiniz.")

    raw_kb = str(form.get("kasa_banka_id") or "").strip()
    hesap = lock_for_update(session, KasaBanka, int(raw_kb)) if raw_kb.isdigit() else None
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
        # Kanonik kilit sırası: KasaBanka (yukarıda kilitlendi) -> Faturalar
        fatura_snap = get_sales_invoice_snapshot(session, int(raw_fatura), for_update=True)
        if fatura_snap is None or fatura_snap.get("firma_id") != resolved_firma:
            errors.append("İlişkilendirilen satış faturası bulunamadı veya aktif firmaya ait değil.")
        elif cari is not None and fatura_snap.get("cari_id") != cari.id:
            errors.append("İlişkilendirilen satış faturası seçilen cari hesaba ait değil.")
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

    def _opt_int(key: str) -> int | None:
        raw = str(form.get(key) or "").strip()
        if not raw or not raw.isdigit():
            return None
        val = int(raw)
        return val if val > 0 else None

    siparis_id = _opt_int("siparis_id") if islem_turu == "ODEME" else None
    if siparis_id is not None:
        ord_snap = get_order_snapshot(session, siparis_id)
        if ord_snap is None or ord_snap.get("firma_id") != resolved_firma:
            errors.append("Seçilen sipariş bulunamadı veya aktif firmaya ait değil.")
            siparis_id = None

    sevkiyat_id = _opt_int("sevkiyat_id") if islem_turu == "ODEME" else None
    if sevkiyat_id is not None:
        svk_snap = get_shipment_detail_for_invoice(session, sevkiyat_id)
        if svk_snap is None or svk_snap.get("firma_id") != resolved_firma:
            errors.append("Seçilen sevkiyat bulunamadı veya aktif firmaya ait değil.")
            sevkiyat_id = None
    raw_gider_turu = code_upper_opt(form.get("gider_turu")) if islem_turu == "ODEME" else None
    gider_turu = raw_gider_turu if raw_gider_turu in SATIS_GIDER_TURU_KODLARI else None
    if raw_gider_turu and gider_turu is None:
        errors.append("Geçersiz satış gider türü seçimi.")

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

    payment_uygulanan_kur = used_rate
    if islem_turu == "TAHSILAT" and fatura_id is not None and fatura_snap is not None:
        fatura_pb = str(fatura_snap.get("para_birimi") or cari_pb).upper()
        fatura_toplam = Decimal(fatura_snap.get("genel_toplam") or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        try:
            if cari_pb == fatura_pb:
                odeme_fatura_pb = cari_tutar
            else:
                try_amount: Decimal | None = None
                if cari_pb == "TRY":
                    try_amount = cari_tutar
                elif hesap_pb == "TRY":
                    try_amount = tutar

                payment_kur: Decimal | None = None
                if try_amount is None and cari_pb != "TRY":
                    if manual_rate is not None and manual_rate > Decimal("0.0000") and hesap_pb == cari_pb:
                        payment_kur = manual_rate
                    else:
                        payment_kur, _ = get_tcmb_rate_for_date(session, tarih, cari_pb)
                    payment_uygulanan_kur = payment_kur

                raw_f_kur = fatura_snap.get("kur")
                f_kur: Decimal | None = None
                if fatura_pb != "TRY":
                    if raw_f_kur is not None and Decimal(raw_f_kur) > Decimal("0.0000"):
                        f_kur = Decimal(raw_f_kur)
                    else:
                        f_kur, _ = get_tcmb_rate_for_date(
                            session,
                            fatura_snap.get("fatura_tarihi") or tarih,
                            fatura_pb,
                        )

                odeme_fatura_pb = convert_payment_amount_to_invoice_currency(
                    cari_tutar,
                    cari_pb,
                    fatura_pb,
                    payment_kur=payment_kur,
                    fatura_kur=f_kur,
                    try_amount=try_amount,
                )
            odenen = get_invoice_paid_amount(session, fatura_id)
        except ValueError as exc:
            return None, [str(exc)]

        kalan = max(
            Decimal("0.00"),
            (fatura_toplam - odenen).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        )
        if odeme_fatura_pb > kalan:
            return None, [
                f"Tahsilat tutarı ({odeme_fatura_pb} {fatura_pb}), faturanın kalan bakiyesini ({kalan} {fatura_pb}) aşamaz."
            ]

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
            validate_gecmis_tarihli_cikis(session, hesap, tarih=tarih, tutar=tutar)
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
            uygulanan_kur=payment_uygulanan_kur,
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
            siparis_id=siparis_id,
            sevkiyat_id=sevkiyat_id,
            gider_turu=gider_turu,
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
    commit: bool = True,
) -> tuple[bool, list[str]]:
    """Tahsilat/ödeme kaydını zorunlu gerekçeyle atomik iptal eder (kasa/banka + cari bakiyeyi geri alır)."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]

    # Kanonik kilit sırası: KasaBanka -> CariHareketleri (artan ID) -> KasaBankaHareketleri -> CariFirmaBakiyeleri
    hesap = lock_for_update(session, KasaBanka, hareket.kasa_banka_id)
    if hesap is None:
        return False, ["Bağlı Kasa/Banka hesabı bulunamadı."]

    preview_ch_id = hareket.cari_hareket_id
    if preview_ch_id is not None:
        lock_for_update(session, CariHareketleri, preview_ch_id)

    locked_hareket = lock_for_update(session, KasaBankaHareketleri, hareket.id)
    if locked_hareket is None:
        return False, ["Finans hareketi bulunamadı."]
    hareket = locked_hareket
    if not hareket.aktif or hareket.durum == "İPTAL":
        return False, ["Bu finans hareketi zaten iptal edilmiş."]

    tutar = Decimal(hareket.tutar or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    try:
        # Ters bakiye etkisi: TAHSILAT iptalinde hesaptan düş, ODEME iptalinde hesaba iade et
        delta = -tutar if hareket.islem_turu == "TAHSILAT" else tutar
        if hareket.islem_turu == "TAHSILAT":
            validate_gecmis_tarihli_cikis(
                session,
                hesap,
                tarih=hareket.tarih,
                tutar=tutar,
            )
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
        if commit:
            session.rollback()
        err_msg = str(exc)
        if (
            hareket.islem_turu == "TAHSILAT"
            and "geçmiş tarihli çıkış reddedildi" not in err_msg.lower()
            and any(
                kw in err_msg.lower()
                for kw in ("bakiye", "limit", "kmh", "eksi", "sıfırın altına", "yetersiz")
            )
        ):
            return False, [
                "İptal için hesapta yeterli bakiye yok; önce iade/giriş hareketi girin."
            ]
        return False, [err_msg]

    if not commit:
        return True, []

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
    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == resolved_firma)
    cariler = list(session.scalars(cari_stmt).all())
    faturalar = list_open_sales_invoices_for_payment(session, resolved_firma, cari_id=cari_id)
    return hesaplar, cariler, faturalar


# ============================================================================
# PAKET 2A: SABİT GİDERLER CRUD SERVİSLERİ
# ============================================================================


def _parse_bool_flag(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "on", "evet", "yes")


def list_sabit_giderler(
    session: Session,
    *,
    firma_id: int | None = None,
    q: str = "",
    kategori: str = "",
    durum: str = "",
    para_birimi: str = "",
) -> list[SabitGiderler]:
    """Aktif firmaya ait sabit gider tanımlarını filtreleyerek listeler."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(SabitGiderler)
    if resolved_firma is not None:
        stmt = stmt.where(SabitGiderler.firma_id == resolved_firma)

    clean_q = (q or "").strip()
    if clean_q:
        like = f"%{clean_q}%"
        stmt = stmt.where(
            or_(
                SabitGiderler.ad.ilike(like),
                SabitGiderler.aciklama.ilike(like),
                SabitGiderler.kategori.ilike(like),
            )
        )
    if kategori and kategori in SABIT_GIDER_KATEGORI_KODLARI:
        stmt = stmt.where(SabitGiderler.kategori == kategori)
    if para_birimi and para_birimi in PARA_BIRIMLERI:
        stmt = stmt.where(SabitGiderler.para_birimi == para_birimi)
    if durum == "AKTIF":
        stmt = stmt.where(SabitGiderler.aktif.is_(True))
    elif durum == "PASIF":
        stmt = stmt.where(SabitGiderler.aktif.is_(False))

    stmt = stmt.order_by(
        SabitGiderler.aktif.desc(),
        SabitGiderler.odeme_gunu.asc(),
        SabitGiderler.ad.asc(),
    )
    return list(session.scalars(stmt).all())


def summarize_sabit_giderler(items: list[SabitGiderler]) -> dict[str, Any]:
    """Aktif sabit giderlerin döviz bazlı aylık toplamlarını kesin Decimal olarak döndürür."""
    totals: dict[str, Decimal] = {pb: Decimal("0.00") for pb in PARA_BIRIMLERI}
    aktif_sayisi = 0
    for it in items:
        if not it.aktif:
            continue
        aktif_sayisi += 1
        pb = (it.para_birimi or "TRY").upper()
        if pb not in totals:
            totals[pb] = Decimal("0.00")
        totals[pb] = (totals[pb] + Decimal(it.tutar or Decimal("0.00"))).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
    return {
        "toplam_sayisi": len(items),
        "aktif_sayisi": aktif_sayisi,
        "pasif_sayisi": len(items) - aktif_sayisi,
        "aylik_toplamlar": totals,
    }


def save_sabit_gider(
    session: Session,
    form: dict[str, Any],
    *,
    gider: SabitGiderler | None = None,
    firma_id: int | None = None,
) -> tuple[SabitGiderler | None, list[str]]:
    """Sabit gider kaydını doğrular ve oluşturur veya günceller."""
    errors: list[str] = []
    resolved_firma = (
        gider.firma_id
        if gider is not None
        else (firma_id if firma_id is not None else get_active_firma_id())
    )
    if resolved_firma is None:
        errors.append("Aktif firma seçimi bulunamadı.")

    ad = (form.get("ad") or "").strip()
    if not ad:
        errors.append("Sabit gider adı zorunludur.")
    elif len(ad) > 140:
        errors.append("Sabit gider adı en fazla 140 karakter olabilir.")

    kategori = (form.get("kategori") or "DIGER").strip().upper()
    if kategori not in SABIT_GIDER_KATEGORI_KODLARI:
        errors.append("Geçersiz sabit gider kategorisi seçildi.")

    para_birimi = (form.get("para_birimi") or "TRY").strip().upper()
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçersiz para birimi seçildi (TRY / USD / EUR).")

    try:
        tutar = parse_decimal(form.get("tutar"), default=Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if tutar <= Decimal("0.00"):
            errors.append("Tutar sıfırdan büyük olmalıdır.")
    except ValueError:
        tutar = Decimal("0.00")
        errors.append("Tutar geçerli bir sayı olmalıdır.")

    odeme_gunu_raw = str(form.get("odeme_gunu") or "").strip()
    try:
        odeme_gunu = int(odeme_gunu_raw)
        if odeme_gunu < 1 or odeme_gunu > 31:
            errors.append("Ödeme günü 1 ile 31 arasında olmalıdır.")
    except ValueError:
        odeme_gunu = 1
        errors.append("Ödeme günü 1 ile 31 arasında tam sayı olmalıdır.")

    kdv_raw = str(form.get("kdv_orani") or "").strip()
    kdv_orani: Decimal | None = None
    if kdv_raw != "":
        try:
            kdv_orani = parse_decimal(kdv_raw, default=Decimal("0.00")).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )
            if kdv_orani < Decimal("0.00") or kdv_orani > Decimal("100.00"):
                errors.append("KDV oranı %0 ile %100 arasında olmalıdır.")
        except ValueError:
            errors.append("KDV oranı geçerli bir sayı olmalıdır.")

    aktif = _parse_bool_flag(form.get("aktif"), default=True)
    aciklama = (form.get("aciklama") or "").strip() or None

    if errors:
        return None, errors

    is_new = gider is None
    if is_new:
        rec = SabitGiderler(
            firma_id=int(resolved_firma),
            ad=ad,
            kategori=kategori,
            tutar=tutar,
            para_birimi=para_birimi,
            odeme_gunu=odeme_gunu,
            kdv_orani=kdv_orani,
            aktif=aktif,
            aciklama=aciklama,
        )
        session.add(rec)
    else:
        rec = gider
        rec.ad = ad
        rec.kategori = kategori
        rec.tutar = tutar
        rec.para_birimi = para_birimi
        rec.odeme_gunu = odeme_gunu
        rec.kdv_orani = kdv_orani
        rec.aktif = aktif
        rec.aciklama = aciklama

    session.flush()
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="OLUSTURMA" if is_new else "GUNCELLEME",
        belge_kodu=f"SG-{rec.id}",
        firma_id=rec.firma_id,
        sonraki=f"{rec.ad} • {rec.tutar} {rec.para_birimi} • Ayın {rec.odeme_gunu}. günü",
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Sabit gider kaydedilemedi."]
    return rec, []


def toggle_sabit_gider_aktif(
    session: Session,
    gider: SabitGiderler,
) -> tuple[bool, list[str]]:
    """Sabit giderin aktif/pasif durumunu değiştirir."""
    gider.aktif = not bool(gider.aktif)
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="GUNCELLEME",
        belge_kodu=f"SG-{gider.id}",
        firma_id=gider.firma_id,
        sonraki=f"{gider.ad} -> {'Aktif' if gider.aktif else 'Pasif'}",
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Durum güncellenemedi."]
    return True, []


def delete_sabit_gider(
    session: Session,
    gider: SabitGiderler,
) -> tuple[bool, list[str]]:
    """Sabit gider tanımını siler ve denetim izi yazar."""
    ozet = f"{gider.ad} • {gider.tutar} {gider.para_birimi}"
    belge_kodu = f"SG-{gider.id}"
    fid = gider.firma_id
    session.delete(gider)
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="SILME",
        belge_kodu=belge_kodu,
        firma_id=fid,
        onceki=ozet,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Sabit gider silinemedi."]
    return True, []


# ============================================================================
# PAKET 2A: MANUEL NAKİT PLAN KALEMLERİ CRUD SERVİSLERİ
# ============================================================================


def list_nakit_plan_kalemleri(
    session: Session,
    *,
    firma_id: int | None = None,
    q: str = "",
    yon: str = "",
    durum: str = "",
    para_birimi: str = "",
    baslangic: str = "",
    bitis: str = "",
) -> list[NakitPlanKalemleri]:
    """Aktif firmaya ait manuel nakit plan kalemlerini filtreleyerek listeler."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(NakitPlanKalemleri)
    if resolved_firma is not None:
        stmt = stmt.where(NakitPlanKalemleri.firma_id == resolved_firma)

    clean_q = (q or "").strip()
    if clean_q:
        stmt = stmt.where(NakitPlanKalemleri.aciklama.ilike(f"%{clean_q}%"))
    if yon and yon in NAKIT_PLAN_YON_KODLARI:
        stmt = stmt.where(NakitPlanKalemleri.yon == yon)
    if para_birimi and para_birimi in PARA_BIRIMLERI:
        stmt = stmt.where(NakitPlanKalemleri.para_birimi == para_birimi)
    if durum == "BEKLEYEN":
        stmt = stmt.where(NakitPlanKalemleri.gerceklesti.is_(False))
    elif durum == "GERCEKLESTI":
        stmt = stmt.where(NakitPlanKalemleri.gerceklesti.is_(True))
    if baslangic:
        try:
            stmt = stmt.where(NakitPlanKalemleri.tarih >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            stmt = stmt.where(NakitPlanKalemleri.tarih <= date.fromisoformat(bitis))
        except ValueError:
            pass

    stmt = stmt.order_by(
        NakitPlanKalemleri.gerceklesti.asc(),
        NakitPlanKalemleri.tarih.asc(),
        NakitPlanKalemleri.id.desc(),
    )
    return list(session.scalars(stmt).all())


def summarize_nakit_plan_kalemleri(items: list[NakitPlanKalemleri]) -> dict[str, Any]:
    """Bekleyen (gerçekleşmemiş) nakit plan kalemlerinin döviz bazlı giriş/çıkış toplamlarını hesaplar."""
    giris: dict[str, Decimal] = {pb: Decimal("0.00") for pb in PARA_BIRIMLERI}
    cikis: dict[str, Decimal] = {pb: Decimal("0.00") for pb in PARA_BIRIMLERI}
    bekleyen_sayisi = 0
    for it in items:
        if it.gerceklesti:
            continue
        bekleyen_sayisi += 1
        pb = (it.para_birimi or "TRY").upper()
        if pb not in giris:
            giris[pb] = Decimal("0.00")
            cikis[pb] = Decimal("0.00")
        t = Decimal(it.tutar or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if it.yon == "GIRIS":
            giris[pb] = (giris[pb] + t).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        else:
            cikis[pb] = (cikis[pb] + t).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return {
        "toplam_sayisi": len(items),
        "bekleyen_sayisi": bekleyen_sayisi,
        "gerceklesen_sayisi": len(items) - bekleyen_sayisi,
        "bekleyen_giris": giris,
        "bekleyen_cikis": cikis,
    }


def save_nakit_plan_kalemi(
    session: Session,
    form: dict[str, Any],
    *,
    kalem: NakitPlanKalemleri | None = None,
    firma_id: int | None = None,
) -> tuple[NakitPlanKalemleri | None, list[str]]:
    """Manuel nakit plan kalemini doğrular ve oluşturur veya günceller."""
    errors: list[str] = []
    resolved_firma = (
        kalem.firma_id
        if kalem is not None
        else (firma_id if firma_id is not None else get_active_firma_id())
    )
    if resolved_firma is None:
        errors.append("Aktif firma seçimi bulunamadı.")

    tarih_raw = (form.get("tarih") or "").strip()
    try:
        tarih_val = date.fromisoformat(tarih_raw)
    except ValueError:
        tarih_val = date.today()
        errors.append("Geçerli bir plan tarihi giriniz (YYYY-AA-GG).")

    yon = (form.get("yon") or "CIKIS").strip().upper()
    if yon not in NAKIT_PLAN_YON_KODLARI:
        errors.append("Yön alanı GIRIS veya CIKIS olmalıdır.")

    aciklama = (form.get("aciklama") or "").strip()
    if not aciklama:
        errors.append("Açıklama zorunludur.")
    elif len(aciklama) > 250:
        errors.append("Açıklama en fazla 250 karakter olabilir.")

    para_birimi = (form.get("para_birimi") or "TRY").strip().upper()
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçersiz para birimi seçildi (TRY / USD / EUR).")

    try:
        tutar = parse_decimal(form.get("tutar"), default=Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if tutar <= Decimal("0.00"):
            errors.append("Tutar sıfırdan büyük olmalıdır.")
    except ValueError:
        tutar = Decimal("0.00")
        errors.append("Tutar geçerli bir sayı olmalıdır.")

    if kalem is not None:
        locked_kalem = lock_for_update(session, NakitPlanKalemleri, kalem.id)
        if locked_kalem is None:
            return None, ["Nakit plan kalemi bulunamadı."]
        kalem = locked_kalem
        if kalem.kasa_hareket_id is not None and (
            kalem.tarih != tarih_val
            or kalem.yon != yon
            or kalem.tutar != tutar
            or kalem.para_birimi != para_birimi
        ):
            errors.append(
                "Kasa/Banka hareketine bağlı gerçekleşmiş kalemin tarih, yön, tutar ve para birimi değiştirilemez; önce 'Bekliyor Yap' ile geri alınız."
            )

    if errors:
        return None, errors

    is_new = kalem is None
    if is_new:
        rec = NakitPlanKalemleri(
            firma_id=int(resolved_firma),
            tarih=tarih_val,
            yon=yon,
            aciklama=aciklama,
            tutar=tutar,
            para_birimi=para_birimi,
            gerceklesti=False,
        )
        session.add(rec)
    else:
        rec = kalem
        rec.tarih = tarih_val
        rec.yon = yon
        rec.aciklama = aciklama
        rec.tutar = tutar
        rec.para_birimi = para_birimi

    session.flush()
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="OLUSTURMA" if is_new else "GUNCELLEME",
        belge_kodu=f"NP-{rec.id}",
        firma_id=rec.firma_id,
        sonraki=f"{rec.tarih} {rec.yon} {rec.tutar} {rec.para_birimi} • {rec.aciklama}",
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Nakit plan kalemi kaydedilemedi."]
    return rec, []


def list_nakit_plan_kasa_secenekleri(
    session: Session,
    kalem: NakitPlanKalemleri,
) -> list[KasaBanka]:
    """Kalemin firmasına ve para birimine uygun aktif Kasa/Banka hesapları."""
    stmt = (
        select(KasaBanka)
        .where(
            KasaBanka.aktif.is_(True),
            KasaBanka.firma_id == kalem.firma_id,
            KasaBanka.para_birimi == kalem.para_birimi,
        )
        .order_by(KasaBanka.hesap_kodu.asc())
    )
    return list(session.scalars(stmt).all())


def gerceklestir_nakit_plan_kalemi(
    session: Session,
    kalem: NakitPlanKalemleri,
    form: dict[str, Any],
    *,
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Nakit plan kalemini tek atomik transaction'da Kasa/Banka hareketine dönüştürerek gerçekleştirir."""
    locked_kalem = lock_for_update(session, NakitPlanKalemleri, kalem.id)
    if locked_kalem is None:
        return False, ["Nakit plan kalemi bulunamadı."]
    kalem = locked_kalem
    if kalem.gerceklesti:
        return False, ["Bu nakit plan kalemi zaten gerçekleşti olarak işaretlenmiş."]

    uygun = list_nakit_plan_kasa_secenekleri(session, kalem)
    if not uygun:
        return False, [
            f"Firmanızda {kalem.para_birimi} para birimli aktif bir Kasa/Banka hesabı bulunmuyor. "
            "Kalemi gerçekleştirmek için önce Finans ekranından (/finans) bir kasa veya banka hesabı tanımlayınız."
        ]

    raw_kb = str(form.get("kasa_banka_id") or "").strip()
    hesap = lock_for_update(session, KasaBanka, int(raw_kb)) if raw_kb.isdigit() else None
    if hesap is None:
        return False, ["Gerçekleştirmek için bir Kasa/Banka hesabı seçiniz."]
    if (
        not hesap.aktif
        or hesap.firma_id != kalem.firma_id
        or hesap.para_birimi != kalem.para_birimi
    ):
        return False, [
            f"Seçilen hesap aktif firmaya ait, aktif ve {kalem.para_birimi} para birimli olmalıdır."
        ]

    tarih = kalem.tarih
    raw_tarih = str(form.get("tarih") or "").strip()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            return False, ["Geçersiz işlem tarihi formatı."]

    aciklama = (str(form.get("aciklama") or "").strip() or kalem.aciklama)[:300]
    tutar = Decimal(kalem.tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    islem_turu = "TAHSILAT" if kalem.yon == "GIRIS" else "ODEME"

    try:
        if islem_turu == "TAHSILAT":
            hesap.apply_balance_change(tutar)
        else:
            validate_gecmis_tarihli_cikis(session, hesap, tarih=tarih, tutar=tutar)
            hesap.check_and_withdraw(tutar)

        hareket = KasaBankaHareketleri(
            firma_id=kalem.firma_id,
            kasa_banka_id=hesap.id,
            tarih=tarih,
            islem_turu=islem_turu,
            belge_no=f"NP-{kalem.id}",
            aciklama=aciklama,
            tutar=tutar,
            para_birimi=hesap.para_birimi,
            cari_tutar=Decimal("0.00"),
            cari_para_birimi=hesap.para_birimi,
            kur_degeri=Decimal("1.0000"),
            durum="AKTİF",
            aktif=True,
            olusturan_id=user_id,
        )
        session.add(hareket)
        session.flush()

        kalem.gerceklesti = True
        kalem.kasa_banka_id = hesap.id
        kalem.kasa_hareket_id = hareket.id
        log_audit(
            session,
            modul="KASA_BANKA",
            islem_turu="GUNCELLEME",
            belge_kodu=f"NP-{kalem.id}",
            firma_id=kalem.firma_id,
            sonraki=(
                f"{kalem.aciklama} -> Gerçekleşti • {hesap.hesap_kodu} • {islem_turu} {tutar} "
                f"{hesap.para_birimi} • yeni bakiye {hesap.guncel_bakiye}"
            ),
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Nakit plan gerçekleşmesi işlenemedi."]
    return True, []


def toggle_nakit_plan_gerceklesti(
    session: Session,
    kalem: NakitPlanKalemleri,
) -> tuple[bool, list[str]]:
    """Gerçekleşmiş kalemi 'Bekliyor'a döndürür; bağlı kasa/banka hareketini atomik olarak iptal eder.

    Bekleyen bir kalemi doğrudan gerçekleşti yapmak için ``gerceklestir_nakit_plan_kalemi`` kullanılır.
    """
    if not kalem.gerceklesti:
        return False, ["Bekleyen kalem yalnızca Kasa/Banka seçilerek gerçekleştirilebilir."]

    locked_kalem = lock_for_update(session, NakitPlanKalemleri, kalem.id)
    if locked_kalem is None:
        return False, ["Nakit plan kalemi bulunamadı."]
    kalem = locked_kalem
    if not kalem.gerceklesti:
        return False, ["Bu nakit plan kalemi zaten 'Bekliyor' durumunda."]

    if kalem.kasa_hareket_id is not None:
        # Kilit sırası: KasaBanka -> KasaBankaHareketleri (cancel_cari_payment içinde)
        hareket = session.get(KasaBankaHareketleri, kalem.kasa_hareket_id)
        if hareket is not None and hareket.aktif:
            ok, errs = cancel_cari_payment(
                session,
                hareket,
                gerekce="Nakit plan gerçekleşmesi geri alındı",
                commit=False,
            )
            if not ok:
                session.rollback()
                return False, errs
    kalem.gerceklesti = False
    kalem.kasa_banka_id = None
    kalem.kasa_hareket_id = None
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="GUNCELLEME",
        belge_kodu=f"NP-{kalem.id}",
        firma_id=kalem.firma_id,
        sonraki=f"{kalem.aciklama} -> Bekliyor",
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Nakit plan durumu güncellenemedi."]
    return True, []

def delete_nakit_plan_kalemi(
    session: Session,
    kalem: NakitPlanKalemleri,
) -> tuple[bool, list[str]]:
    """Nakit plan kalemini siler ve denetim izi yazar."""
    locked_kalem = lock_for_update(session, NakitPlanKalemleri, kalem.id)
    if locked_kalem is None:
        return False, ["Nakit plan kalemi bulunamadı."]
    kalem = locked_kalem
    if kalem.gerceklesti or kalem.kasa_hareket_id is not None:
        return False, [
            "Gerçekleşmiş veya kasa/banka hareketine bağlı nakit plan kalemi silinemez; önce gerçekleşmeyi geri alınız."
        ]

    ozet = f"{kalem.tarih} {kalem.yon} {kalem.tutar} {kalem.para_birimi} • {kalem.aciklama}"
    belge_kodu = f"NP-{kalem.id}"
    fid = kalem.firma_id
    session.delete(kalem)
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="SILME",
        belge_kodu=belge_kodu,
        firma_id=fid,
        onceki=ozet,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Nakit plan kalemi silinemedi."]
    return True, []


# ============================================================================
# PAKET 2A: KDV İADE DOSYALARI CRUD SERVİSLERİ
# ============================================================================


def list_kdv_iade_dosyalari(
    session: Session,
    *,
    firma_id: int | None = None,
    donem: str = "",
    tur: str = "",
    durum: str = "",
    q: str = "",
) -> list[KdvIadeDosyalari]:
    """Aktif firmaya ait KDV iade dosyalarını filtreleyerek listeler."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(KdvIadeDosyalari)
    if resolved_firma is not None:
        stmt = stmt.where(KdvIadeDosyalari.firma_id == resolved_firma)

    if donem:
        stmt = stmt.where(KdvIadeDosyalari.donem == donem.strip())
    if tur and tur in KDV_IADE_TUR_KODLARI:
        stmt = stmt.where(KdvIadeDosyalari.tur == tur)
    if durum and durum in KDV_IADE_DURUM_KODLARI:
        stmt = stmt.where(KdvIadeDosyalari.durum == durum)
    clean_q = (q or "").strip()
    if clean_q:
        like = f"%{clean_q}%"
        stmt = stmt.where(
            or_(
                KdvIadeDosyalari.donem.ilike(like),
                KdvIadeDosyalari.aciklama.ilike(like),
            )
        )

    stmt = stmt.order_by(KdvIadeDosyalari.donem.desc(), KdvIadeDosyalari.id.desc())
    return list(session.scalars(stmt).all())


def save_kdv_iade_dosyasi(
    session: Session,
    form: dict[str, Any],
    *,
    dosya: KdvIadeDosyalari | None = None,
    firma_id: int | None = None,
) -> tuple[KdvIadeDosyalari | None, list[str]]:
    """KDV iade dosyasını doğrular ve oluşturur veya günceller."""
    errors: list[str] = []
    resolved_firma = (
        dosya.firma_id
        if dosya is not None
        else (firma_id if firma_id is not None else get_active_firma_id())
    )
    if resolved_firma is None:
        errors.append("Aktif firma seçimi bulunamadı.")

    donem_raw = (form.get("donem") or "").strip()
    donem_val = donem_raw
    if not donem_raw:
        errors.append("Dönem alanı zorunludur (YYYY-AA).")
    else:
        try:
            donem_val, _, _ = parse_donem(donem_raw)
        except ValueError as exc:
            errors.append(str(exc))

    tur = (form.get("tur") or "IHRACAT").strip().upper()
    if tur not in KDV_IADE_TUR_KODLARI:
        errors.append("Geçersiz KDV iade türü seçildi.")

    durum = (form.get("durum") or "HAZIRLANIYOR").strip().upper()
    if durum not in KDV_IADE_DURUM_KODLARI:
        errors.append("Geçersiz KDV iade durumu seçildi.")

    try:
        tutar = parse_decimal(form.get("tutar"), default=Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if tutar <= Decimal("0.00"):
            errors.append("İade tutarı sıfırdan büyük olmalıdır.")
    except ValueError:
        tutar = Decimal("0.00")
        errors.append("İade tutarı geçerli bir sayı olmalıdır.")

    basvuru_tarihi: date | None = None
    basvuru_raw = (form.get("basvuru_tarihi") or "").strip()
    if basvuru_raw:
        try:
            basvuru_tarihi = date.fromisoformat(basvuru_raw)
        except ValueError:
            errors.append("Başvuru tarihi geçerli bir tarih olmalıdır.")

    odeme_tarihi: date | None = None
    odeme_raw = (form.get("odeme_tarihi") or "").strip()
    if odeme_raw:
        try:
            odeme_tarihi = date.fromisoformat(odeme_raw)
        except ValueError:
            errors.append("Ödeme tarihi geçerli bir tarih olmalıdır.")

    if basvuru_tarihi and odeme_tarihi and odeme_tarihi < basvuru_tarihi:
        errors.append("Ödeme tarihi, başvuru tarihinden önce olamaz.")

    aciklama = (form.get("aciklama") or "").strip() or None

    if errors:
        return None, errors

    is_new = dosya is None
    if is_new:
        rec = KdvIadeDosyalari(
            firma_id=int(resolved_firma),
            donem=donem_val,
            tur=tur,
            tutar=tutar,
            durum=durum,
            basvuru_tarihi=basvuru_tarihi,
            odeme_tarihi=odeme_tarihi,
            aciklama=aciklama,
        )
        session.add(rec)
    else:
        rec = dosya
        rec.donem = donem_val
        rec.tur = tur
        rec.tutar = tutar
        rec.durum = durum
        rec.basvuru_tarihi = basvuru_tarihi
        rec.odeme_tarihi = odeme_tarihi
        rec.aciklama = aciklama

    session.flush()
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="OLUSTURMA" if is_new else "GUNCELLEME",
        belge_kodu=f"KDV-{rec.donem}-{rec.id}",
        firma_id=rec.firma_id,
        sonraki=f"{rec.donem} {rec.tur} {rec.tutar} TRY ({rec.durum})",
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "KDV iade dosyası kaydedilemedi."]
    return rec, []


def delete_kdv_iade_dosyasi(
    session: Session,
    dosya: KdvIadeDosyalari,
) -> tuple[bool, list[str]]:
    """KDV iade dosyasını siler ve denetim izi yazar."""
    locked_dosya = lock_for_update(session, KdvIadeDosyalari, dosya.id)
    if locked_dosya is None:
        return False, ["KDV iade dosyası bulunamadı."]
    dosya = locked_dosya
    if dosya.durum in ("VERGI_DAIRESINDE", "YMM_INCELEMEDE", "ODENDI"):
        return False, [
            f"'{dosya.durum}' durumundaki KDV iade dosyası silinemez."
        ]

    ozet = f"{dosya.donem} {dosya.tur} {dosya.tutar} TRY ({dosya.durum})"
    belge_kodu = f"KDV-{dosya.donem}-{dosya.id}"
    fid = dosya.firma_id
    session.delete(dosya)
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="SILME",
        belge_kodu=belge_kodu,
        firma_id=fid,
        onceki=ozet,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "KDV iade dosyası silinemedi."]
    return True, []
