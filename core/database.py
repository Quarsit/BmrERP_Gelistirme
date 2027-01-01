"""SQLAlchemy 2.0 ORM motoru, oturum yönetimi, idempotent şema yükseltme ve seed yardımcıları."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from flask import Flask, g, has_request_context


def _ensure_postgres_client_runtime() -> None:
    """Windows Uygulama Denetimi (Smart App Control) psycopg_binary DLL'ini engellerse
    lokal PostgreSQL kurulumundaki imzalı libpq.dll ile pure-Python psycopg'yi etkinleştirir."""
    if sys.platform != "win32":
        return

    try:
        import psycopg_binary  # noqa: F401
        return
    except ImportError:
        pass

    pg_root = Path(r"C:\Program Files\PostgreSQL")
    if pg_root.exists():
        candidates = sorted(
            (p / "bin" for p in pg_root.iterdir() if p.is_dir() and (p / "bin" / "libpq.dll").exists()),
            key=lambda p: p.parent.name,
            reverse=True,
        )
        for bin_dir in candidates:
            bin_str = str(bin_dir)
            if bin_str not in os.environ.get("PATH", ""):
                os.environ["PATH"] = bin_str + os.pathsep + os.environ.get("PATH", "")
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(bin_str)
            os.environ.setdefault("PSYCOPG_IMPL", "python")
            break


_ensure_postgres_client_runtime()

from typing import Any

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from core.config import Config


class Base(DeclarativeBase):
    """Tüm MermerERP ORM modellerinin ortak taban sınıfı."""


engine = create_engine(
    Config.DATABASE_URL,
    echo=Config.SQLALCHEMY_ECHO,
    pool_pre_ping=True,
    future=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    class_=Session,
)

logger = logging.getLogger(__name__)

_AUTO_FIRMA_TABLENAMES: frozenset[str] = frozenset(
    {
        "cariler",
        "urunler",
        "kasa_banka",
        "depolar",
        "stok_lotlari",
        "cari_kisiler",
        "cari_temaslar",
        "numune_gonderimleri",
        "numune_kalemleri",
    }
)


@event.listens_for(Session, "before_flush")
def _auto_assign_default_firma_id_on_flush(
    session: Session,
    flush_context: object,
    instances: object,
) -> None:
    """Firma bazlı ana/alt kartlar firma_id verilmeden oluşturulduğunda aktif istek firmasını atar; bağlam yoksa hata fırlatır."""
    _ = (flush_context, instances)
    targets = [
        obj
        for obj in session.new
        if getattr(obj.__class__, "__tablename__", None) in _AUTO_FIRMA_TABLENAMES
        and getattr(obj, "firma_id", None) is None
    ]
    if not targets:
        return

    active_fid: int | None = None
    if has_request_context():
        raw_fid = getattr(g, "active_firma_id", None)
        if raw_fid is not None:
            active_fid = int(raw_fid)

    if active_fid is None and not has_request_context():
        firmalar_tbl = Base.metadata.tables.get("firmalar")
        if firmalar_tbl is not None:
            conn = session.connection()
            firma_ids = conn.execute(select(firmalar_tbl.c.id).limit(2)).scalars().all()
            if len(firma_ids) == 1:
                active_fid = int(firma_ids[0])
                missing_tables = sorted(
                    {
                        getattr(obj.__class__, "__tablename__", obj.__class__.__name__)
                        for obj in targets
                    }
                )
                logger.warning(
                    "firma_id eksik (%s): istek bağlamı dışında tek mevcut firma (id=%s) atandı.",
                    ", ".join(missing_tables),
                    active_fid,
                )

    if active_fid is None:
        missing_tables = sorted(
            {getattr(obj.__class__, "__tablename__", obj.__class__.__name__) for obj in targets}
        )
        raise ValueError(
            "firma_id eksik: Aktif firma bağlamı (g.active_firma_id) olmadan veya çoklu firma "
            f"ortamında belirsiz şekilde {', '.join(missing_tables)} kaydı oluşturulamaz."
        )

    for obj in targets:
        obj.firma_id = active_fid


def get_db() -> Session:
    """Aktif Flask isteği için SQLAlchemy oturumu döndürür (istek başına tek oturum)."""
    if "db" not in g:
        g.db = SessionLocal()
    return g.db


def apply_for_update(session: Session, stmt: Any) -> Any:
    """PostgreSQL'de sorguya `FOR UPDATE` satır kilidi ekler; SQLite'ta güvenli no-op."""
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        return stmt.with_for_update()
    return stmt


def lock_for_update(session: Session, model: type[Any], obj_id: int) -> Any:
    """PostgreSQL'de `SELECT ... FOR UPDATE` satır kilidi alır (`populate_existing=True`).

    SQLite gibi satır kilidini desteklemeyen veritabanlarında güvenli no-op olarak çalışır.
    """
    stmt = apply_for_update(session, select(model).where(model.id == int(obj_id)))
    return session.execute(stmt.execution_options(populate_existing=True)).scalar_one_or_none()


def close_db(exc: BaseException | None = None) -> None:
    """Flask istek sonunda açık veritabanı oturumunu güvenli şekilde kapatır."""
    db: Session | None = g.pop("db", None)
    if db is not None:
        if exc is not None:
            db.rollback()
        db.close()


def init_app_db(app: Flask) -> None:
    """Flask uygulamasına oturum temizleme kancasını bağlar."""
    app.teardown_appcontext(close_db)


