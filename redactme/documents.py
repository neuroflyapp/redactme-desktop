"""Dokumente öffnen, rendern und Text mit Positionen gewinnen.

Digitale PDFs liefern Text und Zeichenpositionen direkt. Scans, Bilder und Seiten mit Bildanteilen werden lokal
erkannt: Seite ausrichten und entzerren, Ausleuchtung ausgleichen, Schriftgrösse normieren, mit Tesseract lesen
und unsichere Wörter mit der zweiten OCR (RapidOCR) auf Wortebene prüfen und ergänzen.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
import csv
import ctypes
from functools import lru_cache
from hashlib import file_digest
from io import BytesIO, StringIO
from math import ceil, sqrt
import os
from pathlib import Path
import re
import subprocess
from time import monotonic
from threading import BoundedSemaphore, Lock, RLock
import warnings
from xml.etree import ElementTree
from zipfile import ZipFile

import numpy as np
from PIL import Image, ImageOps
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from .model import Box, Document, Page, RESOURCES, Region, Word, WorkError, normalize
from . import tesseract


WORD_FILES = {".doc", ".docx"}
HIDE_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
OCR_EXE = RESOURCES / "tesseract" / "tesseract.exe"
OCR_LANGS = {"auto": "deu+eng", "de": "deu", "en": "eng"}
SCAN_DPI = 300
Image.MAX_IMAGE_PIXELS = 90_000_000
warnings.filterwarnings("error", category=Image.DecompressionBombWarning)
SECOND_OCR_LOCK = Lock()
# PDFium is process-global. Never hold this lock while yielding pages or awaiting OCR.
PDFIUM_LOCK = RLock()
RAPID_MODELS = RESOURCES / "models" / "rapidocr"
UNMAPPED = re.compile(r"[\ufffd\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]")


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def check_source(document):
    if (digest(document.path) != document.digest or
            document.source_digest and digest(document.source) != document.source_digest):
        raise WorkError("Eine Datei hat sich seit der Analyse geändert. Bitte erneut analysieren.")


class CaptureCancelled(WorkError):
    """The active capture was stopped without classifying the file as unreadable."""


def check_cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise CaptureCancelled("Dateiöffnung abgebrochen.")


def prepare(source, scratch, ordinal, *, rendered=None, cancelled=None):
    check_cancelled(cancelled)
    source = source.resolve(strict=True)
    kind = source.suffix.lower()
    path = source
    source_digest = ""
    if kind in WORD_FILES:
        source_digest = digest(source)
        if (rendered is not None and rendered.source == source and rendered.source_digest == source_digest
                and rendered.path.suffix.lower() == ".pdf" and rendered.path.is_relative_to(scratch)):
            try:
                if digest(rendered.path) == rendered.digest:
                    check_cancelled(cancelled)
                    return Document(source, rendered.path, rendered.digest, source_digest=source_digest)
            except OSError:
                pass
        path = convert_word(source, scratch / f"word-{ordinal:04}", cancelled=cancelled)
        check_cancelled(cancelled)
        if digest(source) != source_digest:
            raise WorkError("Die Word-Datei wurde beim Öffnen geändert. Bitte erneut analysieren.")
    fingerprint = digest(path)
    check_cancelled(cancelled)
    return Document(source, path, fingerprint, source_digest=source_digest)


def check_docx(source):
    try:
        archive = ZipFile(source)
    except Exception as error:
        raise WorkError("Die Word-Datei ist beschädigt oder kein DOCX-Dokument.") from error
    with archive:
        entries = archive.infolist()
        if len(entries) > 30_000 or sum(entry.file_size for entry in entries) > 1_000_000_000:
            raise WorkError("Die Word-Datei enthält zu grosse oder zu viele interne Bestandteile.")
        for entry in entries:
            if not entry.filename.endswith(".rels"):
                continue
            if entry.file_size > 2_000_000:
                raise WorkError("Die Word-Datei enthält eine zu grosse Verknüpfungsliste.")
            try:
                relations = ElementTree.fromstring(archive.read(entry))
            except ElementTree.ParseError as error:
                raise WorkError("Die Word-Datei enthält eine beschädigte Verknüpfungsliste.") from error
            for relation in relations:
                if (relation.get("TargetMode", "").casefold() == "external"
                        and not relation.get("Type", "").endswith("/hyperlink")):
                    raise WorkError("Die Word-Datei lädt externe Inhalte. Bitte eine lokale PDF-Kopie erstellen.")


OFFICE_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">
  <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
  <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
</item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update">
  <prop oor:name="Link" oor:op="fuse"><value>2</value></prop>
</item>
<item oor:path="/org.openoffice.Office.Inet/Settings">
  <prop oor:name="ooInetProxyType" oor:op="fuse"><value>2</value></prop>
  <prop oor:name="ooInetHTTPProxyName" oor:op="fuse"><value>127.0.0.1</value></prop>
  <prop oor:name="ooInetHTTPProxyPort" oor:op="fuse"><value>9</value></prop>
  <prop oor:name="ooInetHTTPSProxyName" oor:op="fuse"><value>127.0.0.1</value></prop>
  <prop oor:name="ooInetHTTPSProxyPort" oor:op="fuse"><value>9</value></prop>
</item>
<item oor:path="/org.openoffice.Office.Jobs/Jobs/org.openoffice.Office.Jobs:Job['UpdateCheck']/Arguments">
  <prop oor:name="AutoCheckEnabled" oor:op="fuse"><value>false</value></prop>
</item>
</oor:items>"""
CONVERSIONS = {
    "pdf": 'pdf:writer_pdf_Export:{"ExportFormFields":{"type":"boolean","value":"false"}}',
    "docx": "docx:MS Word 2007 XML",
    "doc": "doc:MS Word 97",
}


@lru_cache(maxsize=4)
def office_executable(root):
    installed = root / "SourceDir" / "LibreOffice" / "program" / "soffice.com"
    if installed.is_file():
        return installed
    office = next(root.glob("**/program/soffice.com"), None)
    if office is None:
        raise WorkError("Die Word-Komponente fehlt. Bitte das vollständige Offline-Paket verwenden.")
    return office


def convert_word(source, work, target="pdf", *, cancelled=None):
    check_cancelled(cancelled)
    source, work = Path(source).resolve(), Path(work).resolve()
    if source.suffix.lower() == ".docx":
        check_docx(source)
    office = office_executable(RESOURCES / "office")
    profile = work / "profile"
    (profile / "user").mkdir(parents=True, exist_ok=True)
    (profile / "user" / "registrymodifications.xcu").write_text(OFFICE_SETTINGS, encoding="utf-8")
    command = [
        str(office), f"-env:UserInstallation={profile.as_uri()}",
        "--headless", "--nologo", "--norestore", "--nodefault",
        "--convert-to", CONVERSIONS[target], "--outdir", str(work), str(source),
    ]
    check_cancelled(cancelled)
    returncode = office_returncode(command, work, cancelled)
    result = work / (source.stem + "." + target)
    if returncode or not result.is_file() or not result.stat().st_size:
        raise WorkError("Word-Datei konnte nicht geöffnet werden. Sie ist möglicherweise gesperrt oder beschädigt.")
    return result


