# Markt und Open Source für RedactMe

Stand 20. November 2026. Die Auswahl konzentriert sich auf Windows, Offline-Betrieb, Redaktion von PDF und Word, OCR und Prüfbarkeit. Funktionsangaben zu Fremdprodukten stammen aus deren Dokumentation. Die Quellstände der GitHub-Projekte liegen im Ordner `recherche`.

## Vergleich

| Produkt | Relevante Funktionen | Bedeutung für RedactMe |
| --- | --- | --- |
| Qvault (MIT) | Lokale Aktenredaktion, mehrere Erkennungsschichten, manuelle Auswahl in der Vorschau, pixelbasierte PDF-Redaktion, Bearbeitung von DOCX und Import von OCR-Modellen. | Engste Vorlage für Seitenprüfung und dauerhaft eingebrannte Schwärzungen. |
| Philter Desktop (Apache 2.0 für den Desktop-Quellcode) | Lokale Stapelbearbeitung, OCR, Filterregeln je Kontext, Bereinigung verborgener Inhalte und Kontrolllauf nach Export. Der Desktop bindet eine separate Erkennungsbibliothek ein. | Vorlage für Stapel, Kontrolllauf und ein eigenständiges Windows-Paket. |
| TheMoMatthias/Anonymizer (Lizenzdatei im geladenen Quellstand fehlt) | Presidio, OCR, Vorschau der Treffer, verschlüsselte Zuordnungen über Windows-Anmeldeinformationen und Skript für einen Offline-Build. | Vorlage für fallweite Prüfung und reversible Kennungen. Quellcode bleibt Referenzmaterial. |
| arcane-tl/anonymizer (MIT) | PDF/DOCX/TXT, getrennte Ausgabeformate und Prüfung vor der Ausgabe. Sprachregeln für Englisch und Finnisch, konfigurierbare Aktualisierungsprüfung. | Vorlage für unabhängige Exportformate und die Verbindung von Vorschau und Redaktion. |
| ReasonableRedactor (AGPL 3.0) und evanesco-offline | Ersteres bietet eine lokale PDF-Oberfläche mit Regeln für Aktenzeichen. Letzteres nutzt OCR-Koordinaten und brennt Schwärzungen in Seitenbilder ein. | Ideen für Aktenregeln und zuverlässige Redaktion von gescannten Seiten. |
| Adobe Acrobat Pro und ABBYY FineReader PDF | Acrobat sucht Begriffe und Muster und bereinigt verborgene PDF-Inhalte. ABBYY verbindet OCR und manuelle Redaktion erkannter Texte. | Etablierte Vorbilder für Markierung, Kontrolle und endgültiges Anwenden. |
| Tacitum | Windows, lokale Verarbeitung, mehrere Office-Formate, Sprachpaket für Deutsch und Wiederherstellung. Die Herstellerseite nennt dafür einen gesonderten Download. | Bestätigt den Nutzen eines lokalen Zuordnungstresors und eines vollständig vorbereiteten Offline-Pakets. |

Quellen zu Open Source. [Qvault](https://github.com/santacroce-tech/qvault), [Philter Desktop](https://github.com/philterd/PhilterDesktop), [TheMoMatthias/Anonymizer](https://github.com/TheMoMatthias/Anonymizer), [arcane-tl/anonymizer](https://github.com/arcane-tl/anonymizer), [ReasonableRedactor](https://github.com/ReasonableMedia/ReasonableRedactor), [evanesco-offline](https://github.com/BechirTr/evanesco-offline).

Quellen zu kommerziellen Angeboten. [Acrobat Pro](https://helpx.adobe.com/acrobat/desktop/protect-documents/redact-pdfs/redact-text.html), [ABBYY FineReader PDF](https://pdf.abbyy.com/media/w52judlj/users_guide_en.pdf), [Tacitum](https://tacitum.tools/de/).

## Auswahl für die Umsetzung

- **PDF:** PDFium liest Koordinaten und rendert die Originalansicht. Pillow brennt die ausgewählten Schwärzungen in neue Seitenbilder ein. Daraus entsteht ein frisches PDF. Dieses Vorgehen entfernt auch ursprüngliche PDF-Objekte, Anhänge, Metadaten und Textschichten aus dem Export. [pypdfium2 und Lizenzen](https://github.com/pypdfium2-team/pypdfium2)
- **OCR:** Tesseract mit deutschen und englischen Modellen liefert Wortrechtecke und Konfidenzen. Bei schwachen Ergebnissen versucht RedactMe zusätzlich RapidOCR mit lateinischem PaddleOCR-Modell. TrOCR Small wurde auf IAM-Handschrift trainiert und braucht für den Einsatz in Akten einen eigenen Test mit deutschen und englischen handschriftlichen Vorlagen. [Tesseract](https://tesseract-ocr.github.io/tessdoc/), [Tesseract Best](https://github.com/tesseract-ocr/tessdata_best), [RapidOCR-Modelle](https://rapidai.github.io/RapidOCRDocs/main/en/model_list/), [TrOCR Small](https://huggingface.co/microsoft/trocr-small-handwritten)
- **Erkennung:** Das Schichtenprinzip von Presidio und Qvault kombiniert Regelmuster, Sprachmodelle und eigene Begriffe. RedactMe nutzt spaCy-Modelle für Deutsch und Englisch und ergänzt sie um Regeln für Schweizer und deutsche Akten. Die Modelle sind für allgemeinen Text trainiert. Juristische Erkennungsqualität braucht eine gesonderte Abnahme. [Presidio](https://microsoft.github.io/presidio/analyzer/), [spaCy Deutsch](https://spacy.io/models/de), [spaCy Englisch](https://spacy.io/models/en)
- **Word:** LibreOffice rendert DOC und DOCX für die Seitenprüfung. Der Word-Export baut geprüften Text in einer frischen DOCX-Datei auf. Das PDF erhält die Seitenansicht. [LibreOffice Portable](https://hr.libreoffice.org/download/portable-versions/)

## Einsatz in der Schweizer Rechtspraxis

Der EDÖB weist darauf hin, dass das DSG auch auf KI-gestützte Bearbeitung anwendbar ist. Das Bundesamt für Justiz stellt bei der Anonymisierung darauf ab, ob eine Re-Identifikation durch Dritte noch möglich ist. Die Anwendung unterstützt die technische Redaktion und Freigabe. Für eine Weitergabe sind unter anderem verbleibende Identifikatoren, das Berufsgeheimnis und das konkrete KI-Angebot relevant. [EDÖB zu KI und Datenschutz](https://www.edoeb.admin.ch/de/ki-und-datenschutz), [FAQ des Bundesamts für Justiz](https://www.bj.admin.ch/dam/bj/de/data/staat/datenschutz/faq-dsr.pdf)
