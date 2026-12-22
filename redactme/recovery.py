from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
import re
import secrets
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document as WordDocument
from lxml import etree
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from .documents import check_docx, convert_word, digest, open_images, prepare, read_pages
from .export import (
    burn, convert_legacy_word, layer_font, line_rectangles, overlapping_words, save_image_pages, write_text_layer,
)
from .identifiers import find_codes, replace_codes
from .layout import analyse, render as render_text
from .model import Box, Document, Page, PSEUDONYM, REMOVE, SUFFIXES, WorkError


FORMATS = ("Dateiformat beibehalten", "Word", "Text-PDF", "Text")
RESTORE_SUFFIXES = (*SUFFIXES, ".txt", ".md")
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
PARA = f"{{{WORD_NS}}}p"
TEXT = f"{{{WORD_NS}}}t"
BREAKS = {f"{{{WORD_NS}}}{name}" for name in ("tab", "br", "cr")}
WORD_PART = re.compile(r"word/(?:document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml")
SAFE_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


@dataclass
class Unit:
    label: str
    text: str
    matches: list
    note: str = ""
    page: Page | None = None


@dataclass
class RecoveryFile:
    source: Path
    fingerprint: str
    units: list[Unit] = field(default_factory=list)
    structural_word: bool = False
    note: str = ""
    error: str = ""
    encoding: str = "utf-8"
    converted_word: Path | None = None


def tree(data):
    reader = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    document = etree.fromstring(data, parser=reader)
    if document.getroottree().docinfo.doctype:
        raise WorkError("Die Word-Datei verwendet eine nicht unterstützte XML-Dokumenttypdefinition.")
    return document


def word_archive(archive):
    entries = archive.infolist()
    if len(entries) > 30_000 or sum(entry.file_size for entry in entries) > 1_000_000_000:
        raise WorkError("Die Word-Datei enthält zu grosse oder zu viele interne Bestandteile.")
    if "word/document.xml" not in archive.namelist():
        raise WorkError("Das Word-Hauptdokument fehlt.")
    return entries


def word_paragraphs(document):
    for paragraph in document.iter(PARA):
        fragments = []
        pieces = []
        offset = 0
        for node in paragraph.iterdescendants():
            if node.tag not in BREAKS and node.tag != TEXT:
                continue
            if next(node.iterancestors(PARA), None) is not paragraph:
                continue
            value = (node.text or "") if node.tag == TEXT else "\t" if node.tag.endswith("}tab") else "\n"
            if node.tag == TEXT and value:
                fragments.append((offset, offset + len(value), node))
            pieces.append(value)
            offset += len(value)
        if fragments:
            yield "".join(pieces), fragments


def read_word(path, originals):
    check_docx(path)
    with ZipFile(path) as source:
        entries = word_archive(source)
        media = any(entry.filename.startswith("word/media/") and not entry.is_dir() for entry in entries)
        units = []
        for entry in entries:
            if not WORD_PART.fullmatch(entry.filename):
                continue
            for index, (text, _) in enumerate(word_paragraphs(tree(source.read(entry))), 1):
                label = "Text" if entry.filename == "word/document.xml" else "Kopf-/Fusszeile oder Anmerkung"
                units.append(Unit(f"{label} · Absatz {index}", text, list(find_codes(text, originals))))
        return units, media


def read_plain(path):
    if path.stat().st_size > 50_000_000:
        raise WorkError("Die Textdatei ist grösser als 50 MB.")
    data = path.read_bytes()
    if data.startswith(b"\xff\xfe"):
        return data.decode("utf-16"), "utf-16"
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be"), "utf-16-be"
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252"), "cp1252"


