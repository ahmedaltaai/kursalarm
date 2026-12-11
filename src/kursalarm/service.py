"""The bot's behaviour, independent of Telegram: users, commands, live ticks, the minute round,
self-test and heartbeat. Every command returns the reply text; __main__.py wires the chat.

Two paths evaluate alarms:
- on_tick (WebSocket, instant): price, MA/EMA and move alarms that are armed.
- check_round (every minute, REST): every alarm, including RSI, re-arming of repeat alarms,
  delivery of held messages, outage detection, and the safety net when a stream is stale.
"""

import resource
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from kursalarm.indicators import ema, rsi, sma
from kursalarm.parse import (
    AlarmSpec,
    ParseError,
    count,
    describe,
    direction_label,
    exchange_label,
    format_number,
    format_percent,
    format_price,
    parse_alarm,
    parse_duration,
    parse_id,
    window_label,
)
from kursalarm.prices import PriceSource
from kursalarm.rules import Alarm, beyond, move_percent, step
from kursalarm.store import Store, TransitionError, User

# send(chat_id, text, buttons): buttons = (alarm_id, fire_no) adds "useful / noise" buttons.
Send = Callable[[int, str, tuple[int, int] | None], Awaitable[None]]

FAIL_NOTIFY_AFTER = 3  # consecutive failed rounds before anyone hears about it
CANARY_SYMBOL = "BTC/USDT"
CANARY_MAX_SPREAD = 0.02  # BTC on two big exchanges should never differ by 2 %
MAX_CANDLES = 720  # Kraken returns at most 720 candles

HELP = (
    "Ich melde mich, wenn ein Kurs eine Bedingung erfüllt.\n\n"
    "Kurs: /alarm BTC/USDT ueber 100000\n"
    "Gleitender Schnitt: /alarm BTC/USDT unter ma200 4h (auch ema50)\n"
    "RSI: /alarm BTC/USDT rsi 1h unter 30\n"
    "Bewegung: /alarm ETH/USDT minus 5% 1h (5m 15m 30m 1h 4h 24h)\n\n"
    "Dahinter optional: Börse (bybit, kraken), „wiederholen“ und „# Notiz“:\n"
    "/alarm BTC/USDT unter 90000 kraken wiederholen # Nachkaufen?\n\n"
    "/liste · /loeschen 2 · /notiz 2 Text\n"
    "/pause 2h · /weiter · /status\n\n"
    "Ohne „wiederholen“ meldet sich ein Alarm einmal. Zahlen ohne Tausenderpunkt, 0,5 geht."
)
ADMIN_HELP = "\n\nAdmin: /einladen · /nutzer · /entfernen 2"


