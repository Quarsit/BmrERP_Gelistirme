"""Aylık KDV Özeti & KDV İade Hesaplama Servisi (Salt-Okunur, Kesin Decimal).

Modüller arası cross-module import yasağına uygun olarak `faturalar` ve
`gelen_faturalar` tablolarını `core.database.Base.metadata.tables` üzerinden
salt-okunur sorgular; tüm parasal toplamlar `Decimal` (ROUND_HALF_UP, 2 ondalık) ile hesaplanır.
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from core.database import Base
from core.gcb import calculate_invoice_gcb_kur_farki_info, compute_ihrac_kayitli_sure_bilgisi
from core.models import MONEY_QUANT, RATE_QUANT, KdvIadeDosyalari

DONEM_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def _q2(val: Any) -> Decimal:
    if val is None:
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    return Decimal(str(val)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _to_try(amount: Any, para_birimi: str | None, kur: Any) -> Decimal:
    """Fatura tutarını veya KDV tutarını kesin Decimal ile TRY karşılığına çevirir."""
    amt = _q2(amount)
    if amt == Decimal("0.00"):
        return Decimal("0.00")
    pb = (para_birimi or "TRY").strip().upper()
    if pb == "TRY":
        return amt
    rate = Decimal(str(kur)) if kur is not None else Decimal("1.0000")
    if rate <= Decimal("0.0000"):
        rate = Decimal("1.0000")
    return (amt * rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def parse_donem(donem_str: str | None, *, today: date | None = None) -> tuple[str, date, date]:
    """`YYYY-AA` dönem dizgesini ayrıştırır; (donem, ay_basi, ay_sonu) döndürür."""
    raw = (donem_str or "").strip()
    if not raw:
        ref = today or date.today()
        raw = f"{ref.year:04d}-{ref.month:02d}"
    if not DONEM_PATTERN.match(raw):
        raise ValueError("Dönem formatı YYYY-AA olmalıdır (ör. 2026-11).")
    year = int(raw[:4])
    month = int(raw[5:7])
    last_day = calendar.monthrange(year, month)[1]
    return raw, date(year, month, 1), date(year, month, last_day)


def calculate_monthly_kdv_summary(
    session: Session,
    *,
    firma_id: int | None,
    donem: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Seçili dönem ve firma için Aylık KDV Özetini salt-okunur ve kesin Decimal olarak hesaplar.

    - Hesaplanan KDV: Onaylı satış faturalarındaki KDV toplamı (TRY).
    - İndirilecek KDV: Onaylı / ödenmiş gelen (alış/gider) faturalardaki KDV toplamı (TRY).
    - Ödenecek KDV: max(0, Hesaplanan KDV - İndirilecek KDV).
    - Devreden / İade Edilebilir KDV: max(0, İndirilecek KDV - Hesaplanan KDV).
    """
    resolved_donem, start_d, end_d = parse_donem(donem, today=today)

    hesaplanan_kdv = Decimal("0.00")
    satis_matrah = Decimal("0.00")
    ihracat_matrah = Decimal("0.00")
    satis_fatura_sayisi = 0

    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is not None:
        conds = [
            ftr_tbl.c.durum == "ONAYLANDI",
            ftr_tbl.c.fatura_tarihi >= start_d,
            ftr_tbl.c.fatura_tarihi <= end_d,
        ]
        if firma_id is not None:
            conds.append(ftr_tbl.c.firma_id == firma_id)

        rows = (
            session.execute(
                select(
                    ftr_tbl.c.fatura_tipi,
                    ftr_tbl.c.para_birimi,
                    ftr_tbl.c.kur,
                    ftr_tbl.c.ara_toplam,
                    ftr_tbl.c.kdv_tutari,
                ).where(*conds)
            )
            .mappings()
            .all()
        )
        for r in rows:
            satis_fatura_sayisi += 1
            pb = r["para_birimi"]
            kur = r["kur"]
            m_try = _to_try(r["ara_toplam"], pb, kur)
            k_try = _to_try(r["kdv_tutari"], pb, kur)
            satis_matrah = _q2(satis_matrah + m_try)
            hesaplanan_kdv = _q2(hesaplanan_kdv + k_try)
            if (r["fatura_tipi"] or "").upper() == "SATIS_IHRACAT":
                ihracat_matrah = _q2(ihracat_matrah + m_try)

    indirilecek_kdv = Decimal("0.00")
    tevkifat_kdv = Decimal("0.00")
    alis_matrah = Decimal("0.00")
    gelen_fatura_sayisi = 0

    gf_tbl = Base.metadata.tables.get("gelen_faturalar")
    if gf_tbl is not None:
        conds = [
            gf_tbl.c.durum.in_(("ONAYLANDI", "ODENDI")),
            gf_tbl.c.fatura_tarihi >= start_d,
            gf_tbl.c.fatura_tarihi <= end_d,
        ]
        if firma_id is not None:
            conds.append(gf_tbl.c.firma_id == firma_id)

        rows = (
            session.execute(
                select(
                    gf_tbl.c.para_birimi,
                    gf_tbl.c.kur,
                    gf_tbl.c.matrah,
                    gf_tbl.c.kdv_tutari,
                    gf_tbl.c.tevkifat_tutari,
                ).where(*conds)
            )
            .mappings()
            .all()
        )
        for r in rows:
            gelen_fatura_sayisi += 1
            pb = r["para_birimi"]
            kur = r["kur"]
            alis_matrah = _q2(alis_matrah + _to_try(r["matrah"], pb, kur))
            indirilecek_kdv = _q2(indirilecek_kdv + _to_try(r["kdv_tutari"], pb, kur))
            tevkifat_kdv = _q2(tevkifat_kdv + _to_try(r["tevkifat_tutari"], pb, kur))

    net_fark = _q2(hesaplanan_kdv - indirilecek_kdv)
    if net_fark > Decimal("0.00"):
        odenecek_kdv = net_fark
        devreden_iade_kdv = Decimal("0.00")
    else:
        odenecek_kdv = Decimal("0.00")
        devreden_iade_kdv = _q2(-net_fark)

    # Aynı döneme kayıtlı KDV İade Dosyaları özeti
    iade_stmt = select(KdvIadeDosyalari).where(KdvIadeDosyalari.donem == resolved_donem)
    if firma_id is not None:
        iade_stmt = iade_stmt.where(KdvIadeDosyalari.firma_id == firma_id)
    iade_dosyalari = session.scalars(iade_stmt).all()

    iade_talep_toplam = Decimal("0.00")
    iade_odenen_toplam = Decimal("0.00")
    iade_bekleyen_toplam = Decimal("0.00")
    for d in iade_dosyalari:
        t = _q2(d.tutar)
        if d.durum != "REDDEDILDI":
            iade_talep_toplam = _q2(iade_talep_toplam + t)
        if d.durum == "ODENDI":
            iade_odenen_toplam = _q2(iade_odenen_toplam + t)
        elif d.durum in ("HAZIRLANIYOR", "VERGI_DAIRESINDE", "YMM_INCELEMEDE"):
            iade_bekleyen_toplam = _q2(iade_bekleyen_toplam + t)

    return {
        "donem": resolved_donem,
        "baslangic": start_d,
        "bitis": end_d,
        "para_birimi": "TRY",
        "hesaplanan_kdv": hesaplanan_kdv,
        "indirilecek_kdv": indirilecek_kdv,
        "tevkifat_kdv": tevkifat_kdv,
        "net_fark": net_fark,
        "odenecek_kdv": odenecek_kdv,
        "devreden_iade_kdv": devreden_iade_kdv,
        "satis_matrah": satis_matrah,
        "ihracat_matrah": ihracat_matrah,
        "alis_matrah": alis_matrah,
        "satis_fatura_sayisi": satis_fatura_sayisi,
        "gelen_fatura_sayisi": gelen_fatura_sayisi,
        "iade_dosya_sayisi": len(iade_dosyalari),
        "iade_talep_toplam": iade_talep_toplam,
        "iade_odenen_toplam": iade_odenen_toplam,
        "iade_bekleyen_toplam": iade_bekleyen_toplam,
        **_collect_gcb_and_ihrac_kayitli_rows(
            session,
            firma_id=firma_id,
            start_d=start_d,
            end_d=end_d,
            today=today,
        ),
    }


