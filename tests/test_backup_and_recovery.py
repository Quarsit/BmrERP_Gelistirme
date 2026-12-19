"""MermerERP Yedekleme, Bulut Senkronizasyonu (rclone) ve Felaket Kurtarma Testleri."""

from __future__ import annotations

import gzip
import os
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.backup as core_backup
import core.database as core_db
from app import create_app
from core.config import BASE_DIR, Config
from core.database import Base, seed_default_company_and_admin
from core.models import DenetimKayitlari, Firmalar, Kullanicilar
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from scripts.auto_backup import run_auto_backup


@pytest.fixture()
def backup_env(tmp_path, monkeypatch):
    """İzole SQLite bellek veritabanı + geçici backups/ ve uploads/ dizinleri ile test ortamı."""
    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=test_engine)
    TestSession = sessionmaker(
        bind=test_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(core_db, "engine", test_engine)
    monkeypatch.setattr(core_db, "SessionLocal", TestSession)

    bdir = tmp_path / "backups"
    udir = tmp_path / "uploads"
    (udir / "belgeler").mkdir(parents=True, exist_ok=True)
    (udir / "belgeler" / "fatura_ek.pdf").write_bytes(b"%PDF-1.4 sample attachment")
    (udir / "foto.jpg").write_bytes(b"\xff\xd8\xff\xe0sample-jpeg")

    monkeypatch.setenv("MERMER_BACKUP_DIR", str(bdir))
    monkeypatch.setenv("MERMER_UPLOADS_ROOT_DIR", str(udir))
    monkeypatch.setenv("BACKUP_CLOUD_ENABLED", "false")
    monkeypatch.setenv("BACKUP_RCLONE_REMOTE", "")
    monkeypatch.setenv("BACKUP_RETENTION_DAYS", "30")
    monkeypatch.setattr(Config, "UPLOAD_DIR", udir / "belgeler")

    with TestSession() as s:
        seed_default_company_and_admin(s)
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert firma is not None and admin is not None

        std_user, u_errs = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "STND1",
                "ad_soyad": "Standart Kullanıcı",
                "sifre": "Stnd1234!",
                "birim": "URETIM_STOK",
                "aktif": "on",
            },
        )
        assert not u_errs and std_user is not None
        save_kullanici_firma_yetki(
            s,
            kullanici=std_user,
            firma_id=firma.id,
            rol_adi="DEPO",
            form={"perm_stok_okuma": "on"},
        )
        s.commit()

        ctx = {
            "Session": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "std_user_id": std_user.id,
            "backup_dir": bdir,
            "uploads_dir": udir,
            "tmp_path": tmp_path,
        }

    app = create_app()
    app.config["TESTING"] = True
    ctx["app"] = app
    return ctx


def _login_session(client, user_id: int, firma_id: int) -> None:
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["aktif_firma_id"] = firma_id


# ============================================================================
# 1. SİSTEM YEDEĞİ (.venv, .env, uploads/, backups/, __pycache__, .git HARİÇ)
# ============================================================================


