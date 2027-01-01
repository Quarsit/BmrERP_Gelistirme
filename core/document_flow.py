"""Salt okunur Belge Akışı (Document Flow) ve Birleşik Dijital Arşiv özet servisi.

Sipariş → Bağlı Sevkiyatlar → Bağlı Satış Faturaları → Tahsilat / Cari Hareketleri →
İade / Reklamasyon kayıtlarını ve bu zincirdeki tüm ``BelgeEkleri`` dosyalarını
tek bir veri yapısında toplar. Modüller arası cross-module import yasağına uygun olarak
``modules/*`` tablolarına ``Base.metadata.tables`` üzerinden erişir.
"""

from __future__ import annotations

import hashlib
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from flask import url_for
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from core.attachments import list_attachments_by_sources, resolve_attachment_abs_path
from core.database import Base
from core.models import (
    MONEY_QUANT,
    RATE_QUANT,
    SATIS_GIDER_TURU_ETIKETLERI,
    CariHareketleri,
    KasaBankaHareketleri,
    Reklamasyonlar,
    ReklamasyonMahsuplari,
    SatisIadeleri,
)


def _to_try_amount(amount: Decimal | None, para_birimi: str | None, kur: Decimal | None) -> tuple[Decimal, Decimal]:
    """Verilen tutarı Decimal hassasiyetiyle TRY karşılığına çevirir."""
    val = Decimal(str(amount)) if amount is not None else Decimal("0.00")
    pb = (para_birimi or "TRY").strip().upper()
    if pb == "TRY":
        return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP), Decimal("1.0000")
    if kur is None or Decimal(str(kur)) <= Decimal("0"):
        raise ValueError(f"{pb} tutarı TRY'ye çevrilemedi: geçerli (sıfırdan büyük) kur zorunludur.")
    rate = Decimal(str(kur))
    rate_q = rate.quantize(RATE_QUANT, rounding=ROUND_HALF_UP)
    return (val * rate_q).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP), rate_q


def _map_gelen_fatura_gider_turu(gider_turu: str | None, gider_tipi: str | None) -> str:
    gt = (gider_turu or "").strip().upper()
    if gt in SATIS_GIDER_TURU_ETIKETLERI:
        return gt
    tip = (gider_tipi or "").strip().upper()
    if tip == "NAKLIYE":
        return "NAVLUN"
    if tip == "GUMRUK_LIMAN":
        return "GUMRUK"
    return "DIGER"