def stop_office(process):
    if process.poll() is not None:
        return
    # LibreOffice's launcher has subprocesses which share the private conversion profile.
    system = os.environ.get("SystemRoot", r"C:\\Windows")
    command = [os.path.join(system, "System32", "taskkill.exe"), "/pid", str(process.pid), "/t", "/f"]
    try:
        subprocess.run(command, capture_output=True, timeout=4, creationflags=HIDE_WINDOW, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if process.poll() is None:
        process.kill()


def convert_words(sources, work, *, cancelled=None):
    """Wandelt mehrere Word-Dateien in einem einzigen LibreOffice-Lauf in PDF um.

    Der Start von LibreOffice dauert einige Sekunden; bei vielen Word-Dateien spart ein gemeinsamer Lauf daher
    viel Zeit. Rückgabe: {Quelle: (PDF, Fingerabdruck der Quelle vor der Umwandlung)}. Dateien, die hier nicht
    umgewandelt werden können, fehlen im Ergebnis und werden später einzeln mit genauer Meldung geöffnet.
    """
    import shutil

    check_cancelled(cancelled)
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    staged = {}
    for number, source in enumerate(sources):
        try:
            source = Path(source).resolve(strict=True)
            if source.suffix.lower() == ".docx":
                check_docx(source)
            fingerprint = digest(source)
            copy = work / f"{number:04}{source.suffix.lower()}"
            shutil.copyfile(source, copy)
            staged[copy] = (source, fingerprint)
        except (OSError, WorkError):
            continue
    if not staged:
        return {}
    office = office_executable(RESOURCES / "office")
    profile = work / "profile"
    (profile / "user").mkdir(parents=True, exist_ok=True)
    (profile / "user" / "registrymodifications.xcu").write_text(OFFICE_SETTINGS, encoding="utf-8")
    command = [
        str(office), f"-env:UserInstallation={profile.as_uri()}",
        "--headless", "--nologo", "--norestore", "--nodefault",
        "--convert-to", CONVERSIONS["pdf"], "--outdir", str(work), *map(str, staged),
    ]
    try:
        office_returncode(command, work, cancelled, timeout=120 + 60 * len(staged))
    except WorkError:
        pass
    result = {}
    for copy, (source, fingerprint) in staged.items():
        pdf = work / (copy.stem + ".pdf")
        copy.unlink(missing_ok=True)
        if pdf.is_file() and pdf.stat().st_size:
            result[source] = (pdf, fingerprint)
    return result


def office_returncode(command, work, cancelled, timeout=600):
    options = {
        "cwd": work,
        "env": {**os.environ, "TEMP": str(work), "TMP": str(work)},
        "creationflags": HIDE_WINDOW,
    }
    try:
        if cancelled is None:
            return subprocess.run(command, capture_output=True, timeout=timeout, check=False, **options).returncode
        deadline = monotonic() + timeout
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options) as process:
            try:
                while True:
                    check_cancelled(cancelled)
                    try:
                        process.communicate(timeout=0.2)
                        return process.returncode
                    except subprocess.TimeoutExpired:
                        if monotonic() >= deadline:
                            raise
            except (CaptureCancelled, subprocess.TimeoutExpired):
                stop_office(process)
                raise
    except subprocess.TimeoutExpired as error:
        raise WorkError("Die Word-Datei konnte nicht rechtzeitig geöffnet werden.") from error


@contextmanager
def open_pdf(path):
    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as error:
            raise WorkError("Die PDF-Datei ist beschädigt oder passwortgeschützt.") from error
    try:
        with PDFIUM_LOCK:
            if len(pdf) == 0:
                raise WorkError("Die PDF-Datei enthält keine Seiten.")
        yield pdf
    finally:
        with PDFIUM_LOCK:
            pdf.close()


def page_count(document):
    if document.path.suffix.lower() == ".pdf":
        with open_pdf(document.path) as pdf, PDFIUM_LOCK:
            return len(pdf)
    with Image.open(document.path) as image:
        return getattr(image, "n_frames", 1)


def pdf_image(page, dpi, pixel_limit=None):
    width, height = page.get_size()
    scale = min(dpi / 72, 5500 / max(width, height, 1))
    if pixel_limit is not None:
        scale = min(scale, sqrt(max(1, pixel_limit) / max(1, width * height)))
    bitmap = page.render(scale=scale, draw_annots=True, may_draw_forms=True, fill_color=(255, 255, 255, 255))
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def image_frame(image, index, limit=None):
    image.seek(index)
    frame = ImageOps.exif_transpose(image)
    if limit:
        frame.thumbnail((limit, limit), Image.Resampling.LANCZOS, reducing_gap=3.0)
    if any(band.lower() == "a" for band in frame.getbands()) or "transparency" in frame.info:
        layer = frame.convert("RGBA")
        paper = Image.new("RGB", layer.size, "white")
        paper.paste(layer, mask=layer.getchannel("A"))
        return paper
    return frame if frame.mode == "RGB" else frame.convert("RGB")


def page_image(document, index, dpi=120, *, pixel_limit=None):
    with open_images(document, dpi, pixel_limit=pixel_limit) as render:
        return render(index)


@contextmanager
def open_images(document, dpi=120, *, pixel_limit=None):
    if document.path.suffix.lower() == ".pdf":
        with open_pdf(document.path) as pdf:
            with PDFIUM_LOCK:
                pdf.init_forms()

            def render(index):
                with PDFIUM_LOCK, closing(pdf[index]) as page:
                    return pdf_image(page, dpi, pixel_limit), page.get_size()

            yield render
    else:
        with Image.open(document.path) as image:
            def render(index):
                image.seek(index)
                limit = 5000 if dpi > 150 else 1800
                if pixel_limit is not None:
                    longest = max(image.size)
                    limit = min(limit, max(1, int(longest * sqrt(max(1, pixel_limit) / (image.width * image.height)))))
                frame = image_frame(image, index, limit=limit)
                scale = 595 / frame.width
                return frame, (595, frame.height * scale)

            yield render


SERIF_NAMES = re.compile(r"(?i)times|serif(?!.*sans)|georgia|garamond|cambria|book|roman|minion|palatino|century")


