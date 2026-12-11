"""Telemetry report: `python -m kursalarm.report [days]` (default 7).

Reads the SQLite file and prints what happened and what to improve next. Run it on the
server with: docker compose exec kursalarm python -m kursalarm.report
"""

import os
import sqlite3
import sys
import time
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ExchangeStats:
    exchange: str
    rounds: int
    bad_rounds: int
    p95_ms: int
    top_error: str | None


@dataclass(frozen=True)
class Stats:
    days: int
    exchanges: list[ExchangeStats]
    events: dict[str, int]
    useful: int
    noise: int
    last_heartbeat_age_h: float | None
    stale_alarms: list[str]  # price alarms active > 30 days and still > 30 % away
    streams: dict[str, tuple[int, int, int]] = field(
        default_factory=dict
    )  # ex → ticks, errors, reconnects
    users: int = 0


def collect(db: sqlite3.Connection, days: int, now: float) -> Stats:
    db.row_factory = sqlite3.Row
    since = now - days * 86400
    exchanges = []
    for r in db.execute(
        "SELECT exchange, COUNT(*) n, SUM(errors > 0) bad FROM checks WHERE ts > ? GROUP BY exchange",
        (since,),
    ):
        durations = [
            row[0]
            for row in db.execute(
                "SELECT duration_ms FROM checks WHERE exchange = ? AND ts > ? ORDER BY duration_ms",
                (r["exchange"], since),
            )
        ]
        p95 = durations[min(len(durations) - 1, int(len(durations) * 0.95))] if durations else 0
        top = db.execute(
            "SELECT error, COUNT(*) c FROM checks WHERE exchange = ? AND ts > ? AND error IS NOT NULL"
            " GROUP BY error ORDER BY c DESC LIMIT 1",
            (r["exchange"], since),
        ).fetchone()
        exchanges.append(
            ExchangeStats(r["exchange"], r["n"], r["bad"] or 0, p95, top["error"] if top else None)
        )
    events = {
        r["kind"]: r["c"]
        for r in db.execute(
            "SELECT kind, COUNT(*) c FROM events WHERE ts > ? GROUP BY kind", (since,)
        )
    }
    fb = {
        r["label"]: r["c"]
        for r in db.execute(
            "SELECT label, COUNT(*) c FROM feedback WHERE ts > ? GROUP BY label", (since,)
        )
    }
    hb = db.execute("SELECT MAX(ts) FROM events WHERE kind = 'heartbeat'").fetchone()[0]
    stale = [
        f"{r['id']} {r['symbol']} {r['exchange']}"
        for r in db.execute(
            "SELECT * FROM alarms WHERE status = 'active' AND kind = 'price' AND created_at < ?"
            " AND last_value IS NOT NULL AND ABS(threshold - last_value) / last_value > 0.3",
            (now - 30 * 86400,),
        )
    ]
    streams = {
        r["exchange"]: (r["t"] or 0, r["e"] or 0, r["rc"] or 0)
        for r in db.execute(
            "SELECT exchange, SUM(ticks) t, SUM(errors) e, SUM(reconnects) rc FROM streams"
            " WHERE ts > ? GROUP BY exchange",
            (since,),
        )
    }
    users = db.execute("SELECT COUNT(*) FROM users WHERE status = 'active'").fetchone()[0]
    return Stats(
        streams=streams,
        users=users,
        days=days,
        exchanges=exchanges,
        events=events,
        useful=fb.get("useful", 0),
        noise=fb.get("noise", 0),
        last_heartbeat_age_h=None if hb is None else (now - hb) / 3600,
        stale_alarms=stale,
    )


def suggestions(s: Stats) -> list[str]:
    """Rules that turn the numbers into 'what to look at next'. Each one is tested."""
    out: list[str] = []
    for e in s.exchanges:
        rate = e.bad_rounds / e.rounds if e.rounds else 0
        if rate > 0.05:
            out.append(
                f"{e.exchange}: {rate:.0%} of rounds had errors. Most common: {e.top_error}. "
                "Check the symbol list or the exchange's status page."
            )
        if e.p95_ms > 5000:
            out.append(
                f"{e.exchange}: slow (p95 {e.p95_ms} ms). Fewer symbols or a longer timeout."
            )
    if s.events.get("canary_failed"):
        out.append(
            f"Self-test failed {s.events['canary_failed']} times: prices missing or exchanges disagree."
        )
    if s.events.get("crash"):
        out.append(
            f"{s.events['crash']} crashes recorded. Read them: SELECT * FROM events WHERE kind='crash'."
        )
    if s.last_heartbeat_age_h is None or s.last_heartbeat_age_h > 26:
        out.append("No daily heartbeat in the last 26 hours: was the bot down?")
    if s.events.get("refused_chat"):
        out.append(
            f"{s.events['refused_chat']} messages from other chats were ignored. "
            "If that grows, someone found the bot: consider a new token."
        )
    if s.events.get("unknown_symbol", 0) + s.events.get("refused_input", 0) >= 3:
        out.append("Several mistyped commands: the help text or examples may be unclear.")
    if s.noise > s.useful and s.noise >= 3:
        out.append(
            f"{s.noise} alarms marked unnecessary vs {s.useful} useful: marks may be too close "
            "to the price. Ask whether a minimum distance (e.g. 2 %) should be enforced."
        )
    for a in s.stale_alarms:
        out.append(f"Alarm {a} has waited 30+ days and is still over 30 % away: delete it?")
    for ex, (ticks, _errors, reconnects) in s.streams.items():
        per_day = reconnects / max(s.days, 1)
        if per_day > 24:
            out.append(
                f"{ex} live stream reconnects {per_day:.0f} times a day: check the network or "
                "the exchange's WebSocket status; the minute round covers the gaps."
            )
        if ticks == 0:
            out.append(
                f"{ex} live stream delivered no prices: alarms ran on the minute round only."
            )
    if s.events.get("refused_invite", 0) >= 5:
        out.append(
            f"{s.events['refused_invite']} invalid invite codes tried: someone may be guessing."
        )
    if s.events.get("held_paused"):
        out.append(
            f"{s.events['held_paused']} alarms were held during pauses: fine, unless people "
            "forget to end them."
        )
    return out or ["Nothing to improve right now."]


def render(s: Stats) -> str:
    lines = [f"Kursalarm, last {s.days} days", ""]
    for e in s.exchanges:
        lines.append(
            f"- {e.exchange}: {e.rounds} rounds, {e.bad_rounds} with errors, p95 {e.p95_ms} ms"
        )
    if not s.exchanges:
        lines.append("- no checks recorded (no active alarms?)")
    for ex, (ticks, errors, reconnects) in sorted(s.streams.items()):
        lines.append(f"- {ex} live: {ticks} prices, {errors} errors, {reconnects} reconnects")
    lines.append(f"- active users: {s.users}")
    lines.append("")
    for kind, count in sorted(s.events.items()):
        lines.append(f"- {kind}: {count}")
    lines.append(f"- feedback: {s.useful} useful, {s.noise} unnecessary")
    lines += ["", "Suggestions:"] + [f"- {x}" for x in suggestions(s)]
    return "\n".join(lines)


def main() -> None:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    db = sqlite3.connect(os.environ.get("DB_PATH", "kursalarm.db"))
    print(render(collect(db, days, time.time())))


if __name__ == "__main__":
    main()