def inspect_file(source, scratch, number, originals, language, progress, cancelled, intensive=False):
    suffix = source.suffix.lower()
    if suffix not in RESTORE_SUFFIXES:
        raise WorkError("Dieses Dateiformat wird für die Rückübersetzung nicht unterstützt.")
    fingerprint = digest(source)
    result = RecoveryFile(source, fingerprint)
    if suffix in (".txt", ".md"):
        text, result.encoding = read_plain(source)
        result.units.append(Unit("Text", text, list(find_codes(text, originals))))
        return result
    media = False
    if suffix in (".doc", ".docx"):
        try:
            resolved = convert_word(source, scratch / f"alt-word-{number:04}", "docx") if suffix == ".doc" else source
            result.units, media = read_word(resolved, originals)
            result.structural_word = True
            result.converted_word = resolved if suffix == ".doc" else None
        except WorkError:
            if suffix == ".docx":
                raise
        if result.structural_word and not media and not intensive:
            return result
    if not cancelled():
        try:
            doc = prepare(source, scratch, number)
            visual = []
            for page in read_pages(doc, language, intensive):
                if cancelled():
                    return result
                label = f"Seite {page.index + 1}"
                progress(label)
                visual.append(Unit(label, page.text, list(find_codes(page.text, originals, page.ocr)), page.note, page))
            if result.structural_word:
                existing = Counter(match.code for unit in result.units for match in unit.matches)
                found = Counter(match.code for unit in visual for match in unit.matches)
                if not (found - existing):
                    if media:
                        result.note = "Bilder geprüft. Übersehene Kennungen können im Bild verbleiben."
                    return result
                result.note = "Kennungen im Seitenbild erkannt. Die Word-Ausgabe wird aus dem erkannten Text aufgebaut."
                result.structural_word = False
            elif suffix not in (".doc", ".docx"):
                missing_positions = any(visual_positions(unit, selected_matches(unit, ())) is None for unit in visual)
                if missing_positions:
                    result.note = ("Das PDF wird wegen fehlender Bildpositionen neu gesetzt." if suffix == ".pdf" else
                                   "Für Kennungen ohne Bildposition die Ausgabe Text-PDF wählen.")
                else:
                    result.note = "Das Originalformat verwendet die bisherige Seitenansicht. Text-PDF setzt die Seite neu."
            else:
                result.note = "Die Word-Ausgabe wird aus dem gelesenen Seitentext aufgebaut."
            result.units = visual
        except Exception:
            if not result.structural_word:
                raise
            result.note = "Word-Text ist lesbar. Die Bilder konnten nicht zusätzlich geprüft werden."
    return result


def replace_word(source, destination, decisions, originals):
    with ZipFile(source) as incoming, ZipFile(destination, "w", ZIP_DEFLATED) as outgoing:
        for entry in word_archive(incoming):
            data = incoming.read(entry)
            if WORD_PART.fullmatch(entry.filename):
                document = tree(data)
                changed = False
                for text, fragments in word_paragraphs(document):
                    selected = [m for m in find_codes(text, originals)
                                if m.original is not None and m.code not in decisions]
                    for match in reversed(selected):
                        written = False
                        for start, end, node in fragments:
                            if end <= match.start or start >= match.end:
                                continue
                            value = node.text or ""
                            left = max(match.start - start, 0)
                            right = min(match.end - start, end - start)
                            replacement = SAFE_XML.sub(" ", match.original) if not written else ""
                            node.text = value[:left] + replacement + value[right:]
                            written = changed = True
                            if node.text and node.text != node.text.strip():
                                node.attrib[XML_SPACE] = "preserve"
                if changed:
                    data = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
            outgoing.writestr(entry, data)


def clean_units(document, excluded):
    return ((unit.label, replace_codes(unit.text, unit.matches, excluded)) for unit in document.units)


def text_pdf(path, sections):
    styles = getSampleStyleSheet()
    styles["BodyText"].fontName = layer_font()
    content = []
    for label, text in sections:
        if label.startswith("Seite "):
            content.append(Paragraph(escape(label), styles["Heading3"]))
        for line in text.splitlines():
            if line.strip():
                safe = escape(SAFE_XML.sub(" ", line))
                content.append(Paragraph(safe, styles["BodyText"]))
        content.append(Spacer(1, 6))
    if not content:
        content.append(Spacer(1, 1))
    SimpleDocTemplate(str(path), title="Wiederhergestelltes Dokument", author="", pageCompression=1).build(content)


