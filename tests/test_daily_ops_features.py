"""Günlük saha operasyon özellikleri testleri:
1) CRM Numune (Sample) Gönderim Takibi
2) Stok Sayım & Fire Düşümü (StokLotlari, StokHareketleri[FIRE], DenetimKayitlari)
3) Admin Veritabanı Yedekleme Durum Ekranı (/admin/yedekleme + 403 RBAC + pg_dump)
"""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from werkzeug.datastructures import MultiDict

import core.backup as core_backup
import core.database as core_db
from app import create_app
from core.attachments import resolve_attachment_abs_path
from core.config import Config
from core.database import (
    Base,
    migrate_legacy_numune_gonderimleri_to_kalemler,
    seed_default_company_and_admin,
    seed_default_definitions,
)
from core.models import (
    BelgeEkleri,
    Cariler,
    DenetimKayitlari,
    Depolar,
    Firmalar,
    Kullanicilar,
    NumuneGonderimleri,
    NumuneKalemleri,
    Urunler,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.stok.models import StokHareketleri, StokLotlari


def _login_session(client, user_id: int, firma_id: int) -> None:
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["aktif_firma_id"] = firma_id


@pytest.fixture()
def ops_env(monkeypatch, tmp_path):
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
    monkeypatch.setenv("MERMER_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path / "uploads")

    with TestSession() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)

        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        assert firma is not None and admin is not None

        # Standart (admin olmayan) operasyon kullanıcısı
        std_user, u_errs = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "OPER1",
                "ad_soyad": "Operasyon Kullanıcısı",
                "sifre": "Oper1234!",
                "birim": "URETIM_STOK",
                "aktif": "on",
            },
        )
        assert not u_errs and std_user is not None
        _, y_errs = save_kullanici_firma_yetki(
            s,
            kullanici=std_user,
            firma_id=firma.id,
            rol_adi="DEPO",
            form={
                "perm_stok_okuma": "on",
                "perm_stok_yazma": "on",
            },
        )
        assert not y_errs

        musteri = Cariler(
            cari_kodu="CRI-NUM1",
            unvan="MILANO MARBLE SPA",
            cari_tipi="MÜŞTERİ",
            ulke="İTALYA",
            para_birimi="USD",
            aktif=True,
        )
        depo = Depolar(
            firma_id=firma.id,
            depo_kodu="DP-MRK",
            depo_adi="Merkez Fabrika",
            depo_tipi="Merkez Fabrika",
            aktif=True,
        )
        urun = Urunler(
            urun_kodu="URN-TRV-PLK",
            urun_adi="Klasik Traverten Plaka",
            kategori="Plaka",
            birim="m2",
            aktif=True,
        )
        s.add_all([musteri, depo, urun])
        s.flush()

        lot = StokLotlari(
            firma_id=firma.id,
            lot_no="LOT-2026-001",
            urun_id=urun.id,
            depo_id=depo.id,
            kategori="PLAKA",
            cinsi="KLASİK TRAVERTEN",
            yuzey_islemi="HONLU",
            blok_no="BL-901",
            adet=10,
            mevcut_miktar=Decimal("50.000"),
            birim_maliyet=Decimal("22.50"),
            para_birimi="USD",
            durum="Stokta",
        )
        s.add(lot)
        s.commit()

        ctx = {
            "Session": TestSession,
            "firma_id": firma.id,
            "admin_id": admin.id,
            "std_user_id": std_user.id,
            "musteri_id": musteri.id,
            "lot_id": lot.id,
            "depo_id": depo.id,
            "backup_dir": tmp_path / "backups",
        }

    app = create_app()
    app.config["TESTING"] = True
    ctx["app"] = app
    return ctx


# ============================================================================
# 1. CRM NUMUNE GÖNDERİM TAKİBİ TESTLERİ
# ============================================================================


