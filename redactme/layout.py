"""Seitenaufbau für Text- und Word-Ausgaben.

Aus Wortpositionen entstehen Zeilen, Spaltenabstände und Absätze. Der Text einer Zeile wird immer aus der
geplanten Bereinigung erzeugt, damit Layout und Schwärzung zusammenpassen.
"""
from dataclasses import dataclass, field
from statistics import median
import re

from .model import Box


@dataclass
class Segment:
    start: int
    end: int
    left: float
    right: float


@dataclass
class Line:
    start: int
    end: int
    box: Box | None
    segments: list[Segment] = field(default_factory=list)
    size: float = 0.0
    bold: bool = False
    italic: bool = False
    serif: bool = False
    # Linker Rand des Textes nach einem Aufzählungszeichen («1.», «a)», «•»): Ziel eines hängenden Einzugs.
    hang: float | None = None

    @property
    def tabular(self):
        return len(self.segments) > 1


@dataclass
class Paragraph:
    lines: list[Line]
    left: float
    first_left: float
    right: float
    space_before: float = 0.0
    align: str = "left"
    size: float = 0.0
    heading: bool = False

    @property
    def tabular(self):
        return any(line.tabular for line in self.lines)


@dataclass
class PageLayout:
    lines: list[Line]
    paragraphs: list[Paragraph]
    width: float
    height: float
    body_left: float
    body_right: float
    top: float
    char_width: float
    body_size: float


CLOSING = frozenset(",.;:!?)]»")


def label_at_end(text, span_start, span_end):
    """Läuft eine Ersetzung über einen Zeilenumbruch und folgt direkt ein Satzzeichen, gehört sie auf die Folgezeile.

    Sonst begänne die Folgezeile mit dem Satzzeichen («PERSON_003» / «, Seestrasse …»).
    """
    following = text[span_end:span_end + 1]
    return following in CLOSING and "\n" in text[span_start:span_end]


def placements(text, spans, start, end):
    """Ersetzungen im Bereich: (Position im Bereich, Ende, Ersatz oder None, wenn er auf eine andere Zeile gehört)."""
    for span_start, span_end, replacement in spans:
        if span_end <= start or span_start >= end:
            continue
        late = bool(replacement) and label_at_end(text, span_start, span_end)
        if late:
            # Nur der Bereich mit dem Ende der Ersetzung erhält sie.
            yield max(span_start, start), span_end, replacement if span_end <= end else None
        else:
            yield span_start, span_end, replacement if span_start >= start else None


def render(text, spans, start=0, end=None):
    """Gibt den bereinigten Text eines Bereichs zurück. ``spans`` sind sortierte (Start, Ende, Ersatz)."""
    end = len(text) if end is None else end
    parts = []
    cursor = start
    for span_start, span_end, replacement in placements(text, spans, start, end):
        if span_start >= cursor:
            parts.append(text[cursor:span_start])
            if replacement is not None:
                parts.append(replacement)
        cursor = max(cursor, min(span_end, end))
    parts.append(text[cursor:end])
    return "".join(parts)


def pieces(text, spans, start, end):
    """Wie ``render``, liefert aber (Teiltext, Ursprungsposition), damit Formatierungen zugeordnet werden können."""
    cursor = start
    for span_start, span_end, replacement in placements(text, spans, start, end):
        if span_start >= cursor:
            if span_start > cursor:
                yield text[cursor:span_start], cursor
            if replacement:
                yield replacement, span_start
        cursor = max(cursor, min(span_end, end))
    if cursor < end:
        yield text[cursor:end], cursor


def line_ranges(text):
    position = 0
    for raw in text.split("\n"):
        start, end = position, position + len(raw)
        position = end + 1
        while end > start and text[end - 1] in "\r":
            end -= 1
        yield start, end


