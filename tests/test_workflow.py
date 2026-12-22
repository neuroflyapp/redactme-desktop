from contextlib import closing
from pathlib import Path
import os
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document as WordDocument
from PIL import Image, ImageDraw, ImageFont, ImageStat
from reportlab.pdfgen.canvas import Canvas

from redactme.detect import Detector, term_hits
from redactme.documents import open_pdf, page_image, prepare, read_pages
from redactme.export import export_case
from redactme.model import BLACK, PSEUDONYM, RESOURCES, Box, WorkError
from redactme.vault import Vault


DE_EMAIL = "anna.weber@example.test"
EN_EMAIL = "jordan.reed@example.test"


class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.detector = Detector()

    def setUp(self):
        temp = TemporaryDirectory(prefix="redactme-test-", dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def analyze(self, path, ordinal=1):
        document = prepare(path, self.folder, ordinal)
        document.pages = list(read_pages(document, "auto"))
        for page in document.pages:
            page.hits = self.detector.scan(page.text, "auto")
        return document

    def native(self, rotate=0):
        path = self.folder / "Anwaltsakte Anna Weber.pdf"
        source = Canvas(str(path), pagesize=(595, 842))
        source.setAuthor(DE_EMAIL)
        source.setPageRotation(rotate)
        source.drawString(75, 750 if not rotate else 510, f"E-Mail: {DE_EMAIL}")
        source.drawString(75, 720 if not rotate else 490, "Frau Anna Weber. Geschäftsnummer: 4A_123/2024")
        source.showPage()
        source.save()
        return path

    def test_pdf_and_fresh_word_exports(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                document = self.analyze(self.native(rotation))
                page = document.pages[0]
                hits = [hit for hit in page.hits if hit.category == "EMAIL"]
                self.assertEqual(len(hits), 1)
                self.assertTrue(page.boxes(hits[0]))
                output = export_case([document], self.folder, ("Text", "Word", "PDF"), {}, BLACK,
                                     None, lambda *_: None, lambda: False)
                clean = (output / "Dokument_001.txt").read_text(encoding="utf-8")
                self.assertNotIn(DE_EMAIL, clean)
                self.assertNotIn("4A_123/2024", clean)
                self.assertIn("[GESCHWÄRZT]", clean)
                with ZipFile(output / "Dokument_001.docx") as archive:
                    for name in archive.namelist():
                        self.assertNotIn(DE_EMAIL.encode(), archive.read(name))
                result = output / "Dokument_001.pdf"
                with open_pdf(result) as pdf:
                    self.assertNotIn(DE_EMAIL, str(pdf.get_metadata_dict()))
                    with closing(pdf[0]) as rendered, closing(rendered.get_textpage()) as layer:
                        searchable = layer.get_text_range()
                        self.assertNotIn(DE_EMAIL, searchable)
                        self.assertNotIn("4A_123/2024", searchable)
                        self.assertIn("[GESCHWÄRZT]", searchable)
                document.path = result
                image, _ = page_image(document, 0)
                for box in page.boxes(hits[0]):
                    mask = image.crop((int(box.left * image.width), int(box.top * image.height),
                                       int(box.right * image.width), int(box.bottom * image.height)))
                    self.assertLess(max(ImageStat.Stat(mask).mean), 20, "Schwärzung muss im Seitenbild liegen")

    def test_ocr_review_and_redaction(self):
        path = self.folder / "Fiktiver Scan.pdf"
        image = Image.new("RGB", (1280, 800), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=38)
        draw.text((70, 90), f"Email: {EN_EMAIL}", font=font, fill="black")
        draw.text((70, 160), "Client: Jordan Reed", font=font, fill="black")
        draw.text((70, 230), "A signed statement is on file.", font=font, fill="black")
        image.save(path, "PDF", resolution=150)
        document = self.analyze(path)
        page = document.pages[0]
        self.assertIn(EN_EMAIL, page.text)
        self.assertTrue(page.note)
        page.hits = []
        email = term_hits(page.text, EN_EMAIL, "EMAIL")[0]
        box = page.boxes(email)[0]
        page.masks.append(Box(box.left, box.top, box.right, box.bottom))
        with self.assertRaises(WorkError):
            export_case([document], self.folder, ("PDF", "Text"), {}, BLACK, None, lambda *_: None, lambda: False)
        page.approved = True
        output = export_case([document], self.folder, ("PDF", "Text"), {}, BLACK, None, lambda *_: None, lambda: False)
        self.assertNotIn(EN_EMAIL, (output / "Dokument_001.txt").read_text(encoding="utf-8"))

    def test_word_input_and_case_vault(self):
        word = WordDocument()
        word.add_paragraph(f"Frau Anna Weber. E-Mail: {DE_EMAIL}")
        word.core_properties.comments = "hidden-original@example.test"
        path = self.folder / "test.docx"
        word.save(path)
        native = self.analyze(self.native())
        doc = self.analyze(path, 2)
        for document in (native, doc):
            self.assertIn(DE_EMAIL, document.pages[0].text)
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.folder)}):
            vault = Vault.create("Fiktiver Fall", "Ein rein fiktives Passwort")
        out = export_case([native, doc], self.folder, ("Text",), {}, PSEUDONYM, vault,
                          lambda *_: None, lambda: False)
        for number in (1, 2):
            clean = (out / f"Dokument_{number:03}.txt").read_text(encoding="utf-8")
            self.assertIn("EMAIL_001", clean)
            self.assertNotIn(DE_EMAIL, clean)
            self.assertNotIn("hidden-original@example.test", clean)
        self.assertNotIn(DE_EMAIL.encode(), vault.path.read_bytes())
        with self.assertRaises(WorkError):
            Vault.open(vault.path, "Ein falsches Passwort")
        opened = Vault.open(vault.path, "Ein rein fiktives Passwort")
        self.assertEqual(opened.restore("EMAIL_001"), DE_EMAIL)

    def test_reject_changed_and_failed_inputs(self):
        source = self.native()
        document = self.analyze(source)
        source.write_bytes(b"Different document")
        with self.assertRaises(WorkError):
            export_case([document], self.folder, ("Text",), {}, BLACK, None, lambda *_: None, lambda: False)
        self.assertFalse(list(self.folder.glob("Redigiert-*")))

    def test_legacy_doc(self):
        word = WordDocument()
        word.add_paragraph(f"Client Jordan Reed. Email: {EN_EMAIL}")
        source = self.folder / "reference.docx"
        word.save(source)
        office = next((RESOURCES / "office").glob("**/program/soffice.com"))
        command = [str(office), f"-env:UserInstallation={(self.folder / 'profile').as_uri()}",
                   "--headless", "--convert-to", "doc:MS Word 97", "--outdir", str(self.folder), str(source)]
        subprocess.run(command, cwd=self.folder, capture_output=True, timeout=600,
                       env={**os.environ, "TEMP": str(self.folder), "TMP": str(self.folder)},
                       creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        self.assertIn(EN_EMAIL, self.analyze(source.with_suffix(".doc")).pages[0].text)


if __name__ == "__main__":
    unittest.main()
