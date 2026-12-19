"""Kurumsal E-Posta Altyapısı (Fernet enc:v1:, SMTP + IMAP \\Sent, CLI, RBAC ve Belge Gönderimi) 14 kabul testi."""

from __future__ import annotations

import smtplib
import ssl
from typing import Any

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.eposta import hesap_coz, send_corporate_email
from core.models import Cariler, CariTemaslar, DenetimKayitlari, Firmalar, Kullanicilar, TasCinsleri
from core.smtp_guvenlik import (
    ENC_PREFIX,
    ERR_CONNECT,
    decrypt_smtp_password,
    encrypt_smtp_password,
    sanitize_smtp_log,
)
from modules.auth.services import save_kullanici_firma_yetki, validate_and_save_kullanici
from modules.siparis.models import Siparisler
from modules.siparis.services import validate_and_save_siparis


class FakeSmtpServer:
    """Sahte SMTP sunucusu (TLS/SSL, login, send_message kayıtlarını tutar)."""

    sent_messages: list[Any] = []
    fail_on_connect: Exception | None = None
    fail_on_starttls: Exception | None = None
    fail_on_login: Exception | None = None

    def __init__(self, host: str, port: int, timeout: int = 15, context: Any = None) -> None:
        if self.fail_on_connect is not None:
            raise self.fail_on_connect
        self.host = host
        self.port = port
        self.context = context
        self.started_tls = False
        self.logged_in = False

    def ehlo(self) -> tuple[int, bytes]:
        return 250, b"OK"

    def starttls(self, context: Any = None) -> tuple[int, bytes]:
        if self.fail_on_starttls is not None:
            raise self.fail_on_starttls
        self.started_tls = True
        self.context = context
        return 220, b"Ready"

    def login(self, user: str, password: str) -> tuple[int, bytes]:
        if self.fail_on_login is not None:
            raise self.fail_on_login
        self.logged_in = True
        return 235, b"OK"

    def send_message(self, msg: Any) -> dict:
        self.__class__.sent_messages.append(msg)
        return {}

    def quit(self) -> tuple[int, bytes]:
        return 221, b"Bye"


class FakeImapServer:
    """Sahte IMAP4_SSL sunucusu (\\Sent / INBOX.Sent kopya testleri için)."""

    appended: list[tuple[str, bytes]] = []
    mailboxes: list[bytes] = [b'(\\HasNoChildren \\Sent) "." "INBOX.Sent"']
    fail_on_connect: Exception | None = None

    def __init__(self, host: str, port: int = 993, ssl_context: Any = None) -> None:
        if self.fail_on_connect is not None:
            raise self.fail_on_connect
        self.host = host
        self.port = port

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        return "OK", [b"Logged in"]

    def list(self) -> tuple[str, list[bytes]]:
        return "OK", list(self.mailboxes)

    def append(self, mailbox: str, flags: str, date_time: Any, message: bytes) -> tuple[str, list[bytes]]:
        self.__class__.appended.append((mailbox, message))
        return "OK", [b"Appended"]

    def logout(self) -> tuple[str, list[bytes]]:
        return "BYE", [b"Logout"]


