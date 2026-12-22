from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path
import subprocess
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont
import pypdfium2 as pdfium
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from redactme import tesseract
from redactme.documents import (
    CaptureCancelled, missing_text, office_returncode, page_image, prepare, raster_regions,
    read_pages, read_scan, recognize_second, scan_picture,
)
from redactme.model import Box, Document, Page, Word


def scandata(text):
    image = Image.new("RGB", (580, 105), "white")
    ImageDraw.Draw(image).text((12, 20), text, fill="black", font=ImageFont.truetype("arial.ttf", 32))
    return image


class CaptureTest(unittest.TestCase):
    def mixed_page(self, hidden=False, rotation=0):
        buffer = BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=(500, 700))
        pdf.setPageRotation(rotation)
        header = pdf.beginText(20, 420)
        if hidden:
            header.setTextRenderMode(3)
        header.textLine("Dossier Zürich")
        pdf.drawText(header)
        pdf.drawImage(ImageReader(scandata("Vollmacht")), 25, 100, width=250, height=48)
        pdf.showPage()
        pdf.save()
        seen = []
        target = Box(0.1, 0.16, 0.9, 0.8)

        def pretend(image, language, intensive):
            seen.append(image.size)
            return [("Vollmacht", target, 98, ("t", 1))], []

        @contextmanager
        def memory_pdf(_):
            with pdfium.PdfDocument(buffer.getvalue()) as original:
                yield original

        document = Document(Path("mixed.pdf"), Path("mixed.pdf"), "")
        with patch("redactme.documents.open_pdf", side_effect=memory_pdf), patch(
            "redactme.documents.read_scan", side_effect=pretend
        ):
            page, = read_pages(document, "de", workers=1)
        self.assertEqual(len(seen), 1)
        self.assertTrue(page.text.endswith("Vollmacht"))
        return page, seen[0], target, memory_pdf

    def test_rotated_mixed_pdf_clips_ocr_and_maps_boxes_back(self):
        page, (width, height), target, memory_pdf = self.mixed_page(rotation=90)
        with memory_pdf(None) as pdf, closing(pdf[0]) as original:
            bounds, = raster_regions(original)
        self.assertLess(width * height, 400_000)
        self.assertIn("Dossier Z\u00fcrich", page.text)
        detected = page.words[-1].box
        self.assertAlmostEqual(detected.left, bounds.left + target.left * (bounds.right - bounds.left), delta=0.001)
        self.assertAlmostEqual(detected.top, bounds.top + target.top * (bounds.bottom - bounds.top), delta=0.001)

    def test_hidden_pdf_text_triggers_full_ocr_and_uncertainty(self):
        page, (width, height), _, _ = self.mixed_page(hidden=True)
        self.assertGreater(width * height, 5_000_000)
        self.assertIn("Dossier", [page.text[word.start:word.end] for word in page.uncertain()])

    def test_ocr_does_not_duplicate_visible_pdf_words(self):
        first = Box(0.08, 0.08, 0.8, 0.32)
        second = Box(0.08, 0.36, 0.8, 0.52)
        page = Page(0, "Müller–Weiss", [Word(0, len("Müller–Weiss"), first)])
        rows = [("Muller-Weiss", first, 88, ("t", 1)), ("Kanzlei", second, 98, ("t", 2))]
        with patch("redactme.documents.read_scan", return_value=(rows, [])):
            scan_picture(page, scandata("Müller–Weiss"), "de")
        self.assertEqual(page.text, "Müller–Weiss\nKanzlei")

    def test_missing_side_column_is_checked_even_when_line_is_covered(self):
        image = scandata("Klage     Verschollen")
        recognized = [("Klage", Box(0.012, 0.16, 0.19, 0.70), 99, ("t", 1))]
        self.assertTrue(missing_text(image, recognized))
        self.assertFalse(missing_text(image, [("Klage", Box(0, 0.10, 0.95, 0.8), 99, ("t", 1))]))

    def test_rapidocr_falls_back_only_for_the_line_without_word_positions(self):
        span = [[0, 0], [150, 0], [150, 20], [0, 20]]
        result = SimpleNamespace(
            boxes=[span, span],
            txts=["Anna Weber", "15. Juni"],
            scores=[0.98, 0.97],
            word_results=[[("Anna", 0.98, span), ("Weber", 0.98, span)], [("15", 0.97, span)]],
        )
        with patch("redactme.documents.second_ocr", return_value=lambda *args, **kw: result):
            rows = recognize_second(scandata("Anna Weber"))
        self.assertEqual([row[0] for row in rows], ["Anna", "Weber", "15. Juni"])

    def test_compact_stamp_uses_second_engine_to_recover_an_accent(self):
        image = scandata("Élodie Müller-Weiss")
        line = ("t", 1)
        native = [("Elodie", Box(0.05, 0.2, 0.15, 0.7), 97, line),
                  ("Müller-Weiss", Box(0.16, 0.2, 0.48, 0.7), 98, line),
                  ("4711", Box(0.52, 0.2, 0.62, 0.7), 98, line),
                  ("ZH", Box(0.63, 0.2, 0.7, 0.7), 98, line)]
        secondary = [("Élodie", native[0][1], 99, line)]
        with patch("redactme.documents.recognize", return_value=native), patch(
            "redactme.documents.recognize_second", return_value=secondary
        ) as comparison:
            rows, _ = read_scan(image, "de")
        comparison.assert_called_once()
        self.assertIn("Élodie", [row[0] for row in rows])

    def test_cancelled_ocr_does_not_block_preview_or_finish_pending_pages(self):
        buffer = BytesIO()
        pdf = canvas.Canvas(buffer)
        for _ in range(2):
            pdf.drawString(20, 20, "Synthetische Vorlage")
            pdf.showPage()
        pdf.save()
        cancelled, started, release = Event(), Event(), Event()

        @contextmanager
        def memory_pdf(_):
            with pdfium.PdfDocument(buffer.getvalue()) as document:
                yield document

        def blocked_scan(*args):
            started.set()
            release.wait(10)

        path = Path("synthetic.pdf")
        document = Document(path, path, "")
        with patch("redactme.documents.open_pdf", side_effect=memory_pdf), patch(
            "redactme.documents.scan_picture", side_effect=blocked_scan
        ), ThreadPoolExecutor(max_workers=2) as pool:
            pages = read_pages(document, "de", extra_ocr=True, workers=1, cancelled=cancelled.is_set)
            scanning = pool.submit(list, pages)
            try:
                self.assertTrue(started.wait(5))
                preview = pool.submit(page_image, document, 0, 155, pixel_limit=400_000)
                image, size = preview.result(timeout=4)
                self.assertLess(image.width * image.height, 410_000)
                self.assertAlmostEqual(image.width / image.height, size[0] / size[1], delta=0.005)
                cancelled.set()
                self.assertEqual(scanning.result(timeout=2), [])
            finally:
                release.set()

    def test_word_cancel_terminates_only_the_started_process_tree(self):
        command = ["soffice", "--headless"]
        process = Mock(pid=4321)
        process.communicate.side_effect = subprocess.TimeoutExpired(command, 0.2)
        process.poll.side_effect = [None, 0]
        with patch("redactme.documents.subprocess.Popen") as spawn, patch(
            "redactme.documents.subprocess.run"
        ) as stop:
            spawn.return_value.__enter__.return_value = process
            with self.assertRaises(CaptureCancelled):
                office_returncode(command, Path.cwd(), Mock(side_effect=[False, True]))
            self.assertEqual(stop.call_args.args[0][1:], ["/pid", "4321", "/t", "/f"])
            process.kill.assert_not_called()

    def test_word_render_is_reused_only_with_matching_source_and_layout_digests(self):
        source = Path("synthetic.docx").absolute()
        scratch = Path("capture-work").absolute()
        layout = scratch / "word-0001" / "synthetic.pdf"
        previous = Document(source, layout, "original-pdf", source_digest="original-word")
        replacement = scratch / "word-0002" / "synthetic.pdf"
        hashes = {source: "original-word", layout: "original-pdf", replacement: "new-pdf"}
        with patch.object(type(source), "resolve", return_value=source), patch(
            "redactme.documents.digest", side_effect=hashes.__getitem__
        ), patch("redactme.documents.convert_word", return_value=replacement) as converter:
            reused = prepare(source, scratch, 2, rendered=previous)
            self.assertEqual(reused.path, layout)
            self.assertFalse(reused.pages)
            converter.assert_not_called()
            hashes[layout] = "changed"
            fresh = prepare(source, scratch, 2, rendered=previous)
            self.assertEqual(fresh.path, replacement)
            converter.assert_called_once()

    def test_worker_engines_release_native_handles(self):
        before = len(tesseract.REGISTRY)
        with ThreadPoolExecutor(max_workers=1) as pool:
            def worker():
                self.assertIsNotNone(tesseract.engine("eng"))
                return len(tesseract.REGISTRY)
            self.assertEqual(pool.submit(worker).result(), before + 1)
        self.assertEqual(len(tesseract.REGISTRY), before)
