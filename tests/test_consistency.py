"""Einheitliche Erkennung und Kennzeichnung über Dokumente, Tabellen, Auswahl und Unterschriften.

Alle Daten sind erfunden.
"""
import math
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from redactme import glossary
from redactme.detect import EXTENDED, Detector, built_in_hits, detection_text, find_repetitions, name_hits
from redactme.documents import signature_regions
from redactme.export import plan_page
from redactme.identifiers import IdentifierDraft, suggest_aliases
from redactme.model import (BLACK, KEEP, PSEUDONYM, SIGNATURE_KEY, Box, Document, Hit, Page, Region, Word)


def values(text, hits, category=None):
    return [text[hit.start:hit.end] for hit in hits if category is None or hit.category == category]


def table_page(cells, top=0.3):
    """Eine Tabellenzeile: Zellen mit weitem Abstand, Wörter in einer Zelle mit normalem Abstand."""
    text, words, left = "", [], 0.1
    for cell in cells:
        for token in cell.split():
            if text:
                text += " "
            start = len(text)
            text += token
            width = 0.011 * len(token)
            words.append(Word(start, len(text), Box(left, top, left + width, top + 0.015)))
            left += width + 0.006
        left += 0.12
    return Page(0, text, words)


class Fake:
    def __init__(self, name, pages):
        self.source = self.path = Path(name)
        self.digest = self.source_digest = name
        self.pages = pages


class DetectionConsistencyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.detector = Detector()

    def test_table_rows_keep_people_apart(self):
        page = table_page(["Anna Weber", "Thomas Brunner", "Maria Rossi"])
        hits = self.detector.scan(detection_text(page), "de")
        self.assertEqual(sorted(values(page.text, hits, "PERSON")), ["Anna Weber", "Maria Rossi", "Thomas Brunner"])
        # Ohne Geometrie trennt das Vornamenverzeichnis nebeneinanderstehende Namen.
        text = "Lea Meier-Huber Peter Keller und Weber, Anna sowie ANNA WEBER"
        self.assertEqual(values(text, name_hits(text)),
                         ["Lea Meier-Huber", "Peter Keller", "ANNA WEBER", "Weber, Anna"])

    def test_only_personal_data_is_suggested(self):
        text = ("Die Vermieterin erhöhte den Mietzins. Das Obergericht des Kantons Zürich entschied am Montag. "
                "Hiermit bestätigt die Klägerin die Unterschrift. Frau Anna Weber wohnt an der Seestrasse 4, "
                "8810 Horgen. The hearing was confirmed on Monday.")
        found = values(text, self.detector.scan(text, "auto"))
        for word in ("Vermieterin", "Mietzins", "Obergericht des Kantons Zürich", "Montag", "Hiermit",
                     "Unterschrift", "Zürich", "Monday"):
            self.assertFalse(any(word in value for value in found if value not in ("Seestrasse 4, 8810 Horgen",)),
                             f"{word} wurde vorgeschlagen: {found}")
        self.assertIn("Anna Weber", found)
        self.assertIn("Seestrasse 4, 8810 Horgen", found)
        self.assertIn("Obergericht des Kantons Zürich", values(text, built_in_hits(text, scope=EXTENDED)))

    def test_line_break_inside_a_name_and_birth_date(self):
        text = "Die Beklagte, Hans\r\nMueller, bestreitet dies. Geburtsdatum:\r\n03.07.1981."
        found = {(hit.category, text[hit.start:hit.end]) for hit in self.detector.scan(text, "de")}
        self.assertIn(("PERSON", "Hans\r\nMueller"), found)
        self.assertIn(("DATUM", "03.07.1981"), found)

    def test_names_from_one_document_are_found_in_all_others(self):
        first = Page(0, "Die Vereinbarung mit Weber ist gültig. Der Weber webt. Weber-Meier ist anders.", [])
        second = Page(0, "Frau Anna Weber unterschreibt.", [], hits=[Hit(5, 15, "PERSON", "Anrede")])
        documents = [Fake("a.pdf", [first]), Fake("b.pdf", [second])]
        find_repetitions(documents)
        self.assertEqual(values(first.text, first.hits), ["Weber"])
        entries = [((hit.category, hit.key(page.text)[1]), hit.category, hit.value(page.text))
                   for page in (first, second) for hit in page.hits]
        aliases, _ = suggest_aliases(entries)
        self.assertEqual(aliases[("PERSON", "weber")], ("PERSON", "anna weber"))