def test_crm_numune_create_update_and_delete(ops_env):
    client = ops_env["app"].test_client()
    _login_session(client, ops_env["admin_id"], ops_env["firma_id"])

    # Yeni numune gönderimi oluştur
    resp = client.post(
        "/pazarlama/crm/numuneler",
        data={
            "cari_id": str(ops_env["musteri_id"]),
            "tas_cinsi": "Klasik Traverten",
            "yuzey_islemi": "Honlu",
            "ebat_adet": "10x10x2 cm · 4 Adet",
            "gonderim_tarihi": "2026-12-17",
            "kargo_firmasi": "DHL",
            "takip_no": "DHL-99887766",
            "durum": "KARGOLANDI",
            "aciklama": "Otel lobi projesi onay numunesi",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Klasik Traverten" in body
    assert "DHL-99887766" in body
    assert "MILANO MARBLE SPA" in body

    with ops_env["Session"]() as s:
        rec = s.scalar(select(NumuneGonderimleri))
        assert rec is not None
        assert rec.firma_id == ops_env["firma_id"]
        assert rec.cari_id == ops_env["musteri_id"]
        assert rec.tas_cinsi == "Klasik Traverten"
        assert rec.yuzey_islemi == "Honlu"
        assert rec.ebat_adet == "10x10x2 cm · 4 Adet"
        assert rec.gonderim_tarihi == date(2026, 12, 17)
        assert rec.kargo_firmasi == "DHL"
        assert rec.takip_no == "DHL-99887766"
        assert rec.durum == "KARGOLANDI"
        numune_id = rec.id

    # Kargo takip no & durum güncelleme (KARGOLANDI -> ONAYLANDI)
    upd = client.post(
        f"/pazarlama/crm/numuneler/{numune_id}/guncelle",
        data={
            "kargo_firmasi": "DHL Express",
            "takip_no": "DHL-99887766-UPD",
            "durum": "ONAYLANDI",
        },
        follow_redirects=True,
    )
    assert upd.status_code == 200
    with ops_env["Session"]() as s:
        rec = s.get(NumuneGonderimleri, numune_id)
        assert rec is not None
        assert rec.kargo_firmasi == "DHL Express"
        assert rec.takip_no == "DHL-99887766-UPD"
        assert rec.durum == "ONAYLANDI"

    # Silme
    dl = client.post(f"/pazarlama/crm/numuneler/{numune_id}/sil", follow_redirects=True)
    assert dl.status_code == 200
    with ops_env["Session"]() as s:
        assert s.get(NumuneGonderimleri, numune_id) is None


def test_crm_numune_multi_items_photos_and_cleanup(ops_env):
    """1 gönderide 3 farklı numune kalemi + fotoğraf yükleme/önizleme/silme + silmede tam disk temizliği."""
    client = ops_env["app"].test_client()
    _login_session(client, ops_env["admin_id"], ops_env["firma_id"])

    fake_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    fake_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    fake_webp = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00\x00\x00\x00\x00"

    form_data = MultiDict(
        [
            ("cari_id", str(ops_env["musteri_id"])),
            ("gonderim_tarihi", "2026-12-17"),
            ("kargo_firmasi", "DHL"),
            ("takip_no", "DHL-MULTI-333"),
            ("durum", "KARGOLANDI"),
            ("aciklama", "Otel projesi 3 taşlı numune kutusu"),
            ("tas_cinsi[]", "Traverten Vein Cut"),
            ("yuzey_islemi[]", "Honlu"),
            ("ebat_adet[]", "10x10x2 cm · 2 Adet"),
            ("satir_aciklama[]", "Açık krem ton"),
            ("tas_cinsi[]", "Silver Roots"),
            ("yuzey_islemi[]", "Cilalı"),
            ("ebat_adet[]", "15x15x2 cm · 2 Adet"),
            ("satir_aciklama[]", "Gümüş damar"),
            ("tas_cinsi[]", "Afyon Beyaz"),
            ("yuzey_islemi[]", "Fırçalı"),
            ("ebat_adet[]", "10x20x2 cm · 1 Adet"),
            ("satir_aciklama[]", "Lobi duvarı için"),
            ("fotograflar", (io.BytesIO(fake_jpg), "numune_1.jpg")),
            ("fotograflar", (io.BytesIO(fake_png), "numune_2.png")),
        ]
    )

    resp = client.post(
        "/pazarlama/crm/numuneler",
        data=form_data,
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "3 kalem" in html
    assert "Traverten Vein Cut" in html
    assert "Silver Roots" in html
    assert "Afyon Beyaz" in html
    assert "2 foto" in html

    with ops_env["Session"]() as s:
        hdr = s.scalar(select(NumuneGonderimleri))
        assert hdr is not None
        assert len(hdr.kalemler) == 3
        assert [k.tas_cinsi for k in hdr.kalemler] == [
            "Traverten Vein Cut",
            "Silver Roots",
            "Afyon Beyaz",
        ]
        numune_id = hdr.id

        photos = list(
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "NUMUNE",
                    BelgeEkleri.kaynak_id == numune_id,
                )
            ).all()
        )
        assert len(photos) == 2
        first_photo_id = photos[0].id
        first_photo_path = resolve_attachment_abs_path(photos[0])
        assert first_photo_path is not None and first_photo_path.is_file()

    # Önizleme ve indirme kontrolü
    view_r = client.get(f"/pazarlama/crm/numuneler/{numune_id}/fotograf/{first_photo_id}")
    assert view_r.status_code == 200
    assert view_r.mimetype in ("image/jpeg", "image/png")

    dl_r = client.get(f"/pazarlama/crm/numuneler/{numune_id}/fotograf/{first_photo_id}?download=1")
    assert dl_r.status_code == 200
    assert "attachment" in (dl_r.headers.get("Content-Disposition") or "").lower()

    # Mevcut gönderiye yeni WEBP fotoğraf ekle
    add_r = client.post(
        f"/pazarlama/crm/numuneler/{numune_id}/fotograf-ekle",
        data={"fotograflar": (io.BytesIO(fake_webp), "ek_kutu.webp")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert add_r.status_code == 200
    with ops_env["Session"]() as s:
        photos_after_add = list(
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "NUMUNE",
                    BelgeEkleri.kaynak_id == numune_id,
                )
            ).all()
        )
        assert len(photos_after_add) == 3

    # Tekil fotoğraf silme (DB + disk)
    del_p = client.post(
        f"/pazarlama/crm/numuneler/{numune_id}/fotograf/{first_photo_id}/sil",
        follow_redirects=True,
    )
    assert del_p.status_code == 200
    assert not first_photo_path.exists()

    with ops_env["Session"]() as s:
        remaining_photos = list(
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "NUMUNE",
                    BelgeEkleri.kaynak_id == numune_id,
                )
            ).all()
        )
        assert len(remaining_photos) == 2
        remaining_paths = [resolve_attachment_abs_path(p) for p in remaining_photos]
        assert all(p is not None and p.is_file() for p in remaining_paths)

    # Gönderi silindiğinde alt kalemler + BelgeEkleri + disk dosyaları tamamen temizlenmeli
    del_hdr = client.post(
        f"/pazarlama/crm/numuneler/{numune_id}/sil",
        follow_redirects=True,
    )
    assert del_hdr.status_code == 200

    with ops_env["Session"]() as s:
        assert s.get(NumuneGonderimleri, numune_id) is None
        assert (
            s.scalars(
                select(NumuneKalemleri).where(NumuneKalemleri.numune_gonderim_id == numune_id)
            ).all()
            == []
        )
        assert (
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "NUMUNE",
                    BelgeEkleri.kaynak_id == numune_id,
                )
            ).all()
            == []
        )
    for p in remaining_paths:
        assert p is not None and not p.exists()