def test_system_backup_excludes_sensitive_and_runtime_dirs(tmp_path, monkeypatch):
    """Sistem yedeği .venv, .env, uploads/, backups/, .git ve __pycache__ içermeden .zip + .sha256 üretmeli."""
    fake_proj = tmp_path / "proj"
    for d in [
        "core/__pycache__",
        "modules/stok",
        "templates",
        "static/css",
        "scripts",
        ".venv/Scripts",
        ".git/objects",
        "backups/veri",
        "uploads/belgeler",
    ]:
        (fake_proj / d).mkdir(parents=True, exist_ok=True)

    (fake_proj / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (fake_proj / "requirements.txt").write_text("flask>=3.1.0\n", encoding="utf-8")
    (fake_proj / "kur.ps1").write_text("# ps1\n", encoding="utf-8")
    (fake_proj / "kur.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    (fake_proj / ".env.example").write_text("DATABASE_URL=example\n", encoding="utf-8")
    (fake_proj / ".env").write_text("DATABASE_URL=SECRET_PASSWORD_123\n", encoding="utf-8")
    (fake_proj / "core" / "config.py").write_text("X = 1\n", encoding="utf-8")
    (fake_proj / "core" / "__pycache__" / "config.cpython-314.pyc").write_bytes(b"pyc")
    (fake_proj / "modules" / "stok" / "routes.py").write_text("# routes\n", encoding="utf-8")
    (fake_proj / "templates" / "base.html").write_text("<html></html>\n", encoding="utf-8")
    (fake_proj / "static" / "css" / "fiori.css").write_text("body{}\n", encoding="utf-8")
    (fake_proj / "scripts" / "auto_backup.py").write_text("# auto\n", encoding="utf-8")
    (fake_proj / ".venv" / "Scripts" / "python.exe").write_bytes(b"exe")
    (fake_proj / ".git" / "objects" / "abc").write_bytes(b"git")
    (fake_proj / "backups" / "veri" / "old.sql.gz").write_bytes(b"old")
    (fake_proj / "uploads" / "belgeler" / "secret.pdf").write_bytes(b"pdf")

    out_bdir = tmp_path / "out_backups"
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: None)

    info, err = core_backup.create_system_backup(
        project_root=fake_proj,
        backup_dir=out_bdir,
        upload_cloud=False,
    )
    assert err is None and info is not None
    assert info["filename"].startswith("sistem_") and info["filename"].endswith(".zip")

    zip_path = Path(info["path"])
    assert zip_path.parent == (out_bdir / "sistem").resolve()
    assert Path(info["sha256_path"]).is_file()

    status, _ = core_backup.verify_sha256(zip_path)
    assert status == "valid"

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())

    assert "app.py" in names
    assert "requirements.txt" in names
    assert "kur.ps1" in names
    assert "kur.sh" in names
    assert ".env.example" in names
    assert "core/config.py" in names
    assert "modules/stok/routes.py" in names
    assert "templates/base.html" in names
    assert "static/css/fiori.css" in names
    assert "scripts/auto_backup.py" in names

    # Yasaklı dosya ve klasörlerin hiçbiri arşivde olmamalı
    assert ".env" not in names
    for name in names:
        assert not name.startswith(".venv/")
        assert not name.startswith(".git/")
        assert not name.startswith("backups/")
        assert not name.startswith("uploads/")
        assert "__pycache__" not in name
        assert not name.endswith(".pyc")


# ============================================================================
# 2. VERİ YEDEĞİ (DB .sql.gz + UPLOADS .zip + SHA-256) & RCLONE YOKKEN HATA VERMEME
# ============================================================================


def test_data_backup_creates_db_gz_uploads_zip_and_sha256_without_rclone(backup_env, monkeypatch):
    """rclone kurulu olmasa bile veri yedeği (DB .sql.gz + uploads .zip + .sha256) hatasız alınmalı."""
    def fake_pg_dump(cmd, **kwargs):
        file_idx = cmd.index("--file") + 1
        Path(cmd[file_idx]).write_text("-- MermerERP dump\nCREATE TABLE t(id int);\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup, "find_pg_dump_binary", lambda: "pg_dump")
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: None)
    monkeypatch.setattr(core_backup.subprocess, "run", fake_pg_dump)
    monkeypatch.setenv("BACKUP_CLOUD_ENABLED", "true")
    monkeypatch.setenv("BACKUP_RCLONE_REMOTE", "gdrive:MermerERP_Backups")

    info, err = core_backup.create_data_backup(
        backup_dir=backup_env["backup_dir"],
        uploads_dir=backup_env["uploads_dir"],
        upload_cloud=True,
    )
    assert err is None and info is not None
    assert info["cloud_uploaded"] is False
    assert info["cloud_warnings"]  # Türkçe rclone uyarısı üretilmeli
    assert "rclone" in info["cloud_warnings"][0].lower()

    db_path = Path(info["db"]["path"])
    up_path = Path(info["uploads"]["path"])
    assert db_path.parent == (backup_env["backup_dir"] / "veri").resolve()
    assert db_path.name.startswith("veri_db_") and db_path.name.endswith(".sql.gz")
    assert up_path.name.startswith("veri_uploads_") and up_path.name.endswith(".zip")

    # gzip içeriği okunabilir olmalı
    with gzip.open(db_path, "rt", encoding="utf-8") as gz:
        sql_text = gz.read()
    assert "CREATE TABLE t(id int);" in sql_text

    # uploads zip içeriği belge eklerini barındırmalı
    with zipfile.ZipFile(up_path, "r") as zf:
        up_names = set(zf.namelist())
    assert "belgeler/fatura_ek.pdf" in up_names
    assert "foto.jpg" in up_names

    # Her iki dosyanın SHA-256 doğrulaması geçmeli
    assert core_backup.verify_sha256(db_path)[0] == "valid"
    assert core_backup.verify_sha256(up_path)[0] == "valid"


