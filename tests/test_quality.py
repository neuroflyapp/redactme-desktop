"""Tests für präzise Erkennung, fortlaufende Kennungen, Glossare, Layout-Erhalt und OCR. Nur erfundene Daten."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document as WordDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PIL import Image, ImageDraw, ImageFont
import pypdfium2 as pdfium
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

from redactme import glossary
from redactme.detect import EXTENDED, Detector, built_in_hits, find_repetitions, iban_valid
from redactme.documents import fix_digits, prepare, read_pages, read_scan
from redactme.export import export_case, plan_page
from redactme.identifiers import IdentifierDraft, suggest_aliases
from redactme.layout import analyse, join_lines, render, text_page
from redactme.model import BLACK, KEEP, PSEUDONYM, Box, Hit, Page, Word, WorkError
from redactme.vault import Vault


def add_field(paragraph, instruction, result):
    for kind, text in (("begin", None), ("instr", instruction), ("separate", None), ("result", result), ("end", None)):
        run = paragraph.add_run()
        if kind == "instr":
            element = OxmlElement("w:instrText")
            element.text = text
            run._r.append(element)
        elif kind == "result":
            run.text = text
        else:
            element = OxmlElement("w:fldChar")
            element.set(qn("w:fldCharType"), kind)
            run._r.append(element)


def values(text, hits, category=None):
    return [text[hit.start:hit.end] for hit in hits if category is None or hit.category == category]


class DetectionTest(unittest.TestCase):
    def test_whole_values_without_titles_or_punctuation(self):
        text = ("Frau Anna M. Weber-Meier, Herrn Hans von Allmen und Mr. John O'Brien's Antrag.\n"
                "dass Herr Müller Beschwerde erhoben hat. Gegen die Muster Immobilien AG.\n"
                "Rechtsanwalt Dr. iur. Thomas Brunner, Kanzlei Huber & Partner AG\n"
                "Obergericht des Kantons Zürich; Kantonsgericht St. Gallen; KESB Bern\n")
        hits = built_in_hits(text)
        names = values(text, hits, "PERSON")
        for expected in ("Anna M. Weber-Meier", "Hans von Allmen", "John O'Brien", "Müller", "Thomas Brunner"):
            self.assertIn(expected, names)
        self.assertNotIn("Müller Beschwerde", names)
        firms = values(text, hits, "FIRMA")
        self.assertIn("Muster Immobilien AG", firms)
        self.assertIn("Huber & Partner AG", firms)
        # Gerichte und Behörden sind keine Personendaten; sie erscheinen nur im erweiterten Umfang.
        self.assertEqual(values(text, hits, "GERICHT"), [])
        courts = values(text, built_in_hits(text, scope=EXTENDED), "GERICHT")
        self.assertIn("Obergericht des Kantons Zürich", courts)
        self.assertIn("Kantonsgericht St. Gallen", courts)

    def test_structured_values_and_false_positives(self):
        text = ("Bahnhofstrasse 12, 8001 Zürich und Rue du Lac 12, 1003 Lausanne\n8400 Winterthur\n"
                "Tel. 044 123 45 67 · +41 (0)79 555 66 77 · Termin am 01.02.2024 12:30 Uhr.\n"
                "2024 wurde der Vertrag geschlossen. seit 20230101.\n"
                "IBAN CH93 0076 2011 6238 5295 7, NL91ABNA0417164300, XX12 3456 7890 1234\n"
                "Passnummer: X1234567 und Geburtsdatum: 3. Mai 1981. Art. 29 BV, BGE 140 III 115.")
        hits = built_in_hits(text)
        addresses = values(text, hits, "ADRESSE")
        self.assertIn("Bahnhofstrasse 12, 8001 Zürich", addresses)
        self.assertIn("Rue du Lac 12, 1003 Lausanne", addresses)
        self.assertIn("8400 Winterthur", addresses)
        self.assertFalse(any("2024" in value for value in addresses))
        phones = values(text, hits, "TEL")
        self.assertEqual(phones, ["044 123 45 67", "+41 (0)79 555 66 77"])
        self.assertEqual(values(text, hits, "IBAN"), ["CH93 0076 2011 6238 5295 7", "NL91ABNA0417164300"])
        self.assertIn("X1234567", values(text, hits, "ID"))
        self.assertIn("3. Mai 1981", values(text, hits, "DATUM"))
        self.assertFalse(any(text[hit.start:hit.end] in ("29 BV", "140 III 115") for hit in hits))
        self.assertTrue(iban_valid("CH93 0076 2011 6238 5295 7"))
        self.assertFalse(iban_valid("CH93 0076 2011 6238 5295 8"))

    def test_ocr_confusions_in_numbers(self):
        text = "AHV 756.l234.5678.97 und IBAN CH93 OO76 2O11 6238 5295 7"
        hits = built_in_hits(text, ocr=True)
        self.assertIn("756.l234.5678.97", values(text, hits, "AHV"))
        self.assertIn("CH93 OO76 2O11 6238 5295 7", values(text, hits, "IBAN"))
        self.assertEqual(fix_digits("2O11"), "2011")
        self.assertEqual(fix_digits("756.l234"), "756.1234")
        self.assertEqual(fix_digits("Oslo"), "Oslo")

    def test_models_do_not_extend_into_neighbouring_lines(self):
        detector = Detector()
        text = "Kanzlei Huber · Mandantin Anna Weber\nKlageschrift\nDie IBAN der Klägerin Anna Weber folgt."
        hits = detector.scan(text, "de")
        self.assertFalse(any("\n" in text[hit.start:hit.end] for hit in hits))
        self.assertNotIn("IBAN", values(text, hits))
        self.assertNotIn("Klageschrift", values(text, hits))

    def test_propagation_respects_capitalisation(self):
        class Doc:
            source_digest = digest = "x"

        page = Page(0, "Herr Post schreibt. Die post kam. Post folgt.", [])
        page.hits = [Hit(5, 9, "PERSON", "Anrede")]
        doc = Doc()
        doc.pages = [page]
        find_repetitions([doc])
        self.assertEqual(values(page.text, page.hits), ["Post", "Post"])


class IdentifierTest(unittest.TestCase):
    def test_gapless_order_of_first_appearance_with_fixed_codes(self):
        draft = IdentifierDraft()
        entities = [([("PERSON", name.lower())], "PERSON", name) for name in ("Anna Weber", "Jordan Reed", "Mara Kunz")]
        draft.renumber(entities)
        self.assertEqual([draft.assignments[f"PERSON/{name.lower()}"] for name in ("Anna Weber", "Jordan Reed", "Mara Kunz")],
                         ["PERSON_001", "PERSON_002", "PERSON_003"])
        # Wird eine Entität abgelehnt, rücken die übrigen nach.
        draft.renumber([entities[0], entities[2]])
        self.assertEqual(draft.assignments["PERSON/mara kunz"], "PERSON_002")
        # Eine bearbeitete Nummer bleibt fest, eine vorläufige weicht aus.
        self.assertEqual(draft.edit(("PERSON", "mara kunz"), "Mara Kunz", "PERSON_001"), "PERSON_001")
        draft.renumber([entities[0], entities[2]])
        self.assertEqual(draft.assignments["PERSON/anna weber"], "PERSON_002")
        self.assertEqual(draft.assignments["PERSON/mara kunz"], "PERSON_001")
        with self.assertRaises(WorkError):
            draft.edit(("PERSON", "anna weber"), "Anna Weber", "PERSON_001")
        draft.release(("PERSON", "mara kunz"))
        draft.renumber([entities[0], entities[2]])
        self.assertEqual(draft.assignments["PERSON/anna weber"], "PERSON_001")

    def test_locked_codes_stay_and_new_entities_continue(self):
        draft = IdentifierDraft({"PERSON/anna weber": "PERSON_001"}, {"PERSON_001": "Anna Weber"}, {"PERSON_001"})
        draft.renumber([([("PERSON", "neu person")], "PERSON", "Neu Person"),
                        ([("PERSON", "anna weber")], "PERSON", "Anna Weber")])
        self.assertEqual(draft.assignments["PERSON/neu person"], "PERSON_002")
        self.assertEqual(draft.assignments["PERSON/anna weber"], "PERSON_001")

    def test_variants_of_the_same_person(self):
        entries = [(("PERSON", value.lower()), "PERSON", value) for value in (
            "Anna Weber", "A. Weber", "Weber, Anna", "Anna M. Weber", "Webers", "Jordan Müller", "Mueller")]
        aliases, hints = suggest_aliases(entries)
        for variant in ("a. weber", "weber, anna", "anna m. weber", "webers"):
            self.assertEqual(aliases[("PERSON", variant)], ("PERSON", "anna weber"))
        self.assertEqual(aliases[("PERSON", "mueller")], ("PERSON", "jordan müller"))
        entries.append((("PERSON", "hans weber"), "PERSON", "Hans Weber"))
        aliases, hints = suggest_aliases(entries)
        self.assertNotIn(("PERSON", "webers"), aliases)
        self.assertIn(("PERSON", "webers"), hints)


class GlossaryTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="redactme-glossar-", dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)

    def test_encrypted_storage_import_and_application(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.path)}):
            item = glossary.Glossary("", "Mandate", [
                glossary.Entry("Anna Weber", category="PERSON", variants=["A. Weber"], code="PERSON_100"),
                glossary.Entry("Bundesgericht", glossary.EXCLUDE),
            ])
            glossary.save(item)
            stored = next((self.path / "RedactMe" / "Glossare").glob("*.glossar")).read_bytes()
            self.assertNotIn(b"Anna", stored)
            loaded = glossary.list_glossaries()
        self.assertEqual([entry.term for entry in loaded[0].entries], ["Anna Weber", "Bundesgericht"])
        rules = glossary.compile_rules(loaded[0].entries)
        page = Page(0, "Das Bundesgericht hört A. Weber und Anna Weber an.", [], hits=[Hit(4, 17, "ORG", "Modell DE")])
        glossary.apply_rules(page, rules)
        self.assertEqual([(hit.category, hit.source, page.text[hit.start:hit.end]) for hit in page.hits],
                         [("PERSON", "Glossar", "A. Weber"), ("PERSON", "Glossar", "Anna Weber")])
        self.assertEqual(rules.aliases[("PERSON", "a. weber")], ("PERSON", "anna weber"))
        self.assertEqual(rules.codes[("PERSON", "anna weber")], "PERSON_100")
        self.assertEqual(rules.decisions[("PERSON", "anna weber")], PSEUDONYM)
        csv_path = self.path / "liste.csv"
        glossary.export_file(loaded[0], csv_path)
        again = glossary.import_file(csv_path)
        self.assertEqual(again.entries[0].variants, ["A. Weber"])
        text_path = self.path / "liste.txt"
        text_path.write_text("# Kommentar\nMuster AG\n\nBeispiel GmbH\n", encoding="utf-8")
        self.assertEqual([entry.term for entry in glossary.import_file(text_path).entries], ["Muster AG", "Beispiel GmbH"])


class LayoutTest(unittest.TestCase):
    def test_lines_columns_and_paragraphs(self):
        text = "Titel\nErste Zeile eines Absatzes, die bis\nzum Rand reicht.\nName    Telefon\nAnna    044"
        lines = [(0.4, 0.05, 0.6), (0.1, 0.1, 0.9), (0.1, 0.13, 0.4), (0.1, 0.2, 0.3), (0.1, 0.23, 0.3)]
        words = []
        offset = 0
        for (left, top, right), line in zip(lines, text.split("\n")):
            position = left
            for token in line.split():
                start = text.index(token, offset)
                width = 0.012 * len(token)
                if token in ("Telefon", "044"):
                    position = 0.5
                words.append(Word(start, start + len(token), Box(position, top, position + width, top + 0.02)))
                position += width + 0.006
                offset = start + len(token)
        page = Page(0, text, words)
        layout = analyse(page)
        self.assertTrue(layout.lines[3].tabular)
        output = text_page(layout, text, [(text.index("Anna"), text.index("Anna") + 4, "PERSON_001")])
        self.assertIn("PERSON_001", output)
        rows = output.splitlines()
        self.assertEqual(rows[-2].index("Telefon"), rows[-1].index("044"))
        self.assertEqual(rows[0].strip(), "Titel")
        self.assertGreater(rows[0].index("Titel"), 10)
        self.assertEqual(render("abc def", [(0, 3, "X")]), "X def")

    def test_numbered_paragraph_with_hanging_indent_stays_one_paragraph(self):
        text = "1. Erste Zeile eines nummerierten Absatzes, die bis\nzum Rand reicht und weiterläuft.\n2. Zweiter Punkt"
        starts = {0: (0.1, 0.136), 1: (0.136, None), 2: (0.1, 0.136)}
        words = []
        offset = 0
        for number, line in enumerate(text.split("\n")):
            first, after = starts[number]
            position = first
            for index, token in enumerate(line.split()):
                start = text.index(token, offset)
                if index == 1 and after:
                    position = after
                width = 0.012 * len(token)
                words.append(Word(start, start + len(token), Box(position, 0.1 + 0.03 * number,
                                                                 position + width, 0.12 + 0.03 * number)))
                position += width + 0.006
                offset = start + len(token)
        layout = analyse(Page(0, text, words))
        self.assertEqual(len(layout.paragraphs), 2)
        self.assertLess(layout.paragraphs[0].first_left, layout.paragraphs[0].left)
        rows = text_page(layout, text, []).splitlines()
        self.assertEqual(rows[1].strip(), "zum Rand reicht und weiterläuft.")
        self.assertEqual(rows[1].index("zum"), rows[0].index("Erste"))
        self.assertEqual(rows[2], "")

    def test_label_across_line_break_does_not_leave_punctuation_at_line_start(self):
        text = "beantragt die Abweisung. Hans\r\nMueller, Seestrasse 4, bestreitet"
        spans = [(text.index("Hans"), text.index("Mueller") + 7, "PERSON_003")]
        second = text.index("\n") + 1
        self.assertEqual(render(text, spans, 0, text.index("\r")).strip(), "beantragt die Abweisung.")
        self.assertEqual(render(text, spans, second, len(text)), "PERSON_003, Seestrasse 4, bestreitet")
        self.assertEqual(render(text, spans), "beantragt die Abweisung. PERSON_003, Seestrasse 4, bestreitet")
        # Ohne folgendes Satzzeichen bleibt die Kennung, wo die Angabe beginnt.
        other = "vertreten durch Dr. Thomas\r\nBrunner vor Gericht"
        spans = [(other.index("Thomas"), other.index("Brunner") + 7, "PERSON_002")]
        self.assertEqual(render(other, spans, 0, other.index("\r")), "vertreten durch Dr. PERSON_002")
        self.assertEqual(render(other, spans, other.index("\n") + 1, len(other)), " vor Gericht")
        self.assertEqual(join_lines(["Abweisung.", ", bestreitet"]), "Abweisung., bestreitet")


class ExportLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.detector = Detector()

    def setUp(self):
        folder = TemporaryDirectory(prefix="redactme-layout-", dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)

    def analyze(self, source):
        document = prepare(source, self.path, 1)
        document.pages = list(read_pages(document, "de"))
        for page in document.pages:
            page.hits = self.detector.scan(page.text, "de", page.ocr)
            page.approved = True
        document.complete = True
        find_repetitions([document])
        return document

    def test_word_keeps_formatting_and_removes_hidden_content(self):
        word = WordDocument()
        word.core_properties.author = "Anna Weber"
        word.sections[0].header.paragraphs[0].text = "Mandantin Anna Weber"
        word.add_heading("Klageschrift", level=1)
        paragraph = word.add_paragraph()
        paragraph.add_run("Klägerin: ").bold = True
        paragraph.add_run("Anna Weber, E-Mail anna.weber@example.test")
        listed = word.add_paragraph("Die Klägerin Anna Weber verlangt Ersatz.", style="List Number")
        word.add_comment(listed.runs, text="Interne Notiz zu Anna Weber", author="Jordan Reed")
        table = word.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "Partei"
        table.cell(0, 1).text = "Anna Weber"
        hidden = word.add_paragraph().add_run("Versteckt Jordan Reed")
        hidden._r.get_or_add_rPr().append(OxmlElement("w:vanish"))
        add_field(word.add_paragraph("Link: "), ' HYPERLINK "mailto:jordan.reed@example.test" ', "Kontakt")
        add_field(word.sections[0].footer.paragraphs[0], " PAGE ", "1")
        source = self.path / "Fiktive Klage.docx"
        word.save(source)
        document = self.analyze(source)
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.path)}):
            vault = Vault.create("Probe", "Ein langes Testpasswort")
        report = []
        output = export_case([document], self.path, ("Word", "Text", "PDF"), {}, PSEUDONYM, vault,
                             lambda *_: None, lambda: False, None, report)
        self.assertEqual(report[0]["Word"], "Originalformatierung bereinigt")
        result = WordDocument(output / "Dokument_001.docx")
        self.assertEqual(result.paragraphs[0].style.name, "Heading 1")
        self.assertTrue(result.paragraphs[1].runs[0].bold)
        self.assertEqual(result.paragraphs[2].style.name, "List Number")
        self.assertIn("PERSON_001", result.paragraphs[1].text)
        self.assertIn("PERSON_001", result.tables[0].cell(0, 1).text)
        self.assertIn("PERSON_001", result.sections[0].header.paragraphs[0].text)
        with ZipFile(output / "Dokument_001.docx") as archive:
            self.assertFalse(any("comment" in name for name in archive.namelist()))
            content = b"".join(archive.read(name) for name in archive.namelist())
        for secret in (b"Anna Weber", b"anna.weber", b"Jordan", b"jordan", b"mailto", b"Interne Notiz", b"Versteckt"):
            self.assertNotIn(secret, content)
        self.assertIn(b"PAGE", content, "Seitenzahlen bleiben als Feld erhalten")
        self.assertTrue(any("Kontakt" in paragraph.text for paragraph in result.paragraphs))
        text = (output / "Dokument_001.txt").read_text(encoding="utf-8")
        self.assertIn("Klägerin: PERSON_001, E-Mail EMAIL_001", text)
        self.assertNotIn("Anna Weber", text)
        with pdfium.PdfDocument(output / "Dokument_001.pdf") as pdf:
            layer = pdf[0].get_textpage().get_text_range()
        self.assertIn("PERSON_001", layer)
        self.assertNotIn("anna.weber", layer)

    def test_pdf_layout_in_word_and_text(self):
        styles = getSampleStyleSheet()
        body = ("Die Klägerin Anna Weber, wohnhaft an der Bahnhofstrasse 12 in 8001 Zürich, erhebt gegen die "
                "Muster Immobilien AG Klage wegen mangelhafter Mietsache. Die Beklagte hat trotz mehrfacher "
                "Mahnung keine Abhilfe geschaffen und schuldet deshalb Ersatz.")
        source = self.path / "Fiktiv.pdf"
        SimpleDocTemplate(str(source), pagesize=A4).build([
            Paragraph("Klageschrift", styles["Title"]), Paragraph(body, styles["BodyText"]),
            Table([["Partei", "Vertreter", "Telefon"], ["Anna Weber", "Dr. Thomas Brunner", "044 123 45 67"]])])
        document = self.analyze(source)
        output = export_case([document], self.path, ("Word", "Text"), {}, BLACK, None,
                             lambda *_: None, lambda: False)
        text = (output / "Dokument_001.txt").read_text(encoding="utf-8")
        self.assertIn("Die Klägerin [GESCHWÄRZT], wohnhaft", text)
        rows = [line for line in text.splitlines() if "Telefon" in line or "Dr. [GESCHWÄRZT]" in line]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].index("Vertreter"), rows[1].index("Dr."))
        result = WordDocument(output / "Dokument_001.docx")
        title = result.paragraphs[0]
        self.assertEqual(title.text, "Klageschrift")
        self.assertEqual(title.alignment, 1)
        self.assertTrue(title.runs[0].bold)
        body_paragraph = next(p for p in result.paragraphs if p.text.startswith("Die Klägerin"))
        self.assertIn("Mietsache. Die Beklagte", body_paragraph.text)
        self.assertNotIn("Anna", body_paragraph.text)
        self.assertAlmostEqual(result.sections[0].page_width.pt, 595.3, delta=1)

    def test_kept_occurrence_stays_and_plan_is_precise(self):
        page = Page(0, "Anna Weber, und Anna Weber.", [Word(0, 4, None), Word(5, 11, None), Word(12, 15, None),
                                                         Word(16, 20, None), Word(21, 27, None)])
        page.hits = [Hit(0, 10, "PERSON", "Modell DE"), Hit(16, 26, "PERSON", "Modell DE", "x:0:16:26:einzeln")]
        result = plan_page(page, {page.hits[1].key(page.text): KEEP}, BLACK)
        self.assertEqual(result.text, "[GESCHWÄRZT], und Anna Weber.")


class ReviewTest(unittest.TestCase):
    def test_guided_review_reuses_the_original_and_shows_the_export_effect(self):
        from tkinterdnd2 import TkinterDnD
        from redactme.gui import App
        from redactme.model import Document

        root = TkinterDnD.Tk()
        root.withdraw()
        app = App(root)
        self.addCleanup(app.destroy)
        app.glossary_cache = []
        self.assertEqual(app.guide_button.cget("text"), "Dateien hinzufügen")

        source = Path("fiktiv.pdf")
        app.sources = [source]
        app.rebuild_files()
        self.assertEqual(app.guide_button.cget("text"), "1 Datei analysieren")

        value = "Änne Weber"
        text = f"Prüfung: {value}."
        start = text.index(value)
        box = Box(0.1, 0.4, 0.13, 0.44)
        hit = Hit(start, start + len(value), "PERSON", "Textauswahl")
        page = Page(0, text, [Word(start, hit.end, box, 40)], "OCR-Prüfung", hits=[hit])
        app.documents = [Document(source, source, "beispiel", [page], complete=True)]
        app.rebuild_files()
        app.regroup()
        self.assertEqual(app.guide_button.cget("text"), "1 Seite visuell prüfen")

        image = Image.new("RGB", (300, 420), "white")
        with patch("redactme.gui.page_image", return_value=(image, (300, 420))) as render_page:
            app.guided_review()
            root.update()
            app.select_page()
            app.select_group(hit.key(text))
            root.update()
            self.assertEqual(render_page.call_count, 1)
        self.assertIn(value, app.text.get("1.0", "end"))
        self.assertEqual(app.ocr_button.cget("text"), "OCR-Zweifel (1)")
        app.jump_uncertain()
        self.assertIn("1 von 1", app.status.get())

        app.toggle_preview()
        preview = app.text.get("1.0", "end")
        self.assertIn("PERSON_001", preview)
        self.assertNotIn(value, preview)
        scroll_region = tuple(map(int, app.canvas.cget("scrollregion").split()))
        self.assertEqual(scroll_region[3], app.picture.height() + 22)
        app.decide(hit.key(text), BLACK)
        self.assertNotIn("PERSON_001", app.text.get("1.0", "end"))
        app.approve()
        self.assertEqual(app.guide_button.cget("text"), "Export vorbereiten")

    def test_variants_follow_main_spelling_and_numbering_stays_gapless(self):
        from tkinterdnd2 import TkinterDnD
        from redactme.gui import App
        from redactme.model import Document

        root = TkinterDnD.Tk()
        root.withdraw()
        with patch.dict(os.environ, {"LOCALAPPDATA": str(Path.cwd() / ".build" / "test-review")}):
            app = App(root)
            text = "Jordan Reed und Anna Weber. A. Weber und Frau Weber bestätigen."
            spans = [("Jordan Reed", "Modell DE"), ("Anna Weber", "Modell DE"), ("A. Weber", "Modell DE"),
                     ("Weber", "Anrede")]
            hits, offset = [], 0
            for value, source in spans:
                start = text.index(value, offset)
                hits.append(Hit(start, start + len(value), "PERSON", source))
                offset = start + len(value)
            source = Path("fiktiv.pdf")
            document = Document(source, source, "x", [Page(0, text, [], hits=hits)], complete=True)
            app.sources, app.documents = [source], [document]
            app.regroup()
            codes = lambda: {key[1]: app.draft.assignments.get("/".join(key)) for key in app.groups}
            self.assertEqual(codes(), {"jordan reed": "PERSON_001", "anna weber": "PERSON_002",
                                       "a. weber": "PERSON_002", "weber": "PERSON_002"})
            anna = ("PERSON", "anna weber")
            app.decide(("PERSON", "jordan reed"), KEEP)
            self.assertEqual(codes()["anna weber"], "PERSON_001")
            app.decide(anna, KEEP)
            app.decide(anna, PSEUDONYM)
            self.assertEqual(app.actions[("PERSON", "a. weber")], PSEUDONYM)
            self.assertEqual(app.actions[("PERSON", "weber")], PSEUDONYM)
            self.assertEqual(codes()["weber"], "PERSON_001")
            app.destroy()


class OcrTest(unittest.TestCase):
    def test_skewed_low_contrast_scan(self):
        image = Image.new("L", (2000, 900), 255)
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("arial.ttf", 34)
        lines = ["Klägerin: Anna Weber-Meier, Bahnhofstrasse 12", "IBAN CH93 0076 2011 6238 5295 7",
                 "E-Mail: anna.weber@example.test"]
        for index, line in enumerate(lines):
            draw.text((120, 150 + index * 80), line, font=font, fill=70)
        skewed = image.rotate(3.0, expand=True, fillcolor=255).convert("RGB")
        rows, notes = read_scan(skewed, "auto")
        text = " ".join(row[0] for row in rows)
        for value in ("Anna Weber-Meier", "CH93 0076 2011 6238 5295 7", "anna.weber@example.test"):
            self.assertIn(value, text)
        self.assertTrue(any("Schräglage" in note for note in notes))
        self.assertTrue(all(row[1].right - row[1].left < 0.5 for row in rows), "Wortgenaue Rechtecke")


if __name__ == "__main__":
    unittest.main()
