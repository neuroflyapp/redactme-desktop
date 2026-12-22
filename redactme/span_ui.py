import tkinter as tk
from tkinter import messagebox, simpledialog, ttk


class SpanEditor(simpledialog.Dialog):
    def __init__(self, parent, text, start, end):
        self.offset = max(0, start - 85)
        self.fragment = text[self.offset:min(len(text), end + 85)]
        self.span = start - self.offset, end - self.offset
        super().__init__(parent, title="Grenzen der Fundstelle")

    def body(self, parent):
        ttk.Label(parent, text="Markierung ziehen oder die Grenzen zeichenweise anpassen.",
                  wraplength=520).pack(anchor="w", padx=8, pady=(5, 7))
        self.preview = tk.Text(parent, width=58, height=7, wrap="word", padx=8, pady=7,
                               font=("Segoe UI", 11), selectbackground="#f5c8bd",
                               selectforeground="#172932", exportselection=False)
        self.preview.pack(fill="both", expand=True, padx=8)
        self.preview.insert("1.0", self.fragment)
        self.preview.configure(state="disabled")
        self.mark(*self.span)
        bar = ttk.Frame(parent, padding=(8, 7, 8, 2))
        bar.pack(fill="x")
        controls = (
            ("Links erweitern", -1, 0), ("Links kürzen", 1, 0),
            ("Rechts kürzen", 0, -1), ("Rechts erweitern", 0, 1),
        )
        for label, left, right in controls:
            ttk.Button(bar, text=label, command=lambda l=left, r=right: self.adjust(l, r)).pack(side="left", padx=2)
        return self.preview

    def index(self, offset):
        units = int(self.preview.tk.call("string", "length", self.fragment[:offset]))
        return f"1.0 + {units} chars"

    def mark(self, start, end):
        self.preview.tag_remove("sel", "1.0", "end")
        self.preview.tag_add("sel", self.index(start), self.index(end))
        self.preview.see(self.index(start))
        self.span = start, end

    def selection(self):
        if self.preview.tag_ranges("sel"):
            return tuple(len(self.preview.get("1.0", f"sel.{edge}")) for edge in ("first", "last"))
        return None

    def adjust(self, left, right):
        start, end = self.selection() or self.span
        start = max(0, min(end - 1, start + left))
        end = min(len(self.fragment), max(start + 1, end + right))
        self.mark(start, end)

    def validate(self):
        selected = self.selection()
        if not selected or not self.fragment[selected[0]:selected[1]].strip():
            messagebox.showwarning("Grenzen der Fundstelle", "Bitte mindestens ein sichtbares Zeichen markieren.",
                                   parent=self)
            return False
        self.span = selected
        return True

    def apply(self):
        self.result = self.span[0] + self.offset, self.span[1] + self.offset