def char_styles(page):
    """Schriftgrösse, Fett, Kursiv und Serifen je Zeichen einer PDF-Seite."""
    result = {}
    with closing(page.get_textpage()) as layer:
        buffer = ctypes.create_string_buffer(256)
        flags = ctypes.c_int()
        for index in range(layer.count_chars()):
            size = pdfium_c.FPDFText_GetFontSize(layer, index)
            if size <= 0:
                continue
            weight = pdfium_c.FPDFText_GetFontWeight(layer, index)
            length = pdfium_c.FPDFText_GetFontInfo(layer, index, buffer, len(buffer), ctypes.byref(flags))
            name = buffer.raw[:max(0, length - 1)].decode("utf-8", "replace") if length else ""
            bold = weight >= 600 or "bold" in name.lower() or bool(flags.value & 0x40000)
            italic = bool(flags.value & 0x40) or "italic" in name.lower() or "oblique" in name.lower()
            serif = bool(flags.value & 0x2) or bool(SERIF_NAMES.search(name))
            result[index] = (round(size, 1), bold, italic, serif)
    return result


@contextmanager
def open_details(document, dpi=None):
    """Liefert je Seite (Bild oder None, Seitengrösse in Punkt, Schriftstile je Wortindex)."""
    pages = {page.index: page for page in document.pages}
    if document.path.suffix.lower() == ".pdf":
        with open_pdf(document.path) as pdf:
            if dpi:
                with PDFIUM_LOCK:
                    pdf.init_forms()

            def details(index):
                with PDFIUM_LOCK, closing(pdf[index]) as page:
                    image = pdf_image(page, dpi) if dpi else None
                    size = page.get_size()
                    try:
                        styles = char_styles(page)
                    except Exception:
                        styles = {}
                    return image, size, styles

            yield lambda index: _word_styles(details, index, pages)
    else:
        with Image.open(document.path) as image:
            def details(index):
                frame = image_frame(image, index, limit=5000)
                size = (595, frame.height * 595 / frame.width)
                return (frame if dpi else None), size, {}

            yield lambda index: _word_styles(details, index, pages)


def _word_styles(details, index, pages):
    image, size, styles = details(index)
    page = pages.get(index)
    if page is None or not styles:
        return image, size, {}
    return image, size, {number: styles[word.start] for number, word in enumerate(page.words)
                         if word.conf < 0 and word.start in styles}


def device_box(page, coords):
    left, bottom, right, top = coords
    points = []
    dx, dy = ctypes.c_int(), ctypes.c_int()
    # Device axes turn by right angles. Opposite corners enclose the bounds.
    for x, y in ((left, bottom), (right, top)):
        if not pdfium_c.FPDF_PageToDevice(page, 0, 0, 100_000, 100_000, 0,
                                          x, y, ctypes.byref(dx), ctypes.byref(dy)):
            return None
        points.append((dx.value / 100_000, dy.value / 100_000))
    xs, ys = zip(*points)
    box = Box(max(0, min(xs)), max(0, min(ys)), min(1, max(xs)), min(1, max(ys)))
    return box if box.area else None


def raster_regions(page):
    """Return image bounds, or None when clipping could exclude content."""
    regions = []
    try:
        for picture in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,)):
            if picture.container is not None:
                return None
            box = device_box(page, picture.get_bounds())
            if box is None:
                continue
            # Include the outermost strokes and allow for OCR segmentation.
            box = Box(max(0, box.left - 0.005), max(0, box.top - 0.005),
                      min(1, box.right + 0.005), min(1, box.bottom + 0.005))
            while (other := next((region for region in regions if region.overlap(box)), None)) is not None:
                regions.remove(other)
                box = box.union(other)
            regions.append(box)
            if len(regions) > 8:
                return None
    except pdfium.PdfiumError:
        return None
    return regions if sum(region.area for region in regions) < 0.6 else None


def native_text(page):
    with closing(page.get_textpage()) as layer:
        chars = []
        for index in range(layer.count_chars()):
            code = pdfium_c.FPDFText_GetUnicode(layer, index)
            char = chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "\ufffd"
            if code == 2 and pdfium_c.FPDFText_IsHyphen(layer, index) > 0:
                char = "\u00ad"
            chars.append(" " if ord(char) < 32 and char not in "\n\r\t" else char)
        text = "".join(chars)
        words = []
        rect = pdfium_c.FS_RECTF()
        for match in re.finditer(r"\S+", text):
            left, bottom, right, top = float("inf"), float("inf"), -float("inf"), -float("inf")
            for index in range(match.start(), match.end()):
                if pdfium_c.FPDFText_GetLooseCharBox(layer, index, rect) and rect.right > rect.left and rect.top > rect.bottom:
                    left, bottom = min(left, rect.left), min(bottom, rect.bottom)
                    right, top = max(right, rect.right), max(top, rect.top)
            box = device_box(page, (left, bottom, right, top)) if right > left and top > bottom else None
            obj = pdfium_c.FPDFText_GetTextObject(layer, match.start())
            invisible = obj and pdfium_c.FPDFTextObj_GetTextRenderMode(obj) == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE
            uncertain = invisible or UNMAPPED.search(match.group())
            words.append(Word(match.start(), match.end(), box, 50.0 if uncertain else -1.0))
    return text, words


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------

def parse_tsv(table, width, height):
    rows = []
    for row in csv.DictReader(StringIO(table), delimiter="\t", quoting=csv.QUOTE_NONE):
        value = (row.get("text") or "").strip()
        if not value or row.get("level") != "5":
            continue
        try:
            x, y, w, h = (int(row[field]) for field in ("left", "top", "width", "height"))
            confidence = float(row["conf"])
        except (TypeError, ValueError):
            continue
        box = Box(x / width, y / height, (x + w) / width, (y + h) / height)
        line = ("t", row["block_num"], row["par_num"], row["line_num"])
        rows.append((value, box, confidence, line))
    return rows


