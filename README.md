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

## Tests

```sh
node --test
```

Die Tests erzeugen ihre Beispieldaten lokal in einem temporären Verzeichnis.
