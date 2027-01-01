"""Modüller arası çapraz import olmadan güvenli stok lot sorgu ve rezervasyon köprüsü.

`core/` katmanı hiçbir zaman `modules/` altından import yapmaz; bu nedenle
`Base.metadata.tables["stok_lotlari"]` üzerinde SQLAlchemy Core sorguları ile
aktif firma izolasyonunu garanti ederek lot listeleme, tekil plaka seçimi ve
rezervasyon işlemlerini yürütür.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import and_, desc, insert, or_, select, update
from sqlalchemy.orm import Session

from core.accounting import create_cari_hareket
from core.database import Base, apply_for_update
from core.kdv import assert_kdv_donemi_acik
from core.models import Firmalar, Urunler
from core.tcmb import KurBulunamadiError, convert_amount_to_usd, get_usd_conversion_rate
from core.utils import format_tr_number, generate_next_code, resolve_stock_display_code, tr_upper


def _get_stok_tables():
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    depo_tbl = Base.metadata.tables.get("depolar")
    tas_tbl = Base.metadata.tables.get("tas_cinsleri")
    return lot_tbl, depo_tbl, tas_tbl


def _fmt_opt_dec(value: Decimal | None, decimals: int = 2) -> str:
    if value is None or Decimal(value) <= Decimal("0"):
        return ""
    return format_tr_number(value, decimals)


def _fmt_opt_int(value: int | None) -> str:
    if value is None or int(value) <= 0:
        return ""
    return str(int(value))


def _resolve_slab_kg(row: MappingRow, density: Decimal) -> Decimal:
    if row.get("agirlik_kg") is not None and Decimal(row["agirlik_kg"]) > 0:
        return Decimal(row["agirlik_kg"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    boy = Decimal(row["boy_cm"]) if row.get("boy_cm") is not None else Decimal("0")
    yuk = Decimal(row["yukseklik_cm"]) if row.get("yukseklik_cm") is not None else Decimal("0")
    kal = (
        Decimal(row["kalinlik_cm"])
        if row.get("kalinlik_cm") is not None and Decimal(row["kalinlik_cm"]) > 0
        else Decimal("2.00")
    )
    if boy > 0 and yuk > 0:
        return ((boy * yuk * kal * density) / Decimal("1000")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    miktar = Decimal(row.get("mevcut_miktar") or Decimal("0.000"))
    return (miktar * (kal / Decimal("100")) * density * Decimal("1000")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


MappingRow = Any


def list_reservable_lots_for_company(
    session: Session,
    firma_id: int | None,
    *,
    include_lot_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Seçili firmaya ait 'Stokta' (veya zaten bu siparişe bağlı) lotları auto-fill ve plaka picker verileriyle döndürür."""
    lot_tbl, depo_tbl, tas_tbl = _get_stok_tables()
    if lot_tbl is None:
        return []

    include_ids = {int(i) for i in (include_lot_ids or set()) if i}
    conditions = []
    if firma_id is not None:
        conditions.append(lot_tbl.c.firma_id == firma_id)

    if include_ids:
        conditions.append(
            or_(
                lot_tbl.c.durum == "Stokta",
                lot_tbl.c.id.in_(include_ids),
            )
        )
    else:
        conditions.append(lot_tbl.c.durum == "Stokta")

    base_cols = [
        lot_tbl.c.id,
        lot_tbl.c.lot_no,
        lot_tbl.c.kategori,
        lot_tbl.c.cinsi,
        lot_tbl.c.tas_cinsi_id,
        lot_tbl.c.yuzey_islemi,
        lot_tbl.c.yuzey_islemi_id,
        lot_tbl.c.blok_no,
        lot_tbl.c.ana_lot_kodu,
        lot_tbl.c.plaka_sira_no,
        lot_tbl.c.bundle_no,
        lot_tbl.c.kasa_no,
        lot_tbl.c.en_cm,
        lot_tbl.c.boy_cm,
        lot_tbl.c.yukseklik_cm,
        lot_tbl.c.kalinlik_cm,
        lot_tbl.c.adet,
        lot_tbl.c.kasa_adedi,
        lot_tbl.c.kasa_ici_adet,
        lot_tbl.c.hacim_m3,
        lot_tbl.c.tonaj,
        lot_tbl.c.birim_agirlik,
        lot_tbl.c.agirlik_kg,
        lot_tbl.c.fiyatlandirma_birimi,
        lot_tbl.c.mevcut_miktar,
        lot_tbl.c.durum,
        lot_tbl.c.depo_id,
    ]

    join_from = lot_tbl
    select_cols = list(base_cols)
    if depo_tbl is not None:
        join_from = join_from.outerjoin(depo_tbl, lot_tbl.c.depo_id == depo_tbl.c.id)
        select_cols.append(depo_tbl.c.depo_adi)
    if tas_tbl is not None:
        join_from = join_from.outerjoin(tas_tbl, lot_tbl.c.tas_cinsi_id == tas_tbl.c.id)
        select_cols.append(tas_tbl.c.ozgul_agirlik)

    stmt = (
        select(*select_cols)
        .select_from(join_from)
        .where(and_(*conditions))
        .order_by(lot_tbl.c.ana_lot_kodu.asc(), lot_tbl.c.plaka_sira_no.asc(), lot_tbl.c.lot_no.asc())
    )

    rows = session.execute(stmt).mappings().all()
    result: list[dict[str, Any]] = []
    for row in rows:
        miktar = row["mevcut_miktar"] if row["mevcut_miktar"] is not None else Decimal("0.000")
        kat = (row["kategori"] or "").upper()
        cins = row["cinsi"] or "-"
        display_code = resolve_stock_display_code(
            lot_no=row["lot_no"],
            kategori=kat,
            blok_no=row["blok_no"],
            ana_lot_kodu=row["ana_lot_kodu"],
            plaka_sira_no=row["plaka_sira_no"],
            kasa_no=row["kasa_no"],
        )
        depo_adi = row.get("depo_adi") or ""
        depo_part = f" • {depo_adi}" if depo_adi else ""

        raw_lot_ba = row.get("birim_agirlik")
        lot_ba_dec = (
            Decimal(raw_lot_ba)
            if raw_lot_ba is not None and Decimal(raw_lot_ba) > 0
            else None
        )
        raw_density = row.get("ozgul_agirlik")
        density = (
            lot_ba_dec
            if lot_ba_dec is not None
            else (
                Decimal(raw_density)
                if raw_density is not None and Decimal(raw_density) > 0
                else Decimal("2.70")
            )
        )

        hacim_val = row["hacim_m3"]
        tonaj_val = row["tonaj"]
        if kat == "BLOK":
            fiyat_brm = (row["fiyatlandirma_birimi"] or "").upper()
            if fiyat_brm in ("M3", "TON"):
                birim = fiyat_brm
            elif tonaj_val is not None and Decimal(tonaj_val) > 0 and not (
                hacim_val is not None and Decimal(hacim_val) > 0
            ):
                birim = "TON"
            else:
                birim = "M3"
            genislik_val = row["en_cm"] if row["en_cm"] is not None else row["kalinlik_cm"]
            alan_str = ""
            birim_etiket = "m³" if birim == "M3" else "ton"
            yuzey_id_str = ""
            kg_val = (
                (Decimal(tonaj_val) * Decimal("1000")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if tonaj_val is not None and Decimal(tonaj_val) > 0
                else Decimal("0.00")
            )
            slab_hacim_m3 = (
                Decimal(hacim_val)
                if hacim_val is not None and Decimal(hacim_val) > 0
                else Decimal("0.000000")
            )
        else:
            birim = "M2"
            genislik_val = row["kalinlik_cm"] if row["kalinlik_cm"] is not None else row["en_cm"]
            alan_str = _fmt_opt_dec(miktar, 3)
            birim_etiket = "m²"
            yuzey_id_str = str(row["yuzey_islemi_id"]) if row["yuzey_islemi_id"] else ""
            kg_val = _resolve_slab_kg(row, density)
            boy_d = Decimal(row["boy_cm"]) if row.get("boy_cm") is not None else Decimal("0")
            yuk_d = (
                Decimal(row["yukseklik_cm"]) if row.get("yukseklik_cm") is not None else Decimal("0")
            )
            kal_d = (
                Decimal(genislik_val)
                if genislik_val is not None and Decimal(genislik_val) > 0
                else Decimal("2.00")
            )
            if boy_d > 0 and yuk_d > 0:
                slab_hacim_m3 = (boy_d * yuk_d * kal_d) / Decimal("1000000")
            else:
                slab_hacim_m3 = Decimal(miktar) * (kal_d / Decimal("100"))

        label = (
            f"{display_code} — {kat} / {cins} "
            f"({format_tr_number(miktar, 3)} {birim_etiket}){depo_part} [{row['durum']}]"
        )
        result.append(
            {
                "id": row["id"],
                "lot_no": row["lot_no"],
                "display_code": display_code,
                "kategori": kat,
                "cinsi": cins,
                "tas_cinsi_id": str(row["tas_cinsi_id"]) if row["tas_cinsi_id"] else "",
                "yuzey_islemi": "" if kat == "BLOK" else (row["yuzey_islemi"] or ""),
                "yuzey_islemi_id": yuzey_id_str,
                "blok_no": row["blok_no"] or row["ana_lot_kodu"] or "",
                "ana_lot_kodu": row["ana_lot_kodu"] or "",
                "plaka_sira_no": row["plaka_sira_no"],
                "bundle_no": row["bundle_no"] or "",
                "kasa_no": row["kasa_no"] or "",
                "boy_str": _fmt_opt_dec(row["boy_cm"], 2),
                "yukseklik_str": _fmt_opt_dec(row["yukseklik_cm"], 2),
                "genislik_str": _fmt_opt_dec(genislik_val, 2),
                "adet_str": _fmt_opt_int(row["adet"]),
                "kasa_adedi_str": _fmt_opt_int(row["kasa_adedi"]),
                "kasa_ici_adet_str": _fmt_opt_int(row["kasa_ici_adet"]),
                "hacim_str": _fmt_opt_dec(hacim_val, 3),
                "hacim_m3_num": f"{slab_hacim_m3:.6f}",
                "tonaj_str": _fmt_opt_dec(tonaj_val, 3),
                "birim_agirlik_str": _fmt_opt_dec(lot_ba_dec, 2),
                "birim_agirlik_num": str(lot_ba_dec) if lot_ba_dec is not None else "",
                "alan_str": alan_str,
                "alan_num": str(Decimal(miktar).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)),
                "agirlik_kg_str": format_tr_number(kg_val, 2),
                "agirlik_kg_num": str(kg_val),
                "birim": birim,
                "mevcut_miktar": miktar,
                "durum": row["durum"],
                "depo_id": str(row["depo_id"]) if row.get("depo_id") else "",
                "depo_adi": depo_adi,
                "label": label,
            }
        )
    return result


def get_lots_by_ids(session: Session, lot_ids: set[int]) -> dict[int, dict[str, Any]]:
    """Verilen lot ID kümesi için tam lot/plaka detay bilgilerini sözlük olarak döndürür."""
    lot_tbl, depo_tbl, tas_tbl = _get_stok_tables()
    clean_ids = {int(i) for i in lot_ids if i}
    if lot_tbl is None or not clean_ids:
        return {}

    base_cols = [
        lot_tbl.c.id,
        lot_tbl.c.firma_id,
        lot_tbl.c.lot_no,
        lot_tbl.c.kategori,
        lot_tbl.c.cinsi,
        lot_tbl.c.tas_cinsi_id,
        lot_tbl.c.yuzey_islemi,
        lot_tbl.c.yuzey_islemi_id,
        lot_tbl.c.blok_no,
        lot_tbl.c.ana_lot_kodu,
        lot_tbl.c.plaka_sira_no,
        lot_tbl.c.bundle_no,
        lot_tbl.c.kasa_no,
        lot_tbl.c.en_cm,
        lot_tbl.c.boy_cm,
        lot_tbl.c.yukseklik_cm,
        lot_tbl.c.kalinlik_cm,
        lot_tbl.c.adet,
        lot_tbl.c.hacim_m3,
        lot_tbl.c.tonaj,
        lot_tbl.c.birim_agirlik,
        lot_tbl.c.agirlik_kg,
        lot_tbl.c.mevcut_miktar,
        lot_tbl.c.durum,
        lot_tbl.c.depo_id,
    ]
    join_from = lot_tbl
    select_cols = list(base_cols)
    if depo_tbl is not None:
        join_from = join_from.outerjoin(depo_tbl, lot_tbl.c.depo_id == depo_tbl.c.id)
        select_cols.append(depo_tbl.c.depo_adi)
    if tas_tbl is not None:
        join_from = join_from.outerjoin(tas_tbl, lot_tbl.c.tas_cinsi_id == tas_tbl.c.id)
        select_cols.append(tas_tbl.c.ozgul_agirlik)

    stmt = select(*select_cols).select_from(join_from).where(lot_tbl.c.id.in_(clean_ids))
    rows = session.execute(stmt).mappings().all()
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        item = dict(r)
        raw_density = item.get("ozgul_agirlik")
        density = (
            Decimal(raw_density)
            if raw_density is not None and Decimal(raw_density) > 0
            else Decimal("2.70")
        )
        if item.get("agirlik_kg") is None and (item.get("kategori") or "").upper() == "PLAKA":
            item["agirlik_kg"] = _resolve_slab_kg(item, density)
        item["display_code"] = resolve_stock_display_code(
            lot_no=item.get("lot_no"),
            kategori=item.get("kategori"),
            blok_no=item.get("blok_no"),
            ana_lot_kodu=item.get("ana_lot_kodu"),
            plaka_sira_no=item.get("plaka_sira_no"),
            kasa_no=item.get("kasa_no"),
        )
        out[int(r["id"])] = item
    return out


def sync_lot_reservations(
    session: Session,
    *,
    firma_id: int | None,
    lot_ids_to_reserve: set[int],
    lot_ids_to_release: set[int],
    currently_linked_lot_ids: set[int] | None = None,
    lot_bundle_map: dict[int, str] | None = None,
) -> list[str]:
    """Sipariş kalemlerine bağlı stok lotlarının 'Rezerve' / 'Stokta' durum geçişlerini atomik yürütür."""
    lot_tbl, _, _ = _get_stok_tables()
    if lot_tbl is None:
        return []

    reserve_ids = {int(i) for i in lot_ids_to_reserve if i}
    release_ids = {int(i) for i in lot_ids_to_release if i} - reserve_ids
    already_linked = {int(i) for i in (currently_linked_lot_ids or set()) if i}
    bundle_map = lot_bundle_map or {}

    all_ids = sorted(reserve_ids | release_ids)
    if not all_ids:
        return []

    # Eşzamanlı rezervasyon/bırakma yarışını önlemek için lot satırlarını artan ID sırasıyla kilitle
    session.execute(
        apply_for_update(
            session,
            select(lot_tbl.c.id).where(lot_tbl.c.id.in_(all_ids)).order_by(lot_tbl.c.id),
        )
    ).all()

    lot_map = get_lots_by_ids(session, set(all_ids))
    errors: list[str] = []

    for lid in sorted(reserve_ids):
        info = lot_map.get(lid)
        if info is None:
            errors.append(f"Seçilen stok lotu (ID: {lid}) bulunamadı.")
            continue
        if firma_id is not None and info.get("firma_id") != firma_id:
            errors.append(
                f"Stok lotu ({info['lot_no']}) aktif firmaya ait değil; rezerve edilemez."
            )
            continue
        durum = info.get("durum")
        if durum not in ("Stokta", "Rezerve"):
            errors.append(
                f"Stok lotu ({info['lot_no']}) '{durum}' durumunda olduğu için rezerve edilemez."
            )
            continue
        if durum == "Rezerve" and lid not in already_linked:
            errors.append(
                f"Stok lotu ({info['lot_no']}) halihazırda başka bir kayıt tarafından rezerve edilmiş."
            )
            continue

    if errors:
        return errors

    # Rezervasyonu ve varsa bundle_no bilgisini aktif et
    for lid in sorted(reserve_ids):
        vals: dict[str, Any] = {"durum": "Rezerve"}
        if lid in bundle_map:
            vals["bundle_no"] = bundle_map[lid]
        stmt_res = update(lot_tbl).where(lot_tbl.c.id == lid).values(**vals)
        if firma_id is not None:
            stmt_res = stmt_res.where(lot_tbl.c.firma_id == firma_id)
        session.execute(stmt_res)

    # Artık bağlı olmayan veya iptal edilen lotların rezervasyonunu ve bundle atamasını kaldır
    if release_ids:
        stmt_rel = (
            update(lot_tbl)
            .where(
                lot_tbl.c.id.in_(release_ids),
                lot_tbl.c.durum == "Rezerve",
            )
            .values(durum="Stokta", bundle_no=None)
        )
        if firma_id is not None:
            stmt_rel = stmt_rel.where(lot_tbl.c.firma_id == firma_id)
        session.execute(stmt_rel)

    return []


