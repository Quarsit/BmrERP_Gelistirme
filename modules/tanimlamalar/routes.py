"""Merkezi Tanımlamalar Flask Blueprint rotaları (/tanimlamalar/)."""

from __future__ import annotations

from functools import wraps
from typing import Any

from flask import Blueprint, redirect, render_template, request, url_for

from core.auth import (
    can_manage_system,
    can_read,
    can_write,
    get_active_firma_id,
    get_current_user,
    verify_record_company,
)
from core.database import get_db
from core.i18n_docs import get_active_countries
from core.models import (
    DEPO_TIPLERI,
    Depolar,
    Firmalar,
    GtipKodu,
    KdvOranlari,
    Liman,
    OdemeSekilleri,
    TasCinsleri,
    TeslimSekilleri,
    TevkifatOranlari,
    YuzeyIslemleri,
)
from core.utils import flash_error, flash_success, flash_warning, generate_next_code
from modules.tanimlamalar.services import (
    TANIM_SEKME_KODLARI,
    TANIM_SEKMELERI,
    add_recommended_gtip_codes,
    delete_tanim_item,
    list_active_cariler_for_tanim,
    list_depolar_for_tanim,
    list_firmalar_for_tanim,
    list_gtip_kodlari,
    list_kdv_oranlari,
    list_limanlar,
    list_odeme_sekilleri,
    list_tas_cinsleri,
    list_teslim_sekilleri,
    list_tevkifat_oranlari,
    list_yuzey_islemleri,
    save_depo_tanim,
    save_firma_kisa_kod,
    save_gtip_kodu,
    save_kdv_orani,
    save_liman,
    save_odeme_sekli,
    save_tas_cinsi,
    save_teslim_sekli,
    save_tevkifat_orani,
    save_yuzey_islemi,
    toggle_tanim_status,
)

tanimlamalar_bp = Blueprint(
    "tanimlamalar",
    __name__,
    url_prefix="/tanimlamalar",
    template_folder="templates",
)


def _can_read_tanimlamalar() -> bool:
    return can_manage_system() or can_read("master_data")


def _can_write_tanimlamalar() -> bool:
    return can_manage_system() or can_write("master_data")


def _require_tanimlamalar(action: str = "okuma"):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any):
            allowed = _can_write_tanimlamalar() if action == "yazma" else _can_read_tanimlamalar()
            if not allowed:
                return (
                    render_template(
                        "403.html",
                        required_module="master_data",
                        required_action=action,
                    ),
                    403,
                )
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def _is_own_firma_record(firma_record: Firmalar) -> bool:
    """Firma kaydının aktif oturumdaki firmaya ait olduğunu (veya sistem yöneticisi olduğunu) doğrular."""
    user = get_current_user()
    if user is not None and user.aktif and user.sistem_yoneticisi:
        return True
    active_firma_id = get_active_firma_id()
    return active_firma_id is not None and firma_record.id == active_firma_id


def _get_tab_model(tab: str):
    return {
        "kdv": KdvOranlari,
        "tevkifat": TevkifatOranlari,
        "tas-cinsleri": TasCinsleri,
        "yuzey-islemleri": YuzeyIslemleri,
        "teslim-sekilleri": TeslimSekilleri,
        "odeme-sekilleri": OdemeSekilleri,
        "limanlar": Liman,
        "gtip-kodlari": GtipKodu,
        "depolar": Depolar,
        "firma-kisaltmalari": Firmalar,
    }.get(tab)


@tanimlamalar_bp.route("/")
@_require_tanimlamalar("okuma")
def index():
    db = get_db()
    active_tab = request.args.get("tab", "kdv").strip().lower()
    if active_tab not in TANIM_SEKME_KODLARI:
        active_tab = "kdv"

    edit_id_raw = request.args.get("edit_id", "").strip()
    edit_record = None
    if edit_id_raw.isdigit() and _can_write_tanimlamalar():
        model_cls = _get_tab_model(active_tab)
        if model_cls is not None:
            candidate = db.get(model_cls, int(edit_id_raw))
            if candidate is not None:
                if active_tab == "depolar" and not verify_record_company(candidate):
                    candidate = None
                elif active_tab == "firma-kisaltmalari" and not _is_own_firma_record(candidate):
                    return (
                        render_template(
                            "403.html",
                            required_module="master_data",
                            required_action="yazma",
                        ),
                        403,
                    )
                edit_record = candidate

    records_map = {
        "kdv": list_kdv_oranlari(db),
        "tevkifat": list_tevkifat_oranlari(db),
        "tas-cinsleri": list_tas_cinsleri(db),
        "yuzey-islemleri": list_yuzey_islemleri(db),
        "teslim-sekilleri": list_teslim_sekilleri(db),
        "odeme-sekilleri": list_odeme_sekilleri(db),
        "limanlar": list_limanlar(db),
        "gtip-kodlari": list_gtip_kodlari(db),
        "depolar": list_depolar_for_tanim(db),
        "firma-kisaltmalari": list_firmalar_for_tanim(db),
    }

    suggested_depo_code = (
        generate_next_code(db, Depolar, "depo_kodu", "DEP", width=2)
        if active_tab == "depolar" and edit_record is None
        else ""
    )
    cariler = list_active_cariler_for_tanim(db) if active_tab == "depolar" else []
    ulkeler = get_active_countries(db) if active_tab == "limanlar" else []

    return render_template(
        "tanimlamalar/index.html",
        tabs=TANIM_SEKMELERI,
        active_tab=active_tab,
        records=records_map[active_tab],
        counts={k: len(v) for k, v in records_map.items()},
        edit_record=edit_record,
        can_edit=_can_write_tanimlamalar(),
        depo_tipleri=DEPO_TIPLERI,
        cariler=cariler,
        ulkeler=ulkeler,
        suggested_depo_code=suggested_depo_code,
    )


