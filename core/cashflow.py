"""Nakit Akışı & Vade Projeksiyonu (Salt-Okunur Dinamik Hesaplama Servisi).

Modüller arası cross-module import yasağına uygun olarak tüm ortak tabloları
`core.database.Base.metadata.tables` ve `core.models` üzerinden salt-okunur sorgular.
Tüm parasal hesaplamalar kesin `Decimal` (ROUND_HALF_UP, 2 ondalık) ile yapılır.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.accounting import get_invoices_paid_map
from core.database import Base
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    CariHareketleri,
    Cariler,
    CekSenetler,
    DovizKurlari,
    KasaBanka,
    NakitPlanKalemleri,
    SabitGiderler,
)
from core.reklamasyon import get_konsinye_blocked_amounts_by_invoice
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date
from core.utils import format_tr_date

OPEN_CEK_DURUMLARI: tuple[str, ...] = ("PORTFOYDE", "TAHSILDE_BANKADA")
CONFIRMED_ORDER_DURUMLARI: tuple[str, ...] = (
    "ONAYLANDI",
    "ÜRETİMDE",
    "SEVKİYATA HAZIR",
    "KISMİ SEVK",
)
HORIZON_OPTIONS: tuple[tuple[str, str, int | None], ...] = (
    ("30", "30 Gün", 30),
    ("60", "60 Gün", 60),
    ("90", "90 Gün", 90),
    ("ozel", "Özel Aralık", None),
)
VIEW_MODES: tuple[str, ...] = ("gunluk", "haftalik", "takvim")

TR_MONTH_NAMES: tuple[str, ...] = (
    "",
    "Ocak",
    "Şubat",
    "Mart",
    "Nisan",
    "Mayıs",
    "Haziran",
    "Temmuz",
    "Ağustos",
    "Eylül",
    "Ekim",
    "Kasım",
    "Aralık",
)
TR_WEEKDAYS_SHORT: tuple[str, ...] = ("Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz")


def _q2(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


@dataclass(slots=True)
class CashflowItem:
    """Projeksiyon takvimine giren tek bir tahsilat veya ödeme kalemi."""

    vade_tarihi: date
    yon: str  # "GIRIS" | "CIKIS"
    kaynak_turu: str  # "SATIS_FATURASI" | "ALINAN_CEK_SENET" | "SIPARIS" | "GELEN_FATURA" | "VERILEN_CEK_SENET" | "SABIT_GIDER" | "NAKIT_PLAN"
    kaynak_etiketi: str
    belge_id: int
    belge_no: str
    cari_id: int | None
    cari_unvan: str
    para_birimi: str
    tutar: Decimal
    detay_url: str
    durum: str
    aciklama: str = ""
    vadesi_gecmis: bool = False


def resolve_horizon_dates(
    *,
    ufuk: str = "30",
    baslangic_str: str = "",
    bitis_str: str = "",
    today: date | None = None,
) -> tuple[str, date, date]:
    """Zaman ufku parametresinden (ufuk_kodu, baslangic, bitis) üçlüsünü çözer."""
    ref_today = today or date.today()
    clean_ufuk = (ufuk or "30").strip().lower()

    if clean_ufuk == "ozel":
        start_d = ref_today
        end_d = ref_today + timedelta(days=30)
        if baslangic_str:
            try:
                start_d = date.fromisoformat(baslangic_str.strip())
            except ValueError:
                start_d = ref_today
        if bitis_str:
            try:
                end_d = date.fromisoformat(bitis_str.strip())
            except ValueError:
                end_d = start_d + timedelta(days=30)
        if end_d < start_d:
            end_d = start_d
        return "ozel", start_d, end_d

    days_map = {"30": 30, "60": 60, "90": 90}
    if clean_ufuk not in days_map:
        clean_ufuk = "30"
    start_d = ref_today
    end_d = ref_today + timedelta(days=days_map[clean_ufuk])
    return clean_ufuk, start_d, end_d


def _load_opening_balances(
    session: Session,
    *,
    firma_id: int | None,
) -> tuple[dict[str, Decimal], dict[str, Decimal], list[dict[str, Any]]]:
    """Aktif KasaBanka hesaplarının döviz bazlı güncel bakiye ve KMH limit toplamlarını döndürür."""
    balances: dict[str, Decimal] = {pb: Decimal("0.00") for pb in PARA_BIRIMLERI}
    kmh_limits: dict[str, Decimal] = {pb: Decimal("0.00") for pb in PARA_BIRIMLERI}

    stmt = select(KasaBanka).where(KasaBanka.aktif.is_(True))
    if firma_id is not None:
        stmt = stmt.where(KasaBanka.firma_id == firma_id)
    stmt = stmt.order_by(KasaBanka.para_birimi.asc(), KasaBanka.hesap_adi.asc())

    accounts: list[dict[str, Any]] = []
    for kb in session.scalars(stmt).all():
        pb = (kb.para_birimi or "TRY").upper()
        if pb not in balances:
            balances[pb] = Decimal("0.00")
            kmh_limits[pb] = Decimal("0.00")
        bak = _q2(kb.guncel_bakiye)
        kmh = _q2(kb.kmh_limiti) if kb.hesap_tipi == "Banka" else Decimal("0.00")
        balances[pb] = _q2(balances[pb] + bak)
        kmh_limits[pb] = _q2(kmh_limits[pb] + kmh)
        accounts.append(
            {
                "id": kb.id,
                "hesap_kodu": kb.hesap_kodu,
                "hesap_adi": kb.hesap_adi,
                "hesap_tipi": kb.hesap_tipi,
                "para_birimi": pb,
                "guncel_bakiye": bak,
                "kmh_limiti": kmh,
                "kullanilabilir_limit": _q2(bak + kmh),
            }
        )
    return balances, kmh_limits, accounts


def _collect_open_sales_invoices(
    session: Session,
    *,
    firma_id: int | None,
) -> list[CashflowItem]:
    """Açık (ONAYLANDI ve kalan tutarı > 0) satış faturalarını tahsilat girişi olarak toplar."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if ftr_tbl is None:
        return []

    conds = [ftr_tbl.c.durum == "ONAYLANDI"]
    if firma_id is not None:
        conds.append(ftr_tbl.c.firma_id == firma_id)

    cols = [
        ftr_tbl.c.id,
        ftr_tbl.c.fatura_no,
        ftr_tbl.c.cari_id,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.vade_tarihi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.genel_toplam,
        ftr_tbl.c.fatura_tipi,
    ]
    j = ftr_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, ftr_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))

    rows = session.execute(select(*cols).select_from(j).where(*conds)).mappings().all()
    if not rows:
        return []

    fatura_ids = [int(r["id"]) for r in rows]
    paid_map = get_invoices_paid_map(session, fatura_ids)
    konsinye_map = get_konsinye_blocked_amounts_by_invoice(
        session, fatura_ids, firma_id=firma_id
    )
    items: list[CashflowItem] = []
    for r in rows:
        fid = int(r["id"])
        toplam = _q2(r["genel_toplam"])
        odenen = _q2(paid_map.get(fid, Decimal("0.00")))
        konsinye_bloke = _q2(konsinye_map.get(fid, Decimal("0.00")))
        kalan = _q2(toplam - odenen - konsinye_bloke)
        if kalan <= Decimal("0.00"):
            continue
        vade = r["vade_tarihi"] or r["fatura_tarihi"]
        if vade is None:
            continue
        pb = (r["para_birimi"] or "USD").upper()
        aciklama = f"Fatura Toplamı: {toplam} {pb}"
        if odenen > Decimal("0.00"):
            aciklama += f" (Tahsil/Alacak: {odenen} {pb})"
        if konsinye_bloke > Decimal("0.00"):
            aciklama += f" (Konsinye Hariç: {konsinye_bloke} {pb})"
        items.append(
            CashflowItem(
                vade_tarihi=vade,
                yon="GIRIS",
                kaynak_turu="SATIS_FATURASI",
                kaynak_etiketi="Satış Faturası",
                belge_id=fid,
                belge_no=str(r["fatura_no"] or f"FTR-{fid}"),
                cari_id=int(r["cari_id"]) if r["cari_id"] is not None else None,
                cari_unvan=str(r.get("cari_unvan") or "-"),
                para_birimi=pb,
                tutar=kalan,
                detay_url=f"/fatura/{fid}",
                durum="ONAYLANDI",
                aciklama=aciklama,
            )
        )
    return items


