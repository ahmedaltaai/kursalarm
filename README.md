# Kursalarm

**A Telegram bot that messages you when a crypto price hits your mark.**

You type `/alarm BTC/USDT ueber 100000` into a Telegram chat. When Bitcoin reaches 100,000 USDT on Bybit, the bot sends you a message within about a second. It also watches moving averages, RSI and sudden percentage moves, and it handles a small group of invited people, each with their own alarms.

The bot only reads public prices. It never trades, never touches your money and needs no exchange API keys.

![License: MIT](https://img.shields.io/badge/license-MIT-green) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) ![Tests: 138](https://img.shields.io/badge/tests-138%20passing-brightgreen)

---

## Contents

1. [What it does](#what-it-does)
2. [Current state](#current-state)
3. [How it works](#how-it-works)
4. [Quick start (beginners)](#quick-start-beginners)
5. [Commands](#commands)
6. [Settings](#settings)
7. [Run it on a server](#run-it-on-a-server)
8. [Telemetry and the report](#telemetry-and-the-report)
9. [Development](#development)
10. [What else you could build with it](#what-else-you-could-build-with-it)
11. [Troubleshooting](#troubleshooting)
12. [License](#license)

---

## What it does

| Alarm kind | Example |
|---|---|
| Price level | `/alarm BTC/USDT ueber 100000` |
| Moving average cross | `/alarm BTC/USDT unter ma200 4h` |
| RSI level | `/alarm BTC/USDT rsi 1h unter 30` |
| Percentage move | `/alarm ETH/USDT minus 5% 1h` |

(`ueber` = above, `unter` = below, `minus`/`plus` = down/up. The chat language is German.)

- **One-shot or repeating.** A normal alarm fires once and is done. Add `wiederholen` ("repeat") and it arms again after the price has moved back and a cooldown has passed.
- **Notes.** Add `# buy more?` to any alarm and the note shows up in the list and in the message.
- **Pause.** `/pause 2h` holds every alarm that fires in the next two hours and sends them afterwards, with the time each one fired.
- **Several people.** The admin creates one-time invite links. Everyone who joins gets their own alarms. Strangers who find the bot are ignored.
- **Feedback buttons.** Every alarm message has "Hilfreich" (useful) and "Unnötig" (not needed) buttons. The answers go into the report, so you can see which alarms are noise.
- **It watches itself.** A "Läuft" ("running") message every morning with the day's numbers and a self-test, a warning when an exchange stops answering, and a message when it is back.

## Current state

Version 0.1.0. It runs in daily use on a small VPS (1 GB RAM, peak about 150 MB).

**Works and is tested:**
- Bybit and Kraken, **spot** pairs such as `BTC/USDT`, `ETH/EUR`.
- Live prices over WebSocket, with a once-a-minute REST check as a safety net.
- All four alarm kinds, repeat, notes, pause, invites, feedback buttons, outage notices, daily heartbeat.
- 138 automated tests, including a model check of the alarm state machine.

**Limits you should know about:**
- **Spot only.** Perpetual futures (`BTC/USDT:USDT` in ccxt) are not built in or tested.
- **Last price.** Alarms use the price of the last trade from the ticker, not mark or index prices.
- **Ticker updates, not every trade.** The bot listens to `watch_ticker`, not `watch_trades`. It sees the price each time the exchange sends a ticker update.
- **Gap during a disconnect.** If the WebSocket drops and the price touches your mark and comes back before the bot sees a new price, that alarm does not fire. The bot reconnects within 1 to 60 seconds and checks every minute over REST, but it does not look back at candle highs and lows yet.
- **Other exchanges.** Any exchange id ccxt knows is accepted in `EXCHANGES`, but only Bybit and Kraken were tested.
- **German chat.** Commands and messages are in German. The code and docs are in English.

## How it works

```mermaid
flowchart LR
    EX["Bybit / Kraken"] -- "WebSocket: live ticker" --> ST["streams.py<br/>one task per pair"]
    EX -- "REST every minute:<br/>prices + candles" --> SV["service.py<br/>alarm logic"]
    ST --> SV
    SV --> RU["rules.py<br/>armed / cooling"]
    SV <--> DB[("SQLite<br/>alarms + telemetry")]
    SV --> TG["Telegram"]
    TG -- "commands" --> SV
```

1. **Prices come in two ways.** For every pair someone watches, the bot keeps a WebSocket open and gets a new price whenever the exchange sends one. Once a minute it also asks every exchange over REST. If the live price is older than 90 seconds, the REST price is used. If the WebSocket breaks, the bot retries after 1, 2, 4 … up to 60 seconds.
2. **Each price is checked against the alarms.** Price, moving average and move alarms are checked on every live price, so short spikes count. RSI is checked once a minute. Indicators are calculated from the exchange's candles, with the current candle at the live price.
3. **Firing.** When a condition is met, the bot sends the message. If Telegram is unreachable, it keeps the message and tries again every minute until it gets through.
4. **Everything is stored in one SQLite file:** users, invites, alarms and telemetry. Alarms survive a restart.

The library behind the prices is [ccxt](https://github.com/ccxt/ccxt) (MIT). Its `ccxt.pro` part gives the WebSocket streams and is included in the free package.

## Quick start (beginners)

You need:
- a Telegram account,
- a computer with [Git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/) (uv installs the right Python for you),
- about 15 minutes.

### 1. Create your bot in Telegram

1. Open Telegram and write to **@BotFather**.
2. Send `/newbot`, pick a name and a username ending in `bot`.
3. BotFather replies with a **token** like `1234567890:AA...`. Keep it secret: anyone with it can write as your bot.
4. Write to **@userinfobot**. It replies with your numeric **ID**. That number makes you the admin.
5. Open your new bot and press **Start**. Telegram bots cannot write to you first.

### 2. Download and set up

```bash
git clone https://github.com/ahmedaltaai/kursalarm.git
cd kursalarm
uv sync --python 3.12
cp .env.example .env
```

Open `.env` in any text editor and fill in two lines:

```
TELEGRAM_TOKEN=1234567890:AA...   # from BotFather
CHAT_ID=123456789                 # from userinfobot
```

### 3. Start it

```bash
PYTHONPATH=src uv run python -m kursalarm
```

Within a few seconds your bot writes "Bot gestartet. Bybit und Kraken antworten." ("Bot started. Bybit and Kraken are answering."). Try it:

```
/alarm BTC/USDT ueber 1000000
/liste
```

The bot keeps running as long as the terminal is open. Press `Ctrl+C` to stop it. To keep it running day and night, put it on a server: see [Run it on a server](#run-it-on-a-server).

### 4. Invite others (optional)

Send `/einladen` to your bot. It replies with a link that works once and for 7 days. Send it to a friend; they open it and press Start.

## Commands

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

| Command | What it does |
|---|---|
| `/liste` | Shows your alarms with their numbers |
| `/loeschen 2` | Deletes alarm 2 |
| `/notiz 2 Text` | Changes the note of alarm 2 |
| `/pause 2h` | Holds alarms for 2 hours |
| `/weiter` | Ends the pause early |
| `/status` | Is the bot running? |
| `/hilfe` | Help with examples |
| `/einladen` | Admin: new invite link |
| `/nutzer` | Admin: list of users |
| `/entfernen 2` | Admin: removes user 2 |

Good to know:
- An alarm whose condition is already true is refused, and the bot tells you the current value.
- If you type a pair that does not exist, the bot suggests similar ones (for example `BTC/USD` and `BTC/EUR` on Kraken).
- Numbers work in German or English format: `100000`, `100.000`, `1,5`.
- A repeating alarm arms again once the value has moved back (price and MA 0.5 %, RSI 3 points, moves half the percentage) and `REPEAT_COOLDOWN_MIN` has passed.

## Settings

All settings live in `.env`. Only the first two are required. A wrong value stops the bot at start with a message that says what is wrong.

| Setting | Default | Meaning |
|---|---|---|
| `TELEGRAM_TOKEN` | (required) | Token from @BotFather |
| `CHAT_ID` | (required) | Admin's Telegram ID |
| `EXCHANGES` | `bybit,kraken` | ccxt exchange ids, see S1 |
| `DEFAULT_EXCHANGE` | `bybit` | Used when none is typed |
| `CHECK_SECONDS` | `60` | REST round interval, at least 10 |
| `HEARTBEAT_HOUR` | `8` | Hour of the daily "Läuft" message |
| `TIMEZONE` | `Europe/Vienna` | For the heartbeat time |
| `REPEAT_COOLDOWN_MIN` | `15` | Minutes between repeat messages |
| `MAX_ALARMS_PER_USER` | `50` | 1 to 500 |
| `DB_PATH` | `kursalarm.db` | Where the SQLite file goes |

- **S1** Any id from `ccxt.exchanges` is accepted, but only Bybit and Kraken are tested.

## Run it on a server

The bot only makes outgoing connections, so no port needs to be open. A 1 GB VPS is plenty. The Docker Compose file caps it at 256 MB.

```bash
# on the server, inside the project folder
cp .env.example .env && nano .env && chmod 600 .env
docker compose up -d --build
docker compose logs -f        # expect "Application started"
```

The full guide (Telegram setup, copying the code, updates, backups) is in [documentation/deploy.md](documentation/deploy.md).

## Telemetry and the report

The bot records what it does in the same SQLite file: one row per exchange per REST round (counts, errors, duration), one row per exchange per minute for the live streams (prices, errors, reconnects), events (start, heartbeat, self-test, fired, held, joined, refused input, crash) and the feedback button answers.

```bash
PYTHONPATH=src uv run python -m kursalarm.report 7     # last 7 days
```

The report ends with suggestions, for example "many reconnects on Kraken", "alarms marked unnecessary: marks may be too close", or "someone is guessing invite codes".

## Development

```bash
uv run pytest -q          # 138 tests
uv run ruff check src tests
uv run mypy
```

The one test that must never break: `tests/test_service.py::test_core_flow_alarm_fires_exactly_once`. If that fails, people miss alarms or get them twice.

### Project layout

| File | Job |
|---|---|
| `src/kursalarm/rules.py` | Alarm kinds and state machine (pure) |
| `src/kursalarm/indicators.py` | SMA, EMA, RSI (pure) |
| `src/kursalarm/parse.py` | Command parsing, number formats (pure) |
| `src/kursalarm/schedule.py` | Next heartbeat time, DST-safe (pure) |
| `src/kursalarm/store.py` | SQLite: users, alarms, telemetry |
| `src/kursalarm/prices.py` | ccxt client per exchange |
| `src/kursalarm/streams.py` | One WebSocket task per pair |
| `src/kursalarm/service.py` | Commands, ticks, minute round |
| `src/kursalarm/__main__.py` | Telegram wiring, background loops |
| `src/kursalarm/report.py` | Telemetry report |

"Pure" means no network and no database, so these files are easy to test and reuse in another bot. `prices.py` hides ccxt behind a small `PriceSource` interface; the tests use a fake one from `tests/fakes.py`.

## What else you could build with it

The parts are small and separate, so most of these are a contained change:

- **Close the disconnect gap:** after a reconnect, fetch the 1-minute candles since the last price and check their highs and lows.
- **Perpetual futures:** allow `BTC/USDT:USDT` symbols and choose between last, mark and index price.
- **More exchanges:** Binance, OKX, Coinbase and others are one setting away in ccxt; they need testing.
- **More indicators:** MACD, Bollinger Bands or volume spikes fit next to RSI in `indicators.py`.
- **Incoming webhooks:** accept TradingView alerts over HTTP and forward them to Telegram.
- **Outgoing webhooks:** post fired alarms to Discord, Slack or your own server.
- **English chat:** the texts are in `service.py`; a language setting per user would cover it.
- **A web page:** show alarms and the report in a browser instead of the terminal.
- **Trading:** with exchange API keys, an alarm could place an order. This is a big step: it touches real money and needs much stricter testing.

## Troubleshooting

| Problem | What to check |
|---|---|
| Bot does not answer | See T1 |
| "Config error" at start | The message names the setting |
| "Pair not found" | See T2 |
| No "Läuft" in the morning | See T3 |
| Exchange warning in the chat | See T4 |

- **T1** Did you press Start in the bot? Is `CHAT_ID` your own ID? Is the process still running?
- **T2** Use the exchange's spelling: Kraken uses `BTC/USD` and `BTC/EUR`, Bybit `BTC/USDT`. The bot suggests similar pairs.
- **T3** On a server: `docker compose ps` and `docker compose logs --tail 100`.
- **T4** Usually the exchange itself is down or slow. The bot keeps trying and tells you when it is back.

## License

[MIT](LICENSE). Use it, change it, sell it, build your own bot on it. No warranty: this bot gives no financial advice, and an alarm can be late or missed (see [Current state](#current-state)).
