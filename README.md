# Klavier-Sampleinstrument – Sampling-Dirigent & Processor

Werkzeuge, um ein akustisches Klavier / einen Flügel als Sampleinstrument aufzunehmen:

1. **Sampling-Dirigent** (`pianosampler record`) – sagt groß und deutlich an, was als Nächstes zu spielen ist,
   nimmt alle Mikrofonkanäle auf, prüft die Dynamik gegen eine Kalibrierung und führt ein Manifest.
2. **Processor & Exporter** (`pianosampler process` / `export`) – trimmt, gleicht Pegel ab und erzeugt ein
   SFZ-Instrument (folgt in Schritt 4).

| Schritt | Inhalt | Stand |
|---|---|---|
| 1 | Plan & Rückfragen | ✅ |
| 2 | Konfiguration, Planerzeugung, Manifest, Dry-Run, Oberfläche (Browser), Kalibrierung | ✅ |
| 3 | Echte Aufnahme über den Zoom F8n (USB), SD-Modus, MIDI-Fußschalter, Geräteausfall | ⏳ |
| 4 | Processor + SFZ-Export, Test mit sfizz | ⏳ |

---

## Setup (macOS)

Voraussetzung: Python ≥ 3.9. Das bei macOS/Xcode mitgelieferte `python3` reicht aus.