def _collect_open_gelen_faturalar(
    session: Session,
    *,
    firma_id: int | None,
) -> list[CashflowItem]:
    """Açık (ONAYLANDI / KISMI_ODENDI, kalan bakiyesi > 0) gelen faturaları beklenen çıkış olarak toplar."""
    gf_tbl = Base.metadata.tables.get("gelen_faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if gf_tbl is None:
        return []

    conds = [gf_tbl.c.durum.in_(("ONAYLANDI", "KISMI_ODENDI"))]
    if firma_id is not None:
        conds.append(gf_tbl.c.firma_id == firma_id)

    cols = [
        gf_tbl.c.id,
        gf_tbl.c.fatura_no,
        gf_tbl.c.cari_id,
        gf_tbl.c.fatura_tarihi,
        gf_tbl.c.vade_tarihi,
        gf_tbl.c.para_birimi,
        gf_tbl.c.genel_toplam,
        gf_tbl.c.gider_tipi,
        gf_tbl.c.durum,
    ]
    j = gf_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, gf_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))

    rows = session.execute(select(*cols).select_from(j).where(*conds)).mappings().all()
    if not rows:
        return []

    fatura_ids = [int(r["id"]) for r in rows]
    fatura_id_set = set(fatura_ids)

    ch_paid_map: dict[int, Decimal] = {}
    ch_rows = session.execute(
        select(
            CariHareketleri.kaynak_id,
            func.coalesce(func.sum(CariHareketleri.borc), Decimal("0.00")),
        )
        .where(
            CariHareketleri.kaynak_modul == "gelen_fatura",
            CariHareketleri.kaynak_id.in_(fatura_ids),
            CariHareketleri.hareket_tipi == "ODEME",
            CariHareketleri.aktif.is_(True),
        )
        .group_by(CariHareketleri.kaynak_id)
    ).all()
    for kid, total in ch_rows:
        if kid is not None:
            ch_paid_map[int(kid)] = _q2(total)

    kb_paid_map: dict[int, Decimal] = {}
    kb_tbl = Base.metadata.tables.get("kasa_banka_hareketleri")
    if kb_tbl is not None:
        kb_conds = [
            kb_tbl.c.aktif.is_(True),
            kb_tbl.c.islem_turu == "ODEME",
            kb_tbl.c.aciklama.like("%(GF#%"),
        ]
        if firma_id is not None:
            kb_conds.append(kb_tbl.c.firma_id == firma_id)
        kb_rows = session.execute(
            select(
                kb_tbl.c.aciklama,
                func.coalesce(kb_tbl.c.cari_tutar, kb_tbl.c.tutar),
            ).where(*kb_conds)
        ).all()
        for aciklama_val, tutar_val in kb_rows:
            text = str(aciklama_val or "")
            idx = text.find("(GF#")
            if idx == -1:
                continue
            rest = text[idx + 4 :]
            end_idx = rest.find(")")
            if end_idx == -1:
                continue
            id_str = rest[:end_idx].strip()
            if not id_str.isdigit():
                continue
            fid_val = int(id_str)
            if fid_val in fatura_id_set:
                kb_paid_map[fid_val] = _q2(kb_paid_map.get(fid_val, Decimal("0.00")) + _q2(tutar_val))

    items: list[CashflowItem] = []
    for r in rows:
        fid = int(r["id"])
        toplam = _q2(r["genel_toplam"])
        odenen = max(
            _q2(ch_paid_map.get(fid, Decimal("0.00"))),
            _q2(kb_paid_map.get(fid, Decimal("0.00"))),
        )
        kalan = _q2(toplam - odenen)
        if kalan <= Decimal("0.00"):
            continue
        vade = r["vade_tarihi"] or r["fatura_tarihi"]
        if vade is None:
            continue
        pb = (r["para_birimi"] or "TRY").upper()
        aciklama = str(r.get("gider_tipi") or "")
        if odenen > Decimal("0.00"):
            ek = f"Kalan bakiye (Ödenen: {odenen} {pb} / Toplam: {toplam} {pb})"
            aciklama = f"{aciklama} • {ek}" if aciklama else ek
        items.append(
            CashflowItem(
                vade_tarihi=vade,
                yon="CIKIS",
                kaynak_turu="GELEN_FATURA",
                kaynak_etiketi="Gelen Fatura",
                belge_id=fid,
                belge_no=str(r["fatura_no"] or f"GF-{fid}"),
                cari_id=int(r["cari_id"]) if r["cari_id"] is not None else None,
                cari_unvan=str(r.get("cari_unvan") or "-"),
                para_birimi=pb,
                tutar=kalan,
                detay_url=f"/gelen-faturalar/{fid}",
                durum=str(r.get("durum") or "ONAYLANDI"),
                aciklama=aciklama,
            )
        )
    return items


