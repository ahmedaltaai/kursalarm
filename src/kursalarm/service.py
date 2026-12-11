"""The bot's behaviour, independent of Telegram: commands, the check round, canary, heartbeat.

Every method returns the text to send; __main__.py only wires these to the chat.
"""

import resource
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from kursalarm.parse import (
    ParseError,
    count,
    direction_label,
    exchange_label,
    format_percent,
    format_price,
    parse_alarm,
    parse_id,
)
from kursalarm.prices import PriceSource
from kursalarm.rules import Alarm, already_beyond, evaluate
from kursalarm.store import Store, TransitionError

# Send text to the owner; alarm_id adds the "useful / noise" buttons under the message.
Send = Callable[[str, int | None], Awaitable[None]]

FAIL_NOTIFY_AFTER = 3  # consecutive failed rounds per exchange before the owner hears about it
CANARY_SYMBOL = "BTC/USDT"
CANARY_MAX_SPREAD = 0.02  # BTC on two big exchanges should never differ by 2 %

HELP = (
    "Ich melde mich, wenn ein Kurs eine Marke kreuzt.\n\n"
    "/alarm BTC/USDT ueber 100000 bybit\n"
    "/alarm ETH/USDT unter 3000 kraken\n"
    "/liste: alle aktiven Alarme\n"
    "/loeschen 2: Alarm Nummer 2 löschen\n"
    "/status: läuft alles?\n\n"
    "Jeder Alarm meldet sich einmal und ist danach erledigt. "
    "Zahlen bitte ohne Tausenderpunkt, Komma als Dezimalzeichen geht: 0,5."
)


