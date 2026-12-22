"""Laufzeit der Prüfoberfläche bei einem grossen, erfundenen Fall.

Aufruf: .venv\\Scripts\\python.exe tools\\perf_benchmark.py [Seiten]
Misst Erkennung je Seite, Fallabgleich, Gruppierung, Kennungsvergabe, Entscheidungen und Fallprüfung.
"""
import os
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from redactme.model import Box, Document, Page, PSEUDONYM, KEEP, Word  # noqa: E402
from redactme.names import FIRST_NAMES  # noqa: E402

SURNAMES = ("Weber Müller Brunner Rossi Keller Meier Huber Schmid Fischer Baumann Frei Gerber Steiner Moser Brunner "
            "Graf Wyss Zimmermann Bühler Kunz Lehmann Schneider Bachmann Suter Roth Marti Kaufmann Hofmann").split()
FILLER = ("Die Parteien vereinbaren gemäss Vertrag die Zahlung des Betrags innert Frist. Das Gericht hält fest, "
          "dass die Klägerin ihre Pflichten erfüllt hat und die Beklagte im Verzug ist.").split()


def make_page(index, rng, people):
    words, text = [], ""
    lines = []
    for line in range(28):
        tokens = []
        for _ in range(9):
            if rng.random() < 0.08:
                first, last = rng.choice(people)
                tokens.extend([first, last])
            elif rng.random() < 0.01:
                tokens.append(f"+41 44 {rng.randint(100, 999)} {rng.randint(10, 99)} {rng.randint(10, 99)}")
            else:
                tokens.append(rng.choice(FILLER))
        lines.append(" ".join(tokens))
    text = "\r\n".join(lines)
    position = 0
    for number, line in enumerate(lines):
        left = 0.1
        for token in line.split(" "):
            start = text.index(token, position)
            width = 0.009 * len(token)
            words.append(Word(start, start + len(token), Box(left, 0.05 + number * 0.03, left + width, 0.07 + number * 0.03)))
            left += width + 0.005
            position = start + len(token)
    return Page(index, text, words)


def main(count):
    from tkinterdnd2 import TkinterDnD
    from redactme.detect import Detector, detection_text, find_repetitions
    from redactme.gui import App

    rng = random.Random(7)
    firsts = sorted(FIRST_NAMES)
    people = [(rng.choice(firsts).title(), rng.choice(SURNAMES)) for _ in range(80)]
    pages = [make_page(index, rng, people) for index in range(count)]
    detector = Detector()
    started = time.perf_counter()
    for chunk in range(0, len(pages), 8):
        batch = pages[chunk:chunk + 8]
        for page, hits in zip(batch, detector.scan_pages([detection_text(page) for page in batch], "de")):
            page.hits = hits
    timings = {"Erkennung je Seite (ms)": (time.perf_counter() - started) * 1000 / count}
    documents = [Document(Path(f"akte-{number}.pdf"), Path(f"akte-{number}.pdf"), str(number),
                          pages[number::10], complete=True) for number in range(10)]
    for document in documents:
        document.pages = [Page(i, p.text, p.words, hits=p.hits) for i, p in enumerate(document.pages)]
    started = time.perf_counter()
    find_repetitions(documents)
    timings["Fallabgleich (s)"] = time.perf_counter() - started
    os.environ["LOCALAPPDATA"] = str(ROOT / ".build" / "perf-local")
    root = TkinterDnD.Tk()
    root.withdraw()
    app = App(root)
    app.glossary_cache = []
    app.sources = [document.source for document in documents]
    app.documents = documents
    started = time.perf_counter()
    app.rebuild_files()
    app.regroup()
    root.update()
    timings["Gruppieren und Liste (s)"] = time.perf_counter() - started
    timings["Gruppen"] = len(app.groups)
    timings["Treffer"] = sum(len(page.hits) for document in documents for page in document.pages)
    keys = list(app.groups)[:20]
    started = time.perf_counter()
    for key in keys:
        app.decide(key, KEEP if keys.index(key) % 2 else PSEUDONYM)
        root.update()
    timings["Entscheidung (ms)"] = (time.perf_counter() - started) * 1000 / len(keys)
    started = time.perf_counter()
    app.consistency_check(interactive=False)
    timings["Fall abgleichen (s)"] = time.perf_counter() - started
    app.destroy()
    for name, value in timings.items():
        print(f"{name:28} {value:10.2f}" if isinstance(value, float) else f"{name:28} {value:10}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 300)
