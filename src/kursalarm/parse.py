"""Parsing of chat commands and German number/price formatting. Pure functions, no I/O."""

import re
from dataclasses import dataclass

from kursalarm.rules import Direction, Kind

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


ALARM_USAGE = (
    "So geht's:\n"
    "/alarm BTC/USDT ueber 100000\n"
    "/alarm BTC/USDT unter ma200 4h\n"
    "/alarm BTC/USDT rsi 1h unter 30\n"
    "/alarm BTC/USDT minus 5% 1h\n"
    "Dahinter optional: Börse, „wiederholen“ und „# Notiz“."
)
TIMEFRAMES = ("1m", "5m", "15m", "30m", "1h", "4h", "1d")
WINDOWS = {"5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "24h": 1440, "1d": 1440}
REPEAT_WORDS = ("wiederholen", "wdh", "repeat", "immer")
MOVE_WORDS: dict[str, Direction] = {"plus": "above", "minus": "below", "+": "above", "-": "below"}
MA_PERIODS = (2, 500)
RSI_PERIODS = (2, 100)
NOTE_MAX = 200


@dataclass(frozen=True)
class AlarmSpec:
    symbol: str
    exchange: str
    kind: Kind
    direction: Direction
    threshold: float  # price mark, RSI level, or signed % for moves (MA: unused, 0)
    period: int | None = None
    timeframe: str | None = None
    window_min: int | None = None
    repeat: bool = False
    note: str | None = None


def parse_alarm(args: list[str], exchanges: tuple[str, ...], default_exchange: str) -> AlarmSpec:
    """Parse the words after /alarm into an AlarmSpec. See ALARM_USAGE for the forms."""
    text = " ".join(args)
    body, _, note_text = text.partition("#")
    note = note_text.strip()[:NOTE_MAX] or None
    tokens = [t.lower() for t in body.split()]
    if len(tokens) < 3:
        raise ParseError(ALARM_USAGE)
    symbol = normalize_symbol(tokens[0])
    exchange, repeat, cond = default_exchange, False, []
    for t in tokens[1:]:
        if t in exchanges:
            exchange = t
        elif t in REPEAT_WORDS:
            repeat = True
        else:
            cond.append(t)
    if exchange not in exchanges:
        raise ParseError(f"Börse „{exchange}“ kenne ich nicht. Möglich: {', '.join(exchanges)}.")
    cond = _merge_indicator_tokens(cond)
    spec = _condition(cond)
    return AlarmSpec(
        symbol=symbol,
        exchange=exchange,
        kind=spec.kind,
        direction=spec.direction,
        threshold=spec.threshold,
        period=spec.period,
        timeframe=spec.timeframe,
        window_min=spec.window_min,
        repeat=repeat,
        note=note,
    )


@dataclass(frozen=True)
class _Cond:
    kind: Kind
    direction: Direction
    threshold: float
    period: int | None = None
    timeframe: str | None = None
    window_min: int | None = None


def _merge_indicator_tokens(tokens: list[str]) -> list[str]:
    """['ma', '200'] → ['ma200'], ['5', '%'] → ['5%'], so both spellings work."""
    out: list[str] = []
    for t in tokens:
        if out and out[-1] in ("ma", "ema", "sma", "rsi") and t.isdigit():
            out[-1] += t
        elif t == "%" and out:
            out[-1] += "%"
        else:
            out.append(t)
    return out


def _direction(word: str) -> Direction:
    d = DIRECTION_WORDS.get(word)
    if d is None:
        raise ParseError(f"„{word}“ verstehe ich nicht. Bitte „ueber“ oder „unter“.")
    return d


def _timeframe(tokens: list[str], default: str = "1h") -> tuple[str, list[str]]:
    """Take an optional timeframe token out of the list."""
    for i, t in enumerate(tokens):
        if t in TIMEFRAMES:
            return t, tokens[:i] + tokens[i + 1 :]
    return default, tokens


def _period(word: str, prefix: str, default: int, bounds: tuple[int, int]) -> int:
    digits = word[len(prefix) :]
    value = int(digits) if digits else default
    if not bounds[0] <= value <= bounds[1]:
        raise ParseError(
            f"{prefix.upper()}-Länge muss zwischen {bounds[0]} und {bounds[1]} liegen."
        )
    return value


def _condition(tokens: list[str]) -> _Cond:
    if not tokens:
        raise ParseError(ALARM_USAGE)
    first = tokens[0]

    # rsi[14] [1h] ueber|unter 30
    if re.fullmatch(r"rsi\d*", first):
        tf, rest = _timeframe(tokens[1:])
        if len(rest) != 2:
            raise ParseError("So geht's: /alarm BTC/USDT rsi 1h unter 30")
        level = parse_number(rest[1])
        if not 0 < level < 100:
            raise ParseError("Der RSI liegt zwischen 0 und 100.")
        period = _period(first, "rsi", 14, RSI_PERIODS)
        return _Cond("rsi", _direction(rest[0]), level, period=period, timeframe=tf)

    # plus|minus 5% [1h]
    if first in MOVE_WORDS:
        direction = MOVE_WORDS[first]
        rest = tokens[1:]
        if not rest or len(rest) > 2:
            raise ParseError("So geht's: /alarm BTC/USDT minus 5% 1h")
        pct = parse_number(rest[0].rstrip("%"))
        if not 0.1 <= pct <= 90:
            raise ParseError("Die Bewegung muss zwischen 0,1 % und 90 % liegen.")
        window_word = rest[1] if len(rest) == 2 else "1h"
        window = WINDOWS.get(window_word)
        if window is None:
            raise ParseError(f"Zeitraum „{window_word}“ geht nicht. Möglich: 5m 15m 30m 1h 4h 24h.")
        signed = pct if direction == "above" else -pct
        return _Cond("move", direction, signed, window_min=window)

    # ueber|unter ma200|ema50 [4h]   or   ueber|unter 100000
    direction = _direction(first)
    tf, rest = _timeframe(tokens[1:])
    if len(rest) != 1:
        raise ParseError(ALARM_USAGE)
    target = rest[0]
    m = re.fullmatch(r"(ma|sma|ema)(\d+)", target)
    if m:
        kind: Kind = "ema" if m.group(1) == "ema" else "ma"
        period = _period(target, m.group(1), 0, MA_PERIODS)
        return _Cond(kind, direction, 0.0, period=period, timeframe=tf)
    if tf != "1h" or len(tokens) != 2:
        raise ParseError(ALARM_USAGE)  # a timeframe only makes sense with MA/RSI
    return _Cond("price", direction, parse_number(target))


def parse_id(args: list[str], usage: str = "/loeschen 2", rest_allowed: bool = False) -> int:
    """One number. Only commands that take text after it (/notiz) pass rest_allowed=True;
    elsewhere '/loeschen 2 3' is refused instead of silently deleting only 2."""
    if not args or not args[0].strip().isdigit() or (len(args) > 1 and not rest_allowed):
        raise ParseError(f"So geht's: {usage} (eine Nummer aus /liste).")
    return int(args[0])


def parse_duration(args: list[str]) -> int:
    """'30m', '2h', '1d' → seconds. Between 5 minutes and 7 days."""
    if len(args) != 1:
        raise ParseError("So geht's: /pause 2h (oder 30m, 8h, 1d). Weiter mit /weiter.")
    m = re.fullmatch(r"(\d+)\s*(m|min|h|std|d|t)", args[0].strip().lower())
    if not m:
        raise ParseError("So geht's: /pause 2h (oder 30m, 8h, 1d). Weiter mit /weiter.")
    unit = {"m": 60, "min": 60, "h": 3600, "std": 3600, "d": 86400, "t": 86400}[m.group(2)]
    seconds = int(m.group(1)) * unit
    if not 300 <= seconds <= 7 * 86400:
        raise ParseError("Pause geht von 5 Minuten bis 7 Tage.")
    return seconds


def window_label(minutes: int) -> str:
    return f"{minutes // 60}h" if minutes >= 60 else f"{minutes}m"


def describe(
    kind: Kind,
    symbol: str,
    direction: Direction,
    threshold: float,
    period: int | None,
    timeframe: str | None,
    window_min: int | None,
) -> str:
    """One line a person reads: 'BTC/USDT unter MA200 (4h)'."""
    word = direction_label(direction)
    if kind in ("ma", "ema"):
        return f"{symbol} {word} {kind.upper()}{period} ({timeframe})"
    if kind == "rsi":
        return f"{symbol} RSI{period} ({timeframe}) {word} {format_number(threshold)}"
    if kind == "move":
        sign = "plus" if direction == "above" else "minus"
        return (
            f"{symbol} {sign} {format_number(abs(threshold))} % in {window_label(window_min or 60)}"
        )
    return f"{symbol} {word} {format_price(threshold)}"


def format_number(value: float) -> str:
    """Short German number for levels and percentages: 30 → '30', 2.5 → '2,5'."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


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