def _collect_open_cek_senetler(
    session: Session,
    *,
    firma_id: int | None,
) -> list[CashflowItem]:
    """Portföyde veya bankada tahsilde olan alınan (giriş) ve verilen (çıkış) çek/senetleri toplar."""
    stmt = (
        select(CekSenetler, Cariler.unvan.label("cari_unvan"))
        .outerjoin(Cariler, CekSenetler.kesideci_cari_id == Cariler.id)
        .where(CekSenetler.durum.in_(OPEN_CEK_DURUMLARI))
    )
    if firma_id is not None:
        stmt = stmt.where(CekSenetler.firma_id == firma_id)

    items: list[CashflowItem] = []
    for cek, cari_unvan in session.execute(stmt).all():
        tutar = _q2(cek.tutar)
        if tutar <= Decimal("0.00") or cek.vade_tarihi is None:
            continue
        is_inflow = (cek.yon or "").upper() == "ALINAN"
        tur_lbl = "Çek" if (cek.evrak_turu or "CEK").upper() == "CEK" else "Senet"
        kaynak_etiketi = f"Alınan {tur_lbl}" if is_inflow else f"Verilen {tur_lbl}"
        items.append(
            CashflowItem(
                vade_tarihi=cek.vade_tarihi,
                yon="GIRIS" if is_inflow else "CIKIS",
                kaynak_turu="ALINAN_CEK_SENET" if is_inflow else "VERILEN_CEK_SENET",
                kaynak_etiketi=kaynak_etiketi,
                belge_id=cek.id,
                belge_no=cek.portfoy_no or cek.belge_no or f"CS-{cek.id}",
                cari_id=cek.kesideci_cari_id,
                cari_unvan=str(cari_unvan or "-"),
                para_birimi=(cek.para_birimi or "TRY").upper(),
                tutar=tutar,
                detay_url=f"/ceksenet/{cek.id}",
                durum=cek.durum_etiketi,
                aciklama=f"Evrak No: {cek.belge_no}" + (f" • {cek.banka_adi}" if cek.banka_adi else ""),
            )
        )
    return items


def _resolve_try_rate(
    session: Session,
    *,
    para_birimi: str,
    ref_date: date,
    explicit_kur: Any = None,
) -> Decimal | None:
    """Para biriminin TRY karşılığı kurunu döndürür; kur bulunamazsa sessiz fallback yerine None döner."""
    pb = (para_birimi or "TRY").strip().upper()
    if pb == "TRY":
        return Decimal("1.0000")
    if explicit_kur is not None and str(explicit_kur).strip() != "":
        try:
            k_dec = Decimal(str(explicit_kur)).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            if k_dec > Decimal("0.0000"):
                return k_dec
        except Exception:
            pass
    try:
        rate, _ = get_tcmb_rate_for_date(session, ref_date, pb, "satis")
        if rate is not None and rate > Decimal("0.0000"):
            return rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    except KurBulunamadiError:
        return None
    return None


