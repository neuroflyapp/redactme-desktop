# RedactMe für lokale Aktenbearbeitung

RedactMe ist eine Windows-Anwendung für deutsch- und englischsprachige Unterlagen, vor allem aus der Rechtspraxis. Sie verarbeitet Fälle mit bis zu 1’000 Seiten aus Word-Dateien, PDFs und Scans. Ein Offline-Paket enthält die Anwendung, die Dokumentwerkzeuge und die Erkennungsmodelle. Einrichtung, Verarbeitung und Export funktionieren bei getrennter Internetverbindung.

## Ablauf vom Aktenpaket bis zur Freigabe

1. Die Nutzerin oder der Nutzer legt einen Fall an und wählt die Originale aus. Die Anwendung verarbeitet DOCX, ältere DOC-Dateien und PDF seiten- oder abschnittsweise. Scans erhalten eine lokale Texterkennung. Lesefehler und unsichere OCR-Ergebnisse erscheinen in der Prüfung.
2. Muster und lokale Sprachmodelle markieren Namen, Organisationen, Adressen, Kontakte, Konten, Ausweisnummern, Aktenzeichen und weitere strukturierte Angaben. Bei Freitext, besonderen Kategorien und indirekten Identifikatoren bleibt eine gezielte Sichtprüfung erforderlich. Der Fall kann um eigene Suchbegriffe und bekannte Schreibvarianten ergänzt werden.
3. Die Prüfung bündelt wiederkehrende Treffer. Eine Entscheidung für eine Person oder einen Begriff kann für den ganzen Fall gelten. Die Seitenübersicht hebt Lesefehler und unerledigte Entscheidungen hervor. Fehlende Treffer lassen sich am Text und in der Seitenansicht ergänzen. Vor dem Export gibt die prüfende Person die Auswahl ausdrücklich frei.
4. Freigegebene Treffer werden entfernt, sichtbar geschwärzt oder fallweit durch stabile Kennungen wie `PERSON_001` ersetzt. Die Zuordnung liegt verschlüsselt im lokalen Falltresor und kann bewusst zur Wiederherstellung genutzt werden. Der Tresor bleibt getrennt von den Exporten.
5. Die Anwendung erzeugt bereinigte PDFs, Word-Dateien und kopierbaren Text. Bei PDFs bleibt die Seitenansicht nach Möglichkeit erhalten. Die Ausgabe wird neu aufgebaut und die Redaktion in die neuen Seiteninhalte eingebrannt. Word-Ausgaben aus Word-Dateien behalten Formatierung, Tabellen, Listen sowie Kopf- und Fusszeilen. Sie enthalten nur Textbestandteile und Layoutangaben. Kommentare, Änderungsverfolgung, versteckter Text, Bilder, eingebettete Objekte, Feldbefehle und Eigenschaften werden entfernt. Ein Kontrolllauf prüft, dass keine geschwärzten Werte sichtbar bleiben. Andernfalls und bei PDFs oder Scans entsteht das Word-Dokument aus dem geprüften Seitenaufbau mit Absätzen, Einzügen und Schriftgrössen.

## Offline-Betrieb und Schutz der Fallakten

Die Anwendung und ihre Modelle verwenden lokale Dateipfade. Sie brauchen keine Anmeldung, Cloud-API, Telemetrie oder automatische Updateprüfung. Fallmaterial, Arbeitsdateien und der verschlüsselte Zuordnungstresor gehören in einen lokalen, nicht mit OneDrive synchronisierten Ordner. Originale bleiben im Quellordner. Exporte verwenden neutrale Dateinamen und enthalten keine eingebetteten Originale, Anhänge, Kommentare oder Änderungshistorien.

Vor einer Freigabe müssen lesbare und unlesbare Inhalte unterscheidbar sein. Bei Handschrift hängt die automatische Erkennung von der Lesbarkeit ab. Die Seitenansicht muss es erlauben, sichtbare Bereiche direkt zu schwärzen. Bei Fehlern oder unbekannter Seitendarstellung hält der Export die betroffenen Dateien zurück.

Reversible Kennungen sind Pseudonyme. Ob sich ein Export für ein bestimmtes KI-Angebot und einen konkreten Auftrag eignet, hängt auch von verbleibenden Hinweisen, Berufsgeheimnis und den Bedingungen des Angebots ab. Die technische Abnahme prüft, ob gewählte Schwärzungen auch beim Extrahieren, Durchsuchen und Kopieren des Exports entfernt bleiben.

## Abnahme

- Referenzfälle mit erfundenen deutschen und englischen Akten prüfen DOCX, DOC, digitale PDFs, Bild-PDFs und Seiten mit schwacher Lesbarkeit.
- Ein Fall mit 1’000 Seiten prüft Durchsatz, Speicherverbrauch, Fortschrittsanzeige und Wiederaufnahme nach Abbruch.
- Dieselben geprüften Namen und Schreibvarianten erhalten fallweit konsistente Kennungen. Der Tresor ist separat verschlüsselt und ein Export kann ohne den Tresor geöffnet werden.
- In Testexporten fehlen markierte Originaldaten im kopierbaren Text, in Datei-Metadaten, in Word-Bestandteilen sowie in sichtbaren und verdeckten PDF-Inhalten.
- Ein sauberer Windows-Rechner ohne Internet kann das Paket entpacken, starten und einen Referenzfall vollständig bearbeiten.