@dataclass
class Service:
    store: Store
    source: PriceSource
    exchanges: tuple[str, ...]
    default_exchange: str
    send: Send
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Vienna"))
    # Consecutive failed rounds per exchange ("bybit") or symbol ("bybit BTC/USDT"),
    # and which of them the owner has been told about.
    fail_streak: dict[str, int] = field(default_factory=dict)
    notified: set[str] = field(default_factory=set)
    last_round: float | None = None

    # --- commands ------------------------------------------------------------------------

    async def cmd_alarm(self, args: list[str]) -> str:
        try:
            req = parse_alarm(args, self.exchanges, self.default_exchange)
        except ParseError as e:
            self.store.event("refused_input", str(e)[:200])
            return str(e)
        ex = exchange_label(req.exchange)
        try:
            exists = await self.source.symbol_exists(req.exchange, req.symbol)
            similar = [] if exists else await self.source.similar_symbols(req.exchange, req.symbol)
        except Exception as e:  # markets could not be loaded: exchange unreachable
            self.store.event("set_failed", f"{req.exchange} {type(e).__name__}")
            return f"{ex} antwortet gerade nicht. Bitte gleich nochmal versuchen."
        if not exists:
            self.store.event("unknown_symbol", f"{req.exchange} {req.symbol}")
            hint = f" Ähnlich: {', '.join(similar)}." if similar else ""
            return f"{req.symbol} gibt es auf {ex} nicht.{hint}"
        fetched = await self.source.fetch(req.exchange, [req.symbol])
        price = fetched.prices.get(req.symbol)
        if price is None:
            self.store.event("set_failed", f"{req.exchange} {req.symbol}")
            return f"{ex} antwortet gerade nicht. Bitte gleich nochmal versuchen."
        if already_beyond(req.direction, req.threshold, price):
            word = direction_label(req.direction)
            return (
                f"{req.symbol} steht auf {ex} schon bei {format_price(price)}, "
                f"also {word} {format_price(req.threshold)}. "
                f"Wähle eine Marke, die der Kurs erst noch erreichen muss."
            )
        alarm_id = self.store.add_alarm(
            req.exchange, req.symbol, req.direction, req.threshold, price
        )
        self.store.event("alarm_set", f"{alarm_id} {req.exchange} {req.symbol}")
        distance = abs(req.threshold - price) / price * 100
        return (
            f"Alarm {alarm_id} steht: {req.symbol} auf {ex} "
            f"{direction_label(req.direction)} {format_price(req.threshold)}.\n"
            f"Jetzt: {format_price(price)} ({format_percent(distance)} entfernt)."
        )

    def cmd_list(self) -> str:
        rows = self.store.active_rows()
        if not rows:
            return "Keine aktiven Alarme. Neu: /alarm BTC/USDT ueber 100000 bybit"
        lines = []
        for r in rows:
            a = r.alarm
            now = f" (zuletzt {format_price(a.last_price)})" if a.last_price else ""
            lines.append(
                f"{a.id}: {a.symbol} {direction_label(a.direction)} "
                f"{format_price(a.threshold)} · {exchange_label(a.exchange)}{now}"
            )
        return "Aktive Alarme:\n" + "\n".join(lines) + "\n\nLöschen: /loeschen <Nummer>"

    def cmd_delete(self, args: list[str]) -> str:
        try:
            alarm_id = parse_id(args)
        except ParseError as e:
            return str(e)
        row = self.store.get(alarm_id)
        if row is None or row.status != "active":
            return f"Alarm {alarm_id} ist nicht aktiv. Siehe /liste."
        self.store.delete(alarm_id)
        self.store.event("alarm_deleted", str(alarm_id))
        return f"Alarm {alarm_id} gelöscht."

    def cmd_status(self) -> str:
        day = time.time() - 86400
        rows = self.store.db.execute(
            "SELECT exchange, COUNT(*) n, SUM(errors > 0) bad FROM checks WHERE ts > ?"
            " GROUP BY exchange",
            (day,),
        ).fetchall()
        active = len(self.store.active_alarms())
        last = (
            datetime.fromtimestamp(self.last_round, self.tz).strftime("%H:%M")
            if self.last_round
            else "noch keine"
        )
        lines = [
            f"Läuft. {count(active, 'aktiver Alarm', 'aktive Alarme')}. Letzte Prüfung: {last}."
        ]
        for r in rows:
            lines.append(
                f"{exchange_label(r['exchange'])}: {count(r['n'], 'Prüfung', 'Prüfungen')} in 24 h,"
                f" {r['bad']} mit Fehlern."
            )
        lines.append(f"Speicher: {peak_rss_mb():.0f} MB.")
        return "\n".join(lines)

    def feedback(self, alarm_id: int, label: str) -> str:
        self.store.add_feedback(alarm_id, label)
        return "Danke, notiert." if label == "useful" else "Notiert. Ich zähle das mit."

    def refused_chat(self, chat_id: int) -> None:
        self.store.event("refused_chat", str(chat_id))

    # --- the check round (every minute) ---------------------------------------------------

    async def check_round(self) -> None:
        alarms = self.store.active_alarms()
        self.last_round = time.time()
        by_exchange: dict[str, list[str]] = {}
        for a in alarms:
            by_exchange.setdefault(a.exchange, [])
            if a.symbol not in by_exchange[a.exchange]:
                by_exchange[a.exchange].append(a.symbol)

        prices: dict[tuple[str, str], float] = {}
        for exchange, symbols in by_exchange.items():
            f = await self.source.fetch(exchange, symbols)
            first_error = next(iter(f.errors.values()), None)
            self.store.record_check(
                exchange, len(symbols), len(f.prices), len(f.errors), f.duration_ms, first_error
            )
            for symbol, price in f.prices.items():
                prices[(exchange, symbol)] = price
            # The exchange is "down" only when nothing came back; one bad symbol is not an outage.
            exchange_ok = bool(f.prices)
            await self._track(
                exchange,
                ok=exchange_ok,
                down_text=f"⚠️ {exchange_label(exchange)} antwortet seit {FAIL_NOTIFY_AFTER} "
                f"Prüfungen in Folge nicht. Ich versuche es weiter und melde mich, wenn es "
                f"wieder geht.\nFehler: {first_error}",
                up_text=f"{exchange_label(exchange)} antwortet wieder. Alarme laufen normal.",
            )
            if exchange_ok:  # per-symbol trouble only matters while the exchange itself answers
                for symbol in symbols:
                    err = f.errors.get(symbol)
                    await self._track(
                        f"{exchange} {symbol}",
                        ok=err is None,
                        down_text=f"⚠️ {symbol} auf {exchange_label(exchange)} liefert seit "
                        f"{FAIL_NOTIFY_AFTER} Prüfungen keinen Kurs. Vielleicht nicht mehr "
                        f"gelistet? Alarme dafür: /liste\nFehler: {err}",
                        up_text=f"{symbol} auf {exchange_label(exchange)} liefert wieder Kurse.",
                    )

        outcome = evaluate(alarms, prices)
        self.store.update_prices(outcome.updated)  # only touches alarms still active
        for alarm, price in outcome.fired:
            await self._fire(alarm, price)

    async def _fire(self, alarm: Alarm, price: float) -> None:
        """Send first, then mark fired. If the send fails, the triggering price is kept as
        pending_price and the next rounds resend it, whatever the price does meanwhile.
        (A send that times out after delivery can lead to a repeat: at-least-once by design.)"""
        row = self.store.get(alarm.id)
        if row is None or row.status != "active":
            return  # deleted while this round waited on the exchange
        sent = await self._safe_send(
            f"🔔 {alarm.symbol} auf {exchange_label(alarm.exchange)} ist "
            f"{direction_label(alarm.direction)} {format_price(alarm.threshold)}.\n"
            f"Ausgelöst bei: {format_price(price)}. (Alarm {alarm.id}, erledigt)",
            alarm.id,
        )
        if not sent:
            self.store.set_pending(alarm.id, price)
            return
        try:
            self.store.mark_fired(alarm.id, price)
        except TransitionError:
            return  # deleted during the send; the message already went out
        self.store.event("alarm_fired", f"{alarm.id} {alarm.exchange} {alarm.symbol}")

    async def _safe_send(self, text: str, alarm_id: int | None) -> bool:
        """Send, and on failure record it instead of breaking the round."""
        try:
            await self.send(text, alarm_id)
            return True
        except Exception as e:
            self.store.event("send_failed", f"{alarm_id}: {type(e).__name__}: {str(e)[:200]}")
            return False

    async def _track(self, key: str, ok: bool, down_text: str, up_text: str) -> None:
        """Tell the owner once when `key` keeps failing, and once when it is back.

        A notice that could not be sent is retried on the next round (the key stays
        un-notified), so a Telegram outage can't swallow it.
        """
        if ok:
            self.fail_streak[key] = 0
            if key in self.notified and await self._safe_send(up_text, None):
                self.notified.discard(key)
                self.store.event("recovered", key)
            return
        self.fail_streak[key] = self.fail_streak.get(key, 0) + 1
        if self.fail_streak[key] >= FAIL_NOTIFY_AFTER and key not in self.notified:
            if await self._safe_send(down_text, None):
                self.notified.add(key)
                self.store.event("down", key)

    # --- canary and heartbeat --------------------------------------------------------------

    async def canary(self) -> tuple[bool, str]:
        """Known-good check: BTC/USDT must come back from every exchange, and agree within 2 %."""
        found: dict[str, float] = {}
        problems: list[str] = []
        for exchange in self.exchanges:
            f = await self.source.fetch(exchange, [CANARY_SYMBOL])
            price = f.prices.get(CANARY_SYMBOL)
            if price is None:
                problems.append(f"{exchange_label(exchange)} liefert keinen Kurs")
            else:
                found[exchange] = price
        if len(found) >= 2:
            low, high = min(found.values()), max(found.values())
            if (high - low) / low > CANARY_MAX_SPREAD:
                problems.append("die Kurse der Börsen weichen mehr als 2 % voneinander ab")
        ok = not problems
        detail = "; ".join(problems) or ", ".join(
            f"{e}={format_price(p)}" for e, p in found.items()
        )
        self.store.event("canary_ok" if ok else "canary_failed", detail)
        return ok, detail

    async def heartbeat(self) -> str:
        ok, detail = await self.canary()
        day = time.time() - 86400
        r = self.store.db.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(errors > 0), 0) bad FROM checks WHERE ts > ?", (day,)
        ).fetchone()
        fired = self.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind = 'alarm_fired' AND ts > ?", (day,)
        ).fetchone()[0]
        active = len(self.store.active_alarms())
        self.store.event("heartbeat", f"rss={peak_rss_mb():.0f}MB")
        lines = [] if ok else [f"⚠️ Selbsttest fehlgeschlagen: {detail}"]
        lines += [
            f"Läuft. {count(active, 'aktiver Alarm', 'aktive Alarme')}, {fired} ausgelöst in 24 h.",
            f"{count(r['n'], 'Prüfung', 'Prüfungen')}, {r['bad']} davon mit Fehlern.",
        ]
        return "\n".join(lines)


def peak_rss_mb() -> float:
    # Linux reports ru_maxrss in KB (macOS in bytes; the bot runs on Linux).
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
