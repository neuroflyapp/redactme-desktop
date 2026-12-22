from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from docx import Document as WordDocument
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from redactme import casefile
from redactme.detect import EXTENDED, built_in_hits, find_repetitions, model_languages
from redactme.documents import prepare, read_pages, recognize
from redactme.export import burn, check_pdf_positions, export_case, plan
from redactme.identifiers import IdentifierDraft
from redactme.model import BLACK, Box, Hit, Page, PSEUDONYM, Word, WorkError
from redactme.vault import Vault


class CaseFileTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="redactme-case-test-", dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)

    def vault(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.path)}):
            return Vault.create("Fiktives Mandat", "Ein fiktives Tresorpasswort")

    def document(self, name, line):
        path = self.path / name
        page = Canvas(str(path))
        page.drawString(65, 750, line)
        page.save()
        document = prepare(path, self.path, 1)
        document.pages = list(read_pages(document, "auto"))
        document.complete = True
        return document

    def test_edited_identifier_and_alias_are_unique_and_locked_after_export(self):
        vault = self.vault()
        draft = vault.draft()
        exact = ("PERSON", "anna weber")
        alternate = ("PERSON", "a. weber")
        self.assertEqual(draft.edit(exact, "Anna Weber", "Person 42"), "PERSON_042")
        with self.assertRaises(WorkError):
            draft.edit(("PERSON", "jordan miller"), "Jordan Miller", "PERSON_042")
        draft.connect(alternate, "PERSON_042")
        self.assertEqual(draft.identifier("PERSON", "A. Weber", alternate), "PERSON_042")
        vault.commit(draft)
        self.assertEqual(vault.restore("Person 042"), "Anna Weber")
        with self.assertRaises(WorkError):
            vault.draft().edit(alternate, "A. Weber", "PERSON_043")

    def test_case_reopens_with_review_and_uses_same_identifier_in_new_file(self):
        vault = self.vault()
        original = self.document("Erste Datei.pdf", "Frau Anna Weber. Klage vom Montag.")
        page = original.pages[0]
        page.hits = built_in_hits(page.text)
        hit = next(hit for hit in page.hits if hit.category == "PERSON")
        group = hit.key(page.text)
        draft = vault.draft()
        draft.edit(group, "Anna Weber", "PERSON_042")
        page.approved = True
        page.masks.append(Box(.01, .8, .05, .9))
        output = export_case([original], self.path, ("Text",), {group: PSEUDONYM}, PSEUDONYM, vault,
                             lambda *_: None, lambda: False, draft)
        self.assertIn("PERSON_042", (output / "Dokument_001.txt").read_text(encoding="utf-8"))
        casefile.save(vault, [original.source], [original], draft, {group: PSEUDONYM}, [],
                      {"default": PSEUDONYM}, {casefile.identity(original)}, lambda: False)
        self.assertNotIn(b"Anna Weber", vault.path.read_bytes())
        reopened = Vault.open(vault.path, "Ein fiktives Tresorpasswort")
        restored, reopened_draft = casefile.load(reopened, self.path, lambda *_: None, lambda: False)
        self.assertEqual(restored[0].pages[0].masks, page.masks)
        self.assertTrue(restored[0].pages[0].approved)
        self.assertEqual(reopened.case_state["exported"], [list(casefile.identity(original))])

        followup = self.document("Neue Datei.pdf", "In the reply, Anna Weber answers the question.")
        followup_page = followup.pages[0]
        start = followup_page.text.index("Anna Weber")
        followup_page.hits = [Hit(start, start + len("Anna Weber"), "ORG", "Modell EN")]
        find_repetitions(restored + [followup], reopened_draft, changed={id(followup_page)})
        self.assertEqual(followup_page.hits[0].source, "Fallzuordnung")
        self.assertIn("PERSON_042", plan(followup_page, {}, PSEUDONYM, reopened_draft)[0])

        original.source.unlink()
        unavailable, _ = casefile.load(reopened, self.path, lambda *_: None, lambda: False)
        self.assertTrue(unavailable[0].error)
        self.assertEqual(casefile.identity(unavailable[0]), casefile.identity(original))

    def test_conflicting_homonyms_need_a_decision(self):
        vault = self.vault()
        document = self.document("Mehrdeutig.pdf", "Bern heisst anderswo auch eine Person.")
        page = document.pages[0]
        page.hits = [Hit(0, 4, "PERSON", "Anrede"), Hit(0, 4, "KANTON", "Rechtskontext")]
        find_repetitions([document], vault.draft())
        hit = page.hits[0]
        self.assertTrue(hit.conflict)
        self.assertTrue(hit.scope)
        with self.assertRaises(WorkError):
            export_case([document], self.path, ("Text",), {}, PSEUDONYM, vault,
                        lambda *_: None, lambda: False)
        output = export_case([document], self.path, ("Text",), {hit.key(page.text): BLACK}, PSEUDONYM, vault,
                             lambda *_: None, lambda: False)
        self.assertIn("[GESCHWÄRZT]", (output / "Dokument_001.txt").read_text(encoding="utf-8"))

    def test_retained_docx_layout_is_revalidated_on_reopen(self):
        source = self.path / "Fiktive Stellungnahme.docx"
        word = WordDocument()
        word.add_heading("Stellungnahme", level=1)
        word.add_paragraph("Frau Anna Weber. Mandatsnummer: MT-411.")
        word.save(source)
        document = prepare(source, self.path / "first", 1)
        document.pages = list(read_pages(document, "auto"))
        document.pages[0].approved = True
        document.complete = True
        vault = self.vault()
        casefile.save(vault, [source], [document], vault.draft(), {}, [], {}, set(), lambda: False)
        documents, _ = casefile.load(vault, self.path / "second", lambda *_: None, lambda: False)
        self.assertFalse(documents[0].error)
        self.assertTrue(documents[0].pages[0].approved)
        self.assertNotEqual(documents[0].path, document.path)

    def test_legal_categories_and_mixed_language(self):
        text = ("Mandantin: Anna Weber\nRegionalgericht Bern-Mittelland\nKanton Zürich\n"
                "Mandatsnummer: MT-48120\nUID CHE-123.456.789\nVertragsnummer: V-269\n"
                "BIC: POFICHBEXXX\nPolicennummer: P-800\nArt. 321 StGB")
        result = {(h.category, text[h.start:h.end]) for h in built_in_hits(text)}
        self.assertTrue({
            ("PERSON", "Anna Weber"), ("MANDAT", "MT-48120"), ("UID", "CHE-123.456.789"), ("VERTRAG", "V-269"),
            ("BIC", "POFICHBEXXX"), ("POLICE", "P-800"),
        } <= result)
        # Gerichte und Kantone sind keine Personendaten und erscheinen nur im erweiterten Umfang.
        self.assertFalse({category for category, _ in result} & {"GERICHT", "KANTON"})
        extended = {(h.category, text[h.start:h.end]) for h in built_in_hits(text, scope=EXTENDED)}
        self.assertTrue({("GERICHT", "Regionalgericht Bern-Mittelland"), ("KANTON", "Zürich")} <= extended)
        self.assertEqual(model_languages("Die Akten sind in der Sache für die Parteien und das Gericht nach der Verfügung relevant.", "auto"), ("de",))
        self.assertEqual(set(model_languages("Die Sache ist beim Gericht. This is the claim and it was filed for the parties.", "auto")), {"de", "en"})
        self.assertEqual(IdentifierDraft().edit(("GERICHT", "test"), "Test", "GERICHT_9"), "GERICHT_009")

    def test_pdf_falls_back_to_a_readable_identifier_and_requires_positions(self):
        image = Image.new("RGB", (1400, 500), "white")
        output = burn(image, [(Box(.2, .1, .205, .15), PSEUDONYM, "GERICHT_042")])
        self.assertGreater(output.height, image.height)
        text = " ".join(word[0] for word in recognize(output.crop((0, 500, output.width, output.height)), "de", 11))
        self.assertIn("GERICHT", text)
        self.assertIn("042", text)
        page = Page(0, "Bern", [Word(0, 4, None)], hits=[Hit(0, 4, "ORT", "Muster")])
        with self.assertRaises(WorkError):
            check_pdf_positions(page, {}, PSEUDONYM)
        page.masks.append(Box(0, 0, 1, 1))
        check_pdf_positions(page, {}, PSEUDONYM)


if __name__ == "__main__":
    unittest.main()