@dataclass
class Service:
    store: Store
    source: PriceSource
    exchanges: tuple[str, ...]
    default_exchange: str
    send: Send
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Vienna"))
    cooldown_s: float = 900
    max_alarms: int = 50
    max_pairs: int = 100
    bot_username: str = ""
    # Consecutive failed rounds per key ("bybit" or "bybit BTC/USDT") and who was told.
    fail_streak: dict[str, int] = field(default_factory=dict)
    notified: set[str] = field(default_factory=set)
    last_round: float | None = None
    latest: dict[tuple[str, str], tuple[float, float]] = field(default_factory=dict)
    closes: dict[tuple[str, str, str], list[float]] = field(default_factory=dict)
    refs: dict[tuple[str, str, int], float] = field(default_factory=dict)
    inflight: set[int] = field(default_factory=set)

    # --- users -----------------------------------------------------------------------------

    def member(self, chat_id: int) -> User | None:
        u = self.store.user(chat_id)
        return u if u is not None and u.status == "active" else None

    def help_text(self, chat_id: int) -> str:
        u = self.member(chat_id)
        return HELP + (ADMIN_HELP if u is not None and u.role == "admin" else "")

    async def join(self, chat_id: int, name: str, code: str) -> str | None:
        """/start CODE from someone new. Returns the reply, or None to stay silent."""
        if self.member(chat_id) is not None:
            return self.help_text(chat_id)
        if not code:
            self.store.event("refused_chat", str(chat_id))
            return None
        if not self.store.redeem_invite(code, chat_id, name, time.time()):
            self.store.event("refused_invite", str(chat_id))
            return "Dieser Code ist ungültig, abgelaufen oder schon benutzt. Bitte um einen neuen."
        self.store.event("joined", f"{chat_id} {name}")
        for admin in self.store.admins():
            await self._safe_send(admin, f"{name} ist über deine Einladung dazugekommen.", None)
        return f"Willkommen, {name}!\n\n{HELP}"

    def refused_chat(self, chat_id: int) -> None:
        self.store.event("refused_chat", str(chat_id))

    def _is_admin(self, chat_id: int) -> bool:
        u = self.member(chat_id)
        return u is not None and u.role == "admin"

    def cmd_invite(self, chat_id: int) -> str:
        if not self._is_admin(chat_id):
            return "Einladen kann nur der Admin."
        code = self.store.create_invite(chat_id)
        self.store.event("invite_created", str(chat_id))
        link = (
            f"https://t.me/{self.bot_username}?start={code}"
            if self.bot_username
            else f"/start {code}"
        )
        return (
            "Einladung, einmal gültig für 7 Tage:\n"
            f"{link}\n\n"
            "Die Person öffnet den Link in Telegram und drückt Start."
        )

    def cmd_users(self, chat_id: int) -> str:
        if not self._is_admin(chat_id):
            return "Die Nutzerliste sieht nur der Admin."
        lines = []
        for i, u in enumerate(self.store.active_users(), start=1):
            n = len(self.store.active_alarms(u.chat_id))
            role = " (Admin)" if u.role == "admin" else ""
            lines.append(f"{i}: {u.name}{role} · {count(n, 'Alarm', 'Alarme')}")
        return "Nutzer:\n" + "\n".join(lines) + "\n\nEntfernen: /entfernen <Nummer>"

    async def cmd_remove(self, chat_id: int, args: list[str]) -> str:
        if not self._is_admin(chat_id):
            return "Entfernen kann nur der Admin."
        try:
            index = parse_id(args, "/entfernen 2")
        except ParseError as e:
            return str(e).replace("/liste", "/nutzer")
        users = self.store.active_users()
        if not 1 <= index <= len(users):
            return f"Nummer {index} gibt es nicht. Siehe /nutzer."
        target = users[index - 1]
        if target.role == "admin":
            return "Den Admin kann ich nicht entfernen."
        deleted = self.store.remove_user(target.chat_id)
        self.store.event("user_removed", f"{target.chat_id} {target.name}")
        await self._safe_send(target.chat_id, "Du wurdest aus dem Kursalarm entfernt.", None)
        return f"{target.name} entfernt, {count(deleted, 'Alarm', 'Alarme')} gelöscht."

    # --- alarm commands --------------------------------------------------------------------

    async def cmd_alarm(self, chat_id: int, args: list[str]) -> str:
        if len(self.store.active_alarms(chat_id)) >= self.max_alarms:
            return f"Du hast schon {self.max_alarms} aktive Alarme. Lösche erst einen: /liste"
        try:
            spec = parse_alarm(args, self.exchanges, self.default_exchange)
        except ParseError as e:
            self.store.event("refused_input", str(e)[:200])
            return str(e)
        ex = exchange_label(spec.exchange)
        try:
            exists = await self.source.symbol_exists(spec.exchange, spec.symbol)
            similar = (
                [] if exists else await self.source.similar_symbols(spec.exchange, spec.symbol)
            )
        except Exception as e:  # markets could not be loaded: exchange unreachable
            self.store.event("set_failed", f"{spec.exchange} {type(e).__name__}")
            return f"{ex} antwortet gerade nicht. Bitte gleich nochmal versuchen."
        if not exists:
            self.store.event("unknown_symbol", f"{spec.exchange} {spec.symbol}")
            hint = f" Ähnlich: {', '.join(similar)}." if similar else ""
            return f"{spec.symbol} gibt es auf {ex} nicht.{hint}"
        pair = (spec.exchange, spec.symbol)
        if spec.kind != "rsi" and pair not in self.store.watched_pairs():
            if len(self.store.watched_pairs()) >= self.max_pairs:
                return "Der Bot beobachtet schon zu viele Paare. Bitte nutze ein bestehendes."

        fetched = await self.source.fetch(spec.exchange, [spec.symbol])
        price = fetched.prices.get(spec.symbol)
        if price is None:
            self.store.event("set_failed", f"{spec.exchange} {spec.symbol}")
            return f"{ex} antwortet gerade nicht. Bitte gleich nochmal versuchen."
        self.latest[pair] = (price, time.time())
        probe = _alarm_from(spec, chat_id)
        if await self._load_data([probe]):
            self.store.event("set_failed", f"candles {spec.exchange} {spec.symbol}")
            return f"Kerzen von {ex} kamen nicht an. Bitte gleich nochmal versuchen."
        vt = self.value_of(probe, price)
        if vt is None:
            return f"Für {spec.symbol} auf {ex} gibt es zu wenig Kursdaten für diese Berechnung."
        value, threshold = vt
        now_text = self._current_text(probe, value, threshold, price)
        if beyond(spec.direction, value, threshold):
            return (
                f"Das ist schon erfüllt: {now_text}.\n"
                "Wähle eine Bedingung, die erst noch eintreten muss."
            )
        alarm_id = self.store.add_alarm(chat_id, spec, value)
        self.store.event("alarm_set", f"{alarm_id} {spec.kind} {spec.exchange} {spec.symbol}")
        lines = [
            f"Alarm {alarm_id} steht: {_describe(probe)} · {ex}"
            + (" · wiederholt sich" if spec.repeat else ""),
            f"Jetzt: {now_text}.",
        ]
        if spec.kind == "price":
            distance = abs(spec.threshold - price) / price * 100
            lines[-1] = f"Jetzt: {format_price(price)} ({format_percent(distance)} entfernt)."
        if spec.note:
            lines.append(f"📝 {spec.note}")
        return "\n".join(lines)

    def cmd_list(self, chat_id: int) -> str:
        alarms = self.store.active_alarms(chat_id)
        pause = self._pause_line(chat_id)
        if not alarms:
            return "Keine aktiven Alarme. Beispiele: /hilfe" + (f"\n{pause}" if pause else "")
        lines = []
        for a in alarms:
            flags = ""
            if a.repeat:
                flags += " · 🔁" + ("" if a.armed else " (wartet)")
            if a.pending_value is not None:
                flags += " · ⏳ ausgelöst, kommt nach der Pause"
            lines.append(f"{a.id}: {_describe(a)} · {exchange_label(a.exchange)}{flags}")
            if a.note:
                lines.append(f"    📝 {a.note}")
        text = "Deine Alarme:\n" + "\n".join(lines) + "\n\nLöschen: /loeschen <Nummer>"
        return text + (f"\n{pause}" if pause else "")

    def _own(self, chat_id: int, alarm_id: int) -> Alarm | None:
        got = self.store.get(alarm_id)
        if got is None:
            return None
        alarm, status = got
        return alarm if status == "active" and alarm.chat_id == chat_id else None

    def cmd_delete(self, chat_id: int, args: list[str]) -> str:
        try:
            alarm_id = parse_id(args)
        except ParseError as e:
            return str(e)
        if self._own(chat_id, alarm_id) is None:
            return f"Alarm {alarm_id} ist nicht aktiv. Siehe /liste."
        self.store.delete(alarm_id)
        self.store.event("alarm_deleted", str(alarm_id))
        return f"Alarm {alarm_id} gelöscht."

    def cmd_note(self, chat_id: int, args: list[str]) -> str:
        try:
            alarm_id = parse_id(args, "/notiz 2 Text", rest_allowed=True)
        except ParseError as e:
            return str(e)
        if self._own(chat_id, alarm_id) is None:
            return f"Alarm {alarm_id} ist nicht aktiv. Siehe /liste."
        note = " ".join(args[1:]).strip().lstrip("#").strip()[:200] or None
        self.store.set_note(alarm_id, note)
        return (
            f"Notiz bei Alarm {alarm_id} gespeichert."
            if note
            else f"Notiz bei Alarm {alarm_id} gelöscht."
        )

    def cmd_pause(self, chat_id: int, args: list[str]) -> str:
        try:
            seconds = parse_duration(args)
        except ParseError as e:
            return str(e)
        until = time.time() + seconds
        self.store.set_pause(chat_id, until)
        self.store.event("paused", f"{chat_id} {seconds}")
        return (
            f"Pause bis {self._clock(until, with_day=seconds > 12 * 3600)}. "
            "Alarme, die in der Zeit auslösen, kommen danach gesammelt. /weiter beendet die Pause."
        )

    async def cmd_resume(self, chat_id: int) -> str:
        self.store.set_pause(chat_id, None)
        held = [a for a in self.store.active_alarms(chat_id) if a.pending_value is not None]
        sent = sum([await self._deliver(a) for a in held])
        lines = ["Pause beendet."]
        if sent:
            lines.append(f"{count(sent, 'gehaltener Alarm kam', 'gehaltene Alarme kamen')} gerade.")
        if len(held) > sent:
            lines.append(
                f"{count(len(held) - sent, 'weiterer kommt', 'weitere kommen')} später, "
                "sobald Telegram sie annimmt."
            )
        return " ".join(lines)

    def cmd_status(self, chat_id: int) -> str:
        mine = self.store.active_alarms(chat_id)
        last = self._clock(self.last_round) if self.last_round else "noch keine"
        lines = [
            f"Läuft. Du hast {count(len(mine), 'aktiven Alarm', 'aktive Alarme')}. Letzte Prüfung: {last}."
        ]
        pause = self._pause_line(chat_id)
        if pause:
            lines.append(pause)
        if self._is_admin(chat_id):
            day = time.time() - 86400
            for r in self.store.db.execute(
                "SELECT exchange, COUNT(*) n, SUM(errors > 0) bad FROM checks WHERE ts > ?"
                " GROUP BY exchange",
                (day,),
            ):
                lines.append(
                    f"{exchange_label(r['exchange'])}: {count(r['n'], 'Prüfung', 'Prüfungen')} in 24 h,"
                    f" {r['bad']} mit Fehlern."
                )
            for r in self.store.db.execute(
                "SELECT exchange, SUM(ticks) t, SUM(reconnects) rc FROM streams WHERE ts > ?"
                " GROUP BY exchange",
                (day,),
            ):
                lines.append(
                    f"{exchange_label(r['exchange'])} live: {r['t']} Kurse, {r['rc']} Neuverbindungen in 24 h."
                )
            users = len(self.store.active_users())
            total = len(self.store.active_alarms())
            lines.append(
                f"{count(users, 'Nutzer', 'Nutzer')}, {count(total, 'Alarm', 'Alarme')} gesamt."
            )
            lines.append(f"Speicher: {peak_rss_mb():.0f} MB.")
        return "\n".join(lines)

    def feedback(self, chat_id: int, alarm_id: int, fire_no: int, label: str) -> str:
        got = self.store.get(alarm_id)
        if got is None or got[0].chat_id != chat_id:
            return "Unbekannter Alarm."
        self.store.add_feedback(alarm_id, fire_no, label)
        return "Danke, notiert." if label == "useful" else "Notiert. Ich zähle das mit."

    # --- values ----------------------------------------------------------------------------

    def value_of(self, alarm: Alarm, price: float) -> tuple[float, float] | None:
        """(value, threshold) for this alarm at this live price, or None if data is missing."""
        if alarm.kind == "price":
            return price, alarm.threshold
        if alarm.kind in ("ma", "ema", "rsi"):
            closes = self.closes.get((alarm.exchange, alarm.symbol, alarm.timeframe or "1h"))
            if not closes or alarm.period is None:
                return None
            series = closes[:-1] + [price]  # the forming candle closes at the live price
            if alarm.kind == "rsi":
                r = rsi(series, alarm.period)
                return None if r is None else (r, alarm.threshold)
            avg = sma(series, alarm.period) if alarm.kind == "ma" else ema(series, alarm.period)
            return None if avg is None else (price, avg)
        ref = self.refs.get((alarm.exchange, alarm.symbol, alarm.window_min or 60))
        return None if ref is None else (move_percent(price, ref), alarm.threshold)

    async def _load_data(self, alarms: list[Alarm]) -> int:
        """Fetch the candles indicator and move alarms need (one request per pair/timeframe).

        Each request stands alone: a failing pair is recorded, its old data is dropped (so a
        stale MA or move reference is never used), and the other pairs still refresh.
        Returns the number of failed requests.
        """
        limits: dict[tuple[str, str, str], int] = {}
        windows: set[tuple[str, str, int]] = set()
        for a in alarms:
            if a.kind in ("ma", "ema", "rsi") and a.period:
                key = (a.exchange, a.symbol, a.timeframe or "1h")
                need = {"ma": a.period + 2, "ema": a.period * 4, "rsi": a.period * 10}[a.kind]
                limits[key] = min(MAX_CANDLES, max(limits.get(key, 0), need, 50))
            elif a.kind == "move":
                windows.add((a.exchange, a.symbol, a.window_min or 60))
        failed = 0
        for (ex, sym, tf), limit in limits.items():
            try:
                rows = await self.source.candles(ex, sym, tf, limit)
                self.closes[(ex, sym, tf)] = [float(r[4]) for r in rows]
            except Exception as e:
                failed += 1
                self.closes.pop((ex, sym, tf), None)
                self.store.event("candles_failed", f"{ex} {sym} {tf}: {type(e).__name__}")
        for ex, sym, window in windows:
            tf, tf_min = _move_timeframe(window)
            try:
                rows = await self.source.candles(ex, sym, tf, window // tf_min + 3)
            except Exception as e:
                failed += 1
                self.refs.pop((ex, sym, window), None)
                self.store.event("candles_failed", f"{ex} {sym} {tf}: {type(e).__name__}")
                continue
            target_ms = (time.time() - window * 60) * 1000
            later = [r for r in rows if r[0] >= target_ms - tf_min * 60_000]
            if later:
                self.refs[(ex, sym, window)] = float(later[0][1])  # open at the window start
            else:
                self.refs.pop((ex, sym, window), None)
        return failed

    def _current_text(self, a: Alarm, value: float, threshold: float, price: float) -> str:
        if a.kind == "price":
            return f"{a.symbol} steht bei {format_price(price)}"
        if a.kind in ("ma", "ema"):
            return f"Kurs {format_price(price)}, {a.kind.upper()}{a.period} bei {format_price(threshold)}"
        if a.kind == "rsi":
            return f"RSI{a.period} bei {format_number(value)}, Kurs {format_price(price)}"
        sign = _sign(value)
        return (
            f"{sign}{format_number(abs(value))} % in {window_label(a.window_min or 60)}, "
            f"Kurs {format_price(price)}"
        )

    # --- live ticks ------------------------------------------------------------------------

    async def on_tick(self, exchange: str, symbol: str, price: float) -> None:
        self.latest[(exchange, symbol)] = (price, time.time())
        for alarm in self.store.alarms_for(exchange, symbol):
            if alarm.kind == "rsi" or not alarm.armed or alarm.pending_value is not None:
                continue
            vt = self.value_of(alarm, price)
            if vt is not None and beyond(alarm.direction, vt[0], vt[1]):
                await self._fire(alarm, vt[0], vt[1], price)

    # --- the minute round ------------------------------------------------------------------

    async def check_round(self, stream_fresh: Callable[[str, str], bool] | None = None) -> None:
        alarms = self.store.active_alarms()
        now = time.time()
        self.last_round = now
        by_exchange: dict[str, list[str]] = {}
        for a in alarms:
            syms = by_exchange.setdefault(a.exchange, [])
            if a.symbol not in syms:
                syms.append(a.symbol)

        rest: dict[tuple[str, str], float] = {}
        for exchange, symbols in by_exchange.items():
            f = await self.source.fetch(exchange, symbols)
            first_error = next(iter(f.errors.values()), None)
            self.store.record_check(
                exchange, len(symbols), len(f.prices), len(f.errors), f.duration_ms, first_error
            )
            for symbol, p in f.prices.items():
                rest[(exchange, symbol)] = p
            exchange_ok = bool(f.prices)  # down only when nothing came back
            await self._track(
                exchange,
                ok=exchange_ok,
                recipients=self._chats_on(exchange),
                down_text=f"⚠️ {exchange_label(exchange)} antwortet seit {FAIL_NOTIFY_AFTER} "
                f"Prüfungen in Folge nicht. Ich versuche es weiter und melde mich, wenn es "
                f"wieder geht.\nFehler: {first_error}",
                up_text=f"{exchange_label(exchange)} antwortet wieder. Alarme laufen normal.",
            )
            if exchange_ok:
                for symbol in symbols:
                    err = f.errors.get(symbol)
                    await self._track(
                        f"{exchange} {symbol}",
                        ok=err is None,
                        recipients=self._chats_on(exchange, symbol),
                        down_text=f"⚠️ {symbol} auf {exchange_label(exchange)} liefert seit "
                        f"{FAIL_NOTIFY_AFTER} Prüfungen keinen Kurs. Vielleicht nicht mehr "
                        f"gelistet? Alarme dafür: /liste\nFehler: {err}",
                        up_text=f"{symbol} auf {exchange_label(exchange)} liefert wieder Kurse.",
                    )

        await self._load_data(alarms)  # failures are recorded per pair inside

        updates: list[tuple[int, float]] = []
        for alarm in alarms:
            if alarm.pending_value is not None:
                await self._deliver(alarm)
                continue
            pair = (alarm.exchange, alarm.symbol)
            live = self.latest.get(pair)
            fresh = stream_fresh(*pair) if stream_fresh else False
            if fresh and live is not None:
                price = live[0]
            elif pair in rest:
                price = rest[pair]
                self.latest[pair] = (price, now)
            else:
                continue
            vt = self.value_of(alarm, price)
            if vt is None:
                continue
            value, threshold = vt
            updates.append((alarm.id, value))
            action = step(alarm, value, threshold, now, self.cooldown_s)
            if action == "fire":
                await self._fire(alarm, value, threshold, price)
            elif action == "rearm":
                self.store.rearm(alarm.id)
                self.store.event("alarm_rearmed", str(alarm.id))
        self.store.update_values(updates)

    # --- firing and delivery ---------------------------------------------------------------

    async def _fire(self, alarm: Alarm, value: float, threshold: float, price: float) -> None:
        """Send first, then mark delivered. Paused user or failed send → held as pending."""
        if alarm.id in self.inflight:
            return  # another tick is already sending this one
        self.inflight.add(alarm.id)
        try:
            got = self.store.get(alarm.id)
            if got is None or got[1] != "active":
                return
            current = got[0]
            if not current.armed or current.pending_value is not None:
                return
            now = time.time()
            if self._paused(current.chat_id, now):
                self.store.set_pending(current.id, value, now)
                self.store.event("held_paused", str(current.id))
                return
            detail = self._current_text(current, value, threshold, price)
            sent = await self._safe_send(
                current.chat_id,
                self._fired_text(current, detail, held_at=None),
                (current.id, current.fire_count + 1),
            )
            if not sent:
                self.store.set_pending(current.id, value, now)
                return
            try:
                self.store.mark_delivered(current, now)
            except TransitionError:
                return  # deleted during the send; the message already went out
            self.store.event("alarm_fired", f"{current.id} {current.kind} {current.symbol}")
        finally:
            self.inflight.discard(alarm.id)

    async def _deliver(self, snapshot: Alarm) -> bool:
        """Send a held message (paused user, or Telegram was down). True if it went out."""
        if snapshot.id in self.inflight:
            return False
        now = time.time()
        if self._paused(snapshot.chat_id, now):
            return False
        self.inflight.add(snapshot.id)
        try:
            # Re-read: the caller's snapshot may be stale (e.g. /weiter delivered it meanwhile).
            got = self.store.get(snapshot.id)
            if got is None or got[1] != "active" or got[0].pending_value is None:
                return False
            alarm = got[0]
            detail = _pending_detail(alarm)
            sent = await self._safe_send(
                alarm.chat_id,
                self._fired_text(alarm, detail, held_at=alarm.pending_at),
                (alarm.id, alarm.fire_count + 1),
            )
            if not sent:
                return False
            try:
                self.store.mark_delivered(alarm, now)
            except TransitionError:
                return True  # deleted during the send; the message went out
            self.store.event("alarm_fired", f"{alarm.id} {alarm.kind} {alarm.symbol} held")
            return True
        finally:
            self.inflight.discard(snapshot.id)

    def _fired_text(self, a: Alarm, detail: str, held_at: float | None) -> str:
        lines = [f"🔔 {_describe(a)} · {exchange_label(a.exchange)}", f"{detail}."]
        if held_at is not None:
            lines.append(f"Ausgelöst um {self._clock(held_at, with_day=True)}.")
        if a.note:
            lines.append(f"📝 {a.note}")
        lines.append(f"Alarm {a.id} · " + ("wiederholt sich" if a.repeat else "erledigt"))
        return "\n".join(lines)

    async def _safe_send(self, chat_id: int, text: str, buttons: tuple[int, int] | None) -> bool:
        try:
            await self.send(chat_id, text, buttons)
            return True
        except Exception as e:
            self.store.event("send_failed", f"{chat_id}: {type(e).__name__}: {str(e)[:200]}")
            return False

    async def _broadcast(self, chats: list[int], text: str) -> bool:
        """Send to several chats; True if at least one got it."""
        results = [await self._safe_send(c, text, None) for c in chats]
        return any(results)

    def _chats_on(self, exchange: str, symbol: str | None = None) -> list[int]:
        """Admins plus users with alarms on this exchange (or pair), not paused."""
        if symbol is None:
            rows = self.store.db.execute(
                "SELECT DISTINCT chat_id FROM alarms WHERE status = 'active' AND exchange = ?",
                (exchange,),
            )
        else:
            rows = self.store.db.execute(
                "SELECT DISTINCT chat_id FROM alarms WHERE status = 'active' AND exchange = ?"
                " AND symbol = ?",
                (exchange, symbol),
            )
        now = time.time()
        chats = [r[0] for r in rows if not self._paused(r[0], now)]
        return list(dict.fromkeys(self.store.admins() + chats))

    async def _track(
        self, key: str, ok: bool, recipients: list[int], down_text: str, up_text: str
    ) -> None:
        """Tell people once when `key` keeps failing, and once when it is back.
        A notice that could not be sent is retried on the next round."""
        if ok:
            self.fail_streak[key] = 0
            if key in self.notified and await self._broadcast(recipients, up_text):
                self.notified.discard(key)
                self.store.event("recovered", key)
            return
        self.fail_streak[key] = self.fail_streak.get(key, 0) + 1
        if self.fail_streak[key] >= FAIL_NOTIFY_AFTER and key not in self.notified:
            if await self._broadcast(recipients, down_text):
                self.notified.add(key)
                self.store.event("down", key)

    # --- pause helpers ---------------------------------------------------------------------

    def _paused(self, chat_id: int, now: float) -> bool:
        u = self.store.user(chat_id)
        return u is not None and u.paused_until is not None and u.paused_until > now

    def _pause_line(self, chat_id: int) -> str | None:
        u = self.store.user(chat_id)
        if u is None or u.paused_until is None or u.paused_until <= time.time():
            return None
        return f"⏸ Pause bis {self._clock(u.paused_until, with_day=True)}. /weiter beendet sie."

    def _clock(self, ts: float, with_day: bool = False) -> str:
        dt = datetime.fromtimestamp(ts, self.tz)
        if with_day and dt.date() != datetime.now(self.tz).date():
            return dt.strftime("%d.%m. %H:%M")
        return dt.strftime("%H:%M")

    # --- self-test and heartbeat -----------------------------------------------------------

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
        s = self.store.db.execute(
            "SELECT COALESCE(SUM(ticks), 0) t, COALESCE(SUM(reconnects), 0) rc FROM streams"
            " WHERE ts > ?",
            (day,),
        ).fetchone()
        fired = self.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind = 'alarm_fired' AND ts > ?", (day,)
        ).fetchone()[0]
        active = len(self.store.active_alarms())
        users = len(self.store.active_users())
        self.store.event("heartbeat", f"rss={peak_rss_mb():.0f}MB")
        lines = [] if ok else [f"⚠️ Selbsttest fehlgeschlagen: {detail}"]
        lines += [
            f"Läuft. {count(active, 'aktiver Alarm', 'aktive Alarme')} von "
            f"{count(users, 'Nutzer', 'Nutzern')}, {fired} ausgelöst in 24 h.",
            f"{count(r['n'], 'Prüfung', 'Prüfungen')}, {r['bad']} davon mit Fehlern. "
            f"Live: {s['t']} Kurse, {s['rc']} Neuverbindungen.",
        ]
        return "\n".join(lines)


