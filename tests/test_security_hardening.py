"""Güvenlik sertleştirme testleri: CSRF, çerez/başlıklar, |tojson XSS, brute-force, oturum_surum ve hata sayfaları."""

from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.config import Config
from core.database import Base, seed_default_company_and_admin, seed_default_definitions
from core.models import Firmalar, KasaBanka, Kullanicilar
from core.security import (
    CSRF_HEADER_NAME,
    CSRF_SESSION_KEY,
    login_attempt_tracker,
    validate_secret_key,
)
from modules.auth.services import (
    change_user_password,
    save_kullanici_firma_yetki,
    validate_and_save_kullanici,
)


@pytest.fixture(autouse=True)
def _reset_login_tracker():
    login_attempt_tracker.clear_all()
    yield
    login_attempt_tracker.clear_all()


@pytest.fixture()
def sec_app(monkeypatch):
    """Gerçek kimlik doğrulama ve bellek içi SQLite ile güvenlik test uygulaması."""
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
        s.commit()

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    app.config["ENFORCE_PASSWORD_CHANGE"] = False
    yield app, TestSession
    test_engine.dispose()


def _extract_meta_csrf(html: str) -> str:
    match = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', html)
    assert match is not None, "HTML içinde <meta name='csrf-token'> bulunamadı"
    return match.group(1)


def _login_and_select_company(client, TestSession, *, username: str = "ADMIN", password: str = "123456"):
    get_resp = client.get("/auth/login")
    assert get_resp.status_code == 200
    token = _extract_meta_csrf(get_resp.get_data(as_text=True))

    login_resp = client.post(
        "/auth/login",
        data={"kullanici_adi": username, "sifre": password, "_csrf": token},
        follow_redirects=False,
    )
    assert login_resp.status_code == 302
    assert "/auth/firma-sec" in login_resp.headers["Location"]

    with TestSession() as s:
        firma = s.scalar(select(Firmalar).order_by(Firmalar.id.asc()).limit(1))
        assert firma is not None
        firma_id = firma.id

    firma_page = client.get("/auth/firma-sec")
    assert firma_page.status_code == 200
    new_token = _extract_meta_csrf(firma_page.get_data(as_text=True))

    sel_resp = client.post(
        "/auth/firma-sec",
        data={"firma_id": str(firma_id), "_csrf": new_token},
        follow_redirects=False,
    )
    assert sel_resp.status_code == 302
    return new_token, firma_id


# ============================================================================
# 1. CSRF KORUMASI TESTLERİ
# ============================================================================


class TestCsrfProtection:
    def test_csrf_rejects_missing_or_invalid_token_and_rotates_on_login(self, sec_app) -> None:
        app, TestSession = sec_app
        app.config["CSRF_ENABLED"] = True
        client = app.test_client()

        # GET /auth/login meta + gizli form alanı içerir
        login_page = client.get("/auth/login")
        assert login_page.status_code == 200
        html = login_page.get_data(as_text=True)
        pre_login_token = _extract_meta_csrf(html)
        assert f'name="_csrf" value="{pre_login_token}"' in html

        # Token olmadan POST -> 403
        no_tok = client.post(
            "/auth/login",
            data={"kullanici_adi": "ADMIN", "sifre": "123456"},
        )
        assert no_tok.status_code == 403

        # Hatalı token ile POST -> 403
        bad_tok = client.post(
            "/auth/login",
            data={"kullanici_adi": "ADMIN", "sifre": "123456", "_csrf": "gecersiz-token"},
        )
        assert bad_tok.status_code == 403

        # Geçerli token ile POST -> 302 ve oturumdaki _csrf yenilenir
        ok_login = client.post(
            "/auth/login",
            data={"kullanici_adi": "ADMIN", "sifre": "123456", "_csrf": pre_login_token},
            follow_redirects=False,
        )
        assert ok_login.status_code == 302
        with client.session_transaction() as sess:
            post_login_token = sess.get(CSRF_SESSION_KEY)
            assert post_login_token
            assert post_login_token != pre_login_token

        # Eski (giriş öncesi) token artık reddedilir
        with TestSession() as s:
            firma_id = s.scalar(select(Firmalar.id).limit(1))
        stale_post = client.post(
            "/auth/firma-sec",
            data={"firma_id": str(firma_id), "_csrf": pre_login_token},
        )
        assert stale_post.status_code == 403

        # Yeni token ile firma seçimi kabul edilir
        valid_post = client.post(
            "/auth/firma-sec",
            data={"firma_id": str(firma_id), "_csrf": post_login_token},
            follow_redirects=False,
        )
        assert valid_post.status_code == 302

    def test_csrf_api_header_enforcement(self, sec_app) -> None:
        app, TestSession = sec_app
        app.config["CSRF_ENABLED"] = True
        client = app.test_client()
        token, _ = _login_and_select_company(client, TestSession)

        # X-CSRF-Token olmadan API POST -> 403 JSON
        denied = client.post(
            "/api/limanlar",
            json={"ad": "Mersin Test", "ulke": "Türkiye", "yukleme_limani": True, "bosaltma_limani": False},
        )
        assert denied.status_code == 403
        assert denied.is_json
        assert denied.get_json()["ok"] is False

        # Geçerli X-CSRF-Token başlığı ile API POST -> 201 JSON
        allowed = client.post(
            "/api/limanlar",
            json={"ad": "Mersin Test", "ulke": "Türkiye", "yukleme_limani": True, "bosaltma_limani": False},
            headers={CSRF_HEADER_NAME: token},
        )
        assert allowed.status_code == 201
        assert allowed.get_json()["ok"] is True