def output_names(source, formats):
    names = {}
    suffix = source.suffix.lower()
    for format_name in FORMATS:
        if format_name not in formats:
            continue
        if format_name == FORMATS[0]:
            name = source.name
        else:
            ending = {
                "Word": ".docx", "Text-PDF": ".pdf",
                "Text": ".md" if suffix == ".md" else ".txt",
            }[format_name]
            name = source.name if suffix == ending else source.stem + ending
        names.setdefault(name, format_name)
    return names


def editable_word(document, destination, excluded, originals, work):
    if document.structural_word:
        source = document.source
        if source.suffix.lower() == ".doc":
            source = document.converted_word
            if source is None or not source.is_file():
                source = convert_word(document.source, work / "eingelesen", "docx")
        replace_word(source, destination, excluded, originals)
        return
    result = WordDocument()
    result.core_properties.title = "Wiederhergestelltes Dokument"
    result.core_properties.author = ""
    result.core_properties.last_modified_by = ""
    for label, text in clean_units(document, excluded):
        if label.startswith("Seite "):
            result.add_heading(label, level=2)
        for line in text.splitlines():
            result.add_paragraph(SAFE_XML.sub(" ", line))
    result.save(destination)


def plain_output(document, path, excluded):
    text = "\n\n".join(
        (f"--- {label} ---\n" if label.startswith("Seite ") else "") + value
        for label, value in clean_units(document, excluded)
    )
    try:
        data = text.encode(document.encoding)
    except UnicodeEncodeError:
        data = text.encode("utf-8")
    if document.encoding == "utf-16-be":
        data = b"\xfe\xff" + data
    path.write_bytes(data)


def selected_matches(unit, excluded):
    return [match for match in unit.matches if match.original is not None and match.code not in excluded]


def visual_positions(unit, matches):
    if unit.page is None:
        return None
    positions = [overlapping_words(unit.page.words, match.start, match.end) for match in matches]
    if any(not words or any(not word.box for word in words) for words in positions):
        return None
    return positions


def image_rotation(page, size):
    """Korrigiert die Orientierung nur für das Beschriften der Fundstellen."""
    votes = Counter()
    width, height = size
    for first, second in zip(page.words, page.words[1:]):
        a, b = first.box, second.box
        if not a or not b or "\n" in page.text[first.end:second.start]:
            continue
        horizontal = (b.left + b.right - a.left - a.right) * width
        vertical = (b.top + b.bottom - a.top - a.bottom) * height
        if abs(horizontal) > 3 * abs(vertical):
            votes[0 if horizontal > 0 else 180] += 1
        elif abs(vertical) > 3 * abs(horizontal):
            votes[270 if vertical < 0 else 90] += 1
    return votes.most_common(1)[0][0] if votes else 0


def rotate_box(box, angle):
    left, top, right, bottom = box.left, box.top, box.right, box.bottom
    if angle == 90:
        return Box(top, 1 - right, bottom, 1 - left)
    if angle == 180:
        return Box(1 - right, 1 - bottom, 1 - left, 1 - top)
    if angle == 270:
        return Box(1 - bottom, left, 1 - top, right)
    return box


def restore_image(unit, image, matches, positions):
    if not matches:
        return image
    angle = image_rotation(unit.page, image.size)
    display = image.rotate(angle, expand=True) if angle else image
    groups = []
    for match, words in zip(matches, positions):
        span = match.start, match.end, match.original
        if groups and words[0].start < groups[-1][0][-1].end:
            group_words, group_spans = groups[-1]
            group_words.extend(word for word in words if word.start >= group_words[-1].end)
            group_spans.append(span)
        else:
            groups.append((list(words), [span]))
    overlays = []
    for words, spans in groups:
        boxes = line_rectangles([rotate_box(word.box, angle) for word in words])
        value = render_text(unit.text, spans, words[0].start, words[-1].end).replace("\n", " ")
        overlays.extend((box, PSEUDONYM if index == 0 else REMOVE, value if index == 0 else "")
                        for index, box in enumerate(boxes))
    result = burn(display, overlays)
    return result.rotate(-angle, expand=True) if angle else result


