"""İş Ortaklıkları saf hesap motoru (`ortaklik_hesap`), TCMB kur çevirisi, atomik iş bağlama ve cari entegrasyonu."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import and_, desc, func, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import apply_cari_firma_bakiye_delta, cancel_cari_hareket
from core.audit import log_audit
from core.database import Base, lock_for_update, safe_commit
from core.inventory import get_lot_landed_cost_usd
from core.models import (
    MONEY_QUANT,
    RATE_QUANT,
    CariHareketleri,
    Cariler,
    DovizKurlari,
)
from core.utils import code_upper, parse_decimal, tr_upper
from modules.ortaklik.models import (
    ANAPARA_YONTEM_KODLARI,
    KAYNAK_TIPLERI,
    ORTAKLIK_DOVIZLERI,
    ORTAKLIK_DURUMLARI,
    SERMAYE_KAYNAK_TIPLERI,
    SERMAYE_TARAFLARI,
    SERMAYE_YONLERI,
    VERGI_DURUM_KODLARI,
    VERGI_MATRAH_KODLARI,
    OrtaklikDagitimlari,
    OrtaklikIsleri,
    Ortakliklar,
    OrtaklikSermayeleri,
    OrtaklikVergileri,
)

PCT_QUANT = Decimal("0.01")
TCMB_LOOKBACK_DAYS = 10


def _q2(val: Decimal) -> Decimal:
    return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return val.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)


def _naive_dt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


# ============================================================================
# 1. TCMB KUR ÇEVİRİSİ (10 GÜNLÜK GERİYE DÖNÜK ARAMA, 1.0000 VARSAYILMAZ)
# ============================================================================


def lookup_tcmb_exchange_rate(
    session: Session,
    tx_date: date,
    src_doviz: str,
    target_doviz: str,
) -> tuple[Decimal | None, date | None, str | None]:
    """TCMB döviz alış kurunu tx_date tarihinden geriye doğru en fazla 10 gün arar.

    Aynı döviz için 1.0000 döner. Farklı dövizde 10 gün içinde kur bulunamazsa hata döner (1.0000 varsaymaz).
    TRY -> USD/EUR için kur '1 USD/EUR = kur TRY' olarak döner (bölme ile kayıpsız çevrim).
    Diğer çiftlerde '1 src_doviz = kur target_doviz' olarak döner.
    """
    src = code_upper(src_doviz)
    dst = code_upper(target_doviz)
    if src not in ORTAKLIK_DOVIZLERI or dst not in ORTAKLIK_DOVIZLERI:
        return None, None, f"Geçersiz döviz çifti: {src} -> {dst}"
    if src == dst:
        return Decimal("1.0000"), tx_date, None

    min_date = tx_date - timedelta(days=TCMB_LOOKBACK_DAYS)
    row = session.scalar(
        select(DovizKurlari)
        .where(
            DovizKurlari.tarih <= tx_date,
            DovizKurlari.tarih >= min_date,
        )
        .order_by(desc(DovizKurlari.tarih))
        .limit(1)
    )
    if row is None:
        return (
            None,
            None,
            f"{tx_date.strftime('%d.%m.%Y')} tarihi ve önceki {TCMB_LOOKBACK_DAYS} gün içinde "
            f"{src}/{dst} TCMB döviz alış kuru bulunamadı.",
        )

    usd_alis = Decimal(row.usd_alis) if row.usd_alis else Decimal("0")
    eur_alis = Decimal(row.eur_alis) if row.eur_alis else Decimal("0")

    if src == "USD" and dst == "TRY":
        if usd_alis <= 0:
            return None, None, f"{row.tarih.strftime('%d.%m.%Y')} için geçerli USD alış kuru yok."
        return _q4(usd_alis), row.tarih, None
    if src == "EUR" and dst == "TRY":
        if eur_alis <= 0:
            return None, None, f"{row.tarih.strftime('%d.%m.%Y')} için geçerli EUR alış kuru yok."
        return _q4(eur_alis), row.tarih, None
    if src == "TRY" and dst == "USD":
        if usd_alis <= 0:
            return None, None, f"{row.tarih.strftime('%d.%m.%Y')} için geçerli USD alış kuru yok."
        return _q4(usd_alis), row.tarih, None
    if src == "TRY" and dst == "EUR":
        if eur_alis <= 0:
            return None, None, f"{row.tarih.strftime('%d.%m.%Y')} için geçerli EUR alış kuru yok."
        return _q4(eur_alis), row.tarih, None
    if src == "EUR" and dst == "USD":
        if usd_alis <= 0 or eur_alis <= 0:
            return None, None, f"{row.tarih.strftime('%d.%m.%Y')} için EUR/USD alış kurları eksik."
        return _q4(eur_alis / usd_alis), row.tarih, None
    if src == "USD" and dst == "EUR":
        if usd_alis <= 0 or eur_alis <= 0:
            return None, None, f"{row.tarih.strftime('%d.%m.%Y')} için USD/EUR alış kurları eksik."
        return _q4(usd_alis / eur_alis), row.tarih, None

    return None, None, f"Desteklenmeyen döviz çevirisi: {src} -> {dst}"


def convert_with_stored_rate(
    tutar: Decimal,
    src_doviz: str,
    target_doviz: str,
    kur: Decimal,
) -> Decimal:
    """Saklı kur değeriyle tutarı ortaklık dövizine kesin Decimal hassasiyetinde çevirir."""
    src = code_upper(src_doviz)
    dst = code_upper(target_doviz)
    if src == dst:
        return _q2(tutar)
    if kur is None or kur <= Decimal("0"):
        raise ValueError(f"{src}/{dst} döviz çevrimi için geçerli (sıfırdan büyük) kur zorunludur.")
    if src == "TRY" and dst in ("USD", "EUR"):
        return _q2(tutar / kur)
    return _q2(tutar * kur)


def _convert_amount_best_effort(
    session: Session,
    tutar: Decimal,
    src_doviz: str,
    target_doviz: str,
    tx_date: date,
    fallback_rate: Decimal | None = None,
) -> Decimal:
    """ERP kaynak belgelerini (fatura/sipariş/maliyet) ortaklık dövizine çevirir."""
    src = code_upper(src_doviz or "USD")
    dst = code_upper(target_doviz or "USD")
    if tutar == Decimal("0.00") or src == dst:
        return _q2(tutar)
    kur, _, err = lookup_tcmb_exchange_rate(session, tx_date, src, dst)
    if err is None and kur is not None and kur > Decimal("0"):
        return convert_with_stored_rate(tutar, src, dst, kur)
    # 10 gün içinde bulunamadıysa tx_date ve öncesindeki en son TCMB kuruna bak (gelecek tarihli kur seçilmez)
    latest = session.scalar(
        select(DovizKurlari)
        .where(DovizKurlari.tarih <= tx_date)
        .order_by(desc(DovizKurlari.tarih))
        .limit(1)
    )
    if latest is not None:
        usd_a = Decimal(latest.usd_alis or Decimal("0"))
        eur_a = Decimal(latest.eur_alis or Decimal("0"))
        if src == "USD" and dst == "TRY" and usd_a > 0:
            return _q2(tutar * usd_a)
        if src == "EUR" and dst == "TRY" and eur_a > 0:
            return _q2(tutar * eur_a)
        if src == "TRY" and dst == "USD" and usd_a > 0:
            return _q2(tutar / usd_a)
        if src == "TRY" and dst == "EUR" and eur_a > 0:
            return _q2(tutar / eur_a)
        if src == "EUR" and dst == "USD" and usd_a > 0 and eur_a > 0:
            return _q2(tutar * (eur_a / usd_a))
        if src == "USD" and dst == "EUR" and usd_a > 0 and eur_a > 0:
            return _q2(tutar * (usd_a / eur_a))
    if fallback_rate is not None and fallback_rate > Decimal("0"):
        return convert_with_stored_rate(tutar, src, dst, fallback_rate)
    raise ValueError(
        f"{tx_date.strftime('%d.%m.%Y')} tarihi için {src}/{dst} geçerli döviz kuru bulunamadı."
    )


# ============================================================================
# 2. BAĞLI İŞ CİRO & MALİYET ÇÖZÜMLEMESİ (DİNAMİK, YAZMAZ)
# ============================================================================


def _resolve_linked_job_financials(
    session: Session,
    job: OrtaklikIsleri,
    target_doviz: str,
) -> dict[str, Any]:
    """Tek bir OrtaklikIsleri kaydı için kod, özet, ciro, maliyet ve son değişiklik zamanını türetir."""
    tip = job.kaynak_tip
    kid = job.kaynak_id
    sip_tbl = Base.metadata.tables.get("siparisler")
    sip_k_tbl = Base.metadata.tables.get("siparis_kalemleri")
    sip_p_tbl = Base.metadata.tables.get("siparis_kalem_plakalari")
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    svk_k_tbl = Base.metadata.tables.get("sevkiyat_kalemleri")
    ftr_tbl = Base.metadata.tables.get("faturalar")
    ftr_k_tbl = Base.metadata.tables.get("fatura_kalemleri")
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    mal_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")

    kod = f"{tip}#{kid}"
    aciklama = "-"
    durum = "-"
    ciro = Decimal("0.00")
    maliyet = Decimal("0.00")
    latest_mod: datetime | None = None

    def _bump_mod(dt: datetime | None) -> None:
        nonlocal latest_mod
        ndt = _naive_dt(dt)
        if ndt is not None and (latest_mod is None or ndt > latest_mod):
            latest_mod = ndt

    def _sum_lots_cost(lot_ids: set[int], tx_date: date) -> Decimal:
        total_usd = Decimal("0.00")
        for lid in lot_ids:
            total_usd += get_lot_landed_cost_usd(session, lid)
            if lot_tbl is not None:
                lr = session.execute(
                    select(lot_tbl.c.updated_at).where(lot_tbl.c.id == lid)
                ).first()
                if lr:
                    _bump_mod(lr[0])
            if mal_tbl is not None:
                mr = session.scalar(
                    select(func.max(mal_tbl.c.updated_at)).where(mal_tbl.c.stok_lot_id == lid)
                )
                _bump_mod(mr)
        return _convert_amount_best_effort(session, total_usd, "USD", target_doviz, tx_date)

    if tip in ("SIPARIS", "PROFORMA") and sip_tbl is not None:
        row = session.execute(select(sip_tbl).where(sip_tbl.c.id == kid)).mappings().first()
        if row is not None:
            kod = str(row.get("siparis_no") or kod)
            durum = str(row.get("durum") or "-")
            aciklama = f"{row.get('belge_tipi') or tip} ({durum})"
            tx_date = row.get("siparis_tarihi") or date.today()
            _bump_mod(row.get("updated_at"))

            # 1) Ciro: Bağlı iptal olmayan faturalar varsa onlardan, yoksa onaylı/kesin sipariş ara_toplamından
            fatura_rows = (
                session.execute(
                    select(ftr_tbl).where(
                        ftr_tbl.c.siparis_id == kid,
                        ftr_tbl.c.durum != "İPTAL",
                    )
                )
                .mappings()
                .all()
                if ftr_tbl is not None
                else []
            )
            if fatura_rows:
                for fr in fatura_rows:
                    f_ara = Decimal(fr.get("ara_toplam") or Decimal("0.00"))
                    f_pb = str(fr.get("para_birimi") or "USD")
                    f_dt = fr.get("fatura_tarihi") or tx_date
                    ciro += _convert_amount_best_effort(session, f_ara, f_pb, target_doviz, f_dt)
                    _bump_mod(fr.get("updated_at"))
            elif durum != "İPTAL" and (tip == "SIPARIS" or durum != "TASLAK"):
                s_ara = Decimal(row.get("ara_toplam") or Decimal("0.00"))
                s_pb = str(row.get("para_birimi") or "USD")
                ciro = _convert_amount_best_effort(session, s_ara, s_pb, target_doviz, tx_date)

            # 2) Maliyet: Siparişe bağlı tüm lotların giydirilmiş maliyeti
            lot_ids: set[int] = set()
            if sip_k_tbl is not None:
                k_rows = session.execute(
                    select(sip_k_tbl.c.id, sip_k_tbl.c.rezerve_lot_id).where(
                        sip_k_tbl.c.siparis_id == kid
                    )
                ).all()
                k_ids = [int(r[0]) for r in k_rows]
                for _, rlid in k_rows:
                    if rlid:
                        lot_ids.add(int(rlid))
                if sip_p_tbl is not None and k_ids:
                    for (plid,) in session.execute(
                        select(sip_p_tbl.c.stok_lot_id).where(
                            sip_p_tbl.c.siparis_kalem_id.in_(k_ids)
                        )
                    ).all():
                        if plid:
                            lot_ids.add(int(plid))
            if svk_tbl is not None and svk_k_tbl is not None:
                sv_ids = [
                    int(r[0])
                    for r in session.execute(
                        select(svk_tbl.c.id).where(
                            svk_tbl.c.siparis_id == kid,
                            svk_tbl.c.durum != "İPTAL",
                        )
                    ).all()
                ]
                if sv_ids:
                    for (slid,) in session.execute(
                        select(svk_k_tbl.c.stok_lot_id).where(
                            svk_k_tbl.c.sevkiyat_id.in_(sv_ids)
                        )
                    ).all():
                        if slid:
                            lot_ids.add(int(slid))
            if fatura_rows and ftr_k_tbl is not None and "stok_lot_id" in ftr_k_tbl.c:
                f_ids = [int(fr["id"]) for fr in fatura_rows]
                for (flid,) in session.execute(
                    select(ftr_k_tbl.c.stok_lot_id).where(ftr_k_tbl.c.fatura_id.in_(f_ids))
                ).all():
                    if flid:
                        lot_ids.add(int(flid))
            maliyet = _sum_lots_cost(lot_ids, tx_date)

    elif tip == "SEVKIYAT" and svk_tbl is not None:
        row = session.execute(select(svk_tbl).where(svk_tbl.c.id == kid)).mappings().first()
        if row is not None:
            kod = str(row.get("sevkiyat_no") or kod)
            durum = str(row.get("durum") or "-")
            aciklama = f"Sevkiyat {row.get('konteyner_no') or ''}".strip()
            tx_date = row.get("sevkiyat_tarihi") or date.today()
            _bump_mod(row.get("updated_at"))

            fatura_rows = (
                session.execute(
                    select(ftr_tbl).where(
                        ftr_tbl.c.sevkiyat_id == kid,
                        ftr_tbl.c.durum != "İPTAL",
                    )
                )
                .mappings()
                .all()
                if ftr_tbl is not None
                else []
            )
            if fatura_rows:
                for fr in fatura_rows:
                    f_ara = Decimal(fr.get("ara_toplam") or Decimal("0.00"))
                    f_pb = str(fr.get("para_birimi") or "USD")
                    f_dt = fr.get("fatura_tarihi") or tx_date
                    ciro += _convert_amount_best_effort(session, f_ara, f_pb, target_doviz, f_dt)
                    _bump_mod(fr.get("updated_at"))
            lot_ids = set()
            if svk_k_tbl is not None:
                for (slid,) in session.execute(
                    select(svk_k_tbl.c.stok_lot_id).where(svk_k_tbl.c.sevkiyat_id == kid)
                ).all():
                    if slid:
                        lot_ids.add(int(slid))
            maliyet = _sum_lots_cost(lot_ids, tx_date)

    elif tip in ("BLOK", "PLAKA", "EBATLI") and lot_tbl is not None:
        row = session.execute(select(lot_tbl).where(lot_tbl.c.id == kid)).mappings().first()
        if row is not None:
            kod = str(
                row.get("blok_no") or row.get("kasa_no") or row.get("lot_no") or kod
            )
            durum = str(row.get("durum") or "-")
            aciklama = f"{row.get('cinsi') or tip} ({row.get('mevcut_miktar') or 0})"
            tx_date = row.get("alis_fatura_tarihi") or row.get("fatura_tarihi") or date.today()
            _bump_mod(row.get("updated_at"))

            # Blok kesildiyse alt plakaların faturalarını da ciroya dahil et
            tracked_lot_ids = {kid}
            if tip == "BLOK" and "kaynak_lot_id" in lot_tbl.c:
                for (child_id,) in session.execute(
                    select(lot_tbl.c.id).where(lot_tbl.c.kaynak_lot_id == kid)
                ).all():
                    tracked_lot_ids.add(int(child_id))

            # Satış faturası satırlarından ciro
            if ftr_tbl is not None and ftr_k_tbl is not None and "stok_lot_id" in ftr_k_tbl.c:
                f_rows = (
                    session.execute(
                        select(
                            ftr_k_tbl.c.satir_toplami,
                            ftr_tbl.c.para_birimi,
                            ftr_tbl.c.fatura_tarihi,
                            ftr_tbl.c.updated_at,
                        )
                        .select_from(ftr_k_tbl.join(ftr_tbl, ftr_k_tbl.c.fatura_id == ftr_tbl.c.id))
                        .where(
                            ftr_k_tbl.c.stok_lot_id.in_(tracked_lot_ids),
                            ftr_tbl.c.durum != "İPTAL",
                        )
                    )
                    .mappings()
                    .all()
                )
                for fr in f_rows:
                    st = Decimal(fr.get("satir_toplami") or Decimal("0.00"))
                    pb = str(fr.get("para_birimi") or "USD")
                    fdt = fr.get("fatura_tarihi") or tx_date
                    ciro += _convert_amount_best_effort(session, st, pb, target_doviz, fdt)
                    _bump_mod(fr.get("updated_at"))

            maliyet = _sum_lots_cost({kid}, tx_date)

    return {
        "id": job.id,
        "kaynak_tip": tip,
        "kaynak_id": kid,
        "kod": kod,
        "aciklama": aciklama,
        "durum": durum,
        "ciro": _q2(ciro),
        "maliyet": _q2(maliyet),
        "brut_kar": _q2(ciro - maliyet),
        "latest_mod": latest_mod,
    }


# ============================================================================
# 3. SAF HESAP ÇEKİRDEĞİ: ortaklik_hesap(session, ortaklik)
# ============================================================================


def ortaklik_hesap(
    session: Session,
    ortaklik: Ortakliklar,
    *,
    override_ciro: Decimal | None = None,
    override_maliyet: Decimal | None = None,
) -> dict[str, Any]:
    """Ortaklık için tüm ciro, maliyet, vergi, net kâr, anapara, pay, bakiye ve uyarıları saf biçimde hesaplar.

    Veritabanına hiçbir şey yazmaz; liste, çekmece, ekstre, Excel ve API bu tek fonksiyondan beslenir.
    """
    doviz = code_upper(ortaklik.doviz or "USD")
    bizim_pay = Decimal(ortaklik.bizim_pay or Decimal("0.00")).quantize(PCT_QUANT, rounding=ROUND_HALF_UP)
    ortak_pay = Decimal(ortaklik.ortak_pay or Decimal("0.00")).quantize(PCT_QUANT, rounding=ROUND_HALF_UP)

    # 1) Bağlı İşler -> Ciro & Maliyet
    is_detaylari: list[dict[str, Any]] = []
    latest_job_mod: datetime | None = None
    ciro = Decimal("0.00")
    maliyet = Decimal("0.00")

    for job in ortaklik.isler:
        jd = _resolve_linked_job_financials(session, job, doviz)
        is_detaylari.append(jd)
        ciro += jd["ciro"]
        maliyet += jd["maliyet"]
        if jd["latest_mod"] is not None and (
            latest_job_mod is None or jd["latest_mod"] > latest_job_mod
        ):
            latest_job_mod = jd["latest_mod"]

    if override_ciro is not None:
        ciro = _q2(override_ciro)
    else:
        ciro = _q2(ciro)
    if override_maliyet is not None:
        maliyet = _q2(override_maliyet)
    else:
        maliyet = _q2(maliyet)

    brut_kar = _q2(ciro - maliyet)

    # 2) Vergiler (Zararda kâr bazlı vergi kesinlikle 0!)
    vergi_detaylari: list[dict[str, Any]] = []
    toplam_vergi = Decimal("0.00")
    has_tahmini_vergi = False

    for v in ortaklik.vergiler:
        if v.durum == "tahmini":
            has_tahmini_vergi = True
        if v.matrah_tipi == "kar":
            oran = Decimal(v.oran or Decimal("0.0000"))
            hesaplanan = (
                _q2(brut_kar * (oran / Decimal("100")))
                if brut_kar > Decimal("0.00")
                else Decimal("0.00")
            )
        elif v.matrah_tipi == "ciro":
            oran = Decimal(v.oran or Decimal("0.0000"))
            hesaplanan = (
                _q2(ciro * (oran / Decimal("100")))
                if ciro > Decimal("0.00")
                else Decimal("0.00")
            )
        else:  # sabit
            hesaplanan = _q2(Decimal(v.tutar or Decimal("0.00")))

        toplam_vergi += hesaplanan
        vergi_detaylari.append(
            {
                "id": v.id,
                "ad": v.ad,
                "matrah_tipi": v.matrah_tipi,
                "oran": v.oran,
                "tutar": v.tutar,
                "durum": v.durum,
                "odeme_tarihi": v.odeme_tarihi,
                "aciklama": v.aciklama or "",
                "hesaplanan": hesaplanan,
            }
        )
    toplam_vergi = _q2(toplam_vergi)

    # 3) Net Kâr ve Paylar (Zarar da pay oranında paylaşılır)
    net_kar = _q2(brut_kar - toplam_vergi)
    bizim_kar_payi = _q2(net_kar * (bizim_pay / Decimal("100")))
    ortak_kar_payi = _q2(net_kar * (ortak_pay / Decimal("100")))

    # 4) Sermaye & Maliyet Katkısı (kârdan ikinci kez düşülmez!)
    biz_koydu = Decimal("0.00")
    biz_iade = Decimal("0.00")
    ortak_koydu = Decimal("0.00")
    ortak_iade = Decimal("0.00")
    sermaye_detaylari: list[dict[str, Any]] = []

    for s in ortaklik.sermayeler:
        cevrilen = convert_with_stored_rate(
            Decimal(s.tutar or Decimal("0.00")),
            s.doviz,
            doviz,
            s.kur,
        )
        if s.taraf == "biz":
            if s.yon == "koydu":
                biz_koydu += cevrilen
            else:
                biz_iade += cevrilen
        else:
            if s.yon == "koydu":
                ortak_koydu += cevrilen
            else:
                ortak_iade += cevrilen
        sermaye_detaylari.append(
            {
                "id": s.id,
                "taraf": s.taraf,
                "yon": s.yon,
                "tutar": _q2(Decimal(s.tutar or Decimal("0.00"))),
                "doviz": s.doviz,
                "kur": _q4(Decimal(s.kur or Decimal("1.0000"))),
                "cevrilen_tutar": cevrilen,
                "tarih": s.tarih,
                "kaynak_tip": s.kaynak_tip,
                "maliyet_kalem_id": s.maliyet_kalem_id,
                "aciklama": s.aciklama or "",
            }
        )

    biz_kalan_anapara = _q2(biz_koydu - biz_iade)
    ortak_kalan_anapara = _q2(ortak_koydu - ortak_iade)

    # 5) Ödenecek (Ayrı vs Önce İade — net kârı asla değiştirmez!)
    if ortaklik.anapara_yontemi == "ayri":
        biz_odenecek = bizim_kar_payi
        ortak_odenecek = ortak_kar_payi
    else:  # once_iade
        biz_odenecek = _q2(biz_kalan_anapara + bizim_kar_payi)
        ortak_odenecek = _q2(ortak_kalan_anapara + ortak_kar_payi)

    # 6) Dağıtımlar ve Kalan Bakiye
    biz_dagitilan = Decimal("0.00")
    ortak_dagitilan = Decimal("0.00")
    dagitim_detaylari: list[dict[str, Any]] = []
    latest_dagitim_dt: datetime | None = None

    for d in ortaklik.dagitimlar:
        cevrilen = convert_with_stored_rate(
            Decimal(d.tutar or Decimal("0.00")),
            d.doviz,
            doviz,
            d.kur,
        )
        if d.taraf == "biz":
            biz_dagitilan += cevrilen
        else:
            ortak_dagitilan += cevrilen
        ndt = _naive_dt(d.olusturma)
        if ndt is not None and (latest_dagitim_dt is None or ndt > latest_dagitim_dt):
            latest_dagitim_dt = ndt
        dagitim_detaylari.append(
            {
                "id": d.id,
                "taraf": d.taraf,
                "tutar": _q2(Decimal(d.tutar or Decimal("0.00"))),
                "doviz": d.doviz,
                "kur": _q4(Decimal(d.kur or Decimal("1.0000"))),
                "cevrilen_tutar": cevrilen,
                "tarih": d.tarih,
                "aciklama": d.aciklama or "",
                "cari_hareket_id": d.cari_hareket_id,
            }
        )

    biz_dagitilan = _q2(biz_dagitilan)
    ortak_dagitilan = _q2(ortak_dagitilan)
    biz_bakiye = _q2(biz_odenecek - biz_dagitilan)
    ortak_bakiye = _q2(ortak_odenecek - ortak_dagitilan)

    # 7) Nakit denkliği doğrulaması
    taraflarin_katkilari = _q2(biz_kalan_anapara + ortak_kalan_anapara)
    maliyetin_katki_disi_kalani = _q2(maliyet - taraflarin_katkilari)

    # 8) Otomatik Uyarılar
    uyarilar: list[str] = []
    if has_tahmini_vergi:
        uyarilar.append(
            "Bu ortaklıkta 'Tahmini' durumda vergi kalemleri bulunuyor; kesinleştirmeden önce kontrol ediniz."
        )
    pay_toplami = _q2(bizim_pay + ortak_pay)
    if pay_toplami < Decimal("100.00"):
        eksik = _q2(Decimal("100.00") - pay_toplami)
        uyarilar.append(
            f"Pay oranları toplamı %{pay_toplami} (%{eksik} dağıtılmamış pay bulunuyor)."
        )
    if (
        latest_dagitim_dt is not None
        and latest_job_mod is not None
        and latest_job_mod > latest_dagitim_dt
    ):
        uyarilar.append("Kârı dağıtılmış ortaklık satışı, dağıtım yeniden gözden geçirilmeli")

    return {
        "doviz": doviz,
        "anapara_yontemi": ortaklik.anapara_yontemi,
        "ciro": ciro,
        "maliyet": maliyet,
        "brut_kar": brut_kar,
        "toplam_vergi": toplam_vergi,
        "net_kar": net_kar,
        "bizim_pay": bizim_pay,
        "ortak_pay": ortak_pay,
        "bizim_kar_payi": bizim_kar_payi,
        "ortak_kar_payi": ortak_kar_payi,
        "biz_koydu": _q2(biz_koydu),
        "biz_iade": _q2(biz_iade),
        "biz_kalan_anapara": biz_kalan_anapara,
        "ortak_koydu": _q2(ortak_koydu),
        "ortak_iade": _q2(ortak_iade),
        "ortak_kalan_anapara": ortak_kalan_anapara,
        "taraflarin_katkilari": taraflarin_katkilari,
        "maliyetin_katki_disi_kalani": maliyetin_katki_disi_kalani,
        "biz_odenecek": biz_odenecek,
        "ortak_odenecek": ortak_odenecek,
        "biz_dagitilan": biz_dagitilan,
        "ortak_dagitilan": ortak_dagitilan,
        "biz_bakiye": biz_bakiye,
        "ortak_bakiye": ortak_bakiye,
        "is_sayisi": len(is_detaylari),
        "isler": is_detaylari,
        "sermayeler": sermaye_detaylari,
        "vergiler": vergi_detaylari,
        "dagitimlar": dagitim_detaylari,
        "uyarilar": uyarilar,
    }


# ============================================================================
# 4. CRUD & ATOMİK İŞ KURALLARI
# ============================================================================


def list_ortakliklar(
    session: Session,
    *,
    firma_id: int | None,
    q: str = "",
    durum: str = "",
    doviz: str = "",
) -> list[dict[str, Any]]:
    stmt = select(Ortakliklar).options(
        joinedload(Ortakliklar.ortak_cari),
        joinedload(Ortakliklar.isler),
        joinedload(Ortakliklar.sermayeler),
        joinedload(Ortakliklar.vergiler),
        joinedload(Ortakliklar.dagitimlar),
    )
    if firma_id is not None:
        stmt = stmt.where(Ortakliklar.firma_id == firma_id)
    if durum in ORTAKLIK_DURUMLARI:
        stmt = stmt.where(Ortakliklar.durum == durum)
    if doviz in ORTAKLIK_DOVIZLERI:
        stmt = stmt.where(Ortakliklar.doviz == doviz)

    rows = list(
        session.scalars(
            stmt.order_by(Ortakliklar.baslangic.desc(), Ortakliklar.id.desc())
        )
        .unique()
        .all()
    )

    q_up = tr_upper(q.strip()) if q else ""
    result: list[dict[str, Any]] = []
    for o in rows:
        if q_up:
            haystack = tr_upper(f"{o.ad} {o.ortak_gorunen_ad} {o.aciklama or ''}")
            if q_up not in haystack:
                continue
        hesap = ortaklik_hesap(session, o)
        result.append({"ortaklik": o, "hesap": hesap})
    return result


def get_ortaklik_for_company(
    session: Session,
    ortaklik_id: int,
    firma_id: int | None,
) -> Ortakliklar | None:
    stmt = (
        select(Ortakliklar)
        .options(
            joinedload(Ortakliklar.ortak_cari),
            joinedload(Ortakliklar.isler),
            joinedload(Ortakliklar.sermayeler),
            joinedload(Ortakliklar.vergiler),
            joinedload(Ortakliklar.dagitimlar),
        )
        .where(Ortakliklar.id == ortaklik_id)
    )
    if firma_id is not None:
        stmt = stmt.where(Ortakliklar.firma_id == firma_id)
    return session.scalars(stmt).unique().first()


def save_ortaklik(
    session: Session,
    data: Mapping[str, Any],
    *,
    firma_id: int,
    user_id: int | None = None,
    instance: Ortakliklar | None = None,
) -> tuple[Ortakliklar | None, list[str]]:
    errors: list[str] = []
    ad = (str(data.get("ad") or "")).strip()
    if not ad:
        errors.append("Ortaklık adı zorunludur.")

    raw_cari_id = str(data.get("ortak_cari_id") or "").strip()
    ortak_cari_id: int | None = int(raw_cari_id) if raw_cari_id.isdigit() else None
    ortak_ad = (str(data.get("ortak_ad") or "")).strip() or None
    if ortak_cari_id is not None:
        cari_obj = session.get(Cariler, ortak_cari_id)
        if cari_obj is None or (cari_obj.firma_id is not None and cari_obj.firma_id != firma_id):
            errors.append("Seçilen ortak cari kartı bulunamadı veya aktif firmaya ait değil.")
        ortak_ad = None
    elif not ortak_ad:
        errors.append("Ortak cari kartı seçiniz veya serbest ortak adı giriniz.")

    try:
        bizim_pay = parse_decimal(data.get("bizim_pay"), decimals=2, allow_negative=False)
    except ValueError:
        bizim_pay = Decimal("-1")
        errors.append("Geçerli bir bizim pay oranı giriniz.")
    try:
        ortak_pay = parse_decimal(data.get("ortak_pay"), decimals=2, allow_negative=False)
    except ValueError:
        ortak_pay = Decimal("-1")
        errors.append("Geçerli bir ortak pay oranı giriniz.")

    if bizim_pay >= Decimal("0") and ortak_pay >= Decimal("0"):
        if bizim_pay + ortak_pay > Decimal("100.00"):
            errors.append("Bizim pay ve ortak pay toplamı %100'ü aşamaz.")
        if bizim_pay + ortak_pay <= Decimal("0.00"):
            errors.append("Pay oranları toplamı sıfırdan büyük olmalıdır.")

    doviz = code_upper(str(data.get("doviz") or "USD"))
    if doviz not in ORTAKLIK_DOVIZLERI:
        errors.append("Geçerli bir döviz seçiniz (USD, EUR, TRY).")

    anapara_yontemi = str(data.get("anapara_yontemi") or "once_iade").strip().lower()
    if anapara_yontemi not in ANAPARA_YONTEM_KODLARI:
        errors.append("Geçerli bir anapara yöntemi seçiniz (once_iade / ayri).")

    durum = str(data.get("durum") or "Acik").strip()
    if durum not in ORTAKLIK_DURUMLARI:
        errors.append("Geçerli bir durum seçiniz (Acik / Kapandi).")

    raw_bas = str(data.get("baslangic") or "").strip()
    baslangic = date.today()
    if raw_bas:
        try:
            baslangic = date.fromisoformat(raw_bas)
        except ValueError:
            errors.append("Geçerli bir başlangıç tarihi giriniz.")

    raw_bit = str(data.get("bitis") or "").strip()
    bitis: date | None = None
    if raw_bit:
        try:
            bitis = date.fromisoformat(raw_bit)
        except ValueError:
            errors.append("Geçerli bir bitiş tarihi giriniz.")

    if errors:
        return None, errors

    is_new = instance is None
    if instance is None:
        instance = Ortakliklar(firma_id=firma_id, kullanici_id=user_id)
        session.add(instance)

    instance.ad = ad
    instance.ortak_cari_id = ortak_cari_id
    instance.ortak_ad = ortak_ad
    instance.bizim_pay = bizim_pay
    instance.ortak_pay = ortak_pay
    instance.doviz = doviz
    instance.anapara_yontemi = anapara_yontemi
    instance.durum = durum
    instance.baslangic = baslangic
    instance.bitis = bitis
    instance.aciklama = (str(data.get("aciklama") or "")).strip() or None

    session.flush()
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="OLUSTURMA" if is_new else "GUNCELLEME",
        belge_kodu=f"ORT-{instance.id}",
        gerekce=f"İş ortaklığı {'oluşturuldu' if is_new else 'güncellendi'}: {instance.ad}",
        sonraki={
            "id": instance.id,
            "ad": instance.ad,
            "bizim_pay": str(instance.bizim_pay),
            "ortak_pay": str(instance.ortak_pay),
            "doviz": instance.doviz,
            "anapara_yontemi": instance.anapara_yontemi,
            "durum": instance.durum,
        },
        firma_id=firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Ortaklık kaydedilemedi."]
    return instance, []


def delete_ortaklik(
    session: Session,
    ortaklik: Ortakliklar,
) -> tuple[bool, str, int]:
    """Cariye işlenmiş dağıtımı yoksa ortaklığı siler; varsa 409 ile reddeder."""
    locked = lock_for_update(session, Ortakliklar, ortaklik.id)
    if locked is None:
        return False, "Ortaklık kaydı bulunamadı.", 404
    ortaklik = locked

    posted = [d for d in ortaklik.dagitimlar if d.cari_hareket_id is not None]
    if posted:
        return (
            False,
            "Cariye işlenmiş dağıtımı bulunan ortaklık silinemez; önce ilgili cari kaydını geri alınız.",
            409,
        )

    oid = ortaklik.id
    ad = ortaklik.ad
    fid = ortaklik.firma_id
    session.delete(ortaklik)
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="SILME",
        belge_kodu=f"ORT-{oid}",
        gerekce=f"İş ortaklığı silindi: {ad}",
        onceki={"id": oid, "ad": ad},
        firma_id=fid,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Ortaklık silinemedi.", 400
    return True, f"'{ad}' ortaklığı silindi.", 200


# ============================================================================
# 5. ATOMİK ÇOKLU İŞ BAĞLAMA (404 / 409) & ADAY İŞ LİSTELEME
# ============================================================================


def _source_record_exists(
    session: Session,
    firma_id: int,
    kaynak_tip: str,
    kaynak_id: int,
) -> bool:
    if kaynak_tip in ("SIPARIS", "PROFORMA"):
        tbl = Base.metadata.tables.get("siparisler")
        if tbl is None:
            return False
        return (
            session.scalar(
                select(tbl.c.id).where(tbl.c.id == kaynak_id, tbl.c.firma_id == firma_id)
            )
            is not None
        )
    if kaynak_tip == "SEVKIYAT":
        tbl = Base.metadata.tables.get("sevkiyatlar")
        if tbl is None:
            return False
        return (
            session.scalar(
                select(tbl.c.id).where(tbl.c.id == kaynak_id, tbl.c.firma_id == firma_id)
            )
            is not None
        )
    if kaynak_tip in ("BLOK", "PLAKA", "EBATLI"):
        tbl = Base.metadata.tables.get("stok_lotlari")
        if tbl is None:
            return False
        return (
            session.scalar(
                select(tbl.c.id).where(tbl.c.id == kaynak_id, tbl.c.firma_id == firma_id)
            )
            is not None
        )
    return False


def link_jobs_atomic(
    session: Session,
    ortaklik: Ortakliklar,
    items: list[dict[str, Any]],
) -> tuple[list[OrtaklikIsleri], list[dict[str, Any]], int]:
    """Çoklu işi tek atomik işlemde bağlar. Biri bile eksik (404) veya başka ortaklığa bağlıysa (409) hiçbiri bağlanmaz."""
    if not items:
        return [], [{"error": "En az bir iş seçmelisiniz."}], 400

    missing: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    normalized: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()

    for raw in items:
        tip = str(raw.get("kaynak_tip") or "").strip().upper()
        try:
            kid = int(raw.get("kaynak_id") or 0)
        except (TypeError, ValueError):
            kid = 0
        if tip not in KAYNAK_TIPLERI or kid <= 0:
            missing.append({"kaynak_tip": tip, "kaynak_id": kid, "sebep": "Geçersiz kayıt kimliği"})
            continue
        pair = (tip, kid)
        if pair in seen:
            continue
        seen.add(pair)

        if not _source_record_exists(session, ortaklik.firma_id, tip, kid):
            missing.append({"kaynak_tip": tip, "kaynak_id": kid, "sebep": "Kaynak kayıt bulunamadı"})
            continue

        existing = session.scalar(
            select(OrtaklikIsleri).where(
                OrtaklikIsleri.firma_id == ortaklik.firma_id,
                OrtaklikIsleri.kaynak_tip == tip,
                OrtaklikIsleri.kaynak_id == kid,
            )
        )
        if existing is not None:
            other = session.get(Ortakliklar, existing.ortaklik_id)
            other_name = other.ad if other is not None else f"#{existing.ortaklik_id}"
            conflicts.append(
                {
                    "kaynak_tip": tip,
                    "kaynak_id": kid,
                    "sebep": f"Bu kayıt zaten '{other_name}' ortaklığına bağlı.",
                }
            )
            continue

        normalized.append(pair)

    if conflicts:
        return [], conflicts + missing, 409
    if missing:
        return [], missing, 404

    created: list[OrtaklikIsleri] = []
    for tip, kid in normalized:
        rec = OrtaklikIsleri(
            firma_id=ortaklik.firma_id,
            ortaklik_id=ortaklik.id,
            kaynak_tip=tip,
            kaynak_id=kid,
        )
        session.add(rec)
        created.append(rec)

    session.flush()
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="OLUSTURMA",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"{len(created)} adet iş ortaklığa bağlandı",
        sonraki={"isler": [{"kaynak_tip": c.kaynak_tip, "kaynak_id": c.kaynak_id} for c in created]},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session, duplicate_message="Seçilen işlerden biri zaten başka bir ortaklığa bağlı.")
    if not ok:
        return [], [{"error": err or "İşler bağlanamadı."}], 409
    return created, [], 201


def unlink_job(session: Session, ortaklik: Ortakliklar, is_id: int) -> tuple[bool, str]:
    rec = session.get(OrtaklikIsleri, is_id)
    if rec is None or rec.ortaklik_id != ortaklik.id:
        return False, "Bağlı iş kaydı bulunamadı."
    info = f"{rec.kaynak_tip}#{rec.kaynak_id}"
    session.delete(rec)
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="SILME",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Bağlı iş kaldırıldı: {info}",
        onceki={"kaynak_tip": rec.kaynak_tip, "kaynak_id": rec.kaynak_id},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Bağlı iş kaldırılamadı."
    return True, f"{info} ortaklıktan çıkarıldı."


def list_linkable_jobs(
    session: Session,
    *,
    firma_id: int,
    tab: str = "SIPARIS",
    q: str = "",
) -> list[dict[str, Any]]:
    """'İş Bağla' modalı için firma içi aday iş/lot kayıtlarını ve bağlılık durumlarını listeler."""
    tab_up = tab.strip().upper()
    linked_map: dict[tuple[str, int], int] = {
        (r.kaynak_tip, r.kaynak_id): r.ortaklik_id
        for r in session.scalars(
            select(OrtaklikIsleri).where(OrtaklikIsleri.firma_id == firma_id)
        ).all()
    }
    q_up = tr_upper(q.strip()) if q else ""
    rows: list[dict[str, Any]] = []

    if tab_up in ("SIPARIS", "PROFORMA"):
        sip_tbl = Base.metadata.tables.get("siparisler")
        cari_tbl = Base.metadata.tables.get("cariler")
        if sip_tbl is not None:
            j = sip_tbl.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id) if cari_tbl is not None else sip_tbl
            cols = [
                sip_tbl.c.id,
                sip_tbl.c.siparis_no,
                sip_tbl.c.belge_tipi,
                sip_tbl.c.durum,
                sip_tbl.c.ara_toplam,
                sip_tbl.c.para_birimi,
                sip_tbl.c.siparis_tarihi,
            ]
            if cari_tbl is not None:
                cols.append(cari_tbl.c.unvan.label("cari_unvan"))
            for r in (
                session.execute(
                    select(*cols)
                    .select_from(j)
                    .where(sip_tbl.c.firma_id == firma_id, sip_tbl.c.durum != "İPTAL")
                    .order_by(desc(sip_tbl.c.id))
                    .limit(100)
                )
                .mappings()
                .all()
            ):
                ktip = "PROFORMA" if str(r.get("belge_tipi") or "").upper() == "PROFORMA" else "SIPARIS"
                title = f"{r['siparis_no']} — {r.get('cari_unvan') or ''}".strip(" —")
                if q_up and q_up not in tr_upper(title):
                    continue
                rows.append(
                    {
                        "kaynak_tip": ktip,
                        "kaynak_id": int(r["id"]),
                        "kod": str(r["siparis_no"]),
                        "baslik": title,
                        "durum": str(r["durum"]),
                        "tutar": str(_q2(Decimal(r.get("ara_toplam") or Decimal("0.00")))),
                        "doviz": str(r.get("para_birimi") or "USD"),
                        "bagli_ortaklik_id": linked_map.get((ktip, int(r["id"]))),
                    }
                )

    elif tab_up == "SEVKIYAT":
        svk_tbl = Base.metadata.tables.get("sevkiyatlar")
        if svk_tbl is not None:
            for r in (
                session.execute(
                    select(
                        svk_tbl.c.id,
                        svk_tbl.c.sevkiyat_no,
                        svk_tbl.c.konteyner_no,
                        svk_tbl.c.durum,
                        svk_tbl.c.toplam_m2,
                    )
                    .where(svk_tbl.c.firma_id == firma_id, svk_tbl.c.durum != "İPTAL")
                    .order_by(desc(svk_tbl.c.id))
                    .limit(100)
                )
                .mappings()
                .all()
            ):
                title = f"{r['sevkiyat_no']} ({r.get('konteyner_no') or '-'})"
                if q_up and q_up not in tr_upper(title):
                    continue
                rows.append(
                    {
                        "kaynak_tip": "SEVKIYAT",
                        "kaynak_id": int(r["id"]),
                        "kod": str(r["sevkiyat_no"]),
                        "baslik": title,
                        "durum": str(r["durum"]),
                        "tutar": f"{r.get('toplam_m2') or 0} m²",
                        "doviz": "",
                        "bagli_ortaklik_id": linked_map.get(("SEVKIYAT", int(r["id"]))),
                    }
                )

    elif tab_up in ("BLOK", "PLAKA", "EBATLI"):
        lot_tbl = Base.metadata.tables.get("stok_lotlari")
        if lot_tbl is not None:
            for r in (
                session.execute(
                    select(
                        lot_tbl.c.id,
                        lot_tbl.c.lot_no,
                        lot_tbl.c.blok_no,
                        lot_tbl.c.kasa_no,
                        lot_tbl.c.cinsi,
                        lot_tbl.c.durum,
                        lot_tbl.c.mevcut_miktar,
                    )
                    .where(
                        lot_tbl.c.firma_id == firma_id,
                        func.upper(lot_tbl.c.kategori) == tab_up,
                    )
                    .order_by(desc(lot_tbl.c.id))
                    .limit(100)
                )
                .mappings()
                .all()
            ):
                kod = str(r.get("blok_no") or r.get("kasa_no") or r.get("lot_no") or f"#{r['id']}")
                title = f"{kod} — {r.get('cinsi') or tab_up}"
                if q_up and q_up not in tr_upper(title):
                    continue
                rows.append(
                    {
                        "kaynak_tip": tab_up,
                        "kaynak_id": int(r["id"]),
                        "kod": kod,
                        "baslik": title,
                        "durum": str(r.get("durum") or "-"),
                        "tutar": str(r.get("mevcut_miktar") or 0),
                        "doviz": "",
                        "bagli_ortaklik_id": linked_map.get((tab_up, int(r["id"]))),
                    }
                )

    return rows


# ============================================================================
# 6. SERMAYE / MALİYET KATKISI, VERGİ, DAĞITIM & CARİYE İŞLE / GERİ AL
# ============================================================================


def add_sermaye(
    session: Session,
    ortaklik: Ortakliklar,
    data: Mapping[str, Any],
) -> tuple[OrtaklikSermayeleri | None, str | None, int]:
    taraf = str(data.get("taraf") or "ortak").strip().lower()
    yon = str(data.get("yon") or "koydu").strip().lower()
    kaynak_tip = str(data.get("kaynak_tip") or "ELLE").strip().upper()
    if taraf not in SERMAYE_TARAFLARI:
        return None, "Geçersiz taraf (biz / ortak).", 400
    if yon not in SERMAYE_YONLERI:
        return None, "Geçersiz yön (koydu / iade).", 400
    if kaynak_tip not in SERMAYE_KAYNAK_TIPLERI:
        return None, "Geçersiz kaynak tipi (ELLE / MALIYET).", 400

    raw_mal_id = str(data.get("maliyet_kalem_id") or "").strip()
    maliyet_kalem_id: int | None = int(raw_mal_id) if raw_mal_id.isdigit() else None

    if maliyet_kalem_id is not None:
        mal_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")
        if mal_tbl is not None:
            mal_row = (
                session.execute(
                    select(mal_tbl.c.id, mal_tbl.c.firma_id).where(
                        mal_tbl.c.id == maliyet_kalem_id
                    )
                )
                .mappings()
                .first()
            )
            if mal_row is None:
                return None, "Seçilen maliyet kalemi bulunamadı.", 404
            if (
                mal_row.get("firma_id") is not None
                and int(mal_row["firma_id"]) != int(ortaklik.firma_id)
            ):
                return None, "Seçilen maliyet kalemi bu firmaya ait değil.", 403
        dup = session.scalar(
            select(OrtaklikSermayeleri.id).where(
                OrtaklikSermayeleri.maliyet_kalem_id == maliyet_kalem_id
            )
        )
        if dup is not None:
            return None, "Bu maliyet kalemi zaten bir ortaklık katkısı olarak eklenmiş.", 409

    try:
        tutar = parse_decimal(data.get("tutar"), decimals=2, allow_negative=False)
    except ValueError:
        return None, "Geçerli bir tutar giriniz.", 400
    if tutar <= Decimal("0.00"):
        return None, "Tutar sıfırdan büyük olmalıdır.", 400

    doviz = code_upper(str(data.get("doviz") or ortaklik.doviz))
    if doviz not in ORTAKLIK_DOVIZLERI:
        return None, "Geçersiz döviz.", 400

    raw_tarih = str(data.get("tarih") or "").strip()
    try:
        tarih = date.fromisoformat(raw_tarih) if raw_tarih else date.today()
    except ValueError:
        return None, "Geçerli bir tarih giriniz.", 400

    raw_kur = str(data.get("kur") or "").strip()
    if raw_kur:
        try:
            kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if kur <= Decimal("0"):
                return None, "Kur sıfırdan büyük olmalıdır.", 400
        except ValueError:
            return None, "Geçerli bir kur giriniz.", 400
    else:
        kur, _, err = lookup_tcmb_exchange_rate(session, tarih, doviz, ortaklik.doviz)
        if err or kur is None:
            return None, err or "TCMB kuru bulunamadı.", 400

    rec = OrtaklikSermayeleri(
        ortaklik_id=ortaklik.id,
        taraf=taraf,
        yon=yon,
        tutar=tutar,
        doviz=doviz,
        kur=kur,
        tarih=tarih,
        kaynak_tip=kaynak_tip,
        maliyet_kalem_id=maliyet_kalem_id,
        aciklama=(str(data.get("aciklama") or "")).strip() or None,
    )
    session.add(rec)
    session.flush()
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="OLUSTURMA",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Sermaye hareketi eklendi ({taraf}/{yon}: {tutar} {doviz})",
        sonraki={"id": rec.id, "taraf": taraf, "yon": yon, "tutar": str(tutar), "doviz": doviz, "kur": str(kur)},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, err or "Sermaye kaydı eklenemedi.", 400
    return rec, None, 201


def delete_sermaye(session: Session, ortaklik: Ortakliklar, sermaye_id: int) -> tuple[bool, str]:
    rec = session.get(OrtaklikSermayeleri, sermaye_id)
    if rec is None or rec.ortaklik_id != ortaklik.id:
        return False, "Sermaye kaydı bulunamadı."
    session.delete(rec)
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="SILME",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Sermaye hareketi silindi (#{sermaye_id})",
        onceki={"id": sermaye_id, "tutar": str(rec.tutar), "doviz": rec.doviz},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Sermaye kaydı silinemedi."
    return True, "Sermaye kaydı silindi."


def add_vergi(
    session: Session,
    ortaklik: Ortakliklar,
    data: Mapping[str, Any],
) -> tuple[OrtaklikVergileri | None, str | None]:
    ad = (str(data.get("ad") or "")).strip()
    if not ad:
        return None, "Vergi adı zorunludur."
    matrah_tipi = str(data.get("matrah_tipi") or "kar").strip().lower()
    if matrah_tipi not in VERGI_MATRAH_KODLARI:
        return None, "Geçersiz matrah tipi (kar / ciro / sabit)."
    durum = str(data.get("durum") or "tahmini").strip().lower()
    if durum not in VERGI_DURUM_KODLARI:
        return None, "Geçersiz vergi durumu (tahmini / kesinlesti / odendi)."

    oran: Decimal | None = None
    tutar: Decimal | None = None
    if matrah_tipi in ("kar", "ciro"):
        try:
            oran = parse_decimal(data.get("oran"), decimals=4, allow_negative=False)
        except ValueError:
            return None, "Geçerli bir vergi oranı (%) giriniz."
    else:
        try:
            tutar = parse_decimal(data.get("tutar"), decimals=2, allow_negative=False)
        except ValueError:
            return None, "Geçerli bir sabit vergi tutarı giriniz."

    odeme_tarihi: date | None = None
    raw_od = str(data.get("odeme_tarihi") or "").strip()
    if raw_od:
        try:
            odeme_tarihi = date.fromisoformat(raw_od)
        except ValueError:
            return None, "Geçerli bir ödeme tarihi giriniz."

    rec = OrtaklikVergileri(
        ortaklik_id=ortaklik.id,
        ad=ad,
        matrah_tipi=matrah_tipi,
        oran=oran,
        tutar=tutar,
        durum=durum,
        odeme_tarihi=odeme_tarihi,
        aciklama=(str(data.get("aciklama") or "")).strip() or None,
    )
    session.add(rec)
    session.flush()
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="OLUSTURMA",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Vergi kalemi eklendi: {ad}",
        sonraki={"id": rec.id, "ad": ad, "matrah_tipi": matrah_tipi, "durum": durum},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, err or "Vergi kalemi eklenemedi."
    return rec, None


def update_vergi_durum(
    session: Session,
    ortaklik: Ortakliklar,
    vergi_id: int,
    durum: str,
) -> tuple[bool, str]:
    rec = session.get(OrtaklikVergileri, vergi_id)
    if rec is None or rec.ortaklik_id != ortaklik.id:
        return False, "Vergi kaydı bulunamadı."
    if durum not in VERGI_DURUM_KODLARI:
        return False, "Geçersiz vergi durumu."
    rec.durum = durum
    if durum == "odendi" and rec.odeme_tarihi is None:
        rec.odeme_tarihi = date.today()
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="GUNCELLEME",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Vergi durumu '{durum}' olarak güncellendi: {rec.ad}",
        sonraki={"id": rec.id, "durum": durum},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Vergi durumu güncellenemedi."
    return True, "Vergi durumu güncellendi."


def delete_vergi(session: Session, ortaklik: Ortakliklar, vergi_id: int) -> tuple[bool, str]:
    rec = session.get(OrtaklikVergileri, vergi_id)
    if rec is None or rec.ortaklik_id != ortaklik.id:
        return False, "Vergi kaydı bulunamadı."
    session.delete(rec)
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="SILME",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Vergi kalemi silindi: {rec.ad}",
        onceki={"id": vergi_id, "ad": rec.ad},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Vergi kaydı silinemedi."
    return True, "Vergi kaydı silindi."


def add_dagitim(
    session: Session,
    ortaklik: Ortakliklar,
    data: Mapping[str, Any],
) -> tuple[OrtaklikDagitimlari | None, str | None, int]:
    taraf = str(data.get("taraf") or "ortak").strip().lower()
    if taraf not in SERMAYE_TARAFLARI:
        return None, "Geçersiz taraf (biz / ortak).", 400
    try:
        tutar = parse_decimal(data.get("tutar"), decimals=2, allow_negative=False)
    except ValueError:
        return None, "Geçerli bir dağıtım tutarı giriniz.", 400
    if tutar <= Decimal("0.00"):
        return None, "Dağıtım tutarı sıfırdan büyük olmalıdır.", 400

    doviz = code_upper(str(data.get("doviz") or ortaklik.doviz))
    if doviz not in ORTAKLIK_DOVIZLERI:
        return None, "Geçersiz döviz.", 400

    raw_tarih = str(data.get("tarih") or "").strip()
    try:
        tarih = date.fromisoformat(raw_tarih) if raw_tarih else date.today()
    except ValueError:
        return None, "Geçerli bir tarih giriniz.", 400

    raw_kur = str(data.get("kur") or "").strip()
    if raw_kur:
        try:
            kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if kur <= Decimal("0"):
                return None, "Kur sıfırdan büyük olmalıdır.", 400
        except ValueError:
            return None, "Geçerli bir kur giriniz.", 400
    else:
        kur, _, err = lookup_tcmb_exchange_rate(session, tarih, doviz, ortaklik.doviz)
        if err or kur is None:
            return None, err or "TCMB kuru bulunamadı.", 400

    rec = OrtaklikDagitimlari(
        ortaklik_id=ortaklik.id,
        taraf=taraf,
        tutar=tutar,
        doviz=doviz,
        kur=kur,
        tarih=tarih,
        aciklama=(str(data.get("aciklama") or "")).strip() or None,
    )
    session.add(rec)
    session.flush()
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="OLUSTURMA",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Dağıtım eklendi ({taraf}: {tutar} {doviz})",
        sonraki={"id": rec.id, "taraf": taraf, "tutar": str(tutar), "doviz": doviz, "kur": str(kur)},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, err or "Dağıtım eklenemedi.", 400
    return rec, None, 201


def post_dagitim_to_cari(
    session: Session,
    ortaklik: Ortakliklar,
    dagitim_id: int,
    *,
    user_id: int | None = None,
) -> tuple[bool, str, int]:
    """Dağıtım kaydını ortağın cari hesabına alacak olarak işler."""
    dag = lock_for_update(session, OrtaklikDagitimlari, dagitim_id)
    if dag is None or dag.ortaklik_id != ortaklik.id:
        return False, "Dağıtım kaydı bulunamadı.", 404
    if dag.cari_hareket_id is not None:
        return False, "Bu dağıtım zaten cari hesaba işlenmiş.", 409
    if ortaklik.ortak_cari_id is None:
        return False, "Cariye işlemek için ortaklıkta bir Ortak Cari Kartı seçili olmalıdır.", 400

    cari_hrk = CariHareketleri(
        firma_id=ortaklik.firma_id,
        cari_id=ortaklik.ortak_cari_id,
        tarih=dag.tarih,
        hareket_tipi="ORTAKLIK_DAGITIM",
        islem_alt_tipi="ORTAKLIK_DAGITIM",
        yon="ALACAK",
        belge_no=f"ORT-{ortaklik.id}-D{dag.id}",
        aciklama=f"{ortaklik.ad} — Ortaklık Dağıtımı" + (f" ({dag.aciklama})" if dag.aciklama else ""),
        para_birimi=dag.doviz,
        borc=Decimal("0.00"),
        alacak=_q2(Decimal(dag.tutar)),
        kur_degeri=_q4(Decimal(dag.kur)),
        uygulanan_kur=_q4(Decimal(dag.kur)),
        kaynak_modul="ortaklik",
        kaynak_id=dag.id,
        durum="AKTİF",
        aktif=True,
        olusturan_id=user_id,
    )
    session.add(cari_hrk)
    session.flush()

    apply_cari_firma_bakiye_delta(
        session,
        firma_id=ortaklik.firma_id,
        cari_id=ortaklik.ortak_cari_id,
        para_birimi=dag.doviz,
        alacak=_q2(Decimal(dag.tutar)),
    )
    dag.cari_hareket_id = cari_hrk.id
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="ONAY",
        belge_kodu=f"ORT-{ortaklik.id}-D{dag.id}",
        gerekce=f"Dağıtım ortağın cari hesabına alacak işlendi ({dag.tutar} {dag.doviz})",
        sonraki={"dagitim_id": dag.id, "cari_hareket_id": cari_hrk.id, "tutar": str(dag.tutar)},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Cariye işleme başarısız.", 400
    return True, "Dağıtım ortağın cari hesabına alacak olarak işlendi.", 200


def revert_dagitim_from_cari(
    session: Session,
    ortaklik: Ortakliklar,
    dagitim_id: int,
) -> tuple[bool, str, int]:
    """Cariye işlenmiş dağıtımın CariHareketleri kaydını gerçekten siler ve bakiyeyi geri alır."""
    dag = lock_for_update(session, OrtaklikDagitimlari, dagitim_id)
    if dag is None or dag.ortaklik_id != ortaklik.id:
        return False, "Dağıtım kaydı bulunamadı.", 404
    if dag.cari_hareket_id is None:
        return False, "Bu dağıtım cariye işlenmemiş.", 400

    hrk_id = dag.cari_hareket_id
    cari_hrk = lock_for_update(session, CariHareketleri, hrk_id)
    if cari_hrk is not None:
        cancel_cari_hareket(session, cari_hrk.id)

    dag.cari_hareket_id = None
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="IPTAL",
        belge_kodu=f"ORT-{ortaklik.id}-D{dag.id}",
        gerekce=f"Dağıtımın cari hareketi (#{hrk_id}) geri alındı ve iptal edildi",
        onceki={"dagitim_id": dag.id, "cari_hareket_id": hrk_id},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Cari kaydı geri alınamadı.", 400
    return True, "Cari hareketi geri alındı ve iptal edildi.", 200


def delete_dagitim(
    session: Session,
    ortaklik: Ortakliklar,
    dagitim_id: int,
) -> tuple[bool, str, int]:
    dag = lock_for_update(session, OrtaklikDagitimlari, dagitim_id)
    if dag is None or dag.ortaklik_id != ortaklik.id:
        return False, "Dağıtım kaydı bulunamadı.", 404
    if dag.cari_hareket_id is not None:
        return False, "Cariye işlenmiş dağıtım silinemez; önce 'Geri Al' ile cari kaydını kaldırınız.", 409
    session.delete(dag)
    log_audit(
        session,
        modul="ORTAKLIK",
        islem_turu="SILME",
        belge_kodu=f"ORT-{ortaklik.id}",
        gerekce=f"Dağıtım kaydı silindi (#{dagitim_id})",
        onceki={"id": dagitim_id, "tutar": str(dag.tutar)},
        firma_id=ortaklik.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Dağıtım silinemedi.", 400
    return True, "Dağıtım silindi.", 200


def list_selectable_cost_items(
    session: Session,
    *,
    firma_id: int,
) -> list[dict[str, Any]]:
    """Sermaye/Maliyet Katkısı için henüz ortaklık katkısına eklenmemiş ERP stok maliyet kalemlerini listeler."""
    mal_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")
    if mal_tbl is None:
        return []
    used_ids = {
        mid
        for (mid,) in session.execute(
            select(OrtaklikSermayeleri.maliyet_kalem_id).where(
                OrtaklikSermayeleri.maliyet_kalem_id.is_not(None)
            )
        ).all()
        if mid is not None
    }
    conds = [mal_tbl.c.firma_id == firma_id]
    if used_ids:
        conds.append(mal_tbl.c.id.notin_(used_ids))
    rows = (
        session.execute(
            select(
                mal_tbl.c.id,
                mal_tbl.c.maliyet_turu,
                mal_tbl.c.belge_no,
                mal_tbl.c.islem_tarihi,
                mal_tbl.c.tutar,
                mal_tbl.c.para_birimi,
                mal_tbl.c.usd_karsiligi,
                mal_tbl.c.aciklama,
            )
            .where(and_(*conds))
            .order_by(desc(mal_tbl.c.islem_tarihi), desc(mal_tbl.c.id))
            .limit(80)
        )
        .mappings()
        .all()
    )
    return [
        {
            "id": int(r["id"]),
            "maliyet_turu": str(r.get("maliyet_turu") or ""),
            "belge_no": str(r.get("belge_no") or ""),
            "tarih": r["islem_tarihi"].isoformat() if r.get("islem_tarihi") else date.today().isoformat(),
            "tutar": str(_q2(Decimal(r.get("tutar") or Decimal("0.00")))),
            "para_birimi": str(r.get("para_birimi") or "USD"),
            "usd_karsiligi": str(_q2(Decimal(r.get("usd_karsiligi") or Decimal("0.00")))),
            "aciklama": str(r.get("aciklama") or ""),
        }
        for r in rows
    ]