def build_sales_file_pnl(
    session: Session,
    *,
    firma_id: int | None,
    siparis_ids: set[int],
    sevkiyat_ids: set[int],
    siparis_rows: list[Any],
    fatura_rows: list[Any],
    iade_rows: list[SatisIadeleri],
    reklamasyon_rows: list[Reklamasyonlar],
) -> dict[str, Any]:
    """Sipariş/Sevkiyat dosyası için Order-Level P&L (Satış Gideri & Net Kârlılık) özeti üretir."""
    siparis_tbl = Base.metadata.tables.get("siparisler")
    fatura_tbl = Base.metadata.tables.get("faturalar")
    siparis_kalem_tbl = Base.metadata.tables.get("siparis_kalemleri")
    siparis_plaka_tbl = Base.metadata.tables.get("siparis_kalem_plakalari")
    stok_lot_tbl = Base.metadata.tables.get("stok_lotlari")
    gelen_fatura_tbl = Base.metadata.tables.get("gelen_faturalar")

    # 1) Onaylı Satış Geliri (öncelik: onaylı fatura, yoksa aktif sipariş/proforma)
    satis_geliri_try = Decimal("0.00")
    gelir_kaynagi = "Satış Faturası"
    default_kur_by_pb: dict[str, Decimal] = {"TRY": Decimal("1.0000")}

    onayli_fatura_ids: list[int] = [
        int(r.id)
        for r in fatura_rows
        if (r.durum or "").strip().upper() not in {"TASLAK", "IPTAL", "İPTAL"}
    ]
    if fatura_tbl is not None and onayli_fatura_ids:
        cols = [
            fatura_tbl.c.id,
            fatura_tbl.c.para_birimi,
            fatura_tbl.c.genel_toplam,
        ]
        if "ara_toplam" in fatura_tbl.c:
            cols.append(fatura_tbl.c.ara_toplam)
        if "kur" in fatura_tbl.c:
            cols.append(fatura_tbl.c.kur)
        f_stmt = select(*cols).where(fatura_tbl.c.id.in_(onayli_fatura_ids))
        if firma_id is not None:
            f_stmt = f_stmt.where(fatura_tbl.c.firma_id == int(firma_id))
        for row in session.execute(f_stmt).all():
            baz = getattr(row, "ara_toplam", None)
            if baz is None or Decimal(str(baz)) <= Decimal("0"):
                baz = row.genel_toplam
            pb = (row.para_birimi or "TRY").strip().upper()
            tl_val, rate_q = _to_try_amount(baz, pb, getattr(row, "kur", None))
            satis_geliri_try += tl_val
            if pb != "TRY" and rate_q > Decimal("0"):
                default_kur_by_pb[pb] = rate_q
    elif siparis_tbl is not None and siparis_ids:
        gelir_kaynagi = "Sipariş / Proforma"
        cols = [
            siparis_tbl.c.id,
            siparis_tbl.c.durum,
            siparis_tbl.c.para_birimi,
            siparis_tbl.c.genel_toplam,
        ]
        if "kdv_matrahi" in siparis_tbl.c:
            cols.append(siparis_tbl.c.kdv_matrahi)
        if "tcmb_kuru" in siparis_tbl.c:
            cols.append(siparis_tbl.c.tcmb_kuru)
        s_stmt = select(*cols).where(siparis_tbl.c.id.in_(siparis_ids))
        if firma_id is not None:
            s_stmt = s_stmt.where(siparis_tbl.c.firma_id == int(firma_id))
        for row in session.execute(s_stmt).all():
            d = (row.durum or "").strip().upper()
            if d in {"IPTAL", "İPTAL", "REVIZE EDILDI", "REVİZE EDİLDİ"}:
                continue
            baz = getattr(row, "kdv_matrahi", None)
            if baz is None or Decimal(str(baz)) <= Decimal("0"):
                baz = row.genel_toplam
            pb = (row.para_birimi or "TRY").strip().upper()
            tl_val, rate_q = _to_try_amount(baz, pb, getattr(row, "tcmb_kuru", None))
            satis_geliri_try += tl_val
            if pb != "TRY" and rate_q > Decimal("0"):
                default_kur_by_pb[pb] = rate_q

    # 2) İade / Reklamasyon
    iade_reklamasyon_try = Decimal("0.00")
    for iade in iade_rows:
        if (iade.durum or "").strip().upper() in {"IPTAL", "İPTAL", "REDDEDILDI", "REDDEDİLDİ"}:
            continue
        pb = (iade.para_birimi or "TRY").strip().upper()
        kur = getattr(iade, "kur", None) or getattr(iade, "tcmb_kuru", None)
        if pb != "TRY" and (kur is None or Decimal(str(kur)) in (Decimal("0"), Decimal("1"))):
            kur = default_kur_by_pb.get(pb, kur)
        tl_val, _ = _to_try_amount(iade.tutar, pb, kur)
        iade_reklamasyon_try += tl_val
    for cn in reklamasyon_rows:
        if (cn.durum or "").strip().upper() in {"IPTAL", "İPTAL", "REDDEDILDI", "REDDEDİLDİ"}:
            continue
        pb = (cn.para_birimi or "TRY").strip().upper()
        kur = getattr(cn, "kur", None) or getattr(cn, "tcmb_kuru", None)
        if pb != "TRY" and (kur is None or Decimal(str(kur)) in (Decimal("0"), Decimal("1"))):
            kur = default_kur_by_pb.get(pb, kur)
        tl_val, _ = _to_try_amount(cn.tutar, pb, kur)
        iade_reklamasyon_try += tl_val

    # 3) Ürün / Lot Maliyeti
    urun_maliyeti_try = Decimal("0.00")
    if siparis_kalem_tbl is not None and stok_lot_tbl is not None and siparis_ids:
        kalem_stmt = select(
            siparis_kalem_tbl.c.id,
            siparis_kalem_tbl.c.miktar,
            siparis_kalem_tbl.c.rezerve_lot_id,
        ).where(siparis_kalem_tbl.c.siparis_id.in_(siparis_ids))
        if firma_id is not None and siparis_tbl is not None:
            kalem_stmt = kalem_stmt.join(
                siparis_tbl, siparis_kalem_tbl.c.siparis_id == siparis_tbl.c.id
            ).where(siparis_tbl.c.firma_id == int(firma_id))
        kalem_rows = session.execute(kalem_stmt).all()
        plaka_by_kalem: dict[int, list[int]] = {}
        lot_ids: set[int] = set()
        kalem_ids = [int(k.id) for k in kalem_rows]
        if siparis_plaka_tbl is not None and kalem_ids:
            for p_row in session.execute(
                select(
                    siparis_plaka_tbl.c.siparis_kalem_id,
                    siparis_plaka_tbl.c.stok_lot_id,
                ).where(siparis_plaka_tbl.c.siparis_kalem_id.in_(kalem_ids))
            ).all():
                kid = int(p_row.siparis_kalem_id)
                lid = int(p_row.stok_lot_id)
                plaka_by_kalem.setdefault(kid, []).append(lid)
                lot_ids.add(lid)
        for k in kalem_rows:
            if k.rezerve_lot_id:
                lot_ids.add(int(k.rezerve_lot_id))
        lot_cost_map: dict[int, tuple[Decimal, Decimal]] = {}
        if lot_ids:
            lot_stmt = select(
                stok_lot_tbl.c.id,
                stok_lot_tbl.c.mevcut_miktar,
                stok_lot_tbl.c.birim_maliyet,
            ).where(stok_lot_tbl.c.id.in_(lot_ids))
            if firma_id is not None and "firma_id" in stok_lot_tbl.c:
                lot_stmt = lot_stmt.where(stok_lot_tbl.c.firma_id == int(firma_id))
            for lrow in session.execute(lot_stmt).all():
                lmiktar = Decimal(str(lrow.mevcut_miktar or 0))
                lmaliyet = Decimal(str(lrow.birim_maliyet or 0))
                lot_cost_map[int(lrow.id)] = (lmiktar, lmaliyet)
        for k in kalem_rows:
            plakalar = plaka_by_kalem.get(int(k.id))
            if plakalar:
                for lid in plakalar:
                    if lid in lot_cost_map:
                        lmiktar, lmaliyet = lot_cost_map[lid]
                        urun_maliyeti_try += (lmiktar * lmaliyet).quantize(
                            MONEY_QUANT, rounding=ROUND_HALF_UP
                        )
            elif k.rezerve_lot_id and int(k.rezerve_lot_id) in lot_cost_map:
                lmiktar, lmaliyet = lot_cost_map[int(k.rezerve_lot_id)]
                kmiktar = Decimal(str(k.miktar or 0))
                baz_miktar = kmiktar if kmiktar > Decimal("0") else lmiktar
                urun_maliyeti_try += (baz_miktar * lmaliyet).quantize(
                    MONEY_QUANT, rounding=ROUND_HALF_UP
                )

    # 4) Bağlı Doğrudan Satış Giderleri (Gelen Fatura + Kasa/Banka)
    gider_kalemleri: list[dict[str, Any]] = []
    dogrudan_gider_try = Decimal("0.00")
    gf_cari_hareket_ids: set[int] = set()
    gf_ids: set[int] = set()

    if gelen_fatura_tbl is not None and (siparis_ids or sevkiyat_ids):
        gf_conds = []
        if "siparis_id" in gelen_fatura_tbl.c and siparis_ids:
            gf_conds.append(gelen_fatura_tbl.c.siparis_id.in_(siparis_ids))
        if "sevkiyat_id" in gelen_fatura_tbl.c and sevkiyat_ids:
            gf_conds.append(gelen_fatura_tbl.c.sevkiyat_id.in_(sevkiyat_ids))
        if gf_conds:
            gf_cols = [
                gelen_fatura_tbl.c.id,
                gelen_fatura_tbl.c.fatura_no,
                gelen_fatura_tbl.c.fatura_tarihi,
                gelen_fatura_tbl.c.gider_tipi,
                gelen_fatura_tbl.c.para_birimi,
                gelen_fatura_tbl.c.kur,
                gelen_fatura_tbl.c.matrah,
                gelen_fatura_tbl.c.genel_toplam,
                gelen_fatura_tbl.c.durum,
                gelen_fatura_tbl.c.cari_hareket_id,
                gelen_fatura_tbl.c.aciklama,
            ]
            if "gider_turu" in gelen_fatura_tbl.c:
                gf_cols.append(gelen_fatura_tbl.c.gider_turu)
            gf_stmt = select(*gf_cols).where(
                or_(*gf_conds),
                gelen_fatura_tbl.c.durum.notin_(("IPTAL", "İPTAL")),
            )
            if firma_id is not None:
                gf_stmt = gf_stmt.where(gelen_fatura_tbl.c.firma_id == int(firma_id))
            for gf in session.execute(gf_stmt).all():
                gf_ids.add(int(gf.id))
                if gf.cari_hareket_id:
                    gf_cari_hareket_ids.add(int(gf.cari_hareket_id))
                gturu = _map_gelen_fatura_gider_turu(getattr(gf, "gider_turu", None), gf.gider_tipi)
                baz = gf.matrah if (gf.matrah is not None and Decimal(str(gf.matrah)) > Decimal("0")) else gf.genel_toplam
                tl_val, rate_q = _to_try_amount(baz, gf.para_birimi, gf.kur)
                dogrudan_gider_try += tl_val
                gider_kalemleri.append(
                    {
                        "kaynak": "Gelen Fatura",
                        "kaynak_url": _safe_url("gelen_fatura.gelen_fatura_detail", fatura_id=int(gf.id)),
                        "gider_turu": gturu,
                        "gider_turu_etiketi": SATIS_GIDER_TURU_ETIKETLERI.get(gturu, gturu),
                        "tarih": gf.fatura_tarihi,
                        "belge_no": gf.fatura_no,
                        "aciklama": gf.aciklama or "-",
                        "tutar": Decimal(str(baz or 0)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                        "para_birimi": (gf.para_birimi or "TRY").strip().upper(),
                        "kur": rate_q,
                        "tl_tutar": tl_val,
                    }
                )

    if siparis_ids or sevkiyat_ids:
        kb_conds = []
        if siparis_ids:
            kb_conds.append(KasaBankaHareketleri.siparis_id.in_(siparis_ids))
        if sevkiyat_ids:
            kb_conds.append(KasaBankaHareketleri.sevkiyat_id.in_(sevkiyat_ids))
        kb_stmt = (
            select(KasaBankaHareketleri)
            .where(
                or_(*kb_conds),
                KasaBankaHareketleri.aktif.is_(True),
                KasaBankaHareketleri.islem_turu == "ODEME",
                KasaBankaHareketleri.durum.notin_(("IPTAL", "İPTAL")),
            )
            .order_by(KasaBankaHareketleri.tarih.asc(), KasaBankaHareketleri.id.asc())
        )
        if firma_id is not None:
            kb_stmt = kb_stmt.where(KasaBankaHareketleri.firma_id == int(firma_id))
        for kb in session.scalars(kb_stmt).all():
            if kb.cari_hareket_id and int(kb.cari_hareket_id) in gf_cari_hareket_ids:
                continue
            gturu = (kb.gider_turu or "DIGER").strip().upper()
            if gturu not in SATIS_GIDER_TURU_ETIKETLERI:
                gturu = "DIGER"
            tl_val, rate_q = _to_try_amount(kb.tutar, kb.para_birimi, kb.kur_degeri)
            dogrudan_gider_try += tl_val
            gider_kalemleri.append(
                {
                    "kaynak": "Kasa / Banka",
                    "kaynak_url": None,
                    "gider_turu": gturu,
                    "gider_turu_etiketi": SATIS_GIDER_TURU_ETIKETLERI.get(gturu, gturu),
                    "tarih": kb.tarih,
                    "belge_no": kb.belge_no or f"KB-{kb.id}",
                    "aciklama": kb.aciklama or "-",
                    "tutar": Decimal(str(kb.tutar or 0)).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP),
                    "para_birimi": (kb.para_birimi or "TRY").strip().upper(),
                    "kur": rate_q,
                    "tl_tutar": tl_val,
                }
            )

    gider_kalemleri.sort(key=lambda x: (x["tarih"] or 0, x["belge_no"]))

    satis_geliri_try = satis_geliri_try.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    iade_reklamasyon_try = iade_reklamasyon_try.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    urun_maliyeti_try = urun_maliyeti_try.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    dogrudan_gider_try = dogrudan_gider_try.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    toplam_maliyet_try = (iade_reklamasyon_try + urun_maliyeti_try + dogrudan_gider_try).quantize(
        MONEY_QUANT, rounding=ROUND_HALF_UP
    )
    net_kar_try = (satis_geliri_try - toplam_maliyet_try).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
    if satis_geliri_try > Decimal("0.00"):
        kar_marji_yuzde = (net_kar_try / satis_geliri_try * Decimal("100")).quantize(
            MONEY_QUANT, rounding=ROUND_HALF_UP
        )
    else:
        kar_marji_yuzde = Decimal("0.00")

    return {
        "para_birimi": "TRY",
        "gelir_kaynagi": gelir_kaynagi,
        "satis_geliri_try": satis_geliri_try,
        "iade_reklamasyon_try": iade_reklamasyon_try,
        "urun_maliyeti_try": urun_maliyeti_try,
        "dogrudan_gider_try": dogrudan_gider_try,
        "toplam_maliyet_try": toplam_maliyet_try,
        "net_kar_try": net_kar_try,
        "kar_marji_yuzde": kar_marji_yuzde,
        "gider_kalemleri": gider_kalemleri,
        "gider_sayisi": len(gider_kalemleri),
    }


