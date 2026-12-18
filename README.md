# Albummer-ha

Lokale Medieninventur für die Vorbereitung eines Foto- und Videoarchivs. Der Trockenlauf liest die regulären Dateien eines Quellordners einschließlich Unterordnern und Begleitdateien. Er berechnet SHA-256 über den vollständigen Inhalt jeder Datei und speichert Fundstellen und Referenzen in einer lokalen SQLite-Datenbank. Symlinks werden übersprungen.

## Trockenlauf

Voraussetzung ist Node.js ab 22.13 mit integriertem SQLite. Der übergeordnete Ordner der Datenbank muss existieren. Die Arbeitsdatenbank gehört auf ein lokales Laufwerk außerhalb des Quellbaums und des Git-Checkouts. Jede Datenbank ist einem Quellordner zugeordnet.

```sh
node inventory.mjs --source "/mnt/fotos/test" --db "/var/tmp/albummer-test.sqlite" --prefer "Originale"
```

`--prefer` ist optional und bezeichnet einen direkten Unterordner der Quelle. Dessen Dateien haben Vorrang bei der Referenzwahl. Bei Gleichstand entscheidet die Sortierung der relativen Pfade. Das Programm gibt die Zahlen für Fundstellen, unterschiedliche Inhalte, zusätzliche Kopien und Dublettengruppen als JSON aus.

Jeder Lauf prüft alle Dateien erneut und ersetzt das Inventar in einer Transaktion. Bei einem Lesefehler bleibt der letzte abgeschlossene Stand erhalten. Die Medien werden ausschließlich gelesen.

## Das Inventar auswerten

| Tabelle oder View | Inhalt |
|---|---|
| `occurrence` | Ein relativer Pfad je Fundstelle einschließlich Verweis auf den SHA-256-Inhalt |
| `content` | SHA-256 und Größe je unterschiedlichem Dateiinhalt |
| `reference_file` | Bevorzugter Pfad und Anzahl der Fundstellen je Inhalt |
| `live_photo_candidate` | Mögliche Standbild/MOV-Paare mit identischem Namensstamm im selben Ordner |
| `live_photo` | Nach der Kennungsprüfung: Apple-Kennung und SHA-256 der beiden bestätigten Bestandteile |

Die optionale Kennungsprüfung benötigt ExifTool und ein bestehendes Inventar:

```sh
node live-photos.mjs --db "/var/tmp/albummer-test.sqlite"
```

Mit `--exiftool` lässt sich ein Programmpfad angeben. Der Prüflauf liest bei Standbildern
`Apple:ContentIdentifier`, bei MOV-Dateien `Keys:ContentIdentifier` und vergleicht
die vollständigen UUIDs. Er speichert je Kennung genau dann ein Paar, wenn sie zu
einem eindeutigen Standbild und einem eindeutigen Video gehört. Bei geändertem Bestand
zuerst die Inventur und anschließend die Kennungsprüfung erneut ausführen.

```sql
SELECT copies, count(*) AS groups_count
FROM reference_file GROUP BY copies ORDER BY copies;

SELECT path, copies FROM reference_file WHERE copies > 1 ORDER BY path;
```

## Metadaten mit Immich vergleichen

Nach Inventur und Kennungsprüfung lässt sich ein einzelner bereits gescannter Ordner
mit Immich vergleichen. ExifTool und ein API-Schlüssel mit `asset.read` sind erforderlich.
Den Schlüssel über die Umgebungsvariable `IMMICH_API_KEY` bereitstellen. Bei einem
selbstsignierten Server kann `ALBUMMER_CERT_PEM` das vorab vertrauenswürdig
ermittelte öffentliche Serverzertifikat im PEM-Format enthalten.

```sh
node compare-immich.mjs --db "/var/tmp/albummer-test.sqlite" --directory "Originale" --folder "/mnt/fotos/test/Originale" --server "https://photos.example.org"
```

`--directory` ist der relative Ordner im Inventar, `--folder` der absolute Ordner
aus Sicht des Immich-Servers ohne abschließenden Schrägstrich. Der Abgleich erfasst
JPEG, HEIC, HEIF und MOV direkt in diesem Ordner. Er prüft die lokalen SHA-256-Werte,
ordnet Immich-Einträge über den genauen Pfad zu und kontrolliert die Dateigrößen.
Die Tabelle `metadata_check` enthält den letzten Vergleich einschließlich privater
Koordinaten. Nach Änderungen des Bestands alle drei Schritte wiederholen.

Der Vergleich verwendet EXIF DateTimeOriginal oder QuickTime Keys CreationDate.
`match` bestätigt Ortszeit und Zeitpunkt auf die Sekunde. `local_only` bestätigt
die Ortszeit bei fehlendem UTC-Versatz in der Quelle. `matches_mtime` kennzeichnet
ein fehlendes Aufnahmedatum, bei dem der Immich-Wert mit der Dateiänderung
übereinstimmt. Die GPS-Toleranz beträgt 0,00001 Grad pro Achse. Bei Live Photos
prüft das Programm die Film-ID am Standbild gegen das per Apple-Kennung zugehörige Video.

