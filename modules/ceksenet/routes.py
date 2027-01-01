"""Çek & Senet Yönetimi Blueprint rotaları."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from flask import Blueprint, abort, redirect, render_template, request, url_for
from sqlalchemy import select

from core.auth import get_active_firma_id, get_current_user, require_permission
from core.database import db_session
from core.models import PARA_BIRIMLERI, Cariler
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.utils import flash_error, flash_success
from modules.ceksenet.models import (
    CEK_SENET_DURUM_ETIKETLERI,
    CEK_SENET_DURUMLARI,
    CEK_SENET_TUR_ETIKETLERI,
    CEK_SENET_TURLERI,
    CEK_SENET_YON_ETIKETLERI,
    CEK_SENET_YONLERI,
    CekKocanlari,
    CekSenetler,
)
from modules.ceksenet.services import (
    cancel_or_return_cek_senet,
    compute_kocan_stats,
    create_cek_kocani,
    create_cek_senet,
    endorse_cek_senet,
    get_cek_senet_detail,
    get_cek_senet_kpi_summary,
    list_active_cariler,
    list_active_kasa_banka,
    list_cek_kocanlari,
    list_cek_kullanimi_bankalari,
    list_cek_senetler,
    mark_cek_senet_bounced,
    mark_kocan_yaprak_zayi,
    send_to_bank_collection,
    settle_cek_senet,
    toggle_cek_kocani_aktif,
    update_cek_kocani,
)

ceksenet_bp = Blueprint(
    "ceksenet",
    __name__,
    url_prefix="/ceksenet",
    template_folder="templates",
    static_folder="static",
)


def _safe_next_url(default_url: str) -> str:
    nxt = (request.form.get("next_url") or "").strip()
    if nxt.startswith("/") and not nxt.startswith("//"):
        return nxt
    return default_url


def _get_scoped_cek(session, cek_id: int) -> CekSenetler:
    cek = session.get(CekSenetler, cek_id)
    firma_id = get_active_firma_id()
    if cek is None or (firma_id is not None and cek.firma_id != firma_id):
        abort(404)
    return cek


@ceksenet_bp.route("/")
@require_permission("finans", "okuma")
def ceksenet_list():
    q = (request.args.get("q") or "").strip()
    evrak_turu = (request.args.get("evrak_turu") or "").strip().upper()
    yon = (request.args.get("yon") or "").strip().upper()
    durum = (request.args.get("durum") or "").strip().upper()
    cari_id = (request.args.get("cari_id") or "").strip()
    vade_baslangic = (request.args.get("vade_baslangic") or "").strip()
    vade_bitis = (request.args.get("vade_bitis") or "").strip()
    vade_filtre = (request.args.get("vade_filtre") or "").strip().lower()

    firma_id = get_active_firma_id()
    today = date.today()
    due_7 = today + timedelta(days=7)

    with db_session() as s:
        items = list_cek_senetler(
            s,
            q=q,
            evrak_turu=evrak_turu,
            yon=yon,
            durum=durum,
            cari_id=cari_id,
            vade_baslangic=vade_baslangic,
            vade_bitis=vade_bitis,
            vade_filtre=vade_filtre,
            firma_id=firma_id,
        )
        kpi = get_cek_senet_kpi_summary(s, firma_id=firma_id, today=today)
        cariler = list_active_cariler(s)
        hesaplar = list_active_kasa_banka(s, firma_id=firma_id)

        ciro_ids = {c.ciro_cari_id for c in items if c.ciro_cari_id}
        ciro_cari_map = (
            {c.id: c for c in s.scalars(select(Cariler).where(Cariler.id.in_(ciro_ids))).all()}
            if ciro_ids
            else {}
        )

    return render_template(
        "ceksenet/ceksenet_list.html",
        items=items,
        kpi=kpi,
        cariler=cariler,
        hesaplar=hesaplar,
        ciro_cari_map=ciro_cari_map,
        evrak_turleri=CEK_SENET_TURLERI,
        tur_etiketleri=CEK_SENET_TUR_ETIKETLERI,
        yonler=CEK_SENET_YONLERI,
        yon_etiketleri=CEK_SENET_YON_ETIKETLERI,
        durumlar=CEK_SENET_DURUMLARI,
        durum_etiketleri=CEK_SENET_DURUM_ETIKETLERI,
        today=today,
        today_iso=today.isoformat(),
        due_7=due_7,
        filters={
            "q": q,
            "evrak_turu": evrak_turu,
            "yon": yon,
            "durum": durum,
            "cari_id": cari_id,
            "vade_baslangic": vade_baslangic,
            "vade_bitis": vade_bitis,
            "vade_filtre": vade_filtre,
        },
    )


@ceksenet_bp.route("/export")
@require_permission("finans", "okuma")
def ceksenet_export():
    fmt = (request.args.get("format") or "excel").strip().lower()
    q = (request.args.get("q") or "").strip()
    evrak_turu = (request.args.get("evrak_turu") or "").strip().upper()
    yon = (request.args.get("yon") or "").strip().upper()
    durum = (request.args.get("durum") or "").strip().upper()
    cari_id = (request.args.get("cari_id") or "").strip()
    vade_baslangic = (request.args.get("vade_baslangic") or "").strip()
    vade_bitis = (request.args.get("vade_bitis") or "").strip()
    vade_filtre = (request.args.get("vade_filtre") or "").strip().lower()
    firma_id = get_active_firma_id()

    with db_session() as s:
        items = list_cek_senetler(
            s,
            q=q,
            evrak_turu=evrak_turu,
            yon=yon,
            durum=durum,
            cari_id=cari_id,
            vade_baslangic=vade_baslangic,
            vade_bitis=vade_bitis,
            vade_filtre=vade_filtre,
            firma_id=firma_id,
        )
        ciro_ids = {c.ciro_cari_id for c in items if c.ciro_cari_id}
        ciro_map = (
            {c.id: c.unvan for c in s.scalars(select(Cariler).where(Cariler.id.in_(ciro_ids))).all()}
            if ciro_ids
            else {}
        )
        cari_label = None
        if cari_id.isdigit():
            c_obj = s.get(Cariler, int(cari_id))
            cari_label = (
                c_obj.unvan
                if (c_obj and (firma_id is None or c_obj.firma_id in (None, firma_id)))
                else None
            )

        columns = [
            ReportColumn("Portföy No", align="left", weight=12, min_excel_width=18),
            ReportColumn("Tür / Yön", align="left", weight=12, min_excel_width=16),
            ReportColumn("Evrak No", align="left", weight=12, min_excel_width=16),
            ReportColumn("Cari Hesap", align="left", weight=22, min_excel_width=28),
            ReportColumn("Banka / Şube", align="left", weight=16, min_excel_width=22),
            ReportColumn("Vade Tarihi", align="center", weight=10, min_excel_width=13),
            ReportColumn("Tutar", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12, min_excel_width=15),
            ReportColumn("Döviz", align="center", weight=7, min_excel_width=8),
            ReportColumn("Durum", align="center", weight=13, min_excel_width=18),
            ReportColumn("Ciro Edilen", align="left", weight=16, min_excel_width=22),
        ]

        rows = []
        totals_by_pb: dict[str, Decimal] = {}
        for item in items:
            cari_ad = item.kesideci_cari.unvan if item.kesideci_cari else "-"
            banka_txt = " / ".join(p for p in [item.banka_adi, item.sube_adi] if p) or "-"
            ciro_ad = ciro_map.get(item.ciro_cari_id, "-") if item.ciro_cari_id else "-"
            pb = (item.para_birimi or "TRY").upper()
            totals_by_pb[pb] = totals_by_pb.get(pb, Decimal("0.00")) + Decimal(item.tutar or Decimal("0.00"))
            rows.append(
                [
                    item.portfoy_no,
                    f"{item.yon_etiketi} {item.tur_etiketi}",
                    item.belge_no,
                    cari_ad,
                    banka_txt,
                    item.vade_tarihi,
                    Decimal(item.tutar or Decimal("0.00")),
                    pb,
                    item.durum_etiketi,
                    ciro_ad,
                ]
            )

        totals_rows = [
            [f"TOPLAM ({pb})", "", "", f"{len(items)} Evrak", "", "", tot, pb, "", ""]
            for pb, tot in sorted(totals_by_pb.items())
        ]

    filter_summary = build_filter_summary(
        [
            ("Arama", q or None),
            ("Evrak Türü", CEK_SENET_TUR_ETIKETLERI.get(evrak_turu) if evrak_turu else None),
            ("Yön", CEK_SENET_YON_ETIKETLERI.get(yon) if yon else None),
            ("Durum", CEK_SENET_DURUM_ETIKETLERI.get(durum) if durum else None),
            ("Cari", cari_label),
            ("Vade Başlangıç", vade_baslangic or None),
            ("Vade Bitiş", vade_bitis or None),
            ("Vade Filtresi", vade_filtre or None),
        ]
    )

    return send_table_export(
        fmt=fmt,
        filename_prefix="Cek_Senet_Portfoyu",
        title="Çek & Senet Portföy Listesi",
        columns=columns,
        rows=rows,
        totals_rows=totals_rows or None,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@ceksenet_bp.route("/yeni", methods=["GET", "POST"])
@require_permission("finans", "yazma")
def ceksenet_create():
    firma_id = get_active_firma_id()
    user = get_current_user()
    today = date.today()
    form_data: dict[str, str] = {
        "evrak_turu": (request.args.get("evrak_turu") or "CEK").upper(),
        "yon": (request.args.get("yon") or "ALINAN").upper(),
        "kesideci_cari_id": (request.args.get("cari_id") or "").strip(),
        "duzenleme_tarihi": today.isoformat(),
        "vade_tarihi": (today + timedelta(days=30)).isoformat(),
        "para_birimi": "TRY",
        "belge_no": "",
        "tutar": "",
        "uygulanan_kur": "",
        "banka_adi": "",
        "sube_adi": "",
        "kasa_banka_hesap_id": (request.args.get("banka_id") or "").strip(),
        "kocan_id": (request.args.get("kocan_id") or "").strip(),
        "aciklama": "",
    }

    if request.method == "POST":
        form_data = {k: (v or "") for k, v in request.form.items()}
        with db_session() as s:
            cek, errs = create_cek_senet(
                s,
                form_data,
                firma_id=firma_id,
                user_id=user.id if user else None,
            )
            if errs or cek is None:
                for e in errs:
                    flash_error(e)
            else:
                msg_suffix = (
                    "portföye alındı ve cari hesaba işlendi."
                    if cek.yon == "ALINAN"
                    else "verilen evrak olarak kaydedildi ve cari hesaba işlendi."
                )
                flash_success(f"{cek.portfoy_no} ({cek.yon_etiketi} {cek.tur_etiketi}) {msg_suffix}")
                return redirect(url_for("ceksenet.ceksenet_detail", cek_id=cek.id))

    with db_session() as s:
        cariler = list_active_cariler(s)
        cek_bankalari = list_cek_kullanimi_bankalari(s, firma_id=firma_id)
        kocan_stats = list_cek_kocanlari(
            s,
            firma_id=firma_id,
            only_active=True,
            only_with_remaining=True,
        )
        # Eğer URL'den belirli bir kocan_id ile gelindiyse, para_birimi varsayılanını o koçanın dövizi yap
        if request.method == "GET" and form_data.get("kocan_id", "").isdigit():
            target_kid = int(form_data["kocan_id"])
            matched_st = next((st for st in kocan_stats if st["kocan"].id == target_kid), None)
            if matched_st is not None:
                form_data["para_birimi"] = (matched_st["kocan"].para_birimi or "TRY").upper()
                if not form_data.get("kasa_banka_hesap_id"):
                    form_data["kasa_banka_hesap_id"] = str(matched_st["kocan"].kasa_banka_hesap_id)

        banka_options = [
            {
                "id": b.id,
                "hesap_adi": b.hesap_adi,
                "para_birimi": (b.para_birimi or "TRY").upper(),
                "banka_adi": b.banka_adi or "",
                "sube_adi": b.sube_adi or "",
                "label": (
                    f"{b.hesap_adi} ({b.para_birimi})"
                    + (
                        f" — {b.banka_adi}" + (f" / {b.sube_adi}" if b.sube_adi else "")
                        if b.banka_adi
                        else ""
                    )
                ),
            }
            for b in cek_bankalari
        ]
        kocan_options = [
            {
                "id": st["kocan"].id,
                "banka_id": st["kocan"].kasa_banka_hesap_id,
                "kocan_adi": st["kocan"].kocan_adi,
                "para_birimi": (st["kocan"].para_birimi or "TRY").upper(),
                "toplam": st["toplam_yaprak"],
                "kalan": st["kalan_yaprak"],
                "siradaki_no": st["siradaki_yaprak_no"] or "",
                "ilk_no": st["ilk_yaprak_no"],
                "son_no": st["son_yaprak_no"],
            }
            for st in kocan_stats
        ]

    return render_template(
        "ceksenet/ceksenet_form.html",
        form_data=form_data,
        cariler=cariler,
        banka_hesaplari=cek_bankalari,
        banka_options=banka_options,
        kocan_options=kocan_options,
        para_birimleri=PARA_BIRIMLERI,
        evrak_turleri=CEK_SENET_TURLERI,
        tur_etiketleri=CEK_SENET_TUR_ETIKETLERI,
        yonler=CEK_SENET_YONLERI,
        yon_etiketleri=CEK_SENET_YON_ETIKETLERI,
    )


@ceksenet_bp.route("/<int:cek_id>")
@require_permission("finans", "okuma")
def ceksenet_detail(cek_id: int):
    firma_id = get_active_firma_id()
    today = date.today()
    with db_session() as s:
        ctx = get_cek_senet_detail(s, cek_id)
        if ctx is None:
            abort(404)
        cek: CekSenetler = ctx["cek"]
        if firma_id is not None and cek.firma_id != firma_id:
            abort(404)
        cariler = list_active_cariler(s)
        hesaplar = list_active_kasa_banka(s, firma_id=firma_id)

    return render_template(
        "ceksenet/ceksenet_detail.html",
        cek=ctx["cek"],
        ciro_cari=ctx["ciro_cari"],
        kasa_banka=ctx["kasa_banka"],
        ilgili_cari_map=ctx["ilgili_cari_map"],
        ilgili_kb_map=ctx["ilgili_kb_map"],
        durum_etiketleri=CEK_SENET_DURUM_ETIKETLERI,
        cariler=cariler,
        hesaplar=hesaplar,
        today=today,
        today_iso=today.isoformat(),
    )


@ceksenet_bp.route("/<int:cek_id>/bankaya-ver", methods=["POST"])
@require_permission("finans", "yazma")
def ceksenet_bankaya_ver(cek_id: int):
    user = get_current_user()
    raw_kb = (request.form.get("kasa_banka_hesap_id") or "").strip()
    if not raw_kb.isdigit():
        flash_error("Geçerli bir banka hesabı seçiniz.")
        return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))

    with db_session() as s:
        cek = _get_scoped_cek(s, cek_id)
        ok, errs = send_to_bank_collection(
            s,
            cek,
            kasa_banka_hesap_id=int(raw_kb),
            tarih_raw=request.form.get("tarih") or "",
            aciklama=request.form.get("aciklama") or "",
            user_id=user.id if user else None,
        )
        if ok:
            flash_success(f"{cek.portfoy_no} bankaya tahsile verildi.")
        else:
            for e in errs:
                flash_error(e)

    return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))


@ceksenet_bp.route("/<int:cek_id>/tahsil-ode", methods=["POST"])
@require_permission("finans", "yazma")
def ceksenet_tahsil_ode(cek_id: int):
    user = get_current_user()
    raw_kb = (request.form.get("kasa_banka_hesap_id") or "").strip()
    if not raw_kb.isdigit():
        flash_error("Geçerli bir Kasa veya Banka hesabı seçiniz.")
        return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))

    with db_session() as s:
        cek = _get_scoped_cek(s, cek_id)
        was_alinan = cek.yon == "ALINAN"
        ok, errs = settle_cek_senet(
            s,
            cek,
            kasa_banka_hesap_id=int(raw_kb),
            tarih_raw=request.form.get("tarih") or "",
            aciklama=request.form.get("aciklama") or "",
            user_id=user.id if user else None,
        )
        if ok:
            msg = (
                f"{cek.portfoy_no} tahsil edildi ve seçilen Kasa/Banka hesabına işlendi."
                if was_alinan
                else f"{cek.portfoy_no} ödendi ve seçilen Kasa/Banka hesabından düşüldü."
            )
            flash_success(msg)
        else:
            for e in errs:
                flash_error(e)

    return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))


@ceksenet_bp.route("/<int:cek_id>/ciro", methods=["POST"])
@require_permission("finans", "yazma")
def ceksenet_ciro(cek_id: int):
    user = get_current_user()
    raw_ciro = (request.form.get("ciro_cari_id") or "").strip()
    if not raw_ciro.isdigit():
        flash_error("Ciro edilecek tedarikçi carisini seçiniz.")
        return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))

    with db_session() as s:
        cek = _get_scoped_cek(s, cek_id)
        ok, errs = endorse_cek_senet(
            s,
            cek,
            ciro_cari_id=int(raw_ciro),
            tarih_raw=request.form.get("tarih") or "",
            aciklama=request.form.get("aciklama") or "",
            user_id=user.id if user else None,
        )
        if ok:
            flash_success(f"{cek.portfoy_no} tedarikçiye ciro edildi ve tedarikçi carisine BORÇ işlendi.")
        else:
            for e in errs:
                flash_error(e)

    return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))


@ceksenet_bp.route("/<int:cek_id>/karsiliksiz", methods=["POST"])
@require_permission("finans", "yazma")
def ceksenet_karsiliksiz(cek_id: int):
    user = get_current_user()
    with db_session() as s:
        cek = _get_scoped_cek(s, cek_id)
        was_endorsed = cek.durum == "CIRO_EDILDI"
        ok, errs = mark_cek_senet_bounced(
            s,
            cek,
            gerekce=request.form.get("gerekce") or "",
            tarih_raw=request.form.get("tarih") or "",
            user_id=user.id if user else None,
        )
        if ok:
            ek = " Ciro edilen tedarikçi bakiyesi de ALACAK kaydıyla geri yüklendi." if was_endorsed else ""
            flash_success(
                f"{cek.portfoy_no} KARŞILIKSIZ işaretlendi; müşterinin carisine BORÇ kaydı açıldı.{ek}"
            )
        else:
            for e in errs:
                flash_error(e)

    return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))


@ceksenet_bp.route("/<int:cek_id>/iptal-iade", methods=["POST"])
@require_permission("finans", "yazma")
def ceksenet_iptal_iade(cek_id: int):
    user = get_current_user()
    with db_session() as s:
        cek = _get_scoped_cek(s, cek_id)
        hedef = request.form.get("hedef_durum") or "IADE_EDILDI"
        ok, errs = cancel_or_return_cek_senet(
            s,
            cek,
            hedef_durum=hedef,
            gerekce=request.form.get("gerekce") or "",
            tarih_raw=request.form.get("tarih") or "",
            user_id=user.id if user else None,
        )
        if ok:
            flash_success(f"{cek.portfoy_no} {cek.durum_etiketi} olarak işlendi ve cari hareketi geri alındı.")
        else:
            for e in errs:
                flash_error(e)

    return redirect(_safe_next_url(url_for("ceksenet.ceksenet_detail", cek_id=cek_id)))


# ============================================================================
# ÇEK KOÇANLARI (ÇEK DEFTERLERİ) YÖNETİMİ
# ============================================================================


def _get_scoped_kocan(session, kocan_id: int) -> CekKocanlari:
    kocan = session.get(CekKocanlari, kocan_id)
    firma_id = get_active_firma_id()
    if kocan is None or (firma_id is not None and kocan.firma_id != firma_id):
        abort(404)
    return kocan


@ceksenet_bp.route("/kocanlar", methods=["GET", "POST"])
@require_permission("finans", "okuma")
def kocanlar_list():
    firma_id = get_active_firma_id()
    user = get_current_user()
    today = date.today()
    form_data: dict[str, str] = {
        "kasa_banka_hesap_id": "",
        "kocan_adi": "",
        "para_birimi": "TRY",
        "seri_oneki": "",
        "baslangic_no": "",
        "yaprak_sayisi": "25",
        "teslim_alma_tarihi": today.isoformat(),
        "aciklama": "",
    }

    if request.method == "POST":
        from core.auth import can_write

        if not can_write("finans"):
            abort(403)
        form_data = {k: (v or "") for k, v in request.form.items()}
        with db_session() as s:
            kocan, errs = create_cek_kocani(
                s,
                form_data,
                firma_id=firma_id,
                user_id=user.id if user else None,
            )
            if errs or kocan is None:
                for e in errs:
                    flash_error(e)
            else:
                flash_success(f"'{kocan.kocan_adi}' çek koçanı ({kocan.yaprak_sayisi} yaprak) tanımlandı.")
                return redirect(url_for("ceksenet.kocanlar_list"))

    with db_session() as s:
        kocan_list = list_cek_kocanlari(s, firma_id=firma_id)
        cek_bankalari = list_cek_kullanimi_bankalari(s, firma_id=firma_id)

    return render_template(
        "ceksenet/kocanlar_list.html",
        kocan_list=kocan_list,
        cek_bankalari=cek_bankalari,
        para_birimleri=PARA_BIRIMLERI,
        form_data=form_data,
        today_iso=today.isoformat(),
    )


@ceksenet_bp.route("/kocanlar/<int:kocan_id>/duzenle", methods=["POST"])
@require_permission("finans", "yazma")
def kocan_edit(kocan_id: int):
    with db_session() as s:
        kocan = _get_scoped_kocan(s, kocan_id)
        updated, errs = update_cek_kocani(s, kocan, request.form.to_dict())
        if errs or updated is None:
            for e in errs:
                flash_error(e)
        else:
            flash_success(f"'{updated.kocan_adi}' [{updated.para_birimi}] koçanı güncellendi.")
    return redirect(_safe_next_url(url_for("ceksenet.kocanlar_list")))


@ceksenet_bp.route("/kocanlar/<int:kocan_id>")
@require_permission("finans", "okuma")
def kocan_detail(kocan_id: int):
    today = date.today()
    with db_session() as s:
        kocan = _get_scoped_kocan(s, kocan_id)
        _ = kocan.banka_hesap
        stats = compute_kocan_stats(s, kocan)

    return render_template(
        "ceksenet/kocan_detail.html",
        stats=stats,
        kocan=stats["kocan"],
        today_iso=today.isoformat(),
    )


@ceksenet_bp.route("/kocanlar/<int:kocan_id>/zayi", methods=["POST"])
@require_permission("finans", "yazma")
def kocan_yaprak_zayi(kocan_id: int):
    user = get_current_user()
    with db_session() as s:
        kocan = _get_scoped_kocan(s, kocan_id)
        ok, errs = mark_kocan_yaprak_zayi(
            s,
            kocan,
            yaprak_no=request.form.get("yaprak_no") or "",
            gerekce=request.form.get("gerekce") or "",
            tarih_raw=request.form.get("tarih") or "",
            user_id=user.id if user else None,
        )
        if ok:
            flash_success(f"Yaprak '{request.form.get('yaprak_no')}' Zayi / İptal olarak işaretlendi.")
        else:
            for e in errs:
                flash_error(e)
    return redirect(url_for("ceksenet.kocan_detail", kocan_id=kocan_id))


@ceksenet_bp.route("/kocanlar/<int:kocan_id>/durum", methods=["POST"])
@require_permission("finans", "yazma")
def kocan_toggle_aktif(kocan_id: int):
    with db_session() as s:
        kocan = _get_scoped_kocan(s, kocan_id)
        ok, err = toggle_cek_kocani_aktif(s, kocan)
        if ok:
            flash_success(f"'{kocan.kocan_adi}' koçanı {'AKTİF' if kocan.aktif else 'PASİF'} yapıldı.")
        else:
            flash_error(err or "Koçan durumu güncellenemedi.")
    return redirect(_safe_next_url(url_for("ceksenet.kocanlar_list")))
