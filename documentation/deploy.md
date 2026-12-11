# Deploy on a VPS (Docker)

Tested target: Hetzner, 1 GB RAM, Ubuntu 24.04, Docker with Compose. The bot peaked at 151 MB in a live test there with WebSocket streams on both exchanges. Compose caps it at 256 MB, so it can't starve other services. Only outgoing connections are used; no port needs to be open.

## 1. Telegram

1. In Telegram, write to `@BotFather`, send `/newbot`, and copy the token.
2. The admin (the person who invites the others) writes to `@userinfobot` and sends back their numeric ID. That is `CHAT_ID`.
3. The admin opens the new bot once and presses Start. Telegram bots can't write first.
4. Optional: `/setcommands` at `@BotFather` with this list, so the commands show as a menu:

```
alarm - Alarm setzen, Beispiele: /hilfe
liste - Deine Alarme
loeschen - Alarm löschen: /loeschen 2
notiz - Notiz ändern: /notiz 2 Text
pause - Pause: /pause 2h
weiter - Pause beenden
status - Läuft der Bot?
hilfe - Hilfe und Beispiele
einladen - Admin: Einladungslink
nutzer - Admin: Nutzerliste
entfernen - Admin: Nutzer entfernen
```

Everyone else joins through a link from `/einladen`: they open it and press Start.

## 2. Copy and build

From your computer:

```
rsync -a --exclude .venv --exclude .git --exclude docs --exclude '*.db*' ./ root@SERVER:/opt/kursalarm/
ssh root@SERVER
cd /opt/kursalarm
cp .env.example .env
nano .env          # TELEGRAM_TOKEN and CHAT_ID
chmod 600 .env
docker compose up -d --build
docker compose logs -f     # expect "Application started"
```

The chat gets "Bot gestartet. Bybit und Kraken antworten." within a few seconds.

## 3. Everyday

| Task | Command (in /opt/kursalarm) |
|---|---|
| Logs | `docker compose logs --tail 100` |
| Telemetry report | see R1 |
| Restart | `docker compose restart` |
| Update after a code change | rsync again, then see R2 |
| Backup | see R3 |

- **R1** `docker compose exec kursalarm python -m kursalarm.report 7`
- **R2** `docker compose up -d --build`
- **R3** `docker compose exec kursalarm python -c "import sqlite3; sqlite3.connect('/data/kursalarm.db').backup(sqlite3.connect('/data/backup.db'))"` then `docker compose cp kursalarm:/data/backup.db .`

## Notes

- Alarms live in the Docker volume `kursalarm_kursalarm-data`. Rebuilding keeps them; `docker compose down -v` deletes them.
- `restart: unless-stopped` brings the bot back after a crash or reboot. If the morning "Läuft" doesn't arrive, check `docker compose ps`.
- The token sits only in `.env` on the server (mode 600). If it leaks, use `/revoke` at `@BotFather` and put the new token in `.env`.
