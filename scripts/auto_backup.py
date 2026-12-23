"""MermerERP Zamanlanmış Otomatik Yedekleme ve Saklama Temizliği Scripti.

Windows Görev Zamanlayıcı veya Linux/Pardus cron ile her gece tek komutla çalıştırılır:
    Windows: .venv\\Scripts\\python.exe scripts\\auto_backup.py
    Linux:   .venv/bin/python scripts/auto_backup.py
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

# Proje kök dizinini sys.path içine ekle
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.backup import (  # noqa: E402
    apply_retention_policy,
    create_data_backup,
    create_system_backup,
    get_cloud_status,
    load_backup_settings,
)


def run_auto_backup(
    *,
    include_system: bool = True,
    include_data: bool = True,
    upload_cloud: bool = True,
    retention_days: int | None = None,
    dry_run_retention: bool = False,
    backup_dir: Path | str | None = None,
    database_url: str | None = None,
    uploads_dir: Path | str | None = None,
    project_root: Path | str | None = None,
) -> dict[str, object]:
    """Sistem + veri yedeklerini alır, buluta yükler ve saklama süresi temizliğini çalıştırır."""
    started_at = datetime.now()
    errors: list[str] = []
    warnings: list[str] = []

    settings = load_backup_settings(backup_dir)
    cloud_status = get_cloud_status(backup_dir)
    if upload_cloud and settings["cloud_enabled"]:
        if not cloud_status["rclone_available"]:
            warnings.append(cloud_status["warning"] or "rclone bulunamadı; yalnızca yerel yedek alındı.")
        elif cloud_status.get("encryption_warning") and cloud_status["warning"] is None:
            warnings.append(str(cloud_status["encryption_warning"]))

    system_info = None
    if include_system:
        system_info, sys_err = create_system_backup(
            project_root=project_root or PROJECT_ROOT,
            backup_dir=backup_dir,
            upload_cloud=upload_cloud,
        )
        if sys_err:
            errors.append(f"Sistem yedeği hatası: {sys_err}")
        elif system_info and system_info.get("cloud_warning"):
            w = str(system_info["cloud_warning"])
            if w not in warnings:
                warnings.append(w)

    data_info = None
    if include_data:
        data_info, data_err = create_data_backup(
            backup_dir=backup_dir,
            database_url=database_url,
            uploads_dir=uploads_dir,
            upload_cloud=upload_cloud,
        )
        if data_err:
            errors.append(f"Veri yedeği hatası: {data_err}")
        elif data_info:
            for w in data_info.get("cloud_warnings", []):
                if w not in warnings:
                    warnings.append(str(w))

    retention_info = apply_retention_policy(
        retention_days=retention_days,
        backup_dir=backup_dir,
        dry_run=dry_run_retention,
    )

    return {
        "ok": len(errors) == 0,
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "system": system_info,
        "data": data_info,
        "retention": retention_info,
        "warnings": warnings,
        "errors": errors,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MermerERP otomatik gece yedekleme ve saklama süresi temizliği aracı."
    )
    parser.add_argument(
        "--only-data",
        action="store_true",
        help="Yalnızca veri yedeği (PostgreSQL + uploads) al, sistem kodunu atla.",
    )
    parser.add_argument(
        "--only-system",
        action="store_true",
        help="Yalnızca sistem (kaynak kod) yedeği al, veri yedeğini atla.",
    )
    parser.add_argument(
        "--no-cloud",
        action="store_true",
        help="Bulut senkronizasyonu açık olsa bile rclone yüklemesini atla.",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=None,
        help="Belirtilen günden eski yerel yedekleri temizle (varsayılan: BACKUP_RETENTION_DAYS).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Saklama temizliğinde dosyaları silmeden yalnızca silinecekleri raporla.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    include_system = not args.only_data
    include_data = not args.only_system
    if not include_system and not include_data:
        print("HATA: --only-data ve --only-system birlikte kullanılamaz.", file=sys.stderr)
        return 2

    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] MermerERP otomatik yedekleme başlatıldı...")
    result = run_auto_backup(
        include_system=include_system,
        include_data=include_data,
        upload_cloud=not args.no_cloud,
        retention_days=args.retention_days,
        dry_run_retention=args.dry_run,
    )

    sys_info = result.get("system")
    if isinstance(sys_info, dict):
        print(
            f"  [OK] Sistem yedeği: {sys_info['filename']} ({sys_info['size_label']}, "
            f"{sys_info['file_count']} dosya, bulut={'evet' if sys_info['cloud_uploaded'] else 'hayır'})"
        )

    data_info = result.get("data")
    if isinstance(data_info, dict):
        db_i = data_info["db"]
        up_i = data_info["uploads"]
        print(
            f"  [OK] Veritabanı yedeği: {db_i['filename']} ({db_i['size_label']}, "
            f"bulut={'evet' if db_i['cloud_uploaded'] else 'hayır'})"
        )
        print(
            f"  [OK] Uploads yedeği:    {up_i['filename']} ({up_i['size_label']}, "
            f"{up_i['file_count']} dosya, bulut={'evet' if up_i['cloud_uploaded'] else 'hayır'})"
        )

    ret = result.get("retention")
    if isinstance(ret, dict):
        mode = "simülasyon" if ret["dry_run"] else "temizlendi"
        print(
            f"  [RETENTION] {ret['retention_days']} günden eski yedekler ({mode}): "
            f"{ret['deleted_count']} dosya ({ret['freed_label']})"
        )

    for w in result.get("warnings", []):
        print(f"  [UYARI] {w}", file=sys.stderr)

    for e in result.get("errors", []):
        print(f"  [HATA] {e}", file=sys.stderr)

    if result["ok"]:
        print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Otomatik yedekleme tamamlandı.")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
