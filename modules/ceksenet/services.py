"""Çek & Senet Yönetimi iş kuralları: Portföy girişi, Tahsil/Ödeme, Ciro, Karşılıksız, İade/İptal ve Vade KPI."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import asc, or_, select
from sqlalchemy.orm import Session, joinedload

from core.accounting import (
    cancel_cari_hareket,
    convert_payment_amount_to_invoice_currency,
    create_cari_hareket,
    generate_next_cek_senet_portfoy_no,
    get_invoice_paid_amount,
)
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import lock_for_update, safe_commit
from core.inventory import get_order_snapshot, get_sales_invoice_snapshot
from core.kmh_gecmis import validate_gecmis_tarihli_cikis
from core.models import (
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    Cariler,
    KasaBanka,
    KasaBankaHareketleri,
)
from core.tcmb import KurBulunamadiError, get_tcmb_rate_for_date
from core.utils import (
    code_upper,
    code_upper_opt,
    format_tr_number,
    parse_decimal,
    tr_upper,
    tr_upper_opt,
)
from modules.ceksenet.models import (
    CEK_SENET_DURUMLARI,
    CEK_SENET_TURLERI,
    CEK_SENET_YONLERI,
    CekKocanlari,
    CekKocanZayileri,
    CekSenetHareketleri,
    CekSenetler,
)

logger = logging.getLogger(__name__)
OPEN_CEK_DURUMLARI: tuple[str, ...] = ("PORTFOYDE", "TAHSILDE_BANKADA")


def _convert_amount_between_currencies(
    session: Session,
    *,
    tarih: date,
    amount: Decimal,
    src_pb: str,
    dst_pb: str,
    uygulanan_kur: Decimal | None,
) -> tuple[Decimal, Decimal]:
    """Çek tutarını seçilen Kasa/Banka hesabı dövizine kesin Decimal ile çevirir."""
    src = (src_pb or "TRY").upper()
    dst = (dst_pb or "TRY").upper()
    amt = amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

    if src == dst:
        return amt, Decimal("1.0000")

    if src in ("USD", "EUR") and dst == "TRY":
        rate = (
            uygulanan_kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            if uygulanan_kur is not None
            else Decimal("0.0000")
        )
        if rate <= Decimal("0.0000") or rate == Decimal("1.0000"):
            rate, _ = get_tcmb_rate_for_date(session, tarih, src)
        return (amt * rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP), rate

    if src == "TRY" and dst in ("USD", "EUR"):
        rate, _ = get_tcmb_rate_for_date(session, tarih, dst)
        if rate <= Decimal("0.0000"):
            raise ValueError(f"{dst} için geçerli çevrim kuru bulunamadı.")
        return (amt / rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP), rate

    src_try, _ = get_tcmb_rate_for_date(session, tarih, src)
    dst_try, _ = get_tcmb_rate_for_date(session, tarih, dst)
    if dst_try <= Decimal("0.0000"):
        raise ValueError(f"{dst} için geçerli çevrim kuru bulunamadı.")
    converted = ((amt * src_try) / dst_try).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    cross = (src_try / dst_try).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    return converted, cross


def list_active_cariler(session: Session, firma_id: int | None = None) -> list[Cariler]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if resolved_firma is not None:
        stmt = stmt.where(Cariler.firma_id == resolved_firma)
    return list(session.scalars(stmt).all())


def list_active_kasa_banka(
    session: Session,
    *,
    firma_id: int | None = None,
) -> list[KasaBanka]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(KasaBanka).where(KasaBanka.aktif.is_(True))
    if resolved_firma is not None:
        stmt = stmt.where(KasaBanka.firma_id == resolved_firma)
    return list(
        session.scalars(
            stmt.order_by(KasaBanka.hesap_tipi.asc(), KasaBanka.para_birimi.asc(), KasaBanka.hesap_adi.asc())
        ).all()
    )


def list_cek_kullanimi_bankalari(
    session: Session,
    *,
    firma_id: int | None = None,
) -> list[KasaBanka]:
    """Yalnızca çek karnesi / çek kullanımı aktif olan kendi banka hesaplarımızı listeler."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(KasaBanka).where(
        KasaBanka.aktif.is_(True),
        KasaBanka.hesap_tipi == "Banka",
        KasaBanka.cek_kullanimi_var.is_(True),
    )
    if resolved_firma is not None:
        stmt = stmt.where(KasaBanka.firma_id == resolved_firma)
    return list(
        session.scalars(
            stmt.order_by(KasaBanka.para_birimi.asc(), KasaBanka.hesap_adi.asc())
        ).all()
    )


def generate_kocan_yaprak_nolari(kocan: CekKocanlari) -> list[str]:
    """Koçan başlangıç numarası (başındaki sıfırları koruyarak) ve yaprak sayısı kadar sıralı yaprak no üretir."""
    raw_start = (kocan.baslangic_no or "").strip()
    if not raw_start.isdigit():
        return []
    width = len(raw_start)
    start_num = int(raw_start)
    count = max(0, int(kocan.yaprak_sayisi or 0))
    prefix = (kocan.seri_oneki or "").strip().upper()
    return [f"{prefix}{str(start_num + idx).zfill(width)}" for idx in range(count)]


def compute_kocan_stats(session: Session, kocan: CekKocanlari) -> dict[str, Any]:
    """Bir çek koçanının toplam/kullanılan/kalan yapraklarını, sıradaki boş noyu ve yaprak kırılımını hesaplar."""
    yaprak_nolari = generate_kocan_yaprak_nolari(kocan)
    leaf_set = set(yaprak_nolari)

    cek_stmt = (
        select(CekSenetler)
        .options(joinedload(CekSenetler.kesideci_cari))
        .where(
            CekSenetler.firma_id == kocan.firma_id,
            CekSenetler.evrak_turu == "CEK",
            CekSenetler.yon == "VERILEN",
            or_(
                CekSenetler.kocan_id == kocan.id,
                (CekSenetler.kasa_banka_hesap_id == kocan.kasa_banka_hesap_id)
                & (CekSenetler.belge_no.in_(leaf_set) if leaf_set else False),
            ),
        )
    )
    cek_rows = list(session.scalars(cek_stmt).unique().all())
    cek_by_no: dict[str, CekSenetler] = {}
    for c in cek_rows:
        bno = (c.belge_no or "").strip().upper()
        if bno in leaf_set and bno not in cek_by_no:
            cek_by_no[bno] = c

    zayi_rows = list(
        session.scalars(
            select(CekKocanZayileri)
            .options(joinedload(CekKocanZayileri.olusturan))
            .where(CekKocanZayileri.kocan_id == kocan.id)
        ).all()
    )
    zayi_by_no: dict[str, CekKocanZayileri] = {
        (z.yaprak_no or "").strip().upper(): z for z in zayi_rows
    }

    yapraklar: list[dict[str, Any]] = []
    kesilen_count = 0
    zayi_count = 0
    siradaki_no: str | None = None

    for idx, yno in enumerate(yaprak_nolari, start=1):
        yno_up = yno.upper()
        if yno_up in cek_by_no:
            kesilen_count += 1
            yapraklar.append(
                {
                    "sira": idx,
                    "yaprak_no": yno,
                    "durum": "KESILDI",
                    "cek": cek_by_no[yno_up],
                    "zayi": None,
                }
            )
        elif yno_up in zayi_by_no:
            zayi_count += 1
            yapraklar.append(
                {
                    "sira": idx,
                    "yaprak_no": yno,
                    "durum": "ZAYI",
                    "cek": None,
                    "zayi": zayi_by_no[yno_up],
                }
            )
        else:
            if siradaki_no is None:
                siradaki_no = yno
            yapraklar.append(
                {
                    "sira": idx,
                    "yaprak_no": yno,
                    "durum": "BOS",
                    "cek": None,
                    "zayi": None,
                }
            )

    toplam = len(yaprak_nolari)
    kullanilan = kesilen_count + zayi_count
    kalan = max(0, toplam - kullanilan)

    return {
        "kocan": kocan,
        "yaprak_nolari": yaprak_nolari,
        "yapraklar": yapraklar,
        "toplam_yaprak": toplam,
        "kesilen_yaprak": kesilen_count,
        "zayi_yaprak": zayi_count,
        "kullanilan_yaprak": kullanilan,
        "kalan_yaprak": kalan,
        "siradaki_yaprak_no": siradaki_no,
        "ilk_yaprak_no": yaprak_nolari[0] if yaprak_nolari else kocan.baslangic_no,
        "son_yaprak_no": yaprak_nolari[-1] if yaprak_nolari else kocan.baslangic_no,
    }


