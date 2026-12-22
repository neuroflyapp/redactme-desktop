"""End-to-End-Messung vieler kleiner Dateien mit synthetischen Namen und der echten Ereignisschleife."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from reportlab.pdfgen.canvas import Canvas
from tkinterdnd2 import TkinterDnD

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("RM_ROOT", str(ROOT)))

from redactme import __version__, model
model.RESOURCES = ROOT / "resources"
from redactme.gui import App


def measure(folder, count):
    os.environ["LOCALAPPDATA"] = str(folder)
    files = []
    for i in range(count):
        path = folder / f"Beilage-{i:04}.pdf"
        canvas = Canvas(str(path))
        canvas.drawString(60, 750, "Frau Anna Weber vertritt die Beschwerdeführerin.")
        canvas.drawString(60, 710, f"Kontakt: stelle{i}@example.test")
        canvas.save()
        files.append(str(path))
    root = TkinterDnD.Tk()
    root.withdraw()
    app = App(root)
    errors = []
    root.report_callback_exception = lambda kind, exc, trace: errors.append(str(exc))
    app.error = errors.append
    app.glossary_cache = []
    try:
        start = monotonic()
        first = None
        app.accept_paths(files)
        app.analyze()
        while app.busy and not errors and monotonic() - start < 600:
            root.update()
            if first is None and app.documents:
                first = monotonic() - start
            sleep(.005)
        elapsed = monotonic() - start
        if errors or app.busy or len(app.documents) != count or any(not doc.complete for doc in app.documents):
            raise RuntimeError(errors or "Unvollständiger Stapel")
        names = app.groups.get(("PERSON", "anna weber"), ())
        if len(names) != count:
            raise RuntimeError(f"Nur {len(names)} von {count} Fundstellen")
        print(json.dumps({"version": __version__, "files": count, "first_s": round(first, 2),
                          "complete_s": round(elapsed, 2), "names": len(names), "groups": len(app.groups)}))
    finally:
        app.destroy()


if __name__ == "__main__":
    (ROOT / ".build").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT / ".build") as scratch:
        measure(Path(scratch).resolve(), int(sys.argv[1]) if len(sys.argv) > 1 else 150)