def test_legacy_numune_migration_is_idempotent(ops_env):
    """Eski tekli NumuneGonderimleri kaydı veri kaybı olmadan ilk kaleme taşınır ve tekrar çalışınca çoğalmaz."""
    with ops_env["Session"]() as s:
        legacy = NumuneGonderimleri(
            firma_id=ops_env["firma_id"],
            cari_id=ops_env["musteri_id"],
            tas_cinsi="Burdur Bej",
            yuzey_islemi="Cilalı",
            ebat_adet="20x20x2 cm · 1 Adet",
            gonderim_tarihi=date(2026, 12, 10),
            durum="TESLIM_EDILDI",
        )
        s.add(legacy)
        s.commit()
        legacy_id = legacy.id

        moved_1 = migrate_legacy_numune_gonderimleri_to_kalemler(s)
        s.commit()
        moved_2 = migrate_legacy_numune_gonderimleri_to_kalemler(s)
        s.commit()

        assert moved_1 == 1
        assert moved_2 == 0
        items = list(
            s.scalars(
                select(NumuneKalemleri).where(NumuneKalemleri.numune_gonderim_id == legacy_id)
            ).all()
        )
        assert len(items) == 1
        assert items[0].tas_cinsi == "Burdur Bej"
        assert items[0].yuzey_islemi == "Cilalı"
        assert items[0].ebat_adet == "20x20x2 cm · 1 Adet"


