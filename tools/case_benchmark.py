"""Realistischer, erfundener Mehrdokument-Fall zur Messung von Erkennung, Kennungen und Export.

Aufruf aus dem Projektordner:
    .venv\\Scripts\\python.exe tools\\case_benchmark.py [Arbeitsordner]

Der Fall enthält Word-Dateien, digitale PDFs mit Tabellen und einen Scan mit Unterschrift. Personen und
Organisationen kommen in mehreren Schreibweisen über die Dokumente verteilt vor. Gemessen werden
übersehene Angaben, Fehltreffer, verschmolzene Personen, uneinheitliche Kennungen und Reste im Export.
"""
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("RM_ROOT", str(ROOT)))

from docx import Document as WordDocument  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import getSampleStyleSheet  # noqa: E402
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table  # noqa: E402

# Wahrheitsdaten: Entität → (Kategorie-Familie, Schreibweisen im Text)
ENTITIES = {
    "anna": ("PERSON", ["Anna Weber", "Frau Weber", "A. Weber", "Weber, Anna", "ANNA WEBER"]),
    "hans": ("PERSON", ["Hans Müller", "Herr Müller", "Hans Mueller"]),
    "brunner": ("PERSON", ["Dr. Thomas Brunner", "Thomas Brunner", "RA Brunner"]),
    "rossi": ("PERSON", ["Maria Rossi"]),
    "reed": ("PERSON", ["Jordan Reed", "Mr Reed"]),
    "peter": ("PERSON", ["Peter Keller"]),
    "lea": ("PERSON", ["Lea Meier-Huber"]),
    "muster_ag": ("ORG", ["Muster Immobilien AG"]),
    "muster_gmbh": ("ORG", ["Muster GmbH"]),
    "helvetia": ("ORG", ["Helvetia Versicherungen AG"]),
    "kanzlei": ("ORG", ["Huber & Partner AG"]),
}
STRUCTURED = ["anna.weber@example.test", "+41 44 123 45 67", "CH93 0076 2011 6238 5295 7", "756.1234.5678.97",
              "Bahnhofstrasse 12, 8001 Zürich", "03.07.1981", "LB230045-O/U", "hans.mueller@example.test",
              "079 555 66 77", "Seestrasse 4, 8810 Horgen"]
# Wörter, die nicht vorgeschlagen werden sollten (keine Personendaten).
NOT_SENSITIVE = ["Bundesgericht", "Mietzins", "Mietzinses", "Schadenersatz", "Klageschrift", "Sachverhalt",
                 "Rechtsbegehren", "Montag", "Dezember", "Beschwerde", "Gericht", "Vermieterin", "Klägerin",
                 "Obergericht", "Zivilkammer", "Art. 271 OR", "BGE 140 III 115", "Eingabe", "Mietvertrag",
                 "Wohnung", "Kündigung", "Parteien", "Rechtsanwalt", "Mahnung", "Frist", "Kosten"]