class IdentifierConsistencyTest(unittest.TestCase):
    def test_companies_with_different_legal_forms_stay_apart(self):
        entries = [(("FIRMA", "muster ag"), "FIRMA", "Muster AG"), (("FIRMA", "muster gmbh"), "FIRMA", "Muster GmbH"),
                   (("ORG", "muster"), "ORG", "Muster"), (("FIRMA", "helvetia ag"), "FIRMA", "Helvetia AG"),
                   (("ORG", "helvetia"), "ORG", "Helvetia")]
        aliases, hints = suggest_aliases(entries)
        self.assertNotIn(("FIRMA", "muster gmbh"), aliases)
        self.assertNotIn(("ORG", "muster"), aliases)
        self.assertIn(("ORG", "muster"), hints)
        self.assertEqual(aliases[("ORG", "helvetia")], ("FIRMA", "helvetia ag"))
        draft = IdentifierDraft()
        draft.renumber([([group], group[0], value) for group, _, value in entries[:2]])
        self.assertNotEqual(draft.assignments["FIRMA/muster ag"], draft.assignments["FIRMA/muster gmbh"])

    def test_single_first_name_follows_the_only_matching_person(self):
        entries = [(("PERSON", "hans müller"), "PERSON", "Hans Müller"), (("PERSON", "hans"), "PERSON", "Hans"),
                   (("PERSON", "anna weber"), "PERSON", "Anna Weber"), (("PERSON", "anna keller"), "PERSON", "Anna Keller"),
                   (("PERSON", "anna"), "PERSON", "Anna")]
        aliases, hints = suggest_aliases(entries)
        self.assertEqual(aliases[("PERSON", "hans")], ("PERSON", "hans müller"))
        self.assertNotIn(("PERSON", "anna"), aliases)
        self.assertIn(("PERSON", "anna"), hints)


class GlossaryConsistencyTest(unittest.TestCase):
    def test_a_shorter_glossary_term_does_not_shrink_a_full_name(self):
        page = Page(0, "Anna Weber und Herr Weber.", [], hits=[Hit(0, 10, "PERSON", "Namensmuster")])
        rules = glossary.compile_rules([glossary.Entry("Weber", category="PERSON")])
        glossary.apply_rules(page, rules)
        self.assertEqual(values(page.text, page.hits), ["Anna Weber", "Weber"])


class SignatureTest(unittest.TestCase):
    def test_signature_is_found_and_blacked_out(self):
        image = Image.new("L", (1700, 1200), 255)
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype("arial.ttf", 34)
        draw.text((150, 200), "Vollmacht für die Kanzlei", font=font, fill=0)
        draw.text((150, 700), "Unterschrift:", font=font, fill=0)
        points = [(420 + step * 1.4 + 30 * math.sin(step / 25), 715 + 30 * math.sin(step / 16) * math.cos(step / 40))
                  for step in range(400)]
        draw.line(points, fill=20, width=5)
        text = "Vollmacht für die Kanzlei\nUnterschrift:"
        words = [Word(0, 9, Box(150 / 1700, 200 / 1200, 330 / 1700, 236 / 1200)),
                 Word(26, 39, Box(150 / 1700, 700 / 1200, 360 / 1700, 736 / 1200))]
        found = signature_regions(image.convert("RGB"), words, text)
        self.assertEqual(len(found), 1)
        box, score = found[0]
        self.assertLess(box.left, 0.27)
        self.assertGreater(box.right, 0.55)
        page = Page(0, text, words, regions=[Region(box, score=score)])
        overlays = plan_page(page, {}, PSEUDONYM).overlays
        self.assertIn((box, BLACK, ""), overlays)
        self.assertNotIn((box, BLACK, ""), plan_page(page, {SIGNATURE_KEY: KEEP}, PSEUDONYM).overlays)
        # Eine Textseite ohne Unterschrift löst keinen Vorschlag aus.
        plain = Image.new("RGB", (1700, 1200), "white")
        ImageDraw.Draw(plain).text((150, 200), "Mit freundlichen Grüssen", font=font, fill="black")
        self.assertEqual(signature_regions(plain, [], "Mit freundlichen Grüssen"), [])