@contextmanager
def db_session() -> Iterator[Session]:
    """CLI komutları veya arka plan işlemleri için güvenli oturum context manager."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def safe_commit(session: Session, duplicate_message: str | None = None) -> tuple[bool, str | None]:
    """Değişiklikleri güvenli şekilde commit eder; hata durumunda otomatik rollback yapar."""
    try:
        session.commit()
        return True, None
    except IntegrityError as exc:
        session.rollback()
        detail = str(exc.orig) if exc.orig else str(exc)
        if duplicate_message:
            return False, duplicate_message
        if "unique" in detail.lower() or "duplicate" in detail.lower():
            return False, "Aynı benzersiz kod veya tarih ile kayıt zaten mevcut."
        return False, f"Veri bütünlüğü hatası oluştu: {detail}"
    except OperationalError as exc:
        session.rollback()
        return False, f"Veritabanı bağlantı hatası: {exc.orig or exc}"
    except SQLAlchemyError as exc:
        session.rollback()
        return False, f"Veritabanı işlemi başarısız oldu: {exc}"


DEFAULT_ADMIN_INITIAL_PASSWORD = "123456"


def _upgrade_existing_postgres_schema() -> None:
    """Mevcut PostgreSQL tablolarına yeni sütun ve tip genişletmelerini idempotent uygular.

    Bakım Notu / Alembic Migration Eşlemesi:
    - ``0001_baseline``: Tüm güncel ORM tablolarını (`Base.metadata.create_all(..., checkfirst=True)`)
      temsil eder. Bu fonksiyondaki tarihsel ``ALTER TABLE`` / ``CREATE TABLE`` / indeks ve P0-2
      bileşik tekillik (``(firma_id, kod)``) blokları, ``0001_baseline`` öncesi canlı PostgreSQL
      kurulumlarını geriye dönük idempotent hizalamak için korunmaktadır.
    - ``0002_gtip_and_sha256``: 7 tablodaki ``gtip_kodu`` sütun ve indekslerini karşılar
      (``belge_ekleri.sha256`` ise yalnızca Alembic ``0002_gtip_and_sha256`` ve ORM modelinde yönetilir).
    - ``0003_sales_file_expenses``: ``kasa_banka_hareketleri`` ve ``gelen_faturalar`` üzerindeki
      ``siparis_id``, ``sevkiyat_id``, ``gider_turu`` alanları bu fonksiyonda yer almaz; yalnızca
      Alembic ile yönetilir.
    - Yeni şema değişiklikleri bu fonksiyona değil, yeni Alembic revizyon dosyalarına eklenmelidir.
    """
    if engine.dialect.name != "postgresql":
        return

    ddl_statements = [
        # Cari çoklu rol desteği için sütun genişletmesi
        "ALTER TABLE cariler ALTER COLUMN cari_tipi TYPE VARCHAR(160)",
        "ALTER TABLE urunler ALTER COLUMN yuzey_islemi TYPE VARCHAR(80)",
        # Stok lotları yeni doğal taş alanları
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS kategori VARCHAR(20)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS cinsi VARCHAR(120)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS tas_cinsi_id INTEGER REFERENCES tas_cinsleri(id) ON DELETE SET NULL",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS yuzey_islemi VARCHAR(80)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS yuzey_islemi_id INTEGER REFERENCES yuzey_islemleri(id) ON DELETE SET NULL",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS mense VARCHAR(120)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS blok_no VARCHAR(60)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS kasa_no VARCHAR(60)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS plaka_baslangic_no VARCHAR(40)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS kaynak VARCHAR(32)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS alis_tipi VARCHAR(40)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS fiyatlandirma_birimi VARCHAR(16)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS yukseklik_cm NUMERIC(10, 2)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS tonaj NUMERIC(15, 3)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS hacim_m3 NUMERIC(15, 3)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS kasa_adedi INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS kasa_ici_adet INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS fatura_durumu VARCHAR(64)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS fatura_no VARCHAR(60)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS fatura_tarihi DATE",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS nakliye_dahil BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS kdv_dahil BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS fatura_islendi BOOLEAN NOT NULL DEFAULT FALSE",
        # Çok firmalı (Multi-Company) firma_id sütunları
        "ALTER TABLE cariler ADD COLUMN IF NOT EXISTS firma_id INTEGER REFERENCES firmalar(id) ON DELETE RESTRICT",
        "ALTER TABLE urunler ADD COLUMN IF NOT EXISTS firma_id INTEGER REFERENCES firmalar(id) ON DELETE RESTRICT",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS firma_id INTEGER REFERENCES firmalar(id) ON DELETE RESTRICT",
        "ALTER TABLE depolar ADD COLUMN IF NOT EXISTS firma_id INTEGER REFERENCES firmalar(id) ON DELETE RESTRICT",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS firma_id INTEGER REFERENCES firmalar(id) ON DELETE RESTRICT",
        "ALTER TABLE stok_hareketleri ADD COLUMN IF NOT EXISTS firma_id INTEGER REFERENCES firmalar(id) ON DELETE RESTRICT",
        # Faz 2 Siparişler Satış Türü & Türk Vergi Mevzuatı (KDV / İhraç Kayıtlı / Tevkifat) sütunları
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS satis_turu VARCHAR(24) NOT NULL DEFAULT 'IHRACAT'",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS kdv_orani NUMERIC(5, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS tevkifat_orani VARCHAR(10)",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS kdv_matrahi NUMERIC(15, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS hesaplanan_kdv NUMERIC(15, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS tevkif_edilen_kdv NUMERIC(15, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS cariye_yansiyan_kdv NUMERIC(15, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS cari_borc_tutari NUMERIC(15, 2) NOT NULL DEFAULT 0.00",
        "UPDATE siparisler SET kdv_matrahi = genel_toplam, cari_borc_tutari = genel_toplam WHERE kdv_matrahi = 0 AND genel_toplam > 0",
        # Taş cinsleri özgül ağırlık desteği
        "ALTER TABLE tas_cinsleri ADD COLUMN IF NOT EXISTS ozgul_agirlik NUMERIC(6, 2) DEFAULT 2.70",
        # Tekil plaka stok takibi ve ağırlık alanları
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS plaka_sira_no INTEGER",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS ana_lot_kodu VARCHAR(60)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS bundle_no VARCHAR(32)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS agirlik_kg NUMERIC(12, 2)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS birim_agirlik NUMERIC(6, 2)",
        # Şirket kısaltması (belge numaralandırma öneki)
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS kisa_kod VARCHAR(10)",
        # Sipariş kalemi birim bazlı ağırlık (kg) & sipariş revizyon / gerekçeli iptal alanları
        "ALTER TABLE siparis_kalemleri ADD COLUMN IF NOT EXISTS birim_agirlik NUMERIC(12, 3)",
        "ALTER TABLE siparis_kalemleri ALTER COLUMN birim_agirlik TYPE NUMERIC(12, 3)",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS revizyon_no INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS ana_siparis_id INTEGER REFERENCES siparisler(id) ON DELETE SET NULL",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS durum_aciklamasi TEXT",
        # Çok kalemli stok hareketi / transfer ortak sevkiyat referans numarası
        "ALTER TABLE stok_hareketleri ADD COLUMN IF NOT EXISTS belge_no VARCHAR(60)",
        "CREATE INDEX IF NOT EXISTS ix_stok_hareketleri_belge_no ON stok_hareketleri (belge_no)",
        # Stok Detay, Kaynak Zinciri (Lineage) ve Tedarik / Fatura genişletmeleri
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS tedarikci_cari_id INTEGER REFERENCES cariler(id) ON DELETE SET NULL",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS mensei VARCHAR(80)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS alis_fatura_no VARCHAR(60)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS alis_fatura_tarihi DATE",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS kaynak_lot_id INTEGER REFERENCES stok_lotlari(id) ON DELETE SET NULL",
        "ALTER TABLE stok_lotlari ALTER COLUMN alis_tipi TYPE VARCHAR(60)",
        "CREATE INDEX IF NOT EXISTS ix_stok_lotlari_kaynak_lot_id ON stok_lotlari (kaynak_lot_id)",
        "UPDATE stok_lotlari SET tedarikci_cari_id = tedarikci_id WHERE tedarikci_cari_id IS NULL AND tedarikci_id IS NOT NULL",
        "UPDATE stok_lotlari SET mensei = LEFT(mense, 80) WHERE mensei IS NULL AND mense IS NOT NULL",
        "UPDATE stok_lotlari SET alis_fatura_no = fatura_no WHERE alis_fatura_no IS NULL AND fatura_no IS NOT NULL",
        "UPDATE stok_lotlari SET alis_fatura_tarihi = fatura_tarihi WHERE alis_fatura_tarihi IS NULL AND fatura_tarihi IS NOT NULL",
        # Stok Maliyet Kalemleri: KDV ayrımı, Tedarikçi cari ve Cari Hareket entegrasyonu
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS tedarikci_cari_id INTEGER REFERENCES cariler(id) ON DELETE SET NULL",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS kdv_orani NUMERIC(5, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS kdv_dahil BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS net_tutar NUMERIC(14, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS kdv_tutari NUMERIC(14, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS brut_tutar NUMERIC(14, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS cari_hareket_id INTEGER REFERENCES cari_hareketleri(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_stok_maliyet_kalemleri_tedarikci_cari_id ON stok_maliyet_kalemleri (tedarikci_cari_id)",
        "CREATE INDEX IF NOT EXISTS ix_stok_maliyet_kalemleri_cari_hareket_id ON stok_maliyet_kalemleri (cari_hareket_id)",
        "UPDATE stok_maliyet_kalemleri SET net_tutar = tutar, kdv_tutari = 0.00, brut_tutar = tutar WHERE net_tutar = 0 AND brut_tutar = 0 AND tutar > 0",
        # Faz 3 Üretim & Fason Kesim Emirleri sütun doğrulaması (idempotent)
        "ALTER TABLE uretim_emirleri ADD COLUMN IF NOT EXISTS kaynak_blok_maliyet_usd NUMERIC(14, 2)",
        "ALTER TABLE uretim_emirleri ADD COLUMN IF NOT EXISTS fason_net_usd NUMERIC(14, 2)",
        "ALTER TABLE uretim_emirleri ADD COLUMN IF NOT EXISTS toplam_maliyet_usd NUMERIC(14, 2)",
        "ALTER TABLE uretim_emirleri ADD COLUMN IF NOT EXISTS baslangic_plaka_no INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE uretim_emirleri ADD COLUMN IF NOT EXISTS haric_plaka_nolari TEXT",
        # Kapsamlı Cari Hesap & Çok Yönlü Cari Hareket genişletmeleri
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS vade_tarihi DATE",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS islem_alt_tipi VARCHAR(40)",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS yon VARCHAR(10)",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS sozlesme_kuru_mu BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS uygulanan_kur NUMERIC(12, 4)",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS kasa_banka_hesap_id INTEGER",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS kasa_banka_hareket_id INTEGER",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS bagli_fatura_id INTEGER",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS bagli_siparis_id INTEGER",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS karsi_cari_id INTEGER",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_vade_tarihi ON cari_hareketleri (vade_tarihi)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_islem_alt_tipi ON cari_hareketleri (islem_alt_tipi)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_yon ON cari_hareketleri (yon)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_kasa_banka_hesap_id ON cari_hareketleri (kasa_banka_hesap_id)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_kasa_banka_hareket_id ON cari_hareketleri (kasa_banka_hareket_id)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_bagli_fatura_id ON cari_hareketleri (bagli_fatura_id)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_bagli_siparis_id ON cari_hareketleri (bagli_siparis_id)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_karsi_cari_id ON cari_hareketleri (karsi_cari_id)",
        "UPDATE cari_hareketleri SET islem_alt_tipi = hareket_tipi WHERE islem_alt_tipi IS NULL",
        "UPDATE cari_hareketleri SET yon = CASE WHEN borc > 0 THEN 'BORC' ELSE 'ALACAK' END WHERE yon IS NULL",
        "UPDATE cari_hareketleri SET uygulanan_kur = kur_degeri WHERE uygulanan_kur IS NULL",
        # Satış Faturası satırlarının doğrudan stok lotuna bağlanması
        "ALTER TABLE fatura_kalemleri ADD COLUMN IF NOT EXISTS stok_lot_id INTEGER",
        "CREATE INDEX IF NOT EXISTS ix_fatura_kalemleri_stok_lot_id ON fatura_kalemleri (stok_lot_id)",
        # Banka Hesabı detay alanları (Şube, Hesap No, IBAN, SWIFT, Lehtar) ve Proforma/Fatura banka bağlantısı
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS banka_adi VARCHAR(120)",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS sube_adi VARCHAR(120)",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS sube_kodu VARCHAR(32)",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS hesap_no VARCHAR(64)",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS iban VARCHAR(40)",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS swift_kodu VARCHAR(20)",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS hesap_sahibi VARCHAR(160)",
        "ALTER TABLE kasa_banka ADD COLUMN IF NOT EXISTS cek_kullanimi_var BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE cek_senetler ADD COLUMN IF NOT EXISTS kocan_id INTEGER REFERENCES cek_kocanlari(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_cek_senetler_kocan_id ON cek_senetler (kocan_id)",
        "ALTER TABLE cek_kocanlari ADD COLUMN IF NOT EXISTS para_birimi VARCHAR(3) NOT NULL DEFAULT 'TRY'",
        "CREATE INDEX IF NOT EXISTS ix_cek_kocanlari_para_birimi ON cek_kocanlari (para_birimi)",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS banka_hesap_id INTEGER REFERENCES kasa_banka(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_siparisler_banka_hesap_id ON siparisler (banka_hesap_id)",
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS banka_hesap_id INTEGER REFERENCES kasa_banka(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_faturalar_banka_hesap_id ON faturalar (banka_hesap_id)",
        # Belge bazlı Kur Farkı Muafiyeti & Kur Farkı İşlendi bayrakları
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS kur_farkina_tabi BOOLEAN NOT NULL DEFAULT TRUE",
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS kur_farki_islendi BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS kur_farkina_tabi BOOLEAN NOT NULL DEFAULT TRUE",
        "ALTER TABLE cari_hareketleri ADD COLUMN IF NOT EXISTS kur_farki_islendi BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS kur_farkina_tabi BOOLEAN NOT NULL DEFAULT TRUE",
        "ALTER TABLE stok_maliyet_kalemleri ADD COLUMN IF NOT EXISTS kur_farki_islendi BOOLEAN NOT NULL DEFAULT FALSE",
        "CREATE INDEX IF NOT EXISTS ix_faturalar_kur_farkina_tabi ON faturalar (kur_farkina_tabi)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_kur_farkina_tabi ON cari_hareketleri (kur_farkina_tabi)",
        "CREATE INDEX IF NOT EXISTS ix_cari_hareketleri_kur_farki_islendi ON cari_hareketleri (kur_farki_islendi)",
        "CREATE INDEX IF NOT EXISTS ix_stok_maliyet_kur_farkina_tabi ON stok_maliyet_kalemleri (kur_farkina_tabi)",
        # Birim, Hub ve Kart bazlı kullanıcı yetkilendirme sütunları
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS birim VARCHAR(40)",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS izinli_hublar TEXT",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS izinli_kartlar TEXT",
        "CREATE INDEX IF NOT EXISTS ix_kullanicilar_birim ON kullanicilar (birim)",
        # Kurumsal E-Posta (SMTP + IMAP) sütunları — Firmalar & Kullanicilar
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS smtp_sunucu VARCHAR(200)",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS smtp_port INTEGER DEFAULT 587",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS smtp_guvenlik VARCHAR(10) DEFAULT 'tls'",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS smtp_kullanici VARCHAR(200)",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS smtp_parola_enc TEXT",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS imap_sunucu VARCHAR(200)",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS imap_port INTEGER DEFAULT 993",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS gonderen_ad VARCHAR(160)",
        "ALTER TABLE firmalar ADD COLUMN IF NOT EXISTS gonderen_adres VARCHAR(200)",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS smtp_sunucu VARCHAR(200)",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS smtp_port INTEGER DEFAULT 587",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS smtp_guvenlik VARCHAR(10) DEFAULT 'tls'",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS smtp_kullanici VARCHAR(200)",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS smtp_parola_enc TEXT",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS imap_sunucu VARCHAR(200)",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS imap_port INTEGER DEFAULT 993",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS gonderen_ad VARCHAR(160)",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS gonderen_adres VARCHAR(200)",
        # İhracat Operasyon & Gümrük Evrakları — Sevkiyatlar genişletmesi
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS gcb_no VARCHAR(60)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS bl_no VARCHAR(60)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS gemi_adi VARCHAR(120)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS sefer_no VARCHAR(60)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS yukleme_limani VARCHAR(120)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS varis_limani VARCHAR(120)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS etd_tarihi DATE",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS eta_tarihi DATE",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS free_time_bitis DATE",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS hat_acente VARCHAR(120)",
        "CREATE INDEX IF NOT EXISTS ix_sevkiyatlar_gcb_no ON sevkiyatlar (gcb_no)",
        "CREATE INDEX IF NOT EXISTS ix_sevkiyatlar_bl_no ON sevkiyatlar (bl_no)",
        "CREATE INDEX IF NOT EXISTS ix_sevkiyatlar_etd_tarihi ON sevkiyatlar (etd_tarihi)",
        "CREATE INDEX IF NOT EXISTS ix_sevkiyatlar_eta_tarihi ON sevkiyatlar (eta_tarihi)",
        "CREATE INDEX IF NOT EXISTS ix_sevkiyatlar_free_time_bitis ON sevkiyatlar (free_time_bitis)",
        # BM Ülkeleri & Cari ülke kodu standardizasyonu
        "ALTER TABLE cariler ADD COLUMN IF NOT EXISTS ulke_kodu VARCHAR(2)",
        "CREATE INDEX IF NOT EXISTS ix_cariler_ulke_kodu ON cariler (ulke_kodu)",
        # Paket 5: Reklamasyon kredisi indirim tutarı sütunları (Proforma & Satış Faturası)
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS reklamasyon_indirim_tutari NUMERIC(15, 2) NOT NULL DEFAULT 0.00",
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS reklamasyon_indirim_tutari NUMERIC(15, 2) NOT NULL DEFAULT 0.00",
        # Paket 5 RBAC: Kullanıcı bazlı reklamasyon / indirim onay yetkisi & onay izleme alanları
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS reklamasyon_indirim_onay BOOLEAN NOT NULL DEFAULT FALSE",
        "ALTER TABLE reklamasyonlar ADD COLUMN IF NOT EXISTS onaylayan_id INTEGER REFERENCES kullanicilar(id) ON DELETE SET NULL",
        "ALTER TABLE reklamasyonlar ADD COLUMN IF NOT EXISTS onay_tarihi TIMESTAMP",
        # Paket 5 Konsinye & Satıştan İade: Kaynak fatura ödeme durumu (ODENMEDI / ODENDI)
        "ALTER TABLE konsinye_kayitlari ADD COLUMN IF NOT EXISTS kaynak_odeme_durumu VARCHAR(20) NOT NULL DEFAULT 'ODENMEDI'",
        "ALTER TABLE satis_iadeleri ADD COLUMN IF NOT EXISTS kaynak_odeme_durumu VARCHAR(20) NOT NULL DEFAULT 'ODENMEDI'",
        # Merkezi Limanlar & GTİP / HS Kodları entegrasyon sütunları
        "ALTER TABLE urunler ADD COLUMN IF NOT EXISTS gtip_kodu VARCHAR(32)",
        "ALTER TABLE stok_lotlari ADD COLUMN IF NOT EXISTS gtip_kodu VARCHAR(32)",
        "ALTER TABLE siparisler ADD COLUMN IF NOT EXISTS gtip_kodu VARCHAR(32)",
        "ALTER TABLE siparis_kalemleri ADD COLUMN IF NOT EXISTS gtip_kodu VARCHAR(32)",
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS gtip_kodu VARCHAR(32)",
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS yukleme_limani VARCHAR(120)",
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS varis_limani VARCHAR(120)",
        "ALTER TABLE fatura_kalemleri ADD COLUMN IF NOT EXISTS gtip_kodu VARCHAR(32)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS gtip_kodu VARCHAR(32)",
        # Güvenlik sertleştirme: Oturum sürüm takibi (şifre/rol değişikliğinde eski oturumları düşürme)
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS oturum_surum INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE kullanicilar ADD COLUMN IF NOT EXISTS sifre_degistir_zorunlu BOOLEAN NOT NULL DEFAULT FALSE",
        # Kur türü (TCMB Döviz Alış / Satış) ve ithalat gümrük beyanname alanları
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS kur_turu VARCHAR(10) NOT NULL DEFAULT 'satis'",
        "ALTER TABLE gelen_faturalar ADD COLUMN IF NOT EXISTS gumruk_beyanname_tarihi DATE",
        "ALTER TABLE gelen_faturalar ADD COLUMN IF NOT EXISTS gumruk_beyanname_kuru NUMERIC(12, 4)",
        # Paket 2A: Sabit Giderler, Manuel Nakit Plan Kalemleri ve KDV İade Dosyaları (idempotent)
        """CREATE TABLE IF NOT EXISTS sabit_giderler (
            id SERIAL PRIMARY KEY,
            firma_id INTEGER NOT NULL REFERENCES firmalar(id) ON DELETE RESTRICT,
            ad VARCHAR(140) NOT NULL,
            kategori VARCHAR(40) NOT NULL DEFAULT 'DIGER',
            tutar NUMERIC(15, 2) NOT NULL DEFAULT 0.00,
            para_birimi VARCHAR(3) NOT NULL DEFAULT 'TRY',
            odeme_gunu INTEGER NOT NULL DEFAULT 1,
            kdv_orani NUMERIC(5, 2),
            aktif BOOLEAN NOT NULL DEFAULT TRUE,
            aciklama TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "CREATE INDEX IF NOT EXISTS ix_sabit_giderler_firma_id ON sabit_giderler (firma_id)",
        "CREATE INDEX IF NOT EXISTS ix_sabit_giderler_kategori ON sabit_giderler (kategori)",
        "CREATE INDEX IF NOT EXISTS ix_sabit_giderler_aktif ON sabit_giderler (aktif)",
        """CREATE TABLE IF NOT EXISTS nakit_plan_kalemleri (
            id SERIAL PRIMARY KEY,
            firma_id INTEGER NOT NULL REFERENCES firmalar(id) ON DELETE RESTRICT,
            tarih DATE NOT NULL,
            yon VARCHAR(10) NOT NULL DEFAULT 'CIKIS',
            aciklama VARCHAR(250) NOT NULL,
            tutar NUMERIC(15, 2) NOT NULL DEFAULT 0.00,
            para_birimi VARCHAR(3) NOT NULL DEFAULT 'TRY',
            gerceklesti BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "CREATE INDEX IF NOT EXISTS ix_nakit_plan_kalemleri_firma_id ON nakit_plan_kalemleri (firma_id)",
        "CREATE INDEX IF NOT EXISTS ix_nakit_plan_kalemleri_tarih ON nakit_plan_kalemleri (tarih)",
        "CREATE INDEX IF NOT EXISTS ix_nakit_plan_kalemleri_yon ON nakit_plan_kalemleri (yon)",
        "CREATE INDEX IF NOT EXISTS ix_nakit_plan_kalemleri_gerceklesti ON nakit_plan_kalemleri (gerceklesti)",
        "ALTER TABLE nakit_plan_kalemleri ADD COLUMN IF NOT EXISTS kasa_banka_id INTEGER REFERENCES kasa_banka(id) ON DELETE SET NULL",
        "ALTER TABLE nakit_plan_kalemleri ADD COLUMN IF NOT EXISTS kasa_hareket_id INTEGER REFERENCES kasa_banka_hareketleri(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_nakit_plan_kalemleri_kasa_banka_id ON nakit_plan_kalemleri (kasa_banka_id)",
        "CREATE INDEX IF NOT EXISTS ix_nakit_plan_kalemleri_kasa_hareket_id ON nakit_plan_kalemleri (kasa_hareket_id)",
        """CREATE TABLE IF NOT EXISTS kdv_iade_dosyalari (
            id SERIAL PRIMARY KEY,
            firma_id INTEGER NOT NULL REFERENCES firmalar(id) ON DELETE RESTRICT,
            donem VARCHAR(7) NOT NULL,
            tur VARCHAR(24) NOT NULL DEFAULT 'IHRACAT',
            tutar NUMERIC(15, 2) NOT NULL DEFAULT 0.00,
            durum VARCHAR(24) NOT NULL DEFAULT 'HAZIRLANIYOR',
            basvuru_tarihi DATE,
            odeme_tarihi DATE,
            aciklama TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "CREATE INDEX IF NOT EXISTS ix_kdv_iade_dosyalari_firma_id ON kdv_iade_dosyalari (firma_id)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_iade_dosyalari_donem ON kdv_iade_dosyalari (donem)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_iade_dosyalari_tur ON kdv_iade_dosyalari (tur)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_iade_dosyalari_durum ON kdv_iade_dosyalari (durum)",
        # Paket 2B: Yinelenen istek kalkanı (idempotency) tablosu
        """CREATE TABLE IF NOT EXISTS istek_izleri (
            id SERIAL PRIMARY KEY,
            firma_id INTEGER REFERENCES firmalar(id) ON DELETE RESTRICT,
            kullanici_id INTEGER REFERENCES kullanicilar(id) ON DELETE SET NULL,
            anahtar VARCHAR(64) NOT NULL,
            uc_nokta VARCHAR(120) NOT NULL,
            durum_kodu INTEGER,
            olusturma_zamani TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_istek_izi_anahtar UNIQUE (firma_id, kullanici_id, anahtar, uc_nokta)
        )""",
        "CREATE INDEX IF NOT EXISTS ix_istek_izleri_firma_id ON istek_izleri (firma_id)",
        "CREATE INDEX IF NOT EXISTS ix_istek_izleri_kullanici_id ON istek_izleri (kullanici_id)",
        "CREATE INDEX IF NOT EXISTS ix_istek_izleri_anahtar ON istek_izleri (anahtar)",
        "CREATE INDEX IF NOT EXISTS ix_istek_izleri_olusturma_zamani ON istek_izleri (olusturma_zamani)",
        # GÇB (Gümrük Çıkış Beyannamesi) Takip Tablosu ve Fatura / Sevkiyat bağlantıları (idempotent)
        """CREATE TABLE IF NOT EXISTS gcb_kayitlari (
            id SERIAL PRIMARY KEY,
            firma_id INTEGER NOT NULL REFERENCES firmalar(id) ON DELETE RESTRICT,
            gcb_no VARCHAR(60) NOT NULL,
            tescil_tarihi DATE,
            fiili_ihrac_tarihi DATE,
            gumruk_idaresi VARCHAR(160),
            gtip_ozet VARCHAR(240),
            teslim_sekli VARCHAR(24),
            doviz VARCHAR(3) NOT NULL DEFAULT 'USD',
            toplam_tutar NUMERIC(15, 2) NOT NULL DEFAULT 0.00,
            kapanis_kuru NUMERIC(12, 4),
            durum VARCHAR(24) NOT NULL DEFAULT 'TASLAK',
            notlar TEXT,
            olusturan_id INTEGER REFERENCES kullanicilar(id) ON DELETE SET NULL,
            olusturma_tarihi TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_gcb_firma_no UNIQUE (firma_id, gcb_no)
        )""",
        "CREATE INDEX IF NOT EXISTS ix_gcb_kayitlari_firma_id ON gcb_kayitlari (firma_id)",
        "CREATE INDEX IF NOT EXISTS ix_gcb_kayitlari_gcb_no ON gcb_kayitlari (gcb_no)",
        "CREATE INDEX IF NOT EXISTS ix_gcb_kayitlari_tescil_tarihi ON gcb_kayitlari (tescil_tarihi)",
        "CREATE INDEX IF NOT EXISTS ix_gcb_kayitlari_fiili_ihrac_tarihi ON gcb_kayitlari (fiili_ihrac_tarihi)",
        "CREATE INDEX IF NOT EXISTS ix_gcb_kayitlari_durum ON gcb_kayitlari (durum)",
        "CREATE INDEX IF NOT EXISTS ix_gcb_kayitlari_olusturan_id ON gcb_kayitlari (olusturan_id)",
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS gcb_id INTEGER REFERENCES gcb_kayitlari(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_faturalar_gcb_id ON faturalar (gcb_id)",
        "ALTER TABLE sevkiyatlar ADD COLUMN IF NOT EXISTS gcb_id INTEGER REFERENCES gcb_kayitlari(id) ON DELETE SET NULL",
        "CREATE INDEX IF NOT EXISTS ix_sevkiyatlar_gcb_id ON sevkiyatlar (gcb_id)",
        # Paket 3A: İhraç Kayıtlı (+90 gün ek süre bayrağı), KDV Dönem Kilitleri ve Yüklenilen KDV Paylaştırma (idempotent)
        "ALTER TABLE faturalar ADD COLUMN IF NOT EXISTS ihrac_kayitli_ek_sure BOOLEAN NOT NULL DEFAULT FALSE",
        "CREATE INDEX IF NOT EXISTS ix_faturalar_ihrac_kayitli_ek_sure ON faturalar (ihrac_kayitli_ek_sure)",
        """CREATE TABLE IF NOT EXISTS kdv_donem_kilitleri (
            id SERIAL PRIMARY KEY,
            firma_id INTEGER NOT NULL REFERENCES firmalar(id) ON DELETE RESTRICT,
            yil INTEGER NOT NULL,
            ay INTEGER NOT NULL,
            kilitli BOOLEAN NOT NULL DEFAULT TRUE,
            kilit_tipi VARCHAR(16) NOT NULL DEFAULT 'MANUEL',
            durum VARCHAR(24) NOT NULL DEFAULT 'kilitli',
            kilitleyen_kullanici_id INTEGER REFERENCES kullanicilar(id) ON DELETE SET NULL,
            kilit_tarihi TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
            aciklama TEXT,
            CONSTRAINT uq_kdv_donem_kilidi_firma_yil_ay UNIQUE (firma_id, yil, ay)
        )""",
        "ALTER TABLE kdv_donem_kilitleri ADD COLUMN IF NOT EXISTS kilit_tipi VARCHAR(16) NOT NULL DEFAULT 'MANUEL'",
        "ALTER TABLE kdv_donem_kilitleri ADD COLUMN IF NOT EXISTS durum VARCHAR(24) NOT NULL DEFAULT 'kilitli'",
        "CREATE INDEX IF NOT EXISTS ix_kdv_donem_kilitleri_firma_id ON kdv_donem_kilitleri (firma_id)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_donem_kilitleri_yil ON kdv_donem_kilitleri (yil)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_donem_kilitleri_ay ON kdv_donem_kilitleri (ay)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_donem_kilitleri_kilitli ON kdv_donem_kilitleri (kilitli)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_donem_kilitleri_kilit_tipi ON kdv_donem_kilitleri (kilit_tipi)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_donem_kilitleri_durum ON kdv_donem_kilitleri (durum)",
        "CREATE INDEX IF NOT EXISTS ix_kdv_donem_kilitleri_kilitleyen_kullanici_id ON kdv_donem_kilitleri (kilitleyen_kullanici_id)",
        """CREATE TABLE IF NOT EXISTS yuklenilen_kdv_kalemleri (
            id SERIAL PRIMARY KEY,
            firma_id INTEGER NOT NULL REFERENCES firmalar(id) ON DELETE RESTRICT,
            donem_yil INTEGER NOT NULL,
            donem_ay INTEGER NOT NULL,
            gelen_fatura_id INTEGER NOT NULL REFERENCES gelen_faturalar(id) ON DELETE RESTRICT,
            gcb_id INTEGER REFERENCES gcb_kayitlari(id) ON DELETE SET NULL,
            yuklenilen_kdv_tutari NUMERIC(15, 2) NOT NULL DEFAULT 0.00,
            aciklama TEXT,
            olusturma_tarihi TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'fk_yuklenilen_kdv_gelen_fatura'
            ) THEN
                ALTER TABLE yuklenilen_kdv_kalemleri
                ADD CONSTRAINT fk_yuklenilen_kdv_gelen_fatura
                FOREIGN KEY (gelen_fatura_id) REFERENCES gelen_faturalar(id) ON DELETE RESTRICT;
            END IF;
        END $$""",
        "CREATE INDEX IF NOT EXISTS ix_yuklenilen_kdv_kalemleri_firma_id ON yuklenilen_kdv_kalemleri (firma_id)",
        "CREATE INDEX IF NOT EXISTS ix_yuklenilen_kdv_kalemleri_donem_yil ON yuklenilen_kdv_kalemleri (donem_yil)",
        "CREATE INDEX IF NOT EXISTS ix_yuklenilen_kdv_kalemleri_donem_ay ON yuklenilen_kdv_kalemleri (donem_ay)",
        "CREATE INDEX IF NOT EXISTS ix_yuklenilen_kdv_kalemleri_gelen_fatura_id ON yuklenilen_kdv_kalemleri (gelen_fatura_id)",
        "CREATE INDEX IF NOT EXISTS ix_yuklenilen_kdv_kalemleri_gcb_id ON yuklenilen_kdv_kalemleri (gcb_id)",
        # P0-2: Çoklu Firma İzolasyonu & (firma_id, belge_no/kod) Bileşik Tekillik Göçü (idempotent)
        """DO $$
        DECLARE
            def_fid INTEGER;
            t_name TEXT;
            c_name TEXT;
            uq_name TEXT;
            ix_name TEXT;
            rel_oid OID;
            att_no SMALLINT;
            con_rec RECORD;
            idx_rec RECORD;
            spec RECORD;
        BEGIN
            IF to_regclass('public.firmalar') IS NOT NULL THEN
                SELECT id INTO def_fid
                FROM firmalar
                ORDER BY CASE WHEN kod = 'FRM-001' THEN 0 ELSE 1 END, id ASC
                LIMIT 1;

                IF def_fid IS NOT NULL THEN
                    FOREACH t_name IN ARRAY ARRAY[
                        'cariler', 'urunler', 'kasa_banka', 'depolar',
                        'stok_lotlari', 'stok_hareketleri', 'cari_kisiler',
                        'cari_temaslar', 'numune_gonderimleri', 'numune_kalemleri'
                    ]
                    LOOP
                        IF to_regclass('public.' || t_name) IS NOT NULL THEN
                            EXECUTE format(
                                'UPDATE %I SET firma_id = $1 WHERE firma_id IS NULL',
                                t_name
                            ) USING def_fid;
                        END IF;
                    END LOOP;
                END IF;
            END IF;

            FOR spec IN
                SELECT * FROM (VALUES
                    ('cariler', 'cari_kodu', 'uq_cariler_firma_cari_kodu'),
                    ('urunler', 'urun_kodu', 'uq_urunler_firma_urun_kodu'),
                    ('kasa_banka', 'hesap_kodu', 'uq_kasa_banka_firma_hesap_kodu'),
                    ('depolar', 'depo_kodu', 'uq_depolar_firma_depo_kodu'),
                    ('cek_senetler', 'portfoy_no', 'uq_cek_senetler_firma_portfoy_no'),
                    ('reklamasyonlar', 'reklamasyon_no', 'uq_reklamasyonlar_firma_reklamasyon_no'),
                    ('satis_iadeleri', 'iade_no', 'uq_satis_iadeleri_firma_iade_no'),
                    ('konsinye_kayitlari', 'konsinye_no', 'uq_konsinye_kayitlari_firma_konsinye_no'),
                    ('faturalar', 'fatura_no', 'uq_faturalar_firma_fatura_no'),
                    ('sevkiyatlar', 'sevkiyat_no', 'uq_sevkiyatlar_firma_sevkiyat_no'),
                    ('stok_lotlari', 'lot_no', 'uq_stok_lotlari_firma_lot_no'),
                    ('uretim_emirleri', 'emri_no', 'uq_uretim_emirleri_firma_emri_no')
                ) AS v(tbl, col, uq)
            LOOP
                t_name := spec.tbl;
                c_name := spec.col;
                uq_name := spec.uq;
                ix_name := 'ix_' || t_name || '_' || c_name;
                rel_oid := to_regclass('public.' || t_name);
                IF rel_oid IS NULL THEN
                    CONTINUE;
                END IF;

                SELECT attnum INTO att_no
                FROM pg_attribute
                WHERE attrelid = rel_oid AND attname = c_name AND NOT attisdropped;

                IF att_no IS NULL THEN
                    CONTINUE;
                END IF;

                -- 1) Tek sütunlu eski global UNIQUE constraint'leri kaldır
                FOR con_rec IN
                    SELECT conname
                    FROM pg_constraint
                    WHERE conrelid = rel_oid
                      AND contype = 'u'
                      AND array_length(conkey, 1) = 1
                      AND conkey[1] = att_no
                LOOP
                    EXECUTE format('ALTER TABLE %I DROP CONSTRAINT IF EXISTS %I', t_name, con_rec.conname);
                END LOOP;

                -- 2) Tek sütunlu bağımsız eski UNIQUE index'leri kaldır
                FOR idx_rec IN
                    SELECT ic.relname AS idx_name
                    FROM pg_index i
                    JOIN pg_class ic ON ic.oid = i.indexrelid
                    WHERE i.indrelid = rel_oid
                      AND i.indisunique
                      AND NOT i.indisprimary
                      AND i.indnatts = 1
                      AND i.indkey[0] = att_no
                      AND NOT EXISTS (
                          SELECT 1 FROM pg_constraint c WHERE c.conindid = i.indexrelid
                      )
                LOOP
                    EXECUTE format('DROP INDEX IF EXISTS %I', idx_rec.idx_name);
                END LOOP;

                -- 3) Tekil olmayan hızlı arama indeksini garanti altına al
                EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON %I (%I)', ix_name, t_name, c_name);

                -- 4) Bileşik (firma_id, col) UNIQUE constraint ekle
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint WHERE conrelid = rel_oid AND conname = uq_name
                ) THEN
                    EXECUTE format(
                        'ALTER TABLE %I ADD CONSTRAINT %I UNIQUE (firma_id, %I)',
                        t_name, uq_name, c_name
                    );
                END IF;
            END LOOP;
        END $$""",
    ]
    with engine.begin() as conn:
        for stmt in ddl_statements:
            conn.execute(text(stmt))


def seed_default_company_and_admin(session: Session | None = None) -> int:
    """Varsayılan firma (MERMER ERP A.Ş.), başlangıç ADMIN kullanıcısı ve mevcut verilerin firma bağlamını oluşturur."""
    from core.models import (
        Firmalar,
        KullaniciFirmaYetkileri,
        Kullanicilar,
        build_default_permissions,
    )

    own_session = session is None
    db = SessionLocal() if own_session else session
    try:
        default_firma = db.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        if default_firma is None:
            default_firma = db.scalar(select(Firmalar).order_by(Firmalar.id.asc()).limit(1))
        if default_firma is None:
            default_firma = Firmalar(
                kod="FRM-001",
                kisa_kod="MRM",
                unvan="MERMER ERP A.Ş.",
                varsayilan_para_birimi="USD",
                aktif=True,
            )
            db.add(default_firma)
            db.flush()
        elif not (default_firma.unvan or "").strip():
            default_firma.unvan = "MERMER ERP A.Ş."
            db.flush()

        # Kısaltması (kisa_kod) boş kalmış tüm firmalara unvanın ilk 3 harfini ata
        for firma in db.scalars(select(Firmalar)).all():
            if not (firma.kisa_kod or "").strip():
                firma.kisa_kod = firma.resolved_kisa_kod
        db.flush()

        # Sistemde hiç kullanıcı yoksa başlangıç ADMIN hesabını oluştur; varsa kimliğini güncelle
        existing_admin = db.scalar(
            select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN")
        )
        existing_user = db.scalar(select(Kullanicilar.id).limit(1))
        if existing_user is None:
            admin_user = Kullanicilar(
                kullanici_adi="ADMIN",
                ad_soyad="SİSTEM YÖNETİCİSİ",
                eposta="admin@mermererp.local",
                sifre_hash="",
                birim="ADMIN",
                sistem_yoneticisi=True,
                aktif=True,
                sifre_degistir_zorunlu=True,
            )
            admin_user.set_password(DEFAULT_ADMIN_INITIAL_PASSWORD)
            db.add(admin_user)
            db.flush()

            yetki = KullaniciFirmaYetkileri(
                kullanici_id=admin_user.id,
                firma_id=default_firma.id,
                rol_adi="YÖNETİCİ",
            )
            yetki.set_yetkiler(build_default_permissions("YÖNETİCİ"))
            db.add(yetki)
            db.flush()
        elif existing_admin is not None:
            # Eski kurulumlarda hâlâ varsayılan şifreyi kullanan ADMIN için şifre değişimini zorunlu kıl
            if not existing_admin.sifre_degistir_zorunlu and existing_admin.check_password(
                DEFAULT_ADMIN_INITIAL_PASSWORD
            ):
                existing_admin.sifre_degistir_zorunlu = True
            existing_admin.ad_soyad = "SİSTEM YÖNETİCİSİ"
            existing_admin.eposta = "admin@mermererp.local"
            if not existing_admin.birim:
                existing_admin.birim = "ADMIN"
            db.flush()

        # Mevcut verilerden firma_id boş olanları varsayılan firmaya bağla
        company_tables = (
            "cariler",
            "urunler",
            "kasa_banka",
            "depolar",
            "stok_lotlari",
            "stok_hareketleri",
            "cari_kisiler",
            "cari_temaslar",
            "numune_gonderimleri",
            "numune_kalemleri",
        )
        bind = db.get_bind()
        existing_table_names = set(Base.metadata.tables.keys())
        for tbl in company_tables:
            if tbl in existing_table_names:
                try:
                    db.execute(
                        text(f"UPDATE {tbl} SET firma_id = :fid WHERE firma_id IS NULL"),
                        {"fid": default_firma.id},
                    )
                except SQLAlchemyError:
                    if bind is not None and bind.dialect.name != "postgresql":
                        pass

        if own_session:
            db.commit()
        else:
            db.flush()
        return default_firma.id
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def seed_default_definitions(session: Session | None = None) -> None:
    """Dinamik parametre tablolarına (Taş, Yüzey, KDV, Tevkifat, Teslim, Ödeme) başlangıç verilerini ekler."""
    from core.models import (
        DEFAULT_KDV_ORANLARI,
        DEFAULT_ODEME_SEKILLERI,
        DEFAULT_TAS_CINSLERI,
        DEFAULT_TESLIM_SEKILLERI,
        DEFAULT_TEVKIFAT_ORANLARI,
        DEFAULT_YUZEY_ISLEMLERI,
        KdvOranlari,
        OdemeSekilleri,
        TasCinsleri,
        TeslimSekilleri,
        TevkifatOranlari,
        YuzeyIslemleri,
    )

    own_session = session is None
    db = SessionLocal() if own_session else session
    try:
        existing_tas = set(db.scalars(select(TasCinsleri.ad)).all())
        for ad in DEFAULT_TAS_CINSLERI:
            if ad not in existing_tas:
                db.add(TasCinsleri(ad=ad, aktif=True))

        existing_yuzey = set(db.scalars(select(YuzeyIslemleri.ad)).all())
        for ad in DEFAULT_YUZEY_ISLEMLERI:
            if ad not in existing_yuzey:
                db.add(YuzeyIslemleri(ad=ad, aktif=True))

        existing_kdv = set(db.scalars(select(KdvOranlari.oran)).all())
        for oran, aciklama, varsayilan, sira_no in DEFAULT_KDV_ORANLARI:
            if oran not in existing_kdv:
                db.add(
                    KdvOranlari(
                        oran=oran,
                        aciklama=aciklama,
                        varsayilan=varsayilan,
                        sira_no=sira_no,
                        aktif=True,
                    )
                )

        existing_tev = set(db.scalars(select(TevkifatOranlari.kesir_kodu)).all())
        for kesir_kodu, pay, payda, aciklama, sira_no in DEFAULT_TEVKIFAT_ORANLARI:
            if kesir_kodu not in existing_tev:
                db.add(
                    TevkifatOranlari(
                        kesir_kodu=kesir_kodu,
                        pay=pay,
                        payda=payda,
                        aciklama=aciklama,
                        sira_no=sira_no,
                        aktif=True,
                    )
                )

        existing_teslim = set(db.scalars(select(TeslimSekilleri.kod)).all())
        for kod, aciklama, sira_no in DEFAULT_TESLIM_SEKILLERI:
            if kod not in existing_teslim:
                db.add(
                    TeslimSekilleri(
                        kod=kod,
                        aciklama=aciklama,
                        sira_no=sira_no,
                        aktif=True,
                    )
                )

        existing_odeme = set(db.scalars(select(OdemeSekilleri.ad)).all())
        for ad, aciklama, sira_no in DEFAULT_ODEME_SEKILLERI:
            if ad not in existing_odeme:
                db.add(
                    OdemeSekilleri(
                        ad=ad,
                        aciklama=aciklama,
                        sira_no=sira_no,
                        aktif=True,
                    )
                )

        seed_ulkeler(session=db)

        if own_session:
            db.commit()
        else:
            db.flush()
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def migrate_bulk_plaka_lots_to_individual(session: Session | None = None) -> int:
    """Mevcut toplu PLAKA kayıtlarını (adet > 1) tekil plaka satırlarına (adet = 1) güvenli biçimde dönüştürür."""
    from decimal import ROUND_HALF_UP, Decimal

    from sqlalchemy import insert, update

    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    tas_tbl = Base.metadata.tables.get("tas_cinsleri")
    if lot_tbl is None:
        return 0

    own_session = session is None
    db = SessionLocal() if own_session else session
    converted_count = 0
    try:
        density_map: dict[int, Decimal] = {}
        if tas_tbl is not None:
            for tid, ozgul in db.execute(select(tas_tbl.c.id, tas_tbl.c.ozgul_agirlik)).all():
                if ozgul is not None and Decimal(ozgul) > 0:
                    density_map[int(tid)] = Decimal(ozgul)

        all_plaka = db.execute(
            select(lot_tbl).where(lot_tbl.c.kategori.ilike("PLAKA"))
        ).mappings().all()

        existing_lot_nos = set(db.scalars(select(lot_tbl.c.lot_no)).all())

        for row in all_plaka:
            adet = int(row.get("adet") or 0)
            boy = Decimal(row["boy_cm"]) if row.get("boy_cm") is not None else None
            yuk = Decimal(row["yukseklik_cm"]) if row.get("yukseklik_cm") is not None else None
            kal = (
                Decimal(row["kalinlik_cm"])
                if row.get("kalinlik_cm") is not None and Decimal(row["kalinlik_cm"]) > 0
                else Decimal("2.00")
            )
            density = density_map.get(int(row["tas_cinsi_id"] or 0), Decimal("2.70"))

            if boy and yuk and boy > 0 and yuk > 0:
                single_m2 = ((boy * yuk) / Decimal("10000")).quantize(
                    Decimal("0.001"), rounding=ROUND_HALF_UP
                )
                single_kg = ((boy * yuk * kal * density) / Decimal("1000")).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
            else:
                total_m2 = Decimal(row.get("mevcut_miktar") or Decimal("0.000"))
                single_m2 = (
                    (total_m2 / Decimal(max(1, adet))).quantize(
                        Decimal("0.001"), rounding=ROUND_HALF_UP
                    )
                )
                single_kg = (
                    (single_m2 * (kal / Decimal("100")) * density * Decimal("1000")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                )

            if adet <= 1:
                # Tekil plakanın eksik ağırlık / ana_lot_kodu alanlarını doldur
                updates: dict[str, object] = {}
                if row.get("agirlik_kg") is None and single_kg > 0:
                    updates["agirlik_kg"] = single_kg
                if not row.get("ana_lot_kodu"):
                    updates["ana_lot_kodu"] = row.get("blok_no") or row.get("lot_no")
                if row.get("plaka_sira_no") is None:
                    updates["plaka_sira_no"] = 1
                if updates:
                    db.execute(update(lot_tbl).where(lot_tbl.c.id == row["id"]).values(**updates))
                continue

            # Toplu plaka (adet > 1) -> mevcut satır #01 olur, 2..adet yeni satırlar olarak eklenir
            base_lot = str(row["lot_no"])
            ana_kod = str(row.get("blok_no") or base_lot)
            pad = max(2, len(str(adet)))

            def _next_unique_code(prefix: str, seq_start: int, _pad: int = pad) -> tuple[str, int]:
                s_idx = seq_start
                while True:
                    cand = f"{prefix}-{s_idx:0{_pad}d}"
                    if cand not in existing_lot_nos:
                        existing_lot_nos.add(cand)
                        return cand, s_idx
                    s_idx += 1

            first_code, first_seq = _next_unique_code(base_lot, 1)
            db.execute(
                update(lot_tbl)
                .where(lot_tbl.c.id == row["id"])
                .values(
                    lot_no=first_code,
                    ana_lot_kodu=ana_kod,
                    plaka_sira_no=first_seq,
                    adet=1,
                    mevcut_miktar=single_m2,
                    agirlik_kg=single_kg,
                )
            )
            converted_count += 1

            copy_cols = [
                c.name
                for c in lot_tbl.columns
                if c.name not in ("id", "created_at", "updated_at")
            ]
            next_seq = first_seq + 1
            for _ in range(2, adet + 1):
                new_code, used_seq = _next_unique_code(base_lot, next_seq)
                next_seq = used_seq + 1
                payload = {k: row[k] for k in copy_cols}
                payload["lot_no"] = new_code
                payload["ana_lot_kodu"] = ana_kod
                payload["plaka_sira_no"] = used_seq
                payload["adet"] = 1
                payload["mevcut_miktar"] = single_m2
                payload["agirlik_kg"] = single_kg
                db.execute(insert(lot_tbl).values(**payload))
                converted_count += 1

        if own_session:
            db.commit()
        else:
            db.flush()
            db.expire_all()
        return converted_count
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def seed_initial_stok_maliyet_kalemleri(session: Session | None = None) -> int:
    """Mevcut stok lotlarının alış bedellerini idempotent olarak stok_maliyet_kalemleri (ALIS) tablosuna yansıtır."""
    from datetime import date as _date
    from decimal import ROUND_HALF_UP, Decimal

    from sqlalchemy import insert

    from core.tcmb import KurBulunamadiError, convert_amount_to_usd, get_usd_conversion_rate

    lot_tbl = Base.metadata.tables.get("stok_lotlari")
    cost_tbl = Base.metadata.tables.get("stok_maliyet_kalemleri")
    if lot_tbl is None or cost_tbl is None:
        return 0

    own_session = session is None
    db = SessionLocal() if own_session else session
    inserted_count = 0
    try:
        existing_alis_lot_ids = set(
            db.scalars(
                select(cost_tbl.c.stok_lot_id).where(cost_tbl.c.maliyet_turu == "ALIS")
            ).all()
        )
        lots = db.execute(select(lot_tbl)).mappings().all()
        for row in lots:
            lid = int(row["id"])
            if lid in existing_alis_lot_ids:
                continue
            birim_mal = Decimal(row.get("birim_maliyet") or Decimal("0.00"))
            miktar = Decimal(row.get("mevcut_miktar") or Decimal("0.000"))
            tutar = (birim_mal * miktar).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if tutar <= Decimal("0.00"):
                continue

            pb = str(row.get("para_birimi") or "TRY").strip().upper()
            islem_tarihi = (
                row.get("alis_fatura_tarihi")
                or row.get("fatura_tarihi")
                or (row["created_at"].date() if row.get("created_at") else _date.today())
            )
            try:
                kur_degeri, _ = get_usd_conversion_rate(db, islem_tarihi, pb)
            except KurBulunamadiError:
                continue
            usd_val = convert_amount_to_usd(tutar, pb, kur_degeri)

            belge = row.get("alis_fatura_no") or row.get("fatura_no") or row.get("lot_no")
            kat = str(row.get("kategori") or "STOK").upper()
            aciklama = f"{kat} ALIŞ MALİYETİ ({row.get('blok_no') or row.get('lot_no')})"

            db.execute(
                insert(cost_tbl).values(
                    firma_id=row.get("firma_id"),
                    stok_lot_id=lid,
                    maliyet_turu="ALIS",
                    aciklama=aciklama[:240],
                    belge_no=str(belge)[:60] if belge else None,
                    islem_tarihi=islem_tarihi,
                    tutar=tutar,
                    para_birimi=pb,
                    kur_degeri=kur_degeri,
                    usd_karsiligi=usd_val,
                    tedarikci_cari_id=row.get("tedarikci_cari_id") or row.get("tedarikci_id"),
                    kdv_orani=Decimal("0.00"),
                    kdv_dahil=False,
                    net_tutar=tutar,
                    kdv_tutari=Decimal("0.00"),
                    brut_tutar=tutar,
                    cari_hareket_id=None,
                    olusturan_id=None,
                )
            )
            inserted_count += 1

        if own_session:
            db.commit()
        else:
            db.flush()
        return inserted_count
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def migrate_legacy_numune_gonderimleri_to_kalemler(session: Session | None = None) -> int:
    """Mevcut tekli NumuneGonderimleri kayıtlarını veri kaybı olmadan ilk NumuneKalemleri satırına taşır."""
    from sqlalchemy import insert

    hdr_tbl = Base.metadata.tables.get("numune_gonderimleri")
    item_tbl = Base.metadata.tables.get("numune_kalemleri")
    if hdr_tbl is None or item_tbl is None:
        return 0

    own_session = session is None
    db = SessionLocal() if own_session else session
    migrated = 0
    try:
        if engine.dialect.name == "postgresql":
            db.execute(
                text("ALTER TABLE numune_gonderimleri ALTER COLUMN tas_cinsi DROP NOT NULL")
            )
            db.execute(
                text("ALTER TABLE numune_gonderimleri ALTER COLUMN ebat_adet DROP NOT NULL")
            )

        existing_hdr_ids = set(
            db.scalars(select(item_tbl.c.numune_gonderim_id).distinct()).all()
        )
        headers = db.execute(select(hdr_tbl)).mappings().all()
        for row in headers:
            hid = int(row["id"])
            if hid in existing_hdr_ids:
                continue
            tas = (row.get("tas_cinsi") or "").strip()
            if not tas:
                continue
            ebat = (row.get("ebat_adet") or "").strip() or "-"
            db.execute(
                insert(item_tbl).values(
                    firma_id=row.get("firma_id"),
                    numune_gonderim_id=hid,
                    tas_cinsi=tas,
                    yuzey_islemi=(row.get("yuzey_islemi") or "").strip() or None,
                    ebat_adet=ebat,
                    aciklama=None,
                )
            )
            migrated += 1

        if own_session:
            db.commit()
        else:
            db.flush()
        return migrated
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def seed_ulkeler(session: Session | None = None) -> int:
    """Birleşmiş Milletler 193 üye ülkesini idempotent olarak ulkeler tablosuna yükler."""
    from core.i18n_docs import UN_COUNTRIES
    from core.models import Ulkeler

    own_session = session is None
    db = SessionLocal() if own_session else session
    inserted = 0
    try:
        existing_map = {
            u.iso_kod.upper(): u
            for u in db.scalars(select(Ulkeler)).all()
        }
        for iso_kod, ad_tr, ad_en, sira in UN_COUNTRIES:
            existing = existing_map.get(iso_kod)
            if existing is None:
                db.add(
                    Ulkeler(
                        iso_kod=iso_kod,
                        ad_tr=ad_tr,
                        ad_en=ad_en,
                        aktif=True,
                        sira=sira,
                    )
                )
                inserted += 1
            else:
                if existing.ad_tr != ad_tr:
                    existing.ad_tr = ad_tr
                if existing.ad_en != ad_en:
                    existing.ad_en = ad_en
                if existing.sira != sira:
                    existing.sira = sira

        if own_session:
            db.commit()
        else:
            db.flush()
        return inserted
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def backfill_cari_ulke_kodlari(session: Session | None = None) -> int:
    """Mevcut Cariler kayıtlarındaki serbest metin ülke değerlerini idempotent olarak ISO ulke_kodu ile eşler."""
    from core.i18n_docs import get_country_info, normalize_country_iso
    from core.models import Cariler

    own_session = session is None
    db = SessionLocal() if own_session else session
    updated = 0
    try:
        cariler = list(db.scalars(select(Cariler)).all())
        for cari in cariler:
            if cari.ulke_kodu and get_country_info(cari.ulke_kodu):
                continue
            raw = (cari.ulke or "").strip()
            if not raw:
                cari.ulke_kodu = "TR"
                cari.ulke = "Türkiye"
                updated += 1
                continue
            iso = normalize_country_iso(raw)
            if iso:
                info = get_country_info(iso)
                cari.ulke_kodu = iso
                if info:
                    cari.ulke = info[1]
                updated += 1

        if own_session:
            db.commit()
        else:
            db.flush()
        return updated
    except Exception:
        if own_session:
            db.rollback()
        raise
    finally:
        if own_session:
            db.close()


def init_db() -> list[str]:
    """Kayıtlı tüm ORM modellerine ait PostgreSQL tablolarını oluşturur, yükseltir ve seed eder."""
    import core.models  # noqa: F401 - Metadata kaydı için zorunlu

    Base.metadata.create_all(bind=engine)
    _upgrade_existing_postgres_schema()
    seed_default_definitions()
    seed_ulkeler()
    seed_default_company_and_admin()
    backfill_cari_ulke_kodlari()
    migrate_bulk_plaka_lots_to_individual()
    seed_initial_stok_maliyet_kalemleri()
    migrate_legacy_numune_gonderimleri_to_kalemler()
    return sorted(Base.metadata.tables.keys())


def check_db_connection() -> tuple[bool, str]:
    """PostgreSQL bağlantısını hızlı bir SELECT 1 sorgusu ile doğrular."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "PostgreSQL bağlantısı aktif"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
