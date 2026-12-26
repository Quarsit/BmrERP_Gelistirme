"""Gelen Faturalar (Alış Faturaları & Gider Onayı), KDV/Tevkifat, Cari ALACAK, İptal, Belge Eki ve RBAC testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.attachments import resolve_attachment_abs_path
from core.config import Config
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import (
    BelgeEkleri,
    CariFirmaBakiyeleri,
    CariHareketleri,
    Cariler,
    DenetimKayitlari,
    DovizKurlari,
    Firmalar,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.gelen_fatura.models import GelenFaturalar
from modules.gelen_fatura.services import (
    calculate_incoming_invoice_totals,
    parse_tevkifat_fraction,
)

MINIMAL_PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"


@pytest.fixture()
def gelen_fatura_env(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "UPLOAD_DIR", tmp_path / "uploads")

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

    with TestSession() as s:
        seed_default_definitions(s)
        seed_default_company_and_admin(s)

        firma = s.scalar(select(Firmalar).where(Firmalar.kod == "FRM-001"))
        assert firma is not None

        s.add(
            DovizKurlari(
                tarih=date(2026, 12, 17),
                usd_alis=Decimal("39.8000"),
                usd_satis=Decimal("40.0000"),
                eur_alis=Decimal("43.5000"),
                eur_satis=Decimal("44.0000"),
            )
        )
        tedarikci = Cariler(
            cari_kodu="TED-001",
            unvan="BURDUR OCAK MERMER A.Ş.",
            cari_tipi="TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="BURDUR",
            para_birimi="TRY",
            aktif=True,
        )
        fasoncu = Cariler(
            cari_kodu="FAS-001",
            unvan="DENİZLİ FASON KESİM LTD.",
            cari_tipi="ÜRETİCİ, TEDARİKÇİ",
            ulke="TÜRKİYE",
            sehir="DENİZLİ",
            para_birimi="USD",
            aktif=True,
        )
        s.add_all([tedarikci, fasoncu])
        s.commit()

        # Yetkisiz DEPO kullanıcısı (finans yetkisi yok)
        depo_user, errs = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "depo_usr",
                "ad_soyad": "DEPO SORUMLUSU",
                "sifre": "Pass1234",
                "birim": "URETIM_STOK",
                "aktif": "1",
            },
        )
        assert not errs and depo_user is not None
        ok_y, errs_y = save_kullanici_firma_yetki(
            s,
            kullanici=depo_user,
            firma_id=firma.id,
            rol_adi="DEPO",
            form={"use_role_template": "1"},
        )
        assert ok_y is not None and not errs_y

        # Sadece okuma (İZLEYİCİ) kullanıcısı
        viewer_user, errs_v = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "izleyici_usr",
                "ad_soyad": "FİNANS İZLEYİCİ",
                "sifre": "Pass1234",
                "birim": "MUHASEBE_FINANS",
                "aktif": "1",
            },
        )
        assert not errs_v and viewer_user is not None
        ok_vy, errs_vy = save_kullanici_firma_yetki(
            s,
            kullanici=viewer_user,
            firma_id=firma.id,
            rol_adi="İZLEYİCİ",
            form={"perm_finans_okuma": "on", "perm_master_data_okuma": "on"},
        )
        assert ok_vy is not None and not errs_vy

        ids = {
            "firma_id": firma.id,
            "tedarikci_id": tedarikci.id,
            "fasoncu_id": fasoncu.id,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login(client, username: str, password: str, firma_id: int) -> None:
    r1 = client.post("/auth/login", data={"kullanici_adi": username, "sifre": password})
    assert r1.status_code == 302
    r2 = client.post("/auth/firma-sec", data={"firma_id": str(firma_id)})
    assert r2.status_code == 302


class TestGelenFaturaCalculations:
    def test_decimal_kdv_and_tevkifat_calculation(self) -> None:
        res = calculate_incoming_invoice_totals(
            matrah=Decimal("10000.00"),
            kdv_orani=Decimal("20.00"),
            tevkifat_orani="5/10",
        )
        assert res["matrah"] == Decimal("10000.00")
        assert res["kdv_tutari"] == Decimal("2000.00")
        assert res["tevkifat_orani"] == "5/10"
        assert res["tevkifat_tutari"] == Decimal("1000.00")
        assert res["genel_toplam"] == Decimal("11000.00")

        # Tevkifatsız %20 KDV
        res2 = calculate_incoming_invoice_totals(
            matrah=Decimal("5000.00"),
            kdv_orani=Decimal("20.00"),
            tevkifat_orani=None,
        )
        assert res2["kdv_tutari"] == Decimal("1000.00")
        assert res2["tevkifat_tutari"] == Decimal("0.00")
        assert res2["genel_toplam"] == Decimal("6000.00")

        # Float kesinlikle reddedilir
        with pytest.raises(TypeError):
            calculate_incoming_invoice_totals(
                matrah=1000.0,  # type: ignore[arg-type]
                kdv_orani=Decimal("20.00"),
            )

        with pytest.raises(ValueError):
            parse_tevkifat_fraction("12/10")


class TestGelenFaturaWorkflowAndAccounting:
    def test_approve_posts_alacak_and_cancel_reverses_and_logs_audit(self, gelen_fatura_env) -> None:
        app, TestSession, ids = gelen_fatura_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        # 1) Tedarikçiden KDV'li (%20) + 5/10 tevkifatlı gelen fatura oluştur
        resp_create = client.post(
            "/gelen-faturalar/yeni",
            data={
                "cari_id": str(ids["tedarikci_id"]),
                "fatura_no": "GIB2026000001",
                "fatura_tarihi": "2026-12-17",
                "vade_tarihi": "2027-01-16",
                "gider_tipi": "FASON_KESIM",
                "para_birimi": "TRY",
                "kur": "1,0000",
                "matrah": "10.000,00",
                "kdv_orani": "20,00",
                "tevkifat_orani": "5/10",
                "kur_farkina_tabi_present": "1",
                "kur_farkina_tabi": "1",
                "aciklama": "Aralık ayı katrak fason kesim faturası",
            },
            follow_redirects=False,
        )
        assert resp_create.status_code == 302

        with TestSession() as s:
            gf = s.scalar(select(GelenFaturalar).where(GelenFaturalar.fatura_no == "GIB2026000001"))
            assert gf is not None
            assert gf.durum == "TASLAK"
            assert gf.matrah == Decimal("10000.00")
            assert gf.kdv_tutari == Decimal("2000.00")
            assert gf.tevkifat_orani == "5/10"
            assert gf.tevkifat_tutari == Decimal("1000.00")
            assert gf.genel_toplam == Decimal("11000.00")
            assert gf.cari_hareket_id is None
            gf_id = gf.id

        # 2) Onayla -> Tedarikçi carisine 11.000,00 TRY ALACAK işlenmeli
        resp_approve = client.post(f"/gelen-faturalar/{gf_id}/onayla", follow_redirects=False)
        assert resp_approve.status_code == 302

        with TestSession() as s:
            gf = s.get(GelenFaturalar, gf_id)
            assert gf is not None
            assert gf.durum == "ONAYLANDI"
            assert gf.onaylayan_id is not None
            assert gf.onay_tarihi is not None
            assert gf.cari_hareket_id is not None
            ch_id = gf.cari_hareket_id

            ch = s.get(CariHareketleri, ch_id)
            assert ch is not None
            assert ch.aktif is True
            assert ch.yon == "ALACAK"
            assert ch.hareket_tipi == "ALIS_FATURASI"
            assert ch.borc == Decimal("0.00")
            assert ch.alacak == Decimal("11000.00")
            assert ch.para_birimi == "TRY"
            assert ch.kaynak_modul == "gelen_fatura"
            assert ch.kaynak_id == gf_id

            bakiye = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["tedarikci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye is not None
            assert bakiye.alacak_toplami == Decimal("11000.00")
            assert bakiye.borc_toplami == Decimal("0.00")

        # 3) Belge Eki (PDF) yükle ve indir
        resp_upload = client.post(
            f"/gelen-faturalar/{gf_id}/evrak-yukle",
            data={
                "belge_turu": "DIGER",
                "aciklama": "Tedarikçi e-Fatura PDF",
                "dosya": (BytesIO(MINIMAL_PDF), "tedarikci_fatura.pdf"),
            },
            content_type="multipart/form-data",
            follow_redirects=False,
        )
        assert resp_upload.status_code == 302
        with TestSession() as s:
            ek = s.scalar(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "GELEN_FATURA",
                    BelgeEkleri.kaynak_id == gf_id,
                )
            )
            assert ek is not None
            assert ek.dosya_adi == "tedarikci_fatura.pdf"
            ek_id = ek.id

        resp_dl = client.get(f"/gelen-faturalar/{gf_id}/evrak/{ek_id}")
        assert resp_dl.status_code == 200
        assert resp_dl.data.startswith(b"%PDF")

        # 4) Liste ekranında KDV özeti (İndirilecek KDV, Tevkifat, Toplam Alış) görünmeli
        resp_list = client.get("/gelen-faturalar/")
        assert resp_list.status_code == 200
        assert "İndirilecek KDV" in resp_list.text
        assert "Tevkifat Toplamı" in resp_list.text
        assert "Toplam Alış / Gider" in resp_list.text
        assert "2.000,00 TRY" in resp_list.text
        assert "1.000,00 TRY" in resp_list.text
        assert "11.000,00 TRY" in resp_list.text

        # 5) Onaylı faturayı iptal et -> bağlı cari hareket temizlenmeli, bakiye sıfırlanmalı, DenetimKayitlari yazılmalı
        resp_cancel = client.post(
            f"/gelen-faturalar/{gf_id}/iptal",
            data={"gerekce": "Tedarikçi hatalı matrah kesti, yeni fatura gelecek"},
            follow_redirects=False,
        )
        assert resp_cancel.status_code == 302

        with TestSession() as s:
            gf = s.get(GelenFaturalar, gf_id)
            assert gf is not None
            assert gf.durum == "IPTAL"
            assert gf.cari_hareket_id is None

            ch = s.get(CariHareketleri, ch_id)
            assert ch is not None
            assert ch.aktif is False
            assert ch.durum == "İPTAL"

            bakiye = s.scalar(
                select(CariFirmaBakiyeleri).where(
                    CariFirmaBakiyeleri.firma_id == ids["firma_id"],
                    CariFirmaBakiyeleri.cari_id == ids["tedarikci_id"],
                    CariFirmaBakiyeleri.para_birimi == "TRY",
                )
            )
            assert bakiye is not None
            assert bakiye.alacak_toplami == Decimal("0.00")

            audit_cancel = s.scalar(
                select(DenetimKayitlari).where(
                    DenetimKayitlari.modul == "FATURA",
                    DenetimKayitlari.islem_turu == "IPTAL",
                    DenetimKayitlari.belge_kodu == "GIB2026000001",
                )
            )
            assert audit_cancel is not None
            assert "hatalı matrah" in (audit_cancel.gerekce or "")


class TestGelenFaturaHubAndRbac:
    def test_hub_card_and_quick_action_visible(self, gelen_fatura_env) -> None:
        app, _, ids = gelen_fatura_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        resp = client.get("/hub/muhasebe-finans")
        assert resp.status_code == 200
        assert "Gelen Faturalar" in resp.text
        assert "+ Yeni Gelen Fatura" in resp.text
        assert "/gelen-faturalar/" in resp.text
        assert "/gelen-faturalar/yeni" in resp.text

    def test_unauthorized_user_gets_403_and_viewer_cannot_write(self, gelen_fatura_env) -> None:
        app, TestSession, ids = gelen_fatura_env

        # Önce admin ile bir taslak fatura oluşturalım
        admin_client = app.test_client()
        _login(admin_client, "ADMIN", "123456", ids["firma_id"])
        r = admin_client.post(
            "/gelen-faturalar/yeni",
            data={
                "cari_id": str(ids["tedarikci_id"]),
                "fatura_no": "GIB2026-RBAC-01",
                "fatura_tarihi": "2026-12-17",
                "gider_tipi": "HAMMADDE_BLOK",
                "para_birimi": "TRY",
                "matrah": "25000,00",
                "kdv_orani": "20,00",
            },
        )
        assert r.status_code == 302
        with TestSession() as s:
            gf = s.scalar(
                select(GelenFaturalar).where(GelenFaturalar.fatura_no == "GIB2026-RBAC-01")
            )
            assert gf is not None
            gf_id = gf.id

        # 1) DEPO kullanıcısı (finans yetkisi yok) -> tüm rotalarda 403
        depo_client = app.test_client()
        _login(depo_client, "depo_usr", "Pass1234", ids["firma_id"])
        assert depo_client.get("/gelen-faturalar/").status_code == 403
        assert depo_client.get("/gelen-faturalar/yeni").status_code == 403
        assert depo_client.get(f"/gelen-faturalar/{gf_id}").status_code == 403
        assert depo_client.post(f"/gelen-faturalar/{gf_id}/onayla").status_code == 403
        assert (
            depo_client.post(
                f"/gelen-faturalar/{gf_id}/iptal",
                data={"gerekce": "Yetkisiz iptal denemesi"},
            ).status_code
            == 403
        )

        # 2) İZLEYİCİ kullanıcısı okuyabilir ama oluşturamaz/onaylayamaz (403)
        viewer_client = app.test_client()
        _login(viewer_client, "izleyici_usr", "Pass1234", ids["firma_id"])
        assert viewer_client.get("/gelen-faturalar/").status_code == 200
        assert viewer_client.get(f"/gelen-faturalar/{gf_id}").status_code == 200
        assert viewer_client.get("/gelen-faturalar/yeni").status_code == 403
        assert viewer_client.post(f"/gelen-faturalar/{gf_id}/onayla").status_code == 403


class TestGelenFaturaAttachmentCleanupAndTerminology:
    def test_cancel_preserves_attachments_and_blocks_sil_ekler_and_iptal_delete(
        self, gelen_fatura_env
    ) -> None:
        app, TestSession, ids = gelen_fatura_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        # Fatura oluştur + ek yükle + onayla
        r = client.post(
            "/gelen-faturalar/yeni",
            data={
                "cari_id": str(ids["tedarikci_id"]),
                "fatura_no": "GIB2026-ATT-CANCEL",
                "fatura_tarihi": "2026-12-17",
                "gider_tipi": "FASON_KESIM",
                "para_birimi": "TRY",
                "matrah": "8000,00",
                "kdv_orani": "20,00",
                "dosya": (BytesIO(MINIMAL_PDF), "korunacak_ek.pdf"),
            },
            content_type="multipart/form-data",
        )
        assert r.status_code == 302

        with TestSession() as s:
            gf = s.scalar(
                select(GelenFaturalar).where(GelenFaturalar.fatura_no == "GIB2026-ATT-CANCEL")
            )
            assert gf is not None
            gf_id = gf.id

        r_approve = client.post(f"/gelen-faturalar/{gf_id}/onayla")
        assert r_approve.status_code == 302

        with TestSession() as s:
            gf = s.get(GelenFaturalar, gf_id)
            assert gf is not None and gf.durum == "ONAYLANDI"
            ek = s.scalar(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "GELEN_FATURA",
                    BelgeEkleri.kaynak_id == gf_id,
                )
            )
            assert ek is not None
            ek_id = ek.id
            abs_path = resolve_attachment_abs_path(ek)
            assert abs_path is not None and abs_path.is_file()

        # P0-1: Detay ekranında artık sil_ekler kutusu veya onaylı faturada ek silme butonu olmamalı
        detail_resp = client.get(f"/gelen-faturalar/{gf_id}")
        assert detail_resp.status_code == 200
        assert 'name="sil_ekler"' not in detail_resp.text
        assert f"/gelen-faturalar/{gf_id}/evrak/{ek_id}/sil" not in detail_resp.text

        # Manuel POST ile sil_ekler=1 gönderilirse VUK uyarısıyla reddedilmeli ve ek silinmemeli
        blocked_cancel = client.post(
            f"/gelen-faturalar/{gf_id}/iptal",
            data={"gerekce": "Mükerrer kayıt nedeniyle iptal edildi", "sil_ekler": "1"},
            follow_redirects=True,
        )
        assert blocked_cancel.status_code == 200
        assert "VUK muhafaza yükümlülüğü" in blocked_cancel.text
        assert abs_path.is_file()

        # Normal iptal -> fatura IPTAL olur ancak belge eki hem DB'de hem diskte korunur
        cancel_resp = client.post(
            f"/gelen-faturalar/{gf_id}/iptal",
            data={"gerekce": "Mükerrer kayıt nedeniyle iptal edildi"},
        )
        assert cancel_resp.status_code == 302
        assert abs_path.is_file()

        # IPTAL durumundaki faturanın kendisi de eki de fiziksel silinemez
        del_ek_resp = client.post(
            f"/gelen-faturalar/{gf_id}/evrak/{ek_id}/sil",
            follow_redirects=True,
        )
        assert "VUK muhafaza yükümlülüğü" in del_ek_resp.text
        del_gf_resp = client.post(
            f"/gelen-faturalar/{gf_id}/sil",
            follow_redirects=True,
        )
        assert "VUK muhafaza yükümlülüğü" in del_gf_resp.text
        assert abs_path.is_file()

        with TestSession() as s:
            gf_after = s.get(GelenFaturalar, gf_id)
            assert gf_after is not None and gf_after.durum == "IPTAL"
            remaining = s.scalars(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "GELEN_FATURA",
                    BelgeEkleri.kaynak_id == gf_id,
                )
            ).all()
            assert len(remaining) == 1

            audit_rec = s.scalar(
                select(DenetimKayitlari).where(
                    DenetimKayitlari.modul == "FATURA",
                    DenetimKayitlari.islem_turu == "IPTAL",
                    DenetimKayitlari.belge_kodu == "GIB2026-ATT-CANCEL",
                )
            )
            assert audit_rec is not None

    def test_permanent_delete_cleans_up_all_attachments_and_disk_files(
        self, gelen_fatura_env
    ) -> None:
        app, TestSession, ids = gelen_fatura_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        r = client.post(
            "/gelen-faturalar/yeni",
            data={
                "cari_id": str(ids["tedarikci_id"]),
                "fatura_no": "GIB2026-ATT-DEL",
                "fatura_tarihi": "2026-12-17",
                "gider_tipi": "GENEL_GIDER",
                "para_birimi": "TRY",
                "matrah": "3500,00",
                "kdv_orani": "20,00",
                "dosya": (BytesIO(MINIMAL_PDF), "kalici_sil_ek.pdf"),
            },
            content_type="multipart/form-data",
        )
        assert r.status_code == 302

        with TestSession() as s:
            gf = s.scalar(
                select(GelenFaturalar).where(GelenFaturalar.fatura_no == "GIB2026-ATT-DEL")
            )
            assert gf is not None
            gf_id = gf.id
            ek = s.scalar(
                select(BelgeEkleri).where(
                    BelgeEkleri.kaynak_tip == "GELEN_FATURA",
                    BelgeEkleri.kaynak_id == gf_id,
                )
            )
            assert ek is not None
            abs_path = resolve_attachment_abs_path(ek)
            assert abs_path is not None and abs_path.is_file()

        del_resp = client.post(f"/gelen-faturalar/{gf_id}/sil")
        assert del_resp.status_code == 302
        assert not abs_path.exists()

        with TestSession() as s:
            assert s.get(GelenFaturalar, gf_id) is None
            assert (
                s.scalars(
                    select(BelgeEkleri).where(
                        BelgeEkleri.kaynak_tip == "GELEN_FATURA",
                        BelgeEkleri.kaynak_id == gf_id,
                    )
                ).all()
                == []
            )

    def test_no_visible_fason_kesim_text_in_html_templates_and_dropdown_uses_fason_imalat(
        self, gelen_fatura_env
    ) -> None:
        app, _, ids = gelen_fatura_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        # Gelen Fatura formunda gider tipi etiketi 'Fason İmalat' görünmeli
        form_resp = client.get("/gelen-faturalar/yeni")
        assert form_resp.status_code == 200
        assert "Fason İmalat" in form_resp.text
        assert "Fason Kesim" not in form_resp.text

        # Proje genelindeki tüm HTML şablonlarında görünen 'Fason Kesim' / 'fason kesim' metni kalmamalı
        project_root = Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        for html_path in list((project_root / "templates").rglob("*.html")) + list(
            (project_root / "modules").rglob("*.html")
        ):
            content = html_path.read_text(encoding="utf-8")
            # Veritabanı enum değeri 'Fason Kesimde' hariç görünen 'fason kesim' kontrolü
            cleaned = content.replace("Fason Kesimde", "")
            if "fason kesim" in cleaned.lower():
                offenders.append(str(html_path.relative_to(project_root)))
        assert offenders == [], f"Arayüz şablonlarında 'Fason Kesim' metni kaldı: {offenders}"
