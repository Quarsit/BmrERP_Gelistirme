"""MermerERP Yerel + Bulut (rclone) Yedekleme, Doğrulama ve Felaket Kurtarma Motoru.

İki ayrı yedek türü üretir:
1. Sistem (Uygulama) Yedeği: backups/sistem/sistem_YYYYMMDD_HHMMSS.zip (+ .sha256)
2. Veri Yedeği:
   - backups/veri/veri_db_YYYYMMDD_HHMMSS.sql.gz (+ .sha256)
   - backups/veri/veri_uploads_YYYYMMDD_HHMMSS.zip (+ .sha256)
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.engine.url import make_url

from core.config import BASE_DIR, Config

ALLOWED_BACKUP_EXTENSIONS: frozenset[str] = frozenset(
    {".sql", ".dump", ".backup", ".gz", ".zip", ".gpg"}
)

logger = logging.getLogger(__name__)

SYSTEM_BACKUP_INCLUDE_FILES: tuple[str, ...] = (
    "app.py",
    "requirements.txt",
    "alembic.ini",
    "kur.ps1",
    "kur.sh",
    ".env.example",
)
SYSTEM_BACKUP_INCLUDE_DIRS: tuple[str, ...] = (
    "alembic",
    "core",
    "modules",
    "templates",
    "static",
    "scripts",
)
SYSTEM_BACKUP_EXCLUDED_NAMES: frozenset[str] = frozenset(
    {
        ".venv",
        "venv",
        "__pycache__",
        ".git",
        "backups",
        "uploads",
        ".env",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
    }
)
SYSTEM_BACKUP_EXCLUDED_SUFFIXES: frozenset[str] = frozenset({".pyc", ".pyo", ".pyd"})

SETTINGS_FILENAME = "backup_settings.json"

# P0-7: 5–10 Yıllık GPG Şifreli Yasal Arşiv Katmanı Sabitleri (VUK md. 253: 5 yıl / TTK md. 82: 10 yıl)
MIN_ARCHIVE_RETENTION_DAYS: int = 1825
DEFAULT_ARCHIVE_RETENTION_DAYS: int = 3650
MAX_ARCHIVE_RETENTION_DAYS: int = 7300
ARCHIVE_PERIOD_ALIASES: dict[str, str] = {
    "aylik": "aylik",
    "monthly": "aylik",
    "ay": "aylik",
    "yillik": "yillik",
    "yearly": "yillik",
    "annual": "yillik",
    "yil": "yillik",
}
_ARCHIVE_DB_NAME_RE = re.compile(
    r"^arsiv_(aylik|yillik)_(\d{4,6})_db_(.+)\.sql\.gz$",
    re.IGNORECASE,
)


# ============================================================================
# DİZİN VE AYAR YARDIMCILARI
# ============================================================================


def get_backup_dir(override: Path | str | None = None) -> Path:
    """Güvenli yedekleme kök dizinini döndürür ve yoksa oluşturur."""
    if override is not None:
        target = Path(override)
    else:
        env_val = os.getenv("MERMER_BACKUP_DIR", "").strip()
        target = Path(env_val) if env_val else Config.BACKUP_DIR
    target = target.resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_system_backup_dir(backup_dir: Path | str | None = None) -> Path:
    """Sistem (uygulama kodu) yedekleri dizini (backups/sistem/)."""
    target = get_backup_dir(backup_dir) / "sistem"
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_data_backup_dir(backup_dir: Path | str | None = None) -> Path:
    """Veri (veritabanı + uploads) yedekleri dizini (backups/veri/)."""
    target = get_backup_dir(backup_dir) / "veri"
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_archive_backup_dir(backup_dir: Path | str | None = None) -> Path:
    """5–10 yıllık GPG şifreli yasal arşiv yedekleri dizini (backups/arsiv/)."""
    target = get_backup_dir(backup_dir) / "arsiv"
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_uploads_dir(override: Path | str | None = None) -> Path:
    """Belge ekleri ve fotoğrafların bulunduğu uploads/ kök dizinini döndürür."""
    if override is not None:
        return Path(override).resolve()
    env_root = os.getenv("MERMER_UPLOADS_ROOT_DIR", "").strip()
    if env_root:
        return Path(env_root).resolve()
    env_upload = os.getenv("MERMER_UPLOAD_DIR", "").strip()
    if env_upload:
        p = Path(env_upload).resolve()
        return p.parent if p.name == "belgeler" else p
    return (BASE_DIR / "uploads").resolve()


def _parse_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    return str(val).strip().lower() in {"1", "true", "yes", "on", "evet"}


def _parse_retention_days(val: Any, default: int = 30) -> int:
    try:
        parsed = int(str(val).strip())
    except (TypeError, ValueError):
        return default
    return max(1, min(3650, parsed))


def _parse_archive_retention_days(
    val: Any,
    default: int = DEFAULT_ARCHIVE_RETENTION_DAYS,
) -> int:
    try:
        parsed = int(str(val).strip())
    except (TypeError, ValueError):
        return default
    return max(MIN_ARCHIVE_RETENTION_DAYS, min(MAX_ARCHIVE_RETENTION_DAYS, parsed))


def normalize_archive_period(period: str | None) -> str:
    raw = (period or "aylik").strip().lower()
    return ARCHIVE_PERIOD_ALIASES.get(raw, "aylik")


def load_backup_settings(backup_dir: Path | str | None = None) -> dict[str, Any]:
    """Yedekleme, bulut ve 5–10 yıllık arşiv ayarlarını (backup_settings.json -> .env fallback) okur."""
    bdir = get_backup_dir(backup_dir)
    settings_path = bdir / SETTINGS_FILENAME

    cloud_enabled = _parse_bool(
        os.getenv("BACKUP_CLOUD_ENABLED", str(Config.BACKUP_CLOUD_ENABLED)),
        default=False,
    )
    rclone_remote = os.getenv("BACKUP_RCLONE_REMOTE", Config.BACKUP_RCLONE_REMOTE).strip()
    retention_days = _parse_retention_days(
        os.getenv("BACKUP_RETENTION_DAYS", str(Config.BACKUP_RETENTION_DAYS)),
        default=30,
    )
    archive_enabled = _parse_bool(
        os.getenv("BACKUP_ARCHIVE_ENABLED", str(Config.BACKUP_ARCHIVE_ENABLED)),
        default=True,
    )
    archive_retention_days = _parse_archive_retention_days(
        os.getenv("BACKUP_ARCHIVE_RETENTION_DAYS", str(Config.BACKUP_ARCHIVE_RETENTION_DAYS)),
        default=DEFAULT_ARCHIVE_RETENTION_DAYS,
    )
    archive_cadence = normalize_archive_period(
        os.getenv("BACKUP_ARCHIVE_CADENCE", Config.BACKUP_ARCHIVE_CADENCE)
    )
    archive_immutable = _parse_bool(
        os.getenv("BACKUP_ARCHIVE_IMMUTABLE", str(Config.BACKUP_ARCHIVE_IMMUTABLE)),
        default=True,
    )
    archive_rclone_remote = os.getenv(
        "BACKUP_ARCHIVE_RCLONE_REMOTE", Config.BACKUP_ARCHIVE_RCLONE_REMOTE
    ).strip()

    if settings_path.is_file():
        try:
            raw = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "cloud_enabled" in raw:
                    cloud_enabled = _parse_bool(raw["cloud_enabled"], default=cloud_enabled)
                if "rclone_remote" in raw:
                    rclone_remote = str(raw["rclone_remote"] or "").strip()
                if "retention_days" in raw:
                    retention_days = _parse_retention_days(raw["retention_days"], default=retention_days)
                if "archive_enabled" in raw:
                    archive_enabled = _parse_bool(raw["archive_enabled"], default=archive_enabled)
                if "archive_retention_days" in raw:
                    archive_retention_days = _parse_archive_retention_days(
                        raw["archive_retention_days"], default=archive_retention_days
                    )
                if "archive_cadence" in raw:
                    archive_cadence = normalize_archive_period(str(raw["archive_cadence"]))
                if "archive_immutable" in raw:
                    archive_immutable = _parse_bool(
                        raw["archive_immutable"], default=archive_immutable
                    )
                if "archive_rclone_remote" in raw:
                    archive_rclone_remote = str(raw["archive_rclone_remote"] or "").strip()
        except (OSError, ValueError) as exc:
            logger.warning("Yedekleme ayarları okunamadı (%s): %s", settings_path, exc)

    return {
        "cloud_enabled": cloud_enabled,
        "rclone_remote": rclone_remote,
        "retention_days": retention_days,
        "archive_enabled": archive_enabled,
        "archive_retention_days": archive_retention_days,
        "archive_cadence": archive_cadence,
        "archive_immutable": archive_immutable,
        "archive_rclone_remote": archive_rclone_remote,
    }


def save_backup_settings(
    *,
    cloud_enabled: bool,
    rclone_remote: str,
    retention_days: int | str,
    archive_retention_days: int | str | None = None,
    archive_cadence: str | None = None,
    backup_dir: Path | str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Yedekleme, bulut ve yasal arşiv ayarlarını doğrular ve backups/backup_settings.json içine kaydeder."""
    current = load_backup_settings(backup_dir)
    remote_clean = (rclone_remote or "").strip().rstrip("/")
    if any(ch in remote_clean for ch in ("\n", "\r", "\x00")):
        return None, "Uzak rclone adresi geçersiz karakter içeriyor."
    if cloud_enabled and not remote_clean:
        return None, "Bulut senkronizasyonu etkinleştirildiğinde rclone uzak adresi (ör. gdrive:MermerERP_Backups) zorunludur."
    if remote_clean and remote_clean.startswith("-"):
        return None, "rclone uzak adresi '-' ile başlayamaz."
    if remote_clean and ":" not in remote_clean:
        return None, "rclone uzak adresi 'remote:klasor' biçiminde olmalıdır (ör. gdrive:MermerERP_Backups)."

    try:
        days_int = int(str(retention_days).strip())
    except (TypeError, ValueError):
        return None, "Saklama süresi (gün) geçerli bir tam sayı olmalıdır."
    if days_int < 1 or days_int > 3650:
        return None, "Saklama süresi 1 ile 3650 gün arasında olmalıdır."

    arch_days_int = current["archive_retention_days"]
    if archive_retention_days is not None and str(archive_retention_days).strip() != "":
        try:
            arch_days_int = int(str(archive_retention_days).strip())
        except (TypeError, ValueError):
            return None, "Arşiv saklama süresi (gün) geçerli bir tam sayı olmalıdır."
        if arch_days_int < MIN_ARCHIVE_RETENTION_DAYS or arch_days_int > MAX_ARCHIVE_RETENTION_DAYS:
            return None, (
                f"Yasal arşiv saklama süresi VUK md. 253 (en az 5 yıl = {MIN_ARCHIVE_RETENTION_DAYS} gün) "
                f"ve TTK md. 82 (10 yıl = {DEFAULT_ARCHIVE_RETENTION_DAYS} gün) kapsamında "
                f"{MIN_ARCHIVE_RETENTION_DAYS} ile {MAX_ARCHIVE_RETENTION_DAYS} gün arasında olmalıdır."
            )

    arch_cadence = (
        normalize_archive_period(archive_cadence)
        if archive_cadence is not None and str(archive_cadence).strip()
        else current["archive_cadence"]
    )

    data = {
        "cloud_enabled": bool(cloud_enabled),
        "rclone_remote": remote_clean,
        "retention_days": days_int,
        "archive_enabled": current["archive_enabled"],
        "archive_retention_days": arch_days_int,
        "archive_cadence": arch_cadence,
        "archive_immutable": current["archive_immutable"],
        "archive_rclone_remote": current["archive_rclone_remote"],
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    bdir = get_backup_dir(backup_dir)
    settings_path = bdir / SETTINGS_FILENAME
    try:
        settings_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        return None, f"Ayarlar kaydedilemedi: {exc}"

    return {
        "cloud_enabled": data["cloud_enabled"],
        "rclone_remote": data["rclone_remote"],
        "retention_days": data["retention_days"],
        "archive_retention_days": data["archive_retention_days"],
        "archive_cadence": data["archive_cadence"],
    }, None


def format_file_size(size_bytes: int) -> str:
    """Bayt cinsinden dosya boyutunu okunabilir metne çevirir."""
    size = max(0, int(size_bytes))
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    return f"{size / (1024 * 1024 * 1024):.2f} GB"


# ============================================================================
# SHA-256 DOĞRULAMA YARDIMCILARI
# ============================================================================


def compute_sha256(file_path: Path) -> str:
    """Dosyanın SHA-256 özetini hesaplar."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_sidecar_path(file_path: Path) -> Path:
    """Yedek dosyasına eşlik eden .sha256 dosya yolunu döndürür."""
    return Path(f"{file_path}.sha256")


def write_sha256_file(file_path: Path) -> tuple[Path, str]:
    """Dosya için standart formatta .sha256 checksum dosyası üretir."""
    checksum = compute_sha256(file_path)
    sidecar = sha256_sidecar_path(file_path)
    sidecar.write_text(f"{checksum}  {file_path.name}\n", encoding="utf-8")
    return sidecar, checksum


def read_sha256_file(file_path: Path) -> str | None:
    """Eşlik eden .sha256 dosyasından beklenen hex özeti okur."""
    sidecar = sha256_sidecar_path(file_path)
    if not sidecar.is_file():
        return None
    try:
        content = sidecar.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not content:
        return None
    token = content.split()[0].strip().lower()
    if len(token) == 64 and all(c in "0123456789abcdef" for c in token):
        return token
    return None


def verify_sha256(file_path: Path) -> tuple[str, str | None]:
    """Dosyanın SHA-256 bütünlüğünü doğrular.

    Returns:
        ("valid", actual_hex) | ("missing", None) | ("invalid", detail_msg)
    """
    if not file_path.is_file():
        return "invalid", "Dosya bulunamadı."
    expected = read_sha256_file(file_path)
    if expected is None:
        return "missing", None
    try:
        actual = compute_sha256(file_path)
    except OSError as exc:
        return "invalid", f"Dosya okunamadı: {exc}"
    if actual.lower() == expected.lower():
        return "valid", actual
    return "invalid", f"Beklenen: {expected[:12]}… / Hesaplanan: {actual[:12]}…"


# ============================================================================
# HARİCİ ARAÇ BULUCULAR (pg_dump, psql, pg_restore, rclone)
# ============================================================================


def _find_pg_tool(tool_name: str, env_var: str) -> str | None:
    explicit = os.getenv(env_var, "").strip()
    if explicit and Path(explicit).is_file():
        return explicit

    found = shutil.which(tool_name)
    if found:
        return found

    if sys.platform == "win32":
        exe_name = f"{tool_name}.exe"
        pg_root = Path(r"C:\Program Files\PostgreSQL")
        if pg_root.exists():
            candidates = sorted(
                (
                    p / "bin" / exe_name
                    for p in pg_root.iterdir()
                    if p.is_dir() and (p / "bin" / exe_name).is_file()
                ),
                key=lambda p: p.parent.parent.name,
                reverse=True,
            )
            if candidates:
                return str(candidates[0])
    return None


def find_pg_dump_binary() -> str | None:
    """Sistemdeki pg_dump çalıştırılabilir dosyasını bulur."""
    return _find_pg_tool("pg_dump", "PG_DUMP_PATH")


def find_psql_binary() -> str | None:
    """Sistemdeki psql çalıştırılabilir dosyasını bulur."""
    return _find_pg_tool("psql", "PSQL_PATH")


def find_pg_restore_binary() -> str | None:
    """Sistemdeki pg_restore çalıştırılabilir dosyasını bulur."""
    return _find_pg_tool("pg_restore", "PG_RESTORE_PATH")


def find_rclone_binary() -> str | None:
    """Sistemdeki rclone çalıştırılabilir dosyasını bulur."""
    explicit = os.getenv("RCLONE_PATH", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    return shutil.which("rclone")


def find_gpg_binary() -> str | None:
    """Sistemdeki gpg (GnuPG) çalıştırılabilir dosyasını bulur."""
    explicit = os.getenv("GPG_PATH", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit
    found = shutil.which("gpg")
    if found:
        return found
    if sys.platform == "win32":
        candidates = (
            Path(r"C:\Program Files (x86)\GnuPG\bin\gpg.exe"),
            Path(r"C:\Program Files\GnuPG\bin\gpg.exe"),
            Path(r"C:\Program Files\Git\usr\bin\gpg.exe"),
        )
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return None


def get_backup_encryption_status(rclone_remote: str = "") -> dict[str, Any]:
    """Bulut yedekleme şifreleme kancası (GPG veya rclone crypt) durumunu çözümler."""
    gpg_passphrase = os.getenv("BACKUP_GPG_PASSPHRASE", "").strip()
    gpg_recipient = os.getenv("BACKUP_GPG_RECIPIENT", "").strip()
    gpg_requested = bool(gpg_passphrase or gpg_recipient)
    gpg_bin = find_gpg_binary()
    gpg_available = bool(gpg_bin)

    remote_prefix = (rclone_remote or "").split(":", 1)[0].strip().lower()
    rclone_crypt_env = _parse_bool(os.getenv("BACKUP_RCLONE_CRYPT_MODE", ""), default=False)
    rclone_crypt_active = bool(rclone_crypt_env or "crypt" in remote_prefix)

    encryption_warning: str | None = None
    if gpg_requested:
        if gpg_available:
            mode = "gpg"
            mode_label = (
                f"GPG Alıcı Anahtarı ({gpg_recipient})"
                if gpg_recipient
                else "GPG Simetrik (AES-256)"
            )
            encrypted = True
        else:
            mode = "gpg_missing_binary"
            mode_label = "GPG İsteniyor (gpg aracı eksik)"
            encrypted = False
            encryption_warning = (
                "Bulut yedek şifrelemesi için BACKUP_GPG_PASSPHRASE / BACKUP_GPG_RECIPIENT "
                "tanımlı ancak sistemde 'gpg' (GnuPG) bulunamadı!"
            )
    elif rclone_crypt_active:
        mode = "rclone_crypt"
        mode_label = "rclone crypt"
        encrypted = True
    else:
        mode = "none"
        mode_label = "Şifresiz"
        encrypted = False
        encryption_warning = (
            "GÜVENLİK UYARISI: Bulut yedek şifrelemesi (GPG veya rclone crypt) tanımlı değil! "
            "Yedekler bulut hedefine şifrelenmeden gönderiliyor. Üretim güvenliği için rclone crypt "
            "(BACKUP_RCLONE_CRYPT_MODE=true) veya GPG (BACKUP_GPG_PASSPHRASE / BACKUP_GPG_RECIPIENT) "
            "yapılandırmanız önerilir."
        )

    return {
        "encrypted": encrypted,
        "mode": mode,
        "mode_label": mode_label,
        "gpg_requested": gpg_requested,
        "gpg_available": gpg_available,
        "gpg_path": gpg_bin,
        "gpg_has_passphrase": bool(gpg_passphrase),
        "gpg_recipient": gpg_recipient,
        "rclone_crypt_active": rclone_crypt_active,
        "warning": encryption_warning,
    }


def encrypt_file_with_gpg(
    source_path: Path,
    *,
    output_dir: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Verilen yerel yedek dosyasını GPG (AES256 simetrik veya alıcı açık anahtarı) ile .gpg olarak şifreler."""
    enc_status = get_backup_encryption_status()
    if not enc_status["gpg_requested"]:
        return source_path, None

    gpg_bin = enc_status["gpg_path"]
    if not gpg_bin:
        return None, (
            "GPG şifreleme ortam değişkeni tanımlı ancak sistemde 'gpg' aracı bulunamadı. "
            "GnuPG kurun veya GPG_PATH ortam değişkenini tanımlayın."
        )

    dest_dir = output_dir if output_dir is not None else source_path.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    encrypted_path = dest_dir / f"{source_path.name}.gpg"
    encrypted_path.unlink(missing_ok=True)

    recipient = os.getenv("BACKUP_GPG_RECIPIENT", "").strip()
    passphrase = os.getenv("BACKUP_GPG_PASSPHRASE", "").strip()

    cmd: list[str] = [
        str(gpg_bin),
        "--batch",
        "--yes",
        "--no-tty",
        "--output",
        str(encrypted_path),
    ]
    input_text: str | None = None
    if recipient:
        cmd.extend(["--trust-model", "always", "--recipient", recipient, "--encrypt", str(source_path)])
    elif passphrase:
        cmd.extend(
            [
                "--pinentry-mode",
                "loopback",
                "--passphrase-fd",
                "0",
                "--cipher-algo",
                "AES256",
                "--symmetric",
                str(source_path),
            ]
        )
        input_text = passphrase
    else:
        return None, "GPG şifrelemesi için BACKUP_GPG_PASSPHRASE veya BACKUP_GPG_RECIPIENT tanımlı olmalıdır."

    try:
        res = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        encrypted_path.unlink(missing_ok=True)
        return None, f"GPG şifreleme işlemi zaman aşımına uğradı ({source_path.name})."
    except OSError as exc:
        encrypted_path.unlink(missing_ok=True)
        return None, f"gpg çalıştırılamadı: {exc}"

    if res.returncode != 0 or not encrypted_path.is_file():
        encrypted_path.unlink(missing_ok=True)
        err_detail = (res.stderr or res.stdout or "").strip()
        return None, f"GPG yedek şifrelemesi başarısız ({source_path.name}): {err_detail or f'çıkış kodu {res.returncode}'}"

    return encrypted_path, None


def decrypt_gpg_file(
    encrypted_path: Path,
    *,
    output_path: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Şifreli (.gpg) yedek dosyasını BACKUP_GPG_PASSPHRASE veya yerel GPG özel anahtarı ile çözer."""
    if not encrypted_path.name.lower().endswith(".gpg"):
        return encrypted_path, None

    gpg_bin = find_gpg_binary()
    if not gpg_bin:
        return None, "Şifreli (.gpg) yedeği çözmek için sistemde 'gpg' (GnuPG) kurulu olmalıdır."

    target_out = (
        output_path
        if output_path is not None
        else encrypted_path.with_name(encrypted_path.name[: -len(".gpg")])
    )
    target_out.parent.mkdir(parents=True, exist_ok=True)
    target_out.unlink(missing_ok=True)

    passphrase = os.getenv("BACKUP_GPG_PASSPHRASE", "").strip()
    cmd: list[str] = [
        str(gpg_bin),
        "--batch",
        "--yes",
        "--no-tty",
    ]
    input_text: str | None = None
    if passphrase:
        cmd.extend(["--pinentry-mode", "loopback", "--passphrase-fd", "0"])
        input_text = passphrase
    cmd.extend(["--output", str(target_out), "--decrypt", str(encrypted_path)])

    try:
        res = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        target_out.unlink(missing_ok=True)
        return None, f"GPG şifre çözme zaman aşımına uğradı ({encrypted_path.name})."
    except OSError as exc:
        target_out.unlink(missing_ok=True)
        return None, f"gpg çalıştırılamadı: {exc}"

    if res.returncode != 0 or not target_out.is_file():
        target_out.unlink(missing_ok=True)
        err_detail = (res.stderr or res.stdout or "").strip()
        return None, f"Şifreli (.gpg) yedek çözülemedi: {err_detail or f'çıkış kodu {res.returncode}'}"

    return target_out, None


def get_cloud_status(backup_dir: Path | str | None = None) -> dict[str, Any]:
    """Bulut yedekleme (rclone) ve şifreleme kancası yapılandırma durumunu döndürür."""
    settings = load_backup_settings(backup_dir)
    rclone_path = find_rclone_binary()
    rclone_available = bool(rclone_path)
    cloud_enabled = bool(settings["cloud_enabled"])
    remote = settings["rclone_remote"]
    enc_status = get_backup_encryption_status(remote)

    warning: str | None = None
    if not rclone_available:
        warning = (
            "rclone sistemde kurulu değil. Yerel yedeklemeler sorunsuz çalışmaya devam eder; "
            "Google Drive / OneDrive bulut eşitlemesi için rclone kurup uzak bağlantıyı tanımlayın."
        )
    elif not cloud_enabled:
        warning = "Bulut senkronizasyonu şu an kapalı. Yedekleme Ayarları bölümünden etkinleştirebilirsiniz."
    elif not remote:
        warning = "Bulut senkronizasyonu açık ancak rclone uzak adresi (ör. gdrive:MermerERP_Backups) tanımlanmamış."

    smtp_key_configured = bool((os.getenv("ERP_SMTP_KEY") or "").strip())

    return {
        "rclone_available": rclone_available,
        "rclone_path": rclone_path,
        "cloud_enabled": cloud_enabled,
        "rclone_remote": remote,
        "retention_days": settings["retention_days"],
        "ready": bool(rclone_available and cloud_enabled and remote),
        "warning": warning,
        "encryption": enc_status,
        "encrypted": enc_status["encrypted"],
        "encryption_mode": enc_status["mode"],
        "encryption_label": enc_status["mode_label"],
        "encryption_warning": enc_status["warning"],
        "smtp_key_configured": smtp_key_configured,
    }


# ============================================================================
# SINIFLANDIRMA VE LİSTELEME
# ============================================================================


def classify_backup_filename(filename: str, subdir: str = "") -> tuple[str, str, bool]:
    """Dosya adına göre (backup_type, Türkçe etiket, geri yüklenebilir mi) döndürür."""
    low = filename.lower()
    is_gpg = low.endswith(".gpg")
    if is_gpg:
        low = low[: -len(".gpg")]
    if low.startswith("arsiv_") or subdir == "arsiv":
        suffix_lbl = " (GPG)" if is_gpg else ""
        if "_sistem_" in low or low.startswith("sistem_"):
            return "SISTEM", f"Arşiv Sistem{suffix_lbl}", False
        if "_uploads_" in low or low.startswith("veri_uploads_"):
            return "UPLOADS", f"Arşiv Uploads{suffix_lbl}", True
        if "_db_" in low or low.endswith((".sql", ".sql.gz", ".dump", ".backup")):
            return "DB", f"Arşiv DB{suffix_lbl}", True
        return "DIGER", f"Arşiv{suffix_lbl}", False
    if low.startswith("sistem_") or subdir == "sistem":
        return "SISTEM", "Sistem", False
    if low.startswith("pre_restore_"):
        return "PRE_RESTORE", "Güvenlik Yedeği (DB)", True
    if low.startswith("veri_uploads_"):
        return "UPLOADS", "Uploads", True
    if low.startswith("veri_db_") or low.endswith((".sql", ".sql.gz", ".dump", ".backup")):
        return "DB", "DB", True
    return "DIGER", "Diğer", False


def _is_backup_archive(path: Path) -> bool:
    name_low = path.name.lower()
    if name_low.endswith(".sha256") or name_low == SETTINGS_FILENAME:
        return False
    return path.suffix.lower() in ALLOWED_BACKUP_EXTENSIONS


def list_backups(
    backup_dir: Path | str | None = None,
    *,
    include_subdirs: bool = True,
    verify_checksums: bool = False,
) -> list[dict[str, Any]]:
    """Yerel yedekleme dizinindeki (root, sistem/, veri/, arsiv/) yedekleri yeniden eskiye sıralı döndürür."""
    target_dir = get_backup_dir(backup_dir)
    scan_dirs: list[tuple[str, Path]] = [("", target_dir)]
    if include_subdirs:
        for sub in ("sistem", "veri", "arsiv"):
            sub_path = target_dir / sub
            if sub_path.is_dir():
                scan_dirs.append((sub, sub_path))

    items: list[dict[str, Any]] = []
    for subdir, folder in scan_dirs:
        for entry in folder.iterdir():
            if not entry.is_file() or not _is_backup_archive(entry):
                continue
            try:
                stat = entry.stat()
            except OSError:
                continue

            btype, type_label, restorable = classify_backup_filename(entry.name, subdir)
            rel_path = f"{subdir}/{entry.name}" if subdir else entry.name
            expected_sha = read_sha256_file(entry)
            if verify_checksums:
                sha_status, sha_detail = verify_sha256(entry)
            else:
                sha_status = "present" if expected_sha else "missing"
                sha_detail = expected_sha

            items.append(
                {
                    "filename": entry.name,
                    "rel_path": rel_path,
                    "subdir": subdir,
                    "source": "local",
                    "backup_type": btype,
                    "type_label": type_label,
                    "restorable": restorable,
                    "size_bytes": int(stat.st_size),
                    "size_label": format_file_size(stat.st_size),
                    "created_at": datetime.fromtimestamp(stat.st_mtime),
                    "path": str(entry),
                    "sha256_status": sha_status,
                    "sha256_short": (expected_sha[:12] if expected_sha else None),
                    "sha256_detail": sha_detail,
                }
            )

    items.sort(key=lambda x: (x["created_at"], x["filename"]), reverse=True)
    return items


# ============================================================================
# 1. SİSTEM (UYGULAMA) YEDEĞİ
# ============================================================================


def _is_excluded_rel_path(rel_parts: tuple[str, ...]) -> bool:
    for part in rel_parts:
        if part in SYSTEM_BACKUP_EXCLUDED_NAMES:
            return True
    if rel_parts:
        last = rel_parts[-1].lower()
        for suffix in SYSTEM_BACKUP_EXCLUDED_SUFFIXES:
            if last.endswith(suffix):
                return True
    return False


def create_system_backup(
    *,
    project_root: Path | str | None = None,
    backup_dir: Path | str | None = None,
    upload_cloud: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """Proje kaynak kodlarını backups/sistem/sistem_YYYYMMDD_HHMMSS.zip olarak paketler."""
    root = Path(project_root).resolve() if project_root is not None else BASE_DIR.resolve()
    target_dir = get_system_backup_dir(backup_dir)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"sistem_{ts}.zip"
    target_path = target_dir / filename
    counter = 1
    while target_path.exists():
        filename = f"sistem_{ts}_{counter}.zip"
        target_path = target_dir / filename
        counter += 1

    file_count = 0
    try:
        with zipfile.ZipFile(target_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fname in SYSTEM_BACKUP_INCLUDE_FILES:
                fpath = root / fname
                if fpath.is_file() and not _is_excluded_rel_path((fname,)):
                    zf.write(fpath, arcname=fname)
                    file_count += 1

            for dname in SYSTEM_BACKUP_INCLUDE_DIRS:
                dpath = root / dname
                if not dpath.is_dir():
                    continue
                for dirpath, dirnames, filenames in os.walk(dpath):
                    dirnames[:] = [
                        d for d in sorted(dirnames) if d not in SYSTEM_BACKUP_EXCLUDED_NAMES
                    ]
                    for fname in sorted(filenames):
                        full = Path(dirpath) / fname
                        rel = full.relative_to(root)
                        if _is_excluded_rel_path(rel.parts):
                            continue
                        zf.write(full, arcname=rel.as_posix())
                        file_count += 1
    except OSError as exc:
        target_path.unlink(missing_ok=True)
        return None, f"Sistem yedeği oluşturulamadı: {exc}"

    _, sha256_hex = write_sha256_file(target_path)
    stat = target_path.stat()

    cloud_uploaded = False
    cloud_warning: str | None = None
    if upload_cloud:
        cloud_uploaded, cloud_warning = upload_file_to_cloud(target_path, "sistem", backup_dir=backup_dir)

    info: dict[str, Any] = {
        "filename": target_path.name,
        "rel_path": f"sistem/{target_path.name}",
        "subdir": "sistem",
        "backup_type": "SISTEM",
        "type_label": "Sistem",
        "size_bytes": int(stat.st_size),
        "size_label": format_file_size(stat.st_size),
        "created_at": datetime.fromtimestamp(stat.st_mtime),
        "path": str(target_path),
        "file_count": file_count,
        "sha256": sha256_hex,
        "sha256_path": str(sha256_sidecar_path(target_path)),
        "cloud_uploaded": cloud_uploaded,
        "cloud_warning": cloud_warning,
    }
    return info, None


# ============================================================================
# 2. VERİ YEDEĞİ (PostgreSQL .sql.gz + uploads/ .zip)
# ============================================================================


def _run_pg_dump_to_file(
    *,
    target_sql_path: Path,
    database_url: str | None = None,
) -> tuple[str | None, str | None]:
    """pg_dump çalıştırır ve çıktıyı target_sql_path konumuna yazar. (db_name, err) döner."""
    raw_url = database_url or Config.DATABASE_URL
    try:
        url = make_url(raw_url)
    except Exception as exc:  # noqa: BLE001
        return None, f"Veritabanı bağlantı adresi çözümlenemedi: {exc}"

    if not url.drivername.startswith("postgresql"):
        return None, f"Yedekleme yalnızca PostgreSQL veritabanları için desteklenir ({url.drivername})."

    pg_dump_bin = find_pg_dump_binary()
    if not pg_dump_bin:
        return None, "pg_dump aracı sistemde bulunamadı. PostgreSQL istemci araçlarının kurulu olduğundan emin olun."

    db_name = (url.database or "mermer_erp").strip()
    cmd: list[str] = [
        pg_dump_bin,
        "--format=plain",
        "--no-owner",
        "--no-privileges",
        "--file",
        str(target_sql_path),
    ]
    if url.host:
        cmd.extend(["--host", str(url.host)])
    if url.port:
        cmd.extend(["--port", str(url.port)])
    if url.username:
        cmd.extend(["--username", str(url.username)])
    cmd.append(db_name)

    env = os.environ.copy()
    if url.password:
        env["PGPASSWORD"] = str(url.password)

    try:
        result = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired:
        target_sql_path.unlink(missing_ok=True)
        return None, "Yedekleme işlemi zaman aşımına uğradı (180 sn)."
    except OSError as exc:
        target_sql_path.unlink(missing_ok=True)
        return None, f"pg_dump çalıştırılamadı: {exc}"

    if result.returncode != 0 or not target_sql_path.is_file():
        target_sql_path.unlink(missing_ok=True)
        err_detail = (result.stderr or result.stdout or "").strip()
        return None, f"Veritabanı yedeği alınamadı: {err_detail or f'çıkış kodu {result.returncode}'}"

    return db_name, None


def create_database_backup(
    *,
    backup_dir: Path | str | None = None,
    database_url: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Geriye dönük uyumluluk: pg_dump ile doğrudan .sql yedeği oluşturur."""
    raw_url = database_url or Config.DATABASE_URL
    try:
        url = make_url(raw_url)
    except Exception as exc:  # noqa: BLE001
        return None, f"Veritabanı bağlantı adresi çözümlenemedi: {exc}"

    target_dir = get_backup_dir(backup_dir)
    db_name = (url.database or "mermer_erp").strip()
    safe_db_stem = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in db_name) or "mermer_erp"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{safe_db_stem}_{ts}.sql"
    target_path = target_dir / filename
    counter = 1
    while target_path.exists():
        filename = f"{safe_db_stem}_{ts}_{counter}.sql"
        target_path = target_dir / filename
        counter += 1

    _, err = _run_pg_dump_to_file(target_sql_path=target_path, database_url=raw_url)
    if err:
        return None, err

    _, sha256_hex = write_sha256_file(target_path)
    stat = target_path.stat()
    info = {
        "filename": target_path.name,
        "rel_path": target_path.name,
        "size_bytes": int(stat.st_size),
        "size_label": format_file_size(stat.st_size),
        "created_at": datetime.fromtimestamp(stat.st_mtime),
        "path": str(target_path),
        "sha256": sha256_hex,
    }
    return info, None


def create_db_gz_backup(
    *,
    backup_dir: Path | str | None = None,
    database_url: str | None = None,
    prefix: str = "veri_db",
    ts: str | None = None,
    upload_cloud: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """PostgreSQL veritabanını pg_dump + gzip (.sql.gz) + .sha256 olarak backups/veri/ altına yedekler."""
    target_dir = get_data_backup_dir(backup_dir)
    stamp = ts or datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{prefix}_{stamp}.sql.gz"
    target_path = target_dir / filename
    counter = 1
    while target_path.exists():
        filename = f"{prefix}_{stamp}_{counter}.sql.gz"
        target_path = target_dir / filename
        counter += 1

    tmp_sql = target_dir / f".tmp_{prefix}_{stamp}_{os.getpid()}.sql"
    try:
        _, err = _run_pg_dump_to_file(target_sql_path=tmp_sql, database_url=database_url)
        if err:
            return None, err

        with tmp_sql.open("rb") as src, gzip.open(target_path, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst)
    except OSError as exc:
        target_path.unlink(missing_ok=True)
        return None, f"Veritabanı yedeği sıkıştırılamadı: {exc}"
    finally:
        tmp_sql.unlink(missing_ok=True)

    _, sha256_hex = write_sha256_file(target_path)
    stat = target_path.stat()

    cloud_uploaded = False
    cloud_warning: str | None = None
    if upload_cloud:
        cloud_uploaded, cloud_warning = upload_file_to_cloud(target_path, "veri", backup_dir=backup_dir)

    btype, type_label, _ = classify_backup_filename(target_path.name, "veri")
    return {
        "filename": target_path.name,
        "rel_path": f"veri/{target_path.name}",
        "subdir": "veri",
        "backup_type": btype,
        "type_label": type_label,
        "size_bytes": int(stat.st_size),
        "size_label": format_file_size(stat.st_size),
        "created_at": datetime.fromtimestamp(stat.st_mtime),
        "path": str(target_path),
        "sha256": sha256_hex,
        "sha256_path": str(sha256_sidecar_path(target_path)),
        "cloud_uploaded": cloud_uploaded,
        "cloud_warning": cloud_warning,
    }, None


def create_uploads_backup(
    *,
    uploads_dir: Path | str | None = None,
    backup_dir: Path | str | None = None,
    ts: str | None = None,
    upload_cloud: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """uploads/ klasöründeki tüm belge eklerini ve fotoğrafları backups/veri/veri_uploads_*.zip olarak paketler."""
    src_dir = get_uploads_dir(uploads_dir)
    target_dir = get_data_backup_dir(backup_dir)
    stamp = ts or datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"veri_uploads_{stamp}.zip"
    target_path = target_dir / filename
    counter = 1
    while target_path.exists():
        filename = f"veri_uploads_{stamp}_{counter}.zip"
        target_path = target_dir / filename
        counter += 1

    file_count = 0
    try:
        with zipfile.ZipFile(target_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            if src_dir.is_dir():
                for dirpath, dirnames, filenames in os.walk(src_dir):
                    dirnames.sort()
                    for fname in sorted(filenames):
                        full = Path(dirpath) / fname
                        rel = full.relative_to(src_dir)
                        zf.write(full, arcname=rel.as_posix())
                        file_count += 1
    except OSError as exc:
        target_path.unlink(missing_ok=True)
        return None, f"Ekler (uploads) yedeği oluşturulamadı: {exc}"

    _, sha256_hex = write_sha256_file(target_path)
    stat = target_path.stat()

    cloud_uploaded = False
    cloud_warning: str | None = None
    if upload_cloud:
        cloud_uploaded, cloud_warning = upload_file_to_cloud(target_path, "veri", backup_dir=backup_dir)

    return {
        "filename": target_path.name,
        "rel_path": f"veri/{target_path.name}",
        "subdir": "veri",
        "backup_type": "UPLOADS",
        "type_label": "Uploads",
        "size_bytes": int(stat.st_size),
        "size_label": format_file_size(stat.st_size),
        "created_at": datetime.fromtimestamp(stat.st_mtime),
        "path": str(target_path),
        "file_count": file_count,
        "sha256": sha256_hex,
        "sha256_path": str(sha256_sidecar_path(target_path)),
        "cloud_uploaded": cloud_uploaded,
        "cloud_warning": cloud_warning,
    }, None


def create_data_backup(
    *,
    backup_dir: Path | str | None = None,
    database_url: str | None = None,
    uploads_dir: Path | str | None = None,
    upload_cloud: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """Tam veri yedeği alır: PostgreSQL (.sql.gz) + uploads/ (.zip) + SHA-256 + isteğe bağlı bulut yükleme."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    db_info, db_err = create_db_gz_backup(
        backup_dir=backup_dir,
        database_url=database_url,
        prefix="veri_db",
        ts=ts,
        upload_cloud=upload_cloud,
    )
    if db_err or db_info is None:
        return None, db_err or "Veritabanı yedeği alınamadı."

    uploads_info, up_err = create_uploads_backup(
        uploads_dir=uploads_dir,
        backup_dir=backup_dir,
        ts=ts,
        upload_cloud=upload_cloud,
    )
    if up_err or uploads_info is None:
        return None, up_err or "Belge ekleri (uploads) yedeği alınamadı."

    warnings: list[str] = []
    for item in (db_info, uploads_info):
        w = item.get("cloud_warning")
        if w and w not in warnings:
            warnings.append(w)

    return {
        "timestamp": ts,
        "db": db_info,
        "uploads": uploads_info,
        "total_size_bytes": db_info["size_bytes"] + uploads_info["size_bytes"],
        "total_size_label": format_file_size(db_info["size_bytes"] + uploads_info["size_bytes"]),
        "cloud_uploaded": bool(db_info["cloud_uploaded"] and uploads_info["cloud_uploaded"]),
        "cloud_warnings": warnings,
    }, None


# ============================================================================
# 3. BULUT SENKRONİZASYONU (rclone)
# ============================================================================


def upload_file_to_cloud(
    local_path: Path,
    subdir: str,
    *,
    backup_dir: Path | str | None = None,
) -> tuple[bool, str | None]:
    """Tek bir yedek dosyasını (opsiyonel GPG şifreleme kancası + .sha256) rclone ile buluta kopyalar."""
    status = get_cloud_status(backup_dir)
    if not status["cloud_enabled"]:
        return False, None
    if not status["rclone_available"]:
        return False, status["warning"]
    if not status["rclone_remote"]:
        return False, status["warning"]

    enc_info = status["encryption"]
    rclone_bin = str(status["rclone_path"])
    settings = load_backup_settings(backup_dir)
    if subdir.strip("/") == "arsiv" and settings.get("archive_rclone_remote"):
        remote_dest = str(settings["archive_rclone_remote"]).rstrip("/")
    else:
        remote_dest = (
            f"{status['rclone_remote'].rstrip('/')}/{subdir.strip('/')}"
            if subdir
            else status["rclone_remote"]
        )

    temp_cleanup_paths: list[Path] = []
    cloud_warning: str | None = None

    if enc_info["gpg_requested"] and not local_path.name.lower().endswith(".gpg"):
        with tempfile.TemporaryDirectory(prefix="mermer_gpg_up_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            enc_file, enc_err = encrypt_file_with_gpg(local_path, output_dir=tmp_dir)
            if enc_err or enc_file is None:
                logger.error("Bulut yedek GPG şifreleme hatası (%s): %s", local_path.name, enc_err)
                return False, enc_err or "GPG şifreleme başarısız oldu; şifresiz bulut yüklemesi engellendi."
            enc_sidecar, _ = write_sha256_file(enc_file)
            for fpath in (enc_file, enc_sidecar):
                try:
                    res = subprocess.run(
                        [rclone_bin, "copy", "--", str(fpath), remote_dest],
                        capture_output=True,
                        text=True,
                        timeout=300,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    return False, "Bulut yükleme işlemi zaman aşımına uğradı (300 sn)."
                except OSError as exc:
                    return False, f"rclone çalıştırılamadı: {exc}"

                if res.returncode != 0:
                    err = (res.stderr or res.stdout or "").strip()
                    return False, f"Buluta yükleme başarısız ({fpath.name}): {err or f'çıkış kodu {res.returncode}'}"
        return True, None

    if not enc_info["encrypted"] and not local_path.name.lower().endswith(".gpg"):
        cloud_warning = enc_info["warning"]
        logger.warning("%s (Dosya: %s -> %s)", cloud_warning, local_path.name, remote_dest)

    files_to_copy = [local_path]
    sidecar = sha256_sidecar_path(local_path)
    if sidecar.is_file():
        files_to_copy.append(sidecar)

    try:
        for fpath in files_to_copy:
            try:
                res = subprocess.run(
                    [rclone_bin, "copy", "--", str(fpath), remote_dest],
                    capture_output=True,
                    text=True,
                    timeout=300,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return False, "Bulut yükleme işlemi zaman aşımına uğradı (300 sn)."
            except OSError as exc:
                return False, f"rclone çalıştırılamadı: {exc}"

            if res.returncode != 0:
                err = (res.stderr or res.stdout or "").strip()
                return False, f"Buluta yükleme başarısız ({fpath.name}): {err or f'çıkış kodu {res.returncode}'}"
    finally:
        for p in temp_cleanup_paths:
            p.unlink(missing_ok=True)

    return True, cloud_warning


def sync_backups_to_cloud(
    *,
    backup_dir: Path | str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Yerel backups/sistem ve backups/veri klasörlerini (opsiyonel GPG şifreleme ile) buluta eşitler."""
    status = get_cloud_status(backup_dir)
    if not status["rclone_available"]:
        return None, status["warning"] or "rclone sistemde kurulu değil."
    if not status["rclone_remote"]:
        return None, "rclone uzak adresi (BACKUP_RCLONE_REMOTE) tanımlı değil."

    enc_info = status["encryption"]
    rclone_bin = str(status["rclone_path"])
    remote_base = status["rclone_remote"].rstrip("/")
    bdir = get_backup_dir(backup_dir)

    cloud_warning: str | None = None
    if not enc_info["encrypted"] and not enc_info["gpg_requested"]:
        cloud_warning = enc_info["warning"]
        logger.warning("%s (Hedef: %s)", cloud_warning, remote_base)

    synced_dirs: list[str] = []
    encrypted_count = 0

    settings = load_backup_settings(backup_dir)
    subdirs_to_sync: list[str] = ["sistem", "veri"]
    if (bdir / "arsiv").is_dir() and any((bdir / "arsiv").iterdir()):
        subdirs_to_sync.append("arsiv")

    for sub in subdirs_to_sync:
        local_sub = bdir / sub
        local_sub.mkdir(parents=True, exist_ok=True)
        if sub == "arsiv" and settings.get("archive_rclone_remote"):
            remote_sub = str(settings["archive_rclone_remote"]).rstrip("/")
        else:
            remote_sub = f"{remote_base}/{sub}"

        if enc_info["gpg_requested"]:
            with tempfile.TemporaryDirectory(prefix=f"mermer_gpg_sync_{sub}_") as tmp_dir_str:
                stage_sub = Path(tmp_dir_str)
                for entry in sorted(local_sub.iterdir()):
                    if not entry.is_file() or not _is_backup_archive(entry):
                        continue
                    if entry.name.lower().endswith(".gpg"):
                        staged_file = stage_sub / entry.name
                        shutil.copy2(entry, staged_file)
                        write_sha256_file(staged_file)
                        encrypted_count += 1
                    else:
                        enc_file, enc_err = encrypt_file_with_gpg(entry, output_dir=stage_sub)
                        if enc_err or enc_file is None:
                            logger.error("Bulut eşitleme GPG hatası (%s): %s", entry.name, enc_err)
                            return None, enc_err or f"GPG şifreleme hatası ({entry.name})."
                        write_sha256_file(enc_file)
                        encrypted_count += 1

                try:
                    res = subprocess.run(
                        [rclone_bin, "copy", "--", str(stage_sub), remote_sub],
                        capture_output=True,
                        text=True,
                        timeout=600,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    return None, f"Bulut eşitleme zaman aşımına uğradı ({sub})."
                except OSError as exc:
                    return None, f"rclone çalıştırılamadı: {exc}"

                if res.returncode != 0:
                    err = (res.stderr or res.stdout or "").strip()
                    return None, f"Bulut eşitleme hatası ({sub}): {err or f'çıkış kodu {res.returncode}'}"
                synced_dirs.append(sub)
        else:
            try:
                res = subprocess.run(
                    [rclone_bin, "copy", "--", str(local_sub), remote_sub],
                    capture_output=True,
                    text=True,
                    timeout=600,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return None, f"Bulut eşitleme zaman aşımına uğradı ({sub})."
            except OSError as exc:
                return None, f"rclone çalıştırılamadı: {exc}"

            if res.returncode != 0:
                err = (res.stderr or res.stdout or "").strip()
                return None, f"Bulut eşitleme hatası ({sub}): {err or f'çıkış kodu {res.returncode}'}"
            synced_dirs.append(sub)

    return {
        "remote": remote_base,
        "synced_dirs": synced_dirs,
        "encrypted": bool(enc_info["encrypted"]),
        "encryption_mode": enc_info["mode"],
        "encrypted_count": encrypted_count,
        "warning": cloud_warning,
    }, None


def list_cloud_backups(
    *,
    backup_dir: Path | str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """rclone lsf ile buluttaki yedekleri listeler."""
    status = get_cloud_status(backup_dir)
    if not status["rclone_available"]:
        return [], status["warning"]
    if not status["cloud_enabled"] or not status["rclone_remote"]:
        return [], status["warning"]

    rclone_bin = str(status["rclone_path"])
    remote_base = status["rclone_remote"].rstrip("/")
    try:
        res = subprocess.run(
            [rclone_bin, "lsf", "--format", "pst", "--separator", ";", "-R", "--files-only", "--", remote_base],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [], "Bulut yedek listesi alınırken zaman aşımı oluştu (60 sn)."
    except OSError as exc:
        return [], f"rclone çalıştırılamadı: {exc}"

    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        return [], f"Bulut yedekleri listelenemedi: {err or f'çıkış kodu {res.returncode}'}"

    sha_set: set[str] = set()
    raw_entries: list[tuple[str, int, datetime]] = []

    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(";")
        if len(parts) < 3:
            continue
        rel_path = parts[0].strip().lstrip("/")
        try:
            size_bytes = int(parts[1].strip())
        except ValueError:
            size_bytes = 0
        raw_dt = parts[2].strip()
        try:
            created_at = datetime.strptime(raw_dt[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            created_at = datetime.now()

        if rel_path.lower().endswith(".sha256"):
            sha_set.add(rel_path[:-7])
            continue
        raw_entries.append((rel_path, size_bytes, created_at))

    items: list[dict[str, Any]] = []
    for rel_path, size_bytes, created_at in raw_entries:
        p = Path(rel_path)
        if not _is_backup_archive(p):
            continue
        subdir = p.parts[0] if len(p.parts) > 1 else ""
        btype, type_label, restorable = classify_backup_filename(p.name, subdir)
        has_sha = rel_path in sha_set
        items.append(
            {
                "filename": p.name,
                "rel_path": rel_path,
                "subdir": subdir,
                "source": "cloud",
                "backup_type": btype,
                "type_label": type_label,
                "restorable": restorable,
                "size_bytes": size_bytes,
                "size_label": format_file_size(size_bytes),
                "created_at": created_at,
                "sha256_status": "present" if has_sha else "missing",
                "sha256_short": None,
                "sha256_detail": "Bulutta .sha256 mevcut (indirme sonrası doğrulanır)" if has_sha else None,
            }
        )

    items.sort(key=lambda x: (x["created_at"], x["filename"]), reverse=True)
    return items, None


def _validate_rel_path(rel_path: str) -> str | None:
    clean = (rel_path or "").replace("\\", "/").strip().lstrip("/")
    if not clean or ".." in clean.split("/") or "\x00" in clean:
        return None
    parts = [p for p in clean.split("/") if p]
    if len(parts) > 2:
        return None
    if len(parts) == 2 and parts[0] not in {"sistem", "veri", "arsiv"}:
        return None
    return "/".join(parts)


def resolve_safe_local_backup(rel_path: str, *, backup_dir: Path | str | None = None) -> Path | None:
    """Göreli yedek yolunu güvenli biçimde yerel backups/ dizinine çözümler (path traversal korumalı)."""
    clean = _validate_rel_path(rel_path)
    if not clean:
        return None
    bdir = get_backup_dir(backup_dir)
    candidate = (bdir / clean).resolve()
    try:
        candidate.relative_to(bdir)
    except ValueError:
        return None
    return candidate


def download_cloud_backup(
    rel_path: str,
    *,
    backup_dir: Path | str | None = None,
) -> tuple[Path | None, str | None]:
    """Buluttaki yedeği (ve varsa .sha256 dosyasını) yerel backups/ altına indirir."""
    clean = _validate_rel_path(rel_path)
    if not clean:
        return None, "Geçersiz yedek dosya yolu."

    status = get_cloud_status(backup_dir)
    if not status["rclone_available"]:
        return None, status["warning"] or "rclone sistemde kurulu değil."
    if not status["rclone_remote"]:
        return None, "rclone uzak adresi tanımlı değil."

    local_target = resolve_safe_local_backup(clean, backup_dir=backup_dir)
    if local_target is None:
        return None, "Hedef dosya yolu güvenli değil."
    local_target.parent.mkdir(parents=True, exist_ok=True)

    rclone_bin = str(status["rclone_path"])
    remote_base = status["rclone_remote"].rstrip("/")
    remote_src = f"{remote_base}/{clean}"

    try:
        res = subprocess.run(
            [rclone_bin, "copyto", "--", remote_src, str(local_target)],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "Buluttan indirme zaman aşımına uğradı (600 sn)."
    except OSError as exc:
        return None, f"rclone çalıştırılamadı: {exc}"

    if res.returncode != 0 or not local_target.is_file():
        err = (res.stderr or res.stdout or "").strip()
        return None, f"Buluttan yedek indirilemedi: {err or f'çıkış kodu {res.returncode}'}"

    # Eşlik eden .sha256 varsa onu da indir (yoksa sessizce geç)
    local_sha = sha256_sidecar_path(local_target)
    try:
        subprocess.run(
            [rclone_bin, "copyto", "--", f"{remote_src}.sha256", str(local_sha)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass

    return local_target, None


# ============================================================================
# 4. FELAKET KURTARMA / GERİ YÜKLEME (RESTORE)
# ============================================================================


def restore_database_file(
    backup_path: Path,
    *,
    database_url: str | None = None,
) -> tuple[bool, str | None]:
    """PostgreSQL yedeğini (.sql.gz, .sql, .dump/.backup) veritabanına geri yükler."""
    raw_url = database_url or Config.DATABASE_URL
    try:
        url = make_url(raw_url)
    except Exception as exc:  # noqa: BLE001
        return False, f"Veritabanı bağlantı adresi çözümlenemedi: {exc}"

    if not url.drivername.startswith("postgresql"):
        return False, f"Geri yükleme yalnızca PostgreSQL veritabanları için desteklenir ({url.drivername})."

    db_name = (url.database or "mermer_erp").strip()
    env = os.environ.copy()
    if url.password:
        env["PGPASSWORD"] = str(url.password)

    # Mevcut PostgreSQL bağlantı havuzunu serbest bırak (kilit çakışmalarını önler)
    try:
        from core import database as core_db

        if getattr(core_db.engine.dialect, "name", "") == "postgresql":
            core_db.engine.dispose()
    except Exception:  # noqa: BLE001
        pass

    name_low = backup_path.name.lower()
    tmp_sql_path: Path | None = None
    try:
        if name_low.endswith(".dump") or name_low.endswith(".backup"):
            pg_restore_bin = find_pg_restore_binary()
            if not pg_restore_bin:
                return False, "pg_restore aracı sistemde bulunamadı."
            cmd = [
                pg_restore_bin,
                "--clean",
                "--if-exists",
                "--no-owner",
                "--no-privileges",
                "--dbname",
                db_name,
            ]
            if url.host:
                cmd.extend(["--host", str(url.host)])
            if url.port:
                cmd.extend(["--port", str(url.port)])
            if url.username:
                cmd.extend(["--username", str(url.username)])
            cmd.append(str(backup_path))
        else:
            psql_bin = find_psql_binary()
            if not psql_bin:
                return False, "psql aracı sistemde bulunamadı. PostgreSQL istemci araçlarının kurulu olduğundan emin olun."

            sql_to_run = backup_path
            if name_low.endswith(".gz"):
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    suffix=".sql",
                    prefix="mermer_restore_",
                    delete=False,
                ) as tmp_fh:
                    tmp_sql_path = Path(tmp_fh.name)
                    with gzip.open(backup_path, "rb") as gz_in:
                        shutil.copyfileobj(gz_in, tmp_fh)
                sql_to_run = tmp_sql_path

            cmd = [
                psql_bin,
                "--set",
                "ON_ERROR_STOP=1",
                "--file",
                str(sql_to_run),
            ]
            if url.host:
                cmd.extend(["--host", str(url.host)])
            if url.port:
                cmd.extend(["--port", str(url.port)])
            if url.username:
                cmd.extend(["--username", str(url.username)])
            cmd.append(db_name)

        result = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "Veritabanı geri yükleme işlemi zaman aşımına uğradı (300 sn)."
    except (OSError, gzip.BadGzipFile) as exc:
        return False, f"Veritabanı yedeği işlenemedi: {exc}"
    finally:
        if tmp_sql_path is not None:
            tmp_sql_path.unlink(missing_ok=True)

    if result.returncode != 0:
        err_detail = (result.stderr or result.stdout or "").strip()
        return False, f"Veritabanı geri yükleme başarısız: {err_detail or f'çıkış kodu {result.returncode}'}"

    return True, None


def restore_uploads_archive(
    zip_path: Path,
    *,
    uploads_dir: Path | str | None = None,
) -> tuple[int, str | None]:
    """veri_uploads_*.zip arşivini path traversal korumasıyla uploads/ klasörüne geri yükler."""
    dest_dir = get_uploads_dir(uploads_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    restored_count = 0
    try:
        with zipfile.ZipFile(zip_path, mode="r") as zf:
            members = zf.infolist()
            # Önce tüm yolları doğrula (Zip-Slip koruması)
            for member in members:
                if member.is_dir():
                    continue
                target = (dest_dir / member.filename).resolve()
                try:
                    target.relative_to(dest_dir)
                except ValueError:
                    return 0, f"Güvenlik ihlali: arşiv içinde geçersiz yol tespit edildi ({member.filename})."

            for member in members:
                if member.is_dir():
                    continue
                target = (dest_dir / member.filename).resolve()
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                restored_count += 1
    except (zipfile.BadZipFile, OSError) as exc:
        return 0, f"Uploads arşivi geri yüklenemedi: {exc}"

    return restored_count, None


def _find_matching_uploads_backup(db_filename: str, *, backup_dir: Path | str | None = None) -> Path | None:
    """veri_db_*.sql.gz(.gpg) veya arsiv_*_db_*.sql.gz(.gpg) ile eşleşen uploads .zip(.gpg) dosyasını arar."""
    clean_name = db_filename[:-4] if db_filename.lower().endswith(".gpg") else db_filename
    low = clean_name.lower()
    arch_m = _ARCHIVE_DB_NAME_RE.match(clean_name)
    if arch_m:
        per_str, tag_str, stamp = arch_m.group(1).lower(), arch_m.group(2), arch_m.group(3)
        arch_dir = get_archive_backup_dir(backup_dir)
        for ext in (".zip.gpg", ".zip"):
            candidate = arch_dir / f"arsiv_{per_str}_{tag_str}_uploads_{stamp}{ext}"
            if candidate.is_file():
                return candidate
        return None
    if not low.startswith("veri_db_") or not low.endswith(".sql.gz"):
        return None
    stamp = clean_name[len("veri_db_") : -len(".sql.gz")]
    data_dir = get_data_backup_dir(backup_dir)
    for ext in (".zip", ".zip.gpg"):
        candidate = data_dir / f"veri_uploads_{stamp}{ext}"
        if candidate.is_file():
            return candidate
    return None


def restore_backup(
    *,
    source: str,
    rel_path: str,
    backup_dir: Path | str | None = None,
    database_url: str | None = None,
    uploads_dir: Path | str | None = None,
    restore_matching_uploads: bool = True,
    require_sha256: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """Seçilen yerel veya bulut yedeğini SHA-256 doğrulama + GPG çözme + pre_restore güvenlik yedeği ile geri yükler."""
    src_norm = (source or "local").strip().lower()
    if src_norm not in {"local", "cloud"}:
        return None, "Geçersiz yedek kaynağı."

    if src_norm == "cloud":
        local_path, dl_err = download_cloud_backup(rel_path, backup_dir=backup_dir)
        if dl_err or local_path is None:
            return None, dl_err or "Bulut yedeği indirilemedi."
    else:
        local_path = resolve_safe_local_backup(rel_path, backup_dir=backup_dir)
        if local_path is None or not local_path.is_file():
            return None, "Seçilen yerel yedek dosyası bulunamadı."

    btype, type_label, restorable = classify_backup_filename(local_path.name, local_path.parent.name)
    if not restorable:
        return None, (
            f"'{local_path.name}' bir {type_label} yedeğidir. Sistem (kaynak kod) yedekleri "
            "sunucu üzerinde bare-metal kurulum (kur.ps1 / kur.sh) ile geri yüklenir."
        )

    # 1. SHA-256 bütünlük doğrulaması (indirilen veya yerel dosya üzerinde)
    sha_status, sha_detail = verify_sha256(local_path)
    if sha_status == "invalid":
        return None, f"SHA-256 doğrulaması başarısız! Dosya bozulmuş olabilir ({sha_detail})."
    if require_sha256 and sha_status == "missing":
        return None, "Bu yedek için .sha256 doğrulama dosyası bulunamadı; güvenlik gereği geri yükleme iptal edildi."

    # 1b. Şifreli (.gpg) arşiv ise geçici dosyaya çöz
    temp_decrypted_files: list[Path] = []
    work_path = local_path
    try:
        if local_path.name.lower().endswith(".gpg"):
            tmp_dec_dir = Path(tempfile.mkdtemp(prefix="mermer_gpg_restore_"))
            dec_target = tmp_dec_dir / local_path.name[: -len(".gpg")]
            dec_path, dec_err = decrypt_gpg_file(local_path, output_path=dec_target)
            if dec_err or dec_path is None:
                shutil.rmtree(tmp_dec_dir, ignore_errors=True)
                return None, dec_err or "Şifreli (.gpg) yedek çözülemedi."
            temp_decrypted_files.append(tmp_dec_dir)
            work_path = dec_path

        # 2. Geri yükleme öncesi zorunlu pre_restore_*.sql.gz güvenlik yedeği al
        safety_info, safety_err = create_db_gz_backup(
            backup_dir=backup_dir,
            database_url=database_url,
            prefix="pre_restore",
            upload_cloud=False,
        )
        if safety_err or safety_info is None:
            return None, (
                "Geri yükleme öncesi güvenlik yedeği (pre_restore) alınamadı; "
                f"veri kaybını önlemek için işlem iptal edildi. Detay: {safety_err}"
            )

        # 3. DB veya Uploads geri yükleme
        db_restored = False
        uploads_restored_count = 0
        paired_uploads_name: str | None = None

        if btype in {"DB", "PRE_RESTORE"}:
            ok_db, db_err = restore_database_file(work_path, database_url=database_url)
            if not ok_db:
                return None, db_err or "Veritabanı geri yüklenemedi."
            db_restored = True

            if restore_matching_uploads:
                paired = _find_matching_uploads_backup(local_path.name, backup_dir=backup_dir)
                if paired is not None:
                    p_sha_status, p_sha_detail = verify_sha256(paired)
                    if p_sha_status == "invalid":
                        return None, f"Eşleşen uploads yedeğinin SHA-256 doğrulaması başarısız ({p_sha_detail})."
                    paired_work = paired
                    if paired.name.lower().endswith(".gpg"):
                        tmp_up_dir = Path(tempfile.mkdtemp(prefix="mermer_gpg_up_restore_"))
                        temp_decrypted_files.append(tmp_up_dir)
                        dec_up, dec_up_err = decrypt_gpg_file(
                            paired,
                            output_path=tmp_up_dir / paired.name[: -len(".gpg")],
                        )
                        if dec_up_err or dec_up is None:
                            return None, dec_up_err or "Şifreli uploads yedeği çözülemedi."
                        paired_work = dec_up
                    cnt, up_err = restore_uploads_archive(paired_work, uploads_dir=uploads_dir)
                    if up_err:
                        return None, up_err
                    uploads_restored_count = cnt
                    paired_uploads_name = paired.name
        elif btype == "UPLOADS":
            cnt, up_err = restore_uploads_archive(work_path, uploads_dir=uploads_dir)
            if up_err:
                return None, up_err
            uploads_restored_count = cnt

        return {
            "restored_file": local_path.name,
            "rel_path": rel_path,
            "source": src_norm,
            "backup_type": btype,
            "type_label": type_label,
            "sha256_status": sha_status,
            "gpg_decrypted": local_path.name.lower().endswith(".gpg"),
            "safety_backup": safety_info["filename"],
            "safety_backup_path": safety_info["path"],
            "db_restored": db_restored,
            "uploads_restored_count": uploads_restored_count,
            "paired_uploads_file": paired_uploads_name,
        }, None
    finally:
        for tmp_d in temp_decrypted_files:
            shutil.rmtree(tmp_d, ignore_errors=True)


# ============================================================================
# 5. SAKLAMA SÜRESİ (RETENTION) TEMİZLİĞİ
# ============================================================================


def apply_retention_policy(
    *,
    retention_days: int | None = None,
    backup_dir: Path | str | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Belirtilen günden (varsayılan BACKUP_RETENTION_DAYS) eski yerel yedekleri ve .sha256 dosyalarını temizler."""
    settings = load_backup_settings(backup_dir)
    days = _parse_retention_days(retention_days, default=settings["retention_days"]) if retention_days is not None else settings["retention_days"]
    ref_now = now or datetime.now()
    cutoff = ref_now - timedelta(days=days)

    backups = list_backups(backup_dir, include_subdirs=True, verify_checksums=False)
    deleted: list[str] = []
    freed_bytes = 0

    for item in backups:
        # 5–10 yıllık GPG şifreli yasal arşiv katmanı (backups/arsiv/) 30 günlük rotasyondan tamamen muaftır!
        if item.get("subdir") == "arsiv":
            continue
        if item["created_at"] >= cutoff:
            continue
        fpath = Path(item["path"])
        sidecar = sha256_sidecar_path(fpath)
        deleted.append(item["rel_path"])
        freed_bytes += int(item["size_bytes"])
        if not dry_run:
            fpath.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)

    return {
        "retention_days": days,
        "cutoff": cutoff.isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "deleted_count": len(deleted),
        "deleted_files": deleted,
        "freed_bytes": freed_bytes,
        "freed_label": format_file_size(freed_bytes),
    }


# ============================================================================
# 6. P0-7: 5–10 YILLIK GPG ŞİFRELİ YASAL ARŞİV KATMANI (backups/arsiv/)
# ============================================================================


def _mark_file_immutable(path: Path) -> None:
    """Yerel WORM koruması: arşiv .gpg ve .sha256 dosyalarını salt-okunur (read-only) işaretler."""
    try:
        path.chmod(stat.S_IREAD)
    except OSError:
        pass


def _clear_file_immutable(path: Path) -> None:
    """Yalnızca yasal arşiv saklama süresi (5–10 yıl) dolan dosyaları silmeden önce yazma iznini açar."""
    try:
        if path.is_file():
            path.chmod(stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _encrypt_and_seal_archive_artifact(
    plain_path: Path,
    *,
    archive_dir: Path,
    immutable: bool,
    upload_cloud: bool,
    backup_dir: Path | str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Düz yedek dosyasını GPG ile backups/arsiv/ altına şifreler, SHA-256 üretir ve isteğe bağlı buluta yükler."""
    enc_path, enc_err = encrypt_file_with_gpg(plain_path, output_dir=archive_dir)
    if enc_err or enc_path is None or not enc_path.name.lower().endswith(".gpg"):
        return None, enc_err or "GPG şifreleme başarısız oldu; şifresiz arşiv yedeği oluşturulamaz."

    sidecar, sha256_hex = write_sha256_file(enc_path)
    if immutable:
        _mark_file_immutable(enc_path)
        _mark_file_immutable(sidecar)

    cloud_uploaded = False
    cloud_warning: str | None = None
    if upload_cloud:
        cloud_uploaded, cloud_warning = upload_file_to_cloud(
            enc_path,
            "arsiv",
            backup_dir=backup_dir,
        )

    st = enc_path.stat()
    btype, type_label, restorable = classify_backup_filename(enc_path.name, "arsiv")
    return {
        "filename": enc_path.name,
        "rel_path": f"arsiv/{enc_path.name}",
        "subdir": "arsiv",
        "backup_type": btype,
        "type_label": type_label,
        "restorable": restorable,
        "encrypted": True,
        "immutable": immutable,
        "size_bytes": int(st.st_size),
        "size_label": format_file_size(st.st_size),
        "created_at": datetime.fromtimestamp(st.st_mtime),
        "path": str(enc_path),
        "sha256": sha256_hex,
        "sha256_path": str(sidecar),
        "cloud_uploaded": cloud_uploaded,
        "cloud_warning": cloud_warning,
    }, None


def create_archive_backup(
    *,
    period: str = "aylik",
    ref_date: datetime | None = None,
    source_db_path: Path | str | None = None,
    source_uploads_path: Path | str | None = None,
    source_system_path: Path | str | None = None,
    include_system: bool = True,
    backup_dir: Path | str | None = None,
    database_url: str | None = None,
    uploads_dir: Path | str | None = None,
    project_root: Path | str | None = None,
    upload_cloud: bool = True,
    skip_if_period_exists: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    """VUK md. 253 (5 yıl) ve TTK md. 82 (10 yıl) uyumlu GPG şifreli kalıcı arşiv yedeği üretir.

    Fail-Closed kuralı: BACKUP_GPG_PASSPHRASE veya BACKUP_GPG_RECIPIENT tanımlı değilse ya da
    sistemde `gpg` bulunamazsa kesinlikle şifresiz dosya üretmez, hata döndürür.
    """
    enc_status = get_backup_encryption_status()
    if not enc_status["gpg_requested"]:
        return None, (
            "5–10 yıllık yasal arşiv yedeği için GPG şifrelemesi (BACKUP_GPG_PASSPHRASE veya "
            "BACKUP_GPG_RECIPIENT) zorunludur; şifresiz arşiv yedeği oluşturulamaz."
        )
    if not enc_status["gpg_available"] or not enc_status["gpg_path"]:
        return None, (
            enc_status["warning"]
            or "Sistemde 'gpg' (GnuPG) bulunamadı; şifresiz arşiv yedeği oluşturulamaz."
        )

    norm_period = normalize_archive_period(period)
    dt = ref_date or datetime.now()
    period_tag = dt.strftime("%Y%m") if norm_period == "aylik" else dt.strftime("%Y")
    stamp = dt.strftime("%Y%m%d_%H%M%S")
    archive_dir = get_archive_backup_dir(backup_dir)
    settings = load_backup_settings(backup_dir)
    immutable = bool(settings.get("archive_immutable", True))

    if skip_if_period_exists:
        prefix_check = f"arsiv_{norm_period}_{period_tag}_db_"
        for existing in sorted(archive_dir.glob(f"{prefix_check}*.sql.gz.gpg"), reverse=True):
            sha_state, _ = verify_sha256(existing)
            if sha_state == "valid":
                return {
                    "skipped": True,
                    "period": norm_period,
                    "period_tag": period_tag,
                    "existing_db": existing.name,
                    "archive_retention_days": settings["archive_retention_days"],
                }, None

    with tempfile.TemporaryDirectory(prefix="mermer_archive_stage_") as stage_str:
        stage_dir = Path(stage_str)
        # Benzersiz zaman damgası seç (aynı saniyede birden çok çağrıda üzerine yazmayı önler)
        base_db_gpg = archive_dir / f"arsiv_{norm_period}_{period_tag}_db_{stamp}.sql.gz.gpg"
        seq = 1
        eff_stamp = stamp
        while base_db_gpg.exists():
            eff_stamp = f"{stamp}_{seq}"
            base_db_gpg = archive_dir / f"arsiv_{norm_period}_{period_tag}_db_{eff_stamp}.sql.gz.gpg"
            seq += 1

        staged_db = stage_dir / f"arsiv_{norm_period}_{period_tag}_db_{eff_stamp}.sql.gz"
        if source_db_path is not None and Path(source_db_path).is_file():
            shutil.copy2(Path(source_db_path), staged_db)
        else:
            tmp_data_root = stage_dir / "raw_data"
            db_raw, db_err = create_db_gz_backup(
                backup_dir=tmp_data_root,
                database_url=database_url,
                prefix="veri_db",
                ts=eff_stamp,
                upload_cloud=False,
            )
            if db_err or db_raw is None:
                return None, db_err or "Arşiv için veritabanı yedeği alınamadı."
            shutil.copy2(Path(db_raw["path"]), staged_db)

        staged_uploads = stage_dir / f"arsiv_{norm_period}_{period_tag}_uploads_{eff_stamp}.zip"
        if source_uploads_path is not None and Path(source_uploads_path).is_file():
            shutil.copy2(Path(source_uploads_path), staged_uploads)
        else:
            tmp_up_root = stage_dir / "raw_up"
            up_raw, up_err = create_uploads_backup(
                uploads_dir=uploads_dir,
                backup_dir=tmp_up_root,
                ts=eff_stamp,
                upload_cloud=False,
            )
            if up_err or up_raw is None:
                return None, up_err or "Arşiv için belge ekleri (uploads) yedeği alınamadı."
            shutil.copy2(Path(up_raw["path"]), staged_uploads)

        staged_system: Path | None = None
        if include_system:
            staged_system = stage_dir / f"arsiv_{norm_period}_{period_tag}_sistem_{eff_stamp}.zip"
            if source_system_path is not None and Path(source_system_path).is_file():
                shutil.copy2(Path(source_system_path), staged_system)
            else:
                tmp_sys_root = stage_dir / "raw_sys"
                sys_raw, sys_err = create_system_backup(
                    project_root=project_root,
                    backup_dir=tmp_sys_root,
                    upload_cloud=False,
                )
                if sys_err or sys_raw is None:
                    return None, sys_err or "Arşiv için sistem yedeği alınamadı."
                shutil.copy2(Path(sys_raw["path"]), staged_system)

        created_files: list[Path] = []
        db_arch, err = _encrypt_and_seal_archive_artifact(
            staged_db,
            archive_dir=archive_dir,
            immutable=immutable,
            upload_cloud=upload_cloud,
            backup_dir=backup_dir,
        )
        if err or db_arch is None:
            return None, err
        created_files.extend([Path(db_arch["path"]), Path(db_arch["sha256_path"])])

        up_arch, err = _encrypt_and_seal_archive_artifact(
            staged_uploads,
            archive_dir=archive_dir,
            immutable=immutable,
            upload_cloud=upload_cloud,
            backup_dir=backup_dir,
        )
        if err or up_arch is None:
            for p in created_files:
                _clear_file_immutable(p)
                p.unlink(missing_ok=True)
            return None, err
        created_files.extend([Path(up_arch["path"]), Path(up_arch["sha256_path"])])

        sys_arch: dict[str, Any] | None = None
        if staged_system is not None:
            sys_arch, err = _encrypt_and_seal_archive_artifact(
                staged_system,
                archive_dir=archive_dir,
                immutable=immutable,
                upload_cloud=upload_cloud,
                backup_dir=backup_dir,
            )
            if err or sys_arch is None:
                for p in created_files:
                    _clear_file_immutable(p)
                    p.unlink(missing_ok=True)
                return None, err

    warnings: list[str] = []
    total_bytes = int(db_arch["size_bytes"]) + int(up_arch["size_bytes"])
    all_uploaded = bool(db_arch["cloud_uploaded"] and up_arch["cloud_uploaded"])
    for item in (db_arch, up_arch, sys_arch):
        if item is None:
            continue
        w = item.get("cloud_warning")
        if w and w not in warnings:
            warnings.append(str(w))
    if sys_arch is not None:
        total_bytes += int(sys_arch["size_bytes"])
        all_uploaded = bool(all_uploaded and sys_arch["cloud_uploaded"])

    return {
        "skipped": False,
        "period": norm_period,
        "period_tag": period_tag,
        "timestamp": eff_stamp,
        "encryption_mode": enc_status["mode_label"],
        "archive_retention_days": settings["archive_retention_days"],
        "immutable": immutable,
        "db": db_arch,
        "uploads": up_arch,
        "system": sys_arch,
        "total_size_bytes": total_bytes,
        "total_size_label": format_file_size(total_bytes),
        "cloud_uploaded": all_uploaded,
        "cloud_warnings": warnings,
    }, None


def apply_archive_retention_policy(
    *,
    archive_retention_days: int | None = None,
    backup_dir: Path | str | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Yalnızca backups/arsiv/ altındaki 5–10 yıllık (en az 1825 gün) yasal saklama süresini aşan arşivleri temizler."""
    settings = load_backup_settings(backup_dir)
    if archive_retention_days is not None:
        days = int(archive_retention_days)
        if days < MIN_ARCHIVE_RETENTION_DAYS or days > MAX_ARCHIVE_RETENTION_DAYS:
            raise ValueError(
                f"Yasal arşiv saklama süresi VUK md. 253 / TTK md. 82 gereği en az "
                f"{MIN_ARCHIVE_RETENTION_DAYS} gün (5 yıl), en fazla {MAX_ARCHIVE_RETENTION_DAYS} gün olmalıdır."
            )
    else:
        days = int(settings["archive_retention_days"])

    ref_now = now or datetime.now()
    cutoff = ref_now - timedelta(days=days)

    backups = list_backups(backup_dir, include_subdirs=True, verify_checksums=False)
    deleted: list[str] = []
    freed_bytes = 0

    for item in backups:
        if item.get("subdir") != "arsiv":
            continue
        if item["created_at"] >= cutoff:
            continue
        fpath = Path(item["path"])
        sidecar = sha256_sidecar_path(fpath)
        deleted.append(item["rel_path"])
        freed_bytes += int(item["size_bytes"])
        if not dry_run:
            _clear_file_immutable(fpath)
            _clear_file_immutable(sidecar)
            fpath.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)

    return {
        "archive_retention_days": days,
        "cutoff": cutoff.isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "deleted_count": len(deleted),
        "deleted_files": deleted,
        "freed_bytes": freed_bytes,
        "freed_label": format_file_size(freed_bytes),
    }