def get_lot_order_history(
    session: Session,
    lot_id: int,
    *,
    firma_id: int | None = None,
) -> list[dict[str, Any]]:
    """Belirtilen stok lotunun bağlı olduğu tüm proforma/sipariş kayıtlarını çapraz import olmadan döndürür."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    kalem_tbl = Base.metadata.tables.get("siparis_kalemleri")
    plaka_tbl = Base.metadata.tables.get("siparis_kalem_plakalari")
    cari_tbl = Base.metadata.tables.get("cariler")
    if sip_tbl is None or kalem_tbl is None:
        return []

    events: list[dict[str, Any]] = []
    seen_keys: set[tuple[int, str]] = set()

    def _collect(stmt, bundle_col_name: str | None = None) -> None:
        for r in session.execute(stmt).mappings().all():
            sid = int(r["siparis_id"])
            bno = str(r.get(bundle_col_name) or "") if bundle_col_name else ""
            key = (sid, bno)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            events.append(
                {
                    "siparis_id": sid,
                    "siparis_no": r["siparis_no"],
                    "belge_tipi": r["belge_tipi"],
                    "durum": r["durum"],
                    "durum_aciklamasi": r.get("durum_aciklamasi") or "",
                    "siparis_tarihi": r["siparis_tarihi"],
                    "updated_at": r.get("updated_at"),
                    "cari_unvan": r.get("cari_unvan") or "-",
                    "cari_kodu": r.get("cari_kodu") or "",
                    "bundle_no": bno,
                }
            )

    base_select = [
        sip_tbl.c.id.label("siparis_id"),
        sip_tbl.c.siparis_no,
        sip_tbl.c.belge_tipi,
        sip_tbl.c.durum,
        sip_tbl.c.durum_aciklamasi,
        sip_tbl.c.siparis_tarihi,
        sip_tbl.c.updated_at,
    ]
    if cari_tbl is not None:
        base_select.extend(
            [
                cari_tbl.c.unvan.label("cari_unvan"),
                cari_tbl.c.cari_kodu.label("cari_kodu"),
            ]
        )

    # 1) Doğrudan kaleme bağlı lot (BLOK / EBATLI / tekil rezervasyon)
    j1 = kalem_tbl.join(sip_tbl, kalem_tbl.c.siparis_id == sip_tbl.c.id)
    if cari_tbl is not None:
        j1 = j1.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
    cond1 = [kalem_tbl.c.rezerve_lot_id == lot_id]
    if firma_id is not None:
        cond1.append(sip_tbl.c.firma_id == firma_id)
    _collect(select(*base_select).select_from(j1).where(and_(*cond1)))

    # 2) Tekil plaka seçim tablosundan (siparis_kalem_plakalari) bağlı lot
    if plaka_tbl is not None:
        j2 = (
            plaka_tbl.join(kalem_tbl, plaka_tbl.c.siparis_kalem_id == kalem_tbl.c.id)
            .join(sip_tbl, kalem_tbl.c.siparis_id == sip_tbl.c.id)
        )
        if cari_tbl is not None:
            j2 = j2.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
        cond2 = [plaka_tbl.c.stok_lot_id == lot_id]
        if firma_id is not None:
            cond2.append(sip_tbl.c.firma_id == firma_id)
        _collect(
            select(*base_select, plaka_tbl.c.bundle_no.label("plaka_bundle_no"))
            .select_from(j2)
            .where(and_(*cond2)),
            bundle_col_name="plaka_bundle_no",
        )

    return events


# ============================================================================
# ÜRETİM & FASON KESİM KÖPRÜSÜ (Blok Sorgu, Maliyet Okuma, Tekil Plaka Üretimi)
# ============================================================================


def _compute_block_volume_m3_from_row(row: MappingRow, density: Decimal) -> Decimal:
    """Blok satırından kesin Decimal m³ hacmini (boy×yükseklik×genişlik/1e6, hacim_m3 veya tonaj/yoğunluk) çözer."""
    boy = Decimal(row["boy_cm"]) if row.get("boy_cm") is not None else Decimal("0")
    yuk = Decimal(row["yukseklik_cm"]) if row.get("yukseklik_cm") is not None else Decimal("0")
    gen = (
        Decimal(row["en_cm"])
        if row.get("en_cm") is not None
        else (Decimal(row["kalinlik_cm"]) if row.get("kalinlik_cm") is not None else Decimal("0"))
    )
    if boy > 0 and yuk > 0 and gen > 0:
        return ((boy * yuk * gen) / Decimal("1000000")).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )
    if row.get("hacim_m3") is not None and Decimal(row["hacim_m3"]) > 0:
        return Decimal(row["hacim_m3"]).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    if row.get("tonaj") is not None and Decimal(row["tonaj"]) > 0 and density > 0:
        return (Decimal(row["tonaj"]) / density).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )
    return Decimal("0.000")


def get_lot_landed_cost_usd(session: Session, lot_id: int) -> Decimal:
    """Belirtilen stok lotunun toplam giydirilmiş maliyetini (USD) çapraz import olmadan hesaplar."""
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    cost_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")
    if lot_tbl is None:
        return Decimal("0.00")

    lot_row = session.execute(select(lot_tbl).where(lot_tbl.c.id == lot_id)).mappings().first()
    if lot_row is None:
        return Decimal("0.00")

    kalemler = (
        session.execute(select(cost_tbl).where(cost_tbl.c.stok_lot_id == lot_id)).mappings().all()
        if cost_tbl is not None
        else []
    )
    alis_rows = [k for k in kalemler if k.get("maliyet_turu") == "ALIS"]
    ek_rows = [k for k in kalemler if k.get("maliyet_turu") != "ALIS"]

    if alis_rows:
        alis_usd = sum(
            (Decimal(k.get("usd_karsiligi") or Decimal("0.00")) for k in alis_rows),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        miktar = Decimal(lot_row.get("mevcut_miktar") or Decimal("0.000"))
        birim_mal = Decimal(lot_row.get("birim_maliyet") or Decimal("0.00"))
        raw_total = (miktar * birim_mal).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if raw_total > Decimal("0.00"):
            pb = str(lot_row.get("para_birimi") or "TRY").upper()
            tx_date = (
                lot_row.get("alis_fatura_tarihi")
                or lot_row.get("fatura_tarihi")
                or (lot_row["created_at"].date() if lot_row.get("created_at") else date.today())
            )
            try:
                kur_val, _ = get_usd_conversion_rate(session, tx_date, pb)
                alis_usd = convert_amount_to_usd(raw_total, pb, kur_val)
            except KurBulunamadiError:
                alis_usd = Decimal("0.00")
        else:
            alis_usd = Decimal("0.00")

    ek_usd = sum(
        (Decimal(k.get("usd_karsiligi") or Decimal("0.00")) for k in ek_rows),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return (alis_usd + ek_usd).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_block_snapshot(
    session: Session,
    lot_id: int,
    *,
    for_update: bool = False,
) -> dict[str, Any] | None:
    """Tek bir stok bloğunun tüm teknik, depo, yoğunluk, hacim ve giydirilmiş USD maliyet özetini döndürür."""
    lot_tbl, depo_tbl, tas_tbl = _get_stok_tables()
    urun_tbl = Base.metadata.tables.get("urunler")
    if lot_tbl is None:
        return None

    if for_update:
        # Outer-join FOR UPDATE PostgreSQL kısıtını aşmak için önce ana lot satırını kilitle
        session.execute(
            apply_for_update(session, select(lot_tbl.c.id).where(lot_tbl.c.id == lot_id))
        ).first()

    select_cols = [lot_tbl]
    join_from = lot_tbl
    if depo_tbl is not None:
        join_from = join_from.outerjoin(depo_tbl, lot_tbl.c.depo_id == depo_tbl.c.id)
        select_cols.extend([depo_tbl.c.depo_kodu, depo_tbl.c.depo_adi])
    if tas_tbl is not None:
        join_from = join_from.outerjoin(tas_tbl, lot_tbl.c.tas_cinsi_id == tas_tbl.c.id)
        select_cols.append(tas_tbl.c.ozgul_agirlik)
    if urun_tbl is not None:
        join_from = join_from.outerjoin(urun_tbl, lot_tbl.c.urun_id == urun_tbl.c.id)
        select_cols.append(urun_tbl.c.birim.label("urun_birim"))

    row = (
        session.execute(select(*select_cols).select_from(join_from).where(lot_tbl.c.id == lot_id))
        .mappings()
        .first()
    )
    if row is None:
        return None

    item = dict(row)
    lot_ba = item.get("birim_agirlik")
    tas_ba = item.get("ozgul_agirlik")
    density = (
        Decimal(lot_ba)
        if lot_ba is not None and Decimal(lot_ba) > 0
        else (
            Decimal(tas_ba)
            if tas_ba is not None and Decimal(tas_ba) > 0
            else Decimal("2.70")
        )
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    item["effective_birim_agirlik"] = density
    item["computed_hacim_m3"] = _compute_block_volume_m3_from_row(item, density)
    item["landed_cost_usd"] = get_lot_landed_cost_usd(session, lot_id)
    item["display_code"] = resolve_stock_display_code(
        lot_no=item.get("lot_no"),
        kategori=item.get("kategori"),
        blok_no=item.get("blok_no"),
        ana_lot_kodu=item.get("ana_lot_kodu"),
        plaka_sira_no=item.get("plaka_sira_no"),
        kasa_no=item.get("kasa_no"),
    )
    return item


def list_cuttable_blocks_for_company(
    session: Session,
    firma_id: int | None,
    *,
    include_lot_id: int | None = None,
) -> list[dict[str, Any]]:
    """Kesime verilebilecek BLOK kayıtlarını (Stokta veya Rezerve) hacim ve maliyet bilgisiyle listeler."""
    lot_tbl, depo_tbl, tas_tbl = _get_stok_tables()
    urun_tbl = Base.metadata.tables.get("urunler")
    if lot_tbl is None:
        return []

    conds = [
        lot_tbl.c.kategori.ilike("BLOK"),
        lot_tbl.c.mevcut_miktar > Decimal("0.000"),
    ]
    if firma_id is not None:
        conds.append(lot_tbl.c.firma_id == firma_id)

    status_cond = lot_tbl.c.durum.in_(("Stokta", "Rezerve"))
    if include_lot_id:
        conds.append(or_(status_cond, lot_tbl.c.id == include_lot_id))
    else:
        conds.append(status_cond)

    select_cols = [lot_tbl]
    join_from = lot_tbl
    if depo_tbl is not None:
        join_from = join_from.outerjoin(depo_tbl, lot_tbl.c.depo_id == depo_tbl.c.id)
        select_cols.extend([depo_tbl.c.depo_kodu, depo_tbl.c.depo_adi])
    if tas_tbl is not None:
        join_from = join_from.outerjoin(tas_tbl, lot_tbl.c.tas_cinsi_id == tas_tbl.c.id)
        select_cols.append(tas_tbl.c.ozgul_agirlik)
    if urun_tbl is not None:
        join_from = join_from.outerjoin(urun_tbl, lot_tbl.c.urun_id == urun_tbl.c.id)
        select_cols.append(urun_tbl.c.birim.label("urun_birim"))

    rows = (
        session.execute(
            select(*select_cols)
            .select_from(join_from)
            .where(and_(*conds))
            .order_by(lot_tbl.c.blok_no.asc(), lot_tbl.c.lot_no.asc())
        )
        .mappings()
        .all()
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        lot_ba = item.get("birim_agirlik")
        tas_ba = item.get("ozgul_agirlik")
        density = (
            Decimal(lot_ba)
            if lot_ba is not None and Decimal(lot_ba) > 0
            else (
                Decimal(tas_ba)
                if tas_ba is not None and Decimal(tas_ba) > 0
                else Decimal("2.70")
            )
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        item["effective_birim_agirlik"] = density
        item["computed_hacim_m3"] = _compute_block_volume_m3_from_row(item, density)
        item["landed_cost_usd"] = get_lot_landed_cost_usd(session, int(item["id"]))
        item["display_code"] = resolve_stock_display_code(
            lot_no=item.get("lot_no"),
            kategori=item.get("kategori"),
            blok_no=item.get("blok_no"),
            ana_lot_kodu=item.get("ana_lot_kodu"),
            plaka_sira_no=item.get("plaka_sira_no"),
            kasa_no=item.get("kasa_no"),
        )
        out.append(item)
    return out


def list_active_orders_for_cutting(
    session: Session,
    firma_id: int | None,
    *,
    include_siparis_id: int | None = None,
) -> list[dict[str, Any]]:
    """Kesim emrine bağlanabilecek açık Kesin Sipariş listesini çapraz import olmadan döndürür."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    cari_tbl = Base.metadata.tables.get("cariler")
    if sip_tbl is None:
        return []

    conds = []
    if firma_id is not None:
        conds.append(sip_tbl.c.firma_id == firma_id)

    active_cond = and_(
        sip_tbl.c.belge_tipi == "KESİN SİPARİŞ",
        sip_tbl.c.durum.in_(("ONAYLANDI", "ÜRETİMDE", "SEVKİYATA HAZIR")),
    )
    if include_siparis_id:
        conds.append(or_(active_cond, sip_tbl.c.id == include_siparis_id))
    else:
        conds.append(active_cond)

    select_cols = [
        sip_tbl.c.id,
        sip_tbl.c.firma_id,
        sip_tbl.c.cari_id,
        sip_tbl.c.siparis_no,
        sip_tbl.c.belge_tipi,
        sip_tbl.c.durum,
        sip_tbl.c.siparis_tarihi,
        sip_tbl.c.para_birimi,
        sip_tbl.c.satis_turu,
    ]
    join_from = sip_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
        select_cols.append(cari_tbl.c.unvan.label("cari_unvan"))

    rows = (
        session.execute(
            select(*select_cols)
            .select_from(join_from)
            .where(and_(*conds))
            .order_by(desc(sip_tbl.c.siparis_tarihi), desc(sip_tbl.c.id))
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def get_order_snapshot(session: Session, siparis_id: int) -> dict[str, Any] | None:
    """Tek bir siparişin özet bilgilerini çapraz import olmadan döndürür."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    cari_tbl = Base.metadata.tables.get("cariler")
    if sip_tbl is None:
        return None
    select_cols = [
        sip_tbl.c.id,
        sip_tbl.c.firma_id,
        sip_tbl.c.cari_id,
        sip_tbl.c.siparis_no,
        sip_tbl.c.belge_tipi,
        sip_tbl.c.durum,
        sip_tbl.c.siparis_tarihi,
        sip_tbl.c.para_birimi,
        sip_tbl.c.satis_turu,
    ]
    join_from = sip_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
        select_cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    row = (
        session.execute(select(*select_cols).select_from(join_from).where(sip_tbl.c.id == siparis_id))
        .mappings()
        .first()
    )
    return dict(row) if row is not None else None


def is_lot_linked_to_order(session: Session, lot_id: int, siparis_id: int) -> bool:
    """Belirtilen bloğun verilen siparişe rezerve edilip edilmediğini kontrol eder."""
    kalem_tbl = Base.metadata.tables.get("siparis_kalemleri")
    if kalem_tbl is None:
        return False
    found = session.scalar(
        select(kalem_tbl.c.id)
        .where(
            kalem_tbl.c.siparis_id == siparis_id,
            kalem_tbl.c.rezerve_lot_id == lot_id,
        )
        .limit(1)
    )
    return found is not None


def update_lot_status_and_record_movement(
    session: Session,
    *,
    lot_id: int,
    new_status: str,
    hareket_tipi: str,
    tarih: date,
    belge_no: str | None,
    aciklama: str,
    kaynak_depo_id: int | None = None,
    hedef_depo_id: int | None = None,
    disallow_statuses: tuple[str, ...] = (),
) -> None:
    """Stok lot durumunu günceller ve stok_hareketleri yaşam döngüsü kaydını atomik oturumda yazar."""
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    hrk_tbl = Base.metadata.tables.get("stok_hareketleri")
    if lot_tbl is None:
        return

    lot_row = (
        session.execute(apply_for_update(session, select(lot_tbl).where(lot_tbl.c.id == lot_id)))
        .mappings()
        .first()
    )
    if lot_row is None:
        return

    current_status = lot_row.get("durum")
    if disallow_statuses and current_status in disallow_statuses:
        lot_code = lot_row.get("lot_kodu") or lot_row.get("blok_no") or f"ID: {lot_id}"
        raise ValueError(
            f"Stok lotu ({lot_code}) zaten '{current_status}' durumunda; tekrar satılamaz."
        )

    session.execute(update(lot_tbl).where(lot_tbl.c.id == lot_id).values(durum=new_status))

    if hrk_tbl is not None:
        session.execute(
            insert(hrk_tbl).values(
                firma_id=lot_row.get("firma_id"),
                tarih=tarih,
                belge_no=belge_no[:60] if belge_no else None,
                hareket_tipi=hareket_tipi[:40],
                lot_id=lot_id,
                urun_id=lot_row["urun_id"],
                kaynak_depo_id=kaynak_depo_id if kaynak_depo_id is not None else lot_row.get("depo_id"),
                hedef_depo_id=hedef_depo_id,
                miktar=Decimal(lot_row.get("mevcut_miktar") or Decimal("0.000")),
                birim_fiyat=Decimal(lot_row.get("birim_maliyet") or Decimal("0.00")),
                aciklama=aciklama,
            )
        )
    session.flush()


def _resolve_or_create_plaka_urun(
    session: Session,
    *,
    cinsi: str,
    yuzey_islemi: str | None,
    firma_id: int | None,
) -> Urunler:
    """Kesimden çıkan plakalar için PLAKA / m² ürün kartını bulur veya oluşturur."""
    clean_cinsi = tr_upper((cinsi or "DOĞAL TAŞ").strip())
    clean_yuzey = tr_upper((yuzey_islemi or "").strip()) or None

    stmt = select(Urunler).where(
        Urunler.kategori == "PLAKA",
        Urunler.urun_adi == clean_cinsi,
        Urunler.birim == "m2",
    )
    if firma_id is not None:
        stmt = stmt.where(Urunler.firma_id == firma_id)
    if clean_yuzey:
        stmt = stmt.where(Urunler.yuzey_islemi == clean_yuzey)
    else:
        stmt = stmt.where(or_(Urunler.yuzey_islemi.is_(None), Urunler.yuzey_islemi == ""))

    existing = session.scalar(stmt)
    if existing is not None:
        return existing

    next_code = generate_next_code(session, Urunler, "urun_kodu", "URN", width=4)
    urun = Urunler(
        firma_id=firma_id,
        urun_kodu=next_code,
        urun_adi=clean_cinsi,
        kategori="PLAKA",
        birim="m2",
        yuzey_islemi=clean_yuzey,
        aktif=True,
    )
    session.add(urun)
    session.flush()
    return urun


def create_slabs_from_cutting_order(
    session: Session,
    *,
    source_block: dict[str, Any],
    firma_id: int,
    hedef_depo_id: int,
    hedef_yuzey: str,
    yuzey_islemi_id: int | None,
    slab_specs: list[dict[str, Decimal]],
    total_production_cost_usd: Decimal,
    emri_no: str,
    tamamlanma_tarihi: date,
    baslangic_plaka_no: int = 1,
    haric_plaka_nolari: set[int] | None = None,
    user_id: int | None = None,
) -> list[dict[str, Any]]:
    """Kesim sonucu çıkan tekil plakaları ({BLOK_NO}-00/01..N, hariç tutulanları atlayarak) oluşturur, ana bloğa bağlar ve USD maliyetini m² oranında dağıtır."""
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    hrk_tbl = Base.metadata.tables.get("stok_hareketleri")
    cost_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")
    if lot_tbl is None:
        raise ValueError("stok_lotlari tablosu bulunamadı.")
    if not slab_specs:
        raise ValueError("En az bir plaka ölçüsü girilmelidir.")

    start_num = int(baslangic_plaka_no)
    if start_num < 0:
        raise ValueError("Plaka başlangıç numarası negatif olamaz.")
    excluded_nums = {int(n) for n in (haric_plaka_nolari or set()) if int(n) >= 0}

    cinsi = str(source_block.get("cinsi") or "DOĞAL TAŞ")
    density = Decimal(source_block.get("effective_birim_agirlik") or Decimal("2.70")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    urun = _resolve_or_create_plaka_urun(
        session,
        cinsi=cinsi,
        yuzey_islemi=hedef_yuzey,
        firma_id=firma_id,
    )

    base_code = str(source_block.get("blok_no") or source_block.get("lot_no") or f"BLK-{source_block['id']}").strip().upper()
    existing_codes = set(
        session.scalars(
            select(lot_tbl.c.lot_no).where(lot_tbl.c.lot_no.ilike(f"{base_code}-%"))
        ).all()
    )
    existing_nums: set[int] = set()
    prefix_dash = f"{base_code}-"
    for code in existing_codes:
        c_up = (code or "").strip().upper()
        if c_up.startswith(prefix_dash):
            tail = c_up[len(prefix_dash) :]
            if tail.isdigit():
                existing_nums.add(int(tail))

    # Her plakanın kesin m² alanı ve kg ağırlığı
    prepared: list[dict[str, Any]] = []
    total_m2 = Decimal("0.000")
    for spec in slab_specs:
        boy = Decimal(spec["boy_cm"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        yuk = Decimal(spec["yukseklik_cm"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        kal = Decimal(spec["kalinlik_cm"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        area_m2 = ((boy * yuk) / Decimal("10000")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        weight_kg = ((boy * yuk * kal * density) / Decimal("1000")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        total_m2 = (total_m2 + area_m2).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        prepared.append(
            {
                "boy_cm": boy,
                "yukseklik_cm": yuk,
                "kalinlik_cm": kal,
                "area_m2": area_m2,
                "weight_kg": weight_kg,
            }
        )

    total_cost_q = Decimal(total_production_cost_usd or Decimal("0.00")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    # Toplam USD üretim maliyetini m² oranına göre En Büyük Kalan (Largest Remainder) yöntemiyle dağıt:
    # Böylece tüm plakalar ±0,01 USD içinde dengeli birim maliyete sahip olur ve toplam kuruşu kuruşuna tutar.
    if total_m2 <= Decimal("0.000") or total_cost_q <= Decimal("0.00"):
        for entry in prepared:
            entry["slab_cost_usd"] = Decimal("0.00")
            entry["unit_usd"] = Decimal("0.00")
    else:
        total_cents = int((total_cost_q * Decimal("100")).to_integral_value(rounding=ROUND_HALF_UP))
        raw_shares = [
            (total_cost_q * entry["area_m2"]) / total_m2
            for entry in prepared
        ]
        floor_cents = [int((val * Decimal("100")).to_integral_value(rounding="ROUND_FLOOR")) for val in raw_shares]
        remainders = [
            (val * Decimal("100")) - Decimal(fc)
            for val, fc in zip(raw_shares, floor_cents, strict=True)
        ]
        leftover_cents = total_cents - sum(floor_cents)
        if leftover_cents > 0:
            ranked_indices = sorted(
                range(len(prepared)),
                key=lambda i: (remainders[i], prepared[i]["area_m2"], -i),
                reverse=True,
            )
            for idx in ranked_indices[:leftover_cents]:
                floor_cents[idx] += 1
        elif leftover_cents < 0:
            ranked_indices = sorted(
                range(len(prepared)),
                key=lambda i: (remainders[i], -i),
            )
            for idx in ranked_indices[: abs(leftover_cents)]:
                floor_cents[idx] -= 1

        for idx, entry in enumerate(prepared):
            slab_cost_usd = (Decimal(floor_cents[idx]) / Decimal("100")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            unit_usd = (
                (slab_cost_usd / entry["area_m2"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if entry["area_m2"] > Decimal("0.000")
                else Decimal("0.00")
            )
            entry["slab_cost_usd"] = slab_cost_usd
            entry["unit_usd"] = unit_usd

    # Başlangıç numarasından başlayarak hariç tutulan (kırık/fire) ve çakışan numaraları atla
    assigned_nums: list[int] = []
    current_num = start_num
    for _ in prepared:
        while current_num in excluded_nums or current_num in existing_nums:
            current_num += 1
        assigned_nums.append(current_num)
        existing_nums.add(current_num)
        current_num += 1

    pad = max(2, len(str(max(assigned_nums)))) if assigned_nums else 2

    created_slabs: list[dict[str, Any]] = []
    for entry, seq in zip(prepared, assigned_nums, strict=True):
        lot_no = f"{base_code}-{seq:0{pad}d}"
        existing_codes.add(lot_no)

        res = session.execute(
            insert(lot_tbl).values(
                firma_id=firma_id,
                lot_no=lot_no,
                urun_id=urun.id,
                depo_id=hedef_depo_id,
                tedarikci_id=source_block.get("tedarikci_id"),
                tedarikci_cari_id=source_block.get("tedarikci_cari_id") or source_block.get("tedarikci_id"),
                kaynak_lot_id=int(source_block["id"]),
                kategori="PLAKA",
                cinsi=cinsi,
                tas_cinsi_id=source_block.get("tas_cinsi_id"),
                yuzey_islemi=tr_upper(hedef_yuzey),
                yuzey_islemi_id=yuzey_islemi_id,
                mense=source_block.get("mense"),
                mensei=source_block.get("mensei"),
                blok_no=base_code,
                ana_lot_kodu=base_code,
                plaka_sira_no=seq,
                plaka_baslangic_no=str(start_num),
                kaynak="ÜRETİM",
                alis_tipi=source_block.get("alis_tipi"),
                fiyatlandirma_birimi="M2",
                seleksiyon=source_block.get("seleksiyon"),
                boy_cm=entry["boy_cm"],
                yukseklik_cm=entry["yukseklik_cm"],
                kalinlik_cm=entry["kalinlik_cm"],
                birim_agirlik=density,
                agirlik_kg=entry["weight_kg"],
                adet=1,
                kasa_adedi=0,
                kasa_ici_adet=0,
                mevcut_miktar=entry["area_m2"],
                birim_maliyet=entry["unit_usd"],
                para_birimi="USD",
                fatura_durumu=source_block.get("fatura_durumu"),
                fatura_no=emri_no,
                fatura_tarihi=tamamlanma_tarihi,
                alis_fatura_no=emri_no,
                alis_fatura_tarihi=tamamlanma_tarihi,
                nakliye_dahil=False,
                kdv_dahil=False,
                fatura_islendi=False,
                durum="Stokta",
                notlar=f"KESİM EMRİ: {emri_no} (KAYNAK BLOK: {base_code})",
            )
        )
        new_lot_id = int(res.inserted_primary_key[0])

        # Plakanın ilk üretim/giydirilmiş maliyet kalemini yaz
        if cost_tbl is not None and entry["slab_cost_usd"] > Decimal("0.00"):
            session.execute(
                insert(cost_tbl).values(
                    firma_id=firma_id,
                    stok_lot_id=new_lot_id,
                    maliyet_turu="ALIS",
                    aciklama=f"ÜRETİM / KESİM MALİYETİ ({emri_no} • {base_code})",
                    belge_no=emri_no[:60],
                    islem_tarihi=tamamlanma_tarihi,
                    tutar=entry["slab_cost_usd"],
                    para_birimi="USD",
                    kur_degeri=Decimal("1.0000"),
                    usd_karsiligi=entry["slab_cost_usd"],
                    tedarikci_cari_id=source_block.get("tedarikci_cari_id") or source_block.get("tedarikci_id"),
                    kdv_orani=Decimal("0.00"),
                    kdv_dahil=False,
                    net_tutar=entry["slab_cost_usd"],
                    kdv_tutari=Decimal("0.00"),
                    brut_tutar=entry["slab_cost_usd"],
                    cari_hareket_id=None,
                    olusturan_id=user_id,
                )
            )

        # Plakanın yaşam döngüsü geçmişine üretim girişini yaz
        if hrk_tbl is not None:
            session.execute(
                insert(hrk_tbl).values(
                    firma_id=firma_id,
                    tarih=tamamlanma_tarihi,
                    belge_no=emri_no[:60],
                    hareket_tipi="Üretim Girişi",
                    lot_id=new_lot_id,
                    urun_id=urun.id,
                    kaynak_depo_id=None,
                    hedef_depo_id=hedef_depo_id,
                    miktar=entry["area_m2"],
                    birim_fiyat=entry["unit_usd"],
                    aciklama=f"KESİM ÜRETİMİ ({emri_no} • KAYNAK BLOK: {base_code})",
                )
            )

        created_slabs.append(
            {
                "id": new_lot_id,
                "lot_no": lot_no,
                "display_code": lot_no,
                "plaka_sira_no": seq,
                "boy_cm": entry["boy_cm"],
                "yukseklik_cm": entry["yukseklik_cm"],
                "kalinlik_cm": entry["kalinlik_cm"],
                "area_m2": entry["area_m2"],
                "weight_kg": entry["weight_kg"],
                "slab_cost_usd": entry["slab_cost_usd"],
                "unit_usd": entry["unit_usd"],
            }
        )

    session.flush()
    return created_slabs


def list_child_slabs_for_block(session: Session, kaynak_lot_id: int) -> list[dict[str, Any]]:
    """Belirtilen ana bloktan kesilerek üretilen tüm tekil plakaları listeler."""
    lot_tbl, depo_tbl, _ = _get_stok_tables()
    if lot_tbl is None:
        return []
    select_cols = [
        lot_tbl.c.id,
        lot_tbl.c.lot_no,
        lot_tbl.c.kategori,
        lot_tbl.c.blok_no,
        lot_tbl.c.ana_lot_kodu,
        lot_tbl.c.plaka_sira_no,
        lot_tbl.c.kasa_no,
        lot_tbl.c.cinsi,
        lot_tbl.c.yuzey_islemi,
        lot_tbl.c.boy_cm,
        lot_tbl.c.yukseklik_cm,
        lot_tbl.c.kalinlik_cm,
        lot_tbl.c.mevcut_miktar,
        lot_tbl.c.agirlik_kg,
        lot_tbl.c.birim_maliyet,
        lot_tbl.c.para_birimi,
        lot_tbl.c.durum,
    ]
    join_from = lot_tbl
    if depo_tbl is not None:
        join_from = join_from.outerjoin(depo_tbl, lot_tbl.c.depo_id == depo_tbl.c.id)
        select_cols.append(depo_tbl.c.depo_adi)

    rows = (
        session.execute(
            select(*select_cols)
            .select_from(join_from)
            .where(lot_tbl.c.kaynak_lot_id == kaynak_lot_id)
            .order_by(lot_tbl.c.plaka_sira_no.asc(), lot_tbl.c.lot_no.asc())
        )
        .mappings()
        .all()
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        miktar = Decimal(item.get("mevcut_miktar") or Decimal("0.000"))
        birim_mal = Decimal(item.get("birim_maliyet") or Decimal("0.00"))
        item["toplam_maliyet"] = (miktar * birim_mal).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        item["display_code"] = resolve_stock_display_code(
            lot_no=item.get("lot_no"),
            kategori=item.get("kategori"),
            blok_no=item.get("blok_no"),
            ana_lot_kodu=item.get("ana_lot_kodu"),
            plaka_sira_no=item.get("plaka_sira_no"),
            kasa_no=item.get("kasa_no"),
        )
        out.append(item)
    return out


def get_lot_cutting_history(
    session: Session,
    lot_id: int,
    *,
    kaynak_lot_id: int | None = None,
    firma_id: int | None = None,
) -> list[dict[str, Any]]:
    """Belirtilen bloğun (veya kesimden çıkan plakanın kaynak bloğunun) kesim emirlerini döndürür."""
    emr_tbl = Base.metadata.tables.get("uretim_emirleri")
    cari_tbl = Base.metadata.tables.get("cariler")
    if emr_tbl is None:
        return []

    target_block_id = kaynak_lot_id if kaynak_lot_id is not None else lot_id
    conds = [emr_tbl.c.kaynak_blok_id == target_block_id]
    if firma_id is not None:
        conds.append(emr_tbl.c.firma_id == firma_id)

    select_cols = [
        emr_tbl.c.id,
        emr_tbl.c.emri_no,
        emr_tbl.c.uretim_tipi,
        emr_tbl.c.durum,
        emr_tbl.c.baslangic_tarihi,
        emr_tbl.c.tamamlanma_tarihi,
        emr_tbl.c.hedef_kalinlik_cm,
        emr_tbl.c.hedef_yuzey,
        emr_tbl.c.toplam_uretilen_adet,
        emr_tbl.c.toplam_uretilen_m2,
        emr_tbl.c.fire_orani_yuzde,
        emr_tbl.c.baslangic_plaka_no,
        emr_tbl.c.haric_plaka_nolari,
    ]
    join_from = emr_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, emr_tbl.c.fason_cari_id == cari_tbl.c.id)
        select_cols.append(cari_tbl.c.unvan.label("fason_cari_unvan"))

    rows = (
        session.execute(
            select(*select_cols)
            .select_from(join_from)
            .where(and_(*conds))
            .order_by(desc(emr_tbl.c.baslangic_tarihi), desc(emr_tbl.c.id))
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


# ============================================================================
# FAZ 4A — SEVKİYAT & SATIŞ FATURASI ÇAPRAZ İMPORTSUZ KÖPRÜ SORGULARI
# ============================================================================

SHIPPABLE_ORDER_STATUSES: tuple[str, ...] = (
    "ONAYLANDI",
    "ÜRETİMDE",
    "SEVKİYATA HAZIR",
    "KISMİ SEVK",
)


def list_shippable_orders_for_company(
    session: Session,
    firma_id: int | None,
    *,
    include_siparis_id: int | None = None,
) -> list[dict[str, Any]]:
    """Sevkiyat açılabilecek onaylı KESİN SİPARİŞ belgelerini çapraz import olmadan listeler."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    cari_tbl = Base.metadata.tables.get("cariler")
    if sip_tbl is None:
        return []

    conds = [sip_tbl.c.belge_tipi == "KESİN SİPARİŞ"]
    if firma_id is not None:
        conds.append(sip_tbl.c.firma_id == firma_id)

    status_cond = sip_tbl.c.durum.in_(SHIPPABLE_ORDER_STATUSES)
    if include_siparis_id:
        conds.append(or_(status_cond, sip_tbl.c.id == include_siparis_id))
    else:
        conds.append(status_cond)

    select_cols = [
        sip_tbl.c.id,
        sip_tbl.c.firma_id,
        sip_tbl.c.siparis_no,
        sip_tbl.c.belge_tipi,
        sip_tbl.c.durum,
        sip_tbl.c.cari_id,
        sip_tbl.c.siparis_tarihi,
        sip_tbl.c.para_birimi,
        sip_tbl.c.tcmb_kuru,
        sip_tbl.c.satis_turu,
        sip_tbl.c.kdv_orani,
        sip_tbl.c.genel_toplam,
    ]
    join_from = sip_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
        select_cols.extend(
            [
                cari_tbl.c.unvan.label("cari_unvan"),
                cari_tbl.c.cari_kodu.label("cari_kodu"),
            ]
        )

    rows = (
        session.execute(
            select(*select_cols)
            .select_from(join_from)
            .where(and_(*conds))
            .order_by(desc(sip_tbl.c.siparis_tarihi), desc(sip_tbl.c.id))
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def get_already_shipped_lot_ids(
    session: Session,
    siparis_id: int,
    *,
    exclude_sevkiyat_id: int | None = None,
) -> set[int]:
    """Bir sipariş için iptal edilmemiş sevkiyatlarda yer alan stok_lot_id kümesini döndürür."""
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    svk_kalem_tbl = Base.metadata.tables.get("sevkiyat_kalemleri")
    if svk_tbl is None or svk_kalem_tbl is None:
        return set()

    conds = [
        svk_tbl.c.siparis_id == siparis_id,
        svk_tbl.c.durum.in_(("HAZIRLANIYOR", "SEVK_EDILDI")),
    ]
    if exclude_sevkiyat_id is not None:
        conds.append(svk_tbl.c.id != exclude_sevkiyat_id)

    stmt = (
        select(svk_kalem_tbl.c.stok_lot_id)
        .select_from(svk_kalem_tbl.join(svk_tbl, svk_kalem_tbl.c.sevkiyat_id == svk_tbl.c.id))
        .where(and_(*conds))
    )
    return {int(lid) for lid in session.scalars(stmt).all() if lid is not None}


def get_order_detail_for_shipment(
    session: Session,
    siparis_id: int,
    *,
    exclude_sevkiyat_id: int | None = None,
    for_update: bool = False,
) -> dict[str, Any] | None:
    """Sevkiyat ve fatura oluşturma için sipariş başlığını ve sevk edilebilir stok kalem/plakalarını döndürür."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    kalem_tbl = Base.metadata.tables.get("siparis_kalemleri")
    plaka_tbl = Base.metadata.tables.get("siparis_kalem_plakalari")
    cari_tbl = Base.metadata.tables.get("cariler")
    tas_tbl = Base.metadata.tables.get("tas_cinsleri")
    yuzey_tbl = Base.metadata.tables.get("yuzey_islemleri")
    if sip_tbl is None or kalem_tbl is None:
        return None

    if for_update:
        session.execute(
            apply_for_update(
                session, select(sip_tbl.c.id).where(sip_tbl.c.id == siparis_id)
            )
        ).first()

    select_cols = [sip_tbl]
    join_from = sip_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
        select_cols.extend(
            [
                cari_tbl.c.unvan.label("cari_unvan"),
                cari_tbl.c.cari_kodu.label("cari_kodu"),
            ]
        )

    order_row = (
        session.execute(
            select(*select_cols).select_from(join_from).where(sip_tbl.c.id == siparis_id)
        )
        .mappings()
        .first()
    )
    if order_row is None:
        return None

    order_dict = dict(order_row)
    shipped_lot_ids = get_already_shipped_lot_ids(
        session, siparis_id, exclude_sevkiyat_id=exclude_sevkiyat_id
    )

    k_cols = [kalem_tbl]
    k_join = kalem_tbl
    if tas_tbl is not None:
        k_join = k_join.outerjoin(tas_tbl, kalem_tbl.c.tas_cinsi_id == tas_tbl.c.id)
        k_cols.append(tas_tbl.c.ad.label("tas_cinsi_ad"))
    if yuzey_tbl is not None:
        k_join = k_join.outerjoin(yuzey_tbl, kalem_tbl.c.yuzey_islemi_id == yuzey_tbl.c.id)
        k_cols.append(yuzey_tbl.c.ad.label("yuzey_ad"))

    kalem_rows = (
        session.execute(
            select(*k_cols)
            .select_from(k_join)
            .where(kalem_tbl.c.siparis_id == siparis_id)
            .order_by(kalem_tbl.c.sira_no.asc(), kalem_tbl.c.id.asc())
        )
        .mappings()
        .all()
    )

    plaka_by_kalem: dict[int, list[dict[str, Any]]] = {}
    all_lot_ids: set[int] = set()
    for kr in kalem_rows:
        if kr.get("rezerve_lot_id"):
            all_lot_ids.add(int(kr["rezerve_lot_id"]))
    if plaka_tbl is not None and kalem_rows:
        k_ids = [int(kr["id"]) for kr in kalem_rows]
        p_rows = (
            session.execute(
                select(plaka_tbl)
                .where(plaka_tbl.c.siparis_kalem_id.in_(k_ids))
                .order_by(plaka_tbl.c.bundle_no.asc(), plaka_tbl.c.id.asc())
            )
            .mappings()
            .all()
        )
        for pr in p_rows:
            plaka_by_kalem.setdefault(int(pr["siparis_kalem_id"]), []).append(dict(pr))
            all_lot_ids.add(int(pr["stok_lot_id"]))

    lot_map = get_lots_by_ids(session, all_lot_ids)

    shippable_items: list[dict[str, Any]] = []
    kalem_summaries: list[dict[str, Any]] = []

    for kr in kalem_rows:
        kid = int(kr["id"])
        birim_fiyat = Decimal(kr.get("birim_fiyat") or Decimal("0.00")).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP
        )
        tas_ad = kr.get("tas_cinsi_ad") or "-"
        yuzey_ad = kr.get("yuzey_ad") or ""
        desc_txt = f"{kr.get('kategori') or 'STOK'} - {tas_ad}" + (
            f" ({yuzey_ad})" if yuzey_ad else ""
        )
        kalem_summaries.append(
            {
                "siparis_kalem_id": kid,
                "sira_no": kr.get("sira_no"),
                "kategori": kr.get("kategori"),
                "aciklama": desc_txt,
                "miktar": Decimal(kr.get("miktar") or Decimal("0.000")),
                "birim": kr.get("birim") or "M2",
                "birim_fiyat": birim_fiyat,
                "satir_toplam": Decimal(kr.get("satir_toplam") or Decimal("0.00")),
            }
        )

        p_list = plaka_by_kalem.get(kid, [])
        if p_list:
            for pr in p_list:
                lid = int(pr["stok_lot_id"])
                lot_info = lot_map.get(lid)
                if not lot_info:
                    continue
                miktar = Decimal(lot_info.get("mevcut_miktar") or Decimal("0.000")).quantize(
                    Decimal("0.001"), rounding=ROUND_HALF_UP
                )
                kg = Decimal(lot_info.get("agirlik_kg") or Decimal("0.00")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                satir_tutar = (miktar * birim_fiyat).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                already = lid in shipped_lot_ids or lot_info.get("durum") == "Sevk Edildi"
                shippable_items.append(
                    {
                        "siparis_kalem_id": kid,
                        "stok_lot_id": lid,
                        "display_code": lot_info["display_code"],
                        "lot_no": lot_info["lot_no"],
                        "kategori": lot_info.get("kategori") or kr.get("kategori") or "PLAKA",
                        "cinsi": lot_info.get("cinsi") or tas_ad,
                        "yuzey_islemi": lot_info.get("yuzey_islemi") or yuzey_ad,
                        "bundle_no": pr.get("bundle_no") or lot_info.get("bundle_no") or "",
                        "depo_adi": lot_info.get("depo_adi") or "-",
                        "miktar_m2": miktar,
                        "adet": int(lot_info.get("adet") or 1),
                        "agirlik_kg": kg,
                        "birim_fiyat": birim_fiyat,
                        "satir_tutari": satir_tutar,
                        "durum": lot_info.get("durum") or "-",
                        "already_shipped": already,
                    }
                )
        elif kr.get("rezerve_lot_id"):
            lid = int(kr["rezerve_lot_id"])
            lot_info = lot_map.get(lid)
            if not lot_info:
                continue
            miktar = Decimal(lot_info.get("mevcut_miktar") or Decimal("0.000")).quantize(
                Decimal("0.001"), rounding=ROUND_HALF_UP
            )
            kg = Decimal(lot_info.get("agirlik_kg") or Decimal("0.00")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if kg <= Decimal("0.00") and lot_info.get("tonaj"):
                kg = (Decimal(lot_info["tonaj"]) * Decimal("1000")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            satir_tutar = (miktar * birim_fiyat).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            already = lid in shipped_lot_ids or lot_info.get("durum") == "Sevk Edildi"
            shippable_items.append(
                {
                    "siparis_kalem_id": kid,
                    "stok_lot_id": lid,
                    "display_code": lot_info["display_code"],
                    "lot_no": lot_info["lot_no"],
                    "kategori": lot_info.get("kategori") or kr.get("kategori") or "BLOK",
                    "cinsi": lot_info.get("cinsi") or tas_ad,
                    "yuzey_islemi": lot_info.get("yuzey_islemi") or yuzey_ad,
                    "bundle_no": lot_info.get("bundle_no") or "",
                    "depo_adi": lot_info.get("depo_adi") or "-",
                    "miktar_m2": miktar,
                    "adet": int(lot_info.get("adet") or 1),
                    "agirlik_kg": kg,
                    "birim_fiyat": birim_fiyat,
                    "satir_tutari": satir_tutar,
                    "durum": lot_info.get("durum") or "-",
                    "already_shipped": already,
                }
            )

    order_dict["kalemler"] = kalem_summaries
    order_dict["shippable_items"] = shippable_items
    order_dict["total_lot_count"] = len(shippable_items)
    order_dict["remaining_lot_count"] = sum(
        1 for it in shippable_items if not it["already_shipped"]
    )
    return order_dict


def update_order_status_after_shipment(
    session: Session,
    siparis_id: int,
    new_status: str,
) -> None:
    """Sevkiyat onayı sonrası sipariş durumunu (TAMAMLANDI / KISMİ SEVK) atomik oturumda günceller."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    if sip_tbl is None:
        return
    session.execute(
        update(sip_tbl).where(sip_tbl.c.id == siparis_id).values(durum=new_status)
    )
    session.flush()


def get_shipment_detail_for_invoice(
    session: Session,
    sevkiyat_id: int,
    *,
    for_update: bool = False,
) -> dict[str, Any] | None:
    """Satış faturası modülünün çapraz import olmadan sevkiyat başlık ve kalemlerini okumasını sağlar."""
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    kalem_tbl = Base.metadata.tables.get("sevkiyat_kalemleri")
    sip_tbl = Base.metadata.tables.get("siparisler")
    cari_tbl = Base.metadata.tables.get("cariler")
    if svk_tbl is None or kalem_tbl is None:
        return None

    if for_update:
        session.execute(
            apply_for_update(
                session, select(svk_tbl.c.id).where(svk_tbl.c.id == sevkiyat_id)
            )
        ).first()

    select_cols = [svk_tbl]
    join_from = svk_tbl
    if sip_tbl is not None:
        join_from = join_from.outerjoin(sip_tbl, svk_tbl.c.siparis_id == sip_tbl.c.id)
        select_cols.extend(
            [
                sip_tbl.c.siparis_no,
                sip_tbl.c.para_birimi.label("siparis_para_birimi"),
                sip_tbl.c.tcmb_kuru.label("siparis_tcmb_kuru"),
                sip_tbl.c.satis_turu.label("siparis_satis_turu"),
                sip_tbl.c.kdv_orani.label("siparis_kdv_orani"),
            ]
        )
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, svk_tbl.c.cari_id == cari_tbl.c.id)
        select_cols.extend(
            [
                cari_tbl.c.unvan.label("cari_unvan"),
                cari_tbl.c.cari_kodu.label("cari_kodu"),
            ]
        )

    row = (
        session.execute(
            select(*select_cols).select_from(join_from).where(svk_tbl.c.id == sevkiyat_id)
        )
        .mappings()
        .first()
    )
    if row is None:
        return None

    data = dict(row)
    items = (
        session.execute(
            select(kalem_tbl)
            .where(kalem_tbl.c.sevkiyat_id == sevkiyat_id)
            .order_by(kalem_tbl.c.id.asc())
        )
        .mappings()
        .all()
    )
    lot_ids = {int(it["stok_lot_id"]) for it in items if it.get("stok_lot_id")}
    lot_map = get_lots_by_ids(session, lot_ids)

    enriched_items: list[dict[str, Any]] = []
    for it in items:
        d = dict(it)
        linfo = lot_map.get(int(it["stok_lot_id"])) if it.get("stok_lot_id") else None
        d["display_code"] = linfo["display_code"] if linfo else f"LOT#{it.get('stok_lot_id')}"
        d["cinsi"] = linfo.get("cinsi") if linfo else "-"
        d["yuzey_islemi"] = linfo.get("yuzey_islemi") if linfo else ""
        d["kategori"] = linfo.get("kategori") if linfo else "PLAKA"
        enriched_items.append(d)

    data["kalemler"] = enriched_items
    return data


def list_invoiceable_shipments(
    session: Session,
    firma_id: int | None,
) -> list[dict[str, Any]]:
    """Faturalanabilecek SEVK_EDILDI durumundaki sevkiyatları listeler."""
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    cari_tbl = Base.metadata.tables.get("cariler")
    sip_tbl = Base.metadata.tables.get("siparisler")
    if svk_tbl is None:
        return []

    conds = [svk_tbl.c.durum == "SEVK_EDILDI"]
    if firma_id is not None:
        conds.append(svk_tbl.c.firma_id == firma_id)

    select_cols = [
        svk_tbl.c.id,
        svk_tbl.c.sevkiyat_no,
        svk_tbl.c.siparis_id,
        svk_tbl.c.cari_id,
        svk_tbl.c.sevkiyat_tarihi,
        svk_tbl.c.konteyner_no,
        svk_tbl.c.toplam_m2,
        svk_tbl.c.toplam_adet,
    ]
    join_from = svk_tbl
    if cari_tbl is not None:
        join_from = join_from.outerjoin(cari_tbl, svk_tbl.c.cari_id == cari_tbl.c.id)
        select_cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    if sip_tbl is not None:
        join_from = join_from.outerjoin(sip_tbl, svk_tbl.c.siparis_id == sip_tbl.c.id)
        select_cols.extend(
            [
                sip_tbl.c.siparis_no,
                sip_tbl.c.para_birimi.label("para_birimi"),
            ]
        )

    rows = (
        session.execute(
            select(*select_cols)
            .select_from(join_from)
            .where(and_(*conds))
            .order_by(desc(svk_tbl.c.sevkiyat_tarihi), desc(svk_tbl.c.id))
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


# ============================================================================
# FAZ 4B — AÇIK FATURA LİSTESİ & SİPARİŞ/SEVKİYAT GERÇEK KÂRLILIK ANALİZİ
# ============================================================================


def list_open_sales_invoices_for_payment(
    session: Session,
    firma_id: int | None,
    *,
    cari_id: int | None = None,
) -> list[dict[str, Any]]:
    """Tahsilat ekranında ilişkilendirilebilecek ONAYLANDI durumundaki satış faturalarını döndürür."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if ftr_tbl is None:
        return []

    conds = [ftr_tbl.c.durum == "ONAYLANDI"]
    if firma_id is not None:
        conds.append(ftr_tbl.c.firma_id == firma_id)
    if cari_id is not None:
        conds.append(ftr_tbl.c.cari_id == cari_id)

    cols = [
        ftr_tbl.c.id,
        ftr_tbl.c.fatura_no,
        ftr_tbl.c.cari_id,
        ftr_tbl.c.siparis_id,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.vade_tarihi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.genel_toplam,
    ]
    j = ftr_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, ftr_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))

    rows = (
        session.execute(
            select(*cols)
            .select_from(j)
            .where(and_(*conds))
            .order_by(desc(ftr_tbl.c.fatura_tarihi), desc(ftr_tbl.c.id))
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def list_orders_for_cari(
    session: Session,
    firma_id: int | None,
    cari_id: int,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Belirtilen carinin proforma ve kesin siparişlerini çapraz import olmadan döndürür."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    if sip_tbl is None:
        return []
    conds = [sip_tbl.c.cari_id == cari_id]
    if firma_id is not None:
        conds.append(sip_tbl.c.firma_id == firma_id)
    cols = [
        sip_tbl.c.id,
        sip_tbl.c.siparis_no,
        sip_tbl.c.belge_tipi,
        sip_tbl.c.durum,
        sip_tbl.c.siparis_tarihi,
        sip_tbl.c.para_birimi,
        sip_tbl.c.genel_toplam,
        sip_tbl.c.cari_borc_tutari,
    ]
    rows = (
        session.execute(
            select(*cols)
            .where(and_(*conds))
            .order_by(desc(sip_tbl.c.siparis_tarihi), desc(sip_tbl.c.id))
            .limit(limit)
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def list_invoices_for_cari(
    session: Session,
    firma_id: int | None,
    cari_id: int,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Belirtilen carinin tüm satış faturalarını çapraz import olmadan döndürür."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is None:
        return []
    conds = [ftr_tbl.c.cari_id == cari_id]
    if firma_id is not None:
        conds.append(ftr_tbl.c.firma_id == firma_id)
    cols = [
        ftr_tbl.c.id,
        ftr_tbl.c.fatura_no,
        ftr_tbl.c.fatura_tipi,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.vade_tarihi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.genel_toplam,
        ftr_tbl.c.durum,
        ftr_tbl.c.siparis_id,
        ftr_tbl.c.cari_hareket_id,
    ]
    rows = (
        session.execute(
            select(*cols)
            .where(and_(*conds))
            .order_by(desc(ftr_tbl.c.fatura_tarihi), desc(ftr_tbl.c.id))
            .limit(limit)
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def get_order_numbers_map(session: Session, order_ids: list[int]) -> dict[int, str]:
    """Verilen sipariş ID listesi için {siparis_id: siparis_no} haritasını çapraz import olmadan döndürür."""
    clean_ids = sorted({int(i) for i in order_ids if i})
    if not clean_ids:
        return {}
    sip_tbl = Base.metadata.tables.get("siparisler")
    if sip_tbl is None:
        return {}
    rows = session.execute(
        select(sip_tbl.c.id, sip_tbl.c.siparis_no).where(sip_tbl.c.id.in_(clean_ids))
    ).all()
    return {int(oid): str(no or "") for oid, no in rows}


def _get_reserved_lot_ids_for_cari_or_order(
    session: Session,
    *,
    firma_id: int | None,
    cari_id: int | None = None,
    siparis_id: int | None = None,
) -> set[int]:
    """Belirtilen cari veya siparişe rezerve edilmiş stok lot ID'lerini çapraz import olmadan döndürür."""
    if cari_id is None and siparis_id is None:
        return set()
    sip_tbl = Base.metadata.tables.get("siparisler")
    kalem_tbl = Base.metadata.tables.get("siparis_kalemleri")
    plaka_tbl = Base.metadata.tables.get("siparis_kalem_plakalari")
    if sip_tbl is None or kalem_tbl is None:
        return set()

    sip_conds = [sip_tbl.c.durum.notin_(("İPTAL", "REVİZE EDİLDİ"))]
    if firma_id is not None:
        sip_conds.append(sip_tbl.c.firma_id == firma_id)
    if siparis_id is not None:
        sip_conds.append(sip_tbl.c.id == siparis_id)
    elif cari_id is not None:
        sip_conds.append(sip_tbl.c.cari_id == cari_id)

    reserved_ids: set[int] = set()

    # 1) Kalem üzerinde doğrudan rezerve lotlar
    j1 = kalem_tbl.join(sip_tbl, kalem_tbl.c.siparis_id == sip_tbl.c.id)
    for lid in session.scalars(
        select(kalem_tbl.c.rezerve_lot_id)
        .select_from(j1)
        .where(*sip_conds, kalem_tbl.c.rezerve_lot_id.is_not(None))
    ).all():
        if lid:
            reserved_ids.add(int(lid))

    # 2) Tekil plaka rezervasyonları
    if plaka_tbl is not None:
        j2 = plaka_tbl.join(kalem_tbl, plaka_tbl.c.siparis_kalem_id == kalem_tbl.c.id).join(
            sip_tbl, kalem_tbl.c.siparis_id == sip_tbl.c.id
        )
        for lid in session.scalars(
            select(plaka_tbl.c.stok_lot_id)
            .select_from(j2)
            .where(*sip_conds, plaka_tbl.c.stok_lot_id.is_not(None))
        ).all():
            if lid:
                reserved_ids.add(int(lid))

    return reserved_ids


def search_sellable_stock_lots_for_invoice(
    session: Session,
    *,
    firma_id: int | None,
    kategori: str = "",
    tas_cinsi_id: str = "",
    yuzey_islemi_id: str = "",
    depo_id: str = "",
    q: str = "",
    cari_id: int | None = None,
    siparis_id: int | None = None,
    include_lot_ids: set[int] | None = None,
    limit: int = 300,
) -> list[dict[str, Any]]:
    """Satış faturası çoklu stok seçici ve satır içi hızlı arama için satılabilir lotları filtreler."""
    lot_tbl, depo_tbl, tas_tbl = _get_stok_tables()
    if lot_tbl is None:
        return []

    allowed_reserved = _get_reserved_lot_ids_for_cari_or_order(
        session,
        firma_id=firma_id,
        cari_id=cari_id,
        siparis_id=siparis_id,
    )
    extra_ids = {int(i) for i in (include_lot_ids or set()) if i}
    allowed_reserved |= extra_ids

    conds = [lot_tbl.c.mevcut_miktar > Decimal("0.000")]
    if firma_id is not None:
        conds.append(lot_tbl.c.firma_id == firma_id)

    if allowed_reserved:
        conds.append(
            or_(
                lot_tbl.c.durum == "Stokta",
                and_(
                    lot_tbl.c.durum == "Rezerve",
                    lot_tbl.c.id.in_(allowed_reserved),
                ),
                *(
                    [lot_tbl.c.id.in_(extra_ids)]
                    if extra_ids
                    else []
                ),
            )
        )
    else:
        conds.append(lot_tbl.c.durum == "Stokta")

    kat_clean = (kategori or "").strip().upper()
    if kat_clean in ("BLOK", "PLAKA", "EBATLI", "SARF MALZEME"):
        conds.append(lot_tbl.c.kategori.ilike(kat_clean))

    if tas_cinsi_id and str(tas_cinsi_id).strip().isdigit():
        conds.append(lot_tbl.c.tas_cinsi_id == int(str(tas_cinsi_id).strip()))

    if yuzey_islemi_id and str(yuzey_islemi_id).strip().isdigit():
        conds.append(lot_tbl.c.yuzey_islemi_id == int(str(yuzey_islemi_id).strip()))

    if depo_id and str(depo_id).strip().isdigit():
        conds.append(lot_tbl.c.depo_id == int(str(depo_id).strip()))

    if q and q.strip():
        q_clean = q.strip()
        like_raw = f"%{q_clean}%"
        like_up = f"%{tr_upper(q_clean)}%"
        conds.append(
            or_(
                lot_tbl.c.lot_no.ilike(like_raw),
                lot_tbl.c.blok_no.ilike(like_raw),
                lot_tbl.c.ana_lot_kodu.ilike(like_raw),
                lot_tbl.c.kasa_no.ilike(like_raw),
                lot_tbl.c.bundle_no.ilike(like_raw),
                lot_tbl.c.cinsi.ilike(like_raw),
                lot_tbl.c.cinsi.ilike(like_up),
                lot_tbl.c.yuzey_islemi.ilike(like_raw),
                lot_tbl.c.yuzey_islemi.ilike(like_up),
            )
        )

    cols = [
        lot_tbl.c.id,
        lot_tbl.c.lot_no,
        lot_tbl.c.kategori,
        lot_tbl.c.cinsi,
        lot_tbl.c.tas_cinsi_id,
        lot_tbl.c.yuzey_islemi,
        lot_tbl.c.yuzey_islemi_id,
        lot_tbl.c.blok_no,
        lot_tbl.c.ana_lot_kodu,
        lot_tbl.c.plaka_sira_no,
        lot_tbl.c.bundle_no,
        lot_tbl.c.kasa_no,
        lot_tbl.c.en_cm,
        lot_tbl.c.boy_cm,
        lot_tbl.c.yukseklik_cm,
        lot_tbl.c.kalinlik_cm,
        lot_tbl.c.hacim_m3,
        lot_tbl.c.tonaj,
        lot_tbl.c.agirlik_kg,
        lot_tbl.c.fiyatlandirma_birimi,
        lot_tbl.c.mevcut_miktar,
        lot_tbl.c.durum,
        lot_tbl.c.depo_id,
    ]
    join_from = lot_tbl
    if depo_tbl is not None:
        join_from = join_from.outerjoin(depo_tbl, lot_tbl.c.depo_id == depo_tbl.c.id)
        cols.append(depo_tbl.c.depo_adi)
    if tas_tbl is not None:
        join_from = join_from.outerjoin(tas_tbl, lot_tbl.c.tas_cinsi_id == tas_tbl.c.id)
        cols.append(tas_tbl.c.ozgul_agirlik)

    stmt = (
        select(*cols)
        .select_from(join_from)
        .where(and_(*conds))
        .order_by(
            lot_tbl.c.kategori.asc(),
            lot_tbl.c.ana_lot_kodu.asc(),
            lot_tbl.c.blok_no.asc(),
            lot_tbl.c.plaka_sira_no.asc(),
            lot_tbl.c.lot_no.asc(),
        )
        .limit(limit)
    )

    rows = session.execute(stmt).mappings().all()
    out: list[dict[str, Any]] = []
    for row in rows:
        kat = (row["kategori"] or "PLAKA").upper()
        cinsi = (row["cinsi"] or "-").strip()
        yuzey = "" if kat == "BLOK" else (row["yuzey_islemi"] or "").strip()
        lot_kodu = resolve_stock_display_code(
            lot_no=row["lot_no"],
            kategori=kat,
            blok_no=row["blok_no"],
            ana_lot_kodu=row["ana_lot_kodu"],
            plaka_sira_no=row["plaka_sira_no"],
            kasa_no=row["kasa_no"],
        )

        boy = row.get("boy_cm")
        yuk = row.get("yukseklik_cm")
        gen = row.get("en_cm") if kat == "BLOK" else (row.get("kalinlik_cm") or row.get("en_cm"))
        dims = [
            format_tr_number(d, 0 if Decimal(d) == Decimal(d).to_integral_value() else 1)
            for d in (boy, yuk, gen)
            if d is not None and Decimal(d) > 0
        ]
        ebat_ozet = f"{'×'.join(dims)} cm" if dims else ""

        mevcut = Decimal(row.get("mevcut_miktar") or Decimal("0.000")).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )
        hacim = Decimal(row["hacim_m3"]) if row.get("hacim_m3") is not None else Decimal("0.000")
        tonaj_raw = Decimal(row["tonaj"]) if row.get("tonaj") is not None else Decimal("0.000")

        if kat == "BLOK":
            fiyat_brm = (row.get("fiyatlandirma_birimi") or "").upper()
            if fiyat_brm == "TON" or (tonaj_raw > 0 and fiyat_brm != "M3" and hacim <= 0):
                birim = "TON"
                miktar_val = (tonaj_raw if tonaj_raw > 0 else mevcut).quantize(
                    Decimal("0.001"), rounding=ROUND_HALF_UP
                )
            elif fiyat_brm == "M3" or hacim > 0:
                birim = "M3"
                miktar_val = (hacim if hacim > 0 else mevcut).quantize(
                    Decimal("0.001"), rounding=ROUND_HALF_UP
                )
            else:
                birim = "TON"
                miktar_val = mevcut
            net_m2 = Decimal("0.000")
            ton_val = (tonaj_raw if tonaj_raw > 0 else (miktar_val if birim == "TON" else Decimal("0.000"))).quantize(
                Decimal("0.001"), rounding=ROUND_HALF_UP
            )
        else:
            birim = "M2"
            miktar_val = mevcut
            net_m2 = mevcut
            kg_raw = Decimal(row["agirlik_kg"]) if row.get("agirlik_kg") is not None else Decimal("0.00")
            ton_val = (kg_raw / Decimal("1000")).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

        yuzey_part = f" ({yuzey})" if yuzey else ""
        ebat_part = f" · {ebat_ozet}" if ebat_ozet else ""
        aciklama = f"{kat} - {cinsi}{yuzey_part}{ebat_part}"
        birim_lbl = {"M2": "m²", "M3": "m³", "TON": "ton", "ADET": "adet"}.get(birim, birim.lower())
        miktar_str = format_tr_number(miktar_val, 3)

        out.append(
            {
                "id": int(row["id"]),
                "lot_no": row["lot_no"],
                "lot_kodu": lot_kodu,
                "kategori": kat,
                "tas_cinsi_id": str(row["tas_cinsi_id"]) if row.get("tas_cinsi_id") else "",
                "cinsi": cinsi,
                "yuzey_islemi_id": "" if kat == "BLOK" else (str(row["yuzey_islemi_id"]) if row.get("yuzey_islemi_id") else ""),
                "yuzey_islemi": yuzey,
                "depo_id": str(row["depo_id"]) if row.get("depo_id") else "",
                "depo_adi": row.get("depo_adi") or "-",
                "durum": row["durum"] or "Stokta",
                "blok_no": row.get("blok_no") or row.get("ana_lot_kodu") or "",
                "bundle_no": row.get("bundle_no") or "",
                "ebat_ozet": ebat_ozet,
                "aciklama": aciklama[:240],
                "miktar": str(miktar_val),
                "miktar_str": miktar_str,
                "birim": birim,
                "birim_lbl": birim_lbl,
                "net_m2": str(net_m2),
                "tonaj": str(ton_val),
                "suggestion_label": f"{lot_kodu} — {kat} - {cinsi}{yuzey_part} · {miktar_str} {birim_lbl}",
            }
        )
    return out


def build_sellable_stock_facets(
    all_sellable_lots: list[dict[str, Any]],
    *,
    kategori: str = "",
    tas_cinsi_id: str = "",
    yuzey_islemi_id: str = "",
    depo_id: str = "",
    q: str = "",
) -> dict[str, Any]:
    """Mevcut satılabilir stok lotlarından soldan sağa kaskad (daralan) filtre seçeneklerini ve adetlerini üretir.

    Stokta en az 1 lotu bulunmayan kategori, taş cinsi, yüzey işlemi veya depo seçeneklerde hiç yer almaz;
    üst filtre değiştiğinde geçersiz kalan alt seçim otomatik sıfırlanır.
    """
    kat_in = (kategori or "").strip().upper()
    tas_in = str(tas_cinsi_id or "").strip()
    yuzey_in = str(yuzey_islemi_id or "").strip()
    depo_in = str(depo_id or "").strip()
    q_in = (q or "").strip()

    # 1) Kategori seçenekleri (tüm satılabilir lotlardan)
    kat_counts: dict[str, int] = {}
    for lot in all_sellable_lots:
        k = (lot.get("kategori") or "").strip().upper()
        if k:
            kat_counts[k] = kat_counts.get(k, 0) + 1
    kat_order = {"BLOK": 0, "PLAKA": 1, "EBATLI": 2, "SARF MALZEME": 3}
    kategoriler = [
        {"value": k, "label": k, "count": cnt}
        for k, cnt in sorted(kat_counts.items(), key=lambda kv: (kat_order.get(kv[0], 99), kv[0]))
    ]
    eff_kat = kat_in if kat_in in kat_counts else ""

    pool_kat = [
        lot for lot in all_sellable_lots if not eff_kat or (lot.get("kategori") or "").upper() == eff_kat
    ]

    # 2) Taş Cinsi seçenekleri (Kategori filtresinden geçen lotlardan)
    tas_map: dict[str, tuple[str, int]] = {}
    for lot in pool_kat:
        tid = str(lot.get("tas_cinsi_id") or "").strip()
        label = (lot.get("cinsi") or "").strip()
        if not tid and not label:
            continue
        key = tid or f"NAME:{label}"
        prev_lbl, prev_cnt = tas_map.get(key, (label or tid, 0))
        tas_map[key] = (prev_lbl, prev_cnt + 1)
    tas_cinsleri = [
        {"value": key, "label": lbl, "count": cnt}
        for key, (lbl, cnt) in sorted(tas_map.items(), key=lambda kv: kv[1][0].casefold())
    ]
    eff_tas = tas_in if tas_in in tas_map else ""

    pool_tas = [
        lot
        for lot in pool_kat
        if not eff_tas
        or (str(lot.get("tas_cinsi_id") or "").strip() or f"NAME:{(lot.get('cinsi') or '').strip()}")
        == eff_tas
    ]

    # 3) Yüzey İşlemi seçenekleri (Kategori + Taş Cinsi filtresinden geçen lotlardan)
    yuzey_map: dict[str, tuple[str, int]] = {}
    for lot in pool_tas:
        yid = str(lot.get("yuzey_islemi_id") or "").strip()
        label = (lot.get("yuzey_islemi") or "").strip()
        if not label:
            continue
        key = yid or f"NAME:{label}"
        prev_lbl, prev_cnt = yuzey_map.get(key, (label, 0))
        yuzey_map[key] = (prev_lbl, prev_cnt + 1)
    yuzey_islemleri = [
        {"value": key, "label": lbl, "count": cnt}
        for key, (lbl, cnt) in sorted(yuzey_map.items(), key=lambda kv: kv[1][0].casefold())
    ]
    eff_yuzey = yuzey_in if yuzey_in in yuzey_map else ""

    pool_yuzey = [
        lot
        for lot in pool_tas
        if not eff_yuzey
        or (
            str(lot.get("yuzey_islemi_id") or "").strip()
            or f"NAME:{(lot.get('yuzey_islemi') or '').strip()}"
        )
        == eff_yuzey
    ]

    # 4) Depo seçenekleri (Kategori + Taş Cinsi + Yüzey filtresinden geçen lotlardan)
    depo_map: dict[str, tuple[str, int]] = {}
    for lot in pool_yuzey:
        did = str(lot.get("depo_id") or "").strip()
        label = (lot.get("depo_adi") or "").strip()
        if not did and (not label or label == "-"):
            continue
        key = did or f"NAME:{label}"
        prev_lbl, prev_cnt = depo_map.get(key, (label or did, 0))
        depo_map[key] = (prev_lbl, prev_cnt + 1)
    depolar = [
        {"value": key, "label": lbl, "count": cnt}
        for key, (lbl, cnt) in sorted(depo_map.items(), key=lambda kv: kv[1][0].casefold())
    ]
    eff_depo = depo_in if depo_in in depo_map else ""

    pool_depo = [
        lot
        for lot in pool_yuzey
        if not eff_depo
        or (str(lot.get("depo_id") or "").strip() or f"NAME:{(lot.get('depo_adi') or '').strip()}")
        == eff_depo
    ]

    # 5) Blok / Parti / Lot serbest metin süzmesi
    if q_in:
        q_up = tr_upper(q_in)
        q_low = q_in.lower()
        filtered_lots = []
        for lot in pool_depo:
            hay = " ".join(
                str(lot.get(field) or "")
                for field in (
                    "lot_kodu",
                    "display_code",
                    "lot_no",
                    "blok_no",
                    "bundle_no",
                    "cinsi",
                    "yuzey_islemi",
                    "depo_adi",
                )
            )
            if q_up in tr_upper(hay) or q_low in hay.lower():
                filtered_lots.append(lot)
    else:
        filtered_lots = pool_depo

    return {
        "lots": filtered_lots,
        "count": len(filtered_lots),
        "facets": {
            "kategoriler": kategoriler,
            "tas_cinsleri": tas_cinsleri,
            "yuzey_islemleri": yuzey_islemleri,
            "depolar": depolar,
        },
        "applied_filters": {
            "kategori": eff_kat,
            "tas_cinsi_id": eff_tas,
            "yuzey_islemi_id": eff_yuzey,
            "depo_id": eff_depo,
            "q": q_in,
        },
    }


def search_sellable_stock_lots_with_facets(
    session: Session,
    *,
    firma_id: int | None,
    kategori: str = "",
    tas_cinsi_id: str = "",
    yuzey_islemi_id: str = "",
    depo_id: str = "",
    q: str = "",
    cari_id: int | None = None,
    siparis_id: int | None = None,
    include_lot_ids: set[int] | None = None,
    limit: int = 300,
) -> dict[str, Any]:
    """Satılabilir stok havuzundan kaskad filtre seçeneklerini ve eşleşen lotları tek sorguda döndürür."""
    pool = search_sellable_stock_lots_for_invoice(
        session,
        firma_id=firma_id,
        cari_id=cari_id,
        siparis_id=siparis_id,
        include_lot_ids=include_lot_ids,
        limit=2000,
    )
    res = build_sellable_stock_facets(
        pool,
        kategori=kategori,
        tas_cinsi_id=tas_cinsi_id,
        yuzey_islemi_id=yuzey_islemi_id,
        depo_id=depo_id,
        q=q,
    )
    if limit and len(res["lots"]) > limit:
        res["lots"] = res["lots"][:limit]
        res["count"] = len(res["lots"])
    return res


def get_cari_hareket_item_breakdowns(
    session: Session,
    hareket_rows: list[Any],
) -> dict[int, list[dict[str, Any]]]:
    """Cari hareket kayıtlarına bağlı plaka / stok / fatura / kesim kalem kırılımlarını çapraz import olmadan döndürür."""
    if not hareket_rows:
        return {}

    hrk_ids = [int(r.id) for r in hareket_rows if getattr(r, "id", None)]
    if not hrk_ids:
        return {}

    result: dict[int, list[dict[str, Any]]] = {}

    # 1) Stok Maliyet Kalemleri (toplu/tekil alış, nakliye, gümrük, fason, Excel toplu giriş)
    cost_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    if cost_tbl is not None and lot_tbl is not None:
        rows = (
            session.execute(
                select(
                    cost_tbl.c.id.label("cost_id"),
                    cost_tbl.c.cari_hareket_id,
                    cost_tbl.c.stok_lot_id,
                    cost_tbl.c.maliyet_turu,
                    cost_tbl.c.aciklama.label("cost_aciklama"),
                    cost_tbl.c.para_birimi,
                    cost_tbl.c.tutar,
                    cost_tbl.c.net_tutar,
                    cost_tbl.c.kdv_tutari,
                    cost_tbl.c.brut_tutar,
                    lot_tbl.c.lot_no,
                    lot_tbl.c.kategori,
                    lot_tbl.c.cinsi,
                    lot_tbl.c.yuzey_islemi,
                    lot_tbl.c.blok_no,
                    lot_tbl.c.ana_lot_kodu,
                    lot_tbl.c.plaka_sira_no,
                    lot_tbl.c.kasa_no,
                    lot_tbl.c.boy_cm,
                    lot_tbl.c.yukseklik_cm,
                    lot_tbl.c.kalinlik_cm,
                    lot_tbl.c.en_cm,
                    lot_tbl.c.mevcut_miktar,
                    lot_tbl.c.tonaj,
                    lot_tbl.c.hacim_m3,
                    lot_tbl.c.fiyatlandirma_birimi,
                )
                .select_from(
                    cost_tbl.outerjoin(lot_tbl, cost_tbl.c.stok_lot_id == lot_tbl.c.id)
                )
                .where(cost_tbl.c.cari_hareket_id.in_(hrk_ids))
                .order_by(lot_tbl.c.plaka_sira_no.asc(), lot_tbl.c.lot_no.asc(), cost_tbl.c.id.asc())
            )
            .mappings()
            .all()
        )
        for row in rows:
            ch_id = int(row["cari_hareket_id"])
            kat = (row.get("kategori") or "STOK").upper()
            cinsi = (row.get("cinsi") or "-").strip()
            yuzey = "" if kat == "BLOK" else (row.get("yuzey_islemi") or "").strip()
            stok_kodu = resolve_stock_display_code(
                lot_no=row.get("lot_no"),
                kategori=kat,
                blok_no=row.get("blok_no"),
                ana_lot_kodu=row.get("ana_lot_kodu"),
                plaka_sira_no=row.get("plaka_sira_no"),
                kasa_no=row.get("kasa_no"),
            )
            boy = row.get("boy_cm")
            yuk = row.get("yukseklik_cm")
            gen = row.get("en_cm") if kat == "BLOK" else (row.get("kalinlik_cm") or row.get("en_cm"))
            dims = [
                format_tr_number(d, 0 if Decimal(d) == Decimal(d).to_integral_value() else 1)
                for d in (boy, yuk, gen)
                if d is not None and Decimal(d) > 0
            ]
            ebat = f"{'×'.join(dims)} cm" if dims else ""

            mevcut = Decimal(row.get("mevcut_miktar") or Decimal("0.000")).quantize(
                Decimal("0.001"), rounding=ROUND_HALF_UP
            )
            if kat == "BLOK":
                fb = (row.get("fiyatlandirma_birimi") or "").upper()
                ton_v = Decimal(row["tonaj"]) if row.get("tonaj") is not None else Decimal("0.000")
                hac_v = Decimal(row["hacim_m3"]) if row.get("hacim_m3") is not None else Decimal("0.000")
                if fb == "M3" or (hac_v > 0 and ton_v <= 0):
                    miktar = hac_v if hac_v > 0 else mevcut
                    birim = "m³"
                else:
                    miktar = ton_v if ton_v > 0 else mevcut
                    birim = "ton"
            else:
                miktar = mevcut
                birim = "m²"

            brut_raw = row.get("brut_tutar")
            tutar_raw = row.get("tutar")
            satir_tutari = Decimal(
                brut_raw if brut_raw is not None and Decimal(brut_raw) > 0 else (tutar_raw or Decimal("0.00"))
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            birim_tutar = (
                (satir_tutari / miktar).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if miktar > Decimal("0.000")
                else satir_tutari
            )
            yuzey_part = f" ({yuzey})" if yuzey else ""
            ebat_part = f" · {ebat}" if ebat else ""
            mal_cinsi = f"{kat} - {cinsi}{yuzey_part}{ebat_part}"

            result.setdefault(ch_id, []).append(
                {
                    "lot_id": int(row["stok_lot_id"]) if row.get("stok_lot_id") else None,
                    "stok_kodu": stok_kodu,
                    "kategori": kat,
                    "mal_cinsi": mal_cinsi,
                    "miktar": miktar,
                    "birim": birim,
                    "birim_tutar": birim_tutar,
                    "satir_tutari": satir_tutari,
                    "para_birimi": (row.get("para_birimi") or "TRY").upper(),
                }
            )

    # 2) Satış Faturası kalemleri (kaynak_modul == "fatura")
    fatura_ch_map: dict[int, int] = {}
    for r in hareket_rows:
        if (getattr(r, "kaynak_modul", None) or "").lower() == "fatura" and getattr(r, "kaynak_id", None):
            fatura_ch_map[int(r.kaynak_id)] = int(r.id)
    fk_tbl = Base.metadata.tables.get("fatura_kalemleri")
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if fatura_ch_map and fk_tbl is not None:
        pb_by_ftr: dict[int, str] = {}
        if ftr_tbl is not None:
            for fid, pb in session.execute(
                select(ftr_tbl.c.id, ftr_tbl.c.para_birimi).where(
                    ftr_tbl.c.id.in_(list(fatura_ch_map.keys()))
                )
            ).all():
                pb_by_ftr[int(fid)] = (pb or "USD").upper()
        fk_rows = (
            session.execute(
                select(fk_tbl)
                .where(fk_tbl.c.fatura_id.in_(list(fatura_ch_map.keys())))
                .order_by(fk_tbl.c.sira_no.asc(), fk_tbl.c.id.asc())
            )
            .mappings()
            .all()
        )
        for fk in fk_rows:
            fid = int(fk["fatura_id"])
            ch_id = fatura_ch_map[fid]
            brm = (fk.get("birim") or "M2").upper()
            brm_lbl = {"M2": "m²", "M3": "m³", "TON": "ton", "ADET": "adet"}.get(brm, brm.lower())
            result.setdefault(ch_id, []).append(
                {
                    "lot_id": int(fk["stok_lot_id"]) if fk.get("stok_lot_id") else None,
                    "stok_kodu": fk.get("stok_kodu") or "-",
                    "kategori": "FATURA",
                    "mal_cinsi": fk.get("aciklama") or "-",
                    "miktar": Decimal(fk.get("miktar") or Decimal("0.000")).quantize(
                        Decimal("0.001"), rounding=ROUND_HALF_UP
                    ),
                    "birim": brm_lbl,
                    "birim_tutar": Decimal(fk.get("birim_fiyat") or Decimal("0.00")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    ),
                    "satir_tutari": Decimal(fk.get("satir_tutari") or Decimal("0.00")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    ),
                    "para_birimi": pb_by_ftr.get(fid, "USD"),
                }
            )

    # 3) Üretim / Fason Kesim kalemleri (kaynak_modul == "uretim")
    uretim_ch_map: dict[int, Any] = {}
    for r in hareket_rows:
        if (getattr(r, "kaynak_modul", None) or "").lower() == "uretim" and getattr(r, "kaynak_id", None):
            uretim_ch_map[int(r.kaynak_id)] = r
    ue_tbl = Base.metadata.tables.get("uretim_emirleri")
    if uretim_ch_map and ue_tbl is not None and lot_tbl is not None:
        ue_rows = (
            session.execute(
                select(ue_tbl).where(ue_tbl.c.id.in_(list(uretim_ch_map.keys())))
            )
            .mappings()
            .all()
        )
        for ue in ue_rows:
            uid = int(ue["id"])
            hrk_obj = uretim_ch_map[uid]
            ch_id = int(hrk_obj.id)
            emri_no = ue.get("emri_no")
            if not emri_no:
                continue
            slabs = (
                session.execute(
                    select(lot_tbl)
                    .where(
                        lot_tbl.c.alis_fatura_no == emri_no,
                        lot_tbl.c.kategori.ilike("PLAKA"),
                    )
                    .order_by(lot_tbl.c.plaka_sira_no.asc(), lot_tbl.c.id.asc())
                )
                .mappings()
                .all()
            )
            if not slabs:
                continue
            tot_m2 = sum(
                (Decimal(sl.get("mevcut_miktar") or Decimal("0.000")) for sl in slabs),
                Decimal("0.000"),
            )
            tot_alacak = Decimal(getattr(hrk_obj, "alacak", Decimal("0.00")) or Decimal("0.00")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            pb = (getattr(hrk_obj, "para_birimi", "TRY") or "TRY").upper()
            allocated = Decimal("0.00")
            for idx, sl in enumerate(slabs):
                m2 = Decimal(sl.get("mevcut_miktar") or Decimal("0.000")).quantize(
                    Decimal("0.001"), rounding=ROUND_HALF_UP
                )
                if idx == len(slabs) - 1:
                    share = (tot_alacak - allocated).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                elif tot_m2 > Decimal("0.000"):
                    share = ((tot_alacak * m2) / tot_m2).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    allocated = (allocated + share).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                else:
                    share = Decimal("0.00")
                birim_tutar = (
                    (share / m2).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    if m2 > Decimal("0.000")
                    else share
                )
                stok_kodu = resolve_stock_display_code(
                    lot_no=sl.get("lot_no"),
                    kategori="PLAKA",
                    blok_no=sl.get("blok_no"),
                    ana_lot_kodu=sl.get("ana_lot_kodu"),
                    plaka_sira_no=sl.get("plaka_sira_no"),
                    kasa_no=sl.get("kasa_no"),
                )
                yuzey = (sl.get("yuzey_islemi") or "").strip()
                yuzey_part = f" ({yuzey})" if yuzey else ""
                result.setdefault(ch_id, []).append(
                    {
                        "lot_id": int(sl["id"]),
                        "stok_kodu": stok_kodu,
                        "kategori": "PLAKA",
                        "mal_cinsi": f"PLAKA - {sl.get('cinsi') or '-'}{yuzey_part}",
                        "miktar": m2,
                        "birim": "m²",
                        "birim_tutar": birim_tutar,
                        "satir_tutari": share,
                        "para_birimi": pb,
                    }
                )

    return result


def get_sales_invoice_snapshot(
    session: Session,
    fatura_id: int,
    *,
    for_update: bool = False,
) -> dict[str, Any] | None:
    """Tek bir satış faturasının tahsilat ilişkilendirmesi için özetini döndürür."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is None:
        return None
    stmt = select(ftr_tbl).where(ftr_tbl.c.id == fatura_id)
    if for_update:
        stmt = apply_for_update(session, stmt)
    row = session.execute(stmt).mappings().first()
    return dict(row) if row is not None else None


def list_profitability_rows(
    session: Session,
    *,
    firma_id: int | None,
    baslangic: str = "",
    bitis: str = "",
    cari_id: str = "",
    tas_cinsi_id: str = "",
) -> dict[str, Any]:
    """Tamamlanan sevkiyatların (SEVK_EDILDI) gerçek giydirilmiş maliyet bazlı kârlılık analizini üretir."""
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    svk_k_tbl = Base.metadata.tables.get("sevkiyat_kalemleri")
    sip_tbl = Base.metadata.tables.get("siparisler")
    ftr_tbl = Base.metadata.tables.get("faturalar")
    cari_tbl = Base.metadata.tables.get("cariler")
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    if svk_tbl is None or svk_k_tbl is None:
        return {
            "rows": [],
            "toplam_m2": Decimal("0.000"),
            "toplam_satis_usd": Decimal("0.00"),
            "toplam_maliyet_usd": Decimal("0.00"),
            "toplam_kar_usd": Decimal("0.00"),
            "ortalama_marj": Decimal("0.00"),
        }

    conds = [svk_tbl.c.durum == "SEVK_EDILDI"]
    if firma_id is not None:
        conds.append(svk_tbl.c.firma_id == firma_id)
    if baslangic:
        try:
            conds.append(svk_tbl.c.sevkiyat_tarihi >= date.fromisoformat(baslangic))
        except ValueError:
            pass
    if bitis:
        try:
            conds.append(svk_tbl.c.sevkiyat_tarihi <= date.fromisoformat(bitis))
        except ValueError:
            pass
    if cari_id and str(cari_id).strip().isdigit():
        conds.append(svk_tbl.c.cari_id == int(str(cari_id).strip()))

    cols = [
        svk_tbl.c.id,
        svk_tbl.c.sevkiyat_no,
        svk_tbl.c.siparis_id,
        svk_tbl.c.cari_id,
        svk_tbl.c.sevkiyat_tarihi,
        svk_tbl.c.konteyner_no,
        svk_tbl.c.toplam_m2,
        svk_tbl.c.toplam_adet,
    ]
    j = svk_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, svk_tbl.c.cari_id == cari_tbl.c.id)
        cols.extend([cari_tbl.c.unvan.label("cari_unvan"), cari_tbl.c.cari_kodu.label("cari_kodu")])
    if sip_tbl is not None:
        j = j.outerjoin(sip_tbl, svk_tbl.c.siparis_id == sip_tbl.c.id)
        cols.extend(
            [
                sip_tbl.c.siparis_no,
                sip_tbl.c.para_birimi.label("siparis_pb"),
                sip_tbl.c.tcmb_kuru.label("siparis_kur"),
            ]
        )

    shipments = (
        session.execute(
            select(*cols)
            .select_from(j)
            .where(and_(*conds))
            .order_by(desc(svk_tbl.c.sevkiyat_tarihi), desc(svk_tbl.c.id))
        )
        .mappings()
        .all()
    )

    tas_filter_id = int(str(tas_cinsi_id).strip()) if str(tas_cinsi_id).strip().isdigit() else None

    result_rows: list[dict[str, Any]] = []
    tot_m2 = Decimal("0.000")
    tot_satis_usd = Decimal("0.00")
    tot_maliyet_usd = Decimal("0.00")

    for sh in shipments:
        sid = int(sh["id"])
        k_rows = (
            session.execute(select(svk_k_tbl).where(svk_k_tbl.c.sevkiyat_id == sid))
            .mappings()
            .all()
        )
        if not k_rows:
            continue

        lot_ids = [int(k["stok_lot_id"]) for k in k_rows if k.get("stok_lot_id")]
        lot_tas_map: dict[int, tuple[int | None, str]] = {}
        if lot_tbl is not None and lot_ids:
            for lr in (
                session.execute(
                    select(lot_tbl.c.id, lot_tbl.c.tas_cinsi_id, lot_tbl.c.cinsi).where(
                        lot_tbl.c.id.in_(lot_ids)
                    )
                )
                .mappings()
                .all()
            ):
                lot_tas_map[int(lr["id"])] = (lr.get("tas_cinsi_id"), str(lr.get("cinsi") or ""))

        if tas_filter_id is not None:
            if not any(lot_tas_map.get(lid, (None, ""))[0] == tas_filter_id for lid in lot_ids):
                continue

        # Onaylı fatura varsa net satış tutarını (KDV hariç ara_toplam) faturadan al; yoksa sevkiyat kalem toplamı
        fatura_no = None
        pb = str(sh.get("siparis_pb") or "USD").upper()
        net_satis_orig = sum(
            (Decimal(k.get("satir_tutari") or Decimal("0.00")) for k in k_rows),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if ftr_tbl is not None:
            ftr_row = (
                session.execute(
                    select(
                        ftr_tbl.c.fatura_no,
                        ftr_tbl.c.ara_toplam,
                        ftr_tbl.c.para_birimi,
                        ftr_tbl.c.fatura_tarihi,
                    )
                    .where(
                        ftr_tbl.c.sevkiyat_id == sid,
                        ftr_tbl.c.durum == "ONAYLANDI",
                    )
                    .order_by(desc(ftr_tbl.c.id))
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if ftr_row is not None:
                fatura_no = ftr_row["fatura_no"]
                net_satis_orig = Decimal(ftr_row["ara_toplam"] or Decimal("0.00")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                pb = str(ftr_row["para_birimi"] or pb).upper()

        tx_date = sh["sevkiyat_tarihi"] or date.today()
        kur_uyarisi: str | None = None
        if pb == "USD":
            net_satis_usd = net_satis_orig
        else:
            try:
                usd_rate, _ = get_usd_conversion_rate(session, tx_date, pb)
                net_satis_usd = convert_amount_to_usd(net_satis_orig, pb, usd_rate)
            except KurBulunamadiError as exc:
                net_satis_usd = Decimal("0.00")
                kur_uyarisi = str(exc)

        # Sevk edilen tüm plakaların giydirilmiş USD maliyeti (Alış + Nakliye + Gümrük + Fason Net USD)
        maliyet_usd = sum(
            (get_lot_landed_cost_usd(session, lid) for lid in lot_ids),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        brut_kar_usd = (net_satis_usd - maliyet_usd).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if net_satis_usd > Decimal("0.00"):
            marj = ((brut_kar_usd / net_satis_usd) * Decimal("100")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        else:
            marj = Decimal("0.00")

        sevk_m2 = Decimal(sh.get("toplam_m2") or Decimal("0.000")).quantize(
            Decimal("0.001"), rounding=ROUND_HALF_UP
        )
        tas_names = sorted({lot_tas_map[lid][1] for lid in lot_ids if lid in lot_tas_map and lot_tas_map[lid][1]})

        tot_m2 = (tot_m2 + sevk_m2).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        tot_satis_usd = (tot_satis_usd + net_satis_usd).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        tot_maliyet_usd = (tot_maliyet_usd + maliyet_usd).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        result_rows.append(
            {
                "sevkiyat_id": sid,
                "sevkiyat_no": sh["sevkiyat_no"],
                "siparis_id": sh.get("siparis_id"),
                "siparis_no": sh.get("siparis_no") or f"#{sh.get('siparis_id')}",
                "fatura_no": fatura_no,
                "sevkiyat_tarihi": sh["sevkiyat_tarihi"],
                "cari_id": sh["cari_id"],
                "cari_unvan": sh.get("cari_unvan") or "-",
                "cari_kodu": sh.get("cari_kodu") or "",
                "tas_cinsleri": ", ".join(tas_names) or "-",
                "sevk_m2": sevk_m2,
                "sevk_adet": int(sh.get("toplam_adet") or 0),
                "para_birimi": pb,
                "net_satis_orig": net_satis_orig,
                "net_satis_usd": net_satis_usd,
                "maliyet_usd": maliyet_usd,
                "brut_kar_usd": brut_kar_usd,
                "kar_marji_yuzde": marj,
                "kur_uyarisi": kur_uyarisi,
            }
        )

    tot_kar_usd = (tot_satis_usd - tot_maliyet_usd).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ort_marj = (
        ((tot_kar_usd / tot_satis_usd) * Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        if tot_satis_usd > Decimal("0.00")
        else Decimal("0.00")
    )

    return {
        "rows": result_rows,
        "toplam_m2": tot_m2,
        "toplam_satis_usd": tot_satis_usd,
        "toplam_maliyet_usd": tot_maliyet_usd,
        "toplam_kar_usd": tot_kar_usd,
        "ortalama_marj": ort_marj,
    }


def list_sales_invoices_for_kur_farki(
    session: Session,
    *,
    firma_id: int | None,
    cari_id: int,
    para_birimi: str,
) -> list[dict[str, Any]]:
    """Kur farkı hesaplama motoru için onaylı satış faturalarını kronolojik sırayla döndürür."""
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is None:
        return []

    pb = (para_birimi or "USD").strip().upper()
    conds = [
        ftr_tbl.c.cari_id == cari_id,
        ftr_tbl.c.durum == "ONAYLANDI",
        ftr_tbl.c.fatura_tipi != "KUR_FARKI",
        ftr_tbl.c.para_birimi == pb,
    ]
    if firma_id is not None:
        conds.append(ftr_tbl.c.firma_id == firma_id)

    rows = (
        session.execute(
            select(
                ftr_tbl.c.id,
                ftr_tbl.c.fatura_no,
                ftr_tbl.c.fatura_tipi,
                ftr_tbl.c.fatura_tarihi,
                ftr_tbl.c.vade_tarihi,
                ftr_tbl.c.para_birimi,
                ftr_tbl.c.kur,
                ftr_tbl.c.genel_toplam,
                ftr_tbl.c.cari_hareket_id,
                ftr_tbl.c.kur_farkina_tabi,
                ftr_tbl.c.kur_farki_islendi,
            )
            .where(*conds)
            .order_by(ftr_tbl.c.fatura_tarihi.asc(), ftr_tbl.c.id.asc())
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def mark_sales_invoices_kur_farki_islendi(
    session: Session,
    fatura_ids: set[int] | list[int],
) -> None:
    """Kur farkı işlenen satış faturalarını tekrar hesaplanmaması için işaretler."""
    clean_ids = sorted({int(i) for i in fatura_ids if i})
    ftr_tbl = Base.metadata.tables.get("faturalar")
    if ftr_tbl is None or not clean_ids:
        return
    session.execute(
        update(ftr_tbl)
        .where(ftr_tbl.c.id.in_(clean_ids))
        .values(kur_farki_islendi=True)
    )
    session.flush()


def create_kur_farki_sales_invoice_core(
    session: Session,
    *,
    firma_id: int,
    cari_id: int,
    fatura_tarihi: date,
    ara_toplam_try: Decimal,
    kdv_orani: Decimal,
    kdv_tutari_try: Decimal,
    genel_toplam_try: Decimal,
    aciklama: str,
    line_items: list[dict[str, Any]],
    approve_immediately: bool = True,
    user_id: int | None = None,
) -> tuple[int, str, int | None]:
    """Çapraz modül importu olmadan faturalar tablosunda KUR_FARKI satış faturası (+ cari borç) açar."""
    assert_kdv_donemi_acik(session, firma_id, fatura_tarihi)

    ftr_tbl = Base.metadata.tables.get("faturalar")
    fk_tbl = Base.metadata.tables.get("fatura_kalemleri")
    if ftr_tbl is None or fk_tbl is None:
        raise ValueError("Fatura tabloları yüklenemedi.")

    firma = session.get(Firmalar, firma_id)
    kisa = firma.resolved_kisa_kod if firma is not None else "MRM"
    prefix = f"{kisa}-KRF-{fatura_tarihi.strftime('%y%m%d')}"
    existing = list(
        session.scalars(
            select(ftr_tbl.c.fatura_no).where(
                ftr_tbl.c.firma_id == firma_id,
                ftr_tbl.c.fatura_no.like(f"{prefix}%"),
            )
        ).all()
    )
    max_seq = 0
    for code in existing:
        tail = str(code or "")[len(prefix) :]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    fatura_no = f"{prefix}{max_seq + 1:02d}"

    now = datetime.now()
    ara_q = ara_toplam_try.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    kdv_o_q = kdv_orani.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    kdv_t_q = kdv_tutari_try.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    gen_q = genel_toplam_try.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    durum = "ONAYLANDI" if approve_immediately else "TASLAK"
    res = session.execute(
        insert(ftr_tbl).values(
            firma_id=firma_id,
            fatura_no=fatura_no,
            fatura_tipi="KUR_FARKI",
            cari_id=cari_id,
            siparis_id=None,
            sevkiyat_id=None,
            banka_hesap_id=None,
            fatura_tarihi=fatura_tarihi,
            vade_tarihi=fatura_tarihi,
            para_birimi="TRY",
            kur=Decimal("1.0000"),
            ara_toplam=ara_q,
            kdv_orani=kdv_o_q,
            kdv_tutari=kdv_t_q,
            genel_toplam=gen_q,
            durum=durum,
            cari_hareket_id=None,
            kur_farkina_tabi=False,
            kur_farki_islendi=True,
            aciklama=aciklama[:500] if aciklama else None,
            olusturan_id=user_id,
            created_at=now,
            updated_at=now,
        )
    )
    fatura_id = int(res.inserted_primary_key[0])

    for idx, ln in enumerate(line_items, start=1):
        amt = Decimal(ln.get("tutar") or Decimal("0.00")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        session.execute(
            insert(fk_tbl).values(
                fatura_id=fatura_id,
                sira_no=idx,
                stok_lot_id=None,
                stok_kodu=str(ln.get("kod") or "KUR-FARKI")[:60],
                aciklama=str(ln.get("aciklama") or "KUR FARKI FATURASI")[:240],
                miktar=Decimal("1.000"),
                birim="ADET",
                birim_fiyat=amt.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP),
                satir_tutari=amt,
            )
        )

    cari_hareket_id: int | None = None
    if approve_immediately:
        ch = create_cari_hareket(
            session,
            firma_id=firma_id,
            cari_id=cari_id,
            tarih=fatura_tarihi,
            hareket_tipi="KUR_FARKI_BORC",
            islem_alt_tipi="KUR_FARKI_BORC",
            yon="BORC",
            belge_no=fatura_no,
            aciklama=f"{fatura_no} - KUR FARKI FATURASI" + (f" ({aciklama[:180]})" if aciklama else ""),
            para_birimi="TRY",
            borc=gen_q,
            alacak=Decimal("0.00"),
            kur_degeri=Decimal("1.0000"),
            vade_tarihi=fatura_tarihi,
            kaynak_modul="fatura",
            kaynak_id=fatura_id,
            kur_farkina_tabi=False,
            kur_farki_islendi=True,
            olusturan_id=user_id,
        )
        cari_hareket_id = ch.id
        session.execute(
            update(ftr_tbl)
            .where(ftr_tbl.c.id == fatura_id)
            .values(cari_hareket_id=cari_hareket_id)
        )

    session.flush()
    return fatura_id, fatura_no, cari_hareket_id


def find_ortaklik_link_for_source(
    session: Session,
    kaynak_tipleri: tuple[str, ...] | list[str],
    kaynak_id: int,
) -> str | None:
    """Belirtilen ERP kaydı (Lot/Sipariş/Proforma/Sevkiyat) bir İş Ortaklığına bağlıysa ortaklık adını döndürür."""
    ois_tbl = Base.metadata.tables.get("ortaklik_is")
    ort_tbl = Base.metadata.tables.get("ortaklik")
    if ois_tbl is None:
        return None
    row = session.execute(
        select(ois_tbl.c.ortaklik_id).where(
            ois_tbl.c.kaynak_tip.in_(tuple(kaynak_tipleri)),
            ois_tbl.c.kaynak_id == kaynak_id,
        ).limit(1)
    ).first()
    if row is None:
        return None
    oid = int(row[0])
    if ort_tbl is not None:
        name = session.scalar(select(ort_tbl.c.ad).where(ort_tbl.c.id == oid))
        if name:
            return str(name)
    return f"Ortaklık #{oid}"


# ============================================================================
# PAKET 5: SATIŞTAN İADE (IADE_GIRIS) STOK KÖPRÜSÜ & BELGE SEÇİCİ SORGULARI
# ============================================================================


def list_company_sales_invoices_brief(
    session: Session,
    firma_id: int | None,
) -> list[dict[str, Any]]:
    """Reklamasyon / İade / Konsinye formları için onaylı satış faturalarını özet döndürür."""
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
        ftr_tbl.c.siparis_id,
        ftr_tbl.c.sevkiyat_id,
        ftr_tbl.c.fatura_tarihi,
        ftr_tbl.c.para_birimi,
        ftr_tbl.c.genel_toplam,
        ftr_tbl.c.durum,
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
    if not rows:
        return []
    from core.accounting import get_invoices_paid_map

    paid_map = get_invoices_paid_map(session, [int(r["id"]) for r in rows])
    result: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        fid = int(item["id"])
        toplam = Decimal(item.get("genel_toplam") or Decimal("0.00")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        odenen = paid_map.get(fid, Decimal("0.00"))
        kalan = max(Decimal("0.00"), (toplam - odenen).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        item["odenen_tutar"] = odenen
        item["kalan_tutar"] = kalan
        item["odeme_durumu"] = "ODENMEDI" if kalan > Decimal("0.00") else "ODENDI"
        result.append(item)
    return result


def list_company_proformas_brief(
    session: Session,
    firma_id: int | None,
) -> list[dict[str, Any]]:
    """Reklamasyon formları için proforma/sipariş özet listesi döndürür."""
    sip_tbl = Base.metadata.tables.get("siparisler")
    cari_tbl = Base.metadata.tables.get("cariler")
    if sip_tbl is None:
        return []
    conds = [sip_tbl.c.durum != "İPTAL"]
    if firma_id is not None:
        conds.append(sip_tbl.c.firma_id == firma_id)
    cols = [
        sip_tbl.c.id,
        sip_tbl.c.siparis_no,
        sip_tbl.c.belge_tipi,
        sip_tbl.c.cari_id,
        sip_tbl.c.siparis_tarihi,
        sip_tbl.c.para_birimi,
        sip_tbl.c.genel_toplam,
        sip_tbl.c.durum,
    ]
    j = sip_tbl
    if cari_tbl is not None:
        j = j.outerjoin(cari_tbl, sip_tbl.c.cari_id == cari_tbl.c.id)
        cols.append(cari_tbl.c.unvan.label("cari_unvan"))
    rows = (
        session.execute(
            select(*cols)
            .select_from(j)
            .where(*conds)
            .order_by(desc(sip_tbl.c.siparis_tarihi), desc(sip_tbl.c.id))
            .limit(300)
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


def list_company_shipments_brief(
    session: Session,
    firma_id: int | None,
) -> list[dict[str, Any]]:
    """İade / Konsinye formları için sevkiyat özet listesi döndürür."""
    svk_tbl = Base.metadata.tables.get("sevkiyatlar")
    cari_tbl = Base.metadata.tables.get("cariler")
    if svk_tbl is None:
        return []
    conds = [svk_tbl.c.durum != "IPTAL"]
    if firma_id is not None:
        conds.append(svk_tbl.c.firma_id == firma_id)
    cols = [
        svk_tbl.c.id,
        svk_tbl.c.sevkiyat_no,
        svk_tbl.c.cari_id,
        svk_tbl.c.sevkiyat_tarihi,
        svk_tbl.c.konteyner_no,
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


def list_company_lots_for_return(
    session: Session,
    firma_id: int | None,
) -> list[dict[str, Any]]:
    """Satıştan iade formunda seçilebilecek firma stok lotlarını döndürür."""
    lot_tbl, depo_tbl, _ = _get_stok_tables()
    if lot_tbl is None:
        return []
    conds = []
    if firma_id is not None:
        conds.append(lot_tbl.c.firma_id == firma_id)
    cols = [
        lot_tbl.c.id,
        lot_tbl.c.lot_no,
        lot_tbl.c.kategori,
        lot_tbl.c.cinsi,
        lot_tbl.c.blok_no,
        lot_tbl.c.ana_lot_kodu,
        lot_tbl.c.plaka_sira_no,
        lot_tbl.c.kasa_no,
        lot_tbl.c.depo_id,
        lot_tbl.c.mevcut_miktar,
        lot_tbl.c.adet,
        lot_tbl.c.durum,
    ]
    j = lot_tbl
    if depo_tbl is not None:
        j = j.outerjoin(depo_tbl, lot_tbl.c.depo_id == depo_tbl.c.id)
        cols.append(depo_tbl.c.depo_adi)
    rows = (
        session.execute(
            select(*cols)
            .select_from(j)
            .where(*conds)
            .order_by(desc(lot_tbl.c.id))
            .limit(400)
        )
        .mappings()
        .all()
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["display_code"] = resolve_stock_display_code(
            lot_no=item.get("lot_no"),
            kategori=item.get("kategori"),
            blok_no=item.get("blok_no"),
            ana_lot_kodu=item.get("ana_lot_kodu"),
            plaka_sira_no=item.get("plaka_sira_no"),
            kasa_no=item.get("kasa_no"),
        )
        out.append(item)
    return out


def get_source_document_qty_for_return(
    session: Session,
    *,
    firma_id: int,
    kaynak_fatura_id: int | None = None,
    kaynak_sevkiyat_id: int | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    """Kaynak fatura / sevkiyat kalemlerinin toplam miktarını (firma izolasyonlu) döndürür."""
    fatura_qty: Decimal | None = None
    sevkiyat_qty: Decimal | None = None

    if kaynak_fatura_id is not None:
        ftr_tbl = Base.metadata.tables.get("faturalar")
        ftr_k_tbl = Base.metadata.tables.get("fatura_kalemleri")
        if ftr_tbl is not None and ftr_k_tbl is not None:
            owner_id = session.scalar(
                select(ftr_tbl.c.id).where(
                    ftr_tbl.c.id == int(kaynak_fatura_id),
                    ftr_tbl.c.firma_id == firma_id,
                )
            )
            if owner_id is not None:
                rows = session.scalars(
                    select(ftr_k_tbl.c.miktar).where(
                        ftr_k_tbl.c.fatura_id == int(kaynak_fatura_id)
                    )
                ).all()
                if rows:
                    fatura_qty = sum(
                        (Decimal(m or Decimal("0.000")) for m in rows),
                        Decimal("0.000"),
                    ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    if kaynak_sevkiyat_id is not None:
        svk_tbl = Base.metadata.tables.get("sevkiyatlar")
        svk_k_tbl = Base.metadata.tables.get("sevkiyat_kalemleri")
        if svk_tbl is not None and svk_k_tbl is not None:
            owner_id = session.scalar(
                select(svk_tbl.c.id).where(
                    svk_tbl.c.id == int(kaynak_sevkiyat_id),
                    svk_tbl.c.firma_id == firma_id,
                )
            )
            if owner_id is not None:
                rows = session.scalars(
                    select(svk_k_tbl.c.miktar_m2).where(
                        svk_k_tbl.c.sevkiyat_id == int(kaynak_sevkiyat_id)
                    )
                ).all()
                if rows:
                    sevkiyat_qty = sum(
                        (Decimal(m or Decimal("0.000")) for m in rows),
                        Decimal("0.000"),
                    ).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    return fatura_qty, sevkiyat_qty


def _resolve_return_source_unit_cost(
    session: Session,
    *,
    firma_id: int,
    lot_tbl: Any,
    kaynak_fatura_id: int | None = None,
    kaynak_sevkiyat_id: int | None = None,
    kaynak_birim_maliyet: Decimal | None = None,
) -> Decimal:
    """Yeni iade lotu için kaynak lot birim maliyetini çözer; bulunamazsa 0,00 fallback döndürür."""
    if kaynak_birim_maliyet is not None and Decimal(kaynak_birim_maliyet) > Decimal("0.00"):
        return Decimal(kaynak_birim_maliyet).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    candidate_lot_ids: list[int] = []
    if kaynak_fatura_id is not None:
        ftr_k_tbl = Base.metadata.tables.get("fatura_kalemleri")
        if ftr_k_tbl is not None:
            candidate_lot_ids.extend(
                int(lid)
                for lid in session.scalars(
                    select(ftr_k_tbl.c.stok_lot_id).where(
                        ftr_k_tbl.c.fatura_id == int(kaynak_fatura_id),
                        ftr_k_tbl.c.stok_lot_id.is_not(None),
                    )
                ).all()
                if lid
            )
    if kaynak_sevkiyat_id is not None:
        svk_k_tbl = Base.metadata.tables.get("sevkiyat_kalemleri")
        if svk_k_tbl is not None:
            candidate_lot_ids.extend(
                int(lid)
                for lid in session.scalars(
                    select(svk_k_tbl.c.stok_lot_id).where(
                        svk_k_tbl.c.sevkiyat_id == int(kaynak_sevkiyat_id),
                        svk_k_tbl.c.stok_lot_id.is_not(None),
                    )
                ).all()
                if lid
            )

    if candidate_lot_ids:
        cost_vals = session.scalars(
            select(lot_tbl.c.birim_maliyet).where(
                lot_tbl.c.id.in_(set(candidate_lot_ids)),
                lot_tbl.c.firma_id == firma_id,
                lot_tbl.c.birim_maliyet > Decimal("0.00"),
            )
        ).all()
        if cost_vals:
            return Decimal(cost_vals[0]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return Decimal("0.00")


def record_sales_return_stock_entry(
    session: Session,
    *,
    firma_id: int,
    depo_id: int,
    tarih: date,
    belge_no: str,
    miktar: Decimal,
    birim: str,
    birim_fiyat: Decimal,
    para_birimi: str,
    aciklama: str,
    stok_lot_id: int | None = None,
    lot_no: str | None = None,
    adet: int = 0,
    urun_aciklama: str | None = None,
    kaynak_fatura_id: int | None = None,
    kaynak_sevkiyat_id: int | None = None,
    kaynak_birim_maliyet: Decimal | None = None,
) -> tuple[int, str, int]:
    """Satıştan iade onayında seçilen depo/lota `IADE_GIRIS` stok hareketi ve miktar artışı yazar.

    Atomik transaction içinde çalışır (commit yapmaz).
    Returns: (lot_id, resolved_lot_no, stok_hareket_id)
    """
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    hrk_tbl = Base.metadata.tables.get("stok_hareketleri")
    if lot_tbl is None or hrk_tbl is None:
        raise ValueError("Stok tabloları başlatılmamış.")

    miktar_q = Decimal(miktar).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    fiyat_q = Decimal(birim_fiyat).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    adet_i = max(int(adet or 0), 0)

    resolved_lot_id: int
    resolved_lot_no: str
    resolved_urun_id: int

    if stok_lot_id is not None:
        lot_row = (
            session.execute(
                apply_for_update(session, select(lot_tbl).where(lot_tbl.c.id == int(stok_lot_id)))
            )
            .mappings()
            .first()
        )
        if lot_row is None:
            raise ValueError(f"Seçilen stok lotu (ID: {stok_lot_id}) bulunamadı.")
        if lot_row.get("firma_id") is not None and int(lot_row["firma_id"]) != firma_id:
            raise ValueError("Seçilen stok lotu aktif firmaya ait değil.")

        prev_qty = Decimal(lot_row.get("mevcut_miktar") or Decimal("0.000"))
        prev_adet = int(lot_row.get("adet") or 0)
        new_qty = (prev_qty + miktar_q).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        new_adet = prev_adet + adet_i

        session.execute(
            update(lot_tbl)
            .where(lot_tbl.c.id == int(stok_lot_id))
            .values(
                mevcut_miktar=new_qty,
                adet=new_adet,
                depo_id=int(depo_id),
                durum="Stokta",
            )
        )
        resolved_lot_id = int(stok_lot_id)
        resolved_lot_no = str(lot_row.get("lot_no") or "")
        resolved_urun_id = int(lot_row["urun_id"])
    else:
        urun = _resolve_or_create_plaka_urun(
            session,
            cinsi=(urun_aciklama or "İADE DOĞAL TAŞ")[:120],
            yuzey_islemi=None,
            firma_id=firma_id,
        )
        resolved_urun_id = urun.id
        clean_lot_no = (lot_no or "").strip().upper()[:40]
        if not clean_lot_no:
            clean_lot_no = f"IADE-{tarih.strftime('%y%m%d')}-{belge_no[-4:]}"
        # Benzersiz lot_no kontrolü
        suffix = 0
        candidate = clean_lot_no
        while session.scalar(select(lot_tbl.c.id).where(lot_tbl.c.lot_no == candidate)) is not None:
            suffix += 1
            candidate = f"{clean_lot_no[:34]}-{suffix:02d}"
        resolved_lot_no = candidate

        iade_birim_maliyet = _resolve_return_source_unit_cost(
            session,
            firma_id=firma_id,
            lot_tbl=lot_tbl,
            kaynak_fatura_id=kaynak_fatura_id,
            kaynak_sevkiyat_id=kaynak_sevkiyat_id,
            kaynak_birim_maliyet=kaynak_birim_maliyet,
        )

        res_lot = session.execute(
            insert(lot_tbl)
            .values(
                firma_id=firma_id,
                lot_no=resolved_lot_no,
                urun_id=resolved_urun_id,
                depo_id=int(depo_id),
                kategori="PLAKA" if (birim or "M2").upper() == "M2" else "EBATLI",
                cinsi=(urun_aciklama or urun.urun_adi)[:120],
                mevcut_miktar=miktar_q,
                adet=adet_i,
                birim_maliyet=iade_birim_maliyet,
                para_birimi=(para_birimi or "USD").upper(),
                durum="Stokta",
                notlar=f"Satıştan İade Girişi ({belge_no})",
            )
            .returning(lot_tbl.c.id)
        )
        resolved_lot_id = int(res_lot.scalar_one())

    res_hrk = session.execute(
        insert(hrk_tbl)
        .values(
            firma_id=firma_id,
            tarih=tarih,
            belge_no=belge_no[:60],
            hareket_tipi="IADE_GIRIS",
            lot_id=resolved_lot_id,
            urun_id=resolved_urun_id,
            kaynak_depo_id=None,
            hedef_depo_id=int(depo_id),
            miktar=miktar_q,
            birim_fiyat=fiyat_q,
            aciklama=aciklama[:300],
        )
        .returning(hrk_tbl.c.id)
    )
    stok_hareket_id = int(res_hrk.scalar_one())
    session.flush()
    return resolved_lot_id, resolved_lot_no, stok_hareket_id


def reverse_sales_return_stock_entry(
    session: Session,
    *,
    firma_id: int,
    stok_lot_id: int | None,
    depo_id: int,
    tarih: date,
    belge_no: str,
    miktar: Decimal,
    birim_fiyat: Decimal,
    aciklama: str,
    adet: int = 0,
) -> int | None:
    """Satıştan iade iptal edildiğinde önceki `IADE_GIRIS` miktar artışını atomik geri alır."""
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    hrk_tbl = Base.metadata.tables.get("stok_hareketleri")
    if lot_tbl is None or hrk_tbl is None or stok_lot_id is None:
        return None

    lot_row = (
        session.execute(
            apply_for_update(session, select(lot_tbl).where(lot_tbl.c.id == int(stok_lot_id)))
        )
        .mappings()
        .first()
    )
    if lot_row is None:
        return None
    if lot_row.get("firma_id") is not None and int(lot_row["firma_id"]) != int(firma_id):
        raise ValueError("İade iptal edilemez: Stok lotu aktif firmaya ait değil.")

    miktar_q = Decimal(miktar).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    fiyat_q = Decimal(birim_fiyat).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    adet_i = max(int(adet or 0), 0)

    prev_qty = Decimal(lot_row.get("mevcut_miktar") or Decimal("0.000"))
    if prev_qty < miktar_q:
        raise ValueError(
            f"İade iptal edilemez: Lot ({lot_row.get('lot_no')}) mevcut miktarı ({prev_qty}) "
            f"iade miktarından ({miktar_q}) az."
        )

    new_qty = max(Decimal("0.000"), (prev_qty - miktar_q).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))
    new_adet = max(0, int(lot_row.get("adet") or 0) - adet_i)
    new_status = "Sevk Edildi" if new_qty <= Decimal("0.000") else str(lot_row.get("durum") or "Stokta")

    session.execute(
        update(lot_tbl)
        .where(lot_tbl.c.id == int(stok_lot_id))
        .values(
            mevcut_miktar=new_qty,
            adet=new_adet,
            durum=new_status,
        )
    )

    res_hrk = session.execute(
        insert(hrk_tbl)
        .values(
            firma_id=firma_id,
            tarih=tarih,
            belge_no=belge_no[:60],
            hareket_tipi="IADE_IPTAL_CIKIS",
            lot_id=int(stok_lot_id),
            urun_id=int(lot_row["urun_id"]),
            kaynak_depo_id=int(depo_id),
            hedef_depo_id=None,
            miktar=-miktar_q,
            birim_fiyat=fiyat_q,
            aciklama=aciklama[:300],
        )
        .returning(hrk_tbl.c.id)
    )
    iptal_hrk_id = int(res_hrk.scalar_one())
    session.flush()
    return iptal_hrk_id
