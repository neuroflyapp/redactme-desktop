"""Kennungen für Entitäten und ihre Rückübersetzung.

Vorläufige Kennungen werden fallweit in der Reihenfolge des ersten Auftretens lückenlos vergeben. Fest sind
nur Kennungen, die bereits exportiert (gesperrt) oder ausdrücklich festgelegt wurden (bearbeitet, verknüpft
oder aus dem Glossar übernommen).
"""
from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata

from .model import LABELS, WorkError, normalize


ALIASES = {normalize(category): category for category in LABELS}
ALIASES.update({normalize(label): category for category, label in LABELS.items()})
ALIASES.update({
    "klagperson": "PERSON", "klägerperson": "PERSON", "partei": "PERSON",
    "beklagte person": "PERSON", "plaintiff": "PERSON", "claimant": "PERSON",
    "defendant": "PERSON", "witness": "PERSON",
    "organization": "ORG", "organisation": "ORG", "company": "ORG",
    "location": "ORT", "adresse": "ADRESSE", "address": "ADRESSE",
    "e-mail": "EMAIL", "email": "EMAIL", "phone": "TEL", "telefon": "TEL", "telephone": "TEL",
    "aktenzeichen": "AKTE", "case id": "AKTE", "geburtsdatum": "DATUM", "date of birth": "DATUM",
    "kontonummer": "KONTO", "gesundheitsangabe": "GESUNDHEIT", "court": "GERICHT",
    "authority": "BEHOERDE", "behörde": "BEHOERDE", "behoerde": "BEHOERDE",
})
LABEL_PATTERN = "|".join(
    r"[ \t _-]+".join(map(re.escape, name.split()))
    for name in sorted(ALIASES, key=len, reverse=True)
)
CODE_PATTERN = re.compile(
    rf"(?<![\w@])\[?(?P<label>{LABEL_PATTERN})(?P<separator>[\s_:#–—-]*)"
    r"(?P<number>[0-9OIil]{1,8})\]?(?![\w@])", re.IGNORECASE
)
OCR_DIGITS = str.maketrans({"O": "0", "o": "0", "I": "1", "i": "1", "l": "1", "L": "1"})
LEGAL_FORMS = {"ag", "gmbh", "sa", "sàrl", "ltd", "ltd.", "llc", "inc", "inc.", "plc", "kg", "se", "corp", "corp."}


@dataclass(frozen=True)
class CodeMatch:
    start: int
    end: int
    code: str
    original: str | None
    approximate: bool = False


def find_codes(text, originals, ocr=False):
    for match in CODE_PATTERN.finditer(text):
        label = normalize(re.sub(r"[ \t _-]+", " ", match["label"]))
        category = ALIASES.get(label) or ALIASES.get(normalize(match["label"]))
        raw_number = match["number"]
        approximate = not raw_number.isascii() or not raw_number.isdigit()
        if approximate:
            if not ocr or not (len(raw_number) >= 3 and any(char.isdigit() for char in raw_number)):
                continue
            raw_number = raw_number.translate(OCR_DIGITS)
        if not category or not raw_number.isdigit():
            continue
        if not match["separator"] and len(raw_number) < 3:
            continue
        if len(match["separator"]) > 16:
            continue
        code = f"{category}_{int(raw_number):03}"
        original = originals.get(code)
        if approximate and not original:
            continue
        start, end = match.start(), match.end()
        # Eckige Klammern gehören nur dann zur Kennung, wenn sie die Kennung vollständig umschliessen.
        if text[start] == "[" and text[end - 1] != "]":
            start += 1
        if text[end - 1] == "]" and text[start] != "[":
            end -= 1
        yield CodeMatch(start, end, code, original, approximate)


def replace_codes(text, matches, excluded=()):
    parts = []
    cursor = 0
    for match in matches:
        if match.original is not None and match.code not in excluded:
            parts.extend((text[cursor:match.start], match.original))
            cursor = match.end
    parts.append(text[cursor:])
    return "".join(parts)


def parse_code(entered):
    match = re.fullmatch(r"([A-Z]+)[_ \t-]+([0-9]{1,8})", entered.strip().upper())
    if not match or match[1] not in LABELS or not int(match[2]):
        raise WorkError("Bitte eine Kategorie und eine positive Nummer eingeben, etwa PERSON_007.")
    return f"{match[1]}_{int(match[2]):03}"