def test_crm_numune_kalem_specific_photos_and_isolated_delete(ops_env):
    """Tek gönderideki 2 farklı numune kalemine ayrı fotoğraf yüklenir, 1. kalem silinince 2. kalem ve fotoğrafı korunur."""
    client = ops_env["app"].test_client()
    _login_session(client, ops_env["admin_id"], ops_env["firma_id"])

    jpg_item1 = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x01"
    png_item2 = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x02\x00\x00\x00\x02"
    webp_koli = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00\x00\x00\x00\x00"

    form_data = MultiDict(
        [
            ("cari_id", str(ops_env["musteri_id"])),
            ("gonderim_tarihi", "2026-12-17"),
            ("kargo_firmasi", "UPS"),
            ("takip_no", "UPS-KALEM-77"),
            ("durum", "HAZIRLANIYOR"),
            ("aciklama", "İki farklı kalem ayrı fotoğraflı"),
            ("satir_index[]", "0"),
            ("tas_cinsi[]", "Silver Roots"),
            ("yuzey_islemi[]", "Honlu"),
            ("ebat_adet[]", "10x10x2 cm · 2 Adet"),
            ("satir_aciklama[]", "Koyu damar"),
            ("satir_index[]", "1"),
            ("tas_cinsi[]", "Klasik Traverten"),
            ("yuzey_islemi[]", "Fırçalı"),
            ("ebat_adet[]", "15x15x2 cm · 3 Adet"),
            ("satir_aciklama[]", "Açık ton"),
            ("kalem_fotolar_0", (io.BytesIO(jpg_item1), "silver_roots.jpg")),
            ("kalem_fotolar_1", (io.BytesIO(png_item2), "traverten_fircali.png")),
            ("fotograflar", (io.BytesIO(webp_koli), "koli_kargo.webp")),
        ]
    )

    resp = client.post(
        "/pazarlama/crm/numuneler",
        data=form_data,
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Silver Roots · Honlu" in html
    assert "Klasik Traverten · Fırçalı" in html
    assert "3 foto" in html

    with ops_env["Session"]() as s:
        hdr = s.scalar(select(NumuneGonderimleri))
        assert hdr is not None and len(hdr.kalemler) == 2
        numune_id = hdr.id
        k1, k2 = hdr.kalemler[0], hdr.kalemler[1]
        k1_id, k2_id = k1.id, k2.id

        p1_list = list(
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "NUMUNE_KALEM",
                    BelgeEkleri.kaynak_id == k1_id,
                )
            ).all()
        )
        p2_list = list(
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "NUMUNE_KALEM",
                    BelgeEkleri.kaynak_id == k2_id,
                )
            ).all()
        )
        gen_list = list(
            s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "NUMUNE",
                    BelgeEkleri.kaynak_id == numune_id,
                )
            ).all()
        )
        assert len(p1_list) == 1 and p1_list[0].dosya_adi == "silver_roots.jpg"
        assert len(p2_list) == 1 and p2_list[0].dosya_adi == "traverten_fircali.png"
        assert len(gen_list) == 1 and gen_list[0].dosya_adi == "koli_kargo.webp"

        p1_id, p2_id = p1_list[0].id, p2_list[0].id
        p1_path = resolve_attachment_abs_path(p1_list[0])
        p2_path = resolve_attachment_abs_path(p2_list[0])
        gen_path = resolve_attachment_abs_path(gen_list[0])
        assert p1_path is not None and p1_path.is_file()
        assert p2_path is not None and p2_path.is_file()
        assert gen_path is not None and gen_path.is_file()

    # Kalem fotoğrafı önizleme & çapraz kalem 404 kontrolü
    assert client.get(f"/pazarlama/crm/numuneler/{numune_id}/kalem/{k1_id}/fotograf/{p1_id}").status_code == 200
    assert client.get(f"/pazarlama/crm/numuneler/{numune_id}/kalem/{k1_id}/fotograf/{p2_id}").status_code == 404

    # 1. kalemi sil -> yalnızca 1. kalem ve onun diskteki fotoğrafı silinmeli, 2. kalem ve koli fotoğrafı korunmalı
    del_k1 = client.post(
        f"/pazarlama/crm/numuneler/{numune_id}/kalem/{k1_id}/sil",
        follow_redirects=True,
    )
    assert del_k1.status_code == 200
    assert not p1_path.exists()
    assert p2_path.is_file()
    assert gen_path.is_file()

    with ops_env["Session"]() as s:
        assert s.get(NumuneKalemleri, k1_id) is None
        assert s.get(NumuneKalemleri, k2_id) is not None
        assert s.get(BelgeEkleri, p1_id) is None
        assert s.get(BelgeEkleri, p2_id) is not None

    # Gönderiyi sil -> kalan 2. kalem, onun fotoğrafı ve koli fotoğrafı tamamen temizlenmeli
    del_all = client.post(f"/pazarlama/crm/numuneler/{numune_id}/sil", follow_redirects=True)
    assert del_all.status_code == 200
    assert not p2_path.exists()
    assert not gen_path.exists()
    with ops_env["Session"]() as s:
        assert s.get(NumuneGonderimleri, numune_id) is None
        assert s.get(NumuneKalemleri, k2_id) is None
        assert s.get(BelgeEkleri, p2_id) is None


