# Albummer-ha

Die App stellt eine vorhandene Analyse-SQLite-Datenbank über Home Assistant Ingress bereit.
Lege einen vollständigen SQLite-Datenbankabzug ohne offene WAL-Transaktionen als
`analyse-inventar.sqlite` im app-spezifischen Konfigurationsordner ab.
Die App benötigt ausschließlich Lesezugriff auf diesen Ordner. Starte die App nach
einem Austausch der Datenbank erneut, damit die Kennzahlen aktualisiert werden.

Die Metadaten-Prüfliste zeigt fehlende Aufnahmezeiten und GPS-Positionen,
Auffälligkeiten und Simulationsvorschläge einschließlich Quelle, Vertrauensstufe
und Referenzen. Über die Filter lassen sich einzelne Prüffälle, Ordner oder
Dateinamen auswählen. Erkannte Screenshots können bei Bedarf einbezogen werden.

Über „Bilder ansehen und prüfen“ öffnet sich die Detailansicht mit Vorschaubildern
der Aufnahme und ihrer verfügbaren Referenzen. Hier können Vorschläge bestätigt,
abgelehnt und korrigiert werden. Entscheidungen werden samt ursprünglichem
Vorschlag, Wert und Zeitpunkt in `/data/review-decisions.sqlite` gespeichert.
Der Medienordner wird über `/media/YDRIVE/bilder` schreibgeschützt eingelesen.

Der Kopierplan wird als separate Datei `copy-plan.sqlite` im App-Konfigurationsordner
bereitgestellt. Die Weboberfläche zeigt Quelle, Ziel, Umfang, Pilot und Kopierstatus an.
Der Plan wird mit `python -m albummer_ha.copy_plan --inventory DATEI --plan DATEI`
erstellt. Für Folgeimporte kann der Quellordner per `--source` angegeben werden.
Verifizierte Ziele bleiben im Plan erhalten. Der SSH-Kopierlauf prüft jede Datei
gegen Größe, Änderungszeit und SHA-256 und überschreibt vorhandene Ziele nicht.
## Ort und Datum

Im Menü **Ort und Datum** einen ursprünglichen Bildordner wählen. Die Ansicht zeigt die
Fundstellen verifizierter Archivfotos. Einzelne Bilder oder alle Fotos ohne GPS im Ordner
markieren. Die Auswahl bleibt beim Blättern erhalten. Bilder mit vorhandenen Koordinaten
lassen sich als Referenz nutzen, auch aus einem anderen Ordner.

Für einen Kartenpunkt zuerst **Karte laden** wählen und in die TopPlusOpen-Karte des BKG klicken.
Nur die Kartenkacheln kommen vom Kartenanbieter. Die Auswahl per Referenzbild und die
manuelle Koordinateneingabe funktionieren ohne Kartendienst. Die Genauigkeit angeben
und **Ort für Auswahl speichern** wählen. Bytegleiche Fundstellen teilen eine Entscheidung.
Die letzte Sammelzuweisung lässt sich in derselben Ansicht zurücknehmen.

Albummer-ha speichert Koordinaten, Genauigkeit, Herkunft, verifizierten SHA-256 und Archivziel
in der privaten Entscheidungsdatenbank. Die Übernahme in XMP ist ein eigener, späterer Schritt.

Mit **Gespeicherten Ort auswählen** lassen sich auch frühere GPS-Einträge ohne Titel
wiederverwenden und nachträglich benennen. Die Liste zeigt Titel, nächstgelegenen
erfassten Ort, Entfernung und Koordinaten. Die Namensauflösung nutzt lokal die Ortsdaten
von [GeoNames](https://www.geonames.org/) unter [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
Für den Betrieb außerhalb des HAOS-Containers wird das Python-Paket `geonamescache==3.0.0` benötigt.

Unter **Bearbeiten → Aufnahmedatum** stehen alle Bilder des Ordners zur Verfügung.
Der Filter **Nur mit Datum** blendet undatierte Bilder aus. **Nur ohne Datum** zeigt
die Lücken. Ein gültiger Ordnername im Format JJJJMMTT liefert einen Vorschlag,
auch in Unterordnern. Den Kalendertag prüfen oder ändern, Bilder markieren und
**Datum für Auswahl speichern** wählen. Die Korrektur speichert nur den Tag.
