# Kursalarm

**Ein Telegram-Bot, der dir schreibt, sobald ein Kryptokurs deine Marke erreicht.**

Du tippst im Telegram-Chat `/alarm BTC/USDT ueber 100000`. Sobald Bitcoin auf Bybit 100.000 USDT erreicht, bekommst du innerhalb von etwa einer Sekunde eine Nachricht. Neben festen Marken kann der Bot auch gleitende Durchschnitte und den RSI überwachen. Er meldet sich auch, wenn ein Kurs plötzlich um einige Prozent fällt oder steigt. Er ist für eine kleine Gruppe eingeladener Personen gedacht, und jede Person hat ihre eigenen Alarme.

Der Bot liest nur öffentliche Kurse. Er handelt nie und braucht keine API-Schlüssel der Börse, an dein Geld kommt er also nicht heran.

![Lizenz: MIT](https://img.shields.io/badge/Lizenz-MIT-green) ![Python 3.12](https://img.shields.io/badge/Python-3.12-blue) ![Tests: 138](https://img.shields.io/badge/Tests-138%20bestanden-brightgreen)

---

## Inhalt

1. [Was der Bot kann](#was-der-bot-kann)
2. [Aktueller Stand](#aktueller-stand)
3. [So funktioniert es](#so-funktioniert-es)
4. [Schnellstart für Anfänger](#schnellstart-für-anfänger)
5. [Befehle](#befehle)
6. [Einstellungen](#einstellungen)
7. [Auf einem Server betreiben](#auf-einem-server-betreiben)
8. [Telemetrie und Bericht](#telemetrie-und-bericht)
9. [Entwicklung](#entwicklung)
10. [Was man noch daraus bauen kann](#was-man-noch-daraus-bauen-kann)
11. [Fehlerbehebung](#fehlerbehebung)
12. [Lizenz](#lizenz)

---

## Was der Bot kann

| Alarmart | Beispiel |
|---|---|
| Kursmarke | `/alarm BTC/USDT ueber 100000` |
| Gleitender Durchschnitt | `/alarm BTC/USDT unter ma200 4h` |
| RSI-Wert | `/alarm BTC/USDT rsi 1h unter 30` |
| Bewegung in Prozent | `/alarm ETH/USDT minus 5% 1h` |

Ein normaler Alarm meldet sich einmal und ist dann erledigt. Mit `wiederholen` wird er wieder scharf, sobald der Kurs zurückgelaufen und eine Wartezeit vorbei ist.

Hängst du `# nachkaufen?` an einen Alarm, steht diese Notiz in der Liste und in der Alarmnachricht.

`/pause 2h` hält alle Alarme der nächsten zwei Stunden zurück. Danach schickt der Bot sie nach, jeweils mit der Uhrzeit, zu der sie ausgelöst haben.

Der Admin erstellt Einladungslinks, die nur einmal funktionieren. Wer beitritt, bekommt eigene Alarme. Fremde, die den Bot finden, ignoriert er.

Unter jeder Alarmnachricht stehen die Knöpfe „Hilfreich“ und „Unnötig“. Die Antworten landen im Bericht, so siehst du, welche Alarme nur stören.

Der Bot überwacht sich selbst. Jeden Morgen schickt er „Läuft“ mit den Zahlen des Tages und einem Selbsttest. Antwortet eine Börse nicht mehr, warnt er, und er meldet sich wieder, sobald sie erreichbar ist.

## Aktueller Stand

Version 0.1.0. Der Bot läuft im Alltag auf einem kleinen VPS (1 GB RAM, Spitze etwa 150 MB).

### Was funktioniert

Getestet sind Bybit und Kraken mit Spot-Paaren wie `BTC/USDT` oder `ETH/EUR`. Live-Kurse kommen über WebSocket, dazu läuft jede Minute eine REST-Abfrage als Absicherung. Alle vier Alarmarten funktionieren, ebenso alles aus dem Abschnitt oben. Die 138 automatischen Tests enthalten auch eine Modellprüfung der Alarm-Zustände.

### Grenzen

Der Bot kennt nur Spot. Perpetual Futures (in ccxt `BTC/USDT:USDT`) sind weder eingebaut noch getestet.

Alarme nutzen den Last Price, also den Preis des letzten Trades aus dem Ticker. Mark- und Indexpreise nutzt der Bot nicht.

Der Bot hört auf `watch_ticker`, nicht auf `watch_trades`. Er sieht also nicht jeden einzelnen Trade, sondern den Kurs bei jedem Ticker-Update der Börse.

Bei einem Verbindungsabbruch gibt es eine Lücke. Berührt der Kurs deine Marke nur kurz, während der WebSocket weg ist, löst der Alarm nicht aus. Der Bot verbindet sich nach 1 bis 60 Sekunden neu und prüft jede Minute per REST. In die Hochs und Tiefs der Kerzen schaut er aber noch nicht zurück.

In `EXCHANGES` ist jede Börse erlaubt, die ccxt kennt. Getestet sind nur Bybit und Kraken.

## So funktioniert es

```mermaid
flowchart LR
    EX["Bybit / Kraken"] -- "WebSocket: Live-Ticker" --> ST["streams.py<br/>eine Aufgabe pro Paar"]
    EX -- "REST jede Minute:<br/>Kurse + Kerzen" --> SV["service.py<br/>Alarmlogik"]
    ST --> SV
    SV --> RU["rules.py<br/>scharf / abkühlen"]
    SV <--> DB[("SQLite<br/>Alarme + Telemetrie")]
    SV --> TG["Telegram"]
    TG -- "Befehle" --> SV
```

1. Kurse kommen auf zwei Wegen. Für jedes Paar, das jemand beobachtet, hält der Bot einen WebSocket offen und bekommt jeden neuen Kurs, den die Börse schickt. Zusätzlich fragt er jede Minute alle Börsen per REST ab. Ist der Live-Kurs älter als 90 Sekunden, nimmt er den REST-Kurs. Bricht der WebSocket ab, versucht er es nach 1, 2, 4 … bis höchstens 60 Sekunden erneut.
2. Jeder Kurs wird mit den Alarmen verglichen. Bis auf den RSI prüft der Bot alle Alarmarten bei jedem Live-Kurs, kurze Ausschläge zählen also. Der RSI wird einmal pro Minute geprüft. Indikatoren rechnet der Bot aus den Kerzen der Börse, die laufende Kerze mit dem Live-Kurs.
3. Ist eine Bedingung erfüllt, schickt der Bot die Nachricht. Ist Telegram nicht erreichbar, hebt er sie auf und versucht es jede Minute erneut, bis sie ankommt.
4. Nutzer, Einladungen, Alarme und Telemetrie liegen in einer einzigen SQLite-Datei. Alarme überstehen deshalb einen Neustart.

Die Kurse kommen über die Bibliothek [ccxt](https://github.com/ccxt/ccxt) (MIT). Ihr Teil `ccxt.pro` liefert die WebSocket-Streams und ist im kostenlosen Paket enthalten.

## Schnellstart für Anfänger

Du brauchst:
- ein Telegram-Konto,
- einen Computer mit [Git](https://git-scm.com/downloads) und [uv](https://docs.astral.sh/uv/getting-started/installation/) (uv installiert das passende Python selbst),
- etwa 15 Minuten.

### 1. Bot in Telegram anlegen

1. Öffne Telegram und schreib an **@BotFather**.
2. Schick `/newbot`, wähle einen Namen und einen Benutzernamen, der auf `bot` endet.
3. BotFather antwortet mit einem **Token** wie `1234567890:AA...`. Halte ihn geheim: Wer ihn hat, kann als dein Bot schreiben.
4. Schreib an **@userinfobot**. Er antwortet mit deiner **ID** (eine Zahl). Mit dieser Zahl bist du der Admin.
5. Öffne deinen neuen Bot und drück **Start**. Telegram-Bots können dir nicht als Erste schreiben.

### 2. Herunterladen und einrichten

```bash
git clone https://github.com/ahmedaltaai/kursalarm.git
cd kursalarm
uv sync --python 3.12
cp .env.example .env
```

Öffne `.env` in einem Texteditor und trag zwei Zeilen ein:

```
TELEGRAM_TOKEN=1234567890:AA...   # von BotFather
CHAT_ID=123456789                 # von userinfobot
```

### 3. Starten

```bash
PYTHONPATH=src uv run python -m kursalarm
```

Nach ein paar Sekunden schreibt dein Bot „Bot gestartet. Bybit und Kraken antworten.“ Probier es aus:

```
/alarm BTC/USDT ueber 1000000
/liste
```

Der Bot läuft, solange das Terminal offen ist. Mit `Ctrl+C` stoppst du ihn. Soll er Tag und Nacht laufen, gehört er auf einen Server: siehe [Auf einem Server betreiben](#auf-einem-server-betreiben).

### 4. Andere einladen (optional)

Schick `/einladen` an deinen Bot. Er antwortet mit einem Link, der einmal und 7 Tage lang funktioniert. Schick ihn einer Freundin oder einem Freund: Link öffnen, Start drücken, fertig.

## Befehle

```
/alarm BTC/USDT ueber 100000              Kursmarke
/alarm BTC/USDT unter ma200 4h            Kurs kreuzt gleitenden Durchschnitt (auch ema50)
/alarm BTC/USDT rsi 1h unter 30           RSI-Wert (rsi7, rsi14 …; Standard 14 und 1h)
/alarm ETH/USDT minus 5% 1h               Bewegung in 5m 15m 30m 1h 4h 24h

Optionen nach der Bedingung, in beliebiger Reihenfolge:
  bybit | kraken                          Börse (Standard: DEFAULT_EXCHANGE)
  wiederholen                             wird nach dem Auslösen wieder scharf
  # Notiz                                 steht in der Liste und in der Nachricht

/liste   /loeschen 2   /notiz 2 Text   /pause 2h   /weiter   /status   /hilfe
Admin:   /einladen   /nutzer   /entfernen 2
```

| Befehl | Was er macht |
|---|---|
| `/liste` | Zeigt deine Alarme mit Nummer |
| `/loeschen 2` | Löscht Alarm 2 |
| `/notiz 2 Text` | Ändert die Notiz von Alarm 2 |
| `/pause 2h` | Hält Alarme 2 Stunden zurück |
| `/weiter` | Beendet die Pause früher |
| `/status` | Läuft der Bot? |
| `/hilfe` | Hilfe mit Beispielen |
| `/einladen` | Admin: neuer Einladungslink |
| `/nutzer` | Admin: Liste der Nutzer |
| `/entfernen 2` | Admin: entfernt Nutzer 2 |

Gut zu wissen:
- Ein Alarm, dessen Bedingung schon erfüllt ist, wird abgelehnt. Der Bot nennt dir dann den aktuellen Wert.
- Tippst du ein Paar, das es nicht gibt, schlägt der Bot ähnliche vor (zum Beispiel `BTC/USD` und `BTC/EUR` auf Kraken).
- Zahlen gehen im deutschen und im englischen Format: `100000`, `100.000`, `1,5`.
- Ein wiederholender Alarm wird wieder scharf, sobald der Wert zurückgelaufen ist (Kurs und Durchschnitt 0,5 %, RSI 3 Punkte, Bewegungen die Hälfte des Prozentwerts) und `REPEAT_COOLDOWN_MIN` vorbei ist.

## Einstellungen

Alle Einstellungen stehen in `.env`. Nur die ersten beiden sind Pflicht. Ein falscher Wert stoppt den Bot beim Start mit einer Meldung, was nicht stimmt.

| Einstellung | Standard | Bedeutung |
|---|---|---|
| `TELEGRAM_TOKEN` | (Pflicht) | Token von @BotFather |
| `CHAT_ID` | (Pflicht) | Telegram-ID des Admins |
| `EXCHANGES` | `bybit,kraken` | ccxt-Börsen-IDs, siehe E1 |
| `DEFAULT_EXCHANGE` | `bybit` | Wenn keine Börse angegeben ist |
| `CHECK_SECONDS` | `60` | Abstand der REST-Runde, mind. 10 |
| `HEARTBEAT_HOUR` | `8` | Stunde der „Läuft“-Nachricht |
| `TIMEZONE` | `Europe/Vienna` | Für die Uhrzeit der „Läuft“-Nachricht |
| `REPEAT_COOLDOWN_MIN` | `15` | Minuten zwischen Wiederholungen |
| `MAX_ALARMS_PER_USER` | `50` | 1 bis 500 |
| `DB_PATH` | `kursalarm.db` | Ort der SQLite-Datei |

- **E1** Jede ID aus `ccxt.exchanges` wird angenommen, getestet sind aber nur Bybit und Kraken.

## Auf einem Server betreiben

Der Bot baut nur ausgehende Verbindungen auf, es muss also kein Port offen sein. Ein VPS mit 1 GB RAM reicht. Die Docker-Compose-Datei begrenzt ihn auf 256 MB.

```bash
# auf dem Server, im Projektordner
cp .env.example .env && nano .env && chmod 600 .env
docker compose up -d --build
docker compose logs -f        # erwartet: "Application started"
```

Die vollständige Anleitung (Telegram einrichten, Code kopieren, Updates, Backups) steht in [documentation/deploy.md](documentation/deploy.md).

## Telemetrie und Bericht

Der Bot schreibt in dieselbe SQLite-Datei, was er tut: pro Börse und REST-Runde eine Zeile (Anzahl, Fehler, Dauer), pro Börse und Minute eine Zeile für die Live-Streams (Kurse, Fehler, Neuverbindungen), Ereignisse (Start, „Läuft“, Selbsttest, ausgelöst, zurückgehalten, beigetreten, abgelehnte Eingabe, Absturz) und die Antworten der Feedback-Knöpfe.

```bash
PYTHONPATH=src uv run python -m kursalarm.report 7     # letzte 7 Tage
```

Am Ende des Berichts stehen Vorschläge, zum Beispiel „viele Neuverbindungen bei Kraken“, „viele Alarme als unnötig markiert: Marken liegen vielleicht zu nah“ oder „jemand rät Einladungscodes“.

## Entwicklung

```bash
uv run pytest -q          # 138 Tests
uv run ruff check src tests
uv run mypy
```

Dieser eine Test darf nie kaputtgehen: `tests/test_service.py::test_core_flow_alarm_fires_exactly_once`. Schlägt er fehl, verpassen Leute Alarme oder bekommen sie doppelt.

### Aufbau des Projekts

| Datei | Aufgabe |
|---|---|
| `src/kursalarm/rules.py` | Alarmarten und Zustände (rein) |
| `src/kursalarm/indicators.py` | SMA, EMA, RSI (rein) |
| `src/kursalarm/parse.py` | Befehle lesen, Zahlenformate (rein) |
| `src/kursalarm/schedule.py` | Nächste „Läuft“-Zeit, Sommerzeit (rein) |
| `src/kursalarm/store.py` | SQLite: Nutzer, Alarme, Telemetrie |
| `src/kursalarm/prices.py` | ccxt-Client pro Börse |
| `src/kursalarm/streams.py` | Eine WebSocket-Aufgabe pro Paar |
| `src/kursalarm/service.py` | Befehle, Live-Kurse, Minutenrunde |
| `src/kursalarm/__main__.py` | Telegram-Anbindung, Hintergrundschleifen |
| `src/kursalarm/report.py` | Telemetrie-Bericht |

„Rein“ heißt: kein Netzwerk und keine Datenbank. Diese Dateien lassen sich leicht testen und in einem anderen Bot wiederverwenden. `prices.py` versteckt ccxt hinter einer kleinen Schnittstelle namens `PriceSource`. Die Tests nutzen eine Attrappe davon aus `tests/fakes.py`.

## Was man noch daraus bauen kann

Die Teile sind klein und voneinander getrennt, die meisten Ideen sind deshalb überschaubare Änderungen:

| Idee | Kurz |
|---|---|
| Lücke bei Abbruch schließen | Siehe I1 |
| Perpetual Futures | Siehe I2 |
| Weitere Börsen | Siehe I3 |
| Weitere Indikatoren | Siehe I4 |
| Eingehende Webhooks | TradingView-Alerts per HTTP annehmen |
| Ausgehende Webhooks | Alarme an Discord oder eigenen Server |
| Englischer Chat | Siehe I5 |
| Webseite | Alarme und Bericht im Browser |
| Handeln | Siehe I6 |

- **I1** Nach einem Neuverbinden die 1-Minuten-Kerzen seit dem letzten Kurs holen und deren Hochs und Tiefs prüfen.
- **I2** Symbole wie `BTC/USDT:USDT` zulassen und zwischen Last-, Mark- und Indexpreis wählen.
- **I3** Binance oder OKX sind in ccxt nur eine Einstellung entfernt, müssen aber getestet werden.
- **I4** MACD oder Bollinger-Bänder passen neben den RSI in `indicators.py`.
- **I5** Die Texte stehen in `service.py`. Eine Spracheinstellung pro Nutzer würde reichen.
- **I6** Mit API-Schlüsseln der Börse könnte ein Alarm eine Order auslösen. Das ist ein großer Schritt, denn es geht um echtes Geld und braucht viel strengere Tests.

## Fehlerbehebung

| Problem | Was prüfen |
|---|---|
| Bot antwortet nicht | Siehe F1 |
| „Config error“ beim Start | Die Meldung nennt die Einstellung |
| Paar nicht gefunden | Siehe F2 |
| Morgens kein „Läuft“ | Siehe F3 |
| Börsenwarnung im Chat | Siehe F4 |

- **F1** Hast du im Bot auf Start gedrückt? Ist `CHAT_ID` deine eigene ID? Läuft der Prozess noch?
- **F2** Schreib das Paar so wie die Börse: Kraken nutzt `BTC/USD` und `BTC/EUR`, Bybit `BTC/USDT`. Der Bot schlägt ähnliche Paare vor.
- **F3** Auf einem Server: `docker compose ps` und `docker compose logs --tail 100`.
- **F4** Meist ist die Börse selbst gestört oder langsam. Der Bot versucht es weiter und meldet sich, sobald sie wieder antwortet.

## Lizenz

[MIT](LICENSE). Du darfst alles damit machen, auch einen eigenen Bot darauf bauen und ihn verkaufen. Ohne Gewähr: Der Bot ist keine Finanzberatung, und ein Alarm kann zu spät kommen oder ausbleiben (siehe [Aktueller Stand](#aktueller-stand)).
