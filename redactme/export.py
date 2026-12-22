"""Bereinigte Ausgaben als PDF, Word und Text.

Alle Formate entstehen aus derselben Planung je Seite. Das PDF brennt die Schwärzungen in neu gerenderte
Seitenbilder ein und erhält eine unsichtbare, bereinigte Textebene. Word-Dateien behalten die Originalstruktur,
soweit sich geprüfte Inhalte und Abbildungen sicher zuordnen lassen. Bei Bedarf entsteht die Ausgabe aus dem
bereinigten Seitenbild oder dem erkannten Seitenaufbau. Text übernimmt Zeilen, Einrückungen, Spalten und Absätze.
"""
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from itertools import chain
from math import ceil, floor
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
from shutil import move
from tempfile import TemporaryDirectory

from docx import Document as WordDocument
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from PIL import Image, ImageDraw, ImageFont, TiffImagePlugin
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from .docx_redact import (DocxArtworkFallback, DocxFallback, Replacement, indexed_text, matching_offsets,
                          redact_docx, value_pattern)
from .documents import WORD_FILES, check_source, convert_word, open_details, open_images, open_pdf, raster_regions
from .layout import analyse, join_lines, pieces, render, text_page
from .model import BLACK, KEEP, PSEUDONYM, REMOVE, SIGNATURE_KEY, Box, WorkError, normalize


BLACKED = "[GESCHWÄRZT]"
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
ORIGINAL_FORMAT = "Originalformat"
IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF"}


@dataclass
class Mark:
    start: int
    end: int
    action: str
    category: str
    value: str
    rank: tuple
    members: tuple = ()
    group: tuple | None = None
    hit: bool = True


@dataclass
class PagePlan:
    text: str
    spans: list
    overlays: list
    marks: list
    full: bool = False


def overlapping_words(words, start, end):
    left = bisect_right(words, start, key=lambda word: word.end)
    right = bisect_left(words, end, key=lambda word: word.start)
    return words[left:right]


def line_rectangles(boxes):
    lines = []
    for box in sorted(boxes, key=lambda b: (b.top, b.left)):
        for index, line in enumerate(lines):
            height = max(1e-6, min(line.bottom - line.top, box.bottom - box.top))
            vertical = min(line.bottom, box.bottom) - max(line.top, box.top)
            if vertical > height * 0.55 and max(line.left, box.left) - min(line.right, box.right) < 0.025:
                lines[index] = line.union(box)
                break
        else:
            lines.append(box)
    return sorted(lines, key=lambda b: (b.top, b.left))


def effective_action(hit, key, actions, default):
    return actions.get(key, BLACK if hit.conflict and default == PSEUDONYM else default)


def active_masks(page, actions):
    """Von Hand gesetzte Masken und erkannte Unterschriften, die nicht belassen werden."""
    masks = list(page.masks)
    if page.regions and actions.get(SIGNATURE_KEY, BLACK) != KEEP:
        masks.extend(region.box for region in page.regions)
    return masks


