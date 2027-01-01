"""Merkezi Dijital Arşiv (`BelgeEkleri`) güvenli dosya saklama, doğrulama, okuma ve silme servisi.

Desteklenen kaynak tipleri: SEVKIYAT, SIPARIS, PROFORMA, FATURA, GELEN_FATURA, CARI.
İzin verilen uzantılar: PDF, JPG, JPEG, PNG (maksimum 15 MB).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime
from pathlib import Path

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, joinedload
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from core.audit import log_audit
from core.config import Config
from core.database import Base, safe_commit
from core.models import (
    BELGE_KAYNAK_TIPLERI,
    BELGE_TURU_KODLARI,
    BelgeEkleri,
)

ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".jpg", ".jpeg", ".png", ".webp"})
IMAGE_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp"})
EXT_TO_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

_TR_ASCII_MAP = str.maketrans(
    {
        "ç": "c",
        "Ç": "C",
        "ğ": "g",
        "Ğ": "G",
        "ı": "i",
        "İ": "I",
        "ö": "o",
        "Ö": "O",
        "ş": "s",
        "Ş": "S",
        "ü": "u",
        "Ü": "U",
    }
)


def get_upload_root() -> Path:
    """Merkezi evrak saklama kök dizinini döndürür ve yoksa oluşturur."""
    root = Path(Config.UPLOAD_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def sanitize_filename(original_name: str | None) -> tuple[str, str]:
    """Dosya adını Türkçe karakter normalize ederek ve path traversal temizleyerek döndürür."""
    raw = (original_name or "").strip().translate(_TR_ASCII_MAP)
    # Path ayraçlarını temizle
    raw = raw.replace("\\", "/").split("/")[-1]
    cleaned = secure_filename(raw)
    if not cleaned:
        return "", ""
    ext = Path(cleaned).suffix.lower()
    stem = Path(cleaned).stem
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "evrak"
    safe_name = f"{stem[:180]}{ext}"
    return safe_name, ext


def _validate_file_magic(raw_bytes: bytes, ext: str) -> bool:
    """Dosya içeriğinin (magic bytes) bildirilen PDF/JPG/PNG/WEBP uzantısıyla uyumlu olduğunu doğrular."""
    if not raw_bytes:
        return False
    if ext == ".pdf":
        return raw_bytes.startswith(b"%PDF")
    if ext in (".jpg", ".jpeg"):
        return raw_bytes.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return raw_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".webp":
        return len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"
    return False


def resolve_attachment_abs_path(belge: BelgeEkleri) -> Path | None:
    """Saklama yolunu kök dizin içinde kaldığını doğrulayarak mutlak Path olarak döndürür."""
    root = get_upload_root()
    try:
        candidate = (root / belge.saklama_yolu).resolve()
        candidate.relative_to(root)
        return candidate
    except (ValueError, OSError):
        return None


_KAYNAK_TIP_TO_TABLE: dict[str, str] = {
    "SEVKIYAT": "sevkiyatlar",
    "GCB": "gcb_kayitlari",
    "SIPARIS": "siparisler",
    "PROFORMA": "siparisler",
    "FATURA": "faturalar",
    "GELEN_FATURA": "gelen_faturalar",
    "CARI": "cariler",
    "NUMUNE": "numune_gonderimleri",
    "NUMUNE_KALEM": "numune_kalemleri",
    "REKLAMASYON": "reklamasyonlar",
}


def _validate_source_firma_ownership(
    session: Session,
    *,
    firma_id: int,
    kaynak_tip: str,
    kaynak_id: int,
) -> str | None:
    """Kaynak kaydın (varsa) verilen firma_id firmasına ait olduğunu doğrular."""
    table_name = _KAYNAK_TIP_TO_TABLE.get(kaynak_tip)
    if not table_name:
        return None
    tbl = Base.metadata.tables.get(table_name)
    if tbl is None or "firma_id" not in tbl.c:
        return None
    row = session.execute(
        select(tbl.c.firma_id).where(tbl.c.id == int(kaynak_id))
    ).first()
    if row is None:
        return "Seçili kaynak kayıt bulunamadı."
    if row.firma_id is not None and int(row.firma_id) != int(firma_id):
        return "Seçili kaynak kayıt aktif firmaya ait değil."
    return None


def save_attachment(
    session: Session,
    *,
    firma_id: int,
    kaynak_tip: str,
    kaynak_id: int,
    belge_turu: str,
    file_storage: FileStorage | None,
    aciklama: str | None = None,
    yukleyen_id: int | None = None,
    belge_kodu: str | None = None,
    allowed_extensions: frozenset[str] | None = None,
) -> tuple[BelgeEkleri | None, list[str]]:
    """Yüklenen PDF/JPG/PNG/WEBP dosyasını doğrular, diske güvenli kaydeder ve BelgeEkleri satırı oluşturur."""
    errors: list[str] = []
    kaynak_norm = (kaynak_tip or "").strip().upper()
    if kaynak_norm not in BELGE_KAYNAK_TIPLERI:
        return None, [f"Geçersiz kaynak tipi: {kaynak_tip}"]

    ownership_err = _validate_source_firma_ownership(
        session,
        firma_id=firma_id,
        kaynak_tip=kaynak_norm,
        kaynak_id=int(kaynak_id),
    )
    if ownership_err is not None:
        return None, [ownership_err]

    tur_norm = (belge_turu or "DIGER").strip().upper()
    if tur_norm not in BELGE_TURU_KODLARI:
        tur_norm = "DIGER"

    if file_storage is None or not (file_storage.filename or "").strip():
        return None, ["Yüklenecek bir dosya seçiniz."]

    permitted_exts = allowed_extensions if allowed_extensions is not None else ALLOWED_EXTENSIONS
    safe_name, ext = sanitize_filename(file_storage.filename)
    if ext not in permitted_exts:
        if allowed_extensions is None:
            return None, [
                "Yalnızca PDF, JPG, JPEG ve PNG uzantılı dosyalar yüklenebilir."
            ]
        ext_list = ", ".join(sorted(e.lstrip(".").upper() for e in permitted_exts))
        return None, [
            f"Yalnızca {ext_list} uzantılı dosyalar yüklenebilir."
        ]

    # İçeriği tek seferde oku ve boyut limitini kontrol et
    max_bytes = int(Config.MAX_ATTACHMENT_BYTES)
    raw_bytes = file_storage.read(max_bytes + 1)
    if not raw_bytes:
        return None, ["Seçilen dosya boş olamaz."]
    if len(raw_bytes) > max_bytes:
        return None, ["Dosya boyutu en fazla 15 MB olabilir."]

    if not _validate_file_magic(raw_bytes, ext):
        return None, [
            "Dosya içeriği uzantısıyla uyuşmuyor. Lütfen geçerli bir dosya yükleyin."
        ]

    mime_tipi = EXT_TO_MIME[ext]
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    now = datetime.now()
    rel_dir = Path(f"firma_{firma_id}") / kaynak_norm.lower() / str(kaynak_id)
    stored_filename = f"{now.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:10]}{ext}"
    rel_path = (rel_dir / stored_filename).as_posix()

    root = get_upload_root()
    abs_path = (root / rel_path).resolve()
    try:
        abs_path.relative_to(root)
    except ValueError:
        return None, ["Geçersiz dosya saklama yolu."]

    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(raw_bytes)

    belge = BelgeEkleri(
        firma_id=firma_id,
        kaynak_tip=kaynak_norm,
        kaynak_id=int(kaynak_id),
        belge_turu=tur_norm,
        dosya_adi=safe_name,
        saklama_yolu=rel_path,
        boyut=len(raw_bytes),
        mime_tipi=mime_tipi,
        sha256=file_sha256,
        aciklama=(aciklama or "").strip() or None,
        yukleyen_id=yukleyen_id,
        yukleme_tarihi=now,
    )
    session.add(belge)
    session.flush()

    audit_modul_map = {
        "PROFORMA": "SIPARIS",
        "GELEN_FATURA": "FATURA",
        "NUMUNE": "CARI",
        "NUMUNE_KALEM": "CARI",
    }
    log_audit(
        session,
        modul=audit_modul_map.get(kaynak_norm, kaynak_norm),
        islem_turu="OLUSTURMA",
        belge_kodu=belge_kodu or f"{kaynak_norm}#{kaynak_id}",
        gerekce=f"{belge.belge_turu_etiketi} yüklendi: {belge.dosya_adi} ({belge.boyut_metni})",
        sonraki={
            "belge_id": belge.id,
            "belge_turu": belge.belge_turu,
            "dosya_adi": belge.dosya_adi,
            "boyut": belge.boyut,
            "sha256": belge.sha256,
        },
        firma_id=firma_id,
    )

    ok, err = safe_commit(session)
    if not ok:
        try:
            abs_path.unlink(missing_ok=True)
        except OSError:
            pass
        errors.append(err or "Evrak veritabanına kaydedilemedi.")
        return None, errors
    return belge, []


def list_attachments(
    session: Session,
    *,
    firma_id: int | None,
    kaynak_tip: str,
    kaynak_id: int,
) -> list[BelgeEkleri]:
    """Belirtilen kaynağa ait tüm dijital arşiv evraklarını yeniden eskiye döndürür."""
    stmt = (
        select(BelgeEkleri)
        .options(joinedload(BelgeEkleri.yukleyen))
        .where(
            BelgeEkleri.kaynak_tip == kaynak_tip.strip().upper(),
            BelgeEkleri.kaynak_id == int(kaynak_id),
        )
    )
    if firma_id is not None:
        stmt = stmt.where(BelgeEkleri.firma_id == firma_id)
    stmt = stmt.order_by(desc(BelgeEkleri.yukleme_tarihi), desc(BelgeEkleri.id))
    return list(session.scalars(stmt).unique().all())


def list_attachments_by_sources(
    session: Session,
    *,
    firma_id: int | None,
    kaynak_tip: str,
    kaynak_ids: list[int] | set[int],
) -> dict[int, list[BelgeEkleri]]:
    """Verilen kaynak ID listesi için tüm ekleri tek sorguda (N+1 olmadan) gruplayarak döndürür."""
    clean_ids = [int(i) for i in kaynak_ids if i]
    if not clean_ids:
        return {}
    stmt = (
        select(BelgeEkleri)
        .options(joinedload(BelgeEkleri.yukleyen))
        .where(
            BelgeEkleri.kaynak_tip == kaynak_tip.strip().upper(),
            BelgeEkleri.kaynak_id.in_(clean_ids),
        )
        .order_by(desc(BelgeEkleri.yukleme_tarihi), desc(BelgeEkleri.id))
    )
    if firma_id is not None:
        stmt = stmt.where(BelgeEkleri.firma_id == firma_id)
    grouped: dict[int, list[BelgeEkleri]] = {}
    for belge in session.scalars(stmt).unique().all():
        grouped.setdefault(int(belge.kaynak_id), []).append(belge)
    return grouped


def count_attachments_by_source(
    session: Session,
    *,
    firma_id: int | None,
    kaynak_tip: str,
    kaynak_ids: list[int] | set[int],
) -> dict[int, int]:
    """Verilen kaynak ID listesi için evrak sayılarını toplu (N+1 olmadan) döndürür."""
    clean_ids = [int(i) for i in kaynak_ids if i]
    if not clean_ids:
        return {}
    stmt = (
        select(BelgeEkleri.kaynak_id, func.count(BelgeEkleri.id))
        .where(
            BelgeEkleri.kaynak_tip == kaynak_tip.strip().upper(),
            BelgeEkleri.kaynak_id.in_(clean_ids),
        )
        .group_by(BelgeEkleri.kaynak_id)
    )
    if firma_id is not None:
        stmt = stmt.where(BelgeEkleri.firma_id == firma_id)
    return {int(kid): int(cnt) for kid, cnt in session.execute(stmt).all()}


def get_attachment(
    session: Session,
    belge_id: int,
    *,
    firma_id: int | None = None,
    kaynak_tip: str | None = None,
    kaynak_id: int | None = None,
) -> BelgeEkleri | None:
    """Firma ve kaynak doğrulamalı tekil evrak kaydını döndürür."""
    belge = session.get(BelgeEkleri, belge_id)
    if belge is None:
        return None
    if firma_id is not None and belge.firma_id != firma_id:
        return None
    if kaynak_tip is not None and belge.kaynak_tip != kaynak_tip.strip().upper():
        return None
    if kaynak_id is not None and belge.kaynak_id != int(kaynak_id):
        return None
    return belge


def read_attachment_bytes(belge: BelgeEkleri) -> bytes | None:
    """Evrak dosyasının ham baytlarını diskten güvenli okur ve varsa SHA-256 bütünlüğünü doğrular."""
    abs_path = resolve_attachment_abs_path(belge)
    if abs_path is None or not abs_path.is_file():
        return None
    try:
        data = abs_path.read_bytes()
    except OSError:
        return None
    expected = (belge.sha256 or "").strip().lower()
    if expected:
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise ValueError(
                f"Belge bütünlük doğrulaması başarısız ({belge.dosya_adi}): "
                f"beklenen SHA-256 {expected}, okunan {actual}."
            )
    return data


def _check_source_invoice_deletable(
    session: Session,
    kaynak_tip: str,
    kaynak_id: int,
) -> str | None:
    """FATURA / GELEN_FATURA kaynaklı eklerde ana belge TASLAK değilse silmeyi engeller."""
    tip = (kaynak_tip or "").strip().upper()
    if tip == "FATURA":
        tbl = Base.metadata.tables.get("faturalar")
        if tbl is not None:
            row = session.execute(
                select(tbl.c.durum, tbl.c.cari_hareket_id).where(tbl.c.id == kaynak_id)
            ).first()
            if row is not None and (row.durum != "TASLAK" or row.cari_hareket_id is not None):
                return (
                    f"'{row.durum}' durumundaki satış faturasına ait belge ekleri VUK muhafaza "
                    "yükümlülüğü gereği fiziksel olarak silinemez; yalnızca TASLAK belgelerin ekleri silinebilir."
                )
    elif tip == "GELEN_FATURA":
        tbl = Base.metadata.tables.get("gelen_faturalar")
        if tbl is not None:
            row = session.execute(
                select(tbl.c.durum, tbl.c.cari_hareket_id, tbl.c.onay_tarihi).where(
                    tbl.c.id == kaynak_id
                )
            ).first()
            if row is not None and (
                row.durum != "TASLAK"
                or row.cari_hareket_id is not None
                or row.onay_tarihi is not None
            ):
                return (
                    f"'{row.durum}' durumundaki gelen faturaya ait belge ekleri VUK muhafaza "
                    "yükümlülüğü gereği fiziksel olarak silinemez; yalnızca TASLAK belgelerin ekleri silinebilir."
                )
    return None


def delete_attachment(
    session: Session,
    belge: BelgeEkleri,
    *,
    belge_kodu: str | None = None,
) -> tuple[bool, list[str]]:
    """Evrak kaydını veritabanından ve diskten siler, denetim izine yazar."""
    guard_err = _check_source_invoice_deletable(session, belge.kaynak_tip, belge.kaynak_id)
    if guard_err is not None:
        return False, [guard_err]

    abs_path = resolve_attachment_abs_path(belge)
    firma_id = belge.firma_id
    kaynak_tip = belge.kaynak_tip
    kaynak_id = belge.kaynak_id
    dosya_adi = belge.dosya_adi
    belge_turu = belge.belge_turu

    audit_modul_map = {
        "PROFORMA": "SIPARIS",
        "GELEN_FATURA": "FATURA",
        "NUMUNE": "CARI",
        "NUMUNE_KALEM": "CARI",
    }
    session.delete(belge)
    log_audit(
        session,
        modul=audit_modul_map.get(kaynak_tip, kaynak_tip),
        islem_turu="SILME",
        belge_kodu=belge_kodu or f"{kaynak_tip}#{kaynak_id}",
        gerekce=f"Evrak silindi: {dosya_adi}",
        onceki={"belge_turu": belge_turu, "dosya_adi": dosya_adi},
        firma_id=firma_id,
    )
    ok, err = safe_commit(session)
    if not ok:
        return False, [err or "Evrak silinemedi."]

    if abs_path is not None:
        try:
            abs_path.unlink(missing_ok=True)
        except OSError:
            pass
    return True, []


def stage_delete_attachments_for_source(
    session: Session,
    *,
    firma_id: int | None,
    kaynak_tip: str,
    kaynak_id: int,
) -> tuple[list[dict[str, object]], list[Path]]:
    """Belirtilen kaynağa bağlı tüm BelgeEkleri kayıtlarını mevcut transaction içinde siler.

    Fiziksel dosya yollarını döndürür; çağıran taraf commit başarılı olduktan sonra
    ``unlink_attachment_files(...)`` ile diskten temizler.
    """
    guard_err = _check_source_invoice_deletable(session, kaynak_tip, kaynak_id)
    if guard_err is not None:
        raise ValueError(guard_err)

    belgeler = list_attachments(
        session,
        firma_id=firma_id,
        kaynak_tip=kaynak_tip,
        kaynak_id=kaynak_id,
    )
    deleted_meta: list[dict[str, object]] = []
    paths_to_unlink: list[Path] = []
    for belge in belgeler:
        abs_path = resolve_attachment_abs_path(belge)
        if abs_path is not None:
            paths_to_unlink.append(abs_path)
        deleted_meta.append(
            {
                "belge_id": belge.id,
                "belge_turu": belge.belge_turu,
                "dosya_adi": belge.dosya_adi,
            }
        )
        session.delete(belge)
    if belgeler:
        session.flush()
    return deleted_meta, paths_to_unlink


def unlink_attachment_files(paths: list[Path]) -> None:
    """Commit sonrası fiziksel ek dosyalarını ve boş kalan kaynak alt klasörünü güvenle siler."""
    root = get_upload_root()
    parents_to_check: set[Path] = set()
    for abs_path in paths:
        try:
            abs_path.relative_to(root)
            abs_path.unlink(missing_ok=True)
            parents_to_check.add(abs_path.parent)
        except (ValueError, OSError):
            pass

    for parent in parents_to_check:
        try:
            if parent != root:
                parent.relative_to(root)
                if parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
        except (ValueError, OSError):
            pass
