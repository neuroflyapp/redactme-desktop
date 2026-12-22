"""Synthetische Regressionen für vertrauliche Word-Inhalte ausserhalb der sichtbaren Standardabsätze."""
from io import BytesIO
from pathlib import Path
import unittest
from zipfile import ZipFile

from docx import Document as WordDocument
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree

from redactme.docx_redact import DocxFallback, Replacement, redact_docx
from redactme.export import BLACKED, plan_page, write_word
from redactme.layout import analyse
from redactme.model import BLACK, Box, Document, Page, Word


class WordPrivacyTest(unittest.TestCase):
    def test_private_formatting_labels_are_neutralized_without_losing_style(self):
        source, target = BytesIO(), BytesIO()
        word = WordDocument()
        style = word.styles.add_style("Musterpartei Vertraulich", WD_STYLE_TYPE.PARAGRAPH)
        style.font.bold = True
        paragraph = word.add_paragraph("Musterpartei Vertraulich", style)
        bookmark = OxmlElement("w:bookmarkStart")
        bookmark.set(qn("w:id"), "1")
        bookmark.set(qn("w:name"), "MusterparteiVertraulich")
        paragraph._p.append(bookmark)
        paragraph._p.append(etree.Comment("Musterpartei Vertraulich"))
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), "PAGEREF MusterparteiVertraulich")
        paragraph._p.append(field)
        word.save(source)

        text = paragraph.text
        redact_docx(source, target, [text], [Replacement(0, 0, len(text), "PERSON_001", text)],
                    {}, "Dokument_001")

        with ZipFile(target) as archive:
            xml = b"".join(archive.read(name) for name in archive.namelist())
        self.assertNotIn(b"Musterpartei", xml)
        result = WordDocument(target).paragraphs[0]
        self.assertEqual(result.text, "PERSON_001")
        self.assertTrue(result.style.font.bold)
        self.assertTrue(result.style.name.startswith("Formatvorlage "))

    def test_hidden_text_in_character_style_requires_visual_rebuild(self):
        source = BytesIO()
        word = WordDocument()
        style = word.styles.add_style("Unsichtbar", WD_STYLE_TYPE.CHARACTER)
        style.font.hidden = True
        word.add_paragraph("Sichtbarer Inhalt").add_run("Verborgener Probeinhalt", style)
        word.save(source)
        with self.assertRaises(DocxFallback):
            redact_docx(source, BytesIO(), ["Sichtbarer Inhalt"], [], {}, "Dokument_001")

    def test_footer_sweep_handles_sharp_s_and_combining_diacritics(self):
        source, target = BytesIO(), BytesIO()
        word = WordDocument()
        body = "Unvertraulicher Haupttext des Beispiels."
        footer = "Straße Zürich"
        word.add_paragraph(body)
        word.sections[0].footer.paragraphs[0].text = "Straße Zu\u0308rich"
        word.save(source)
        page_text = body + "\n" + footer
        redact_docx(source, target, [page_text],
                    [Replacement(0, len(body) + 1, len(page_text), "ADRESSE_001", footer, sweep=True)], {}, "Dokument_001")
        self.assertEqual(WordDocument(target).sections[0].footer.paragraphs[0].text, "ADRESSE_001")

    def test_unmapped_short_footer_value_requires_visual_rebuild(self):
        source = BytesIO()
        word = WordDocument()
        body = "Unvertraulicher Haupttext des Beispiels."
        word.add_paragraph(body)
        word.sections[0].footer.paragraphs[0].text = "42"
        word.save(source)
        page_text = body + "\n42"
        with self.assertRaises(DocxFallback):
            redact_docx(source, BytesIO(), [page_text],
                        [Replacement(0, len(body) + 1, len(page_text), BLACKED, "42", sweep=True)], {}, "Dokument_001")

    def test_unmapped_ocr_variant_requires_visual_rebuild(self):
        source = BytesIO()
        word = WordDocument()
        body = "Unvertraulicher Haupttext des Beispiels."
        word.add_paragraph(body)
        word.sections[0].footer.paragraphs[0].text = "Frau Mustername"
        word.save(source)
        read_value = "Musternaine"
        page_text = body + "\nFrau " + read_value
        with self.assertRaises(DocxFallback):
            redact_docx(source, BytesIO(), [page_text],
                        [Replacement(0, len(page_text) - len(read_value), len(page_text),
                                     BLACKED, read_value, sweep=True)], {}, "Dokument_001")

    def test_complete_page_mask_removes_even_a_two_character_value(self):
        original = Path("erfundene-originaldatei.docx")
        page = Page(index=0, text="42", words=[Word(0, 2, Box(.1, .1, .14, .12))],
                    masks=[Box(0, 0, 1, 1)])
        document = Document(original, original, "", pages=[page])
        plan = plan_page(page, {}, BLACK)
        word_pages = [(page, analyse(page), plan.spans, lambda offset: None)]
        result = BytesIO()
        detail = write_word(document, [plan], word_pages, result, "Dokument_001", Path("."), 1)
        self.assertIn("vollständig geschwärzt", detail)
        self.assertEqual(WordDocument(result).paragraphs[0].text, BLACKED)


if __name__ == "__main__":
    unittest.main()
