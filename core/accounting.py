"""Çekirdek Muhasebe Yardımcıları: Firma + Para Birimi bazlı Cari Bakiye ve Hareket yönetimi."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from core.database import apply_for_update, lock_for_update
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    CariFirmaBakiyeleri,
    CariHareketleri,
    CekSenetHareketleri,
    CekSenetler,
    Firmalar,
    KasaBanka,
    KasaBankaHareketleri,
)
from core.tcmb import get_tcmb_rate_for_date
from core.utils import code_upper


def convert_payment_amount_to_invoice_currency(
    amount: Decimal,
    payment_currency: str,
    invoice_currency: str,
    payment_kur: Decimal | None = None,
    fatura_kur: Decimal | None = None,
    try_amount: Decimal | None = None,
) -> Decimal:
    """Ödeme tutarını kesin Decimal hassasiyetiyle fatura döviz birimine çevirir.

    - ``payment_currency == invoice_currency`` ise doğrudan ``amount`` (2 ondalık) döndürülür.
    - Farklıysa önce TRY ara değerine (``try_amount`` verilmişse doğrudan o değer, aksi halde
      ``amount * payment_kur``), ardından ``invoice_currency`` kuruna bölerek fatura döviz
      karşılığı hesaplanır.
    - Geçerli kur (``> 0``) yoksa sessizce ``0`` veya ``1.0000`` kullanılmaz; ``ValueError`` fırlatılır.
    """
    if isinstance(amount, float) or not isinstance(amount, Decimal):
        raise TypeError("Tutar kesinlikle Decimal tipinde olmalıdır.")
    if try_amount is not None and (
        isinstance(try_amount, float) or not isinstance(try_amount, Decimal)
    ):
        raise TypeError("TRY ara tutarı kesinlikle Decimal tipinde olmalıdır.")
    if payment_kur is not None and (
        isinstance(payment_kur, float) or not isinstance(payment_kur, Decimal)
    ):
        raise TypeError("Ödeme kuru kesinlikle Decimal tipinde olmalıdır.")
    if fatura_kur is not None and (
        isinstance(fatura_kur, float) or not isinstance(fatura_kur, Decimal)
    ):
        raise TypeError("Fatura kuru kesinlikle Decimal tipinde olmalıdır.")

    amt = amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    pay_pb = code_upper(payment_currency)
    inv_pb = code_upper(invoice_currency)

    if amt == Decimal("0.00"):
        return Decimal("0.00")
    if pay_pb == inv_pb:
        return amt

    if try_amount is not None:
        try_val = try_amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        if try_val <= Decimal("0.00"):
            raise ValueError("TRY ara tutarı sıfırdan büyük olmalıdır.")
    elif pay_pb == "TRY":
        try_val = amt
    else:
        p_kur = (
            payment_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            if payment_kur is not None
            else None
        )
        if p_kur is None or p_kur <= Decimal("0.0000"):
            raise ValueError(
                f"{pay_pb} ödemesini {inv_pb} faturasına çevirmek için geçerli kur (> 0) gereklidir."
            )
        try_val = amt * p_kur

    if inv_pb == "TRY":
        return try_val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    f_kur = (
        fatura_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        if fatura_kur is not None
        else None
    )
    if f_kur is None or f_kur <= Decimal("0.0000"):
        raise ValueError(
            f"{inv_pb} faturasına çevrim için geçerli fatura kuru (> 0) gereklidir."
        )
    return (try_val / f_kur).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _convert_row_amount_for_invoice(
    session: Session,
    *,
    amount: Decimal,
    payment_currency: str,
    payment_date: date | None,
    invoice_currency: str | None,
    invoice_kur: Decimal | None,
    invoice_date: date | None,
    payment_kur: Decimal | None = None,
    try_amount: Decimal | None = None,
) -> Decimal:
    """Ödeme satırını (KB veya Cari hareket) fatura döviz birimine çevirir."""
    amt = Decimal(amount or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if amt == Decimal("0.00") or not invoice_currency:
        return amt

    pay_pb = code_upper(payment_currency or invoice_currency)
    inv_pb = code_upper(invoice_currency)
    if pay_pb == inv_pb:
        return amt

    resolved_p_kur: Decimal | None = None
    if try_amount is None and pay_pb != "TRY":
        if payment_kur is not None and Decimal(payment_kur) > Decimal("1.0000"):
            resolved_p_kur = Decimal(payment_kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        elif payment_date is not None:
            resolved_p_kur, _ = get_tcmb_rate_for_date(session, payment_date, pay_pb)

    resolved_f_kur: Decimal | None = None
    if inv_pb != "TRY":
        if invoice_kur is not None and Decimal(invoice_kur) > Decimal("0.0000"):
            resolved_f_kur = Decimal(invoice_kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        elif (invoice_date or payment_date) is not None:
            resolved_f_kur, _ = get_tcmb_rate_for_date(
                session, invoice_date or payment_date or date.today(), inv_pb
            )

    return convert_payment_amount_to_invoice_currency(
        amt,
        pay_pb,
        inv_pb,
        payment_kur=resolved_p_kur,
        fatura_kur=resolved_f_kur,
        try_amount=try_amount,
    )


def calculate_tax_breakdown(
    tutar: Decimal,
    kdv_orani: Decimal,
    *,
    kdv_dahil: bool,
) -> tuple[Decimal, Decimal, Decimal]:
    """Tutar ve KDV oranından (net_tutar, kdv_tutari, brut_tutar) üçlüsünü kesin Decimal olarak hesaplar."""
    if isinstance(tutar, float) or not isinstance(tutar, Decimal):
        raise TypeError("Tutar kesinlikle Decimal tipinde olmalıdır.")
    if isinstance(kdv_orani, float) or not isinstance(kdv_orani, Decimal):
        raise TypeError("KDV oranı kesinlikle Decimal tipinde olmalıdır.")

    tutar_q = tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    oran_q = kdv_orani.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if tutar_q < Decimal("0.00"):
        raise ValueError("Tutar negatif olamaz.")
    if oran_q < Decimal("0.00") or oran_q > Decimal("100.00"):
        raise ValueError("KDV oranı 0 ile 100 arasında olmalıdır.")

    if tutar_q == Decimal("0.00") or oran_q == Decimal("0.00"):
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


def get_or_create_cari_firma_bakiye(
    session: Session,
    *,
    firma_id: int,
    cari_id: int,
    para_birimi: str,
) -> CariFirmaBakiyeleri:
    """Belirtilen firma + cari + para birimi bakiye satırını getirir veya oluşturur."""
    pb = code_upper(para_birimi)
    if pb not in PARA_BIRIMLERI:
        raise ValueError(f"Geçersiz para birimi: {para_birimi}")

    stmt = select(CariFirmaBakiyeleri).where(
        CariFirmaBakiyeleri.firma_id == firma_id,
        CariFirmaBakiyeleri.cari_id == cari_id,
        CariFirmaBakiyeleri.para_birimi == pb,
    )
    rec = session.execute(
        apply_for_update(session, stmt).execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if rec is None:
        rec = CariFirmaBakiyeleri(
            firma_id=firma_id,
            cari_id=cari_id,
            para_birimi=pb,
            borc_toplami=Decimal("0.00"),
            alacak_toplami=Decimal("0.00"),
        )
        session.add(rec)
        session.flush()
    return rec


def apply_cari_firma_bakiye_delta(
    session: Session,
    *,
    firma_id: int,
    cari_id: int,
    para_birimi: str,
    borc: Decimal = Decimal("0.00"),
    alacak: Decimal = Decimal("0.00"),
) -> CariFirmaBakiyeleri:
    """Seçili firma ve para birimi için cari borç/alacak toplamını atomik oturum içinde günceller.

    Not: Commit çağıran iş akışının atomik transaction'ına bırakılır.
    """
    rec = get_or_create_cari_firma_bakiye(
        session,
        firma_id=firma_id,
        cari_id=cari_id,
        para_birimi=para_birimi,
    )
    rec.apply_entry(borc=borc, alacak=alacak)
    session.flush()
    return rec


def reverse_cari_firma_bakiye_delta(
    session: Session,
    *,
    firma_id: int,
    cari_id: int,
    para_birimi: str,
    borc: Decimal = Decimal("0.00"),
    alacak: Decimal = Decimal("0.00"),
) -> CariFirmaBakiyeleri | None:
    """Seçili firma ve para birimi için daha önce işlenmiş borç/alacak tutarını geri alır."""
    pb = code_upper(para_birimi)
    stmt = select(CariFirmaBakiyeleri).where(
        CariFirmaBakiyeleri.firma_id == firma_id,
        CariFirmaBakiyeleri.cari_id == cari_id,
        CariFirmaBakiyeleri.para_birimi == pb,
    )
    rec = session.execute(
        apply_for_update(session, stmt).execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if rec is None:
        return None
    rec.reverse_entry(borc=borc, alacak=alacak)
    session.flush()
    return rec


def create_cari_hareket(
    session: Session,
    *,
    firma_id: int | None,
    cari_id: int,
    tarih: date,
    hareket_tipi: str,
    aciklama: str,
    para_birimi: str,
    borc: Decimal = Decimal("0.00"),
    alacak: Decimal = Decimal("0.00"),
    belge_no: str | None = None,
    kur_degeri: Decimal = Decimal("1.0000"),
    islem_alt_tipi: str | None = None,
    yon: str | None = None,
    sozlesme_kuru_mu: bool = False,
    uygulanan_kur: Decimal | None = None,
    kasa_banka_hesap_id: int | None = None,
    kasa_banka_hareket_id: int | None = None,
    bagli_fatura_id: int | None = None,
    bagli_siparis_id: int | None = None,
    karsi_cari_id: int | None = None,
    vade_tarihi: date | None = None,
    kaynak_modul: str | None = None,
    kaynak_id: int | None = None,
    kur_farkina_tabi: bool = True,
    kur_farki_islendi: bool = False,
    olusturan_id: int | None = None,
) -> CariHareketleri:
    """Atomik oturum içinde yeni cari hareket oluşturur ve firma cari bakiyesini günceller."""
    pb = code_upper(para_birimi)
    if pb not in PARA_BIRIMLERI:
        raise ValueError(f"Geçersiz para birimi: {para_birimi}")

    borc_q = borc.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    alacak_q = alacak.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    kur_q = kur_degeri.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    uyg_kur_q = (
        uygulanan_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        if uygulanan_kur is not None
        else kur_q
    )
    if borc_q < Decimal("0.00") or alacak_q < Decimal("0.00"):
        raise ValueError("Cari hareket borç/alacak tutarı negatif olamaz.")
    if borc_q == Decimal("0.00") and alacak_q == Decimal("0.00"):
        raise ValueError("Cari hareket tutarı sıfırdan büyük olmalıdır.")

    alt_tip = (islem_alt_tipi or hareket_tipi or "MASRAF_FATURASI").strip().upper()[:40]
    resolved_yon = (
        yon.strip().upper()
        if yon and yon.strip().upper() in ("BORC", "ALACAK")
        else ("BORC" if borc_q > Decimal("0.00") else "ALACAK")
    )

    hareket = CariHareketleri(
        firma_id=firma_id,
        cari_id=cari_id,
        tarih=tarih,
        vade_tarihi=vade_tarihi,
        hareket_tipi=hareket_tipi[:40],
        islem_alt_tipi=alt_tip,
        yon=resolved_yon,
        belge_no=belge_no[:60] if belge_no else None,
        aciklama=aciklama[:300],
        para_birimi=pb,
        borc=borc_q,
        alacak=alacak_q,
        kur_degeri=kur_q,
        sozlesme_kuru_mu=bool(sozlesme_kuru_mu),
        uygulanan_kur=uyg_kur_q,
        kasa_banka_hesap_id=kasa_banka_hesap_id,
        kasa_banka_hareket_id=kasa_banka_hareket_id,
        bagli_fatura_id=bagli_fatura_id,
        bagli_siparis_id=bagli_siparis_id,
        karsi_cari_id=karsi_cari_id,
        kaynak_modul=kaynak_modul[:40] if kaynak_modul else None,
        kaynak_id=kaynak_id,
        kur_farkina_tabi=bool(kur_farkina_tabi),
        kur_farki_islendi=bool(kur_farki_islendi),
        durum="AKTİF",
        aktif=True,
        olusturan_id=olusturan_id,
    )
    session.add(hareket)
    session.flush()

    if firma_id is not None:
        apply_cari_firma_bakiye_delta(
            session,
            firma_id=firma_id,
            cari_id=cari_id,
            para_birimi=pb,
            borc=borc_q,
            alacak=alacak_q,
        )
    return hareket


def update_cari_hareket(
    session: Session,
    hareket: CariHareketleri,
    *,
    cari_id: int,
    tarih: date,
    hareket_tipi: str,
    aciklama: str,
    para_birimi: str,
    borc: Decimal = Decimal("0.00"),
    alacak: Decimal = Decimal("0.00"),
    belge_no: str | None = None,
    kur_degeri: Decimal = Decimal("1.0000"),
    islem_alt_tipi: str | None = None,
    yon: str | None = None,
    sozlesme_kuru_mu: bool | None = None,
    uygulanan_kur: Decimal | None = None,
    vade_tarihi: date | None = None,
) -> CariHareketleri:
    """Mevcut cari hareketi ve bağlı firma cari bakiyelerini atomik oturum içinde tutarlı günceller."""
    pb = code_upper(para_birimi)
    if pb not in PARA_BIRIMLERI:
        raise ValueError(f"Geçersiz para birimi: {para_birimi}")

    borc_q = borc.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    alacak_q = alacak.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    kur_q = kur_degeri.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    if borc_q < Decimal("0.00") or alacak_q < Decimal("0.00"):
        raise ValueError("Cari hareket borç/alacak tutarı negatif olamaz.")
    if borc_q == Decimal("0.00") and alacak_q == Decimal("0.00"):
        raise ValueError("Cari hareket tutarı sıfırdan büyük olmalıdır.")

    # Önce eski aktif bakiye etkisini geri al
    if hareket.aktif and hareket.firma_id is not None:
        reverse_cari_firma_bakiye_delta(
            session,
            firma_id=hareket.firma_id,
            cari_id=hareket.cari_id,
            para_birimi=hareket.para_birimi,
            borc=Decimal(hareket.borc or Decimal("0.00")),
            alacak=Decimal(hareket.alacak or Decimal("0.00")),
        )

    hareket.cari_id = cari_id
    hareket.tarih = tarih
    hareket.vade_tarihi = vade_tarihi
    hareket.hareket_tipi = hareket_tipi[:40]
    hareket.islem_alt_tipi = (islem_alt_tipi or hareket_tipi)[:40]
    hareket.yon = (
        yon.strip().upper()
        if yon and yon.strip().upper() in ("BORC", "ALACAK")
        else ("BORC" if borc_q > Decimal("0.00") else "ALACAK")
    )
    hareket.belge_no = belge_no[:60] if belge_no else None
    hareket.aciklama = aciklama[:300]
    hareket.para_birimi = pb
    hareket.borc = borc_q
    hareket.alacak = alacak_q
    hareket.kur_degeri = kur_q
    if sozlesme_kuru_mu is not None:
        hareket.sozlesme_kuru_mu = bool(sozlesme_kuru_mu)
    hareket.uygulanan_kur = (
        uygulanan_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        if uygulanan_kur is not None
        else kur_q
    )
    hareket.durum = "AKTİF"
    hareket.aktif = True
    session.flush()

    # Yeni bakiye etkisini uygula
    if hareket.firma_id is not None:
        apply_cari_firma_bakiye_delta(
            session,
            firma_id=hareket.firma_id,
            cari_id=cari_id,
            para_birimi=pb,
            borc=borc_q,
            alacak=alacak_q,
        )
    return hareket


def cancel_cari_hareket(session: Session, hareket_id: int | None) -> CariHareketleri | None:
    """Cari hareketi iptal durumuna çeker ve firma cari bakiyesindeki etkisini geri alır."""
    if hareket_id is None:
        return None
    hareket = lock_for_update(session, CariHareketleri, hareket_id)
    if hareket is None:
        return None
    if hareket.aktif:
        if hareket.firma_id is not None:
            reverse_cari_firma_bakiye_delta(
                session,
                firma_id=hareket.firma_id,
                cari_id=hareket.cari_id,
                para_birimi=hareket.para_birimi,
                borc=Decimal(hareket.borc or Decimal("0.00")),
                alacak=Decimal(hareket.alacak or Decimal("0.00")),
            )
        hareket.aktif = False
        hareket.durum = "İPTAL"
        session.flush()
    return hareket


def get_cari_bakiyeler_map_for_firma(
    session: Session,
    firma_id: int | None,
) -> dict[int, list[CariFirmaBakiyeleri]]:
    """Aktif firma için cari_id -> [CariFirmaBakiyeleri] eşlemesini döndürür."""
    if firma_id is None:
        return {}
    rows = session.scalars(
        select(CariFirmaBakiyeleri)
        .where(CariFirmaBakiyeleri.firma_id == firma_id)
        .order_by(CariFirmaBakiyeleri.para_birimi.asc())
    ).all()
    result: dict[int, list[CariFirmaBakiyeleri]] = {}
    for row in rows:
        result.setdefault(row.cari_id, []).append(row)
    return result


INVOICE_PAYMENT_MOVEMENT_TYPES: tuple[str, ...] = (
    "TAHSILAT",
    "ODEME",
    "AVANS_TAHSILATI",
    "AVANS_ODEMESI",
    "MAHSUP",
    "SIPARIS_AVANS_AKTARIM",
    "ALINAN_CEK",
)


def get_invoice_paid_amount(
    session: Session,
    fatura_id: int,
    *,
    firma_id: int | None = None,
    cari_id: int | None = None,
    exclude_cari_hareket_id: int | None = None,
) -> Decimal:
    """Belirtilen satış faturasına bağlı aktif tahsilat/kapama toplamını fatura dövizinde döndürür.

    Farklı dövizli hareketler ``convert_payment_amount_to_invoice_currency`` ile fatura
    döviz birimine çevrilerek toplanır. ``exclude_cari_hareket_id`` verildiğinde düzenlenen
    mevcut hareket (ve bağlı kasa/banka kaydı) toplama dahil edilmez.
    """
    return get_invoices_paid_map(
        session,
        [fatura_id],
        firma_id=firma_id,
        cari_id=cari_id,
        exclude_cari_hareket_id=exclude_cari_hareket_id,
    ).get(int(fatura_id), Decimal("0.00"))


def get_invoices_paid_map(
    session: Session,
    fatura_ids: list[int],
    *,
    firma_id: int | None = None,
    cari_id: int | None = None,
    exclude_cari_hareket_id: int | None = None,
) -> dict[int, Decimal]:
    """Birden fazla fatura için aktif tahsilat/kapama toplamlarını {fatura_id: Decimal} döndürür.

    Her fatura için ``firma_id`` ve ``cari_id`` eşleşmesi kontrol edilir; farklı dövizli
    ödemeler ``convert_payment_amount_to_invoice_currency`` ile fatura dövizine çevrilerek
    toplanır. ``exclude_cari_hareket_id`` verildiğinde düzenlenen mevcut hareket hariç tutulur.
    """
    clean_ids = [int(i) for i in fatura_ids if i]
    if not clean_ids:
        return {}

    # fatura_id -> (firma_id, cari_id, para_birimi, kur, fatura_tarihi)
    inv_meta: dict[int, tuple[int | None, int | None, str | None, Decimal | None, date | None]] = {}
    from core.database import Base

    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is not None:
        meta_rows = session.execute(
            select(
                ftr_tbl.c.id,
                ftr_tbl.c.firma_id,
                ftr_tbl.c.cari_id,
                ftr_tbl.c.para_birimi,
                ftr_tbl.c.kur,
                ftr_tbl.c.fatura_tarihi,
            ).where(ftr_tbl.c.id.in_(clean_ids))
        ).all()
        for fid, f_firma, f_cari, f_pb, f_kur, f_tarih in meta_rows:
            if fid is not None:
                inv_meta[int(fid)] = (
                    firma_id if firma_id is not None else f_firma,
                    cari_id if cari_id is not None else f_cari,
                    str(f_pb).strip().upper() if f_pb else None,
                    Decimal(f_kur) if f_kur is not None else None,
                    f_tarih,
                )

    def _matches_party(
        fid: int,
        row_firma: int | None,
        row_cari: int | None,
    ) -> bool:
        expected = inv_meta.get(fid)
        exp_firma = expected[0] if expected is not None else firma_id
        exp_cari = expected[1] if expected is not None else cari_id
        if exp_firma is not None and row_firma != exp_firma:
            return False
        if exp_cari is not None and row_cari != exp_cari:
            return False
        return True

    kb_conds = [
        KasaBankaHareketleri.fatura_id.in_(clean_ids),
        KasaBankaHareketleri.islem_turu == "TAHSILAT",
        KasaBankaHareketleri.aktif.is_(True),
    ]
    ch_conds = [
        CariHareketleri.bagli_fatura_id.in_(clean_ids),
        CariHareketleri.kasa_banka_hareket_id.is_(None),
        CariHareketleri.hareket_tipi.in_(INVOICE_PAYMENT_MOVEMENT_TYPES),
        CariHareketleri.aktif.is_(True),
        CariHareketleri.alacak > Decimal("0.00"),
    ]
    if firma_id is not None:
        kb_conds.append(KasaBankaHareketleri.firma_id == firma_id)
        ch_conds.append(CariHareketleri.firma_id == firma_id)
    if cari_id is not None:
        kb_conds.append(KasaBankaHareketleri.cari_id == cari_id)
        ch_conds.append(CariHareketleri.cari_id == cari_id)
    if exclude_cari_hareket_id is not None:
        excl_id = int(exclude_cari_hareket_id)
        kb_conds.append(
            or_(
                KasaBankaHareketleri.cari_hareket_id.is_(None),
                KasaBankaHareketleri.cari_hareket_id != excl_id,
            )
        )
        ch_conds.append(CariHareketleri.id != excl_id)

    totals: dict[int, Decimal] = {}
    kb_rows = session.execute(
        select(
            KasaBankaHareketleri.fatura_id,
            KasaBankaHareketleri.firma_id,
            KasaBankaHareketleri.cari_id,
            KasaBankaHareketleri.cari_tutar,
            KasaBankaHareketleri.cari_para_birimi,
            KasaBankaHareketleri.tutar,
            KasaBankaHareketleri.para_birimi,
            KasaBankaHareketleri.kur_degeri,
            KasaBankaHareketleri.tarih,
            CariHareketleri.uygulanan_kur,
        )
        .outerjoin(
            CariHareketleri,
            KasaBankaHareketleri.cari_hareket_id == CariHareketleri.id,
        )
        .where(*kb_conds)
    ).all()
    for (
        fid,
        r_firma,
        r_cari,
        r_cari_tutar,
        r_cari_pb,
        r_kb_tutar,
        r_kb_pb,
        r_kb_kur,
        r_tarih,
        r_ch_uyg_kur,
    ) in kb_rows:
        if fid is None:
            continue
        key = int(fid)
        if not _matches_party(key, r_firma, r_cari):
            continue
        expected = inv_meta.get(key)
        inv_pb = expected[2] if expected is not None else None
        inv_kur = expected[3] if expected is not None else None
        inv_tarih = expected[4] if expected is not None else None

        pay_pb = str(r_cari_pb or r_kb_pb or inv_pb or "TRY").strip().upper()
        kb_pb = str(r_kb_pb or "").strip().upper()
        try_amt: Decimal | None = None
        if pay_pb == "TRY":
            try_amt = Decimal(r_cari_tutar or Decimal("0.00"))
        elif kb_pb == "TRY" and Decimal(r_kb_tutar or Decimal("0.00")) > Decimal("0.00"):
            try_amt = Decimal(r_kb_tutar)

        pay_kur = (
            Decimal(r_ch_uyg_kur)
            if r_ch_uyg_kur is not None and Decimal(r_ch_uyg_kur) > Decimal("1.0000")
            else (Decimal(r_kb_kur) if r_kb_kur is not None else None)
        )
        converted = _convert_row_amount_for_invoice(
            session,
            amount=Decimal(r_cari_tutar or Decimal("0.00")),
            payment_currency=pay_pb,
            payment_date=r_tarih,
            invoice_currency=inv_pb,
            invoice_kur=inv_kur,
            invoice_date=inv_tarih,
            payment_kur=pay_kur,
            try_amount=try_amt,
        )
        prev = totals.get(key, Decimal("0.00"))
        totals[key] = (prev + converted).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    non_kb_rows = session.execute(
        select(
            CariHareketleri.bagli_fatura_id,
            CariHareketleri.firma_id,
            CariHareketleri.cari_id,
            CariHareketleri.para_birimi,
            CariHareketleri.alacak,
            CariHareketleri.uygulanan_kur,
            CariHareketleri.kur_degeri,
            CariHareketleri.tarih,
        ).where(*ch_conds)
    ).all()
    for fid, r_firma, r_cari, r_pb, r_alacak, r_uyg_kur, r_kur_degeri, r_tarih in non_kb_rows:
        if fid is None:
            continue
        key = int(fid)
        if not _matches_party(key, r_firma, r_cari):
            continue
        expected = inv_meta.get(key)
        inv_pb = expected[2] if expected is not None else None
        inv_kur = expected[3] if expected is not None else None
        inv_tarih = expected[4] if expected is not None else None

        pay_pb = str(r_pb or inv_pb or "TRY").strip().upper()
        try_amt = Decimal(r_alacak or Decimal("0.00")) if pay_pb == "TRY" else None
        pay_kur = (
            Decimal(r_uyg_kur)
            if r_uyg_kur is not None and Decimal(r_uyg_kur) > Decimal("1.0000")
            else (Decimal(r_kur_degeri) if r_kur_degeri is not None else None)
        )
        converted = _convert_row_amount_for_invoice(
            session,
            amount=Decimal(r_alacak or Decimal("0.00")),
            payment_currency=pay_pb,
            payment_date=r_tarih,
            invoice_currency=inv_pb,
            invoice_kur=inv_kur,
            invoice_date=inv_tarih,
            payment_kur=pay_kur,
            try_amount=try_amt,
        )
        prev = totals.get(key, Decimal("0.00"))
        totals[key] = (prev + converted).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return totals


CARI_ISLEM_ALT_TIPI_DEFS: tuple[dict[str, Any], ...] = (
    # Nakit / Banka & Avans
    {
        "kod": "TAHSILAT",
        "etiket": "Tahsilat",
        "yon": "ALACAK",
        "grup": "Nakit / Banka & Avans",
        "kasa_gerekli": True,
        "kb_turu": "TAHSILAT",
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "ODEME",
        "etiket": "Ödeme",
        "yon": "BORC",
        "grup": "Nakit / Banka & Avans",
        "kasa_gerekli": True,
        "kb_turu": "ODEME",
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "AVANS_TAHSILATI",
        "etiket": "Avans Tahsilatı",
        "yon": "ALACAK",
        "grup": "Nakit / Banka & Avans",
        "kasa_gerekli": True,
        "kb_turu": "TAHSILAT",
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "AVANS_ODEMESI",
        "etiket": "Avans Ödemesi",
        "yon": "BORC",
        "grup": "Nakit / Banka & Avans",
        "kasa_gerekli": True,
        "kb_turu": "ODEME",
        "karsi_cari": "yok",
        "modal": True,
    },
    # Fatura & İade
    {
        "kod": "ALIS_FATURASI",
        "etiket": "Alış Faturası (alacak)",
        "yon": "ALACAK",
        "grup": "Fatura & İade",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "SATIS_FATURASI",
        "etiket": "Satış Faturası",
        "yon": "BORC",
        "grup": "Fatura & İade",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": False,
    },
    {
        "kod": "IADE_SATIS",
        "etiket": "İade (satış)",
        "yon": "ALACAK",
        "grup": "Fatura & İade",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "IADE_ALIS",
        "etiket": "İade (alış)",
        "yon": "BORC",
        "grup": "Fatura & İade",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    # Çek & Senet
    {
        "kod": "ALINAN_CEK",
        "etiket": "Alınan Çek",
        "yon": "ALACAK",
        "grup": "Çek & Senet",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "VERILEN_CEK",
        "etiket": "Verilen Çek",
        "yon": "BORC",
        "grup": "Çek & Senet",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    # Vade & Kur Farkı
    {
        "kod": "VADE_FARKI_BORC",
        "etiket": "Vade Farkı (borç)",
        "yon": "BORC",
        "grup": "Vade & Kur Farkı",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "VADE_FARKI_ALACAK",
        "etiket": "Vade Farkı (alacak)",
        "yon": "ALACAK",
        "grup": "Vade & Kur Farkı",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "KUR_FARKI_BORC",
        "etiket": "Kur Farkı (borç)",
        "yon": "BORC",
        "grup": "Vade & Kur Farkı",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "KUR_FARKI_ALACAK",
        "etiket": "Kur Farkı (alacak)",
        "yon": "ALACAK",
        "grup": "Vade & Kur Farkı",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    # Açılış, Transfer & Mahsup
    {
        "kod": "ACILIS_BORC",
        "etiket": "Açılış Bakiyesi (borç)",
        "yon": "BORC",
        "grup": "Açılış, Transfer & Mahsup",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "ACILIS_ALACAK",
        "etiket": "Açılış Bakiyesi (alacak)",
        "yon": "ALACAK",
        "grup": "Açılış, Transfer & Mahsup",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "BAKIYE_TRANSFER",
        "etiket": "Bakiye Transfer (borç)",
        "yon": "BORC",
        "grup": "Açılış, Transfer & Mahsup",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "zorunlu",
        "modal": True,
    },
    {
        "kod": "SIPARIS_AVANS_AKTARIM",
        "etiket": "Sipariş Avans Aktarımı",
        "yon": "ALACAK",
        "grup": "Açılış, Transfer & Mahsup",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "yok",
        "modal": True,
    },
    {
        "kod": "MAHSUP",
        "etiket": "Mahsup",
        "yon": "ALACAK",
        "grup": "Açılış, Transfer & Mahsup",
        "kasa_gerekli": False,
        "kb_turu": None,
        "karsi_cari": "opsiyonel",
        "modal": True,
    },
)

CARI_ISLEM_ALT_TIPI_MAP: dict[str, dict[str, Any]] = {
    item["kod"]: item for item in CARI_ISLEM_ALT_TIPI_DEFS
}

CARI_HAREKET_TIPI_ETIKETLERI: dict[str, str] = {
    **{item["kod"]: item["etiket"] for item in CARI_ISLEM_ALT_TIPI_DEFS},
    "MASRAF_FATURASI": "Masraf Faturası",
    "FASON_FATURASI": "Fason Faturası",
    "AVANS_KAYDIRMA_CIKIS": "Avans Kaydırma (Çıkış)",
    "AVANS_KAYDIRMA_GIRIS": "Avans Kaydırma (Giriş)",
    "CIRO_EDILEN_CEK": "Ciro Edilen Çek",
    "KARSILIKSIZ_CEK": "Karşılıksız Çek",
    "KARSILIKSIZ_SENET": "Karşılıksız Senet",
    "CIRO_CEK_IADE": "Ciro Çek İadesi (Karşılıksız)",
    "CEK_SENET_IADE": "Çek / Senet İadesi",
    "REKLAMASYON_KREDI": "Reklamasyon / Credit Note",
    "REKLAMASYON_KULLANIM": "Reklamasyon Kredisi Mahsubu",
    "KONSINYE_SATIS": "Konsinye Satış Mutabakatı",
}


def generate_next_cek_senet_portfoy_no(
    session: Session,
    *,
    firma_id: int,
    evrak_turu: str = "CEK",
    ref_date: date | None = None,
) -> str:
    """Firma kısaltmalı ve tarih bazlı benzersiz portföy numarası üretir ({KISA}-CEK-{YY}{MM}{DD}{NN} / SNT)."""
    firma = session.get(Firmalar, firma_id)
    kisa = firma.resolved_kisa_kod if firma is not None else "MRM"
    dt = ref_date or date.today()
    tur_kod = "SNT" if (evrak_turu or "").strip().upper() == "SENET" else "CEK"
    prefix = f"{kisa}-{tur_kod}-{dt.strftime('%y%m%d')}"
    existing = list(
        session.scalars(
            select(CekSenetler.portfoy_no).where(
                CekSenetler.firma_id == firma_id,
                CekSenetler.portfoy_no.like(f"{prefix}%"),
            )
        ).all()
    )
    max_seq = 0
    for code in existing:
        tail = str(code or "")[len(prefix) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:02d}"


def create_cek_senet_for_cari_hareket(
    session: Session,
    *,
    firma_id: int,
    cari_hareket: CariHareketleri,
    yon: str,
    evrak_turu: str = "CEK",
    belge_no: str | None = None,
    vade_tarihi: date | None = None,
    banka_adi: str | None = None,
    sube_adi: str | None = None,
    hesap_no: str | None = None,
    kasa_banka_hesap_id: int | None = None,
    aciklama: str | None = None,
    user_id: int | None = None,
) -> CekSenetler:
    """Cari Hareket modalından ALINAN_CEK / VERILEN_CEK girildiğinde atomik CekSenetler + tarihçe kaydı açar."""
    tur_up = "SENET" if (evrak_turu or "").strip().upper() == "SENET" else "CEK"
    yon_up = "VERILEN" if (yon or "").strip().upper() == "VERILEN" else "ALINAN"
    duz_dt = cari_hareket.tarih or date.today()
    vade_dt = vade_tarihi or cari_hareket.vade_tarihi or duz_dt
    portfoy_no = generate_next_cek_senet_portfoy_no(
        session,
        firma_id=firma_id,
        evrak_turu=tur_up,
        ref_date=duz_dt,
    )
    resolved_belge = (belge_no or cari_hareket.belge_no or portfoy_no).strip()[:60]
    tutar_q = cari_hareket.tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    cek = CekSenetler(
        firma_id=firma_id,
        portfoy_no=portfoy_no,
        evrak_turu=tur_up,
        yon=yon_up,
        belge_no=resolved_belge,
        kesideci_cari_id=cari_hareket.cari_id,
        banka_adi=(banka_adi or "").strip()[:120] or None,
        sube_adi=(sube_adi or "").strip()[:120] or None,
        hesap_no=(hesap_no or "").strip()[:60] or None,
        kasa_banka_hesap_id=kasa_banka_hesap_id,
        duzenleme_tarihi=duz_dt,
        vade_tarihi=vade_dt,
        tutar=tutar_q,
        para_birimi=(cari_hareket.para_birimi or "TRY").upper(),
        uygulanan_kur=cari_hareket.resolved_kur,
        durum="PORTFOYDE",
        bagli_siparis_id=cari_hareket.bagli_siparis_id,
        bagli_fatura_id=cari_hareket.bagli_fatura_id,
        son_cari_hareket_id=cari_hareket.id,
        aciklama=(aciklama or cari_hareket.aciklama or "").strip() or None,
        olusturan_id=user_id,
    )
    session.add(cek)
    session.flush()

    cari_hareket.kaynak_modul = "ceksenet"
    cari_hareket.kaynak_id = cek.id
    if not cari_hareket.belge_no:
        cari_hareket.belge_no = resolved_belge

    hist = CekSenetHareketleri(
        firma_id=firma_id,
        cek_senet_id=cek.id,
        tarih=duz_dt,
        onceki_durum=None,
        yeni_durum="PORTFOYDE",
        ilgili_cari_id=cari_hareket.cari_id,
        ilgili_kasa_banka_id=kasa_banka_hesap_id,
        cari_hareket_id=cari_hareket.id,
        aciklama=f"Cari hareket üzerinden portföye giriş ({resolved_belge})",
        olusturan_id=user_id,
    )
    session.add(hist)
    session.flush()
    return cek


def list_active_bank_accounts(
    session: Session,
    firma_id: int | None,
    *,
    preferred_currency: str | None = None,
) -> list[KasaBanka]:
    """Aktif firmaya ait banka hesaplarını seçili para birimi üstte olacak şekilde listeler."""
    stmt = select(KasaBanka).where(
        KasaBanka.aktif.is_(True),
        KasaBanka.hesap_tipi == "Banka",
    )
    if firma_id is not None:
        stmt = stmt.where(KasaBanka.firma_id == firma_id)
    rows = list(session.scalars(stmt.order_by(KasaBanka.para_birimi.asc(), KasaBanka.hesap_adi.asc())).all())
    pref = (preferred_currency or "").strip().upper()
    if pref:
        rows.sort(key=lambda b: (0 if (b.para_birimi or "").upper() == pref else 1, b.para_birimi or "", b.hesap_adi or ""))
    return rows


def get_cari_islem_alt_tipi_groups(*, modal_only: bool = True) -> list[dict[str, Any]]:
    """<optgroup> için gruplanmış işlem alt tipi listesini döndürür."""
    groups: list[dict[str, Any]] = []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in CARI_ISLEM_ALT_TIPI_DEFS:
        if modal_only and not item["modal"]:
            continue
        grp = item["grup"]
        if grp not in by_name:
            by_name[grp] = []
            groups.append({"grup": grp, "items": by_name[grp]})
        by_name[grp].append(item)
    return groups


def _balance_direction(net: Decimal) -> str:
    if net > Decimal("0.00"):
        return "BORÇLU"
    if net < Decimal("0.00"):
        return "ALACAKLI"
    return "DENGELİ"


def _format_consolidated_item_count_label(kalemler: list[dict[str, Any]], group_len: int) -> str:
    count = len(kalemler) if kalemler else (group_len if group_len > 1 else 0)
    if count <= 1:
        return ""
    if kalemler:
        kats = {(k.get("kategori") or "").upper() for k in kalemler}
        if kats == {"PLAKA"}:
            return f"{count} Plaka"
        if kats == {"BLOK"}:
            return f"{count} Blok"
        if kats == {"EBATLI"}:
            return f"{count} Kasa"
    return f"{count} Kalem"


def _build_legacy_group_summary_desc(
    rep: CariHareketleri,
    kalemler: list[dict[str, Any]],
    group_len: int,
) -> str:
    """Eski parçalı cari kayıtları aynı belge altında toplarken okunabilir özet açıklama üretir."""
    if group_len <= 1:
        return rep.aciklama
    count_lbl = _format_consolidated_item_count_label(kalemler, group_len)
    if kalemler:
        codes = [str(k.get("stok_kodu") or "") for k in kalemler if k.get("stok_kodu")]
        if len(codes) >= 2:
            first_c, last_c = codes[0], codes[-1]
            if "-" in first_c and "-" in last_c and first_c.rsplit("-", 1)[0] == last_c.rsplit("-", 1)[0]:
                rng = f"{first_c}..{last_c.rsplit('-', 1)[1]}"
            else:
                rng = f"{first_c}..{last_c}"
        elif codes:
            rng = codes[0]
        else:
            rng = rep.belge_no or f"CH-{rep.id}"
    else:
        rng = rep.belge_no or f"CH-{rep.id}"

    tip_lbl = CARI_HAREKET_TIPI_ETIKETLERI.get(rep.resolved_alt_tipi, rep.resolved_alt_tipi)
    # Eski tekil açıklamada ' - ' sonrası masraf türünü koru (ör. Nakliye (Ocak-Fabrika) [Ftr: ...])
    tail = ""
    if rep.aciklama and " - " in rep.aciklama:
        tail = rep.aciklama.split(" - ", 1)[1].strip()
    if not tail:
        ftr_part = f" [Ftr: {rep.belge_no}]" if rep.belge_no else ""
        tail = f"{tip_lbl}{ftr_part}"
    return f"{rng} ({count_lbl}) - {tail}"[:300]


def consolidate_cari_hareket_rows(
    session: Session,
    rows: list[CariHareketleri],
) -> list[dict[str, Any]]:
    """Aynı cari, tarih, para birimi, yön ve boş olmayan evrak_no'lu parçalı kayıtları tek satırda konsolide eder.

    Hem yeni tek-kayıtlı toplu faturalar hem de geçmişte plaka başına ayrı yazılmış eski faturalar
    için plaka/kalem kırılımını (`kalemler`) döndürür.
    """
    from core.inventory import get_cari_hareket_item_breakdowns

    if not rows:
        return []

    breakdown_map = get_cari_hareket_item_breakdowns(session, rows)

    groups: list[list[CariHareketleri]] = []
    key_to_idx: dict[tuple[Any, ...], int] = {}

    for r in rows:
        evrak = (r.belge_no or "").strip().upper()
        if r.aktif and evrak:
            key: tuple[Any, ...] = (
                r.cari_id,
                r.tarih,
                (r.para_birimi or "TRY").upper(),
                r.resolved_yon,
                evrak,
            )
            if key in key_to_idx:
                groups[key_to_idx[key]].append(r)
            else:
                key_to_idx[key] = len(groups)
                groups.append([r])
        else:
            groups.append([r])

    consolidated: list[dict[str, Any]] = []
    for grp in groups:
        rep = grp[0]
        pb = (rep.para_birimi or "TRY").upper()
        borc_sum = sum(
            (Decimal(r.borc or Decimal("0.00")) for r in grp),
            Decimal("0.00"),
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        alacak_sum = sum(
            (Decimal(r.alacak or Decimal("0.00")) for r in grp),
            Decimal("0.00"),
        ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        tutar_sum = borc_sum if borc_sum > Decimal("0.00") else alacak_sum

        kalemler: list[dict[str, Any]] = []
        for r in sorted(grp, key=lambda item: item.id):
            kalemler.extend(breakdown_map.get(r.id, []))

        # Eski parçalı kayıtların stok_maliyet_kalemleri bağlantısı yoksa satırların kendisini kırılım yap
        if not kalemler and len(grp) > 1:
            for r in sorted(grp, key=lambda item: item.id):
                r_amt = r.tutar
                kalemler.append(
                    {
                        "lot_id": None,
                        "stok_kodu": r.belge_no or f"CH-{r.id}",
                        "kategori": "KALEM",
                        "mal_cinsi": r.aciklama,
                        "miktar": Decimal("1.000"),
                        "birim": "adet",
                        "birim_tutar": r_amt,
                        "satir_tutari": r_amt,
                        "para_birimi": pb,
                    }
                )
        elif len(kalemler) > 1:
            kalemler.sort(key=lambda k: str(k.get("stok_kodu") or ""))

        kalem_sayisi = len(kalemler)
        kalem_ozet = _format_consolidated_item_count_label(kalemler, len(grp))
        display_aciklama = _build_legacy_group_summary_desc(rep, kalemler, len(grp))
        alt_tip = rep.resolved_alt_tipi

        consolidated.append(
            {
                "hareket": rep,
                "hareket_ids": [r.id for r in grp],
                "is_grouped": len(grp) > 1,
                "group_count": len(grp),
                "alt_tipi": alt_tip,
                "tip_etiketi": CARI_HAREKET_TIPI_ETIKETLERI.get(alt_tip, alt_tip),
                "yon": rep.resolved_yon,
                "para_birimi": pb,
                "borc": borc_sum,
                "alacak": alacak_sum,
                "tutar": tutar_sum,
                "display_aciklama": display_aciklama,
                "kalemler": kalemler,
                "kalem_sayisi": kalem_sayisi,
                "kalem_ozet": kalem_ozet,
            }
        )
    return consolidated


def _convert_statement_amount(
    session: Session,
    amount: Decimal,
    src_pb: str,
    target_pb: str,
    tx_date: date,
    row_rate: Decimal | None = None,
) -> tuple[Decimal, Decimal]:
    """Cari ekstre hareketini işlem günü kuruyla hedef dövize çevirir (Decimal hassasiyetli)."""
    src = (src_pb or "TRY").upper()
    dst = (target_pb or "TRY").upper()
    amt = Decimal(amount or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if src == dst or amt == Decimal("0.00"):
        return amt, Decimal("1.0000")

    from core.tcmb import get_tcmb_rate_for_date

    if src == "TRY":
        src_try_rate = Decimal("1.0000")
    elif row_rate is not None and Decimal(row_rate) > Decimal("0.0000") and Decimal(row_rate) != Decimal("1.0000"):
        src_try_rate = Decimal(row_rate).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    else:
        tcmb_src, _ = get_tcmb_rate_for_date(session, tx_date, src)
        src_try_rate = Decimal(tcmb_src).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)

    if dst == "TRY":
        dst_try_rate = Decimal("1.0000")
    else:
        tcmb_dst, _ = get_tcmb_rate_for_date(session, tx_date, dst)
        dst_try_rate = Decimal(tcmb_dst).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)

    if src_try_rate <= Decimal("0.0000") or dst_try_rate <= Decimal("0.0000"):
        raise ValueError(
            f"{src}/{dst} ({tx_date.strftime('%d.%m.%Y')}) için geçerli bir kur bulunamadı."
        )

    effective_rate = (src_try_rate / dst_try_rate).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    converted = (amt * src_try_rate / dst_try_rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return converted, effective_rate


def get_cari_statement(
    session: Session,
    *,
    cari_id: int,
    firma_id: int | None,
    baslangic: str = "",
    bitis: str = "",
    para_birimi: str = "",
    hareket_tipi: str = "",
    hareket_tipleri: list[str] | tuple[str, ...] | None = None,
    convert_to_currency: bool = False,
) -> dict[str, Any]:
    """Cari hesap ekstresi: başlangıç öncesi Devreden Bakiye + kronolojik satırlar + Yürüyen Bakiye."""
    start_dt: date | None = None
    end_dt: date | None = None
    if baslangic:
        try:
            start_dt = date.fromisoformat(baslangic)
        except ValueError:
            start_dt = None
    if bitis:
        try:
            end_dt = date.fromisoformat(bitis)
        except ValueError:
            end_dt = None

    pb_filter = code_upper(para_birimi) if para_birimi else ""
    if pb_filter not in PARA_BIRIMLERI:
        pb_filter = ""
    tip_filter = code_upper(hareket_tipi) if hareket_tipi else ""
    tip_list = [code_upper(t) for t in (hareket_tipleri or []) if t and str(t).strip()]
    if tip_filter and tip_filter not in tip_list:
        tip_list.append(tip_filter)

    use_conversion = bool(convert_to_currency and pb_filter)

    base_conds = [
        CariHareketleri.cari_id == cari_id,
        CariHareketleri.aktif.is_(True),
    ]
    if firma_id is not None:
        base_conds.append(CariHareketleri.firma_id == firma_id)
    if pb_filter and not use_conversion:
        base_conds.append(CariHareketleri.para_birimi == pb_filter)
    if tip_list:
        base_conds.append(
            CariHareketleri.islem_alt_tipi.in_(tip_list)
            | CariHareketleri.hareket_tipi.in_(tip_list)
        )

    # 1) Devreden Bakiye (start_dt öncesindeki tüm aktif hareketlerin net Borç - Alacak toplamı)
    opening_by_pb: dict[str, Decimal] = {}
    if start_dt is not None:
        open_rows = session.scalars(
            select(CariHareketleri)
            .where(*base_conds, CariHareketleri.tarih < start_dt)
            .order_by(CariHareketleri.tarih.asc(), CariHareketleri.id.asc())
        ).all()
        for r in open_rows:
            row_pb = (r.para_birimi or "TRY").upper()
            row_rate = r.uygulanan_kur or r.kur_degeri
            raw_borc = Decimal(r.borc or Decimal("0.00"))
            raw_alacak = Decimal(r.alacak or Decimal("0.00"))
            if use_conversion:
                borc_c, _ = _convert_statement_amount(session, raw_borc, row_pb, pb_filter, r.tarih, row_rate)
                alacak_c, _ = _convert_statement_amount(session, raw_alacak, row_pb, pb_filter, r.tarih, row_rate)
                pb_key = pb_filter
                net_delta = (borc_c - alacak_c).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            else:
                pb_key = row_pb
                net_delta = (raw_borc - raw_alacak).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            opening_by_pb[pb_key] = (
                opening_by_pb.get(pb_key, Decimal("0.00")) + net_delta
            ).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    elif pb_filter:
        opening_by_pb[pb_filter] = Decimal("0.00")

    # 2) Dönem içi hareketler
    period_conds = list(base_conds)
    if start_dt is not None:
        period_conds.append(CariHareketleri.tarih >= start_dt)
    if end_dt is not None:
        period_conds.append(CariHareketleri.tarih <= end_dt)

    period_rows = list(
        session.scalars(
            select(CariHareketleri)
            .where(*period_conds)
            .order_by(CariHareketleri.tarih.asc(), CariHareketleri.id.asc())
        ).all()
    )

    consolidated_period = consolidate_cari_hareket_rows(session, period_rows)

    from core.inventory import get_order_numbers_map

    stmt_order_ids = [
        int(grp["hareket"].bagli_siparis_id)
        for grp in consolidated_period
        if grp["hareket"].bagli_siparis_id
    ]
    order_no_map = get_order_numbers_map(session, stmt_order_ids)

    running_by_pb: dict[str, Decimal] = dict(opening_by_pb)
    borc_totals: dict[str, Decimal] = {}
    alacak_totals: dict[str, Decimal] = {}
    entries: list[dict[str, Any]] = []

    for grp in consolidated_period:
        r = grp["hareket"]
        orig_pb = grp["para_birimi"]
        orig_borc = grp["borc"]
        orig_alacak = grp["alacak"]
        row_rate = r.uygulanan_kur or r.kur_degeri

        is_converted = False
        conv_rate = Decimal("1.0000")
        if use_conversion and orig_pb != pb_filter:
            borc_val, conv_rate = _convert_statement_amount(
                session, orig_borc, orig_pb, pb_filter, r.tarih, row_rate
            )
            alacak_val, conv_rate_a = _convert_statement_amount(
                session, orig_alacak, orig_pb, pb_filter, r.tarih, row_rate
            )
            if orig_borc == Decimal("0.00") and orig_alacak > Decimal("0.00"):
                conv_rate = conv_rate_a
            pb = pb_filter
            is_converted = True
        else:
            borc_val = orig_borc
            alacak_val = orig_alacak
            pb = pb_filter if use_conversion else orig_pb

        prev = running_by_pb.get(pb, Decimal("0.00"))
        cur = (prev + borc_val - alacak_val).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        running_by_pb[pb] = cur
        borc_totals[pb] = (borc_totals.get(pb, Decimal("0.00")) + borc_val).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        alacak_totals[pb] = (alacak_totals.get(pb, Decimal("0.00")) + alacak_val).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        entries.append(
            {
                "hareket": r,
                "hareket_ids": grp["hareket_ids"],
                "is_grouped": grp["is_grouped"],
                "tip_etiketi": grp["tip_etiketi"],
                "display_aciklama": grp["display_aciklama"],
                "siparis_id": r.bagli_siparis_id,
                "siparis_no": order_no_map.get(int(r.bagli_siparis_id), "") if r.bagli_siparis_id else "",
                "kalemler": grp["kalemler"],
                "kalem_sayisi": grp["kalem_sayisi"],
                "kalem_ozet": grp["kalem_ozet"],
                "borc": borc_val,
                "alacak": alacak_val,
                "para_birimi": pb,
                "orig_para_birimi": orig_pb,
                "orig_borc": orig_borc,
                "orig_alacak": orig_alacak,
                "is_converted": is_converted,
                "conversion_rate": conv_rate,
                "yuruyen_bakiye": cur,
                "yuruyen_mutlak": abs(cur),
                "yuruyen_yon": _balance_direction(cur),
            }
        )

    currencies = sorted(set(opening_by_pb.keys()) | set(running_by_pb.keys()))
    summary_by_pb = [
        {
            "para_birimi": pb,
            "devreden": opening_by_pb.get(pb, Decimal("0.00")),
            "devreden_mutlak": abs(opening_by_pb.get(pb, Decimal("0.00"))),
            "devreden_yon": _balance_direction(opening_by_pb.get(pb, Decimal("0.00"))),
            "toplam_borc": borc_totals.get(pb, Decimal("0.00")),
            "toplam_alacak": alacak_totals.get(pb, Decimal("0.00")),
            "kapanis": running_by_pb.get(pb, Decimal("0.00")),
            "kapanis_mutlak": abs(running_by_pb.get(pb, Decimal("0.00"))),
            "kapanis_yon": _balance_direction(running_by_pb.get(pb, Decimal("0.00"))),
        }
        for pb in currencies
    ]

    return {
        "entries": entries,
        "opening_by_pb": opening_by_pb,
        "closing_by_pb": running_by_pb,
        "summary_by_pb": summary_by_pb,
        "has_opening": start_dt is not None,
        "start_date": start_dt,
        "end_date": end_dt,
    }