def _convert_amount_to_currency(
    session: Session,
    *,
    amount: Decimal,
    source_pb: str,
    target_pb: str,
    ref_date: date,
    source_kur: Any = None,
    target_kur: Any = None,
) -> Decimal | None:
    """Tutarı mevcut kur dönüşüm mantığıyla hedef para birimine çevirir; kur eksikse None döndürür."""
    amt = _q2(amount)
    if amt == Decimal("0.00"):
        return Decimal("0.00")
    src = (source_pb or "TRY").strip().upper()
    dst = (target_pb or "TRY").strip().upper()
    if src == dst:
        return amt

    src_try = _resolve_try_rate(session, para_birimi=src, ref_date=ref_date, explicit_kur=source_kur)
    dst_try = _resolve_try_rate(session, para_birimi=dst, ref_date=ref_date, explicit_kur=target_kur)
    if src_try is None or dst_try is None or dst_try <= Decimal("0.0000"):
        return None
    try_amt = amt * src_try
    return (try_amt / dst_try).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _collect_confirmed_orders(
    session: Session,
    *,
    firma_id: int | None,
) -> list[CashflowItem]:
    """Kesinleşmiş açık sipariş/proforma beklenen kalan bakiyelerini (opsiyonel giriş) toplar.

    Çifte sayımı önlemek için siparişe bağlı onaylı satış faturaları ve bağlı cari avans
    tahsilatları siparişin `para_birimi` cinsine çevrilerek sipariş toplamından düşülür.
    Kur eksikse sessizce `0` veya `1.0000` kullanılmaz; uyarı notu eklenir.
    """
    sip_tbl = Base.metadata.tables.get("siparisler")
    cari_tbl = Base.metadata.tables.get("cariler")
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if sip_tbl is None:
        return []

    conds = [sip_tbl.c.durum.in_(CONFIRMED_ORDER_DURUMLARI)]
    if firma_id is not None:
        conds.append(sip_tbl.c.firma_id == firma_id)

    cols = [
        sip_tbl.c.id,
        sip_tbl.c.siparis_no,
        sip_tbl.c.belge_tipi,
        sip_tbl.c.durum,
        sip_tbl.c.cari_id,
        sip_tbl.c.siparis_tarihi,
        sip_tbl.c.tahmini_sevk_tarihi,
        sip_tbl.c.gecerlilik_tarihi,
        sip_tbl.c.para_birimi,
        sip_tbl.c.genel_toplam,
        sip_tbl.c.cari_borc_tutari,
    ]
    if "kur" in sip_tbl.c:
        cols.append(sip_tbl.c.kur)
    j = sip_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))

    rows = session.execute(select(*cols).select_from(j).where(*conds)).mappings().all()
    if not rows:
        return []

    sip_ids = [int(r["id"]) for r in rows]
    sip_meta: dict[int, dict[str, Any]] = {
        int(r["id"]): {
            "pb": (r["para_birimi"] or "USD").upper(),
            "kur": r.get("kur"),
            "tarih": r["siparis_tarihi"] or r["tahmini_sevk_tarihi"] or date.today(),
        }
        for r in rows
    }

    # Bağlı onaylı fatura toplamları (çifte sayımı önle, sipariş dövizine çevir)
    invoiced_map: dict[int, Decimal] = {}
    kur_uyarilari: dict[int, list[str]] = defaultdict(list)
    if ftr_tbl is not None:
        inv_cols = [
            ftr_tbl.c.siparis_id,
            ftr_tbl.c.genel_toplam,
            ftr_tbl.c.para_birimi,
            ftr_tbl.c.fatura_tarihi,
        ]
        if "kur" in ftr_tbl.c:
            inv_cols.append(ftr_tbl.c.kur)
        inv_rows = (
            session.execute(
                select(*inv_cols).where(
                    ftr_tbl.c.siparis_id.in_(sip_ids),
                    ftr_tbl.c.durum == "ONAYLANDI",
                )
            )
            .mappings()
            .all()
        )
        for ir in inv_rows:
            sid_raw = ir["siparis_id"]
            if sid_raw is None:
                continue
            sid = int(sid_raw)
            meta = sip_meta.get(sid)
            if meta is None:
                continue
            f_amt = _q2(ir["genel_toplam"])
            f_pb = (ir["para_birimi"] or meta["pb"]).upper()
            f_date = ir["fatura_tarihi"] or meta["tarih"]
            converted = _convert_amount_to_currency(
                session,
                amount=f_amt,
                source_pb=f_pb,
                target_pb=meta["pb"],
                ref_date=f_date,
                source_kur=ir.get("kur"),
                target_kur=meta["kur"],
            )
            if converted is None:
                kur_uyarilari[sid].append(
                    f"Eksik kur: {f_amt} {f_pb} fatura {meta['pb']} cinsine çevrilemedi"
                )
                continue
            invoiced_map[sid] = _q2(invoiced_map.get(sid, Decimal("0.00")) + converted)

    # Siparişe bağlı avans / ön tahsilat toplamları (faturaya bağlı olmayanlar, sipariş dövizine çevir)
    advance_map: dict[int, Decimal] = {}
    adv_rows = session.execute(
        select(
            CariHareketleri.bagli_siparis_id,
            CariHareketleri.alacak,
            CariHareketleri.para_birimi,
            CariHareketleri.uygulanan_kur,
            CariHareketleri.kur_degeri,
            CariHareketleri.tarih,
        ).where(
            CariHareketleri.bagli_siparis_id.in_(sip_ids),
            CariHareketleri.bagli_fatura_id.is_(None),
            CariHareketleri.aktif.is_(True),
            CariHareketleri.alacak > Decimal("0.00"),
        )
    ).all()
    for sid_raw, alacak_val, ch_pb_val, uyg_kur, kur_deg, ch_tarih in adv_rows:
        if sid_raw is None:
            continue
        sid = int(sid_raw)
        meta = sip_meta.get(sid)
        if meta is None:
            continue
        a_amt = _q2(alacak_val)
        a_pb = (ch_pb_val or meta["pb"]).upper()
        a_date = ch_tarih or meta["tarih"]
        src_kur = uyg_kur if uyg_kur is not None and Decimal(uyg_kur) > Decimal("0.0000") else None
        if src_kur is None and kur_deg is not None and Decimal(kur_deg) > Decimal("0.0000"):
            if a_pb != "TRY" and a_pb != meta["pb"]:
                src_kur = kur_deg
        converted = _convert_amount_to_currency(
            session,
            amount=a_amt,
            source_pb=a_pb,
            target_pb=meta["pb"],
            ref_date=a_date,
            source_kur=src_kur,
            target_kur=meta["kur"],
        )
        if converted is None:
            kur_uyarilari[sid].append(
                f"Eksik kur: {a_amt} {a_pb} avans {meta['pb']} cinsine çevrilemedi"
            )
            continue
        advance_map[sid] = _q2(advance_map.get(sid, Decimal("0.00")) + converted)

    items: list[CashflowItem] = []
    for r in rows:
        sid = int(r["id"])
        baz = _q2(r["cari_borc_tutari"])
        if baz <= Decimal("0.00"):
            baz = _q2(r["genel_toplam"])
        deducted = _q2(invoiced_map.get(sid, Decimal("0.00")) + advance_map.get(sid, Decimal("0.00")))
        kalan = _q2(baz - deducted)
        if kalan <= Decimal("0.00"):
            continue
        vade = r["tahmini_sevk_tarihi"] or r["gecerlilik_tarihi"] or r["siparis_tarihi"]
        if vade is None:
            continue
        pb = (r["para_birimi"] or "USD").upper()
        belge_tipi = str(r.get("belge_tipi") or "SİPARİŞ")
        aciklama = f"{belge_tipi} • Kalan beklenen bakiye"
        if kur_uyarilari.get(sid):
            aciklama += " • UYARI: " + "; ".join(kur_uyarilari[sid])
        items.append(
            CashflowItem(
                vade_tarihi=vade,
                yon="GIRIS",
                kaynak_turu="SIPARIS",
                kaynak_etiketi="Sipariş / Proforma",
                belge_id=sid,
                belge_no=str(r["siparis_no"] or f"SIP-{sid}"),
                cari_id=int(r["cari_id"]) if r["cari_id"] is not None else None,
                cari_unvan=str(r.get("cari_unvan") or "-"),
                para_birimi=pb,
                tutar=kalan,
                detay_url=f"/siparis/{sid}",
                durum=str(r.get("durum") or "ONAYLANDI"),
                aciklama=aciklama,
            )
        )
    return items


