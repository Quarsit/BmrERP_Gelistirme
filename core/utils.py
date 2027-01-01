"""Ortak yardımcılar: TR sayı/para/kur formatlama, TR büyük harf, kod üretici, Fiori flash."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from flask import Flask, flash, g, has_request_context, session
from sqlalchemy import select, text
from sqlalchemy.orm import Session

CURRENCY_SYMBOLS: dict[str, str] = {
    "TRY": "₺",
    "USD": "$",
    "EUR": "€",
}

DEFAULT_UPPERCASE_EXCLUDES: frozenset[str] = frozenset(
    {
        "eposta",
        "email",
        "password",
        "sifre",
        "url",
        "website",
        "aktif",
        "nakliye_dahil",
        "kdv_dahil",
        "fatura_islendi",
    }
)


def tr_upper(value: Any) -> str:
    """Türkçe karakter kurallarına (i->İ, ı->I) uygun büyük harf dönüşümü yapar."""
    if value is None:
        return ""
    return str(value).replace("i", "İ").replace("ı", "I").upper()


def code_upper(value: Any) -> str:
    """Kod alanları (CRI-0001, URN-0001, GIB..., TRY) için ASCII uyumlu büyük harf dönüşümü."""
    if value is None:
        return ""
    return str(value).strip().upper()


def code_upper_opt(value: str | None) -> str | None:
    """Boş değilse kırpıp ASCII uyumlu büyük harfe çevirir; boşsa None döndürür."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned.upper() if cleaned else None


def tr_upper_opt(value: str | None) -> str | None:
    """Boş değilse kırpıp Türkçe büyük harfe çevirir; boşsa None döndürür."""
    if value is None:
        return None
    cleaned = value.strip()
    return tr_upper(cleaned) if cleaned else None