# ============================================================================
# 2. GÜVENLİ SESSION COOKIE & HTTP GÜVENLİK BAŞLIKLARI
# ============================================================================


class TestCookiesAndSecurityHeaders:
    def test_cookie_config_and_default_secret_key_warning(self, sec_app, caplog) -> None:
        app, _ = sec_app
        assert app.config["SESSION_COOKIE_HTTPONLY"] is True
        assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
        assert app.config["PERMANENT_SESSION_LIFETIME"] == timedelta(hours=12)
        assert app.config["MAX_CONTENT_LENGTH"] == 20 * 1024 * 1024

        app.config["SECRET_KEY"] = Config.DEFAULT_SECRET_KEY
        app.config["DEBUG"] = False
        app.config["ENV"] = "production"
        with pytest.raises(RuntimeError, match="FLASK_SECRET_KEY"):
            validate_secret_key(app)

        app.config["SECRET_KEY"] = ""
        with pytest.raises(RuntimeError):
            validate_secret_key(app)

        app.config["ENV"] = "development"
        with caplog.at_level(logging.WARNING):
            app.config["SECRET_KEY"] = Config.DEFAULT_SECRET_KEY
            validate_secret_key(app)
        assert any("FLASK_SECRET_KEY" in rec.message for rec in caplog.records)

        app.config["ENV"] = "production"
        app.config["SECRET_KEY"] = "x" * 64
        validate_secret_key(app)

    def test_http_security_headers_and_hsts_on_https(self, sec_app) -> None:
        app, _ = sec_app
        client = app.test_client()

        resp_http = client.get("/auth/login")
        assert resp_http.headers["X-Content-Type-Options"] == "nosniff"
        assert resp_http.headers["X-Frame-Options"] == "DENY"
        assert resp_http.headers["Referrer-Policy"] == "same-origin"
        assert "Strict-Transport-Security" not in resp_http.headers

        resp_https = client.get("/auth/login", headers={"X-Forwarded-Proto": "https"})
        assert "Strict-Transport-Security" in resp_https.headers
        assert "max-age=31536000" in resp_https.headers["Strict-Transport-Security"]


# ============================================================================
# 3. |tojson STORED XSS KAÇIŞ TESTİ
# ============================================================================