def _collect_sabit_giderler(
    session: Session,
    *,
    firma_id: int | None,
    start_d: date,
    end_d: date,
) -> list[CashflowItem]:
    """Aktif sabit giderleri seçili tarih aralığındaki her ayın ödeme gününe projekte eder."""
    stmt = select(SabitGiderler).where(SabitGiderler.aktif.is_(True))
    if firma_id is not None:
        stmt = stmt.where(SabitGiderler.firma_id == firma_id)
    stmt = stmt.order_by(SabitGiderler.odeme_gunu.asc(), SabitGiderler.id.asc())

    giderler = session.scalars(stmt).all()
    if not giderler or end_d < start_d:
        return []

    # Dönem içindeki (yıl, ay) çiftlerini sırayla üret
    months: list[tuple[int, int]] = []
    cur_y, cur_m = start_d.year, start_d.month
    end_ym = (end_d.year, end_d.month)
    while (cur_y, cur_m) <= end_ym:
        months.append((cur_y, cur_m))
        if cur_m == 12:
            cur_y += 1
            cur_m = 1
        else:
            cur_m += 1
        if len(months) >= 36:
            break

    items: list[CashflowItem] = []
    for sg in giderler:
        tutar = _q2(sg.tutar)
        if tutar <= Decimal("0.00"):
            continue
        pb = (sg.para_birimi or "TRY").upper()
        gun = max(1, min(31, int(sg.odeme_gunu or 1)))
        for y, m in months:
            last_day = calendar.monthrange(y, m)[1]
            occ_date = date(y, m, min(gun, last_day))
            if occ_date < start_d or occ_date > end_d:
                continue
            aciklama_parcalari = [sg.kategori_etiketi, f"Her ayın {gun}. günü"]
            if sg.aciklama:
                aciklama_parcalari.append(sg.aciklama)
            items.append(
                CashflowItem(
                    vade_tarihi=occ_date,
                    yon="CIKIS",
                    kaynak_turu="SABIT_GIDER",
                    kaynak_etiketi="Sabit Gider",
                    belge_id=sg.id,
                    belge_no=f"SG-{sg.id}-{y}{m:02d}",
                    cari_id=None,
                    cari_unvan=sg.ad,
                    para_birimi=pb,
                    tutar=tutar,
                    detay_url="/finans/sabit-giderler",
                    durum="SABİT GİDER",
                    aciklama=" • ".join(aciklama_parcalari),
                )
            )
    return items


def _collect_nakit_plan_kalemleri(
    session: Session,
    *,
    firma_id: int | None,
) -> list[CashflowItem]:
    """Henüz gerçekleşmemiş (gerceklesti=False) manuel nakit plan kalemlerini toplar."""
    stmt = select(NakitPlanKalemleri).where(NakitPlanKalemleri.gerceklesti.is_(False))
    if firma_id is not None:
        stmt = stmt.where(NakitPlanKalemleri.firma_id == firma_id)
    stmt = stmt.order_by(NakitPlanKalemleri.tarih.asc(), NakitPlanKalemleri.id.asc())

    items: list[CashflowItem] = []
    for np in session.scalars(stmt).all():
        tutar = _q2(np.tutar)
        if tutar <= Decimal("0.00") or np.tarih is None:
            continue
        yon = (np.yon or "CIKIS").upper()
        if yon not in ("GIRIS", "CIKIS"):
            yon = "CIKIS"
        pb = (np.para_birimi or "TRY").upper()
        items.append(
            CashflowItem(
                vade_tarihi=np.tarih,
                yon=yon,
                kaynak_turu="NAKIT_PLAN",
                kaynak_etiketi="Nakit Planı (Giriş)" if yon == "GIRIS" else "Nakit Planı (Çıkış)",
                belge_id=np.id,
                belge_no=f"NP-{np.id}",
                cari_id=None,
                cari_unvan=np.aciklama,
                para_birimi=pb,
                tutar=tutar,
                detay_url="/finans/nakit-plan",
                durum="PLANLANDI",
                aciklama=np.aciklama,
            )
        )
    return items


