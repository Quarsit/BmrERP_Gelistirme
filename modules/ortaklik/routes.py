"""İş Ortaklıkları Blueprint rotaları (/ortaklik, /ortaklik/<id>/ekstre, /api/ortaklik/...)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from functools import wraps
from typing import Any

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select

from core.auth import (
    can_access_card,
    can_edit_stock_cost,
    can_view_stock_cost,
    can_write,
    get_active_firma_id,
    get_current_user,
)
from core.database import get_db
from core.i18n_docs import resolve_doc_lang
from core.models import Cariler
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.utils import flash_error, flash_success, format_rate, format_tr_date, format_tr_number
from modules.ortaklik import services
from modules.ortaklik.models import (
    ANAPARA_YONTEMLERI,
    ORTAKLIK_DOVIZLERI,
    ORTAKLIK_DURUMLARI,
    VERGI_DURUMLARI,
    VERGI_MATRAH_TIPLERI,
    Ortakliklar,
)

ortaklik_bp = Blueprint(
    "ortaklik",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/ortaklik/static",
)


def _can_read_ortaklik() -> bool:
    """Fail-Closed: Hem İş Ortaklıkları hem Kârlılık Analizi okuma yetkisi zorunludur."""
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True
    return (
        can_access_card("ortakliklar")
        and can_access_card("karlilik-analizi")
        and can_view_stock_cost()
    )


def _can_write_ortaklik() -> bool:
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True
    return _can_read_ortaklik() and (can_edit_stock_cost() or can_write("raporlar"))


def _can_post_cari() -> bool:
    user = get_current_user()
    if user is None or not user.aktif:
        return False
    if user.sistem_yoneticisi:
        return True
    return _can_write_ortaklik() and (can_write("master_data") or can_write("finans"))


def _require_ortaklik(action: str = "okuma", *, api: bool = False):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            if action == "cari":
                allowed = _can_post_cari()
            elif action == "yazma":
                allowed = _can_write_ortaklik()
            else:
                allowed = _can_read_ortaklik()
            if not allowed:
                if api:
                    return jsonify({"error": "Bu işlem için yetkiniz bulunmuyor."}), 403
                return (
                    render_template(
                        "403.html",
                        required_module="ortakliklar",
                        required_action=action,
                    ),
                    403,
                )
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def _fmt_dec(val: Decimal | None) -> str:
    if val is None:
        return "0,00"
    return format_tr_number(val, 2)


def _serialize_ortaklik_detail(ortaklik: Ortakliklar, hesap: dict[str, Any]) -> dict[str, Any]:
    return {
        "ortaklik": {
            "id": ortaklik.id,
            "ad": ortaklik.ad,
            "ortak_cari_id": ortaklik.ortak_cari_id,
            "ortak_ad": ortaklik.ortak_ad or "",
            "ortak_gorunen_ad": ortaklik.ortak_gorunen_ad,
            "bizim_pay": str(ortaklik.bizim_pay),
            "ortak_pay": str(ortaklik.ortak_pay),
            "doviz": ortaklik.doviz,
            "anapara_yontemi": ortaklik.anapara_yontemi,
            "durum": ortaklik.durum,
            "baslangic": ortaklik.baslangic.isoformat() if ortaklik.baslangic else "",
            "bitis": ortaklik.bitis.isoformat() if ortaklik.bitis else "",
            "aciklama": ortaklik.aciklama or "",
        },
        "hesap": {
            "doviz": hesap["doviz"],
            "anapara_yontemi": hesap["anapara_yontemi"],
            "ciro": str(hesap["ciro"]),
            "ciro_tr": _fmt_dec(hesap["ciro"]),
            "maliyet": str(hesap["maliyet"]),
            "maliyet_tr": _fmt_dec(hesap["maliyet"]),
            "brut_kar": str(hesap["brut_kar"]),
            "brut_kar_tr": _fmt_dec(hesap["brut_kar"]),
            "toplam_vergi": str(hesap["toplam_vergi"]),
            "toplam_vergi_tr": _fmt_dec(hesap["toplam_vergi"]),
            "net_kar": str(hesap["net_kar"]),
            "net_kar_tr": _fmt_dec(hesap["net_kar"]),
            "bizim_pay": str(hesap["bizim_pay"]),
            "ortak_pay": str(hesap["ortak_pay"]),
            "bizim_kar_payi": str(hesap["bizim_kar_payi"]),
            "bizim_kar_payi_tr": _fmt_dec(hesap["bizim_kar_payi"]),
            "ortak_kar_payi": str(hesap["ortak_kar_payi"]),
            "ortak_kar_payi_tr": _fmt_dec(hesap["ortak_kar_payi"]),
            "biz_kalan_anapara": str(hesap["biz_kalan_anapara"]),
            "biz_kalan_anapara_tr": _fmt_dec(hesap["biz_kalan_anapara"]),
            "ortak_kalan_anapara": str(hesap["ortak_kalan_anapara"]),
            "ortak_kalan_anapara_tr": _fmt_dec(hesap["ortak_kalan_anapara"]),
            "biz_odenecek": str(hesap["biz_odenecek"]),
            "biz_odenecek_tr": _fmt_dec(hesap["biz_odenecek"]),
            "ortak_odenecek": str(hesap["ortak_odenecek"]),
            "ortak_odenecek_tr": _fmt_dec(hesap["ortak_odenecek"]),
            "biz_dagitilan": str(hesap["biz_dagitilan"]),
            "biz_dagitilan_tr": _fmt_dec(hesap["biz_dagitilan"]),
            "ortak_dagitilan": str(hesap["ortak_dagitilan"]),
            "ortak_dagitilan_tr": _fmt_dec(hesap["ortak_dagitilan"]),
            "biz_bakiye": str(hesap["biz_bakiye"]),
            "biz_bakiye_tr": _fmt_dec(hesap["biz_bakiye"]),
            "ortak_bakiye": str(hesap["ortak_bakiye"]),
            "ortak_bakiye_tr": _fmt_dec(hesap["ortak_bakiye"]),
            "is_sayisi": hesap["is_sayisi"],
            "uyarilar": hesap["uyarilar"],
            "isler": [
                {
                    "id": j["id"],
                    "kaynak_tip": j["kaynak_tip"],
                    "kaynak_id": j["kaynak_id"],
                    "kod": j["kod"],
                    "aciklama": j["aciklama"],
                    "durum": j["durum"],
                    "ciro": str(j["ciro"]),
                    "ciro_tr": _fmt_dec(j["ciro"]),
                    "maliyet": str(j["maliyet"]),
                    "maliyet_tr": _fmt_dec(j["maliyet"]),
                    "brut_kar": str(j["brut_kar"]),
                    "brut_kar_tr": _fmt_dec(j["brut_kar"]),
                }
                for j in hesap["isler"]
            ],
            "sermayeler": [
                {
                    "id": s["id"],
                    "taraf": s["taraf"],
                    "yon": s["yon"],
                    "tutar": str(s["tutar"]),
                    "tutar_tr": _fmt_dec(s["tutar"]),
                    "doviz": s["doviz"],
                    "kur": str(s["kur"]),
                    "kur_tr": format_rate(s["kur"]),
                    "cevrilen_tutar": str(s["cevrilen_tutar"]),
                    "cevrilen_tutar_tr": _fmt_dec(s["cevrilen_tutar"]),
                    "tarih": s["tarih"].isoformat() if s["tarih"] else "",
                    "tarih_tr": format_tr_date(s["tarih"]) if s["tarih"] else "",
                    "kaynak_tip": s["kaynak_tip"],
                    "maliyet_kalem_id": s["maliyet_kalem_id"],
                    "aciklama": s["aciklama"],
                }
                for s in hesap["sermayeler"]
            ],
            "vergiler": [
                {
                    "id": v["id"],
                    "ad": v["ad"],
                    "matrah_tipi": v["matrah_tipi"],
                    "oran": str(v["oran"]) if v["oran"] is not None else "",
                    "tutar": str(v["tutar"]) if v["tutar"] is not None else "",
                    "durum": v["durum"],
                    "odeme_tarihi": v["odeme_tarihi"].isoformat() if v["odeme_tarihi"] else "",
                    "hesaplanan": str(v["hesaplanan"]),
                    "hesaplanan_tr": _fmt_dec(v["hesaplanan"]),
                    "aciklama": v["aciklama"],
                }
                for v in hesap["vergiler"]
            ],
            "dagitimlar": [
                {
                    "id": d["id"],
                    "taraf": d["taraf"],
                    "tutar": str(d["tutar"]),
                    "tutar_tr": _fmt_dec(d["tutar"]),
                    "doviz": d["doviz"],
                    "kur": str(d["kur"]),
                    "kur_tr": format_rate(d["kur"]),
                    "cevrilen_tutar": str(d["cevrilen_tutar"]),
                    "cevrilen_tutar_tr": _fmt_dec(d["cevrilen_tutar"]),
                    "tarih": d["tarih"].isoformat() if d["tarih"] else "",
                    "tarih_tr": format_tr_date(d["tarih"]) if d["tarih"] else "",
                    "aciklama": d["aciklama"],
                    "cari_hareket_id": d["cari_hareket_id"],
                }
                for d in hesap["dagitimlar"]
            ],
        },
    }


def _get_payload() -> dict[str, Any]:
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


# ============================================================================
# 1. HTML EKRANLARI (/ortaklik, /ortaklik/export, /ortaklik/<id>/ekstre)
# ============================================================================


@ortaklik_bp.route("/ortaklik")
@_require_ortaklik("okuma")
def index():
    db = get_db()
    firma_id = get_active_firma_id()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "doviz": request.args.get("doviz", "").strip().upper(),
    }
    items = services.list_ortakliklar(db, firma_id=firma_id, **filters)
    cari_stmt = select(Cariler).where(Cariler.aktif.is_(True)).order_by(Cariler.unvan.asc())
    if firma_id is not None:
        cari_stmt = cari_stmt.where(Cariler.firma_id == firma_id)
    cariler = list(db.scalars(cari_stmt).all())
    return render_template(
        "ortaklik/index.html",
        items=items,
        filters=filters,
        cariler=cariler,
        dovizler=ORTAKLIK_DOVIZLERI,
        durumlar=ORTAKLIK_DURUMLARI,
        anapara_yontemleri=ANAPARA_YONTEMLERI,
        vergi_matrah_tipleri=VERGI_MATRAH_TIPLERI,
        vergi_durumlari=VERGI_DURUMLARI,
        can_write_ortaklik=_can_write_ortaklik(),
        can_post_cari=_can_post_cari(),
        today_iso=date.today().isoformat(),
    )


@ortaklik_bp.route("/ortaklik/export")
@_require_ortaklik("okuma")
def export_excel():
    db = get_db()
    firma_id = get_active_firma_id()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = {
        "q": request.args.get("q", "").strip(),
        "durum": request.args.get("durum", "").strip(),
        "doviz": request.args.get("doviz", "").strip().upper(),
    }
    items = services.list_ortakliklar(db, firma_id=firma_id, **filters)
    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Durum", filters["durum"]),
            ("Döviz", filters["doviz"]),
        ]
    )
    columns = [
        ReportColumn("Ortaklık Adı", align="left", weight=18),
        ReportColumn("Ortak", align="left", weight=16),
        ReportColumn("Durum", align="center", weight=8),
        ReportColumn("Döviz", align="center", weight=6),
        ReportColumn("Pay (%)", align="center", weight=10),
        ReportColumn("Bağlı İş", align="right", weight=7),
        ReportColumn("Ciro", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Maliyet", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Net Kâr", align="right", num_format="#,##0.00", pdf_decimals=2, weight=11),
        ReportColumn("Ortak Bakiyesi", align="right", num_format="#,##0.00", pdf_decimals=2, weight=12),
    ]
    rows: list[list[object]] = []
    for entry in items:
        o = entry["ortaklik"]
        h = entry["hesap"]
        rows.append(
            [
                o.ad,
                o.ortak_gorunen_ad,
                o.durum,
                o.doviz,
                f"{format_tr_number(o.bizim_pay, 0)} / {format_tr_number(o.ortak_pay, 0)}",
                h["is_sayisi"],
                h["ciro"],
                h["maliyet"],
                h["net_kar"],
                h["ortak_bakiye"],
            ]
        )

    return send_table_export(
        fmt=fmt,
        filename_prefix="is_ortakliklari",
        title="İŞ ORTAKLIKLARI ÖZET RAPORU",
        columns=columns,
        rows=rows,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@ortaklik_bp.route("/ortaklik/<int:ortaklik_id>/ekstre", methods=["GET", "POST"])
@_require_ortaklik("okuma")
def ekstre(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ortaklik = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ortaklik is None:
        abort(404)

    if request.method == "POST":
        if not _can_write_ortaklik():
            return render_template("403.html", required_module="ortakliklar", required_action="yazma"), 403
        yeni_yontem = (request.form.get("anapara_yontemi") or "").strip().lower()
        if yeni_yontem in ("ayri", "once_iade"):
            _, errs = services.save_ortaklik(
                db,
                {
                    "ad": ortaklik.ad,
                    "ortak_cari_id": str(ortaklik.ortak_cari_id or ""),
                    "ortak_ad": ortaklik.ortak_ad or "",
                    "bizim_pay": str(ortaklik.bizim_pay),
                    "ortak_pay": str(ortaklik.ortak_pay),
                    "doviz": ortaklik.doviz,
                    "anapara_yontemi": yeni_yontem,
                    "durum": ortaklik.durum,
                    "baslangic": ortaklik.baslangic.isoformat(),
                    "bitis": ortaklik.bitis.isoformat() if ortaklik.bitis else "",
                    "aciklama": ortaklik.aciklama or "",
                },
                firma_id=ortaklik.firma_id,
                instance=ortaklik,
            )
            if errs:
                for e in errs:
                    flash_error(e)
            else:
                flash_success("Anapara yöntemi güncellendi ve ortaklığa kaydedildi.")
        return redirect(url_for("ortaklik.ekstre", ortaklik_id=ortaklik.id))

    hesap = services.ortaklik_hesap(db, ortaklik)
    doc_lang = resolve_doc_lang(ortaklik.ortak_cari, request.args.get("lang"))
    return render_template(
        "ortaklik/ekstre.html",
        ortaklik=ortaklik,
        hesap=hesap,
        anapara_yontemleri=ANAPARA_YONTEMLERI,
        can_write_ortaklik=_can_write_ortaklik(),
        today=date.today(),
        doc_lang=doc_lang,
    )


# ============================================================================
# 2. JSON API ROTALARI (/api/ortaklik/...)
# ============================================================================


@ortaklik_bp.route("/api/ortaklik", methods=["GET"])
@_require_ortaklik("okuma", api=True)
def api_list():
    db = get_db()
    firma_id = get_active_firma_id()
    items = services.list_ortakliklar(
        db,
        firma_id=firma_id,
        q=request.args.get("q", "").strip(),
        durum=request.args.get("durum", "").strip(),
        doviz=request.args.get("doviz", "").strip().upper(),
    )
    return jsonify(
        {
            "items": [
                _serialize_ortaklik_detail(entry["ortaklik"], entry["hesap"])
                for entry in items
            ]
        }
    )


@ortaklik_bp.route("/api/ortaklik", methods=["POST"])
@_require_ortaklik("yazma", api=True)
def api_create():
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    if firma_id is None:
        return jsonify({"error": "Aktif firma seçili değil."}), 400
    ort, errs = services.save_ortaklik(
        db,
        _get_payload(),
        firma_id=firma_id,
        user_id=user.id if user else None,
    )
    if errs or ort is None:
        return jsonify({"error": " ".join(errs), "errors": errs}), 400
    loaded = services.get_ortaklik_for_company(db, ort.id, firma_id)
    assert loaded is not None
    return jsonify(_serialize_ortaklik_detail(loaded, services.ortaklik_hesap(db, loaded))), 201


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>", methods=["GET"])
@_require_ortaklik("okuma", api=True)
def api_detail(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    hesap = services.ortaklik_hesap(db, ort)
    payload = _serialize_ortaklik_detail(ort, hesap)
    payload["aday_maliyetler"] = services.list_selectable_cost_items(db, firma_id=ort.firma_id)
    return jsonify(payload)


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>", methods=["PUT", "PATCH", "POST"])
@_require_ortaklik("yazma", api=True)
def api_update(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404

    incoming = _get_payload()
    merged = {
        "ad": incoming.get("ad", ort.ad),
        "ortak_cari_id": incoming.get("ortak_cari_id", str(ort.ortak_cari_id or "")),
        "ortak_ad": incoming.get("ortak_ad", ort.ortak_ad or ""),
        "bizim_pay": incoming.get("bizim_pay", str(ort.bizim_pay)),
        "ortak_pay": incoming.get("ortak_pay", str(ort.ortak_pay)),
        "doviz": incoming.get("doviz", ort.doviz),
        "anapara_yontemi": incoming.get("anapara_yontemi", ort.anapara_yontemi),
        "durum": incoming.get("durum", ort.durum),
        "baslangic": incoming.get("baslangic", ort.baslangic.isoformat() if ort.baslangic else ""),
        "bitis": incoming.get("bitis", ort.bitis.isoformat() if ort.bitis else ""),
        "aciklama": incoming.get("aciklama", ort.aciklama or ""),
    }
    updated, errs = services.save_ortaklik(db, merged, firma_id=ort.firma_id, instance=ort)
    if errs or updated is None:
        return jsonify({"error": " ".join(errs), "errors": errs}), 400
    reloaded = services.get_ortaklik_for_company(db, updated.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>", methods=["DELETE"])
@_require_ortaklik("yazma", api=True)
def api_delete(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    ok, msg, status = services.delete_ortaklik(db, ort)
    if not ok:
        return jsonify({"error": msg}), status
    return jsonify({"message": msg}), status


@ortaklik_bp.route("/api/ortaklik/aday-isler", methods=["GET"])
@_require_ortaklik("okuma", api=True)
def api_linkable_jobs():
    db = get_db()
    firma_id = get_active_firma_id()
    if firma_id is None:
        return jsonify({"items": []})
    tab = request.args.get("tab", "SIPARIS").strip().upper()
    q = request.args.get("q", "").strip()
    return jsonify({"items": services.list_linkable_jobs(db, firma_id=firma_id, tab=tab, q=q)})


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/is", methods=["POST"])
@_require_ortaklik("yazma", api=True)
def api_link_jobs(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404

    payload = _get_payload()
    items = payload.get("items")
    if items is None and payload.get("kaynak_tip") and payload.get("kaynak_id"):
        items = [{"kaynak_tip": payload["kaynak_tip"], "kaynak_id": payload["kaynak_id"]}]
    if not isinstance(items, list):
        return jsonify({"error": "Geçerli bir iş listesi gönderiniz."}), 400

    created, problems, status = services.link_jobs_atomic(db, ort, items)
    if problems:
        return jsonify({"error": "Bazı seçili işler bağlanamadı.", "sorunlular": problems}), status
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded))), 201


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/is/<int:is_id>", methods=["DELETE"])
@_require_ortaklik("yazma", api=True)
def api_unlink_job(ortaklik_id: int, is_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    ok, msg = services.unlink_job(db, ort, is_id)
    if not ok:
        return jsonify({"error": msg}), 404
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/sermaye", methods=["POST"])
@_require_ortaklik("yazma", api=True)
def api_add_sermaye(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    rec, err, status = services.add_sermaye(db, ort, _get_payload())
    if err or rec is None:
        return jsonify({"error": err}), status
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded))), 201


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/sermaye/<int:sermaye_id>", methods=["DELETE"])
@_require_ortaklik("yazma", api=True)
def api_delete_sermaye(ortaklik_id: int, sermaye_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    ok, msg = services.delete_sermaye(db, ort, sermaye_id)
    if not ok:
        return jsonify({"error": msg}), 404
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/vergi", methods=["POST"])
@_require_ortaklik("yazma", api=True)
def api_add_vergi(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    rec, err = services.add_vergi(db, ort, _get_payload())
    if err or rec is None:
        return jsonify({"error": err}), 400
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded))), 201


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/vergi/<int:vergi_id>", methods=["PATCH", "POST"])
@_require_ortaklik("yazma", api=True)
def api_update_vergi_durum(ortaklik_id: int, vergi_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    durum = str(_get_payload().get("durum") or "").strip().lower()
    ok, msg = services.update_vergi_durum(db, ort, vergi_id, durum)
    if not ok:
        return jsonify({"error": msg}), 400
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/vergi/<int:vergi_id>", methods=["DELETE"])
@_require_ortaklik("yazma", api=True)
def api_delete_vergi(ortaklik_id: int, vergi_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    ok, msg = services.delete_vergi(db, ort, vergi_id)
    if not ok:
        return jsonify({"error": msg}), 404
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/dagitim", methods=["POST"])
@_require_ortaklik("yazma", api=True)
def api_add_dagitim(ortaklik_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    rec, err, status = services.add_dagitim(db, ort, _get_payload())
    if err or rec is None:
        return jsonify({"error": err}), status
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded))), 201


@ortaklik_bp.route("/api/ortaklik/<int:ortaklik_id>/dagitim/<int:dagitim_id>", methods=["DELETE"])
@_require_ortaklik("yazma", api=True)
def api_delete_dagitim(ortaklik_id: int, dagitim_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    ok, msg, status = services.delete_dagitim(db, ort, dagitim_id)
    if not ok:
        return jsonify({"error": msg}), status
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))


@ortaklik_bp.route(
    "/api/ortaklik/<int:ortaklik_id>/dagitim/<int:dagitim_id>/cariye-isle",
    methods=["POST"],
)
@_require_ortaklik("cari", api=True)
def api_post_dagitim_cari(ortaklik_id: int, dagitim_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    user = get_current_user()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    ok, msg, status = services.post_dagitim_to_cari(
        db, ort, dagitim_id, user_id=user.id if user else None
    )
    if not ok:
        return jsonify({"error": msg}), status
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))


@ortaklik_bp.route(
    "/api/ortaklik/<int:ortaklik_id>/dagitim/<int:dagitim_id>/cari-geri-al",
    methods=["POST"],
)
@_require_ortaklik("cari", api=True)
def api_revert_dagitim_cari(ortaklik_id: int, dagitim_id: int):
    db = get_db()
    firma_id = get_active_firma_id()
    ort = services.get_ortaklik_for_company(db, ortaklik_id, firma_id)
    if ort is None:
        return jsonify({"error": "Ortaklık bulunamadı."}), 404
    ok, msg, status = services.revert_dagitim_from_cari(db, ort, dagitim_id)
    if not ok:
        return jsonify({"error": msg}), status
    reloaded = services.get_ortaklik_for_company(db, ort.id, ort.firma_id)
    assert reloaded is not None
    return jsonify(_serialize_ortaklik_detail(reloaded, services.ortaklik_hesap(db, reloaded)))