# ============================================================================
# 2. STOK SAYIM & FİRE DÜŞÜMÜ TESTLERİ
# ============================================================================


def test_stok_fire_deduction_updates_qty_movement_and_audit(ops_env):
    client = ops_env["app"].test_client()
    _login_session(client, ops_env["admin_id"], ops_env["firma_id"])

    # 1) Geçersiz/boş gerekçe reddedilmeli, stok değişmemeli
    bad = client.post(
        f"/stok/lot/{ops_env['lot_id']}/fire",
        data={"gerekce": "", "miktar": "5,000", "tarih": "2026-12-17"},
        follow_redirects=True,
    )
    assert bad.status_code == 200
    with ops_env["Session"]() as s:
        lot = s.get(StokLotlari, ops_env["lot_id"])
        assert lot is not None
        assert lot.mevcut_miktar == Decimal("50.000")
        assert s.scalar(select(StokHareketleri).where(StokHareketleri.hareket_tipi == "FIRE")) is None

    # 2) Mevcut miktardan fazla fire düşümü reddedilmeli
    over = client.post(
        f"/stok/lot/{ops_env['lot_id']}/fire",
        data={"gerekce": "KIRIK", "miktar": "75,000", "tarih": "2026-12-17"},
        follow_redirects=True,
    )
    assert over.status_code == 200
    with ops_env["Session"]() as s:
        lot = s.get(StokLotlari, ops_env["lot_id"])
        assert lot is not None
        assert lot.mevcut_miktar == Decimal("50.000")

    # 3) Geçerli fire düşümü: 12,500 m2 + 2 adet (KIRIK)
    ok_resp = client.post(
        f"/stok/lot/{ops_env['lot_id']}/fire",
        data={
            "gerekce": "KIRIK",
            "miktar": "12,500",
            "adet": "2",
            "tarih": "2026-12-17",
            "aciklama": "Forklift taşıma sırasında köşe kırığı",
        },
        follow_redirects=True,
    )
    assert ok_resp.status_code == 200
    with ops_env["Session"]() as s:
        lot = s.get(StokLotlari, ops_env["lot_id"])
        assert lot is not None
        assert lot.mevcut_miktar == Decimal("37.500")
        assert lot.adet == 8
        assert lot.durum == "Stokta"

        hrk = s.scalar(
            select(StokHareketleri).where(
                StokHareketleri.lot_id == lot.id,
                StokHareketleri.hareket_tipi == "FIRE",
            )
        )
        assert hrk is not None
        assert hrk.miktar == Decimal("12.500")
        assert hrk.kaynak_depo_id == ops_env["depo_id"]
        assert hrk.hedef_depo_id is None
        assert "KIRIK" in (hrk.aciklama or "")
        assert "Forklift" in (hrk.aciklama or "")

        audit = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "STOK",
                DenetimKayitlari.islem_turu == "FIRE",
            )
        )
        assert audit is not None
        assert audit.kullanici_adi == "ADMIN"
        assert "KIRIK" in (audit.gerekce or "")
        assert audit.onceki_ozet is not None and "50.000" in audit.onceki_ozet
        assert audit.sonraki_ozet is not None and "37.500" in audit.sonraki_ozet

    # 4) Kalan tüm miktarı NUMUNE_KESIMI ile düş -> durum 'Tükendi (Fire)' olmalı
    finish = client.post(
        f"/stok/lot/{ops_env['lot_id']}/fire",
        data={
            "gerekce": "NUMUNE_KESIMI",
            "miktar": "37,500",
            "tarih": "2026-12-17",
        },
        follow_redirects=True,
    )
    assert finish.status_code == 200
    with ops_env["Session"]() as s:
        lot = s.get(StokLotlari, ops_env["lot_id"])
        assert lot is not None
        assert lot.mevcut_miktar == Decimal("0.000")
        assert lot.adet == 0
        assert lot.durum == "Tükendi (Fire)"


