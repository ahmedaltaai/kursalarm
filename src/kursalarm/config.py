"""Settings from the environment (.env on the server). Secrets never live in the code.

Every setting is checked at start: a bad value stops the bot with a readable message
instead of breaking later in a background loop.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class Config:
    token: str
    chat_id: int
    exchanges: tuple[str, ...]
    default_exchange: str
    db_path: str
    check_seconds: int
    heartbeat_hour: int
    tz: ZoneInfo
    repeat_cooldown_s: int = 900
    max_alarms_per_user: int = 50


def load(env: Mapping[str, str] = os.environ, known: frozenset[str] | None = None) -> Config:
    """Read and check the settings. `known` = exchange ids ccxt supports (tests pass their own)."""
    if known is None:
        import ccxt  # deferred: importing ccxt is slow, tests don't need it

        known = frozenset(ccxt.exchanges)

    def fail(msg: str) -> SystemExit:
        return SystemExit(f"Config error: {msg} See .env.example.")

    missing = [k for k in ("TELEGRAM_TOKEN", "CHAT_ID") if not env.get(k, "").strip()]
    if missing:
        raise fail(f"missing {', '.join(missing)}.")
    exchanges = tuple(
        e.strip().lower() for e in env.get("EXCHANGES", "bybit,kraken").split(",") if e.strip()
    )
    if not exchanges:
        raise fail("EXCHANGES is empty.")
    unknown = [e for e in exchanges if e not in known]
    if unknown:
        raise fail(f"EXCHANGES has unknown ccxt ids: {', '.join(unknown)}.")
    default = env.get("DEFAULT_EXCHANGE", exchanges[0]).strip().lower()
    if default not in exchanges:
        raise fail(f"DEFAULT_EXCHANGE={default} is not in EXCHANGES.")
    try:
        chat_id = int(env["CHAT_ID"].strip())
        check_seconds = int(env.get("CHECK_SECONDS", "60"))
        hour = int(env.get("HEARTBEAT_HOUR", "8"))
        cooldown_min = int(env.get("REPEAT_COOLDOWN_MIN", "15"))
        max_alarms = int(env.get("MAX_ALARMS_PER_USER", "50"))
    except ValueError as e:
        raise fail(f"a number setting is not a whole number ({e}).") from e
    if check_seconds < 10:
        raise fail("CHECK_SECONDS must be at least 10.")
    if cooldown_min < 1:
        raise fail("REPEAT_COOLDOWN_MIN must be at least 1.")
    if not 1 <= max_alarms <= 500:
        raise fail("MAX_ALARMS_PER_USER must be between 1 and 500.")
    if not 0 <= hour <= 23:
        raise fail("HEARTBEAT_HOUR must be between 0 and 23.")
    try:
        tz = ZoneInfo(env.get("TIMEZONE", "Europe/Vienna").strip())
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise fail(f"TIMEZONE is not a known time zone ({e}).") from e
    return Config(
        token=env["TELEGRAM_TOKEN"].strip(),
        chat_id=chat_id,
        exchanges=exchanges,
        default_exchange=default,
        db_path=env.get("DB_PATH", "kursalarm.db"),
        check_seconds=check_seconds,
        heartbeat_hour=hour,
        tz=tz,
        repeat_cooldown_s=cooldown_min * 60,
        max_alarms_per_user=max_alarms,
    )