def recognize(image, language, mode, dpi=300):
    try:
        table = tesseract.recognize(image, OCR_LANGS[language], mode, dpi)
    except OSError:
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        run = subprocess.run(
            [str(OCR_EXE), "stdin", "stdout", "--tessdata-dir", str(OCR_EXE.parent / "tessdata"),
             "-l", OCR_LANGS[language], "--psm", str(mode), "--dpi", str(int(dpi)), "tsv"],
            input=buffer.getvalue(), capture_output=True, timeout=180, check=False,
            creationflags=HIDE_WINDOW, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        if run.returncode or not run.stdout:
            raise WorkError("OCR konnte diese Seite nicht lesen.")
        table = run.stdout.decode("utf-8", "replace")
    return parse_tsv(table, *image.size)


@lru_cache(maxsize=1)
def second_ocr():
    from rapidocr import EngineType, LangRec, OCRVersion, RapidOCR

    detector, recognizer = RAPID_MODELS / "det.onnx", RAPID_MODELS / "rec.onnx"
    if not detector.is_file() or not recognizer.is_file():
        raise WorkError("Die zweite OCR-Komponente fehlt.")
    return RapidOCR(params={
        "Global.use_cls": False, "Global.log_level": "critical", "Global.max_side_len": 1600,
        "Det.engine_type": EngineType.ONNXRUNTIME, "Det.ocr_version": OCRVersion.PPOCRV5,
        "Det.model_path": str(detector),
        "Rec.engine_type": EngineType.ONNXRUNTIME, "Rec.ocr_version": OCRVersion.PPOCRV5,
        "Rec.lang_type": LangRec.LATIN, "Rec.model_path": str(recognizer),
        "EngineConfig.onnxruntime.intra_op_num_threads": max(1, min(4, os.cpu_count() or 2)),
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    })


def polygon_box(polygon, width, height):
    xs, ys = zip(*polygon)
    return Box(max(0, float(min(xs)) / width), max(0, float(min(ys)) / height),
               min(1, float(max(xs)) / width), min(1, float(max(ys)) / height))


def recognize_second(image, words=True):
    """Zweite OCR. Liefert Wörter mit eigenen Rechtecken, sonst Zeilen."""
    with SECOND_OCR_LOCK:
        result = second_ocr()(np.asarray(image.convert("RGB")), return_word_box=words)
    if result.boxes is None or result.txts is None:
        return []
    width, height = image.size
    rows = []
    word_results = getattr(result, "word_results", None) if words else None
    for line, (value, polygon, confidence) in enumerate(zip(result.txts, result.boxes, result.scores)):
        key = ("r", line)
        items = word_results[line] if word_results and line < len(word_results) else None
        if items:
            positioned = []
            for token, score, corners in items:
                if corners is not None and str(token).strip():
                    box = polygon_box(corners, width, height)
                    if box.area:
                        positioned.append((str(token).strip(), box, float(score) * 100, key))
            # Some recognition lines have no word polygons, or omit punctuation. A line-level
            # box is safer on that line than losing the unmatched characters.
            stream = "".join(item[0] for item in positioned)
            if positioned and "".join(stream.split()) == "".join(value.split()):
                rows.extend(positioned)
                continue
        box = polygon_box(polygon, width, height)
        if box.area and value.strip():
            rows.append((value.strip(), box, float(confidence) * 100, key))
    return rows


def ocr_quality(rows):
    return sum(len(text) * max(0, confidence - 40) for text, _, confidence, _ in rows)


def mean_confidence(rows):
    letters = sum(len(text) for text, *_ in rows)
    return sum(len(text) * confidence for text, _, confidence, _ in rows) / letters if letters else 0


class Transform:
    """Affine Abbildung von Originalpixeln auf das aufbereitete Bild und zurück."""

    def __init__(self, width, height):
        self.width, self.height = width, height
        self.matrix = np.array([[1.0, 0, 0], [0, 1.0, 0]])

    def then(self, matrix):
        full = np.vstack([self.matrix, [0, 0, 1]])
        step = np.vstack([np.asarray(matrix, dtype=float), [0, 0, 1]])
        self.matrix = (step @ full)[:2]

    def original(self, box, width, height):
        import cv2

        inverse = cv2.invertAffineTransform(self.matrix)
        corners = np.array([[box.left * width, box.top * height, 1], [box.right * width, box.top * height, 1],
                            [box.left * width, box.bottom * height, 1], [box.right * width, box.bottom * height, 1]])
        points = corners @ inverse.T
        return Box(max(0.0, points[:, 0].min() / self.width), max(0.0, points[:, 1].min() / self.height),
                   min(1.0, points[:, 0].max() / self.width), min(1.0, points[:, 1].max() / self.height))


def text_height(gray):
    """Mittlere Höhe der Schriftzeichen in Pixeln, geschätzt über zusammenhängende Flächen."""
    import cv2

    factor = min(1.0, 1600 / max(gray.shape))
    small = cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA) if factor < 1 else gray
    small = flatten_light(cv2.medianBlur(small, 3))
    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    count, _, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if count < 12:
        return None
    heights = stats[1:, cv2.CC_STAT_HEIGHT].astype(float)
    widths = stats[1:, cv2.CC_STAT_WIDTH].astype(float)
    areas = stats[1:, cv2.CC_STAT_AREA].astype(float)
    # Flecken und Rauschen sind klein und dicht besetzt; Schriftzeichen haben eine typische Form.
    useful = ((heights >= 4) & (heights <= 120 * factor + 3) & (widths <= heights * 3) & (widths >= 2)
              & (areas >= 10) & (areas <= heights * widths * 0.9))
    if useful.sum() < 10:
        return None
    return float(np.percentile(heights[useful], 60)) / factor


