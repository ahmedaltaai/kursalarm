"""SQLite storage: users, invites, alarms, and telemetry. One file holds everything.

Alarm status transitions (the only ones allowed):
    active --(one-shot alarm fired and delivered)--> fired
    active --(/loeschen, or its user removed)-->     deleted
fired and deleted are final. Inside 'active', `armed` toggles for repeat alarms (see rules.py).

User status: active --(/entfernen)--> removed (final; their alarms are deleted).
Invite: unused --(joined)--> used, or expires after INVITE_TTL.
"""

import secrets
import sqlite3
import time
from dataclasses import dataclass

from kursalarm.parse import AlarmSpec
from kursalarm.rules import Alarm

INVITE_TTL = 7 * 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    chat_id       INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'removed')),
    created_at    REAL NOT NULL,
    paused_until  REAL
);
CREATE TABLE IF NOT EXISTS invites (
    code        TEXT PRIMARY KEY,
    created_by  INTEGER NOT NULL,
    created_at  REAL NOT NULL,
    used_by     INTEGER,
    used_at     REAL
);
CREATE TABLE IF NOT EXISTS alarms (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id       INTEGER NOT NULL,
    exchange      TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('price', 'ma', 'ema', 'rsi', 'move')),
    direction     TEXT NOT NULL CHECK (direction IN ('above', 'below')),
    threshold     REAL NOT NULL,
    period        INTEGER,
    timeframe     TEXT,
    window_min    INTEGER,
    repeat        INTEGER NOT NULL DEFAULT 0,
    armed         INTEGER NOT NULL DEFAULT 1,
    note          TEXT,
    last_value    REAL,
    pending_value REAL,   -- fired, message not delivered yet (Telegram down or user paused)
    pending_at    REAL,
    fire_count    INTEGER NOT NULL DEFAULT 0,
    last_fired_at REAL,
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'fired', 'deleted')),
    created_at    REAL NOT NULL,
    closed_at     REAL
);
-- One row per exchange per REST check round.
CREATE TABLE IF NOT EXISTS checks (
    ts          REAL NOT NULL,
    exchange    TEXT NOT NULL,
    symbols     INTEGER NOT NULL,
    ok          INTEGER NOT NULL,
    errors      INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    error       TEXT
);
-- One row per exchange per minute for the WebSocket streams.
CREATE TABLE IF NOT EXISTS streams (
    ts          REAL NOT NULL,
    exchange    TEXT NOT NULL,
    symbols     INTEGER NOT NULL,
    ticks       INTEGER NOT NULL,
    errors      INTEGER NOT NULL,
    reconnects  INTEGER NOT NULL,
    error       TEXT
);
CREATE TABLE IF NOT EXISTS events (
    ts      REAL NOT NULL,
    kind    TEXT NOT NULL,
    detail  TEXT
);
-- Labels from the buttons under a fired alarm; one per alarm firing.
CREATE TABLE IF NOT EXISTS feedback (
    ts       REAL NOT NULL,
    alarm_id INTEGER NOT NULL,
    fire_no  INTEGER NOT NULL DEFAULT 1,
    label    TEXT NOT NULL CHECK (label IN ('useful', 'noise')),
    UNIQUE (alarm_id, fire_no)
);
CREATE INDEX IF NOT EXISTS alarms_live ON alarms (status, exchange, symbol);
CREATE INDEX IF NOT EXISTS checks_ts ON checks (ts);
CREATE INDEX IF NOT EXISTS streams_ts ON streams (ts);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
"""


class TransitionError(ValueError):
    """Raised when an alarm or user is asked to leave a final status."""


@dataclass(frozen=True)
class User:
    chat_id: int
    name: str
    role: str
    status: str
    paused_until: float | None


class Store:
    def __init__(self, path: str) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)  # autocommit: each write is final
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(alarms)")}
        if cols and "chat_id" not in cols:
            # v1 layout (single user). v1 never ran in production, so no migration exists.
            raise SystemExit(
                f"Database {path} is from an older version of Kursalarm. "
                "Move it away (or delete it) and start again."
            )
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # --- users and invites -----------------------------------------------------------------

    def ensure_admin(self, chat_id: int) -> None:
        self.db.execute(
            "INSERT INTO users (chat_id, name, role, created_at) VALUES (?, 'Admin', 'admin', ?)"
            " ON CONFLICT (chat_id) DO UPDATE SET role = 'admin', status = 'active'",
            (chat_id, time.time()),
        )

    def user(self, chat_id: int) -> User | None:
        r = self.db.execute("SELECT * FROM users WHERE chat_id = ?", (chat_id,)).fetchone()
        if r is None:
            return None
        return User(r["chat_id"], r["name"], r["role"], r["status"], r["paused_until"])

    def active_users(self) -> list[User]:
        rows = self.db.execute(
            "SELECT * FROM users WHERE status = 'active' ORDER BY created_at, chat_id"
        )
        return [
            User(r["chat_id"], r["name"], r["role"], r["status"], r["paused_until"]) for r in rows
        ]

    def admins(self) -> list[int]:
        rows = self.db.execute(
            "SELECT chat_id FROM users WHERE role = 'admin' AND status = 'active'"
        )
        return [r[0] for r in rows]

    def create_invite(self, created_by: int) -> str:
        code = secrets.token_urlsafe(9)  # 12 chars, fits Telegram's /start parameter
        self.db.execute(
            "INSERT INTO invites (code, created_by, created_at) VALUES (?, ?, ?)",
            (code, created_by, time.time()),
        )
        return code

    def redeem_invite(self, code: str, chat_id: int, name: str, now: float) -> bool:
        """Use a code once. Adds the user. False if unknown, used, or expired."""
        cur = self.db.execute(
            "UPDATE invites SET used_by = ?, used_at = ?"
            " WHERE code = ? AND used_by IS NULL AND created_at > ?",
            (chat_id, now, code, now - INVITE_TTL),
        )
        if cur.rowcount != 1:
            return False
        self.db.execute(
            "INSERT INTO users (chat_id, name, role, created_at) VALUES (?, ?, 'member', ?)"
            " ON CONFLICT (chat_id) DO UPDATE SET status = 'active', name = excluded.name",
            (chat_id, name[:64], now),
        )
        return True

    def remove_user(self, chat_id: int) -> int:
        """Remove a member and delete their alarms. Returns how many alarms were deleted."""
        cur = self.db.execute(
            "UPDATE users SET status = 'removed' WHERE chat_id = ? AND status = 'active'"
            " AND role = 'member'",
            (chat_id,),
        )
        if cur.rowcount != 1:
            raise TransitionError(f"user {chat_id} is not an active member")
        deleted = self.db.execute(
            "UPDATE alarms SET status = 'deleted', closed_at = ? WHERE chat_id = ?"
            " AND status = 'active'",
            (time.time(), chat_id),
        )
        return deleted.rowcount

    def set_pause(self, chat_id: int, until: float | None) -> None:
        self.db.execute("UPDATE users SET paused_until = ? WHERE chat_id = ?", (until, chat_id))

    # --- alarms ----------------------------------------------------------------------------

    def add_alarm(self, chat_id: int, spec: AlarmSpec, value: float) -> int:
        cur = self.db.execute(
            "INSERT INTO alarms (chat_id, exchange, symbol, kind, direction, threshold, period,"
            " timeframe, window_min, repeat, note, last_value, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                chat_id,
                spec.exchange,
                spec.symbol,
                spec.kind,
                spec.direction,
                spec.threshold,
                spec.period,
                spec.timeframe,
                spec.window_min,
                int(spec.repeat),
                spec.note,
                value,
                time.time(),
            ),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def active_alarms(self, chat_id: int | None = None) -> list[Alarm]:
        if chat_id is None:
            rows = self.db.execute("SELECT * FROM alarms WHERE status = 'active' ORDER BY id")
        else:
            rows = self.db.execute(
                "SELECT * FROM alarms WHERE status = 'active' AND chat_id = ? ORDER BY id",
                (chat_id,),
            )
        return [_alarm(r) for r in rows]

    def alarms_for(self, exchange: str, symbol: str) -> list[Alarm]:
        rows = self.db.execute(
            "SELECT * FROM alarms WHERE status = 'active' AND exchange = ? AND symbol = ?",
            (exchange, symbol),
        )
        return [_alarm(r) for r in rows]

    def get(self, alarm_id: int) -> tuple[Alarm, str] | None:
        r = self.db.execute("SELECT * FROM alarms WHERE id = ?", (alarm_id,)).fetchone()
        return None if r is None else (_alarm(r), r["status"])

    def watched_pairs(self) -> set[tuple[str, str]]:
        """Pairs that need a live stream (everything except RSI, which runs per minute)."""
        rows = self.db.execute(
            "SELECT DISTINCT exchange, symbol FROM alarms WHERE status = 'active' AND kind != 'rsi'"
        )
        return {(r[0], r[1]) for r in rows}

    def mark_delivered(self, alarm: Alarm, now: float) -> None:
        """After the message went out: one-shot → fired; repeat → cooling."""
        if alarm.repeat:
            cur = self.db.execute(
                "UPDATE alarms SET armed = 0, pending_value = NULL, pending_at = NULL,"
                " fire_count = fire_count + 1, last_fired_at = ? WHERE id = ? AND status = 'active'",
                (now, alarm.id),
            )
        else:
            cur = self.db.execute(
                "UPDATE alarms SET status = 'fired', closed_at = ?, pending_value = NULL,"
                " pending_at = NULL, fire_count = fire_count + 1, last_fired_at = ?"
                " WHERE id = ? AND status = 'active'",
                (now, now, alarm.id),
            )
        if cur.rowcount != 1:
            raise TransitionError(f"alarm {alarm.id} is not active")

    def set_pending(self, alarm_id: int, value: float, at: float) -> None:
        """Keep the first trigger value and time; later retries don't overwrite them."""
        self.db.execute(
            "UPDATE alarms SET pending_value = COALESCE(pending_value, ?),"
            " pending_at = COALESCE(pending_at, ?) WHERE id = ? AND status = 'active'",
            (value, at, alarm_id),
        )

    def rearm(self, alarm_id: int) -> None:
        self.db.execute(
            "UPDATE alarms SET armed = 1 WHERE id = ? AND status = 'active' AND repeat = 1",
            (alarm_id,),
        )

    def set_note(self, alarm_id: int, note: str | None) -> None:
        self.db.execute("UPDATE alarms SET note = ? WHERE id = ?", (note, alarm_id))

    def delete(self, alarm_id: int) -> None:
        cur = self.db.execute(
            "UPDATE alarms SET status = 'deleted', closed_at = ? WHERE id = ? AND status = 'active'",
            (time.time(), alarm_id),
        )
        if cur.rowcount != 1:
            raise TransitionError(f"alarm {alarm_id} is not active")

    def update_values(self, updates: list[tuple[int, float]]) -> None:
        self.db.executemany(
            "UPDATE alarms SET last_value = ? WHERE id = ? AND status = 'active'",
            [(value, alarm_id) for alarm_id, value in updates],
        )

    # --- telemetry -------------------------------------------------------------------------

    def record_check(
        self, exchange: str, symbols: int, ok: int, errors: int, duration_ms: int, error: str | None
    ) -> None:
        self.db.execute(
            "INSERT INTO checks VALUES (?, ?, ?, ?, ?, ?, ?)",
            (time.time(), exchange, symbols, ok, errors, duration_ms, error),
        )

    def record_stream(
        self,
        exchange: str,
        symbols: int,
        ticks: int,
        errors: int,
        reconnects: int,
        error: str | None,
    ) -> None:
        self.db.execute(
            "INSERT INTO streams VALUES (?, ?, ?, ?, ?, ?, ?)",
            (time.time(), exchange, symbols, ticks, errors, reconnects, error),
        )

    def event(self, kind: str, detail: str | None = None) -> None:
        self.db.execute("INSERT INTO events VALUES (?, ?, ?)", (time.time(), kind, detail))

    def add_feedback(self, alarm_id: int, fire_no: int, label: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO feedback VALUES (?, ?, ?, ?)",
            (time.time(), alarm_id, fire_no, label),
        )


def _alarm(r: sqlite3.Row) -> Alarm:
    return Alarm(
        id=r["id"],
        exchange=r["exchange"],
        symbol=r["symbol"],
        direction=r["direction"],
        threshold=r["threshold"],
        last_value=r["last_value"],
        kind=r["kind"],
        chat_id=r["chat_id"],
        period=r["period"],
        timeframe=r["timeframe"],
        window_min=r["window_min"],
        repeat=bool(r["repeat"]),
        armed=bool(r["armed"]),
        note=r["note"],
        pending_value=r["pending_value"],
        pending_at=r["pending_at"],
        fire_count=r["fire_count"],
        last_fired_at=r["last_fired_at"],
    )
