import pytest

from kursalarm.parse import (
    ParseError,
    count,
    format_percent,
    format_price,
    normalize_symbol,
    parse_alarm,
    parse_id,
    parse_number,
    rank_similar,
)

EX = ("bybit", "kraken")


def test_format_percent_uses_german_marks() -> None:
    # Regression: the live run printed "21227.4 %".
    assert format_percent(12.34) == "12,3 %"
    assert format_percent(21227.4) == "21.227 %"


def test_count_singular_and_plural() -> None:
    # Regression: the live run printed "1 Prüfungen".
    assert count(1, "Prüfung", "Prüfungen") == "1 Prüfung"
    assert count(2, "Prüfung", "Prüfungen") == "2 Prüfungen"


def test_rank_similar_puts_common_quotes_first() -> None:
    # Regression: Kraken's alphabetical list hid BTC/USD behind BTC/AUD, BTC/CAD, ...
    found = ["BTC/AUD", "BTC/CAD", "BTC/CHF", "BTC/DAI", "BTC/EUR", "BTC/USD", "BTC/USDT"]
    assert rank_similar(found, 3) == ["BTC/USDT", "BTC/USD", "BTC/EUR"]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("100000", 100000.0),
        ("0,5", 0.5),
        ("0.5", 0.5),
        ("0.123", 0.123),
        ("95.000,50", 95000.5),
        ("95,000.50", 95000.5),
        ("1.000.000", 1000000.0),
        ("3000.25", 3000.25),
        ("0,00001234", 0.00001234),
    ],
)
def test_parse_number(text: str, value: float) -> None:
    assert parse_number(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["1.500", "12,000", "abc", "0", "-5", "", "1e5"])
def test_parse_number_refuses(text: str) -> None:
    with pytest.raises(ParseError):
        parse_number(text)


def test_ambiguous_number_message_offers_both_readings() -> None:
    with pytest.raises(ParseError, match="1500 oder 1,5"):
        parse_number("1.500")


@pytest.mark.parametrize(
    ("text", "symbol"),
    [
        ("btc/usdt", "BTC/USDT"),
        ("btcusdt", "BTC/USDT"),
        ("ethusd", "ETH/USD"),
        ("BTC-EUR", "BTC/EUR"),
    ],
)
def test_normalize_symbol(text: str, symbol: str) -> None:
    assert normalize_symbol(text) == symbol


def test_parse_alarm_full() -> None:
    req = parse_alarm(["BTC/USDT", "ueber", "100000", "Kraken"], EX, "bybit")
    assert (req.symbol, req.direction, req.threshold, req.exchange) == (
        "BTC/USDT",
        "above",
        100000.0,
        "kraken",
    )


def test_parse_alarm_default_exchange_and_umlaut() -> None:
    req = parse_alarm(["btcusdt", "über", "100000"], EX, "bybit")
    assert req.exchange == "bybit" and req.direction == "above"


def test_parse_alarm_below() -> None:
    assert parse_alarm(["BTC/USDT", "unter", "95000"], EX, "bybit").direction == "below"


@pytest.mark.parametrize(
    "args",
    [[], ["BTC/USDT"], ["BTC/USDT", "seitwärts", "1"], ["BTC/USDT", "ueber", "1", "binance"]],
)
def test_parse_alarm_refuses(args: list[str]) -> None:
    with pytest.raises(ParseError):
        parse_alarm(args, EX, "bybit")


def test_parse_id() -> None:
    assert parse_id(["2"]) == 2
    with pytest.raises(ParseError):
        parse_id(["zwei"])


@pytest.mark.parametrize(
    ("value", "text"),
    [(100000, "100.000"), (95123.5, "95.123,5"), (3.14159, "3,1416"), (0.00001234, "0,00001234")],
)
def test_format_price(value: float, text: str) -> None:
    assert format_price(value) == text
