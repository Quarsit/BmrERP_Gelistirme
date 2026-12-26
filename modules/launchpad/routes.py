"""Fiori Launchpad (6 Ana Hub), Hub Detay Sayfaları (/hub/<hub_kodu>) ve Global Arama rotaları."""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from flask import Blueprint, abort, redirect, render_template, request, send_file, url_for
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from core.attachments import (
    IMAGE_EXTENSIONS,
    delete_attachment,
    get_attachment,
    list_attachments_by_sources,
    read_attachment_bytes,
    save_attachment,
    stage_delete_attachments_for_source,
    unlink_attachment_files,
)
from core.audit import count_audit_today
from core.auth import (
    can_access_card,
    can_access_hub,
    can_read,
    can_write,
    get_active_firma_id,
    get_current_user,
    require_permission,
)
from core.backup import list_backups
from core.cashflow import count_upcoming_cashflow_items
from core.database import Base, get_db, safe_commit
from core.kdv import list_ihrac_kayitli_uyarilar
from core.models import (
    NUMUNE_DURUM_KODLARI,
    NUMUNE_DURUMLARI,
    TEMAS_KANAL_KODLARI,
    TEMAS_KANALLARI,
    CariHareketleri,
    Cariler,
    CariTemaslar,
    CekSenetler,
    Depolar,
    DovizKurlari,
    Firmalar,
    KasaBanka,
    KasaBankaHareketleri,
    KdvOranlari,
    Kullanicilar,
    NumuneGonderimleri,
    NumuneKalemleri,
    OdemeSekilleri,
    TasCinsleri,
    TeslimSekilleri,
    TevkifatOranlari,
    Urunler,
    YuzeyIslemleri,
)
from core.navigation import (
    CARD_CATALOG,
    HUB_SPECS,
    HubCardSpec,
    HubSpec,
    get_hub_spec,
)
from core.registry import module_registry
from core.utils import flash_error, flash_success, format_tr_number

launchpad_bp = Blueprint("launchpad", __name__)

_OPEN_ORDER_STATUSES: tuple[str, ...] = (
    "TASLAK",
    "ONAYLANDI",
    "ÜRETİMDE",
    "SEVKİYATA HAZIR",
)