class TestStoredXssToJsonEscaping:
    def test_no_unsafe_safe_filter_remains_in_templates(self) -> None:
        root = Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        for folder in (root / "templates", root / "modules"):
            for html_file in folder.rglob("*.html"):
                content = html_file.read_text(encoding="utf-8")
                if re.search(r"\|\s*safe\b", content):
                    offenders.append(str(html_file.relative_to(root)))
        assert offenders == [], f"Güvensiz |safe kullanımı tespit edildi: {offenders}"

    def test_fatura_form_escapes_script_breakout_payload_via_tojson(self, sec_app) -> None:
        app, TestSession = sec_app
        client = app.test_client()
        _, firma_id = _login_and_select_company(client, TestSession)

        xss_payload = '</script><script>alert("xss")</script>'
        with TestSession() as s:
            banka = KasaBanka(
                firma_id=firma_id,
                hesap_kodu="BNK-XSS",
                hesap_adi=f"Test Banka {xss_payload}",
                hesap_tipi="Banka",
                para_birimi="USD",
                banka_adi=xss_payload,
                aktif=True,
            )
            s.add(banka)
            s.commit()

        resp = client.get("/fatura/yeni")
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)

        # Ham </script><script> etiketi HTML içine kesinlikle sızmamalı
        assert xss_payload not in html
        match = re.search(
            r'<script id="faturaBankalarJson" type="application/json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        assert match is not None
        raw_json = match.group(1)
        assert "\\u003c/script\\u003e" in raw_json
        # JS JSON.parse ile birebir orijinal değere geri döner
        parsed = json.loads(raw_json)
        assert any(item.get("banka_adi") == xss_payload for item in parsed)


# ============================================================================
# 4. LOGIN BRUTE-FORCE KORUMASI & OTURUM_SURUM DÜŞÜRME
# ============================================================================


class TestBruteForceAndSessionVersion:
    def test_login_locks_after_5_failed_attempts(self, sec_app) -> None:
        app, _ = sec_app
        client = app.test_client()

        for attempt in range(4):
            resp = client.post(
                "/auth/login",
                data={"kullanici_adi": "ADMIN", "sifre": f"yanlis-{attempt}"},
            )
            assert resp.status_code == 401

        # 5. başarısız deneme -> 429 kilit
        fifth = client.post(
            "/auth/login",
            data={"kullanici_adi": "ADMIN", "sifre": "yanlis-son"},
        )
        assert fifth.status_code == 429

        # Kilitliyken doğru şifre bile 429 döner
        blocked_valid = client.post(
            "/auth/login",
            data={"kullanici_adi": "ADMIN", "sifre": "123456"},
        )
        assert blocked_valid.status_code == 429

        # Farklı kullanıcı adı aynı IP'den etkilenmez
        other_user = client.post(
            "/auth/login",
            data={"kullanici_adi": "BASKA_KULLANICI", "sifre": "yanlis"},
        )
        assert other_user.status_code == 401

    def test_oturum_surum_drops_old_sessions_on_password_role_and_deactivation(self, sec_app) -> None:
        app, TestSession = sec_app
        with TestSession() as s:
            firma = s.scalar(select(Firmalar).order_by(Firmalar.id.asc()).limit(1))
            assert firma is not None
            firma_id = firma.id
            user, errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "SURUM_USER",
                    "ad_soyad": "SÜRÜM TEST",
                    "sifre": "ilk123",
                    "aktif": "on",
                    "birim": "PAZARLAMA_SATIS",
                },
                yetkili_firma_ids=[firma_id],
            )
            assert not errs and user is not None
            user_id = user.id

        # 1) Şifre değişimi: eski oturum anında düşer
        client_a = app.test_client()
        client_b = app.test_client()
        _login_and_select_company(client_a, TestSession, username="SURUM_USER", password="ilk123")
        _login_and_select_company(client_b, TestSession, username="SURUM_USER", password="ilk123")

        assert client_a.get("/").status_code == 200
        assert client_b.get("/").status_code == 200

        with TestSession() as s:
            u = s.get(Kullanicilar, user_id)
            assert u is not None
            prev_ver = u.oturum_surum
            errs = change_user_password(
                s, u, current_password="ilk123", new_password="yeni456", confirm_password="yeni456"
            )
            assert not errs
            assert u.oturum_surum == prev_ver + 1

        dropped = client_b.get("/", follow_redirects=False)
        assert dropped.status_code == 302
        assert "/auth/login" in dropped.headers["Location"]

        # 2) Rol değişimi: yeni giriş yap, ardından rolü değiştir -> oturum anında düşer
        client_c = app.test_client()
        _login_and_select_company(client_c, TestSession, username="SURUM_USER", password="yeni456")
        assert client_c.get("/").status_code == 200

        with TestSession() as s:
            u = s.get(Kullanicilar, user_id)
            assert u is not None
            prev_ver = u.oturum_surum
            _, errs = save_kullanici_firma_yetki(
                s,
                kullanici=u,
                firma_id=firma_id,
                rol_adi="İZLEYİCİ",
                form={},
            )
            assert not errs
            assert u.oturum_surum == prev_ver + 1

        dropped_role = client_c.get("/", follow_redirects=False)
        assert dropped_role.status_code == 302
        assert "/auth/login" in dropped_role.headers["Location"]

        # 3) Pasife alma: oturum_surum artar ve aktif oturum anında düşer
        client_d = app.test_client()
        _login_and_select_company(client_d, TestSession, username="SURUM_USER", password="yeni456")
        assert client_d.get("/").status_code == 200

        with TestSession() as s:
            u = s.get(Kullanicilar, user_id)
            assert u is not None
            prev_ver = u.oturum_surum
            updated, errs = validate_and_save_kullanici(
                s,
                {
                    "kullanici_adi": "SURUM_USER",
                    "ad_soyad": "SÜRÜM TEST",
                    "birim": "PAZARLAMA_SATIS",
                    # aktif yok -> False
                },
                instance=u,
            )
            assert not errs and updated is not None
            assert updated.aktif is False
            assert updated.oturum_surum == prev_ver + 1

        dropped_inactive = client_d.get("/", follow_redirects=False)
        assert dropped_inactive.status_code == 302
        assert "/auth/login" in dropped_inactive.headers["Location"]


