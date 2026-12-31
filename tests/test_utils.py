"""core.utils — Türkçe sayı/para/kur formatlama ve Decimal ayrıştırıcı testleri."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from core.utils import (
    format_currency,
    format_input_decimal,
    format_rate,
    format_tr_date,
    format_tr_number,
    parse_decimal,
)


class TestTurkishFormatting:
    def test_format_tr_number_standard_and_negative(self) -> None:
        assert format_tr_number(Decimal("1250450.5")) == "1.250.450,50"
        assert format_tr_number(Decimal("-9876.54")) == "-9.876,54"
        assert format_tr_number(Decimal("0")) == "0,00"
        assert format_tr_number(None) == "0,00"

    def test_format_tr_number_round_half_up(self) -> None:
        assert format_tr_number(Decimal("10.005"), decimals=2) == "10,01"
        assert format_tr_number(Decimal("38.45215"), decimals=4) == "38,4522"

    def test_format_currency_iso_and_symbol(self) -> None:
        assert format_currency(Decimal("12500.5"), "TRY") == "12.500,50 TRY"
        assert format_currency(Decimal("12500.5"), "EUR") == "12.500,50 EUR"
        assert format_currency(Decimal("12500.5"), "USD", use_symbol=True) == "12.500,50 $"
        assert format_currency(Decimal("12500.5"), "TRY", use_symbol=True) == "12.500,50 ₺"

    def test_format_rate_four_decimals(self) -> None:
        assert format_rate(Decimal("38.452")) == "38,4520"
        assert format_rate(Decimal("41.12346")) == "41,1235"
        assert format_rate(None) == "0,0000"

    def test_format_input_decimal_and_date(self) -> None:
        assert format_input_decimal(Decimal("12500.5"), decimals=2) == "12500,50"
        assert format_input_decimal(Decimal("38.4521"), decimals=4) == "38,4521"
        assert format_tr_date(date(2026, 12, 12)) == "12.12.2026"
        assert format_tr_date(None) == "-"


class TestTurkishDecimalParser:
    @pytest.mark.parametrize(
        ("raw", "decimals", "expected"),
        [
            ("1.250.450,50", 2, Decimal("1250450.50")),
            ("1.250", 2, Decimal("1250.00")),
            ("1.250", 3, Decimal("1.250")),
            ("1.250,50", 2, Decimal("1250.50")),
            ("0.250", 2, Decimal("0.25")),
            ("-15.000,75", 2, Decimal("-15000.75")),
            ("1250,5", 2, Decimal("1250.50")),
            ("1250.50", 2, Decimal("1250.50")),
            ("1,250.50", 2, Decimal("1250.50")),
            ("1.250.000", 2, Decimal("1250000.00")),
            ("38,4521", 4, Decimal("38.4521")),
            ("38.4521", 4, Decimal("38.4521")),
            ("41,12345", 4, Decimal("41.1235")),
            ("12.500,50 TRY", 2, Decimal("12500.50")),
            ("250,00 ₺", 2, Decimal("250.00")),
        ],
    )
    def test_parse_valid_inputs(self, raw: str, decimals: int, expected: Decimal) -> None:
        result = parse_decimal(raw, decimals=decimals)
        assert isinstance(result, Decimal)
        assert result == expected

    def test_parse_default_for_empty(self) -> None:
        assert parse_decimal("", default=Decimal("0.00")) == Decimal("0.00")
        assert parse_decimal(None, default=Decimal("0.00")) == Decimal("0.00")

    def test_parse_empty_without_default_raises(self) -> None:
        with pytest.raises(ValueError, match="boş bırakılamaz"):
            parse_decimal("   ")

    def test_parse_negative_disallowed_raises(self) -> None:
        with pytest.raises(ValueError, match="negatif"):
            parse_decimal("-10,00", allow_negative=False)

    def test_parse_invalid_text_raises(self) -> None:
        with pytest.raises(ValueError, match="Geçersiz sayı formatı"):
            parse_decimal("abc,12")
