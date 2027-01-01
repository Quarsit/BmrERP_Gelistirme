"""Aylık KDV Özeti, KDV Dönem Kilidi, İhraç Kayıtlı 90+90 Gün Uyarıları & Yüklenilen KDV Paylaştırma Servisi.

Modüller arası cross-module import yasağına uygun olarak `faturalar` ve
`gelen_faturalar` tablolarını `core.database.Base.metadata.tables` üzerinden
sorgular; tüm parasal toplamlar `Decimal` (ROUND_HALF_UP, 2 ondalık) ile hesaplanır.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from flask import current_app, has_app_context
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload

from core.audit import log_audit
from core.config import Config
from core.database import Base, apply_for_update, get_db, safe_commit
from core.gcb import (
    calculate_invoice_gcb_kur_farki_info,
    compute_ihrac_kayitli_sure_bilgisi,
    get_company_gcb,
)
from core.models import (
    MONEY_QUANT,
    RATE_QUANT,
    GcbKayitlari,
    KdvDonemKilitleri,
    KdvIadeDosyalari,
    YuklenilenKdvKalemleri,
)
from core.utils import format_tr_number, parse_decimal

DONEM_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

# Türkiye KDV Beyanname Takvimi: Takip eden ayın 28'i geçildiğinde (gun >= 29) önceki ay otomatik kilitlenir
OTOMATIK_KDV_KILIT_GUNU: int = Config.OTOMATIK_KDV_KILIT_GUNU


class KdvDonemKilitliError(ValueError):
    """Kilitli KDV döneminde fatura ekleme, güncelleme veya silme denemesinde yükseltilir."""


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
    if kur is None or str(kur).strip() == "":
        raise ValueError(f"Dövizli fatura ({pb}) için geçerli bir kur tanımlı olmalıdır.")
    try:
        rate = Decimal(str(kur))
    except Exception as exc:
        raise ValueError(f"Dövizli fatura ({pb}) için geçersiz kur değeri: {kur!r}.") from exc
    if rate <= Decimal("0.0000"):
        raise ValueError(f"Dövizli fatura ({pb}) için kur sıfırdan büyük olmalıdır; gelen değer: {kur!r}.")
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


# ============================================================================
# 1. KDV DÖNEM KİLİDİ MERKEZİ KONTROL & YÖNETİM SERVİSLERİ
# ============================================================================


def _resolve_otomatik_kilit_gunu(kilit_gunu: int | None = None) -> int:
    """Yapılandırılabilir otomatik KDV kilit gününü (varsayılan 29) çözümler."""
    if kilit_gunu is not None:
        return max(1, min(31, int(kilit_gunu)))
    if has_app_context() and current_app.config.get("OTOMATIK_KDV_KILIT_GUNU") is not None:
        return max(1, min(31, int(current_app.config["OTOMATIK_KDV_KILIT_GUNU"])))
    if OTOMATIK_KDV_KILIT_GUNU != 29:
        return max(1, min(31, int(OTOMATIK_KDV_KILIT_GUNU)))
    return max(1, min(31, int(getattr(Config, "OTOMATIK_KDV_KILIT_GUNU", OTOMATIK_KDV_KILIT_GUNU))))


def _shift_year_month(yil: int, ay: int, delta_months: int) -> tuple[int, int]:
    idx = (int(yil) * 12 + (int(ay) - 1)) + int(delta_months)
    return idx // 12, (idx % 12) + 1


def is_donem_otomatik_kilit_kapsaminda(
    yil: int,
    ay: int,
    *,
    today: date | None = None,
    kilit_gunu: int | None = None,
) -> bool:
    """Türkiye KDV Beyanname Takvimine göre dönemin otomatik kilit kapsamında olup olmadığını hesaplar.

    - Cari aydan 1 ay önceki dönem: takip eden ayın 28'i geçildiğinde (`gun >= OTOMATIK_KDV_KILIT_GUNU`) kilitlidir.
    - Cari aydan 2 ve daha fazla ay önceki tüm geçmiş dönemler: her zaman otomatik kilitlidir.
    - Cari ay ve gelecek dönemler: otomatik kilit kapsamında değildir.
    """
    ref = today or date.today()
    esik_gun = _resolve_otomatik_kilit_gunu(kilit_gunu)
    months_diff = (ref.year * 12 + ref.month) - (int(yil) * 12 + int(ay))
    if months_diff >= 2:
        return True
    if months_diff == 1:
        return ref.day >= esik_gun
    return False


def format_kdv_donem_kilit_mesaji(yil: int, ay: int) -> str:
    """Kilitli KDV dönemi için standart Türkçe engelleme mesajını döndürür."""
    return (
        f"Kilitli döneme ({ay:02d}/{yil:04d}) kayıt yapmaya çalışıyorsunuz. "
        "İşlem yapabilmek için önce KDV İadesi (/kdv-iade) ekranından dönem kilidini açın."
    )


def get_kdv_donem_kilidi(
    session: Session,
    firma_id: int | None,
    yil: int,
    ay: int,
) -> KdvDonemKilitleri | None:
    """Belirtilen firma ve yıl/ay için KDV dönem kilidi kaydını döndürür."""
    if firma_id is None:
        return None
    return session.scalar(
        select(KdvDonemKilitleri).where(
            KdvDonemKilitleri.firma_id == int(firma_id),
            KdvDonemKilitleri.yil == int(yil),
            KdvDonemKilitleri.ay == int(ay),
        )
    )


def resolve_kdv_donem_kilit_durumu(
    session: Session,
    firma_id: int | None,
    yil: int,
    ay: int,
    *,
    today: date | None = None,
    kilit_gunu: int | None = None,
) -> dict[str, Any]:
    """Dönemin efektif kilit durumunu (Otomatik / Manuel / kilidi_acildi / Açık) çözümler."""
    if firma_id is None:
        return {"kilitli": False, "kilit_tipi": None, "durum": "acik", "kayit": None}

    rec = get_kdv_donem_kilidi(session, int(firma_id), int(yil), int(ay))
    if rec is not None:
        if rec.kilidi_acildi_mi:
            return {
                "kilitli": False,
                "kilit_tipi": None,
                "durum": "kilidi_acildi",
                "kayit": rec,
            }
        return {
            "kilitli": True,
            "kilit_tipi": "OTOMATIK" if rec.otomatik_mi else "MANUEL",
            "durum": "kilitli",
            "kayit": rec,
        }

    if is_donem_otomatik_kilit_kapsaminda(
        int(yil), int(ay), today=today, kilit_gunu=kilit_gunu
    ):
        return {
            "kilitli": True,
            "kilit_tipi": "OTOMATIK",
            "durum": "kilitli",
            "kayit": None,
        }

    return {"kilitli": False, "kilit_tipi": None, "durum": "acik", "kayit": None}


def is_kdv_donemi_kilitli(
    session: Session,
    firma_id: int | None,
    tarih: date | None,
    *,
    today: date | None = None,
    kilit_gunu: int | None = None,
) -> bool:
    """Verilen tarihin ait olduğu KDV döneminin aktif firma için (otomatik veya manuel) kilitli olup olmadığını döndürür."""
    if firma_id is None or tarih is None:
        return False
    info = resolve_kdv_donem_kilit_durumu(
        session,
        int(firma_id),
        tarih.year,
        tarih.month,
        today=today,
        kilit_gunu=kilit_gunu,
    )
    return bool(info["kilitli"])


def sync_otomatik_kdv_donem_kilitleri(
    session: Session,
    *,
    firma_id: int | None,
    today: date | None = None,
    kilit_gunu: int | None = None,
    extra_periods: list[tuple[int, int]] | None = None,
    include_invoice_history: bool = True,
) -> list[KdvDonemKilitleri]:
    """Otomatik kilit kapsamındaki geçmiş KDV dönemlerini idempotent olarak `kdv_donem_kilitleri` tablosuna yazar.

    - Daha önce manuel kilitlenmiş (`MANUEL`) veya yetkili kullanıcı tarafından geçici olarak açılmış
      (`durum == 'kilidi_acildi'` / `kilitli == False`) dönemlere kesinlikle dokunmaz.
    """
    if firma_id is None:
        return []

    fid = int(firma_id)
    ref = today or date.today()
    esik_gun = _resolve_otomatik_kilit_gunu(kilit_gunu)
    cur_month_start = date(ref.year, ref.month, 1)

    candidates: set[tuple[int, int]] = set()
    candidates.add(_shift_year_month(ref.year, ref.month, -2))
    if ref.day >= esik_gun:
        candidates.add(_shift_year_month(ref.year, ref.month, -1))

    if extra_periods:
        for y, m in extra_periods:
            candidates.add((int(y), int(m)))

    if include_invoice_history:
        for tbl_name in ("faturalar", "gelen_faturalar"):
            tbl = Base.metadata.tables.get(tbl_name)
            if tbl is not None and "fatura_tarihi" in tbl.c and "firma_id" in tbl.c:
                dt_rows = session.scalars(
                    select(tbl.c.fatura_tarihi)
                    .distinct()
                    .where(
                        tbl.c.firma_id == fid,
                        tbl.c.fatura_tarihi < cur_month_start,
                    )
                ).all()
                for d_val in dt_rows:
                    if isinstance(d_val, date):
                        candidates.add((d_val.year, d_val.month))

    target_periods = sorted(
        (y, m)
        for (y, m) in candidates
        if 2000 <= y <= 2100
        and 1 <= m <= 12
        and is_donem_otomatik_kilit_kapsaminda(y, m, today=ref, kilit_gunu=esik_gun)
    )
    if not target_periods:
        return []

    existing_pairs = {
        (int(y), int(m))
        for y, m in session.execute(
            select(KdvDonemKilitleri.yil, KdvDonemKilitleri.ay).where(
                KdvDonemKilitleri.firma_id == fid
            )
        ).all()
    }

    now_ts = datetime.now()
    created: list[KdvDonemKilitleri] = []
    for y, m in target_periods:
        if (y, m) in existing_pairs:
            continue
        rec = KdvDonemKilitleri(
            firma_id=fid,
            yil=y,
            ay=m,
            kilitli=True,
            kilit_tipi="OTOMATIK",
            durum="kilitli",
            kilitleyen_kullanici_id=None,
            kilit_tarihi=now_ts,
            aciklama=(
                f"KDV beyanname takvimi kuralı ({esik_gun}. gün) uyarınca sistem tarafından otomatik kilitlendi."
            ),
        )
        session.add(rec)
        created.append(rec)

    if not created:
        return []

    ok, _ = safe_commit(session)
    if not ok:
        return []
    return created


def assert_kdv_donemi_acik(
    *args: Any,
    session: Session | None = None,
    today: date | None = None,
    kilit_gunu: int | None = None,
) -> None:
    """Verilen tarihin KDV dönemi kilitliyse `KdvDonemKilitliError` fırlatır.

    Hem `assert_kdv_donemi_acik(session, firma_id, tarih)` hem de
    `assert_kdv_donemi_acik(firma_id, tarih)` (veya `session=db` ile) çağrı biçimlerini destekler.
    """
    resolved_session: Session | None = session
    firma_id: int | None
    tarih: date | str | None

    if len(args) == 3 and isinstance(args[0], Session):
        resolved_session = args[0]
        firma_id = args[1]
        tarih = args[2]
    elif len(args) == 2:
        firma_id = args[0]
        tarih = args[1]
    else:
        raise TypeError(
            "assert_kdv_donemi_acik(firma_id, tarih) veya assert_kdv_donemi_acik(session, firma_id, tarih) bekleniyor."
        )

    if firma_id is None or tarih is None:
        return

    if isinstance(tarih, str):
        clean = tarih.strip()
        if not clean:
            return
        dt = date.fromisoformat(clean)
    elif isinstance(tarih, datetime):
        dt = tarih.date()
    elif isinstance(tarih, date):
        dt = tarih
    else:
        raise TypeError("Geçerli bir tarih (date) nesnesi bekleniyor.")

    db = resolved_session if resolved_session is not None else get_db()
    if is_kdv_donemi_kilitli(db, int(firma_id), dt, today=today, kilit_gunu=kilit_gunu):
        raise KdvDonemKilitliError(format_kdv_donem_kilit_mesaji(dt.year, dt.month))


def list_kdv_donem_kilitleri(
    session: Session,
    *,
    firma_id: int | None,
    sadece_kilitli: bool = False,
) -> list[KdvDonemKilitleri]:
    """Aktif firmaya ait KDV dönem kilidi kayıtlarını yeniden eskiye listeler."""
    if firma_id is None:
        return []
    stmt = (
        select(KdvDonemKilitleri)
        .options(joinedload(KdvDonemKilitleri.kilitleyen))
        .where(KdvDonemKilitleri.firma_id == int(firma_id))
    )
    if sadece_kilitli:
        stmt = stmt.where(
            KdvDonemKilitleri.kilitli.is_(True),
            KdvDonemKilitleri.durum != "kilidi_acildi",
        )
    stmt = stmt.order_by(desc(KdvDonemKilitleri.yil), desc(KdvDonemKilitleri.ay))
    return list(session.scalars(stmt).all())


def set_kdv_donem_kilidi(
    session: Session,
    *,
    firma_id: int | None,
    yil: int | None = None,
    ay: int | None = None,
    donem: str | None = None,
    kilitli: bool = True,
    kilit_tipi: str = "MANUEL",
    kullanici_id: int | None = None,
    aciklama: str | None = None,
) -> tuple[KdvDonemKilitleri | None, list[str]]:
    """Belirtilen ay/yıl KDV dönemini kilitler veya kilidini açar (`kilidi_acildi` istisnası + denetim izi)."""
    if firma_id is None:
        return None, ["Aktif firma seçimi bulunamadı."]

    resolved_yil = yil
    resolved_ay = ay
    if donem and (resolved_yil is None or resolved_ay is None):
        try:
            parsed_donem, start_d, _ = parse_donem(donem)
            resolved_yil = start_d.year
            resolved_ay = start_d.month
            _ = parsed_donem
        except ValueError as exc:
            return None, [str(exc)]

    if resolved_yil is None or resolved_ay is None:
        return None, ["Dönem yıl ve ay bilgisi zorunludur."]
    if not (2000 <= int(resolved_yil) <= 2100):
        return None, ["Geçerli bir yıl giriniz (2000–2100)."]
    if not (1 <= int(resolved_ay) <= 12):
        return None, ["Geçerli bir ay giriniz (1–12)."]

    clean_note = (aciklama or "").strip() or None
    if not bool(kilitli) and len(clean_note or "") < 10:
        return None, [
            "KDV dönem kilidini açmak için en az 10 karakterlik gerekçe açıklaması (ör. düzeltme beyannamesi notu) zorunludur."
        ]
    resolved_tip = "OTOMATIK" if (kilit_tipi or "").strip().upper() == "OTOMATIK" else "MANUEL"
    resolved_durum = "kilitli" if bool(kilitli) else "kilidi_acildi"

    rec = get_kdv_donem_kilidi(session, int(firma_id), int(resolved_yil), int(resolved_ay))
    now_ts = datetime.now()
    if rec is None:
        rec = KdvDonemKilitleri(
            firma_id=int(firma_id),
            yil=int(resolved_yil),
            ay=int(resolved_ay),
            kilitli=bool(kilitli),
            kilit_tipi=resolved_tip,
            durum=resolved_durum,
            kilitleyen_kullanici_id=kullanici_id,
            kilit_tarihi=now_ts,
            aciklama=clean_note,
        )
        session.add(rec)
    else:
        rec.kilitli = bool(kilitli)
        rec.durum = resolved_durum
        if kilitli:
            rec.kilit_tipi = resolved_tip
        rec.kilitleyen_kullanici_id = kullanici_id
        rec.kilit_tarihi = now_ts
        if clean_note is not None or not kilitli:
            rec.aciklama = clean_note

    session.flush()
    durum_txt = "KİLİTLENDİ" if rec.kilitli else "KİLİDİ AÇILDI"
    log_audit(
        session,
        modul="FATURA",
        islem_turu="GUNCELLEME",
        belge_kodu=f"KDV-KILIT-{rec.yil:04d}-{rec.ay:02d}",
        gerekce=f"KDV dönemi ({rec.donem_etiketi}) {durum_txt}"
        + (f": {clean_note}" if clean_note else ""),
        sonraki={
            "donem": rec.donem_str,
            "kilitli": rec.kilitli,
            "kilit_tipi": rec.kilit_tipi,
            "durum": rec.durum,
            "aciklama": rec.aciklama,
        },
        firma_id=int(firma_id),
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "KDV dönem kilidi güncellenemedi."]
    return rec, []


# ============================================================================
# 2. AYLIK KDV ÖZETİ & İHRAÇ KAYITLI (3065/11-1c) 90+90 GÜN UYARI LİSTESİ
# ============================================================================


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
    ihrac_kayitli_kdv = Decimal("0.00")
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

        ftr_cols = [
            ftr_tbl.c.fatura_tipi,
            ftr_tbl.c.para_birimi,
            ftr_tbl.c.kur,
            ftr_tbl.c.ara_toplam,
            ftr_tbl.c.kdv_tutari,
        ]
        has_rek = "reklamasyon_indirim_tutari" in ftr_tbl.c
        if has_rek:
            ftr_cols.append(ftr_tbl.c.reklamasyon_indirim_tutari)

        rows = (
            session.execute(select(*ftr_cols).where(*conds))
            .mappings()
            .all()
        )
        for r in rows:
            satis_fatura_sayisi += 1
            pb = r["para_birimi"]
            kur = r["kur"]
            ftip = (r["fatura_tipi"] or "").upper()
            rek_indirim = (
                _q2(r.get("reklamasyon_indirim_tutari")) if has_rek else Decimal("0.00")
            )
            net_matrah = max(Decimal("0.00"), _q2(_q2(r["ara_toplam"]) - rek_indirim))
            m_try = _to_try(net_matrah, pb, kur)
            k_try = _to_try(r["kdv_tutari"], pb, kur)
            satis_matrah = _q2(satis_matrah + m_try)
            if ftip == "SATIS_IHRAC_KAYITLI":
                # 3065/11-1c tecil-terkin kapsamında tahsil edilmeyen KDV ayrı izlenir.
                ihrac_kayitli_kdv = _q2(ihrac_kayitli_kdv + k_try)
            else:
                hesaplanan_kdv = _q2(hesaplanan_kdv + k_try)
            if ftip == "SATIS_IHRACAT":
                ihracat_matrah = _q2(ihracat_matrah + m_try)

    satis_iade_sayisi = 0
    satis_iade_matrah = Decimal("0.00")
    satis_iade_kdv = Decimal("0.00")

    iade_tbl = Base.metadata.tables.get("satis_iadeleri")
    if iade_tbl is not None:
        iade_conds = [
            iade_tbl.c.durum != "IPTAL",
            iade_tbl.c.iade_tarihi >= start_d,
            iade_tbl.c.iade_tarihi <= end_d,
        ]
        if firma_id is not None:
            iade_conds.append(iade_tbl.c.firma_id == firma_id)

        iade_rows = (
            session.execute(
                select(
                    iade_tbl.c.kaynak_fatura_id,
                    iade_tbl.c.para_birimi,
                    iade_tbl.c.kur,
                    iade_tbl.c.tutar,
                ).where(*iade_conds)
            )
            .mappings()
            .all()
        )
        src_ftr_map: dict[int, Any] = {}
        src_ftr_ids = {
            int(ir["kaynak_fatura_id"])
            for ir in iade_rows
            if ir["kaynak_fatura_id"] is not None
        }
        if src_ftr_ids and ftr_tbl is not None:
            src_cols = [
                ftr_tbl.c.id,
                ftr_tbl.c.fatura_tipi,
                ftr_tbl.c.ara_toplam,
                ftr_tbl.c.kdv_tutari,
            ]
            if "reklamasyon_indirim_tutari" in ftr_tbl.c:
                src_cols.append(ftr_tbl.c.reklamasyon_indirim_tutari)
            if "kdv_orani" in ftr_tbl.c:
                src_cols.append(ftr_tbl.c.kdv_orani)
            src_conds = [ftr_tbl.c.id.in_(src_ftr_ids)]
            if firma_id is not None:
                src_conds.append(ftr_tbl.c.firma_id == firma_id)
            if "durum" in ftr_tbl.c:
                src_conds.append(ftr_tbl.c.durum == "ONAYLANDI")
            for fr in (
                session.execute(select(*src_cols).where(*src_conds))
                .mappings()
                .all()
            ):
                src_ftr_map[int(fr["id"])] = fr

        for ir in iade_rows:
            src_id = int(ir["kaynak_fatura_id"]) if ir["kaynak_fatura_id"] is not None else None
            src_ftr = src_ftr_map.get(src_id) if src_id is not None else None
            if src_ftr is None:
                continue
            src_tip = (src_ftr["fatura_tipi"] or "").upper()
            if src_tip in ("SATIS_IHRACAT", "SATIS_IHRAC_KAYITLI"):
                # İhracat (%0 KDV) ve ihraç kayıtlı (tecil-terkin) iadeler hesaplanan KDV'yi değiştirmez.
                continue

            f_ara = _q2(src_ftr["ara_toplam"])
            f_rek = (
                _q2(src_ftr.get("reklamasyon_indirim_tutari"))
                if "reklamasyon_indirim_tutari" in src_ftr
                else Decimal("0.00")
            )
            f_matrah = max(Decimal("0.00"), _q2(f_ara - f_rek))
            f_kdv = _q2(src_ftr["kdv_tutari"])
            f_oran = Decimal(str(src_ftr.get("kdv_orani") or 0))
            if f_kdv <= Decimal("0.00") and f_oran <= Decimal("0"):
                continue

            iade_matrah_try = _to_try(ir["tutar"], ir["para_birimi"], ir["kur"])
            if f_matrah > Decimal("0.00") and f_kdv > Decimal("0.00"):
                iade_kdv_try = _q2(iade_matrah_try * (f_kdv / f_matrah))
            else:
                iade_kdv_try = _q2(iade_matrah_try * f_oran / Decimal("100"))

            satis_iade_sayisi += 1
            satis_iade_matrah = _q2(satis_iade_matrah + iade_matrah_try)
            satis_iade_kdv = _q2(satis_iade_kdv + iade_kdv_try)
            satis_matrah = _q2(satis_matrah - iade_matrah_try)
            hesaplanan_kdv = _q2(hesaplanan_kdv - iade_kdv_try)

    indirilecek_kdv = Decimal("0.00")
    tevkifat_kdv = Decimal("0.00")
    alis_matrah = Decimal("0.00")
    gelen_fatura_sayisi = 0

    gf_tbl = Base.metadata.tables.get("gelen_faturalar")
    if gf_tbl is not None:
        conds = [
            gf_tbl.c.durum.in_(("ONAYLANDI", "KISMI_ODENDI", "ODENDI")),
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

    # KDV-2 tevkifatı alıcı tarafından vergi dairesine ödeneceği için net yükümlülüğe eklenir.
    net_fark = _q2(hesaplanan_kdv + tevkifat_kdv - indirilecek_kdv)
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

    kilit_info = resolve_kdv_donem_kilit_durumu(
        session, firma_id, start_d.year, start_d.month, today=today
    )
    donem_kilit_rec = kilit_info["kayit"]
    donem_kilitli = bool(kilit_info["kilitli"])

    yuklenilen_info = list_yuklenilen_kdv_kalemleri(
        session,
        firma_id=firma_id,
        donem_yil=start_d.year,
        donem_ay=start_d.month,
    )

    return {
        "donem": resolved_donem,
        "baslangic": start_d,
        "bitis": end_d,
        "donem_kilitli": donem_kilitli,
        "donem_kilit_tipi": kilit_info["kilit_tipi"],
        "donem_kilit_durumu": kilit_info["durum"],
        "donem_kilidi": donem_kilit_rec,
        "para_birimi": "TRY",
        "hesaplanan_kdv": hesaplanan_kdv,
        "ihrac_kayitli_kdv": ihrac_kayitli_kdv,
        "indirilecek_kdv": indirilecek_kdv,
        "tevkifat_kdv": tevkifat_kdv,
        "net_fark": net_fark,
        "odenecek_kdv": odenecek_kdv,
        "devreden_iade_kdv": devreden_iade_kdv,
        "satis_matrah": satis_matrah,
        "satis_iade_sayisi": satis_iade_sayisi,
        "satis_iade_matrah": satis_iade_matrah,
        "satis_iade_kdv": satis_iade_kdv,
        "ihracat_matrah": ihracat_matrah,
        "alis_matrah": alis_matrah,
        "satis_fatura_sayisi": satis_fatura_sayisi,
        "gelen_fatura_sayisi": gelen_fatura_sayisi,
        "iade_dosya_sayisi": len(iade_dosyalari),
        "iade_talep_toplam": iade_talep_toplam,
        "iade_odenen_toplam": iade_odenen_toplam,
        "iade_bekleyen_toplam": iade_bekleyen_toplam,
        "yuklenilen_kdv_kalemleri": yuklenilen_info["rows"],
        "yuklenilen_kdv_toplam": yuklenilen_info["toplam_yuklenilen_kdv"],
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
            "ihrac_kayitli_uyari_faturalar": [],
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
    if "ihrac_kayitli_ek_sure" in ftr_tbl.c:
        cols.append(ftr_tbl.c.ihrac_kayitli_ek_sure)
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
    ihrac_kayitli_uyari: list[dict[str, Any]] = []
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
        gcb_durum: str | None = r.get("gcb_durum")
        ek_sure_flag = bool(r.get("ihrac_kayitli_ek_sure"))
        in_period = (start_d <= f_tarih <= end_d) or (
            fiili_tarih is not None and start_d <= fiili_tarih <= end_d
        )

        pb = (r["para_birimi"] or "USD").upper()
        if pb == "TRY":
            f_kur = Decimal("1.0000")
        else:
            raw_kur = r.get("kur")
            f_kur = (
                Decimal(str(raw_kur)).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
                if raw_kur is not None and str(raw_kur).strip() != ""
                else Decimal("0.0000")
            )
            if f_kur <= Decimal("0.0000"):
                raise ValueError(
                    f"Fatura {r.get('fatura_no') or r.get('fatura_id')} ({pb}) için geçerli bir kur tanımlı değil."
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
                ek_sure=ek_sure_flag,
                gcb_durum=gcb_durum,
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
            "gcb_durum": gcb_durum,
            "tescil_tarihi": r.get("tescil_tarihi"),
            "fiili_ihrac_tarihi": fiili_tarih,
            "kapanis_kuru": kapanis_kuru,
            "gcb_tl_matrah": gcb_tl_matrah,
            "tl_matrah": tl_matrah,
            "kur_farki_tl": kf["fark_tl"],
            "tecil_kdv_try": tecil_kdv_try,
            "ihrac_kayitli_mi": is_ihrac_kayitli,
            "ihrac_kayitli_ek_sure": ek_sure_flag,
            "ihrac_kayitli_sure": sure,
        }

        if in_period:
            gcb_faturalar.append(entry)
            gcb_toplam_tl_matrah = _q2(gcb_toplam_tl_matrah + tl_matrah)

        if is_ihrac_kayitli and sure is not None and not sure["kapandi_mi"]:
            ihrac_kayitli_acik.append(entry)
            if sure["dikkat_listesinde_mi"]:
                ihrac_kayitli_uyari.append(entry)

    ihrac_kayitli_acik.sort(
        key=lambda x: (
            x["ihrac_kayitli_sure"]["yasal_son_tarih"],
            x["fatura_id"],
        )
    )
    ihrac_kayitli_uyari.sort(
        key=lambda x: (
            x["ihrac_kayitli_sure"]["kalan_gun"],
            x["fatura_id"],
        )
    )
    return {
        "gcb_faturalar": gcb_faturalar,
        "gcb_toplam_tl_matrah": gcb_toplam_tl_matrah,
        "ihrac_kayitli_acik_faturalar": ihrac_kayitli_acik,
        "ihrac_kayitli_uyari_faturalar": ihrac_kayitli_uyari,
    }


def list_ihrac_kayitli_uyarilar(
    session: Session,
    *,
    firma_id: int | None,
    today: date | None = None,
    max_kalan_gun: int = 30,
) -> dict[str, Any]:
    """Dashboard ve KDV İadesi ekranı için kalan günü <= 30 (30/15/7 gün veya gecikmiş) açık ihraç kayıtlı faturaları döndürür."""
    ref_today = today or date.today()
    collected = _collect_gcb_and_ihrac_kayitli_rows(
        session,
        firma_id=firma_id,
        start_d=ref_today,
        end_d=ref_today,
        today=ref_today,
    )
    open_rows = collected["ihrac_kayitli_acik_faturalar"]
    items = [
        item
        for item in open_rows
        if item["ihrac_kayitli_sure"]["kalan_gun"] <= max_kalan_gun
    ]
    items.sort(
        key=lambda x: (
            x["ihrac_kayitli_sure"]["kalan_gun"],
            x["fatura_id"],
        )
    )

    gecikmis = sum(1 for x in items if x["ihrac_kayitli_sure"]["kalan_gun"] < 0)
    kritik_7 = sum(1 for x in items if 0 <= x["ihrac_kayitli_sure"]["kalan_gun"] <= 7)
    uyari_15 = sum(1 for x in items if 7 < x["ihrac_kayitli_sure"]["kalan_gun"] <= 15)
    uyari_30 = sum(1 for x in items if 15 < x["ihrac_kayitli_sure"]["kalan_gun"] <= 30)

    return {
        "rows": items,
        "items": items,
        "acik_toplam": len(open_rows),
        "uyari_toplam": len(items),
        "gecikmis_sayisi": gecikmis,
        "kritik_7_sayisi": kritik_7,
        "uyari_15_sayisi": uyari_15,
        "uyari_30_sayisi": uyari_30,
    }


# ============================================================================
# 3. YÜKLENİLEN KDV PAYLAŞTIRMA SERVİSLERİ (`yuklenilen_kdv_kalemleri`)
# ============================================================================


def resolve_kalan_kdv_durumu(
    kalan_kdv_try: Decimal | None,
    toplam_kdv_try: Decimal | None,
) -> dict[str, str]:
    """Alış/hizmet faturasının kalan dağıtılabilir KDV durumuna göre görsel önek ve CSS sonekini döndürür.

    - Kalan KDV <= 0            -> TUKENDI / [TÜKENDİ] / tukendi
    - 0 < Kalan KDV < Toplam    -> KISMEN  / [KISMEN]  / kismen
    - Kalan KDV >= Toplam (> 0) -> TAM     / [TAM]     / tam
    """
    kalan = _q2(kalan_kdv_try)
    toplam = _q2(toplam_kdv_try)
    if kalan <= Decimal("0.00") or toplam <= Decimal("0.00"):
        return {
            "kod": "TUKENDI",
            "onek": "[TÜKENDİ]",
            "css_suffix": "tukendi",
        }
    if kalan < toplam:
        return {
            "kod": "KISMEN",
            "onek": "[KISMEN]",
            "css_suffix": "kismen",
        }
    return {
        "kod": "TAM",
        "onek": "[TAM]",
        "css_suffix": "tam",
    }


def _fetch_company_gelen_fatura_row(
    session: Session,
    gelen_fatura_id: int,
    firma_id: int,
    *,
    for_update: bool = False,
) -> dict[str, Any] | None:
    gf_tbl = Base.metadata.tables.get("gelen_faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if gf_tbl is None:
        return None
    if for_update:
        lock_stmt = apply_for_update(
            session,
            select(gf_tbl.c.id).where(
                gf_tbl.c.id == int(gelen_fatura_id),
                gf_tbl.c.firma_id == int(firma_id),
            ),
        )
        if session.execute(lock_stmt).scalar_one_or_none() is None:
            return None
    cols = [
        gf_tbl.c.id,
        gf_tbl.c.firma_id,
        gf_tbl.c.cari_id,
        gf_tbl.c.fatura_no,
        gf_tbl.c.fatura_tarihi,
        gf_tbl.c.gider_tipi,
        gf_tbl.c.para_birimi,
        gf_tbl.c.kur,
        gf_tbl.c.matrah,
        gf_tbl.c.kdv_orani,
        gf_tbl.c.kdv_tutari,
        gf_tbl.c.durum,
    ]
    join_from = gf_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, gf_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    row = (
        session.execute(
            select(*cols)
            .select_from(join_from)
            .where(
                gf_tbl.c.id == int(gelen_fatura_id),
                gf_tbl.c.firma_id == int(firma_id),
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row is not None else None


def get_gelen_fatura_dagitilan_kdv_toplami(
    session: Session,
    gelen_fatura_id: int,
    *,
    exclude_kalem_id: int | None = None,
) -> Decimal:
    """Bir gelen faturadan tüm dönemlere ve tüm GÇB'lere dağıtılmış toplam yüklenilen KDV tutarını (TRY) döndürür."""
    stmt = select(
        func.coalesce(func.sum(YuklenilenKdvKalemleri.yuklenilen_kdv_tutari), Decimal("0.00"))
    ).where(YuklenilenKdvKalemleri.gelen_fatura_id == int(gelen_fatura_id))
    if exclude_kalem_id is not None:
        stmt = stmt.where(YuklenilenKdvKalemleri.id != int(exclude_kalem_id))
    return _q2(session.scalar(stmt))