def split_code(code):
    category, _, number = code.rpartition("_")
    return category, int(number) if number.isdigit() else 0


class IdentifierDraft:
    def __init__(self, assignments=None, originals=None, locked=(), confirmed=(), pinned=None, exported=None):
        self.assignments = dict(assignments or {})
        self.originals = dict(originals or {})
        self.used = set()
        self.locked = set(locked)
        # Eine neu vorgeschlagene Schreibweise ist noch nicht exportiert, selbst wenn ihre Zielnummer es ist.
        self.exported = (set(exported) if exported is not None else
                         {key for key, code in self.assignments.items() if code in self.locked})
        self.confirmed = set(confirmed)
        # Ohne gespeicherte Angabe (ältere Fallakten) gelten bestätigte Zuordnungen als festgelegt.
        self.pinned = set(self.confirmed if pinned is None else pinned)
        self.hints = {}

    # -- Vergabe ---------------------------------------------------------

    def fixed_keys(self):
        return self.pinned | self.exported

    def lowest_free(self, category, taken=None):
        taken = self.originals if taken is None else taken
        number = 1
        while f"{category}_{number:03}" in taken:
            number += 1
        return f"{category}_{number:03}"

    def identifier(self, category, value, group=None):
        key = assignment_key(group or (category, normalize(value)))
        if key not in self.assignments:
            code = self.lowest_free(category)
            self.assignments[key] = code
            self.originals[code] = value
        self.used.add(key)
        return self.assignments[key]

    def renumber(self, entities):
        """Vergibt vorläufige Kennungen neu: lückenlos und in der Reihenfolge der übergebenen Entitäten.

        ``entities`` ist eine geordnete Liste aus (Gruppen, Kategorie, Wert). Alle Gruppen eines Eintrags
        erhalten dieselbe Kennung. Feste Kennungen bleiben unverändert.
        """
        fixed = self.fixed_keys()
        self.assignments = {key: code for key, code in self.assignments.items() if key in fixed}
        kept = set(self.assignments.values()) | self.locked
        self.originals = {code: value for code, value in self.originals.items() if code in kept}
        next_number = defaultdict(lambda: 1)
        for groups, category, value in entities:
            keys = [assignment_key(group) for group in groups]
            codes = [self.assignments[key] for key in keys if key in self.assignments]
            code = codes[0] if codes else None
            if code is None:
                number = next_number[category]
                while (code := f"{category}_{number:03}") in self.originals:
                    number += 1
                next_number[category] = number + 1
                self.originals[code] = value
            for key in keys:
                self.assignments.setdefault(key, code)

    def fork(self):
        copy = IdentifierDraft(self.assignments, self.originals, self.locked, self.confirmed, self.pinned, self.exported)
        copy.hints = dict(self.hints)
        return copy

    def confirm(self, group):
        key = assignment_key(group)
        if key in self.assignments:
            self.confirmed.add(key)

    def pin(self, group, code=None, value=""):
        """Legt eine Kennung für die Gruppe fest, optional mit einer bestimmten Nummer."""
        key = assignment_key(group)
        if code is None:
            if key not in self.assignments:
                category = group[0]
                self.identifier(category, value, group)
            self.pinned.add(key)
            self.confirmed.add(key)
            return self.assignments[key]
        return self.edit(group, value, code)

    def edit(self, group, value, entered):
        code = parse_code(entered)
        key = assignment_key(group)
        previous = self.assignments.get(key)
        if code == previous:
            self.confirmed.add(key)
            self.pinned.add(key)
            return code
        if previous in self.locked:
            raise WorkError("Diese Kennung wurde bereits exportiert und bleibt für frühere Dokumente verbindlich.")
        if code in self.locked:
            raise WorkError("Diese Kennung gehört bereits zu einer Entität. Für dieselbe Entität bitte verknüpfen.")
        holders = [alias for alias, assigned in self.assignments.items() if assigned == code]
        fixed = self.fixed_keys()
        if any(holder in fixed for holder in holders):
            raise WorkError("Diese Kennung gehört bereits zu einer Entität. Für dieselbe Entität bitte verknüpfen.")
        if holders:
            # Eine nur vorläufig vergebene Nummer wird für die gewünschte Kennung freigemacht.
            moved_value = self.originals.pop(code, value)
            replacement = self.lowest_free(code.rpartition("_")[0], set(self.originals) | {code})
            self.originals[replacement] = moved_value
            for holder in holders:
                self.assignments[holder] = replacement
        aliases = [alias for alias, candidate in self.assignments.items() if candidate == previous] if previous else [key]
        canonical = self.originals.pop(previous, value) if previous else value
        self.originals[code] = canonical
        for alias in aliases:
            self.assignments[alias] = code
            self.pinned.add(alias)
            self.confirmed.add(alias)
        return code

    def connect(self, group, code, *, single=False):
        key = assignment_key(group)
        previous = self.assignments.get(key)
        if code not in self.originals:
            raise WorkError("Diese Zielkennung existiert im Fall nicht.")
        if previous and previous != code and key in self.exported:
            raise WorkError("Eine bereits ausgegebene Zuordnung bleibt verbindlich.")
        if previous and previous != code and single:
            self.release(group)
            previous = None
        if previous and previous != code and previous in self.locked:
            raise WorkError("Diese Kennung wurde bereits ausgegeben. Bitte die Schreibweise einzeln lösen.")
        if previous and previous != code:
            aliases = [alias for alias, candidate in self.assignments.items() if candidate == previous]
            for alias in aliases:
                self.assignments[alias] = code
                self.pinned.add(alias)
            self.originals.pop(previous, None)
        self.assignments[key] = code
        self.pinned.add(key)
        for alias, assigned in self.assignments.items():
            if assigned == code and (not single or alias == key or alias in self.pinned
                                     or alias.partition("/")[2] == normalize(self.originals[code])):
                self.confirmed.add(alias)
                self.pinned.add(alias)
        return code

    def release(self, group):
        """Löst eine nicht exportierte Gruppe aus einer Verknüpfung; sie erhält wieder eine eigene Nummer."""
        key = assignment_key(group)
        code = self.assignments.get(key)
        if key in self.exported:
            raise WorkError("Diese Zuordnung wurde bereits exportiert und bleibt verbindlich.")
        self.pinned.discard(key)
        self.confirmed.discard(key)
        self.assignments.pop(key, None)
        if code and code not in self.locked and code not in self.assignments.values():
            self.originals.pop(code, None)


