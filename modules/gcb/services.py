"""GÇB (Gümrük Çıkış Beyannamesi) iş kuralları, otomatik TCMB Döviz Alış kapanış kuru ve belge bağlantıları."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import desc, func, or_, select, update
from sqlalchemy.orm import Session

from core.attachments import count_attachments_by_source, list_attachments
from core.audit import log_audit
from core.auth import get_active_firma_id
from core.database import Base, lock_for_update, safe_commit
from core.gcb import (
    list_linked_invoices_for_gcb,
    list_linked_shipments_for_gcb,
    resolve_gcb_kapanis_kuru,
)
from core.models import (
    GCB_DURUM_KODLARI,
    MONEY_QUANT,
    PARA_BIRIMLERI,
    RATE_QUANT,
    GcbKayitlari,
    TeslimSekilleri,
)
from core.tcmb import KurBulunamadiError
from core.utils import code_upper, code_upper_opt, parse_decimal, tr_upper, tr_upper_opt


def _parse_optional_iso_date(raw: Any, label: str, errors: list[str]) -> date | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    try:
        return date.fromisoformat(txt)
    except ValueError:
        errors.append(f"Geçersiz {label} formatı (YYYY-AA-GG olmalıdır).")
        return None


def list_active_teslim_sekilleri(session: Session) -> list[TeslimSekilleri]:
    return list(
        session.scalars(
            select(TeslimSekilleri)
            .where(TeslimSekilleri.aktif.is_(True))
            .order_by(TeslimSekilleri.sira_no.asc(), TeslimSekilleri.kod.asc())
        ).all()
    )


def list_gcb_kayitlari(
    session: Session,
    *,
    q: str = "",
    durum: str = "",
    doviz: str = "",
    baslangic: str = "",
    bitis: str = "",
    firma_id: int | None = None,
) -> list[dict[str, Any]]:
    """Aktif firmaya ait GÇB kayıtlarını bağlı fatura, sevkiyat ve evrak sayılarıyla döndürür."""
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(GcbKayitlari)
    if resolved_firma is not None:
        stmt = stmt.where(GcbKayitlari.firma_id == resolved_firma)

    if q:
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        stmt = stmt.where(
            or_(
                GcbKayitlari.gcb_no.ilike(like_raw),
                GcbKayitlari.gumruk_idaresi.ilike(like_up),
                GcbKayitlari.gtip_ozet.ilike(like_up),
                GcbKayitlari.notlar.ilike(like_raw),
            )
        )
    if durum and durum.upper() in GCB_DURUM_KODLARI:
        stmt = stmt.where(GcbKayitlari.durum == durum.upper())
    if doviz and doviz.upper() in PARA_BIRIMLERI:
        stmt = stmt.where(GcbKayitlari.doviz == doviz.upper())
    if baslangic:
        try:
            d_bas = date.fromisoformat(baslangic)
            stmt = stmt.where(
                or_(
                    GcbKayitlari.tescil_tarihi >= d_bas,
                    GcbKayitlari.fiili_ihrac_tarihi >= d_bas,
                )
            )
        except ValueError:
            pass
    if bitis:
        try:
            d_bit = date.fromisoformat(bitis)
            stmt = stmt.where(
                or_(
                    GcbKayitlari.tescil_tarihi <= d_bit,
                    GcbKayitlari.fiili_ihrac_tarihi <= d_bit,
                )
            )
        except ValueError:
            pass

    stmt = stmt.order_by(
        desc(GcbKayitlari.fiili_ihrac_tarihi),
        desc(GcbKayitlari.tescil_tarihi),
        desc(GcbKayitlari.id),
    )
    records = list(session.scalars(stmt).all())
    gcb_ids = [g.id for g in records]

    fatura_counts: dict[int, int] = {}
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is not None and gcb_ids:
        f_conds = [ftr_tbl.c.gcb_id.in_(gcb_ids), ftr_tbl.c.durum != "İPTAL"]
        if resolved_firma is not None:
            f_conds.append(ftr_tbl.c.firma_id == resolved_firma)
        for gid, cnt in session.execute(
            select(ftr_tbl.c.gcb_id, func.count(ftr_tbl.c.id))
            .where(*f_conds)
            .group_by(ftr_tbl.c.gcb_id)
        ).all():
            if gid is not None:
                fatura_counts[int(gid)] = int(cnt)

    sevkiyat_counts: dict[int, int] = {}
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    if svk_tbl is not None and gcb_ids:
        s_conds = [svk_tbl.c.gcb_id.in_(gcb_ids), svk_tbl.c.durum != "İPTAL"]
        if resolved_firma is not None:
            s_conds.append(svk_tbl.c.firma_id == resolved_firma)
        for gid, cnt in session.execute(
            select(svk_tbl.c.gcb_id, func.count(svk_tbl.c.id))
            .where(*s_conds)
            .group_by(svk_tbl.c.gcb_id)
        ).all():
            if gid is not None:
                sevkiyat_counts[int(gid)] = int(cnt)

    evrak_counts = count_attachments_by_source(
        session,
        firma_id=resolved_firma,
        kaynak_tip="GCB",
        kaynak_ids=gcb_ids,
    )

    return [
        {
            "gcb": g,
            "fatura_sayisi": fatura_counts.get(g.id, 0),
            "sevkiyat_sayisi": sevkiyat_counts.get(g.id, 0),
            "evrak_sayisi": evrak_counts.get(g.id, 0),
        }
        for g in records
    ]


def get_gcb_kpi_summary(
    session: Session,
    *,
    firma_id: int | None = None,
) -> dict[str, Any]:
    resolved_firma = firma_id if firma_id is not None else get_active_firma_id()
    stmt = select(GcbKayitlari)
    if resolved_firma is not None:
        stmt = stmt.where(GcbKayitlari.firma_id == resolved_firma)
    rows = list(session.scalars(stmt).all())

    taslak = sum(1 for r in rows if r.durum == "TASLAK")
    tescil = sum(1 for r in rows if r.durum == "TESCIL_EDILDI")
    kapandi = sum(1 for r in rows if r.durum == "KAPANDI")
    totals_by_pb: dict[str, Decimal] = {}
    kapandi_tl_toplam = Decimal("0.00")
    for r in rows:
        pb = (r.doviz or "USD").upper()
        tutar = Decimal(r.toplam_tutar or Decimal("0.00")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        totals_by_pb[pb] = (totals_by_pb.get(pb, Decimal("0.00")) + tutar).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
        if r.durum == "KAPANDI" and r.tl_tutari is not None:
            kapandi_tl_toplam = (kapandi_tl_toplam + r.tl_tutari).quantize(
                MONEY_QUANT, rounding=ROUND_HALF_UP
            )

    return {
        "toplam_count": len(rows),
        "taslak_count": taslak,
        "tescil_count": tescil,
        "acik_count": taslak + tescil,
        "kapandi_count": kapandi,
        "totals_by_pb": totals_by_pb,
        "kapandi_tl_toplam": kapandi_tl_toplam,
    }


def list_linkable_company_invoices(
    session: Session,
    *,
    firma_id: int,
    current_gcb_id: int | None = None,
) -> list[dict[str, Any]]:
    """GÇB'ye bağlanabilecek aktif firma ihracat / ihraç kayıtlı / satış faturalarını listeler."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if ftr_tbl is None:
        return []
    conds = [
        ftr_tbl.c.firma_id == firma_id,
        ftr_tbl.c.durum != "İPTAL",
        ftr_tbl.c.fatura_tipi != "KUR_FARKI",
    ]
    if current_gcb_id is not None:
        conds.append(
            or_(ftr_tbl.c.gcb_id.is_(None), ftr_tbl.c.gcb_id == current_gcb_id)
        )
    else:
        conds.append(ftr_tbl.c.gcb_id.is_(None))

    cols = [
        ftr_tbl.c.id,
        ftr_tbl.c.fatura_no,
        ftr_tbl.c.fatura_tipi,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.kur,
        ftr_tbl.c.ara_toplam,
        ftr_tbl.c.genel_toplam,
        ftr_tbl.c.durum,
        ftr_tbl.c.gcb_id,
    ]
    j = ftr_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, ftr_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    rows = (
        session.execute(
            select(*cols)
            .select_from(j)
            .where(*conds)
            .order_by(desc(ftr_tbl.c.fatura_tarihi), desc(ftr_tbl.c.id))
            .limit(300)
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def list_linkable_company_shipments(
    session: Session,
    *,
    firma_id: int,
    current_gcb_id: int | None = None,
) -> list[dict[str, Any]]:
    """GÇB'ye bağlanabilecek aktif firma sevkiyat kayıtlarını listeler."""
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if svk_tbl is None:
        return []
    conds = [
        svk_tbl.c.firma_id == firma_id,
        svk_tbl.c.durum != "İPTAL",
    ]
    if current_gcb_id is not None:
        conds.append(
            or_(svk_tbl.c.gcb_id.is_(None), svk_tbl.c.gcb_id == current_gcb_id)
        )
    else:
        conds.append(svk_tbl.c.gcb_id.is_(None))

    cols = [
        svk_tbl.c.id,
        svk_tbl.c.sevkiyat_no,
        svk_tbl.c.sevkiyat_tarihi,
        svk_tbl.c.konteyner_no,
        svk_tbl.c.bl_no,
        svk_tbl.c.gcb_id,
        svk_tbl.c.durum,
    ]
    j = svk_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, svk_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    rows = (
        session.execute(
            select(*cols)
            .select_from(j)
            .where(*conds)
            .order_by(desc(svk_tbl.c.sevkiyat_tarihi), desc(svk_tbl.c.id))
            .limit(300)
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def save_gcb_kaydi(
    session: Session,
    form: dict[str, Any],
    *,
    gcb: GcbKayitlari | None = None,
    firma_id: int | None = None,
    user_id: int | None = None,
) -> tuple[GcbKayitlari | None, list[str]]:
    """Yeni GÇB kaydı oluşturur veya mevcut kaydı günceller.

    - `fiili_ihrac_tarihi` girildiğinde / durum `KAPANDI` yapıldığında ilgili günün
      TCMB Döviz Alış Kuru otomatik çekilerek `kapanis_kuru` olarak dondurulur.
    - TCMB kuru bulunamazsa `KurBulunamadiError` yakalanır ve hata döndürülür (asla `1.0` yazılmaz).
    """
    errors: list[str] = []
    resolved_firma = (
        gcb.firma_id
        if gcb is not None
        else (firma_id if firma_id is not None else get_active_firma_id())
    )
    if resolved_firma is None:
        return None, ["Aktif firma bağlamı bulunamadı."]

    gcb_no = code_upper_opt(form.get("gcb_no"))
    if not gcb_no:
        errors.append("GÇB numarası zorunludur.")
    else:
        gcb_no = gcb_no[:60]
        dup_stmt = select(GcbKayitlari.id).where(
            GcbKayitlari.firma_id == resolved_firma,
            GcbKayitlari.gcb_no == gcb_no,
        )
        if gcb is not None:
            dup_stmt = dup_stmt.where(GcbKayitlari.id != gcb.id)
        if session.scalar(dup_stmt) is not None:
            errors.append(f"'{gcb_no}' GÇB numarası bu firmada zaten kayıtlı.")

    tescil_tarihi = _parse_optional_iso_date(form.get("tescil_tarihi"), "Tescil Tarihi", errors)
    fiili_ihrac_tarihi = _parse_optional_iso_date(
        form.get("fiili_ihrac_tarihi"), "Fiili İhraç (Kapanış) Tarihi", errors
    )

    raw_durum = str(form.get("durum") or "").strip().upper()
    if not raw_durum:
        if fiili_ihrac_tarihi is not None:
            durum = "KAPANDI"
        elif tescil_tarihi is not None:
            durum = "TESCIL_EDILDI"
        else:
            durum = gcb.durum if gcb is not None else "TASLAK"
    else:
        durum = raw_durum

    if durum not in GCB_DURUM_KODLARI:
        errors.append("Geçerli bir GÇB durumu seçiniz (TASLAK, TESCIL_EDILDI, KAPANDI).")

    if durum == "KAPANDI" and fiili_ihrac_tarihi is None:
        errors.append(
            "GÇB durumunu 'KAPANDI' yapmak için Fiili İhraç (Kapanış / İntaç) Tarihi girilmelidir."
        )

    if tescil_tarihi and fiili_ihrac_tarihi and fiili_ihrac_tarihi < tescil_tarihi:
        errors.append("Fiili ihraç (kapanış) tarihi, tescil tarihinden önce olamaz.")

    doviz = code_upper(form.get("doviz") or (gcb.doviz if gcb is not None else "USD"))
    if doviz not in PARA_BIRIMLERI:
        errors.append("Geçerli bir para birimi seçiniz (USD, EUR, TRY).")

    raw_tutar = str(form.get("toplam_tutar") or "").strip()
    toplam_tutar = Decimal("0.00")
    if raw_tutar:
        try:
            toplam_tutar = parse_decimal(raw_tutar, decimals=2, allow_negative=False)
        except ValueError as exc:
            errors.append(f"Toplam Tutar: {exc}")

    # Kapanış Kuru (TCMB Döviz Alış) dondurma kuralı
    kapanis_kuru: Decimal | None = None
    if fiili_ihrac_tarihi is not None and doviz in PARA_BIRIMLERI:
        keep_existing_frozen = (
            gcb is not None
            and gcb.kapanis_kuru is not None
            and gcb.fiili_ihrac_tarihi == fiili_ihrac_tarihi
            and (gcb.doviz or "").upper() == doviz
        )
        if keep_existing_frozen:
            kapanis_kuru = Decimal(gcb.kapanis_kuru).quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
        else:
            try:
                kapanis_kuru, _ = resolve_gcb_kapanis_kuru(session, fiili_ihrac_tarihi, doviz)
            except KurBulunamadiError as exc:
                errors.append(str(exc))

    # Form üzerinden gönderilen opsiyonel bağlı faturalar / sevkiyatlar için firma izolasyonu doğrulaması
    has_fatura_selection = "fatura_ids" in form or "fatura_ids_present" in form
    raw_fatura_ids = form.get("fatura_ids") or []
    if isinstance(raw_fatura_ids, (str, int)):
        raw_fatura_ids = [raw_fatura_ids]
    selected_fatura_ids: list[int] = []
    for x in raw_fatura_ids:
        sx = str(x).strip()
        if sx:
            if not sx.isdigit():
                errors.append("Geçersiz fatura seçimi.")
            else:
                selected_fatura_ids.append(int(sx))
    selected_fatura_ids = list(dict.fromkeys(selected_fatura_ids))

    ftr_tbl = Base.metadata.tables.get("faturalar")
    if selected_fatura_ids and ftr_tbl is not None:
        f_conds = [
            ftr_tbl.c.id.in_(selected_fatura_ids),
            ftr_tbl.c.firma_id == resolved_firma,
            ftr_tbl.c.durum != "İPTAL",
            ftr_tbl.c.fatura_tipi != "KUR_FARKI",
        ]
        if gcb is not None:
            f_conds.append(or_(ftr_tbl.c.gcb_id.is_(None), ftr_tbl.c.gcb_id == gcb.id))
        else:
            f_conds.append(ftr_tbl.c.gcb_id.is_(None))
        valid_fids = set(
            int(i)
            for i in session.scalars(select(ftr_tbl.c.id).where(*f_conds)).all()
        )
        if len(valid_fids) != len(selected_fatura_ids):
            errors.append(
                "Seçilen faturalardan biri bulunamadı, aktif firmaya ait değil veya başka bir GÇB'ye bağlı."
            )

    has_sevkiyat_selection = "sevkiyat_ids" in form or "sevkiyat_ids_present" in form
    raw_sevkiyat_ids = form.get("sevkiyat_ids") or []
    if isinstance(raw_sevkiyat_ids, (str, int)):
        raw_sevkiyat_ids = [raw_sevkiyat_ids]
    selected_sevkiyat_ids: list[int] = []
    for x in raw_sevkiyat_ids:
        sx = str(x).strip()
        if sx:
            if not sx.isdigit():
                errors.append("Geçersiz sevkiyat seçimi.")
            else:
                selected_sevkiyat_ids.append(int(sx))
    selected_sevkiyat_ids = list(dict.fromkeys(selected_sevkiyat_ids))

    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    if selected_sevkiyat_ids and svk_tbl is not None:
        s_conds = [
            svk_tbl.c.id.in_(selected_sevkiyat_ids),
            svk_tbl.c.firma_id == resolved_firma,
            svk_tbl.c.durum != "İPTAL",
        ]
        if gcb is not None:
            s_conds.append(or_(svk_tbl.c.gcb_id.is_(None), svk_tbl.c.gcb_id == gcb.id))
        else:
            s_conds.append(svk_tbl.c.gcb_id.is_(None))
        valid_sids = set(
            int(i)
            for i in session.scalars(select(svk_tbl.c.id).where(*s_conds)).all()
        )
        if len(valid_sids) != len(selected_sevkiyat_ids):
            errors.append(
                "Seçilen sevkiyatlardan biri bulunamadı, aktif firmaya ait değil veya başka bir GÇB'ye bağlı."
            )

    if errors or not gcb_no:
        return None, errors

    gumruk_idaresi = tr_upper_opt(form.get("gumruk_idaresi"))
    gtip_ozet = tr_upper_opt(form.get("gtip_ozet"))
    teslim_sekli = code_upper_opt(form.get("teslim_sekli"))
    notlar = (str(form.get("notlar") or "").strip()) or None

    is_new = gcb is None
    if is_new:
        rec = GcbKayitlari(
            firma_id=resolved_firma,
            gcb_no=gcb_no,
            tescil_tarihi=tescil_tarihi,
            fiili_ihrac_tarihi=fiili_ihrac_tarihi,
            gumruk_idaresi=gumruk_idaresi[:160] if gumruk_idaresi else None,
            gtip_ozet=gtip_ozet[:240] if gtip_ozet else None,
            teslim_sekli=teslim_sekli[:24] if teslim_sekli else None,
            doviz=doviz,
            toplam_tutar=toplam_tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
            kapanis_kuru=kapanis_kuru,
            durum=durum,
            notlar=notlar,
            olusturan_id=user_id,
        )
        session.add(rec)
        session.flush()
    else:
        locked_gcb = lock_for_update(session, GcbKayitlari, gcb.id)
        if locked_gcb is None:
            session.rollback()
            return None, ["GÇB kaydı bulunamadı."]
        rec = locked_gcb
        onceki = {
            "gcb_no": rec.gcb_no,
            "durum": rec.durum,
            "fiili_ihrac_tarihi": rec.fiili_ihrac_tarihi.isoformat() if rec.fiili_ihrac_tarihi else None,
            "kapanis_kuru": str(rec.kapanis_kuru) if rec.kapanis_kuru is not None else None,
        }
        rec.gcb_no = gcb_no
        rec.tescil_tarihi = tescil_tarihi
        rec.fiili_ihrac_tarihi = fiili_ihrac_tarihi
        rec.gumruk_idaresi = gumruk_idaresi[:160] if gumruk_idaresi else None
        rec.gtip_ozet = gtip_ozet[:240] if gtip_ozet else None
        rec.teslim_sekli = teslim_sekli[:24] if teslim_sekli else None
        rec.doviz = doviz
        rec.toplam_tutar = toplam_tutar.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        rec.kapanis_kuru = kapanis_kuru
        rec.durum = durum
        rec.notlar = notlar
        session.flush()

    if has_fatura_selection and ftr_tbl is not None:
        if not is_new:
            session.execute(
                update(ftr_tbl)
                .where(ftr_tbl.c.firma_id == resolved_firma, ftr_tbl.c.gcb_id == rec.id)
                .values(gcb_id=None)
            )
        if selected_fatura_ids:
            for fid in selected_fatura_ids:
                res = session.execute(
                    update(ftr_tbl)
                    .where(
                        ftr_tbl.c.firma_id == resolved_firma,
                        ftr_tbl.c.id == int(fid),
                        or_(ftr_tbl.c.gcb_id.is_(None), ftr_tbl.c.gcb_id == rec.id),
                    )
                    .values(gcb_id=rec.id)
                )
                if res.rowcount != 1:
                    session.rollback()
                    return None, [
                        "Seçilen faturalardan biri başka bir işlem tarafından güncellendi veya zaten başka bir GÇB'ye bağlı."
                    ]

    if has_sevkiyat_selection and svk_tbl is not None:
        if not is_new:
            session.execute(
                update(svk_tbl)
                .where(svk_tbl.c.firma_id == resolved_firma, svk_tbl.c.gcb_id == rec.id)
                .values(gcb_id=None)
            )
        if selected_sevkiyat_ids:
            for sid in selected_sevkiyat_ids:
                res = session.execute(
                    update(svk_tbl)
                    .where(
                        svk_tbl.c.firma_id == resolved_firma,
                        svk_tbl.c.id == int(sid),
                        or_(svk_tbl.c.gcb_id.is_(None), svk_tbl.c.gcb_id == rec.id),
                    )
                    .values(gcb_id=rec.id, gcb_no=rec.gcb_no)
                )
                if res.rowcount != 1:
                    session.rollback()
                    return None, [
                        "Seçilen sevkiyatlardan biri başka bir işlem tarafından güncellendi veya zaten başka bir GÇB'ye bağlı."
                    ]
    elif not is_new and svk_tbl is not None:
        # GÇB numarası değiştiyse bağlı sevkiyatların gcb_no özet alanını güncel tut
        session.execute(
            update(svk_tbl)
            .where(svk_tbl.c.firma_id == resolved_firma, svk_tbl.c.gcb_id == rec.id)
            .values(gcb_no=rec.gcb_no)
        )

    log_audit(
        session,
        modul="GCB",
        islem_turu="OLUSTURMA" if is_new else "GUNCELLEME",
        belge_kodu=rec.gcb_no,
        gerekce=(
            f"GÇB kaydı {'oluşturuldu' if is_new else 'güncellendi'} "
            f"({rec.durum_etiketi}, {rec.toplam_tutar} {rec.doviz})"
        ),
        onceki=None if is_new else onceki,
        sonraki={
            "gcb_no": rec.gcb_no,
            "durum": rec.durum,
            "fiili_ihrac_tarihi": rec.fiili_ihrac_tarihi.isoformat() if rec.fiili_ihrac_tarihi else None,
            "kapanis_kuru": str(rec.kapanis_kuru) if rec.kapanis_kuru is not None else None,
            "toplam_tutar": rec.toplam_tutar,
            "doviz": rec.doviz,
        },
        firma_id=resolved_firma,
    )

    ok, err = safe_commit(
        session,
        duplicate_message=f"'{rec.gcb_no}' GÇB numarası bu firmada zaten kayıtlı.",
    )
    if not ok:
        return None, [err or "GÇB kaydı kaydedilemedi."]
    return rec, []


def close_gcb_kaydi(
    session: Session,
    gcb: GcbKayitlari,
    *,
    fiili_ihrac_tarihi: str | date | None,
    notlar: str | None = None,
) -> tuple[GcbKayitlari | None, list[str]]:
    """GÇB'ye fiili ihraç (intaç) tarihi girerek durumu KAPANDI yapar ve TCMB Döviz Alış kurunu dondurur."""
    locked_gcb = lock_for_update(session, GcbKayitlari, gcb.id)
    if locked_gcb is None:
        return None, ["GÇB kaydı bulunamadı."]
    gcb = locked_gcb
    raw_dt = (
        fiili_ihrac_tarihi.isoformat()
        if isinstance(fiili_ihrac_tarihi, date)
        else str(fiili_ihrac_tarihi or "").strip()
    )
    payload: dict[str, Any] = {
        "gcb_no": gcb.gcb_no,
        "tescil_tarihi": gcb.tescil_tarihi.isoformat() if gcb.tescil_tarihi else "",
        "fiili_ihrac_tarihi": raw_dt,
        "gumruk_idaresi": gcb.gumruk_idaresi or "",
        "gtip_ozet": gcb.gtip_ozet or "",
        "teslim_sekli": gcb.teslim_sekli or "",
        "doviz": gcb.doviz,
        "toplam_tutar": str(gcb.toplam_tutar or Decimal("0.00")),
        "durum": "KAPANDI",
        "notlar": notlar if notlar is not None else (gcb.notlar or ""),
    }
    return save_gcb_kaydi(session, payload, gcb=gcb)


def link_invoice_to_gcb(
    session: Session,
    gcb: GcbKayitlari,
    fatura_id: int,
) -> tuple[bool, list[str]]:
    """Mevcut faturayı geçmiş kesim kurunu bozmadan GÇB'ye bağlar (sıkı firma izolasyonu ve gcb_id IS NULL kuralı ile)."""
    locked_gcb = lock_for_update(session, GcbKayitlari, gcb.id)
    if locked_gcb is None:
        return False, ["GÇB kaydı bulunamadı."]
    gcb = locked_gcb
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is None:
        return False, ["Fatura tablosu bulunamadı."]
    row = (
        session.execute(
            select(
                ftr_tbl.c.id,
                ftr_tbl.c.fatura_no,
                ftr_tbl.c.firma_id,
                ftr_tbl.c.fatura_tipi,
                ftr_tbl.c.durum,
                ftr_tbl.c.gcb_id,
            ).where(ftr_tbl.c.id == int(fatura_id))
        )
        .mappings()
        .first()
    )
    if row is None or int(row["firma_id"]) != gcb.firma_id:
        return False, ["Seçilen fatura bulunamadı veya aktif firmaya ait değil."]
    if row["durum"] == "İPTAL":
        return False, ["İptal edilmiş fatura GÇB kaydına bağlanamaz."]
    if row["fatura_tipi"] == "KUR_FARKI":
        return False, ["Kur farkı faturası GÇB kaydına bağlanamaz."]
    if row["gcb_id"] is not None:
        return False, ["Seçilen fatura zaten bir GÇB kaydına bağlıdır; önce mevcut bağı kaldırınız."]

    res = session.execute(
        update(ftr_tbl)
        .where(
            ftr_tbl.c.id == int(fatura_id),
            ftr_tbl.c.firma_id == gcb.firma_id,
            ftr_tbl.c.gcb_id.is_(None),
        )
        .values(gcb_id=gcb.id)
    )
    if res.rowcount != 1:
        session.rollback()
        return False, ["Seçilen fatura başka bir işlem tarafından güncellendi veya zaten bir GÇB'ye bağlı."]
    log_audit(
        session,
        modul="GCB",
        islem_turu="GUNCELLEME",
        belge_kodu=gcb.gcb_no,
        gerekce=f"'{row['fatura_no']}' faturası GÇB'ye bağlandı",
        sonraki={"fatura_id": int(fatura_id), "fatura_no": row["fatura_no"]},
        firma_id=gcb.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Fatura GÇB'ye bağlanamadı."]
    return True, []


def unlink_invoice_from_gcb(
    session: Session,
    gcb: GcbKayitlari,
    fatura_id: int,
) -> tuple[bool, list[str]]:
    locked_gcb = lock_for_update(session, GcbKayitlari, gcb.id)
    if locked_gcb is None:
        return False, ["GÇB kaydı bulunamadı."]
    gcb = locked_gcb
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is None:
        return False, ["Fatura tablosu bulunamadı."]
    row = (
        session.execute(
            select(ftr_tbl.c.id, ftr_tbl.c.fatura_no).where(
                ftr_tbl.c.id == int(fatura_id),
                ftr_tbl.c.firma_id == gcb.firma_id,
                ftr_tbl.c.gcb_id == gcb.id,
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return False, ["Bağlı fatura bulunamadı."]

    session.execute(
        update(ftr_tbl)
        .where(ftr_tbl.c.id == int(fatura_id), ftr_tbl.c.firma_id == gcb.firma_id)
        .values(gcb_id=None)
    )
    log_audit(
        session,
        modul="GCB",
        islem_turu="GUNCELLEME",
        belge_kodu=gcb.gcb_no,
        gerekce=f"'{row['fatura_no']}' faturasının GÇB bağlantısı kaldırıldı",
        onceki={"fatura_id": int(fatura_id), "fatura_no": row["fatura_no"]},
        firma_id=gcb.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Fatura bağlantısı kaldırılamadı."]
    return True, []


def link_shipment_to_gcb(
    session: Session,
    gcb: GcbKayitlari,
    sevkiyat_id: int,
) -> tuple[bool, list[str]]:
    """Sevkiyat/ihracat operasyon dosyasını firma izolasyonu ve gcb_id IS NULL kuralını doğrulayarak GÇB'ye bağlar."""
    locked_gcb = lock_for_update(session, GcbKayitlari, gcb.id)
    if locked_gcb is None:
        return False, ["GÇB kaydı bulunamadı."]
    gcb = locked_gcb
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    if svk_tbl is None:
        return False, ["Sevkiyat tablosu bulunamadı."]
    row = (
        session.execute(
            select(
                svk_tbl.c.id,
                svk_tbl.c.sevkiyat_no,
                svk_tbl.c.firma_id,
                svk_tbl.c.durum,
                svk_tbl.c.gcb_id,
            ).where(svk_tbl.c.id == int(sevkiyat_id))
        )
        .mappings()
        .first()
    )
    if row is None or int(row["firma_id"]) != gcb.firma_id:
        return False, ["Seçilen sevkiyat bulunamadı veya aktif firmaya ait değil."]
    if row["durum"] == "İPTAL":
        return False, ["İptal edilmiş sevkiyat GÇB kaydına bağlanamaz."]
    if row["gcb_id"] is not None:
        return False, ["Seçilen sevkiyat zaten bir GÇB kaydına bağlıdır; önce mevcut bağı kaldırınız."]

    res = session.execute(
        update(svk_tbl)
        .where(
            svk_tbl.c.id == int(sevkiyat_id),
            svk_tbl.c.firma_id == gcb.firma_id,
            svk_tbl.c.gcb_id.is_(None),
        )
        .values(gcb_id=gcb.id, gcb_no=gcb.gcb_no)
    )
    if res.rowcount != 1:
        session.rollback()
        return False, ["Seçilen sevkiyat başka bir işlem tarafından güncellendi veya zaten bir GÇB'ye bağlı."]
    log_audit(
        session,
        modul="GCB",
        islem_turu="GUNCELLEME",
        belge_kodu=gcb.gcb_no,
        gerekce=f"'{row['sevkiyat_no']}' sevkiyatı GÇB'ye bağlandı",
        sonraki={"sevkiyat_id": int(sevkiyat_id), "sevkiyat_no": row["sevkiyat_no"]},
        firma_id=gcb.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Sevkiyat GÇB'ye bağlanamadı."]
    return True, []


def unlink_shipment_from_gcb(
    session: Session,
    gcb: GcbKayitlari,
    sevkiyat_id: int,
) -> tuple[bool, list[str]]:
    locked_gcb = lock_for_update(session, GcbKayitlari, gcb.id)
    if locked_gcb is None:
        return False, ["GÇB kaydı bulunamadı."]
    gcb = locked_gcb
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    if svk_tbl is None:
        return False, ["Sevkiyat tablosu bulunamadı."]
    row = (
        session.execute(
            select(svk_tbl.c.id, svk_tbl.c.sevkiyat_no, svk_tbl.c.gcb_no).where(
                svk_tbl.c.id == int(sevkiyat_id),
                svk_tbl.c.firma_id == gcb.firma_id,
                svk_tbl.c.gcb_id == gcb.id,
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return False, ["Bağlı sevkiyat bulunamadı."]

    new_vals: dict[str, Any] = {"gcb_id": None}
    if row["gcb_no"] == gcb.gcb_no:
        new_vals["gcb_no"] = None
    session.execute(
        update(svk_tbl)
        .where(svk_tbl.c.id == int(sevkiyat_id), svk_tbl.c.firma_id == gcb.firma_id)
        .values(**new_vals)
    )
    log_audit(
        session,
        modul="GCB",
        islem_turu="GUNCELLEME",
        belge_kodu=gcb.gcb_no,
        gerekce=f"'{row['sevkiyat_no']}' sevkiyatının GÇB bağlantısı kaldırıldı",
        onceki={"sevkiyat_id": int(sevkiyat_id), "sevkiyat_no": row["sevkiyat_no"]},
        firma_id=gcb.firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Sevkiyat bağlantısı kaldırılamadı."]
    return True, []


def get_gcb_detail(session: Session, gcb_id: int) -> dict[str, Any] | None:
    gcb = session.get(GcbKayitlari, gcb_id)
    if gcb is None:
        return None

    fatura_pack = list_linked_invoices_for_gcb(session, gcb)
    sevkiyatlar = list_linked_shipments_for_gcb(session, gcb)
    evraklar = list_attachments(
        session,
        firma_id=gcb.firma_id,
        kaynak_tip="GCB",
        kaynak_id=gcb.id,
    )
    linkable_invoices = list_linkable_company_invoices(session, firma_id=gcb.firma_id)
    linkable_shipments = list_linkable_company_shipments(session, firma_id=gcb.firma_id)

    return {
        "gcb": gcb,
        "bagli_faturalar": fatura_pack["rows"],
        "fatura_ozet": fatura_pack,
        "bagli_sevkiyatlar": sevkiyatlar,
        "evraklar": evraklar,
        "linkable_invoices": linkable_invoices,
        "linkable_shipments": linkable_shipments,
    }


def search_gcb_for_global_search(
    session: Session,
    query: str,
    firma_id: int | None = None,
) -> dict[str, Any] | None:
    matches = list_gcb_kayitlari(session, q=query, firma_id=firma_id)[:10]
    if not matches:
        return None
    rows = []
    for entry in matches:
        g: GcbKayitlari = entry["gcb"]
        rows.append(
            {
                "code": g.gcb_no,
                "title": f"{g.gumruk_idaresi or 'Gümrük'} • {g.toplam_tutar} {g.doviz}",
                "subtitle": f"{g.durum_etiketi}"
                + (f" • İntaç: {g.fiili_ihrac_tarihi.strftime('%d.%m.%Y')}" if g.fiili_ihrac_tarihi else ""),
                "endpoint": "gcb.gcb_detail",
                "params": {"gcb_id": g.id},
            }
        )
    return {"title": "Gümrük Çıkış Beyannameleri (GÇB)", "rows": rows}
