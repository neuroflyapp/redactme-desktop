# RedactMe

RedactMe bearbeitet deutsch- und englischsprachige Akten auf einem Windows-PC. Die Anwendung liest PDF, DOCX, ältere DOC-Dateien und Bildscans. Sie macht Vorschläge für sensible Fundstellen, erlaubt manuelle Schwärzungen und erzeugt eine separate, bereinigte Ausgabe.

## Erste Installation aus dem Quellcode

Dieses Repository enthält den Quellcode von RedactMe 0.8.0. Für den ersten Aufbau benötigst du Windows x64, Python 3.12 x64 mit Tk und 7-Zip. Lade den Quellcode herunter, entpacke ihn in einen eigenen lokalen Ordner und öffne dort PowerShell. Führe die Befehle einzeln aus und fahre jeweils erst nach erfolgreichem Abschluss fort.

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup-dev.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
.\Software\RedactMe\RedactMe.exe
~~~

Der erste Befehl lädt die Entwicklungsumgebung und die [externen Komponenten](DRITTANBIETER.md). Der zweite erstellt und prüft die lokale Installation. Das kann mehrere Minuten dauern. Die Dokumentverarbeitung selbst funktioniert offline. Zum Übertragen auf einen Offline-PC kopierst du den **gesamten** Ordner `Software\RedactMe` mit allen Unterordnern.

## Offline starten

Öffne `Software\RedactMe\RedactMe.exe`. Probiere den Ablauf zuerst mit erfundenen Daten. Wenn du ausschliesslich lokal arbeiten möchtest, lege Originale, Fallakten und Exporte ausserhalb automatisch synchronisierter Verzeichnisse ab.

Beim ersten Start bietet RedactMe eine kurze Einführung an. Die Anleitung kann später über **Anleitung** oder **F1** erneut geöffnet werden. Dokumente und Ordner lassen sich aus dem Windows-Explorer in die Fallübersicht oder in das Fenster zur Rückübersetzung ziehen.

## Einen Fall bearbeiten