@pytest.fixture()
def eposta_env(monkeypatch):
    FakeSmtpServer.sent_messages = []
    FakeSmtpServer.fail_on_connect = None
    FakeSmtpServer.fail_on_starttls = None
    FakeSmtpServer.fail_on_login = None
    FakeImapServer.appended = []
    FakeImapServer.mailboxes = [b'(\\HasNoChildren \\Sent) "." "INBOX.Sent"']
    FakeImapServer.fail_on_connect = None

    monkeypatch.setattr("core.eposta.smtplib.SMTP", FakeSmtpServer)
    monkeypatch.setattr("core.eposta.smtplib.SMTP_SSL", FakeSmtpServer)
    monkeypatch.setattr("core.eposta_kopya.imaplib.IMAP4_SSL", FakeImapServer)

    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("ERP_SMTP_KEY", fernet_key)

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
        admin = s.scalar(select(Kullanicilar).where(Kullanicilar.kullanici_adi == "ADMIN"))
        tas = s.scalar(select(TasCinsleri).where(TasCinsleri.ad == "TRAVERTEN"))
        assert firma is not None and admin is not None and tas is not None

        musteri = Cariler(
            cari_kodu="CRI-EP1",
            unvan="ROMA STONE SRL",
            cari_tipi="MÜŞTERİ",
            ulke="İTALYA",
            para_birimi="USD",
            eposta="buyer@romastone.it",
            aktif=True,
        )
        s.add(musteri)
        s.flush()

        proforma, p_errs = validate_and_save_siparis(
            s,
            {
                "belge_tipi": "PROFORMA",
                "durum": "TASLAK",
                "cari_id": str(musteri.id),
                "siparis_tarihi": "2026-12-16",
                "para_birimi": "USD",
                "tcmb_kuru": "35,0000",
                "satis_turu": "IHRACAT",
                "teslim_sekli": "FOB",
                "odeme_sekli": "PEŞİN",
            },
            firma_id=firma.id,
            user_id=admin.id,
            items=[
                {
                    "kategori": "PLAKA",
                    "tas_cinsi_id": str(tas.id),
                    "boy_cm": "200",
                    "yukseklik_cm": "150",
                    "adet": "5",
                    "birim": "M2",
                    "birim_fiyat": "40,00",
                }
            ],
        )
        assert not p_errs and proforma is not None

        # Normal kullanıcı (yönetici değil)
        norm_u, u_errs = validate_and_save_kullanici(
            s,
            {
                "kullanici_adi": "SATIS1",
                "ad_soyad": "AYŞE SATIŞ",
                "eposta": "ayse@mermererp.local",
                "sifre": "123456",
                "birim": "PAZARLAMA_SATIS",
                "aktif": "on",
            },
            can_grant_sysadmin=False,
        )
        assert not u_errs and norm_u is not None
        save_kullanici_firma_yetki(
            s,
            kullanici=norm_u,
            firma_id=firma.id,
            rol_adi="OPERASYON",
            form={
                "perm_master_data_okuma": "on",
                "perm_siparis_okuma": "on",
                "perm_siparis_yazma": "on",
            },
        )
        s.commit()

        ids = {
            "firma_id": firma.id,
            "admin_id": admin.id,
            "norm_id": norm_u.id,
            "musteri_id": musteri.id,
            "proforma_id": proforma.id,
            "fernet_key": fernet_key,
        }

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    yield app, TestSession, ids
    test_engine.dispose()


def _login(client, username: str, password: str, firma_id: int) -> None:
    assert client.post("/auth/login", data={"kullanici_adi": username, "sifre": password}).status_code == 302
    assert client.post("/auth/firma-sec", data={"firma_id": str(firma_id)}).status_code == 302


