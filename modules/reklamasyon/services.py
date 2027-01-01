"""Paket 5 İş Kuralları: Reklamasyon (Credit Note), Satıştan İade (IADE_GIRIS) ve Konsinye Takibi."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import cancel_cari_hareket, create_cari_hareket, get_invoice_paid_amount
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import lock_for_update, safe_commit
from core.inventory import (
    get_order_snapshot,
    get_sales_invoice_snapshot,
    get_shipment_detail_for_invoice,
    get_source_document_qty_for_return,
    list_company_lots_for_return,
    list_company_proformas_brief,
    list_company_sales_invoices_brief,
    list_company_shipments_brief,
    record_sales_return_stock_entry,
    reverse_sales_return_stock_entry,
)
from core.kdv import KdvDonemKilitliError, assert_kdv_donemi_acik
from core.models import (
    KONSINYE_ODEME_DURUM_KODLARI,
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    REKLAMASYON_DURUM_KODLARI,
    REKLAMASYON_GEREKCE_KODLARI,
    REKLAMASYON_UYGULAMA_KODLARI,
    Cariler,
    Depolar,
    Firmalar,
    KonsinyeKayitlari,
    KonsinyeSatislari,
    Kullanicilar,
    Reklamasyonlar,
    ReklamasyonMahsuplari,
    SatisIadeleri,
)
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date
from core.utils import code_upper, is_checked, parse_decimal, tr_upper, tr_upper_opt

QTY_QUANT = Decimal("0.001")


def _q2(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _q3(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.000")
    if isinstance(val, Decimal):
        return val.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


def _generate_yearly_code(
    session: Session,
    model: type,
    attr_name: str,
    prefix: str,
    ref_date: date | None = None,
    *,
    firma_id: int | None = None,
) -> str:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    firma = session.get(Firmalar, resolved_firma) if resolved_firma is not None else None
    kisa = firma.resolved_kisa_kod if firma is not None else "MRM"
    dt = ref_date or date.today()
    stem = f"{kisa}-{prefix}-{dt.year}-"
    col = getattr(model, attr_name)
    stmt = select(col).where(col.like(f"{stem}%"))
    if resolved_firma is not None and hasattr(model, "firma_id"):
        stmt = stmt.where(model.firma_id == resolved_firma)
    existing = list(session.scalars(stmt).all())
    max_seq = 0
    for code in existing:
        tail = str(code or "")[len(stem) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{stem}{max_seq + 1:04d}"


def list_active_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    return list(session.scalars(stmt).all())


def list_active_depolar(session: Session, firma_id: int | None) -> list[Depolar]:
    stmt = select(Depolar).where(Depolar.aktif.is_(True)).order_by(Depolar.depo_adi.asc())
    if firma_id is not None:
        stmt = stmt.where(Depolar.firma_id == firma_id)
    return list(session.scalars(stmt).all())


def get_form_reference_lists(session: Session, firma_id: int | None) -> dict[str, Any]:
    return {
        "cariler": list_active_cariler(session, firma_id),
        "depolar": list_active_depolar(session, firma_id),
        "faturalar": list_company_sales_invoices_brief(session, firma_id),
        "proformalar": list_company_proformas_brief(session, firma_id),
        "sevkiyatlar": list_company_shipments_brief(session, firma_id),
        "lotlar": list_company_lots_for_return(session, firma_id),
    }


# ============================================================================
# 1. REKLAMASYON (CREDIT NOTE / ALACAK DEKONTU)
# ============================================================================


def list_reklamasyonlar(
    session: Session,
    *,
    firma_id: int | None = None,
    q: str = "",
    durum: str = "",
    uygulama_tipi: str = "",
) -> list[Reklamasyonlar]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = (
        select(Reklamasyonlar)
        .join(Cariler, Reklamasyonlar.cari_id == Cariler.id)
        .options(
            joinedload(Reklamasyonlar.cari),
            joinedload(Reklamasyonlar.mahsuplar),
        )
    )
    if resolved_firma is not None:
        stmt = stmt.where(Reklamasyonlar.firma_id == resolved_firma)
    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                Reklamasyonlar.reklamasyon_no.ilike(like_raw),
                Reklamasyonlar.kaynak_proforma_no.ilike(like_raw),
                Reklamasyonlar.kaynak_fatura_no.ilike(like_raw),
                Reklamasyonlar.aciklama.ilike(like_up),
                Cariler.unvan.ilike(like_up),
            )
        )
    if durum and durum in REKLAMASYON_DURUM_KODLARI:
        stmt = stmt.where(Reklamasyonlar.durum == durum)
    if uygulama_tipi and uygulama_tipi in REKLAMASYON_UYGULAMA_KODLARI:
        stmt = stmt.where(Reklamasyonlar.uygulama_tipi == uygulama_tipi)
    stmt = stmt.order_by(desc(Reklamasyonlar.tarih), desc(Reklamasyonlar.id))
    return list(session.scalars(stmt).unique().all())


def get_reklamasyon_by_id(session: Session, reklamasyon_id: int) -> Reklamasyonlar | None:
    return session.scalar(
        select(Reklamasyonlar)
        .options(
            joinedload(Reklamasyonlar.firma),
            joinedload(Reklamasyonlar.cari),
            joinedload(Reklamasyonlar.olusturan),
            joinedload(Reklamasyonlar.onaylayan),
            joinedload(Reklamasyonlar.mahsuplar),
        )
        .where(Reklamasyonlar.id == reklamasyon_id)
    )


def _post_reklamasyon_cari_alacak(
    session: Session,
    cn: Reklamasyonlar,
    *,
    user_id: int | None = None,
) -> int:
    """Onaylanan reklamasyon için cari hesaba ALACAK hareketini atomik oturum içinde işler."""
    is_direct_deduct = cn.uygulama_tipi == "FATURADAN_DUS"
    ref_parts = []
    if cn.kaynak_proforma_no:
        ref_parts.append(f"PI {cn.kaynak_proforma_no}")
    if cn.kaynak_fatura_no:
        ref_parts.append(f"Fatura {cn.kaynak_fatura_no}")
    ref_suffix = f" ({' / '.join(ref_parts)})" if ref_parts else ""
    ch_desc = (
        f"{cn.reklamasyon_no} - Reklamasyon Faturadan Düşüm{ref_suffix}"
        if is_direct_deduct
        else f"{cn.reklamasyon_no} - Kullanılabilir Reklamasyon Kredisi{ref_suffix}"
    )

    pb = (cn.para_birimi or "TRY").upper()
    if pb == "TRY":
        cn_kur = Decimal("1.0000")
    else:
        cn_kur = (
            Decimal(cn.kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            if cn.kur is not None
            else Decimal("0.0000")
        )
        if cn_kur <= Decimal("0.0000"):
            raise ValueError(
                f"Reklamasyon {cn.reklamasyon_no} ({pb}) için geçerli bir kur değeri tanımlı olmalıdır."
            )

    ch = create_cari_hareket(
        session,
        firma_id=cn.firma_id,
        cari_id=cn.cari_id,
        tarih=cn.tarih,
        hareket_tipi="REKLAMASYON_KREDI",
        islem_alt_tipi="REKLAMASYON_KREDI",
        yon="ALACAK",
        belge_no=cn.reklamasyon_no,
        aciklama=ch_desc[:300],
        para_birimi=cn.para_birimi,
        borc=Decimal("0.00"),
        alacak=Decimal(cn.tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        kur_degeri=cn_kur,
        bagli_fatura_id=cn.kaynak_fatura_id if is_direct_deduct else None,
        bagli_siparis_id=cn.kaynak_proforma_id,
        kaynak_modul="reklamasyon",
        kaynak_id=cn.id,
        kur_farkina_tabi=False,
        olusturan_id=user_id,
    )
    cn.cari_hareket_id = ch.id
    session.flush()
    return ch.id


def create_reklamasyon(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
    can_approve: bool = True,
) -> tuple[Reklamasyonlar | None, list[str]]:
    """Yeni Reklamasyon / Credit Note kaydı oluşturur.

    - `can_approve=True`: Doğrudan `ONAYLANDI` olarak açar, onaylayan/tarih ve cari ALACAK işler.
    - `can_approve=False`: `ONAY_BEKLIYOR` durumunda talep oluşturur; onaylanmadan cariye ve mahsuba yansımaz.
    """
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    raw_cari_id = str(form.get("cari_id") or "").strip()
    cari = session.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        cari = None
        errors.append("Geçerli bir müşteri carisi seçiniz.")

    tarih = date.today()
    tarih_gecerli = True
    raw_tarih = str(form.get("tarih") or "").strip()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz reklamasyon tarihi.")
            tarih_gecerli = False

    if tarih_gecerli:
        try:
            assert_kdv_donemi_acik(session, resolved_firma, tarih)
        except KdvDonemKilitliError as exc:
            errors.append(str(exc))

    para_birimi = code_upper(form.get("para_birimi") or "USD")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz (USD, EUR, TRY).")

    try:
        tutar = parse_decimal(form.get("tutar"), decimals=2, allow_negative=False)
        if tutar <= Decimal("0.00"):
            errors.append("Reklamasyon tutarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Tutar: {exc}")
        tutar = Decimal("0.00")

    gerekce = code_upper(form.get("gerekce") or "DIGER")
    if gerekce not in REKLAMASYON_GEREKCE_KODLARI:
        errors.append("Geçerli bir reklamasyon gerekçesi seçiniz.")

    uygulama_tipi = code_upper(form.get("uygulama_tipi") or "SONRAKI_SIPARISE_KREDI")
    if uygulama_tipi not in REKLAMASYON_UYGULAMA_KODLARI:
        errors.append("Geçerli bir uygulama tipi seçiniz.")

    raw_pi_id = str(form.get("kaynak_proforma_id") or "").strip()
    kaynak_proforma_id = int(raw_pi_id) if raw_pi_id.isdigit() else None
    kaynak_proforma_no = (str(form.get("kaynak_proforma_no") or "").strip().upper()[:60]) or None

    raw_ftr_id = str(form.get("kaynak_fatura_id") or "").strip()
    kaynak_fatura_id = int(raw_ftr_id) if raw_ftr_id.isdigit() else None
    kaynak_fatura_no = (str(form.get("kaynak_fatura_no") or "").strip().upper()[:60]) or None

    if uygulama_tipi == "FATURADAN_DUS" and kaynak_fatura_id is None:
        errors.append(
            "'Faturadan Düş' seçeneği için sistemde kayıtlı bir kaynak satış faturası seçilmelidir."
        )

    if kaynak_proforma_id is not None:
        ord_snap = get_order_snapshot(session, kaynak_proforma_id)
        if ord_snap is None or ord_snap.get("firma_id") != resolved_firma:
            errors.append("Seçilen kaynak proforma/sipariş bulunamadı veya aktif firmaya ait değil.")
        elif cari is not None and ord_snap.get("cari_id") != cari.id:
            errors.append("Kaynak proforma/sipariş seçilen cari hesaba ait değil.")
        elif not kaynak_proforma_no and ord_snap.get("siparis_no"):
            kaynak_proforma_no = str(ord_snap["siparis_no"])[:60]

    if kaynak_fatura_id is not None:
        ftr_snap = get_sales_invoice_snapshot(session, kaynak_fatura_id, for_update=True)
        if ftr_snap is None or ftr_snap.get("firma_id") != resolved_firma:
            errors.append("Seçilen kaynak satış faturası bulunamadı veya aktif firmaya ait değil.")
        elif cari is not None and ftr_snap.get("cari_id") != cari.id:
            errors.append("Kaynak satış faturası seçilen cari hesaba ait değil.")
        elif ftr_snap.get("durum") != "ONAYLANDI":
            errors.append(
                "Yalnızca ONAYLANDI durumundaki satış faturaları için reklamasyon kaydı oluşturulabilir."
            )
        else:
            if not kaynak_fatura_no and ftr_snap.get("fatura_no"):
                kaynak_fatura_no = str(ftr_snap["fatura_no"])[:60]
            if uygulama_tipi == "FATURADAN_DUS":
                ftr_pb = code_upper(ftr_snap.get("para_birimi") or "")
                if ftr_pb and para_birimi != ftr_pb:
                    errors.append(
                        f"'Faturadan Düş' işleminde reklamasyon para birimi ({para_birimi}) "
                        f"kaynak fatura para birimiyle ({ftr_pb}) eşleşmelidir."
                    )
                elif tutar > Decimal("0.00"):
                    ftr_toplam = _q2(ftr_snap.get("genel_toplam"))
                    odenen = _q2(get_invoice_paid_amount(session, kaynak_fatura_id))
                    existing_cn_deduct = _q2(
                        session.scalar(
                            select(func.coalesce(func.sum(Reklamasyonlar.tutar), Decimal("0.00"))).where(
                                Reklamasyonlar.firma_id == resolved_firma,
                                Reklamasyonlar.kaynak_fatura_id == kaynak_fatura_id,
                                Reklamasyonlar.uygulama_tipi == "FATURADAN_DUS",
                                Reklamasyonlar.durum.in_(("ONAY_BEKLIYOR", "ONAYLANDI")),
                            )
                        )
                    )
                    ftr_kalan = max(Decimal("0.00"), _q2(ftr_toplam - odenen - existing_cn_deduct))
                    if tutar > ftr_kalan:
                        errors.append(
                            f"Reklamasyon tutarı ({tutar:.2f} {ftr_pb}), kaynak faturanın kalan tutarını "
                            f"({ftr_kalan:.2f} {ftr_pb}) aşamaz."
                        )

    if errors or cari is None:
        session.rollback()
        return None, errors

    kur = Decimal("1.0000")
    raw_kur = str(form.get("kur") or "").strip()
    if para_birimi != "TRY":
        if raw_kur:
            try:
                kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
                if kur <= Decimal("0.0000"):
                    return None, ["Döviz kuru sıfırdan büyük olmalıdır."]
            except ValueError as exc:
                return None, [f"Döviz kuru geçersiz: {exc}"]
        else:
            try:
                kur, _ = get_tcmb_rate_for_date(session, tarih, para_birimi)
            except KurBulunamadiError as exc:
                return None, [str(exc)]

    reklamasyon_no = (
        str(form.get("reklamasyon_no") or "").strip().upper()[:40]
        or _generate_yearly_code(
            session, Reklamasyonlar, "reklamasyon_no", "CN", tarih, firma_id=resolved_firma
        )
    )

    is_direct_deduct = uygulama_tipi == "FATURADAN_DUS"
    now_ts = datetime.now()
    if can_approve:
        kullanilan = tutar if is_direct_deduct else Decimal("0.00")
        kalan = Decimal("0.00") if is_direct_deduct else tutar
        durum = "ONAYLANDI"
        onaylayan_id = user_id
        onay_tarihi = now_ts
    else:
        kullanilan = Decimal("0.00")
        kalan = Decimal("0.00")
        durum = "ONAY_BEKLIYOR"
        onaylayan_id = None
        onay_tarihi = None

    cn = Reklamasyonlar(
        firma_id=resolved_firma,
        cari_id=cari.id,
        reklamasyon_no=reklamasyon_no,
        kaynak_proforma_id=kaynak_proforma_id,
        kaynak_proforma_no=kaynak_proforma_no,
        kaynak_fatura_id=kaynak_fatura_id,
        kaynak_fatura_no=kaynak_fatura_no,
        tarih=tarih,
        para_birimi=para_birimi,
        kur=kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP),
        tutar=tutar,
        kullanilan_tutar=kullanilan,
        kalan_tutar=kalan,
        gerekce=gerekce,
        aciklama=tr_upper_opt(form.get("aciklama")),
        uygulama_tipi=uygulama_tipi,
        durum=durum,
        onaylayan_id=onaylayan_id,
        onay_tarihi=onay_tarihi,
        olusturan_id=user_id,
    )
    session.add(cn)
    session.flush()

    if can_approve:
        _post_reklamasyon_cari_alacak(session, cn, user_id=user_id)
        approver_obj = session.get(Kullanicilar, user_id) if user_id else None
        log_audit(
            session,
            modul="REKLAMASYON",
            islem_turu="ONAY",
            belge_kodu=cn.reklamasyon_no,
            gerekce=f"Reklamasyon ({cn.uygulama_tipi_etiketi}) oluşturuldu ve doğrudan onaylandı: {tutar} {para_birimi}",
            sonraki={
                "reklamasyon_no": cn.reklamasyon_no,
                "cari": cari.unvan,
                "tutar": tutar,
                "para_birimi": para_birimi,
                "uygulama_tipi": uygulama_tipi,
                "durum": cn.durum,
                "onaylayan_id": onaylayan_id,
                "onaylayan_kullanici": approver_obj.kullanici_adi if approver_obj else None,
                "onay_tarihi": now_ts.isoformat(timespec="seconds"),
                "kaynak_proforma_no": kaynak_proforma_no,
                "kaynak_fatura_no": kaynak_fatura_no,
            },
            firma_id=resolved_firma,
        )
    else:
        log_audit(
            session,
            modul="REKLAMASYON",
            islem_turu="OLUSTURMA",
            belge_kodu=cn.reklamasyon_no,
            gerekce=f"Reklamasyon talebi oluşturuldu (Yönetici / Yetkili Onayı Bekliyor): {tutar} {para_birimi}",
            sonraki={
                "reklamasyon_no": cn.reklamasyon_no,
                "cari": cari.unvan,
                "tutar": tutar,
                "para_birimi": para_birimi,
                "uygulama_tipi": uygulama_tipi,
                "durum": "ONAY_BEKLIYOR",
                "kaynak_proforma_no": kaynak_proforma_no,
                "kaynak_fatura_no": kaynak_fatura_no,
            },
            firma_id=resolved_firma,
        )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{reklamasyon_no}' reklamasyon numarası zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "Reklamasyon kaydedilemedi."]
    return cn, []


def approve_reklamasyon(
    session: Session,
    cn: Reklamasyonlar,
    *,
    approver: Kullanicilar | None = None,
) -> tuple[bool, list[str]]:
    """ONAY_BEKLIYOR durumundaki reklamasyonu onaylar, cari ALACAK işler ve denetim izine yazar."""
    locked_cn = lock_for_update(session, Reklamasyonlar, cn.id)
    if locked_cn is None:
        return False, ["Reklamasyon kaydı bulunamadı."]
    cn = locked_cn

    if cn.durum != "ONAY_BEKLIYOR":
        return False, [
            f"Yalnızca 'ONAY_BEKLIYOR' durumundaki reklamasyonlar onaylanabilir (Mevcut: {cn.durum_etiketi})."
        ]

    try:
        assert_kdv_donemi_acik(session, cn.firma_id, cn.tarih)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    now_ts = datetime.now()
    tutar = _q2(cn.tutar)
    is_direct_deduct = cn.uygulama_tipi == "FATURADAN_DUS"

    cn.durum = "ONAYLANDI"
    cn.kullanilan_tutar = tutar if is_direct_deduct else Decimal("0.00")
    cn.kalan_tutar = Decimal("0.00") if is_direct_deduct else tutar
    cn.onaylayan_id = approver.id if approver is not None else None
    cn.onay_tarihi = now_ts

    ch_id = _post_reklamasyon_cari_alacak(
        session,
        cn,
        user_id=approver.id if approver is not None else None,
    )

    log_audit(
        session,
        modul="REKLAMASYON",
        islem_turu="ONAY",
        belge_kodu=cn.reklamasyon_no,
        gerekce=(
            f"Reklamasyon / indirim onaylandı ({tutar} {cn.para_birimi}) — "
            f"Onaylayan: {approver.ad_soyad if approver else '-'}"
        ),
        onceki={"durum": "ONAY_BEKLIYOR"},
        sonraki={
            "durum": "ONAYLANDI",
            "tutar": tutar,
            "para_birimi": cn.para_birimi,
            "cari_hareket_id": ch_id,
            "onaylayan_id": cn.onaylayan_id,
            "onaylayan_kullanici": approver.kullanici_adi if approver else None,
            "onay_tarihi": now_ts.isoformat(timespec="seconds"),
        },
        firma_id=cn.firma_id,
    )

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Reklamasyon onayı kaydedilemedi."]
    return True, []


def cancel_reklamasyon(
    session: Session,
    cn: Reklamasyonlar,
    *,
    gerekce: str,
) -> tuple[bool, list[str]]:
    """Kullanılmamış reklamasyon kaydını iptal eder ve cari ALACAK hareketini geri alır."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]
    locked_cn = lock_for_update(session, Reklamasyonlar, cn.id)
    if locked_cn is None:
        return False, ["Reklamasyon kaydı bulunamadı."]
    cn = locked_cn
    if cn.durum == "IPTAL":
        return False, ["Bu reklamasyon zaten İPTAL durumundadır."]

    try:
        assert_kdv_donemi_acik(session, cn.firma_id, cn.tarih)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    active_mahsup = session.scalar(
        select(ReklamasyonMahsuplari.id)
        .where(ReklamasyonMahsuplari.reklamasyon_id == cn.id)
        .limit(1)
    )
    if active_mahsup is not None:
        return False, [
            "Bu reklamasyon kredisi aktif bir proforma veya faturada mahsup edildiği için iptal edilemez. "
            "Önce hedef belgedeki mahsubu kaldırınız veya belgeyi iptal ediniz."
        ]

    prev_durum = cn.durum
    if cn.cari_hareket_id is not None:
        cancel_cari_hareket(session, cn.cari_hareket_id)

    cn.durum = "IPTAL"
    cn.kalan_tutar = Decimal("0.00")
    note = f"İPTAL GEREKÇESİ: {tr_upper(clean_reason)}"
    cn.aciklama = f"{cn.aciklama} | {note}" if cn.aciklama else note

    log_audit(
        session,
        modul="REKLAMASYON",
        islem_turu="IPTAL",
        belge_kodu=cn.reklamasyon_no,
        gerekce=clean_reason,
        onceki={"durum": prev_durum, "cari_hareket_id": cn.cari_hareket_id},
        sonraki={"durum": "IPTAL"},
        firma_id=cn.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Reklamasyon iptal edilemedi."]
    return True, []


# ============================================================================
# 2. SATIŞTAN İADE (IADE_GIRIS + CARİ ALACAK + ATOMİK İPTAL)
# ============================================================================


def list_satis_iadeleri(
    session: Session,
    *,
    firma_id: int | None = None,
    q: str = "",
) -> list[SatisIadeleri]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = (
        select(SatisIadeleri)
        .join(Cariler, SatisIadeleri.cari_id == Cariler.id)
        .options(
            joinedload(SatisIadeleri.cari),
            joinedload(SatisIadeleri.depo),
        )
    )
    if resolved_firma is not None:
        stmt = stmt.where(SatisIadeleri.firma_id == resolved_firma)
    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                SatisIadeleri.iade_no.ilike(like_raw),
                SatisIadeleri.kaynak_fatura_no.ilike(like_raw),
                SatisIadeleri.lot_no.ilike(like_raw),
                Cariler.unvan.ilike(like_up),
            )
        )
    stmt = stmt.order_by(desc(SatisIadeleri.iade_tarihi), desc(SatisIadeleri.id))
    return list(session.scalars(stmt).unique().all())