def analyse(page, size=(595.0, 842.0), styles=None):
    """Erstellt Zeilen und Absätze für eine Seite. ``styles`` ordnet Wortindizes (Grösse, fett, kursiv, Serifen) zu."""
    width, height = size
    words = page.words
    ordered = sorted(range(len(words)), key=lambda index: words[index].start)
    widths = [
        (word.box.right - word.box.left) / max(1, word.end - word.start)
        for word in words if word.box and word.end > word.start and word.box.right > word.box.left
    ]
    char_width = median(widths) if widths else 0.012
    lines = []
    cursor = 0
    for start, end in line_ranges(page.text):
        members = []
        while cursor < len(ordered) and words[ordered[cursor]].start < end:
            if words[ordered[cursor]].start >= start:
                members.append(ordered[cursor])
            cursor += 1
        placed = [index for index in members if words[index].box]
        box = None
        for index in placed:
            box = words[index].box if box is None else box.union(words[index].box)
        line = Line(start, end, box)
        segments = []
        columns = [segment.left for segment in lines[-1].segments[1:]] if lines and lines[-1].segments else []
        placed.sort(key=lambda index: words[index].start)
        if len(placed) > 1 and LEAD.fullmatch(page.text[words[placed[0]].start:words[placed[0]].end]):
            line.hang = words[placed[1]].box.left
        for index in placed:
            word = words[index]
            gap = word.box.left - segments[-1].right if segments else 0
            aligned = gap > 0.8 * char_width and any(abs(word.box.left - column) < 1.2 * char_width
                                                     for column in columns)
            if segments and (gap > max(2.0 * char_width, 0.012) or aligned):
                segments[-1].end = word.start
                segments.append(Segment(word.start, word.end, word.box.left, word.box.right))
            elif segments:
                segments[-1].right = max(segments[-1].right, word.box.right)
                segments[-1].end = word.end
            else:
                segments.append(Segment(start, word.end, word.box.left, word.box.right))
        if line.hang is not None and len(segments) == 2 and segments[1].start == words[placed[1]].start:
            # Aufzählungszeichen mit Tabulator ergibt keine Tabellenspalte, sondern einen hängenden Einzug.
            segments = [Segment(segments[0].start, segments[1].end, segments[0].left, segments[1].right)]
        if segments:
            segments[-1].end = end
            line.segments = segments if len(segments) > 1 else []
        if styles:
            known = [styles[index] for index in placed if styles.get(index)]
            if known:
                line.size = median(style[0] for style in known)
                line.bold = sum(style[1] for style in known) > len(known) / 2
                line.italic = sum(style[2] for style in known) > len(known) / 2
                line.serif = sum(style[3] for style in known) > len(known) / 2
        if not line.size and box:
            line.size = (box.bottom - box.top) * height / (0.95 if any(
                getattr(words[index], "conf", -1) >= 0 for index in placed) else 1.18)
        lines.append(line)
    placed_lines = [line for line in lines if line.box]
    lefts = sorted(line.box.left for line in placed_lines)
    rights = sorted(line.box.right for line in placed_lines)
    body_left = lefts[len(lefts) // 10] if lefts else 0.1
    body_right = rights[int(len(rights) * 0.9)] if rights else 0.9
    top = min((line.box.top for line in placed_lines), default=0.08)
    sizes = [line.size for line in placed_lines if line.size]
    body_size = median(sizes) if sizes else 11.0
    layout = PageLayout(lines, [], width, height, body_left, body_right, top, char_width, body_size)
    layout.paragraphs = paragraphs(layout, page.text)
    return layout


BULLET = re.compile(r"^\s*(?:[•·▪◦‣–—*-]|\(?\d{1,3}[.)]|\(?[a-zA-Z][.)]|[IVXivx]{1,4}\.|§)\s")
LEAD = re.compile(r"(?:[•·▪◦‣–—*-]|\(?\d{1,3}[.)]|\(?[a-zA-Z][.)]|[IVXivx]{1,4}\.)")


def paragraphs(layout, text):
    result = []
    pitch_values = []
    previous = None
    for line in layout.lines:
        if line.box and previous and previous.box and 0 < line.box.top - previous.box.top < 0.08:
            pitch_values.append(line.box.top - previous.box.top)
        if line.box:
            previous = line
    pitch = median(pitch_values) if pitch_values else 0.02
    tolerance = max(1.6 * layout.char_width, 0.012)
    current = None
    blank = False
    last = None
    for line in layout.lines:
        content = text[line.start:line.end]
        if not content.strip():
            blank = True
            continue
        box = line.box or (last.box if last else Box(layout.body_left, layout.top, layout.body_right, layout.top))
        gap = box.top - last.box.top if last and last.box and line.box else pitch
        # Folgezeile eines nummerierten Absatzes, die am Text nach der Nummer beginnt (hängender Einzug).
        hanging = (current is not None and len(current.lines) == 1 and current.lines[0].hang is not None
                   and abs(box.left - current.lines[0].hang) <= tolerance)
        starts = (
            current is None or blank or line.tabular or current.tabular
            or gap > pitch * 1.45 or gap < -0.01
            or BULLET.match(content)
            or abs(line.size - current.size) > max(1.2, current.size * 0.18)
            or line.bold != current.lines[-1].bold
            or last.box and last.box.right < layout.body_right - max(6 * layout.char_width, 0.08)
            or (len(current.lines) > 1 and abs(box.left - current.left) > tolerance)
            or (len(current.lines) == 1 and box.left - current.first_left > tolerance and not hanging)
        )
        if starts:
            space = 0.0
            if current is not None and last and last.box and line.box:
                space = max(0.0, (box.top - last.box.bottom) - (pitch - (last.box.bottom - last.box.top)))
            current = Paragraph([line], box.left, box.left, box.right, space_before=space, size=line.size)
            result.append(current)
        else:
            if len(current.lines) == 1:
                current.left = box.left
            else:
                current.left = min(current.left, box.left)
            current.right = max(current.right, box.right)
            current.lines.append(line)
        blank = False
        last = line
    for paragraph in result:
        sizes = [line.size for line in paragraph.lines if line.size]
        paragraph.size = median(sizes) if sizes else layout.body_size
        paragraph.heading = (paragraph.size > layout.body_size * 1.22 and len(paragraph.lines) <= 3
                             or all(line.bold for line in paragraph.lines) and len(paragraph.lines) <= 2)
        centre = (paragraph.left + paragraph.right) / 2
        body_centre = (layout.body_left + layout.body_right) / 2
        if paragraph.tabular:
            paragraph.align = "left"
        elif (abs(centre - body_centre) < 0.03 and paragraph.left > layout.body_left + 0.06
              and paragraph.right < layout.body_right - 0.04):
            paragraph.align = "center"
        elif (paragraph.left > layout.body_left + 0.25 and abs(paragraph.right - layout.body_right) < 0.02):
            paragraph.align = "right"
        elif len(paragraph.lines) >= 3 and all(
                line.box and line.box.right > layout.body_right - 0.02 for line in paragraph.lines[:-1]):
            paragraph.align = "justify"
    return result


def join_lines(texts):
    """Verbindet Zeilen eines Absatzes und hebt Silbentrennungen am Zeilenende auf."""
    result = ""
    for text in texts:
        text = text.strip()
        if not text:
            continue
        if not result:
            result = text
        elif re.search(r"[a-zäöüß]-$", result) and re.match(r"[a-zäöüß]", text):
            result = result[:-1] + text
        elif result.endswith(("­", "‐")):
            result = result[:-1] + text
        elif text[0] in CLOSING:
            # Etwa nach einer entfernten Angabe am Zeilenende: kein Leerzeichen vor dem Satzzeichen.
            result += text
        else:
            result += " " + text
    return result


def text_page(layout, text, spans):
    """Text mit erhaltenen Zeilen, Einrückungen, Spalten und Leerzeilen zwischen Absätzen."""
    output = []
    columns = []
    unit = max(layout.char_width, 0.004)
    for number, paragraph in enumerate(layout.paragraphs):
        previous = layout.paragraphs[number - 1] if number else None
        if previous and not (previous.tabular and paragraph.tabular and paragraph.space_before < 0.01):
            output.append("")
        for line in paragraph.lines:
            if line.segments:
                row = ""
                for segment in line.segments:
                    column = max(0, round((segment.left - layout.body_left) / unit))
                    # Spalten untereinanderliegender Zeilen bleiben bündig.
                    for left, known in columns:
                        if abs(left - segment.left) < 1.3 * unit:
                            column = known
                            break
                    else:
                        columns.append((segment.left, column))
                    value = render(text, spans, segment.start, segment.end).strip()
                    if row:
                        row += " " * max(1, column - len(row))
                    else:
                        row = " " * min(column, 40)
                    row += value
                output.append(row.rstrip())
            else:
                indent = 0
                if line.box:
                    indent = max(0, min(40, round((line.box.left - layout.body_left) / unit)))
                value = render(text, spans, line.start, line.end).strip()
                output.append(" " * indent + value)
    return "\n".join(output).strip("\n")
