"""Glossare für wiederkehrende Begriffe über Fälle hinweg.

Ein Glossar enthält Begriffe, die künftig verbindlich gekennzeichnet (mit Kategorie, Aktion und optional fester
Kennung) oder von Vorschlägen ausgenommen werden. Glossare liegen unter ``%LOCALAPPDATA%\\RedactMe\\Glossare`` und
sind mit dem Windows-Konto (DPAPI) verschlüsselt, weil sie selbst vertrauliche Namen enthalten können.
Fallbezogene Einträge werden in der verschlüsselten Fallakte gespeichert.
"""
import csv
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from io import StringIO
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile

from .detect import AnalysisText
from .model import ACTIONS, LABELS, PSEUDONYM, Hit, WorkError, normalize, word_pattern


MAGIC = b"REDACTME-GLOSSAR\x01"
MARK = "Kennzeichnen"
EXCLUDE = "Ausnehmen"
MODES = (MARK, EXCLUDE)
SUGGEST = "Nur vorschlagen"
ENTROPY = b"RedactMe Glossar v1"
CASE_ID = "fall"


@dataclass
class Entry:
    term: str
    mode: str = MARK
    category: str = "BEGRIFF"
    action: str = PSEUDONYM
    variants: list = field(default_factory=list)
    code: str = ""
    case_sensitive: bool = False
    note: str = ""

    def values(self):
        seen, result = set(), []
        for value in [self.term, *self.variants]:
            value = " ".join(str(value).split())
            if value and normalize(value) not in seen:
                seen.add(normalize(value))
                result.append(value)
        return result

    @classmethod
    def load(cls, data):
        entry = cls(
            term=" ".join(str(data.get("term", "")).split()),
            mode=data.get("mode") if data.get("mode") in MODES else MARK,
            category=data.get("category") if data.get("category") in LABELS else "BEGRIFF",
            action=data.get("action") if data.get("action") in (*ACTIONS, SUGGEST) else PSEUDONYM,
            variants=[" ".join(str(item).split()) for item in data.get("variants", []) if str(item).strip()],
            code=str(data.get("code", "") or "").strip().upper(),
            case_sensitive=bool(data.get("case_sensitive", False)),
            note=str(data.get("note", "")),
        )
        if not entry.term:
            raise ValueError("Leerer Glossarbegriff")
        return entry


@dataclass
class Glossary:
    identifier: str
    name: str
    entries: list = field(default_factory=list)
    automatic: bool = True

    def state(self):
        return {"name": self.name, "automatic": self.automatic, "entries": [asdict(entry) for entry in self.entries]}

    @classmethod
    def load(cls, identifier, data):
        entries = []
        for item in data.get("entries", []):
            try:
                entries.append(Entry.load(item))
            except (ValueError, AttributeError, TypeError):
                continue
        return cls(identifier, str(data.get("name") or "Glossar"), entries, bool(data.get("automatic", True)))


# ---------------------------------------------------------------------------
# Verschlüsselung mit dem Windows-Konto
# ---------------------------------------------------------------------------

class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buffer = ctypes.create_string_buffer(data, len(data))
    return Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _dpapi(data, protect):
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    source, keep_source = _blob(data)
    entropy, keep_entropy = _blob(ENTROPY)
    output = Blob()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(source), "RedactMe", ctypes.byref(entropy), None, None, 0x1,
                                      ctypes.byref(output))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 0x1,
                                        ctypes.byref(output))
    if not ok:
        raise WorkError("Das Glossar lässt sich mit diesem Windows-Konto nicht öffnen.")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel32.LocalFree(output.data)
        del keep_source, keep_entropy


def folder():
    from .vault import local_home

    return local_home() / "Glossare"


def list_glossaries():
    result = []
    directory = folder()
    if not directory.is_dir():
        return result
    for path in sorted(directory.glob("*.glossar")):
        try:
            result.append(read(path))
        except (WorkError, OSError, ValueError):
            continue
    return sorted(result, key=lambda glossary: glossary.name.casefold())


def read(path):
    blob = Path(path).read_bytes()
    if not blob.startswith(MAGIC) or len(blob) > 50_000_000:
        raise WorkError("Unbekanntes Glossarformat.")
    data = json.loads(_dpapi(blob[len(MAGIC):], False).decode("utf-8"))
    return Glossary.load(Path(path).stem, data)


