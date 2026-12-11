"""Parsing of chat commands and German number/price formatting. Pure functions, no I/O."""

import re
from dataclasses import dataclass

from kursalarm.rules import Direction

DIRECTION_WORDS: dict[str, Direction] = {
    "ueber": "above",
    "über": "above",
    "uber": "above",
    "above": "above",
    ">": "above",
    "unter": "below",
    "below": "below",
    "<": "below",
}

# Quote currencies we try when someone types "BTCUSDT" without a slash. Longest first.
QUOTES = ("USDT", "USDC", "EUR", "USD", "BTC", "ETH")


class ParseError(ValueError):
    """A user-facing message explaining what was wrong with the input."""


@dataclass(frozen=True)
class AlarmRequest:
    symbol: str
    direction: Direction
    threshold: float
    exchange: str


def parse_number(text: str) -> float:
    """Read a price the way a German or English speaker would type it.

    "95000", "0,5", "0.5", "95.000,50", "95,000.50" are read as expected.
    "1.500" or "1,500" is ambiguous (1500 or 1.5?) and is refused.
    """
    s = text.strip().replace(" ", "").replace("'", "")
    if not s or not re.fullmatch(r"[0-9.,]+", s):
        raise ParseError(f"„{text}“ ist keine Zahl.")
    if "," in s and "." in s:
        # Whichever comes last is the decimal mark; the other one may only group thousands.
        dec, sep = (",", ".") if s.rfind(",") > s.rfind(".") else (".", ",")
        whole, _, frac = s.rpartition(dec)
        if sep in frac or not _grouped(whole, sep):
            raise ParseError(f"„{text}“ kann ich nicht sicher lesen. Bitte ohne Tausenderpunkt.")
        s = whole.replace(sep, "") + "." + frac
    elif "," in s or "." in s:
        mark = "," if "," in s else "."
        parts = s.split(mark)
        # One mark followed by exactly three digits, after a non-zero lead: 1.500 / 12,000.
        if len(parts) == 2 and len(parts[1]) == 3 and parts[0] not in ("", "0"):
            raise ParseError(
                f"„{text}“ ist nicht eindeutig. Bitte ohne Tausenderpunkt schreiben, "
                f"zum Beispiel {parts[0]}{parts[1]} oder {parts[0]},{parts[1].rstrip('0') or '0'}."
            )
        if len(parts) > 2:
            if not _grouped(s, mark):  # 2.5.1 is a typo, not 251
                raise ParseError(
                    f"„{text}“ kann ich nicht sicher lesen. Bitte ohne Tausenderpunkt."
                )
            s = s.replace(mark, "")  # 1.000.000 → thousands marks only
        else:
            s = s.replace(",", ".")
    try:
        value = float(s)
    except ValueError as e:
        raise ParseError(f"„{text}“ ist keine Zahl.") from e
    if value <= 0:
        raise ParseError("Die Marke muss größer als 0 sein.")
    return value


def _grouped(s: str, sep: str) -> bool:
    """True if `s` is plain digits, or digit groups of three separated by `sep` (1.000.000)."""
    if sep not in s:
        return s.isdigit()
    return re.fullmatch(r"\d{1,3}(" + re.escape(sep) + r"\d{3})+", s) is not None


def normalize_symbol(text: str) -> str:
    """'btc/usdt' → 'BTC/USDT'; 'btcusdt' → 'BTC/USDT' (best guess, checked against the exchange later)."""
    s = text.strip().upper().replace("-", "/")
    if "/" in s:
        return s
    for quote in QUOTES:
        if s.endswith(quote) and len(s) > len(quote):
            return f"{s[: -len(quote)]}/{quote}"
    return s


def parse_alarm(args: list[str], exchanges: tuple[str, ...], default_exchange: str) -> AlarmRequest:
    """Parse '/alarm BTC/USDT ueber 100000 bybit' (exchange optional)."""
    if len(args) not in (3, 4):
        raise ParseError(
            "So geht's: /alarm BTC/USDT ueber 100000 bybit\n"
            "Richtung: ueber oder unter. Börse: " + " oder ".join(exchanges) + " (optional)."
        )
    symbol = normalize_symbol(args[0])
    direction = DIRECTION_WORDS.get(args[1].strip().lower())
    if direction is None:
        raise ParseError(f"„{args[1]}“ verstehe ich nicht. Bitte „ueber“ oder „unter“.")
    threshold = parse_number(args[2])
    exchange = args[3].strip().lower() if len(args) == 4 else default_exchange
    if exchange not in exchanges:
        raise ParseError(f"Börse „{exchange}“ kenne ich nicht. Möglich: {', '.join(exchanges)}.")
    return AlarmRequest(symbol=symbol, direction=direction, threshold=threshold, exchange=exchange)


def parse_id(args: list[str]) -> int:
    if len(args) != 1 or not args[0].strip().isdigit():
        raise ParseError("So geht's: /loeschen 2 (die Nummer steht in /liste).")
    return int(args[0])


def format_price(value: float) -> str:
    """German formatting: 100000 → '100.000', 0.12345 → '0,12345', 95123.5 → '95.123,5'."""
    if value >= 1000:
        decimals = 2
    elif value >= 1:
        decimals = 4
    else:
        decimals = 8
    text = f"{value:,.{decimals}f}"  # 95,123.50
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", "\0").replace(".", ",").replace("\0", ".")


def format_percent(value: float) -> str:
    """12.34 → '12,3 %', 21227.4 → '21.227 %'."""
    if value >= 100:
        return f"{value:,.0f} %".replace(",", ".")
    return f"{value:.1f} %".replace(".", ",")


def count(n: int, singular: str, plural: str) -> str:
    """count(1, 'Prüfung', 'Prüfungen') → '1 Prüfung'."""
    return f"{n} {singular if n == 1 else plural}"


def rank_similar(symbols: list[str], limit: int = 6) -> list[str]:
    """Most common quote currencies first (USDT, USDC, USD, EUR, ...), then alphabetical."""

    def key(s: str) -> tuple[int, str]:
        quote = s.split("/")[1].split(":")[0] if "/" in s else ""
        return (QUOTE_RANK.index(quote) if quote in QUOTE_RANK else len(QUOTE_RANK), s)

    return sorted(symbols, key=key)[:limit]


QUOTE_RANK = ("USDT", "USDC", "USD", "EUR", "BTC", "ETH")


def exchange_label(exchange: str) -> str:
    return exchange.capitalize()


def direction_label(direction: Direction) -> str:
    return "über" if direction == "above" else "unter"