def plan_page(page, actions, default, vault=None, effective=None):
    """Plant die Bereinigung einer Seite: Ersatztexte, Bildüberdeckungen und ihre Herkunft."""
    if Box(0, 0, 1, 1) in page.masks:
        spans = [(0, len(page.text), BLACKED)] if page.text else []
        marks = [Mark(0, len(page.text), BLACK, "", page.text, (True, True, 0), hit=False)] if page.text else []
        return PagePlan(BLACKED, spans, [(Box(0, 0, 1, 1), BLACK, "")], marks, True)
    selected = []
    masks = active_masks(page, actions)
    manual = list(masks)
    seen_boxes = []
    for hit in page.hits:
        key = hit.key(page.text)
        action = effective_action(hit, key, actions, default)
        if action == KEEP:
            continue
        words = overlapping_words(page.words, hit.start, hit.end)
        boxes = [word.box for word in words if word.box]
        seen_boxes.extend(boxes)
        # Automatische Treffer schützen angeschnittene Wörter, von Hand gesetzte Textgrenzen bleiben exakt.
        # Im Seitenbild deckt die Schwärzung unabhängig davon ganze Wörter ab.
        start, end = hit.start, hit.end
        if hit.source != "Treffergrenze":
            lower = min([start, *(word.start for word in words)])
            upper = max([end, *(word.end for word in words)])
            while start > lower and page.text[start - 1].isalnum():
                start -= 1
            while end < upper and page.text[end].isalnum():
                end += 1
        selected.append(Mark(
            start, end, action, hit.category,
            hit.value(page.text),
            (bool(hit.scope) or hit.source in ("Treffergrenze", "Textauswahl", "Eigener Begriff", "Glossar"),
             hit.source in {"Muster", "Rechtskontext", "Anrede", "Fallzuordnung"}, hit.end - hit.start),
            ((hit.start, hit.end, hit.category),), key,
        ))

    for word in page.words:
        if not word.box:
            continue
        if any(word.box.overlap(box) > 0.05 * word.box.area for box in masks):
            manual.append(word.box)
            selected.append(Mark(word.start, word.end, BLACK, "", page.text[word.start:word.end], (True, True, 0),
                                 hit=False))
        elif (any(word.box.overlap(box) > 0.5 * word.box.area for box in seen_boxes)
              and not any(mark.start < word.end and mark.end > word.start for mark in selected)):
            # Eine abweichende OCR-Lesart unter derselben visuellen Schwärzung.
            selected.append(Mark(word.start, word.end, REMOVE, "", page.text[word.start:word.end],
                                 (False, False, 0), hit=False))

    spans = []
    for mark in sorted(selected, key=lambda mark: (mark.start, -mark.end)):
        if not spans or mark.start >= spans[-1].end:
            spans.append(mark)
            continue
        previous = spans.pop()
        preferred = max((previous, mark), key=lambda m: m.rank)
        action = BLACK if BLACK in (previous.action, mark.action) else (
            REMOVE if REMOVE in (previous.action, mark.action) else PSEUDONYM
        )
        start, end = previous.start, max(previous.end, mark.end)
        spans.append(Mark(start, end, action, preferred.category, preferred.value, preferred.rank,
                          previous.members + mark.members, preferred.group, previous.hit and mark.hit))

    replaced = []
    overlays = [(box, BLACK, "") for box in manual]
    for mark in spans:
        label = ""
        if mark.action == PSEUDONYM:
            label = vault.identifier(mark.category, mark.value, mark.group) if vault else f"{mark.category}_…"
        if effective is not None:
            for member in mark.members:
                effective[member] = label or mark.action
        replacement = BLACKED if mark.action == BLACK else label
        replaced.append((mark.start, mark.end, replacement))
        boxes = [word.box for word in overlapping_words(page.words, mark.start, mark.end) if word.box]
        for index, box in enumerate(line_rectangles(boxes)):
            if index == 0 and label:
                box = label_room(page, box, label)
            overlays.append((box, mark.action, label if index == 0 else ""))
    return PagePlan(render(page.text, replaced), replaced, overlays, spans)


