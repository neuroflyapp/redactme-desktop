import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document as WordDocument
from PIL import Image, ImageDraw, ImageFont
from tkinterdnd2 import TkinterDnD

from . import casefile, glossary
from .detect import Detector
from .documents import open_pdf, prepare, read_pages, recognize_second, signature_regions
from .export import ORIGINAL_FORMAT, export_case
from .gui import App
from .model import PSEUDONYM, Box, Word
from .recovery import FORMATS, inspect_file, restore_batch
from .vault import Vault


def verify(log_path):
    report = {}
    try:
        root = TkinterDnD.Tk()
        root.withdraw()
        app = App(root)
        root.update_idletasks()
        root.tk.call("package", "present", "tkdnd")
        app.destroy()
        report["Oberfläche und Windows-Dateiablage"] = "OK"
        email = "anna.weber@example.test"
        with TemporaryDirectory(prefix="RedactMe-Test-", dir=log_path.resolve().parent) as temporary:
            folder = Path(temporary)
            os.environ["LOCALAPPDATA"] = temporary
            source = WordDocument()
            source.add_paragraph(f"Frau Anna Weber. E-Mail: {email}")
            docx = folder / "Probe mit Leerzeichen.docx"
            source.save(docx)
            scan = folder / "Scan.png"
            image = Image.new("RGB", (1200, 500), "white")
            draw = ImageDraw.Draw(image)
            draw.text((60, 100), f"Email: {email}", fill="black", font=ImageFont.load_default(size=36))
            image.save(scan)
            if not any(email in line[0] for line in recognize_second(image)):
                raise RuntimeError("Die zweite OCR konnte die Testadresse nicht lesen.")
            report["Zweite Offline-OCR"] = "OK"
            detector = Detector()
            docs = []
            for index, path in enumerate((docx, scan), 1):
                document = prepare(path, folder, index)
                document.pages = list(read_pages(document, "auto"))
                for page in document.pages:
                    if email not in page.text:
                        raise RuntimeError("Die Testadresse wurde im Dokument oder Scan nicht gelesen.")
                    page.hits = detector.scan(page.text, "auto")
                    page.approved = True
                docs.append(document)
            report["Word-Import und OCR"] = "OK"
            row = "Anna Weber Thomas Brunner Mietzins"
            found = {row[hit.start:hit.end] for hit in detector.scan(row, "de")}
            if not {"Anna Weber", "Thomas Brunner"} <= found or "Mietzins" in found or row in found:
                raise RuntimeError("Personen werden nicht sauber getrennt oder Sachbegriffe vorgeschlagen.")
            signed = Image.new("RGB", (1700, 1200), "white")
            pen = ImageDraw.Draw(signed)
            pen.text((150, 700), "Unterschrift:", fill="black", font=ImageFont.load_default(size=34))
            pen.line([(420 + step * 1.4 + 30 * math.sin(step / 25), 715 + 30 * math.sin(step / 16) * math.cos(step / 40))
                      for step in range(400)], fill=(20, 20, 20), width=5)
            cue = [Word(0, 13, Box(150 / 1700, 700 / 1200, 360 / 1700, 736 / 1200))]
            if not signature_regions(signed, cue, "Unterschrift:"):
                raise RuntimeError("Die Unterschriftenerkennung hat die Testunterschrift nicht gefunden.")
            report["Personentrennung und Unterschriften"] = "OK"
            vault = Vault.create("Fiktiver Fall", "Nur für den Installationstest")
            export_report = []
            exported = export_case(docs, folder, ("PDF", "Word", "Text"), {}, PSEUDONYM, vault,
                                   lambda *_: None, lambda: False, None, export_report)
            if not export_report[0].get("Word", "").startswith("Originalformatierung"):
                raise RuntimeError("Die Word-Ausgabe hat die Originalformatierung nicht übernommen.")
            for index in (1, 2):
                original = exported / f"Dokument_{index:03}"
                cleaned = original.with_suffix(".txt").read_text(encoding="utf-8")
                if email in cleaned or "EMAIL_001" not in cleaned:
                    raise RuntimeError("Die beiden Vorlagen verwenden keine gemeinsame Kennung.")
                if not original.with_suffix(".docx").is_file():
                    raise RuntimeError("Die Word-Ausgabe fehlt.")
                with open_pdf(original.with_suffix(".pdf")) as pdf:
                    if len(pdf) != 1:
                        raise RuntimeError("Die PDF-Ausgabe ist unvollständig.")
            if vault.restore("EMAIL_001") != email:
                raise RuntimeError("Die Kennung konnte nicht aufgelöst werden.")
            report["Fallkennungen, Tresor und drei Exportformate"] = "OK"
            original = export_case(docs, folder, (ORIGINAL_FORMAT,), {}, PSEUDONYM, vault,
                                   lambda *_: None, lambda: False)
            if {entry.name for entry in original.iterdir()} != {docx.name, scan.name}:
                raise RuntimeError("Der Export hat Dateinamen oder Originalformate verändert.")
            with Image.open(original / scan.name) as final_scan:
                if final_scan.format != "PNG":
                    raise RuntimeError("Das Format der exportierten Bilddatei stimmt nicht.")
            report["Originalnamen und Eingabeformate"] = "OK"
            first = vault.identifier("PERSON", "Mara Beispiel")
            second = vault.identifier("PERSON", "Jordan Beispiel")
            text = folder / "Neue Antwort.txt"
            text.write_text(f"{first} für Klagperson {second.split('_')[1]}.", encoding="utf-8")
            doc = inspect_file(text, folder, 3, vault.originals, "auto", lambda *_: None, lambda: False)
            restored, count = restore_batch([doc], folder, (FORMATS[0],), vault.originals, set(),
                                            lambda *_: None, lambda: False)
            actual = (restored / text.name).read_text(encoding="utf-8")
            if count != 1 or actual != "Mara Beispiel für Jordan Beispiel.":
                raise RuntimeError("Varianten von Kennungen wurden im Dateiexport nicht richtig ersetzt.")
            report["Rückübersetzung von Datei und Kennungsvarianten"] = "OK"
            stored = glossary.Glossary("", "Installationstest", [glossary.Entry("Mara Beispiel", category="PERSON")])
            glossary.save(stored)
            if [entry.term for item in glossary.list_glossaries() for entry in item.entries] != ["Mara Beispiel"]:
                raise RuntimeError("Das verschlüsselte Glossar konnte nicht gelesen werden.")
            report["Verschlüsseltes Glossar"] = "OK"
            reference = docs[1]
            reference.complete = True
            casefile.save(vault, [reference.source], [reference], vault.draft(), {}, [], {},
                          {casefile.identity(reference)}, lambda: False)
            opened = Vault.open(vault.path, "Nur für den Installationstest")
            saved, draft = casefile.load(opened, folder / "second", lambda *_: None, lambda: False)
            if not saved[0].complete or draft.identifier("PERSON", "Mara Beispiel") != first:
                raise RuntimeError("Fallakte oder stabile Kennung konnte nicht wiederverwendet werden.")
            report["Verschlüsselte Fallakte und Kennungen beim Wiederöffnen"] = "OK"
    except Exception as error:
        report["Fehler"] = f"{type(error).__name__}: {error}"
    log_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if "Fehler" in report else 0