def _safe_url(endpoint: str, **values: Any) -> str | None:
    try:
        return url_for(endpoint, **values)
    except Exception:
        return None


def _status_class(durum: str | None) -> str:
    d = (durum or "").strip().upper()
    if d in {"ONAYLANDI", "SEVK_EDILDI", "SEVK EDİLDİ", "TAMAMLANDI", "AKTİF", "AKTIF", "KAPANDI", "KULLANILDI"}:
        return "fiori-status--positive"
    if d in {"İPTAL", "IPTAL", "REDDEDİLDİ", "REDDEDILDI"}:
        return "fiori-status--negative"
    if d in {"ÜRETİMDE", "URETIMDE", "KISMİ SEVK", "KISMI SEVK", "ACIK", "AÇIK", "KISMI_KULLANILDI"}:
        return "fiori-status--info"
    if d in {"HAZIRLANIYOR", "SEVKİYATA HAZIR", "SEVKIYATA HAZIR", "ONAY_BEKLIYOR"}:
        return "fiori-status--warning"
    return "fiori-status--neutral"


def _check_sha256_status(belge) -> tuple[str, str, str]:
    """Belge ekinin diskteki SHA-256 bütünlüğünü salt okunur doğrular."""
    expected = (belge.sha256 or "").strip().lower()
    if not expected:
        return "HASH_YOK", "SHA-256 Yok", "fiori-status--neutral"
    abs_path = resolve_attachment_abs_path(belge)
    if abs_path is None or not abs_path.is_file():
        return "DOSYA_YOK", "Dosya Bulunamadı", "fiori-status--warning"
    try:
        h = hashlib.sha256()
        with abs_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        actual = h.hexdigest()
    except OSError:
        return "DOSYA_YOK", "Okunamadı", "fiori-status--warning"
    if actual == expected:
        return "DOGRULANDI", "Doğrulandı", "fiori-status--positive"
    return "UYUSMAZLIK", "Uyuşmazlık!", "fiori-status--negative"