# ============================================================================
# 3. ADMİN VERİTABANI YEDEKLEME EKRANI & YETKİ KONTROLÜ (403) TESTLERİ
# ============================================================================


def test_admin_yedekleme_rbac_403_for_non_admin(ops_env):
    client = ops_env["app"].test_client()
    _login_session(client, ops_env["std_user_id"], ops_env["firma_id"])

    resp_get = client.get("/admin/yedekleme")
    assert resp_get.status_code == 403

    resp_post = client.post("/admin/yedekleme/olustur")
    assert resp_post.status_code == 403


def test_admin_yedekleme_list_and_create_backup_with_audit(ops_env, monkeypatch):
    client = ops_env["app"].test_client()
    _login_session(client, ops_env["admin_id"], ops_env["firma_id"])

    # pg_dump çağrısını izole simüle et (gerçek dosya yazar)
    def fake_run(cmd, **kwargs):
        file_idx = cmd.index("--file") + 1
        out_path = Path(cmd[file_idx])
        out_path.write_text("-- MermerERP test dump\nSELECT 1;\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_backup, "find_pg_dump_binary", lambda: "pg_dump")
    monkeypatch.setattr(core_backup.subprocess, "run", fake_run)

    # Başlangıçta boş ekran 200 dönmeli
    r0 = client.get("/admin/yedekleme")
    assert r0.status_code == 200
    assert "Şimdi Yedek Al" in r0.get_data(as_text=True)

    # Şimdi Yedek Al
    r1 = client.post("/admin/yedekleme/olustur", follow_redirects=True)
    assert r1.status_code == 200
    html = r1.get_data(as_text=True)

    backups = core_backup.list_backups(ops_env["backup_dir"])
    assert len(backups) == 1
    assert backups[0]["filename"].endswith(".sql")
    assert backups[0]["size_bytes"] > 0
    assert backups[0]["filename"] in html

    with ops_env["Session"]() as s:
        audit = s.scalar(
            select(DenetimKayitlari).where(
                DenetimKayitlari.modul == "SISTEM",
                DenetimKayitlari.islem_turu == "YEDEKLEME",
            )
        )
        assert audit is not None
        assert audit.kullanici_adi == "ADMIN"
        assert audit.belge_kodu == backups[0]["filename"]
