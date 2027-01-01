"""Paket 3B — Alembic Göç Altyapısı ve Şifreli Bulut Yedeği (GPG / rclone crypt) Testleri."""

from __future__ import annotations

import gzip
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.backup as core_backup
import core.database as core_db
from alembic import command
from app import create_app
from core.config import BASE_DIR
from core.database import Base, seed_default_company_and_admin
from core.models import Firmalar, Kullanicilar

# ============================================================================
# 1. ALEMBIC GÖÇ ALTYAPISI VE BASELINE TESTLERİ
# ============================================================================


def _make_alembic_cfg(db_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BASE_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    cfg.attributes["skip_logging_config"] = True
    return cfg


def test_alembic_stamp_head_preserves_existing_sqlite_database(tmp_path: Path):
    """Mevcut tabloları ve verisi olan bir SQLite veritabanında `stamp head` veriyi bozmadan sürümü işaretlemeli."""
    db_file = tmp_path / "existing_mermer.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    eng = create_engine(db_url, future=True)
    import core.models  # noqa: F401
    from modules import register_all_modules

    register_all_modules()
    Base.metadata.create_all(bind=eng)
    LocalSession = sessionmaker(bind=eng, future=True)

    with LocalSession() as s:
        seed_default_company_and_admin(s)
        s.commit()

    cfg = _make_alembic_cfg(db_url)
    command.stamp(cfg, "head")

    with eng.connect() as conn:
        ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        firma_kod = conn.execute(text("SELECT kod FROM firmalar LIMIT 1")).scalar_one()

    assert ver == "0003_sales_file_expenses"
    assert firma_kod == "FRM-001"

    # Yanlışlıkla upgrade head tekrar çağrılsa bile idempotent olmalı ve mevcut veriyi bozmamalı
    command.upgrade(cfg, "head")
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM firmalar")).scalar_one() >= 1
    eng.dispose()


def test_alembic_upgrade_and_downgrade_on_fresh_sqlite_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Boş veritabanında DATABASE_URL ortam değişkeni üzerinden `upgrade head` tüm ORM tablolarını kurmalı."""
    db_file = tmp_path / "fresh_alembic.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    # sqlalchemy.url boş bırakılarak env.py'nin DATABASE_URL ortam değişkeninden okuması doğrulanır
    cfg = AlembicConfig(str(BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BASE_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", "")
    cfg.attributes["skip_logging_config"] = True

    command.upgrade(cfg, "head")

    eng = create_engine(db_url, future=True)
    inspector = inspect(eng)
    tables = set(inspector.get_table_names())

    for expected_tbl in (
        "alembic_version",
        "firmalar",
        "kullanicilar",
        "cariler",
        "stok_lotlari",
        "siparisler",
        "faturalar",
        "gelen_faturalar",
        "gcb_kayitlari",
        "kdv_donem_kilitleri",
    ):
        assert expected_tbl in tables, f"Alembic upgrade head sonrasında '{expected_tbl}' tablosu eksik!"

    # Downgrade -1 çağrısı 0003_sales_file_expenses -> 0002_gtip_and_sha256 sürümünü geri alabilmeli
    command.downgrade(cfg, "-1")
    with eng.connect() as conn:
        ver_rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    assert ver_rows == [("0002_gtip_and_sha256",)]

    # Baseline downgrade base çağrısı tabloları silmeden güvenli şekilde sürüm kaydını geri alabilmeli
    command.downgrade(cfg, "base")
    with eng.connect() as conn:
        ver_rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    assert ver_rows == []
    assert "firmalar" in set(inspect(eng).get_table_names())
    eng.dispose()


def test_alembic_ve_yedekleme_dokumanlari_mevcut_ve_eksiksiz():
    """Türkçe Alembic kullanım notu ve yedekleme güvenliği kılavuzu zorunlu başlıkları içermeli."""
    alembic_doc = BASE_DIR / "docs" / "alembic_kullanim.md"
    backup_doc = BASE_DIR / "docs" / "yedekleme_guvenligi.md"
    assert alembic_doc.is_file()
    assert backup_doc.is_file()

    alembic_text = alembic_doc.read_text(encoding="utf-8")
    for cmd_token in ("stamp head", "revision --autogenerate", "upgrade head", "downgrade -1"):
        assert cmd_token in alembic_text

    backup_text = backup_doc.read_text(encoding="utf-8")
    for sec_token in ("ERP_SMTP_KEY", "rclone crypt", "GPG", "Tatbikat"):
        assert sec_token in backup_text


# ============================================================================
# 2. ŞİFRELİ BULUT YEDEĞİ (GPG / RCLONE CRYPT) VE AÇIK UYARI TESTLERİ
# ============================================================================


def test_unencrypted_cloud_upload_emits_clear_warning_without_breaking_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """Şifreleme tanımlı değilken bulut yüklemesi kırılmamalı ama logda ve dönüşte açık uyarı vermeli."""
    bdir = tmp_path / "backups"
    veri_dir = core_backup.get_data_backup_dir(bdir)
    sample_file = veri_dir / "veri_db_20261223_010000.sql.gz"
    sample_file.write_bytes(gzip.compress(b"SELECT 1;\n"))
    core_backup.write_sha256_file(sample_file)

    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.delenv("BACKUP_GPG_RECIPIENT", raising=False)
    monkeypatch.delenv("BACKUP_RCLONE_CRYPT_MODE", raising=False)
    core_backup.save_backup_settings(
        cloud_enabled=True,
        rclone_remote="gdrive:MermerERP_Backups",
        retention_days=30,
        backup_dir=bdir,
    )

    copied_files: list[str] = []

    def fake_rclone(cmd, **kwargs):
        pos = [a for a in cmd if a != "--"]
        if "copy" in pos:
            copied_files.append(Path(pos[2]).name)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: "rclone")
    monkeypatch.setattr(core_backup.subprocess, "run", fake_rclone)

    with caplog.at_level(logging.WARNING):
        uploaded, warning = core_backup.upload_file_to_cloud(sample_file, "veri", backup_dir=bdir)

    assert uploaded is True
    assert sample_file.name in copied_files
    assert f"{sample_file.name}.sha256" in copied_files
    assert warning is not None and "şifreleme" in warning.lower()
    assert any("şifreleme" in rec.message.lower() for rec in caplog.records)


def test_rclone_crypt_mode_clears_unencrypted_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`rclone crypt` uzak hedefi veya BACKUP_RCLONE_CRYPT_MODE=true aktifken şifresiz uyarısı kalkmalı."""
    bdir = tmp_path / "backups"
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.delenv("BACKUP_GPG_RECIPIENT", raising=False)
    monkeypatch.setenv("BACKUP_RCLONE_CRYPT_MODE", "true")
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: "rclone")

    core_backup.save_backup_settings(
        cloud_enabled=True,
        rclone_remote="gdrive_crypt:MermerERP_Backups",
        retention_days=30,
        backup_dir=bdir,
    )
    status = core_backup.get_cloud_status(bdir)
    assert status["encrypted"] is True
    assert status["encryption_mode"] == "rclone_crypt"
    assert status["encryption_warning"] is None