def _attachment_urls(kaynak_tip: str, kaynak_id: int, belge_id: int) -> tuple[str | None, str | None]:
    kt = (kaynak_tip or "").strip().upper()
    if kt == "SEVKIYAT":
        return (
            _safe_url("sevkiyat.sevkiyat_evrak_indir", sevkiyat_id=kaynak_id, belge_id=belge_id),
            _safe_url(
                "sevkiyat.sevkiyat_evrak_indir",
                sevkiyat_id=kaynak_id,
                belge_id=belge_id,
                download=1,
            ),
        )
    if kt == "GCB":
        return (
            _safe_url("gcb.gcb_evrak_indir", gcb_id=kaynak_id, belge_id=belge_id),
            _safe_url("gcb.gcb_evrak_indir", gcb_id=kaynak_id, belge_id=belge_id, download=1),
        )
    if kt == "REKLAMASYON":
        return (
            _safe_url(
                "reklamasyon.reklamasyon_download_ek",
                reklamasyon_id=kaynak_id,
                ek_id=belge_id,
                inline=1,
            ),
            _safe_url(
                "reklamasyon.reklamasyon_download_ek",
                reklamasyon_id=kaynak_id,
                ek_id=belge_id,
            ),
        )
    if kt in ("SIPARIS", "PROFORMA"):
        return (
            _safe_url("siparis.siparis_evrak_indir", siparis_id=kaynak_id, belge_id=belge_id),
            _safe_url(
                "siparis.siparis_evrak_indir",
                siparis_id=kaynak_id,
                belge_id=belge_id,
                download=1,
            ),
        )
    if kt == "FATURA":
        return (
            _safe_url("fatura.fatura_evrak_indir", fatura_id=kaynak_id, belge_id=belge_id),
            _safe_url(
                "fatura.fatura_evrak_indir",
                fatura_id=kaynak_id,
                belge_id=belge_id,
                download=1,
            ),
        )
    return None, None