class ReviewInteractionTest(unittest.TestCase):
    def test_click_selection_marking_and_case_check(self):
        from tkinterdnd2 import TkinterDnD
        from redactme.gui import App

        root = TkinterDnD.Tk()
        root.withdraw()
        with patch.dict(os.environ, {"LOCALAPPDATA": str(Path.cwd() / ".build" / "test-interaction")}):
            app = App(root)
            app.glossary_cache = []
            text_a = "Kontakt: Lena Brandt, Mieterin. Danach meldete sich lena brandt erneut."
            text_b = "Brief an Lena Brandt wegen des Vertrags Z-55."
            box = Box(0.2, 0.3, 0.3, 0.33)
            start = text_a.index("Lena Brandt")
            page_a = Page(0, text_a, [Word(start, start + 4, box), Word(start + 5, start + 11, Box(0.31, 0.3, 0.4, 0.33))],
                          hits=[Hit(start, start + 11, "PERSON", "Namensmuster")])
            page_b = Page(0, text_b, [])
            sources = [Path("a.pdf"), Path("b.pdf")]
            app.sources = sources
            app.documents = [Document(sources[0], sources[0], "a", [page_a], complete=True),
                             Document(sources[1], sources[1], "b", [page_b], complete=True)]
            app.rebuild_files()
            app.regroup()
            image = Image.new("RGB", (400, 560), "white")
            with patch("redactme.gui.page_image", return_value=(image, (400, 560))):
                app.goto("d0p0")
                root.update()
                app.select_page()
                app.canvas_click(0.25, 0.31)
                root.update()
                self.assertEqual(app.selected_key(), ("PERSON", "lena brandt"))
                # Eine neue Auswahl erscheint als Vorschlag und gilt für alle Dokumente.
                code_start = text_b.index("Z-55")
                app.mark_value(page_b, code_start, code_start + 4, "AKTE", PSEUDONYM)
                self.assertIn(("AKTE", "z-55"), app.groups)
                self.assertEqual(app.selected_key(), ("AKTE", "z-55"))
                self.assertTrue(any(hit.category == "AKTE" for hit in page_b.hits))
                # Der Fallabgleich ergänzt den Namen im zweiten Dokument und meldet die klein geschriebene Stelle.
                added, unmarked, conflicts, _ = app.consistency_check(interactive=False)
                self.assertIn("Lena Brandt", values(text_b, page_b.hits))
                self.assertEqual([entry[4] for entry in unmarked], ["lena brandt"])
                app.add_unmarked(unmarked)
                self.assertEqual(len(app.groups[("PERSON", "lena brandt")]), 3)
                code = app.code_for(("PERSON", "lena brandt"))
                self.assertTrue(code.startswith("PERSON_"))
                # Ein gezogener Bildbereich ohne Text erscheint unter den von Hand geschwärzten Bereichen.
                app.add_mask(page_a, Box(0.6, 0.8, 0.9, 0.9))
                self.assertEqual(len(app.region_groups[("MASKE", "manuelle bereiche")]), 1)
                self.assertIn("rm", app.group_rows)
            app.destroy()


if __name__ == "__main__":
    unittest.main()