1. Dateien hinzufügen. Für einen gemischtsprachigen Fall **Deutsch und Englisch** wählen. Der Erkennungsumfang **Personendaten und schützenswerte Angaben** schlägt Personen, Firmen, Adressen, Kontakt-, Konto- und Ausweisangaben, Aktenzeichen, Geburtsdaten, Gesundheits- und Finanzangaben sowie Unterschriften vor. **Zusätzlich Gerichte, Behörden und Orte** ergänzt Institutionen und Ortsnamen. Die grüne Schaltfläche unter der Fallakte führt vom Analysieren zum Export. Fertige Dateien kannst du prüfen und bearbeiten, während weitere Dateien analysiert werden. Die Statusleiste zeigt Datei, Seite, Arbeitsschritt, die Zahl der bisherigen Vorschläge, den nach Seiten gewichteten Fortschritt und die geschätzte Restzeit. Mehrere Word-Dateien werden in Gruppen umgewandelt. Einseitige Dokumente können gleichzeitig gelesen werden. Die Reihenfolge in der Fallakte bleibt erhalten. Scans werden vor der Texterkennung ausgerichtet, entzerrt und in der Ausleuchtung ausgeglichen. Unsichere Wörter prüft eine zweite OCR auf Wortebene. Bei gemischten PDFs bleiben PDF-Text und seine Positionen erhalten. Bildausschnitte werden gezielt gelesen. Die OCR ergänzt fehlende Zeilen und prüft verwechselte Zeichen wie O/0 oder l/1.
2. In den **Änderungsvorschlägen** einen Treffer auswählen. Die Seite springt zur Fundstelle und zeigt den Kontext. **Annehmen** und **Ablehnen** entscheiden über den Vorschlag und wechseln weiter. Per Rechtsklick im Bild, im Lesetext und in der Liste stehen weitere Aktionen zur Verfügung. Die Vorschläge lassen sich nach Status, Konflikten, Glossar und Varianten filtern. Über **Treffergrenzen** lässt sich die aktuelle Markierung durch Ziehen im Lesetext oder zeichenweise anpassen. Treffer umfassen genau den sensiblen Wert, also den ganzen Namen ohne Anrede, Titel, Artikel oder Satzzeichen.
3. Unter **Nächste Prüfseite** erscheinen Scans und andere Seiten, die eine Sichtprüfung brauchen. Orange Rahmen markieren geplante Änderungen, rot gestrichelte Rahmen erkannte Unterschriften. Der grüne Rahmen zeigt den ausgewählten Treffer. Ein Klick auf einen Rahmen wählt den zugehörigen Vorschlag aus, ein Rechtsklick bietet seine Aktionen an. Violett gestrichelte Rahmen zeigen Wörter, die die OCR nur unsicher lesen konnte. **OCR-Zweifel** oder **F6** springt durch diese Wörter. Für eine zusätzliche Schwärzung ein Rechteck über Text ziehen oder eine Passage im Lesetext markieren und **Auswahl markieren …** wählen. Die Auswahl lässt sich schwärzen, entfernen oder als Person, Firma, Adresse oder andere Kategorie kennzeichnen. Sie erscheint in den Änderungsvorschlägen und gilt für alle gleich lautenden Stellen im Fall. Ein Rechteck ohne Text schwärzt den Bildbereich. Es erscheint in der Liste unter **Von Hand geschwärzte Bildbereiche**. **Exportvorschau** zeigt die Wirkung. **Seite geprüft · weiter** bestätigt die Seite und springt zur nächsten Prüfseite.
4. Erkannte Unterschriften stehen in der Liste unter **Unterschriften**. Sie werden standardmässig geschwärzt. **Ablehnen** belässt alle Unterschriften, per Rechtsklick lässt sich eine einzelne Erkennung entfernen.
5. **Fall abgleichen** (Strg+K) wendet alle Entscheidungen noch einmal auf alle Dokumente an. Gleiche Namen und Angaben erhalten überall dieselbe Kennung, fehlende Fundstellen werden ergänzt. Konflikte, mehrdeutige Kurzformen und gleich lautende, noch nicht markierte Stellen werden gemeldet, etwa nach einem Artikel oder in Kleinschreibung. Vor jedem Export läuft der Abgleich automatisch.
6. Kennungen werden fallweit fortlaufend in der Reihenfolge des ersten Auftretens vergeben, etwa `PERSON_001`, `PERSON_002`. Abgelehnte Vorschläge erzeugen keine Lücke. Kurzformen und Schreibvarianten wie «A. Weber», «Frau Weber», «Weber, Anna» oder «Mueller» für «Müller» erhalten automatisch die Kennung der vollständigen Schreibweise. In der Liste sind sie mit ≈ markiert und lassen sich per Rechtsklick lösen. Passt eine offene Kurzform zu mehreren Personen, verlangt der Export zuerst eine Entscheidung. Unter **Kennung bearbeiten** lassen sich Kategorie und Nummer festlegen, etwa `GERICHT_012`. Festgelegte und bereits exportierte Kennungen bleiben verbindlich, die übrigen rücken nach. Gleichlautende Namen verschiedener Personen lassen sich an der jeweiligen Fundstelle trennen.
7. **Exportieren** anklicken und den Fall freigeben. Standardmässig entstehen Dateien mit demselben Namen und Format in einem neuen Ausgabeordner. Gleichnamige Dateien aus verschiedenen Ordnern erhalten getrennte Unterordner. Der ursprüngliche Dateiname kann vertrauliche Angaben enthalten. Unter **Ausgabeoptionen** stehen PDF, Word und Text mit neutralen Namen zur Auswahl. **Exporttext kopieren** kopiert den zusätzlichen TXT-Export.

### So bleibt das Layout erhalten

- **PDF:** Die Seiten werden als Bilder mit eingebrannten Schwärzungen neu aufgebaut. Darunter liegt eine unsichtbare, bereinigte Textebene, damit der Export durchsuchbar und kopierbar ist. Kennungen stehen an der ursprünglichen Stelle in einer zur Zeile passenden Grösse. Ist die Stelle zu kurz, nutzt die Kennung den freien Raum daneben oder wird schmaler gesetzt. Nur wenn auch das nicht reicht, ergänzt das PDF eine Zuordnung am Seitenfuss.
- **Word aus Word-Dateien:** Die Originaldatei wird strukturell bereinigt. Bei einer Ganzseitenschwärzung wird das Dokument aus der geprüften Seitenansicht neu aufgebaut. Formatvorlagen, Fettdruck, Listen und Nummerierung, Tabellen, Kopf- und Fusszeilen, Fussnoten, Seitenränder sowie Seitenzahl- und Verzeichnisfelder bleiben erhalten. Abbildungen bleiben standardmässig sichtbar. Einfache eingebettete Bilder werden ohne ihre Metadaten neu gespeichert. Wenn eine Schwärzung ein Bild berührt oder die Bildposition unklar ist, kann Word die geprüfte Seite als bereinigtes Seitenbild erhalten. Unter **Ausgabeoptionen** lassen sich Word-Abbildungen entfernen. Kommentare, Änderungsverfolgung, versteckter Text, eingebettete Objekte, Hyperlinks und andere Feldbefehle, benutzerdefinierte Daten sowie Dokumenteigenschaften werden bereinigt. Ein Kontrolllauf prüft, dass kein geschwärzter Wert sichtbar bleibt. Lässt sich eine markierte Stelle nicht sicher übertragen, wird die Datei aus der geprüften Seitenansicht neu aufgebaut, und die Exportübersicht nennt den Grund.
- **Word aus PDF und Scans:** Seitengrösse, Ränder, Absätze, Einzüge, Ausrichtung, Überschriften, Schriftgrösse sowie fett und kursiv werden aus dem Seitenaufbau übernommen. Spalten werden mit Tabulatoren gesetzt, jede Seite beginnt auf einer neuen Seite.
- **Text:** Zeilen, Einrückungen, Spalten und Leerzeilen zwischen Absätzen bleiben erhalten. Jede Seite beginnt mit `--- Seite N ---`.