def build_document_flow(
    session: Session,
    *,
    firma_id: int | None,
    siparis_id: int | None = None,
    fatura_id: int | None = None,
) -> dict[str, Any]:
    """Verilen Sipariş veya Satış Faturası için salt okunur uçtan uca belge akışını derler."""
    siparis_tbl = Base.metadata.tables.get("siparisler")
    sevkiyat_tbl = Base.metadata.tables.get("sevkiyatlar")
    fatura_tbl = Base.metadata.tables.get("faturalar")

    siparis_ids: set[int] = set()
    sevkiyat_ids: set[int] = set()
    fatura_ids: set[int] = set()
    gcb_ids: set[int] = set()

    if siparis_id:
        if siparis_tbl is not None and firma_id is not None:
            s_ok = session.execute(
                select(siparis_tbl.c.id).where(
                    siparis_tbl.c.id == int(siparis_id),
                    siparis_tbl.c.firma_id == int(firma_id),
                )
            ).first()
            if s_ok is not None:
                siparis_ids.add(int(siparis_id))
        else:
            siparis_ids.add(int(siparis_id))
    if fatura_id:
        fatura_ids.add(int(fatura_id))

    # Faturadan başlandıysa bağlı sipariş / sevkiyat / GÇB kayıtlarını bul
    if fatura_id and fatura_tbl is not None:
        stmt = select(
            fatura_tbl.c.id,
            fatura_tbl.c.siparis_id,
            fatura_tbl.c.sevkiyat_id,
            fatura_tbl.c.gcb_id,
        ).where(fatura_tbl.c.id == int(fatura_id))
        if firma_id is not None:
            stmt = stmt.where(fatura_tbl.c.firma_id == int(firma_id))
        frow = session.execute(stmt).first()
        if frow is not None:
            if frow.siparis_id:
                siparis_ids.add(int(frow.siparis_id))
            if frow.sevkiyat_id:
                sevkiyat_ids.add(int(frow.sevkiyat_id))
            if frow.gcb_id:
                gcb_ids.add(int(frow.gcb_id))

    # Sevkiyatlardan başlandıysa üst siparişleri de yakala
    if sevkiyat_ids and sevkiyat_tbl is not None:
        stmt = select(sevkiyat_tbl.c.siparis_id, sevkiyat_tbl.c.gcb_id).where(
            sevkiyat_tbl.c.id.in_(sevkiyat_ids)
        )
        if firma_id is not None:
            stmt = stmt.where(sevkiyat_tbl.c.firma_id == int(firma_id))
        for row in session.execute(stmt).all():
            if row.siparis_id:
                siparis_ids.add(int(row.siparis_id))
            if row.gcb_id:
                gcb_ids.add(int(row.gcb_id))

    # Siparişlere bağlı tüm sevkiyatları yükle
    sevkiyat_rows: list[Any] = []
    if sevkiyat_tbl is not None and (siparis_ids or sevkiyat_ids):
        conds = []
        if siparis_ids:
            conds.append(sevkiyat_tbl.c.siparis_id.in_(siparis_ids))
        if sevkiyat_ids:
            conds.append(sevkiyat_tbl.c.id.in_(sevkiyat_ids))
        stmt = (
            select(
                sevkiyat_tbl.c.id,
                sevkiyat_tbl.c.sevkiyat_no,
                sevkiyat_tbl.c.sevkiyat_tarihi,
                sevkiyat_tbl.c.durum,
                sevkiyat_tbl.c.konteyner_no,
                sevkiyat_tbl.c.bl_no,
                sevkiyat_tbl.c.gcb_id,
                sevkiyat_tbl.c.toplam_m2,
                sevkiyat_tbl.c.siparis_id,
            )
            .where(or_(*conds))
            .order_by(sevkiyat_tbl.c.sevkiyat_tarihi.asc(), sevkiyat_tbl.c.id.asc())
        )
        if firma_id is not None:
            stmt = stmt.where(sevkiyat_tbl.c.firma_id == int(firma_id))
        sevkiyat_rows = list(session.execute(stmt).all())
        for row in sevkiyat_rows:
            sevkiyat_ids.add(int(row.id))
            if row.gcb_id:
                gcb_ids.add(int(row.gcb_id))

    # Siparişlere ve sevkiyatlara bağlı tüm satış faturalarını yükle
    fatura_rows: list[Any] = []
    direct_ch_ids: set[int] = set()
    if fatura_tbl is not None and (siparis_ids or sevkiyat_ids or fatura_ids):
        conds = []
        if fatura_ids:
            conds.append(fatura_tbl.c.id.in_(fatura_ids))
        if siparis_ids:
            conds.append(fatura_tbl.c.siparis_id.in_(siparis_ids))
        if sevkiyat_ids:
            conds.append(fatura_tbl.c.sevkiyat_id.in_(sevkiyat_ids))
        stmt = (
            select(
                fatura_tbl.c.id,
                fatura_tbl.c.fatura_no,
                fatura_tbl.c.fatura_tarihi,
                fatura_tbl.c.fatura_tipi,
                fatura_tbl.c.durum,
                fatura_tbl.c.genel_toplam,
                fatura_tbl.c.para_birimi,
                fatura_tbl.c.cari_hareket_id,
                fatura_tbl.c.gcb_id,
            )
            .where(or_(*conds))
            .order_by(fatura_tbl.c.fatura_tarihi.asc(), fatura_tbl.c.id.asc())
        )
        if firma_id is not None:
            stmt = stmt.where(fatura_tbl.c.firma_id == int(firma_id))
        fatura_rows = list(session.execute(stmt).all())
        for row in fatura_rows:
            fatura_ids.add(int(row.id))
            if row.cari_hareket_id:
                direct_ch_ids.add(int(row.cari_hareket_id))
            if row.gcb_id:
                gcb_ids.add(int(row.gcb_id))

    # Sipariş başlıklarını yükle
    siparis_rows: list[Any] = []
    if siparis_tbl is not None and siparis_ids:
        stmt = (
            select(
                siparis_tbl.c.id,
                siparis_tbl.c.siparis_no,
                siparis_tbl.c.belge_tipi,
                siparis_tbl.c.siparis_tarihi,
                siparis_tbl.c.durum,
                siparis_tbl.c.genel_toplam,
                siparis_tbl.c.para_birimi,
            )
            .where(siparis_tbl.c.id.in_(siparis_ids))
            .order_by(siparis_tbl.c.siparis_tarihi.asc(), siparis_tbl.c.id.asc())
        )
        if firma_id is not None:
            stmt = stmt.where(siparis_tbl.c.firma_id == int(firma_id))
        siparis_rows = list(session.execute(stmt).all())

    # Bağlı Cari Hareketleri / Tahsilatlar
    cari_hareket_rows: list[CariHareketleri] = []
    ch_conds = []
    if fatura_ids:
        ch_conds.append(CariHareketleri.bagli_fatura_id.in_(fatura_ids))
    if siparis_ids:
        ch_conds.append(CariHareketleri.bagli_siparis_id.in_(siparis_ids))
    if direct_ch_ids:
        ch_conds.append(CariHareketleri.id.in_(direct_ch_ids))
    if ch_conds:
        stmt = (
            select(CariHareketleri)
            .where(or_(*ch_conds), CariHareketleri.aktif.is_(True))
            .order_by(CariHareketleri.tarih.asc(), CariHareketleri.id.asc())
        )
        if firma_id is not None:
            stmt = stmt.where(CariHareketleri.firma_id == int(firma_id))
        cari_hareket_rows = list(session.scalars(stmt).unique().all())

    # Bağlı Satış İadeleri
    iade_rows: list[SatisIadeleri] = []
    iade_conds = []
    if fatura_ids:
        iade_conds.append(SatisIadeleri.kaynak_fatura_id.in_(fatura_ids))
    if sevkiyat_ids:
        iade_conds.append(SatisIadeleri.kaynak_sevkiyat_id.in_(sevkiyat_ids))
    if iade_conds:
        stmt = (
            select(SatisIadeleri)
            .where(or_(*iade_conds))
            .order_by(SatisIadeleri.iade_tarihi.asc(), SatisIadeleri.id.asc())
        )
        if firma_id is not None:
            stmt = stmt.where(SatisIadeleri.firma_id == int(firma_id))
        iade_rows = list(session.scalars(stmt).unique().all())

    # Bağlı Reklamasyonlar (kaynak proforma/fatura veya mahsup hedefi olarak)
    mahsup_cn_ids: set[int] = set()
    mahsup_conds = []
    if siparis_ids:
        mahsup_conds.append(
            (ReklamasyonMahsuplari.hedef_tip == "PROFORMA")
            & (ReklamasyonMahsuplari.hedef_id.in_(siparis_ids))
        )
    if fatura_ids:
        mahsup_conds.append(
            (ReklamasyonMahsuplari.hedef_tip == "FATURA")
            & (ReklamasyonMahsuplari.hedef_id.in_(fatura_ids))
        )
    if mahsup_conds:
        m_stmt = select(ReklamasyonMahsuplari.reklamasyon_id).where(or_(*mahsup_conds))
        if firma_id is not None:
            m_stmt = m_stmt.where(ReklamasyonMahsuplari.firma_id == int(firma_id))
        mahsup_cn_ids = {int(cid) for cid in session.scalars(m_stmt).all() if cid}

    reklamasyon_rows: list[Reklamasyonlar] = []
    rek_conds = []
    if siparis_ids:
        rek_conds.append(Reklamasyonlar.kaynak_proforma_id.in_(siparis_ids))
    if fatura_ids:
        rek_conds.append(Reklamasyonlar.kaynak_fatura_id.in_(fatura_ids))
    if mahsup_cn_ids:
        rek_conds.append(Reklamasyonlar.id.in_(mahsup_cn_ids))
    if rek_conds:
        r_stmt = (
            select(Reklamasyonlar)
            .where(or_(*rek_conds))
            .order_by(Reklamasyonlar.tarih.asc(), Reklamasyonlar.id.asc())
        )
        if firma_id is not None:
            r_stmt = r_stmt.where(Reklamasyonlar.firma_id == int(firma_id))
        reklamasyon_rows = list(session.scalars(r_stmt).unique().all())
    reklamasyon_ids = {int(r.id) for r in reklamasyon_rows}

    # --- Görüntüleme listelerini oluştur ---
    source_meta: dict[tuple[str, int], tuple[str, str | None]] = {}

    siparisler_out: list[dict[str, Any]] = []
    for r in siparis_rows:
        url = _safe_url("siparis.siparis_detail", siparis_id=r.id)
        etiket = "Proforma" if (r.belge_tipi or "").upper() == "PROFORMA" else "Sipariş"
        siparisler_out.append(
            {
                "tip": etiket,
                "id": int(r.id),
                "tarih": r.siparis_tarihi,
                "belge_no": r.siparis_no,
                "durum": r.durum,
                "durum_class": _status_class(r.durum),
                "tutar": r.genel_toplam,
                "para_birimi": r.para_birimi,
                "ozet": r.belge_tipi or "",
                "detail_url": url,
                "is_current": bool(siparis_id and int(r.id) == int(siparis_id)),
            }
        )
        source_meta[("SIPARIS", int(r.id))] = (f"{etiket} {r.siparis_no}", url)
        source_meta[("PROFORMA", int(r.id))] = (f"Proforma {r.siparis_no}", url)

    sevkiyatlar_out: list[dict[str, Any]] = []
    for r in sevkiyat_rows:
        url = _safe_url("sevkiyat.sevkiyat_detail", sevkiyat_id=r.id)
        parts = []
        if r.konteyner_no:
            parts.append(f"Konteyner: {r.konteyner_no}")
        if r.bl_no:
            parts.append(f"B/L: {r.bl_no}")
        sevkiyatlar_out.append(
            {
                "tip": "Sevkiyat",
                "id": int(r.id),
                "tarih": r.sevkiyat_tarihi,
                "belge_no": r.sevkiyat_no,
                "durum": r.durum,
                "durum_class": _status_class(r.durum),
                "tutar": None,
                "para_birimi": None,
                "ozet": " • ".join(parts),
                "detail_url": url,
                "is_current": False,
            }
        )
        source_meta[("SEVKIYAT", int(r.id))] = (f"Sevkiyat {r.sevkiyat_no}", url)

    faturalar_out: list[dict[str, Any]] = []
    for r in fatura_rows:
        url = _safe_url("fatura.fatura_detail", fatura_id=r.id)
        faturalar_out.append(
            {
                "tip": "Satış Faturası",
                "id": int(r.id),
                "tarih": r.fatura_tarihi,
                "belge_no": r.fatura_no,
                "durum": r.durum,
                "durum_class": _status_class(r.durum),
                "tutar": r.genel_toplam,
                "para_birimi": r.para_birimi,
                "ozet": r.fatura_tipi or "",
                "detail_url": url,
                "is_current": bool(fatura_id and int(r.id) == int(fatura_id)),
            }
        )
        source_meta[("FATURA", int(r.id))] = (f"Fatura {r.fatura_no}", url)

    for gid in gcb_ids:
        g_url = _safe_url("gcb.gcb_detail", gcb_id=gid)
        source_meta[("GCB", gid)] = (f"GÇB #{gid}", g_url)

    cari_hareketler_out: list[dict[str, Any]] = []
    for ch in cari_hareket_rows:
        tutar = ch.alacak if (ch.alacak and ch.alacak > Decimal("0")) else ch.borc
        alt = (ch.islem_alt_tipi or ch.hareket_tipi or "").upper()
        if "TAHSIL" in alt:
            tip_lbl = "Tahsilat"
        elif "FATURA" in alt:
            tip_lbl = "Fatura Kaydı"
        elif "IADE" in alt:
            tip_lbl = "İade Hareketi"
        elif "REKLAMASYON" in alt or "CREDIT" in alt:
            tip_lbl = "Reklamasyon"
        else:
            tip_lbl = "Cari Hareket"
        cari_hareketler_out.append(
            {
                "tip": tip_lbl,
                "id": int(ch.id),
                "tarih": ch.tarih,
                "belge_no": ch.belge_no or f"CH-{ch.id}",
                "durum": ch.durum,
                "durum_class": _status_class(ch.durum),
                "tutar": tutar,
                "para_birimi": ch.para_birimi,
                "ozet": ch.aciklama or "",
                "detail_url": _safe_url("cari.cari_detail", cari_id=ch.cari_id),
                "is_current": False,
            }
        )

    iadeler_out: list[dict[str, Any]] = []
    for iade in iade_rows:
        iadeler_out.append(
            {
                "tip": "Satış İadesi",
                "id": int(iade.id),
                "tarih": iade.iade_tarihi,
                "belge_no": iade.iade_no,
                "durum": iade.durum,
                "durum_class": _status_class(iade.durum),
                "tutar": iade.tutar,
                "para_birimi": iade.para_birimi,
                "ozet": iade.urun_aciklama or "",
                "detail_url": _safe_url("reklamasyon.index", tab="iadeler"),
                "is_current": False,
            }
        )

    reklamasyonlar_out: list[dict[str, Any]] = []
    for cn in reklamasyon_rows:
        url = _safe_url("reklamasyon.reklamasyon_detail", reklamasyon_id=cn.id)
        reklamasyonlar_out.append(
            {
                "tip": "Reklamasyon",
                "id": int(cn.id),
                "tarih": cn.tarih,
                "belge_no": cn.reklamasyon_no,
                "durum": cn.durum_etiketi,
                "durum_class": _status_class(cn.durum),
                "tutar": cn.tutar,
                "para_birimi": cn.para_birimi,
                "ozet": cn.gerekce_etiketi,
                "detail_url": url,
                "is_current": False,
            }
        )
        source_meta[("REKLAMASYON", int(cn.id))] = (f"Reklamasyon {cn.reklamasyon_no}", url)

    # Zincirdeki tüm kayıtlara bağlı BelgeEkleri tek listede toplanır
    ek_sources: list[tuple[str, set[int]]] = [
        ("SIPARIS", siparis_ids),
        ("PROFORMA", siparis_ids),
        ("SEVKIYAT", sevkiyat_ids),
        ("GCB", gcb_ids),
        ("FATURA", fatura_ids),
        ("REKLAMASYON", reklamasyon_ids),
    ]
    ekler_out: list[dict[str, Any]] = []
    seen_belge_ids: set[int] = set()
    for kaynak_tip, id_set in ek_sources:
        if not id_set:
            continue
        grouped = list_attachments_by_sources(
            session,
            firma_id=firma_id,
            kaynak_tip=kaynak_tip,
            kaynak_ids=id_set,
        )
        for kid, belgeler in grouped.items():
            kaynak_etiket, kaynak_url = source_meta.get(
                (kaynak_tip, kid), (f"{kaynak_tip} #{kid}", None)
            )
            for b in belgeler:
                if int(b.id) in seen_belge_ids:
                    continue
                seen_belge_ids.add(int(b.id))
                sha_code, sha_label, sha_cls = _check_sha256_status(b)
                preview_url, download_url = _attachment_urls(kaynak_tip, kid, int(b.id))
                ekler_out.append(
                    {
                        "id": int(b.id),
                        "kaynak_tip": kaynak_tip,
                        "kaynak_id": kid,
                        "kaynak_etiket": kaynak_etiket,
                        "kaynak_url": kaynak_url,
                        "belge_turu": b.belge_turu,
                        "belge_turu_etiketi": b.belge_turu_etiketi,
                        "dosya_adi": b.dosya_adi,
                        "boyut": int(b.boyut or 0),
                        "boyut_metni": b.boyut_metni,
                        "yukleme_tarihi": b.yukleme_tarihi,
                        "sha256": b.sha256,
                        "sha256_kisa": (b.sha256 or "")[:12] if b.sha256 else None,
                        "sha256_durum": sha_code,
                        "sha256_etiket": sha_label,
                        "sha256_class": sha_cls,
                        "preview_url": preview_url,
                        "download_url": download_url,
                    }
                )

    ekler_out.sort(
        key=lambda x: (x["yukleme_tarihi"] or 0, x["id"]) if x["yukleme_tarihi"] else (0, x["id"]),
        reverse=True,
    )

    toplam_belge = (
        len(siparisler_out)
        + len(sevkiyatlar_out)
        + len(faturalar_out)
        + len(cari_hareketler_out)
        + len(iadeler_out)
        + len(reklamasyonlar_out)
    )
    pnl = build_sales_file_pnl(
        session,
        firma_id=firma_id,
        siparis_ids=siparis_ids,
        sevkiyat_ids=sevkiyat_ids,
        siparis_rows=siparis_rows,
        fatura_rows=fatura_rows,
        iade_rows=iade_rows,
        reklamasyon_rows=reklamasyon_rows,
    )
    return {
        "root_tip": "FATURA" if fatura_id else "SIPARIS",
        "siparisler": siparisler_out,
        "sevkiyatlar": sevkiyatlar_out,
        "faturalar": faturalar_out,
        "cari_hareketler": cari_hareketler_out,
        "iadeler": iadeler_out,
        "reklamasyonlar": reklamasyonlar_out,
        "ekler": ekler_out,
        "toplam_belge_sayisi": toplam_belge,
        "toplam_ek_sayisi": len(ekler_out),
        "has_any": bool(toplam_belge > 0 or ekler_out or pnl["gider_sayisi"] > 0),
        "pnl": pnl,
    }


