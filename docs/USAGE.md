# Bedienungsanleitung — ExifTool GUI (Web)

## Starten

### Docker / Compose (empfohlen)

1. `.env` anlegen und `PHOTOS_DIR` konfigurieren:

   ```bash
   cp .env.example .env
   # PHOTOS_DIR auf dein Foto-Verzeichnis setzen
   ```

2. Stack starten:

   ```bash
   docker compose up --build -d
   ```

3. Weboberfläche aufrufen:

   ```text
   http://<host>:8000/
   ```

### Lokale Entwicklung

Siehe [README.md → Lokale Entwicklung (Web)](../README.md#lokale-entwicklung-web).

---

## 1. Ordner & Dateien

Links befindet sich der Ordner-Browser:

| Element | Beschreibung |
|---|---|
| Breadcrumb | Zeigt den aktuellen Pfad relativ zu `PHOTOS_DIR`, Klick auf Elemente navigiert nach oben. |
| Unterordnerliste | Klick auf einen Ordner springt in diesen Ordner. |
| Dateiliste | Alle unterstützten Bilddateien im aktuellen Ordner. |

- Klick auf einen Dateinamen lädt **rechts die Vorschau** (Thumbnail + EXIF-Tabelle).
- Checkboxen in der Liste bestimmen, auf welche Dateien Änderungen angewendet werden.

---

## 2. EXIF-Vorschau & Navigation

Rechts zeigt die **EXIF-Vorschau**:

- Oben: Dateiname der aktuell ausgewählten Datei.
- Darunter: Thumbnail der Datei.
- Buttons **Links drehen / Rechts drehen** drehen JPEGs verlustfrei: Nur das EXIF-Orientierungs-Tag ändert sich, Bilddaten und übrige Metadaten bleiben gleich.
- Buttons **Vorheriges / Nächstes** wechseln zur benachbarten Datei im aktuellen Ordner.
- EXIF-Tabelle listet die wichtigsten Metadaten (Datum, GPS, Kamera, Objektiv usw.).

Nach einem Drehvorgang lädt die Seite neu, sodass Thumbnail und EXIF-Daten garantiert aktuell sind.

---

## 3. Datum ändern

Im Bereich **Metadaten bearbeiten**:

- Feld **Datum & Zeit** ist ein `datetime-local` Eingabefeld.
- Beim Tippen oder Ändern wird automatisch ein EXIF-konformer String im Format
  `YYYY:MM:DD HH:MM:SS` erzeugt und beim Schreiben verwendet.

Du kannst entweder direkt tippen oder den Browser-Datepicker verwenden.

---

## 4. GPS-Koordinaten ändern

### Direkte Eingabe

- Felder **Lat** und **Lon** akzeptieren Dezimalgrad (z.B. `48.4010`, `16.1680`).

### Karte

- Die Karte zeigt die aktuelle Position des Markers.
- Klick in die Karte setzt den Marker.
- Drag & Drop des Markers verschiebt die Position.
- Die Felder **Lat/Lon** werden bei Änderungen automatisch aktualisiert.

### Ortssuche (Nominatim)

- Im Feld **Ort suchen** kannst du z.B. eine Adresse oder einen Ortsnamen eingeben.
- Klick auf **Suchen** nutzt OpenStreetMap Nominatim, um Koordinaten zu finden.
- Bei Erfolg wird der Marker versetzt, die Karte zentriert und Lat/Lon übernommen.

> Hinweis: Die Nutzung von Nominatim unterliegt den Nutzungsbedingungen der OSMF.

---

## 5. Änderungen schreiben

Unterhalb der Metadatenfelder befindet sich der Button:

| Button | Wirkung |
|---|---|
| **Auf ausgewählte Dateien anwenden** | Schreibt Datum/GPS auf alle markierten Dateien im aktuellen Ordner. |

Ablauf:

1. Dateien in der Liste per Checkbox markieren.
2. Datum und/oder GPS-Felder ausfüllen.
3. Button klicken.
4. Status-Meldung oben (grüner Kasten) bestätigt Erfolg oder zeigt einen Fehler.

Die Dateien werden direkt überschrieben. Die alten Werte stehen im **Verlauf**.

### Verlauf und Rückgängig

- `/history` listet jede Änderung (Datum, GPS, Drehen) mit alten und neuen Werten.
- **Rückgängig machen** stellt den gesamten Vorgang wieder her. Dateien, die seither
  erneut geändert wurden, werden übersprungen und genannt.
- Die alten Werte werden gespeichert, **bevor** eine Datei geschrieben wird. Gelingt das
  nicht, bleibt die Datei unverändert.
- Der Verlauf liegt in `changes.sqlite` neben dem Index. Er ersetzt kein Backup der Fotos.

### Gesperrte Ordner

Ordner, die Immich selbst verwaltet (erkennbar an der Datei `.immich`), sind weder sichtbar
noch änderbar. Weitere Namen lassen sich über `EXCLUDE_DIRS` sperren
(Vorgabe: `@eaDir,#recycle`).

---

## 6. Lückenfinder

Über die Navigation **Lückenfinder** (oder direkt `/gaps`) findest du Dateien und Ordner, denen Metadaten fehlen – ohne 100.000 Thumbnails zu laden.

### Scan

1. **Scan starten** indexiert alle unterstützten Bilder unter `PHOTOS_DIR` (bzw. `dir1`–`dir3` im Container).
2. Der Fortschritt zeigt erledigt/gesamt und eine grobe Restzeit (ETA). **Abbrechen** stoppt den Lauf; bereits gelesene Dateien bleiben im Index.
3. Ein zweiter Scan überspringt unveränderte Dateien (`Pfad + mtime + Größe`). Schreibbarkeit wird trotzdem neu geprüft.
4. Der erste Lauf über ~100.000 Dateien dauert grob **15–60 Minuten** (NAS langsamer, SSD schneller). Rescans danach Minuten.
5. Der Index liegt **nicht** im Fotoordner, sondern unter `~/.config/exiftool-gui/gaps.sqlite` bzw. `EXIFTOOL_CONFIG_DIR` (Docker-Volume `exiftool_config`).

### Filter

| Filter | Wirkung |
|---|---|
| Lücken | Kein EXIF-Block, kein Datum, kein GPS, keine Kamera – kombinierbar (AND). |
| Pfad | Wurzel `dir1`–`dir3` und/oder Ordnerpräfix. |
| Typ | Dateiendung, z. B. `jpg`. |
| Datum | EXIF-Aufnahmedatum **oder** Dateisystem-mtime, von/bis. |
| Schreibbarkeit | alle / nur beschreibbar / nur lesen. |
| Ordner-Schwelle | Mindestanzahl oder Mindestanteil betroffener Dateien. |

### Treffer

- Ordnerbaum mit Badges wie `42/120 ohne GPS` und Schloss **nur lesen**.
- Paginierte Dateiliste (keine Thumbnail-Grid über den ganzen Bestand).
- **Im Editor** öffnet den bestehenden Editor (`/?subdir=…&selected=…`).
- Beschreibbare Dateien im **selben Ordner** können per Checkbox markiert und mit **Auswahl im Editor öffnen** übernommen werden. Read-only-Treffer haben keine Checkbox.
- **CSV exportieren** schreibt die gefilterte Liste inkl. Spalte `writable`.

### Read-only

Scan (Lesen) ist erlaubt, Schreiben nicht. Im Editor sind Apply, Drehen und Auswahl deaktiviert, sobald der Ordner nur lesbar ist. `/apply` und `/rotate` lehnen solche Ordner ab.

---

## 7. Desktop-GUI (Legacy)

Die ursprüngliche Tkinter-GUI wird weiter unterstützt, ist aber nicht mehr
Standard. Für die Bedienung siehe die frühere Dokumentation oder ältere Tags.

Kurzfassung:

```bash
python src/main.py
```

Voraussetzung: Die in `requirements.txt` aufgeführten Desktop-Pakete
(`tkintermapview`, `tkcalendar`, `geopy`) sind installiert.
