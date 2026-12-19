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

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.database import Base
from core.models import MONEY_QUANT, KdvIadeDosyalari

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
    }