def list_active_sales_orders(
    session: Session,
    *,
    firma_id: int | None = None,
) -> list[dict[str, Any]]:
    """Aktif (iptal/revize edilmemiş) satış siparişlerini seçim kutuları için döndürür."""
    siparis_tbl = Base.metadata.tables.get("siparisler")
    if siparis_tbl is None:
        return []
    cariler_tbl = Base.metadata.tables.get("cariler")

    cols = [
        siparis_tbl.c.id,
        siparis_tbl.c.siparis_no,
        siparis_tbl.c.durum,
        siparis_tbl.c.para_birimi,
    ]
    if cariler_tbl is not None:
        cols.append(cariler_tbl.c.unvan.label("cari_unvan"))
        stmt = select(*cols).outerjoin(cariler_tbl, cariler_tbl.c.id == siparis_tbl.c.cari_id)
    else:
        stmt = select(*cols)

    stmt = stmt.where(~siparis_tbl.c.durum.in_(("İPTAL", "IPTAL", "REVİZE EDİLDİ", "REVIZE EDILDI")))
    if firma_id is not None and "firma_id" in siparis_tbl.c:
        stmt = stmt.where(siparis_tbl.c.firma_id == int(firma_id))
    stmt = stmt.order_by(siparis_tbl.c.id.desc())

    out: list[dict[str, Any]] = []
    for row in session.execute(stmt).all():
        out.append(
            {
                "id": int(row.id),
                "siparis_no": row.siparis_no,
                "durum": row.durum,
                "para_birimi": row.para_birimi,
                "cari_unvan": getattr(row, "cari_unvan", None) or "",
            }
        )
    return out


