# Changelog

Alle nennenswerten Änderungen an diesem Projekt werden in dieser Datei festgehalten.

## [Unreleased]

### Added
- Immich sucht in gedrehten Fotos die Gesichter neu, sobald die neue Vorschau fertig ist. Frühere Drehungen lassen sich nachholen.
- Drehung: Kopien desselben Fotos erscheinen als ein Vorschlag und lassen sich gemeinsam drehen.
- Drehvorschläge zeigen beschriftet und farbig, welches Bild das gedrehte ist. Die Statuszeile zählt nur noch offene Vorschläge.
- Startseite als Übersicht: offene Lücken, Drehvorschläge, Import und letzte Änderungen.
- „Nächster Ordner mit Lücken“ springt im Editor zum nächsten Ordner, passend zum gewählten Filter.
- Laufende Scans, Drehungsprüfungen und Importe zeigen ihren Fortschritt auf jeder Seite in der Navigation und im Tab-Titel.
- Eigenes Icon im Browser-Tab und auf dem Startbildschirm, jeder Seitentitel beginnt mit „ExifTool“.
- Drehung prüfen (`/rotation`): findet vermutlich falsch gedrehte Fotos und zeigt sie mit Vorschlag. Drehen verlustfrei und rückgängig, „Passt so“ wird gemerkt. Läuft ganz auf dem eigenen Server.
- Lückenfinder: einzelne Ordner scannen, außerdem alles neu einlesen, auch unveränderte Fotos.
- Editor markiert Fotos ohne Datum oder Ort und zeigt auf Wunsch nur diese.
- Ordnerbaum im Editor zeigt, in welchen Unterordnern noch Fotos ohne Datum oder Ort liegen.
- Großansicht des angezeigten Fotos.
- Koordinaten lassen sich in die Ortssuche eingeben, Lieblingsorte mit einem Klick wählen.
- Import-Ansicht (`/import`): Import-Ordner prüfen, Lücken im Editor schließen und neue Dateien an Immich übergeben.
- Immich liest geänderte Fotos einer externen Bibliothek nach dem Schreiben, Drehen und Rückgängigmachen neu ein.
- Täglicher Lückenscan über `SCAN_TIME`.
- `/api/summary` mit Zählern für ein Dashboard, auf Wunsch mit `API_TOKEN`.
- Optionale Anmeldung mit Passwort über `AUTH_PASSWORD_HASH`.
- Datum aus dem Dateinamen übernehmen (z. B. `2016-07-17 17.48.28.jpg`, `IMG_20240815_123001.jpg`).
- Uhrzeit verschieben: Der Abstand zwischen den Fotos bleibt erhalten.
- Vorhandenes Datum bzw. GPS wahlweise behalten.
- Vorher/Nachher-Ansicht vor jedem Schreiben, Fortschritt bei großen Auswahlen.
- Rasteransicht mit Miniaturen, Bereichsauswahl mit Umschalt+Klick, Blättern und Auswählen per Tastatur.
- Ort und Datum vom angezeigten Foto übernehmen, Lieblingsorte merken.
- Vorschaubild mit Mausrad zoomen und verschieben (Issue #8).
- Verlauf (`/history`): Vor jeder Änderung werden die alten Werte gespeichert. Änderungen lassen sich pro Vorgang rückgängig machen; seither erneut geänderte Dateien bleiben dabei unberührt.
- Von Immich verwaltete Ordner (Markierungsdatei `.immich`) sind gesperrt: nicht sichtbar, nicht gescannt, nicht änderbar. Weitere Ordnernamen über `EXCLUDE_DIRS`.
- Anzeigenamen für `dir1`–`dir3` über `PHOTOS_LABEL_1`–`3`.
- Tests laufen in GitHub Actions mit echtem ExifTool, inklusive Start des Docker-Images.
- EXIF-Lückenfinder (`/gaps`): Hintergrund-Scan über den Foto-Bestand, SQLite-Index (WAL), Filter nach Lücken-Typ, Datum, Pfad, Dateityp und Schreibbarkeit (Issue #10).
- Ordneraggregation mit Lücken-Quote, paginierte Trefferliste, CSV-Export inkl. Spalte `writable`.
- Read-only-Erkennung pro Ordner (NAS, Docker `:ro`, Dateirechte) mit Schloss-Badge und deaktivierten Schreibaktionen.
- Deep-Link vom Lückenfinder in den Editor inkl. Mehrfachauswahl beschreibbarer Dateien.

### Changed
- Import und Verlauf neu aufgebaut: Zahlen und Ordner auf einen Blick, der Knopf nennt die Anzahl der Dateien, Änderungen nach Tagen, Rückgängig mit Rückfrage.
- Lückenfinder neu aufgebaut: Zahlen je Lücke, Ordner mit den meisten Lücken zuerst, von dort gefiltert in den Editor.
- Neue Oberfläche: Seitenleiste mit Ordnerbaum, Miniaturen als Standard, Foto und Eingaben nebeneinander, helles und dunkles Aussehen, eigene Ansicht für Handys.
- WebP, GIF, HEIF und AVIF lassen sich bearbeiten und erscheinen im Lückenfinder.
- Schreibende Anfragen von fremden Webseiten werden abgelehnt.
- Der Editor lädt beim Blättern, Drehen und Schreiben nicht mehr neu; Auswahl und Eingaben bleiben erhalten.
- GPS wird nur noch als vollständiges Paar aus Breite und Länge geschrieben.
- `/apply` und `/history/{id}/undo` sind durch `/api/apply` und `/api/undo/{id}` ersetzt.
- Drehen ist verlustfrei und ändert nur noch das EXIF-Orientierungs-Tag (JPEG).
- Editor und Scan nutzen getrennte ExifTool-Prozesse und blockieren weder sich noch `/health`.
- Doppelt eingebundene Foto-Verzeichnisse erscheinen nur einmal.
- Bearbeitete Dateien werden im Lückenfinder sofort aktualisiert; Ordnerzahlen folgen beim nächsten Scan.
- ExifTool läuft über einen persistenten PyExifTool-Prozess (`-stay_open`, `-n`, beim Lesen `-fast2`) statt eines Subprocess pro Datei.

### Fixed
- Leere Werte wie `0000:00:00 00:00:00` und die Position 0/0 gelten als fehlend. Der vorhandene Index wird beim Start berichtigt.
- Ein abgebrochener Scan zeigt nur lesbare Ordner nicht mehr als beschreibbar an.
- Reagiert ExifTool beim Lesen nicht oder stürzt es ab, bricht der Vorgang mit einer Meldung ab und ExifTool startet neu, statt die App zu blockieren.
- „Datum stimmt bereits“ gilt nur noch, wenn alle geschriebenen Datumsfelder übereinstimmen.
- Beim Blättern lassen sich Ort und Datum des vorigen Fotos nicht mehr versehentlich übernehmen.
- Gleichzeitige Änderungen oder ein laufender Scan hinterlassen keine alten Werte im Lückenfinder.
- Ein gesperrtes Foto-Verzeichnis zeigt auch im Editor keine Datei- und Ordnernamen mehr.
- Ein Symlink im Foto-Verzeichnis verdrängt den echten Ordner nicht mehr aus dem Scan.
- Scan und Import folgen Datei-Symlinks nur noch innerhalb der erlaubten Ordner.
- Die Import-Prüfung liest je Portion nur die betroffenen Einträge statt der ganzen Datenbank.
- GPS südlich des Äquators bzw. westlich von Greenwich verlor in vorhandenen XMP-Feldern das Vorzeichen.
- Drehen löschte sämtliche EXIF-Daten und komprimierte das Bild neu.
- Ordner und Dateien mit `&`, `#`, `+`, `%` oder Apostroph funktionieren in Links, Vorschau und nach dem Speichern.
- Pfadprüfung akzeptierte Nachbarordner mit gleichem Namensanfang (z. B. `/photos_alt`).
- Ungültige Koordinaten werden abgelehnt, Komma als Dezimaltrenner ist erlaubt.

## [0.2.0] – 2026-04-16

### Added
- Anzahl ausgewählter Dateien wird live im Metadaten-Bereich angezeigt (Issue #6).
- Apply-Button wird deaktiviert wenn keine Dateien ausgewählt sind.
- Dateiliste auf fixe Höhe (420px) begrenzt mit internem Scroll (Issue #7).
- Tabellenkopf bleibt beim Scrollen sichtbar (sticky header).
- Ausgewählte Zeile scrollt automatisch in den sichtbaren Bereich.

### Fixed
- URL-Encoding für Dateinamen und Unterordner mit Sonderzeichen (+, &, #, Leerzeichen) (Issue #5).
- HTML-Escaping aller onclick-Attribute zur XSS-Absicherung.
- `urllib.parse.unquote_plus` im /thumb-Endpoint gegen doppeltes Encoding.

### Changed
- GitHub Actions Workflow: automatischer Docker-Build + Push bei `v*.*.*`-Tags zusätzlich zu manuellem Dispatch.
- Docker-Image erhält nun zusätzlich einen semantischen Versions-Tag (z.B. `v0.2.0`).

## [0.1.0] – 2026-03-31

### Added
- Weboberfläche auf Basis FastAPI + Uvicorn (`src/web/main.py`).
- Ordner-Browser mit Breadcrumb, Unterordnerliste und Dateitabelle.
- Thumbnail-Vorschau + EXIF-Tabelle für ausgewählte Dateien.
- Kartenintegration (OpenStreetMap) mit Marker und Ortssuche (Nominatim).
- Drehen von Fotos (links/rechts) über die Weboberfläche.
- Dockerfile und Compose-Setup für NAS-/Home-Server-Deployment.

### Changed
- Tkinter-Desktop-GUI gilt als Legacy, Web-UI ist der empfohlene Einstiegspunkt.

### Fixed
- Sichereres Pfad-Handling über `_safe_join` zur Vermeidung von Directory Traversal.
