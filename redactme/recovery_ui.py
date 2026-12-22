from collections import Counter
import os
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, ttk

from .documents import digest
from .drop import register_drop, supported_paths
from .model import WorkError
from .recovery import FORMATS, RESTORE_SUFFIXES, RecoveryFile, clean_units, inspect_file, restore_batch
from .vault import local_home


class RecoveryDialog:
    def __init__(self, owner, vault, language, intensive):
        self.vault = vault
        self.language = language
        self.intensive = intensive
        self.paths = []
        self.documents = {}
        self.excluded = set()
        self.latest = None
        self.busy = False
        self.closing = False
        self.stop = Event()
        self.events = Queue()
        self.widgets = []
        self.rows = {}
        self.context_menu = None
        self.window = tk.Toplevel(owner)
        self.window.title("RedactMe · Kennungen rückübersetzen")
        self.window.geometry("1080x710")
        self.window.minsize(780, 550)
        self.window.transient(owner)
        self.window.grab_set()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.status = tk.StringVar(value="Dateien hinzufügen und Exportieren wählen.")
        self.detail = tk.StringVar(value="Hier erscheinen die gefundenen Kennungen und ihre Rückübersetzung.")
        self.format = tk.StringVar(value=FORMATS[0])
        self.make_ui()
        register_drop(self.window, self.accept)
        self.poll_timer = self.window.after(75, self.poll)

    def button(self, parent, name, command, primary=False, tracked=True):
        control = ttk.Button(parent, text=name, command=command, style="Primary.TButton" if primary else "TButton")
        if tracked:
            self.widgets.append(control)
        return control

    def make_ui(self):
        frame = ttk.Frame(self.window, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Kennungen rückübersetzen", font=("Segoe UI Semibold", 17)).pack(anchor="w")
        ttk.Label(frame, text=f"Geöffneter Falltresor · {self.vault.name}").pack(anchor="w", pady=(3, 9))
        tabs = ttk.Notebook(frame)
        tabs.pack(fill="both", expand=True)
        files = ttk.Frame(tabs, style="Panel.TFrame", padding=10)
        paste = ttk.Frame(tabs, style="Panel.TFrame", padding=10)
        tabs.add(files, text="Dateien und Stapel")
        tabs.add(paste, text="Text einfügen")
        self.tabs, self.file_tab = tabs, files
        toolbar = ttk.Frame(files, style="Panel.TFrame")
        toolbar.pack(fill="x", pady=(0, 6))
        self.button(toolbar, "Dateien hinzufügen", self.add).pack(side="left")
        self.button(toolbar, "Vorschau prüfen", self.inspect).pack(side="left", padx=5)
        self.button(toolbar, "Aus Auswahl entfernen", self.remove).pack(side="left")
        ttk.Label(files, text="Dateien oder Ordner hierher ziehen", padding=9,
                  style="Panel.TLabel").pack(fill="x", pady=(0, 5))
        pane = ttk.Panedwindow(files, orient="horizontal")
        pane.pack(fill="both", expand=True)
        overview = ttk.Frame(pane, style="Panel.TFrame", padding=(0, 0, 9, 0), width=360)
        preview = ttk.Frame(pane, style="Panel.TFrame")
        pane.add(overview, weight=2)
        pane.add(preview, weight=3)
        ttk.Label(overview, text="Dateien", style="Section.TLabel").pack(anchor="w")
        self.files = ttk.Treeview(overview, columns=("summary",), show="tree headings", height=7, selectmode="browse")
        self.files.heading("#0", text="Name")
        self.files.heading("summary", text="Prüfung")
        self.files.column("#0", width=205)
        self.files.column("summary", width=125)
        self.files.pack(fill="x", pady=(5, 8))
        self.files.bind("<<TreeviewSelect>>", lambda _: self.preview())
        self.files.bind("<Delete>", lambda _: self.shortcut(self.remove))
        self.files.bind("<Button-3>", self.file_menu)
        ttk.Label(overview, text="Kennungen in der Datei", style="Section.TLabel").pack(anchor="w")
        self.codes = ttk.Treeview(overview, columns=("code", "original", "count"), show="headings", selectmode="browse")
        for name, heading, width in (("code", "Kennung", 95), ("original", "Text bei Ausgabe", 170), ("count", "Anzahl", 60)):
            self.codes.heading(name, text=heading)
            self.codes.column(name, width=width, stretch=name == "original")
        self.codes.pack(fill="both", expand=True, pady=(5, 4))
        self.codes.bind("<Double-1>", lambda _: self.toggle())
        self.codes.bind("<Delete>", lambda _: self.shortcut(self.toggle))
        self.codes.bind("<Return>", lambda _: self.shortcut(self.toggle))
        self.codes.bind("<Button-3>", self.code_menu)
        self.button(overview, "Kennung im Stapel übernehmen / belassen", self.toggle).pack(fill="x")
        ttk.Label(preview, text="Wiederhergestellte Vorschau", style="Section.TLabel").pack(anchor="w")
        ttk.Label(preview, textvariable=self.detail, wraplength=500, style="Muted.TLabel").pack(anchor="w", pady=(4, 6))
        self.text = self.editor(preview)
        self.text.configure(state="disabled")
        footer = ttk.Frame(files, style="Panel.TFrame")
        footer.pack(fill="x", pady=(8, 0))
        chooser = ttk.Combobox(footer, textvariable=self.format, values=FORMATS, state="readonly", width=28)
        chooser.pack(side="left")
        self.widgets.append(chooser)
        self.button(footer, "Exportieren", self.export, primary=True).pack(side="right")
        self.output_button = self.button(footer, "Ausgabe öffnen", self.open_output)
        self.output_button.pack(side="right", padx=5)
        self.output_button.state(["disabled"])
        ttk.Label(files, text="Die gespeicherten Kopien enthalten Originaldaten.",
                  style="Muted.TLabel").pack(anchor="w", pady=(6, 0))
        ttk.Label(paste, text="Text mit Kennungen einfügen und lokal rückübersetzen.", style="Panel.TLabel").pack(anchor="w")
        self.pasted = self.editor(paste)
        self.button(paste, "Eingefügten Text rückübersetzen", self.restore_text, primary=True).pack(anchor="e", pady=7)
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, textvariable=self.status, wraplength=850).pack(side="left")
        self.cancel_button = self.button(row, "Abbrechen", self.cancel, tracked=False)
        self.cancel_button.pack(side="right")
        self.cancel_button.state(["disabled"])
        self.window.bind("<Control-o>", lambda _: self.shortcut(self.add))
        self.window.bind("<Control-e>", lambda _: self.shortcut(self.export))
        self.window.bind("<Control-Return>", lambda _: self.shortcut(
            self.export if self.tabs.select() == str(self.file_tab) else self.restore_text))
        self.window.bind("<Escape>", lambda _: self.close())

    @staticmethod
    def editor(parent):
        body = ttk.Frame(parent, style="Panel.TFrame")
        body.pack(fill="both", expand=True)
        widget = tk.Text(body, wrap="word", padx=10, pady=10, borderwidth=0, font=("Segoe UI", 10))
        scroll = ttk.Scrollbar(body, command=widget.yview, orient="vertical")
        widget.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)
        return widget

    def shortcut(self, action):
        if not self.busy:
            action()
        return "break"

    def add(self):
        self.accept(filedialog.askopenfilenames(
            parent=self.window, title="Dateien mit Kennungen auswählen",
            filetypes=[("Dokumente, Text und Scans", " ".join("*" + ext for ext in RESTORE_SUFFIXES))]
        ))

    def accept(self, items):
        if self.busy or not items:
            return False
        found = supported_paths(items, RESTORE_SUFFIXES)
        for path in found:
            if path not in self.paths:
                self.paths.append(path)
        if found:
            self.tabs.select(self.file_tab)
            self.draw_files()
            self.status.set("Dateien hinzugefügt. Exportieren liest und ersetzt die Kennungen automatisch.")
        else:
            self.status.set("Unterstützt sind PDF, DOC, DOCX, TXT, MD und Bildscans.")
        return bool(found)

    def select_path(self):
        chosen = self.files.selection()
        return self.rows.get(chosen[0]) if chosen else None

    def draw_files(self):
        selected = self.select_path()
        self.files.delete(*self.files.get_children())
        self.rows.clear()
        for index, path in enumerate(self.paths):
            result = self.documents.get(path)
            if result and result.error:
                summary = "Lesefehler"
            elif result:
                matches = [match for unit in result.units for match in unit.matches]
                summary = f"{sum(match.original is not None for match in matches)} erkannt"
                unknown = sum(match.original is None for match in matches)
                if unknown:
                    summary += f" · {unknown} offen"
            else:
                summary = "Noch ungeprüft"
            row = str(index)
            self.files.insert("", "end", row, text=path.name, values=(summary,))
            self.rows[row] = path
            if path == selected or selected is None and index == 0:
                self.files.selection_set(row)
        self.preview()

    def remove(self):
        path = self.select_path()
        if path:
            self.paths.remove(path)
            self.documents.pop(path, None)
            self.draw_files()

    def file_menu(self, event):
        return self.show_menu(event, self.files, (("Datei aus Stapel entfernen", self.remove),))

    def code_menu(self, event):
        code = self.codes.identify_row(event.y)
        if code not in self.vault.originals:
            return "break"
        label = "Im ganzen Stapel übernehmen" if code in self.excluded else "Im ganzen Stapel belassen"
        return self.show_menu(event, self.codes, ((label, self.toggle),))

    def show_menu(self, event, tree, commands):
        row = tree.identify_row(event.y)
        if self.busy or not row:
            return "break"
        tree.selection_set(row)
        tree.focus(row)
        if self.context_menu is not None:
            self.context_menu.destroy()
        menu = self.context_menu = tk.Menu(self.window, tearoff=False)
        for label, command in commands:
            menu.add_command(label=label, command=command)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def preview(self):
        selected = self.codes.selection()
        old = selected[0] if selected else None
        self.codes.delete(*self.codes.get_children())
        document = self.documents.get(self.select_path())
        body = ""
        if document:
            self.detail.set(document.error or document.note or "Bekannte Kennungen werden ersetzt. Unbekannte bleiben sichtbar.")
            count = Counter(match.code for unit in document.units for match in unit.matches)
            originals = {match.code: match.original for unit in document.units for match in unit.matches}
            approximate = {match.code for unit in document.units for match in unit.matches if match.approximate}
            for code in sorted(count):
                value = originals[code] or "Unbekannt"
                if code in self.excluded:
                    value = "Belassen"
                elif code in approximate:
                    value += " · OCR"
                self.codes.insert("", "end", code, values=(code, value, count[code]))
                if code == old:
                    self.codes.selection_set(code)
            parts = []
            budget = 80_000
            for label, chunk in clean_units(document, self.excluded):
                piece = (label + "\n" if label.startswith("Seite ") else "") + chunk
                if len(piece) > budget:
                    parts.append(piece[:max(0, budget)])
                    parts.append("[Vorschau gekürzt. Der Export umfasst das ganze Dokument.]")
                    break
                parts.append(piece)
                budget -= len(piece) + 2
            body = "\n\n".join(parts)
        else:
            self.detail.set("Exportieren verarbeitet die Dateien. Vorschau prüfen zeigt erkannte Kennungen vorab.")
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", body)
        self.text.configure(state="disabled")

    def toggle(self):
        if self.busy:
            return
        chosen = self.codes.selection()
        if chosen and chosen[0] in self.vault.originals:
            code = chosen[0]
            if code in self.excluded:
                self.excluded.remove(code)
            else:
                self.excluded.add(code)
            self.preview()

    def restore_text(self):
        result = self.vault.restore(self.pasted.get("1.0", "end-1c"))
        self.pasted.delete("1.0", "end")
        self.pasted.insert("1.0", result)
        self.status.set("Text lokal rückübersetzt. Er kann jetzt Originaldaten enthalten.")

    def work(self, kind, task):
        if self.busy:
            return
        self.busy = True
        self.stop.clear()
        for widget in self.widgets:
            widget.state(["disabled"])
        self.cancel_button.state(["!disabled"])

        def run():
            try:
                self.events.put((kind, task()))
            except Exception as error:
                message = str(error) if isinstance(error, WorkError) else f"Verarbeitung fehlgeschlagen ({type(error).__name__})."
                self.events.put(("error", message))

        Thread(target=run, daemon=True).start()

    def inspect(self, destination=None):
        if not self.paths:
            self.status.set("Bitte zuerst Dateien hinzufügen.")
            return
        paths = tuple(self.paths)
        previous = self.documents.copy()
        originals = self.vault.originals.copy()
        formats = (self.format.get(),)
        excluded = self.excluded.copy()

        def task():
            scratch = local_home() / "Arbeit"
            scratch.mkdir(exist_ok=True, parents=True)
            result = {}
            invalidated = set()
            reused = 0
            output, issue = None, ""
            with TemporaryDirectory(dir=scratch, prefix="Rueck-") as work:
                for index, path in enumerate(paths, 1):
                    if self.stop.is_set():
                        break
                    self.events.put(("status", f"Datei {index} von {len(paths)} wird geprüft …"))
                    prior = previous.get(path)
                    if prior and not prior.error:
                        try:
                            unchanged = digest(path) == prior.fingerprint
                        except OSError:
                            unchanged = False
                        if unchanged:
                            reused += 1
                            continue
                        invalidated.add(path)
                    try:
                        doc = inspect_file(
                            path, Path(work), index, originals, self.language,
                            lambda label: self.events.put(("status", f"Datei {index} von {len(paths)} · {label}")),
                            self.stop.is_set, self.intensive
                        )
                        if not self.stop.is_set():
                            result[path] = doc
                    except Exception as error:
                        detail = str(error) if isinstance(error, WorkError) else f"Datei unlesbar ({type(error).__name__})."
                        result[path] = RecoveryFile(path, "", error=detail)
                if destination is not None and not self.stop.is_set():
                    candidates = [result.get(path) or previous.get(path) for path in paths]
                    try:
                        output = restore_batch(
                            candidates, destination, formats, originals, excluded,
                            lambda done, total: self.events.put(("status", f"Datei {done} von {total} gespeichert …")),
                            self.stop.is_set,
                        )
                    except WorkError as error:
                        issue = str(error)
            return result, invalidated, reused, output, issue

        self.status.set("Kennungen werden gelesen …")
        self.work("inspection", task)

    def export(self):
        if not self.paths:
            self.status.set("Bitte zuerst Dateien hinzufügen.")
            return
        directory = filedialog.askdirectory(parent=self.window, title="Lokaler Zielordner für Originaldaten",
                                            initialdir=local_home())
        if directory:
            self.inspect(Path(directory))

    def open_output(self):
        if self.latest and self.latest.is_dir():
            os.startfile(self.latest)

    def poll(self):
        self.poll_timer = None
        try:
            for _ in range(100):
                kind, result = self.events.get_nowait()
                if kind == "status":
                    self.status.set(result)
                    continue
                self.busy = False
                for widget in self.widgets:
                    widget.state(["!disabled"])
                if not self.latest:
                    self.output_button.state(["disabled"])
                self.cancel_button.state(["disabled"])
                if self.closing:
                    self.destroy()
                    return
                if kind == "inspection":
                    checked, invalidated, reused, output, issue = result
                    for path in invalidated:
                        self.documents.pop(path, None)
                    self.documents.update(checked)
                    self.draw_files()
                    errors = sum(bool(doc.error) for doc in checked.values())
                    summary = f"{len(checked) - errors} neu geprüft · {reused} unverändert"
                    if errors:
                        summary += f" · {errors} Lesefehler"
                    if output:
                        self.latest, count = output
                        self.output_button.state(["!disabled"])
                        skipped = len(self.paths) - count - errors
                        summary = f"{count} Dateien gespeichert"
                        if skipped:
                            summary += f" · {skipped} ohne übernommene Kennungen"
                        if errors:
                            summary += f" · {errors} Lesefehler"
                    if self.stop.is_set() and not output:
                        summary = "Verarbeitung angehalten. " + summary
                    elif issue:
                        summary = issue + " " + summary
                    self.status.set(summary)
                else:
                    self.status.set(result)
        except Empty:
            pass
        self.poll_timer = self.window.after(75, self.poll)

    def cancel(self):
        self.stop.set()
        self.status.set("Abbruch vorgemerkt. Laufende Seite wird beendet …")

    def close(self):
        if self.busy:
            self.closing = True
            self.cancel()
        else:
            self.destroy()

    def destroy(self):
        if self.poll_timer is not None:
            self.window.after_cancel(self.poll_timer)
            self.poll_timer = None
        self.window.destroy()