class TestFernetCryptoCliAndAtomicSave:
    def test_encrypt_plaintext_compat_and_cli_idempotency(self, eposta_env) -> None:
        app, TestSession, ids = eposta_env
        # 1) enc:v1: şifreleme ve düz metin eski kayıt uyumu
        enc = encrypt_smtp_password("GizliSifre!42")
        assert enc.startswith(ENC_PREFIX)
        assert "GizliSifre!42" not in enc
        assert decrypt_smtp_password(enc) == "GizliSifre!42"
        assert decrypt_smtp_password("eski-duz-parola") == "eski-duz-parola"

        # 2) Veritabanına düz metin eski kayıt yaz -> flask smtp-sifrele -> enc:v1: -> 2. çalışma idempotent -> --geri-al
        with TestSession() as s:
            firma = s.get(Firmalar, ids["firma_id"])
            assert firma is not None
            firma.smtp_parola_enc = "eski-duz-parola"
            s.commit()

        runner = app.test_cli_runner()
        r1 = runner.invoke(args=["smtp-sifrele"])
        assert r1.exit_code == 0
        assert "güncellenen=1" in r1.output
        assert "eski-duz-parola" not in r1.output

        with TestSession() as s:
            firma = s.get(Firmalar, ids["firma_id"])
            assert firma is not None and (firma.smtp_parola_enc or "").startswith(ENC_PREFIX)

        # İkinci çalışmada zaten şifreli olanlara dokunmaz
        r2 = runner.invoke(args=["smtp-sifrele"])
        assert r2.exit_code == 0
        assert "güncellenen=0, atlanan=1" in r2.output

        # --geri-al şifreli parolayı düz metne çevirir ve ekrana parola basmaz
        r3 = runner.invoke(args=["smtp-sifrele", "--geri-al"])
        assert r3.exit_code == 0
        assert "güncellenen=1" in r3.output
        assert "eski-duz-parola" not in r3.output
        with TestSession() as s:
            firma = s.get(Firmalar, ids["firma_id"])
            assert firma is not None and firma.smtp_parola_enc == "eski-duz-parola"

    def test_missing_key_503_atomic_reject_and_passwordless_200(self, eposta_env, monkeypatch) -> None:
        app, TestSession, ids = eposta_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        # ERP_SMTP_KEY kaldırıldığında parolalı kayıt 503 ile reddedilmeli ve HİÇBİR alan değişmemeli
        monkeypatch.delenv("ERP_SMTP_KEY", raising=False)
        r_503 = client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.degismemeli.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@degismemeli.com",
                "smtp_parola": "YeniParola123",
            },
        )
        assert r_503.status_code == 503
        assert "Şifreleme anahtarı tanımlı değil, hiçbir değişiklik kaydedilmedi" in r_503.get_json()["error"]
        with TestSession() as s:
            firma = s.get(Firmalar, ids["firma_id"])
            assert firma is not None and firma.smtp_sunucu is None

        # Parola içermeyen güncelleme anahtar olmasa da 200 ile kaydedilir
        r_200 = client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "",
            },
        )
        assert r_200.status_code == 200
        assert r_200.get_json()["smtp_sunucu"] == "mail.mermer.com"

    def test_wrong_key_decrypt_error_no_silent_fallback_to_shared(self, eposta_env, monkeypatch) -> None:
        app, TestSession, ids = eposta_env
        other_key = Fernet.generate_key().decode("ascii")
        wrong_enc = ENC_PREFIX + Fernet(other_key.encode("ascii")).encrypt(b"kisisel-sifre").decode("ascii")

        with TestSession() as s:
            firma = s.get(Firmalar, ids["firma_id"])
            user = s.get(Kullanicilar, ids["norm_id"])
            assert firma is not None and user is not None
            # Firma ortak hesabı geçerli anahtarla şifreli
            firma.smtp_sunucu = "mail.ortak.com"
            firma.smtp_kullanici = "ortak@mermer.com"
            firma.smtp_parola_enc = encrypt_smtp_password("ortak-sifre")
            # Kullanıcının kişisel hesabı YANLIŞ anahtarla şifreli
            user.smtp_sunucu = "mail.kisisel.com"
            user.smtp_kullanici = "ayse@mermer.com"
            user.smtp_parola_enc = wrong_enc
            s.commit()

            acc, err = hesap_coz(user, firma)
            assert err is None and acc is not None
            assert acc.kaynak == "kisisel"  # Ortak hesaba sessizce düşmez!
            ok, msg, _, _ = send_corporate_email(acc, to_addrs=["x@y.com"], subject="Test", body_text="Deneme")
            assert ok is False
            assert msg == "SMTP parolası yeniden girilmeli"
            assert FakeSmtpServer.sent_messages == []


