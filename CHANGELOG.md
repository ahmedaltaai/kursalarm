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
