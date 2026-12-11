"""Entry point: `python -m kursalarm` starts the bot.

Wires Telegram to the Service and runs three background loops:
- the minute round every CHECK_SECONDS (REST prices, indicators, re-arming, held messages);
- the stream supervisor every 5 s (starts/stops one WebSocket task per watched pair);
- the daily heartbeat at HEARTBEAT_HOUR (local time in TIMEZONE), sent to the admin.
Any error in a loop is recorded, sent to the admin (at most every 10 minutes) and the loop goes on.

Who may use the bot: the admin (CHAT_ID) and everyone who joined with an invite code
(/einladen). Everyone else is ignored and counted.
"""

import asyncio
import logging
import time
import traceback
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from kursalarm import config as config_mod
from kursalarm.prices import CcxtSource
from kursalarm.schedule import seconds_until
from kursalarm.service import Service
from kursalarm.store import Store
from kursalarm.streams import Streams

log = logging.getLogger("kursalarm")
ERROR_NOTIFY_GAP = 600  # seconds between two crash messages, so a loop of errors can't spam
Handler = Callable[[Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, None]]


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs every poll, token in the URL
    cfg = config_mod.load()
    store = Store(cfg.db_path)
    store.ensure_admin(cfg.chat_id)
    source = CcxtSource(cfg.exchanges)
    app = Application.builder().token(cfg.token).build()
    last_error_sent = 0.0

    async def send(chat_id: int, text: str, buttons: tuple[int, int] | None) -> None:
        markup = None
        if buttons is not None:
            alarm_id, fire_no = buttons
            markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "Hilfreich", callback_data=f"fb:{alarm_id}:{fire_no}:useful"
                        ),
                        InlineKeyboardButton(
                            "Unnötig", callback_data=f"fb:{alarm_id}:{fire_no}:noise"
                        ),
                    ]
                ]
            )
        await app.bot.send_message(chat_id=chat_id, text=text, reply_markup=markup)

    svc = Service(
        store,
        source,
        cfg.exchanges,
        cfg.default_exchange,
        send,
        cfg.tz,
        cooldown_s=cfg.repeat_cooldown_s,
        max_alarms=cfg.max_alarms_per_user,
    )
    streams = Streams(source, store, svc.on_tick)

    async def report_error(where: str, exc: BaseException) -> None:
        nonlocal last_error_sent
        text = f"{where}: {type(exc).__name__}: {str(exc)[:300]}"
        log.error("%s\n%s", text, "".join(traceback.format_exception(exc)))
        store.event("crash", text)
        if time.time() - last_error_sent > ERROR_NOTIFY_GAP:
            last_error_sent = time.time()
            for admin in store.admins():
                try:
                    await send(admin, f"⚠️ Fehler im Bot, ich laufe weiter.\n{text}", None)
                except Exception:
                    log.exception("could not send the error message")

    # --- handlers --------------------------------------------------------------------------
    def chat_of(update: Update) -> int | None:
        return update.effective_chat.id if update.effective_chat is not None else None

    def members_only(handler: Callable[[int, list[str]], Awaitable[str] | str]) -> Handler:
        """Run a command for members; strangers are counted and get no answer."""

        async def wrapped(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
            chat = chat_of(update)
            if chat is None:
                return
            if svc.member(chat) is None:
                svc.refused_chat(chat)
                return
            result = handler(chat, list(ctx.args or []))
            text = await result if not isinstance(result, str) else result
            await reply(update, text)

        return wrapped

    async def on_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        chat = chat_of(update)
        if chat is None:
            return
        user = update.effective_user
        name = (user.full_name if user is not None else "") or "Unbekannt"
        code = ctx.args[0] if ctx.args else ""
        text = await svc.join(chat, name, code)
        if text is not None:
            await reply(update, text)

    async def on_feedback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        chat = chat_of(update)
        if q is None or q.data is None or chat is None or svc.member(chat) is None:
            return
        _, alarm_id, fire_no, label = q.data.split(":")
        answer = svc.feedback(chat, int(alarm_id), int(fire_no), label)
        try:
            await q.answer(answer)
            await q.edit_message_reply_markup(reply_markup=None)  # one label per firing
        except BadRequest:
            pass  # old message or expired button: the label is stored, nothing else to do

    async def on_other_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        chat = chat_of(update)
        if chat is None:
            return
        if svc.member(chat) is None:
            svc.refused_chat(chat)
            return
        await reply(update, svc.help_text(chat))

    async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if ctx.error is not None:
            await report_error("Telegram", ctx.error)

    commands: list[tuple[list[str], Callable[[int, list[str]], Awaitable[str] | str]]] = [
        (["hilfe", "help"], lambda c, a: svc.help_text(c)),
        (["alarm"], svc.cmd_alarm),
        (["liste", "list"], lambda c, a: svc.cmd_list(c)),
        (["loeschen", "delete"], svc.cmd_delete),
        (["notiz", "note"], svc.cmd_note),
        (["pause"], svc.cmd_pause),
        (["weiter", "resume"], lambda c, a: svc.cmd_resume(c)),
        (["status"], lambda c, a: svc.cmd_status(c)),
        (["einladen", "invite"], lambda c, a: svc.cmd_invite(c)),
        (["nutzer", "users"], lambda c, a: svc.cmd_users(c)),
        (["entfernen", "remove"], svc.cmd_remove),
    ]
    app.add_handler(CommandHandler("start", on_start))
    for names, fn in commands:
        app.add_handler(CommandHandler(names, members_only(fn)))
    app.add_handler(CallbackQueryHandler(on_feedback, pattern=r"^fb:\d+:\d+:(useful|noise)$"))
    app.add_handler(MessageHandler(filters.ALL, on_other_text))
    app.add_error_handler(on_error)

    # --- background loops ------------------------------------------------------------------
    async def check_loop() -> None:
        while True:
            started = time.monotonic()
            try:
                await svc.check_round(streams.fresh)
                streams.flush()
            except Exception as e:
                await report_error("Prüfung", e)
            await asyncio.sleep(max(1.0, cfg.check_seconds - (time.monotonic() - started)))

    async def stream_loop() -> None:
        while True:
            try:
                streams.reconcile()
            except Exception as e:
                await report_error("Live-Kurse", e)
            await asyncio.sleep(5)

    async def heartbeat_loop() -> None:
        while True:
            try:
                await asyncio.sleep(seconds_until(cfg.heartbeat_hour, cfg.tz, datetime.now(UTC)))
                text = await svc.heartbeat()
                for admin in store.admins():
                    await send(admin, text, None)
            except Exception as e:
                await report_error("Lebenszeichen", e)
                await asyncio.sleep(60)  # never spin if something keeps failing

    async def post_init(application: Application) -> None:  # type: ignore[type-arg]
        store.event("start")
        svc.bot_username = application.bot.username or ""
        ok, detail = await svc.canary()
        names = " und ".join(e.capitalize() for e in cfg.exchanges)
        text = (
            f"Bot gestartet. {names} antworten."
            if ok
            else f"⚠️ Bot gestartet, aber der Selbsttest schlägt fehl: {detail}"
        )
        for admin in store.admins():
            await send(admin, text, None)
        application.create_task(check_loop())
        application.create_task(stream_loop())
        application.create_task(heartbeat_loop())

    async def post_shutdown(application: Application) -> None:  # type: ignore[type-arg]
        store.event("stop")
        await streams.stop()
        await source.close()
        store.close()

    app.post_init = post_init
    app.post_shutdown = post_shutdown
    app.run_polling(allowed_updates=Update.ALL_TYPES)


async def reply(update: Update, text: str) -> None:
    if update.effective_message is not None:
        await update.effective_message.reply_text(text)


if __name__ == "__main__":
    main()