class TestSecuritySanitizationTlsImapAndRbac:
    def test_password_never_leaks_and_security_yok_rejected_400(self, eposta_env) -> None:
        app, _, ids = eposta_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        # Güvenlik = yok -> 400
        r_yok = client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 25,
                "smtp_guvenlik": "yok",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "CokGizliParola99",
            },
        )
        assert r_yok.status_code == 400

        # Geçerli kayıt -> API yanıtında parola (düz veya şifreli) ASLA dönmez
        r_ok = client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "CokGizliParola99",
                "imap_sunucu": "mail.mermer.com",
            },
        )
        assert r_ok.status_code == 200
        body_text = r_ok.get_data(as_text=True)
        assert "CokGizliParola99" not in body_text
        assert ENC_PREFIX not in body_text
        assert r_ok.get_json()["parola_kayitli"] is True

        # Log temizleme: AUTH base64 ve parola sızmaz, <= 160 karakter
        raw_log = "535 AUTH PLAIN AGF5c2VAbWVybWVyLmNvbQBDb2tHaXpsaVBhcm9sYTk5 failed with CokGizliParola99 " + ("X" * 200)
        clean = sanitize_smtp_log(raw_log, ("CokGizliParola99",))
        assert "CokGizliParola99" not in clean
        assert "AGF5c2VAbWVybWVyLmNvbQBDb2tHaXpsaVBhcm9sYTk5" not in clean
        assert len(clean) <= 160

    def test_tls_cert_mismatch_and_test_recipient_rules_and_rbac_403(self, eposta_env) -> None:
        app, _, ids = eposta_env
        admin_c = app.test_client()
        _login(admin_c, "ADMIN", "123456", ids["firma_id"])

        admin_c.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "Parola123",
                "imap_sunucu": "mail.mermer.com",
            },
        )

        # Yabancı alıcı -> 400
        r_foreign = admin_c.post("/api/ayarlar/smtp/test", json={"alici": "yabanci@disfirma.com"})
        assert r_foreign.status_code == 400
        assert "Test e-postası yalnız hesabın kendi adresine ya da sizin adresinize gönderilebilir" in r_foreign.get_json()["error"]

        # Boş alıcı -> hesabın kendi adresine gider (200) ve düzgün Türkçe metin içerir
        r_self = admin_c.post("/api/ayarlar/smtp/test", json={})
        assert r_self.status_code == 200
        assert r_self.get_json()["to"] == "info@mermer.com"
        assert len(FakeSmtpServer.sent_messages) == 1
        sent_body = FakeSmtpServer.sent_messages[-1].get_content()
        assert "e-postasıdır" in sent_body and "çalışıyor" in sent_body

        # TLS sertifika uyuşmazlığı -> 'Sunucuya bağlanılamadı'
        FakeSmtpServer.fail_on_starttls = ssl.SSLCertVerificationError("hostname mismatch")
        r_tls = admin_c.post("/api/ayarlar/smtp/test", json={})
        assert r_tls.status_code == 400
        assert r_tls.get_json()["error"] == ERR_CONNECT
        FakeSmtpServer.fail_on_starttls = None

        # Yetkisiz kullanıcı (SATIS1) ortak SMTP testine ve başkasının hesabına 403 alır
        user_c = app.test_client()
        _login(user_c, "SATIS1", "123456", ids["firma_id"])
        assert user_c.get("/admin/eposta-ayarlari").status_code == 403
        assert user_c.post("/api/ayarlar/smtp/test", json={}).status_code == 403
        assert user_c.post(f"/api/ayarlar/kullanici/{ids['admin_id']}/eposta/test", json={}).status_code == 403

    def test_proforma_email_imap_sent_copy_and_imap_failure_still_marks_gonderildi(self, eposta_env) -> None:
        app, TestSession, ids = eposta_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "Parola123",
                "imap_sunucu": "mail.mermer.com",
                "imap_port": 993,
            },
        )

        # 1) Başarılı SMTP + IMAP \Sent (INBOX.Sent) kopyası
        r1 = client.post(f"/api/proforma/{ids['proforma_id']}/eposta", json={})
        assert r1.status_code == 200
        d1 = r1.get_json()
        assert d1["ok"] is True
        assert d1["durum"] == "Gönderildi"
        assert d1["warnings"] == []
        assert d1["gonderilmis_kopya"]["durum"] == "basarili"
        assert len(FakeImapServer.appended) == 1
        assert FakeImapServer.appended[0][0] == "INBOX.Sent"

        with TestSession() as s:
            pf = s.get(Siparisler, ids["proforma_id"])
            assert pf is not None and pf.durum == "Gönderildi"
            assert s.scalar(select(CariTemaslar).where(CariTemaslar.kanal == "EPOSTA")) is not None
            assert s.scalar(select(DenetimKayitlari).where(DenetimKayitlari.modul == "EPOSTA")) is not None

        # 2) IMAP kopsa bile posta gitmiştir -> Proforma 'Gönderildi' olur ve uyarı döner
        FakeImapServer.fail_on_connect = OSError("IMAP connection dropped")
        r2 = client.post(f"/api/proforma/{ids['proforma_id']}/eposta", json={"alici": "buyer@romastone.it"})
        assert r2.status_code == 200
        d2 = r2.get_json()
        assert d2["ok"] is True
        assert d2["durum"] == "Gönderildi"
        assert d2["gonderilmis_kopya"]["durum"] == "basarisiz"
        assert any("Gönderilmiş klasörüne kopyalanamadı" in w for w in d2["warnings"])

        # 3) SMTP AUTH hatası kullanıcıya sadece güvenli 4 sınıf mesajdan birini gösterir
        FakeImapServer.fail_on_connect = None
        FakeSmtpServer.fail_on_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 AUTH PLAIN secret_base64_leak")
        r3 = client.post(f"/api/proforma/{ids['proforma_id']}/eposta", json={"alici": "buyer@romastone.it"})
        assert r3.status_code == 400
        assert r3.get_json()["error"] == "Kimlik doğrulama başarısız"
        assert "secret_base64_leak" not in r3.get_data(as_text=True)