def flatten_light(gray):
    """Gleicht Schatten und ungleichmässige Ausleuchtung aus."""
    import cv2

    size = max(15, (min(gray.shape) // 40) | 1)
    background = cv2.medianBlur(cv2.dilate(gray, np.ones((7, 7), np.uint8)), min(size, 255))
    difference = 255 - cv2.absdiff(gray, background)
    return cv2.normalize(difference, None, 0, 255, cv2.NORM_MINMAX)


def skew(gray):
    """Schätzt die Schräglage der Textzeilen in Grad (positiv = gegen den Uhrzeigersinn gedreht)."""
    import cv2

    factor = min(1.0, 1000 / max(gray.shape))
    small = cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
    _, binary = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if binary.mean() < 1 or binary.mean() > 120:
        return 0.0
    height, width = binary.shape
    centre = (width / 2, height / 2)

    def score(angle):
        matrix = cv2.getRotationMatrix2D(centre, angle, 1.0)
        rotated = cv2.warpAffine(binary, matrix, (width, height), flags=cv2.INTER_NEAREST, borderValue=0)
        profile = rotated.sum(axis=1, dtype=np.float64)
        return float(np.square(np.diff(profile)).sum())

    best = max(np.arange(-10, 10.01, 0.5), key=score)
    best = max(np.arange(best - 0.5, best + 0.51, 0.1), key=score)
    return float(best) if abs(best) >= 0.25 else 0.0


def prepare_scan(image):
    """Bereitet ein Seitenbild für die OCR auf. Rückgabe: Graubild, Transformation, geschätzte DPI, Hinweise."""
    import cv2

    gray = np.asarray(image.convert("L"))
    transform = Transform(gray.shape[1], gray.shape[0])
    notes = []
    angle = skew(gray)
    if angle:
        height, width = gray.shape
        matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
        cos, sin = abs(matrix[0, 0]), abs(matrix[0, 1])
        new_width, new_height = int(height * sin + width * cos), int(height * cos + width * sin)
        matrix[0, 2] += new_width / 2 - width / 2
        matrix[1, 2] += new_height / 2 - height / 2
        gray = cv2.warpAffine(gray, matrix, (new_width, new_height), flags=cv2.INTER_CUBIC, borderValue=255)
        transform.then(matrix)
        notes.append(f"Schräglage {abs(angle):.1f}° ausgeglichen.")
    height_px = text_height(gray)
    dpi = 300
    if height_px:
        # Tesseract liest am zuverlässigsten bei etwa 22–34 Pixel hohen Zeichen.
        factor = 1.0
        if height_px < 20:
            factor = min(3.5, 27 / height_px)
        elif height_px > 60:
            factor = max(0.35, 36 / height_px)
        # Sehr grosse Bilder verlangsamen die Erkennung ohne Gewinn an Genauigkeit.
        factor = min(factor, 4600 / max(gray.shape))
        if abs(factor - 1) > 0.08:
            gray = cv2.resize(gray, None, fx=factor, fy=factor,
                              interpolation=cv2.INTER_CUBIC if factor > 1 else cv2.INTER_AREA)
            transform.then([[factor, 0, 0], [0, factor, 0]])
            height_px *= factor
        dpi = int(max(150, min(450, 300 * height_px / 28)))
    return gray, transform, dpi, notes


def binarize(gray):
    import cv2

    smooth = cv2.medianBlur(gray, 3)
    block = max(15, (min(gray.shape) // 60) | 1)
    return cv2.adaptiveThreshold(smooth, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 15)


def overlap_ratio(first, second):
    smaller = min(first.area, second.area)
    return first.overlap(second) / smaller if smaller else 0


DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "|": "1"})


def fix_digits(token):
    """Korrigiert O/0- und l/1-Verwechslungen in überwiegend numerischen Angaben."""
    digits = sum(char.isdigit() for char in token)
    letters = sum(char.isalpha() for char in token)
    if digits < 3 or digits < letters * 2:
        return token
    chars = list(token)
    for index, char in enumerate(chars):
        if char in "OolI|":
            left = chars[index - 1] if index else ""
            right = chars[index + 1] if index + 1 < len(chars) else ""
            if (left.isdigit() or left in ".-/ ") and (right.isdigit() or right in ".-/" or not right):
                chars[index] = char.translate(DIGIT_FIX)
    return "".join(chars)


def plain(text):
    """Vergleichsform ohne Leerzeichen und diakritische Zeichen."""
    import unicodedata

    folded = unicodedata.normalize("NFKD", normalize(text).replace(" ", ""))
    return "".join(char for char in folded if not unicodedata.combining(char))


def merge_engines(primary, secondary):
    """Verbessert unsichere Tesseract-Wörter mit der zweiten OCR und ergänzt fehlende Wörter."""
    result = [list(row) for row in primary]
    added = changed = 0
    for text, box, confidence, line in secondary:
        overlaps = [index for index, row in enumerate(result) if overlap_ratio(row[1], box) > 0.45]
        if not overlaps:
            if confidence >= 75 and sum(char.isalnum() for char in text) >= 1:
                host = max(result, key=lambda row: vertical_overlap(row[1], box), default=None)
                key = host[3] if host is not None and vertical_overlap(host[1], box) > 0.6 else line
                result.append([text, box, confidence * 0.92, key])
                added += 1
            continue
        if len(overlaps) == 1:
            row = result[overlaps[0]]
            similar = 0.5 <= len(text) / max(1, len(row[0])) <= 2
            if normalize(text) == normalize(row[0]):
                row[2] = max(row[2], min(99.0, (row[2] + confidence) / 2 + 8))
            elif similar and (confidence > row[2] + 12 or confidence >= 97 and row[2] < 92
                              or confidence >= 95 and plain(text) == plain(row[0])
                              and sum(ord(char) > 127 for char in text) > sum(ord(char) > 127 for char in row[0])):
                row[0], row[1], row[2] = text, row[1].union(box), confidence * 0.95
                changed += 1
        else:
            average = sum(result[index][2] for index in overlaps) / len(overlaps)
            joined = "".join(result[index][0] for index in overlaps)
            same = plain(joined) == plain(text)
            if " " not in text and (confidence > average + 20 or confidence >= 95 and same
                                    or confidence >= 97 and average < 92):
                first = result[overlaps[0]]
                for index in overlaps[1:]:
                    first[1] = first[1].union(result[index][1])
                first[0], first[2] = text, confidence * 0.95
                for index in sorted(overlaps[1:], reverse=True):
                    result.pop(index)
                changed += 1
    return [tuple(row) for row in result], added, changed


def vertical_overlap(first, second):
    shared = min(first.bottom, second.bottom) - max(first.top, second.top)
    smaller = min(first.bottom - first.top, second.bottom - second.top)
    return shared / smaller if smaller > 0 else 0


def ordered_lines(rows):
    """Gruppiert Wörter nach Zeilen in Lesereihenfolge."""
    lines = {}
    for row in rows:
        lines.setdefault(row[3], []).append(row)
    ordered = []
    for key, members in lines.items():
        members.sort(key=lambda row: row[1].left)
        ordered.append(members)
    # Zeilen ohne Tesseract-Struktur werden nach ihrer Höhe eingeordnet.
    structured = [line for line in ordered if line[0][3][0] == "t"]
    loose = sorted((line for line in ordered if line[0][3][0] != "t"), key=lambda line: line[0][1].top)
    for line in loose:
        top = line[0][1].top
        position = next((index for index, other in enumerate(structured)
                         if other[0][1].top > top + 0.002), len(structured))
        structured.insert(position, line)
    return structured


def rotate_image(image, angle):
    return image.rotate(angle, expand=True)


def unrotate(box, angle):
    if angle == 90:
        return Box(1 - box.bottom, box.left, 1 - box.top, box.right)
    if angle == 180:
        return Box(1 - box.right, 1 - box.bottom, 1 - box.left, 1 - box.top)
    return Box(box.top, 1 - box.right, box.bottom, 1 - box.left)


def orientation(image, language):
    """Prüft bei schwachem Ergebnis eine um 90, 180 oder 270 Grad gedrehte Seite. Rückgabe: Winkel."""
    import cv2

    small = image.convert("L")
    small.thumbnail((1400, 1400))
    gray = np.asarray(small)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    rows = float(np.var(binary.sum(axis=1, dtype=np.float64)))
    columns = float(np.var(binary.sum(axis=0, dtype=np.float64)))
    candidates = (0, 90, 270, 180) if columns > rows * 1.3 else (0, 180)
    scores = {}
    for angle in candidates:
        try:
            rows_found = recognize(small.rotate(angle, expand=True) if angle else small, language, 6, 200)
        except (OSError, ValueError, subprocess.TimeoutExpired, WorkError):
            continue
        scores[angle] = ocr_quality(rows_found)
    if not scores:
        return 0
    best = max(scores, key=scores.get)
    return best if best and scores[best] > max(150, scores.get(0, 0) * 1.25) else 0


def missing_text(image, rows):
    return bool(missing_bands(image, rows, first=True))


def missing_bands(image, rows, first=False):
    """Zeilenbänder mit textähnlicher Tinte ausserhalb erkannter Wörter (oben, unten; relativ zur Höhe)."""
    import cv2

    small = image.convert("L")
    small.thumbnail((1200, 1200))
    _, binary = cv2.threshold(np.asarray(small), 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    height, width = binary.shape
    found = []
    if binary.mean() > 100:
        return found
    for _, box, _, _ in rows:
        # Cover minor differences between a glyph and the OCR geometry.
        left, top = max(0, int(box.left * width) - 2), max(0, int(box.top * height) - 2)
        right, bottom = min(width, ceil(box.right * width) + 2), min(height, ceil(box.bottom * height) + 2)
        if right > left and bottom > top:
            binary[top:bottom, left:right] = 0
    inked = np.count_nonzero(binary, axis=1) >= max(3, width * 0.004)
    edges = np.flatnonzero(np.diff(inked.astype(np.int8), prepend=0, append=0))
    for top, bottom in zip(edges[::2], edges[1::2]):
        if bottom - top < 3:
            continue
        band = binary[top:bottom]
        if np.count_nonzero(band.any(axis=0)) < max(8, width * 0.01):
            continue
        _, _, stats, _ = cv2.connectedComponentsWithStats(band, connectivity=8)
        glyphs = sum(h >= 3 and 2 <= w <= 4 * h and area >= 6 for _, _, w, h, area in stats[1:])
        if glyphs >= 3:
            found.append((top / height, bottom / height))
            if first:
                return found
    return found


def second_reading(base, rows, intensive):
    """Zweite OCR nur dort, wo Tesseract unsicher war oder Text fehlt; bei viel Unsicherheit die ganze Seite.

    Die zweite OCR braucht für eine ganze Seite oft ein Vielfaches der Zeit von Tesseract. Einzelne unsichere
    Zeilen werden daher als Ausschnitt gelesen und die Wortrechtecke auf die Seite zurückgerechnet.
    """
    # Fehlen ganze Zeilen oder ist die Lesung insgesamt unsicher, wird die ganze Seite nachgelesen. Ausschnitte
    # nur für einzelne unsichere Wörter auf einer sonst sicher gelesenen Seite.
    if intensive or not rows or mean_confidence(rows) < 88 or missing_bands(base, rows, first=True):
        return recognize_second(base)
    lines = {}
    for text, box, confidence, key in rows:
        lines.setdefault(key, []).append((box, confidence))
    targets = []
    for members in lines.values():
        if any(confidence < 75 for _, confidence in members):
            box = members[0][0]
            for other, _ in members[1:]:
                box = box.union(other)
            pad = (box.bottom - box.top) * 0.6
            targets.append(Box(max(0, box.left - 0.03), max(0, box.top - pad), min(1, box.right + 0.03),
                               min(1, box.bottom + pad)))
    merged = []
    for box in sorted(targets, key=lambda item: (item.top, item.left)):
        if merged and merged[-1].overlap(box) > 0 or merged and box.top <= merged[-1].bottom and \
                box.left <= merged[-1].right and box.right >= merged[-1].left:
            merged[-1] = merged[-1].union(box)
        else:
            merged.append(box)
    if not merged or sum(box.area for box in merged) > 0.35:
        return recognize_second(base)
    width, height = base.size
    found = []
    for number, region in enumerate(merged):
        left, top = int(region.left * width), int(region.top * height)
        right, bottom = ceil(region.right * width), ceil(region.bottom * height)
        if right - left < 8 or bottom - top < 8:
            continue
        crop = base.crop((left, top, right, bottom))
        for text, box, confidence, key in recognize_second(crop):
            found.append((text, Box((left + box.left * (right - left)) / width, (top + box.top * (bottom - top)) / height,
                                    (left + box.right * (right - left)) / width,
                                    (top + box.bottom * (bottom - top)) / height),
                          confidence, ("r", number, *key[1:])))
    return found


def read_scan(image, language, intensive=False):
    """Erkennt eine Bildseite. Rückgabe: Wortzeilen (Text, Box im Originalbild, Konfidenz, Zeile) und Hinweise."""
    limits = image.getextrema()
    if image.mode == "L":
        limits = (limits,)
    if image.mode in ("L", "RGB") and all(low >= 245 and high - low <= 2 for low, high in limits):
        return [], []
    notes = []
    turned = 0
    base = image
    gray, transform, dpi, prepared_notes = prepare_scan(base)
    processed = Image.fromarray(gray)

    def tesseract_rows(picture):
        try:
            found = recognize(picture, language, 3, dpi)
        except (OSError, ValueError, subprocess.TimeoutExpired, WorkError):
            found = []
        if len(found) < 8 or mean_confidence(found) < 62:
            try:
                sparse = recognize(picture, language, 11, dpi)
            except (OSError, ValueError, subprocess.TimeoutExpired, WorkError):
                return found
            if ocr_quality(sparse) > ocr_quality(found) * 1.1:
                return sparse
        return found

    rows = tesseract_rows(processed)
    if not rows or mean_confidence(rows) < 55 or len(rows) < 4:
        angle = orientation(image, language)
        if angle:
            turned = angle
            base = rotate_image(image, angle)
            gray, transform, dpi, prepared_notes = prepare_scan(base)
            processed = Image.fromarray(gray)
            rows = tesseract_rows(processed)
            notes.append("Ausrichtung der Seite für die OCR korrigiert.")
    notes.extend(prepared_notes)
    if rows and mean_confidence(rows) < 85:
        try:
            light = Image.fromarray(flatten_light(gray))
            alternative = recognize(light, language, 3, dpi)
            if ocr_quality(alternative) > ocr_quality(rows) * 1.05:
                rows = alternative
                processed = light
                notes.append("Ausleuchtung ausgeglichen.")
            if mean_confidence(rows) < 72:
                import cv2

                # Gegen Fleckenrauschen (Fax, Kopie) und für ungleichmässigen Kontrast.
                for candidate in (cv2.medianBlur(np.asarray(processed), 5), binarize(np.asarray(processed))):
                    alternative = recognize(Image.fromarray(candidate), language, 3, dpi)
                    if ocr_quality(alternative) > ocr_quality(rows) * 1.05:
                        rows = alternative
        except (OSError, ValueError, subprocess.TimeoutExpired, WorkError):
            pass
    width, height = processed.size
    rows = [(text, transform.original(box, width, height), confidence, key) for text, box, confidence, key in rows]
    uncertain = sum(confidence < 75 for _, _, confidence, _ in rows)
    # Short labels and stamps often contain names or IDs whose accents matter.
    # Bound the extra comparison to small images, leaving full-page OCR on its existing path.
    compact_text = 0 < len(rows) <= 9 and base.width * base.height <= 700_000
    if (intensive or compact_text or not rows or mean_confidence(rows) < 91 or uncertain
            or missing_text(base, rows)):
        try:
            secondary = recognize_second(base) if compact_text else second_reading(base, rows, intensive)
        except Exception:
            secondary = []
        if secondary:
            if not rows or ocr_quality(secondary) > max(1, ocr_quality(rows)) * 1.6:
                rows = secondary
                notes.append("Zweite OCR verwendet.")
            else:
                rows, added, changed = merge_engines(rows, secondary)
                if added or changed:
                    notes.append(f"Zweite OCR: {changed} Wörter korrigiert, {added} ergänzt.")
    result = []
    for line in ordered_lines(rows):
        for text, box, confidence, key in line:
            if confidence < 75 and not any(char.isalnum() or char in "\u00a7\u00b6$\u20ac\u00a3%+@#&=" for char in text):
                # Isolated lines and spots can otherwise dominate a sparse scan.
                continue
            result.append((fix_digits(text), unrotate(box, turned) if turned else box, confidence, key))
    return result, notes


def scan_regions(image, language, intensive, regions):
    if regions is None:
        return read_scan(image, language, intensive)

    width, height = image.size
    rows, notes = [], []
    for number, region in enumerate(sorted(regions, key=lambda box: (box.top, box.left))):
        left, top = int(region.left * width), int(region.top * height)
        right, bottom = ceil(region.right * width), ceil(region.bottom * height)
        pixels_w, pixels_h = right - left, bottom - top
        if pixels_w <= 0 or pixels_h <= 0:
            continue
        try:
            found, details = read_scan(image.crop((left, top, right, bottom)), language, intensive)
        except Exception:
            notes.append("OCR eines Bildbereichs fehlgeschlagen. Bild prüfen.")
            continue
        for value, box, confidence, line in found:
            original = Box((left + box.left * pixels_w) / width, (top + box.top * pixels_h) / height,
                           (left + box.right * pixels_w) / width, (top + box.bottom * pixels_h) / height)
            rows.append((value, original, confidence, (number, *line)))
        notes.extend(details)
    return rows, list(dict.fromkeys(notes))


def scan_picture(page, image, language, intensive=False, regions=None):
    primary = OCR_EXE.is_file() or (tesseract.TESSERACT / "libtesseract-5.dll").is_file()
    if not primary and not all((RAPID_MODELS / name).is_file() for name in ("det.onnx", "rec.onnx")):
        page.note = "OCR-Komponente fehlt. Bild pr\u00fcfen."
        return
    try:
        rows, notes = scan_regions(image, language, intensive, regions)
    except Exception:
        rows, notes = [], ["OCR fehlgeschlagen."]
    existing = [word for word in page.words if word.box]
    tiles = {}
    for word in existing:
        for band in range(int(word.box.top * 50), int(word.box.bottom * 50) + 1):
            tiles.setdefault(band, set()).add(word)
    pieces = [page.text] if page.text else []
    offset = len(page.text)
    previous_line = None
    added = []
    for value, box, confidence, line in rows:
        nearby = set()
        for band in range(int(box.top * 50), int(box.bottom * 50) + 1):
            nearby.update(tiles.get(band, ()))
        covered = 0.0
        duplicate = False
        for word in nearby:
            overlap = word.box.overlap(box)
            if overlap > 0.55 * min(word.box.area, box.area):
                if normalize(page.text[word.start:word.end]) == normalize(value):
                    duplicate = True
                    break
            if word.conf < 0:
                covered += overlap
        # The visible PDF text is more reliable than a competing OCR reading of the same ink.
        if duplicate or covered > 0.7 * box.area:
            continue
        if offset:
            separator = "\n" if line != previous_line else " "
            pieces.append(separator)
            offset += len(separator)
        pieces.append(value)
        word = Word(offset, offset + len(value), box, round(max(0.0, min(100.0, confidence)), 1))
        page.words.append(word)
        added.append(word)
        offset += len(value)
        previous_line = line
    page.text = "".join(pieces)
    uncertain = sum(0 <= word.conf < 55 for word in page.words)
    if not rows:
        summary = "OCR ohne lesbaren Text. Bild und Handschrift pr\u00fcfen."
    elif existing:
        summary = f"OCR erg\u00e4nzt {len(added)} W\u00f6rter"
        summary += f", {uncertain} unsicher." if uncertain else "."
        summary += " Bildinhalte pr\u00fcfen."
    else:
        summary = f"OCR \u00b7 {len(added)} W\u00f6rter"
        summary += f", {uncertain} unsicher (gestrichelt)." if uncertain else "."
        summary += " Bild auf fehlende W\u00f6rter und Handschrift pr\u00fcfen."
    page.note = " ".join([summary, *notes])


# ---------------------------------------------------------------------------
# Unterschriften
# ---------------------------------------------------------------------------

SIGNATURE_CUES = re.compile(
    r"(?i)\b(?:unterschrift(?:en)?|unterzeichnet|signatur|signature|signed|gez\.|sig\.|i\.\s?a\.|i\.\s?v\.|ppa?\.|"
    r"mit\s+freundlichen|freundliche\s+gr|hochachtungsvoll|beste\s+gr|sincerely|kind\s+regards|yours\s+faithfully|"
    r"ort\s*(?:,|und)\s*datum|datum\s*(?:/|und|,)\s*unterschrift)"
)


def signature_regions(image, words, text):
    """Findet Freihandlinien ausserhalb des Textes, die wie eine Unterschrift aussehen.

    Text, gerade Linien, Tabellenrahmen und dichte Flächen (Fotos, Logos) werden ausgeblendet. Übrig bleibende,
    locker gezeichnete Linienzüge werden nach Form, Lage und der Nähe zu «Unterschrift», «gez.» oder einer
    Grussformel bewertet. Rückgabe: Liste aus (Box, Bewertung).
    """
    import cv2

    gray = np.asarray(image.convert("L"))
    if gray.size == 0:
        return []
    factor = min(1.0, 1100 / max(gray.shape))
    if factor < 1:
        gray = cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_AREA)
    height, width = gray.shape
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if ink.mean() > 90:
        return []
    for word in words:
        # Unsichere OCR-Lesungen liegen oft auf der Unterschrift selbst und werden daher nicht ausgeblendet.
        if word.box is None or 0 <= word.conf < 60:
            continue
        pad = 0.25 * (word.box.bottom - word.box.top)
        x0, y0 = max(0, int((word.box.left - pad / 2) * width)), max(0, int((word.box.top - pad) * height))
        x1, y1 = min(width, ceil((word.box.right + pad / 2) * width)), min(height, ceil((word.box.bottom + pad) * height))
        ink[y0:y1, x0:x1] = 0
    # Gerade Linien und Rahmen entfernen.
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, width // 18), 1)))
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, height // 18))))
    strokes = cv2.subtract(ink, cv2.bitwise_or(horizontal, vertical))
    strokes = cv2.morphologyEx(strokes, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    if strokes.mean() < 0.05:
        return []
    joined = cv2.dilate(strokes, cv2.getStructuringElement(cv2.MORPH_RECT, (max(9, width // 45), max(5, height // 90))))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(joined, connectivity=8)
    cues = []
    for match in SIGNATURE_CUES.finditer(text):
        boxes = [word.box for word in words if word.box and word.start < match.end() and word.end > match.start()]
        if boxes:
            box = boxes[0]
            for other in boxes[1:]:
                box = box.union(other)
            cues.append(box)
    found = []
    for label in range(1, count):
        x, y, w, h, _ = stats[label]
        box = Box(x / width, y / height, (x + w) / width, (y + h) / height)
        bw, bh = box.right - box.left, box.bottom - box.top
        if not (0.035 <= bw <= 0.55 and 0.012 <= bh <= 0.16 and bw / max(bh, 1e-6) >= 0.9):
            continue
        patch = strokes[y:y + h, x:x + w]
        density = float((patch > 0).mean())
        if not 0.015 <= density <= 0.32:
            continue
        # Freihand: viele Richtungswechsel, also wenig ausgefüllte, aber lange Linien.
        contours, _ = cv2.findContours(patch, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        length = sum(cv2.arcLength(contour, False) for contour in contours)
        curvy = length / max(1.0, float(w + h))
        if curvy < 1.4:
            continue
        shape = min(1.0, 0.35 + 0.25 * min(curvy / 3, 1) + 0.4 * (1 - abs(density - 0.09) / 0.23))
        context = 0.0
        for cue in cues:
            near_below = 0 <= box.top - cue.bottom < 0.14 and box.left < cue.right + 0.35 and box.right > cue.left - 0.1
            beside = abs((box.top + box.bottom) / 2 - (cue.top + cue.bottom) / 2) < 0.04 and 0 <= box.left - cue.right < 0.4
            above_line = 0 <= cue.top - box.bottom < 0.06 and abs(box.left - cue.left) < 0.3
            if near_below or beside or above_line:
                context = 1.0
                break
        position = 0.15 if box.top > 0.4 else -0.2 if box.top < 0.12 else 0.0
        score = 0.5 * shape + 0.45 * context + position
        if score >= 0.62 or context and score >= 0.5:
            margin_x, margin_y = 0.006, 0.006
            found.append((Box(float(max(0, box.left - margin_x)), float(max(0, box.top - margin_y)),
                              float(min(1, box.right + margin_x)), float(min(1, box.bottom + margin_y))),
                          round(float(score), 2)))
    return found


def find_signatures(page, image):
    """Ergänzt erkannte Unterschriften als Bildbereiche der Seite."""
    try:
        found = signature_regions(image, page.words, page.text)
    except Exception:
        return
    page.regions = [Region(box, score=score) for box, score in found]
    if page.regions and "Unterschrift" not in page.note:
        note = "Unterschrift erkannt." if len(page.regions) == 1 else f"{len(page.regions)} Unterschriften erkannt."
        page.note = f"{page.note} {note}".strip()


def drawn_lines(pdf_page):
    """Seiten mit gezeichneten Linienzügen (etwa elektronische Unterschriften) brauchen eine Bildprüfung."""
    try:
        for item in pdf_page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_PATH,), max_depth=2):
            if pdfium_c.FPDFPath_CountSegments(item.raw) >= 24:
                return True
    except (pdfium.PdfiumError, TypeError):
        return False
    return False


def ocr_workers():
    return max(1, min(4, (os.cpu_count() or 2) // 2))


# A cancelled request returns promptly, but a native OCR call already in progress finishes.
# Limit that residual work together with OCR on the next request.
OCR_SLOTS = BoundedSemaphore(ocr_workers())


def read_pages(document, language, extra_ocr=False, start=0, workers=None, *, cancelled=None, shared_pool=None):
    """Yield ordered pages. Only detached images enter the OCR workers."""
    workers = workers or ocr_workers()
    pool = shared_pool or ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ocr")
    pending = deque()

    def stopped():
        return cancelled is not None and cancelled()

    def task(page, image, regions=None, ocr=True):
        while not stopped():
            if OCR_SLOTS.acquire(timeout=0.1):
                try:
                    if not stopped():
                        if ocr:
                            scan_picture(page, image, language, extra_ocr, regions)
                        find_signatures(page, image)
                finally:
                    OCR_SLOTS.release()
                break
        return page

    def ready(limit):
        while pending and not stopped():
            page, future = pending[0]
            if future is not None and not future.done():
                if len(pending) <= limit:
                    break
                if cancelled is not None:
                    while not future.done() and not stopped():
                        wait((future,), timeout=0.1)
                    if stopped():
                        break
            pending.popleft()
            yield future.result() if future is not None else page

    try:
        if document.path.suffix.lower() != ".pdf":
            with Image.open(document.path) as image:
                for index in range(start, getattr(image, "n_frames", 1)):
                    if stopped():
                        return
                    page = Page(index, "", [], language=language)
                    pending.append((page, pool.submit(task, page, image_frame(image, index, limit=5200))))
                    yield from ready(workers)
        else:
            with open_pdf(document.path) as pdf:
                with PDFIUM_LOCK:
                    pdf.init_forms()
                    count = len(pdf)
                for index in range(start, count):
                    if stopped():
                        return
                    with PDFIUM_LOCK, closing(pdf[index]) as pdf_page:
                        text, words = native_text(pdf_page)
                        page = Page(index, text, words, language=language)
                        needs_full_ocr = (
                            extra_ocr or not text.strip() or any(word.conf >= 0 for word in words)
                            or pdfium_c.FPDFPage_GetAnnotCount(pdf_page) > 0
                        )
                        regions = None if needs_full_ocr else raster_regions(pdf_page)
                        image = pdf_image(pdf_page, SCAN_DPI) if regions is None or regions else None
                    if image is not None:
                        pending.append((page, pool.submit(task, page, image, regions)))
                    else:
                        if any(word.box is None for word in words):
                            page.note = "Einzelne Wörter haben keine Position. Bild prüfen."
                        with PDFIUM_LOCK, closing(pdf[index]) as pdf_page:
                            sketch = pdf_image(pdf_page, 110) if drawn_lines(pdf_page) else None
                        if sketch is not None:
                            pending.append((page, pool.submit(task, page, sketch, None, False)))
                        else:
                            pending.append((page, None))
                    yield from ready(workers)
        yield from ready(0)
    finally:
        if shared_pool is None:
            pool.shutdown(wait=not stopped(), cancel_futures=True)
