"""Merkezi Sistem Denetim Kayıtları (/sistem/denetim-kayitlari) rotaları ve Excel/PDF dışa aktarımı."""

from __future__ import annotations

import json
from typing import Any

from flask import Blueprint, abort, redirect, render_template, request, send_file, url_for

from core.audit import (
    DENETIM_ISLEM_ETIKETLERI,
    DENETIM_MODUL_ETIKETLERI,
    list_audit_records,
    list_audit_users,
    log_audit,
    summarize_audit_records,
)
from core.auth import get_active_firma_id, require_admin
from core.backup import (
    apply_retention_policy,
    create_archive_backup,
    create_data_backup,
    create_database_backup,
    create_system_backup,
    find_pg_dump_binary,
    find_psql_binary,
    format_file_size,
    get_backup_dir,
    get_cloud_status,
    list_backups,
    list_cloud_backups,
    load_backup_settings,
    resolve_safe_local_backup,
    restore_backup,
    save_backup_settings,
    sync_backups_to_cloud,
)
from core.database import get_db, safe_commit
from core.models import DENETIM_ISLEM_TURLERI, DENETIM_MODULLERI
from core.reporting import ReportColumn, build_filter_summary, send_table_export
from core.sistem_sagligi import tara as saglik_tara
from core.utils import flash_error, flash_info, flash_success, flash_warning

sistem_bp = Blueprint(
    "sistem",
    __name__,
    template_folder="templates",
)


def _extract_audit_filters() -> dict[str, str]:
    return {
        "q": request.args.get("q", "").strip(),
        "modul": request.args.get("modul", "").strip().upper(),
        "islem_turu": request.args.get("islem_turu", "").strip().upper(),
        "kullanici": request.args.get("kullanici", "").strip(),
        "baslangic": request.args.get("baslangic", "").strip(),
        "bitis": request.args.get("bitis", "").strip(),
    }