def list_cek_kocanlari(
    session: Session,
    *,
    firma_id: int | None = None,
    kasa_banka_hesap_id: int | None = None,
    only_active: bool = False,
    only_with_remaining: bool = False,
) -> list[dict[str, Any]]:
    """Aktif firmaya ait çek koçanlarını canlı yaprak istatistikleriyle listeler."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = (
        select(CekKocanlari)
        .options(joinedload(CekKocanlari.banka_hesap), joinedload(CekKocanlari.olusturan))
    )
    if resolved_firma is not None:
        stmt = stmt.where(CekKocanlari.firma_id == resolved_firma)
    if kasa_banka_hesap_id is not None:
        stmt = stmt.where(CekKocanlari.kasa_banka_hesap_id == kasa_banka_hesap_id)
    if only_active:
        stmt = stmt.where(CekKocanlari.aktif.is_(True))

    stmt = stmt.order_by(CekKocanlari.aktif.desc(), CekKocanlari.teslim_alma_tarihi.desc(), CekKocanlari.id.desc())
    kocanlar = list(session.scalars(stmt).unique().all())
    results: list[dict[str, Any]] = []
    for k in kocanlar:
        st = compute_kocan_stats(session, k)
        if only_with_remaining and st["kalan_yaprak"] <= 0:
            continue
        results.append(st)
    return results


def create_cek_kocani(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[CekKocanlari | None, list[str]]:
    """Çek kullanımı açık bir banka hesabı için yeni çek koçanı tanımlar."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    raw_kb = str(form.get("kasa_banka_hesap_id") or "").strip()
    kb = session.get(KasaBanka, int(raw_kb)) if raw_kb.isdigit() else None
    if (
        kb is None
        or not kb.aktif
        or kb.hesap_tipi != "Banka"
        or (kb.firma_id is not None and kb.firma_id != resolved_firma)
    ):
        errors.append("Geçerli ve aktif bir banka hesabı seçiniz.")
    elif not kb.cek_kullanimi_var:
        errors.append(
            "Seçilen banka hesabında 'Çek kullanımı var' seçeneği işaretli değil. Önce Banka tanımından açınız."
        )

    kocan_adi = tr_upper((form.get("kocan_adi") or "").strip())
    if not kocan_adi:
        errors.append("Koçan adı zorunludur.")

    default_pb = (kb.para_birimi or "TRY").upper() if kb is not None else "TRY"
    para_birimi = code_upper(form.get("para_birimi") or default_pb)
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir koçan para birimi seçiniz (TRY, USD, EUR).")

    seri_oneki = code_upper_opt(form.get("seri_oneki"))
    baslangic_no = "".join(str(form.get("baslangic_no") or "").split())
    if not baslangic_no or not baslangic_no.isdigit():
        errors.append("Başlangıç çek numarası yalnızca rakamlardan oluşmalıdır (örn. 0003850 veya 1001).")

    yaprak_sayisi = 0
    raw_yaprak = str(form.get("yaprak_sayisi") or "").strip()
    if raw_yaprak.isdigit():
        yaprak_sayisi = int(raw_yaprak)
    if yaprak_sayisi < 1 or yaprak_sayisi > 500:
        errors.append("Yaprak sayısı 1 ile 500 arasında bir tam sayı olmalıdır.")

    teslim_tarihi = date.today()
    raw_dt = str(form.get("teslim_alma_tarihi") or "").strip()
    if raw_dt:
        try:
            teslim_tarihi = date.fromisoformat(raw_dt)
        except ValueError:
            errors.append("Geçersiz teslim alma tarihi.")

    if errors or kb is None:
        return None, errors

    kocan = CekKocanlari(
        firma_id=resolved_firma,
        kasa_banka_hesap_id=kb.id,
        kocan_adi=kocan_adi[:100],
        para_birimi=para_birimi,
        seri_oneki=seri_oneki[:30] if seri_oneki else None,
        baslangic_no=baslangic_no[:40],
        yaprak_sayisi=yaprak_sayisi,
        teslim_alma_tarihi=teslim_tarihi,
        aktif=True,
        aciklama=tr_upper_opt(form.get("aciklama")),
        olusturan_id=user_id,
    )
    session.add(kocan)
    session.flush()

    yapraklar = generate_kocan_yaprak_nolari(kocan)
    log_audit(
        session,
        modul="CEK_SENET",
        islem_turu="OLUSTURMA",
        belge_kodu=f"KOCAN-{kocan.id}",
        gerekce=f"Yeni çek koçanı tanımlandı: {kocan.kocan_adi} [{kocan.para_birimi}] ({yapraklar[0]}..{yapraklar[-1]})",
        sonraki={
            "kocan_adi": kocan.kocan_adi,
            "para_birimi": kocan.para_birimi,
            "banka": kb.hesap_adi,
            "baslangic_no": kocan.baslangic_no,
            "yaprak_sayisi": kocan.yaprak_sayisi,
            "seri_oneki": kocan.seri_oneki,
        },
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Çek koçanı kaydedilemedi."]
    return kocan, []


def update_cek_kocani(
    session: Session,
    kocan: CekKocanlari,
    form: dict[str, Any],
) -> tuple[CekKocanlari | None, list[str]]:
    """Mevcut çek koçanının adını, para birimini, teslim tarihini ve açıklamasını günceller."""
    locked_kocan = lock_for_update(session, CekKocanlari, kocan.id)
    if locked_kocan is None:
        return None, ["Çek koçanı bulunamadı."]
    kocan = locked_kocan
    errors: list[str] = []
    kocan_adi = tr_upper((form.get("kocan_adi") or "").strip())
    if not kocan_adi:
        errors.append("Koçan adı zorunludur.")

    para_birimi = code_upper(form.get("para_birimi") or kocan.para_birimi or "TRY")
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir koçan para birimi seçiniz (TRY, USD, EUR).")

    stats = compute_kocan_stats(session, kocan)
    if para_birimi != (kocan.para_birimi or "TRY").upper() and stats["kesilen_yaprak"] > 0:
        errors.append(
            "Bu koçandan daha önce çek kesildiği için para birimi değiştirilemez."
        )

    teslim_tarihi = kocan.teslim_alma_tarihi
    raw_dt = str(form.get("teslim_alma_tarihi") or "").strip()
    if raw_dt:
        try:
            teslim_tarihi = date.fromisoformat(raw_dt)
        except ValueError:
            errors.append("Geçersiz teslim alma tarihi.")

    if errors:
        return None, errors

    onceki = {
        "kocan_adi": kocan.kocan_adi,
        "para_birimi": kocan.para_birimi,
        "teslim_alma_tarihi": kocan.teslim_alma_tarihi,
    }
    kocan.kocan_adi = kocan_adi[:100]
    kocan.para_birimi = para_birimi
    kocan.teslim_alma_tarihi = teslim_tarihi
    kocan.aciklama = tr_upper_opt(form.get("aciklama"))

    log_audit(
        session,
        modul="CEK_SENET",
        islem_turu="GUNCELLEME",
        belge_kodu=f"KOCAN-{kocan.id}",
        gerekce=f"Çek koçanı güncellendi: {kocan.kocan_adi} [{kocan.para_birimi}]",
        onceki=onceki,
        sonraki={
            "kocan_adi": kocan.kocan_adi,
            "para_birimi": kocan.para_birimi,
            "teslim_alma_tarihi": kocan.teslim_alma_tarihi,
        },
        firma_id=kocan.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Çek koçanı güncellenemedi."]
    return kocan, []


def mark_kocan_yaprak_zayi(
    session: Session,
    kocan: CekKocanlari,
    *,
    yaprak_no: str,
    gerekce: str,
    tarih_raw: str = "",
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Koçandaki boş bir çek yaprağını Zayi / İptal olarak işaretler ve numarasını sıradan düşer."""
    locked_kocan = lock_for_update(session, CekKocanlari, kocan.id)
    if locked_kocan is None:
        return False, ["Çek koçanı bulunamadı."]
    kocan = locked_kocan
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["Zayi / iptal yaprak için en az 5 karakter uzunluğunda gerekçe girmelisiniz."]

    target_no = code_upper(yaprak_no)
    stats = compute_kocan_stats(session, kocan)
    match = next((y for y in stats["yapraklar"] if y["yaprak_no"].upper() == target_no), None)
    if match is None:
        return False, [f"'{target_no}' yaprak numarası bu koçan aralığında bulunamadı."]
    if match["durum"] != "BOS":
        return False, [f"'{target_no}' yaprağı zaten '{match['durum']}' durumunda olduğu için zayi işaretlenemez."]

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return False, ["Geçersiz işlem tarihi."]

    zayi = CekKocanZayileri(
        firma_id=kocan.firma_id,
        kocan_id=kocan.id,
        yaprak_no=match["yaprak_no"],
        tarih=tarih,
        gerekce=clean_reason,
        olusturan_id=user_id,
    )
    session.add(zayi)
    log_audit(
        session,
        modul="CEK_SENET",
        islem_turu="IPTAL",
        belge_kodu=match["yaprak_no"],
        gerekce=f"Koçan yaprağı Zayi/İptal işaretlendi ({kocan.kocan_adi}): {clean_reason}",
        sonraki={"kocan_id": kocan.id, "yaprak_no": match["yaprak_no"], "durum": "ZAYI"},
        firma_id=kocan.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Zayi yaprak kaydedilemedi."]
    return True, []


def toggle_cek_kocani_aktif(
    session: Session,
    kocan: CekKocanlari,
) -> tuple[bool, str | None]:
    locked_kocan = lock_for_update(session, CekKocanlari, kocan.id)
    if locked_kocan is None:
        return False, "Çek koçanı bulunamadı."
    kocan = locked_kocan
    kocan.aktif = not bool(kocan.aktif)
    log_audit(
        session,
        modul="CEK_SENET",
        islem_turu="GUNCELLEME",
        belge_kodu=f"KOCAN-{kocan.id}",
        gerekce=f"Çek koçanı {'AKTİF' if kocan.aktif else 'PASİF'} yapıldı: {kocan.kocan_adi}",
        sonraki={"aktif": kocan.aktif},
        firma_id=kocan.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, err or "Koçan durumu güncellenemedi."
    return True, None


def list_cek_senetler(
    session: Session,
    *,
    q: str = "",
    evrak_turu: str = "",
    yon: str = "",
    durum: str = "",
    cari_id: str = "",
    vade_baslangic: str = "",
    vade_bitis: str = "",
    vade_filtre: str = "",
    firma_id: int | None = None,
) -> list[CekSenetler]:
    """Aktif firmanın çek ve senetlerini çoklu filtrelerle vade tarihine göre listeler."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = (
        select(CekSenetler)
        .join(Cariler, CekSenetler.kesideci_cari_id == Cariler.id)
        .options(
            joinedload(CekSenetler.kesideci_cari),
            joinedload(CekSenetler.olusturan),
            joinedload(CekSenetler.hareketler),
        )
    )
    if resolved_firma is not None:
        stmt = stmt.where(CekSenetler.firma_id == resolved_firma)

    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                CekSenetler.portfoy_no.ilike(like_raw),
                CekSenetler.belge_no.ilike(like_raw),
                CekSenetler.banka_adi.ilike(like_up),
                CekSenetler.sube_adi.ilike(like_up),
                CekSenetler.aciklama.ilike(like_up),
                Cariler.unvan.ilike(like_up),
                Cariler.cari_kodu.ilike(like_raw),
            )
        )

    tur_up = code_upper(evrak_turu)
    if tur_up in CEK_SENET_TURLERI:
        stmt = stmt.where(CekSenetler.evrak_turu == tur_up)

    yon_up = code_upper(yon)
    if yon_up in CEK_SENET_YONLERI:
        stmt = stmt.where(CekSenetler.yon == yon_up)

    durum_up = code_upper(durum)
    if durum_up in CEK_SENET_DURUMLARI:
        stmt = stmt.where(CekSenetler.durum == durum_up)

    if cari_id and str(cari_id).strip().isdigit():
        cid = int(str(cari_id).strip())
        stmt = stmt.where(
            or_(
                CekSenetler.kesideci_cari_id == cid,
                CekSenetler.ciro_cari_id == cid,
            )
        )

    if vade_baslangic:
        try:
            stmt = stmt.where(CekSenetler.vade_tarihi >= date.fromisoformat(vade_baslangic))
        except ValueError:
            pass
    if vade_bitis:
        try:
            stmt = stmt.where(CekSenetler.vade_tarihi <= date.fromisoformat(vade_bitis))
        except ValueError:
            pass

    vf = (vade_filtre or "").strip().lower()
    today = date.today()
    if vf == "yaklasan_7":
        stmt = stmt.where(
            CekSenetler.durum.in_(OPEN_CEK_DURUMLARI),
            CekSenetler.vade_tarihi >= today,
            CekSenetler.vade_tarihi <= today + timedelta(days=7),
        )
    elif vf == "yaklasan_3":
        stmt = stmt.where(
            CekSenetler.durum.in_(OPEN_CEK_DURUMLARI),
            CekSenetler.vade_tarihi >= today,
            CekSenetler.vade_tarihi <= today + timedelta(days=3),
        )
    elif vf == "riskli":
        stmt = stmt.where(
            or_(
                CekSenetler.durum == "KARSILIKSIZ",
                (CekSenetler.durum.in_(OPEN_CEK_DURUMLARI)) & (CekSenetler.vade_tarihi < today),
            )
        )

    stmt = stmt.order_by(asc(CekSenetler.vade_tarihi), asc(CekSenetler.id))
    return list(session.scalars(stmt).unique().all())