def save(glossary):
    directory = folder()
    directory.mkdir(parents=True, exist_ok=True)
    if not re.fullmatch(r"[0-9a-f]{16}", glossary.identifier or ""):
        glossary.identifier = secrets.token_hex(8)
    payload = json.dumps(glossary.state(), ensure_ascii=False).encode("utf-8")
    blob = MAGIC + _dpapi(payload, True)
    target = directory / f"{glossary.identifier}.glossar"
    with NamedTemporaryFile(dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(blob)
    try:
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return glossary


def delete(glossary):
    if re.fullmatch(r"[0-9a-f]{16}", glossary.identifier or ""):
        (folder() / f"{glossary.identifier}.glossar").unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Import und Export (unverschlüsselt, auf ausdrücklichen Wunsch)
# ---------------------------------------------------------------------------

def export_file(glossary, path):
    path = Path(path)
    if path.suffix.lower() == ".csv":
        output = StringIO()
        writer = csv.writer(output, delimiter=";")
        writer.writerow(["Begriff", "Regel", "Kategorie", "Aktion", "Varianten", "Kennung", "Gross/klein", "Notiz"])
        for entry in glossary.entries:
            writer.writerow([entry.term, entry.mode, entry.category, entry.action, " | ".join(entry.variants),
                             entry.code, "ja" if entry.case_sensitive else "", entry.note])
        path.write_text(output.getvalue(), encoding="utf-8-sig")
    else:
        path.write_text(json.dumps(glossary.state(), ensure_ascii=False, indent=2), encoding="utf-8")


def import_file(path, mode=MARK, category="BEGRIFF"):
    """Liest JSON, CSV (wie beim Export) oder Text mit einem Begriff je Zeile."""
    path = Path(path)
    if path.stat().st_size > 20_000_000:
        raise WorkError("Die Glossardatei ist grösser als 20 MB.")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise WorkError("Die JSON-Datei ist nicht lesbar.") from error
        if isinstance(data, list):
            data = {"name": path.stem, "entries": data}
        return Glossary.load("", data)
    entries = []
    if suffix == ".csv":
        rows = list(csv.reader(StringIO(text), delimiter=";" if text.count(";") >= text.count(",") else ","))
        if rows and normalize(rows[0][0]) in ("begriff", "term"):
            rows = rows[1:]
        for row in rows:
            row = row + [""] * (8 - len(row))
            try:
                entries.append(Entry.load({
                    "term": row[0], "mode": row[1] or mode, "category": row[2] or category,
                    "action": row[3] or PSEUDONYM, "variants": [part.strip() for part in row[4].split("|")],
                    "code": row[5], "case_sensitive": normalize(row[6]) in ("ja", "yes", "1", "true"), "note": row[7],
                }))
            except ValueError:
                continue
    else:
        for line in text.splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                entries.append(Entry(" ".join(line.split()), mode, category))
    return Glossary("", path.stem, entries)


# ---------------------------------------------------------------------------
# Anwendung auf Seiten
# ---------------------------------------------------------------------------

@dataclass
class Rules:
    marks: list
    excluded: set
    excluded_exact: set
    decisions: dict
    aliases: dict
    codes: dict

    def is_excluded(self, text):
        value = " ".join(text.split())
        return normalize(value) in self.excluded or value in self.excluded_exact


def compile_rules(entries):
    marks, excluded, exact, decisions, aliases, codes = [], set(), set(), {}, {}, {}
    for entry in entries:
        values = [plain for value in entry.values() if (plain := AnalysisText(value).text).strip()]
        if not values:
            continue
        if entry.mode == EXCLUDE:
            for value in values:
                (exact.add(value) if entry.case_sensitive else excluded.add(normalize(value)))
            continue
        canonical = (entry.category, normalize(values[0]))
        flags = 0 if entry.case_sensitive else re.IGNORECASE
        for value in values:
            pattern = re.compile(word_pattern(value), flags)
            marks.append((pattern, entry))
            group = (entry.category, normalize(value))
            if entry.action in ACTIONS:
                decisions[group] = entry.action
            if group != canonical:
                aliases[group] = canonical
        if entry.code:
            codes[canonical] = entry.code
    return Rules(marks, excluded, exact, decisions, aliases, codes)


def apply_rules(page, rules):
    """Entfernt ausgenommene Treffer und ergänzt verbindliche Glossarbegriffe. Rückgabe: Zahl der Änderungen."""
    before = len(page.hits)
    page.hits = [hit for hit in page.hits
                 if hit.source == "Textauswahl" or not rules.is_excluded(hit.value(page.text))]
    removed = before - len(page.hits)
    existing = {(hit.start, hit.end, hit.category) for hit in page.hits}
    added = []
    if rules.marks:
        view = AnalysisText(page.text)
        for pattern, entry in rules.marks:
            for match in pattern.finditer(view.text):
                hit = view.project(Hit(*match.span(), entry.category, "Glossar"))
                key = (hit.start, hit.end, entry.category)
                if key not in existing:
                    existing.add(key)
                    added.append(hit)
    # Liegt ein Glossarbegriff innerhalb eines längeren Treffers («Weber» in «Anna Weber»), deckt dieser ihn
    # bereits ab. Der längere Treffer bleibt erhalten, damit kein Namensteil ungeschwärzt bleibt.
    added = [new for new in added if not any(
        hit.source != "Glossar" and hit.start <= new.start and new.end <= hit.end
        and hit.end - hit.start > new.end - new.start for hit in page.hits)]
    if added:
        # Ein Glossartreffer ersetzt automatische Vorschläge, die er vollständig umfasst.
        page.hits = [hit for hit in page.hits if hit.source in ("Textauswahl", "Glossar") or hit.scope or not any(
            new.start <= hit.start and hit.end <= new.end for new in added)]
        page.hits.extend(added)
        page.hits.sort(key=lambda hit: (hit.start, hit.end, hit.category))
    return removed + len(added)


def case_entries(state):
    """Fallbezogene Einträge aus der Fallakte, einschliesslich der früheren «Begriff im Fall suchen»-Liste."""
    entries = []
    for item in state.get("glossary", []) if state else []:
        try:
            entries.append(Entry.load(item))
        except (ValueError, AttributeError, TypeError):
            continue
    for term, category in (state or {}).get("terms", []):
        if not any(normalize(entry.term) == normalize(term) for entry in entries):
            entries.append(Entry(term, MARK, category if category in LABELS else "BEGRIFF", SUGGEST))
    return entries
