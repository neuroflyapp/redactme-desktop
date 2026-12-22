from pathlib import Path
import unittest

from redactme.casefile import load_page, page_record
from redactme.detect import built_in_hits, find_repetitions
from redactme.glossary import Entry, MARK, apply_rules, compile_rules
from redactme.identifiers import IdentifierDraft, suggest_aliases
from redactme.model import Box, Document, Page, Word


class WrappedTextTest(unittest.TestCase):
    def test_spans_and_case_record_survive_joined_line_breaks(self):
        text = "Frau Anna We-\r\n  ber, Frau Eva Meyer-\nKunz, Herr Leo Oﬀer­mann."
        page = Page(0, text, [])
        spans = (
            ("Anna We-\r\n  ber", "Anna Weber"),
            ("Eva Meyer-\nKunz", "Eva Meyer-Kunz"),
            ("Leo Oﬀer­mann", "Leo Offermann"),
        )
        page.hits = [hit for hit in built_in_hits(text) if hit.category == "PERSON"]
        self.assertEqual([(text[hit.start:hit.end], hit.value(text)) for hit in page.hits], list(spans))
        start = text.index("We-")
        continuation = text.index("ber")
        page.words = [Word(start, start + 3, Box(.2, .1, .3, .2)),
                      Word(continuation, continuation + 3, Box(.1, .3, .2, .4))]
        restored = load_page(page_record(page))
        hit = restored.hits[0]
        self.assertEqual(hit.key(text), ("PERSON", "anna weber"))
        self.assertEqual(restored.boxes(hit), [word.box for word in page.words])
        self.assertEqual(restored.hits, page.hits)

    def test_followup_uses_known_group_at_a_wrapped_occurrence(self):
        draft = IdentifierDraft()
        group = ("PERSON", "anna weber")
        code = draft.identifier("PERSON", "Anna Weber", group)
        draft.confirm(group)
        page = Page(0, "Bezug zur Nachricht von Anna We-\nber vom Mittwoch.", [])
        path = Path("synthetischer-nachtrag.pdf")
        find_repetitions([Document(path, path, "synthetisch", [page])], draft)
        self.assertEqual(len(page.hits), 1)
        hit = page.hits[0]
        self.assertEqual(page.text[hit.start:hit.end], "Anna We-\nber")
        self.assertEqual(hit.value(page.text), "Anna Weber")
        self.assertEqual(hit.source, "Fallzuordnung")
        self.assertEqual(draft.identifier(hit.category, hit.value(page.text), hit.key(page.text)), code)

    def test_glossary_and_structured_values_use_the_same_text_view(self):
        page = Page(0, "Frau Ana We­\nber.\nPassnummer:\nX12Q34\nIBAN ch93 0076 2011 6238 5295 7", [])
        records = {hit.category: hit.value(page.text) for hit in built_in_hits(page.text)}
        self.assertEqual(records["ID"], "X12Q34")
        self.assertEqual(records["IBAN"], "ch93 0076 2011 6238 5295 7")
        rules = compile_rules([Entry("Ana Weber", MARK, "PERSON")])
        self.assertEqual(apply_rules(page, rules), 1)
        self.assertEqual(page.hits[0].source, "Glossar")
        self.assertEqual(page.hits[0].key(page.text), ("PERSON", "ana weber"))


class AmbiguousNameTest(unittest.TestCase):
    def test_reordered_given_names_and_different_initials_remain_separate(self):
        names = ("Maria Eva Kunz", "Eva Maria Kunz", "Kunz, Maria Eva",
                 "Jon A. Baker", "Jon B. Baker", "Jon Baker", "J. Baker")
        entries = [(("PERSON", name.lower()), "PERSON", name) for name in names]
        aliases, hints = suggest_aliases(entries)
        self.assertEqual(aliases["PERSON", "kunz, maria eva"], ("PERSON", "maria eva kunz"))
        for name in ("eva maria kunz", "jon a. baker", "jon b. baker", "jon baker", "j. baker"):
            self.assertNotIn(("PERSON", name), aliases)
        self.assertIn(("PERSON", "jon baker"), hints)
        self.assertIn(("PERSON", "j. baker"), hints)