## Glossare

Unter **Glossare** (Strg+G) lassen sich Begriffe für künftige Runden, Projekte oder Fälle festlegen.

- **Kennzeichnen** markiert den Begriff in jedem Fall verbindlich mit Kategorie und Aktion, etwa Kennung, Schwärzen oder Entfernen. Varianten, durch Semikolon getrennt, erhalten dieselbe Kennung. Eine optionale feste Kennung wie `PERSON_100` gilt in jedem Fall, in dem sie noch frei ist. Mit **Nur vorschlagen** erscheint der Begriff in der Prüfung ohne vorgegebene Entscheidung.
- **Ausnehmen** sondert den Begriff aus. Er wird nie vorgeschlagen und nicht auf weitere Fundstellen übertragen, etwa die eigene Kanzlei oder das Bundesgericht.

Es lassen sich mehrere Glossare anlegen, zum Beispiel je Mandant oder Rechtsgebiet. Pro Fall wird gewählt, welche aktiv sind. Neue Fälle übernehmen die Glossare, die als **Automatisch in neuen Fällen** markiert sind. Glossare liegen unter `%LOCALAPPDATA%\RedactMe\Glossare` und sind mit dem Windows-Konto verschlüsselt. **Dieser Fall** speichert fallbezogene Begriffe in der Fallakte, auch solche aus **Begriff im Fall suchen**. Per Rechtsklick auf einen Vorschlag gelangt ein Begriff direkt in ein Glossar. Import und Export unterstützen JSON, CSV für Excel und Text mit einem Begriff je Zeile. Exportierte Glossardateien sind unverschlüsselt.

## Einen gespeicherten Fall fortführen

**Fall speichern** sichert Dateipfade, bereits analysierte Seiten, Prüfentscheidungen, Masken und Kennungen verschlüsselt in der lokalen Fallakte. Beim Export mit geöffnetem Falltresor wird die Fallakte ebenfalls gespeichert. Öffne später über **Fall öffnen** dieselbe Akte, füge weitere Dokumente hinzu und analysiere sie. Bestätigte Zuordnungen werden für passende Fundstellen wiederverwendet. **Nur neue Dateien** erstellt einen Nachtrag mit denselben Kennungen. Unter **Rückübersetzen** lässt sich die Antwort auf den Nachtrag mit demselben Tresor wiederherstellen.

Die Fallakte speichert Verweise auf die Originale. Geänderte Originale werden beim Öffnen erkannt. Zur visuellen Prüfung erzeugt RedactMe die Darstellung von Word-Dateien beim Öffnen erneut und vergleicht sie mit der gespeicherten Darstellung.

## Ganze Dateien rückübersetzen

**Rückübersetzen** verwendet den ursprünglich für den Fall verwendeten Tresor. Unterstützt sind PDF, DOC, DOCX, TXT, Markdown und Bildscans. Ziehe die Dateien ins Fenster und klicke auf **Exportieren**. Nach Wahl des Zielordners werden die Dateien eingelesen und rückübersetzt. Über **Kennungen prüfen** lässt sich vorab eine Vorschau mit bekannten und unbekannten Varianten öffnen. Mit **Kennung im Stapel übernehmen / belassen** oder per Rechtsklick lässt sich eine Zuordnung für die gesamte Auswahl ändern. Beim Ergänzen nutzt die Prüfung unveränderte Dateien wieder. Neue Texte können dieselben Kennungen verwenden, etwa `PERSON_001`, `Person 001` oder `Klagperson 001`. Der Reiter **Text einfügen** bleibt für kurze Antworten verfügbar.

Im Standard behalten rückübersetzte Dateien ihren Namen und Dateityp. Word, PDF und Scans behalten ihre sichtbare Darstellung, soweit die Fundstellen sicher zugeordnet werden können. Bei unsicherer Positionierung kann ein PDF aus dem rückübersetzten Text neu aufgebaut werden. Für Scans steht als Alternative **Text-PDF** zur Verfügung. Die Ausgabe enthält wieder Originaldaten. Unbekannte Kennungen bleiben stehen.

