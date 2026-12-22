from contextlib import closing
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import os
import unittest
from unittest.mock import patch

from docx import Document
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen.canvas import Canvas

from redactme.documents import open_pdf, prepare, read_pages
from redactme.export import export_case, plan
from redactme.identifiers import IdentifierDraft, find_codes, replace_codes
from redactme.model import Hit, PSEUDONYM, WorkError
from redactme.recovery import FORMATS, RecoveryFile, inspect_file, restore_batch
from redactme.recovery_ui import RecoveryDialog
from redactme.vault import Vault


ORIGINALS = {"PERSON_001": "Anna Weber", "PERSON_002": "Jordan Müller"}


def text_from_pdf(path):
    with open_pdf(path) as doc:
        result = []
        for index in range(len(doc)):
            with closing(doc[index]) as page, closing(page.get_textpage()) as text:
                result.append(text.get_text_range())
        return "\n".join(result)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="redactme-test-", dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)

    def inspect(self, path, number=1):
        return inspect_file(path, self.path, number, ORIGINALS, "auto", lambda *_: None, lambda: False)

    def test_variants_boundaries_and_ocr(self):
        source = "Person 001 für Klagperson 002. Defendant–002; PERSON_999 bleibt. xPERSON_001 und PERSON_001a."
        result = replace_codes(source, find_codes(source, ORIGINALS))
        self.assertEqual(result, "Anna Weber für Jordan Müller. Jordan Müller; PERSON_999 bleibt. xPERSON_001 und PERSON_001a.")
        self.assertEqual(replace_codes("PERSON 0O2", find_codes("PERSON 0O2", ORIGINALS, ocr=True)), "Jordan Müller")
        self.assertEqual(list(find_codes("PERSON 0O2", ORIGINALS)), [])

    def test_mixed_batch_word_pdf_rotated_scan_and_text(self):
        word = Document()
        word.add_heading("Schreiben zur Angelegenheit", level=1)
        paragraph = word.add_paragraph()
        paragraph.add_run("Person ").bold = True
        paragraph.add_run("001")
        paragraph.add_run(" für Klagperson 002.")
        word.sections[0].header.paragraphs[0].text = "Bezug PERSON_002"
        word.add_table(rows=1, cols=1).cell(0, 0).text = "PERSON_001"
        source_word = self.path / "Antwort mit Layout.docx"
        word.save(source_word)
        source_pdf = self.path / "Antwort.pdf"
        pdf = Canvas(str(source_pdf))
        pdf.drawString(55, 750, "Person 001 for Claimant 002. Unknown PERSON_999.")
        pdf.showPage()
        pdf.drawString(55, 750, "Second page also refers to PERSON_002.")
        pdf.save()
        source_scan = self.path / "Seitlich.jpg"
        im = Image.new("RGB", (1200, 720), "white")
        draw = ImageDraw.Draw(im)
        font = ImageFont.load_default(size=43)
        draw.text((65, 95), "Person 001 fuer Klagperson 002", font=font, fill="black")
        draw.text((65, 162), "Wiederholung: PERSON_002", font=font, fill="black")
        draw.text((65, 240), "Eine vollstaendige andere Akte.", font=font, fill="black")
        im.rotate(90, expand=True).save(source_scan, quality=96)
        source_text = self.path / "Antwort.md"
        source_text.write_text("**Person 001** und Klagperson 002.", encoding="utf-16")
        sources = [source_word, source_pdf, source_scan, source_text]
        batch = [self.inspect(path, index) for index, path in enumerate(sources, 1)]
        for document in batch:
            self.assertEqual({"PERSON_001", "PERSON_002"},
                             {match.code for unit in document.units for match in unit.matches if match.original},
                             document.source.suffix)
        output, count = restore_batch(batch, self.path, (FORMATS[0],), ORIGINALS, set(), lambda *_: None, lambda: False)
        self.assertEqual(count, 4)
        restored = Document(output / source_word.name)
        self.assertEqual(restored.paragraphs[0].style.name, "Heading 1")
        self.assertEqual(restored.paragraphs[1].text, "Anna Weber für Jordan Müller.")
        self.assertTrue(restored.paragraphs[1].runs[0].bold)
        self.assertEqual(restored.sections[0].header.paragraphs[0].text, "Bezug Jordan Müller")
        self.assertEqual(restored.tables[0].cell(0, 0).text, "Anna Weber")
        pdf_text = text_from_pdf(output / source_pdf.name)
        self.assertIn("Anna Weber for Jordan Müller", pdf_text)
        self.assertIn("Second page", pdf_text)
        self.assertIn("PERSON_999", pdf_text)
        with Image.open(output / source_scan.name) as restored_scan:
            self.assertEqual(restored_scan.format, "JPEG")
            self.assertGreaterEqual(restored_scan.height, restored_scan.width)
        self.assertNotEqual((output / source_scan.name).read_bytes(), source_scan.read_bytes())
        self.assertEqual((output / source_text.name).read_text(encoding="utf-16"), "**Anna Weber** und Jordan Müller.")

    def test_selection_and_changed_input(self):
        path = self.path / "answer.txt"
        path.write_text("PERSON_001 und PERSON_002", encoding="utf-8")
        result = self.inspect(path)
        missing = RecoveryFile(self.path / "missing.pdf", "", error="nicht lesbar")
        folder, count = restore_batch([missing, result], self.path, ("Text",), ORIGINALS, {"PERSON_002"},
                                      lambda *_: None, lambda: False)
        self.assertEqual(count, 1)
        self.assertEqual((folder / path.name).read_text(encoding="utf-8"), "Anna Weber und PERSON_002")
        skipped = self.path / "skipped.txt"
        skipped.write_text("PERSON_999", encoding="utf-8")
        previous = self.inspect(skipped)
        skipped.write_text("PERSON_002", encoding="utf-8")
        with self.assertRaisesRegex(WorkError, "übersprungene Quelldatei"):
            restore_batch([result, previous], self.path, ("Text",), ORIGINALS, set(), lambda *_: None, lambda: False)
        path.write_text("Changed", encoding="utf-8")
        with self.assertRaises(WorkError):
            restore_batch([result], self.path, ("Text",), ORIGINALS, set(), lambda *_: None, lambda: False)

    def test_text_pdf_keeps_extended_letters_in_restored_names(self):
        path = self.path / "response.txt"
        path.write_text("PERSON_002", encoding="utf-8")
        names = {"PERSON_002": "Łucja Černá"}
        result = inspect_file(path, self.path, 1, names, "auto", lambda *_: None, lambda: False)
        folder, count = restore_batch([result], self.path, ("Text-PDF",), names, set(),
                                      lambda *_: None, lambda: False)
        self.assertEqual(count, 1)
        self.assertIn(names["PERSON_002"], text_from_pdf(folder / "response.pdf"))

    def test_original_basenames_case_and_text_encoding_survive_a_collision(self):
        first, second = self.path / "eins", self.path / "zwei"
        first.mkdir()
        second.mkdir()
        one = first / "Antwort.Entwurf.TXT"
        two = second / "antwort.entwurf.txt"
        one.write_bytes(b"\xef\xbb\xbfPerson 001\r\n")
        two.write_bytes(b"Person 002\r\n")
        folder, count = restore_batch(
            [self.inspect(one), self.inspect(two)], self.path, (FORMATS[0],), ORIGINALS, set(),
            lambda *_: None, lambda: False,
        )
        self.assertEqual(count, 2)
        self.assertEqual((folder / "Datei 001" / one.name).read_bytes(), b"\xef\xbb\xbfAnna Weber\r\n")
        self.assertEqual((folder / "Datei 002" / two.name).read_bytes(), "Jordan Müller\r\n".encode())

    def test_export_action_reads_new_files_without_a_separate_inspection(self):
        source = self.path / "Antwort.txt"
        source.write_text("Person 001 / Person 999", encoding="utf-8")
        dialog = RecoveryDialog.__new__(RecoveryDialog)
        dialog.window = None
        dialog.paths = [source]
        dialog.documents = {}
        dialog.excluded = set()
        dialog.language = "auto"
        dialog.intensive = False
        dialog.vault = SimpleNamespace(originals=ORIGINALS)
        dialog.status = SimpleNamespace(set=lambda _: None)
        dialog.format = SimpleNamespace(get=lambda: FORMATS[0])
        dialog.stop = Event()
        dialog.events = Queue()
        completed = {}
        dialog.work = lambda kind, task: completed.update({kind: task()})
        with (patch("redactme.recovery_ui.local_home", return_value=self.path),
              patch("redactme.recovery_ui.filedialog.askdirectory", return_value=str(self.path))):
            dialog.export()
        checked, invalidated, reused, output, issue = completed["inspection"]
        self.assertFalse(issue)
        self.assertEqual((set(checked), invalidated, reused), ({source}, set(), 0))
        folder, count = output
        self.assertEqual(count, 1)
        self.assertEqual((folder / source.name).read_text(encoding="utf-8"), "Anna Weber / Person 999")

    def test_final_identifier_is_the_preview_identifier(self):
        path = self.path / "proof.pdf"
        pdf = Canvas(str(path))
        pdf.drawString(55, 750, "Anna Weber; Jordan Miller.")
        pdf.save()
        document = prepare(path, self.path, 1)
        document.pages = list(read_pages(document, "de"))
        page = document.pages[0]
        for value in ("Anna Weber", "Jordan Miller"):
            start = page.text.index(value)
            page.hits.append(Hit(start, start + len(value), "PERSON", "Textauswahl"))
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.path)}):
            vault = Vault.create("Probe", "Ein langes Testpasswort")
        draft = vault.draft()
        draft.identifier("PERSON", "Reserve")
        draft.identifier("PERSON", "Jordan Miller")
        draft.identifier("PERSON", "Anna Weber")
        preview, _ = plan(page, {}, PSEUDONYM, draft)
        output = export_case([document], self.path, ("Text",), {}, PSEUDONYM, vault,
                             lambda *_: None, lambda: False, draft)
        self.assertEqual((output / "Dokument_001.txt").read_text(encoding="utf-8").split("\n")[1], preview)
        self.assertEqual(vault.originals, {"PERSON_002": "Jordan Miller", "PERSON_003": "Anna Weber"})
        self.assertEqual(IdentifierDraft().identifier("PERSON", "Neue Person"), "PERSON_001")


if __name__ == "__main__":
    unittest.main()
