# Changelog

## [Unreleased]

### Added
- Telegram bot with `/alarm`, `/liste`, `/loeschen`, `/status`, `/hilfe` (German).
- Prices from Bybit and Kraken through ccxt public endpoints; one check per minute.
- Alarms fire once on crossing; marks already passed are refused; unknown pairs get suggestions.
- Alarms and telemetry in one SQLite file; alarms survive restarts.
- Daily "Läuft" message with counts and a self-test (BTC/USDT from every exchange, within 2 %).
- Exchange outage message after 3 rounds with no prices, and a recovery message; a separate notice for a single pair that stops returning prices.
- Fired alarms are resent until Telegram accepts them, even if the price moves back.
- Settings are checked at start (exchange ids, default exchange, hour, interval, time zone).
- "Hilfreich / Unnötig" buttons under fired alarms; `python -m kursalarm.report` with suggestions.
- Docker image (non-root, hash-locked dependencies) and Compose file with a 256 MB memory cap.
- Live prices over WebSocket (ccxt.pro `watch_ticker`): price, MA and move alarms fire within about a second and catch short spikes; the REST minute round stays as safety net.
- New alarm kinds: moving average crossing (`ma200`, `ema50`, timeframe), RSI level (`rsi 1h unter 30`), percentage move (`minus 5% 1h`).
- Repeating alarms (`wiederholen`): re-arm after a move back and a cooldown (`REPEAT_COOLDOWN_MIN`).
- Notes (`# Text` in `/alarm`, `/notiz 2 Text`), shown in `/liste` and in the alarm message.
- `/pause 2h` and `/weiter`: alarms during a pause are held and sent afterwards with their time.
- Several users: the admin (`CHAT_ID`) invites with `/einladen` (one-time link, 7 days), lists with `/nutzer`, removes with `/entfernen`; each person has their own alarms (`MAX_ALARMS_PER_USER`).
- Telemetry for live streams (prices, errors, reconnects per minute) and report suggestions for reconnects, guessed invite codes and held alarms.
- MIT license.
- README rewritten in German as a beginner guide: what the bot does, current state and limits, how it works, quick start, settings, troubleshooting and ideas for extensions.

### Changed
- `CHAT_ID` is now the admin; the heartbeat and crash messages go to the admin only.
- Outage notices go to the admin and to everyone with alarms on that exchange or pair.