def _build_consolidated_try_summary(
    session: Session,
    *,
    currency_summary: list[dict[str, Any]],
    ref_today: date,
) -> dict[str, Any]:
    """Döviz bazlı özeti güncel TCMB Döviz Satış kurlarıyla konsolide TL karşılığına çevirir.

    - Önce ``get_tcmb_rate_for_date`` (en fazla 10 gün geriye) denenir.
    - Bulunamazsa veritabanındaki ``ref_today`` ve öncesi en son ``DovizKurlari`` kaydına
      fallback yapılır ve kullanıcıya açıkça not düşülür.
    - Hiç kur kaydı yoksa ilgili döviz sessizce 0 olarak kabul edilmez; ``eksik_kurlar``
      listesine eklenir ve ``uyari`` mesajı üretilir.
    """
    kurlar: dict[str, Decimal | None] = {}
    kur_tarihleri: dict[str, date | None] = {}
    eksik_kurlar: list[str] = []
    eski_kurlar: list[str] = []
    dahil_pbs: list[str] = []
    kaynak_notlari: list[str] = []
    en_guncel_tarih: date | None = None

    acilis_try = Decimal("0.00")
    giris_try = Decimal("0.00")
    cikis_try = Decimal("0.00")

    latest_fallback_row: DovizKurlari | None = None
    latest_fallback_loaded = False

    for cs in currency_summary:
        pb = str(cs["para_birimi"]).upper()
        bas = _q2(cs["baslangic"])
        gir = _q2(cs["giris"])
        cik = _q2(cs["cikis"])

        if pb == "TRY":
            rate: Decimal | None = Decimal("1.0000")
            kur_tarihi: date | None = ref_today
            kurlar[pb] = rate
            kur_tarihleri[pb] = kur_tarihi
            dahil_pbs.append(pb)
        else:
            rate = None
            kur_tarihi = None
            try:
                rate, kur_tarihi = get_tcmb_rate_for_date(session, ref_today, pb, "satis")
                kaynak_notlari.append(f"{pb}: TCMB Döviz Satış ({format_tr_date(kur_tarihi)})")
            except KurBulunamadiError:
                if pb in ("USD", "EUR"):
                    if not latest_fallback_loaded:
                        latest_fallback_row = session.scalar(
                            select(DovizKurlari)
                            .where(DovizKurlari.tarih <= ref_today)
                            .order_by(DovizKurlari.tarih.desc())
                            .limit(1)
                        )
                        latest_fallback_loaded = True
                    if latest_fallback_row is not None:
                        raw = getattr(latest_fallback_row, f"{pb.lower()}_satis", None)
                        if raw is not None and Decimal(raw) > Decimal("0"):
                            rate = Decimal(raw).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
                            kur_tarihi = latest_fallback_row.tarih
                            eski_kurlar.append(pb)
                            kaynak_notlari.append(
                                f"{pb}: TCMB son kayıt ({format_tr_date(kur_tarihi)})"
                            )

            kurlar[pb] = rate
            kur_tarihleri[pb] = kur_tarihi
            if rate is None:
                eksik_kurlar.append(pb)
                continue
            dahil_pbs.append(pb)
            if kur_tarihi is not None and (en_guncel_tarih is None or kur_tarihi > en_guncel_tarih):
                en_guncel_tarih = kur_tarihi

        acilis_try = _q2(acilis_try + _q2(bas * rate))
        giris_try = _q2(giris_try + _q2(gir * rate))
        cikis_try = _q2(cikis_try + _q2(cik * rate))

    net_try = _q2(giris_try - cikis_try)
    kapanis_try = _q2(acilis_try + net_try)

    uyari_parcalari: list[str] = []
    if eksik_kurlar:
        uyari_parcalari.append(
            f"{', '.join(eksik_kurlar)} için TCMB kuru bulunamadı; konsolide TL toplamına dahil edilmedi."
        )
    if eski_kurlar:
        uyari_parcalari.append(
            f"{', '.join(eski_kurlar)} için 10 günden eski son kayıtlı TCMB kuru kullanıldı."
        )

    if kaynak_notlari:
        kur_kaynagi = " • ".join(kaynak_notlari)
    elif eksik_kurlar:
        kur_kaynagi = "TCMB kuru bulunamadı"
    else:
        kur_kaynagi = "Baz döviz (TRY)"

    return {
        "acilis": acilis_try,
        "donem_giris": giris_try,
        "donem_cikis": cikis_try,
        "net": net_try,
        "kapanis": kapanis_try,
        "kurlar": kurlar,
        "kur_tarihleri": kur_tarihleri,
        "kur_tarihi": en_guncel_tarih,
        "kur_kaynagi": kur_kaynagi,
        "eksik_kurlar": eksik_kurlar,
        "eski_kurlar": eski_kurlar,
        "tam_konsolide": not eksik_kurlar,
        "uyari": " ".join(uyari_parcalari) if uyari_parcalari else None,
        "dahil_edilen_para_birimleri": dahil_pbs,
    }


def _build_calendar_months(
    start_d: date,
    end_d: date,
    daily_map: dict[date, dict[str, Any]],
    today: date,
) -> list[dict[str, Any]]:
    """Seçili tarih aralığını kapsayan aylar için 7 sütunlu (Pzt–Paz) takvim verisi üretir."""
    months: list[dict[str, Any]] = []
    cur_y, cur_m = start_d.year, start_d.month
    end_ym = (end_d.year, end_d.month)
    cal = calendar.Calendar(firstweekday=0)

    while (cur_y, cur_m) <= end_ym:
        weeks: list[list[dict[str, Any]]] = []
        for week in cal.monthdatescalendar(cur_y, cur_m):
            week_cells: list[dict[str, Any]] = []
            for d in week:
                in_month = d.month == cur_m
                in_range = start_d <= d <= end_d
                day_info = daily_map.get(d) if in_range else None
                week_cells.append(
                    {
                        "date": d,
                        "day": d.day,
                        "in_month": in_month,
                        "in_range": in_range,
                        "is_today": d == today,
                        "has_items": day_info is not None,
                        "eksi_uyari": bool(day_info["eksi_uyari"]) if day_info else False,
                        "giris": day_info["giris"] if day_info else {},
                        "cikis": day_info["cikis"] if day_info else {},
                        "kumulatif": day_info["kumulatif"] if day_info else {},
                        "kalemler": day_info["kalemler"] if day_info else [],
                    }
                )
            weeks.append(week_cells)
        months.append(
            {
                "year": cur_y,
                "month": cur_m,
                "label": f"{TR_MONTH_NAMES[cur_m]} {cur_y}",
                "weeks": weeks,
            }
        )
        if cur_m == 12:
            cur_y += 1
            cur_m = 1
        else:
            cur_m += 1
        # Aşırı geniş özel aralıklarda (ör. 24+ ay) takvim render'ını sınırla
        if len(months) >= 12:
            break
    return months