def _pretty_json(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
        return json.dumps(parsed, ensure_ascii=False, indent=2)
    except ValueError:
        return raw


def _compact_summary_text(onceki: str | None, sonraki: str | None, *, max_len: int = 240) -> str:
    parts: list[str] = []
    if onceki:
        parts.append(f"Önceki: {onceki}")
    if sonraki:
        parts.append(f"Sonraki: {sonraki}")
    text = " | ".join(parts)
    if len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text or "-"


@sistem_bp.route("/sistem/denetim-kayitlari")
@require_admin
def denetim_kayitlari():
    """Merkezi Sistem Denetim Kayıtları List Report ekranı (yalnızca YÖNETİCİ / Sistem Yöneticisi)."""
    db = get_db()
    filters = _extract_audit_filters()
    records = list_audit_records(db, **filters, limit=1000)
    summary = summarize_audit_records(records)
    users = list_audit_users(db)

    enriched_rows: list[dict[str, Any]] = [
        {
            "rec": r,
            "modul_etiket": DENETIM_MODUL_ETIKETLERI.get(r.modul, r.modul),
            "islem_etiket": DENETIM_ISLEM_ETIKETLERI.get(r.islem_turu, r.islem_turu),
            "onceki_pretty": _pretty_json(r.onceki_ozet),
            "sonraki_pretty": _pretty_json(r.sonraki_ozet),
        }
        for r in records
    ]

    return render_template(
        "sistem/denetim_kayitlari.html",
        rows=enriched_rows,
        summary=summary,
        filters=filters,
        moduller=[(m, DENETIM_MODUL_ETIKETLERI.get(m, m)) for m in DENETIM_MODULLERI],
        islem_turleri=[(t, DENETIM_ISLEM_ETIKETLERI.get(t, t)) for t in DENETIM_ISLEM_TURLERI],
        kullanicilar=users,
    )


@sistem_bp.route("/sistem/denetim-kayitlari/export")
@require_admin
def denetim_kayitlari_export():
    """Aktif filtrelerle Sistem Denetim Kayıtlarını Excel (.xlsx) veya PDF (.pdf) olarak dışa aktarır."""
    db = get_db()
    fmt = request.args.get("format", "excel").strip().lower()
    filters = _extract_audit_filters()
    records = list_audit_records(db, **filters, limit=5000)

    filter_summary = build_filter_summary(
        [
            ("Arama", filters["q"]),
            ("Modül", DENETIM_MODUL_ETIKETLERI.get(filters["modul"], filters["modul"])),
            (
                "İşlem Türü",
                DENETIM_ISLEM_ETIKETLERI.get(filters["islem_turu"], filters["islem_turu"]),
            ),
            ("Kullanıcı", filters["kullanici"]),
            ("Başlangıç", filters["baslangic"]),
            ("Bitiş", filters["bitis"]),
        ]
    )

    columns = [
        ReportColumn("İşlem Zamanı", align="center", weight=11, min_excel_width=17),
        ReportColumn("Kullanıcı", align="left", weight=9, min_excel_width=12),
        ReportColumn("Modül", align="center", weight=10, min_excel_width=14),
        ReportColumn("İşlem Türü", align="center", weight=10, min_excel_width=14),
        ReportColumn("Belge / Stok Kodu", align="left", weight=13, min_excel_width=16),
        ReportColumn("Gerekçe / Açıklama", align="left", weight=22, min_excel_width=24, max_excel_width=52),
        ReportColumn("Önceki / Sonraki Özet", align="left", weight=25, min_excel_width=26, max_excel_width=60),
    ]

    export_rows: list[list[object]] = []
    for r in records:
        ts_str = r.islem_zamani.strftime("%d.%m.%Y %H:%M:%S") if r.islem_zamani else "-"
        export_rows.append(
            [
                ts_str,
                r.kullanici_adi or "SİSTEM",
                DENETIM_MODUL_ETIKETLERI.get(r.modul, r.modul),
                DENETIM_ISLEM_ETIKETLERI.get(r.islem_turu, r.islem_turu),
                r.belge_kodu or "-",
                r.gerekce or "-",
                _compact_summary_text(
                    r.onceki_ozet,
                    r.sonraki_ozet,
                    max_len=180 if fmt == "pdf" else 500,
                ),
            ]
        )

    summary = summarize_audit_records(records)
    totals_row = [
        "ÖZET",
        f"{summary['unique_users']} Kullanıcı",
        f"{summary['unique_modules']} Modül",
        f"Silme/İptal: {summary['delete_cancel']}",
        f"Toplam: {summary['total']} Kayıt",
        f"Bugünkü İşlem: {summary['today']}",
        "",
    ]

    return send_table_export(
        fmt=fmt,
        filename_prefix="sistem_denetim_kayitlari",
        title="MERKEZİ SİSTEM DENETİM KAYITLARI RAPORU",
        columns=columns,
        rows=export_rows,
        totals_row=totals_row,
        filter_summary=filter_summary,
        orientation="landscape",
    )


@sistem_bp.route("/sistem/saglik")
@require_admin
def sistem_sagligi():
    """Salt-okunur Sistem Sağlığı & Veri Tutarlılığı ekranı (yalnızca YÖNETİCİ / Sistem Yöneticisi)."""
    rapor = saglik_tara(get_db(), get_active_firma_id())
    return render_template("sistem/saglik.html", rapor=rapor)


@sistem_bp.route("/admin/yedekleme", methods=["GET"])
@require_admin
def admin_yedekleme():
    """Yerel + Bulut (rclone) Yedekleme & Felaket Kurtarma ekranı (yalnızca ADMIN rolü)."""
    backup_dir = get_backup_dir()
    active_tab = request.args.get("tab", "yerel").strip().lower()
    if active_tab not in {"yerel", "bulut"}:
        active_tab = "yerel"

    local_backups = list_backups(backup_dir, include_subdirs=True, verify_checksums=True)
    archive_backups = [b for b in local_backups if b.get("subdir") == "arsiv"]
    total_bytes = sum(int(b["size_bytes"]) for b in local_backups)
    pg_dump_bin = find_pg_dump_binary()
    psql_bin = find_psql_binary()
    settings = load_backup_settings(backup_dir)
    cloud_status = get_cloud_status(backup_dir)

    cloud_backups: list[dict[str, Any]] = []
    cloud_error: str | None = None
    if active_tab == "bulut" or cloud_status["ready"]:
        cloud_backups, cloud_error = list_cloud_backups(backup_dir=backup_dir)

    return render_template(
        "sistem/yedekleme.html",
        backups=local_backups,
        local_backups=local_backups,
        cloud_backups=cloud_backups,
        cloud_error=cloud_error,
        cloud_status=cloud_status,
        settings=settings,
        active_tab=active_tab,
        backup_dir=str(backup_dir),
        backup_count=len(local_backups),
        archive_backup_count=len(archive_backups),
        cloud_backup_count=len(cloud_backups),
        total_size_label=format_file_size(total_bytes),
        latest_backup=local_backups[0] if local_backups else None,
        pg_dump_available=bool(pg_dump_bin),
        psql_available=bool(psql_bin),
    )


@sistem_bp.route("/admin/yedekleme/olustur", methods=["POST"])
@require_admin
def admin_yedekleme_olustur():
    """Geriye dönük uyumluluk: pg_dump ile anlık .sql veritabanı yedeği alır ve DenetimKayitlari'na yazar."""
    db = get_db()
    info, err = create_database_backup()
    if err or info is None:
        flash_error(err or "Veritabanı yedeği alınamadı.")
        return redirect(url_for("sistem.admin_yedekleme"))

    log_audit(
        db,
        modul="SISTEM",
        islem_turu="YEDEKLEME",
        belge_kodu=info["filename"],
        gerekce=f"Manuel veritabanı yedeği alındı ({info['size_label']})",
        sonraki={
            "dosya_adi": info["filename"],
            "boyut_bayt": info["size_bytes"],
            "boyut": info["size_label"],
            "sha256": info.get("sha256"),
        },
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_error(commit_err or "Yedek alındı ancak denetim kaydı işlenemedi.")
    else:
        flash_success(f"Veritabanı yedeği başarıyla alındı: {info['filename']} ({info['size_label']}).")
    return redirect(url_for("sistem.admin_yedekleme"))


@sistem_bp.route("/admin/yedekleme/sistem", methods=["POST"])
@require_admin
def admin_yedekleme_sistem():
    """Proje kaynak kodlarını (backups/sistem/sistem_*.zip + .sha256) yedekler."""
    db = get_db()
    info, err = create_system_backup(upload_cloud=True)
    if err or info is None:
        flash_error(err or "Sistem yedeği alınamadı.")
        return redirect(url_for("sistem.admin_yedekleme"))

    log_audit(
        db,
        modul="SISTEM",
        islem_turu="YEDEKLEME",
        belge_kodu=info["filename"],
        gerekce=f"Sistem (uygulama kodu) yedeği alındı ({info['size_label']}, {info['file_count']} dosya)",
        sonraki={
            "tur": "SISTEM",
            "dosya_adi": info["filename"],
            "boyut": info["size_label"],
            "dosya_sayisi": info["file_count"],
            "sha256": info["sha256"],
            "bulut_yuklendi": info["cloud_uploaded"],
        },
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_error(commit_err or "Sistem yedeği alındı ancak denetim kaydı işlenemedi.")
    else:
        cloud_note = " ve buluta yüklendi" if info["cloud_uploaded"] else ""
        flash_success(
            f"Sistem yedeği oluşturuldu{cloud_note}: {info['filename']} "
            f"({info['size_label']}, {info['file_count']} dosya)."
        )
    if info.get("cloud_warning"):
        flash_warning(str(info["cloud_warning"]))
    return redirect(url_for("sistem.admin_yedekleme"))


@sistem_bp.route("/admin/yedekleme/veri", methods=["POST"])
@require_admin
def admin_yedekleme_veri():
    """PostgreSQL (.sql.gz) + uploads/ (.zip) veri yedeğini ve SHA-256 dosyalarını oluşturur."""
    db = get_db()
    info, err = create_data_backup(upload_cloud=True)
    if err or info is None:
        flash_error(err or "Veri yedeği alınamadı.")
        return redirect(url_for("sistem.admin_yedekleme"))

    db_info = info["db"]
    up_info = info["uploads"]
    log_audit(
        db,
        modul="SISTEM",
        islem_turu="YEDEKLEME",
        belge_kodu=db_info["filename"],
        gerekce=(
            f"Veri yedeği alındı (DB: {db_info['size_label']}, "
            f"Uploads: {up_info['size_label']} / {up_info['file_count']} dosya)"
        ),
        sonraki={
            "tur": "VERI",
            "db_dosya": db_info["filename"],
            "db_boyut": db_info["size_label"],
            "db_sha256": db_info["sha256"],
            "uploads_dosya": up_info["filename"],
            "uploads_boyut": up_info["size_label"],
            "uploads_dosya_sayisi": up_info["file_count"],
            "uploads_sha256": up_info["sha256"],
            "bulut_yuklendi": info["cloud_uploaded"],
        },
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_error(commit_err or "Veri yedeği alındı ancak denetim kaydı işlenemedi.")
    else:
        cloud_note = " ve buluta yüklendi" if info["cloud_uploaded"] else ""
        flash_success(
            f"Veri yedeği başarıyla alındı{cloud_note}: {db_info['filename']} ({db_info['size_label']}) "
            f"+ {up_info['filename']} ({up_info['size_label']})."
        )
    for w in info.get("cloud_warnings", []):
        flash_warning(str(w))
    return redirect(url_for("sistem.admin_yedekleme"))


@sistem_bp.route("/admin/yedekleme/arsiv", methods=["POST"])
@require_admin
def admin_yedekleme_arsiv():
    """VUK md. 253 / TTK md. 82 uyumlu 5–10 yıllık GPG şifreli kalıcı arşiv yedeği (backups/arsiv/) oluşturur."""
    db = get_db()
    period = (request.form.get("period") or "aylik").strip().lower()
    info, err = create_archive_backup(period=period, upload_cloud=True)
    if err or info is None:
        flash_error(err or "GPG şifreli yasal arşiv yedeği alınamadı.")
        return redirect(url_for("sistem.admin_yedekleme"))

    db_info = info["db"]
    up_info = info["uploads"]
    sys_info = info.get("system")
    log_audit(
        db,
        modul="SISTEM",
        islem_turu="YEDEKLEME",
        belge_kodu=db_info["filename"],
        gerekce=(
            f"5–10 yıllık GPG şifreli yasal arşiv yedeği alındı "
            f"({info['period']}/{info['period_tag']}, Toplam: {info['total_size_label']}, "
            f"Saklama: {info['archive_retention_days']} gün)"
        ),
        sonraki={
            "tur": "YASAL_ARSIV_GPG",
            "periyot": info["period"],
            "donem": info["period_tag"],
            "sifreleme": info["encryption_mode"],
            "saklama_gun": info["archive_retention_days"],
            "salt_okunur_worm": info["immutable"],
            "db_dosya": db_info["filename"],
            "uploads_dosya": up_info["filename"],
            "sistem_dosya": sys_info["filename"] if sys_info else None,
            "bulut_yuklendi": info["cloud_uploaded"],
        },
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_error(commit_err or "Arşiv yedeği alındı ancak denetim kaydı işlenemedi.")
    else:
        cloud_note = " ve buluta yüklendi" if info["cloud_uploaded"] else ""
        flash_success(
            f"GPG şifreli yasal arşiv yedeği oluşturuldu{cloud_note}: "
            f"{db_info['filename']} ({info['total_size_label']}, "
            f"{info['archive_retention_days']} gün saklama korumalı)."
        )
    for w in info.get("cloud_warnings", []):
        flash_warning(str(w))
    return redirect(url_for("sistem.admin_yedekleme"))


@sistem_bp.route("/admin/yedekleme/bulut-esitle", methods=["POST"])
@require_admin
def admin_yedekleme_bulut_esitle():
    """Tüm yerel yedekleri rclone copy ile bulut uzak konumuna eşitler."""
    db = get_db()
    res, err = sync_backups_to_cloud()
    if err or res is None:
        flash_error(err or "Bulut eşitleme başarısız oldu.")
        return redirect(url_for("sistem.admin_yedekleme"))

    log_audit(
        db,
        modul="SISTEM",
        islem_turu="YEDEKLEME",
        belge_kodu=res["remote"],
        gerekce=f"Yerel yedekler rclone ile buluta eşitlendi ({', '.join(res['synced_dirs'])})",
        sonraki=res,
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_error(commit_err or "Bulut eşitleme denetim kaydı kaydedilemedi.")
        return redirect(url_for("sistem.admin_yedekleme", tab="bulut"))
    flash_success(f"Yerel yedekler bulutla başarıyla eşitlendi: {res['remote']}.")
    if res.get("warning"):
        flash_warning(str(res["warning"]))
    return redirect(url_for("sistem.admin_yedekleme", tab="bulut"))


@sistem_bp.route("/admin/yedekleme/ayarlar", methods=["POST"])
@require_admin
def admin_yedekleme_ayarlar():
    """Bulut senkronizasyonu ve saklama süresi ayarlarını kaydeder."""
    db = get_db()
    cloud_enabled = request.form.get("cloud_enabled") in {"1", "true", "on", "yes"}
    rclone_remote = request.form.get("rclone_remote", "").strip()
    retention_days = request.form.get("retention_days", "30").strip()
    archive_retention_days = request.form.get("archive_retention_days", "").strip() or None

    old_settings = load_backup_settings()
    saved, err = save_backup_settings(
        cloud_enabled=cloud_enabled,
        rclone_remote=rclone_remote,
        retention_days=retention_days,
        archive_retention_days=archive_retention_days,
    )
    if err or saved is None:
        flash_error(err or "Yedekleme ayarları kaydedilemedi.")
        return redirect(url_for("sistem.admin_yedekleme"))

    log_audit(
        db,
        modul="SISTEM",
        islem_turu="GUNCELLEME",
        belge_kodu="YEDEKLEME_AYARLARI",
        gerekce="Yedekleme ve bulut senkronizasyon ayarları güncellendi",
        onceki=old_settings,
        sonraki=saved,
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_error(commit_err or "Yedekleme ayarları denetim kaydı kaydedilemedi.")
        return redirect(url_for("sistem.admin_yedekleme"))
    flash_success("Yedekleme ve bulut ayarları kaydedildi.")
    return redirect(url_for("sistem.admin_yedekleme"))


@sistem_bp.route("/admin/yedekleme/temizle", methods=["POST"])
@require_admin
def admin_yedekleme_temizle():
    """Saklama süresini (BACKUP_RETENTION_DAYS) aşan yerel yedekleri temizler."""
    db = get_db()
    res = apply_retention_policy()
    if res["deleted_count"] == 0:
        flash_info(f"Son {res['retention_days']} günden eski silinecek yerel yedek bulunmadı.")
        return redirect(url_for("sistem.admin_yedekleme"))

    log_audit(
        db,
        modul="SISTEM",
        islem_turu="SILME",
        belge_kodu=f"RETENTION_{res['retention_days']}G",
        gerekce=f"Saklama süresi temizliği: {res['deleted_count']} eski yedek silindi ({res['freed_label']})",
        sonraki=res,
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_error(commit_err or "Saklama temizliği denetim kaydı kaydedilemedi.")
        return redirect(url_for("sistem.admin_yedekleme"))
    flash_success(
        f"Saklama temizliği tamamlandı: {res['deleted_count']} eski yedek silindi ({res['freed_label']})."
    )
    return redirect(url_for("sistem.admin_yedekleme"))


@sistem_bp.route("/admin/yedekleme/geri-yukle", methods=["POST"])
@require_admin
def admin_yedekleme_geri_yukle():
    """Seçilen yerel veya bulut yedeğini çift onay, SHA-256 doğrulama ve pre_restore güvenlik yedeği ile geri yükler."""
    source = request.form.get("source", "local").strip().lower()
    rel_path = request.form.get("rel_path", "").strip()
    confirm_check = request.form.get("confirm_check", "").strip().lower()
    confirm_text = request.form.get("confirm_text", "").strip().upper()

    if confirm_check not in {"1", "true", "on", "yes"} or confirm_text != "GERI YUKLE":
        flash_error(
            "Geri yükleme iptal edildi: Çift onay kutusunu işaretlemeniz ve onay alanına 'GERI YUKLE' yazmanız zorunludur."
        )
        return redirect(url_for("sistem.admin_yedekleme", tab="bulut" if source == "cloud" else "yerel"))

    info, err = restore_backup(
        source=source,
        rel_path=rel_path,
        restore_matching_uploads=True,
        require_sha256=True,
    )
    if err or info is None:
        flash_error(err or "Geri yükleme işlemi başarısız oldu.")
        return redirect(url_for("sistem.admin_yedekleme", tab="bulut" if source == "cloud" else "yerel"))

    db = get_db()
    log_audit(
        db,
        modul="SISTEM",
        islem_turu="GERI_YUKLEME",
        belge_kodu=info["restored_file"],
        gerekce=(
            f"Felaket kurtarma / geri yükleme tamamlandı (Kaynak: {info['source']}, "
            f"Güvenlik yedeği: {info['safety_backup']})"
        ),
        sonraki=info,
    )
    ok, commit_err = safe_commit(db)
    if not ok:
        flash_warning(
            f"Geri yükleme tamamlandı ancak denetim kaydı işlenemedi: {commit_err or ''}"
        )
    else:
        uploads_msg = (
            f", {info['uploads_restored_count']} belge eki geri yüklendi"
            if info["uploads_restored_count"]
            else ""
        )
        flash_success(
            f"Geri yükleme başarıyla tamamlandı: {info['restored_file']}{uploads_msg}. "
            f"Öncesi güvenlik yedeği: {info['safety_backup']}."
        )
    return redirect(url_for("sistem.admin_yedekleme"))


@sistem_bp.route("/admin/yedekleme/indir/<path:rel_path>", methods=["GET"])
@require_admin
def admin_yedekleme_indir(rel_path: str):
    """Yerel yedek dosyasını güvenli biçimde indirir."""
    target = resolve_safe_local_backup(rel_path)
    if target is None or not target.is_file():
        abort(404)
    return send_file(target, as_attachment=True, download_name=target.name)
