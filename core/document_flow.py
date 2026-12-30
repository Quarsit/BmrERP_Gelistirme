"""Salt okunur Belge Akışı (Document Flow) ve Birleşik Dijital Arşiv özet servisi.

Sipariş → Bağlı Sevkiyatlar → Bağlı Satış Faturaları → Tahsilat / Cari Hareketleri →
İade / Reklamasyon kayıtlarını ve bu zincirdeki tüm ``BelgeEkleri`` dosyalarını
tek bir veri yapısında toplar. Modüller arası cross-module import yasağına uygun olarak
``modules/*`` tablolarına ``Base.metadata.tables`` üzerinden erişir.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal
from typing import Any

from flask import url_for
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from core.attachments import list_attachments_by_sources, resolve_attachment_abs_path
from core.database import Base
from core.models import (
    CariHareketleri,
    Reklamasyonlar,
    ReklamasyonMahsuplari,
    SatisIadeleri,
)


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
        "has_any": bool(toplam_belge > 0 or ekler_out),
    }