def normalize_form_uppercase(
    form: dict[str, Any],
    *,
    exclude_keys: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Form sözlüğündeki metin alanlarını (e-posta/şifre/URL hariç) Türkçe BÜYÜK HARFE çevirir."""
    excluded = set(DEFAULT_UPPERCASE_EXCLUDES)
    if exclude_keys:
        excluded.update(exclude_keys)

    normalized: dict[str, Any] = {}
    for key, val in form.items():
        if key in excluded or not isinstance(val, str):
            normalized[key] = val
        else:
            normalized[key] = tr_upper(val)
    return normalized


def is_checked(value: Any) -> bool:
    """HTML checkbox değerlerini güvenli biçimde bool'a çevirir."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"on", "1", "true", "evet", "yes"}


def format_tr_number(value: Any, decimals: int = 2, default: str = "0,00") -> str:
    """Sayısal değeri Türkçe formata çevirir (binlik nokta, ondalık virgül)."""
    if value is None or value == "":
        return default

    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default

    quant = Decimal("1") if decimals <= 0 else Decimal("1." + ("0" * decimals))
    rounded = dec.quantize(quant, rounding=ROUND_HALF_UP)

    sign = "-" if rounded < 0 else ""
    abs_val = abs(rounded)

    formatted_en = f"{abs_val:,.{decimals}f}" if decimals > 0 else f"{abs_val:,.0f}"
    formatted_tr = formatted_en.replace(",", "_").replace(".", ",").replace("_", ".")
    return f"{sign}{formatted_tr}"


def format_currency(
    value: Any,
    currency: str = "TRY",
    decimals: int = 2,
    use_symbol: bool = False,
) -> str:
    """Tutarı Türkçe formatta para birimi ile birlikte döndürür."""
    num_str = format_tr_number(value, decimals=decimals)
    code = (currency or "TRY").upper()
    suffix = CURRENCY_SYMBOLS.get(code, code) if use_symbol else code
    return f"{num_str} {suffix}"


def format_rate(value: Any, default: str = "0,0000") -> str:
    """Döviz kurlarını 4 ondalık hane hassasiyetiyle Türkçe formatlar."""
    return format_tr_number(value, decimals=4, default=default)


def format_input_decimal(value: Any, decimals: int = 2) -> str:
    """Form input alanları için binlik ayraçsız, ondalık virgüllü değer üretir."""
    if value is None or value == "":
        return ""
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return ""
    quant = Decimal("1") if decimals <= 0 else Decimal("1." + ("0" * decimals))
    rounded = dec.quantize(quant, rounding=ROUND_HALF_UP)
    return f"{rounded:.{decimals}f}".replace(".", ",")


def format_tr_date(value: date | datetime | str | None, default: str = "-") -> str:
    """Tarih değerini GG.AA.YYYY biçiminde döndürür."""
    if value is None or value == "":
        return default
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    return str(value)


def parse_decimal(
    raw: Any,
    *,
    decimals: int = 2,
    default: Decimal | None = None,
    allow_negative: bool = True,
) -> Decimal:
    """Türkçe ('1.250,50', '38,4521') veya noktalı ('1250.50') metni güvenli Decimal'a çevirir."""
    if raw is None:
        if default is not None:
            return default
        raise ValueError("Sayısal değer boş bırakılamaz.")

    text = str(raw).strip().replace(" ", "")
    if not text:
        if default is not None:
            return default
        raise ValueError("Sayısal değer boş bırakılamaz.")

    for sym in ("₺", "$", "€", "TRY", "USD", "EUR"):
        text = text.replace(sym, "")

    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        if text.count(",") == 1:
            text = text.replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "." in text:
        if text.count(".") > 1:
            text = text.replace(".", "")
        elif decimals <= 2 and re.match(r"^[+-]?[1-9]\d{0,2}\.\d{3}$", text):
            # Tek noktalı parasal ifadelerde ('1.250' -> 1250,00) Türkçe binlik ayracı olarak yorumla.
            text = text.replace(".", "")

    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Geçersiz sayı formatı: '{raw}'") from exc

    if not allow_negative and dec < 0:
        raise ValueError("Bu alan negatif değer alamaz.")

    quant = Decimal("1") if decimals <= 0 else Decimal("1." + ("0" * decimals))
    return dec.quantize(quant, rounding=ROUND_HALF_UP)


def generate_next_code(
    session: Session,
    model: type,
    column_name: str,
    prefix: str,
    width: int = 4,
    *,
    firma_id: int | None = None,
) -> str:
    """Belirtilen önek için (model firma_id içeriyorsa firma bazında izole) bir sonraki sıralı kodu üretir."""
    clean_prefix = tr_upper(prefix.strip())
    col = getattr(model, column_name)
    pattern = re.compile(rf"^{re.escape(clean_prefix)}-(\d+)$", re.IGNORECASE)

    resolved_firma = firma_id
    if hasattr(model, "firma_id"):
        if resolved_firma is None and has_request_context():
            resolved_firma = getattr(g, "active_firma_id", None)

    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        # Aynı önek/firma için eşzamanlı kod üretimini transaction boyunca serileştir.
        lock_key = f"seq:{model.__tablename__}:{column_name}:{resolved_firma or 0}:{clean_prefix}"
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": lock_key},
        )

    stmt = select(col).where(col.ilike(f"{clean_prefix}-%"))
    if hasattr(model, "firma_id") and resolved_firma is not None:
        stmt = stmt.where(model.firma_id == resolved_firma)

    existing_codes = session.scalars(stmt).all()

    max_num = 0
    for code in existing_codes:
        if not code:
            continue
        match = pattern.match(code.strip())
        if match:
            num = int(match.group(1))
            if num > max_num:
                max_num = num

    return f"{clean_prefix}-{max_num + 1:0{width}d}"


_LOT_TRAILING_SEQ_RE = re.compile(r"-(\d+)$")
_LOT_SPLIT_SUFFIX_RE = re.compile(r"(-T\d+)$", re.IGNORECASE)


