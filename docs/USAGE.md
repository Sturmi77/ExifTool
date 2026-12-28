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

Die Startseite zeigt, was noch offen ist, und die letzten Änderungen. Läuft ein Scan, eine Drehungsprüfung oder
ein Import, steht der Fortschritt auf jeder Seite in der Navigation und im Titel des Browser-Tabs.

| Bereich | Inhalt |
|---|---|
| Links | Navigation und Ordnerbaum, aufgeklappt bis zum aktuellen Ordner |
| Mitte | Unterordner und Fotos des aktuellen Ordners |
| Rechts | Angezeigtes Foto, darunter Datum und Ort |

- Klick auf ein Foto zeigt es rechts an. Auswahl und Eingaben bleiben dabei erhalten.
- Der Kreis bzw. Haken am Foto bestimmt, welche Fotos geändert werden. **Umschalt+Klick** wählt einen Bereich.
- **Ohne Datum** und **Ohne Ort** zeigen nur Fotos mit dieser Lücke, dahinter steht die Anzahl. Ausgeblendete
  Fotos werden abgewählt. Nach dem Schreiben verschwinden erledigte Fotos aus der gefilterten Ansicht.
- Für die Markierungen braucht es keinen Scan. Noch nicht gescannte Fotos werden beim Öffnen gelesen,
  das dauert bei großen Ordnern etwas. Scheitert das bei einzelnen, liest **Erneut versuchen** nur diese nach.
- Im Ordnerbaum steht ein Kalender, wo in einem Ordner oder darunter noch Fotos ohne Datum liegen, und eine
  Stecknadel für Fotos ohne Ort. Die Anzahl erscheint beim Zeigen mit der Maus und an den Ordnerkacheln. Gezählt
  werden änderbare Fotos nach dem letzten Scan im Lückenfinder, Änderungen in der App sofort. Ein **?** heißt:
  noch nicht gescannt.
- **Nächster Ordner mit Lücken** springt zum nächsten Ordner im Baum und beginnt am Ende von vorn. Mit
  **Ohne Datum** oder **Ohne Ort** als Filter zählt nur diese Lücke. Auch hier gilt der letzte Scan.
- **Liste / Raster** wechselt zwischen Dateinamen und Miniaturen.
- Tastatur: Pfeiltasten blättern, die Leertaste wählt das angezeigte Foto aus oder ab.
- Hell oder dunkel richtet sich nach der Einstellung des Geräts.
- Auf dem Handy liegt die Navigation unten. Tippen auf ein Foto öffnet Foto und Eingaben, **Zurück** führt zum Raster.

---

## 2. Vorschau

- Klick auf das Foto oder der Rahmen-Knopf öffnet die **Großansicht**, **Escape** schließt sie.
- **Mausrad** zoomt bis 800 % zur Mausposition, **Ziehen** verschiebt, **Doppelklick** setzt zurück.
- Die Pfeile mit Bogen drehen JPEGs verlustfrei: Nur das EXIF-Orientierungs-Tag ändert
  sich, Bilddaten und übrige Metadaten bleiben gleich.
- **Alle Werte** klappt die Metadaten des angezeigten Fotos auf.
- **Vom Foto übernehmen** kopiert Datum bzw. Ort des angezeigten Fotos in die Eingabe.

---

## 3. Datum ändern

| Aktion | Wirkung |
|---|---|
| Setzen | Alle ausgewählten Fotos erhalten dieselbe Zeit. |
| Schieben | Jede Aufnahmezeit wird um denselben Betrag verschoben, z. B. bei falscher Kamerauhr. |
| Aus Name | Liest Datum und Uhrzeit aus Namen wie `2016-07-17 17.48.28.jpg`. Ohne Uhrzeit gilt 12:00. |

**Vorhandenes Datum behalten** ändert nur Fotos ohne Aufnahmedatum und ist beim Dateinamen
vorausgewählt. Bei **Aus Name** steht darunter, welches Datum das angezeigte Foto bekäme. Geschrieben werden `DateTimeOriginal`, `CreateDate` und `ModifyDate`.

---

## 4. Ort ändern