# ============================================================================
# 3. GERİ YÜKLEME: SHA-256 KONTROLÜ, PRE_RESTORE GÜVENLİK YEDEĞİ & DENETİM İZİ
# ============================================================================


def test_restore_takes_pre_restore_safety_backup_and_restores_db_and_uploads(backup_env, monkeypatch):
    """Geri yükleme önce SHA-256 doğrular, pre_restore_*.sql.gz güvenlik yedeği alır, sonra DB + uploads yükler."""
    call_order: list[str] = []

    def fake_subprocess(cmd, **kwargs):
        exe = Path(cmd[0]).name.lower()
        if "pg_dump" in exe:
            call_order.append("pg_dump")
            file_idx = cmd.index("--file") + 1
            Path(cmd[file_idx]).write_text("-- live db snapshot\nSELECT 42;\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "psql" in exe:
            call_order.append("psql")
            file_idx = cmd.index("--file") + 1
            sql_file = Path(cmd[file_idx])
            assert sql_file.is_file()
            assert "CREATE TABLE t" in sql_file.read_text(encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="OK", stderr="")
        raise AssertionError(f"Beklenmeyen komut: {cmd}")

    monkeypatch.setattr(core_backup, "find_pg_dump_binary", lambda: "pg_dump")
    monkeypatch.setattr(core_backup, "find_psql_binary", lambda: "psql")
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: None)
    monkeypatch.setattr(core_backup.subprocess, "run", fake_subprocess)

    # Önce bir veri yedeği oluştur (DB + uploads)
    # İlk pg_dump içeriği CREATE TABLE t içersin
    def fake_initial_dump(cmd, **kwargs):
        file_idx = cmd.index("--file") + 1
        Path(cmd[file_idx]).write_text("-- backup\nCREATE TABLE t(id int);\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup.subprocess, "run", fake_initial_dump)
    data_info, data_err = core_backup.create_data_backup(
        backup_dir=backup_env["backup_dir"],
        uploads_dir=backup_env["uploads_dir"],
        upload_cloud=False,
    )
    assert data_err is None and data_info is not None

    # uploads dosyasını sil ki geri yükleme gerçekten geri getirdiğini kanıtlasın
    (backup_env["uploads_dir"] / "belgeler" / "fatura_ek.pdf").unlink()
    assert not (backup_env["uploads_dir"] / "belgeler" / "fatura_ek.pdf").exists()

    monkeypatch.setattr(core_backup.subprocess, "run", fake_subprocess)
    res, err = core_backup.restore_backup(
        source="local",
        rel_path=data_info["db"]["rel_path"],
        backup_dir=backup_env["backup_dir"],
        uploads_dir=backup_env["uploads_dir"],
    )
    assert err is None and res is not None
    # Önce pre_restore güvenlik yedeği (pg_dump), SONRA psql çalışmalı
    assert call_order == ["pg_dump", "psql"]
    assert res["safety_backup"].startswith("pre_restore_")
    assert res["safety_backup"].endswith(".sql.gz")
    assert Path(res["safety_backup_path"]).is_file()
    assert core_backup.verify_sha256(Path(res["safety_backup_path"]))[0] == "valid"
    assert res["db_restored"] is True
    assert res["uploads_restored_count"] == 2
    assert (backup_env["uploads_dir"] / "belgeler" / "fatura_ek.pdf").is_file()


def test_restore_aborts_on_corrupted_sha256(backup_env, monkeypatch):
    """SHA-256 bozulmuşsa geri yükleme veritabanına dokunmadan iptal edilmeli."""
    def fake_dump(cmd, **kwargs):
        file_idx = cmd.index("--file") + 1
        Path(cmd[file_idx]).write_text("SELECT 1;\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup, "find_pg_dump_binary", lambda: "pg_dump")
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: None)
    monkeypatch.setattr(core_backup.subprocess, "run", fake_dump)

    db_info, err = core_backup.create_db_gz_backup(
        backup_dir=backup_env["backup_dir"],
        upload_cloud=False,
    )
    assert err is None and db_info is not None

    # Dosyayı boz
    Path(db_info["path"]).write_bytes(b"corrupted-bytes")

    res, r_err = core_backup.restore_backup(
        source="local",
        rel_path=db_info["rel_path"],
        backup_dir=backup_env["backup_dir"],
    )
    assert res is None
    assert r_err is not None and "SHA-256" in r_err


# ============================================================================
# 4. WEB ARAYÜZÜ, RBAC (403), ÇİFT ONAY VE BULUT (rclone) ROTALARI
# ============================================================================


def test_admin_yedekleme_routes_rbac_and_double_confirm(backup_env, monkeypatch):
    """ADMIN olmayan kullanıcı tüm yeni rotalarda 403 almalı; ADMIN çift onaysız geri yükleme yapamamalı."""
    client = backup_env["app"].test_client()
    _login_session(client, backup_env["std_user_id"], backup_env["firma_id"])

    for path in [
        "/admin/yedekleme/sistem",
        "/admin/yedekleme/veri",
        "/admin/yedekleme/bulut-esitle",
        "/admin/yedekleme/ayarlar",
        "/admin/yedekleme/temizle",
        "/admin/yedekleme/geri-yukle",
    ]:
        assert client.post(path).status_code == 403

    # ADMIN oturumu
    _login_session(client, backup_env["admin_id"], backup_env["firma_id"])
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: None)
    monkeypatch.setattr(core_backup, "find_pg_dump_binary", lambda: "pg_dump")
    monkeypatch.setattr(core_backup, "find_psql_binary", lambda: "psql")

    # rclone yokken sayfa patlamadan Türkçe uyarı göstermeli
    r_get = client.get("/admin/yedekleme")
    assert r_get.status_code == 200
    html = r_get.get_data(as_text=True)
    assert "Sistem Yedeği Al" in html
    assert "Veri Yedeği Al (DB + Ekler)" in html
    assert "Bulutla Eşitle" in html
    assert "rclone" in html.lower()

    # Ayarları kaydet
    r_set = client.post(
        "/admin/yedekleme/ayarlar",
        data={
            "cloud_enabled": "1",
            "rclone_remote": "gdrive:MermerERP_Backups",
            "retention_days": "14",
        },
        follow_redirects=True,
    )
    assert r_set.status_code == 200
    loaded = core_backup.load_backup_settings(backup_env["backup_dir"])
    assert loaded["cloud_enabled"] is True
    assert loaded["rclone_remote"] == "gdrive:MermerERP_Backups"
    assert loaded["retention_days"] == 14

    # Veri yedeği al (rclone yokken yerel başarılı)
    def fake_run(cmd, **kwargs):
        exe = Path(cmd[0]).name.lower()
        if "pg_dump" in exe:
            file_idx = cmd.index("--file") + 1
            Path(cmd[file_idx]).write_text("-- ok\nSELECT 1;\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "psql" in exe:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup.subprocess, "run", fake_run)
    r_veri = client.post("/admin/yedekleme/veri", follow_redirects=True)
    assert r_veri.status_code == 200
    backups = core_backup.list_backups(backup_env["backup_dir"])
    db_item = next(b for b in backups if b["backup_type"] == "DB")

    # Çift onay eksikse geri yükleme reddedilmeli
    r_bad = client.post(
        "/admin/yedekleme/geri-yukle",
        data={
            "source": "local",
            "rel_path": db_item["rel_path"],
            "confirm_check": "1",
            "confirm_text": "YANLIS",
        },
        follow_redirects=True,
    )
    assert r_bad.status_code == 200
    assert "çift onay" in r_bad.get_data(as_text=True).lower()

    # Çift onay tamken geri yükleme çalışmalı ve DenetimKayitlari'na GERI_YUKLEME yazmalı
    r_ok = client.post(
        "/admin/yedekleme/geri-yukle",
        data={
            "source": "local",
            "rel_path": db_item["rel_path"],
            "confirm_check": "1",
            "confirm_text": "GERI YUKLE",
        },
        follow_redirects=True,
    )
    assert r_ok.status_code == 200
    assert "pre_restore_" in r_ok.get_data(as_text=True)

    with backup_env["Session"]() as s:
        audit = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "SISTEM",
                DenetimKayitlari.islem_turu == "GERI_YUKLEME",
            )
        )
        assert audit is not None
        assert audit.belge_kodu == db_item["filename"]


