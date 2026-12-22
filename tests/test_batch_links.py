from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, BoundedSemaphore
import unittest
from unittest.mock import patch

from PIL import Image
from tkinterdnd2 import TkinterDnD

from redactme.analysis import scan_batch
from redactme.glossary import compile_rules
from redactme.gui import App, CodeChoice
from redactme.identifiers import IdentifierDraft, suggest_aliases
from redactme.model import Document, Hit, Page, PSEUDONYM, WorkError, normalize


def person(name):
    return "PERSON", normalize(name)


def synthetic(index, name):
    path = Path(f"Beilage-{index}.pdf")
    page = Page(0, name, [], hits=[Hit(0, len(name), "PERSON", "Anrede")])
    return Document(path, path, str(index), [page], complete=True)


class BatchTest(unittest.TestCase):
    def test_two_scans_run_concurrently_but_publication_is_ordered(self):
        both = Barrier(2, timeout=8)
        published = []

        def scan(page, image, *args):
            both.wait()
            page.text = str(image.width)

        class FakeDetector:
            def scan_pages(self, texts, *args):
                return [[] for _ in texts]

        with TemporaryDirectory() as tmp, patch("redactme.analysis.ocr_workers", return_value=2), \
                patch("redactme.documents.OCR_SLOTS", BoundedSemaphore(2)), \
                patch("redactme.documents.scan_picture", side_effect=scan), \
                patch("redactme.documents.find_signatures"):
            folder = Path(tmp).resolve()
            paths = [folder / f"Bild-{i}.png" for i in range(3)]
            for index in (0, 1):
                Image.new("RGB", (80 + index, 100)).save(paths[index])
            _, stopped = scan_batch(paths, {}, {}, folder, 0, "de", False, FakeDetector,
                                    compile_rules([]), IdentifierDraft(), {}, lambda *_: None,
                                    published.append, lambda: False)
            self.assertFalse(stopped)
            self.assertEqual([doc.source for doc in published], paths)
            self.assertTrue(published[2].error)
            self.assertEqual([doc.pages[0].text for doc in published if doc.pages], ["80", "81"])

    def test_different_middle_initial_does_not_link(self):
        names = ["Anna M. Weber", "A. K. Weber", "A. M. Weber"]
        aliases, _ = suggest_aliases([(person(value), "PERSON", value) for value in names])
        self.assertNotIn(person(names[1]), aliases)
        self.assertEqual(aliases[person(names[2])], person(names[0]))


class LinkReviewTest(unittest.TestCase):
    def setUp(self):
        self.root = TkinterDnD.Tk()
        self.root.withdraw()
        self.app = App(self.root)
        self.addCleanup(self.app.destroy)
        self.app.glossary_cache = []
        self.app.documents = [synthetic(i, name) for i, name in enumerate(
            ("Anna Weber", "Weber", "Berta Keller", "A. Weber", "Anna Weber"))]
        self.app.sources = [doc.source for doc in self.app.documents]
        self.app.rebuild_files()
        self.app.regroup()

    def test_change_only_selected_spelling_then_separate_again(self):
        app = self.app
        alias, anna, berta = map(person, ("Weber", "Anna Weber", "Berta Keller"))
        self.assertEqual(app.code_for(alias), app.code_for(anna))
        app.apply_link(alias, app.code_for(berta))
        app.regroup()
        self.assertEqual(app.code_for(alias), app.code_for(berta))
        self.assertNotEqual(app.code_for(anna), app.code_for(berta))
        self.assertEqual(app.code_for(person("A. Weber")), app.code_for(anna))
        app.search.set("Berta")
        app.draw_groups()
        self.assertEqual(set(app.rows_by_group), {alias, berta})
        app.release_alias(alias)
        self.assertEqual(len(set(map(app.code_for, (alias, anna, berta)))), 3)
        self.assertEqual(len(app.groups[anna]), 2)

    def test_later_spelling_of_exported_person_is_editable(self):
        app = self.app
        app.draft = IdentifierDraft({"PERSON/anna weber": "PERSON_033"}, {"PERSON_033": "Anna Weber"},
                                    {"PERSON_033"}, {"PERSON/anna weber"})
        app.regroup()
        app.regroup()
        self.assertEqual(app.code_for(person("Weber")), "PERSON_033")
        app.release_alias(person("Weber"))
        self.assertNotEqual(app.code_for(person("Weber")), "PERSON_033")
        with self.assertRaises(WorkError):
            app.draft.fork().release(person("Anna Weber"))

    def test_ambiguous_later_document_needs_a_decision(self):
        app = self.app
        app.decide(person("Anna Weber"), PSEUDONYM)
        self.assertIn(person("Weber"), app.inherited)
        extra = synthetic(8, "Berta Weber")
        app.documents.append(extra)
        app.sources.append(extra.source)
        app.regroup()
        key = person("Weber")
        self.assertTrue(app.unresolved_alias(key))
        self.assertNotEqual(app.code_for(key), app.code_for(person("Anna Weber")))
        with patch.object(app, "error") as error:
            app.export()
            self.assertIn("Kurzform", error.call_args.args[0])
        app.apply_link(key, app.code_for(person("Berta Weber")))
        self.assertFalse(app.unresolved_alias(key))

    def test_dialog_refuses_renumbered_target(self):
        app = self.app
        key = person("Weber")
        target = app.code_for(person("Berta Keller"))
        original = app.code_for(key)

        def renumber(*args):
            app.draft.originals[target] = "Fiktiver Ersatz"
            return type("Result", (), {"result": target})()

        with patch("redactme.gui.CodeChoice", side_effect=renumber):
            app.link_code(key)
        self.assertEqual(app.code_for(key), original)
        self.assertIn("erneut", app.status.get())

    def test_review_controls_remain_visible_on_a_small_screen(self):
        root = self.root
        root.attributes("-alpha", 0)
        root.geometry("1000x640")
        root.deiconify()
        self.app.group_info.set("PERSON_001 → Anna Weber · Vorschlag · 7 Stellen · 3 Schreibweisen")
        self.app.group_context.set("Anhang.pdf · Seite 1\nFrau «Anna Weber» war dort tätig.")
        root.update()
        for button in self.app.controls:
            if button.winfo_class() == "TButton":
                self.assertGreater(button.winfo_height(), 18, button.cget("text"))
        self.assertGreater(self.app.group_tree.winfo_height(), 55)

    def test_search_dialog_does_not_preselect_an_unrelated_target(self):
        def check(dialog, *args):
            self.assertFalse(dialog.validate())
            self.assertEqual(dialog.listing.size(), 2)
            dialog.query.set("keller")
            self.assertEqual(dialog.listing.size(), 1)
            dialog.listing.selection_set(0)
            self.assertTrue(dialog.validate())
            dialog.apply()
            dialog.destroy()

        labels = {"PERSON_002 · Berta Keller": "PERSON_002", "PERSON_003 · Anna Weber": "PERSON_003",
                  "ORT_001 · Bern": "ORT_001"}
        with patch.object(CodeChoice, "wait_window", check), patch.object(CodeChoice, "wait_visibility"), \
                patch.object(CodeChoice, "grab_set"):
            dialog = CodeChoice(self.root, labels, "Weber", "PERSON")
        self.assertEqual(dialog.result, "PERSON_002")
