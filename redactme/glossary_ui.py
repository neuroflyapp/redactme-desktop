"""Verwaltung der Glossare und fallbezogenen Begriffe."""
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import glossary
from .glossary import CASE_ID, MARK, MODES, SUGGEST, Entry, Glossary
from .identifiers import parse_code
from .model import ACTIONS, KEEP, LABELS, WorkError


ACTION_CHOICES = (*[action for action in ACTIONS if action != KEEP], SUGGEST)


class EntryEditor(simpledialog.Dialog):
    def __init__(self, parent, entry=None, title="Glossareintrag"):
        self.entry = entry or Entry("")
        self.result = None
        super().__init__(parent, title=title)

    def body(self, master):
        self.term = tk.StringVar(value=self.entry.term)
        self.variants = tk.StringVar(value="; ".join(self.entry.variants))
        self.mode = tk.StringVar(value=self.entry.mode)
        self.names = {f"{label}  ·  {code}": code for code, label in sorted(LABELS.items(), key=lambda item: item[1])}
        self.category = tk.StringVar(value=next(name for name, code in self.names.items()
                                                if code == self.entry.category))
        self.action = tk.StringVar(value=self.entry.action if self.entry.action in ACTION_CHOICES else ACTIONS[0])
        self.code = tk.StringVar(value=self.entry.code)
        self.case = tk.BooleanVar(value=self.entry.case_sensitive)
        self.note = tk.StringVar(value=self.entry.note)
        rows = (
            ("Begriff", ttk.Entry(master, textvariable=self.term, width=48)),
            ("Varianten", ttk.Entry(master, textvariable=self.variants, width=48)),
            ("Regel", ttk.Combobox(master, textvariable=self.mode, values=MODES, state="readonly", width=46)),
            ("Kategorie", ttk.Combobox(master, textvariable=self.category, values=tuple(self.names),
                                       state="readonly", width=46)),
            ("Aktion", ttk.Combobox(master, textvariable=self.action, values=ACTION_CHOICES, state="readonly",
                                    width=46)),
            ("Feste Kennung", ttk.Entry(master, textvariable=self.code, width=48)),
            ("Notiz", ttk.Entry(master, textvariable=self.note, width=48)),
        )
        for index, (label, widget) in enumerate(rows):
            ttk.Label(master, text=label).grid(row=index, column=0, sticky="w", padx=(0, 8), pady=3)
            widget.grid(row=index, column=1, sticky="ew", pady=3)
        ttk.Checkbutton(master, text="Gross- und Kleinschreibung beachten", variable=self.case).grid(
            row=len(rows), column=1, sticky="w", pady=3)
        ttk.Label(master, wraplength=420, foreground="#537079", text=(
            "Kennzeichnen: Der Begriff wird in jedem Fall mit dieser Aktion markiert. Varianten (durch Semikolon "
            "getrennt) erhalten dieselbe Kennung. Ausnehmen: Der Begriff wird nie vorgeschlagen. Eine feste "
            "Kennung wie PERSON_100 gilt in jedem Fall, in dem sie noch frei ist.")).grid(
            row=len(rows) + 1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        return rows[0][1]

    def validate(self):
        if not " ".join(self.term.get().split()):
            messagebox.showwarning("Glossar", "Bitte einen Begriff eingeben.", parent=self)
            return False
        if self.code.get().strip():
            try:
                code = parse_code(self.code.get())
            except WorkError as error:
                messagebox.showwarning("Glossar", str(error), parent=self)
                return False
            if code.rpartition("_")[0] != self.names[self.category.get()]:
                messagebox.showwarning("Glossar", "Die feste Kennung muss zur gewählten Kategorie passen.", parent=self)
                return False
        return True

    def apply(self):
        code = parse_code(self.code.get()) if self.code.get().strip() else ""
        self.result = Entry(
            " ".join(self.term.get().split()), self.mode.get(), self.names[self.category.get()], self.action.get(),
            [" ".join(part.split()) for part in self.variants.get().split(";") if part.strip()], code,
            self.case.get(), self.note.get().strip(),
        )


class GlossaryDialog:
    """Glossare bearbeiten. ``on_apply(case_entries, active_ids)`` übernimmt die Auswahl in den Fall."""

    def __init__(self, owner, case_entries, active, on_apply, focus=None):
        self.owner = owner
        self.case = Glossary(CASE_ID, "Dieser Fall", [Entry(**vars(entry)) for entry in case_entries], False)
        self.glossaries = glossary.list_glossaries()
        self.active = set(active) if active is not None else {item.identifier for item in self.glossaries
                                                                if item.automatic}
        self.on_apply = on_apply
        self.window = tk.Toplevel(owner)
        self.window.title("RedactMe · Glossare")
        self.window.geometry("1080x620")
        self.window.minsize(820, 480)
        self.window.transient(owner)
        self.window.grab_set()
        self.make_ui()
        self.draw_lists(focus or CASE_ID)

    # -- Aufbau ----------------------------------------------------------

    def make_ui(self):
        frame = ttk.Frame(self.window, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Glossare", font=("Segoe UI Semibold", 17)).pack(anchor="w")
        ttk.Label(frame, wraplength=980, text=(
            "Begriffe aus aktiven Glossaren werden in diesem Fall verbindlich gekennzeichnet oder von Vorschlägen "
            "ausgenommen. Glossare gelten für künftige Fälle und sind mit deinem Windows-Konto verschlüsselt. "
            "«Dieser Fall» wird in der Fallakte gespeichert.")).pack(anchor="w", pady=(3, 9))
        pane = ttk.Panedwindow(frame, orient="horizontal")
        pane.pack(fill="both", expand=True)
        left = ttk.Frame(pane, padding=(0, 0, 9, 0), width=300)
        right = ttk.Frame(pane)
        pane.add(left, weight=1)
        pane.add(right, weight=3)
        self.lists = ttk.Treeview(left, columns=("active", "count"), show="tree headings", selectmode="browse",
                                  height=12)
        self.lists.heading("#0", text="Glossar")
        self.lists.heading("active", text="Im Fall")
        self.lists.heading("count", text="Begriffe")
        self.lists.column("#0", width=170)
        self.lists.column("active", width=60, anchor="center")
        self.lists.column("count", width=60, anchor="e")
        self.lists.pack(fill="both", expand=True)
        self.lists.bind("<<TreeviewSelect>>", lambda _: self.draw_entries())
        self.lists.bind("<Double-1>", lambda _: self.toggle_active())
        bar = ttk.Frame(left)
        bar.pack(fill="x", pady=(6, 0))
        for text, command in (("Neu", self.new_glossary), ("Umbenennen", self.rename),
                              ("Im Fall an/aus", self.toggle_active), ("Löschen", self.delete_glossary)):
            ttk.Button(bar, text=text, command=command).pack(side="left", padx=(0, 4))
        bar2 = ttk.Frame(left)
        bar2.pack(fill="x", pady=(4, 0))
        self.automatic = tk.BooleanVar()
        ttk.Checkbutton(bar2, text="Automatisch in neuen Fällen", variable=self.automatic,
                        command=self.toggle_automatic).pack(side="left")
        bar3 = ttk.Frame(left)
        bar3.pack(fill="x", pady=(4, 0))
        ttk.Button(bar3, text="Importieren …", command=self.import_glossary).pack(side="left", padx=(0, 4))
        ttk.Button(bar3, text="Exportieren …", command=self.export_glossary).pack(side="left")
        columns = (("term", "Begriff", 200), ("mode", "Regel", 100), ("category", "Kategorie", 120),
                   ("action", "Aktion", 110), ("code", "Kennung", 95), ("variants", "Varianten", 200))
        self.entries = ttk.Treeview(right, columns=[name for name, _, _ in columns], show="headings",
                                    selectmode="extended")
        for name, heading, width in columns:
            self.entries.heading(name, text=heading)
            self.entries.column(name, width=width, stretch=name in ("term", "variants"))
        scroll = ttk.Scrollbar(right, orient="vertical", command=self.entries.yview)
        self.entries.configure(yscrollcommand=scroll.set)
        self.entries.bind("<Double-1>", lambda _: self.edit_entry())
        self.entries.bind("<Delete>", lambda _: self.remove_entries())
        body = ttk.Frame(right)
        body.pack(fill="both", expand=True)
        scroll.pack(in_=body, side="right", fill="y")
        self.entries.pack(in_=body, side="left", fill="both", expand=True)
        row = ttk.Frame(right)
        row.pack(fill="x", pady=(6, 0))
        ttk.Button(row, text="Begriff hinzufügen", command=self.add_entry).pack(side="left")
        ttk.Button(row, text="Bearbeiten", command=self.edit_entry).pack(side="left", padx=4)
        ttk.Button(row, text="Entfernen", command=self.remove_entries).pack(side="left")
        ttk.Button(row, text="In anderes Glossar kopieren …", command=self.copy_entries).pack(side="left", padx=4)
        footer = ttk.Frame(frame)
        footer.pack(fill="x", pady=(10, 0))
        ttk.Button(footer, text="Übernehmen und auf den Fall anwenden", style="Primary.TButton",
                   command=self.apply).pack(side="right")
        ttk.Button(footer, text="Schliessen", command=self.close).pack(side="right", padx=6)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _: self.close())

    def all_glossaries(self):
        return [self.case, *self.glossaries]

    def selected(self):
        chosen = self.lists.selection()
        identifier = chosen[0] if chosen else CASE_ID
        return next((item for item in self.all_glossaries() if item.identifier == identifier), self.case)

    def draw_lists(self, focus=None):
        focus = focus or self.selected().identifier
        self.lists.delete(*self.lists.get_children())
        for item in self.all_glossaries():
            active = "✓" if item.identifier == CASE_ID or item.identifier in self.active else ""
            self.lists.insert("", "end", item.identifier, text=item.name, values=(active, len(item.entries)))
        if focus in self.lists.get_children():
            self.lists.selection_set(focus)
        self.draw_entries()

    def draw_entries(self):
        current = self.selected()
        self.automatic.set(current.automatic)
        self.entries.delete(*self.entries.get_children())
        for index, entry in enumerate(current.entries):
            self.entries.insert("", "end", str(index), values=(
                entry.term, entry.mode, LABELS.get(entry.category, entry.category),
                entry.action if entry.mode == MARK else "–", entry.code or "", "; ".join(entry.variants)))

    def persist(self, item):
        if item.identifier != CASE_ID:
            try:
                glossary.save(item)
            except (OSError, WorkError) as error:
                messagebox.showwarning("Glossar", str(error) if isinstance(error, WorkError) else
                                       "Das Glossar konnte nicht gespeichert werden.", parent=self.window)

    # -- Glossare --------------------------------------------------------

    def new_glossary(self):
        name = simpledialog.askstring("Neues Glossar", "Name, etwa Mandant, Projekt oder Rechtsgebiet",
                                      parent=self.window)
        if name and name.strip():
            item = Glossary("", name.strip(), [], True)
            self.persist(item)
            self.glossaries.append(item)
            self.active.add(item.identifier)
            self.draw_lists(item.identifier)

    def rename(self):
        item = self.selected()
        if item.identifier == CASE_ID:
            return
        name = simpledialog.askstring("Glossar umbenennen", "Neuer Name", initialvalue=item.name, parent=self.window)
        if name and name.strip():
            item.name = name.strip()
            self.persist(item)
            self.draw_lists(item.identifier)

    def toggle_active(self):
        item = self.selected()
        if item.identifier == CASE_ID:
            return
        self.active.symmetric_difference_update({item.identifier})
        self.draw_lists(item.identifier)

    def toggle_automatic(self):
        item = self.selected()
        if item.identifier == CASE_ID:
            self.automatic.set(False)
            return
        item.automatic = self.automatic.get()
        self.persist(item)

    def delete_glossary(self):
        item = self.selected()
        if item.identifier == CASE_ID:
            return
        if messagebox.askyesno("Glossar löschen", f"Glossar «{item.name}» mit {len(item.entries)} Begriffen "
                               "endgültig löschen? Das lässt sich nicht rückgängig machen.", parent=self.window):
            glossary.delete(item)
            self.glossaries.remove(item)
            self.active.discard(item.identifier)
            self.draw_lists(CASE_ID)

    def import_glossary(self):
        path = filedialog.askopenfilename(parent=self.window, title="Glossar importieren", filetypes=[
            ("Glossare", "*.json *.csv *.txt"), ("Alle Dateien", "*.*")])
        if not path:
            return
        try:
            imported = glossary.import_file(path)
        except (OSError, WorkError, ValueError) as error:
            messagebox.showwarning("Glossar", str(error) if isinstance(error, WorkError) else
                                   "Die Datei konnte nicht gelesen werden.", parent=self.window)
            return
        target = self.selected()
        if target.identifier != CASE_ID and messagebox.askyesno(
                "Glossar importieren", f"{len(imported.entries)} Begriffe in «{target.name}» übernehmen?\n\n"
                "Mit Nein entsteht ein neues Glossar.", parent=self.window):
            target.entries.extend(imported.entries)
            self.persist(target)
            self.draw_lists(target.identifier)
            return
        if target.identifier == CASE_ID and messagebox.askyesno(
                "Glossar importieren", f"{len(imported.entries)} Begriffe nur für diesen Fall übernehmen?\n\n"
                "Mit Nein entsteht ein neues Glossar für künftige Fälle.", parent=self.window):
            self.case.entries.extend(imported.entries)
            self.draw_lists(CASE_ID)
            return
        imported.automatic = True
        self.persist(imported)
        self.glossaries.append(imported)
        self.active.add(imported.identifier)
        self.draw_lists(imported.identifier)

    def export_glossary(self):
        item = self.selected()
        if not messagebox.askyesno("Glossar exportieren", "Die exportierte Datei ist nicht verschlüsselt und kann "
                                   "vertrauliche Namen enthalten. Fortfahren?", parent=self.window):
            return
        path = filedialog.asksaveasfilename(parent=self.window, title="Glossar exportieren",
                                            defaultextension=".json", initialfile=item.name,
                                            filetypes=[("JSON", "*.json"), ("CSV für Excel", "*.csv")])
        if path:
            try:
                glossary.export_file(item, path)
            except OSError:
                messagebox.showwarning("Glossar", "Die Datei konnte nicht geschrieben werden.", parent=self.window)

    # -- Einträge --------------------------------------------------------

    def chosen_entries(self):
        current = self.selected()
        return current, [int(row) for row in self.entries.selection()]

    def add_entry(self, entry=None):
        current = self.selected()
        editor = EntryEditor(self.window, entry, "Begriff hinzufügen")
        if editor.result:
            current.entries.append(editor.result)
            self.persist(current)
            self.draw_lists(current.identifier)

    def edit_entry(self):
        current, rows = self.chosen_entries()
        if not rows:
            return
        editor = EntryEditor(self.window, current.entries[rows[0]], "Glossareintrag bearbeiten")
        if editor.result:
            current.entries[rows[0]] = editor.result
            self.persist(current)
            self.draw_lists(current.identifier)

    def remove_entries(self):
        current, rows = self.chosen_entries()
        if rows and messagebox.askyesno("Glossar", f"{len(rows)} Begriffe entfernen?", parent=self.window):
            for index in sorted(rows, reverse=True):
                current.entries.pop(index)
            self.persist(current)
            self.draw_lists(current.identifier)

    def copy_entries(self):
        current, rows = self.chosen_entries()
        targets = [item for item in self.all_glossaries() if item is not current]
        if not rows or not targets:
            return
        names = {item.name: item for item in targets}
        choice = ChoiceDialog(self.window, "Begriffe kopieren", "Zielglossar", tuple(names))
        if choice.result:
            target = names[choice.result]
            target.entries.extend(Entry(**vars(current.entries[index])) for index in rows)
            self.persist(target)
            self.draw_lists(target.identifier)

    def apply(self):
        self.on_apply([Entry(**vars(entry)) for entry in self.case.entries], set(self.active))
        self.close()

    def close(self):
        self.window.grab_release()
        self.window.destroy()


class ChoiceDialog(simpledialog.Dialog):
    def __init__(self, parent, title, label, options, initial=None):
        self.label, self.options, self.initial = label, options, initial
        self.result = None
        super().__init__(parent, title=title)

    def body(self, master):
        ttk.Label(master, text=self.label).pack(anchor="w", pady=(4, 4))
        self.menu = ttk.Combobox(master, state="readonly", values=self.options, width=48)
        self.menu.pack(fill="x")
        self.menu.set(self.initial if self.initial in self.options else self.options[0])
        return self.menu

    def apply(self):
        self.result = self.menu.get()


def quick_add(owner, term, category, mode, action):
    """Nimmt einen Begriff aus der Prüfung in ein Glossar auf. Rückgabe: Kennung des Glossars oder CASE_ID."""
    glossaries = glossary.list_glossaries()
    options = ["Dieser Fall", *[item.name for item in glossaries], "Neues Glossar …"]
    choice = ChoiceDialog(owner, "In Glossar aufnehmen",
                          f"«{term}» · {'immer kennzeichnen' if mode == MARK else 'nie vorschlagen'}", tuple(options))
    if not choice.result:
        return None
    entry = Entry(term, mode, category, action if mode == MARK else SUGGEST)
    if choice.result == "Dieser Fall":
        return CASE_ID, entry
    if choice.result == "Neues Glossar …":
        name = simpledialog.askstring("Neues Glossar", "Name des Glossars", parent=owner)
        if not name or not name.strip():
            return None
        target = Glossary("", name.strip(), [], True)
    else:
        target = next(item for item in glossaries if item.name == choice.result)
    target.entries.append(entry)
    glossary.save(target)
    return target.identifier, entry