def assignment_key(group):
    return "/".join(group)


# ---------------------------------------------------------------------------
# Automatische Zuordnung von Schreibvarianten derselben Entität
# ---------------------------------------------------------------------------

TRANSLITERATION = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "é": "e", "è": "e", "ê": "e",
                                 "à": "a", "á": "a", "â": "a", "ç": "c", "ñ": "n", "ø": "oe", "å": "aa"})


def folded(value):
    plain = normalize(value).translate(TRANSLITERATION)
    plain = unicodedata.normalize("NFKD", plain)
    return "".join(char for char in plain if not unicodedata.combining(char))


def name_tokens(value):
    return [token for token in re.split(r"[\s,]+", folded(value)) if token]


def person_tokens(value):
    surname, comma, given = value.partition(",")
    if comma and surname.strip() and given.strip():
        return name_tokens(given) + name_tokens(surname)
    return name_tokens(value)


def strip_genitive(token):
    for suffix in ("'s", "’s", "s'", "s’", "'", "’", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[:-len(suffix)]
    return token


def family_of(category):
    return {"GERICHT": "ORG", "BEHOERDE": "ORG", "FIRMA": "ORG"}.get(category, category)


def suggest_aliases(entries, separated=()):
    """Findet Kurzformen und Schreibvarianten derselben Person oder Organisation.

    ``entries`` ist eine geordnete Liste aus (Gruppe, Kategorie, Wert). Rückgabe: Gruppe → Gruppe der
    vollständigen Schreibweise sowie Hinweise für mehrdeutige Kurzformen.
    """
    separated = set(separated)
    aliases, hints = {}, {}
    persons = [(group, person_tokens(value)) for group, category, value in entries
               if category == "PERSON" and "\x1f" not in group[1] and group not in separated]
    def initial(token):
        return len(token.rstrip(".")) <= 1

    def signature(parts):
        return (tuple(part for part in parts if not initial(part)),
                tuple((index, part.rstrip(".")) for index, part in enumerate(parts) if initial(part)))

    full = [(group, parts, signature(parts)) for group, parts in persons
            if len(parts) >= 2 and not initial(parts[0]) and not initial(parts[-1])]
    canonical = {}
    qualified = defaultdict(set)
    for group, _, form in full:
        canonical.setdefault(form, group)
        core, initials = form
        if initials:
            qualified[core].add(initials)

    # Eine ausgeschriebene Grundform kann eine einzelne eindeutige Initialenvariante aufnehmen.
    for core, variants in qualified.items():
        if len(variants) == 1 and (core, ()) in canonical:
            canonical[core, next(iter(variants))] = canonical[core, ()]

    by_last = defaultdict(set)
    by_initial = defaultdict(set)
    for _, parts, form in full:
        target = canonical[form]
        by_last[parts[-1]].add(target)
        by_initial[parts[-1], parts[0][0]].add(target)
    for group, parts in persons:
        if not parts:
            continue
        target = None
        own = signature(parts)
        if own in canonical and not own[1] and len(qualified.get(own[0], ())) > 1:
            hints[group] = "Mehrere Personen haben denselben Grundnamen und verschiedene Initialen. Bitte zuordnen."
            continue
        if len(parts) >= 2 and not initial(parts[0]) and canonical.get(own) not in (None, group):
            target = canonical[own]
        elif len(parts) >= 2 and initial(parts[0]):
            options = by_initial.get((parts[-1], parts[0][0]), ())
            if len(parts) > 2:
                # A. M. Weber darf nicht automatisch zu Anna K. Weber werden.
                options = {canonical[form] for _, candidate, form in full
                           if len(parts) == len(candidate) and all(
                               a == b or initial(a) and a.rstrip(".") == b[:1]
                               for a, b in zip(parts, candidate))}
            if len(options) == 1:
                target = next(iter(options))
            elif len(options) > 1:
                hints[group] = "Initiale passt zu mehreren Personen. Bitte zuordnen."
        elif len(parts) >= 2:
            base = parts[:-1] + [strip_genitive(parts[-1])]
            match = canonical.get(signature(base))
            if match and match != group:
                target = match
        else:
            surname = strip_genitive(parts[0]) if parts[0] not in by_last else parts[0]
            options = by_last.get(surname, set())
            if len(options) == 1:
                target = next(iter(options))
            elif len(options) > 1:
                hints[group] = "Kurzform passt zu mehreren Personen. Bitte zuordnen."
        if target and target != group:
            aliases[group] = target
    # Ein alleinstehender Vorname gehört zur einzigen Person mit diesem Vornamen.
    by_first = defaultdict(set)
    for _, parts, form in full:
        by_first[parts[0]].add(canonical[form])
    for group, parts in persons:
        if len(parts) == 1 and group not in aliases and parts[0] not in by_last:
            options = by_first.get(parts[0], set())
            if len(options) == 1 and next(iter(options)) != group:
                aliases[group] = next(iter(options))
                hints.setdefault(group, "Nur Vorname · der einzigen Person mit diesem Vornamen zugeordnet.")
            elif len(options) > 1:
                hints[group] = "Vorname passt zu mehreren Personen. Bitte zuordnen."
    organisations = []
    for group, category, value in entries:
        if family_of(category) != "ORG" or "\x1f" in group[1] or group in separated:
            continue
        parts = name_tokens(value)
        forms = tuple(part.rstrip(".,") for part in parts if part.rstrip(".,") in LEGAL_FORMS)
        core = tuple(part for part in parts if part.rstrip(".,") not in LEGAL_FORMS)
        organisations.append((group, core, forms))
    # «Muster» und «Muster AG» sind dieselbe Firma, «Muster AG» und «Muster GmbH» dagegen verschiedene.
    formal = defaultdict(set)
    for group, core, forms in organisations:
        if core and forms:
            formal[core].add(group)
    for group, core, forms in organisations:
        if not core or forms:
            continue
        options = formal.get(core, set())
        if len(options) == 1:
            target = next(iter(options))
            if target != group:
                aliases[group] = target
        elif len(options) > 1:
            hints[group] = "Firmenname passt zu mehreren Gesellschaften. Bitte zuordnen."
    # Ketten auflösen, damit jede Variante direkt auf die Hauptschreibweise zeigt.
    for group in list(aliases):
        seen = {group}
        target = aliases[group]
        while target in aliases and target not in seen:
            seen.add(target)
            target = aliases[target]
        aliases[group] = target
    return aliases, hints