def list_active_shipments(
    session: Session,
    *,
    firma_id: int | None = None,
) -> list[dict[str, Any]]:
    """Aktif (iptal edilmemiş) sevkiyatları seçim kutuları için döndürür."""
    sevkiyat_tbl = Base.metadata.tables.get("sevkiyatlar")
    if sevkiyat_tbl is None:
        return []
    cariler_tbl = Base.metadata.tables.get("cariler")

    cols = [
        sevkiyat_tbl.c.id,
        sevkiyat_tbl.c.sevkiyat_no,
        sevkiyat_tbl.c.siparis_id,
        sevkiyat_tbl.c.durum,
    ]
    if cariler_tbl is not None:
        cols.append(cariler_tbl.c.unvan.label("cari_unvan"))
        stmt = select(*cols).outerjoin(cariler_tbl, cariler_tbl.c.id == sevkiyat_tbl.c.cari_id)
    else:
        stmt = select(*cols)

    stmt = stmt.where(~sevkiyat_tbl.c.durum.in_(("İPTAL", "IPTAL")))
    if firma_id is not None and "firma_id" in sevkiyat_tbl.c:
        stmt = stmt.where(sevkiyat_tbl.c.firma_id == int(firma_id))
    stmt = stmt.order_by(sevkiyat_tbl.c.id.desc())

    out: list[dict[str, Any]] = []
    for row in session.execute(stmt).all():
        out.append(
            {
                "id": int(row.id),
                "sevkiyat_no": row.sevkiyat_no,
                "siparis_id": int(row.siparis_id) if row.siparis_id is not None else None,
                "durum": row.durum,
                "cari_unvan": getattr(row, "cari_unvan", None) or "",
            }
        )
    return out