```sql
SELECT path, time_status, gps_status, pair_status FROM metadata_check ORDER BY path;
```

## Archivweite Analyse und Simulation

Für die Stapelverarbeitung werden Python ab 3.11 mit SQLite und ExifTool benötigt.
Die Analyse verwendet eine eigene lokale Datenbank außerhalb des Quellbaums.
Das Archiv und der iPhone-Export werden nur gelesen. Die folgenden Befehle
erzeugen weder Medienkopien noch XMP-Dateien.

```sh
python scan_archive.py list --source /mnt/fotos --db /var/tmp/analyse.sqlite
python scan_archive.py hash --source /mnt/fotos --db /var/tmp/analyse.sqlite
python scan_archive.py metadata --source /mnt/fotos --db /var/tmp/analyse.sqlite
python simulate.py --db /var/tmp/analyse.sqlite --iphone /mnt/export/iphone-meta.sqlite --phone-dir Import
```

Die beiden letzten Optionen sind gemeinsam optional. Der Importordner ist ein
relativer Pfad mit Schrägstrichen. Der iPhone-Export benötigt die Tabelle
`asset` mit `uuid, datei, aufnahme_utc, tz_offset_s, lat, lon, art, breite, hoehe, screenshot`.
Bei Bedarf akzeptiert der Scan `--exiftool` für den Programmpfad und `--jobs`
für die Zahl paralleler Lesevorgänge.

1. `list` erfasst Pfad, Größe und Änderungszeit. Nach einem Verzeichnisfehler bleibt
   die vorherige Liste erhalten. Ein neuer Lauf verwirft veraltete Cache-Einträge.
2. `hash` liest Dateien mit mehrfach vorkommender Größe vollständig für SHA-256.
   Eine einmalige Größe schließt eine exakte Dublette aus. `metadata` liest die
   Bild- und Videoformate aus `IMAGES` und `VIDEOS` in Stapeln. Beide Stufen lassen
   sich nach einem Abbruch erneut aufrufen. Bei längerem Lauf die Liste anschließend
   erneut prüfen und nötigenfalls die beiden Stufen wiederholen.
3. `simulate.py` aktualisiert die Ergebnislisten in einer Transaktion. Nach jeder
   Änderung an der Inventur erneut ausführen. Die Datei enthält private Pfade und GPS.

| Tabelle oder View | Auswertung |
|---|---|
| `files` | Alle Pfade einschließlich Begleitdateien, Rohdaten und Lesefehler |
| `media_paths` | Zuordnung jedes auswertbaren Mediums zur bevorzugten Fundstelle |
| `media` | Ein Eintrag je auswertbarem Inhalt, einschließlich Zeitquelle, GPS, Live-Photo-Partner und Prüfflags |
| `simulation` | Vorschläge getrennt nach Feld, Quelle, Vertrauensstufe und Bezugspfaden bzw. iPhone-UUID |
| `review_queue` | Einträge mit Konflikten, fehlender Zeit oder fehlendem GPS außerhalb erkannter Screenshots |

Die Zeitprüfung verwendet eingebettete Datumsfelder ab 1900 bis morgen und verwirft
den QuickTime-Epochenstart. Zeitangaben ohne Versatz bleiben ohne angenommene Zeitzone.
Die Zuordnung zum iPhone stützt sich auf die vorab zugeordnete Exportdatei, den Typ,
verfügbare Bildmaße und einen Zeitvergleich mit höchstens fünf Sekunden Abweichung.
Live Photos benötigen eine eindeutige Paarung über die Apple-Kennung.
Für die Nachbarsuche dienen entweder UTC-Zeitpunkte im iPhone-Export oder Aufnahmen
im selben Ordner am selben Tag mit gleichem Kameramodell. Die beiden bekannten
Positionen dürfen höchstens 100 m auseinanderliegen und jeweils höchstens zwei Minuten
entfernt sein. Der Mittelpunkt ist eine Schätzung. Datumsangaben aus Ordnern ergeben
nur Tagesvorschläge. Die Intervallsuche benötigt direkt benachbarte Dateinummern
derselben Kameraserie mit höchstens vier Minuten Abstand.

```sql
SELECT field, method, count(*) FROM simulation GROUP BY field, method;
SELECT path, meta_error, hash_error FROM files WHERE meta_error IS NOT NULL OR hash_error IS NOT NULL;
SELECT * FROM review_queue ORDER BY flags DESC, path;
SELECT sha256, size, count(*) AS copies FROM files
WHERE size > 0 AND sha256 IS NOT NULL GROUP BY sha256, size HAVING count(*) > 1;
```

## Tests

```sh
node --test
python -m unittest discover -s test
```

Die Tests erzeugen ihre Beispieldaten lokal in einem temporären Verzeichnis.