def test_gpg_encryption_hook_encrypts_before_cloud_upload_and_decrypts_on_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """BACKUP_GPG_PASSPHRASE tanımlıysa buluta yalnızca .gpg + .gpg.sha256 gitmeli ve restore çözebilmeli."""
    bdir = tmp_path / "backups"
    udir = tmp_path / "uploads"
    udir.mkdir(parents=True, exist_ok=True)
    veri_dir = core_backup.get_data_backup_dir(bdir)

    plain_gz = veri_dir / "veri_db_20261223_020000.sql.gz"
    plain_bytes = gzip.compress(b"-- MermerERP Encrypted Dump\nCREATE TABLE demo(id INT);\n")
    plain_gz.write_bytes(plain_bytes)
    core_backup.write_sha256_file(plain_gz)

    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "CokGizliTestParolasi!2026")
    monkeypatch.delenv("BACKUP_GPG_RECIPIENT", raising=False)
    core_backup.save_backup_settings(
        cloud_enabled=True,
        rclone_remote="gdrive:MermerERP_Backups",
        retention_days=30,
        backup_dir=bdir,
    )

    cloud_storage: dict[str, bytes] = {}
    XOR_MAGIC = b"FAKEGPG1:"

    def fake_subprocess(cmd, **kwargs):
        exe = Path(cmd[0]).name.lower()
        if "gpg" in exe:
            out_idx = cmd.index("--output") + 1
            out_path = Path(cmd[out_idx])
            if "--symmetric" in cmd or "--encrypt" in cmd:
                assert kwargs.get("input") == "CokGizliTestParolasi!2026"
                src_path = Path(cmd[-1])
                out_path.write_bytes(XOR_MAGIC + src_path.read_bytes())
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if "--decrypt" in cmd:
                assert kwargs.get("input") == "CokGizliTestParolasi!2026"
                src_path = Path(cmd[-1])
                raw = src_path.read_bytes()
                assert raw.startswith(XOR_MAGIC)
                out_path.write_bytes(raw[len(XOR_MAGIC) :])
                return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "rclone" in exe:
            pos = [a for a in cmd if a != "--"]
            if "copy" in pos:
                src_file = Path(pos[2])
                cloud_storage[src_file.name] = src_file.read_bytes()
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if "copyto" in pos:
                remote_src = pos[2]
                fname = remote_src.rsplit("/", 1)[-1]
                dst_path = Path(pos[3])
                if fname in cloud_storage:
                    dst_path.write_bytes(cloud_storage[fname])
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                return SimpleNamespace(returncode=1, stdout="", stderr="not found")
        if "pg_dump" in exe:
            file_idx = cmd.index("--file") + 1
            Path(cmd[file_idx]).write_text("-- pre_restore safety\nSELECT 1;\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "psql" in exe:
            file_idx = cmd.index("--file") + 1
            restored_sql = Path(cmd[file_idx]).read_text(encoding="utf-8")
            assert "CREATE TABLE demo(id INT);" in restored_sql
            return SimpleNamespace(returncode=0, stdout="OK", stderr="")
        raise AssertionError(f"Beklenmeyen alt süreç çağrısı: {cmd}")

    monkeypatch.setattr(core_backup, "find_gpg_binary", lambda: "gpg")
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: "rclone")
    monkeypatch.setattr(core_backup, "find_pg_dump_binary", lambda: "pg_dump")
    monkeypatch.setattr(core_backup, "find_psql_binary", lambda: "psql")
    monkeypatch.setattr(core_backup.subprocess, "run", fake_subprocess)

    uploaded, warning = core_backup.upload_file_to_cloud(plain_gz, "veri", backup_dir=bdir)
    assert uploaded is True
    assert warning is None

    # Buluta düz .sql.gz DEĞİL, yalnızca .sql.gz.gpg ve .sql.gz.gpg.sha256 gitmiş olmalı
    assert "veri_db_20261223_020000.sql.gz" not in cloud_storage
    assert "veri_db_20261223_020000.sql.gz.gpg" in cloud_storage
    assert "veri_db_20261223_020000.sql.gz.gpg.sha256" in cloud_storage
    assert cloud_storage["veri_db_20261223_020000.sql.gz.gpg"].startswith(XOR_MAGIC)

    # Buluttaki şifreli .gpg yedeğini indirip geri yükle
    res, err = core_backup.restore_backup(
        source="cloud",
        rel_path="veri/veri_db_20261223_020000.sql.gz.gpg",
        backup_dir=bdir,
        uploads_dir=udir,
    )
    assert err is None and res is not None
    assert res["gpg_decrypted"] is True
    assert res["db_restored"] is True


