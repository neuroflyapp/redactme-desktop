from dataclasses import dataclass, field
from pathlib import Path
import re
import sys
import unicodedata


SUFFIXES = (".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg", ".tif", ".tiff")
RESOURCES = (
    Path(sys.executable).parent if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
) / "resources"

LABELS = {
    "PERSON": "Person", "ORG": "Organisation", "ORT": "Ort", "ADRESSE": "Adresse",
    "EMAIL": "E-Mail", "TEL": "Telefon", "IBAN": "IBAN", "AHV": "AHV",
    "AKTE": "Aktenzeichen", "ID": "Identifikationsnummer", "DATUM": "Geburtsdatum",
    "KONTO": "Kontonummer", "URL": "Webadresse", "GESUNDHEIT": "Gesundheitsangabe",
    "FINANZEN": "Finanzangabe", "BEGRIFF": "Eigener Begriff",
    "GERICHT": "Gericht", "BEHOERDE": "Behörde", "FIRMA": "Unternehmen",
    "GEMEINDE": "Gemeinde", "KANTON": "Kanton", "LAND": "Land", "PLZ": "Postleitzahl",
    "MANDAT": "Mandatsnummer", "VERTRAG": "Vertragsnummer", "POLICE": "Versicherungspolice",
    "REGISTER": "Registerreferenz", "UID": "Unternehmens-ID", "BIC": "Bankkennung",
    "KENNZEICHEN": "Kontrollschild", "UNTERSCHRIFT": "Unterschrift",
}

PSEUDONYM = "Kennung"
BLACK = "Schwärzen"
REMOVE = "Entfernen"
KEEP = "Belassen"
ACTIONS = (PSEUDONYM, BLACK, REMOVE, KEEP)


class WorkError(Exception):
    """Meldung ohne Inhalte aus der bearbeiteten Akte."""


def normalize(text: str) -> str:
    visible = text.replace("\u00ad", "").replace("\u200b", "").replace("\ufeff", "")
    return " ".join(unicodedata.normalize("NFKC", visible).casefold().split())


@dataclass(frozen=True)
class Box:
    left: float
    top: float
    right: float
    bottom: float

    @property
    def area(self):
        return max(0, self.right - self.left) * max(0, self.bottom - self.top)

    def overlap(self, other):
        return (
            max(0, min(self.right, other.right) - max(self.left, other.left))
            * max(0, min(self.bottom, other.bottom) - max(self.top, other.top))
        )

    def union(self, other):
        return Box(min(self.left, other.left), min(self.top, other.top),
                   max(self.right, other.right), max(self.bottom, other.bottom))


@dataclass(frozen=True)
class Word:
    start: int
    end: int
    box: Box | None
    conf: float = -1.0  # OCR-Konfidenz 0–100; -1 für Text aus der Datei selbst


@dataclass(frozen=True)
class Hit:
    start: int
    end: int
    category: str
    source: str
    scope: str = ""
    conflict: str = ""
    canonical: str = ""

    def value(self, text):
        """Lesbarer Wert, unabhängig von Umbrüchen innerhalb des Fundstücks."""
        return self.canonical or text[self.start:self.end]

    def key(self, text):
        value = normalize(self.value(text))
        return self.category, value + "\x1f" + self.scope if self.scope else value


SIGNATURE = "UNTERSCHRIFT"
# Gemeinsame Entscheidung für alle erkannten Unterschriften eines Falls.
SIGNATURE_KEY = (SIGNATURE, "unterschriften")


@dataclass(frozen=True)
class Region:
    """Bildbereich ohne lesbaren Text, etwa eine Unterschrift."""
    box: Box
    kind: str = SIGNATURE
    source: str = "Bildanalyse"
    score: float = 0.0


@dataclass
class Page:
    index: int
    text: str
    words: list[Word]
    note: str = ""
    hits: list[Hit] = field(default_factory=list)
    masks: list[Box] = field(default_factory=list)
    approved: bool = False
    language: str = "auto"
    regions: list[Region] = field(default_factory=list)

    def boxes(self, hit):
        return [
            word.box for word in self.words
            if word.start < hit.end and word.end > hit.start and word.box
        ]

    @property
    def ocr(self):
        return any(word.conf >= 0 for word in self.words) or "OCR" in self.note

    def uncertain(self, threshold=55):
        return [word for word in self.words if 0 <= word.conf < threshold and word.box]


@dataclass
class Document:
    source: Path
    path: Path
    digest: str
    pages: list[Page] = field(default_factory=list)
    error: str = ""
    source_digest: str = ""
    complete: bool = False
    layout_digest: str = ""


def word_pattern(value: str) -> str:
    return r"(?<!\w)" + r"\s+".join(map(re.escape, value.split())) + r"(?!\w)"