def resolve_stock_display_code(
    *,
    lot_no: str | None,
    kategori: str | None = None,
    blok_no: str | None = None,
    ana_lot_kodu: str | None = None,
    plaka_sira_no: int | None = None,
    kasa_no: str | None = None,
) -> str:
    """Teknik lot_no yerine sahada kullanılan birincil stok kodunu döndürür.

    - BLOK: Doğrudan Blok No (ör. MLS4591, ABC123)
    - PLAKA: {BLOK_NO}-{SIRA_NO} (ör. K6490-01, MLS4591-01)
    - EBATLI: Doğrudan Kasa / Parti No (yoksa teknik lot_no)
    """
    raw_lot = (lot_no or "").strip()
    kat = tr_upper((kategori or "").strip())
    blk = (blok_no or "").strip()
    ana = (ana_lot_kodu or "").strip()
    kasa = (kasa_no or "").strip()

    if kat == "BLOK":
        return blk or raw_lot

    if kat == "EBATLI":
        return kasa or raw_lot

    if kat == "PLAKA":
        base = blk or (ana if ana and not ana.upper().startswith("LOT-") else "")
        if base:
            # Zaten '{base}-...' biçimindeyse (ör. K6490-01 veya K6490-01-T1) doğrudan kullan
            if raw_lot.upper().startswith(f"{base.upper()}-"):
                return raw_lot
            split_m = _LOT_SPLIT_SUFFIX_RE.search(raw_lot)
            split_suffix = split_m.group(1).upper() if split_m else ""
            lot_core = raw_lot[: split_m.start()] if split_m else raw_lot
            if plaka_sira_no is not None and int(plaka_sira_no) >= 0:
                return f"{base}-{int(plaka_sira_no):02d}{split_suffix}"
            seq_m = _LOT_TRAILING_SEQ_RE.search(lot_core)
            if seq_m:
                return f"{base}-{seq_m.group(1)}{split_suffix}"
            return f"{base}{split_suffix}"
        return raw_lot

    return blk or kasa or raw_lot


# --- SAP Fiori MessageStrip uyumlu standart flash yardımcıları ---


def _flash_unique(message: str, category: str) -> None:
    """Aynı kategori ve metindeki flash mesajının oturum kuyruğunda üst üste çoğalmasını engeller."""
    if has_request_context():
        flashes = session.get("_flashes")
        if flashes and (category, message) in flashes:
            return
    flash(message, category)


def flash_success(message: str) -> None:
    """Başarılı işlem bildirimi (Fiori Positive / Success)."""
    _flash_unique(message, "positive")


def flash_error(message: str) -> None:
    """Hata bildirimi (Fiori Negative / Error)."""
    _flash_unique(message, "negative")


def flash_warning(message: str) -> None:
    """Uyarı bildirimi (Fiori Critical / Warning)."""
    _flash_unique(message, "critical")


def flash_info(message: str) -> None:
    """Bilgilendirme mesajı (Fiori Information)."""
    _flash_unique(message, "information")


def register_template_filters(app: Flask) -> None:
    """Jinja2 şablonlarında kullanılacak TR ve çok dilli (TR/EN) belge formatlama filtrelerini kaydeder."""
    from core.i18n_docs import format_doc_date, format_doc_money, format_doc_number

    app.jinja_env.filters["tr_num"] = format_tr_number
    app.jinja_env.filters["tr_money"] = format_currency
    app.jinja_env.filters["tr_rate"] = format_rate
    app.jinja_env.filters["tr_date"] = format_tr_date
    app.jinja_env.filters["tr_input"] = format_input_decimal
    app.jinja_env.filters["tr_upper"] = tr_upper
    app.jinja_env.filters["doc_num"] = format_doc_number
    app.jinja_env.filters["doc_money"] = format_doc_money
    app.jinja_env.filters["doc_date"] = format_doc_date