def _alarm_from(spec: AlarmSpec, chat_id: int) -> Alarm:
    return Alarm(
        id=0,
        exchange=spec.exchange,
        symbol=spec.symbol,
        direction=spec.direction,
        threshold=spec.threshold,
        kind=spec.kind,
        chat_id=chat_id,
        period=spec.period,
        timeframe=spec.timeframe,
        window_min=spec.window_min,
        repeat=spec.repeat,
        note=spec.note,
    )


def _describe(a: Alarm) -> str:
    return describe(a.kind, a.symbol, a.direction, a.threshold, a.period, a.timeframe, a.window_min)


def _pending_detail(a: Alarm) -> str:
    v = a.pending_value or 0.0
    if a.kind == "rsi":
        return f"RSI{a.period} bei {format_number(v)}"
    if a.kind == "move":
        sign = _sign(v)
        return f"{sign}{format_number(abs(v))} % in {window_label(a.window_min or 60)}"
    return f"Kurs {format_price(v)}"


def _sign(value: float) -> str:
    """'+', '−' or '±' (for moves that round to 0 at two decimals)."""
    if abs(value) < 0.005:
        return "±"
    return "+" if value > 0 else "−"


def _move_timeframe(window_min: int) -> tuple[str, int]:
    """Candle size for a move window: 1m up to 1 h, 5m up to 4 h, else 15m."""
    if window_min <= 60:
        return "1m", 1
    if window_min <= 240:
        return "5m", 5
    return "15m", 15


def peak_rss_mb() -> float:
    # Linux reports ru_maxrss in KB (macOS in bytes; the bot runs on Linux).
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


__all__ = ["Service", "HELP", "FAIL_NOTIFY_AFTER", "direction_label"]
