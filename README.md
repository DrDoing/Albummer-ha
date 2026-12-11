# Albummer-ha

Lokale Medieninventur für die Vorbereitung eines Foto- und Videoarchivs. Der Trockenlauf liest die regulären Dateien eines Quellordners einschließlich Unterordnern und Begleitdateien. Er berechnet SHA-256 über den vollständigen Inhalt jeder Datei und speichert Fundstellen und Referenzen in einer lokalen SQLite-Datenbank. Symlinks werden übersprungen.

## Trockenlauf

Voraussetzung ist Node.js ab 22.13 mit integriertem SQLite. Der übergeordnete Ordner der Datenbank muss existieren. Die Arbeitsdatenbank gehört auf ein lokales Laufwerk außerhalb des Quellbaums und des Git-Checkouts. Jede Datenbank ist einem Quellordner zugeordnet.

```sh
node inventory.mjs --source "/mnt/fotos/test" --db "/var/tmp/albummer-test.sqlite" --prefer "Originale"
```

`--prefer` ist optional und bezeichnet einen direkten Unterordner der Quelle. Dessen Dateien haben Vorrang bei der Referenzwahl. Bei Gleichstand entscheidet die Sortierung der relativen Pfade. Das Programm gibt die Zahlen für Fundstellen, unterschiedliche Inhalte, zusätzliche Kopien und Dublettengruppen als JSON aus.

Jeder Lauf prüft alle Dateien erneut und ersetzt das Inventar in einer Transaktion. Bei einem Lesefehler bleibt der letzte abgeschlossene Stand erhalten. Der Lauf erzeugt ausschließlich das SQLite-Inventar. Ein Kopierlauf, die Übernahme von Metadaten und eine Anbindung an Immich sind spätere Schritte.

## Das Inventar auswerten

| Tabelle oder View | Inhalt |
|---|---|
| `occurrence` | Ein relativer Pfad je Fundstelle einschließlich Verweis auf den SHA-256-Inhalt |
| `content` | SHA-256 und Größe je unterschiedlichem Dateiinhalt |
| `reference_file` | Bevorzugter Pfad und Anzahl der Fundstellen je Inhalt |
| `live_photo_candidate` | Mögliche Standbild/MOV-Paare mit identischem Namensstamm im selben Ordner. Die Bestätigung über Apple-Metadaten steht aus. |

```sql
SELECT copies, count(*) AS groups_count
FROM reference_file GROUP BY copies ORDER BY copies;

SELECT path, copies FROM reference_file WHERE copies > 1 ORDER BY path;
```

## Tests

```sh
node --test
```

Die Tests erzeugen ihre Beispieldaten lokal in einem temporären Verzeichnis.