def _table_count(
    db: Session,
    table_name: str,
    *,
    firma_id: int | None = None,
    extra_conds: list[Any] | None = None,
) -> int:
    tbl = Base.metadata.tables.get(table_name)
    if tbl is None:
        return 0
    try:
        conds: list[Any] = list(extra_conds or [])
        if firma_id is not None and "firma_id" in tbl.c:
            conds.append(tbl.c.firma_id == firma_id)
        stmt = select(func.count(tbl.c.id))
        if conds:
            stmt = stmt.where(*conds)
        return int(db.scalar(stmt) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _resolve_card_metrics(db: Session, card: HubCardSpec, firma_id: int | None) -> tuple[int | str, str]:
    """Her alt kart için canlı kayıt sayacı ve alt bilgi metni üretir (modül izolasyonlu)."""
    key = card.key
    try:
        if key == "cari-kartlari":
            c_stmt = select(func.count(Cariler.id))
            if firma_id is not None:
                c_stmt = c_stmt.where(Cariler.firma_id == firma_id)
            cnt = int(db.scalar(c_stmt) or 0)
            return cnt, card.footer
        if key == "musteri-kartlari":
            m_stmt = select(func.count(Cariler.id)).where(Cariler.cari_tipi.ilike("%MÜŞTERİ%"))
            if firma_id is not None:
                m_stmt = m_stmt.where(Cariler.firma_id == firma_id)
            cnt = int(db.scalar(m_stmt) or 0)
            return cnt, card.footer
        if key == "cari-hareketler":
            stmt = select(func.count(CariHareketleri.id)).where(CariHareketleri.aktif.is_(True))
            if firma_id is not None:
                stmt = stmt.where(CariHareketleri.firma_id == firma_id)
            return int(db.scalar(stmt) or 0), card.footer
        if key == "crm-formu":
            stmt = select(func.count(CariTemaslar.id))
            if firma_id is not None:
                stmt = stmt.where(CariTemaslar.firma_id == firma_id)
            return int(db.scalar(stmt) or 0), card.footer
        if key == "doviz-kurlari":
            return int(db.scalar(select(func.count(DovizKurlari.id))) or 0), card.footer
        if key == "kasa-banka":
            stmt = select(func.count(KasaBanka.id)).where(KasaBanka.aktif.is_(True))
            if firma_id is not None:
                stmt = stmt.where(KasaBanka.firma_id == firma_id)
            return int(db.scalar(stmt) or 0), card.footer
        if key == "tahsilat-odeme":
            stmt = select(func.count(KasaBankaHareketleri.id)).where(
                KasaBankaHareketleri.aktif.is_(True)
            )
            if firma_id is not None:
                stmt = stmt.where(KasaBankaHareketleri.firma_id == firma_id)
            return int(db.scalar(stmt) or 0), card.footer
        if key == "nakit-akisi":
            return count_upcoming_cashflow_items(db, firma_id=firma_id, days=30), card.footer
        if key == "cek-senetler":
            stmt = select(func.count(CekSenetler.id)).where(
                CekSenetler.durum.in_(("PORTFOYDE", "TAHSILDE_BANKADA"))
            )
            if firma_id is not None:
                stmt = stmt.where(CekSenetler.firma_id == firma_id)
            return int(db.scalar(stmt) or 0), card.footer
        if key == "iade-reklamasyon-konsinye":
            rek_tbl = Base.metadata.tables.get("reklamasyonlar")
            kns_tbl = Base.metadata.tables.get("konsinye_kayitlari")
            cnt_rek = (
                _table_count(
                    db,
                    "reklamasyonlar",
                    firma_id=firma_id,
                    extra_conds=[
                        rek_tbl.c.durum.in_(("ONAY_BEKLIYOR", "ONAYLANDI", "ACIK", "KISMI_KULLANILDI"))
                    ],
                )
                if rek_tbl is not None
                else 0
            )
            cnt_kns = (
                _table_count(
                    db,
                    "konsinye_kayitlari",
                    firma_id=firma_id,
                    extra_conds=[kns_tbl.c.durum.in_(("ACIK", "KISMI_SATILDI"))],
                )
                if kns_tbl is not None
                else 0
            )
            return cnt_rek + cnt_kns, card.footer
        if key == "satis-faturalari":
            tbl = Base.metadata.tables.get("faturalar")
            conds = [tbl.c.durum == "ONAYLANDI"] if tbl is not None else []
            return _table_count(db, "faturalar", firma_id=firma_id, extra_conds=conds), card.footer
        if key == "gelen-faturalar":
            tbl = Base.metadata.tables.get("gelen_faturalar")
            conds = (
                [tbl.c.durum.in_(("ONAYLANDI", "ODENDI"))] if tbl is not None else []
            )
            return _table_count(db, "gelen_faturalar", firma_id=firma_id, extra_conds=conds), card.footer
        if key == "stok-maliyetleri":
            return _table_count(db, "stok_maliyet_kalemleri", firma_id=firma_id), card.footer
        if key == "stok-lot-yonetimi":
            tbl = Base.metadata.tables.get("stok_lotlari")
            conds = (
                [
                    tbl.c.mevcut_miktar > Decimal("0.000"),
                    tbl.c.durum.notin_(("Sevk Edildi", "Tükendi (Kesildi)")),
                ]
                if tbl is not None
                else []
            )
            return _table_count(db, "stok_lotlari", firma_id=firma_id, extra_conds=conds), card.footer
        if key == "stok-hareketleri":
            return _table_count(db, "stok_hareketleri", firma_id=firma_id), card.footer
        if key == "uretim-fason-imalat":
            tbl = Base.metadata.tables.get("uretim_emirleri")
            conds = [tbl.c.durum == "KESİMDE"] if tbl is not None else []
            return _table_count(db, "uretim_emirleri", firma_id=firma_id, extra_conds=conds), card.footer
        if key == "siparis-proforma":
            tbl = Base.metadata.tables.get("siparisler")
            conds = [tbl.c.durum.in_(_OPEN_ORDER_STATUSES)] if tbl is not None else []
            return _table_count(db, "siparisler", firma_id=firma_id, extra_conds=conds), card.footer
        if key in ("depo-sahalar", "tanim-depolar"):
            stmt = select(func.count(Depolar.id)).where(Depolar.aktif.is_(True))
            if firma_id is not None:
                stmt = stmt.where(Depolar.firma_id == firma_id)
            return int(db.scalar(stmt) or 0), card.footer
        if key == "sevkiyat-konteyner":
            tbl = Base.metadata.tables.get("sevkiyatlar")
            conds = [tbl.c.durum == "SEVK_EDILDI"] if tbl is not None else []
            return _table_count(db, "sevkiyatlar", firma_id=firma_id, extra_conds=conds), card.footer
        if key == "ihracat-operasyon":
            tbl = Base.metadata.tables.get("sevkiyatlar")
            if tbl is None:
                return 0, card.footer
            open_cnt = _table_count(
                db,
                "sevkiyatlar",
                firma_id=firma_id,
                extra_conds=[tbl.c.durum != "İPTAL"],
            )
            risk_cutoff = date.today() + timedelta(days=5)
            risk_cnt = _table_count(
                db,
                "sevkiyatlar",
                firma_id=firma_id,
                extra_conds=[
                    tbl.c.durum != "İPTAL",
                    tbl.c.free_time_bitis.is_not(None),
                    tbl.c.free_time_bitis <= risk_cutoff,
                ],
            )
            footer = f"Free Time Riski: {risk_cnt}" if risk_cnt else card.footer
            return open_cnt, footer
        if key == "karlilik-analizi":
            tbl = Base.metadata.tables.get("sevkiyatlar")
            conds = [tbl.c.durum == "SEVK EDİLDİ"] if tbl is not None else []
            return _table_count(db, "sevkiyatlar", firma_id=firma_id, extra_conds=conds), card.footer
        if key == "ortakliklar":
            tbl = Base.metadata.tables.get("ortaklik")
            conds = [tbl.c.durum == "Acik"] if tbl is not None else []
            return _table_count(db, "ortaklik", firma_id=firma_id, extra_conds=conds), card.footer
        if key == "tanim-kdv":
            return int(
                db.scalar(select(func.count(KdvOranlari.id)).where(KdvOranlari.aktif.is_(True))) or 0
            ), card.footer
        if key == "tanim-tevkifat":
            return int(
                db.scalar(
                    select(func.count(TevkifatOranlari.id)).where(TevkifatOranlari.aktif.is_(True))
                )
                or 0
            ), card.footer
        if key == "tanim-odeme-sekilleri":
            return int(
                db.scalar(
                    select(func.count(OdemeSekilleri.id)).where(OdemeSekilleri.aktif.is_(True))
                )
                or 0
            ), card.footer
        if key == "tanim-sirket-kisaltmalari":
            return int(
                db.scalar(select(func.count(Firmalar.id)).where(Firmalar.aktif.is_(True))) or 0
            ), card.footer
        if key == "tanim-tas-cinsleri":
            return int(
                db.scalar(select(func.count(TasCinsleri.id)).where(TasCinsleri.aktif.is_(True))) or 0
            ), card.footer
        if key == "tanim-yuzey-islemleri":
            return int(
                db.scalar(
                    select(func.count(YuzeyIslemleri.id)).where(YuzeyIslemleri.aktif.is_(True))
                )
                or 0
            ), card.footer
        if key == "tanim-teslim-sekilleri":
            return int(
                db.scalar(
                    select(func.count(TeslimSekilleri.id)).where(TeslimSekilleri.aktif.is_(True))
                )
                or 0
            ), card.footer
        if key == "tanim-limanlar":
            from core.models import Liman

            return int(
                db.scalar(select(func.count(Liman.id)).where(Liman.aktif.is_(True))) or 0
            ), card.footer
        if key == "tanim-gtip-kodlari":
            from core.models import GtipKodu

            return int(
                db.scalar(select(func.count(GtipKodu.id)).where(GtipKodu.aktif.is_(True))) or 0
            ), card.footer
        if key == "kullanici-yetki":
            return int(
                db.scalar(select(func.count(Kullanicilar.id)).where(Kullanicilar.aktif.is_(True)))
                or 0
            ), card.footer
        if key == "firma-tanimlari":
            return int(
                db.scalar(select(func.count(Firmalar.id)).where(Firmalar.aktif.is_(True))) or 0
            ), card.footer
        if key == "sistem-denetim":
            return count_audit_today(db), card.footer
        if key == "sistem-sagligi":
            from core.sistem_sagligi import rozet_sayisi

            return rozet_sayisi(db, firma_id), card.footer
        if key == "veritabani-yedekleme":
            return len(list_backups()), card.footer
    except Exception:  # noqa: BLE001
        return "-", card.footer
    return "-", card.footer


def _resolve_hub_kpi(db: Session, hub: HubSpec, firma_id: int | None) -> tuple[str, str, str]:
    """Ana Sayfadaki 6 Hub kartının her biri için canlı KPI değeri, birimi ve özet alt bilgisini üretir."""
    try:
        if hub.key == "muhasebe-finans":
            c_stmt = select(func.count(Cariler.id))
            if firma_id is not None:
                c_stmt = c_stmt.where(Cariler.firma_id == firma_id)
            cari_cnt = int(db.scalar(c_stmt) or 0)
            kb_stmt = select(func.count(KasaBanka.id)).where(KasaBanka.aktif.is_(True))
            if firma_id is not None:
                kb_stmt = kb_stmt.where(KasaBanka.firma_id == firma_id)
            kb_cnt = int(db.scalar(kb_stmt) or 0)
            fat_tbl = Base.metadata.tables.get("faturalar")
            fat_cnt = _table_count(
                db,
                "faturalar",
                firma_id=firma_id,
                extra_conds=[fat_tbl.c.durum == "ONAYLANDI"] if fat_tbl is not None else [],
            )
            return str(cari_cnt), "Cari Kartı", f"{kb_cnt} Kasa/Banka • {fat_cnt} Fatura"

        if hub.key == "uretim-stok":
            lot_tbl = Base.metadata.tables.get("stok_lotlari")
            lot_cnt = _table_count(
                db,
                "stok_lotlari",
                firma_id=firma_id,
                extra_conds=(
                    [
                        lot_tbl.c.mevcut_miktar > Decimal("0.000"),
                        lot_tbl.c.durum.notin_(("Sevk Edildi", "Tükendi (Kesildi)")),
                    ]
                    if lot_tbl is not None
                    else []
                ),
            )
            ur_tbl = Base.metadata.tables.get("uretim_emirleri")
            kesim_cnt = _table_count(
                db,
                "uretim_emirleri",
                firma_id=firma_id,
                extra_conds=[ur_tbl.c.durum == "KESİMDE"] if ur_tbl is not None else [],
            )
            return str(lot_cnt), "Aktif Lot", f"{kesim_cnt} Kesimde Blok Emri"

        if hub.key == "pazarlama-satis":
            sip_tbl = Base.metadata.tables.get("siparisler")
            open_cnt = _table_count(
                db,
                "siparisler",
                firma_id=firma_id,
                extra_conds=[sip_tbl.c.durum.in_(_OPEN_ORDER_STATUSES)]
                if sip_tbl is not None
                else [],
            )
            m_stmt = select(func.count(Cariler.id)).where(Cariler.cari_tipi.ilike("%MÜŞTERİ%"))
            if firma_id is not None:
                m_stmt = m_stmt.where(Cariler.firma_id == firma_id)
            mus_cnt = int(db.scalar(m_stmt) or 0)
            crm_stmt = select(func.count(CariTemaslar.id))
            if firma_id is not None:
                crm_stmt = crm_stmt.where(CariTemaslar.firma_id == firma_id)
            crm_cnt = int(db.scalar(crm_stmt) or 0)
            return str(open_cnt), "Açık Sipariş", f"{mus_cnt} Müşteri • {crm_cnt} CRM Temas"

        if hub.key == "sevkiyat":
            sv_tbl = Base.metadata.tables.get("sevkiyatlar")
            sv_cnt = _table_count(
                db,
                "sevkiyatlar",
                firma_id=firma_id,
                extra_conds=[sv_tbl.c.durum == "SEVK EDİLDİ"] if sv_tbl is not None else [],
            )
            depo_stmt = select(func.count(Depolar.id)).where(Depolar.aktif.is_(True))
            if firma_id is not None:
                depo_stmt = depo_stmt.where(Depolar.firma_id == firma_id)
            depo_cnt = int(db.scalar(depo_stmt) or 0)
            return str(sv_cnt), "Sevkiyat", f"{depo_cnt} Aktif Depo & Saha"

        if hub.key == "yonetim-panosu":
            tas_cnt = int(
                db.scalar(select(func.count(TasCinsleri.id)).where(TasCinsleri.aktif.is_(True)))
                or 0
            )
            kdv_cnt = int(
                db.scalar(select(func.count(KdvOranlari.id)).where(KdvOranlari.aktif.is_(True)))
                or 0
            )
            return str(len(hub.dept_cards)), "Tanım & Rapor", f"{tas_cnt} Taş Cinsi • {kdv_cnt} KDV Oranı"

        if hub.key == "admin-panosu":
            usr_cnt = int(
                db.scalar(select(func.count(Kullanicilar.id)).where(Kullanicilar.aktif.is_(True)))
                or 0
            )
            frm_cnt = int(
                db.scalar(select(func.count(Firmalar.id)).where(Firmalar.aktif.is_(True))) or 0
            )
            audit_cnt = count_audit_today(db)
            return str(usr_cnt), "Aktif Kullanıcı", f"{frm_cnt} Firma • {audit_cnt} Bugünkü Denetim"
    except Exception:  # noqa: BLE001
        pass
    return str(len(hub.all_card_keys)), hub.unit, hub.subtitle


def _build_daily_ops_cards(db, firma_id: int | None) -> list[dict]:
    """Aktif firma ve kullanıcı yetkilerine göre günlük operasyon özet şeridi verilerini üretir."""
    cards: list[dict] = []
    sip_tbl = Base.metadata.tables.get("siparisler")
    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    urun_tbl = Base.metadata.tables.get("urunler")

    if can_read("siparis") and can_access_card("siparis-proforma") and sip_tbl is not None:
        try:
            open_cond = [sip_tbl.c.durum.in_(_OPEN_ORDER_STATUSES)]
            if firma_id is not None:
                open_cond.append(sip_tbl.c.firma_id == firma_id)

            open_proforma_cnt = int(
                db.scalar(
                    select(func.count(sip_tbl.c.id)).where(
                        *open_cond, sip_tbl.c.belge_tipi == "PROFORMA"
                    )
                )
                or 0
            )
            open_total_cnt = int(
                db.scalar(select(func.count(sip_tbl.c.id)).where(*open_cond)) or 0
            )
            cards.append(
                {
                    "label": "Açık / Taslak Proformalar",
                    "value": str(open_proforma_cnt),
                    "sub": f"Toplam {open_total_cnt} açık belge",
                    "url": url_for("siparis.siparisler_list", belge_tipi="PROFORMA"),
                    "accent": "teal",
                }
            )
        except Exception:  # noqa: BLE001
            pass

    if can_read("stok") and can_access_card("stok-lot-yonetimi") and lot_tbl is not None:
        try:
            lot_cond = [
                lot_tbl.c.mevcut_miktar > Decimal("0.000"),
                lot_tbl.c.durum.notin_(("Sevk Edildi", "Tükendi (Kesildi)")),
            ]
            if firma_id is not None:
                lot_cond.append(lot_tbl.c.firma_id == firma_id)

            rezerve_cnt = int(
                db.scalar(
                    select(func.count(lot_tbl.c.id)).where(
                        *lot_cond, lot_tbl.c.durum == "Rezerve"
                    )
                )
                or 0
            )
            rezerve_m2 = db.scalar(
                select(func.coalesce(func.sum(lot_tbl.c.mevcut_miktar), Decimal("0.000")))
                .select_from(
                    lot_tbl.join(urun_tbl, lot_tbl.c.urun_id == urun_tbl.c.id)
                    if urun_tbl is not None
                    else lot_tbl
                )
                .where(
                    *lot_cond,
                    lot_tbl.c.durum == "Rezerve",
                    *(
                        [urun_tbl.c.birim == "m2"]
                        if urun_tbl is not None
                        else []
                    ),
                )
            ) or Decimal("0.000")

            cards.append(
                {
                    "label": "Rezerve Plaka / Lot",
                    "value": str(rezerve_cnt),
                    "sub": f"{format_tr_number(rezerve_m2, 2)} m² rezerve",
                    "url": url_for("stok.lotlar_list", durum="Rezerve"),
                    "accent": "amber",
                }
            )

            total_lots = int(
                db.scalar(select(func.count(lot_tbl.c.id)).where(*lot_cond)) or 0
            )
            if urun_tbl is not None:
                total_m2 = db.scalar(
                    select(func.coalesce(func.sum(lot_tbl.c.mevcut_miktar), Decimal("0.000")))
                    .select_from(lot_tbl.join(urun_tbl, lot_tbl.c.urun_id == urun_tbl.c.id))
                    .where(*lot_cond, urun_tbl.c.birim == "m2")
                ) or Decimal("0.000")
                total_ton = db.scalar(
                    select(func.coalesce(func.sum(lot_tbl.c.mevcut_miktar), Decimal("0.000")))
                    .select_from(lot_tbl.join(urun_tbl, lot_tbl.c.urun_id == urun_tbl.c.id))
                    .where(*lot_cond, urun_tbl.c.birim == "ton")
                ) or Decimal("0.000")
            else:
                total_m2 = Decimal("0.000")
                total_ton = Decimal("0.000")

            cards.append(
                {
                    "label": "Toplam Aktif Stok",
                    "value": f"{format_tr_number(total_m2, 1)} m²",
                    "sub": f"{format_tr_number(total_ton, 2)} ton • {total_lots} lot",
                    "url": url_for("stok.lotlar_list"),
                    "accent": "blue",
                }
            )
        except Exception:  # noqa: BLE001
            pass

    if can_read("kasa_banka") and can_access_card("kasa-banka"):
        try:
            kb_stmt = select(func.count(KasaBanka.id)).where(KasaBanka.aktif.is_(True))
            if firma_id is not None:
                kb_stmt = kb_stmt.where(KasaBanka.firma_id == firma_id)
            kb_cnt = int(db.scalar(kb_stmt) or 0)
            cards.append(
                {
                    "label": "Aktif Kasa & Banka",
                    "value": str(kb_cnt),
                    "sub": "Bakiye & KMH izleme",
                    "url": url_for("master_data.kasabanka_list"),
                    "accent": "indigo",
                }
            )
        except Exception:  # noqa: BLE001
            pass

    return cards


def _build_ceksenet_due_alert(db, firma_id: int | None) -> dict | None:
    """Vadesi bugün, 3 gün içinde dolacak veya vadesi geçmiş açık çek/senetler için üst uyarı bandı üretir."""
    if not (can_read("finans") and can_access_card("cek-senetler")):
        return None
    try:
        today = date.today()
        due_3 = today + timedelta(days=3)
        base_cond = [CekSenetler.durum.in_(("PORTFOYDE", "TAHSILDE_BANKADA"))]
        if firma_id is not None:
            base_cond.append(CekSenetler.firma_id == firma_id)

        due_today_count = int(
            db.scalar(
                select(func.count(CekSenetler.id)).where(
                    *base_cond, CekSenetler.vade_tarihi == today
                )
            )
            or 0
        )
        due_3_count = int(
            db.scalar(
                select(func.count(CekSenetler.id)).where(
                    *base_cond,
                    CekSenetler.vade_tarihi >= today,
                    CekSenetler.vade_tarihi <= due_3,
                )
            )
            or 0
        )
        overdue_count = int(
            db.scalar(
                select(func.count(CekSenetler.id)).where(
                    *base_cond, CekSenetler.vade_tarihi < today
                )
            )
            or 0
        )
        if due_3_count == 0 and overdue_count == 0:
            return None

        return {
            "due_today_count": due_today_count,
            "due_3_count": due_3_count,
            "overdue_count": overdue_count,
            "url_soon": url_for("ceksenet.ceksenet_list", vade_filtre="yaklasan_3"),
            "url_risk": url_for("ceksenet.ceksenet_list", vade_filtre="riskli"),
        }
    except Exception:  # noqa: BLE001
        return None


def _build_ihrac_kayitli_alert(db, firma_id: int | None) -> dict | None:
    """Kapanmamış ve kalan süresi 30 / 15 / 7 gün veya geçmiş (gecikmiş) İhraç Kayıtlı faturalar için Dashboard uyarı kartı üretir."""
    if not (can_read("finans") and can_access_card("kdv-iade")):
        return None
    try:
        uyari = list_ihrac_kayitli_uyarilar(db, firma_id=firma_id, max_kalan_gun=30)
        if uyari["uyari_toplam"] == 0:
            return None
        return {
            **uyari,
            "url": url_for("kdv_iade.kdv_iade_list"),
        }
    except Exception:  # noqa: BLE001
        return None


@launchpad_bp.route("/")
def index():
    """Ana Sayfa (Fiori Launchpad): Yalnızca kullanıcının yetkili olduğu 6 Ana Hub kartını gösterir."""
    db = get_db()
    firma_id = get_active_firma_id()

    hub_cards: list[dict[str, Any]] = []
    for hub in HUB_SPECS:
        if not can_access_hub(hub.key):
            continue
        visible_card_count = sum(1 for ck in hub.all_card_keys if can_access_card(ck))
        kpi_val, kpi_unit, kpi_footer = _resolve_hub_kpi(db, hub, firma_id)
        hub_cards.append(
            {
                "key": hub.key,
                "title": hub.title,
                "subtitle": hub.subtitle,
                "icon": hub.icon,
                "accent": hub.accent,
                "url": url_for("launchpad.hub_view", hub_kodu=hub.key),
                "card_count": visible_card_count,
                "kpi_value": kpi_val,
                "kpi_unit": kpi_unit,
                "kpi_footer": kpi_footer,
            }
        )

    latest_rate = None
    try:
        latest_rate = db.scalar(
            select(DovizKurlari).order_by(desc(DovizKurlari.tarih)).limit(1)
        )
    except Exception:  # noqa: BLE001
        latest_rate = None

    ops_cards = _build_daily_ops_cards(db, firma_id)
    ceksenet_due_alert = _build_ceksenet_due_alert(db, firma_id)
    ihrac_kayitli_alert = _build_ihrac_kayitli_alert(db, firma_id)

    return render_template(
        "launchpad.html",
        hub_cards=hub_cards,
        ops_cards=ops_cards,
        ceksenet_due_alert=ceksenet_due_alert,
        ihrac_kayitli_alert=ihrac_kayitli_alert,
        latest_rate=latest_rate,
    )


@launchpad_bp.route("/hub/<hub_kodu>")
def hub_view(hub_kodu: str):
    """Departman / Yönetim Hub sayfası: Üst Hızlı Kısayol Çubuğu + Departman & Yönetim Panosu kartları."""
    hub = get_hub_spec(hub_kodu)
    if hub is None:
        abort(404)

    if not can_access_hub(hub.key):
        return (
            render_template(
                "403.html",
                required_module=hub.key,
                required_action="okuma",
            ),
            403,
        )

    db = get_db()
    firma_id = get_active_firma_id()

    quick_actions: list[dict[str, Any]] = []
    for qa in hub.quick_actions:
        if qa.card_key is not None and not can_access_card(qa.card_key):
            continue
        if qa.permission_key is not None:
            allowed = (
                can_write(qa.permission_key)
                if qa.action == "yazma"
                else can_read(qa.permission_key)
            )
            if not allowed:
                continue
        quick_actions.append(
            {
                "label": qa.label,
                "url": qa.resolve_url(),
                "emphasized": qa.emphasized,
                "variant": qa.variant,
                "icon": qa.icon,
            }
        )

    def _build_cards(card_keys: tuple[str, ...]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for ck in card_keys:
            spec = CARD_CATALOG.get(ck)
            if spec is None or not can_access_card(spec.key):
                continue
            count_val, footer_val = _resolve_card_metrics(db, spec, firma_id)
            result.append(
                {
                    "key": spec.key,
                    "title": spec.title,
                    "subtitle": spec.subtitle,
                    "url": spec.resolve_url(),
                    "icon": spec.icon,
                    "accent": spec.accent,
                    "unit": spec.unit,
                    "count": count_val,
                    "footer": footer_val,
                }
            )
        return result

    dept_cards = _build_cards(hub.dept_cards)
    yonetim_cards = _build_cards(hub.yonetim_cards)

    return render_template(
        "hub.html",
        hub=hub,
        quick_actions=quick_actions,
        dept_cards=dept_cards,
        yonetim_cards=yonetim_cards,
    )


@launchpad_bp.route("/pazarlama/musteriler")
@require_permission("master_data", "okuma")
def pazarlama_musteriler_redirect():
    """Pazarlama & Satış → Müşteri Kartları kısa yolu (/master-data/cariler?sadece_musteri=1)."""
    return redirect(url_for("master_data.cariler_list", sadece_musteri="1"))


@launchpad_bp.route("/pazarlama/crm", methods=["GET", "POST"])
@require_permission("master_data", "okuma")
def pazarlama_crm():
    """Pazarlama & Satış → CRM Formu: Müşteri görüşme, teklif takibi, numune/fırsat ve temas kayıtları."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()

    if request.method == "POST":
        if not can_write("master_data"):
            return (
                render_template(
                    "403.html",
                    required_module="master_data",
                    required_action="yazma",
                ),
                403,
            )
        raw_cari_id = (request.form.get("cari_id") or "").strip()
        kanal = (request.form.get("kanal") or "TELEFON").strip().upper()
        ozet = (request.form.get("ozet") or "").strip()
        raw_tarih = (request.form.get("tarih") or "").strip()

        errors: list[str] = []
        cari = db.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
        if cari is not None and firma_id is not None and cari.firma_id != firma_id:
            cari = None
        if cari is None:
            errors.append("Geçerli bir müşteri seçiniz.")
        if kanal not in TEMAS_KANAL_KODLARI:
            errors.append("Geçerli bir iletişim kanalı seçiniz.")
        if not ozet:
            errors.append("Görüşme / temas özeti zorunludur.")

        temas_tarihi = date.today()
        if raw_tarih:
            try:
                temas_tarihi = date.fromisoformat(raw_tarih)
            except ValueError:
                errors.append("Geçerli bir tarih giriniz.")

        if errors:
            for err in errors:
                flash_error(err)
        elif cari is not None:
            rec = CariTemaslar(
                firma_id=firma_id,
                cari_id=cari.id,
                tarih=temas_tarihi,
                kanal=kanal,
                ozet=ozet,
                olusturan_id=user.id if user is not None else None,
            )
            db.add(rec)
            ok, err_msg = safe_commit(db)
            if ok:
                flash_success(f"'{cari.unvan}' için CRM temas kaydı eklendi.")
                return redirect(url_for("launchpad.pazarlama_crm"))
            flash_error(err_msg or "CRM temas kaydı eklenemedi.")

    active_tab = (
        "numuneler"
        if request.args.get("tab", "").strip().lower() == "numuneler"
        else "temaslar"
    )
    filters = {
        "cari_id": request.args.get("cari_id", "").strip(),
        "kanal": request.args.get("kanal", "").strip().upper(),
        "durum": request.args.get("durum", "").strip().upper(),
        "q": request.args.get("q", "").strip(),
    }

    from sqlalchemy.orm import joinedload

    temas_count_stmt = select(func.count(CariTemaslar.id))
    numune_count_stmt = select(func.count(NumuneGonderimleri.id))
    if firma_id is not None:
        temas_count_stmt = temas_count_stmt.where(CariTemaslar.firma_id == firma_id)
        numune_count_stmt = numune_count_stmt.where(NumuneGonderimleri.firma_id == firma_id)
    temas_count = int(db.scalar(temas_count_stmt) or 0)
    numune_count = int(db.scalar(numune_count_stmt) or 0)

    temaslar: list[CariTemaslar] = []
    numuneler: list[NumuneGonderimleri] = []
    numune_photos: dict[int, list[Any]] = {}
    kalem_photos: dict[int, list[Any]] = {}

    if active_tab == "numuneler":
        n_stmt = select(NumuneGonderimleri).options(
            joinedload(NumuneGonderimleri.cari),
            joinedload(NumuneGonderimleri.olusturan),
            joinedload(NumuneGonderimleri.kalemler),
        )
        if firma_id is not None:
            n_stmt = n_stmt.where(NumuneGonderimleri.firma_id == firma_id)
        if filters["cari_id"].isdigit():
            n_stmt = n_stmt.where(NumuneGonderimleri.cari_id == int(filters["cari_id"]))
        if filters["durum"] in NUMUNE_DURUM_KODLARI:
            n_stmt = n_stmt.where(NumuneGonderimleri.durum == filters["durum"])
        if filters["q"]:
            like = f"%{filters['q']}%"
            n_stmt = (
                n_stmt.join(Cariler, NumuneGonderimleri.cari_id == Cariler.id)
                .outerjoin(
                    NumuneKalemleri,
                    NumuneKalemleri.numune_gonderim_id == NumuneGonderimleri.id,
                )
                .where(
                    or_(
                        NumuneGonderimleri.tas_cinsi.ilike(like),
                        NumuneGonderimleri.yuzey_islemi.ilike(like),
                        NumuneGonderimleri.ebat_adet.ilike(like),
                        NumuneGonderimleri.kargo_firmasi.ilike(like),
                        NumuneGonderimleri.takip_no.ilike(like),
                        NumuneGonderimleri.aciklama.ilike(like),
                        NumuneKalemleri.tas_cinsi.ilike(like),
                        NumuneKalemleri.yuzey_islemi.ilike(like),
                        NumuneKalemleri.ebat_adet.ilike(like),
                        NumuneKalemleri.aciklama.ilike(like),
                        Cariler.unvan.ilike(like),
                        Cariler.cari_kodu.ilike(like),
                    )
                )
            )
        numuneler = list(
            db.scalars(
                n_stmt.order_by(
                    NumuneGonderimleri.gonderim_tarihi.desc(),
                    NumuneGonderimleri.id.desc(),
                ).limit(200)
            )
            .unique()
            .all()
        )
        numune_photos = list_attachments_by_sources(
            db,
            firma_id=firma_id,
            kaynak_tip="NUMUNE",
            kaynak_ids=[n.id for n in numuneler],
        )
        all_kalem_ids = [k.id for n in numuneler for k in n.kalemler]
        kalem_photos = list_attachments_by_sources(
            db,
            firma_id=firma_id,
            kaynak_tip="NUMUNE_KALEM",
            kaynak_ids=all_kalem_ids,
        )
    else:
        stmt = select(CariTemaslar).options(
            joinedload(CariTemaslar.cari),
            joinedload(CariTemaslar.olusturan),
        )
        if firma_id is not None:
            stmt = stmt.where(CariTemaslar.firma_id == firma_id)
        if filters["cari_id"].isdigit():
            stmt = stmt.where(CariTemaslar.cari_id == int(filters["cari_id"]))
        if filters["kanal"] in TEMAS_KANAL_KODLARI:
            stmt = stmt.where(CariTemaslar.kanal == filters["kanal"])
        if filters["q"]:
            like = f"%{filters['q']}%"
            stmt = stmt.join(Cariler, CariTemaslar.cari_id == Cariler.id).where(
                or_(
                    CariTemaslar.ozet.ilike(like),
                    Cariler.unvan.ilike(like),
                    Cariler.cari_kodu.ilike(like),
                )
            )
        temaslar = list(
            db.scalars(
                stmt.order_by(CariTemaslar.tarih.desc(), CariTemaslar.id.desc()).limit(200)
            ).all()
        )

    m_stmt = select(Cariler).where(
        Cariler.aktif.is_(True), Cariler.cari_tipi.ilike("%MÜŞTERİ%")
    )
    if firma_id is not None:
        m_stmt = m_stmt.where(Cariler.firma_id == firma_id)
    musteriler = list(db.scalars(m_stmt.order_by(Cariler.unvan.asc())).all())
    tas_cinsleri = list(
        db.scalars(
            select(TasCinsleri).where(TasCinsleri.aktif.is_(True)).order_by(TasCinsleri.ad.asc())
        ).all()
    )
    yuzey_islemleri = list(
        db.scalars(
            select(YuzeyIslemleri)
            .where(YuzeyIslemleri.aktif.is_(True))
            .order_by(YuzeyIslemleri.ad.asc())
        ).all()
    )

    return render_template(
        "pazarlama/crm.html",
        active_tab=active_tab,
        temaslar=temaslar,
        numuneler=numuneler,
        numune_photos=numune_photos,
        kalem_photos=kalem_photos,
        temas_count=temas_count,
        numune_count=numune_count,
        musteriler=musteriler,
        tas_cinsleri=tas_cinsleri,
        yuzey_islemleri=yuzey_islemleri,
        temas_kanallari=TEMAS_KANALLARI,
        numune_durumlari=NUMUNE_DURUMLARI,
        filters=filters,
        today_iso=date.today().isoformat(),
        open_form=request.args.get("yeni") == "1",
        open_numune_id=request.args.get("acik", "").strip(),
    )


def _extract_numune_kalem_rows() -> tuple[list[dict[str, Any]], list[str]]:
    """Formdan çoklu (tas_cinsi[]) veya tekli (tas_cinsi) numune kalemlerini ayrıştırır."""
    tas_list = request.form.getlist("tas_cinsi[]")
    yuzey_list = request.form.getlist("yuzey_islemi[]")
    ebat_list = request.form.getlist("ebat_adet[]")
    not_list = request.form.getlist("satir_aciklama[]")
    idx_list = request.form.getlist("satir_index[]")

    if not tas_list and not ebat_list:
        # Geriye dönük uyumluluk: tekli alan adları
        single_tas = (request.form.get("tas_cinsi") or "").strip()
        single_yuzey = (request.form.get("yuzey_islemi") or "").strip() or None
        single_ebat = (request.form.get("ebat_adet") or "").strip()
        if single_tas or single_ebat:
            tas_list = [single_tas]
            yuzey_list = [single_yuzey or ""]
            ebat_list = [single_ebat]
            not_list = [""]
            idx_list = ["0"]

    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    row_count = max(len(tas_list), len(yuzey_list), len(ebat_list), len(not_list))
    for idx in range(row_count):
        tas = (tas_list[idx] if idx < len(tas_list) else "").strip()
        yuzey = (yuzey_list[idx] if idx < len(yuzey_list) else "").strip() or None
        ebat = (ebat_list[idx] if idx < len(ebat_list) else "").strip()
        satir_not = (not_list[idx] if idx < len(not_list) else "").strip() or None
        raw_idx = (idx_list[idx] if idx < len(idx_list) else str(idx)).strip()
        row_key = raw_idx if raw_idx.isdigit() else str(idx)
        if not any((tas, yuzey, ebat, satir_not)):
            continue
        if not tas:
            errors.append(f"{idx + 1}. numune satırında taş cinsi zorunludur.")
            continue
        if not ebat:
            errors.append(f"{idx + 1}. numune satırında ebat / adet bilgisi zorunludur.")
            continue
        rows.append(
            {
                "tas_cinsi": tas,
                "yuzey_islemi": yuzey,
                "ebat_adet": ebat,
                "aciklama": satir_not,
                "row_key": row_key,
            }
        )

    if not rows and not errors:
        errors.append("En az 1 numune kalemi (taş cinsi ve ebat/adet) girmelisiniz.")
    return rows, errors


@launchpad_bp.route("/pazarlama/crm/numuneler", methods=["POST"])
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_create():
    """Yeni çoklu kalemli + fotoğraf ekli numune gönderim kaydı oluşturur."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()

    raw_cari_id = (request.form.get("cari_id") or "").strip()
    raw_tarih = (request.form.get("gonderim_tarihi") or "").strip()
    kargo_firmasi = (request.form.get("kargo_firmasi") or "").strip() or None
    takip_no = (request.form.get("takip_no") or "").strip() or None
    durum = (request.form.get("durum") or "HAZIRLANIYOR").strip().upper()
    aciklama = (request.form.get("aciklama") or "").strip() or None

    errors: list[str] = []
    cari = db.get(Cariler, int(raw_cari_id)) if raw_cari_id.isdigit() else None
    if cari is not None and firma_id is not None and cari.firma_id != firma_id:
        cari = None
    if cari is None:
        errors.append("Geçerli bir müşteri seçiniz.")
    if durum not in NUMUNE_DURUM_KODLARI:
        errors.append("Geçerli bir numune durumu seçiniz.")

    gonderim_tarihi = date.today()
    if raw_tarih:
        try:
            gonderim_tarihi = date.fromisoformat(raw_tarih)
        except ValueError:
            errors.append("Geçerli bir gönderim tarihi giriniz.")

    kalem_rows, item_errors = _extract_numune_kalem_rows()
    errors.extend(item_errors)

    if errors or cari is None:
        for err in errors:
            flash_error(err)
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    first_row = kalem_rows[0]
    rec = NumuneGonderimleri(
        firma_id=firma_id,
        cari_id=cari.id,
        tas_cinsi=first_row["tas_cinsi"],
        yuzey_islemi=first_row["yuzey_islemi"],
        ebat_adet=first_row["ebat_adet"],
        gonderim_tarihi=gonderim_tarihi,
        kargo_firmasi=kargo_firmasi,
        takip_no=takip_no,
        durum=durum,
        aciklama=aciklama,
        olusturan_id=user.id if user is not None else None,
    )
    for row in kalem_rows:
        rec.kalemler.append(
            NumuneKalemleri(
                firma_id=firma_id,
                tas_cinsi=str(row["tas_cinsi"]),
                yuzey_islemi=row["yuzey_islemi"],
                ebat_adet=str(row["ebat_adet"]),
                aciklama=row["aciklama"],
            )
        )
    db.add(rec)
    ok, err_msg = safe_commit(db)
    if not ok:
        flash_error(err_msg or "Numune gönderim kaydı oluşturulamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    # 1) Kalem bazlı fotoğrafları kaydet (NUMUNE_KALEM)
    saved_photo_count = 0
    photo_errors: list[str] = []
    resolved_firma = firma_id or 1
    for kalem, row in zip(rec.kalemler, kalem_rows, strict=False):
        field_name = f"kalem_fotolar_{row['row_key']}"
        kalem_files = [
            f
            for f in request.files.getlist(field_name)
            if f is not None and (f.filename or "").strip()
        ]
        for photo_file in kalem_files:
            belge, p_errs = save_attachment(
                db,
                firma_id=resolved_firma,
                kaynak_tip="NUMUNE_KALEM",
                kaynak_id=kalem.id,
                belge_turu="NUMUNE_FOTO",
                file_storage=photo_file,
                yukleyen_id=user.id if user is not None else None,
                belge_kodu=f"NUMUNE-{rec.id}-K{kalem.id}",
                allowed_extensions=IMAGE_EXTENSIONS,
            )
            if p_errs or belge is None:
                photo_errors.extend(p_errs)
            else:
                saved_photo_count += 1

    # 2) Opsiyonel Genel / Koli & Kargo fotoğraflarını kaydet (NUMUNE)
    uploaded_files = [
        f
        for f in request.files.getlist("fotograflar")
        if f is not None and (f.filename or "").strip()
    ]
    for photo_file in uploaded_files:
        belge, p_errs = save_attachment(
            db,
            firma_id=resolved_firma,
            kaynak_tip="NUMUNE",
            kaynak_id=rec.id,
            belge_turu="NUMUNE_FOTO",
            file_storage=photo_file,
            yukleyen_id=user.id if user is not None else None,
            belge_kodu=f"NUMUNE-{rec.id}",
            allowed_extensions=IMAGE_EXTENSIONS,
        )
        if p_errs or belge is None:
            photo_errors.extend(p_errs)
        else:
            saved_photo_count += 1

    photo_note = f" ({saved_photo_count} fotoğraf eklendi)" if saved_photo_count else ""
    flash_success(
        f"'{cari.unvan}' için {len(kalem_rows)} kalemlik numune gönderimi oluşturuldu{photo_note}."
    )
    for perr in photo_errors:
        flash_error(perr)
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))


@launchpad_bp.route("/pazarlama/crm/numuneler/<int:numune_id>/fotograf-ekle", methods=["POST"])
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_photo_upload(numune_id: int):
    """Mevcut numune gönderisine 1 veya daha fazla fotoğraf ekler."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    rec = db.get(NumuneGonderimleri, numune_id)
    if rec is None or (firma_id is not None and rec.firma_id not in (None, firma_id)):
        flash_error("Numune gönderim kaydı bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    files = [
        f
        for f in request.files.getlist("fotograflar")
        if f is not None and (f.filename or "").strip()
    ]
    if not files and "dosya" in request.files:
        single = request.files.get("dosya")
        if single is not None and (single.filename or "").strip():
            files = [single]

    if not files:
        flash_error("Yüklenecek en az bir numune fotoğrafı (JPG, PNG, WEBP) seçiniz.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))

    aciklama = (request.form.get("aciklama") or "").strip() or None
    saved_cnt = 0
    resolved_firma = rec.firma_id or firma_id or 1
    for photo_file in files:
        belge, errs = save_attachment(
            db,
            firma_id=resolved_firma,
            kaynak_tip="NUMUNE",
            kaynak_id=rec.id,
            belge_turu="NUMUNE_FOTO",
            file_storage=photo_file,
            aciklama=aciklama,
            yukleyen_id=user.id if user is not None else None,
            belge_kodu=f"NUMUNE-{rec.id}",
            allowed_extensions=IMAGE_EXTENSIONS,
        )
        if errs or belge is None:
            for e in errs:
                flash_error(e)
        else:
            saved_cnt += 1

    if saved_cnt:
        flash_success(f"{saved_cnt} adet numune fotoğrafı yüklendi.")
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))


@launchpad_bp.route(
    "/pazarlama/crm/numuneler/<int:numune_id>/fotograf/<int:belge_id>",
    methods=["GET"],
)
@require_permission("master_data", "okuma")
def pazarlama_crm_numune_photo_view(numune_id: int, belge_id: int):
    """Numune fotoğrafını güvenli şekilde önizleme veya indirme olarak sunar."""
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(NumuneGonderimleri, numune_id)
    if rec is None or (firma_id is not None and rec.firma_id not in (None, firma_id)):
        abort(404)

    belge = get_attachment(
        db,
        belge_id,
        firma_id=rec.firma_id if rec.firma_id is not None else firma_id,
        kaynak_tip="NUMUNE",
        kaynak_id=rec.id,
    )
    if belge is None:
        abort(404)

    raw = read_attachment_bytes(belge)
    if raw is None:
        abort(404)

    as_download = request.args.get("download") == "1"
    return send_file(
        io.BytesIO(raw),
        mimetype=belge.mime_tipi,
        as_attachment=as_download,
        download_name=belge.dosya_adi,
    )


@launchpad_bp.route(
    "/pazarlama/crm/numuneler/<int:numune_id>/fotograf/<int:belge_id>/sil",
    methods=["POST"],
)
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_photo_delete(numune_id: int, belge_id: int):
    """Numune gönderisine bağlı tekil fotoğrafı DB ve diskten siler."""
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(NumuneGonderimleri, numune_id)
    if rec is None or (firma_id is not None and rec.firma_id not in (None, firma_id)):
        flash_error("Numune gönderim kaydı bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    belge = get_attachment(
        db,
        belge_id,
        firma_id=rec.firma_id if rec.firma_id is not None else firma_id,
        kaynak_tip="NUMUNE",
        kaynak_id=rec.id,
    )
    if belge is None:
        flash_error("Numune fotoğrafı bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))

    ok, errs = delete_attachment(db, belge, belge_kodu=f"NUMUNE-{rec.id}")
    if ok:
        flash_success("Numune fotoğrafı silindi.")
    else:
        for e in errs:
            flash_error(e)
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))


@launchpad_bp.route(
    "/pazarlama/crm/numuneler/<int:numune_id>/kalem/<int:kalem_id>/fotograf-ekle",
    methods=["POST"],
)
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_kalem_photo_upload(numune_id: int, kalem_id: int):
    """Belirli bir numune kalemine (NUMUNE_KALEM) 1 veya daha fazla fotoğraf ekler."""
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    rec = db.get(NumuneGonderimleri, numune_id)
    kalem = db.get(NumuneKalemleri, kalem_id)
    if (
        rec is None
        or kalem is None
        or kalem.numune_gonderim_id != rec.id
        or (firma_id is not None and rec.firma_id not in (None, firma_id))
    ):
        flash_error("Numune kalemi bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    files = [
        f
        for f in request.files.getlist("fotograflar")
        if f is not None and (f.filename or "").strip()
    ]
    if not files and "dosya" in request.files:
        single = request.files.get("dosya")
        if single is not None and (single.filename or "").strip():
            files = [single]

    if not files:
        flash_error("Yüklenecek en az bir numune fotoğrafı (JPG, PNG, WEBP) seçiniz.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))

    saved_cnt = 0
    resolved_firma = rec.firma_id or firma_id or 1
    for photo_file in files:
        belge, errs = save_attachment(
            db,
            firma_id=resolved_firma,
            kaynak_tip="NUMUNE_KALEM",
            kaynak_id=kalem.id,
            belge_turu="NUMUNE_FOTO",
            file_storage=photo_file,
            yukleyen_id=user.id if user is not None else None,
            belge_kodu=f"NUMUNE-{rec.id}-K{kalem.id}",
            allowed_extensions=IMAGE_EXTENSIONS,
        )
        if errs or belge is None:
            for e in errs:
                flash_error(e)
        else:
            saved_cnt += 1

    if saved_cnt:
        flash_success(f"'{kalem.tas_cinsi}' kalemine {saved_cnt} adet fotoğraf yüklendi.")
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))


@launchpad_bp.route(
    "/pazarlama/crm/numuneler/<int:numune_id>/kalem/<int:kalem_id>/fotograf/<int:belge_id>",
    methods=["GET"],
)
@require_permission("master_data", "okuma")
def pazarlama_crm_numune_kalem_photo_view(numune_id: int, kalem_id: int, belge_id: int):
    """Numune kalemine ait fotoğrafı güvenli şekilde önizleme veya indirme olarak sunar."""
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(NumuneGonderimleri, numune_id)
    kalem = db.get(NumuneKalemleri, kalem_id)
    if (
        rec is None
        or kalem is None
        or kalem.numune_gonderim_id != rec.id
        or (firma_id is not None and rec.firma_id not in (None, firma_id))
    ):
        abort(404)

    belge = get_attachment(
        db,
        belge_id,
        firma_id=rec.firma_id if rec.firma_id is not None else firma_id,
        kaynak_tip="NUMUNE_KALEM",
        kaynak_id=kalem.id,
    )
    if belge is None:
        abort(404)

    raw = read_attachment_bytes(belge)
    if raw is None:
        abort(404)

    as_download = request.args.get("download") == "1"
    return send_file(
        io.BytesIO(raw),
        mimetype=belge.mime_tipi,
        as_attachment=as_download,
        download_name=belge.dosya_adi,
    )


@launchpad_bp.route(
    "/pazarlama/crm/numuneler/<int:numune_id>/kalem/<int:kalem_id>/fotograf/<int:belge_id>/sil",
    methods=["POST"],
)
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_kalem_photo_delete(numune_id: int, kalem_id: int, belge_id: int):
    """Numune kalemine bağlı tekil fotoğrafı DB ve diskten siler."""
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(NumuneGonderimleri, numune_id)
    kalem = db.get(NumuneKalemleri, kalem_id)
    if (
        rec is None
        or kalem is None
        or kalem.numune_gonderim_id != rec.id
        or (firma_id is not None and rec.firma_id not in (None, firma_id))
    ):
        flash_error("Numune kalemi bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    belge = get_attachment(
        db,
        belge_id,
        firma_id=rec.firma_id if rec.firma_id is not None else firma_id,
        kaynak_tip="NUMUNE_KALEM",
        kaynak_id=kalem.id,
    )
    if belge is None:
        flash_error("Numune kalem fotoğrafı bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))

    ok, errs = delete_attachment(db, belge, belge_kodu=f"NUMUNE-{rec.id}-K{kalem.id}")
    if ok:
        flash_success(f"'{kalem.tas_cinsi}' kalem fotoğrafı silindi.")
    else:
        for e in errs:
            flash_error(e)
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))


@launchpad_bp.route(
    "/pazarlama/crm/numuneler/<int:numune_id>/kalem/<int:kalem_id>/sil",
    methods=["POST"],
)
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_kalem_delete(numune_id: int, kalem_id: int):
    """Tek bir numune kalemini ve yalnızca o kaleme ait NUMUNE_KALEM fotoğraflarını atomik siler."""
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(NumuneGonderimleri, numune_id)
    kalem = db.get(NumuneKalemleri, kalem_id)
    if (
        rec is None
        or kalem is None
        or kalem.numune_gonderim_id != rec.id
        or (firma_id is not None and rec.firma_id not in (None, firma_id))
    ):
        flash_error("Numune kalemi bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    resolved_firma = rec.firma_id if rec.firma_id is not None else firma_id
    _, paths_to_unlink = stage_delete_attachments_for_source(
        db,
        firma_id=resolved_firma,
        kaynak_tip="NUMUNE_KALEM",
        kaynak_id=kalem.id,
    )
    tas_adi = kalem.tas_cinsi
    db.delete(kalem)
    db.flush()

    # Üst kaydın özet alanlarını kalan ilk kalemle güncelle
    remaining = list(
        db.scalars(
            select(NumuneKalemleri)
            .where(NumuneKalemleri.numune_gonderim_id == rec.id)
            .order_by(NumuneKalemleri.id.asc())
        ).all()
    )
    if remaining:
        rec.tas_cinsi = remaining[0].tas_cinsi
        rec.yuzey_islemi = remaining[0].yuzey_islemi
        rec.ebat_adet = remaining[0].ebat_adet
    else:
        rec.tas_cinsi = None
        rec.yuzey_islemi = None
        rec.ebat_adet = None

    ok, err_msg = safe_commit(db)
    if ok:
        unlink_attachment_files(paths_to_unlink)
        flash_success(f"'{tas_adi}' numune kalemi ve bağlı fotoğrafları silindi.")
    else:
        flash_error(err_msg or "Numune kalemi silinemedi.")
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler", acik=str(rec.id)))


@launchpad_bp.route("/pazarlama/crm/numuneler/<int:numune_id>/guncelle", methods=["POST"])
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_update(numune_id: int):
    """Mevcut numune kaydının kargo firması, takip numarası ve durumunu günceller."""
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(NumuneGonderimleri, numune_id)
    if rec is None or (firma_id is not None and rec.firma_id not in (None, firma_id)):
        flash_error("Numune gönderim kaydı bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    durum = (request.form.get("durum") or rec.durum).strip().upper()
    if durum not in NUMUNE_DURUM_KODLARI:
        flash_error("Geçerli bir numune durumu seçiniz.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    if "kargo_firmasi" in request.form:
        rec.kargo_firmasi = (request.form.get("kargo_firmasi") or "").strip() or None
    if "takip_no" in request.form:
        rec.takip_no = (request.form.get("takip_no") or "").strip() or None
    if "aciklama" in request.form:
        rec.aciklama = (request.form.get("aciklama") or "").strip() or None
    rec.durum = durum

    ok, err_msg = safe_commit(db)
    if ok:
        flash_success(f"Numune kaydı (#{rec.id}) güncellendi ({rec.durum_etiketi}).")
    else:
        flash_error(err_msg or "Numune kaydı güncellenemedi.")
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))


@launchpad_bp.route("/pazarlama/crm/numuneler/<int:numune_id>/sil", methods=["POST"])
@require_permission("master_data", "yazma")
def pazarlama_crm_numune_delete(numune_id: int):
    """Numune gönderimini, alt kalemlerini ve diskteki fotoğraflarını atomik temizler."""
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(NumuneGonderimleri, numune_id)
    if rec is None or (firma_id is not None and rec.firma_id not in (None, firma_id)):
        flash_error("Numune gönderim kaydı bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))

    resolved_firma = rec.firma_id if rec.firma_id is not None else firma_id
    _, paths_to_unlink = stage_delete_attachments_for_source(
        db,
        firma_id=resolved_firma,
        kaynak_tip="NUMUNE",
        kaynak_id=rec.id,
    )
    for kalem in list(rec.kalemler):
        _, kalem_paths = stage_delete_attachments_for_source(
            db,
            firma_id=resolved_firma,
            kaynak_tip="NUMUNE_KALEM",
            kaynak_id=kalem.id,
        )
        paths_to_unlink.extend(kalem_paths)

    db.delete(rec)
    ok, err_msg = safe_commit(db)
    if ok:
        unlink_attachment_files(paths_to_unlink)
        flash_success("Numune gönderim kaydı, alt kalemleri ve fotoğrafları silindi.")
    else:
        flash_error(err_msg or "Numune gönderim kaydı silinemedi.")
    return redirect(url_for("launchpad.pazarlama_crm", tab="numuneler"))


@launchpad_bp.route("/pazarlama/crm/<int:temas_id>/sil", methods=["POST"])
@require_permission("master_data", "yazma")
def pazarlama_crm_delete(temas_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    rec = db.get(CariTemaslar, temas_id)
    if rec is None or (firma_id is not None and rec.firma_id not in (None, firma_id)):
        flash_error("CRM temas kaydı bulunamadı.")
        return redirect(url_for("launchpad.pazarlama_crm"))
    db.delete(rec)
    ok, err_msg = safe_commit(db)
    if ok:
        flash_success("CRM temas kaydı silindi.")
    else:
        flash_error(err_msg or "CRM temas kaydı silinemedi.")
    return redirect(url_for("launchpad.pazarlama_crm"))


@launchpad_bp.route("/search")
def search():
    """Shell Bar global arama: aktif firma ve kullanıcı okuma yetkisiyle sınırlı arama."""
    query = request.args.get("q", "").strip()
    cariler: list[Cariler] = []
    urunler: list[Urunler] = []
    hesaplar: list[KasaBanka] = []

    module_sections: list[dict] = []
    if query:
        db = get_db()
        firma_id = get_active_firma_id()
        like_term = f"%{query}%"

        if can_read("master_data"):
            c_stmt = select(Cariler).where(
                or_(
                    Cariler.cari_kodu.ilike(like_term),
                    Cariler.unvan.ilike(like_term),
                    Cariler.vergi_no.ilike(like_term),
                    Cariler.sehir.ilike(like_term),
                )
            )
            if firma_id is not None:
                c_stmt = c_stmt.where(Cariler.firma_id == firma_id)
            cariler = list(db.scalars(c_stmt.order_by(Cariler.cari_kodu).limit(25)).all())

            u_stmt = select(Urunler).where(
                or_(
                    Urunler.urun_kodu.ilike(like_term),
                    Urunler.urun_adi.ilike(like_term),
                    Urunler.kalinlik_ebat.ilike(like_term),
                )
            )
            if firma_id is not None:
                u_stmt = u_stmt.where(Urunler.firma_id == firma_id)
            urunler = list(db.scalars(u_stmt.order_by(Urunler.urun_kodu).limit(25)).all())

        if can_read("kasa_banka"):
            k_stmt = select(KasaBanka).where(
                or_(
                    KasaBanka.hesap_kodu.ilike(like_term),
                    KasaBanka.hesap_adi.ilike(like_term),
                )
            )
            if firma_id is not None:
                k_stmt = k_stmt.where(KasaBanka.firma_id == firma_id)
            hesaplar = list(db.scalars(k_stmt.order_by(KasaBanka.hesap_kodu).limit(25)).all())

        module_sections = module_registry.run_global_search(
            db,
            query,
            firma_id=firma_id,
            permission_check=can_read,
        )

    total_count = (
        len(cariler)
        + len(urunler)
        + len(hesaplar)
        + sum(len(sec.get("rows", [])) for sec in module_sections)
    )
    return render_template(
        "search_results.html",
        query=query,
        cariler=cariler,
        urunler=urunler,
        hesaplar=hesaplar,
        module_sections=module_sections,
        total_count=total_count,
    )
