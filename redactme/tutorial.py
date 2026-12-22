import tkinter as tk
from tkinter import ttk

from .vault import local_home


STEPS = (
    (
        "Dateien hinzufügen und analysieren",
        "Ziehe PDF, Word oder Scans aus dem Explorer ins Fenster. Alternativ öffnet Strg+O die Dateiauswahl. "
        "Wähle die Sprache. Die grüne Schaltfläche unter der Fallakte führt dich vom Analysieren zur Prüfung und zum Export. "
        "Fertige Dateien kannst du bereits prüfen, während die Analyse weiterer Dateien im Hintergrund läuft.",
        "Beispiel: Drei Dokumente enthalten Anna Weber. Ein Treffer kann alle drei Stellen abdecken.",
    ),
    (
        "Aktion und Kennung prüfen",
        "Wähle rechts einen Treffer. Die Seite springt zum Kontext. Annehmen und Ablehnen wechseln weiter. "
        "Per Rechtsklick findest du Schwärzen und Entfernen. Unter Kennung bearbeiten kannst du "
        "Kategorie und Nummer vor dem ersten Export festlegen. Unter Treffergrenzen kannst du die markierte Stelle anpassen.",
        "Anna Weber → PERSON_001, die nächste Person PERSON_002. Kurzformen wie «Frau Weber» oder «A. Weber» "
        "erhalten bei eindeutiger Zuordnung dieselbe Kennung (≈ in der Liste).",
    ),
    (
        "Schreibweisen verknüpfen und wieder lösen",
        "Wähle die neue Schreibweise rechts aus und klicke auf Verknüpfen. Suche nach dem Namen oder der Nummer "
        "und wähle die passende Zeile. Unter der Liste stehen die Kennung und der Name für die Rückübersetzung. "
        "Suche in der Hauptansicht nach der Nummer, um alle zugehörigen Schreibweisen zu sehen. "
        "Verknüpfung lösen gibt der ausgewählten Variante eine eigene Nummer. Bereits exportierte Zuordnungen bleiben fest.",
        "Anna Weber und Berta Weber sind verschiedene Personen. Steht nur «Weber» im Text, prüfe den Kontext. "
        "Über den Rechtsklick kannst du eine einzelne Stelle als eigene Entität führen.",
    ),
    (
        "Glossare für wiederkehrende Begriffe",
        "Unter Glossare (Strg+G) legst du Begriffe fest, die in jedem Fall verbindlich gekennzeichnet oder nie "
        "vorgeschlagen werden, etwa Mandantennamen oder die eigene Kanzlei. Varianten erhalten dieselbe Kennung. "
        "Per Rechtsklick auf einen Vorschlag lässt er sich direkt ins Glossar übernehmen.",
        "Glossar «Mandat Weber»: Anna Weber; A. Weber → immer PERSON_001. «Bundesgericht» → nie vorschlagen.",
    ),
    (
        "Fall speichern und später fortführen",
        "Fall speichern legt Dokumente, Prüfentscheidungen und Kennungen verschlüsselt ab. Öffne später denselben "
        "Fall, füge weitere Dateien hinzu und analysiere sie. Nur neue Dateien exportiert einen Nachtrag mit den "
        "bereits vergebenen Kennungen.",
        "Ein neues Schreiben mit Anna Weber kann im selben Fall wieder PERSON_001 erhalten.",
    ),
    (
        "Die Seite prüfen und freigeben",
        "Öffne eine Seite links oder springe per Doppelklick auf einen Treffer dorthin. Orange Rahmen zeigen "
        "die markierten Stellen, rot gestrichelt erkannte Unterschriften. Ein Klick auf einen Rahmen wählt den "
        "Vorschlag rechts aus. Ziehst du ein Rechteck über Text oder markierst eine Passage im Lesetext, kannst du "
        "sie als Person, Firma oder anderen Begriff kennzeichnen. Sie erscheint dann in den Vorschlägen und gilt "
        "für alle gleichen Stellen im Fall. Ein Rechteck ohne Text schwärzt den Bildbereich.",
        "OCR-Zweifel (F6) springt zu unsicher gelesenen Wörtern. Strg+Enter bestätigt die Seite und springt weiter.",
    ),
    (
        "Fall abgleichen",
        "«Fall abgleichen» (Strg+K) wendet alle Entscheidungen noch einmal auf sämtliche Dokumente an. Gleiche "
        "Namen und Angaben werden überall gleich gekennzeichnet, fehlende Fundstellen ergänzt, Konflikte und "
        "mehrdeutige Kurzformen gemeldet. Vor jedem Export läuft dieser Abgleich automatisch.",
        "Anna Weber im dritten Dokument erhält dieselbe Kennung wie im ersten, auch wenn sie dort erst später "
        "von Hand markiert wurde.",
    ),
    (
        "Antworten lokal rückübersetzen",
        "Öffne denselben Falltresor und klicke auf Rückübersetzen. Ziehe die Antwortdateien ins neue Fenster "
        "und klicke auf Exportieren. Über Kennungen prüfen lässt sich vorab die Vorschau öffnen. "
        "Beim Ergänzen eines Stapels werden unveränderte Dateien wiederverwendet.",
        "PERSON_001, Person 001 und Klagperson 001 können dieselbe Zuordnung verwenden. Schwarze Bereiche bleiben abgedeckt.",
    ),
)


def seen():
    return (local_home() / "tutorial-gesehen").is_file()


def show(root):
    dialog = tk.Toplevel(root)
    dialog.title("RedactMe · Kurze Einführung")
    dialog.transient(root)
    dialog.resizable(False, False)
    dialog.grab_set()
    frame = ttk.Frame(dialog, style="Panel.TFrame", padding=25)
    frame.pack(fill="both", expand=True)
    position = ttk.Label(frame, style="Muted.TLabel")
    title = ttk.Label(frame, style="Section.TLabel")
    body = ttk.Label(frame, wraplength=535, justify="left", style="Panel.TLabel")
    example = ttk.Label(frame, wraplength=535, justify="left", style="Muted.TLabel")
    position.pack(anchor="w", pady=(0, 9))
    title.pack(anchor="w", pady=(0, 10))
    body.pack(anchor="w")
    example.pack(anchor="w", pady=(14, 17))
    bar = ttk.Frame(frame, style="Panel.TFrame")
    bar.pack(fill="x")
    step = 0

    def finish():
        try:
            marker = local_home() / "tutorial-gesehen"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        except OSError:
            pass
        dialog.destroy()

    def draw():
        heading, description, detail = STEPS[step]
        position.configure(text=f"Schritt {step + 1} von {len(STEPS)}")
        title.configure(text=heading)
        body.configure(text=description)
        example.configure(text=detail)
        previous.state(["disabled"] if step == 0 else ["!disabled"])
        following.configure(text="Loslegen" if step == len(STEPS) - 1 else "Weiter")

    def move(amount):
        nonlocal step
        if step + amount == len(STEPS):
            finish()
        elif 0 <= step + amount < len(STEPS):
            step += amount
            draw()
        return "break"

    ttk.Button(bar, text="Überspringen", command=finish).pack(side="left")
    following = ttk.Button(bar, text="Weiter", style="Primary.TButton", command=lambda: move(1))
    following.pack(side="right")
    previous = ttk.Button(bar, text="Zurück", command=lambda: move(-1))
    previous.pack(side="right", padx=6)
    dialog.protocol("WM_DELETE_WINDOW", finish)
    dialog.bind("<Escape>", lambda _: finish())
    dialog.bind("<Return>", lambda _: move(1))
    dialog.bind("<Left>", lambda _: move(-1))
    draw()
    following.focus_set()