```bash
git clone https://github.com/leanderdotmusic/KlavierSampleInstrumentSoftware.git
cd KlavierSampleInstrumentSoftware
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

Tests ausführen:

```bash
python -m pytest -q
```

## Schnellstart ohne Hardware (Dry-Run)

```bash
python -m pianosampler plan config/dryrun_small.yaml
python -m pianosampler record config/dryrun_small.yaml --dry-run
```

Die Oberfläche öffnet sich automatisch im Browser (Safari/Chrome). Mit **F** wird sie zum Vollbild.
Das Terminalfenster muss offen bleiben, dort läuft das eigentliche Programm.

Der Dry-Run simuliert ein Klavier mit 4 Mikrofonen und einen Spieler, der die gewünschte Dynamik nicht immer
trifft. Standardmäßig läuft er in 3-facher Geschwindigkeit (`--speed 1` = Echtzeit).
Empfohlener Ablauf zum Ausprobieren:

1. **N** – Raumton messen (5 s Ruhe)
2. **K** – Kalibrierung: Pro Layer werden ein paar Anschläge gemessen. **Leertaste** startet jeden einzelnen.
3. **Leertaste** – Aufnahme starten. Der simulierte Spieler „spielt“ dann automatisch.

Kompletter Durchlauf ohne Oberfläche (schneller als Echtzeit, praktisch zum Prüfen von Manifest und Dateien):

```bash
python -m pianosampler record config/dryrun_small.yaml --dry-run --auto
```

Die Session landet in `./sessions/DryRunDemo/`.

## Projekt einrichten (Assistent)

```bash
python -m pianosampler setup meinfluegel.yaml
```

Im Browser öffnet sich ein Formular mit allen wichtigen Einstellungen:
- **Projekt:** Name, Ausgabeordner
- **Tonumfang:** tiefste und höchste Note, Abstand (jede Taste, Ganzton, kleine Terz, große Terz, Quarte,
  Quinte, Oktave) oder eine eigene Notenliste
- **Dynamik:** Anzahl Velocity-Stufen (1–16) mit Bezeichnungen. Die Velocity-Aufteilung wird direkt angezeigt
- **Artikulationen:** ohne Pedal / mit Pedal / Release, jeweils an/aus, Anzahl Runden, optional nur
  bestimmte Stufen
- **Notenlänge:** pro Tonlage
- **Audio:** Aufnahmeweg, Samplerate, Kanäle → Mikrofonnamen, Referenz-Mikros
- **Reihenfolge, Kalibrierung, Ansage:** Stimme, Lautstärke, Tempo

Rechts zeigt eine **Live-Vorschau** Takes, geschätzte Dauer, Speicherbedarf und die gesampelten Noten. Ungültige
Eingaben (z. B. höchste Note unter der tiefsten) werden sofort gemeldet.

Mit **Speichern** landet alles in der YAML-Datei. **Speichern & Dry-Run starten** öffnet direkt den Dirigenten.
Ist die Datei schon vorhanden, wird sie zum Bearbeiten geladen. Gibt es zu dem Projekt schon Aufnahmen, lassen
sich nur noch Dinge ändern, die die vorhandenen Dateien nicht ungültig machen (z. B. Runden, Tonumfang,
Reihenfolge). Projektname, Samplerate, Mikrofone und Stufenanzahl sind dann gesperrt.

Die YAML-Datei kann weiterhin auch von Hand bearbeitet werden. Alle Optionen, auch die fortgeschrittenen wie die
Stille-Erkennung, sind in [`config/example.yaml`](config/example.yaml) kommentiert.

Plan auf der Kommandozeile ansehen:

```bash
python -m pianosampler plan meinfluegel.yaml --list
```

### Vorschlag für Pedal- und Release-Takes (Default)

| Artikulation | Layer | Round Robins | Begründung |
|---|---|---|---|
| ohne Pedal (`pedOff`) | 8 | 3 | Hauptklang, Wiederholungen fallen hier am stärksten auf |
| mit Pedal (`pedOn`) | 8 | 2 | Alle 8 Layer, damit das Umschalten per CC64 keinen Dynamiksprung erzeugt. Die Resonanz verdeckt Wiederholungen, daher reichen 2 RR. Spart ~1/3 Zeit |
| Release | 3 (nach pp / mf / ff) | 1 | Dämpfergeräusch hängt nur grob von der Dynamik ab |

Bei voller Tastatur in kleinen Terzen sind das **1290 Takes, ca. 8 Stunden** (Schätzung, inkl. 5 s Handling pro
Take). Wenn das zu viel ist, gibt es drei Stellschrauben:
- `pedOn.layers: [1, 3, 5, 7, 8]`
- `pedOn.round_robins: 1`
- `step: major_third`

## Bedienung des Dirigenten

| Taste | Funktion |
|---|---|
| **Leertaste** / **Bild↓** / **↓** | Start → (läuft) Stopp → (Ergebnis) Weiter. Je nach Zustand |
| **R** / **Bild↑** / **↑** | Letzten Take verwerfen (→ `rejected/`) und denselben Slot neu aufnehmen |
| **X** | Letzten Take als *schlecht* markieren (→ `rejected/`). Der Slot bleibt offen und kommt am Planende wieder |
| **← / B** | Zurück |
| **→ / S** | Überspringen |
| **G** | Springen zu Note (`C4`, `F#2`, `60`) oder Plan-Position (`#123`) |
| **P** | Pause (ein laufender Take wird abgebrochen) |
| **Esc** | Laufenden Take abbrechen (Teil-Dateien → `rejected/incomplete/`). In der Kalibrierung: Kalibrierung verlassen |
| **N** | Raumton messen |
| **K** | Kalibrierung starten |
| **V** | Sprachmodus wechseln: aus → nur Ton → minimal → normal → voll |
| **H** | Hell/Dunkel umschalten (hell ist bei Tageslicht besser lesbar) |
| **F** | Vollbild |
| **Q** | Beenden. Position wird gespeichert |

**Anzeige:** Notenname + MIDI-Nummer, Dynamik + Layer (z. B. `mp 4/8`), Velocity-Bereich, Pedal ja/nein,
Round Robin, Zielbereich und gemessener Pegel (✓ / zu leise / zu laut), Pegelanzeige pro Kanal mit
Clip-Warnung, Fortschritt und Restzeit. Die Restzeit passt sich nach den ersten Takes an dein tatsächliches
Tempo an. Alle Befehle gibt es auch als Buttons, praktisch auf einem Touchscreen.

