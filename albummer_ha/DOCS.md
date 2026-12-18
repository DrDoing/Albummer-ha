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
