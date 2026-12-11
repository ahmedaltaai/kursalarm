# Kursalarm

A Telegram bot for crypto alarms on Bybit and Kraken: price levels, moving averages, RSI and percentage moves, for a small group of invited people. Prices come through [ccxt](https://github.com/ccxt/ccxt), using public endpoints only: WebSocket streams for live prices, REST as a safety net and for candles. The bot never trades and needs no exchange API keys.

## Commands (in the Telegram chat, German)

```
/alarm BTC/USDT ueber 100000              price
/alarm BTC/USDT unter ma200 4h            price crosses a moving average (also ema50)
/alarm BTC/USDT rsi 1h unter 30           RSI level (rsi7, rsi14 …; default 14 and 1h)
/alarm ETH/USDT minus 5% 1h               move within 5m 15m 30m 1h 4h 24h

options after the condition, in any order:
  bybit | kraken                          exchange (default: DEFAULT_EXCHANGE)
  wiederholen                             re-arms after firing
  # Notiz                                 note shown in the list and the message

/liste   /loeschen 2   /notiz 2 Text   /pause 2h   /weiter   /status   /hilfe
admin:   /einladen   /nutzer   /entfernen 2
```

- **One-shot alarms** fire once and are done. **Repeating alarms** fire, wait until the value has moved back (price and MA 0.5 %, RSI 3 points, moves half the percentage) and `REPEAT_COOLDOWN_MIN` has passed, then arm again.
- A condition that is already true is refused, with the current value.
- Price, MA and move alarms are checked on every live price from the exchange's WebSocket, so short spikes count. RSI is checked once a minute. Indicators use the candles of the chosen timeframe, with the forming candle at the live price.
- **Users:** the admin (`CHAT_ID`) sends `/einladen` and passes on the link. It works once and for 7 days. Each person has their own alarms (at most `MAX_ALARMS_PER_USER`). Chats without an invite are ignored and counted.
- **Pause:** alarms that fire during `/pause` are held and sent after it ends, with the time they fired.
- Every morning at `HEARTBEAT_HOUR` the admin gets "Läuft" with the day's counts and a self-test.
- If an exchange returns no prices 3 rounds in a row, the admin and everyone with alarms there hear about it once, and again when it is back. A single pair that stops returning prices gets its own notice.
- If Telegram is unreachable when an alarm fires, the message is held and resent every minute until it gets through. A send that times out after delivery can arrive twice.
- Every fired alarm has two buttons ("Hilfreich" / "Unnötig"). The labels go into the telemetry report.
- Bad settings in `.env` stop the bot at start with a readable message.

## Run locally

```
uv sync --python 3.12
cp .env.example .env    # fill in TELEGRAM_TOKEN and CHAT_ID
PYTHONPATH=src uv run python -m kursalarm
```

## Checks

```
uv run pytest -q        # 138 tests (incl. a model check of the alarm states); tests/test_service.py::test_core_flow_alarm_fires_exactly_once must never break
uv run ruff check src tests
uv run mypy
```

## Telemetry

Everything goes into one SQLite file (`DB_PATH`): users, invites, alarms, one row per exchange per REST round (counts, errors, duration), one row per exchange per minute for the live streams (prices, errors, reconnects), events (start, heartbeat, self-test, fired, held, joined, refused input, crash) and the button labels.

```
python -m kursalarm.report 7     # last 7 days + suggestions what to fix next
```

## Deploy

See [documentation/deploy.md](documentation/deploy.md) (Docker on a small Linux VPS).

## Layout

- `src/kursalarm/rules.py`: alarm kinds and the armed/cooling state machine (pure)
- `src/kursalarm/indicators.py`: SMA, EMA, RSI (pure)
- `src/kursalarm/parse.py`: command parsing, German number format (pure)
- `src/kursalarm/schedule.py`: next heartbeat time, DST-safe (pure)
- `src/kursalarm/store.py`: SQLite: users, invites, alarms, telemetry
- `src/kursalarm/prices.py`: ccxt.pro client per exchange (REST + WebSocket)
- `src/kursalarm/streams.py`: one WebSocket task per watched pair
- `src/kursalarm/service.py`: commands, live ticks, minute round, self-test, heartbeat
- `src/kursalarm/__main__.py`: Telegram wiring and the background loops
- `src/kursalarm/report.py`: telemetry report