@tanimlamalar_bp.route("/<tab>/kaydet", methods=["POST"])
@_require_tanimlamalar("yazma")
def save_item(tab: str):
    if tab not in TANIM_SEKME_KODLARI:
        flash_error("Geçersiz tanım sekmesi.")
        return redirect(url_for("tanimlamalar.index"))

    db = get_db()
    record_id_raw = request.form.get("record_id", "").strip()
    model_cls = _get_tab_model(tab)
    instance = (
        db.get(model_cls, int(record_id_raw))
        if (record_id_raw.isdigit() and model_cls is not None)
        else None
    )
    if tab == "firma-kisaltmalari" and instance is not None and not _is_own_firma_record(instance):
        return (
            render_template(
                "403.html",
                required_module="master_data",
                required_action="yazma",
            ),
            403,
        )

    saver_map = {
        "kdv": save_kdv_orani,
        "tevkifat": save_tevkifat_orani,
        "tas-cinsleri": save_tas_cinsi,
        "yuzey-islemleri": save_yuzey_islemi,
        "teslim-sekilleri": save_teslim_sekli,
        "odeme-sekilleri": save_odeme_sekli,
        "limanlar": save_liman,
        "gtip-kodlari": save_gtip_kodu,
        "depolar": save_depo_tanim,
        "firma-kisaltmalari": save_firma_kisa_kod,
    }
    rec, errors = saver_map[tab](db, request.form, instance=instance)
    if errors:
        for err in errors:
            flash_error(err)
    elif rec is not None:
        action_txt = "güncellendi" if instance is not None else "eklendi"
        flash_success(f"Tanım kaydı başarıyla {action_txt}.")
    return redirect(url_for("tanimlamalar.index", tab=tab))


@tanimlamalar_bp.route("/<tab>/<int:record_id>/durum", methods=["POST"])
@_require_tanimlamalar("yazma")
def toggle_item(tab: str, record_id: int):
    if tab not in TANIM_SEKME_KODLARI:
        flash_error("Geçersiz tanım sekmesi.")
        return redirect(url_for("tanimlamalar.index"))

    db = get_db()
    if tab == "firma-kisaltmalari":
        firma_rec = db.get(Firmalar, record_id)
        if firma_rec is not None and not _is_own_firma_record(firma_rec):
            return (
                render_template(
                    "403.html",
                    required_module="master_data",
                    required_action="yazma",
                ),
                403,
            )
    ok, msg = toggle_tanim_status(db, tab, record_id)
    if ok:
        flash_success(msg)
    else:
        flash_error(msg)
    return redirect(url_for("tanimlamalar.index", tab=tab))


@tanimlamalar_bp.route("/<tab>/<int:record_id>/sil", methods=["POST"])
@_require_tanimlamalar("yazma")
def delete_item(tab: str, record_id: int):
    if tab not in TANIM_SEKME_KODLARI:
        flash_error("Geçersiz tanım sekmesi.")
        return redirect(url_for("tanimlamalar.index"))

    db = get_db()
    if tab == "firma-kisaltmalari":
        firma_rec = db.get(Firmalar, record_id)
        if firma_rec is not None and not _is_own_firma_record(firma_rec):
            return (
                render_template(
                    "403.html",
                    required_module="master_data",
                    required_action="yazma",
                ),
                403,
            )
    ok, msg, is_usage_warning = delete_tanim_item(db, tab, record_id)
    if ok:
        flash_success(msg)
    elif is_usage_warning:
        flash_warning(msg)
    else:
        flash_error(msg)
    return redirect(url_for("tanimlamalar.index", tab=tab))


@tanimlamalar_bp.route("/gtip-kodlari/onerilen-ekle", methods=["POST"])
@_require_tanimlamalar("yazma")
def seed_recommended_gtip():
    db = get_db()
    added, errors = add_recommended_gtip_codes(db)
    if errors:
        for err in errors:
            flash_error(err)
    elif added > 0:
        flash_success(f"{added} adet önerilen GTİP / HS kodu başarıyla eklendi.")
    else:
        flash_warning("Önerilen 5 GTİP / HS kodunun tamamı zaten kayıtlı.")
    return redirect(url_for("tanimlamalar.index", tab="gtip-kodlari"))