def test_rclone_cloud_list_and_sync(backup_env, monkeypatch):
    """rclone yüklü ve remote tanımlıysa bulut listesi (rclone lsf) ve eşitleme (rclone copy) çalışmalı."""
    commands: list[list[str]] = []

    def fake_rclone(cmd, **kwargs):
        commands.append(list(cmd))
        if "lsf" in cmd:
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    "veri/veri_db_20261217_030000.sql.gz;102400;2026-12-17 03:00:00\n"
                    "veri/veri_db_20261217_030000.sql.gz.sha256;96;2026-12-17 03:00:01\n"
                    "sistem/sistem_20261217_030000.zip;512000;2026-12-17 03:00:05\n"
                ),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: "rclone")
    monkeypatch.setattr(core_backup.subprocess, "run", fake_rclone)
    core_backup.save_backup_settings(
        cloud_enabled=True,
        rclone_remote="gdrive:MermerERP_Backups",
        retention_days=30,
        backup_dir=backup_env["backup_dir"],
    )

    cloud_items, err = core_backup.list_cloud_backups(backup_dir=backup_env["backup_dir"])
    assert err is None
    assert len(cloud_items) == 2
    db_cloud = next(i for i in cloud_items if i["backup_type"] == "DB")
    assert db_cloud["sha256_status"] == "present"

    sync_res, sync_err = core_backup.sync_backups_to_cloud(backup_dir=backup_env["backup_dir"])
    assert sync_err is None and sync_res is not None
    assert any("copy" in c for c in commands)