def emit_visual(document, path, excluded, cancelled):
    positioned = []
    for unit in document.units:
        matches = selected_matches(unit, excluded)
        positions = visual_positions(unit, matches)
        if positions is None:
            if path.suffix.lower() == ".pdf":
                text_pdf(path, clean_units(document, excluded))
                return
            raise WorkError("Mindestens eine Kennung hat keine lesbare Bildposition. Bitte Text-PDF als Ausgabe wählen.")
        positioned.append((unit, matches, positions))

    source = Document(document.source, document.source, document.fingerprint)
    with open_images(source, dpi=192) as render:
        if path.suffix.lower() != ".pdf":
            def images():
                for unit, matches, positions in positioned:
                    if cancelled():
                        raise WorkError("Rückübersetzung abgebrochen.")
                    yield restore_image(unit, render(unit.page.index)[0], matches, positions)

            save_image_pages(path, images())
            return
        pdf = Canvas(str(path), pageCompression=1)
        pdf.setTitle("Wiederhergestelltes Dokument")
        pdf.setAuthor("")
        for unit, matches, positions in positioned:
            if cancelled():
                raise WorkError("Rückübersetzung abgebrochen.")
            image, size = render(unit.page.index)
            width, height = image.size
            result = restore_image(unit, image, matches, positions)
            page_size = size[0] * result.width / width, size[1] * result.height / height
            pdf.setPageSize(page_size)
            pdf.drawImage(ImageReader(result), 0, 0, *page_size)
            spans = [(match.start, match.end, match.original) for match in matches]
            write_text_layer(pdf, analyse(unit.page, size), unit.text, spans, size, page_size[1])
            pdf.showPage()
        pdf.save()


def emit(document, path, format_name, originals, excluded, work, cancelled):
    suffix = path.suffix.lower()
    if format_name == "Text-PDF":
        text_pdf(path, clean_units(document, excluded))
    elif suffix in (".docx", ".doc"):
        if suffix == ".doc":
            intermediate = work / "wiederhergestellt.docx"
            work.mkdir(parents=True, exist_ok=True)
            editable_word(document, intermediate, excluded, originals, work)
            convert_legacy_word(intermediate, work / "ausgabe").replace(path)
        else:
            editable_word(document, path, excluded, originals, work)
    elif suffix in (".txt", ".md"):
        plain_output(document, path, excluded)
    else:
        emit_visual(document, path, excluded, cancelled)


def restore_batch(documents, destination, formats, originals, excluded, progress, cancelled):
    if not formats or not set(formats).issubset(FORMATS):
        raise WorkError("Bitte mindestens ein Ausgabeformat wählen.")
    ready = []
    for document in documents:
        if document.error:
            continue
        if any(match.original is not None and match.code not in excluded
               for unit in document.units for match in unit.matches):
            ready.append(document)
        elif digest(document.source) != document.fingerprint:
            raise WorkError("Eine übersprungene Quelldatei hat sich geändert. Bitte die Dateien erneut prüfen.")
    if not ready:
        raise WorkError("Es gibt keine bekannten Kennungen für die ausgewählte Ausgabe.")
    outputs = [output_names(document.source, formats) for document in ready]
    counts = Counter(name.casefold() for output in outputs for name in output)
    target = destination / f"Wiederhergestellt-{secrets.token_hex(4)}"
    with TemporaryDirectory(dir=destination, prefix=".redactme-wiederherstellung-") as directory:
        stage = Path(directory) / "ausgabe"
        stage.mkdir()
        for index, (document, names) in enumerate(zip(ready, outputs), 1):
            if cancelled():
                raise WorkError("Wiederherstellung abgebrochen.")
            if digest(document.source) != document.fingerprint:
                raise WorkError("Eine Quelldatei hat sich geändert. Bitte die Dateien erneut prüfen.")
            for name, format_name in names.items():
                folder = stage if counts[name.casefold()] == 1 else stage / f"Datei {index:03}"
                folder.mkdir(exist_ok=True)
                emit(document, folder / name, format_name, originals, excluded,
                     Path(directory) / f"arbeit-{index:03}", cancelled)
            if digest(document.source) != document.fingerprint:
                raise WorkError("Eine Quelldatei hat sich während der Verarbeitung geändert.")
            progress(index, len(ready))
        if cancelled():
            raise WorkError("Wiederherstellung abgebrochen.")
        stage.replace(target)
    return target, len(ready)
