# Albummer-ha

Die App stellt eine vorhandene Analyse-SQLite-Datenbank über Home Assistant Ingress bereit.
Lege einen vollständigen SQLite-Datenbankabzug ohne offene WAL-Transaktionen als
`analyse-inventar.sqlite` im app-spezifischen Konfigurationsordner ab.
Die App benötigt ausschließlich Lesezugriff auf diesen Ordner. Starte die App nach
einem Austausch der Datenbank erneut, damit die Kennzahlen aktualisiert werden.
