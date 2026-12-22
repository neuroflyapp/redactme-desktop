"""Bereinigung von Word-Dateien unter Erhalt von Formatierung, Tabellen, Listen sowie Kopf- und Fusszeilen.

Die Fundstellen werden in der gerenderten Seitenansicht geprüft. Für die Word-Ausgabe werden sie auf den Text
der Originaldatei übertragen. Die Ausgabe enthält freigegebenen Text, Formatvorlagen und Layoutangaben.
Einfache, sichtbar zugeordnete Abbildungen können als neu kodierte Bilder übernommen werden.
Kommentare, versteckter Text und andere nicht sichtbare Dokumentinhalte werden entfernt.
Bei nicht eindeutig zugeordneten Fundstellen oder Abbildungen wird ``DocxFallback`` ausgelöst.
"""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import re
import unicodedata
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document as WordDocument
from docx.oxml.ns import qn
from docx.oxml.shape import CT_Inline
from lxml import etree
from PIL import Image

from .model import normalize


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_BASE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def w(tag):
    return f"{{{W}}}{tag}"


TEXT_PARTS = re.compile(r"word/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml")
COPY_PARTS = re.compile(r"word/(?:styles|stylesWithEffects|numbering|webSettings|fontTable|theme/theme\d*)\.xml")
KEEP_RELATIONS = {"styles", "stylesWithEffects", "numbering", "settings", "fontTable", "theme", "webSettings",
                  "header", "footer", "footnotes", "endnotes"}
REMOVE_WITH_CONTENT = {w(name) for name in (
    "del", "moveFrom", "moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd",
    "commentRangeStart", "commentRangeEnd", "commentReference", "rPrChange", "pPrChange", "sectPrChange",
    "tblPrChange", "trPrChange", "tcPrChange", "tblGridChange", "numberingChange", "altChunk", "subDoc",
    "permStart", "permEnd", "customXmlInsRangeStart", "customXmlInsRangeEnd", "customXmlDelRangeStart",
    "customXmlDelRangeEnd", "customXmlMoveFromRangeStart", "customXmlMoveFromRangeEnd",
    "customXmlMoveToRangeStart", "customXmlMoveToRangeEnd", "dataBinding", "control", "attachedTemplate",
    "docVars", "mailMerge", "rsids", "embedRegular", "embedBold", "embedItalic", "embedBoldItalic",
    "saveThroughXslt", "documentProtection", "writeProtection", "bookmarkStart", "bookmarkEnd",
    "fldData", "docPartObj",
)}
UNWRAP = {w(name) for name in ("ins", "moveTo", "hyperlink", "smartTag", "customXml")}
MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"
# Formeln stehen nicht in w:t und würden vom Kontrolllauf nicht erfasst; sie werden daher ebenfalls ersetzt.
ARTWORK = {w("drawing"), w("pict"), w("object"), f"{{{MC}}}AlternateContent"}
GRAPHICS = ARTWORK | {f"{{{MATH}}}oMathPara", f"{{{MATH}}}oMath"}
MEDIA_PART = re.compile(r"word/media/[^/]+\.(?:jpe?g|png)", re.IGNORECASE)
PLACEHOLDER = "[Abbildung entfernt]"
INVISIBLE = dict.fromkeys(map(ord, "­​‌‍⁠﻿"), None)


class DocxFallback(Exception):
    """Die Word-Datei wird stattdessen aus der geprüften Seitenansicht neu aufgebaut."""


class DocxArtworkFallback(DocxFallback):
    """Abbildungen bleiben als bereinigte, gerenderte Seite erhalten."""


def parse(data):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True,
                             remove_comments=True, remove_pis=True)
    root = etree.fromstring(data, parser=parser)
    if root.getroottree().docinfo.doctype:
        raise DocxFallback("Nicht unterstützte XML-Dokumenttypdefinition.")
    return root


# ---------------------------------------------------------------------------
# Bereinigung der XML-Struktur
# ---------------------------------------------------------------------------