def build_cashflow_projection(
    session: Session,
    *,
    firma_id: int | None,
    ufuk: str = "30",
    baslangic_str: str = "",
    bitis_str: str = "",
    para_birimi: str = "",
    siparis_dahil: bool = False,
    gorunum: str = "gunluk",
    today: date | None = None,
) -> dict[str, Any]:
    """Nakit Akışı & Vade Projeksiyonu verisini salt-okunur ve kesin Decimal olarak hesaplar."""
    ref_today = today or date.today()
    resolved_ufuk, start_d, end_d = resolve_horizon_dates(
        ufuk=ufuk,
        baslangic_str=baslangic_str,
        bitis_str=bitis_str,
        today=ref_today,
    )
    selected_pb = (para_birimi or "").strip().upper()
    if selected_pb not in PARA_BIRIMLERI:
        selected_pb = ""
    active_currencies: tuple[str, ...] = (selected_pb,) if selected_pb else PARA_BIRIMLERI

    resolved_view = (gorunum or "gunluk").strip().lower()
    if resolved_view not in VIEW_MODES:
        resolved_view = "gunluk"

    opening_all, kmh_all, accounts = _load_opening_balances(session, firma_id=firma_id)
    if selected_pb:
        accounts = [a for a in accounts if a["para_birimi"] == selected_pb]

    all_items: list[CashflowItem] = []
    all_items.extend(_collect_open_sales_invoices(session, firma_id=firma_id))
    all_items.extend(_collect_open_cek_senetler(session, firma_id=firma_id))
    all_items.extend(_collect_open_gelen_faturalar(session, firma_id=firma_id))
    all_items.extend(
        _collect_sabit_giderler(
            session,
            firma_id=firma_id,
            start_d=start_d,
            end_d=end_d,
        )
    )
    all_items.extend(_collect_nakit_plan_kalemleri(session, firma_id=firma_id))
    if siparis_dahil:
        all_items.extend(_collect_confirmed_orders(session, firma_id=firma_id))

    if selected_pb:
        all_items = [it for it in all_items if it.para_birimi == selected_pb]

    # Dönem içi ve vadesi geçmiş ayrımı
    overdue_items: list[CashflowItem] = []
    period_items: list[CashflowItem] = []
    for it in all_items:
        if it.vade_tarihi < start_d:
            it.vadesi_gecmis = True
            overdue_items.append(it)
        elif start_d <= it.vade_tarihi <= end_d:
            it.vadesi_gecmis = it.vade_tarihi < ref_today
            period_items.append(it)

    overdue_items.sort(key=lambda x: (x.vade_tarihi, 0 if x.yon == "GIRIS" else 1, x.belge_no))
    period_items.sort(key=lambda x: (x.vade_tarihi, 0 if x.yon == "GIRIS" else 1, x.belge_no))

    # Vadesi geçmiş özetleri
    overdue_giris: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
    overdue_cikis: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
    for it in overdue_items:
        if it.para_birimi not in overdue_giris:
            continue
        if it.yon == "GIRIS":
            overdue_giris[it.para_birimi] = _q2(overdue_giris[it.para_birimi] + it.tutar)
        else:
            overdue_cikis[it.para_birimi] = _q2(overdue_cikis[it.para_birimi] + it.tutar)

    # Günlük gruplama ve yürüyen bakiye (running balance) hesabı
    items_by_date: dict[date, list[CashflowItem]] = defaultdict(list)
    for it in period_items:
        items_by_date[it.vade_tarihi].append(it)

    running: dict[str, Decimal] = {
        pb: _q2(opening_all.get(pb, Decimal("0.00"))) for pb in active_currencies
    }
    period_giris: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
    period_cikis: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
    min_balance: dict[str, Decimal] = {pb: running[pb] for pb in active_currencies}
    first_negative_date: dict[str, date | None] = {pb: None for pb in active_currencies}
    negative_days_by_pb: dict[str, int] = {pb: 0 for pb in active_currencies}

    daily_rows: list[dict[str, Any]] = []
    daily_map: dict[date, dict[str, Any]] = {}
    negative_days_list: list[dict[str, Any]] = []

    for day_date in sorted(items_by_date.keys()):
        day_items = items_by_date[day_date]
        day_giris: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
        day_cikis: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}

        for it in day_items:
            pb = it.para_birimi
            if pb not in day_giris:
                continue
            if it.yon == "GIRIS":
                day_giris[pb] = _q2(day_giris[pb] + it.tutar)
                period_giris[pb] = _q2(period_giris[pb] + it.tutar)
            else:
                day_cikis[pb] = _q2(day_cikis[pb] + it.tutar)
                period_cikis[pb] = _q2(period_cikis[pb] + it.tutar)

        day_net: dict[str, Decimal] = {}
        day_kumulatif: dict[str, Decimal] = {}
        eksi_pbs: list[str] = []

        for pb in active_currencies:
            net_v = _q2(day_giris[pb] - day_cikis[pb])
            day_net[pb] = net_v
            running[pb] = _q2(running[pb] + net_v)
            day_kumulatif[pb] = running[pb]
            if running[pb] < min_balance[pb]:
                min_balance[pb] = running[pb]
            if running[pb] < Decimal("0.00"):
                eksi_pbs.append(pb)
                negative_days_by_pb[pb] += 1
                if first_negative_date[pb] is None:
                    first_negative_date[pb] = day_date

        day_entry = {
            "tarih": day_date,
            "tarih_str": format_tr_date(day_date),
            "gun_adi": TR_WEEKDAYS_SHORT[day_date.weekday()],
            "kalemler": day_items,
            "giris": day_giris,
            "cikis": day_cikis,
            "net": day_net,
            "kumulatif": day_kumulatif,
            "eksi_uyari": bool(eksi_pbs),
            "eksi_pbs": eksi_pbs,
        }
        daily_rows.append(day_entry)
        daily_map[day_date] = day_entry
        if eksi_pbs:
            negative_days_list.append(
                {
                    "tarih": day_date,
                    "tarih_str": format_tr_date(day_date),
                    "eksi_pbs": eksi_pbs,
                    "bakiyeler": {pb: day_kumulatif[pb] for pb in eksi_pbs},
                }
            )

    # Haftalık özet (Pazartesi–Pazar)
    weekly_map: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for drow in daily_rows:
        d = drow["tarih"]
        week_start = d - timedelta(days=d.weekday())
        weekly_map[week_start].append(drow)

    weekly_rows: list[dict[str, Any]] = []
    for w_start in sorted(weekly_map.keys()):
        w_days = weekly_map[w_start]
        w_end = w_start + timedelta(days=6)
        w_giris: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
        w_cikis: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
        w_net: dict[str, Decimal] = {pb: Decimal("0.00") for pb in active_currencies}
        w_items: list[CashflowItem] = []
        w_eksi_pbs: set[str] = set()
        for drow in w_days:
            w_items.extend(drow["kalemler"])
            for pb in active_currencies:
                w_giris[pb] = _q2(w_giris[pb] + drow["giris"][pb])
                w_cikis[pb] = _q2(w_cikis[pb] + drow["cikis"][pb])
                w_net[pb] = _q2(w_net[pb] + drow["net"][pb])
            w_eksi_pbs.update(drow["eksi_pbs"])
        last_day_kum = w_days[-1]["kumulatif"]
        iso_year, iso_week, _ = w_start.isocalendar()
        weekly_rows.append(
            {
                "hafta_no": f"{iso_year}-H{iso_week:02d}",
                "baslangic": w_start,
                "bitis": w_end,
                "aralik_str": f"{format_tr_date(w_start)} – {format_tr_date(w_end)}",
                "kalemler": w_items,
                "item_count": len(w_items),
                "giris": w_giris,
                "cikis": w_cikis,
                "net": w_net,
                "kumulatif": last_day_kum,
                "eksi_uyari": bool(w_eksi_pbs),
                "eksi_pbs": sorted(w_eksi_pbs),
            }
        )

    # Döviz bazlı KPI özet sözlüğü
    currency_summary: list[dict[str, Any]] = []
    for pb in active_currencies:
        bas = _q2(opening_all.get(pb, Decimal("0.00")))
        gir = period_giris[pb]
        cik = period_cikis[pb]
        net_deg = _q2(gir - cik)
        proj = _q2(bas + net_deg)
        currency_summary.append(
            {
                "para_birimi": pb,
                "baslangic": bas,
                "kmh_limiti": _q2(kmh_all.get(pb, Decimal("0.00"))),
                "giris": gir,
                "cikis": cik,
                "net_degisim": net_deg,
                "projeksiyon": proj,
                "min_bakiye": min_balance[pb],
                "eksi_gun_sayisi": negative_days_by_pb[pb],
                "ilk_eksi_tarih": first_negative_date[pb],
                "eksi_uyari": proj < Decimal("0.00") or negative_days_by_pb[pb] > 0,
            }
        )

    # Düz satır listesi (Excel dışa aktarma ve tekil belge inceleme için yürüyen bakiyeli)
    flat_rows: list[dict[str, Any]] = []
    item_running: dict[str, Decimal] = {
        pb: _q2(opening_all.get(pb, Decimal("0.00"))) for pb in active_currencies
    }
    for it in period_items:
        pb = it.para_birimi
        delta = it.tutar if it.yon == "GIRIS" else -it.tutar
        if pb in item_running:
            item_running[pb] = _q2(item_running[pb] + delta)
            kum_val = item_running[pb]
        else:
            kum_val = delta
        flat_rows.append(
            {
                "item": it,
                "giris": it.tutar if it.yon == "GIRIS" else Decimal("0.00"),
                "cikis": it.tutar if it.yon == "CIKIS" else Decimal("0.00"),
                "kumulatif": kum_val,
                "eksi_uyari": kum_val < Decimal("0.00"),
            }
        )

    calendar_months = _build_calendar_months(start_d, end_d, daily_map, ref_today)
    konsolide_try = _build_consolidated_try_summary(
        session,
        currency_summary=currency_summary,
        ref_today=ref_today,
    )

    return {
        "today": ref_today,
        "ufuk": resolved_ufuk,
        "baslangic": start_d,
        "bitis": end_d,
        "para_birimi": selected_pb,
        "active_currencies": active_currencies,
        "siparis_dahil": bool(siparis_dahil),
        "gorunum": resolved_view,
        "accounts": accounts,
        "opening_balances": {pb: _q2(opening_all.get(pb, Decimal("0.00"))) for pb in active_currencies},
        "period_giris": period_giris,
        "period_cikis": period_cikis,
        "currency_summary": currency_summary,
        "konsolide_try": konsolide_try,
        "daily_rows": daily_rows,
        "weekly_rows": weekly_rows,
        "flat_rows": flat_rows,
        "period_items": period_items,
        "overdue_items": overdue_items,
        "overdue_giris": overdue_giris,
        "overdue_cikis": overdue_cikis,
        "negative_days": negative_days_list,
        "has_negative_warning": bool(negative_days_list)
        or any(cs["projeksiyon"] < Decimal("0.00") for cs in currency_summary),
        "calendar_months": calendar_months,
        "weekdays_short": TR_WEEKDAYS_SHORT,
    }


def count_upcoming_cashflow_items(
    session: Session,
    *,
    firma_id: int | None,
    days: int = 30,
    today: date | None = None,
) -> int:
    """Hub kart sayacı için önümüzdeki N gün içinde vadesi gelen açık nakit akışı kalemi sayısını döndürür."""
    ref_today = today or date.today()
    end_d = ref_today + timedelta(days=days)
    items: list[CashflowItem] = []
    items.extend(_collect_open_sales_invoices(session, firma_id=firma_id))
    items.extend(_collect_open_cek_senetler(session, firma_id=firma_id))
    items.extend(_collect_open_gelen_faturalar(session, firma_id=firma_id))
    items.extend(
        _collect_sabit_giderler(
            session,
            firma_id=firma_id,
            start_d=ref_today,
            end_d=end_d,
        )
    )
    items.extend(_collect_nakit_plan_kalemleri(session, firma_id=firma_id))
    return sum(1 for it in items if ref_today <= it.vade_tarihi <= end_d)