## Tastatur

| Taste | Aktion |
| --- | --- |
| Strg+O | Dateien hinzufügen |
| Strg+E | Export starten |
| Strg+S | Fallakte speichern |
| Strg+G | Glossare öffnen |
| Strg+K | Fall abgleichen |
| Klick auf einen Rahmen im Seitenbild | Zugehörigen Vorschlag auswählen |
| F6 | Zum nächsten unsicheren OCR-Wort springen |
| Strg+Umschalt+R | Rückübersetzung öffnen |
| Strg+Enter | Seite visuell bestätigen und weiter |
| F8 / Umschalt+F8 | Nächster / vorheriger Änderungsvorschlag |
| Bild auf / Bild ab | Vorherige / nächste Seite |
| Leertaste im Seitenbild | Original und Exportvorschau wechseln |
| Entf in der Fallakte | Datei aus der Auswahl entfernen |
| Entf in der Trefferliste | Wert im Export entfernen |
| Entf, Zurück oder Strg+Z im Seitenbild | Letzten manuell markierten Bereich zurücknehmen |

## Verknüpfungen prüfen

1. Wähle rechts die **neue Schreibweise** aus. Unter der Liste siehst du die Kennung und den Namen, der bei der Rückübersetzung eingesetzt wird. Die Markierung ≈ zeigt eine automatisch zugeordnete Variante. ↔ zeigt weitere Einträge mit geteilter Kennung.
2. Klicke auf **Verknüpfen** oder drücke Strg+L in der Liste. Suche nach Name oder Nummer, wähle die gewünschte Zielzeile und bestätige. Kontrolliere bei gleichlautenden Namen zuerst jede Fundstelle über **Nächste Stelle**. Per Rechtsklick kannst du eine einzelne Fundstelle als eigene Entität führen.
3. Gib den Namen oder die Kennung in die Suche der Hauptansicht ein. Die verknüpften Schreibweisen erscheinen zusammen. Unter **Verknüpfung lösen** kannst du eine Variante vor dem Export trennen. Eine bereits exportierte Zuordnung bleibt bestehen. Über **Mehr** erreichst du die Hauptschreibweise, die Begriffssuche und das Glossar.

## Umgang mit vertraulichen Unterlagen

Die passwortgeschützte Fallakte liegt in `%LOCALAPPDATA%\RedactMe\Tresore`. Sie enthält Originaltext und Zuordnungen in verschlüsselter Form. Temporäre Word-Renderings unter `%LOCALAPPDATA%\RedactMe\Arbeit` werden beim regulären Schliessen entfernt. Ein Absturz oder Stromausfall kann Arbeitsdateien zurücklassen. **Fall speichern** sichert auch eine unterbrochene Analyse.

OCR und Sprachmodelle können vertraulichen Freitext, Handschrift, Fotoinhalte und indirekte Identifikatoren übersehen. Prüfe die Seiten und Treffer vor der Freigabe. Bei schwer lesbaren Stellen kannst du Bereiche von Hand schwärzen. Reversible Kennungen sind Pseudonyme. Für die Weitergabe sind die verbleibenden Inhalte, das Berufsgeheimnis und die Bedingungen des konkreten KI-Dienstes relevant. [EDÖB zu KI und Datenschutz](https://www.edoeb.admin.ch/de/ki-und-datenschutz), [FAQ des Bundesamts für Justiz](https://www.bj.admin.ch/dam/bj/de/data/staat/datenschutz/faq-dsr.pdf)

## Quellcode und Prüfung

Das [Handoff für die Weiterentwicklung](HANDOFF.md) beschreibt den aktuellen Aufbau, den Neuaufbau der Entwicklungsumgebung und die wichtigsten Tests und offenen Punkte.

Aus dem Projektordner startet die Entwicklungsfassung mit `.venv\Scripts\python.exe Start.pyw`. Mit `.venv\Scripts\python.exe -m unittest discover -s tests -v` lassen sich die Tests mit erfundenen Daten wiederholen. `build.ps1` installiert und prüft neue Versionen direkt unter `Software\RedactMe`. Bei einem fehlgeschlagenen Installationstest wird die Vorversion wieder eingesetzt. Für ein zusätzliches ZIP zum Weitergeben gibt es `build.ps1 -Zip`.


## Lizenz und Beiträge

Der eigene Quellcode steht unter der [MIT-Lizenz](LICENSE). Für separat bezogene Komponenten gelten die jeweiligen [Drittanbieter-Lizenzen](DRITTANBIETER.md). Bitte verwende für Fehlermeldungen, Tests und Beiträge ausschliesslich erfundene Beispiele. Keine Akten, Screenshots mit Personendaten, Tresore oder echten Zugangsdaten veröffentlichen.
