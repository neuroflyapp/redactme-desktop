from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image
from tkinterdnd2 import TkinterDnD

from redactme.export import ORIGINAL_FORMAT
from redactme.gui import App
from redactme.model import Box, Document, Hit, Page, Word


class BackgroundReviewTest(unittest.TestCase):
    def test_review_and_span_edit_survive_a_running_job(self):
        root = TkinterDnD.Tk()
        root.withdraw()
        app = App(root)
        finished = Event()
        source = Path("fiktiv.pdf")
        later = Path("weitere-fiktive-datei.pdf")
        text = "Anna Weber"
        old = Hit(0, len(text) - 1, "PERSON", "Modell DE")
        replacement = Hit(old.start, old.end, "FIRMA", "Wiederholung im Fall")
        word = Word(0, len(text), Box(0.1, 0.1, 0.3, 0.15), 45)
        document = Document(source, source, "test", [Page(0, text, [word], hits=[old])], complete=True)

        def scan(paths, existing, reusable, work, ordinal, language, intensive, detector,
                 rules, draft, decisions, notify, publish, cancelled, scope=None):
            notify("Datei 2/2 · Texterfassung", 100, 200)
            publish(document)
            while not (finished.wait(0.05) or cancelled()):
                pass
            return [(source, 0, [old], [replacement])], False

        def await_poll(condition):
            deadline = monotonic() + 45
            while not condition() and monotonic() < deadline:
                root.update()
                sleep(0.015)
            self.assertTrue(condition(), "Die Oberfläche hat den Hintergrundstand nicht übernommen.")

        try:
            app.glossary_cache = []
            app.temporary = SimpleNamespace(name=str(Path.cwd() / ".build"), cleanup=lambda: None)
            app.sources = [source, later]
            app.rebuild_files()
            image = Image.new("RGB", (80, 100), "white")
            with patch("redactme.gui.scan_batch", side_effect=scan), \
                 patch("redactme.gui.page_image", return_value=(image, (80, 100))) as render:
                self.assertEqual([name for name, flag in app.format_vars.items() if flag.get()], [ORIGINAL_FORMAT])
                self.assertTrue(app.keep_images.get())
                app.analyze()
                await_poll(lambda: app.current is not None and app.progress_text.get() == "50 %")
                self.assertTrue(app.busy and app.can_review())
                self.assertEqual(app.current[0].source, source)
                self.assertEqual(render.call_args.kwargs["pixel_limit"], 450_000)
                app.change_zoom(50)
                self.assertEqual(render.call_args.kwargs["pixel_limit"], 2_200_000)
                app.replace_hit_span(document.pages[0], old, 0, len(text))
                self.assertEqual(document.pages[0].hits[0].value(text), text)
                finished.set()
                await_poll(lambda: not app.busy)
                self.assertEqual(app.progress_text.get(), "100 %")
                edited, = document.pages[0].hits
                self.assertEqual((edited.category, edited.source), ("PERSON", "Treffergrenze"))
        finally:
            finished.set()
            app.cancelled.set()
            app.destroy()