def create_satis_iadesi(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[SatisIadeleri | None, list[str]]:
    """Satıştan İade oluşturur: Cariye ALACAK + Depo/Lota `IADE_GIRIS` stok artışı tek transaction'da."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    raw_cari_id = str(form.get("cari_id") or "").strip()
    cari = session.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        cari = None
        errors.append("Geçerli bir müşteri carisi seçiniz.")

    raw_depo_id = str(form.get("depo_id") or "").strip()
    depo = session.get(Depolar, int(raw_depo_id)) if raw_depo_id.isdigit() else None
    if depo is None or (depo.firma_id is not None and depo.firma_id != resolved_firma):
        errors.append("Geçerli bir iade giriş deposu seçiniz.")

    iade_tarihi = date.today()
    tarih_gecerli = True
    raw_tarih = str(form.get("iade_tarihi") or "").strip()
    if raw_tarih:
        try:
            iade_tarihi = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz iade tarihi.")
            tarih_gecerli = False

    if tarih_gecerli:
        try:
            assert_kdv_donemi_acik(session, resolved_firma, iade_tarihi)
        except KdvDonemKilitliError as exc:
            errors.append(str(exc))

    para_birimi = code_upper(form.get("para_birimi") or "USD")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz.")

    try:
        miktar = parse_decimal(form.get("miktar"), decimals=3, allow_negative=False)
        if miktar <= Decimal("0.000"):
            errors.append("İade miktarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Miktar: {exc}")
        miktar = Decimal("0.000")

    try:
        birim_fiyat = parse_decimal(form.get("birim_fiyat") or "0", decimals=4, allow_negative=False)
    except ValueError as exc:
        errors.append(f"Birim Fiyat: {exc}")
        birim_fiyat = Decimal("0.0000")

    raw_tutar = str(form.get("tutar") or "").strip()
    if raw_tutar:
        try:
            tutar = parse_decimal(raw_tutar, decimals=2, allow_negative=False)
        except ValueError as exc:
            errors.append(f"Tutar: {exc}")
            tutar = Decimal("0.00")
        else:
            if miktar > Decimal("0.000") and birim_fiyat > Decimal("0.0000"):
                beklenen_tutar = (miktar * birim_fiyat).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                if abs(tutar - beklenen_tutar) > Decimal("0.01"):
                    errors.append(
                        f"Girilen tutar ({tutar}) ile miktar × birim fiyat ({beklenen_tutar}) tutarsızdır."
                    )
    else:
        tutar = (miktar * birim_fiyat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    if tutar <= Decimal("0.00"):
        errors.append("İade tutarı sıfırdan büyük olmalıdır.")

    raw_adet = str(form.get("adet") or "0").strip()
    adet = int(raw_adet) if raw_adet.isdigit() else 0

    if errors or cari is None or depo is None:
        return None, errors

    raw_ftr_id = str(form.get("kaynak_fatura_id") or "").strip()
    kaynak_fatura_id = int(raw_ftr_id) if raw_ftr_id.isdigit() else None
    kaynak_fatura_no = (str(form.get("kaynak_fatura_no") or "").strip().upper()[:60]) or None
    if kaynak_fatura_id is not None:
        ftr_snap = get_sales_invoice_snapshot(session, kaynak_fatura_id, for_update=True)
        if ftr_snap is None or ftr_snap.get("firma_id") != resolved_firma:
            session.rollback()
            return None, ["Seçilen kaynak satış faturası bulunamadı veya aktif firmaya ait değil."]
        if ftr_snap.get("cari_id") != cari.id:
            session.rollback()
            return None, ["Kaynak satış faturası seçilen cari hesaba ait değil."]
        if ftr_snap.get("durum") != "ONAYLANDI":
            session.rollback()
            return None, [
                "Yalnızca ONAYLANDI durumundaki satış faturaları için iade kaydı oluşturulabilir."
            ]
        if not kaynak_fatura_no and ftr_snap.get("fatura_no"):
            kaynak_fatura_no = str(ftr_snap["fatura_no"])[:60]

    raw_svk_id = str(form.get("kaynak_sevkiyat_id") or "").strip()
    kaynak_sevkiyat_id = int(raw_svk_id) if raw_svk_id.isdigit() else None
    kaynak_sevkiyat_no = (str(form.get("kaynak_sevkiyat_no") or "").strip().upper()[:60]) or None
    if kaynak_sevkiyat_id is not None:
        svk_snap = get_shipment_detail_for_invoice(
            session, kaynak_sevkiyat_id, for_update=True
        )
        if svk_snap is None or svk_snap.get("firma_id") != resolved_firma:
            session.rollback()
            return None, ["Seçilen kaynak sevkiyat bulunamadı veya aktif firmaya ait değil."]
        if svk_snap.get("cari_id") != cari.id:
            session.rollback()
            return None, ["Kaynak sevkiyat seçilen cari hesaba ait değil."]
        if not kaynak_sevkiyat_no and svk_snap.get("sevkiyat_no"):
            kaynak_sevkiyat_no = str(svk_snap["sevkiyat_no"])[:60]

    if kaynak_fatura_id is not None or kaynak_sevkiyat_id is not None:
        ftr_qty, svk_qty = get_source_document_qty_for_return(
            session,
            firma_id=resolved_firma,
            kaynak_fatura_id=kaynak_fatura_id,
            kaynak_sevkiyat_id=kaynak_sevkiyat_id,
        )
        if kaynak_fatura_id is not None and ftr_qty is not None:
            onceki_iade = session.scalar(
                select(func.coalesce(func.sum(SatisIadeleri.miktar), Decimal("0.000"))).where(
                    SatisIadeleri.firma_id == resolved_firma,
                    SatisIadeleri.kaynak_fatura_id == kaynak_fatura_id,
                    SatisIadeleri.durum != "IPTAL",
                )
            )
            kalan_ftr = max(
                Decimal("0.000"),
                (ftr_qty - Decimal(onceki_iade or Decimal("0.000"))).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                ),
            )
            if miktar > kalan_ftr:
                session.rollback()
                return None, [
                    f"İade miktarı ({miktar}) kaynak faturadaki kalan iade edilebilir miktarı ({kalan_ftr}) aşamaz."
                ]
        if kaynak_sevkiyat_id is not None and svk_qty is not None:
            onceki_svk_iade = session.scalar(
                select(func.coalesce(func.sum(SatisIadeleri.miktar), Decimal("0.000"))).where(
                    SatisIadeleri.firma_id == resolved_firma,
                    SatisIadeleri.kaynak_sevkiyat_id == kaynak_sevkiyat_id,
                    SatisIadeleri.durum != "IPTAL",
                )
            )
            kalan_svk = max(
                Decimal("0.000"),
                (svk_qty - Decimal(onceki_svk_iade or Decimal("0.000"))).quantize(
                    QTY_QUANT, rounding=ROUND_HALF_UP
                ),
            )
            if miktar > kalan_svk:
                session.rollback()
                return None, [
                    f"İade miktarı ({miktar}) kaynak sevkiyattaki kalan iade edilebilir miktarı ({kalan_svk}) aşamaz."
                ]

    raw_lot_id = str(form.get("stok_lot_id") or "").strip()
    stok_lot_id = int(raw_lot_id) if raw_lot_id.isdigit() else None
    lot_no_input = (str(form.get("lot_no") or "").strip().upper()[:60]) or None
    birim = code_upper(form.get("birim") or "M2")[:16]
    urun_aciklama = tr_upper_opt(form.get("urun_aciklama"))

    kur = Decimal("1.0000")
    if para_birimi != "TRY":
        try:
            kur, _ = get_tcmb_rate_for_date(session, iade_tarihi, para_birimi)
        except KurBulunamadiError as exc:
            session.rollback()
            return None, [str(exc)]

    iade_no = _generate_yearly_code(
        session, SatisIadeleri, "iade_no", "IADE", iade_tarihi, firma_id=resolved_firma
    )

    try:
        resolved_lot_id, resolved_lot_no, stok_hrk_id = record_sales_return_stock_entry(
            session,
            firma_id=resolved_firma,
            depo_id=depo.id,
            tarih=iade_tarihi,
            belge_no=iade_no,
            miktar=miktar,
            birim=birim,
            birim_fiyat=birim_fiyat,
            para_birimi=para_birimi,
            aciklama=f"SATIŞTAN İADE GİRİŞİ ({iade_no}) — {cari.unvan}",
            stok_lot_id=stok_lot_id,
            lot_no=lot_no_input,
            adet=adet,
            urun_aciklama=urun_aciklama,
            kaynak_fatura_id=kaynak_fatura_id,
            kaynak_sevkiyat_id=kaynak_sevkiyat_id,
        )

        ch = create_cari_hareket(
            session,
            firma_id=resolved_firma,
            cari_id=cari.id,
            tarih=iade_tarihi,
            hareket_tipi="IADE_SATIS",
            islem_alt_tipi="IADE_SATIS",
            yon="ALACAK",
            belge_no=iade_no,
            aciklama=f"{iade_no} - Satıştan İade ({resolved_lot_no}, {miktar} {birim})",
            para_birimi=para_birimi,
            borc=Decimal("0.00"),
            alacak=tutar,
            kur_degeri=kur,
            bagli_fatura_id=kaynak_fatura_id,
            kaynak_modul="satis_iade",
            kur_farkina_tabi=False,
            olusturan_id=user_id,
        )

        iade = SatisIadeleri(
            firma_id=resolved_firma,
            iade_no=iade_no,
            cari_id=cari.id,
            kaynak_fatura_id=kaynak_fatura_id,
            kaynak_fatura_no=kaynak_fatura_no,
            kaynak_sevkiyat_id=kaynak_sevkiyat_id,
            kaynak_sevkiyat_no=kaynak_sevkiyat_no,
            iade_tarihi=iade_tarihi,
            depo_id=depo.id,
            stok_lot_id=resolved_lot_id,
            lot_no=resolved_lot_no,
            urun_aciklama=urun_aciklama,
            miktar=miktar,
            birim=birim,
            adet=adet,
            birim_fiyat=birim_fiyat,
            para_birimi=para_birimi,
            kur=kur,
            tutar=tutar,
            stok_hareket_id=stok_hrk_id,
            cari_hareket_id=ch.id,
            durum="ONAYLANDI",
            aciklama=tr_upper_opt(form.get("aciklama")),
            olusturan_id=user_id,
        )
        session.add(iade)
        session.flush()
        ch.kaynak_id = iade.id

        log_audit(
            session,
            modul="REKLAMASYON",
            islem_turu="IADE",
            belge_kodu=iade.iade_no,
            gerekce=f"Satıştan iade onaylandı ({cari.unvan}): {miktar} {birim} / {tutar} {para_birimi}",
            sonraki={
                "iade_no": iade.iade_no,
                "stok_lot_id": resolved_lot_id,
                "stok_hareket_id": stok_hrk_id,
                "cari_hareket_id": ch.id,
                "tutar": tutar,
            },
            firma_id=resolved_firma,
        )
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Satıştan iade kaydedilemedi."]
    return iade, []


def cancel_satis_iadesi(
    session: Session,
    iade: SatisIadeleri,
    *,
    gerekce: str,
) -> tuple[bool, list[str]]:
    """Satıştan iadeyi iptal eder: hem cari ALACAK hareketini hem `IADE_GIRIS` stok artışını atomik geri alır."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İptal gerekçesi en az 5 karakter olmalıdır."]
    locked_iade = lock_for_update(session, SatisIadeleri, iade.id)
    if locked_iade is None:
        return False, ["Satıştan iade kaydı bulunamadı."]
    iade = locked_iade
    if iade.durum == "IPTAL":
        return False, ["Bu iade kaydı zaten İPTAL durumundadır."]

    try:
        assert_kdv_donemi_acik(session, iade.firma_id, iade.iade_tarihi)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    try:
        iptal_stok_hrk_id = reverse_sales_return_stock_entry(
            session,
            firma_id=iade.firma_id,
            stok_lot_id=iade.stok_lot_id,
            depo_id=iade.depo_id,
            tarih=date.today(),
            belge_no=iade.iade_no,
            miktar=Decimal(iade.miktar or Decimal("0.000")),
            birim_fiyat=Decimal(iade.birim_fiyat or Decimal("0.00")),
            aciklama=f"SATIŞTAN İADE İPTALİ ({iade.iade_no}): {tr_upper(clean_reason)}",
            adet=iade.adet,
        )
        if iade.cari_hareket_id is not None:
            cancel_cari_hareket(session, iade.cari_hareket_id)

        iade.iptal_stok_hareket_id = iptal_stok_hrk_id
        iade.durum = "IPTAL"
        note = f"İPTAL GEREKÇESİ: {tr_upper(clean_reason)}"
        iade.aciklama = f"{iade.aciklama} | {note}" if iade.aciklama else note

        log_audit(
            session,
            modul="REKLAMASYON",
            islem_turu="IPTAL",
            belge_kodu=iade.iade_no,
            gerekce=clean_reason,
            onceki={
                "durum": "ONAYLANDI",
                "cari_hareket_id": iade.cari_hareket_id,
                "stok_hareket_id": iade.stok_hareket_id,
            },
            sonraki={
                "durum": "IPTAL",
                "iptal_stok_hareket_id": iptal_stok_hrk_id,
            },
            firma_id=iade.firma_id,
        )
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Satıştan iade iptal edilemedi."]
    return True, []