def _collect_gcb_and_ihrac_kayitli_rows(
    session: Session,
    *,
    firma_id: int | None,
    start_d: date,
    end_d: date,
    today: date | None = None,
) -> dict[str, Any]:
    """KDV iadesi özeti / Excel aktarımı için bağlı GÇB matrahlarını ve ihraç kayıtlı açık süre listesini üretir."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    gcb_tbl = Base.metadata.tables.get("gcb_kayitlari")
    cari_tbl = Base.metadata.tables.get("cariler")
    sip_tbl = Base.metadata.tables.get("siparisler")
    if ftr_tbl is None:
        return {
            "gcb_faturalar": [],
            "gcb_toplam_tl_matrah": Decimal("0.00"),
            "ihrac_kayitli_acik_faturalar": [],
        }

    cols = [
        ftr_tbl.c.id.label("fatura_id"),
        ftr_tbl.c.fatura_no,
        ftr_tbl.c.fatura_tipi,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.kur,
        ftr_tbl.c.kur_turu,
        ftr_tbl.c.ara_toplam,
        ftr_tbl.c.kdv_tutari,
        ftr_tbl.c.gcb_id,
    ]
    join_from = ftr_tbl
    if gcb_tbl is not None and "gcb_id" in ftr_tbl.c:
        join_from = join_from.outerjoin(gcb_tbl, ftr_tbl.c.gcb_id == gcb_tbl.c.id)
        cols.extend(
            [
                gcb_tbl.c.gcb_no,
                gcb_tbl.c.tescil_tarihi,
                gcb_tbl.c.fiili_ihrac_tarihi,
                gcb_tbl.c.kapanis_kuru,
                gcb_tbl.c.doviz.label("gcb_doviz"),
                gcb_tbl.c.durum.label("gcb_durum"),
            ]
        )
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, ftr_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    if sip_tbl is not None:
        join_from = join_from.outerjoin(sip_tbl, ftr_tbl.c.siparis_id == sip_tbl.c.id)
        cols.append(sip_tbl.c.satis_turu.label("siparis_satis_turu"))

    conds = [ftr_tbl.c.durum == "ONAYLANDI"]
    if firma_id is not None:
        conds.append(ftr_tbl.c.firma_id == firma_id)

    all_rows = (
        session.execute(
            select(*cols)
            .select_from(join_from)
            .where(*conds)
            .order_by(desc(ftr_tbl.c.fatura_tarihi), desc(ftr_tbl.c.id))
        )
        .mappings()
        .all()
    )

    gcb_faturalar: list[dict[str, Any]] = []
    ihrac_kayitli_acik: list[dict[str, Any]] = []
    gcb_toplam_tl_matrah = Decimal("0.00")

    for r in all_rows:
        ftip = (r["fatura_tipi"] or "").upper()
        sip_st = (r.get("siparis_satis_turu") or "").upper()
        is_ihracat = ftip == "SATIS_IHRACAT"
        is_ihrac_kayitli = ftip == "SATIS_IHRAC_KAYITLI" or sip_st == "IHRAC_KAYITLI"
        has_gcb = r.get("gcb_id") is not None
        if not (is_ihracat or is_ihrac_kayitli or has_gcb):
            continue

        f_tarih: date = r["fatura_tarihi"]
        fiili_tarih: date | None = r.get("fiili_ihrac_tarihi")
        in_period = (start_d <= f_tarih <= end_d) or (
            fiili_tarih is not None and start_d <= fiili_tarih <= end_d
        )

        pb = (r["para_birimi"] or "USD").upper()
        f_kur = Decimal(str(r["kur"] or Decimal("1.0000"))).quantize(
            RATE_QUANT, rounding=ROUND_HALF_UP
        )
        doviz_matrah = _q2(r["ara_toplam"])
        kesim_tl = _to_try(doviz_matrah, pb, f_kur)
        kapanis_kuru_raw = r.get("kapanis_kuru")
        kapanis_kuru = (
            Decimal(str(kapanis_kuru_raw)).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            if kapanis_kuru_raw is not None
            else None
        )
        kf = calculate_invoice_gcb_kur_farki_info(
            doviz_tutari=doviz_matrah,
            fatura_para_birimi=pb,
            fatura_kuru=f_kur,
            gcb_doviz=r.get("gcb_doviz"),
            gcb_kapanis_kuru=kapanis_kuru,
        )
        gcb_tl_matrah = kf["kapanis_tl"]
        tl_matrah = gcb_tl_matrah if gcb_tl_matrah is not None else kesim_tl
        tecil_kdv_try = _to_try(r["kdv_tutari"], pb, f_kur)

        sure = (
            compute_ihrac_kayitli_sure_bilgisi(
                f_tarih,
                fiili_ihrac_tarihi=fiili_tarih,
                today=today,
            )
            if is_ihrac_kayitli
            else None
        )

        entry = {
            "fatura_id": int(r["fatura_id"]),
            "fatura_no": r["fatura_no"],
            "fatura_tipi": ftip,
            "fatura_tarihi": f_tarih,
            "cari_unvan": r.get("cari_unvan") or "-",
            "para_birimi": pb,
            "doviz_matrah": doviz_matrah,
            "fatura_kuru": f_kur,
            "kesim_tl_matrah": kesim_tl,
            "gcb_id": int(r["gcb_id"]) if r.get("gcb_id") else None,
            "gcb_no": r.get("gcb_no"),
            "gcb_durum": r.get("gcb_durum"),
            "tescil_tarihi": r.get("tescil_tarihi"),
            "fiili_ihrac_tarihi": fiili_tarih,
            "kapanis_kuru": kapanis_kuru,
            "gcb_tl_matrah": gcb_tl_matrah,
            "tl_matrah": tl_matrah,
            "kur_farki_tl": kf["fark_tl"],
            "tecil_kdv_try": tecil_kdv_try,
            "ihrac_kayitli_mi": is_ihrac_kayitli,
            "ihrac_kayitli_sure": sure,
        }

        if in_period:
            gcb_faturalar.append(entry)
            gcb_toplam_tl_matrah = _q2(gcb_toplam_tl_matrah + tl_matrah)

        if is_ihrac_kayitli and fiili_tarih is None and sure is not None:
            ihrac_kayitli_acik.append(entry)

    ihrac_kayitli_acik.sort(
        key=lambda x: (
            x["ihrac_kayitli_sure"]["yasal_son_tarih"],
            x["fatura_id"],
        )
    )
    return {
        "gcb_faturalar": gcb_faturalar,
        "gcb_toplam_tl_matrah": gcb_toplam_tl_matrah,
        "ihrac_kayitli_acik_faturalar": ihrac_kayitli_acik,
    }


def serialize_kdv_summary_json(summary: dict[str, Any]) -> dict[str, Any]:
    """Aylık KDV özeti sözlüğünü kesin Decimal string değerleriyle JSON yanıtına dönüştürür."""
    return {
        "ok": True,
        "donem": summary["donem"],
        "baslangic": summary["baslangic"].isoformat(),
        "bitis": summary["bitis"].isoformat(),
        "para_birimi": summary["para_birimi"],
        "hesaplanan_kdv": str(summary["hesaplanan_kdv"]),
        "indirilecek_kdv": str(summary["indirilecek_kdv"]),
        "tevkifat_kdv": str(summary["tevkifat_kdv"]),
        "net_fark": str(summary["net_fark"]),
        "odenecek_kdv": str(summary["odenecek_kdv"]),
        "devreden_iade_kdv": str(summary["devreden_iade_kdv"]),
        "satis_matrah": str(summary["satis_matrah"]),
        "ihracat_matrah": str(summary["ihracat_matrah"]),
        "alis_matrah": str(summary["alis_matrah"]),
        "satis_fatura_sayisi": summary["satis_fatura_sayisi"],
        "gelen_fatura_sayisi": summary["gelen_fatura_sayisi"],
        "iade_dosya_sayisi": summary["iade_dosya_sayisi"],
        "iade_talep_toplam": str(summary["iade_talep_toplam"]),
        "iade_odenen_toplam": str(summary["iade_odenen_toplam"]),
        "iade_bekleyen_toplam": str(summary["iade_bekleyen_toplam"]),
        "gcb_toplam_tl_matrah": str(summary.get("gcb_toplam_tl_matrah", Decimal("0.00"))),
        "gcb_faturalar": [
            {
                "fatura_id": item["fatura_id"],
                "fatura_no": item["fatura_no"],
                "fatura_tipi": item["fatura_tipi"],
                "fatura_tarihi": item["fatura_tarihi"].isoformat(),
                "cari_unvan": item["cari_unvan"],
                "para_birimi": item["para_birimi"],
                "doviz_matrah": str(item["doviz_matrah"]),
                "fatura_kuru": str(item["fatura_kuru"]),
                "kesim_tl_matrah": str(item["kesim_tl_matrah"]),
                "gcb_id": item["gcb_id"],
                "gcb_no": item["gcb_no"],
                "gcb_durum": item["gcb_durum"],
                "tescil_tarihi": item["tescil_tarihi"].isoformat() if item["tescil_tarihi"] else None,
                "fiili_ihrac_tarihi": (
                    item["fiili_ihrac_tarihi"].isoformat() if item["fiili_ihrac_tarihi"] else None
                ),
                "kapanis_kuru": str(item["kapanis_kuru"]) if item["kapanis_kuru"] is not None else None,
                "tl_matrah": str(item["tl_matrah"]),
                "kur_farki_tl": str(item["kur_farki_tl"]),
                "ihrac_kayitli_mi": item["ihrac_kayitli_mi"],
                "kalan_gun": (
                    item["ihrac_kayitli_sure"]["kalan_gun"]
                    if item["ihrac_kayitli_sure"] is not None
                    else None
                ),
                "yasal_son_tarih": (
                    item["ihrac_kayitli_sure"]["yasal_son_tarih"].isoformat()
                    if item["ihrac_kayitli_sure"] is not None
                    else None
                ),
            }
            for item in summary.get("gcb_faturalar", [])
        ],
        "ihrac_kayitli_acik_sayisi": len(summary.get("ihrac_kayitli_acik_faturalar", [])),
    }
