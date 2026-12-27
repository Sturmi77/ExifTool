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

- Klick auf eine Datei zeigt rechts die Vorschau. Auswahl und Eingaben bleiben dabei erhalten.
- Checkboxen bestimmen, welche Dateien geändert werden. **Umschalt+Klick** wählt einen Bereich.
- **Raster / Liste** wechselt zwischen Miniaturen und Dateinamen.
- Tastatur: Pfeiltasten blättern, die Leertaste wählt die angezeigte Datei aus oder ab.

---

## 2. Vorschau

- **Mausrad** zoomt bis 800 % zur Mausposition, **Ziehen** verschiebt, **Doppelklick** setzt zurück.
- **Links / Rechts drehen** dreht JPEGs verlustfrei: Nur das EXIF-Orientierungs-Tag ändert
  sich, Bilddaten und übrige Metadaten bleiben gleich.
- **Ort / Datum in Eingabe übernehmen** kopiert die Werte des angezeigten Fotos in das Formular.

---

## 3. Datum ändern

| Aktion | Wirkung |
|---|---|
| festes Datum setzen | Alle ausgewählten Fotos erhalten dieselbe Zeit. |
| Uhrzeit verschieben | Jede Aufnahmezeit wird um denselben Betrag verschoben, z. B. bei falscher Kamerauhr. |
| aus Dateinamen übernehmen | Liest Datum und Uhrzeit aus Namen wie `2016-07-17 17.48.28.jpg`. Ohne Uhrzeit gilt 12:00. |

**Vorhandenes Datum behalten** ändert nur Fotos ohne Aufnahmedatum und ist beim Dateinamen
vorausgewählt. Geschrieben werden `DateTimeOriginal`, `CreateDate` und `ModifyDate`.

---

## 4. Ort ändern

- Breite und Länge als Dezimalgrad eingeben, in die Karte klicken oder einen Ort suchen
  (OpenStreetMap Nominatim, es gelten dessen Nutzungsbedingungen).
- **Lieblingsorte** werden auf dem Server gespeichert und gelten für alle Geräte.
- Der rote Kreis zeigt die Position des angezeigten Fotos.
- **Vorhandenes GPS behalten** ändert nur Fotos ohne Position.

---

## 5. Änderungen prüfen und schreiben

1. Dateien auswählen und Datum oder Ort eingeben.
2. **Änderungen prüfen …** zeigt für jede Datei alte und neue Werte. Bis hier wird nichts geschrieben.
3. **Schreiben** übernimmt die Änderungen, danach ist **Rückgängig machen** direkt verfügbar.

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

Scan (Lesen) ist erlaubt, Schreiben nicht. Im Editor sind Apply, Drehen und Auswahl deaktiviert, sobald der Ordner nur lesbar ist. `/api/apply` und `/rotate` lehnen solche Ordner ab.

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

### Täglicher Scan

`SCAN_TIME=01:30` startet den Scan jeden Tag zu dieser Uhrzeit (Zeitzone über `TZ`).
Läuft gerade ein Scan, entfällt der Termin.

---

## 7. Immich

Alle Funktionen sind optional und brauchen `IMMICH_URL` und `IMMICH_API_KEY`. Lege dafür in
Immich einen eigenen API-Key mit den Rechten `asset.read`, `asset.upload` und `job.create` an.
Vorausgesetzt wird Immich ab 3.2. Übergebene Fotos gehören dem Benutzer, der den Key angelegt hat.

### Import

`IMPORT_DIR=dir1` schaltet die Seite **Import** frei:

1. **Import-Ordner prüfen** liest neue und geänderte Dateien und vergleicht ihre Prüfsumme mit
   Immich. Es wird nichts übertragen.
2. **Lücken schließen**: Die Links öffnen den Editor mit den Fotos ohne Datum bzw. GPS vorausgewählt.
3. **Prüfen und übergeben** lädt neue Dateien hoch. Fotos ohne Datum bleiben ohne Haken zurück.

- Bereits vorhandene Dateien werden nicht noch einmal übertragen.
- Wurde eine Datei nach der Übergabe geändert, würde ein erneutes Hochladen ein zweites Foto
  anlegen. Solche Dateien werden nur mit eigenem Haken übergeben.
- Die Dateien im Import-Ordner werden nie gelöscht.
- Live Photos und XMP-Begleitdateien werden nicht zusammengeführt. Dafür weiterhin `immich-go` verwenden.

### Externe Bibliothek

Schreiben ändert das Dateidatum nicht, deshalb übersieht der Bibliotheks-Scan von Immich die
Änderung. Mit `IMMICH_PATH_MAP` stößt die App das Neueinlesen selbst an:

```
IMMICH_PATH_MAP=dir2=/mnt/photo/Fotos
```

Links steht der Ordner in dieser App, rechts derselbe Ordner **im Immich-Container**. Der API-Key
muss dem Besitzer der Bibliothek gehören. Fotos, die in Immich hochgeladen wurden, sind eigene
Kopien und ändern sich dadurch nicht.

---

## 8. Anmeldung und Dashboard

Ohne `AUTH_PASSWORD_HASH` ist die App für jeden erreichbar, der den Port erreicht. Den Wert erzeugt:

```bash
docker compose run --rm exiftool-gui python -m src.web.auth
```

- Eine Anmeldung gilt 30 Tage. Ein neues Passwort beendet alle Sitzungen.
- Nach fünf Fehlversuchen ist die Adresse 15 Minuten gesperrt. Hinter einem Reverse Proxy teilen
  sich alle Geräte eine Adresse.
- `/health` bleibt ohne Anmeldung erreichbar.

`/api/summary` liefert `photos`, `missing_date`, `missing_gps`, `last_scan` und bei eingerichtetem
Import `import_open`. Bei aktiver Anmeldung ist dafür `API_TOKEN` nötig. Beispiel für Homepage:

```yaml
widget:
  type: customapi
  url: http://<ip>:6080/api/summary
  headers:
    Authorization: Bearer {{HOMEPAGE_VAR_EXIFTOOL_TOKEN}}
  mappings:
    - field: missing_date
      label: Ohne Datum
      format: number
    - field: missing_gps
      label: Ohne GPS
      format: number
    - field: import_open
      label: Import offen
      format: number
```