def unwrap(element):
    parent = element.getparent()
    if parent is None:
        return
    index = parent.index(element)
    for child in list(element):
        parent.insert(index, child)
        index += 1
    remove_keep_tail(element)


def remove_keep_tail(element):
    parent = element.getparent()
    if parent is None:
        return
    if element.tail:
        previous = element.getprevious()
        if previous is not None:
            previous.tail = (previous.tail or "") + element.tail
        else:
            parent.text = (parent.text or "") + element.tail
    parent.remove(element)


def hidden_properties(properties):
    if properties is None:
        return False
    for tag in ("vanish", "specVanish"):
        flag = properties.find(w(tag))
        if flag is not None and flag.get(w("val"), "true").lower() not in ("0", "false", "off"):
            return True
    return False


# Erlaubte Feldcodes haben keine frei wählbaren Namen oder Texte. Andere Felder behalten ihr sichtbares Ergebnis.
SAFE_FIELD = re.compile(
    r'^\s*(?:(?:PAGE|NUMPAGES|SECTIONPAGES|SECTION|AUTONUM(?:LGL|OUT)?|LISTNUM)'
    r'(?:\s+\\\*\s+(?:MERGEFORMAT|ARABIC|ROMAN|ALPHABETIC))*'
    r'|TOC(?:\s+\\(?:[huz]|o\s+"[1-9]-[1-9]"))*)\s*$', re.IGNORECASE)


def clean_fields(root):
    """Entfernt Feldbefehle und behält das angezeigte Ergebnis. Unbedenkliche Felder bleiben aktiv."""
    stack, removals = [], []
    for run in list(root.iter(w("r"))):
        marker = run.find(w("fldChar"))
        if marker is not None:
            kind = marker.get(w("fldCharType"))
            if kind == "begin":
                nested = bool(stack) and stack[-1]["state"] == "code"
                stack.append({"code": [run], "result": [], "instr": "", "state": "code", "nested": nested})
            elif kind == "separate" and stack:
                stack[-1]["state"] = "result"
                stack[-1]["code"].append(run)
            elif kind == "end" and stack:
                field = stack.pop()
                field["code"].append(run)
                if field["nested"] and stack:
                    # Ein Feld im Befehl eines anderen Feldes gehört vollständig zu dessen Befehl.
                    stack[-1]["code"].extend(field["code"] + field["result"])
                    stack[-1]["instr"] += " " + field["instr"]
                elif not SAFE_FIELD.match(field["instr"]):
                    removals.extend(field["code"])
            else:
                removals.append(run)
            continue
        if stack:
            field = stack[-1]
            if field["state"] == "code":
                field["instr"] += "".join(node.text or "" for node in run.iter(w("instrText")))
                field["code"].append(run)
            else:
                field["result"].append(run)
        elif run.find(w("instrText")) is not None:
            removals.append(run)
    for field in stack:
        removals.extend(field["code"])
    for run in removals:
        if run.getparent() is not None:
            remove_keep_tail(run)
    for simple in list(root.iter(w("fldSimple"))):
        if SAFE_FIELD.match(simple.get(w("instr"), "")):
            continue
        unwrap(simple)
    for element in list(root.iter(w("delInstrText"))):
        remove_keep_tail(element)