def test_gpg_missing_binary_blocks_unencrypted_cloud_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """GPG şifreleme istenmiş ama gpg ikilisi yoksa şifresiz dosya buluta sızmamalı (Fail-Closed)."""
    bdir = tmp_path / "backups"
    veri_dir = core_backup.get_data_backup_dir(bdir)
    sample_file = veri_dir / "veri_db_20261223_030000.sql.gz"
    sample_file.write_bytes(b"secret-dump")

    monkeypatch.setenv("BACKUP_GPG_PASSPHRASE", "Parola123!")
    monkeypatch.setattr(core_backup, "find_gpg_binary", lambda: None)
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: "rclone")
    core_backup.save_backup_settings(
        cloud_enabled=True,
        rclone_remote="gdrive:MermerERP_Backups",
        retention_days=30,
        backup_dir=bdir,
    )

    rclone_called = False

    def fake_run(cmd, **kwargs):
        nonlocal rclone_called
        rclone_called = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup.subprocess, "run", fake_run)
    uploaded, err = core_backup.upload_file_to_cloud(sample_file, "veri", backup_dir=bdir)
    assert uploaded is False
    assert rclone_called is False
    assert err is not None and "gpg" in err.lower()


def test_admin_yedekleme_ui_displays_encryption_and_smtp_key_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Admin yedekleme ekranında şifresiz bulut uyarısı ve ERP_SMTP_KEY hatırlatması görünmeli."""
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
    monkeypatch.setenv("MERMER_BACKUP_DIR", str(bdir))
    monkeypatch.delenv("BACKUP_GPG_PASSPHRASE", raising=False)
    monkeypatch.delenv("BACKUP_GPG_RECIPIENT", raising=False)
    monkeypatch.delenv("BACKUP_RCLONE_CRYPT_MODE", raising=False)
    monkeypatch.setattr(core_backup, "find_rclone_binary", lambda: "rclone")

    with TestSession() as s:
        seed_default_company_and_admin(s)
        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert firma is not None and admin is not None
        firma_id, admin_id = firma.id, admin.id
        s.commit()

    app = create_app()
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = admin_id
        sess["aktif_firma_id"] = firma_id

    resp = client.get("/admin/yedekleme")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Şifresiz Bulut Yedeği Uyarısı" in html
    assert "ERP_SMTP_KEY" in html
    assert "docs/yedekleme_guvenligi.md" in html
