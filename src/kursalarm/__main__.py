"""Entry point: `python -m kursalarm` starts the bot.

Wires Telegram to the Service, and runs two background loops:
- the check round every CHECK_SECONDS;
- the daily heartbeat at HEARTBEAT_HOUR (local time in TIMEZONE).
Any error in a loop is recorded, sent to the owner (at most every 10 minutes) and the loop goes on.
"""

import asyncio
import logging
import time
import traceback
from datetime import UTC, datetime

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
from kursalarm.service import HELP, Service
from kursalarm.store import Store

log = logging.getLogger("kursalarm")
ERROR_NOTIFY_GAP = 600  # seconds between two crash messages, so a loop of errors can't spam


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs every poll, token in the URL
    cfg = config_mod.load()
    store = Store(cfg.db_path)
    source = CcxtSource(cfg.exchanges)
    app = Application.builder().token(cfg.token).build()
    last_error_sent = 0.0

    async def send(text: str, alarm_id: int | None) -> None:
        markup = None
        if alarm_id is not None:
            markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("Hilfreich", callback_data=f"fb:{alarm_id}:useful"),
                        InlineKeyboardButton("Unnötig", callback_data=f"fb:{alarm_id}:noise"),
                    ]
                ]
            )
        await app.bot.send_message(chat_id=cfg.chat_id, text=text, reply_markup=markup)

    svc = Service(store, source, cfg.exchanges, cfg.default_exchange, send, cfg.tz)

    async def report_error(where: str, exc: BaseException) -> None:
        nonlocal last_error_sent
        text = f"{where}: {type(exc).__name__}: {str(exc)[:300]}"
        log.error("%s\n%s", text, "".join(traceback.format_exception(exc)))
        store.event("crash", text)
        if time.time() - last_error_sent > ERROR_NOTIFY_GAP:
            last_error_sent = time.time()
            try:
                await send(f"⚠️ Fehler im Bot, ich laufe weiter.\n{text}", None)
            except Exception:
                log.exception("could not send the error message")

    # --- handlers (only the owner's chat reaches these) -----------------------------------
    owner = filters.Chat(chat_id=cfg.chat_id)

    async def on_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, HELP)

    async def on_alarm(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, await svc.cmd_alarm(list(ctx.args or [])))

    async def on_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, svc.cmd_list())

    async def on_delete(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, svc.cmd_delete(list(ctx.args or [])))

    async def on_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await reply(update, svc.cmd_status())

    async def on_feedback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        if q is None or q.data is None:
            return
        if update.effective_chat is None or update.effective_chat.id != cfg.chat_id:
            return  # buttons only exist in the owner's chat; ignore anything else
        _, alarm_id, label = q.data.split(":")
        answer = svc.feedback(int(alarm_id), label)  # a second tap is ignored by the store
        try:
            await q.answer(answer)
            await q.edit_message_reply_markup(reply_markup=None)  # one label per alarm
        except BadRequest:
            pass  # old message or expired button: the label is stored, nothing else to do

    async def on_stranger(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if update.effective_chat is not None:
            svc.refused_chat(update.effective_chat.id)  # counted, never answered

    async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if ctx.error is not None:
            await report_error("Telegram", ctx.error)

    for names, handler in (
        (["start", "hilfe", "help"], on_start),
        (["alarm"], on_alarm),
        (["liste", "list"], on_list),
        (["loeschen", "löschen", "delete"], on_delete),
        (["status"], on_status),
    ):
        ascii_names = [n for n in names if n.isascii()]  # Telegram commands are ASCII only
        app.add_handler(CommandHandler(ascii_names, handler, filters=owner))
    app.add_handler(CallbackQueryHandler(on_feedback, pattern=r"^fb:\d+:(useful|noise)$"))
    app.add_handler(MessageHandler(~owner, on_stranger))
    app.add_handler(MessageHandler(owner & filters.TEXT, on_start))  # anything else: show help
    app.add_error_handler(on_error)

    # --- background loops -----------------------------------------------------------------
    async def check_loop() -> None:
        while True:
            started = time.monotonic()
            try:
                await svc.check_round()
            except Exception as e:
                await report_error("Prüfung", e)
            await asyncio.sleep(max(1.0, cfg.check_seconds - (time.monotonic() - started)))

    async def heartbeat_loop() -> None:
        while True:
            try:
                await asyncio.sleep(seconds_until(cfg.heartbeat_hour, cfg.tz, datetime.now(UTC)))
                await send(await svc.heartbeat(), None)
            except Exception as e:
                await report_error("Lebenszeichen", e)
                await asyncio.sleep(60)  # never spin if something keeps failing

    async def post_init(application: Application) -> None:  # type: ignore[type-arg]
        store.event("start")
        ok, detail = await svc.canary()
        names = " und ".join(e.capitalize() for e in cfg.exchanges)
        await send(
            f"Bot gestartet. {names} antworten."
            if ok
            else f"⚠️ Bot gestartet, aber der Selbsttest schlägt fehl: {detail}",
            None,
        )
        application.create_task(check_loop())
        application.create_task(heartbeat_loop())

    async def post_shutdown(application: Application) -> None:  # type: ignore[type-arg]
        store.event("stop")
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