def char_width(page):
    widths = sorted((word.box.right - word.box.left) / (word.end - word.start)
                    for word in page.words if word.box and word.end - word.start >= 3)
    return widths[len(widths) // 2] if widths else 0.008


def label_room(page, box, label):
    """Erweitert das Feld einer Kennung in den freien Raum der Zeile, damit sie an der Stelle lesbar bleibt."""
    needed = len(label) * char_width(page) * 1.02
    missing = needed - (box.right - box.left)
    if missing <= 0:
        return box
    height = box.bottom - box.top
    same_line = [word.box for word in page.words if word.box
                 and min(word.box.bottom, box.bottom) - max(word.box.top, box.top) > 0.4 * height]
    right_limit = min((other.left for other in same_line if other.left >= box.right - 1e-4), default=0.985)
    left_limit = max((other.right for other in same_line if other.right <= box.left + 1e-4), default=0.015)
    gap = 0.35 * char_width(page)
    grow_right = max(0.0, min(missing, right_limit - gap - box.right))
    grow_left = max(0.0, min(missing - grow_right, box.left - left_limit - gap))
    return Box(box.left - grow_left, box.top, box.right + grow_right, box.bottom)


def plan(page, actions, default, vault=None, effective=None):
    result = plan_page(page, actions, default, vault, effective)
    return result.text, result.overlays


# ---------------------------------------------------------------------------
# Seitenbilder
# ---------------------------------------------------------------------------

@lru_cache(maxsize=48)
def label_font(size):
    return ImageFont.load_default(size=size)


def paint_label(draw, bounds, text, minimum):
    """Setzt eine Kennung in ihr Feld: in einer zur Zeile passenden Grösse, vertikal mittig und bei Bedarf
    leicht verschmälert, damit sie an der ursprünglichen Stelle steht statt als Fussnote."""
    x0, y0, x1, y1 = bounds
    height, available = y1 - y0, x1 - x0 - 2
    if height < 6 or available < 6:
        return False
    preferred = max(min(minimum, height - 2), min(42, int(height * 0.7)))
    smallest = max(6, min(preferred, int(height * 0.42)))
    for size in range(preferred, smallest - 1, -1):
        font = label_font(size)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        natural, tall = right - left, bottom - top
        if tall >= height:
            continue
        y = y0 + (height - tall) // 2 - top
        if natural <= available:
            draw.text((x0 + 1 - left, y), text, font=font, fill="black")
            return True
        if natural * 0.62 <= available:
            stamp = Image.new("L", (natural + 2, tall + 2), 255)
            ImageDraw.Draw(stamp).text((1 - left, 1 - top), text, font=font, fill=0)
            stamp = stamp.resize((max(1, available), stamp.height), Image.Resampling.LANCZOS)
            target = draw._image
            mask = stamp.point(lambda value: 255 - value)
            target.paste((0, 0, 0) if target.mode == "RGB" else 0, (x0 + 1, y0 + (height - stamp.height) // 2), mask)
            return True
    return False


def burn(image, overlays):
    draw = ImageDraw.Draw(image)
    width, height = image.size
    labels = []
    black_boxes = []
    for box, action, label in sorted(overlays, key=lambda overlay: overlay[1] == BLACK):
        x0, y0 = max(0, floor(box.left * width) - 2), max(0, floor(box.top * height) - 2)
        x1, y1 = min(width - 1, ceil(box.right * width) + 2), min(height - 1, ceil(box.bottom * height) + 2)
        if x1 <= x0 or y1 <= y0:
            continue
        draw.rectangle((x0, y0, x1, y1), fill="black" if action == BLACK else "white")
        if action == BLACK:
            black_boxes.append(box)
        if label:
            labels.append((box, label, (x0, y0, x1, y1)))
    notes = []
    minimum = max(9, width // 126)
    for box, label, bounds in labels:
        covered = any(box.overlap(black) for black in black_boxes)
        if covered or not paint_label(draw, bounds, label, minimum):
            number = len(notes) + 1
            marker = f"[{number}]"
            if not covered and not paint_label(draw, bounds, marker, 5):
                marker += f" ({box.left:.0%} / {box.top:.0%})"
            notes.append(f"{marker} {label}")
    if not notes:
        return image
    font_size = max(13, width // 76)
    height_per_note = int(font_size * 1.45)
    margin = max(8, width // 45)
    font = label_font(font_size)
    note_width = int(max(font.getlength(note) for note in notes)) + 2 * margin + 2
    extended = Image.new("RGB", (max(width, note_width), height + (len(notes) + 2) * height_per_note), "white")
    extended.paste(image, (0, 0))
    draw = ImageDraw.Draw(extended)
    draw.line((margin, height + height_per_note // 2, extended.width - margin, height + height_per_note // 2), fill="#718085")
    for index, note in enumerate(notes, 1):
        draw.text((margin, height + index * height_per_note), note, font=font, fill="black")
    return extended


def check_pdf_positions(page, actions, default):
    if Box(0, 0, 1, 1) in page.masks:
        return
    for hit in page.hits:
        if effective_action(hit, hit.key(page.text), actions, default) == KEEP:
            continue
        words = overlapping_words(page.words, hit.start, hit.end)
        if not words or any(not word.box for word in words):
            raise WorkError(
                f"Seite {page.index + 1} enthält eine Fundstelle ohne verlässliche Bildposition. "
                "Für PDF die ganze Seite schwärzen oder für diese Stelle zuerst eine lesbare Quelle analysieren."
            )


# ---------------------------------------------------------------------------
# Unsichtbare Textebene im PDF
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def layer_font():
    candidates = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf"]
    try:
        import reportlab

        candidates.append(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf")
    except Exception:
        pass
    for path in candidates:
        try:
            if path.is_file():
                pdfmetrics.registerFont(TTFont("RedactMeText", str(path)))
                return "RedactMeText"
        except Exception:
            continue
    return "Helvetica"


def write_text_layer(canvas, layout, text, spans, size, total_height):
    font = layer_font()
    width, height = size
    for line in layout.lines:
        if not line.box:
            continue
        segments = line.segments or [None]
        for segment in segments:
            start, end = (segment.start, segment.end) if segment else (line.start, line.end)
            left, right = (segment.left, segment.right) if segment else (line.box.left, line.box.right)
            value = CONTROL.sub(" ", render(text, spans, start, end)).strip()
            if not value:
                continue
            if font == "Helvetica":
                value = value.encode("cp1252", "replace").decode("cp1252")
            box_height = (line.box.bottom - line.box.top) * height
            font_size = max(3.0, min(72.0, box_height * 0.78))
            natural = pdfmetrics.stringWidth(value, font, font_size) or 1
            target = max(1.0, (right - left) * width)
            stream = canvas.beginText()
            stream.setTextRenderMode(3)
            stream.setFont(font, font_size)
            stream.setHorizScale(max(5.0, min(800.0, 100.0 * target / natural)))
            stream.setTextOrigin(left * width, total_height - line.box.bottom * height + box_height * 0.2)
            stream.textOut(value)
            canvas.drawText(stream)


# ---------------------------------------------------------------------------
# Word-Ausgabe aus dem Seitenaufbau
# ---------------------------------------------------------------------------

ALIGNMENT = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
             "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}


def word_styles(page, styles):
    starts = [word.start for word in page.words]

    def style_at(offset):
        index = bisect_right(starts, offset) - 1
        if index >= 0 and styles and styles.get(index):
            return styles[index]
        return None
    return style_at


def clean_xml(value):
    return CONTROL.sub(" ", value)


def add_runs(paragraph, chunks, base_size, serif, heading):
    merged = []
    for text, style in chunks:
        if merged and merged[-1][1] == style:
            merged[-1] = (merged[-1][0] + text, style)
        else:
            merged.append((text, style))
    for text, style in merged:
        if not text:
            continue
        run = paragraph.add_run(clean_xml(text))
        if style:
            size, bold, italic, is_serif = style
            run.font.size = Pt(max(6, min(48, round(size * 2) / 2)))
            run.bold = bool(bold) or heading
            run.italic = bool(italic)
            run.font.name = "Times New Roman" if is_serif else "Arial"
        else:
            run.font.size = Pt(max(6, min(48, round(base_size * 2) / 2)))
            run.bold = heading
            run.font.name = "Times New Roman" if serif else "Arial"


def layout_docx(path, title, pages):
    """``pages``: Liste aus (Seite, Seitenaufbau, Ersatzbereiche, Stilfunktion)."""
    document = WordDocument()
    properties = document.core_properties
    properties.title = title
    for name in ("author", "last_modified_by", "comments", "keywords", "subject", "category"):
        setattr(properties, name, "")
    previous_size = None
    for number, (page, layout, spans, style_at) in enumerate(pages):
        width, height = layout.width, layout.height
        if number == 0:
            section = document.sections[0]
        elif previous_size and abs(previous_size[0] - width) < 1 and abs(previous_size[1] - height) < 1:
            section = None
        else:
            section = document.add_section(WD_SECTION.NEW_PAGE)
        if section is not None:
            section.orientation = WD_ORIENT.LANDSCAPE if width > height else WD_ORIENT.PORTRAIT
            section.page_width, section.page_height = Pt(width), Pt(height)
            section.left_margin = Pt(max(18, min(110, layout.body_left * width)))
            section.right_margin = Pt(max(18, min(110, (1 - layout.body_right) * width)))
            section.top_margin = Pt(max(18, min(100, layout.top * height - 4)))
            section.bottom_margin = Pt(36)
        previous_size = (width, height)
        serif = sum(line.serif for line in layout.lines) > len(layout.lines) / 2
        first_on_page = True
        if not layout.paragraphs:
            paragraph = document.add_paragraph()
            if number and section is None:
                paragraph.paragraph_format.page_break_before = True
            continue
        for block in layout.paragraphs:
            rows = [[line] for line in block.lines] if block.tabular else [block.lines]
            for lines in rows:
                paragraph = document.add_paragraph()
                fmt = paragraph.paragraph_format
                fmt.space_after = Pt(0)
                fmt.space_before = Pt(min(36, max(0, block.space_before * height))) if lines is rows[0] else Pt(0)
                if first_on_page and number and section is None:
                    fmt.page_break_before = True
                first_on_page = False
                indent = (block.left - layout.body_left) * width
                if indent > 2:
                    fmt.left_indent = Pt(indent)
                first = (block.first_left - block.left) * width
                if abs(first) > 2 and not block.tabular:
                    fmt.first_line_indent = Pt(first)
                fmt.alignment = ALIGNMENT[block.align]
                chunks = []
                if block.tabular:
                    line = lines[0]
                    for index, segment in enumerate(line.segments):
                        if index:
                            chunks.append(("\t", None))
                            stop = (segment.left - layout.body_left) * width - max(0, indent)
                            if stop > 0:
                                fmt.tab_stops.add_tab_stop(Pt(stop))
                        for text, origin in pieces(page.text, spans, segment.start, segment.end):
                            chunks.append((text.replace("\n", " ").replace("\r", ""), style_at(origin)))
                    if chunks:
                        chunks[0] = (chunks[0][0].lstrip(), chunks[0][1])
                else:
                    texts = []
                    for line in lines:
                        line_chunks = [(text.replace("\r", ""), style_at(origin))
                                       for text, origin in pieces(page.text, spans, line.start, line.end)]
                        texts.append(line_chunks)
                    joined = join_lines(["".join(text for text, _ in line_chunks) for line_chunks in texts])
                    # Stil je Zeichen aus den Zeilenstücken übernehmen; der zusammengefügte Text weicht nur durch
                    # entfernte Trennstriche und Leerzeichen ab.
                    flat = [(char, style) for line_chunks in texts for text, style in line_chunks for char in text]
                    cursor = 0
                    for char in joined:
                        while cursor < len(flat) and flat[cursor][0] != char and not char.isspace():
                            cursor += 1
                        style = flat[cursor][1] if cursor < len(flat) else None
                        chunks.append((char, style))
                        if cursor < len(flat) and (flat[cursor][0] == char):
                            cursor += 1
                add_runs(paragraph, chunks, block.size or layout.body_size, serif, block.heading)
    document.save(path)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def kept_counts(document, plans):
    """Wie oft jeder geschwärzte Wert bewusst ausserhalb der Schwärzungen im Text steht."""
    values = {normalize(page.text[mark.start:mark.end]) for plan_, page in zip(plans, document.pages)
              for mark in plan_.marks if mark.hit and len(re.sub(r"\W", "", page.text[mark.start:mark.end])) >= 3}
    if not values:
        return {}
    patterns = {value: value_pattern(value) for value in values}
    result = dict.fromkeys(values, 0)
    for plan_, page in zip(plans, document.pages):
        indexed = indexed_text(page.text)
        for value, pattern in patterns.items():
            if pattern is not None:
                result[value] += sum(
                    1 for start, end in matching_offsets(pattern, indexed)
                    if not any(left < end and start < right for left, right, _ in plan_.spans)
                )
    return result


def docx_replacements(document, plans):
    return [
        Replacement(number, start, end, replacement, page.text[start:end], sweep=mark.hit)
        for number, (page, page_plan) in enumerate(zip(document.pages, plans))
        for mark, (start, end, replacement) in zip(page_plan.marks, page_plan.spans)
    ]


def output_names(document, formats, ordinal):
    basename = f"Dokument_{ordinal:03}"
    names = {kind: basename + suffix for kind, suffix in (("PDF", ".pdf"), ("Word", ".docx"), ("Text", ".txt"))
             if kind in formats}
    if ORIGINAL_FORMAT in formats:
        suffix = document.source.suffix.lower()
        if suffix == ".pdf":
            kind = "PDF"
        elif suffix == ".docx":
            kind = "Word"
        elif suffix == ".doc":
            kind = "DOC"
        elif suffix in IMAGE_FORMATS:
            kind = "Bild"
        else:
            raise WorkError("Das Originalformat dieser Datei kann nicht ausgegeben werden.")
        name = document.source.name
        windows = PureWindowsPath(name)
        if (windows.name != name or windows.is_reserved() or name.endswith((" ", "."))
                or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in name)):
            raise WorkError(f"Der Originalname «{name}» kann unter Windows nicht sicher gespeichert werden.")
        names[kind] = name
    return names


def export_paths(documents, formats):
    groups = [output_names(document, formats, index) for index, document in enumerate(documents, 1)]
    counts = Counter(name.casefold() for names in groups for name in names.values())
    result = []
    for index, names in enumerate(groups, 1):
        if not names:
            raise WorkError("Bitte ein unterstütztes Ausgabeformat wählen.")
        parent = Path(f"Dokument_{index:03}") if any(counts[name.casefold()] > 1 for name in names.values()) else Path()
        result.append({kind: parent / name for kind, name in names.items()})
    return result


def clean_image(image):
    """Erzeugt eine einzelne sichtbare RGB-Seite ohne Daten aus der Bilddatei."""
    rgba = image.convert("RGBA")
    if rgba.getchannel("A").getextrema() == (255, 255):
        image = rgba.convert("RGB")
        image.info.clear()
        return image
    image = Image.new("RGB", rgba.size, "white")
    image.paste(rgba, mask=rgba.getchannel("A"))
    return image


def save_image_pages(path, pages):
    file_format = IMAGE_FORMATS[path.suffix.lower()]
    pages = iter(pages)
    first = clean_image(next(pages))
    if file_format == "TIFF":
        # Der übliche save_all-Pfad lädt alle Bilder. Hier bleibt der Speicherbedarf seitenweise begrenzt.
        with TiffImagePlugin.AppendingTiffWriter(path, new=True) as output:
            for image in chain((first,), map(clean_image, pages)):
                image.save(output, format=file_format, compression="tiff_deflate")
                output.newFrame()
    else:
        if next(pages, None) is not None:
            raise WorkError("Das gewählte Bildformat unterstützt nur eine Seite.")
        options = {"quality": 94, "subsampling": 0} if file_format == "JPEG" else {}
        first.save(path, format=file_format, **options)


def convert_legacy_word(source, work):
    converted = convert_word(Path(source).resolve(), Path(work).resolve(), "doc")
    with converted.open("rb") as stream:
        if stream.read(8) != bytes.fromhex("d0cf11e0a1b11ae1"):
            raise WorkError("Das ältere Word-Format konnte nicht zuverlässig ausgegeben werden.")
    return converted


def image_from_file(path):
    with Image.open(path) as image:
        return image.copy()


def export_case(documents, destination, formats, actions, default, vault, progress, cancelled, draft=None,
                report=None, *, keep_images=True):
    if not formats:
        raise WorkError("Bitte ein Ausgabeformat wählen.")
    if not documents or any(doc.error or not doc.pages for doc in documents):
        raise WorkError("Dateien mit Lesefehlern müssen erneut analysiert oder aus der Auswahl entfernt werden.")
    if any(page.note and not page.approved for doc in documents for page in doc.pages):
        raise WorkError("Bitte jede markierte Bild- oder OCR-Seite in der Seitenansicht prüfen und bestätigen.")
    if any(hit.conflict and hit.key(page.text) not in actions and default == PSEUDONYM
           for doc in documents for page in doc.pages for hit in page.hits):
        raise WorkError("Mehrdeutige Kennungen vor dem Export einzeln bearbeiten, verknüpfen oder schwärzen.")
    if vault is None and any(
        effective_action(hit, hit.key(page.text), actions, default) == PSEUDONYM
        for doc in documents for page in doc.pages for hit in page.hits
    ):
        raise WorkError("Für Kennungen wird ein geöffneter Falltresor benötigt.")
    names_by_document = export_paths(documents, formats)
    total = sum(len(doc.pages) for doc in documents)
    assignment = (draft or vault.draft()).fork() if vault else None
    done = 0
    target = destination / ("Redigiert-" + secrets.token_hex(4))
    report = report if report is not None else []
    with TemporaryDirectory(dir=destination, prefix=".redactme-") as working:
        working = Path(working)
        stage = working / "export"
        stage.mkdir()
        for number, (document, names) in enumerate(zip(documents, names_by_document), 1):
            if cancelled():
                raise WorkError("Export abgebrochen.")
            check_source(document)
            basename = f"Dokument_{number:03}"
            entry = {"Dokument": document.source.name if ORIGINAL_FORMAT in formats else basename,
                     "Seiten": len(document.pages), "Ausgaben": [str(path) for path in names.values()]}
            (stage / next(iter(names.values())).parent).mkdir(exist_ok=True)
            plans = [plan_page(page, actions, default, assignment) for page in document.pages]
            text_pages, word_pages, image_paths = [], [], []
            pdf = None
            want_word = "Word" in names or "DOC" in names
            if "PDF" in names:
                pdf = Canvas(str(stage / names["PDF"]), pageCompression=1, invariant=1)
                pdf.setTitle(basename)
                pdf.setAuthor("")
                pdf.setSubject("")
                pdf.setCreator("RedactMe")
                pdf.setProducer("RedactMe")
            with open_details(document, 240 if pdf or "Bild" in names else None) as details:
                for page, page_plan in zip(document.pages, plans):
                    if cancelled():
                        raise WorkError("Export abgebrochen.")
                    image, size, styles = details(page.index)
                    layout = analyse(page, size, styles)
                    if "Text" in names:
                        text = BLACKED if page_plan.full else text_page(layout, page.text, page_plan.spans)
                        text_pages.append(CONTROL.sub(" ", text))
                    if want_word:
                        word_pages.append((page, layout, page_plan.spans, word_styles(page, styles)))
                    if pdf or "Bild" in names:
                        check_pdf_positions(page, actions, default)
                        rendered = burn(image, page_plan.overlays)
                        if "Bild" in names:
                            image_path = working / f"bild-{number:04}-{page.index:05}.png"
                            rendered.save(image_path, format="PNG", compress_level=4)
                            image_paths.append(image_path)
                    if pdf:
                        rendered_path = working / f"seite-{page.index:05}.jpg"
                        rendered.save(rendered_path, format="JPEG", quality=90, subsampling=0)
                        width = size[0] * rendered.width / image.width
                        height = size[1] * rendered.height / image.height
                        pdf.setPageSize((width, height))
                        pdf.drawImage(str(rendered_path), 0, 0, width=width, height=height)
                        if not page_plan.full:
                            write_text_layer(pdf, layout, page.text, page_plan.spans, size, height)
                        pdf.showPage()
                        rendered_path.unlink()
                    done += 1
                    progress(f"Export · Datei {number}/{len(documents)} · Seite {page.index + 1}", done, total)
            if pdf:
                pdf.save()
                entry["PDF"] = "Seitenbilder mit bereinigter Textebene"
            if "Bild" in names:
                save_image_pages(stage / names["Bild"], (image_from_file(path) for path in image_paths))
                entry["Bild"] = "Neu geschriebenes Bild ohne ursprüngliche Metadaten"
                for image_path in image_paths:
                    image_path.unlink()
            if "Text" in names:
                content = "\n\n".join(f"--- Seite {page.index + 1} ---\n{text}"
                                      for page, text in zip(document.pages, text_pages))
                (stage / names["Text"]).write_text(content.strip() + "\n", encoding="utf-8")
                entry["Text"] = "Zeilen, Einrückungen und Absätze übernommen"
            if want_word:
                path = stage / names["Word"] if "Word" in names else working / (basename + ".docx")
                entry["Word"] = write_word(document, plans, word_pages, path, basename, working, number,
                                           keep_images=keep_images, actions=actions, default=default,
                                           cancelled=cancelled)
                entry["Abbildungen"] = "Erhalten, gegebenenfalls gerendert" if keep_images else "Aus Word entfernt"
                if "DOC" in names:
                    older = convert_legacy_word(path, working / f"ausgabe-doc-{number:04}")
                    move(older, stage / names["DOC"])
                    entry["DOC"] = "Bereinigte Word-Ausgabe im älteren Dateiformat"
            check_source(document)
            report.append(entry)
        if cancelled():
            raise WorkError("Export abgebrochen.")
        if vault and assignment.used:
            vault.commit(assignment)
        stage.replace(target)
    return target


def picture_review(document, plans, cancelled):
    """Zählt zuverlässig dargestellte Bildbereiche und prüft ihre Überdeckung."""
    if document.path.suffix.lower() != ".pdf":
        return None, True
    count = 0
    covered = False
    with open_pdf(document.path) as pdf:
        for page, plan_ in zip(document.pages, plans):
            if cancelled():
                raise WorkError("Export abgebrochen.")
            with closing(pdf[page.index]) as source:
                regions = raster_regions(source)
            if regions is None:
                return None, True
            count += len(regions)
            covered |= any(region.overlap(box) for region in regions for box, _, _ in plan_.overlays)
            if regions:
                for mark in plan_.marks:
                    if mark.hit:
                        words = overlapping_words(page.words, mark.start, mark.end)
                        if not words or any(not word.box for word in words):
                            covered = True
                            break
    return count, covered


def raster_word(path, title, document, plans, actions, default, cancelled):
    """Erhält sichtbare Abbildungen, deren Positionen im Word-Paket ungeeignet sind."""
    result = WordDocument()
    result.core_properties.title = title
    result.core_properties.author = ""
    result.core_properties.last_modified_by = ""
    previous_size = None
    with open_images(document, 240) as load:
        for index, (page, plan_) in enumerate(zip(document.pages, plans)):
            if cancelled():
                raise WorkError("Export abgebrochen.")
            check_pdf_positions(page, actions, default)
            image, size = load(page.index)
            rendered = burn(image, plan_.overlays)
            width = size[0] * rendered.width / image.width
            height = size[1] * rendered.height / image.height
            scale = min(1, 1560 / max(width, height))
            size = width * scale, height * scale
            new_section = previous_size != size
            if new_section:
                section = result.sections[0] if not index else result.add_section(WD_SECTION.NEW_PAGE)
                section.orientation = WD_ORIENT.LANDSCAPE if size[0] > size[1] else WD_ORIENT.PORTRAIT
                section.page_width, section.page_height = Pt(size[0] + 8), Pt(size[1] + 14)
                section.left_margin, section.right_margin = Pt(4), Pt(4)
                section.top_margin, section.bottom_margin = Pt(4), Pt(4)
            paragraph = result.add_paragraph()
            paragraph.paragraph_format.space_before = Pt(0)
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.page_break_before = bool(index and not new_section)
            paragraph.paragraph_format.line_spacing = 1
            data = BytesIO()
            rendered.save(data, format="JPEG", quality=92, subsampling=0)
            run = paragraph.add_run()
            run.font.size = Pt(1)
            run.add_picture(data, width=Pt(size[0]), height=Pt(size[1]))
            previous_size = size
    result.save(path)


def write_word(document, plans, word_pages, path, title, working, number, *, keep_images=False,
               actions=None, default=BLACK, cancelled=lambda: False):
    count, covered = picture_review(document, plans, cancelled) if keep_images else (0, False)
    preserve_visual = keep_images and (count is None or count > 0)
    full = any(plan_.full for plan_ in plans)
    original_word = document.source.suffix.lower() in WORD_FILES
    reason = ""
    if full:
        reason = "Mindestens eine Seite vollständig geschwärzt."
    elif original_word and not covered:
        try:
            source = document.source
            if source.suffix.lower() == ".doc":
                source = convert_word(source, working / f"doc-{number:04}", "docx")
            check_source(document)
            redact_docx(source, path, [page.text for page in document.pages],
                        docx_replacements(document, plans), kept_counts(document, plans), title,
                        keep_images=keep_images, picture_limit=count)
            return "Originalformatierung bereinigt"
        except (DocxFallback, WorkError) as error:
            path.unlink(missing_ok=True)
            preserve_visual |= isinstance(error, DocxArtworkFallback)
            reason = str(error)
        except Exception as error:
            path.unlink(missing_ok=True)
            reason = f"Word-Struktur nicht verarbeitbar ({type(error).__name__})."
    elif covered:
        reason = "Abbildungen wurden aus der geschwärzten Seitenansicht übernommen."
    if preserve_visual:
        raster_word(path, title, document, plans, actions or {}, default, cancelled)
        return "Aus der geprüften Seitenansicht neu aufgebaut · " + (reason or "Abbildungen gerendert.")
    layout_docx(path, title, word_pages)
    if reason:
        return "Aus der geprüften Seitenansicht neu aufgebaut · " + reason
    return "Aus dem Seitenaufbau neu gesetzt"
