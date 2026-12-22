"""Synthetische Prüfdokumente für Originalformate, Abbildungen und Dateinamen."""
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document as WordDocument
from docx.shared import Inches
from PIL import Image, PngImagePlugin

from redactme.docx_redact import DocxArtworkFallback, redact_docx
from redactme.export import BLACKED, ORIGINAL_FORMAT, export_paths, output_names, plan_page, save_image_pages, write_word
from redactme.model import BLACK, Box, Document, Hit, Page, Word


class ImageBuffer(BytesIO):
    suffix = ".TiF"


class OriginalExportTest(unittest.TestCase):
    def test_original_name_keeps_case_spaces_and_extension(self):
        names = ("Musterakte Deutsch.PdF", "Musterakte Alt.DoC", "Musterakte Word.DOCX", "Bild 01.JPEG")
        kinds = ("PDF", "DOC", "Word", "Bild")
        for name, kind in zip(names, kinds):
            with self.subTest(name=name):
                source = Path(name)
                self.assertEqual(output_names(Document(source, source, ""), (ORIGINAL_FORMAT,), 1), {kind: name})

    def test_duplicate_names_keep_exact_basename_in_separate_folders(self):
        paths = (Path("erste") / "Musterakte.PDF", Path("zweite") / "musterakte.pdf")
        documents = [Document(path, path, "") for path in paths]
        self.assertEqual(export_paths(documents, (ORIGINAL_FORMAT,)),
                         [{"PDF": Path("Dokument_001") / paths[0].name},
                          {"PDF": Path("Dokument_002") / paths[1].name}])

    def test_edited_text_bounds_stay_exact_while_the_picture_covers_the_word(self):
        text = "Kennung123Fortsetzung"
        bounds = Box(.1, .2, .5, .3)
        page = Page(0, text, [Word(0, len(text), bounds)],
                    hits=[Hit(7, 10, "PERSON", "Treffergrenze")])
        plan = plan_page(page, {}, BLACK)
        self.assertEqual(plan.text, "Kennung" + BLACKED + "Fortsetzung")
        self.assertEqual(plan.overlays, [(bounds, BLACK, "")])

    def test_tiff_keeps_frame_count_but_forgets_source_information(self):
        target = ImageBuffer()
        first = Image.new("RGB", (48, 30), "red")
        first.info["comment"] = b"SYNTHETISCH_GEHEIM"
        save_image_pages(target, [first, Image.new("RGB", (36, 28), "blue")])
        self.assertNotIn(b"SYNTHETISCH_GEHEIM", target.getvalue())
        with Image.open(target) as result:
            self.assertEqual(result.format, "TIFF")
            self.assertEqual(result.n_frames, 2)
            self.assertEqual(result.getpixel((0, 0)), (255, 0, 0))
            result.seek(1)
            self.assertEqual(result.getpixel((0, 0)), (0, 0, 255))

    def document_with_picture(self, cropped=False):
        image_data = BytesIO()
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Comment", "SYNTHETISCH_GEHEIM")
        Image.new("RGB", (64, 40), "blue").save(image_data, "PNG", pnginfo=metadata)
        source = BytesIO()
        word = WordDocument()
        word.add_paragraph("Nur erfundener Text")
        shape = word.add_picture(image_data, width=Inches(1))
        if cropped:
            from docx.oxml import OxmlElement
            crop = OxmlElement("a:srcRect")
            crop.set("l", "5000")
            shape._inline.graphic.graphicData.pic.blipFill.append(crop)
        word.save(source)
        return source

    def test_simple_inline_art_is_kept_without_hidden_metadata(self):
        source = self.document_with_picture()
        output = BytesIO()
        redact_docx(source, output, ["Nur erfundener Text"], [], {}, "Dokument_001", keep_images=True, picture_limit=1)
        with ZipFile(output) as result:
            data = result.read("word/media/redactme-bild-1.png")
            self.assertNotIn(b"SYNTHETISCH_GEHEIM", data)
            with Image.open(BytesIO(data)) as artwork:
                self.assertEqual(artwork.getpixel((0, 0)), (0, 0, 255))
        self.assertEqual(len(WordDocument(output).inline_shapes), 1)

    def test_word_picture_removal_is_available(self):
        output = BytesIO()
        redact_docx(self.document_with_picture(), output, ["Nur erfundener Text"], [], {}, "Dokument_001",
                    keep_images=False)
        with ZipFile(output) as result:
            self.assertFalse(any(name.startswith("word/media/") for name in result.namelist()))
        self.assertFalse(WordDocument(output).inline_shapes)

    def test_cropped_inline_art_and_marked_art_need_rendered_fallback(self):
        with self.assertRaises(DocxArtworkFallback):
            redact_docx(self.document_with_picture(cropped=True), BytesIO(), ["Nur erfundener Text"], [], {},
                        "Dokument_001", keep_images=True, picture_limit=1)
        path = Path("Musterakte.docx")
        page = Page(0, "", [], masks=[Box(.1, .1, .2, .2)])
        document = Document(path, path.with_suffix(".pdf"), "", pages=[page])
        with patch("redactme.export.picture_review", return_value=(1, True)), \
                patch("redactme.export.redact_docx") as structural, patch("redactme.export.raster_word") as raster:
            write_word(document, [plan_page(page, {}, BLACK)], [], BytesIO(), "Dokument_001", Path("."), 1,
                       keep_images=True)
        structural.assert_not_called()
        raster.assert_called_once()


if __name__ == "__main__":
    unittest.main()