**Fußschalter:** Ein Bluetooth-Blätterpedal für Noten-Apps (Page-Turner) funktioniert ohne Zusatzsoftware.
Es sendet Bild↓/Bild↑ bzw. ↓/↑, also rechts = Start/Weiter und links = Wiederholen. Das Pedal muss mit dem
Mac gekoppelt sein, und das Browserfenster muss im Vordergrund sein.

### Oberfläche: Browser (Standard) oder Terminal

Standard ist eine lokale Web-Oberfläche. Sie hat große Typografie und skaliert mit der Fenstergröße, und
das Banner zeigt den Zustand in Farbe:

| Farbe | Bedeutung |
|---|---|
| grün | spielen |
| rot | loslassen |
| gelb | zu leise / zu laut |

Die Seite ist nur auf diesem Mac erreichbar.

**iPad oder zweiter Bildschirm auf dem Notenpult:**

```bash
python -m pianosampler record meinflügel.yaml --host 0.0.0.0
```

Dann auf dem iPad (im selben WLAN) die Adresse öffnen, die im Terminal angezeigt wird. Achtung: Jedes Gerät
im selben Netz kann die Seite dann öffnen und bedienen. Das also nur im eigenen WLAN machen.

Die alte Terminal-Oberfläche gibt es weiterhin mit `--ui terminal`.

**Ablauf eines Takes:**
1. Die Ansage läuft (optional per Sprache).
2. Leertaste schaltet scharf: Das Banner zeigt **SPIELEN**.
3. Der Anschlag wird automatisch erkannt (Pegelsprung). Der Pre-Roll-Puffer (1 s) sorgt dafür, dass der
   Anschlag nie fehlt, auch wenn du schon vor der Leertaste spielst.
4. Die Aufnahme endet, wenn der Ton im Rauschboden verschwindet (Schwelle = Raumton + 6 dB), oder bei der
   Maximallänge.
5. Danach zeigt das Banner **OK** und es geht automatisch weiter. Bei **ZU LEISE**, **ZU LAUT** oder **CLIP**
   wartet das Programm: R wiederholt, Leertaste behält den Take.

**Release-Takes:** Anschlagen, halten, bei **LOSLASSEN** (rotes Banner) die Taste loslassen. Das Signal ist
bewusst nur optisch, damit keine Ansage im Mikrofon landet.

**Sprachausgabe:** Damit sie über 8 Stunden nicht anstrengt, sagt sie standardmäßig (`speech.mode: normal`)
nur, was sich ändert: neue Note („Cis 3“), Pedalwechsel („mit Pedal“) und neue Dynamik („mezzopiano“). Bei der
nächsten Runde im selben Layer gibt es statt einer Ansage nur einen leisen Ton (`chime_when_silent`). Gesprochen
wird nur *vor* dem Scharfschalten, nie während einer Aufnahme.

| Modus | Was gesagt wird |
|---|---|
| `off` | nichts |
| `chime` | nur ein leiser Ton, sobald der nächste Take bereit ist |
| `minimal` | Note + Pedalwechsel |
| `normal` | zusätzlich Dynamik bei Layerwechsel (Standard) |
| `full` | alles inkl. Runde |

Lautstärke (`volume`) und Tempo (`rate`) sind einstellbar. Mit **V** wechselst du den Modus während der
Session. Warnungen wie „zu laut“ werden nur angezeigt, gesprochen nur mit `speak_warnings: true`.

**Bessere Stimme:** Die Standardstimme von macOS klingt recht mechanisch. Viel angenehmer sind die
kostenlosen „Premium“-Stimmen:
1. *Systemeinstellungen → Bedienungshilfen → Gesprochene Inhalte → Systemstimme → Stimmen verwalten …*
2. Unter Deutsch **Petra (Premium)** laden (Standardstimme des Programms; Alternative: Anna).

Das Programm nimmt automatisch die Premium-Variante der eingestellten Stimme, wenn sie installiert ist.
Stimmen auflisten und probehören:

