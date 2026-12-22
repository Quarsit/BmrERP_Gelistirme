"""Gümrük Çıkış Beyannamesi (GÇB) çekirdek yardımcı ve çapraz modül köprü fonksiyonları.

Modüller arası cross-module import yasağına uygun olarak `faturalar`, `siparisler` ve
`sevkiyatlar` tablolarına `Base.metadata.tables` üzerinden erişir; tüm kur ve TL tutar
hesaplamalarını kesin `Decimal` hassasiyetinde yürütür.
"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from core.database import Base
from core.models import MONEY_QUANT, RATE_QUANT, GcbKayitlari
from core.tcmb import get_tcmb_rate_for_date

IHRAC_KAYITLI_EK_SURE_GUN = 90


def _q2(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _q4(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.0000")
    if isinstance(val, Decimal):
        return val.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)


def get_company_gcb(
    session: Session,
    gcb_id: int | None,
    firma_id: int | None,
) -> GcbKayitlari | None:
    """Belirtilen GÇB kaydını firma izolasyonunu doğrulayarak döndürür."""
    if not gcb_id:
        return None
    gcb = session.get(GcbKayitlari, int(gcb_id))
    if gcb is None:
        return None
    if firma_id is not None and gcb.firma_id != firma_id:
        return None
    return gcb


def list_company_gcb_records(
    session: Session,
    firma_id: int | None,
    *,
    limit: int = 300,
) -> list[GcbKayitlari]:
    """Fatura ve sevkiyat seçim kutuları için aktif firmaya ait GÇB kayıtlarını listeler."""
    stmt = select(GcbKayitlari)
    if firma_id is not None:
        stmt = stmt.where(GcbKayitlari.firma_id == firma_id)
    stmt = stmt.order_by(
        desc(GcbKayitlari.tescil_tarihi),
        desc(GcbKayitlari.id),
    ).limit(limit)
    return list(session.scalars(stmt).all())


def resolve_gcb_kapanis_kuru(
    session: Session,
    fiili_ihrac_tarihi: date,
    doviz: str,
) -> tuple[Decimal, date]:
    """Fiili ihraç (kapanış/intaç) tarihindeki TCMB Döviz Alış Kurunu 4 ondalık Decimal döndürür.

    Kur bulunamazsa `KurBulunamadiError` fırlatır; yabancı para için asla `1.0` döndürmez.
    """
    pb = (doviz or "USD").strip().upper()
    kur, kur_tarihi = get_tcmb_rate_for_date(session, fiili_ihrac_tarihi, pb, "alis")
    return _q4(kur), kur_tarihi


def compute_ihrac_kayitli_sure_bilgisi(
    fatura_tarihi: date,
    *,
    fiili_ihrac_tarihi: date | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """3065/11-1c İhraç Kayıtlı faturalar için 3 aylık (90 gün + 90 gün ek süre) yasal süre bilgisini üretir.

    Mevzuat gereği 3 aylık süre, faturanın düzenlendiği ayı izleyen ayın başından itibaren başlar
    ve 3. ayın sonunda biter. Paket 3'te tamamlanacak 90+90 sayaç uyarısı için veri altyapısını sunar.
    """
    ref_today = today or date.today()
    # Fatura tarihini izleyen 3. takvim ayının son günü
    total_months = (fatura_tarihi.year * 12 + (fatura_tarihi.month - 1)) + 3
    end_year = total_months // 12
    end_month = (total_months % 12) + 1
    end_day = calendar.monthrange(end_year, end_month)[1]
    yasal_son_tarih = date(end_year, end_month, end_day)

    if fiili_ihrac_tarihi is not None:
        zamaninda = fiili_ihrac_tarihi <= yasal_son_tarih
        return {
            "kapandi_mi": True,
            "fiili_ihrac_tarihi": fiili_ihrac_tarihi,
            "yasal_son_tarih": yasal_son_tarih,
            "kalan_gun": 0,
            "gecen_gun": (fiili_ihrac_tarihi - fatura_tarihi).days,
            "ek_sure_hakki_gun": IHRAC_KAYITLI_EK_SURE_GUN,
            "zamaninda_kapandi": zamaninda,
            "durum": "KAPANDI" if zamaninda else "GECIKMELI_KAPANDI",
        }

    kalan_gun = (yasal_son_tarih - ref_today).days
    gecen_gun = max(0, (ref_today - fatura_tarihi).days)
    if kalan_gun < 0:
        durum = "SURESI_GECTI"
    elif kalan_gun <= 15:
        durum = "KRITIK"
    else:
        durum = "BEKLIYOR"

    return {
        "kapandi_mi": False,
        "fiili_ihrac_tarihi": None,
        "yasal_son_tarih": yasal_son_tarih,
        "kalan_gun": kalan_gun,
        "gecen_gun": gecen_gun,
        "ek_sure_hakki_gun": IHRAC_KAYITLI_EK_SURE_GUN,
        "zamaninda_kapandi": None,
        "durum": durum,
    }


def calculate_invoice_gcb_kur_farki_info(
    *,
    doviz_tutari: Decimal,
    fatura_para_birimi: str,
    fatura_kuru: Decimal,
    gcb_doviz: str | None,
    gcb_kapanis_kuru: Decimal | None,
) -> dict[str, Any]:
    """Fatura kesim kuru ile GÇB kapanış kuru arasındaki bilgi amaçlı TL farkını hesaplar.

    Geçmiş fatura veya cari hareket kaydını değiştirmez.
    """
    pb = (fatura_para_birimi or "USD").strip().upper()
    tutar = _q2(doviz_tutari)
    kesim_kuru = Decimal("1.0000") if pb == "TRY" else _q4(fatura_kuru)
    kesim_tl = tutar if pb == "TRY" else _q2(tutar * kesim_kuru)

    if pb == "TRY" or gcb_kapanis_kuru is None:
        return {
            "hesaplandi": False,
            "kesim_kuru": kesim_kuru,
            "kesim_tl": kesim_tl,
            "kapanis_kuru": _q4(gcb_kapanis_kuru) if gcb_kapanis_kuru is not None else None,
            "kapanis_tl": None,
            "fark_tl": Decimal("0.00"),
            "fark_var": False,
        }

    if gcb_doviz and gcb_doviz.strip().upper() != pb:
        return {
            "hesaplandi": False,
            "kesim_kuru": kesim_kuru,
            "kesim_tl": kesim_tl,
            "kapanis_kuru": _q4(gcb_kapanis_kuru),
            "kapanis_tl": None,
            "fark_tl": Decimal("0.00"),
            "fark_var": False,
            "uyumsuz_doviz": True,
        }

    kapanis_kuru = _q4(gcb_kapanis_kuru)
    kapanis_tl = _q2(tutar * kapanis_kuru)
    fark_tl = _q2(kapanis_tl - kesim_tl)
    return {
        "hesaplandi": True,
        "kesim_kuru": kesim_kuru,
        "kesim_tl": kesim_tl,
        "kapanis_kuru": kapanis_kuru,
        "kapanis_tl": kapanis_tl,
        "fark_tl": fark_tl,
        "fark_var": fark_tl != Decimal("0.00"),
    }


def list_linked_invoices_for_gcb(
    session: Session,
    gcb: GcbKayitlari,
) -> dict[str, Any]:
    """Bir GÇB'ye bağlı faturaları ve toplam bilgi amaçlı TL kur farkını döndürür."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    sip_tbl = Base.metadata.tables.get("siparisler")
    if ftr_tbl is None:
        return {
            "rows": [],
            "toplam_doviz": Decimal("0.00"),
            "toplam_kesim_tl": Decimal("0.00"),
            "toplam_kapanis_tl": Decimal("0.00"),
            "toplam_kur_farki_tl": Decimal("0.00"),
            "kur_farki_var": False,
        }

    cols = [
        ftr_tbl.c.id,
        ftr_tbl.c.fatura_no,
        ftr_tbl.c.fatura_tipi,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.kur,
        ftr_tbl.c.kur_turu,
        ftr_tbl.c.ara_toplam,
        ftr_tbl.c.kdv_tutari,
        ftr_tbl.c.genel_toplam,
        ftr_tbl.c.durum,
        ftr_tbl.c.siparis_id,
    ]
    join_from = ftr_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, ftr_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    if sip_tbl is not None:
        join_from = join_from.outerjoin(sip_tbl, ftr_tbl.c.siparis_id == sip_tbl.c.id)
        cols.append(sip_tbl.c.satis_turu.label("siparis_satis_turu"))

    db_rows = (
        session.execute(
            select(*cols)
            .select_from(join_from)
            .where(
                ftr_tbl.c.firma_id == gcb.firma_id,
                ftr_tbl.c.gcb_id == gcb.id,
            )
            .order_by(desc(ftr_tbl.c.fatura_tarihi), desc(ftr_tbl.c.id))
        )
        .mappings()
        .all()
    )

    enriched: list[dict[str, Any]] = []
    toplam_doviz = Decimal("0.00")
    toplam_kesim_tl = Decimal("0.00")
    toplam_kapanis_tl = Decimal("0.00")
    toplam_fark_tl = Decimal("0.00")
    any_fark = False

    for r in db_rows:
        ftip = (r["fatura_tipi"] or "").upper()
        sip_st = (r.get("siparis_satis_turu") or "").upper()
        ihrac_kayitli = ftip == "SATIS_IHRAC_KAYITLI" or sip_st == "IHRAC_KAYITLI"
        matrah_doviz = _q2(r["ara_toplam"])
        kf = calculate_invoice_gcb_kur_farki_info(
            doviz_tutari=matrah_doviz,
            fatura_para_birimi=r["para_birimi"],
            fatura_kuru=_q4(r["kur"]),
            gcb_doviz=gcb.doviz,
            gcb_kapanis_kuru=gcb.kapanis_kuru,
        )
        if r["durum"] != "İPTAL":
            if (r["para_birimi"] or "").upper() == (gcb.doviz or "").upper():
                toplam_doviz = _q2(toplam_doviz + matrah_doviz)
            toplam_kesim_tl = _q2(toplam_kesim_tl + kf["kesim_tl"])
            if kf["kapanis_tl"] is not None:
                toplam_kapanis_tl = _q2(toplam_kapanis_tl + kf["kapanis_tl"])
            if kf["hesaplandi"]:
                toplam_fark_tl = _q2(toplam_fark_tl + kf["fark_tl"])
                if kf["fark_var"]:
                    any_fark = True

        sure = (
            compute_ihrac_kayitli_sure_bilgisi(
                r["fatura_tarihi"],
                fiili_ihrac_tarihi=gcb.fiili_ihrac_tarihi,
            )
            if ihrac_kayitli and r["fatura_tarihi"]
            else None
        )
        enriched.append(
            {
                **dict(r),
                "ihrac_kayitli": ihrac_kayitli,
                "ihrac_kayitli_sure": sure,
                "kur_farki": kf,
            }
        )

    return {
        "rows": enriched,
        "toplam_doviz": toplam_doviz,
        "toplam_kesim_tl": toplam_kesim_tl,
        "toplam_kapanis_tl": toplam_kapanis_tl,
        "toplam_kur_farki_tl": toplam_fark_tl,
        "kur_farki_var": any_fark,
    }


def list_linked_shipments_for_gcb(
    session: Session,
    gcb: GcbKayitlari,
) -> list[dict[str, Any]]:
    """Bir GÇB'ye bağlı sevkiyat kayıtlarını döndürür."""
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if svk_tbl is None:
        return []
    cols = [
        svk_tbl.c.id,
        svk_tbl.c.sevkiyat_no,
        svk_tbl.c.sevkiyat_tarihi,
        svk_tbl.c.konteyner_no,
        svk_tbl.c.bl_no,
        svk_tbl.c.gcb_no,
        svk_tbl.c.yukleme_limani,
        svk_tbl.c.varis_limani,
        svk_tbl.c.durum,
    ]
    join_from = svk_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, svk_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    rows = (
        session.execute(
            select(*cols)
            .select_from(join_from)
            .where(
                svk_tbl.c.firma_id == gcb.firma_id,
                svk_tbl.c.gcb_id == gcb.id,
            )
            .order_by(desc(svk_tbl.c.sevkiyat_tarihi), desc(svk_tbl.c.id))
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]
