"""SQLite storage: alarms (survive restarts) and telemetry (every check, event and label).

One file holds everything, so a backup is one copy of that file.

Alarm status transitions (the only ones allowed):
    active --(price crosses the mark)--> fired
    active --(/loeschen)--> deleted
fired and deleted are final.
"""

import sqlite3
import time
from dataclasses import dataclass

from kursalarm.rules import Alarm, Direction

SCHEMA = """
CREATE TABLE IF NOT EXISTS alarms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    exchange    TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    direction   TEXT NOT NULL CHECK (direction IN ('above', 'below')),
    threshold   REAL NOT NULL,
    last_price  REAL,
    pending_price REAL,  -- crossed at this price, message not delivered yet
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'fired', 'deleted')),
    created_at  REAL NOT NULL,
    closed_at   REAL,
    fired_price REAL
);
-- One row per exchange per check round.
CREATE TABLE IF NOT EXISTS checks (
    ts          REAL NOT NULL,
    exchange    TEXT NOT NULL,
    symbols     INTEGER NOT NULL,
    ok          INTEGER NOT NULL,
    errors      INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL,
    error       TEXT
);
-- Everything else worth counting: start, heartbeat, canary, fired, refused, crash, ...
CREATE TABLE IF NOT EXISTS events (
    ts      REAL NOT NULL,
    kind    TEXT NOT NULL,
    detail  TEXT
);
-- Labels from the chat buttons under a fired alarm.
CREATE TABLE IF NOT EXISTS feedback (
    ts       REAL NOT NULL,
    alarm_id INTEGER NOT NULL UNIQUE,  -- one label per alarm; a double tap is ignored
    label    TEXT NOT NULL CHECK (label IN ('useful', 'noise'))
);
CREATE INDEX IF NOT EXISTS checks_ts ON checks (ts);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
"""


class TransitionError(ValueError):
    """Raised when an alarm is asked to leave a final status."""


@dataclass(frozen=True)
class AlarmRow:
    alarm: Alarm
    status: str
    created_at: float


class Store:
    def __init__(self, path: str) -> None:
        self.db = sqlite3.connect(path, isolation_level=None)  # autocommit: each write is final
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # --- alarms -------------------------------------------------------------------------

    def add_alarm(
        self, exchange: str, symbol: str, direction: Direction, threshold: float, price: float
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO alarms (exchange, symbol, direction, threshold, last_price, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (exchange, symbol, direction, threshold, price, time.time()),
        )
        assert cur.lastrowid is not None
        return cur.lastrowid

    def active_alarms(self) -> list[Alarm]:
        rows = self.db.execute("SELECT * FROM alarms WHERE status = 'active' ORDER BY id")
        return [_alarm(r) for r in rows]

    def active_rows(self) -> list[AlarmRow]:
        rows = self.db.execute("SELECT * FROM alarms WHERE status = 'active' ORDER BY id")
        return [AlarmRow(_alarm(r), r["status"], r["created_at"]) for r in rows]

    def get(self, alarm_id: int) -> AlarmRow | None:
        r = self.db.execute("SELECT * FROM alarms WHERE id = ?", (alarm_id,)).fetchone()
        return None if r is None else AlarmRow(_alarm(r), r["status"], r["created_at"])

    def _close(self, alarm_id: int, status: str, price: float | None) -> None:
        cur = self.db.execute(
            "UPDATE alarms SET status = ?, closed_at = ?, fired_price = ?"
            " WHERE id = ? AND status = 'active'",
            (status, time.time(), price, alarm_id),
        )
        if cur.rowcount != 1:
            raise TransitionError(f"alarm {alarm_id} is not active")

    def mark_fired(self, alarm_id: int, price: float) -> None:
        self._close(alarm_id, "fired", price)

    def delete(self, alarm_id: int) -> None:
        self._close(alarm_id, "deleted", None)

    def set_pending(self, alarm_id: int, price: float) -> None:
        self.db.execute(
            "UPDATE alarms SET pending_price = ? WHERE id = ? AND status = 'active'",
            (price, alarm_id),
        )

    def update_prices(self, updates: list[tuple[int, float]]) -> None:
        self.db.executemany(
            "UPDATE alarms SET last_price = ? WHERE id = ? AND status = 'active'",
            [(price, alarm_id) for alarm_id, price in updates],
        )

    # --- telemetry ----------------------------------------------------------------------

    def record_check(
        self,
        exchange: str,
        symbols: int,
        ok: int,
        errors: int,
        duration_ms: int,
        error: str | None,
    ) -> None:
        self.db.execute(
            "INSERT INTO checks VALUES (?, ?, ?, ?, ?, ?, ?)",
            (time.time(), exchange, symbols, ok, errors, duration_ms, error),
        )

    def event(self, kind: str, detail: str | None = None) -> None:
        self.db.execute("INSERT INTO events VALUES (?, ?, ?)", (time.time(), kind, detail))

    def add_feedback(self, alarm_id: int, label: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO feedback VALUES (?, ?, ?)", (time.time(), alarm_id, label)
        )


def _alarm(r: sqlite3.Row) -> Alarm:
    return Alarm(
        id=r["id"],
        exchange=r["exchange"],
        symbol=r["symbol"],
        direction=r["direction"],
        threshold=r["threshold"],
        last_price=r["last_price"],
        pending_price=r["pending_price"],
    )