def get_cek_senet_kpi_summary(
    session: Session,
    *,
    firma_id: int | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Üst 4 KPI kartı + 3 gün içi vade hatırlatma bandı özetini kesin Decimal olarak hesaplar."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    ref_day = today or date.today()
    due_7 = ref_day + timedelta(days=7)
    due_3 = ref_day + timedelta(days=3)

    stmt = select(CekSenetler)
    if resolved_firma is not None:
        stmt = stmt.where(CekSenetler.firma_id == resolved_firma)
    all_rows = list(session.scalars(stmt).all())

    def _add_pb(bucket: dict[str, Decimal], pb: str, amt: Decimal) -> None:
        key = (pb or "TRY").upper()
        bucket[key] = (bucket.get(key, Decimal("0.00")) + amt).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )

    portfoy_alinan: dict[str, Decimal] = {}
    portfoy_alinan_cnt = 0
    odenecek_verilen: dict[str, Decimal] = {}
    odenecek_verilen_cnt = 0
    yaklasan_7: dict[str, Decimal] = {}
    yaklasan_7_cnt = 0
    yaklasan_3_cnt = 0
    riskli: dict[str, Decimal] = {}
    riskli_cnt = 0

    for c in all_rows:
        tutar = Decimal(c.tutar or Decimal("0.00")).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        pb = (c.para_birimi or "TRY").upper()
        is_open = c.durum in OPEN_CEK_DURUMLARI

        if is_open and c.yon == "ALINAN":
            _add_pb(portfoy_alinan, pb, tutar)
            portfoy_alinan_cnt += 1
        if is_open and c.yon == "VERILEN":
            _add_pb(odenecek_verilen, pb, tutar)
            odenecek_verilen_cnt += 1

        if is_open and ref_day <= c.vade_tarihi <= due_7:
            _add_pb(yaklasan_7, pb, tutar)
            yaklasan_7_cnt += 1
            if c.vade_tarihi <= due_3:
                yaklasan_3_cnt += 1

        if c.durum == "KARSILIKSIZ" or (is_open and c.vade_tarihi < ref_day):
            _add_pb(riskli, pb, tutar)
            riskli_cnt += 1

    return {
        "toplam_count": len(all_rows),
        "portfoy_alinan": portfoy_alinan,
        "portfoy_alinan_count": portfoy_alinan_cnt,
        "odenecek_verilen": odenecek_verilen,
        "odenecek_verilen_count": odenecek_verilen_cnt,
        "yaklasan_7": yaklasan_7,
        "yaklasan_7_count": yaklasan_7_cnt,
        "yaklasan_3_count": yaklasan_3_cnt,
        "riskli": riskli,
        "riskli_count": riskli_cnt,
    }