def list_yuklenilen_kdv_secilebilir_gelen_faturalar(
    session: Session,
    *,
    firma_id: int | None,
    limit: int = 300,
) -> list[dict[str, Any]]:
    """Aktif firmaya ait, iptal edilmemiş ve KDV tutarı > 0 olan gelen faturaları kalan dağıtılabilir KDV ile listeler."""
    if firma_id is None:
        return []
    gf_tbl = Base.metadata.tables.get("gelen_faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if gf_tbl is None:
        return []

    cols = [
        gf_tbl.c.id,
        gf_tbl.c.fatura_no,
        gf_tbl.c.fatura_tarihi,
        gf_tbl.c.para_birimi,
        gf_tbl.c.kur,
        gf_tbl.c.matrah,
        gf_tbl.c.kdv_tutari,
        gf_tbl.c.durum,
    ]
    join_from = gf_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, gf_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))

    rows = (
        session.execute(
            select(*cols)
            .select_from(join_from)
            .where(
                gf_tbl.c.firma_id == int(firma_id),
                gf_tbl.c.durum != "IPTAL",
                gf_tbl.c.kdv_tutari > Decimal("0.00"),
            )
            .order_by(desc(gf_tbl.c.fatura_tarihi), desc(gf_tbl.c.id))
            .limit(limit)
        )
        .mappings()
        .all()
    )
    if not rows:
        return []

    gf_ids = [int(r["id"]) for r in rows]
    allocated_map: dict[int, Decimal] = {
        int(gf_id): _q2(tot)
        for gf_id, tot in session.execute(
            select(
                YuklenilenKdvKalemleri.gelen_fatura_id,
                func.coalesce(func.sum(YuklenilenKdvKalemleri.yuklenilen_kdv_tutari), Decimal("0.00")),
            )
            .where(YuklenilenKdvKalemleri.gelen_fatura_id.in_(gf_ids))
            .group_by(YuklenilenKdvKalemleri.gelen_fatura_id)
        ).all()
    }

    out: list[dict[str, Any]] = []
    for r in rows:
        gid = int(r["id"])
        toplam_kdv_try = _to_try(r["kdv_tutari"], r["para_birimi"], r["kur"])
        dagitilan = allocated_map.get(gid, Decimal("0.00"))
        kalan = max(Decimal("0.00"), _q2(toplam_kdv_try - dagitilan))
        durum_info = resolve_kalan_kdv_durumu(kalan, toplam_kdv_try)
        out.append(
            {
                "id": gid,
                "fatura_no": r["fatura_no"],
                "fatura_tarihi": r["fatura_tarihi"],
                "cari_unvan": r.get("cari_unvan") or "-",
                "para_birimi": (r["para_birimi"] or "TRY").upper(),
                "durum": r["durum"],
                "toplam_kdv_try": toplam_kdv_try,
                "dagitilan_kdv_try": dagitilan,
                "kalan_kdv_try": kalan,
                "kalan_durum": durum_info["kod"],
                "kalan_onek": durum_info["onek"],
                "kalan_css_suffix": durum_info["css_suffix"],
            }
        )
    return out