class TestPaket19Hardening:
    def test_shared_and_personal_inbox_sent_copy_basarili(self, eposta_env) -> None:
        app, _, ids = eposta_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        # Ortak hesap
        assert (
            client.post(
                "/api/ayarlar/smtp",
                json={
                    "smtp_sunucu": "mail.mermer.com",
                    "smtp_port": 587,
                    "smtp_guvenlik": "tls",
                    "smtp_kullanici": "info@mermer.com",
                    "smtp_parola": "Parola123",
                    "imap_sunucu": "mail.mermer.com",
                    "imap_port": 993,
                },
            ).status_code
            == 200
        )
        r_shared = client.post("/api/ayarlar/smtp/test", json={})
        assert r_shared.status_code == 200
        assert r_shared.get_json()["gonderilmis_kopya"]["durum"] == "basarili"

        # Kişisel hesap
        assert (
            client.put(
                f"/api/ayarlar/kullanici/{ids['norm_id']}",
                json={
                    "smtp_sunucu": "mail.kisisel.com",
                    "smtp_port": 587,
                    "smtp_guvenlik": "tls",
                    "smtp_kullanici": "ayse@mermer.com",
                    "smtp_parola": "AyseSifre42",
                    "imap_sunucu": "mail.kisisel.com",
                    "imap_port": 993,
                },
            ).status_code
            == 200
        )
        r_pers = client.post(f"/api/ayarlar/kullanici/{ids['norm_id']}/eposta/test", json={})
        assert r_pers.status_code == 200
        assert r_pers.get_json()["gonderilmis_kopya"]["durum"] == "basarili"
        assert len(FakeImapServer.appended) == 2
        assert FakeImapServer.appended[0][0] == "INBOX.Sent"
        assert FakeImapServer.appended[1][0] == "INBOX.Sent"

    def test_imap_missing_folder_no_leak_and_logs_imap_hata(self, eposta_env, caplog) -> None:
        app, TestSession, ids = eposta_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "Parola123",
                "imap_sunucu": "mail.mermer.com",
                "imap_port": 993,
            },
        )
        FakeImapServer.mailboxes = [
            b'(\\HasNoChildren) "." "INBOX"',
            b'(\\HasNoChildren) "." "GizliKlasorXYZ"',
        ]

        with caplog.at_level("WARNING", logger="core.eposta_kopya"):
            r = client.post(f"/api/proforma/{ids['proforma_id']}/eposta", json={"alici": "buyer@romastone.it"})

        assert r.status_code == 200
        data = r.get_json()
        raw_text = r.get_data(as_text=True)
        assert data["durum"] == "Gönderildi"
        assert data["gonderilmis_kopya"]["durum"] == "basarisiz"
        # Klasör listesi asla API yanıtına sızmaz
        assert "GizliKlasorXYZ" not in raw_text
        # Sunucu logunda imap_hata ve klasör bilgisi yer alır
        assert any("imap_hata" in rec.message and "GizliKlasorXYZ" in rec.message for rec in caplog.records)

        with TestSession() as s:
            pf = s.get(Siparisler, ids["proforma_id"])
            assert pf is not None and pf.durum == "Gönderildi"

    def test_empty_imap_denenmedi_and_ui_note(self, eposta_env) -> None:
        app, _, ids = eposta_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "Parola123",
                "imap_sunucu": "",
            },
        )
        r_page = client.get("/admin/eposta-ayarlari")
        assert r_page.status_code == 200
        assert "IMAP girilmedi, Gönderilmiş kopyası tutulmaz" in r_page.get_data(as_text=True)

        r_test = client.post("/api/ayarlar/smtp/test", json={})
        assert r_test.status_code == 200
        data = r_test.get_json()
        assert data["gonderilmis_kopya"]["durum"] == "denenmedi"
        assert data["warnings"] == []

    def test_partial_update_preserves_imap_and_empty_clears_it(self, eposta_env) -> None:
        app, TestSession, ids = eposta_env
        client = app.test_client()
        _login(client, "ADMIN", "123456", ids["firma_id"])

        # İlk tam kayıt (IMAP dolu)
        r1 = client.post(
            "/api/ayarlar/smtp",
            json={
                "smtp_sunucu": "mail.mermer.com",
                "smtp_port": 587,
                "smtp_guvenlik": "tls",
                "smtp_kullanici": "info@mermer.com",
                "smtp_parola": "Parola123",
                "imap_sunucu": "imap.mermer.com",
                "imap_port": 993,
            },
        )
        assert r1.status_code == 200
        assert r1.get_json()["imap_sunucu"] == "imap.mermer.com"

        # Kısmi kayıt: gövdede imap_sunucu yok -> korunmalı!
        r2 = client.post(
            "/api/ayarlar/smtp",
            json={"gonderen_ad": "Milestone Mermer A.Ş."},
        )
        assert r2.status_code == 200
        d2 = r2.get_json()
        assert d2["imap_sunucu"] == "imap.mermer.com"
        assert d2["imap_port"] == 993
        assert d2["gonderen_ad"] == "Milestone Mermer A.Ş."

        # Açıkça boş gönderilen alan temizlenmeli
        r3 = client.post("/api/ayarlar/smtp", json={"imap_sunucu": ""})
        assert r3.status_code == 200
        assert r3.get_json()["imap_sunucu"] == ""
        with TestSession() as s:
            firma = s.get(Firmalar, ids["firma_id"])
            assert firma is not None and firma.imap_sunucu is None

    def test_legacy_unencrypted_yok_blocks_with_smtp_sifresiz_log_no_fallback(self, eposta_env, caplog) -> None:
        app, TestSession, ids = eposta_env
        with TestSession() as s:
            firma = s.get(Firmalar, ids["firma_id"])
            user = s.get(Kullanicilar, ids["norm_id"])
            assert firma is not None and user is not None
            # Firma ortak hesabı geçerli
            firma.smtp_sunucu = "mail.ortak.com"
            firma.smtp_guvenlik = "tls"
            firma.smtp_kullanici = "ortak@mermer.com"
            firma.smtp_parola_enc = encrypt_smtp_password("ortak-sifre")
            # Kullanıcının eski kaydında smtp_guvenlik = 'yok' kalmış
            user.smtp_sunucu = "mail.eski.com"
            user.smtp_guvenlik = "yok"
            user.smtp_kullanici = "ayse@mermer.com"
            user.smtp_parola_enc = encrypt_smtp_password("ayse-sifre")
            s.commit()

        user_c = app.test_client()
        _login(user_c, "SATIS1", "123456", ids["firma_id"])
        with caplog.at_level("WARNING", logger="core.eposta"):
            r = user_c.post(f"/api/proforma/{ids['proforma_id']}/eposta", json={"alici": "buyer@romastone.it"})

        assert r.status_code == 400
        assert r.get_json()["error"] == "Güvenlik ayarı şifresiz; TLS seçip kaydedin."
        assert FakeSmtpServer.sent_messages == []
        sifresiz_logs = [rec for rec in caplog.records if "smtp_sifresiz" in rec.message]
        assert len(sifresiz_logs) == 1