def font(size, bold=False):
    for name in (("arialbd.ttf" if bold else "arial.ttf"), "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def build_case(folder):
    folder.mkdir(parents=True, exist_ok=True)
    # 1. Klageschrift als Word mit Tabelle, Kopfzeile und Liste.
    word = WordDocument()
    word.sections[0].header.paragraphs[0].text = "Huber & Partner AG · Rechtsanwälte"
    word.add_heading("Klageschrift", level=1)
    word.add_paragraph("An das Obergericht des Kantons Zürich, II. Zivilkammer")
    paragraph = word.add_paragraph()
    paragraph.add_run("Klägerin: ").bold = True
    paragraph.add_run("Anna Weber, Bahnhofstrasse 12, 8001 Zürich, E-Mail anna.weber@example.test")
    word.add_paragraph("vertreten durch Dr. Thomas Brunner, Huber & Partner AG")
    word.add_paragraph("Beklagte: Muster Immobilien AG, vertreten durch Hans Müller")
    word.add_heading("Sachverhalt", level=2)
    word.add_paragraph("Frau Weber mietet seit 2019 eine Wohnung der Muster Immobilien AG. Der Mietzins wurde am "
                       "Montag erhöht. Herr Müller teilte dies per E-Mail mit. Die Muster GmbH ist eine andere "
                       "Gesellschaft und nicht Partei.", style="List Number")
    word.add_paragraph("Die Klägerin verlangt Schadenersatz gemäss Art. 271 OR und BGE 140 III 115.",
                       style="List Number")
    table = word.add_table(rows=3, cols=3)
    for row, values in enumerate((("Partei", "Vertreter", "Telefon"),
                                  ("Anna Weber", "Thomas Brunner", "+41 44 123 45 67"),
                                  ("Hans Müller", "Maria Rossi", "079 555 66 77"))):
        for column, value in enumerate(values):
            table.cell(row, column).text = value
    word.add_paragraph("IBAN der Klägerin: CH93 0076 2011 6238 5295 7, AHV 756.1234.5678.97, "
                       "Geburtsdatum: 03.07.1981. Geschäftsnummer: LB230045-O/U")
    word.add_paragraph("Mit freundlichen Grüssen")
    word.add_paragraph("RA Brunner")
    word.save(folder / "01 Klageschrift Weber.docx")

    # 2. Antwort als digitales PDF mit Tabelle zweier Namen pro Zeile.
    styles = getSampleStyleSheet()
    story = [Paragraph("Klageantwort", styles["Title"]),
             Paragraph("In Sachen Weber, Anna gegen Muster Immobilien AG beantragt die Beklagte die Abweisung. "
                       "Hans Mueller, Seestrasse 4, 8810 Horgen, bestreitet die Kündigung. A. Weber habe die "
                       "Frist versäumt. Die Mahnung vom Dezember blieb unbeantwortet.", styles["BodyText"]),
             Spacer(1, 10),
             Table([["Mieterin", "Vermieterin"], ["Anna Weber", "Hans Müller"], ["Lea Meier-Huber", "Peter Keller"]]),
             Spacer(1, 10),
             Paragraph("Die Kosten trägt die Klägerin. E-Mail des Vertreters: hans.mueller@example.test",
                       styles["BodyText"]),
             Paragraph("Helvetia Versicherungen AG ist Haftpflichtversicherer der Vermieterin.", styles["BodyText"])]
    SimpleDocTemplate(str(folder / "02 Klageantwort.pdf"), pagesize=A4).build(story)

    # 3. Englische Korrespondenz als PDF.
    story = [Paragraph("Letter", styles["Title"]),
             Paragraph("Dear Mr Reed, we refer to the claim of Anna Weber against Muster Immobilien AG. "
                       "Jordan Reed, counsel for Helvetia Versicherungen AG, confirmed the hearing on Monday. "
                       "Please contact Dr. Thomas Brunner.", styles["BodyText"])]
    SimpleDocTemplate(str(folder / "03 Letter Reed.pdf"), pagesize=A4).build(story)

    # 4. Scan mit Unterschrift.
    image = Image.new("L", (2480, 1754), 255)
    draw = ImageDraw.Draw(image)
    lines = ["Vollmacht", "", "Hiermit bevollmächtigt ANNA WEBER, Bahnhofstrasse 12, 8001 Zürich,",
             "die Kanzlei Huber & Partner AG, namentlich Dr. Thomas Brunner, sie im Verfahren",
             "gegen die Muster Immobilien AG zu vertreten.", "", "Zürich, 3. Dezember 2024",
             "", "", "", "Unterschrift:"]
    y = 160
    for line in lines:
        draw.text((180, y), line, font=font(40, bold=line == "Vollmacht"), fill=20)
        y += 72
    # Handschriftliche Unterschrift als Schleifenlinie rechts neben «Unterschrift:».
    points = []
    for step in range(400):
        t = step / 400 * 4 * math.pi
        points.append((560 + step * 1.6 + 40 * math.sin(t * 1.7), 905 + 38 * math.sin(t) * math.cos(t * 0.6)))
    draw.line(points, fill=30, width=6)
    draw.line([(600, 960), (1100, 940)], fill=30, width=5)
    image.convert("RGB").save(folder / "04 Vollmacht Scan.pdf", "PDF", resolution=300)
    return sorted(folder.glob("0*"))


def flatten(text):
    return " ".join(text.split())


def output_texts(folder):
    import pypdfium2 as pdfium

    texts = {}
    for path in sorted(folder.rglob("*")):
        if path.suffix.lower() == ".txt":
            texts[path.name] = path.read_text(encoding="utf-8")
        elif path.suffix.lower() == ".docx":
            with ZipFile(path) as archive:
                xml = "".join(archive.read(name).decode("utf-8", "replace") for name in archive.namelist()
                              if name.endswith(".xml"))
            texts[path.name] = re.sub(r"<[^>]+>", " ", xml)
        elif path.suffix.lower() == ".pdf":
            pdf = pdfium.PdfDocument(path)
            texts[path.name] = "\n".join(pdf[index].get_textpage().get_text_range() for index in range(len(pdf)))
            pdf.close()
    return texts


def run(work):
    os.environ["LOCALAPPDATA"] = str(work / "local")
    sources = build_case(work / "akten")
    from tkinterdnd2 import TkinterDnD
    from redactme.gui import App
    from redactme.model import PSEUDONYM

    root = TkinterDnD.Tk()
    root.withdraw()
    app = App(root)

    def wait():
        while app.busy:
            root.update()
            time.sleep(0.03)
        root.update()

    started = time.monotonic()
    app.accept_paths([str(path) for path in sources])
    app.analyze()
    wait()
    analysis_time = time.monotonic() - started
    report = {"Analysezeit (s)": round(analysis_time, 1)}
    groups = app.groups
    values = {key: flatten(entries[0][2].value(entries[0][1].text)) for key, entries in groups.items()}

    # Zuordnung der Gruppen zu Wahrheitsdaten.
    def entity_of(value):
        folded = value.casefold()
        for name, (_, variants) in ENTITIES.items():
            if any(folded == variant.casefold() or folded == re.sub(r"^(dr\.|ra|frau|herr|mr)\s+", "",
                                                                     variant.casefold()) for variant in variants):
                return name
        return None

    codes = {}
    false_positive = []
    merged = []
    for key, value in values.items():
        action = app.actions.get(key, app.default.get())
        code = app.code_for(key) if action == PSEUDONYM and not app.conflict(key) else action
        entity = entity_of(value)
        if entity:
            codes.setdefault(entity, set()).add(code)
        elif not any(item.casefold() in value.casefold() for item in STRUCTURED):
            false_positive.append(f"{key[0]}: {value}")
        hits = [name for name, (_, variants) in ENTITIES.items() if sum(
            variant.split()[-1].casefold() in value.casefold() for variant in variants[:1]) and len(value.split()) >= 4]
        if len(hits) > 1 and key[0] == "PERSON":
            merged.append(value)
    report["Gruppen"] = len(groups)
    if os.environ.get("BENCH_VERBOSE"):
        report["Alle Gruppen"] = [
            f"{key[0]} | {values[key]} | {sorted({entry[2].source for entry in groups[key]})} | "
            f"{app.code_for(key) if app.actions.get(key, app.default.get()) == PSEUDONYM and not app.conflict(key) else '-'}"
            f" | {app.alias_of.get(key, '')} | {app.conflict(key) or ''}"
            for key in groups]
    report["Fehltreffer"] = sorted(false_positive)
    report["Verschmolzene Personen"] = merged
    report["Kennungen je Entität"] = {name: sorted(found) for name, found in codes.items()}
    report["Uneinheitliche Entitäten"] = sorted(name for name, found in codes.items() if len(found) > 1)
    report["Übersehene Entitäten"] = sorted(set(ENTITIES) - set(codes))
    shared = {}
    for name, found in codes.items():
        for code in found:
            shared.setdefault(code, set()).add(name)
    report["Kennungen für mehrere Entitäten"] = {code: sorted(names) for code, names in shared.items()
                                                 if len(names) > 1 and "_" in code}
    all_text = " ".join(page.text for doc in app.documents for page in doc.pages)
    marked = {flatten(hit.value(page.text)).casefold() for doc in app.documents for page in doc.pages
              for hit in page.hits}
    report["Nicht markierte strukturierte Angaben"] = [item for item in STRUCTURED if item.casefold() not in marked
                                                        and flatten(item) in flatten(all_text)]
    report["Unnötig markierte Begriffe"] = [word for word in NOT_SENSITIVE if word.casefold() in marked]

    # Fallabgleich wie in der Oberfläche, danach alle Seiten als geprüft bestätigen und exportieren.
    added, unmarked, conflicts, ambiguous = app.consistency_check(interactive=False)
    report["Fallabgleich"] = {"ergänzt": added, "nicht markiert": [entry[4] for entry in unmarked],
                              "Konflikte": len(conflicts), "Mehrdeutig": len(ambiguous)}
    report["Unterschriften"] = len(app.region_groups.get(("UNTERSCHRIFT", "unterschriften"), []))
    for doc in app.documents:
        for page in doc.pages:
            page.approved = True
    out = work / "export"
    out.mkdir(exist_ok=True)
    for name, flag in app.format_vars.items():
        flag.set(True)
    with patch("redactme.gui.messagebox.askyesno", return_value=True), \
            patch("redactme.gui.filedialog.askdirectory", return_value=str(out)), \
            patch("redactme.gui.simpledialog.askstring", side_effect=["Fall", "ein langes passwort", "ein langes passwort"]), \
            patch("redactme.gui.messagebox.showinfo", side_effect=lambda *a, **k: None), \
            patch("redactme.gui.messagebox.showwarning", side_effect=lambda t, m, **k: report.setdefault("Warnungen", []).append(m)):
        for key in list(app.groups):
            if app.conflict(key):
                app.decide(key, PSEUDONYM, resolved=True)
        started = time.monotonic()
        app.export()
        wait()
    report["Exportzeit (s)"] = round(time.monotonic() - started, 1)
    if app.latest_export is None:
        report["Export"] = "fehlgeschlagen: " + app.status.get()
    else:
        texts = output_texts(app.latest_export)
        leaks = {}
        parts = set()
        for _, variants in ENTITIES.values():
            for variant in variants:
                for part in re.split(r"[\s,]+", variant):
                    if len(part) >= 4 and part.casefold() not in ("frau", "herr", "immobilien", "versicherungen",
                                                                    "partner", "gmbh"):
                        parts.add(part.casefold())
        for name, text in texts.items():
            flat = flatten(text).casefold()
            found = [part for part in parts if re.search(r"(?<![\w-])" + re.escape(part) + r"(?![\w-])", flat)]
            found += [item for item in STRUCTURED if flatten(item).casefold() in flat]
            if found:
                leaks[name] = sorted(set(found))
        report["Reste im Export"] = leaks
        vault_codes = set(app.vault.originals) if app.vault else set()
        report["Exportierte Kennungen"] = len(vault_codes)
        in_files = {}
        for name, text in texts.items():
            for code in set(re.findall(r"\b[A-Z]+_\d{3}\b", text)):
                in_files.setdefault(code, set()).add(name)
        report["Kennungen ohne Tresoreintrag"] = sorted(set(in_files) - vault_codes)
    app.destroy()
    return report


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / ".build" / f"case-{int(time.time())}"
    result = run(folder)
    print(json.dumps(result, ensure_ascii=False, indent=1))
