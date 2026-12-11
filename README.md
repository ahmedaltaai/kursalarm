# Kursalarm

A Telegram bot that sends one message when a crypto price crosses a level you set. Prices come from Bybit and Kraken through [ccxt](https://github.com/ccxt/ccxt), using public endpoints only. The bot never trades and needs no exchange API keys.

## Commands (in the Telegram chat, German)

```
/alarm BTC/USDT ueber 100000 bybit
/alarm ETH/USDT unter 3000 kraken
/liste
/loeschen 2
/status
```

- Each alarm fires once, when the price crosses the mark, then it is done.
- A mark the price has already passed is refused, with the current price.
- An unknown pair gets a list of similar pairs on that exchange.
- Only the chat in `CHAT_ID` can use the bot. Other chats are ignored and counted.
- Every morning at `HEARTBEAT_HOUR` the bot sends "Läuft" with the day's counts. If that message is missing, the bot is down.
- If an exchange returns no prices 3 rounds in a row, the bot says so once, and again when it is back. A single pair that stops returning prices (for example after a delisting) gets its own notice.
- If Telegram is unreachable when an alarm fires, the alarm keeps the price it fired at and is resent every round until it gets through, even if the price has moved back. A send that times out after delivery can arrive twice.
- Bad settings in `.env` stop the bot at start with a readable message.
- Every fired alarm has two buttons ("Hilfreich" / "Unnötig"). The labels go into the telemetry report.

## Run locally

```
uv sync --python 3.12
cp .env.example .env    # fill in TELEGRAM_TOKEN and CHAT_ID
PYTHONPATH=src uv run python -m kursalarm
```

## Checks

```
uv run pytest -q        # 87 tests; tests/test_service.py::test_core_flow_alarm_fires_exactly_once must never break
uv run ruff check src tests
uv run mypy
```

## Telemetry

Everything goes into one SQLite file (`DB_PATH`): alarms, one row per exchange per check round (time, counts, errors, duration), events (start, heartbeat, self-test, fired, refused input, crash) and the button labels.

```
python -m kursalarm.report 7     # last 7 days + suggestions what to fix next
```

A self-test runs at start and with every heartbeat. BTC/USDT must come back from every exchange, and the prices must agree within 2 %. A failure is sent to the chat.

## Deploy

See [documentation/deploy.md](documentation/deploy.md) (Docker on a small Linux VPS).

## Layout

- `src/kursalarm/rules.py`: crossing logic (pure)
- `src/kursalarm/parse.py`: command parsing, German number format (pure)
- `src/kursalarm/schedule.py`: next heartbeat time, DST-safe (pure)
- `src/kursalarm/store.py`: SQLite, alarm status transitions
- `src/kursalarm/prices.py`: ccxt client per exchange
- `src/kursalarm/service.py`: commands, check round, self-test, heartbeat
- `src/kursalarm/__main__.py`: Telegram wiring and the two background loops
- `src/kursalarm/report.py`: telemetry report