# ============================================================================
# 3. KONSİNYE TAKİBİ & MUTABAKAT
# ============================================================================


def list_konsinye_kayitlari(
    session: Session,
    *,
    firma_id: int | None = None,
    q: str = "",
) -> list[KonsinyeKayitlari]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = (
        select(KonsinyeKayitlari)
        .join(Cariler, KonsinyeKayitlari.cari_id == Cariler.id)
        .options(
            joinedload(KonsinyeKayitlari.cari),
            joinedload(KonsinyeKayitlari.satislar).joinedload(KonsinyeSatislari.reklamasyon),
        )
    )
    if resolved_firma is not None:
        stmt = stmt.where(KonsinyeKayitlari.firma_id == resolved_firma)
    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                KonsinyeKayitlari.konsinye_no.ilike(like_raw),
                KonsinyeKayitlari.lot_no.ilike(like_raw),
                KonsinyeKayitlari.kaynak_fatura_no.ilike(like_raw),
                Cariler.unvan.ilike(like_up),
            )
        )
    stmt = stmt.order_by(desc(KonsinyeKayitlari.tarih), desc(KonsinyeKayitlari.id))
    return list(session.scalars(stmt).unique().all())


def create_konsinye(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[KonsinyeKayitlari | None, list[str]]:
    """Malı konsinye pozisyonuna alır (kaynak faturanın açık nakit akışı projeksiyonundan otomatik düşülür)."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    raw_cari_id = str(form.get("cari_id") or "").strip()
    cari = session.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        cari = None
        errors.append("Geçerli bir cari seçiniz.")

    tarih = date.today()
    raw_tarih = str(form.get("tarih") or "").strip()
    if raw_tarih:
        try:
            tarih = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçersiz konsinye tarihi.")

    para_birimi = code_upper(form.get("para_birimi") or "USD")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz.")

    try:
        miktar = parse_decimal(form.get("miktar"), decimals=3, allow_negative=False)
        if miktar <= Decimal("0.000"):
            errors.append("Konsinye miktarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Miktar: {exc}")
        miktar = Decimal("0.000")

    try:
        birim_fiyat = parse_decimal(form.get("birim_fiyat"), decimals=4, allow_negative=False)
        if birim_fiyat <= Decimal("0.0000"):
            errors.append("Birim fiyat sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Birim Fiyat: {exc}")
        birim_fiyat = Decimal("0.0000")

    if errors or cari is None:
        return None, errors

    raw_ftr_id = str(form.get("kaynak_fatura_id") or "").strip()
    if raw_ftr_id and not raw_ftr_id.isdigit():
        return None, ["Geçersiz kaynak satış faturası ID değeri."]
    kaynak_fatura_id = int(raw_ftr_id) if raw_ftr_id else None
    kaynak_fatura_no = (str(form.get("kaynak_fatura_no") or "").strip().upper()[:60]) or None
    detected_odeme_durumu = "ODENMEDI"
    if kaynak_fatura_id is not None:
        ftr_snap = get_sales_invoice_snapshot(session, kaynak_fatura_id, for_update=True)
        if ftr_snap is None or ftr_snap.get("firma_id") != resolved_firma:
            session.rollback()
            return None, ["Seçilen kaynak satış faturası bulunamadı veya aktif firmaya ait değil."]
        if ftr_snap.get("cari_id") != cari.id:
            session.rollback()
            return None, ["Kaynak satış faturası seçilen cari hesaba ait değil."]
        if ftr_snap.get("durum") != "ONAYLANDI":
            session.rollback()
            return None, [
                "Yalnızca ONAYLANDI durumundaki satış faturaları için konsinye kaydı oluşturulabilir."
            ]
        if not kaynak_fatura_no and ftr_snap.get("fatura_no"):
            kaynak_fatura_no = str(ftr_snap["fatura_no"])[:60]
        for f in list_company_sales_invoices_brief(session, resolved_firma):
            if int(f["id"]) == kaynak_fatura_id:
                detected_odeme_durumu = str(f.get("odeme_durumu") or "ODENMEDI")
                break

    raw_odeme = code_upper(form.get("kaynak_odeme_durumu") or "")
    kaynak_odeme_durumu = (
        raw_odeme if raw_odeme in KONSINYE_ODEME_DURUM_KODLARI else detected_odeme_durumu
    )

    raw_svk_id = str(form.get("kaynak_sevkiyat_id") or "").strip()
    if raw_svk_id and not raw_svk_id.isdigit():
        return None, ["Geçersiz kaynak sevkiyat ID değeri."]
    kaynak_sevkiyat_id = int(raw_svk_id) if raw_svk_id else None
    kaynak_sevkiyat_no = (str(form.get("kaynak_sevkiyat_no") or "").strip().upper()[:60]) or None
    if kaynak_sevkiyat_id is not None:
        svk_snap = get_shipment_detail_for_invoice(
            session, kaynak_sevkiyat_id, for_update=True
        )
        if svk_snap is None or svk_snap.get("firma_id") != resolved_firma:
            return None, ["Seçilen kaynak sevkiyat bulunamadı veya aktif firmaya ait değil."]
        if svk_snap.get("cari_id") is not None and svk_snap.get("cari_id") != cari.id:
            return None, ["Seçilen kaynak sevkiyat bu cari hesaba ait değil."]
        if not kaynak_sevkiyat_no and svk_snap.get("sevkiyat_no"):
            kaynak_sevkiyat_no = str(svk_snap["sevkiyat_no"])[:60]

    toplam_tutar = (miktar * birim_fiyat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    konsinye_no = _generate_yearly_code(
        session, KonsinyeKayitlari, "konsinye_no", "KNS", tarih, firma_id=resolved_firma
    )

    kns = KonsinyeKayitlari(
        firma_id=resolved_firma,
        konsinye_no=konsinye_no,
        cari_id=cari.id,
        kaynak_fatura_id=kaynak_fatura_id,
        kaynak_fatura_no=kaynak_fatura_no,
        kaynak_odeme_durumu=kaynak_odeme_durumu,
        kaynak_sevkiyat_id=kaynak_sevkiyat_id,
        kaynak_sevkiyat_no=kaynak_sevkiyat_no,
        tarih=tarih,
        lot_no=(str(form.get("lot_no") or "").strip().upper()[:80]) or None,
        aciklama=tr_upper_opt(form.get("aciklama")),
        birim=code_upper(form.get("birim") or "M2")[:16],
        miktar=miktar,
        kalan_miktar=miktar,
        birim_fiyat=birim_fiyat,
        para_birimi=para_birimi,
        toplam_tutar=toplam_tutar,
        kalan_tutar=toplam_tutar,
        satilan_tutar=Decimal("0.00"),
        durum="ACIK",
        olusturan_id=user_id,
    )
    session.add(kns)
    session.flush()

    log_audit(
        session,
        modul="REKLAMASYON",
        islem_turu="KONSINYE",
        belge_kodu=kns.konsinye_no,
        gerekce=f"Konsinye kaydı açıldı ({cari.unvan}): {miktar} {kns.birim} = {toplam_tutar} {para_birimi}",
        sonraki={
            "konsinye_no": kns.konsinye_no,
            "kaynak_fatura_id": kaynak_fatura_id,
            "toplam_tutar": toplam_tutar,
        },
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Konsinye kaydı oluşturulamadı."]
    return kns, []


def settle_konsinye_sale(
    session: Session,
    kns: KonsinyeKayitlari,
    form: dict[str, Any],
    *,
    user_id: int | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Konsinye Satış / Mutabakat Gir: satılan miktar & gerçekleşen fiyatla kesin alacağa dönüştürür."""
    locked_kns = lock_for_update(session, KonsinyeKayitlari, kns.id)
    if locked_kns is None:
        return None, ["Konsinye kaydı bulunamadı."]
    kns = locked_kns
    if kns.durum == "KAPALI" or _q3(kns.kalan_miktar) <= Decimal("0.000"):
        return None, ["Bu konsinye kaydı zaten tamamen kapatılmış."]

    errors: list[str] = []
    try:
        satilan_miktar = parse_decimal(form.get("satilan_miktar"), decimals=3, allow_negative=False)
        if satilan_miktar <= Decimal("0.000"):
            errors.append("Satılan miktar sıfırdan büyük olmalıdır.")
        elif satilan_miktar > _q3(kns.kalan_miktar):
            errors.append(
                f"Satılan miktar ({satilan_miktar}) kalan konsinye miktarını ({kns.kalan_miktar}) aşamaz."
            )
    except ValueError as exc:
        errors.append(f"Satılan Miktar: {exc}")
        satilan_miktar = Decimal("0.000")

    try:
        gerceklesen_fiyat = parse_decimal(
            form.get("gerceklesen_birim_fiyat"), decimals=4, allow_negative=False
        )
        if gerceklesen_fiyat <= Decimal("0.0000"):
            errors.append("Gerçekleşen birim fiyat sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Gerçekleşen Birim Fiyat: {exc}")
        gerceklesen_fiyat = Decimal("0.0000")

    mutabakat_tarihi = date.today()
    tarih_gecerli = True
    raw_t = str(form.get("tarih") or "").strip()
    if raw_t:
        try:
            mutabakat_tarihi = date.fromisoformat(raw_t)
        except ValueError:
            errors.append("Geçersiz mutabakat tarihi.")
            tarih_gecerli = False

    if tarih_gecerli:
        try:
            assert_kdv_donemi_acik(session, kns.firma_id, mutabakat_tarihi)
        except KdvDonemKilitliError as exc:
            errors.append(str(exc))

    if errors:
        session.rollback()
        return None, errors

    kur = Decimal("1.0000")
    if kns.para_birimi != "TRY":
        try:
            kur, _ = get_tcmb_rate_for_date(session, mutabakat_tarihi, kns.para_birimi)
        except KurBulunamadiError as exc:
            session.rollback()
            return None, [str(exc)]

    # Kaynak fatura bağlıysa mutabakat öncesi firma, cari ve durum doğrulaması yap
    if kns.kaynak_fatura_id is not None:
        ftr_snap = get_sales_invoice_snapshot(session, kns.kaynak_fatura_id, for_update=True)
        if ftr_snap is None or ftr_snap.get("firma_id") != kns.firma_id:
            session.rollback()
            return None, ["Bağlı kaynak satış faturası bulunamadı veya aktif firmaya ait değil."]
        if ftr_snap.get("cari_id") != kns.cari_id:
            session.rollback()
            return None, ["Bağlı kaynak satış faturası bu konsinyenin carisine ait değil."]
        if ftr_snap.get("durum") != "ONAYLANDI":
            session.rollback()
            return None, [
                "Yalnızca ONAYLANDI durumundaki satış faturalarına bağlı konsinyeler için mutabakat yapılabilir."
            ]

    orijinal_satilan_tutar = (satilan_miktar * Decimal(kns.birim_fiyat)).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    gerceklesen_tutar = (satilan_miktar * gerceklesen_fiyat).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    fiyat_farki = (orijinal_satilan_tutar - gerceklesen_tutar).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    fark_reklamasyon_olustur = is_checked(form.get("fark_reklamasyon_olustur"))

    yeni_kalan_miktar = max(
        Decimal("0.000"),
        (_q3(kns.kalan_miktar) - satilan_miktar).quantize(QTY_QUANT, rounding=ROUND_HALF_UP),
    )
    yeni_kalan_tutar = (yeni_kalan_miktar * Decimal(kns.birim_fiyat)).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    kns.kalan_miktar = yeni_kalan_miktar
    kns.kalan_tutar = yeni_kalan_tutar
    kns.satilan_tutar = _q2(_q2(kns.satilan_tutar) + gerceklesen_tutar)
    kns.durum = "KAPALI" if yeni_kalan_miktar <= Decimal("0.000") else "KISMI_SATILDI"

    created_ch_id: int | None = None
    # Kaynak fatura yoksa satılan tutarı kesin cari borç (alacak) olarak işle
    if kns.kaynak_fatura_id is None:
        ch = create_cari_hareket(
            session,
            firma_id=kns.firma_id,
            cari_id=kns.cari_id,
            tarih=mutabakat_tarihi,
            hareket_tipi="KONSINYE_SATIS",
            islem_alt_tipi="KONSINYE_SATIS",
            yon="BORC",
            belge_no=kns.konsinye_no,
            aciklama=f"{kns.konsinye_no} - Konsinye Satış Mutabakatı ({satilan_miktar} {kns.birim} x {gerceklesen_fiyat})",
            para_birimi=kns.para_birimi,
            borc=gerceklesen_tutar,
            alacak=Decimal("0.00"),
            kur_degeri=kur,
            kaynak_modul="konsinye",
            kaynak_id=kns.id,
            olusturan_id=user_id,
        )
        created_ch_id = ch.id

    created_cn_no: str | None = None
    created_cn_id: int | None = None
    if fiyat_farki > Decimal("0.00") and fark_reklamasyon_olustur:
        cn_no = _generate_yearly_code(
            session, Reklamasyonlar, "reklamasyon_no", "CN", mutabakat_tarihi, firma_id=kns.firma_id
        )
        # Kaynak fatura ödeme durumuna göre kesin yönlendirme:
        # kaynak_fatura_id varsa ve ODENMEDI -> FATURADAN_DUS (orijinal fatura genel_toplam değişmez, açık borçtan düşer; yeni proformada görünmez)
        # kaynak_fatura_id yoksa veya ODENDI -> SONRAKI_SIPARISE_KREDI (sonraki proforma/faturada indirim kredisi olarak görünür)
        is_inv_deduct = (
            kns.kaynak_fatura_id is not None
            and (kns.kaynak_odeme_durumu or "ODENMEDI").upper() != "ODENDI"
        )
        cn = Reklamasyonlar(
            firma_id=kns.firma_id,
            cari_id=kns.cari_id,
            reklamasyon_no=cn_no,
            kaynak_fatura_id=kns.kaynak_fatura_id,
            kaynak_fatura_no=kns.kaynak_fatura_no,
            tarih=mutabakat_tarihi,
            para_birimi=kns.para_birimi,
            kur=kur,
            tutar=fiyat_farki,
            kullanilan_tutar=fiyat_farki if is_inv_deduct else Decimal("0.00"),
            kalan_tutar=Decimal("0.00") if is_inv_deduct else fiyat_farki,
            gerekce="DIGER",
            aciklama=f"{kns.konsinye_no} KONSİNYE MUTABAKAT FİYAT FARKI ({satilan_miktar} {kns.birim})",
            uygulama_tipi="FATURADAN_DUS" if is_inv_deduct else "SONRAKI_SIPARISE_KREDI",
            durum="ONAYLANDI",
            onaylayan_id=user_id,
            onay_tarihi=datetime.now(),
            olusturan_id=user_id,
        )
        session.add(cn)
        session.flush()
        ch_cn = create_cari_hareket(
            session,
            firma_id=kns.firma_id,
            cari_id=kns.cari_id,
            tarih=mutabakat_tarihi,
            hareket_tipi="REKLAMASYON_KREDI",
            islem_alt_tipi="REKLAMASYON_KREDI",
            yon="ALACAK",
            belge_no=cn_no,
            aciklama=f"{cn_no} - Konsinye Fiyat Farkı Alacak Dekontu ({kns.konsinye_no})",
            para_birimi=kns.para_birimi,
            borc=Decimal("0.00"),
            alacak=fiyat_farki,
            kur_degeri=kur,
            bagli_fatura_id=kns.kaynak_fatura_id if is_inv_deduct else None,
            kaynak_modul="reklamasyon",
            kaynak_id=cn.id,
            kur_farkina_tabi=False,
            olusturan_id=user_id,
        )
        cn.cari_hareket_id = ch_cn.id
        created_cn_no = cn_no
        created_cn_id = cn.id

    satis_row = KonsinyeSatislari(
        firma_id=kns.firma_id,
        konsinye_id=kns.id,
        tarih=mutabakat_tarihi,
        satilan_miktar=satilan_miktar.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
        birim_fiyat=gerceklesen_fiyat.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        satis_tutari=gerceklesen_tutar,
        hedef_birim_fiyat=Decimal(kns.birim_fiyat).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        fiyat_farki_tutari=fiyat_farki,
        reklamasyon_id=created_cn_id,
        cari_hareket_id=created_ch_id,
        aciklama=tr_upper_opt(form.get("aciklama")),
        olusturan_kullanici_id=user_id,
        olusturma_zamani=datetime.now(),
    )
    session.add(satis_row)
    session.flush()

    log_audit(
        session,
        modul="REKLAMASYON",
        islem_turu="KONSINYE",
        belge_kodu=kns.konsinye_no,
        gerekce=f"Konsinye satış mutabakatı: {satilan_miktar} {kns.birim} @ {gerceklesen_fiyat} = {gerceklesen_tutar} {kns.para_birimi}",
        sonraki={
            "satis_id": satis_row.id,
            "satilan_miktar": satilan_miktar,
            "gerceklesen_tutar": gerceklesen_tutar,
            "fiyat_farki": fiyat_farki,
            "yeni_durum": kns.durum,
            "created_cn_no": created_cn_no,
            "created_ch_id": created_ch_id,
        },
        firma_id=kns.firma_id,
    )

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Konsinye mutabakatı kaydedilemedi."]
    return {
        "satis_id": satis_row.id,
        "gerceklesen_tutar": gerceklesen_tutar,
        "fiyat_farki": fiyat_farki,
        "created_cn_no": created_cn_no,
    }, []


def delete_konsinye_satisi(
    session: Session,
    kns: KonsinyeKayitlari,
    satis_id: int,
    *,
    gerekce: str = "",
) -> tuple[bool, list[str]]:
    """Parçalı konsinye satış kaydını güvenli şekilde siler ve üst konsinye kalan miktar/durumunu geri yükler."""
    locked_kns = lock_for_update(session, KonsinyeKayitlari, kns.id)
    if locked_kns is None:
        return False, ["Konsinye kaydı bulunamadı."]
    kns = locked_kns
    satis = lock_for_update(session, KonsinyeSatislari, satis_id)
    if satis is None or satis.konsinye_id != kns.id:
        return False, ["Silinecek konsinye satış kaydı bulunamadı."]

    try:
        assert_kdv_donemi_acik(session, kns.firma_id, satis.tarih)
        if satis.reklamasyon_id is not None:
            cn_check = session.get(Reklamasyonlar, satis.reklamasyon_id)
            if cn_check is not None:
                assert_kdv_donemi_acik(session, cn_check.firma_id, cn_check.tarih)
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    # Bağlı reklamasyon varsa ve başka bir belgede mahsup edildiyse silmeyi engelle
    if satis.reklamasyon_id is not None:
        linked_mahsup = session.scalar(
            select(ReklamasyonMahsuplari.id)
            .where(ReklamasyonMahsuplari.reklamasyon_id == satis.reklamasyon_id)
            .limit(1)
        )
        if linked_mahsup is not None:
            return False, [
                "Bu satışa bağlı fiyat farkı reklamasyonu başka bir belgede mahsup edildiği için silinemez."
            ]
        cn = lock_for_update(session, Reklamasyonlar, satis.reklamasyon_id)
        if cn is not None and cn.durum != "IPTAL":
            if cn.cari_hareket_id is not None:
                cancel_cari_hareket(session, cn.cari_hareket_id)
            cn.durum = "IPTAL"
            cn.kalan_tutar = Decimal("0.00")

    if satis.cari_hareket_id is not None:
        cancel_cari_hareket(session, satis.cari_hareket_id)

    deleted_miktar = _q3(satis.satilan_miktar)
    deleted_tutar = _q2(satis.satis_tutari)
    prev_durum = kns.durum
    prev_kalan = _q3(kns.kalan_miktar)

    session.delete(satis)
    session.flush()

    # Üst konsinye bakiyelerini kalan satışlardan yeniden hesapla
    remaining_sales = list(
        session.scalars(
            select(KonsinyeSatislari).where(KonsinyeSatislari.konsinye_id == kns.id)
        ).all()
    )
    if remaining_sales:
        tot_sold_qty = sum(
            (Decimal(s.satilan_miktar or Decimal("0")) for s in remaining_sales),
            Decimal("0.000"),
        ).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)
        tot_sold_amt = sum(
            (Decimal(s.satis_tutari or Decimal("0.00")) for s in remaining_sales),
            Decimal("0.00"),
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    else:
        tot_sold_qty = Decimal("0.000")
        tot_sold_amt = Decimal("0.00")

    yeni_kalan = max(
        Decimal("0.000"),
        min(_q3(kns.miktar), (_q3(kns.miktar) - tot_sold_qty).quantize(QTY_QUANT, rounding=ROUND_HALF_UP)),
    )
    kns.kalan_miktar = yeni_kalan
    kns.kalan_tutar = (yeni_kalan * Decimal(kns.birim_fiyat)).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    kns.satilan_tutar = tot_sold_amt
    if tot_sold_qty <= Decimal("0.000"):
        kns.durum = "ACIK"
    elif yeni_kalan <= Decimal("0.000"):
        kns.durum = "KAPALI"
    else:
        kns.durum = "KISMI_SATILDI"

    log_audit(
        session,
        modul="REKLAMASYON",
        islem_turu="SILME",
        belge_kodu=kns.konsinye_no,
        gerekce=(
            (gerekce or "").strip()
            or f"Konsinye satış satırı (#{satis_id}) silindi ve {deleted_miktar} {kns.birim} geri eklendi"
        ),
        onceki={
            "durum": prev_durum,
            "kalan_miktar": prev_kalan,
            "silinen_miktar": deleted_miktar,
            "silinen_tutar": deleted_tutar,
        },
        sonraki={
            "durum": kns.durum,
            "kalan_miktar": kns.kalan_miktar,
            "satilan_tutar": kns.satilan_tutar,
        },
        firma_id=kns.firma_id,
    )

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Konsinye satış kaydı silinemedi."]
    return True, []
