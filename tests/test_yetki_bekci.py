"""Paket 3B — MermerERP Uygulama Uç Noktaları Yetki ve Kimlik Doğrulama Bekçi Testi.

`app.url_map.iter_rules()` üzerinden uygulamadaki tüm HTTP uçlarını (routes) tarar.
Gerekçeli açık beyaz liste (`PUBLIC_ROUTE_WHITELIST`) dışındaki her endpoint için:
1. Kaynak kodunda veya dekoratör zincirinde (ya da bağlı olduğu Blueprint'in `before_request`
   koruyucusunda) açık kimlik doğrulama / yetki / firma izolasyonu denetimi bulunduğunu doğrular.
2. Herhangi bir uçta yetki kontrolü veya dekoratör unutulmuşsa, hangi endpoint, URL kuralı,
   dosya yolu, satır numarası ve fonksiyon adı olduğunu açıkça raporlayarak testi kırmızıya düşürür.
3. Beyaz liste dışındaki GET uçlarının oturumsuz isteklerde anonim erişime kapalı olduğunu doğrular.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import Any

import pytest
from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import core.database as core_db
from app import create_app
from core.database import Base, seed_default_company_and_admin

# Gerekçeli açık beyaz liste (endpoint -> gerekçe)
PUBLIC_ROUTE_WHITELIST: dict[str, str] = {
    "static": "Statik CSS/JS/görsel dosyaları kimlik doğrulaması gerektirmez.",
    "auth.login": "Kullanıcı giriş ekranı oturum öncesi erişime açık olmalıdır.",
    "auth.logout": "Oturum kapatma ucu her durumda güvenli temizlik için erişilebilir olmalıdır.",
    "auth.sifre_degistir": "İlk giriş zorunlu şifre değiştirme akışı firma seçimi öncesi çalışır (içeride get_current_user kontrolü de vardır).",
    "health": "Sağlık kontrolü (healthcheck) ucu izleme servisleri için ayrılmıştır.",
    "sistem.health": "Sağlık kontrolü (healthcheck) ucu izleme servisleri için ayrılmıştır.",
}

# Dekoratör adlarında kabul edilen yetki/oturum koruyucuları
GUARD_DECORATOR_NAMES: frozenset[str] = frozenset(
    {
        "login_required",
        "require_admin",
        "require_permission",
        "_require_tanimlamalar",
        "_require_ortaklik",
    }
)

# Fonksiyon gövdesi veya yardımcı koruyucu çağrılarında kabul edilen yetki/oturum/izolasyon denetimleri
GUARD_CALL_AND_SYMBOL_NAMES: frozenset[str] = frozenset(
    {
        "login_required",
        "require_admin",
        "require_permission",
        "has_permission",
        "can_read",
        "can_write",
        "can_manage_system",
        "can_access_hub",
        "can_access_card",
        "can_view_stock_cost",
        "can_edit_stock_cost",
        "can_delete_stock",
        "can_view_audit_logs",
        "can_approve_reklamasyon_discount",
        "can_access_reklamasyon",
        "get_current_user",
        "verify_record_company",
        "_check_cost_access",
        "_can_read_tanimlamalar",
        "_can_write_tanimlamalar",
        "_can_read_ortaklik",
        "_can_write_ortaklik",
        "_can_post_cari",
        "current_user",
        "session",
    }
)


def _is_whitelisted_endpoint(endpoint: str, rule_path: str) -> bool:
    if endpoint in PUBLIC_ROUTE_WHITELIST:
        return True
    if endpoint.endswith(".static"):
        return True
    if rule_path in {"/auth/login", "/auth/logout", "/auth/sifre-degistir", "/health"}:
        return True
    return False


def _extract_ast_guard_evidence(source_code: str) -> list[str]:
    """Verilen Python fonksiyon kaynak kodunu AST ile ayrıştırıp yetki/oturum kanıtlarını döndürür."""
    dedented = inspect.cleandoc(source_code)
    try:
        tree = ast.parse(dedented)
    except SyntaxError:
        # Çok nadir girinti durumlarında satır bazlı yedek kontrol
        return [
            tok
            for tok in (*GUARD_DECORATOR_NAMES, *GUARD_CALL_AND_SYMBOL_NAMES)
            if tok in source_code
        ]

    evidence: list[str] = []

    def _decorator_label(node: ast.AST) -> str | None:
        target = node.func if isinstance(node, ast.Call) else node
        if isinstance(target, ast.Name):
            return target.id
        if isinstance(target, ast.Attribute):
            return target.attr
        return None

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                dec_name = _decorator_label(dec)
                if dec_name and (
                    dec_name in GUARD_DECORATOR_NAMES or dec_name.startswith("_require_")
                ):
                    evidence.append(f"@{dec_name}")
        elif isinstance(node, ast.Call):
            fn_node = node.func
            call_name = (
                fn_node.id
                if isinstance(fn_node, ast.Name)
                else (fn_node.attr if isinstance(fn_node, ast.Attribute) else None)
            )
            if call_name and call_name in GUARD_CALL_AND_SYMBOL_NAMES:
                evidence.append(f"{call_name}()")
        elif isinstance(node, ast.Name) and node.id in {"session", "current_user"}:
            evidence.append(node.id)

    return sorted(set(evidence))


def _collect_blueprint_before_request_evidence(app: Flask) -> dict[str, list[str]]:
    """Blueprint seviyesinde tanımlanmış `before_request` yetki kancalarını çözümler."""
    bp_evidence: dict[str, list[str]] = {}
    for bp_name, funcs in app.before_request_funcs.items():
        if not bp_name:
            continue
        collected: list[str] = []
        for fn in funcs:
            target = inspect.unwrap(fn)
            try:
                src = inspect.getsource(target)
            except OSError:
                continue
            for ev in _extract_ast_guard_evidence(src):
                collected.append(f"blueprint:{bp_name}.before_request->{ev}")
        if collected:
            bp_evidence[bp_name] = sorted(set(collected))
    return bp_evidence


def inspect_unprotected_endpoints(app: Flask) -> list[dict[str, Any]]:
    """`app.url_map.iter_rules()` üzerindeki tüm uçları tarar ve korumasız olanları döndürür."""
    bp_guards = _collect_blueprint_before_request_evidence(app)
    violations: list[dict[str, Any]] = []
    seen_rules: set[tuple[str, str]] = set()

    for rule in sorted(app.url_map.iter_rules(), key=lambda r: (r.endpoint, r.rule)):
        endpoint = rule.endpoint
        rule_key = (endpoint, rule.rule)
        if rule_key in seen_rules:
            continue
        seen_rules.add(rule_key)

        if _is_whitelisted_endpoint(endpoint, rule.rule):
            continue

        view_fn = app.view_functions.get(endpoint)
        if view_fn is None:
            violations.append(
                {
                    "endpoint": endpoint,
                    "rule": rule.rule,
                    "methods": sorted((rule.methods or set()) - {"HEAD", "OPTIONS"}),
                    "file": "<bilinmiyor>",
                    "line": 0,
                    "function": "<view_function_yok>",
                    "reason": "Endpoint için kayıtlı view fonksiyonu bulunamadı.",
                }
            )
            continue

        unwrapped = inspect.unwrap(view_fn)
        file_path = inspect.getsourcefile(unwrapped) or "<bilinmiyor>"
        try:
            _, line_no = inspect.getsourcelines(unwrapped)
        except OSError:
            line_no = 0

        evidence: list[str] = []
        for candidate_fn in (view_fn, unwrapped):
            try:
                src = inspect.getsource(candidate_fn)
            except OSError:
                src = ""
            if src:
                evidence.extend(_extract_ast_guard_evidence(src))

        bp_name = endpoint.split(".", 1)[0] if "." in endpoint else ""
        if bp_name in bp_guards:
            evidence.extend(bp_guards[bp_name])

        if not evidence:
            rel_file = file_path
            try:
                rel_file = str(Path(file_path).resolve().relative_to(Path.cwd().resolve()))
            except ValueError:
                pass
            violations.append(
                {
                    "endpoint": endpoint,
                    "rule": rule.rule,
                    "methods": sorted((rule.methods or set()) - {"HEAD", "OPTIONS"}),
                    "file": rel_file,
                    "line": line_no,
                    "function": unwrapped.__name__,
                    "reason": (
                        "Kaynak kodda veya dekoratörde yetki/oturum kontrolü "
                        "(@require_permission, @require_admin, @login_required, can_*, "
                        "get_current_user, session, current_user, verify_record_company) bulunamadı."
                    ),
                }
            )

    return violations


def _format_violation_report(violations: list[dict[str, Any]]) -> str:
    lines = [
        f"YETKİ BEKÇİSİ İHLALİ: {len(violations)} uç noktada yetki/kimlik doğrulama denetimi eksik!",
    ]
    for item in violations:
        methods_str = ",".join(item["methods"])
        lines.append(
            f"  - Endpoint: {item['endpoint']} | URL: {item['rule']} [{methods_str}] | "
            f"Konum: {item['file']}:{item['line']} -> def {item['function']}() | "
            f"Detay: {item['reason']}"
        )
    return "\n".join(lines)


def test_tum_uygulama_uclari_yetki_veya_oturum_kontrolune_sahip():
    """Beyaz liste dışındaki tüm Flask uçları açık yetki veya oturum denetimi içermelidir."""
    app = create_app()
    all_rules = list(app.url_map.iter_rules())
    assert len(all_rules) > 50, "Uygulama rotaları yüklenmemiş görünüyor."

    violations = inspect_unprotected_endpoints(app)
    assert not violations, _format_violation_report(violations)


def test_yetki_bekcisi_korumasiz_ucu_dosya_ve_fonksiyon_adiyla_yakalar():
    """Dekoratörü veya yetki kontrolü unutulmuş bir uç eklendiğinde bekçi testi net hata üretmelidir."""
    app = create_app()

    @app.route("/ic-denetim/unutulmus-acik-uc", methods=["GET", "POST"])
    def unutulmus_korumasiz_gorunum():
        return "acik veri"

    violations = inspect_unprotected_endpoints(app)
    matching = [v for v in violations if v["endpoint"] == "unutulmus_korumasiz_gorunum"]
    assert len(matching) == 1

    report = _format_violation_report(matching)
    assert "unutulmus_korumasiz_gorunum" in report
    assert "/ic-denetim/unutulmus-acik-uc" in report
    assert "test_yetki_bekci.py" in report


def test_anonim_istekler_korumali_uclardan_login_ekranina_yonlendirilir(monkeypatch: pytest.MonkeyPatch):
    """Gerçek oturum modunda (TEST_BYPASS_AUTH=False) anonim istekler korunan uçlara erişememelidir."""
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
        seed_default_company_and_admin(s)
        s.commit()

    app = create_app()
    app.config["TESTING"] = True
    app.config["TEST_BYPASS_AUTH"] = False
    client = app.test_client()

    checked_count = 0
    for rule in sorted(app.url_map.iter_rules(), key=lambda r: r.endpoint):
        if _is_whitelisted_endpoint(rule.endpoint, rule.rule):
            continue
        if rule.arguments:
            continue
        methods = rule.methods or set()
        if "GET" not in methods:
            continue

        resp = client.get(rule.rule, follow_redirects=False)
        checked_count += 1
        assert resp.status_code in {302, 401, 403}, (
            f"Oturumsuz GET isteği korumasız yanıt döndürdü! "
            f"Endpoint={rule.endpoint}, URL={rule.rule}, HTTP={resp.status_code}"
        )
        if resp.status_code == 302:
            assert "/auth/login" in (resp.headers.get("Location") or ""), (
                f"Oturumsuz istek login sayfasına yönlendirilmedi: "
                f"Endpoint={rule.endpoint}, Location={resp.headers.get('Location')}"
            )

    assert checked_count >= 25