```bash
python -m pianosampler voices
```

```bash
python -m pianosampler voices --try "Petra"
```

## Dynamik-Kalibrierung

Mit **K** spielst du an jeder Stütznote (Default A1, C4, C6) jeden Layer 3-mal. Der Median pro Layer ist der
Mittelpunkt, die Grenzen liegen jeweils mittig zwischen den Nachbar-Layern. Für Noten zwischen den Stütznoten
wird linear interpoliert. Gemessen wird der Peak, wahlweise der RMS der ersten 200 ms, an den
`reference_mics` (Nahmikrofone). Sind zwei Layer nicht klar unterscheidbar, erscheint eine Warnung. Ergebnis:
`calibration.json`.

## Ordnerstruktur einer Session

```
<output_dir>/<project>/
  manifest.json            alle Takes (atomar nach jedem Take geschrieben) + .bak
  session_config.yaml      Kopie der verwendeten Konfiguration
  calibration.json
  noise/                   Raumton-Messungen
  calibration/<mic>/       Kalibrier-Anschläge
  raw/<mic>/<pedOff|pedOn|release>/Piano_C3_n048_v04_rr2_pedOff_closeL.wav
  rejected/<mic>/<art>/    verworfene + schlechte Takes (werden nie gelöscht)
  rejected/incomplete/     Teil-Dateien abgebrochener Takes
  rejected/orphans/        Dateien ohne Manifest-Eintrag (nach Absturz)
```

Jede Datei ist mono, WAV, 24 Bit, mit der Samplerate aus der Konfiguration. Ein Manifest-Eintrag enthält:
- Note, MIDI-Nummer, Artikulation/Pedal, Layer, Dynamik, Velocity-Bereich, Round Robin
- Dateipfade pro Mikrofon, Zeitstempel und Anschlagposition
- Peak, RMS und Attack-RMS pro Mikrofon, Clipping
- Zielbereich und Bewertung
- Status `ok` / `rejected` / `bad`

## Robustheit

- **Resume:** Einfach denselben Befehl erneut starten. Die Session macht an der letzten Position weiter.
  Erledigt ist, was einen `ok`-Take hat.
- **Atomare Dateien:** Ein Take wird erst als `*.partial.wav` geschrieben und nach dem Abschluss umbenannt. Das
  Manifest wird über Temp-Datei + `fsync` + `os.replace` geschrieben, eine `.bak` bleibt erhalten.
- **Absturz/Stromausfall mitten im Take:** Beim Neustart landen Teil-Dateien in `rejected/incomplete/` und
  verwaiste Dateien in `rejected/orphans/`. Takes mit fehlenden Dateien werden neu aufgenommen.
- **Festplatte:** Vor jedem Take wird der freie Platz geprüft (`min_free_disk_gb`). Ist die Platte während
  eines Takes voll, wird der Take abgebrochen und eine Fehlermeldung angezeigt.
- **Geänderte Konfiguration:** Ändern sich Projektname, Samplerate, Mics, Layeranzahl oder Dateischema bei
  einer bestehenden Session, verweigert das Tool den Start. `--force` setzt sie trotzdem fort.

## Zoom F8n

| USB-Modus | Kanäle | Samplerate | SD-Aufnahme parallel |
|---|---|---|---|
| Audio-Interface mit Aufnahme | 10 rein (8 + L/R) / 4 raus | 44,1 / 48 kHz | ja |
| Multitrack | 8 rein / 4 raus | 44,1 / 48 kHz (96 kHz laut Händlerangaben, nicht im Zoom-Datenblatt) | nein |

Standard ist **„Audio-Interface mit Aufnahme“ bei 48 kHz / 24 Bit**: Das Tool nimmt über USB auf, und der F8n
schreibt parallel eine Sicherung auf SD. Am Mac ist kein Treiber nötig. Details zur Einrichtung folgen mit
Schritt 3.