# ============================================================================
# 5. MAX_CONTENT_LENGTH & MERKEZİ HATA SAYFALARI (404 / 413 / 500)
# ============================================================================


class TestErrorHandlersAndMaxContentLength:
    def test_404_html_and_api_json(self, sec_app) -> None:
        app, TestSession = sec_app
        client = app.test_client()
        _login_and_select_company(client, TestSession)

        html_404 = client.get("/olmayan-bir-sayfa-xyz")
        assert html_404.status_code == 404
        body = html_404.get_data(as_text=True)
        assert "404" in body
        assert "Sayfa Bulunamadı" in body
        assert "Traceback" not in body

        api_404 = client.get("/api/olmayan-uc-nokta")
        assert api_404.status_code == 404
        assert api_404.is_json
        assert api_404.get_json()["ok"] is False

    def test_413_payload_too_large_html_and_api_json(self, sec_app) -> None:
        app, TestSession = sec_app
        app.config["MAX_CONTENT_LENGTH"] = 128
        client = app.test_client()
        _login_and_select_company(client, TestSession)

        big_payload = {"ad": "A" * 512, "ulke": "Türkiye", "yukleme_limani": True}
        api_413 = client.post("/api/limanlar", json=big_payload)
        assert api_413.status_code == 413
        assert api_413.is_json
        assert api_413.get_json()["ok"] is False

        html_413 = client.post("/auth/firma-sec", data={"firma_id": "1", "dolgu": "B" * 512})
        assert html_413.status_code == 413
        assert "413" in html_413.get_data(as_text=True)
        assert "Traceback" not in html_413.get_data(as_text=True)

    def test_500_hides_stack_trace_for_html_and_api(self, sec_app) -> None:
        app, TestSession = sec_app

        @app.route("/_test_boom_html")
        def _boom_html():
            raise RuntimeError("gizli-ic-hata-detayi-html")

        @app.route("/api/_test_boom_json")
        def _boom_json():
            raise RuntimeError("gizli-ic-hata-detayi-json")

        client = app.test_client()
        _login_and_select_company(client, TestSession)

        app.config["TESTING"] = False
        app.config["PROPAGATE_EXCEPTIONS"] = False

        html_500 = client.get("/_test_boom_html")
        assert html_500.status_code == 500
        body = html_500.get_data(as_text=True)
        assert "500" in body
        assert "Sunucu Hatası" in body
        assert "gizli-ic-hata-detayi-html" not in body
        assert "Traceback" not in body

        api_500 = client.get("/api/_test_boom_json")
        assert api_500.status_code == 500
        assert api_500.is_json
        payload = api_500.get_json()
        assert payload["ok"] is False
        assert "gizli-ic-hata-detayi-json" not in json.dumps(payload)