def sanitize(root, kept_relations, picture_keeper=None):
    for element in list(root.iter(*REMOVE_WITH_CONTENT)):
        if element.getparent() is not None:
            remove_keep_tail(element)
    clean_fields(root)
    for run in list(root.iter(w("r"))):
        if run.getparent() is not None and hidden_properties(run.find(w("rPr"))):
            remove_keep_tail(run)
    for element in list(root.iter(*GRAPHICS)):
        parent = element.getparent()
        if parent is None:
            continue
        if picture_keeper is not None and element.tag in ARTWORK:
            if element.tag != w("drawing") or parent.tag != w("r"):
                raise DocxArtworkFallback("Abbildungen müssen über die gerenderte Ansicht bereinigt werden.")
            picture_keeper(element)
            continue
        if parent.tag == w("r"):
            placeholder = etree.Element(w("t"))
            placeholder.text = PLACEHOLDER
            parent.replace(element, placeholder)
        else:
            remove_keep_tail(element)
    for element in list(root.iter(*UNWRAP)):
        if element.getparent() is not None:
            unwrap(element)
    for properties in root.iter(w("sdtPr")):
        for tag in ("alias", "tag"):
            for item in properties.findall(w(tag)):
                item.set(w("val"), "")
        for item in properties.findall(w("placeholder")):
            properties.remove(item)
    dangling = []
    for element in root.iter():
        for name in list(element.attrib):
            local = etree.QName(name).localname
            if local.startswith("rsid") or name in (f"{{{W14}}}paraId", f"{{{W14}}}textId"):
                del element.attrib[name]
            elif name.startswith(f"{{{R}}}") and element.attrib[name] not in kept_relations:
                dangling.append(element)
                break
    for element in dangling:
        if element.getparent() is not None:
            remove_keep_tail(element)
    for element in list(root.iter(w("numPicBullet"), w("lvlPicBulletId"), f"{{{A}}}extLst")):
        if element.getparent() is not None:
            remove_keep_tail(element)
    for docpr in root.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"):
        for name in ("descr", "title", "name"):
            docpr.attrib.pop(name, None)


STYLE_REFERENCE_TAGS = tuple(w(name) for name in (
    "pStyle", "rStyle", "tblStyle", "basedOn", "next", "link", "styleLink", "numStyleLink",
))


@lru_cache(maxsize=1)
def builtin_styles():
    root = WordDocument().styles.element
    styles = {style.get(w("styleId")): style.find(w("name")).get(w("val"))
              for style in root.iter(w("style")) if style.find(w("name")) is not None}
    latent = frozenset(element.get(w("name")) for element in root.iter(w("lsdException")))
    return styles, latent


def neutralize_style_names(roots):
    builtins, latent = builtin_styles()
    ids = {}
    for root in roots:
        for style in root.iter(w("style")):
            identifier = style.get(w("styleId"))
            if not identifier:
                continue
            if identifier in builtins:
                new_id, label = identifier, builtins[identifier]
            else:
                new_id, label = ids.setdefault(
                    identifier, (f"RedactMeStyle{len(ids) + 1}", f"Formatvorlage {len(ids) + 1}")
                )
            style.set(w("styleId"), new_id)
            name = style.find(w("name"))
            if name is None:
                name = etree.Element(w("name"))
                style.insert(0, name)
            name.clear()
            name.set(w("val"), label)
        for item in list(root.iter(w("aliases"), w("lsdException"))):
            if item.tag == w("aliases") or item.get(w("name")) not in latent:
                remove_keep_tail(item)
        for element in root.iter(*(f"{{{A}}}{name}" for name in ("theme", "clrScheme", "fontScheme", "fmtScheme"))):
            element.set("name", "RedactMe")
    for root in roots:
        for element in root.iter(*STYLE_REFERENCE_TAGS):
            identifier = element.get(w("val"))
            if not identifier or identifier in builtins:
                continue
            new_id, _ = ids.setdefault(
                identifier, (f"RedactMeStyle{len(ids) + 1}", f"Formatvorlage {len(ids) + 1}")
            )
            element.set(w("val"), new_id)


# ---------------------------------------------------------------------------
# Absätze und Textpositionen
# ---------------------------------------------------------------------------

@dataclass
class Fragment:
    start: int
    end: int
    node: object


@dataclass
class Para:
    text: str
    fragments: list


def paragraphs(root):
    for paragraph in root.iter(w("p")):
        fragments, pieces, offset = [], [], 0
        for node in paragraph.iter(w("t"), w("tab"), w("br"), w("cr"), w("noBreakHyphen"), w("softHyphen"), w("sym")):
            owner = next(node.iterancestors(w("p")), None)
            if owner is not paragraph:
                continue
            if node.tag == w("t"):
                value = node.text or ""
                if value:
                    fragments.append(Fragment(offset, offset + len(value), node))
            elif node.tag == w("noBreakHyphen"):
                value = "-"
            elif node.tag in (w("softHyphen"), w("sym")):
                value = ""
            elif node.tag == w("tab"):
                value = "\t"
            else:
                value = "\n"
            pieces.append(value)
            offset += len(value)
        yield Para("".join(pieces), fragments)