def create_cek_senet(
    session: Session,
    form: dict[str, Any],
    *,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[CekSenetler | None, list[str]]:
    """Yeni Alınan veya Verilen Çek/Senet kaydı oluşturur ve cari hesabına atomik işler."""
    errors: list[str] = []
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    evrak_turu = code_upper(form.get("evrak_turu") or "CEK")
    if evrak_turu not in CEK_SENET_TURLERI:
        errors.append("Geçerli bir evrak türü seçiniz (Çek veya Senet).")

    yon = code_upper(form.get("yon") or "ALINAN")
    if yon not in CEK_SENET_YONLERI:
        errors.append("Geçerli bir yön seçiniz (Alınan veya Verilen).")

    belge_no = code_upper_opt(form.get("belge_no"))
    raw_kocan_id = str(form.get("kocan_id") or "").strip()
    if not belge_no and not (evrak_turu == "CEK" and yon == "VERILEN" and raw_kocan_id.isdigit()):
        errors.append("Fiziksel çek yaprağı / senet numarası zorunludur.")

    raw_cari = str(form.get("kesideci_cari_id") or "").strip()
    cari = session.get(Cariler, int(raw_cari)) if raw_cari.isdigit() else None
    if cari is None or (cari.firma_id is not None and cari.firma_id != resolved_firma):
        cari = None
        errors.append("Geçerli bir cari hesap seçiniz.")

    duzenleme_tarihi = date.today()
    raw_duz = str(form.get("duzenleme_tarihi") or "").strip()
    if raw_duz:
        try:
            duzenleme_tarihi = date.fromisoformat(raw_duz)
        except ValueError:
            errors.append("Geçersiz düzenleme tarihi.")

    vade_tarihi: date | None = None
    raw_vade = str(form.get("vade_tarihi") or "").strip()
    if not raw_vade:
        errors.append("Vade tarihi zorunludur.")
    else:
        try:
            vade_tarihi = date.fromisoformat(raw_vade)
        except ValueError:
            errors.append("Geçersiz vade tarihi.")

    para_birimi = code_upper(form.get("para_birimi") or (cari.para_birimi if cari else "TRY"))
    if para_birimi not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz (TRY, USD, EUR).")

    tutar = Decimal("0.00")
    try:
        tutar = parse_decimal(form.get("tutar"), decimals=2, allow_negative=False)
        if tutar <= Decimal("0.00"):
            errors.append("Evrak tutarı sıfırdan büyük olmalıdır.")
    except ValueError as exc:
        errors.append(f"Tutar: {exc}")

    kur = Decimal("1.0000")
    raw_kur = str(form.get("uygulanan_kur") or "").strip()
    if para_birimi == "TRY":
        kur = Decimal("1.0000")
    elif raw_kur:
        try:
            kur = parse_decimal(raw_kur, decimals=4, allow_negative=False)
            if kur <= Decimal("0.0000"):
                errors.append("Kur değeri sıfırdan büyük olmalıdır.")
        except ValueError as exc:
            errors.append(f"Kur: {exc}")
    else:
        try:
            kur, _ = get_tcmb_rate_for_date(session, duzenleme_tarihi, para_birimi)
        except KurBulunamadiError as exc:
            errors.append(str(exc))
            kur = Decimal("1.0000")

    kasa_banka_hesap_id: int | None = None
    kocan_id: int | None = None
    banka_adi: str | None = None
    sube_adi: str | None = None
    hesap_no: str | None = None
    raw_kb = str(form.get("kasa_banka_hesap_id") or "").strip()

    if evrak_turu == "CEK" and yon == "VERILEN":
        # Verilen Çek (Kendi Çekimiz): çek kullanımı açık banka + aktif koçan + sıradaki yaprak + koçan dövizi ZORUNLU
        kb = session.get(KasaBanka, int(raw_kb)) if raw_kb.isdigit() else None
        if (
            kb is None
            or not kb.aktif
            or kb.hesap_tipi != "Banka"
            or (kb.firma_id is not None and kb.firma_id != resolved_firma)
        ):
            errors.append("Verilen çek için çekin kesildiği aktif bir kendi banka hesabınızı seçmelisiniz.")
        elif not kb.cek_kullanimi_var:
            errors.append(
                "Seçilen banka hesabında çek kullanımı aktif değil. Banka tanımından 'Çek kullanımı var' seçeneğini açınız."
            )
        else:
            kasa_banka_hesap_id = kb.id
            banka_adi = tr_upper_opt(kb.banka_adi or kb.hesap_adi)
            sube_adi = tr_upper_opt(kb.sube_adi)
            hesap_no = code_upper_opt(kb.hesap_no or kb.iban)

            kocan = (
                lock_for_update(session, CekKocanlari, int(raw_kocan_id))
                if raw_kocan_id.isdigit()
                else None
            )
            if (
                kocan is None
                or kocan.firma_id != resolved_firma
                or not kocan.aktif
                or kocan.kasa_banka_hesap_id != kb.id
            ):
                errors.append(
                    "Verilen çek için seçilen bankaya ait aktif bir çek koçanı seçmelisiniz."
                )
            else:
                kocan_pb = (kocan.para_birimi or kb.para_birimi or "TRY").upper()
                if para_birimi != kocan_pb:
                    errors.append(
                        f"Seçilen çek koçanı {kocan_pb} döviz cinsindedir; "
                        f"{para_birimi} çek kesmek için {para_birimi} çek koçanı seçmelisiniz."
                    )
                else:
                    k_stats = compute_kocan_stats(session, kocan)
                    next_leaf_no = k_stats["siradaki_yaprak_no"]
                    if not next_leaf_no:
                        errors.append("Seçilen çek koçanında boş yaprak kalmamıştır.")
                    else:
                        if not belge_no:
                            belge_no = next_leaf_no
                        elif belge_no.upper() != next_leaf_no.upper():
                            errors.append(
                                f"Verilen çek numarası seçilen koçanın sıradaki boş yaprak numarası ({next_leaf_no}) olmalıdır."
                            )
                        else:
                            belge_no = next_leaf_no
                        kocan_id = kocan.id
    elif evrak_turu == "CEK" and yon == "ALINAN":
        # Alınan Çek (Müşteri Çeki): banka adı zorunlu, şube opsiyonel; kendi banka hesabı tahsilatta seçilir
        banka_adi = tr_upper_opt(form.get("banka_adi"))
        sube_adi = tr_upper_opt(form.get("sube_adi"))
        if not banka_adi:
            errors.append("Alınan çek için çek bankası zorunludur.")
    else:
        # Senet (Alınan veya Verilen): banka ve koçan alanları uygulanmaz
        kasa_banka_hesap_id = None
        kocan_id = None
        banka_adi = None
        sube_adi = None
        hesap_no = None

    raw_sip = str(form.get("bagli_siparis_id") or "").strip()
    bagli_siparis_id: int | None = None
    if raw_sip.isdigit():
        sip_id_cand = int(raw_sip)
        sip_snap = get_order_snapshot(session, sip_id_cand)
        if sip_snap is None or sip_snap.get("firma_id") != resolved_firma:
            errors.append("Bağlanan sipariş bulunamadı veya aktif firmaya ait değil.")
        elif cari is not None and sip_snap.get("cari_id") != cari.id:
            errors.append("Bağlanan sipariş seçili cari hesaba ait değil.")
        else:
            bagli_siparis_id = int(sip_snap["id"])
    elif raw_sip:
        errors.append("Geçersiz bağlı sipariş numarası.")

    raw_ftr = str(form.get("bagli_fatura_id") or "").strip()
    bagli_fatura_id: int | None = None
    if raw_ftr.isdigit():
        ftr_id_cand = int(raw_ftr)
        ftr_snap = get_sales_invoice_snapshot(session, ftr_id_cand, for_update=True)
        if ftr_snap is None or ftr_snap.get("firma_id") != resolved_firma:
            errors.append("Bağlanan satış faturası bulunamadı veya aktif firmaya ait değil.")
        elif cari is not None and ftr_snap.get("cari_id") != cari.id:
            errors.append("Bağlanan satış faturası seçili cari hesaba ait değil.")
        elif ftr_snap.get("durum") != "ONAYLANDI":
            errors.append("Yalnızca ONAYLANDI durumundaki satış faturaları bağlanabilir.")
        else:
            bagli_fatura_id = int(ftr_snap["id"])
            f_pb = (ftr_snap.get("para_birimi") or para_birimi).upper()
            if tutar > Decimal("0.00"):
                f_toplam = Decimal(ftr_snap.get("genel_toplam") or Decimal("0.00")).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )
                try:
                    if para_birimi == f_pb:
                        odeme_fatura_pb = tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
                    else:
                        raw_f_kur = ftr_snap.get("kur")
                        f_kur: Decimal | None = None
                        if f_pb != "TRY":
                            if raw_f_kur is not None and Decimal(raw_f_kur) > Decimal("0.0000"):
                                f_kur = Decimal(raw_f_kur)
                            else:
                                f_kur, _ = get_tcmb_rate_for_date(
                                    session,
                                    ftr_snap.get("fatura_tarihi") or duzenleme_tarihi,
                                    f_pb,
                                )
                        odeme_fatura_pb = convert_payment_amount_to_invoice_currency(
                            tutar,
                            para_birimi,
                            f_pb,
                            payment_kur=kur if para_birimi != "TRY" else None,
                            fatura_kur=f_kur,
                            try_amount=tutar if para_birimi == "TRY" else None,
                        )
                    f_odenen = get_invoice_paid_amount(
                        session,
                        bagli_fatura_id,
                        firma_id=resolved_firma,
                        cari_id=ftr_snap.get("cari_id"),
                    )
                except ValueError as exc:
                    errors.append(str(exc))
                else:
                    f_kalan = max(
                        Decimal("0.00"),
                        (f_toplam - f_odenen).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                    )
                    if odeme_fatura_pb > f_kalan:
                        errors.append(
                            f"Çek/senet tutarı ({format_tr_number(odeme_fatura_pb, 2)} {f_pb}) "
                            f"bağlı faturanın kalan bakiyesini ({format_tr_number(f_kalan, 2)} {f_pb}) aşamaz."
                        )
    elif raw_ftr:
        errors.append("Geçersiz bağlı fatura numarası.")

    if errors or cari is None or vade_tarihi is None or not belge_no:
        return None, errors

    aciklama = tr_upper_opt(form.get("aciklama"))

    portfoy_no = generate_next_cek_senet_portfoy_no(
        session,
        firma_id=resolved_firma,
        evrak_turu=evrak_turu,
        ref_date=duzenleme_tarihi,
    )

    try:
        cek = CekSenetler(
            firma_id=resolved_firma,
            portfoy_no=portfoy_no,
            evrak_turu=evrak_turu,
            yon=yon,
            belge_no=belge_no[:60],
            kesideci_cari_id=cari.id,
            banka_adi=banka_adi[:120] if banka_adi else None,
            sube_adi=sube_adi[:120] if sube_adi else None,
            hesap_no=hesap_no[:60] if hesap_no else None,
            kasa_banka_hesap_id=kasa_banka_hesap_id,
            kocan_id=kocan_id,
            duzenleme_tarihi=duzenleme_tarihi,
            vade_tarihi=vade_tarihi,
            tutar=tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            para_birimi=para_birimi,
            uygulanan_kur=kur.quantize(RATE_QUANT, rounding=ROUND_HALF_UP),
            durum="PORTFOYDE",
            bagli_siparis_id=bagli_siparis_id,
            bagli_fatura_id=bagli_fatura_id,
            aciklama=aciklama,
            olusturan_id=user_id,
        )
        session.add(cek)
        session.flush()

        tur_lbl = "Çek" if evrak_turu == "CEK" else "Senet"
        banka_ek = f" - {banka_adi}" if banka_adi else ""
        if yon == "ALINAN":
            ch_tip = "ALINAN_CEK"
            ch_yon = "ALACAK"
            borc_v, alacak_v = Decimal("0.00"), cek.tutar
            ch_desc = f"Alınan {tur_lbl}: {cek.belge_no}{banka_ek} (Vade: {vade_tarihi.strftime('%d.%m.%Y')})"
        else:
            ch_tip = "VERILEN_CEK"
            ch_yon = "BORC"
            borc_v, alacak_v = cek.tutar, Decimal("0.00")
            ch_desc = f"Verilen {tur_lbl}: {cek.belge_no}{banka_ek} (Vade: {vade_tarihi.strftime('%d.%m.%Y')})"

        ch = create_cari_hareket(
            session,
            firma_id=resolved_firma,
            cari_id=cari.id,
            tarih=duzenleme_tarihi,
            hareket_tipi=ch_tip,
            islem_alt_tipi=ch_tip,
            yon=ch_yon,
            belge_no=cek.belge_no,
            aciklama=ch_desc[:300],
            para_birimi=para_birimi,
            borc=borc_v,
            alacak=alacak_v,
            kur_degeri=cek.uygulanan_kur,
            vade_tarihi=vade_tarihi,
            bagli_fatura_id=bagli_fatura_id,
            bagli_siparis_id=bagli_siparis_id,
            kaynak_modul="ceksenet",
            kaynak_id=cek.id,
            olusturan_id=user_id,
        )
        cek.son_cari_hareket_id = ch.id

        hist = CekSenetHareketleri(
            firma_id=resolved_firma,
            cek_senet_id=cek.id,
            tarih=duzenleme_tarihi,
            onceki_durum=None,
            yeni_durum="PORTFOYDE",
            ilgili_cari_id=cari.id,
            ilgili_kasa_banka_id=kasa_banka_hesap_id,
            cari_hareket_id=ch.id,
            aciklama=aciklama or f"{cek.yon_etiketi} {tur_lbl} portföye alındı",
            olusturan_id=user_id,
        )
        session.add(hist)

        log_audit(
            session,
            modul="CEK_SENET",
            islem_turu="OLUSTURMA",
            belge_kodu=cek.portfoy_no,
            gerekce=ch_desc,
            sonraki={
                "portfoy_no": cek.portfoy_no,
                "evrak_turu": cek.evrak_turu,
                "yon": cek.yon,
                "belge_no": cek.belge_no,
                "cari": cari.unvan,
                "tutar": cek.tutar,
                "para_birimi": cek.para_birimi,
                "vade_tarihi": cek.vade_tarihi,
            },
            firma_id=resolved_firma,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return None, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return None, [err or "Çek / Senet kaydedilemedi."]
    return cek, []


def send_to_bank_collection(
    session: Session,
    cek: CekSenetler,
    *,
    kasa_banka_hesap_id: int,
    tarih_raw: str = "",
    aciklama: str = "",
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Portföydeki alınan çek/senedi tahsile verilmek üzere bankaya devreder."""
    locked_cek = lock_for_update(session, CekSenetler, cek.id)
    if locked_cek is None:
        return False, ["Çek/senet kaydı bulunamadı."]
    cek = locked_cek

    if cek.yon != "ALINAN" or cek.durum != "PORTFOYDE":
        return False, ["Yalnızca portföydeki alınan çek/senetler bankaya tahsile verilebilir."]

    kb = session.get(KasaBanka, kasa_banka_hesap_id)
    if kb is None or not kb.aktif or kb.hesap_tipi != "Banka":
        return False, ["Geçerli ve aktif bir banka hesabı seçiniz."]
    if kb.firma_id is not None and kb.firma_id != cek.firma_id:
        return False, ["Seçilen banka hesabı aktif firmaya ait değil."]

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return False, ["Geçersiz işlem tarihi."]

    prev = cek.durum
    cek.durum = "TAHSILDE_BANKADA"
    cek.kasa_banka_hesap_id = kb.id
    note = (aciklama or "").strip() or f"{kb.hesap_adi} hesabına tahsile verildi."

    session.add(
        CekSenetHareketleri(
            firma_id=cek.firma_id,
            cek_senet_id=cek.id,
            tarih=tarih,
            onceki_durum=prev,
            yeni_durum="TAHSILDE_BANKADA",
            ilgili_kasa_banka_id=kb.id,
            aciklama=note,
            olusturan_id=user_id,
        )
    )
    log_audit(
        session,
        modul="CEK_SENET",
        islem_turu="GUNCELLEME",
        belge_kodu=cek.portfoy_no,
        gerekce=note,
        onceki={"durum": prev},
        sonraki={"durum": "TAHSILDE_BANKADA", "banka": kb.hesap_adi},
        firma_id=cek.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Bankaya tahsile verme işlemi kaydedilemedi."]
    return True, []


def settle_cek_senet(
    session: Session,
    cek: CekSenetler,
    *,
    kasa_banka_hesap_id: int,
    tarih_raw: str = "",
    aciklama: str = "",
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Vadesinde Tahsil Et (ALINAN -> TAHSIL_EDILDI) veya Öde (VERILEN -> ODENDI); Kasa/Bankaya işler, cari bakiye değişmez."""
    # Kanonik kilit sırası: KasaBanka -> CekSenetler
    kb = lock_for_update(session, KasaBanka, kasa_banka_hesap_id)
    if kb is None or not kb.aktif:
        return False, ["Geçerli ve aktif bir Kasa veya Banka hesabı seçiniz."]

    locked_cek = lock_for_update(session, CekSenetler, cek.id)
    if locked_cek is None:
        session.rollback()
        return False, ["Çek/senet kaydı bulunamadı."]
    cek = locked_cek

    if kb.firma_id is not None and kb.firma_id != cek.firma_id:
        session.rollback()
        return False, ["Seçilen Kasa/Banka hesabı aktif firmaya ait değil."]

    if cek.durum not in OPEN_CEK_DURUMLARI:
        session.rollback()
        return False, [f"'{cek.durum_etiketi}' durumundaki evrak tahsil edilemez / ödenemez."]

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return False, ["Geçersiz işlem tarihi."]

    prev = cek.durum
    is_alinan = cek.yon == "ALINAN"
    yeni_durum = "TAHSIL_EDILDI" if is_alinan else "ODENDI"
    kb_islem = "TAHSILAT" if is_alinan else "ODEME"
    tur_lbl = "Çek" if cek.evrak_turu == "CEK" else "Senet"
    note = (aciklama or "").strip() or (
        f"{tur_lbl} tahsilatı ({cek.belge_no} / {cek.portfoy_no})"
        if is_alinan
        else f"Verilen {tur_lbl.lower()} ödemesi ({cek.belge_no} / {cek.portfoy_no})"
    )

    try:
        src_pb = (cek.para_birimi or "TRY").upper()
        dst_pb = (kb.para_birimi or "TRY").upper()
        raw_cek_kur = cek.uygulanan_kur
        cek_kur_q = (
            Decimal(raw_cek_kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
            if raw_cek_kur is not None
            else Decimal("0.0000")
        )
        kur_kaynagi = "AYNI_DOVIZ" if src_pb == dst_pb else "CEK_KUR"
        kur_uyarisi: str | None = None
        if src_pb in ("USD", "EUR") and dst_pb == "TRY":
            if raw_cek_kur is None or cek_kur_q <= Decimal("0.0000"):
                kur_kaynagi = "TCMB_FALLBACK"
                kur_uyarisi = (
                    f"{src_pb} evrakta uygulanan_kur tanımlı olmadığı için {tarih.strftime('%d.%m.%Y')} "
                    "tarihli TCMB kuru kullanıldı."
                )
                logger.warning("settle_cek_senet [%s]: %s", cek.portfoy_no, kur_uyarisi)
            elif cek_kur_q == Decimal("1.0000"):
                kur_kaynagi = "TCMB_FALLBACK_KUR_1"
                kur_uyarisi = (
                    f"{src_pb} evrakta uygulanan_kur=1,0000 kayıtlı (kur girilmemiş varsayıldı); "
                    f"1,0000 yerine {tarih.strftime('%d.%m.%Y')} tarihli TCMB kuru kullanıldı."
                )
                logger.warning("settle_cek_senet [%s]: %s", cek.portfoy_no, kur_uyarisi)

        kb_tutar, used_rate = _convert_amount_between_currencies(
            session,
            tarih=tarih,
            amount=Decimal(cek.tutar),
            src_pb=src_pb,
            dst_pb=dst_pb,
            uygulanan_kur=cek_kur_q if cek_kur_q > Decimal("0.0000") else None,
        )
        if is_alinan:
            kb.apply_balance_change(kb_tutar)
        else:
            validate_gecmis_tarihli_cikis(session, kb, tarih=tarih, tutar=kb_tutar)
            kb.check_and_withdraw(kb_tutar)

        kb_hrk = KasaBankaHareketleri(
            firma_id=cek.firma_id,
            kasa_banka_id=kb.id,
            cari_id=cek.kesideci_cari_id,
            cari_hareket_id=None,  # Cari bakiye evrak girişinde işlendi; burada değişmez
            fatura_id=None,  # Fatura kapaması evrak girişindeki ALINAN_CEK cari hareketiyle sayılır; çift sayımı önler
            tarih=tarih,
            islem_turu=kb_islem,
            belge_no=cek.belge_no,
            aciklama=note[:300],
            tutar=kb_tutar,
            para_birimi=(kb.para_birimi or "TRY").upper(),
            cari_tutar=Decimal(cek.tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            cari_para_birimi=(cek.para_birimi or "TRY").upper(),
            kur_degeri=used_rate,
            durum="AKTİF",
            aktif=True,
            olusturan_id=user_id,
        )
        session.add(kb_hrk)
        session.flush()

        cek.durum = yeni_durum
        cek.kasa_banka_hesap_id = kb.id

        session.add(
            CekSenetHareketleri(
                firma_id=cek.firma_id,
                cek_senet_id=cek.id,
                tarih=tarih,
                onceki_durum=prev,
                yeni_durum=yeni_durum,
                ilgili_cari_id=cek.kesideci_cari_id,
                ilgili_kasa_banka_id=kb.id,
                kasa_banka_hareket_id=kb_hrk.id,
                aciklama=note,
                olusturan_id=user_id,
            )
        )
        log_audit(
            session,
            modul="CEK_SENET",
            islem_turu="TAHSILAT" if is_alinan else "ODEME",
            belge_kodu=cek.portfoy_no,
            gerekce=note,
            onceki={"durum": prev},
            sonraki={
                "durum": yeni_durum,
                "kasa_banka": kb.hesap_adi,
                "kb_tutar": kb_tutar,
                "kb_para_birimi": kb.para_birimi,
                "used_rate": used_rate,
                "kur_kaynagi": kur_kaynagi,
                **({"kur_uyarisi": kur_uyarisi} if kur_uyarisi else {}),
            },
            firma_id=cek.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Tahsilat / ödeme işlemi kaydedilemedi."]
    return True, []


def _require_cek_kur(cek: CekSenetler) -> tuple[Decimal | None, str | None]:
    """TRY evrak için 1.0000 döndürür; yabancı para çek/senette geçerli kur yoksa hata döndürür."""
    pb = (cek.para_birimi or "TRY").strip().upper()
    if pb == "TRY":
        return Decimal("1.0000"), None
    raw_kur = cek.uygulanan_kur
    if raw_kur is None:
        return None, (
            f"{pb} evrak için geçerli bir kur tanımlı değil. "
            "İşlemden önce evrak kurunu giriniz veya TCMB kurunu güncelleyiniz."
        )
    kur_q = Decimal(raw_kur).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    if kur_q <= Decimal("0.0000"):
        return None, (
            f"{pb} evrak için geçerli bir kur tanımlı değil (sıfır veya negatif). "
            "İşlemden önce evrak kurunu giriniz veya TCMB kurunu güncelleyiniz."
        )
    return kur_q, None


def endorse_cek_senet(
    session: Session,
    cek: CekSenetler,
    *,
    ciro_cari_id: int,
    tarih_raw: str = "",
    aciklama: str = "",
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """PORTFOYDE durumundaki Alınan Çek/Senedi tedarikçiye ciro eder (tedarikçi carisine BORÇ işlenir)."""
    locked_cek = lock_for_update(session, CekSenetler, cek.id)
    if locked_cek is None:
        return False, ["Çek/senet kaydı bulunamadı."]
    cek = locked_cek

    if cek.yon != "ALINAN" or cek.durum != "PORTFOYDE":
        return False, ["Yalnızca PORTFÖYDE durumundaki alınan çek/senetler ciro edilebilir."]

    hedef_cari = session.get(Cariler, ciro_cari_id)
    if hedef_cari is None or not hedef_cari.aktif:
        return False, ["Ciro edilecek geçerli ve aktif bir tedarikçi carisi seçiniz."]
    if hedef_cari.firma_id is not None and hedef_cari.firma_id != cek.firma_id:
        return False, ["Ciro edilecek cari aktif firmaya ait değil."]
    if hedef_cari.id == cek.kesideci_cari_id:
        return False, ["Çek/senet, onu veren aynı cariye ciro edilemez."]

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return False, ["Geçersiz ciro tarihi."]

    kur_q, kur_err = _require_cek_kur(cek)
    if kur_err or kur_q is None:
        return False, [kur_err or "Evrak kuru geçersiz."]

    prev = cek.durum
    tur_lbl = "Çek" if cek.evrak_turu == "CEK" else "Senet"
    banka_ek = f" - {cek.banka_adi}" if cek.banka_adi else ""
    note = (aciklama or "").strip() or f"Ciro Edilen {tur_lbl}: {cek.belge_no}{banka_ek} ({hedef_cari.unvan})"

    try:
        ch = create_cari_hareket(
            session,
            firma_id=cek.firma_id,
            cari_id=hedef_cari.id,
            tarih=tarih,
            hareket_tipi="CIRO_EDILEN_CEK",
            islem_alt_tipi="CIRO_EDILEN_CEK",
            yon="BORC",
            belge_no=cek.belge_no,
            aciklama=note[:300],
            para_birimi=cek.para_birimi,
            borc=Decimal(cek.tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            alacak=Decimal("0.00"),
            kur_degeri=kur_q,
            vade_tarihi=cek.vade_tarihi,
            kaynak_modul="ceksenet",
            kaynak_id=cek.id,
            olusturan_id=user_id,
        )

        cek.durum = "CIRO_EDILDI"
        cek.ciro_cari_id = hedef_cari.id
        cek.son_cari_hareket_id = ch.id

        session.add(
            CekSenetHareketleri(
                firma_id=cek.firma_id,
                cek_senet_id=cek.id,
                tarih=tarih,
                onceki_durum=prev,
                yeni_durum="CIRO_EDILDI",
                ilgili_cari_id=hedef_cari.id,
                cari_hareket_id=ch.id,
                aciklama=note,
                olusturan_id=user_id,
            )
        )
        log_audit(
            session,
            modul="CEK_SENET",
            islem_turu="CIRO",
            belge_kodu=cek.portfoy_no,
            gerekce=note,
            onceki={"durum": prev},
            sonraki={
                "durum": "CIRO_EDILDI",
                "ciro_cari": hedef_cari.unvan,
                "tutar": cek.tutar,
                "para_birimi": cek.para_birimi,
            },
            firma_id=cek.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Ciro işlemi kaydedilemedi."]
    return True, []


def mark_cek_senet_bounced(
    session: Session,
    cek: CekSenetler,
    *,
    gerekce: str,
    tarih_raw: str = "",
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Alınan Çek/Senedi KARŞILIKSIZ işaretler; müşteriyi tekrar BORÇLANDIRIR ve ciro edildiyse tedarikçiye ALACAK işler."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["Karşılıksız işlemi için en az 5 karakter uzunluğunda açıklama/gerekçe girmelisiniz."]

    locked_cek = lock_for_update(session, CekSenetler, cek.id)
    if locked_cek is None:
        return False, ["Çek/senet kaydı bulunamadı."]
    cek = locked_cek

    if cek.yon != "ALINAN":
        return False, ["Yalnızca alınan (müşteri) çek/senetler karşılıksız olarak işaretlenebilir."]
    if cek.durum not in ("PORTFOYDE", "TAHSILDE_BANKADA", "CIRO_EDILDI"):
        return False, [f"'{cek.durum_etiketi}' durumundaki evrak karşılıksız işaretlenemez."]

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return False, ["Geçersiz işlem tarihi."]

    prev = cek.durum
    tur_lbl = "Çek" if cek.evrak_turu == "CEK" else "Senet"
    ch_tip = "KARSILIKSIZ_CEK" if cek.evrak_turu == "CEK" else "KARSILIKSIZ_SENET"
    banka_part = cek.banka_adi or cek.portfoy_no
    musteri_desc = f"Karşılıksız {tur_lbl}: {cek.belge_no} - {banka_part} ({clean_reason})"[:300]
    tutar_q = Decimal(cek.tutar).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    kur_q, kur_err = _require_cek_kur(cek)
    if kur_err or kur_q is None:
        return False, [kur_err or "Evrak kuru geçersiz."]

    ciro_cari_obj: Cariler | None = None
    if prev == "CIRO_EDILDI" and cek.ciro_cari_id:
        ciro_cari_obj = session.get(Cariler, cek.ciro_cari_id)
        if ciro_cari_obj is None or (
            ciro_cari_obj.firma_id is not None and ciro_cari_obj.firma_id != cek.firma_id
        ):
            return False, ["Ciro edilen tedarikçi carisi bulunamadı veya aktif firmaya ait değil."]

    try:
        # 1) Çeki veren müşteriyi tekrar BORÇLANDIR
        ch_musteri = create_cari_hareket(
            session,
            firma_id=cek.firma_id,
            cari_id=cek.kesideci_cari_id,
            tarih=tarih,
            hareket_tipi=ch_tip,
            islem_alt_tipi=ch_tip,
            yon="BORC",
            belge_no=cek.belge_no,
            aciklama=musteri_desc,
            para_birimi=cek.para_birimi,
            borc=tutar_q,
            alacak=Decimal("0.00"),
            kur_degeri=kur_q,
            vade_tarihi=cek.vade_tarihi,
            bagli_fatura_id=cek.bagli_fatura_id,
            bagli_siparis_id=cek.bagli_siparis_id,
            kaynak_modul="ceksenet",
            kaynak_id=cek.id,
            olusturan_id=user_id,
        )

        # 2) Daha önce bir tedarikçiye ciro edildiyse, tedarikçi borcumuzu ALACAK kaydıyla geri yükle
        ch_ciro_id: int | None = None
        ciro_cari_unvan: str | None = None
        if prev == "CIRO_EDILDI" and ciro_cari_obj is not None:
            ciro_cari_unvan = ciro_cari_obj.unvan
            ciro_desc = f"Ciro {tur_lbl} İadesi (Karşılıksız): {cek.belge_no} - {banka_part}"[:300]
            ch_ciro = create_cari_hareket(
                session,
                firma_id=cek.firma_id,
                cari_id=ciro_cari_obj.id,
                tarih=tarih,
                hareket_tipi="CIRO_CEK_IADE",
                islem_alt_tipi="CIRO_CEK_IADE",
                yon="ALACAK",
                belge_no=cek.belge_no,
                aciklama=ciro_desc,
                para_birimi=cek.para_birimi,
                borc=Decimal("0.00"),
                alacak=tutar_q,
                kur_degeri=kur_q,
                vade_tarihi=cek.vade_tarihi,
                kaynak_modul="ceksenet",
                kaynak_id=cek.id,
                olusturan_id=user_id,
            )
            ch_ciro_id = ch_ciro.id

        cek.durum = "KARSILIKSIZ"
        cek.son_cari_hareket_id = ch_musteri.id

        session.add(
            CekSenetHareketleri(
                firma_id=cek.firma_id,
                cek_senet_id=cek.id,
                tarih=tarih,
                onceki_durum=prev,
                yeni_durum="KARSILIKSIZ",
                ilgili_cari_id=cek.kesideci_cari_id,
                cari_hareket_id=ch_musteri.id,
                aciklama=musteri_desc,
                olusturan_id=user_id,
            )
        )
        log_audit(
            session,
            modul="CEK_SENET",
            islem_turu="KARSILIKSIZ",
            belge_kodu=cek.portfoy_no,
            gerekce=clean_reason,
            onceki={"durum": prev, "ciro_cari_id": cek.ciro_cari_id},
            sonraki={
                "durum": "KARSILIKSIZ",
                "musteri_borc_hareket_id": ch_musteri.id,
                "ciro_tedarikci_alacak_hareket_id": ch_ciro_id,
                "ciro_cari": ciro_cari_unvan,
                "tutar": tutar_q,
                "para_birimi": cek.para_birimi,
            },
            firma_id=cek.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Karşılıksız işlemi kaydedilemedi."]
    return True, []


def cancel_or_return_cek_senet(
    session: Session,
    cek: CekSenetler,
    *,
    hedef_durum: str = "IADE_EDILDI",
    gerekce: str,
    tarih_raw: str = "",
    user_id: int | None = None,
) -> tuple[bool, list[str]]:
    """Portföydeki veya bankada tahsildeki çek/senedi gerekçeyle iade/iptal eder ve ilk cari hareketi geri alır."""
    clean_reason = (gerekce or "").strip()
    if len(clean_reason) < 5:
        return False, ["İade / iptal işlemi için en az 5 karakter uzunluğunda gerekçe girmelisiniz."]

    target = code_upper(hedef_durum or "IADE_EDILDI")
    if target not in ("IADE_EDILDI", "IPTAL"):
        target = "IADE_EDILDI"

    locked_cek = lock_for_update(session, CekSenetler, cek.id)
    if locked_cek is None:
        return False, ["Çek/senet kaydı bulunamadı."]
    cek = locked_cek

    if cek.durum not in OPEN_CEK_DURUMLARI:
        return False, [f"'{cek.durum_etiketi}' durumundaki evrak doğrudan iade/iptal edilemez."]

    tarih = date.today()
    if tarih_raw.strip():
        try:
            tarih = date.fromisoformat(tarih_raw.strip())
        except ValueError:
            return False, ["Geçersiz işlem tarihi."]

    prev = cek.durum
    try:
        cancelled_ch_id: int | None = None
        if cek.son_cari_hareket_id:
            if cancel_cari_hareket(session, cek.son_cari_hareket_id):
                cancelled_ch_id = cek.son_cari_hareket_id

        cek.durum = target
        session.add(
            CekSenetHareketleri(
                firma_id=cek.firma_id,
                cek_senet_id=cek.id,
                tarih=tarih,
                onceki_durum=prev,
                yeni_durum=target,
                ilgili_cari_id=cek.kesideci_cari_id,
                cari_hareket_id=cancelled_ch_id,
                aciklama=f"{'İade' if target == 'IADE_EDILDI' else 'İptal'}: {clean_reason}",
                olusturan_id=user_id,
            )
        )
        log_audit(
            session,
            modul="CEK_SENET",
            islem_turu="IADE" if target == "IADE_EDILDI" else "IPTAL",
            belge_kodu=cek.portfoy_no,
            gerekce=clean_reason,
            onceki={"durum": prev},
            sonraki={"durum": target, "iptal_cari_hareket_id": cancelled_ch_id},
            firma_id=cek.firma_id,
        )
        session.flush()
    except (ValueError, TypeError) as exc:
        session.rollback()
        return False, [str(exc)]

    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "İade / iptal işlemi kaydedilemedi."]
    return True, []


def get_cek_senet_detail(session: Session, cek_id: int) -> dict[str, Any] | None:
    cek = session.scalar(
        select(CekSenetler)
        .options(
            joinedload(CekSenetler.kesideci_cari),
            joinedload(CekSenetler.olusturan),
            joinedload(CekSenetler.hareketler).joinedload(CekSenetHareketleri.olusturan),
        )
        .where(CekSenetler.id == cek_id)
    )
    if cek is None:
        return None
    ciro_cari = session.get(Cariler, cek.ciro_cari_id) if cek.ciro_cari_id else None
    kasa_banka = session.get(KasaBanka, cek.kasa_banka_hesap_id) if cek.kasa_banka_hesap_id else None

    ilgili_cari_ids = {h.ilgili_cari_id for h in cek.hareketler if h.ilgili_cari_id}
    ilgili_cari_map = (
        {c.id: c for c in session.scalars(select(Cariler).where(Cariler.id.in_(ilgili_cari_ids))).all()}
        if ilgili_cari_ids
        else {}
    )
    ilgili_kb_ids = {h.ilgili_kasa_banka_id for h in cek.hareketler if h.ilgili_kasa_banka_id}
    ilgili_kb_map = (
        {
            k.id: k
            for k in session.scalars(select(KasaBanka).where(KasaBanka.id.in_(ilgili_kb_ids))).all()
        }
        if ilgili_kb_ids
        else {}
    )

    return {
        "cek": cek,
        "ciro_cari": ciro_cari,
        "kasa_banka": kasa_banka,
        "ilgili_cari_map": ilgili_cari_map,
        "ilgili_kb_map": ilgili_kb_map,
    }


def search_ceksenet_for_global_search(
    session: Session,
    query: str,
    firma_id: int | None = None,
) -> dict[str, Any] | None:
    matches = list_cek_senetler(session, q=query, firma_id=firma_id)[:10]
    if not matches:
        return None
    rows = []
    for c in matches:
        cari_ad = c.kesideci_cari.unvan if c.kesideci_cari else "-"
        rows.append(
            {
                "code": c.portfoy_no,
                "title": f"{cari_ad} • {c.tutar} {c.para_birimi} ({c.belge_no})",
                "subtitle": f"{c.yon_etiketi} {c.tur_etiketi} • Vade: {c.vade_tarihi.strftime('%d.%m.%Y')} • {c.durum_etiketi}",
                "endpoint": "ceksenet.ceksenet_detail",
                "params": {"cek_id": c.id},
            }
        )
    return {"title": "Çek & Senetler", "rows": rows}