# ============================================================================
# 5. OTOMATİK YEDEKLEME (auto_backup.py), RETENTION VE KURULUM SCRİPTLERİ
# ============================================================================


def test_auto_backup_and_retention_cleanup(backup_env, monkeypatch):
    """scripts/auto_backup.py sistem + veri yedeği almalı ve saklama süresini aşanları temizlemeli."""
    def fake_dump(cmd, **kwargs):
        file_idx = cmd.index("--file") + 1
        Path(cmd[file_idx]).write_text("SELECT 1;\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup, "find_pg_dump_binary", lambda: "pg_dump")
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: None)
    monkeypatch.setattr(core_backup.subprocess, "run", fake_dump)

    # 45 günlük eski bir yedek dosyası + .sha256 koy
    old_dir = core_backup.get_data_backup_dir(backup_env["backup_dir"])
    old_file = old_dir / "veri_db_20250101_000000.sql.gz"
    old_file.write_bytes(b"old-gz")
    old_sha, _ = core_backup.write_sha256_file(old_file)
    old_ts = (datetime.now() - timedelta(days=45)).timestamp()
    os.utime(old_file, (old_ts, old_ts))

    res = run_auto_backup(
        include_system=True,
        include_data=True,
        upload_cloud=False,
        retention_days=30,
        backup_dir=backup_env["backup_dir"],
        uploads_dir=backup_env["uploads_dir"],
        project_root=BASE_DIR,
    )
    assert res["ok"] is True
    assert not old_file.exists()
    assert not old_sha.exists()
    assert res["retention"]["deleted_count"] == 1


def test_bare_metal_install_scripts_exist_and_complete():
    """kur.ps1 ve kur.sh proje kökünde bulunmalı ve temel kurulum adımlarını içermeli."""
    ps1 = BASE_DIR / "kur.ps1"
    sh = BASE_DIR / "kur.sh"
    assert ps1.is_file()
    assert sh.is_file()

    ps1_text = ps1.read_text(encoding="utf-8")
    sh_text = sh.read_text(encoding="utf-8")
    for token in (".venv", "requirements.txt", ".env.example", "init-db"):
        assert token in ps1_text
        assert token in sh_text