def replace_in_paragraph(paragraph, start, end, replacement):
    """Ersetzt einen Bereich über Formatgrenzen hinweg; der Ersatz übernimmt die Formatierung am Anfang."""
    written = False
    for fragment in paragraph.fragments:
        if fragment.end <= start or fragment.start >= end:
            continue
        value = fragment.node.text or ""
        left = max(start - fragment.start, 0)
        right = min(end - fragment.start, len(value))
        insert = replacement if not written else ""
        fragment.node.text = value[:left] + insert + value[right:]
        written = True
        if fragment.node.text != fragment.node.text.strip():
            fragment.node.set(XML_SPACE, "preserve")
    return written


def compact(text):
    """Text ohne Leerraum; jedes Zeichen behält seine Ursprungsposition."""
    chars, origin = [], []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        for part in unicodedata.normalize("NFKC", char.translate(INVISIBLE)):
            if not part.isspace():
                chars.append(part.casefold() if len(part.casefold()) == 1 else part)
                origin.append(index)
    return "".join(chars), origin


def align(source, target, window=6000, gram=8):
    """Ordnet Zeichen zweier nahezu gleicher Texte einander zu (linear, mit Wiederaufsetzen)."""
    mapping = [-1] * len(source)
    i = j = 0
    while i < len(source) and j < len(target):
        if source[i] == target[j]:
            mapping[i] = j
            i += 1
            j += 1
            continue
        found = None
        for size in (gram, gram + 6, gram + 14):
            probe_target = target[j:j + size]
            probe_source = source[i:i + size]
            skip_source = source.find(probe_target, i, i + window) if len(probe_target) == size else -1
            skip_target = target.find(probe_source, j, j + window // 3) if len(probe_source) == size else -1
            options = []
            if skip_source >= 0:
                options.append((skip_source - i, "source", skip_source))
            if skip_target >= 0:
                options.append((skip_target - j, "target", skip_target))
            if options:
                found = min(options)
                break
        if found is None:
            i += 1
            j += 1
            continue
        if found[1] == "source":
            i = found[2]
        else:
            j = found[2]
    return mapping


# ---------------------------------------------------------------------------
# Ausgabe
# ---------------------------------------------------------------------------

@dataclass
class Replacement:
    page: int
    start: int
    end: int
    text: str
    value: str
    sweep: bool = False


def value_pattern(value):
    words = [re.escape(part) for part in value.split()]
    if not words:
        return None
    return re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", re.IGNORECASE)


COMBINING_RUN = re.compile(r"[^\u0300-\u036f][\u0300-\u036f]*|[\u0300-\u036f]+")
NORMALIZE_IGNORABLES = dict.fromkeys(map(ord, "\u00ad\u200b\ufeff"), None)


def indexed_text(text):
    """Faltet Unicode wie die Trefferzuordnung und erhält die Originalpositionen im Word-Absatz."""
    if text.isascii():
        return text, None
    folded, starts, ends = [], [], []
    for match in COMBINING_RUN.finditer(text):
        value = unicodedata.normalize("NFKC", match[0].translate(NORMALIZE_IGNORABLES)).casefold()
        folded.append(value)
        starts.extend([match.start()] * len(value))
        ends.extend([match.end()] * len(value))
    return "".join(folded), (starts, ends)


def matching_offsets(pattern, indexed):
    text, offsets = indexed
    for match in pattern.finditer(text):
        start, end = match.span()
        if offsets is None:
            yield start, end
        else:
            starts, ends = offsets
            yield starts[start], ends[end - 1]


def sweep_value(item):
    return normalize(item.value) if item.sweep and len(re.sub(r"\W", "", item.value)) >= 3 else ""


class InlinePictures:
    def __init__(self, archive, relations, kept_relations, picture_limit):
        self.archive = archive
        self.kept_relations = kept_relations
        self.source_relations = {
            relation.get("Id"): relation for relation in relations if relation.get("Type") == REL_BASE + "image"
        } if relations is not None else {}
        self.assets = {}
        self.links = {}
        self.count = 0
        self.picture_limit = picture_limit

    def __call__(self, drawing):
        self.count += 1
        if self.picture_limit is not None and self.count > self.picture_limit:
            raise DocxArtworkFallback("Nicht alle Bilder konnten in der Seitenansicht bestätigt werden.")
        inline = drawing.find(qn("wp:inline"))
        if len(drawing) != 1 or inline is None or drawing.getparent().tag != w("r"):
            raise DocxArtworkFallback("Schwebende oder zusammengesetzte Abbildungen wurden gerendert.")
        extent = inline.find(qn("wp:extent"))
        picture = inline.find("/".join(map(qn, ("a:graphic", "a:graphicData", "pic:pic"))))
        if extent is None or picture is None:
            raise DocxArtworkFallback("Eine Abbildung hat keine eindeutig erhaltene Grösse.")
        fill = picture.find(qn("pic:blipFill"))
        blip = fill.find(qn("a:blip")) if fill is not None else None
        crop = fill.find(qn("a:srcRect")) if fill is not None else None
        transform = picture.find(qn("pic:spPr") + "/" + qn("a:xfrm"))
        shift = transform.find(qn("a:off")) if transform is not None else None
        drawing_size = transform.find(qn("a:ext")) if transform is not None else None
        fill_rect = fill.find(qn("a:stretch") + "/" + qn("a:fillRect")) if fill is not None else None
        if (blip is None or len(blip) or blip.get(qn("r:link")) is not None or
                fill_rect is None or any(value != "0" for value in fill_rect.attrib.values()) or
                crop is not None and any(value != "0" for value in crop.attrib.values()) or
                transform is not None and any(value not in ("0", "false") for value in transform.attrib.values()) or
                shift is not None and any(value != "0" for value in shift.attrib.values()) or
                drawing_size is not None and any(drawing_size.get(axis) != extent.get(axis) for axis in ("cx", "cy"))):
            raise DocxArtworkFallback("Beschnittene oder bearbeitete Abbildungen wurden gerendert.")
        original_id = blip.get(qn("r:embed"))
        relation = self.source_relations.get(original_id)
        if relation is None or relation.get("TargetMode", "").casefold() == "external":
            raise DocxArtworkFallback("Eine Abbildung kann keiner lokalen Bilddatei zugeordnet werden.")
        target = relation.get("Target", "")
        part = target.lstrip("/") if target.startswith("/") else "word/" + target
        if not MEDIA_PART.fullmatch(part) or part not in self.archive.namelist():
            raise DocxArtworkFallback("Eine Abbildung benötigt die gerenderte Darstellung.")
        if original_id not in self.links:
            number = len(self.links) + 1
            new_id = f"rIdRedactMeBild{number}"
            while new_id in self.kept_relations:
                new_id += "_"
            new_target = f"media/redactme-bild-{number}.png"
            self.assets["word/" + new_target] = clean_picture(self.archive, part)
            self.kept_relations[new_id] = (REL_BASE + "image", new_target)
            self.links[original_id] = new_id
        try:
            replacement = CT_Inline.new_pic_inline(2000 + self.count, self.links[original_id], "Abbildung",
                                                   int(extent.get("cx", "")), int(extent.get("cy", "")))
        except (TypeError, ValueError) as error:
            raise DocxArtworkFallback("Eine Abbildung hat keine eindeutig erhaltene Grösse.") from error
        drawing.clear()
        drawing.append(replacement)


def clean_picture(archive, part):
    if archive.getinfo(part).file_size > 80_000_000:
        raise DocxArtworkFallback("Eine grosse Abbildung wurde aus der Seitenansicht übernommen.")
    try:
        with Image.open(BytesIO(archive.read(part))) as original:
            if (original.format not in ("PNG", "JPEG") or getattr(original, "n_frames", 1) != 1
                    or original.getexif().get(274, 1) != 1):
                raise DocxArtworkFallback("Eine Abbildung benötigt die gerenderte Darstellung.")
            pixels = original.convert("RGBA")
            clean = Image.new("RGB", pixels.size, "white")
            clean.paste(pixels, mask=pixels.getchannel("A"))
        output = BytesIO()
        clean.save(output, format="PNG")
        return output.getvalue()
    except (OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise DocxArtworkFallback("Eine Abbildung konnte nur gerendert übernommen werden.") from error


def redact_docx(source, destination, pages, replacements, kept_counts, title, *, keep_images=False,
                picture_limit=None):
    """Schreibt eine bereinigte Kopie von ``source``.

    ``pages`` sind die analysierten Seitentexte der gerenderten Fassung, ``replacements`` die geplanten Ersetzungen
    mit Seitenindex und Position. ``kept_counts`` gibt je normalisiertem Wert an, wie oft er bewusst unverändert
    bleibt. Rückgabe: Anzahl der Ersetzungen.
    """
    try:
        archive = ZipFile(source)
    except Exception as error:
        raise DocxFallback("Word-Datei lässt sich nicht als DOCX lesen.") from error
    with archive:
        names = set(archive.namelist())
        if "word/document.xml" not in names:
            raise DocxFallback("Word-Hauptdokument fehlt.")
        relations = parse(archive.read("word/_rels/document.xml.rels")) if "word/_rels/document.xml.rels" in names else None
        kept_relations, kept_targets = {}, {}
        if relations is not None:
            for relation in relations:
                kind = relation.get("Type", "").rsplit("/", 1)[-1]
                target = relation.get("Target", "")
                part = "word/" + target.lstrip("/").removeprefix("word/") if not target.startswith("/") else target.lstrip("/")
                if (kind in KEEP_RELATIONS and relation.get("TargetMode", "") != "External"
                        and (TEXT_PARTS.fullmatch(part) or COPY_PARTS.fullmatch(part) or part == "word/settings.xml")
                        and part in names):
                    kept_relations[relation.get("Id")] = (relation.get("Type"), target)
                    kept_targets[part] = relation.get("Type")
        parts = {}
        pictures = InlinePictures(archive, relations, kept_relations, picture_limit) if keep_images else None
        for name in ["word/document.xml", *sorted(name for name in kept_targets if TEXT_PARTS.fullmatch(name))]:
            if name in parts:
                continue
            root = parse(archive.read(name))
            if keep_images and name != "word/document.xml" and any(root.iter(*ARTWORK)):
                raise DocxArtworkFallback("Abbildungen in Kopf- oder Fusszeilen wurden gerendert.")
            relation_ids = kept_relations.keys() if name == "word/document.xml" else set()
            sanitize(root, relation_ids, pictures if name == "word/document.xml" else None)
            parts[name] = root
        copies = {}
        for name in kept_targets:
            if COPY_PARTS.fullmatch(name):
                root = parse(archive.read(name))
                if any(hidden_properties(properties) for properties in root.iter(w("rPr"))):
                    raise DocxFallback("Die Originalformatvorlagen können verborgenen Text enthalten.")
                sanitize(root, set())
                copies[name] = root
            elif name == "word/settings.xml":
                root = parse(archive.read(name))
                sanitize(root, set())
                for element in list(root):
                    if etree.QName(element).localname in ("docId",):
                        root.remove(element)
                copies[name] = root
        neutralize_style_names([*parts.values(), *copies.values()])
        content_types = parse(archive.read("[Content_Types].xml"))

    count = apply(parts, pages, replacements, kept_counts)
    assets = {}
    if pictures:
        referenced_images = {element.get(qn("r:embed")) for element in parts["word/document.xml"].iter(qn("a:blip"))}
        for identifier in pictures.links.values():
            if identifier in referenced_images:
                package_path = "word/" + kept_relations[identifier][1]
                assets[package_path] = pictures.assets[package_path]
    write_package(destination, parts, copies, kept_relations, content_types, title, assets)
    return count


def apply(parts, pages, replacements, kept_counts):
    if not replacements:
        return 0
    body = list(paragraphs(parts["word/document.xml"]))
    starts, offset = [], 0
    for paragraph in body:
        starts.append(offset)
        offset += len(paragraph.text) + 1
    target, target_origin = compact("\n".join(paragraph.text for paragraph in body))
    page_offsets, offset = [], 0
    for text in pages:
        page_offsets.append(offset)
        offset += len(text) + 1
    source, source_origin = compact("\n".join(pages))
    mapping = align(source, target)
    source_index = {}
    for position, origin in enumerate(source_origin):
        source_index.setdefault(origin, position)

    def paragraph_of(position):
        return max(0, bisect_right(starts, position) - 1)

    edits = defaultdict(list)
    unmapped = []
    for item in replacements:
        absolute = page_offsets[item.page]
        positions = [source_index[index] for index in range(absolute + item.start, absolute + item.end)
                     if index in source_index]
        if not positions:
            unmapped.append(item)
            continue
        mapped = [mapping[position] for position in positions]
        if (min(mapped) < 0 or mapped != sorted(mapped)
                or mapped[-1] - mapped[0] > len(positions) * 1.3 + 3):
            unmapped.append(item)
            continue
        first, last = target_origin[mapped[0]], target_origin[mapped[-1]] + 1
        first_paragraph, last_paragraph = paragraph_of(first), paragraph_of(last - 1)
        for number in range(first_paragraph, last_paragraph + 1):
            paragraph_start = starts[number]
            local_start = max(first, paragraph_start) - paragraph_start
            local_end = min(last, paragraph_start + len(body[number].text)) - paragraph_start
            if local_end > local_start:
                edits[number].append((local_start, local_end, item.text if number == first_paragraph else ""))
    unresolved_values = {sweep_value(item) for item in unmapped}
    if "" in unresolved_values:
        raise DocxFallback("Eine markierte Stelle liess sich im Word-Text nicht eindeutig zuordnen.")
    count = 0
    for number, changes in edits.items():
        merged = []
        for start, end, text in sorted(changes):
            if merged and start < merged[-1][1]:
                previous = merged.pop()
                merged.append((previous[0], max(previous[1], end), previous[2] or text))
            else:
                merged.append((start, end, text))
        for start, end, text in reversed(merged):
            if replace_in_paragraph(body[number], start, end, text):
                count += 1

    # Werte aus Kopf- und Fusszeilen, Fussnoten und nicht zuordenbaren Stellen werden überall ersetzt, sofern
    # sie nicht bewusst belassen wurden. Im Zweifel wird ersetzt.
    sweep = defaultdict(Counter)
    for item in replacements:
        value = sweep_value(item)
        if value:
            sweep[value][item.text] += 1
    if not sweep:
        return count
    patterns = {value: value_pattern(value) for value in sweep}
    totals = Counter()
    for root in parts.values():
        for paragraph in paragraphs(root):
            indexed = indexed_text(paragraph.text)
            for value, pattern in patterns.items():
                if pattern is not None:
                    totals[value] += sum(1 for _ in matching_offsets(pattern, indexed))
    if any(totals[value] <= kept_counts.get(value, 0) for value in unresolved_values):
        raise DocxFallback("Eine markierte Stelle liess sich in den Word-Bestandteilen nicht bestätigen.")
    for value in sorted(sweep, key=len, reverse=True):
        pattern = patterns[value]
        if pattern is None or totals[value] <= kept_counts.get(value, 0):
            continue
        replacement = sweep[value].most_common(1)[0][0]
        for root in parts.values():
            for paragraph in paragraphs(root):
                for start, end in reversed(list(matching_offsets(pattern, indexed_text(paragraph.text)))):
                    if replace_in_paragraph(paragraph, start, end, replacement):
                        count += 1
    checked = Counter()
    for root in parts.values():
        for paragraph in paragraphs(root):
            indexed = indexed_text(paragraph.text)
            for value, pattern in patterns.items():
                if pattern is not None:
                    checked[value] += sum(1 for _ in matching_offsets(pattern, indexed))
                    if checked[value] > kept_counts.get(value, 0):
                        raise DocxFallback("Ein geschwärzter Wert wäre in der Word-Ausgabe sichtbar geblieben.")
    return count


def write_package(destination, parts, copies, kept_relations, content_types, title, assets):
    included = set(parts) | set(copies) | set(assets)
    rels = etree.Element(f"{{{PKG_REL}}}Relationships", nsmap={None: PKG_REL})
    for identifier, (kind, target) in kept_relations.items():
        part = "word/" + target.lstrip("/").removeprefix("word/") if not target.startswith("/") else target.lstrip("/")
        if part in included:
            etree.SubElement(rels, f"{{{PKG_REL}}}Relationship", Id=identifier, Type=kind, Target=target)
    root_rels = etree.Element(f"{{{PKG_REL}}}Relationships", nsmap={None: PKG_REL})
    etree.SubElement(root_rels, f"{{{PKG_REL}}}Relationship", Id="rId1", Type=REL_BASE + "officeDocument",
                     Target="word/document.xml")
    etree.SubElement(root_rels, f"{{{PKG_REL}}}Relationship", Id="rId2",
                     Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties",
                     Target="docProps/core.xml")
    etree.SubElement(root_rels, f"{{{PKG_REL}}}Relationship", Id="rId3", Type=REL_BASE + "extended-properties",
                     Target="docProps/app.xml")
    types = etree.Element(f"{{{CT}}}Types", nsmap={None: CT})
    for default in content_types.findall(f"{{{CT}}}Default"):
        if default.get("Extension", "").lower() in ("rels", "xml"):
            etree.SubElement(types, f"{{{CT}}}Default", Extension=default.get("Extension"),
                             ContentType=default.get("ContentType"))
    if not types.findall(f"{{{CT}}}Default"):
        etree.SubElement(types, f"{{{CT}}}Default", Extension="rels",
                         ContentType="application/vnd.openxmlformats-package.relationships+xml")
        etree.SubElement(types, f"{{{CT}}}Default", Extension="xml", ContentType="application/xml")
    if assets:
        etree.SubElement(types, f"{{{CT}}}Default", Extension="png", ContentType="image/png")
    for override in content_types.findall(f"{{{CT}}}Override"):
        part = override.get("PartName", "").lstrip("/")
        if part in included:
            etree.SubElement(types, f"{{{CT}}}Override", PartName="/" + part, ContentType=override.get("ContentType"))
    etree.SubElement(types, f"{{{CT}}}Override", PartName="/docProps/core.xml",
                     ContentType="application/vnd.openxmlformats-package.core-properties+xml")
    etree.SubElement(types, f"{{{CT}}}Override", PartName="/docProps/app.xml",
                     ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml")
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>' + title + '</dc:title></cp:coreProperties>'
    )
    app = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        '<Application>RedactMe</Application></Properties>'
    )
    with ZipFile(destination, "w", ZIP_DEFLATED) as output:
        output.writestr("[Content_Types].xml", etree.tostring(types, encoding="UTF-8", xml_declaration=True, standalone=True))
        output.writestr("_rels/.rels", etree.tostring(root_rels, encoding="UTF-8", xml_declaration=True, standalone=True))
        output.writestr("docProps/core.xml", core)
        output.writestr("docProps/app.xml", app)
        output.writestr("word/_rels/document.xml.rels",
                        etree.tostring(rels, encoding="UTF-8", xml_declaration=True, standalone=True))
        for name, root in parts.items():
            output.writestr(name, etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True))
        for name, root in copies.items():
            output.writestr(name, etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True))
        for name, data in assets.items():
            output.writestr(name, data)
