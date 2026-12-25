# AURA — Dein Song. In Bestform.

AURA ist eine lokale Musik-App: Du gibst einen Songtitel, Künstler oder YouTube-Link ein.
Die App sucht passende Treffer, bewertet sie und lädt die beste Audiospur in deinem Wunschformat herunter.

## Starten

**Windows:** Doppelklick auf `AURA starten.bat`. Die App installiert fehlende Abhängigkeiten, startet den Server und öffnet den Browser.

**Manuell (alle Systeme):**

```bash
python -m pip install -r requirements.txt
python app.py
```

Dann `http://127.0.0.1:5000` im Browser öffnen.

Voraussetzungen: Python 3.10 oder neuer und eine Internetverbindung. FFmpeg kommt automatisch mit (über `imageio-ffmpeg`).

**Docker / Server:**

```bash
docker compose up -d --build
```

Dann `http://<server-ip>:5077` im Browser öffnen. Der Container nutzt Gunicorn (1 Worker, 16 Threads), bringt Node für YouTube und FFmpeg mit und speichert Downloads im Volume `aura_downloads`. Liegt eine `cookies.txt` neben `docker-compose.yml`, liest AURA sie automatisch.

**GitHub Codespace:** Auf GitHub im Repo **Code → Codespaces → Create codespace on main** wählen. Die Abhängigkeiten werden automatisch installiert und AURA startet auf Port 5000; der Browser öffnet die App von selbst. Fehlt YouTube der Login, `cookies.txt` in den Projektordner im Codespace legen und neu starten.

## Funktionen

- Suche nach Titel, Künstler oder direktem YouTube-Link
- Schlaue Trefferbewertung: offizielle Audioquellen und Artist-Kanäle werden bevorzugt, Karaoke, Covers, Reactions usw. werden abgewertet
- Formate: MP3 (128–320 kbps), WAV (PCM 16 Bit), FLAC, M4A (AAC 128–256 kbps) und Original (Opus/AAC ohne Neucodierung)
- Live-Fortschritt mit Geschwindigkeit und Restzeit
- Cover und Tags werden in MP3, FLAC und M4A eingebettet
- Vorschau-Player in der Download-Leiste
- Hörprobe direkt in der Trefferkarte, vor dem Download
- Automatische Wiederholung, falls YouTube einen Download kurzzeitig blockiert
- DJ-Analyse: BPM (Tempo), Tonart in Camelot-Schreibweise (z. B. 12A, 4B) und Genre-Schätzung
- Mix-Vorschläge: ähnliche Songs mit passender Tonart und ähnlichem Tempo, inklusive Begründung und Direkt-Download in jedem Format
- Eigene Seite pro Song unter `/song/<video_id>`: Cover oder Titel mit der mittleren Maustaste anklicken und der Song öffnet sich in einem neuen Tab (mit Analyse, Mix-Vorschlägen und Format-Auswahl)
- Mix-Playlist: Ausgehend von einem Song eine Playlist mit wählbarer Länge (2–25 Lieder) bauen, bei der jedes Lied harmonisch und vom Tempo her zum vorherigen passt. Die ganze Playlist lässt sich in einem Format als ZIP herunterladen (inklusive `Playlist.m3u`).

## Cookies (wenn YouTube blockiert)

YouTube verlangt manchmal einen Login-Nachweis („Sign in to confirm you're not a bot“).
AURA nutzt dann automatisch deine YouTube-Cookies aus Firefox:

1. Öffne youtube.com in Firefox und melde dich an.
2. Versuche es in AURA noch einmal. Ein Neustart ist nicht nötig.

AURA liest die Firefox-Cookies erst, wenn dort youtube.com-Cookies vorhanden sind.
Die Cookies von Chrome, Edge, Brave, Vivaldi und Opera kann AURA nicht lesen:
Diese Browser sperren die Cookie-Datei und verschlüsseln sie auf aktuellen Windows-Versionen.

Wenn du Chrome oder Edge nutzt: Exportiere die YouTube-Cookies mit einer Browser-Erweiterung
als `cookies.txt` (Netscape-Format) und lege die Datei in den Projektordner neben `app.py`.
Mit `AURA_COOKIES_FROM_BROWSER=firefox` wählst du Firefox fest,
mit `AURA_COOKIES=/pfad/zu/cookies.txt` eine Datei an anderer Stelle.

## Wo landen die Dateien?

Im Ordner `downloads/` neben `app.py`.

## Qualität

Die besten Audiospuren auf YouTube liegen meist bei 128–160 kbps (Opus oder AAC).
MP3 mit 320 kbps ist maximal kompatibel, enthält aber nicht mehr Klangdetails als die Quelle.
WAV und FLAC verpacken die Quelle verlustfrei. „Original“ behält die Quelle unverändert und ist damit die beste Wahl für maximale Qualität.

## Gut zu wissen

- Die App läuft nur lokal auf deinem Rechner (`127.0.0.1`).
- Downloads werden im Arbeitsspeicher verwaltet. Nach einem Neustart des Servers sind alte Download-Links nicht mehr gültig; die Dateien bleiben aber in `downloads/`.
- Lade nur Inhalte, für die du die nötigen Rechte hast. Nutze die App für den persönlichen Gebrauch.

## Technik

- Python + Flask (Webserver und Oberfläche)
- yt-dlp (Suche und Audioquelle)
- FFmpeg über `imageio-ffmpeg` (Umwandlung und Cover)
- NumPy (BPM- und Tonart-Analyse)
- Vanilla HTML, CSS und JavaScript (kein Build-Schritt)