- In die Karte klicken, Breite und Länge eingeben oder einen Ort suchen. Das Suchfeld nimmt auch
  Koordinaten wie `48.2, 16.3` (Suche über OpenStreetMap Nominatim, es gelten dessen Nutzungsbedingungen).
- **Lieblingsorte** stehen als Knöpfe unter der Suche. Sobald eine Position gesetzt ist, lässt sie sich
  mit einem Namen speichern. Sie werden auf dem Server gespeichert und gelten für alle Geräte.
- Der rote Kreis zeigt die Position des angezeigten Fotos.
- **Vorhandenes GPS behalten** ändert nur Fotos ohne Position.

---

## 5. Änderungen prüfen und schreiben

1. Dateien auswählen und Datum oder Ort eingeben.
2. **Änderungen prüfen** zeigt für jede Datei alte und neue Werte. Bis hier wird nichts geschrieben.
3. **Schreiben** übernimmt die Änderungen, danach ist **Rückgängig machen** direkt verfügbar.

Die Dateien werden direkt überschrieben. Die alten Werte stehen im **Verlauf**.

### Verlauf und Rückgängig

- `/history` listet jede Änderung (Datum, GPS, Drehen) nach Tagen. Ein Klick zeigt die alten und neuen Werte.
- **Rückgängig machen** stellt nach einer Rückfrage den gesamten Vorgang wieder her. Dateien, die seither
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

Über die Navigation **Lückenfinder** (oder direkt `/gaps`) findest du Ordner und Dateien, denen Metadaten fehlen.

### Scan

| Aktion | Wirkung |
|---|---|
| **Nach Änderungen suchen** | Liest neue und geänderte Fotos, erkennbar an Änderungszeit und Größe. Der erste Lauf liest alles. |
| **Diesen Ordner scannen** | Dasselbe nur für den links gewählten Ordner samt Unterordnern, z. B. nach dem Kopieren neuer Fotos. |
| **Mehr → Alles neu einlesen** | Liest auch unveränderte Fotos noch einmal. Nur nötig, wenn Werte nicht zu den Fotos passen. |

- Rechne beim ersten Lauf auf einem NAS mit 1 bis 2 Minuten je 1000 Fotos. Spätere Läufe sind viel kürzer.
- **Abbrechen** behält bereits gelesene Fotos. „Nach Änderungen suchen“ macht danach dort weiter,
  „Alles neu einlesen“ beginnt von vorn.
- Es läuft immer nur ein Scan. Startet der tägliche Scan (`SCAN_TIME`) währenddessen, entfällt er.
- Der Index liegt **nicht** im Fotoordner, sondern unter `~/.config/exiftool-gui/gaps.sqlite` bzw. `EXIFTOOL_CONFIG_DIR` (Docker-Volume `exiftool_config`).

### Ansicht

- Die vier Zahlen oben zeigen, wie vielen Fotos Datum, Ort, Kamera oder EXIF ganz fehlen. Ein Klick wählt die Lücke.
- **Ordner** listet Ordner mit solchen Fotos, die meisten zuerst. **Bearbeiten** öffnet den Editor, bei Datum und
  Ort gleich gefiltert. Gezählt werden nur Fotos direkt im Ordner, der Ordnerbaum links zählt Unterordner mit.
- **Dateien** listet die einzelnen Fotos. Angehakte Dateien aus demselben Ordner öffnet
  **Auswahl im Editor öffnen** gemeinsam. Nur lesbare Dateien haben keinen Haken.
- **Mehr → Als CSV exportieren** schreibt die gefilterte Dateiliste inkl. Spalte `writable`.

### Weitere Filter

| Filter | Wirkung |
|---|---|
| Es fehlt alles Angehakte | Mehrere Lücken gleichzeitig, z. B. Datum und Ort. |
| Zeitraum | Aufnahmedatum **oder** Dateidatum, von/bis. |
| Dateien | Dateiendung, z. B. `jpg`, und Schreibbarkeit. |
| Nur Ordner mit mindestens | Anzahl oder Anteil betroffener Fotos. |

### Read-only

Scan (Lesen) ist erlaubt, Schreiben nicht. Im Editor sind Apply, Drehen und Auswahl deaktiviert, sobald der Ordner nur lesbar ist. `/api/apply` und `/rotate` lehnen solche Ordner ab.