def list_yuklenilen_kdv_kalemleri(
    session: Session,
    *,
    firma_id: int | None,
    donem_yil: int | None = None,
    donem_ay: int | None = None,
    gcb_id: int | None = None,
    gelen_fatura_id: int | None = None,
) -> dict[str, Any]:
    """Aktif firmaya ait yüklenilen KDV paylaştırma kalemlerini alış faturası ve GÇB bilgileriyle döndürür."""
    if firma_id is None:
        return {"rows": [], "toplam_yuklenilen_kdv": Decimal("0.00")}

    stmt = (
        select(YuklenilenKdvKalemleri)
        .options(joinedload(YuklenilenKdvKalemleri.gcb))
        .where(YuklenilenKdvKalemleri.firma_id == int(firma_id))
    )
    if donem_yil is not None:
        stmt = stmt.where(YuklenilenKdvKalemleri.donem_yil == int(donem_yil))
    if donem_ay is not None:
        stmt = stmt.where(YuklenilenKdvKalemleri.donem_ay == int(donem_ay))
    if gcb_id is not None:
        stmt = stmt.where(YuklenilenKdvKalemleri.gcb_id == int(gcb_id))
    if gelen_fatura_id is not None:
        stmt = stmt.where(YuklenilenKdvKalemleri.gelen_fatura_id == int(gelen_fatura_id))

    stmt = stmt.order_by(
        desc(YuklenilenKdvKalemleri.donem_yil),
        desc(YuklenilenKdvKalemleri.donem_ay),
        desc(YuklenilenKdvKalemleri.id),
    )
    records = list(session.scalars(stmt).all())
    if not records:
        return {"rows": [], "toplam_yuklenilen_kdv": Decimal("0.00")}

    gf_ids = sorted({rec.gelen_fatura_id for rec in records})
    gf_map: dict[int, dict[str, Any]] = {}
    gf_tbl = Base.metadata.tables.get("gelen_faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if gf_tbl is not None and gf_ids:
        cols = [
            gf_tbl.c.id,
            gf_tbl.c.fatura_no,
            gf_tbl.c.fatura_tarihi,
            gf_tbl.c.para_birimi,
            gf_tbl.c.kur,
            gf_tbl.c.matrah,
            gf_tbl.c.kdv_tutari,
        ]
        join_from = gf_tbl
        if cari_tbl is not None:
            join_from = join_from.outerjoin(cari_tbl, gf_tbl.c.cari_id == cari_tbl.c.id)
            cols.append(cari_tbl.c.unvan.label("cari_unvan"))
        for r in (
            session.execute(
                select(*cols).select_from(join_from).where(gf_tbl.c.id.in_(gf_ids))
            )
            .mappings()
            .all()
        ):
            gf_map[int(r["id"])] = dict(r)

    total_alloc_by_gf: dict[int, Decimal] = {
        int(gid): _q2(tot)
        for gid, tot in session.execute(
            select(
                YuklenilenKdvKalemleri.gelen_fatura_id,
                func.coalesce(func.sum(YuklenilenKdvKalemleri.yuklenilen_kdv_tutari), Decimal("0.00")),
            )
            .where(YuklenilenKdvKalemleri.gelen_fatura_id.in_(gf_ids))
            .group_by(YuklenilenKdvKalemleri.gelen_fatura_id)
        ).all()
    }

    enriched: list[dict[str, Any]] = []
    toplam_yuklenilen = Decimal("0.00")
    for rec in records:
        tutar = _q2(rec.yuklenilen_kdv_tutari)
        toplam_yuklenilen = _q2(toplam_yuklenilen + tutar)
        gf_info = gf_map.get(rec.gelen_fatura_id, {})
        fatura_toplam_kdv_try = (
            _to_try(gf_info.get("kdv_tutari"), gf_info.get("para_birimi"), gf_info.get("kur"))
            if gf_info
            else Decimal("0.00")
        )
        fatura_matrah_try = (
            _to_try(gf_info.get("matrah"), gf_info.get("para_birimi"), gf_info.get("kur"))
            if gf_info
            else Decimal("0.00")
        )
        toplam_dagitilan = total_alloc_by_gf.get(rec.gelen_fatura_id, tutar)
        kalan_kdv_try = max(Decimal("0.00"), _q2(fatura_toplam_kdv_try - toplam_dagitilan))
        kalan_info = resolve_kalan_kdv_durumu(kalan_kdv_try, fatura_toplam_kdv_try)

        enriched.append(
            {
                "id": rec.id,
                "kalem": rec,
                "donem_yil": rec.donem_yil,
                "donem_ay": rec.donem_ay,
                "donem_str": rec.donem_str,
                "donem_etiketi": rec.donem_etiketi,
                "gelen_fatura_id": rec.gelen_fatura_id,
                "gelen_fatura_no": gf_info.get("fatura_no") or f"#{rec.gelen_fatura_id}",
                "gelen_fatura_tarihi": gf_info.get("fatura_tarihi"),
                "tedarikci_unvan": gf_info.get("cari_unvan") or "-",
                "fatura_matrah_try": fatura_matrah_try,
                "fatura_toplam_kdv_try": fatura_toplam_kdv_try,
                "fatura_kalan_kdv_try": kalan_kdv_try,
                "fatura_kalan_durum": kalan_info["kod"],
                "fatura_kalan_onek": kalan_info["onek"],
                "fatura_kalan_css_suffix": kalan_info["css_suffix"],
                "gcb_id": rec.gcb_id,
                "gcb_no": rec.gcb.gcb_no if rec.gcb is not None else None,
                "yuklenilen_kdv_tutari": tutar,
                "aciklama": rec.aciklama,
                "olusturma_tarihi": rec.olusturma_tarihi,
            }
        )

    return {
        "rows": enriched,
        "toplam_yuklenilen_kdv": toplam_yuklenilen,
    }


def create_yuklenilen_kdv_kalemi(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None,
    kullanici_id: int | None = None,
) -> tuple[YuklenilenKdvKalemleri | None, list[str]]:
    """Yeni yüklenilen KDV paylaştırma kalemi ekler.

    - Başka firmaya ait `gelen_fatura_id` veya `gcb_id` bağlanamaz.
    - Aynı `gelen_fatura_id` için farklı dönemlere veya farklı GÇB'lere dağıtılan
      `yuklenilen_kdv_tutari` toplamı, gelen faturanın toplam KDV tutarını (TRY) aşamaz.
    """
    errors: list[str] = []
    if firma_id is None:
        return None, ["Aktif firma seçimi bulunamadı."]
    resolved_firma = int(firma_id)

    donem_yil: int | None = None
    donem_ay: int | None = None
    raw_donem = str(form.get("donem") or "").strip()
    raw_yil = str(form.get("donem_yil") or "").strip()
    raw_ay = str(form.get("donem_ay") or "").strip()
    if raw_yil.isdigit() and raw_ay.isdigit():
        donem_yil = int(raw_yil)
        donem_ay = int(raw_ay)
        if not (2000 <= donem_yil <= 2100 and 1 <= donem_ay <= 12):
            errors.append("Geçerli bir yüklenilen KDV dönemi (yıl/ay) giriniz.")
    elif raw_donem:
        try:
            _, start_d, _ = parse_donem(raw_donem)
            donem_yil = start_d.year
            donem_ay = start_d.month
        except ValueError as exc:
            errors.append(str(exc))
    else:
        errors.append("Yüklenilen KDV dönemi zorunludur.")

    if (
        donem_yil is not None
        and donem_ay is not None
        and 2000 <= donem_yil <= 2100
        and 1 <= donem_ay <= 12
    ):
        try:
            assert_kdv_donemi_acik(session, resolved_firma, date(donem_yil, donem_ay, 1))
        except KdvDonemKilitliError as exc:
            errors.append(str(exc))

    raw_gf_id = str(form.get("gelen_fatura_id") or "").strip()
    gf_row: dict[str, Any] | None = None
    if not raw_gf_id or not raw_gf_id.isdigit():
        errors.append("Geçerli bir gelen (alış/hizmet) faturası seçiniz.")
    else:
        gf_row = _fetch_company_gelen_fatura_row(
            session,
            int(raw_gf_id),
            resolved_firma,
            for_update=True,
        )
        if gf_row is None:
            errors.append("Seçilen gelen fatura bulunamadı veya aktif firmaya ait değil.")
        elif str(gf_row.get("durum") or "").upper() == "IPTAL":
            errors.append("İptal edilmiş gelen faturadan yüklenilen KDV paylaştırılamaz.")

    raw_gcb_id = str(form.get("gcb_id") or "").strip()
    gcb_obj: GcbKayitlari | None = None
    if raw_gcb_id:
        if not raw_gcb_id.isdigit():
            errors.append("Geçersiz GÇB seçimi.")
        else:
            gcb_obj = get_company_gcb(session, int(raw_gcb_id), resolved_firma)
            if gcb_obj is None:
                errors.append("Seçilen GÇB kaydı bulunamadı veya aktif firmaya ait değil.")

    try:
        tutar = parse_decimal(
            form.get("yuklenilen_kdv_tutari"),
            decimals=2,
            allow_negative=False,
        )
        if tutar <= Decimal("0.00"):
            errors.append("Yüklenilen KDV tutarı sıfırdan büyük olmalıdır.")
    except (ValueError, TypeError) as exc:
        tutar = Decimal("0.00")
        errors.append(f"Yüklenilen KDV tutarı geçersiz: {exc}")

    if gf_row is not None and tutar > Decimal("0.00"):
        fatura_toplam_kdv_try = _to_try(
            gf_row["kdv_tutari"],
            gf_row["para_birimi"],
            gf_row["kur"],
        )
        if fatura_toplam_kdv_try <= Decimal("0.00"):
            errors.append(
                f"'{gf_row['fatura_no']}' numaralı gelen faturada indirilebilir/yüklenilebilir KDV tutarı bulunmuyor."
            )
        else:
            mevcut_dagitilan = get_gelen_fatura_dagitilan_kdv_toplami(session, int(gf_row["id"]))
            yeni_toplam = _q2(mevcut_dagitilan + tutar)
            if yeni_toplam > fatura_toplam_kdv_try:
                kalan = max(Decimal("0.00"), _q2(fatura_toplam_kdv_try - mevcut_dagitilan))
                errors.append(
                    f"Yüklenilen KDV toplamı ({format_tr_number(yeni_toplam, 2)} TRY), "
                    f"'{gf_row['fatura_no']}' numaralı gelen faturanın toplam KDV tutarını "
                    f"({format_tr_number(fatura_toplam_kdv_try, 2)} TRY) aşamaz "
                    f"(Kalan dağıtılabilir KDV: {format_tr_number(kalan, 2)} TRY)."
                )

    if errors or gf_row is None or donem_yil is None or donem_ay is None:
        return None, errors

    aciklama = (str(form.get("aciklama") or "").strip()) or None
    rec = YuklenilenKdvKalemleri(
        firma_id=resolved_firma,
        donem_yil=donem_yil,
        donem_ay=donem_ay,
        gelen_fatura_id=int(gf_row["id"]),
        gcb_id=gcb_obj.id if gcb_obj is not None else None,
        yuklenilen_kdv_tutari=tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
        aciklama=aciklama,
    )
    session.add(rec)
    session.flush()

    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="OLUSTURMA",
        belge_kodu=f"YKDV-{rec.donem_str}-{rec.id}",
        gerekce=(
            f"Yüklenilen KDV dağıtımı eklendi: {gf_row['fatura_no']} -> {rec.donem_etiketi}"
            + (f" ({gcb_obj.gcb_no})" if gcb_obj is not None else "")
        ),
        sonraki={
            "gelen_fatura_no": gf_row["fatura_no"],
            "gcb_no": gcb_obj.gcb_no if gcb_obj is not None else None,
            "donem": rec.donem_str,
            "yuklenilen_kdv_tutari": rec.yuklenilen_kdv_tutari,
            "kullanici_id": kullanici_id,
        },
        firma_id=resolved_firma,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Yüklenilen KDV dağıtım kaydı oluşturulamadı."]
    return rec, []


def delete_yuklenilen_kdv_kalemi(
    session: Session,
    kalem: YuklenilenKdvKalemleri,
) -> tuple[bool, list[str]]:
    """Yüklenilen KDV paylaştırma kalemini siler ve denetim izi yazar (kilitli dönemde engellenir)."""
    try:
        assert_kdv_donemi_acik(session, kalem.firma_id, date(kalem.donem_yil, kalem.donem_ay, 1))
    except KdvDonemKilitliError as exc:
        return False, [str(exc)]

    belge_kodu = f"YKDV-{kalem.donem_str}-{kalem.id}"
    fid = kalem.firma_id
    onceki = {
        "donem": kalem.donem_str,
        "gelen_fatura_id": kalem.gelen_fatura_id,
        "gcb_id": kalem.gcb_id,
        "yuklenilen_kdv_tutari": kalem.yuklenilen_kdv_tutari,
    }
    session.delete(kalem)
    log_audit(
        session,
        modul="KASA_BANKA",
        islem_turu="SILME",
        belge_kodu=belge_kodu,
        onceki=onceki,
        firma_id=fid,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Yüklenilen KDV dağıtım kaydı silinemedi."]
    return True, []


def serialize_kdv_summary_json(summary: dict[str, Any]) -> dict[str, Any]:
    """Aylık KDV özeti sözlüğünü kesin Decimal string değerleriyle JSON yanıtına dönüştürür."""
    return {
        "ok": True,
        "donem": summary["donem"],
        "baslangic": summary["baslangic"].isoformat(),
        "bitis": summary["bitis"].isoformat(),
        "donem_kilitli": bool(summary.get("donem_kilitli", False)),
        "donem_kilit_tipi": summary.get("donem_kilit_tipi"),
        "donem_kilit_durumu": summary.get("donem_kilit_durumu", "acik"),
        "para_birimi": summary["para_birimi"],
        "hesaplanan_kdv": str(summary["hesaplanan_kdv"]),
        "ihrac_kayitli_kdv": str(summary.get("ihrac_kayitli_kdv", Decimal("0.00"))),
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
        "yuklenilen_kdv_toplam": str(summary.get("yuklenilen_kdv_toplam", Decimal("0.00"))),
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
                "ihrac_kayitli_ek_sure": bool(item.get("ihrac_kayitli_ek_sure", False)),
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
                "sure_durumu": (
                    item["ihrac_kayitli_sure"]["durum"]
                    if item["ihrac_kayitli_sure"] is not None
                    else None
                ),
            }
            for item in summary.get("gcb_faturalar", [])
        ],
        "ihrac_kayitli_acik_sayisi": len(summary.get("ihrac_kayitli_acik_faturalar", [])),
        "ihrac_kayitli_uyari_sayisi": len(summary.get("ihrac_kayitli_uyari_faturalar", [])),
    }