---

## 7. Drehung prüfen

Über die Navigation **Drehung** (oder direkt `/rotation`) schlägt die App Fotos vor, die vermutlich falsch gedreht sind.

1. Links einen Ordner wählen und **Diesen Ordner prüfen**. Ohne Auswahl prüft **Alle Ordner prüfen** alles.
2. Jeder Vorschlag zeigt links das Foto wie jetzt und rechts, farbig umrandet, das gedrehte. Ein Klick wählt ihn aus.
3. **Drehen** ändert nur das EXIF-Orientierungs-Tag, verlustfrei und mit Eintrag im Verlauf.
   **Passt so** merkt sich, dass das Foto richtig steht.

- Liegt dasselbe Foto mehrfach vor, erscheint es als ein Vorschlag mit den Fundorten der Kopien. **Kopien
  mitnehmen** gilt für **Drehen** und **Passt so**. Ohne Haken erscheinen die Kopien danach einzeln. Verglichen
  werden die Bilddaten, andere Dateinamen und Metadaten stören nicht. Verkleinerte Fassungen zählen nicht als Kopie.
- Ist eine Kopie schon erledigt, steht das beim Vorschlag dabei.
- Ein Vorschlag ist eine Schätzung. In einer Stichprobe waren etwa vier von fünf richtig. Unsicher sind Aufnahmen
  von oben, Himmel und Nahaufnahmen. Einzelne falsch gedrehte Fotos findet die Prüfung nicht.
- Geprüft werden JPEGs in beschreibbaren Ordnern. **Abbrechen** behält das bisher Geprüfte, der nächste Lauf liest
  nur neue und geänderte Fotos.
- Mit `SCAN_TIME` prüft die App täglich neue Fotos in allen Ordnern, die schon einmal geprüft wurden.
- Die Erkennung läuft auf dem eigenen Server mit der Hälfte der Prozessorkerne. Das Modell
  [deep-image-orientation-detection](https://huggingface.co/DuarteBarbosa/deep-image-orientation-detection)
  (MIT-Lizenz) steckt im Docker-Image. Ohne Docker: Datei als `models/orientation.onnx` ablegen oder den
  Pfad in `ORIENTATION_MODEL` angeben. Fehlt sie, erscheint der Bereich nicht.

---

## 8. Desktop-GUI (Legacy)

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

## 9. Immich

Alle Funktionen sind optional und brauchen `IMMICH_URL` und `IMMICH_API_KEY`. Lege dafür in
Immich einen eigenen API-Key mit den Rechten `asset.read`, `asset.upload` und `job.create` an.
Vorausgesetzt wird Immich ab 3.2. Übergebene Fotos gehören dem Benutzer, der den Key angelegt hat.

### Import

`IMPORT_DIR=dir1` schaltet die Seite **Import** frei:

1. **Import-Ordner prüfen** liest neue und geänderte Dateien und vergleicht ihre Prüfsumme mit
   Immich. Es wird nichts übertragen.
2. **… ohne Datum** und **… ohne Ort** beim Ordner öffnen den Editor mit diesen Fotos vorausgewählt.
3. **… Dateien übergeben** prüft noch einmal und lädt neue Dateien hoch. Fotos ohne Datum bleiben ohne
   Haken zurück. Nach Änderungen im Editor heißt der Knopf **Prüfen und übergeben**.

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

**Gedrehte Fotos** bekommen in Immich zusätzlich eine neue Vorschau. Sobald sie fertig ist, sucht Immich die
Gesichter neu, denn dafür nimmt es die Vorschau. Das läuft im Hintergrund und nach einem Neustart weiter. Den
Stand zeigt die Seite **Drehung**.

- **Frühere Drehungen nachholen** meldet alle Fotos, die gedreht wurden, bevor Immich eingerichtet war.
- Gesichter an der alten Stelle entfernt Immich. Ein von Hand vergebener Name kann dabei verloren gehen.
- Ohne eingerichtetes Immich entfällt das alles, Drehen funktioniert genauso.

---

## 10. Anmeldung und Dashboard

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
