from collections import OrderedDict
from dataclasses import asdict, replace
import os
from pathlib import Path
import re
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageTk
from tkinterdnd2 import TkinterDnD

from . import casefile, glossary
from .analysis import merge_suggestions, scan_batch, snapshot
from .detect import EXTENDED, PERSONAL, Detector, find_repetitions
from .documents import page_image
from .drop import register_drop, supported_paths
from .export import ORIGINAL_FORMAT, burn, export_case, plan
from .glossary import CASE_ID, EXCLUDE, MARK, SUGGEST, Entry
from .glossary_ui import GlossaryDialog, quick_add
from .identifiers import IdentifierDraft, assignment_key, family_of, suggest_aliases
from .model import (ACTIONS, BLACK, KEEP, LABELS, PSEUDONYM, REMOVE, SIGNATURE_KEY, SUFFIXES, Box, Hit, WorkError,
                    normalize)
from .recovery_ui import RecoveryDialog
from .span_ui import SpanEditor
from .tutorial import seen as tutorial_seen, show as show_tutorial
from .vault import Vault, local_home


INK = "#172932"
MUTED = "#537079"
PAPER = "#f3f6f5"
WHITE = "#ffffff"
GREEN = "#176451"
BRIGHT = "#c4f1d8"
AMBER = "#9a4e15"
LANGUAGES = {"Deutsch und Englisch": "auto", "Deutsch": "de", "Englisch": "en"}
SCOPES = {"Personendaten und schützenswerte Angaben": PERSONAL,
          "Zusätzlich Gerichte, Behörden und Orte": EXTENDED}
MASK_KEY = ("MASKE", "manuelle bereiche")
REGION_KEYS = (SIGNATURE_KEY, MASK_KEY)
# Kategorien, die beim Markieren einer Textauswahl angeboten werden.
SELECTION_CATEGORIES = ("PERSON", "FIRMA", "ORG", "ADRESSE", "ORT", "EMAIL", "TEL", "DATUM", "AKTE", "ID", "IBAN",
                        "KONTO", "GESUNDHEIT", "FINANZEN", "BEGRIFF")


class App:
    def __init__(self, root):
        self.root = root
        root.title("RedactMe · Lokale Aktenprüfung")
        width = min(1440, root.winfo_screenwidth() - 100)
        height = min(900, root.winfo_screenheight() - 110)
        root.geometry(f"{width}x{height}")
        root.minsize(1000, 640)
        root.configure(background=PAPER)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.sources = []
        self.documents = []
        self.actions = {}
        self.manual_terms = []
        self.case_glossary = []
        self.active_glossaries = None
        self.glossary_cache = None
        self.rules = None
        self.separated = set()
        self.alias_of = {}
        self.inherited = {}
        self.alias_hints = {}
        self.vault = None
        self.draft = IdentifierDraft()
        self.detector = None
        self.current = None
        self.image = None
        self.image_key = None
        self.picture = None
        self.page_images = OrderedDict()
        self.canvas_raster = None
        self.canvas_source = None
        self.drawn_overlays = None
        self.uncertain_word = None
        self.preview_plan_page = None
        self.preview_plan_masks = ()
        self.preview_text = None
        self.preview_tags = None
        self.canvas_timer = None
        self.image_origin = (0, 0)
        self.display_size = (0, 0)
        self.drag = None
        self.drag_shape = None
        self.latest_export = None
        self.exported = set()
        self.dirty = False
        self.page_rows = {}
        self.page_lookup = {}
        self.doc_rows = {}
        self.group_rows = {}
        self.rows_by_group = {}
        self.drawn_groups = {}
        self.search_timer = None
        self.groups = {}
        self.linked = {}
        self.group_jump = None
        self.analysis_options = None
        self.preview_overlays = []
        self.effective_codes = {}
        self.context_popup = None
        self.counter = 0
        self.busy = False
        self.job_kind = None
        self.closing = False
        self.cancelled = Event()
        self.events = Queue(maxsize=1000)
        self.controls = []
        self.review_controls = set()
        self.temporary = None
        self.status = tk.StringVar(value="Dateien zum Fall hinzufügen.")
        self.summary = tk.StringVar(value="0 Dateien")
        self.progress_text = tk.StringVar()
        self.analysis_text = tk.StringVar()
        self.case_name = tk.StringVar(value="Falltresor geschlossen")
        self.page_title = tk.StringVar(value="Seitenprüfung")
        self.page_note = tk.StringVar()
        self.group_info = tk.StringVar(value="Treffer auswählen, um zur Fundstelle zu springen.")
        self.group_context = tk.StringVar()
        self.review_filter = tk.StringVar(value="Alle Vorschläge")
        self.default = tk.StringVar(value=PSEUDONYM)
        self.language = tk.StringVar(value=next(iter(LANGUAGES)))
        self.scope = tk.StringVar(value=next(iter(SCOPES)))
        self.region_groups = {}
        self.region_jump = None
        self.focused_region = None
        self.progress_history = []
        self.click_start = None
        self.extra_ocr = tk.BooleanVar()
        self.only_page = tk.BooleanVar()
        self.only_new = tk.BooleanVar()
        self.show_clean = tk.BooleanVar()
        self.zoom = tk.IntVar(value=100)
        self.keep_images = tk.BooleanVar(value=True)
        self.format_vars = {name: tk.BooleanVar(value=name == ORIGINAL_FORMAT)
                            for name in (ORIGINAL_FORMAT, "PDF", "Word", "Text")}
        for variable in (self.language, self.scope, self.extra_ocr, self.keep_images, *self.format_vars.values()):
            variable.trace_add("write", lambda *_: self.mark_case_dirty())
        self.make_style()
        self.build()
        register_drop(self.root, self.accept_paths)
        self.connect_keys()
        self.poll_timer = self.root.after(80, self.poll)

    def make_style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=PAPER, foreground=INK)
        style.configure("Panel.TFrame", background=WHITE)
        style.configure("Panel.TLabel", background=WHITE)
        style.configure("Section.TLabel", font=("Segoe UI Semibold", 12), background=WHITE)
        style.configure("Muted.TLabel", foreground=MUTED, background=WHITE)
        style.configure("Warning.TLabel", foreground=AMBER, background=WHITE)
        style.configure("TButton", padding=(6, 4), width=0, relief="flat", borderwidth=1)
        style.map("TButton", background=[("active", "#e3edeb")], foreground=[("disabled", "#7b8c91")])
        style.configure("Primary.TButton", background=GREEN, foreground=WHITE)
        style.map("Primary.TButton", background=[("active", "#124c3e"), ("disabled", "#e5eeeb")],
                  foreground=[("active", WHITE), ("disabled", "#738783")])
        style.configure("Treeview", background=WHITE, fieldbackground=WHITE, rowheight=28, borderwidth=0)
        style.configure("Treeview.Heading", background="#e9efed", foreground=INK, padding=(7, 6),
                        font=("Segoe UI Semibold", 9))
        style.map("Treeview", background=[("selected", "#d7ede5")], foreground=[("selected", INK)])
        style.configure("TNotebook", borderwidth=0)
        style.configure("TNotebook.Tab", padding=(13, 6))
        style.configure("TProgressbar", troughcolor="#e5edeb", background=GREEN, thickness=5)

    def mark_case_dirty(self):
        if self.vault or self.sources:
            self.dirty = True

    def button(self, parent, text, command, primary=False, tracked=True, during_analysis=False):
        widget = ttk.Button(parent, text=text, command=command, style="Primary.TButton" if primary else "TButton")
        if tracked:
            self.controls.append(widget)
            if during_analysis:
                self.review_controls.add(widget)
        return widget

    def build(self):
        header = tk.Frame(self.root, background=INK, padx=18, pady=7)
        header.pack(fill="x")
        tk.Label(header, text="RedactMe", font=("Segoe UI Semibold", 22), background=INK, foreground=WHITE).pack(side="left")
        tk.Label(header, text="Lokale Aktenprüfung", font=("Segoe UI", 12), background=INK,
                 foreground="#cbdcdd").pack(side="left", padx=14)
        tk.Label(header, textvariable=self.case_name, background=INK, foreground=BRIGHT,
                 font=("Segoe UI", 10)).pack(side="right")

        toolbar = ttk.Frame(self.root, padding=(13, 6))
        toolbar.pack(fill="x")
        self.button(toolbar, "Dateien hinzufügen", self.add, during_analysis=True).pack(side="left", padx=(0, 5))
        self.button(toolbar, "Analysieren", self.analyze, primary=True).pack(side="left", padx=(0, 10))
        self.button(toolbar, "Fall öffnen", self.load_vault).pack(side="left", padx=(0, 5))
        self.button(toolbar, "Fall speichern", self.save_case).pack(side="left", padx=(0, 5))
        self.button(toolbar, "Rückübersetzen", self.restore_window).pack(side="left", padx=(5, 5))
        self.button(toolbar, "Glossare", self.open_glossary).pack(side="left")
        self.button(toolbar, "Fall leeren", self.reset).pack(side="right")
        self.button(toolbar, "Anleitung · F1", lambda: show_tutorial(self.root), during_analysis=True).pack(side="right", padx=(0, 6))

        pane = ttk.Panedwindow(self.root, orient="horizontal")
        left = ttk.Frame(pane, style="Panel.TFrame", padding=7, width=235)
        middle = ttk.Frame(pane, style="Panel.TFrame", padding=7, width=430)
        right = ttk.Frame(pane, style="Panel.TFrame", padding=7, width=355)
        pane.add(left, weight=1)
        pane.add(middle, weight=4)
        pane.add(right, weight=2)
        self.build_files(left)
        self.build_preview(middle)
        self.build_groups(right)

        footer = ttk.Frame(self.root, padding=(13, 4, 13, 10))
        footer.pack(fill="x", side="bottom")
        output = ttk.Menubutton(footer, text="Ausgabeoptionen")
        output_menu = tk.Menu(output, tearoff=False)
        for name, variable in self.format_vars.items():
            label = "Ursprünglicher Dateiname und Format" if name == ORIGINAL_FORMAT else f"{name} (neutrale Namen)"
            output_menu.add_checkbutton(label=label, variable=variable)
        output_menu.add_separator()
        output_menu.add_checkbutton(label="Abbildungen in Word behalten", variable=self.keep_images)
        output["menu"] = output_menu
        output.pack(side="left")
        self.controls.append(output)
        ttk.Label(footer, text="Standard").pack(side="left", padx=(9, 5))
        change_default = ttk.Menubutton(footer, textvariable=self.default)
        menu = tk.Menu(change_default, tearoff=False)
        for value in ACTIONS[:-1]:
            menu.add_radiobutton(label=value, variable=self.default, value=value, command=self.default_changed)
        change_default["menu"] = menu
        change_default.pack(side="left")
        self.controls.append(change_default)
        check = ttk.Checkbutton(footer, text="Nur neue Dateien", variable=self.only_new)
        check.pack(side="left", padx=(9, 0))
        self.controls.append(check)
        self.button(footer, "Exportieren", self.export, primary=True).pack(side="right")
        self.button(footer, "Export öffnen", self.open_export).pack(side="right", padx=5)
        self.button(footer, "Exporttext kopieren", self.copy_text).pack(side="right")

        status_bar = ttk.Frame(self.root, padding=(13, 0, 13, 8))
        status_bar.pack(fill="x", side="bottom")
        status_label = ttk.Label(status_bar, textvariable=self.status, foreground=MUTED)
        self.stop_button = self.button(status_bar, "Abbrechen", self.cancel, tracked=False)
        self.stop_button.pack(side="right")
        self.stop_button.state(["disabled"])
        self.progress = ttk.Progressbar(status_bar, mode="determinate", maximum=1, length=155)
        self.progress.pack(side="right", padx=8)
        ttk.Label(status_bar, textvariable=self.progress_text, foreground=MUTED).pack(side="right")
        status_label.pack(side="left", fill="x", expand=True)
        self.analysis_line = ttk.Label(self.root, textvariable=self.analysis_text, foreground=MUTED)
        self.status_bar = status_bar
        pane.pack(fill="both", expand=True, padx=13, pady=(0, 7))

    def build_files(self, parent):
        ttk.Label(parent, text="Fallakte", style="Section.TLabel").pack(anchor="w")
        ttk.Label(parent, textvariable=self.summary, style="Muted.TLabel", wraplength=240).pack(anchor="w", pady=(3, 7))
        language_box = ttk.Combobox(parent, textvariable=self.language, values=tuple(LANGUAGES),
                                    state="readonly", width=20)
        language_box.pack(fill="x")
        self.controls.append(language_box)
        scope_box = ttk.Combobox(parent, textvariable=self.scope, values=tuple(SCOPES), state="readonly", width=20)
        scope_box.pack(fill="x", pady=(4, 0))
        self.controls.append(scope_box)
        check = ttk.Checkbutton(parent, text="Intensive OCR auf allen Seiten", variable=self.extra_ocr)
        check.pack(anchor="w", pady=(3, 8))
        self.controls.append(check)
        body = ttk.Frame(parent, style="Panel.TFrame")
        body.pack(fill="both", expand=True)
        self.file_tree = ttk.Treeview(body, height=3, show="tree", selectmode="browse")
        self.file_tree.column("#0", width=205, minwidth=125)
        self.file_tree.tag_configure("warning", foreground=AMBER)
        self.file_tree.tag_configure("done", foreground=GREEN)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.file_tree.yview)
        self.file_tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.file_tree.pack(side="left", fill="both", expand=True)
        self.file_tree.bind("<<TreeviewSelect>>", self.select_page)
        self.file_tree.bind("<Delete>", lambda _: self.shortcut(self.remove, during_analysis=False))
        self.file_tree.bind("<Button-3>", self.file_context)
        self.guide_button = self.button(parent, "Dateien hinzufügen", self.guided_review, primary=True)
        self.guide_button.pack(fill="x", pady=(7, 3))
        self.button(parent, "Nächste Prüfseite", self.next_review, during_analysis=True).pack(fill="x", pady=(0, 3))
        self.button(parent, "Datei aus Fall entfernen", self.remove).pack(fill="x")

    def build_preview(self, parent):
        ttk.Label(parent, textvariable=self.page_title, style="Section.TLabel").pack(anchor="w")
        ttk.Label(parent, textvariable=self.page_note, style="Warning.TLabel", wraplength=480).pack(anchor="w", pady=(3, 7))
        self.tabs = ttk.Notebook(parent, height=100, width=150)
        self.tabs.pack(fill="both", expand=True)
        image_panel = ttk.Frame(self.tabs, style="Panel.TFrame")
        text_panel = ttk.Frame(self.tabs, style="Panel.TFrame")
        self.tabs.add(image_panel, text="Originalseite")
        self.tabs.add(text_panel, text="Lesetext")
        self.canvas = tk.Canvas(image_panel, bg="#dfe8e7", bd=0, highlightthickness=0)
        scroll_y = ttk.Scrollbar(image_panel, orient="vertical", command=self.canvas.yview)
        scroll_x = ttk.Scrollbar(image_panel, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        image_panel.rowconfigure(0, weight=1)
        image_panel.columnconfigure(0, weight=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        self.canvas.bind("<Configure>", self.queue_canvas)
        self.canvas.bind("<MouseWheel>", lambda event: self.canvas.yview_scroll(-int(event.delta / 120) * 3, "units"))
        self.canvas.bind("<ButtonPress-1>", self.start_drag)
        self.canvas.bind("<B1-Motion>", self.during_drag)
        self.canvas.bind("<ButtonRelease-1>", self.end_drag)
        self.canvas.bind("<Button-3>", self.canvas_context)
        self.canvas.bind("<Motion>", self.canvas_hover)
        self.canvas.bind("<Delete>", lambda _: self.shortcut(self.undo_mask))
        self.canvas.bind("<BackSpace>", lambda _: self.shortcut(self.undo_mask))
        self.canvas.bind("<Left>", lambda _: self.shortcut(lambda: self.step_page(-1)))
        self.canvas.bind("<Right>", lambda _: self.shortcut(lambda: self.step_page(1)))
        self.text = tk.Text(text_panel, wrap="word", bg=WHITE, fg=INK, padx=12, pady=10, borderwidth=0,
                            highlightthickness=0, font=("Segoe UI", 11), state="disabled", exportselection=False)
        text_scroll = ttk.Scrollbar(text_panel, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=text_scroll.set)
        self.text.tag_configure("hit", background="#f8e4a9", foreground=INK)
        self.text.tag_configure("selected_hit", background="#b6ecda", foreground=INK)
        self.text.bind("<<Copy>>", lambda _: "break")
        self.text.bind("<Button-3>", self.text_context)
        text_scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        preview_bar = ttk.Frame(parent, style="Panel.TFrame")
        preview_bar.pack(fill="x", pady=(7, 0))
        check = ttk.Checkbutton(preview_bar, text="Exportvorschau", variable=self.show_clean,
                                command=self.refresh_preview)
        check.pack(side="left")
        self.controls.append(check)
        self.review_controls.add(check)
        self.button(preview_bar, "−", lambda: self.change_zoom(-25), during_analysis=True).pack(side="left", padx=(5, 0))
        self.button(preview_bar, "+", lambda: self.change_zoom(25), during_analysis=True).pack(side="left")
        self.ocr_button = self.button(preview_bar, "OCR-Zweifel", self.jump_uncertain, tracked=False)
        self.ocr_button.pack(side="left", padx=(5, 0))
        self.ocr_button.state(["disabled"])
        self.button(preview_bar, "›", lambda: self.step_page(1), during_analysis=True).pack(side="right")
        self.button(preview_bar, "‹", lambda: self.step_page(-1), during_analysis=True).pack(side="right")
        mask_bar = ttk.Frame(parent, style="Panel.TFrame")
        mask_bar.pack(fill="x", pady=(6, 0))
        self.button(mask_bar, "Maske zurück", self.undo_mask, during_analysis=True).pack(side="left")
        self.button(mask_bar, "Auswahl markieren", self.add_text_mask, during_analysis=True).pack(side="left", padx=(4, 0))
        self.button(mask_bar, "Seite schwärzen", self.mask_page, during_analysis=True).pack(side="left", padx=4)
        self.button(parent, "Seite geprüft · weiter", self.approve, primary=True, during_analysis=True).pack(fill="x", pady=(4, 0))

    def build_groups(self, parent):
        self.review_heading = tk.StringVar(value="Änderungsvorschläge")
        ttk.Label(parent, textvariable=self.review_heading, style="Section.TLabel").pack(anchor="w")
        search = tk.StringVar()
        self.search = search
        search.trace_add("write", lambda *_: self.queue_group_search())
        search_row = ttk.Frame(parent, style="Panel.TFrame")
        search_row.pack(fill="x", pady=4)
        ttk.Label(search_row, text="Suche", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        ttk.Entry(search_row, textvariable=search).pack(side="left", fill="x", expand=True)
        filters = ttk.Frame(parent, style="Panel.TFrame")
        filters.pack(fill="x", pady=(0, 5))
        filter_menu = ttk.Combobox(filters, width=13, state="readonly", textvariable=self.review_filter,
                                  values=("Alle Vorschläge", "Offen", "Konflikte", "Angenommen", "Abgelehnt",
                                          "Glossar", "Varianten"))
        filter_menu.pack(side="left", fill="x", expand=True)
        filter_menu.bind("<<ComboboxSelected>>", lambda _: self.draw_groups())
        self.controls.append(filter_menu)
        self.review_controls.add(filter_menu)
        check = ttk.Checkbutton(filters, text="Nur diese Seite", variable=self.only_page, command=self.draw_groups)
        check.pack(side="left", padx=(5, 0))
        self.controls.append(check)
        self.review_controls.add(check)
        body = ttk.Frame(parent, style="Panel.TFrame")
        body.pack(fill="both", expand=True)
        self.group_tree = ttk.Treeview(body, height=2, columns=("value", "action", "code"), show="headings", selectmode="browse")
        self.group_tree.heading("value", text="Fundstelle")
        self.group_tree.heading("action", text="Prüfung")
        self.group_tree.heading("code", text="Kennung")
        self.group_tree.column("value", minwidth=85, width=135)
        self.group_tree.column("action", minwidth=65, width=79, stretch=False)
        self.group_tree.column("code", minwidth=95, width=115, stretch=False)
        self.group_tree.tag_configure("linked", foreground=GREEN)
        self.group_tree.tag_configure("keep", foreground=MUTED)
        self.group_tree.tag_configure("conflict", foreground=AMBER)
        self.group_tree.bind("<Double-1>", lambda _: self.jump_group())
        self.group_tree.bind("<Return>", lambda _: self.shortcut(self.jump_group))
        self.group_tree.bind("<Control-l>", lambda _: self.shortcut(self.link_code))
        self.group_tree.bind("<Delete>", lambda _: self.shortcut(self.remove_group_value))
        self.group_tree.bind("<Button-3>", self.group_context_menu)
        scrolling = ttk.Scrollbar(body, orient="vertical", command=self.group_tree.yview)
        self.group_tree.configure(yscrollcommand=scrolling.set)
        scrolling.pack(side="right", fill="y")
        self.group_tree.pack(side="left", fill="both", expand=True)
        ttk.Label(parent, textvariable=self.group_info, style="Muted.TLabel", wraplength=320).pack(anchor="w", pady=(6, 0))
        ttk.Label(parent, textvariable=self.group_context, style="Panel.TLabel", wraplength=320,
                  justify="left").pack(anchor="w", pady=(2, 5))
        row = ttk.Frame(parent, style="Panel.TFrame")
        row.pack(fill="x", pady=6)
        self.button(row, "Annehmen", self.accept_change, primary=True, during_analysis=True).pack(side="left", expand=True, fill="x")
        self.button(row, "Ablehnen", self.reject_change, during_analysis=True).pack(side="left", padx=4)
        self.button(row, "‹", lambda: self.review_move(-1), during_analysis=True).pack(side="left")
        self.button(row, "›", lambda: self.review_move(1), during_analysis=True).pack(side="left")
        self.selected_action = tk.StringVar(value=PSEUDONYM)
        self.group_tree.bind("<<TreeviewSelect>>", self.group_selected)
        edit_row = ttk.Frame(parent, style="Panel.TFrame")
        edit_row.pack(fill="x", pady=(0, 4))
        self.button(edit_row, "Kennung bearbeiten", self.edit_identifier, during_analysis=True).pack(
            side="left", fill="x", expand=True, padx=(0, 4))
        self.button(edit_row, "Treffergrenzen …", self.edit_span, during_analysis=True).pack(
            side="left", fill="x", expand=True)
        links = ttk.Frame(parent, style="Panel.TFrame")
        links.pack(fill="x", pady=(0, 4))
        self.button(links, "Verknüpfen …", self.link_code, during_analysis=True).pack(
            side="left", fill="x", expand=True, padx=(0, 4))
        self.button(links, "Verknüpfung lösen", self.unlink_selected, during_analysis=True).pack(
            side="left", fill="x", expand=True)
        bottom = ttk.Frame(parent, style="Panel.TFrame")
        bottom.pack(fill="x")
        self.button(bottom, "Fall abgleichen", self.consistency_check, primary=True).pack(side="left", fill="x", expand=True)
        self.button(bottom, "Nächste Stelle", self.jump_group, during_analysis=True).pack(side="left", padx=4)
        more = ttk.Menubutton(bottom, text="Mehr")
        menu = tk.Menu(more, tearoff=False)
        menu.add_command(label="Begriff im Fall suchen", command=self.add_term)
        menu.add_command(label="Ins Glossar aufnehmen …", command=lambda: self.add_to_glossary(self.selected_key(), MARK))
        menu.add_command(label="Hauptschreibweise angeben …", command=self.link_alias)
        more["menu"] = menu
        more.pack(side="right")
        self.controls.append(more)

    def add(self):
        selected = filedialog.askopenfilenames(
            parent=self.root, title="Dateien für den Fall auswählen",
            filetypes=[("PDF, Word und Scans", " ".join("*" + suffix for suffix in SUFFIXES))]
        )
        self.accept_paths(selected)

    def accept_paths(self, items):
        if self.closing or (self.busy and self.job_kind != "analysis") or not items:
            return False
        accepted = supported_paths(items, SUFFIXES)
        known = set(self.sources)
        added = [path for path in dict.fromkeys(accepted) if path not in known]
        self.sources.extend(added)
        if added:
            self.dirty = True
            self.rebuild_files(preserve=True)
            self.status.set("Weitere Dateien sind für den nächsten Durchlauf vorgemerkt." if self.busy else
                            f"{len(added)} Dateien hinzugefügt. Mit Analysieren starten.")
        elif not accepted:
            self.status.set("Unterstützt sind PDF, Word und Bildscans.")
        return bool(accepted)

    def can_review(self):
        return not self.closing and (not self.busy or self.job_kind == "analysis")

    def shortcut(self, action, during_analysis=True):
        if not self.busy or (during_analysis and self.can_review()):
            action()
        return "break"

    def connect_keys(self):
        for sequence, action in {
            "<Control-o>": self.add, "<Control-e>": self.export, "<Control-Return>": self.approve,
            "<Control-s>": self.save_case, "<F8>": lambda: self.review_move(1),
            "<Shift-F8>": lambda: self.review_move(-1),
            "<Control-Shift-R>": self.restore_window, "<F1>": lambda: show_tutorial(self.root),
            "<Control-g>": self.open_glossary, "<F6>": self.jump_uncertain, "<Control-k>": self.consistency_check,
            "<Prior>": lambda: self.step_page(-1), "<Next>": lambda: self.step_page(1),
        }.items():
            self.root.bind(sequence, lambda event, action=action, key=sequence: self.shortcut(
                action, during_analysis=key not in ("<Control-e>", "<Control-s>", "<Control-Shift-R>", "<Control-g>"))
                           if not isinstance(event.widget, (tk.Text, tk.Entry, ttk.Entry, ttk.Combobox)) or
                           key in ("<F1>", "<F6>", "<Control-Return>", "<Control-e>", "<Control-o>", "<Control-s>") else None)
        self.canvas.bind("<Control-z>", lambda _: self.shortcut(self.undo_mask))
        self.canvas.bind("<space>", lambda _: self.shortcut(self.toggle_preview))

    def toggle_preview(self):
        self.show_clean.set(not self.show_clean.get())
        self.refresh_preview()

    def step_page(self, direction):
        rows = tuple(self.page_rows)
        if not rows:
            return
        selected = self.file_tree.selection()
        row = selected[0] if selected else None
        index = rows.index(row) + direction if row in self.page_rows else 0
        self.goto(rows[max(0, min(len(rows) - 1, index))])

    def remove(self):
        row = self.file_tree.selection()
        if not row:
            return
        index = self.doc_rows.get(row[0], self.page_rows.get(row[0], (None,))[0])
        if index is not None:
            path = self.sources.pop(index)
            self.documents = [doc for doc in self.documents if doc.source != path]
            self.dirty = True
            self.current = None
            self.rebuild_files()
            self.regroup()
            self.refresh_preview()
            self.status.set("Datei aus dem Fall entfernt.")

    def reset(self):
        if not self.leave_case():
            return
        self.clear_case()

    def leave_case(self):
        return not self.dirty or messagebox.askyesno(
            "Ungespeicherter Fall", "Ungespeicherte Änderungen verwerfen? Mit Nein kannst du zuerst den Fall speichern.",
            parent=self.root
        )

    def clear_case(self):
        if self.temporary:
            self.temporary.cleanup()
            self.temporary = None
        self.sources.clear()
        self.documents.clear()
        self.groups.clear()
        self.actions.clear()
        self.manual_terms.clear()
        self.case_glossary = []
        self.active_glossaries = None
        self.glossary_cache = None
        self.rules = None
        self.separated = set()
        self.alias_of, self.alias_hints, self.inherited = {}, {}, {}
        self.current = None
        self.page_images.clear()
        self.analysis_options = None
        self.latest_export = None
        self.exported.clear()
        self.only_new.set(False)
        self.keep_images.set(True)
        for name, flag in self.format_vars.items():
            flag.set(name == ORIGINAL_FORMAT)
        self.dirty = False
        self.set_vault(None)
        self.rebuild_files()
        self.regroup()
        self.refresh_preview()
        self.status.set("Dateien zum Fall hinzufügen.")

    def set_vault(self, vault):
        self.vault = vault
        self.draft = vault.draft() if vault else IdentifierDraft()
        self.case_name.set(f"Fall · {vault.name}" if vault else "Falltresor geschlossen")
        self.refresh_marks()

    def new_vault(self):
        name = simpledialog.askstring("Neuer Tresor", "Fallname oder internes Kürzel", parent=self.root)
        if not name:
            return
        password = simpledialog.askstring("Neuer Tresor", "Passwort für den Falltresor · mindestens 12 Zeichen",
                                          show="•", parent=self.root)
        if not password:
            return
        repeat = simpledialog.askstring("Neuer Tresor", "Passwort wiederholen", show="•", parent=self.root)
        if password != repeat:
            self.error("Die Passwörter stimmen nicht überein.")
            return
        try:
            draft = self.draft
            self.set_vault(Vault.create(name, password))
            self.draft = draft
            self.refresh_marks()
        except (OSError, WorkError) as error:
            self.error(str(error) if isinstance(error, WorkError) else "Der lokale Tresor konnte nicht erstellt werden.")

    def load_vault(self):
        path = filedialog.askopenfilename(parent=self.root, title="Gespeicherten Fall öffnen",
                                          initialdir=local_home() / "Tresore", filetypes=[("Falltresor", "*.redact")])
        if path:
            password = simpledialog.askstring("Falltresor öffnen", "Tresorpasswort", show="•", parent=self.root)
            if password is None or not self.leave_case():
                return

            def open_case():
                vault = Vault.open(Path(path), password)
                work = local_home() / "Arbeit"
                work.mkdir(parents=True, exist_ok=True)
                temporary = TemporaryDirectory(prefix="Fall-", dir=work)
                try:
                    documents, draft = casefile.load(
                        vault, Path(temporary.name),
                        lambda n, total: self.notify_progress(f"Fall wird geöffnet · Datei {n} von {total}", n, total),
                        self.cancelled.is_set,
                    )
                    if self.cancelled.is_set():
                        raise WorkError("Öffnen des Falls abgebrochen.")
                    return vault, temporary, documents, draft
                except Exception:
                    temporary.cleanup()
                    raise

            self.status.set("Gespeicherter Fall wird geöffnet …")
            self.jobs("case_open", open_case)

    def apply_saved_case(self, vault, temporary, documents, draft):
        self.clear_case()
        self.temporary = temporary
        self.vault, self.draft = vault, draft
        self.case_name.set(f"Fall · {vault.name}")
        state = vault.case_state
        if state:
            self.sources = [Path(path) for path in state["sources"]]
            self.documents = documents
            self.actions = {(category, value): action for category, value, action in state["actions"]}
            self.manual_terms = []
            self.case_glossary = glossary.case_entries(state)
            self.separated = {tuple(item) for item in state.get("separated", [])}
            self.inherited = {tuple(child): tuple(owner) for child, owner in state.get("inherited", [])}
            self.exported = {tuple(entry) for entry in state["exported"]}
            settings = state["settings"]
            saved_glossaries = settings.get("glossaries")
            self.active_glossaries = set(saved_glossaries) if saved_glossaries is not None else None
            saved = tuple(settings["analysis"]) if settings["analysis"] else None
            # Fallakten bis 0.6 kannten keinen Erkennungsumfang; sie wurden für Personendaten analysiert.
            self.analysis_options = (*saved, PERSONAL) if saved and len(saved) == 2 else saved
            scope = settings.get("scope", PERSONAL)
            self.scope.set(next((label for label, value in SCOPES.items() if value == scope), next(iter(SCOPES))))
            self.language.set(settings["language"])
            self.extra_ocr.set(settings["intensive"])
            self.default.set(settings["default"])
            self.only_new.set(bool(self.exported))
            formats = set(settings.get("formats", (ORIGINAL_FORMAT,)))
            if "keep_images" not in settings and formats == {"PDF", "Word", "Text"}:
                formats = {ORIGINAL_FORMAT}
            for name, flag in self.format_vars.items():
                flag.set(name in formats)
            self.keep_images.set(settings.get("keep_images", True))
        self.dirty = False
        self.counter = len(documents)
        self.compile_rules()
        self.rebuild_files()
        self.regroup()
        first = next(iter(self.page_rows), None)
        if first:
            self.goto(first)
        failed = sum(bool(doc.error) for doc in documents)
        self.status.set(f"Fall geöffnet · {failed} Originaldateien erneut einlesen." if failed else
                        "Fall geöffnet. Weitere Dateien per Drag-and-drop hinzufügen.")

    def case_save_task(self, exported=None, decisions=None):
        settings = {"analysis": self.analysis_options, "language": self.language.get(),
                    "scope": SCOPES.get(self.scope.get(), PERSONAL),
                    "intensive": self.extra_ocr.get(), "default": self.default.get(),
                    "formats": [name for name, flag in self.format_vars.items() if flag.get()],
                    "keep_images": self.keep_images.get(), "glossaries": sorted(self.active_ids())}
        vault, sources, docs = self.vault, self.sources[:], self.documents[:]
        draft, actions = self.draft.fork(), (self.actions if decisions is None else decisions).copy()
        completed = self.exported.copy() if exported is None else exported
        extra = {"glossary": [asdict(entry) for entry in self.case_glossary],
                 "inherited": sorted(self.inherited.items()),
                 "separated": [list(group) for group in sorted(self.separated)]}
        return lambda: casefile.save(vault, sources, docs, draft, actions, [], settings,
                                     completed, self.cancelled.is_set, extra)

    def save_case(self):
        if not self.vault:
            self.new_vault()
        if not self.vault:
            return
        self.status.set("Fallakte wird verschlüsselt gespeichert …")
        self.jobs("case_saved", self.case_save_task())

    def restore_window(self):
        if not self.vault:
            self.status.set("Für die Rückübersetzung den ursprünglichen Falltresor öffnen.")
            self.load_vault()
            return
        if self.vault:
            RecoveryDialog(self.root, self.vault, LANGUAGES[self.language.get()], self.extra_ocr.get())

    def jobs(self, kind, task):
        if self.busy:
            return
        self.busy = True
        self.job_kind = kind
        self.cancelled.clear()
        self.progress.configure(value=0, maximum=1)
        self.progress_text.set("0 %")
        self.progress_history = []
        self.analysis_text.set("")
        if kind == "analysis":
            self.analysis_line.pack(fill="x", padx=13, pady=(0, 3), side="bottom", after=self.status_bar)
        for widget in self.controls:
            if kind != "analysis" or widget not in self.review_controls:
                widget.state(["disabled"])
        self.stop_button.state(["!disabled"])

        def run():
            try:
                self.events.put((kind, task()))
            except WorkError as error:
                self.events.put(("error", str(error)))
            except Exception as error:
                self.events.put(("error", f"Verarbeitung fehlgeschlagen ({type(error).__name__})."))

        Thread(target=run, daemon=True).start()

    def progress_label(self, fraction):
        """Prozent und geschätzte Restzeit aus dem Verlauf der letzten Minute."""
        fraction = max(0.0, min(1.0, fraction))
        now = monotonic()
        history = self.progress_history
        if not history or fraction + 1e-9 < history[-1][1]:
            history[:] = [(now, fraction)]
        elif fraction > history[-1][1]:
            history.append((now, fraction))
        while len(history) > 2 and now - history[1][0] > 90:
            history.pop(0)
        label = f"{int(100 * fraction)} %"
        start_time, start_fraction = history[0]
        elapsed = now - start_time
        if fraction < 0.03 or elapsed < 4 or fraction <= start_fraction:
            return label
        remaining = (1 - fraction) * elapsed / (fraction - start_fraction)
        if remaining < 10:
            return label + " · gleich fertig"
        if remaining < 90:
            return label + f" · noch ca. {int(round(remaining / 5) * 5)} s"
        minutes = remaining / 60
        if minutes < 60:
            return label + f" · noch ca. {int(round(minutes))} min"
        return label + f" · noch ca. {minutes / 60:.1f} h"

    def notify_progress(self, message, done, total):
        self.events.put(("progress", (message, done, total)))

    def notify_analysis(self, message, done, total):
        self.events.put(("analysis_progress", (message, done, total)))

    def poll(self):
        self.poll_timer = None
        ready = []

        def flush():
            if ready and not self.closing:
                self.show_analysis_documents(ready)
                ready.clear()

        try:
            for _ in range(100):
                kind, data = self.events.get_nowait()
                if kind in ("progress", "analysis_progress"):
                    message, done, total = data
                    maximum = max(1, total)
                    if not self.cancelled.is_set():
                        if kind == "analysis_progress":
                            self.analysis_text.set(message)
                            previous = float(self.progress["value"]) / max(1.0, float(self.progress["maximum"]))
                            done = max(previous * maximum, min(done, maximum * .99))
                        else:
                            self.status.set(message)
                        self.progress.configure(value=done, maximum=maximum)
                        self.progress_text.set(self.progress_label(done / maximum))
                    continue
                if kind == "analysis_document":
                    ready.append(data)
                    continue
                flush()
                self.busy = False
                self.job_kind = None
                self.analysis_line.pack_forget()
                self.analysis_text.set("")
                if kind != "analysis":
                    self.progress_text.set("")
                for widget in self.controls:
                    widget.state(["!disabled"])
                self.stop_button.state(["disabled"])
                if self.closing:
                    self.destroy()
                    return
                if kind == "analysis":
                    self.finish_analysis(*data)
                elif kind == "export":
                    self.latest_export, self.exported, self.actions, save_error, report = data
                    self.only_new.set(True)
                    if self.vault:
                        self.draft = IdentifierDraft(
                            {**self.draft.assignments, **self.vault.assignments},
                            {**self.draft.originals, **self.vault.originals},
                            self.vault.originals, self.draft.confirmed | self.vault.assignments.keys(),
                            self.draft.pinned | self.vault.assignments.keys(), exported=self.vault.assignments,
                        )
                    self.refresh_marks()
                    self.dirty = bool(save_error) or not self.vault
                    self.status.set(f"Export gespeichert · {self.latest_export.name}")
                    if save_error:
                        self.error("Export gespeichert. Die Fallakte konnte nicht gesichert werden. Bitte erneut speichern.")
                    else:
                        self.show_report(report)
                elif kind == "case_open":
                    self.apply_saved_case(*data)
                elif kind == "case_saved":
                    self.dirty = False
                    self.status.set("Fallakte verschlüsselt gespeichert.")
                elif kind == "error":
                    self.status.set(data)
                    self.error(data)
        except Empty:
            pass
        flush()
        self.poll_timer = self.root.after(80, self.poll)

    def analyze(self):
        if self.busy:
            return
        if not self.sources:
            self.error("Bitte zuerst Dateien hinzufügen.")
            return
        language, intensive = LANGUAGES[self.language.get()], self.extra_ocr.get()
        scope = SCOPES.get(self.scope.get(), PERSONAL)
        options = (language, intensive, scope)
        existing = {doc.source: snapshot(doc) for doc in self.documents}
        reusable = {source: doc for source, doc in existing.items()
                    if doc.pages and not doc.error and self.analysis_options == options}
        pending = [source for source in self.sources if source not in reusable or not reusable[source].complete]
        if not pending:
            if not messagebox.askyesno("Erneut analysieren", "Die aktuellen Treffer durch eine neue Analyse ersetzen?",
                                       parent=self.root):
                return
            reusable.clear()
            pending = self.sources[:]
        if self.temporary is None:
            work_parent = local_home() / "Arbeit"
            try:
                work_parent.mkdir(parents=True, exist_ok=True)
                self.temporary = TemporaryDirectory(prefix="Fall-", dir=work_parent)
            except OSError:
                self.error("Lokaler Arbeitsordner konnte nicht erstellt werden.")
                return
        self.analysis_options = options
        work = Path(self.temporary.name)
        rules = self.compile_rules()
        decisions, draft = dict(self.actions), self.draft.fork()
        ordinal = self.counter
        self.counter += len(pending)
        pending_sources = set(pending)
        self.documents = [doc for doc in self.documents if doc.source not in pending_sources]
        if self.current and self.current[0].source in pending_sources:
            self.current = None
        self.rebuild_files(preserve=True)
        self.regroup()
        self.refresh_preview()
        self.status.set("Fertige Dateien können bereits geprüft werden.")

        def detector():
            if self.detector is None:
                self.detector = Detector()
            return self.detector

        def work_batch():
            return scan_batch(
                pending, existing, reusable, work, ordinal, language, intensive, detector, rules,
                draft, decisions, self.notify_analysis,
                lambda doc: self.events.put(("analysis_document", doc)), self.cancelled.is_set, scope,
            )

        self.jobs("analysis", work_batch)

    def show_analysis_documents(self, ready):
        """Eine Aktualisierung je UI-Takt. Bereits geprüfte Seiten und die Scrollposition bleiben erhalten."""
        by_source = {doc.source: doc for doc in self.documents}
        by_source.update((doc.source, doc) for doc in ready)
        self.documents = [by_source[source] for source in self.sources if source in by_source]
        self.dirty = True
        indexes = {source: index for index, source in enumerate(self.sources)}
        for doc in ready:
            index = indexes[doc.source]
            key = f"d{index}"
            self.file_tree.item(key, text=("⚠  " if doc.error else "✓  " if doc.complete else "…  ") + doc.source.name,
                                tags=("warning",) if doc.error else ())
            self.insert_pages(key, index, doc)
        self.regroup(apply_glossary=True)
        if self.current is None and not self.file_tree.selection():
            first = next((doc.pages[0] for doc in ready if doc.pages), None)
            if first:
                self.goto(self.page_lookup[id(first)])
        elif self.current is None:
            self.select_page()
        elif self.selected_key() in self.groups:
            self.group_selected()
        elif self.show_clean.get():
            self.refresh_preview()

    def finish_analysis(self, changes, incomplete):
        by_source = {doc.source: doc for doc in self.documents}
        for source, index, before, after in changes:
            document = by_source.get(source)
            if not document or index >= len(document.pages):
                continue
            page = document.pages[index]
            if merge_suggestions(page, before, after, self.actions):
                self.reopen_review(page)
        self.regroup(apply_glossary=True)
        self.refresh_preview()
        self.status.set("Analyse angehalten. Erneut analysieren, um fortzufahren." if incomplete else
                        "Analyse fertig. Treffer und markierte Seiten prüfen.")
        if not incomplete:
            self.progress.configure(value=1, maximum=1)
            self.progress_text.set("100 %")
        if self.selected_key() in self.groups:
            self.group_selected()
        if self.current is None and not self.file_tree.selection() and not self.next_review(quiet=True):
            first = next(iter(self.page_rows), None) or next(iter(self.doc_rows), None)
            if first:
                self.goto(first)

    def rebuild_files(self, preserve=False):
        selected = self.file_tree.selection() if preserve else ()
        opened = {row for row in self.doc_rows if self.file_tree.item(row, "open")} if preserve else set()
        self.file_tree.delete(*self.file_tree.get_children())
        self.doc_rows.clear()
        self.page_rows.clear()
        self.page_lookup.clear()
        by_source = {doc.source: doc for doc in self.documents}
        for index, source in enumerate(self.sources):
            key = f"d{index}"
            doc = by_source.get(source)
            label = ("⚠  " if doc and doc.error else "✓  " if doc and doc.complete else "…  ") + source.name
            self.file_tree.insert("", "end", key, text=label, open=key in opened or len(self.sources) == 1,
                                  tags=("warning",) if doc and doc.error else ())
            self.doc_rows[key] = index
            if doc:
                self.insert_pages(key, index, doc)
        if selected and self.file_tree.exists(selected[0]):
            self.goto(selected[0])
        self.update_summary()

    def insert_pages(self, key, index, doc):
        for page in doc.pages:
            row = f"{key}p{page.index}"
            prefix = "✓  " if page.approved else "⚠  " if page.note else "     "
            self.file_tree.insert(key, "end", row, text=f"{prefix}Seite {page.index + 1}",
                                  tags=("done",) if page.approved else ("warning",) if page.note else ())
            self.page_rows[row] = (index, page.index)
            self.page_lookup[id(page)] = row

    def update_summary(self):
        total = sum(len(doc.pages) for doc in self.documents)
        self.summary.set(f"{files(len(self.sources))}  ·  {total} Seiten")
        label, _ = self.review_step()
        self.guide_button.configure(text=label)

    def review_step(self):
        if not self.sources:
            return "Dateien hinzufügen", self.add
        by_source = {doc.source: doc for doc in self.documents}
        pending = sum(source not in by_source or (not by_source[source].complete and not by_source[source].error)
                      for source in self.sources)
        if pending:
            return f"{files(pending)} analysieren", self.analyze
        broken = next((row for row, index in self.doc_rows.items() if by_source[self.sources[index]].error), None)
        if broken:
            return "Datei mit Lesefehler prüfen", lambda: self.goto(broken)
        pending_keys = [key for key in self.groups if key not in self.actions]
        conflict = next((key for key in pending_keys if self.conflict(key) or self.unresolved_alias(key)), None)
        if conflict:
            return "Mehrdeutigen Treffer klären", lambda: self.select_group(conflict)
        review = sum(bool(page.note and not page.approved) for doc in self.documents for page in doc.pages)
        if review:
            label = f"{review} Seiten visuell prüfen" if review > 1 else "1 Seite visuell prüfen"
            return label, self.next_review
        if self.region_groups.get(SIGNATURE_KEY) and SIGNATURE_KEY not in self.actions:
            count = len(self.region_groups[SIGNATURE_KEY])
            return (f"{count} Unterschriften prüfen" if count > 1 else "Unterschrift prüfen"), \
                lambda: self.select_group(SIGNATURE_KEY)
        if pending_keys:
            key = pending_keys[0]
            label = f"{len(pending_keys)} Vorschläge prüfen" if len(pending_keys) > 1 else "Offenen Vorschlag prüfen"
            return label, lambda: self.select_group(key)
        return "Export vorbereiten", self.export

    def guided_review(self):
        _, action = self.review_step()
        action()

    def goto(self, row):
        self.file_tree.see(row)
        self.file_tree.focus(row)
        self.file_tree.selection_set(row)

    def next_review(self, quiet=False, sources=None):
        by_source = {doc.source: doc for doc in self.documents}
        for row, (index, page) in self.page_rows.items():
            source = self.sources[index]
            if sources is not None and source not in sources:
                continue
            candidate = by_source[source].pages[page]
            if candidate.note and not candidate.approved:
                self.goto(row)
                return True
        if not quiet:
            self.status.set("Alle markierten Seiten wurden bestätigt.")
        return False

    def select_page(self, event=None):
        if not self.can_review():
            return
        rows = self.file_tree.selection()
        if not rows:
            return
        row = rows[0]
        item = self.page_rows.get(row)
        index = item[0] if item else self.doc_rows.get(row)
        if index is None:
            return
        document = next((doc for doc in self.documents if doc.source == self.sources[index]), None)
        if document is None or document.error or not document.pages:
            self.current = None
            self.refresh_preview()
            self.page_title.set(self.sources[index].name)
            self.page_note.set(document.error if document and document.error else "Datei wartet auf Analyse.")
            return
        page = document.pages[item[1] if item else 0]
        changed = not self.current or self.current[1] is not page
        if changed:
            self.uncertain_word = None
        self.current = (document, page)
        limit = 2_200_000 if self.zoom.get() > 125 else 450_000
        image_key = (document.path, document.digest, page.index, limit)
        if self.image is None or self.image_key != image_key:
            try:
                self.image = self.page_images.pop(image_key, None)
                if self.image is None:
                    self.image, _ = page_image(document, page.index, 155, pixel_limit=limit)
                self.image_key = image_key
                self.page_images[image_key] = self.image
                if len(self.page_images) > 5:
                    self.page_images.popitem(last=False)
            except Exception:
                self.image = None
                self.image_key = None
                self.current[1].note = "Seitenansicht konnte nicht geladen werden. Datei erneut analysieren."
                self.reopen_review(page)
                self.update_summary()
        if changed:
            self.canvas.xview_moveto(0)
            self.canvas.yview_moveto(0)
        if self.only_page.get():
            self.draw_groups()
        key, hit = self.selected_key(), self.focused_hit()
        if key and hit:
            self.describe_group(key, self.groups[key], hit, self.actions.get(key, self.default.get()))
        else:
            self.refresh_preview()
            if self.focused_region and self.focused_region[0] is page:
                self.canvas.yview_moveto(max(0.0, self.focused_region[1].top - 0.2))

    def regroup(self, apply_glossary=False):
        self.groups = {}
        by_source = {doc.source: doc for doc in self.documents}
        for source in self.sources:
            doc = by_source.get(source)
            for page in doc.pages if doc else ():
                for hit in page.hits:
                    key = hit.key(page.text)
                    entries = self.groups.setdefault(key, [])
                    entries.append((doc, page, hit))
        self.collect_regions()
        if apply_glossary:
            self.apply_glossary_decisions()
        self.renumber()
        self.draw_groups()

    def collect_regions(self):
        """Erkannte Unterschriften und von Hand gezogene Bildbereiche für die Vorschlagsliste."""
        by_source = {doc.source: doc for doc in self.documents}
        signatures, masks = [], []
        for source in self.sources:
            doc = by_source.get(source)
            for page in doc.pages if doc else ():
                signatures.extend((doc, page, region) for region in page.regions)
                masks.extend((doc, page, box) for box in page.masks if box != Box(0, 0, 1, 1))
        self.region_groups = {SIGNATURE_KEY: signatures, MASK_KEY: masks}

    # -- Glossare und Kennungen -------------------------------------------

    def active_ids(self):
        if self.glossary_cache is None:
            try:
                self.glossary_cache = glossary.list_glossaries()
            except Exception:
                self.glossary_cache = []
        if self.active_glossaries is None:
            return {item.identifier for item in self.glossary_cache if item.automatic}
        return set(self.active_glossaries)

    def compile_rules(self):
        active = self.active_ids()
        entries = [entry for item in self.glossary_cache or [] if item.identifier in active for entry in item.entries]
        self.rules = glossary.compile_rules([*entries, *self.case_glossary])
        return self.rules

    def apply_glossary_decisions(self):
        rules = self.rules or self.compile_rules()
        for key, action in rules.decisions.items():
            if key in self.groups and key not in self.actions:
                self.actions[key] = action
        problems = []
        for group, code in rules.codes.items():
            if group not in self.groups or self.draft.assignments.get(assignment_key(group)) == code:
                continue
            _, page, hit = self.groups[group][0]
            try:
                self.draft.edit(group, " ".join(hit.value(page.text).split()), code)
            except WorkError:
                problems.append(code)
        if problems:
            self.status.set(f"Feste Glossarkennung bereits vergeben: {', '.join(problems)}.")

    def renumber(self):
        """Vergibt vorläufige Kennungen fortlaufend in der Reihenfolge des ersten Auftretens im Fall."""
        self.preview_plan_page = None
        self.preview_tags = None
        entries = []
        for key, locations in self.groups.items():
            if self.conflict(key) or self.actions.get(key, self.default.get()) != PSEUDONYM:
                continue
            _, page, hit = locations[0]
            entries.append((key, key[0], " ".join(hit.value(page.text).split())))
        aliases, hints = suggest_aliases(entries, self.separated)
        rules = self.rules or glossary.compile_rules(self.case_glossary)
        for group, canonical in rules.aliases.items():
            if group in self.groups and group not in self.separated:
                aliases[group] = canonical
        present = {key for key, _, _ in entries}

        def fixed_code(key):
            lookup = assignment_key(key)
            code = self.draft.assignments.get(lookup)
            return code if lookup in self.draft.pinned or lookup in self.draft.exported else None

        self.alias_of = {}
        for key, target in aliases.items():
            if key not in present:
                continue
            current, proposed = fixed_code(key), fixed_code(target)
            if current and proposed != current and (proposed or
                    normalize(self.draft.originals[current]) != target[1]):
                # Die manuelle Verknüpfung hat Vorrang vor einer neuen Namensvermutung.
                continue
            self.alias_of[key] = target
        self.alias_hints = {key: hint for key, hint in hints.items() if not fixed_code(key)}
        for child, owner in list(self.inherited.items()):
            if child in present and self.alias_of.get(child) != owner:
                # Ein Nachtrag kann aus einem eindeutigen Familiennamen einen Konflikt machen.
                self.inherited.pop(child)
                self.actions.pop(child, None)
                for _, page, _ in self.groups[child]:
                    self.reopen_review(page)
        values = {key: value for key, _, value in entries}
        order, members = [], {}
        for key, category, value in entries:
            representative = self.alias_of.get(key, key)
            if representative not in members:
                members[representative] = [representative] if representative != key else []
                order.append(representative)
            if key not in members[representative]:
                members[representative].append(key)
        self.draft.renumber([
            (members[representative], representative[0],
             values.get(representative) or values[members[representative][-1]])
            for representative in order
        ])
        self.linked = {}
        for key in present:
            code = self.draft.assignments[assignment_key(key)]
            self.linked.setdefault(code, set()).add(key)

    def shared_code(self, key):
        code = self.draft.assignments.get(assignment_key(key))
        return bool(code and (len(self.linked.get(code, ())) > 1 or
                              normalize(self.draft.originals[code]) != key[1].partition("\x1f")[0]))

    def unresolved_alias(self, key):
        return key in self.alias_hints and key not in self.alias_of and key not in self.actions

    def open_glossary(self, focus=None):
        self.active_ids()
        GlossaryDialog(self.root, self.case_glossary, self.active_ids(), self.glossary_applied, focus)

    def glossary_applied(self, entries, active):
        self.case_glossary = entries
        self.active_glossaries = set(active)
        self.glossary_cache = None
        self.dirty = True
        self.reapply_glossary()

    def reapply_glossary(self, quiet=False):
        rules = self.compile_rules()
        changed = 0
        for doc in self.documents:
            for page in doc.pages:
                count = glossary.apply_rules(page, rules)
                if count:
                    changed += count
                    self.reopen_review(page)
        if self.documents:
            find_repetitions(self.documents, self.draft, self.actions, excluded=rules.excluded)
        self.regroup(apply_glossary=True)
        self.refresh_preview()
        self.update_summary()
        if not quiet:
            self.status.set(f"Glossare angewendet · {changed} Fundstellen geändert." if self.documents else
                            "Glossare gespeichert. Sie werden bei der Analyse angewendet.")
        return changed

    def add_to_glossary(self, key, mode):
        if not key or key not in self.groups:
            self.status.set("Zuerst einen Vorschlag auswählen.")
            return
        _, page, hit = self.groups[key][0]
        term = " ".join(hit.value(page.text).split())
        action = self.actions.get(key, self.default.get())
        try:
            result = quick_add(self.root, term, key[0], mode, action if action != KEEP else PSEUDONYM)
        except (OSError, WorkError) as error:
            self.error(str(error) if isinstance(error, WorkError) else "Das Glossar konnte nicht gespeichert werden.")
            return
        if not result:
            return
        identifier, entry = result
        if identifier == CASE_ID:
            self.case_glossary.append(entry)
        else:
            self.glossary_cache = None
            if self.active_glossaries is not None:
                self.active_glossaries.add(identifier)
        if mode == EXCLUDE:
            self.actions.pop(key, None)
        else:
            self.actions[key] = entry.action if entry.action != SUGGEST else action
        self.dirty = True
        self.reapply_glossary()

    # -- Fallabgleich -------------------------------------------------------

    def consistency_check(self, interactive=True):
        """Wendet alle Entscheidungen erneut auf den ganzen Fall an und prüft die Einheitlichkeit.

        Rückgabe: (ergänzte Fundstellen, nicht markierte gleiche Angaben, Konflikte, mehrdeutige Kurzformen).
        """
        if self.busy or not self.documents:
            if interactive:
                self.status.set("Zuerst Dateien analysieren.")
            return 0, [], [], []
        before = {id(page): set(page.hits) for doc in self.documents for page in doc.pages}
        rules = self.compile_rules()
        for doc in self.documents:
            for page in doc.pages:
                glossary.apply_rules(page, rules)
        find_repetitions(self.documents, self.draft, self.actions, excluded=rules.excluded)
        added = 0
        for doc in self.documents:
            for page in doc.pages:
                new = set(page.hits) - before.get(id(page), set())
                if new:
                    added += len(new)
                    self.reopen_review(page)
        self.regroup(apply_glossary=True)
        unmarked = self.unmarked_occurrences()
        conflicts = [key for key in self.groups if self.conflict(key)]
        ambiguous = [key for key in self.groups if self.unresolved_alias(key)]
        self.refresh_preview()
        self.update_summary()
        if not interactive:
            return added, unmarked, conflicts, ambiguous
        persons = {self.draft.assignments.get(assignment_key(key)) for key in self.groups
                   if key[0] == "PERSON" and self.actions.get(key, self.default.get()) == PSEUDONYM}
        lines = [f"{len(self.groups)} Vorschläge in {files(len(self.documents))} abgeglichen.",
                 f"{len(persons - {None})} Personen mit je einer Kennung; {len(self.alias_of)} Schreibvarianten "
                 "sind ihrer Hauptschreibweise zugeordnet."]
        lines.append(f"{added} Fundstellen wurden ergänzt." if added else "Keine weiteren Fundstellen ergänzt.")
        if conflicts:
            lines.append(f"{len(conflicts)} mehrdeutige Treffer brauchen eine Entscheidung (Filter «Konflikte»).")
        if ambiguous:
            lines.append(f"{len(ambiguous)} Kurzformen passen zu mehreren Personen (Filter «Konflikte»).")
        if unmarked:
            values = sorted({value for _, _, _, _, value in unmarked})
            shown = ", ".join(f"«{value[:30]}»" for value in values[:6]) + (" …" if len(values) > 6 else "")
            lines.append(f"{len(unmarked)} weitere Stellen lauten gleich wie markierte Angaben, sind aber nicht "
                         f"markiert, etwa nach einem Artikel oder klein geschrieben: {shown}")
            if messagebox.askyesno("Fall abgleichen", "\n\n".join(lines) + "\n\nDiese Stellen ebenfalls markieren?",
                                   parent=self.root):
                self.add_unmarked(unmarked)
                self.status.set(f"{len(unmarked)} weitere Stellen markiert. Der Fall ist einheitlich gekennzeichnet.")
            return added, unmarked, conflicts, ambiguous
        messagebox.showinfo("Fall abgleichen", "\n\n".join(lines), parent=self.root)
        self.status.set("Fall abgeglichen." + (" Offene Konflikte klären." if conflicts or ambiguous else ""))
        if conflicts:
            self.select_group(conflicts[0])
        return added, unmarked, conflicts, ambiguous

    def unmarked_occurrences(self):
        """Gleich lautende, aber nicht markierte Stellen bereits markierter Namen und Angaben."""
        from .detect import exact_matches, token_pattern

        values = {}
        for key, entries in self.groups.items():
            if self.actions.get(key, self.default.get()) == KEEP or "\x1f" in key[1]:
                continue
            _, page, hit = entries[0]
            value = normalize(hit.value(page.text))
            if len(re.sub(r"\W", "", value)) >= 3:
                values.setdefault(value, key)
        if not values:
            return []
        pattern = token_pattern(values)
        found = []
        for doc in self.documents:
            for page in doc.pages:
                spans = [(hit.start, hit.end) for hit in page.hits]
                for start, end, value in exact_matches(page.text, pattern):
                    if any(left < end and start < right for left, right in spans):
                        continue
                    if page.text[start - 1:start] in "-@." and start or page.text[end:end + 1] in ("-", "@"):
                        continue
                    found.append((doc, page, start, end, value))
        return found

    def add_unmarked(self, unmarked):
        groups = {}
        for key, entries in self.groups.items():
            _, page, hit = entries[0]
            groups.setdefault(normalize(hit.value(page.text)), key)
        for doc, page, start, end, value in unmarked:
            key = groups.get(value)
            if key is None:
                continue
            page.hits.append(Hit(start, end, key[0], "Fallabgleich"))
            page.hits.sort(key=lambda item: (item.start, item.end, item.category))
            self.reopen_review(page)
        self.dirty = True
        self.regroup()
        self.refresh_preview()
        self.update_summary()

    def release_alias(self, key):
        code = self.draft.assignments.get(assignment_key(key))
        if code and normalize(self.draft.originals[code]) == key[1] and self.shared_code(key):
            self.status.set("Das ist die Hauptschreibweise. Bitte die zu lösende Variante auswählen.")
            return
        try:
            self.draft.release(key)
        except WorkError as error:
            self.error(str(error))
            return
        self.separated.add(key)
        self.inherited.pop(key, None)
        self.inherited = {child: owner for child, owner in self.inherited.items() if owner != key}
        self.actions[key] = PSEUDONYM
        for _, page, _ in self.groups.get(key, ()):
            self.reopen_review(page)
        self.dirty = True
        self.refresh_marks()
        self.status.set("Die Schreibweise erhält wieder eine eigene Kennung.")

    def queue_group_search(self):
        if self.search_timer is not None:
            self.root.after_cancel(self.search_timer)
        self.search_timer = self.root.after(160, self.run_group_search)

    def run_group_search(self):
        self.search_timer = None
        self.draw_groups()

    def draw_groups(self):
        if not self.can_review():
            return
        old_key = self.selected_key()
        drawn = {}
        self.group_rows.clear()
        self.rows_by_group.clear()
        query = normalize(self.search.get())
        linked_query = {code for code, members in self.linked.items() if query and
                        (query in normalize(self.draft.originals[code]) or any(query in key[1] for key in members))}
        selected_filter = self.review_filter.get()
        for row, key in (("rs", SIGNATURE_KEY), ("rm", MASK_KEY)):
            entries = self.region_groups.get(key, [])
            if not entries or self.only_page.get() and not (
                    self.current and any(entry[1] is self.current[1] for entry in entries)):
                continue
            decision = self.actions.get(key)
            if key == SIGNATURE_KEY:
                label, status = "Unterschriften", "Offen" if decision is None else (
                    "Abgelehnt" if decision == KEEP else BLACK)
            else:
                label, status = "Von Hand geschwärzte Bildbereiche", BLACK
            if (selected_filter in ("Konflikte", "Glossar", "Varianten")
                    or selected_filter == "Offen" and decision is not None
                    or selected_filter == "Angenommen" and (decision is None or decision == KEEP) and key == SIGNATURE_KEY
                    or selected_filter == "Abgelehnt" and decision != KEEP):
                continue
            if query and query not in label.casefold():
                continue
            self.group_rows[row] = key
            self.rows_by_group[key] = row
            drawn[row] = ((f"{label}  ·  {len(entries)}", status, ""),
                          ("keep",) if decision == KEEP else ())
        for order, (key, entries) in enumerate(self.groups.items()):
            if self.only_page.get() and not (
                self.current and any(entry[1] is self.current[1] for entry in entries)
            ):
                continue
            _, page, hit = entries[0]
            value = " ".join(hit.value(page.text).split())
            category = LABELS[hit.category]
            conflict = self.conflict(key)
            decision = self.actions.get(key)
            from_glossary = any(entry[2].source == "Glossar" for entry in entries)
            if (selected_filter == "Offen" and decision is not None or
                    selected_filter == "Konflikte" and not conflict and not self.unresolved_alias(key) or
                    selected_filter == "Angenommen" and decision in (None, KEEP) or
                    selected_filter == "Abgelehnt" and decision != KEEP or
                    selected_filter == "Glossar" and not from_glossary or
                    selected_filter == "Varianten" and not self.shared_code(key)):
                continue
            action = decision or self.default.get()
            code = self.code_for(key) if action == PSEUDONYM and not conflict else ""
            if query and code not in linked_query and not any(query in normalize(text) for text in (value, category, code)):
                continue
            row = f"g{order}"
            self.group_rows[row] = key
            self.rows_by_group[key] = row
            status = "Klären" if conflict else "Offen" if decision is None else "Abgelehnt" if action == KEEP else action
            if from_glossary and decision is not None and not conflict:
                status = "Glossar · " + status
            shared = code and self.shared_code(key)
            if shared:
                value = ("≈ " if key in self.alias_of else "↔ ") + value
            if self.unresolved_alias(key):
                status = "Klären"
            tags = (("conflict",) if conflict or self.unresolved_alias(key) else ("keep",) if action == KEEP
                    else ("linked",) if shared else ())
            drawn[row] = ((f"{value}  ·  {len(entries)}", status, code), tags)

        unresolved = sum(bool(self.conflict(key) or self.unresolved_alias(key)) for key in self.groups)
        self.review_heading.set(f"Vorschläge · {len(drawn)}" + (f"  |  {unresolved} klären" if unresolved else ""))
        removed = self.drawn_groups.keys() - drawn.keys()
        if removed:
            self.group_tree.delete(*removed)
        for row, (values, tags) in drawn.items():
            if row not in self.drawn_groups:
                self.group_tree.insert("", "end", row, values=values, tags=tags)
            elif self.drawn_groups[row] != (values, tags):
                self.group_tree.item(row, values=values, tags=tags)
        if tuple(drawn) != self.group_tree.get_children():
            self.group_tree.set_children("", *drawn)
        self.drawn_groups = drawn
        selected_row = self.rows_by_group.get(old_key)
        selection = self.group_tree.selection()
        if selected_row and selection != (selected_row,):
            self.group_tree.selection_set(selected_row)
        elif not selected_row and selection:
            self.group_tree.selection_remove(*selection)
        self.update_summary()

    def selected_key(self):
        selected = self.group_tree.selection()
        return self.group_rows.get(selected[0]) if selected else None

    def code_for(self, key):
        _, page, hit = self.groups[key][0]
        return self.draft.identifier(key[0], hit.value(page.text), key)

    def conflict(self, key):
        return key not in self.actions and next((hit.conflict for _, _, hit in self.groups.get(key, []) if hit.conflict), "")

    def group_selected(self, event=None):
        key = self.selected_key()
        if key in REGION_KEYS:
            if self.can_review() and (not self.region_jump or self.region_jump[0] != key):
                self.show_region(key, 0)
            return
        self.focused_region = None
        if key and self.can_review():
            action = self.actions.get(key, self.default.get())
            self.selected_action.set(action)
            locations = self.groups[key]
            current = self.focused_hit()
            if current is None and not self.only_page.get():
                self.group_jump = (key, 0)
                self.show_group_position(key, 0)
                return
            self.describe_group(key, locations, current, action)
        elif not key:
            self.group_context.set("")
            self.group_info.set("Treffer auswählen, um zur Fundstelle zu springen.")

    def describe_group(self, key, locations, current, action):
        doc, page, hit = next((location for location in locations if location[2] is current), locations[0])
        reason = self.conflict(key)
        code = self.code_for(key) if action == PSEUDONYM and not reason else ""
        label = LABELS[code.rpartition("_")[0]] if code else LABELS[key[0]]
        description = f"{label} · {len(locations)} Fundstellen · {hit.source}"
        if code:
            state = ("exportiert" if assignment_key(key) in self.draft.exported else
                     "fest" if assignment_key(key) in self.draft.pinned else "Vorschlag")
            description = f"{code} → {self.draft.originals[code][:53]} · {state} · {len(locations)} Stellen"
        elif not reason:
            description += f" · {action}"
        if reason:
            description = reason
        elif self.unresolved_alias(key):
            description = self.alias_hints[key] + " Verknüpfen oder eigene Kennung annehmen."
        elif code and self.shared_code(key):
            count = len(self.linked[code])
            description += f" · {count} Schreibweisen" if count > 1 else " · verknüpft"
        before = " ".join(page.text[max(0, hit.start - 35):hit.start].split())
        after = " ".join(page.text[hit.end:hit.end + 35].split())
        value = " ".join(page.text[hit.start:hit.end].split())
        self.group_context.set(f"{doc.source.name[:38]} · Seite {page.index + 1}\n{before}  «{value[:110]}»  {after}")
        self.refresh_preview()
        current_hit = self.focused_hit()
        if current_hit and code:
            actual = self.effective_codes.get((current_hit.start, current_hit.end, current_hit.category))
            if actual != code:
                description += f" · hier {actual or 'ganzseitig geschwärzt'}"
        self.group_info.set(description)
        self.scroll_to_group()

    def set_action(self):
        self.decide(self.selected_key(), self.selected_action.get())

    def decide(self, key, action, advance=False, resolved=False):
        if key in REGION_KEYS:
            self.decide_region(key, action, advance)
            return
        if key not in self.groups:
            return
        if self.conflict(key) and action == PSEUDONYM and not resolved:
            self.edit_identifier(key)
            return
        if action == PSEUDONYM:
            self.code_for(key)
            self.draft.confirm(key)
        lookup = assignment_key(key)
        code = self.draft.assignments.get(lookup)
        related = {key}
        if code and lookup in self.draft.confirmed:
            related.update(tuple(alias.split("/", 1)) for alias, assigned in self.draft.assignments.items()
                           if assigned == code and alias in self.draft.confirmed)
        # Offene Schreibvarianten derselben Entität folgen der Entscheidung zur Hauptschreibweise, auch bei
        # späteren Änderungen. Eine eigene Entscheidung zu einer Variante beendet diese Kopplung.
        self.inherited.pop(key, None)
        followers = {variant for variant, target in self.alias_of.items()
                     if target == key and variant not in self.actions}
        followers |= {variant for variant, owner in self.inherited.items() if owner == key}
        for variant in followers:
            self.inherited[variant] = key
        related.update(followers)
        for item in related:
            self.actions[item] = action
            for _, page, _ in self.groups.get(item, ()):
                self.reopen_review(page)
        self.dirty = True
        self.refresh_marks()
        if advance:
            self.review_move(1, open_only=True, after=key)

    def accept_change(self):
        key = self.selected_key()
        action = self.actions.get(key)
        self.decide(key, action if action and action != KEEP else self.default.get(), advance=True)

    def reject_change(self):
        self.decide(self.selected_key(), KEEP, advance=True)

    def review_move(self, direction, open_only=False, after=None):
        visible = set(self.rows_by_group)
        keys = [key for key in self.groups if key in visible or key == after]
        current = after or self.selected_key()
        if current in keys:
            cursor = keys.index(current)
            ordered = keys[cursor + 1:] + keys[:cursor] if direction > 0 else list(reversed(keys[:cursor] + keys[cursor + 1:]))
        else:
            ordered = keys if direction > 0 else list(reversed(keys))
        target = next((key for key in ordered if not open_only or key not in self.actions), None)
        if target:
            self.select_group(target)
        elif open_only:
            self.status.set("Die sichtbaren Vorschläge sind entschieden.")

    def select_group(self, key):
        row = self.rows_by_group.get(key)
        if not row:
            self.search.set("")
            self.only_page.set(False)
            self.review_filter.set("Alle Vorschläge")
            self.draw_groups()
            row = self.rows_by_group.get(key)
        if row:
            self.group_tree.selection_set(row)
            self.group_tree.focus(row)
            self.group_tree.see(row)

    def remove_group_value(self):
        if self.selected_key():
            self.selected_action.set(REMOVE)
            self.set_action()
            self.status.set("Der ausgewählte Wert wird in allen zugehörigen Fundstellen entfernt.")

    def jump_group(self):
        key = self.selected_key()
        if not self.can_review() or not key:
            return
        if key in REGION_KEYS:
            position = self.region_jump[1] + 1 if self.region_jump and self.region_jump[0] == key else 0
            self.show_region(key, position)
            return
        entries = self.groups[key]
        current_index = self.group_jump[1] + 1 if self.group_jump and self.group_jump[0] == key else 0
        index = current_index % len(entries)
        self.group_jump = (key, index)
        self.show_group_position(key, index)

    def show_group_position(self, key, index):
        entries = self.groups[key]
        doc, page, _ = entries[index]
        if self.current is None or self.current[1] is not page:
            self.goto(f"d{self.sources.index(doc.source)}p{page.index}")
        else:
            self.describe_group(key, entries, entries[index][2], self.actions.get(key, self.default.get()))

    def add_term(self):
        key = self.selected_key()
        initial = ""
        if key in self.groups:
            _, page, hit = self.groups[key][0]
            initial = " ".join(hit.value(page.text).split())
        term = simpledialog.askstring("Begriff suchen", "Wortlaut in allen analysierten Dateien markieren",
                                      initialvalue=initial, parent=self.root)
        if term and term.strip():
            term = " ".join(term.split())
            category = key[0] if key and term == initial else "BEGRIFF"
            self.dirty = True
            if not any(normalize(entry.term) == normalize(term) and entry.category == category
                       for entry in self.case_glossary):
                self.case_glossary.append(Entry(term, MARK, category, SUGGEST))
            self.reapply_glossary()
            found = sum(1 for entries in self.groups.values() for _, page, hit in entries
                        if normalize(hit.value(page.text)) == normalize(term))
            self.status.set(f"«{term[:40]}» ist im Fall {found} Mal markiert. Der Begriff steht im Fallglossar.")

    def add_text_mask(self, event=None):
        if not self.current:
            self.status.set("Zuerst eine analysierte Seite öffnen.")
            return
        if self.show_clean.get():
            self.show_clean.set(False)
            self.refresh_preview()
        self.tabs.select(1)
        if not self.text.tag_ranges("sel"):
            self.text.focus_set()
            self.status.set("Text im Lesetext markieren und erneut «Auswahl markieren …» wählen.")
            return
        page = self.current[1]
        start = len(self.text.get("1.0", "sel.first"))
        end = len(self.text.get("1.0", "sel.last"))
        if event is None:
            x, y = self.text.winfo_pointerxy()
            event = type("Position", (), {"x_root": x, "y_root": y})()
        self.selection_menu(event, page, start, end)

    def link_alias(self):
        key = self.selected_key()
        if key not in self.groups:
            return
        _, page, hit = self.groups[key][0]
        canonical = simpledialog.askstring("Schreibweise verknüpfen",
                                           f"Hauptschreibweise für diese Fundstelle ({LABELS[key[0]]})",
                                           parent=self.root)
        if canonical and canonical.strip() and key in self.groups:
            try:
                canonical = canonical.strip()
                root_key = (key[0], normalize(canonical))
                current = self.draft.assignments.get(assignment_key(key))
                target = self.draft.assignments.get(assignment_key(root_key))
                if assignment_key(key) in self.draft.exported and not target:
                    self.draft.connect(root_key, current)
                else:
                    target = target or self.draft.identifier(key[0], canonical, root_key)
                    self.apply_link(key, target)
                    return
                self.draft.confirm(root_key)
                self.decide(key, PSEUDONYM, resolved=True)
                self.status.set("Schreibweisen derselben Entität verknüpft.")
            except WorkError as error:
                self.error(str(error))

    def edit_identifier(self, key=None):
        key = key or self.selected_key()
        if key not in self.groups:
            return
        code = self.code_for(key)
        if code in self.draft.locked:
            self.status.set(f"{code} wurde bereits ausgegeben. Weitere Schreibweisen können verknüpft werden.")
            return
        _, page, hit = self.groups[key][0]
        value = " ".join(hit.value(page.text).split())
        editor = CodeEditor(self.root, code, value)
        if editor.result and (key not in self.groups or self.draft.assignments.get(assignment_key(key)) != code):
            self.status.set("Der Fall hat sich während der Bearbeitung geändert. Bitte die Kennung erneut prüfen.")
            return
        if editor.result:
            try:
                actual = self.draft.edit(key, value, editor.result)
                self.decide(key, PSEUDONYM, resolved=True)
                self.status.set(f"{actual} ist bei allen Fundstellen dieser Entität vorgesehen.")
            except WorkError as error:
                self.error(str(error))

    def unlink_selected(self):
        key = self.selected_key()
        if key in self.groups and self.shared_code(key):
            self.release_alias(key)
        else:
            self.status.set("Eine verknüpfte Schreibweise (≈ oder ↔) auswählen.")

    def link_code(self, key=None):
        key = key or self.selected_key()
        if key not in self.groups:
            self.status.set("Zuerst die Schreibweise auswählen, die verknüpft werden soll.")
            return
        if assignment_key(key) in self.draft.exported:
            self.status.set("Bereits exportiert. Bitte die neue Schreibweise auswählen und mit dieser verknüpfen.")
            return
        _, page, hit = self.groups[key][0]
        current = self.draft.assignments.get(assignment_key(key))
        labels = {}
        for code, value in sorted(self.draft.originals.items()):
            if code == current and not self.shared_code(key):
                continue
            state = " · exportiert" if code in self.draft.locked else ""
            labels[f"{code} · {' '.join(value.split())[:72]}{state}"] = code
        if not labels:
            self.status.set("Keine weitere Kennung vorhanden. Über Mehr eine Hauptschreibweise angeben.")
            return
        originals = self.draft.originals.copy()
        option = CodeChoice(self.root, labels, hit.value(page.text), key[0])
        if option.result:
            if key not in self.groups or originals.get(option.result) != self.draft.originals.get(option.result):
                self.status.set("Während der Analyse hat sich die Zielkennung geändert. Bitte erneut auswählen.")
                return
            self.apply_link(key, option.result)

    def apply_link(self, key, code):
        previous = self.draft.assignments.get(assignment_key(key))
        if previous and previous != code and normalize(self.draft.originals[previous]) == key[1]:
            # Eine bereits fest mit anderen Schreibweisen verknüpfte Hauptform darf nicht zwei
            # verschiedene Rückübersetzungen für denselben Namen hinterlassen.
            if any(assigned == previous and other != assignment_key(key) and other in self.draft.pinned
                   for other, assigned in self.draft.assignments.items()):
                self.status.set("Bitte zuerst die fest verknüpften Varianten der Hauptschreibweise lösen.")
                return
        try:
            self.draft.connect(key, code, single=True)
        except WorkError as error:
            self.error(str(error))
            return
        self.separated.discard(key)
        self.inherited.pop(key, None)
        self.inherited = {child: owner for child, owner in self.inherited.items() if owner != key}
        self.decide(key, PSEUDONYM, resolved=True)
        self.status.set(f"Verknüpft mit {code} · {self.draft.originals[code][:60]}.")

    def edit_span(self, key=None):
        key = key or self.selected_key()
        if not self.can_review() or key not in self.groups:
            self.status.set("Zuerst einen Treffer auswählen.")
            return
        active = self.focused_hit()
        locations = self.groups[key]
        _, page, hit = next((item for item in locations if item[2] is active), locations[0])
        editor = SpanEditor(self.root, page.text, hit.start, hit.end)
        if editor.result is not None:
            self.replace_hit_span(page, hit, *editor.result)

    def replace_hit_span(self, page, hit, start, end):
        if (start, end) == (hit.start, hit.end):
            return
        if not self.can_review() or not 0 <= start < end <= len(page.text) or not page.text[start:end].strip():
            return
        index = next((i for i, item in enumerate(page.hits) if item is hit), None)
        if index is None:
            self.status.set("Die Analyse hat diese Fundstelle aktualisiert. Bitte erneut auswählen.")
            return
        edited = replace(hit, start=start, end=end, source="Treffergrenze", canonical="")
        page.hits[index] = edited
        page.hits.sort(key=lambda item: (item.start, item.end, item.category))
        old_key, new_key = hit.key(page.text), edited.key(page.text)
        action = self.actions.get(old_key)
        if action in (BLACK, REMOVE):
            self.actions.setdefault(new_key, action)
        self.dirty = True
        self.reopen_review(page)
        self.show_clean.set(False)
        self.regroup()
        self.select_group(new_key)
        position = next(i for i, (_, _, item) in enumerate(self.groups[new_key]) if item is edited)
        self.group_jump = new_key, position
        self.show_group_position(new_key, position)
        self.status.set("Fundstelle angepasst. Die Kennung für diese Schreibweise prüfen.")

    def separate_occurrence(self, key, action=PSEUDONYM):
        if key not in self.groups:
            return
        occurrences = self.groups[key]
        active = self.focused_hit()
        doc, page, hit = next((item for item in occurrences if item[2] is active), occurrences[0])
        scope = f"{doc.source_digest or doc.digest}:{page.index}:{hit.start}:{hit.end}:einzeln"
        replacement = replace(hit, scope=scope, conflict="")
        page.hits[page.hits.index(hit)] = replacement
        new_key = replacement.key(page.text)
        self.regroup()
        self.decide(new_key, action, resolved=True)
        self.select_group(new_key)
        self.status.set("Diese Fundstelle hat jetzt eine eigene Kennung." if action == PSEUDONYM else
                        "Diese Fundstelle wird im Export belassen.")

    # -- Unterschriften und Bildbereiche ----------------------------------

    def show_region(self, key, position):
        entries = self.region_groups.get(key, [])
        if not entries:
            return
        position %= len(entries)
        self.region_jump = (key, position)
        doc, page, item = entries[position]
        box = item.box if hasattr(item, "box") else item
        self.focused_region = (page, box)
        kind = "Unterschrift" if key == SIGNATURE_KEY else "Von Hand geschwärzter Bereich"
        decision = self.actions.get(key)
        state = ("wird belassen" if decision == KEEP else "wird geschwärzt") if key == SIGNATURE_KEY else "wird geschwärzt"
        self.group_info.set(f"{kind} {position + 1} von {len(entries)} · {state} · Rechtsklick: einzeln entfernen")
        self.group_context.set(f"{doc.source.name[:38]} · Seite {page.index + 1}")
        self.show_clean.set(False)
        if self.current is None or self.current[1] is not page:
            self.goto(f"d{self.sources.index(doc.source)}p{page.index}")
        else:
            self.refresh_preview()
        self.tabs.select(0)
        self.canvas.yview_moveto(max(0.0, box.top - 0.2))

    def decide_region(self, key, action, advance=False):
        if key == SIGNATURE_KEY:
            self.actions[key] = KEEP if action == KEEP else BLACK
            for _, page, _ in self.region_groups.get(key, []):
                self.reopen_review(page)
            self.status.set("Alle erkannten Unterschriften werden belassen." if action == KEEP else
                            "Alle erkannten Unterschriften werden geschwärzt.")
        elif action == KEEP:
            self.remove_region(key)
            return
        self.dirty = True
        self.refresh_marks()
        if advance:
            self.review_move(1, open_only=True)

    def remove_region(self, key):
        """Entfernt die gerade gezeigte Unterschrift oder den gezeigten Bildbereich."""
        if not self.region_jump or self.region_jump[0] != key:
            self.status.set("Zuerst einen Bereich in der Liste oder Seitenansicht auswählen.")
            return
        entries = self.region_groups.get(key, [])
        position = self.region_jump[1]
        if position >= len(entries):
            return
        _, page, item = entries[position]
        if key == SIGNATURE_KEY:
            page.regions = [region for region in page.regions if region is not item]
        else:
            page.masks = [box for box in page.masks if box is not item]
        self.dirty = True
        self.reopen_review(page)
        self.focused_region = None
        self.region_jump = None
        self.regroup()
        self.refresh_preview()
        self.update_summary()
        self.status.set("Unterschrift entfernt. Sie wird nicht geschwärzt." if key == SIGNATURE_KEY else
                        "Bildbereich entfernt.")

    def region_menu(self, menu, key):
        if key == SIGNATURE_KEY:
            menu.add_command(label="Alle Unterschriften schwärzen", command=lambda: self.decide_region(key, BLACK))
            menu.add_command(label="Alle Unterschriften belassen", command=lambda: self.decide_region(key, KEEP))
            menu.add_command(label="Diese Unterschrift entfernen (keine Unterschrift)",
                             command=lambda: self.remove_region(key))
        else:
            menu.add_command(label="Diesen Bereich entfernen", command=lambda: self.remove_region(key))
        menu.add_command(label="Nächster Bereich", command=self.jump_group)

    def popup(self, menu, event):
        if self.context_popup:
            self.context_popup.destroy()
        self.context_popup = menu
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def hit_menu(self, menu, key):
        menu.add_command(label="Vorschlag annehmen · weiter",
                         command=lambda: self.decide(key, self.default.get(), advance=True))
        menu.add_command(label="Vorschlag ablehnen · weiter", command=lambda: self.decide(key, KEEP, advance=True))
        choices = tk.Menu(menu, tearoff=False)
        for action in ACTIONS:
            choices.add_command(label=action, command=lambda action=action: self.decide(key, action))
        menu.add_cascade(label="Aktion für alle Fundstellen", menu=choices)
        menu.add_separator()
        menu.add_command(label="Kennung bearbeiten", command=lambda: self.edit_identifier(key))
        menu.add_command(label="Treffergrenzen ändern …", command=lambda: self.edit_span(key))
        menu.add_command(label="Mit vorhandener Kennung verknüpfen", command=lambda: self.link_code(key))
        menu.add_command(label="Hauptschreibweise angeben", command=self.link_alias)
        menu.add_command(label="Diese Fundstelle als eigene Entität führen", command=lambda: self.separate_occurrence(key))
        menu.add_command(label="Nur diese Fundstelle belassen", command=lambda: self.separate_occurrence(key, KEEP))
        if self.shared_code(key) and assignment_key(key) not in self.draft.exported:
            menu.add_command(label="Verknüpfung lösen", command=lambda: self.release_alias(key))
        menu.add_separator()
        menu.add_command(label="Ins Glossar: immer kennzeichnen …", command=lambda: self.add_to_glossary(key, MARK),
                         state="disabled" if self.busy else "normal")
        menu.add_command(label="Ins Glossar: nie vorschlagen …", command=lambda: self.add_to_glossary(key, EXCLUDE),
                         state="disabled" if self.busy else "normal")
        menu.add_command(label="Nächste Fundstelle", command=self.jump_group)

    def group_context_menu(self, event):
        if not self.can_review():
            return "break"
        row = self.group_tree.identify_row(event.y)
        if row:
            key = self.group_rows[row]
            self.select_group(key)
            menu = tk.Menu(self.root, tearoff=False)
            if key in REGION_KEYS:
                self.region_menu(menu, key)
            else:
                self.hit_menu(menu, key)
            return self.popup(menu, event)
        return "break"

    def file_context(self, event):
        if self.busy:
            return "break"
        row = self.file_tree.identify_row(event.y)
        if not row:
            return "break"
        self.goto(row)
        index = self.doc_rows.get(row, self.page_rows.get(row, (None,))[0])
        if index is None:
            return "break"
        source = self.sources[index]
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="Seite anzeigen", command=self.select_page)
        menu.add_command(label="Nur diese Datei exportieren", command=lambda: self.export(source))
        menu.add_command(label="Datei aus dem Fall entfernen", command=self.remove)
        return self.popup(menu, event)

    def canvas_context(self, event):
        if not self.can_review() or not self.current or self.image is None:
            return "break"
        menu = tk.Menu(self.root, tearoff=False)
        if not self.show_clean.get():
            page = self.current[1]
            width, height = self.display_size
            if not width or not height:
                return "break"
            offset_x, offset_y = self.image_origin
            x = (self.canvas.canvasx(event.x) - offset_x) / width
            y = (self.canvas.canvasy(event.y) - offset_y) / height
            found = self.item_at(page, x, y)
            if found and found[0] == "hit":
                self.context_hit(menu, found[1])
            elif found:
                key = SIGNATURE_KEY if found[0] == "region" else MASK_KEY
                position = next((index for index, entry in enumerate(self.region_groups.get(key, []))
                                 if entry[2] is found[1]), 0)
                self.region_jump = (key, position)
                self.select_group(key)
                self.show_region(key, position)
                self.region_menu(menu, key)
                menu.add_separator()
        menu.add_command(label="Exportvorschau wechseln", command=self.toggle_preview)
        menu.add_command(label="Letzten Bereich zurücknehmen", command=self.undo_mask)
        menu.add_command(label="Ganze Seite schwärzen", command=self.mask_page)
        menu.add_command(label="Seite geprüft · weiter", command=self.approve)
        return self.popup(menu, event)

    def text_context(self, event):
        if not self.can_review() or not self.current:
            return "break"
        menu = tk.Menu(self.root, tearoff=False)
        if not self.show_clean.get():
            page = self.current[1]
            index = self.text.index(f"@{event.x},{event.y}")
            position = len(self.text.get("1.0", index))
            match = next((hit for hit in page.hits if hit.start <= position < hit.end), None)
            if match:
                self.context_hit(menu, match)
            if self.text.tag_ranges("sel"):
                menu.add_command(label="Auswahl markieren …", command=lambda: self.add_text_mask(event))
        menu.add_command(label="Exportvorschau wechseln", command=self.toggle_preview)
        return self.popup(menu, event)

    def context_hit(self, menu, hit):
        key = hit.key(self.current[1].text)
        self.select_group(key)
        index = next((index for index, (_, _, candidate) in enumerate(self.groups[key]) if candidate is hit), 0)
        self.group_jump = (key, index)
        self.hit_menu(menu, key)
        menu.add_separator()

    def refresh_marks(self):
        self.renumber()
        self.draw_groups()
        if self.selected_key() in self.groups:
            self.group_selected()
        else:
            self.refresh_preview()

    def default_changed(self):
        self.dirty = True
        for doc in self.documents:
            for page in doc.pages:
                if page.approved and any(hit.key(page.text) not in self.actions for hit in page.hits):
                    self.reopen_review(page)
        self.update_summary()
        self.refresh_marks()

    def reopen_review(self, page):
        if not page.approved:
            return
        page.approved = False
        row = self.page_lookup.get(id(page))
        if row:
            prefix = "⚠  " if page.note else "     "
            self.file_tree.item(row, text=f"{prefix}Seite {page.index + 1}", tags=("warning",) if page.note else ())

    def focused_hit(self):
        key = self.selected_key()
        if key and self.current and key in self.groups:
            entries = self.groups[key]
            if self.group_jump and self.group_jump[0] == key and self.group_jump[1] < len(entries):
                _, page, hit = entries[self.group_jump[1]]
                if page is self.current[1]:
                    return hit
            return next((hit for _, page, hit in entries if page is self.current[1]), None)
        return None

    def scroll_to_group(self):
        hit = self.focused_hit()
        if hit is None or not self.current:
            return
        page = self.current[1]
        boxes = page.boxes(hit)
        if boxes and self.image:
            self.canvas.yview_moveto(max(0.0, min(box.top for box in boxes) - 0.22))
        if not self.show_clean.get():
            start = tk_length(page.text[:hit.start], self.root)
            self.text.see(f"1.0 + {start} chars")

    def refresh_preview(self):
        if self.current:
            doc, page = self.current
            self.page_title.set(f"{doc.source.name[:50]}  ·  Seite {page.index + 1}")
            self.page_note.set(
                "Exportvorschau · zeigt die geplanten Änderungen" if self.show_clean.get() else
                "Visuell geprüft" if page.approved else
                (page.note + " · Rechteck ziehen oder Prüfung bestätigen" if page.note else
                 "Original · orange markiert · fehlende Schwärzung als Rechteck ziehen")
            )
            cleaned = self.show_clean.get()
            uncertain_count = len(page.uncertain())
            self.ocr_button.configure(text=f"OCR-Zweifel ({uncertain_count})" if uncertain_count else "OCR-Zweifel")
            self.ocr_button.state(["!disabled"] if uncertain_count and self.image is not None else ["disabled"])
            masks = (tuple(page.masks), tuple(page.regions), self.actions.get(SIGNATURE_KEY))
            if self.preview_plan_page is not page or self.preview_plan_masks != masks:
                if self.preview_plan_page is not page:
                    self.preview_tags = None
                self.effective_codes.clear()
                self.clean_text, self.preview_overlays = plan(
                    page, self.actions, self.default.get(), self.draft, self.effective_codes,
                )
                self.preview_plan_page = page
                self.preview_plan_masks = masks
            self.set_preview_text(self.clean_text if cleaned else page.text, (id(page), cleaned))
            if not cleaned:
                if self.preview_tags != id(page):
                    self.text.tag_remove("hit", "1.0", "end")
                    ranges = []
                    for hit in page.hits:
                        if self.actions.get(hit.key(page.text), self.default.get()) != KEEP:
                            ranges.extend(self.hit_text_range(page, hit))
                    if ranges:
                        self.text.tag_add("hit", *ranges)
                    self.preview_tags = id(page)
                self.text.tag_remove("selected_hit", "1.0", "end")
                focused = self.focused_hit()
                if focused:
                    self.text.tag_add("selected_hit", *self.hit_text_range(page, focused))
        else:
            self.image = None
            self.preview_overlays = []
            self.preview_plan_page = None
            self.effective_codes.clear()
            self.page_title.set("Seitenprüfung")
            self.page_note.set("")
            self.ocr_button.configure(text="OCR-Zweifel")
            self.ocr_button.state(["disabled"])
            self.set_preview_text("", None)
        self.draw_canvas()

    def set_preview_text(self, content, page_key):
        rendered = (page_key, content)
        if rendered == self.preview_text:
            return
        self.preview_text = rendered
        self.preview_tags = None
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self.text.configure(state="disabled")

    def hit_text_range(self, page, hit):
        if page.text.isascii():
            start, end = hit.start, hit.end
        else:
            start = tk_length(page.text[:hit.start], self.root)
            end = start + tk_length(page.text[hit.start:hit.end], self.root)
        return f"1.0 + {start} chars", f"1.0 + {end} chars"

    def queue_canvas(self, event):
        if self.canvas_timer is None:
            self.canvas_timer = self.root.after_idle(self.redraw_canvas)

    def redraw_canvas(self):
        self.canvas_timer = None
        self.draw_canvas()

    def jump_uncertain(self):
        if not self.can_review() or not self.current or self.image is None:
            return
        words = self.current[1].uncertain()
        if not words:
            return
        self.uncertain_word = 0 if self.uncertain_word is None else (self.uncertain_word + 1) % len(words)
        self.show_clean.set(False)
        self.tabs.select(0)
        self.refresh_preview()
        box = words[self.uncertain_word].box
        self.canvas.yview_moveto(max(0, box.top - 0.18))
        self.status.set(f"OCR-Zweifel {self.uncertain_word + 1} von {len(words)} · Original mit Lesetext vergleichen.")

    def change_zoom(self, amount):
        old = self.zoom.get()
        self.zoom.set(max(75, min(250, old + amount)))
        if self.current and (old > 125) != (self.zoom.get() > 125):
            self.select_page()
        else:
            self.draw_canvas()

    def draw_canvas(self):
        if not hasattr(self, "canvas") or self.drag:
            return
        canvas = self.canvas
        if self.image is None or not self.current:
            canvas.delete("all")
            self.canvas_raster = None
            self.canvas_source = None
            self.drawn_overlays = None
            self.picture = None
            self.display_size = (0, 0)
            instruction = ("Dateien oder Ordner hierher ziehen\noder oben Dateien hinzufügen wählen."
                           if not self.sources else "Eine analysierte Seite aus der Fallakte wählen.")
            canvas.create_text(18, 18, anchor="nw", text=instruction, fill=MUTED,
                               font=("Segoe UI", 11), width=max(100, canvas.winfo_width() - 35))
            canvas.configure(scrollregion=(0, 0, 0, 0))
            return
        page = self.current[1]
        width = max(180, int((canvas.winfo_width() - 28) * self.zoom.get() / 100))
        height = max(1, int(self.image.height * width / self.image.width))
        if height > 4500:
            width, height = max(1, width * 4500 // height), 4500
        offset = (max(11, (canvas.winfo_width() - width) // 2), 11)
        self.image_origin = offset
        self.display_size = (width, height)
        overlays = tuple(self.preview_overlays)
        cleaned = self.show_clean.get()
        raster = (width, height, offset, cleaned, overlays if cleaned else ())
        if self.canvas_source is not self.image or raster != self.canvas_raster:
            displayed = self.image.resize((width, height), Image.Resampling.LANCZOS)
            if cleaned:
                displayed = burn(displayed, overlays)
            self.picture = ImageTk.PhotoImage(displayed)
            canvas.delete("all")
            canvas.create_image(*offset, anchor="nw", image=self.picture)
            canvas.configure(scrollregion=(0, 0, max(canvas.winfo_width(), offset[0] + displayed.width + 11),
                                           displayed.height + 22))
            self.canvas_raster = raster
            self.canvas_source = self.image
            self.drawn_overlays = None
        if cleaned:
            return
        marking_key = (id(page), overlays, tuple(page.regions))
        if self.drawn_overlays != marking_key:
            canvas.delete("marks")
            for word in page.uncertain():
                self.outline(word.box, "marks", outline="#6d4bd8", width=1, dash=(3, 2))
            for box, _, _ in overlays:
                self.outline(box, "marks", outline="#c87212", width=2)
            for region in page.regions:
                self.outline(region.box, "marks", outline="#b0283a", width=2, dash=(6, 3))
            self.drawn_overlays = marking_key
        canvas.delete("focus")
        hit = self.focused_hit()
        for box in page.boxes(hit) if hit else ():
            self.outline(box, "focus", outline=GREEN, width=3)
        if self.focused_region and self.focused_region[0] is page:
            self.outline(self.focused_region[1], "focus", outline=GREEN, width=3)
        if self.uncertain_word is not None:
            words = page.uncertain()
            if self.uncertain_word < len(words):
                self.outline(words[self.uncertain_word].box, "focus", outline="#6d4bd8", width=3)

    def outline(self, box, tag, **options):
        x, y = self.image_origin
        width, height = self.display_size
        self.canvas.create_rectangle(x + box.left * width, y + box.top * height,
                                     x + box.right * width, y + box.bottom * height,
                                     tags=(tag,), **options)

    def start_drag(self, event):
        if not self.can_review() or self.image is None or self.show_clean.get():
            return
        self.canvas.focus_set()
        self.drag = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        self.drag_shape = self.canvas.create_rectangle(*self.drag, *self.drag, outline=GREEN, width=3)

    def during_drag(self, event):
        if self.drag:
            self.canvas.coords(self.drag_shape, *self.drag, self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))

    def end_drag(self, event):
        if not self.drag:
            return
        x0, y0 = self.drag
        self.drag = None
        self.canvas.delete(self.drag_shape)
        self.drag_shape = None
        x1, y1 = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        width, height = self.display_size
        offset_x, offset_y = self.image_origin
        if abs(x1 - x0) <= 4 and abs(y1 - y0) <= 4:
            # Ein Klick wählt die Schwärzung oder Fundstelle unter dem Mauszeiger.
            self.canvas_click((x1 - offset_x) / width, (y1 - offset_y) / height)
            return
        box = Box(max(0, (min(x0, x1) - offset_x) / width), max(0, (min(y0, y1) - offset_y) / height),
                  min(1, (max(x0, x1) - offset_x) / width), min(1, (max(y0, y1) - offset_y) / height))
        if box.area <= 2e-6:
            self.refresh_preview()
            return
        page = self.current[1]
        covered = sorted((word for word in page.words if word.box and word.box.overlap(box) > 0.5 * word.box.area),
                         key=lambda word: word.start)
        if covered and sum(word.box.overlap(box) for word in covered) >= 0.3 * box.area:
            # Über Text gezogen: als Textauswahl übernehmen, damit sie in den Vorschlägen erscheint und an allen
            # Fundstellen gleich behandelt wird.
            self.draw_canvas()
            self.selection_menu(event, page, covered[0].start, covered[-1].end, box)
            return
        self.add_mask(page, box)

    def add_mask(self, page, box):
        page.masks.append(box)
        self.dirty = True
        self.reopen_review(page)
        self.regroup()
        self.focused_region = (page, box)
        self.region_jump = (MASK_KEY, next(index for index, entry in enumerate(self.region_groups[MASK_KEY])
                                           if entry[2] is box))
        self.update_summary()
        self.refresh_preview()
        self.status.set("Bildbereich geschwärzt. Er steht in den Vorschlägen unter «Von Hand geschwärzte Bildbereiche».")

    def canvas_click(self, x, y):
        if not self.current:
            return
        page = self.current[1]
        found = self.item_at(page, x, y)
        if found is None:
            self.status.set("Keine Schwärzung an dieser Stelle. Zum Schwärzen ein Rechteck ziehen.")
            return
        kind, item = found
        if kind == "hit":
            key = item.key(page.text)
            if key not in self.groups:
                return
            position = next((index for index, entry in enumerate(self.groups[key]) if entry[2] is item), 0)
            self.group_jump = (key, position)
            self.focused_region = None
            if self.selected_key() == key:
                self.describe_group(key, self.groups[key], item, self.actions.get(key, self.default.get()))
            else:
                self.select_group(key)
        else:
            key = SIGNATURE_KEY if kind == "region" else MASK_KEY
            position = next((index for index, entry in enumerate(self.region_groups.get(key, []))
                             if entry[2] is item), 0)
            self.region_jump = (key, position)
            self.select_group(key)
            self.show_region(key, position)

    def page_items(self, page):
        """Klickbare Rechtecke einer Seite; zwischengespeichert, solange sich Treffer und Masken nicht ändern."""
        signature = (id(page), hash(tuple(page.hits)), tuple(page.regions), tuple(page.masks))
        cached = getattr(self, "items_cache", None)
        if cached and cached[0] == signature:
            return cached[1]
        items = []
        for hit in page.hits:
            for box in page.boxes(hit):
                items.append((box, "hit", hit))
        items.extend((region.box, "region", region) for region in page.regions)
        items.extend((box, "mask", box) for box in page.masks if box != Box(0, 0, 1, 1))
        self.items_cache = (signature, items)
        return items

    def item_at(self, page, x, y):
        """Fundstelle, Unterschrift oder Bildbereich an einer Bildposition (kleinster zuerst)."""
        candidates = [(box.area, kind, item) for box, kind, item in self.page_items(page)
                      if box.left <= x <= box.right and box.top <= y <= box.bottom]
        if not candidates:
            return None
        _, kind, item = min(candidates, key=lambda candidate: candidate[0])
        return kind, item

    def canvas_hover(self, event):
        if self.drag or not self.current or self.image is None or self.show_clean.get():
            return
        width, height = self.display_size
        if not width or not height:
            return
        offset_x, offset_y = self.image_origin
        x = (self.canvas.canvasx(event.x) - offset_x) / width
        y = (self.canvas.canvasy(event.y) - offset_y) / height
        cursor = "hand2" if self.item_at(self.current[1], x, y) else "tcross"
        if str(self.canvas.cget("cursor")) != cursor:
            self.canvas.configure(cursor=cursor)

    # -- Textauswahl als Vorschlag ------------------------------------------

    def selection_menu(self, event, page, start, end, box=None):
        value = " ".join(page.text[start:end].split())
        if not value:
            return
        menu = tk.Menu(self.root, tearoff=False)
        shown = value if len(value) <= 40 else value[:37] + "…"
        menu.add_command(label=f"«{shown}» schwärzen · alle Fundstellen",
                         command=lambda: self.mark_value(page, start, end, "BEGRIFF", BLACK))
        for category in ("PERSON", "FIRMA", "ORG", "ADRESSE"):
            menu.add_command(label=f"Als {LABELS[category]} kennzeichnen · alle Fundstellen",
                             command=lambda category=category: self.mark_value(page, start, end, category, PSEUDONYM))
        more = tk.Menu(menu, tearoff=False)
        for category in SELECTION_CATEGORIES:
            if category not in ("PERSON", "FIRMA", "ORG", "ADRESSE"):
                more.add_command(label=LABELS[category],
                                 command=lambda category=category: self.mark_value(page, start, end, category, PSEUDONYM))
        menu.add_cascade(label="Als andere Kategorie kennzeichnen", menu=more)
        menu.add_command(label=f"«{shown}» entfernen · alle Fundstellen",
                         command=lambda: self.mark_value(page, start, end, "BEGRIFF", REMOVE))
        if box is not None:
            menu.add_separator()
            menu.add_command(label="Nur diesen Bildbereich schwärzen", command=lambda: self.add_mask(page, box))
        menu.add_command(label="Abbrechen", command=lambda: None)
        self.popup(menu, event)

    def mark_value(self, page, start, end, category, action):
        """Übernimmt eine Auswahl als Vorschlag und wendet sie auf alle gleichen Fundstellen im Fall an."""
        while start < end and page.text[start].isspace():
            start += 1
        while end > start and page.text[end - 1].isspace():
            end -= 1
        value = " ".join(page.text[start:end].split())
        if not value:
            return
        hit = Hit(start, end, category, "Textauswahl")
        page.hits = [item for item in page.hits if not (item.start >= start and item.end <= end
                                                         and item.source not in ("Textauswahl", "Glossar"))]
        page.hits.append(hit)
        page.hits.sort(key=lambda item: (item.start, item.end, item.category))
        key = hit.key(page.text)
        self.actions[key] = action
        self.dirty = True
        self.reopen_review(page)
        if len(re.sub(r"\W", "", value)) >= 2 and not any(
                normalize(entry.term) == normalize(value) and entry.category == category for entry in self.case_glossary):
            self.case_glossary.append(Entry(value, MARK, category, action))
        self.reapply_glossary(quiet=True)
        count = len(self.groups.get(key, ()))
        self.group_jump = (key, next((index for index, entry in enumerate(self.groups.get(key, ()))
                                      if entry[2] is hit), 0))
        self.select_group(key)
        self.status.set(f"«{value[:40]}» ist an {count} Fundstellen markiert ({LABELS[category]} · {action}) "
                        "und steht in den Änderungsvorschlägen.")

    def undo_mask(self):
        if self.current and self.current[1].masks:
            self.current[1].masks.pop()
            self.dirty = True
            self.reopen_review(self.current[1])
            self.focused_region = None
            self.collect_regions()
            self.draw_groups()
            self.update_summary()
            self.refresh_preview()

    def mask_page(self):
        if self.current and self.image is not None:
            self.items_cache = None
            self.current[1].masks.append(Box(0, 0, 1, 1))
            self.dirty = True
            self.reopen_review(self.current[1])
            self.update_summary()
            self.refresh_preview()

    def approve(self):
        if self.current and self.image is not None:
            doc, page = self.current
            page.approved = True
            self.dirty = True
            row = f"d{self.sources.index(doc.source)}p{page.index}"
            self.file_tree.item(row, text=f"✓  Seite {page.index + 1}", tags=("done",))
            self.update_summary()
            self.refresh_preview()
            if not page.note or not self.next_review(quiet=True):
                self.step_page(1)
            self.status.set("Seite visuell geprüft.")

    def export(self, only_source=None):
        if self.busy:
            return
        known = {doc.source: doc for doc in self.documents}
        sources = {path for path in self.sources if
                   (path == only_source if only_source is not None else
                    not self.only_new.get() or path not in known or casefile.identity(known[path]) not in self.exported)}
        if not sources:
            self.status.set("Keine neuen Dateien für diesen Export. Für einen Gesamtexport die Auswahl ändern.")
            return
        if any(path not in known for path in sources):
            self.error("Bitte zuerst die ausgewählten Dateien analysieren.")
            return
        docs = [doc for doc in self.documents if doc.source in sources]
        if any(doc.error for doc in docs):
            self.error("Bitte Dateien mit Lesefehlern erneut analysieren oder aus der Fallakte entfernen.")
            return
        if any(not doc.complete for doc in docs):
            self.error("Bitte die angehaltene Analyse fortsetzen, bevor du exportierst.")
            return
        # Vor dem Export werden alle Entscheidungen noch einmal auf den ganzen Fall angewendet, damit dieselbe
        # Angabe überall gleich gekennzeichnet ist.
        added, unmarked, _, ambiguous = self.consistency_check(interactive=False)
        if ambiguous:
            relevant = next((key for key in ambiguous if any(
                doc.source in sources for doc, _, _ in self.groups[key])), None)
            if relevant:
                self.select_group(relevant)
                self.error("Mehrdeutige Kurzform. Bitte die passende Kennung verknüpfen, eine eigene Kennung "
                           "annehmen oder die Fundstelle schwärzen.")
                return
        if unmarked and messagebox.askyesno(
                "Fall abgleichen", f"{len(unmarked)} Stellen lauten gleich wie bereits markierte Angaben, sind aber "
                "nicht markiert. Vor dem Export ebenfalls markieren?", parent=self.root):
            self.add_unmarked(unmarked)
            added += len(unmarked)
        if added:
            self.status.set(f"Fallabgleich vor dem Export: {added} Fundstellen ergänzt.")
        docs = [doc for doc in self.documents if doc.source in sources]
        conflicts = [hit.key(page.text) for doc in docs for page in doc.pages for hit in page.hits
                     if hit.conflict and hit.key(page.text) not in self.actions and self.default.get() == PSEUDONYM]
        if conflicts:
            self.select_group(conflicts[0])
            self.error("Bitte zuerst den mehrdeutigen Treffer bearbeiten, mit einer Kennung verknüpfen oder schwärzen.")
            return
        if self.next_review(quiet=True, sources=sources):
            self.error("Bitte die markierten Seiten im Originalbild prüfen und jeweils bestätigen.")
            return
        chosen = tuple(name for name, flag in self.format_vars.items() if flag.get())
        if not chosen:
            self.error("Bitte mindestens ein Ausgabeformat auswählen.")
            return
        if self.vault is None and any(self.actions.get(hit.key(page.text), self.default.get()) == PSEUDONYM
                                      for doc in docs for page in doc.pages for hit in page.hits):
            self.new_vault()
            if not self.vault:
                return
        pending = {hit.key(page.text) for doc in docs for page in doc.pages for hit in page.hits
                   if hit.key(page.text) not in self.actions}
        confirmation = f"{len(docs)} Dateien geprüft und für den Export freigeben?"
        if ORIGINAL_FORMAT in chosen:
            confirmation += "\n\nDie ursprünglichen Dateinamen bleiben erhalten. Sie können vertrauliche Angaben enthalten."
        if pending:
            confirmation += f"\n\n{len(pending)} offene Vorschläge übernehmen die Aktion «{self.default.get()}»."
        signatures = sum(len(page.regions) for doc in docs for page in doc.pages)
        if signatures and self.actions.get(SIGNATURE_KEY) != KEEP:
            confirmation += f"\n\n{signatures} erkannte Unterschriften werden geschwärzt."
        if not messagebox.askyesno(
            "Fall freigeben",
            confirmation,
            parent=self.root
        ):
            return
        folder = filedialog.askdirectory(parent=self.root, title="Zielordner für bereinigte Dateien",
                                         initialdir=os.environ.get("LOCALAPPDATA", str(Path.home())))
        if folder:
            actions = {**self.actions, **{key: self.default.get() for key in pending}}
            vault, default = self.vault, self.default.get()
            keep_images = self.keep_images.get()
            self.renumber()
            draft = self.draft.fork()
            exported = self.exported | {casefile.identity(doc) for doc in docs}
            save_case = self.case_save_task(exported, actions) if vault else None
            report = []

            def write():
                dest = export_case(docs, Path(folder), chosen, actions, default, vault,
                                   self.notify_progress, self.cancelled.is_set, draft, report,
                                   keep_images=keep_images)
                save_error = False
                if save_case:
                    try:
                        save_case()
                    except (OSError, ValueError, WorkError):
                        save_error = True
                return dest, exported, actions, save_error, report

            self.status.set("Bereinigte Dateien werden aufgebaut …")
            self.jobs("export", write)

    def show_report(self, report):
        if not report:
            return
        rebuilt = [entry for entry in report if "neu aufgebaut" in entry.get("Word", "")]
        lines = [f"{files(len(report))} bereinigt und gespeichert."]
        if any("PDF" in entry for entry in report):
            lines.append("PDF: Seitenbilder mit eingebrannten Schwärzungen und durchsuchbarer, bereinigter Textebene.")
        if any("Text" in entry for entry in report):
            lines.append("Text: Zeilen, Einrückungen, Spalten und Absätze übernommen.")
        words = [entry for entry in report if "Word" in entry]
        if words:
            kept = sum(entry["Word"].startswith("Originalformatierung") for entry in words)
            if kept:
                lines.append(f"Word: {files(kept)} mit Originalformatierung, Tabellen, Kopf- und Fusszeilen.")
            others = len(words) - kept - len(rebuilt)
            if others:
                lines.append(f"Word: {files(others)} aus dem Seitenaufbau neu gesetzt (Absätze, Einzüge, Schrift).")
            for entry in rebuilt:
                lines.append(f"Hinweis {entry['Dokument']}: {entry['Word']}")
        if any(entry.get("Abbildungen") == "Aus Word entfernt" for entry in report):
            lines.append("Abbildungen wurden gemäss Ausgabeoption aus den Word-Dateien entfernt.")
        messagebox.showinfo("Export abgeschlossen", "\n\n".join(lines), parent=self.root)

    def open_export(self):
        if self.latest_export and self.latest_export.exists():
            os.startfile(self.latest_export)
        else:
            self.error("Nach dem Export lässt sich der Ausgabeordner hier öffnen.")

    def copy_text(self):
        files = sorted(self.latest_export.glob("Dokument_*.txt")) if self.latest_export else []
        if not files:
            self.error("Bitte zuerst mit aktiviertem Format Text exportieren.")
            return
        text = "\n\n".join(f"{file.stem}\n\n{file.read_text(encoding='utf-8')}" for file in files)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status.set("Bereinigter Exporttext in der Zwischenablage.")

    def error(self, text):
        messagebox.showwarning("RedactMe", text, parent=self.root)

    def cancel(self):
        self.cancelled.set()
        self.status.set("Abbruch vorgemerkt. Fertige Prüfergebnisse bleiben im Fall verfügbar." if
                        self.job_kind == "analysis" else "Abbruch vorgemerkt …")

    def close(self):
        if self.busy:
            if not self.leave_case():
                return
            self.closing = True
            self.cancel()
            return
        if self.leave_case():
            self.destroy()

    def destroy(self):
        for timer in (self.poll_timer, self.canvas_timer, self.search_timer):
            if timer is not None:
                self.root.after_cancel(timer)
        if self.temporary:
            self.temporary.cleanup()
        self.root.destroy()


def tk_length(text, widget):
    return int(widget.tk.call("string", "length", text))


class CodeEditor(simpledialog.Dialog):
    def __init__(self, parent, code, current):
        self.code = code
        self.current = current
        super().__init__(parent, title="Kennung bearbeiten")

    def body(self, master):
        prefix, _, number = self.code.rpartition("_")
        self.number = tk.StringVar(value=number)
        ttk.Label(master, text=self.current[:100], wraplength=375).grid(row=0, column=0, columnspan=2, sticky="w", pady=6)
        ttk.Label(master, text="Kategorie").grid(row=1, column=0, sticky="w")
        self.names = {f"{value}  ·  {code}": code for code, value in LABELS.items()}
        entries = tuple(sorted(self.names))
        self.choice = ttk.Combobox(master, state="readonly", values=entries, width=35)
        self.choice.set(next(label for label, code in self.names.items() if code == prefix))
        self.choice.grid(row=1, column=1, padx=6, pady=5)
        ttk.Label(master, text="Nummer").grid(row=2, column=0, sticky="w")
        number_entry = ttk.Entry(master, textvariable=self.number)
        number_entry.grid(row=2, column=1, sticky="ew", padx=6, pady=5)
        number_entry.selection_range(0, "end")
        return number_entry

    def validate(self):
        raw = self.number.get().strip()
        if raw.isascii() and raw.isdigit() and 0 < int(raw) <= 99_999_999:
            return True
        messagebox.showwarning("Kennung", "Bitte eine positive Nummer mit höchstens acht Stellen eingeben.", parent=self)
        return False

    def apply(self):
        self.result = f"{self.names[self.choice.get()]}_{int(self.number.get()):03}"


class CodeChoice(simpledialog.Dialog):
    def __init__(self, parent, labels, value, category):
        self.labels, self.value, self.category = labels, value, category
        super().__init__(parent, title="Schreibweise verknüpfen")

    def body(self, master):
        ttk.Label(master, text=f"«{self.value[:90]}» welcher Kennung zuordnen?", wraplength=470,
                  style="Section.TLabel").pack(anchor="w", pady=6)
        ttk.Label(master, text="Suche nach Name oder Nummer").pack(anchor="w")
        self.query = tk.StringVar()
        entry = ttk.Entry(master, textvariable=self.query)
        entry.pack(fill="x", pady=4)
        self.same = tk.BooleanVar(value=any(self.matches(c) for c in self.labels.values()))
        ttk.Checkbutton(master, text=f"Nur passende Kategorie ({LABELS[self.category]})",
                        variable=self.same, command=self.filter).pack(anchor="w")
        frame = ttk.Frame(master)
        frame.pack(fill="both", expand=True, pady=6)
        self.listing = tk.Listbox(frame, width=68, height=10, exportselection=False, activestyle="none")
        scroll = ttk.Scrollbar(frame, command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listing.pack(fill="both", expand=True)
        self.listing.bind("<Double-1>", self.ok)
        self.query.trace_add("write", lambda *_: self.filter())
        self.message = tk.StringVar()
        ttk.Label(master, textvariable=self.message, wraplength=470).pack(anchor="w")
        self.filter()
        return entry

    def matches(self, code):
        return family_of(code.rpartition("_")[0]) == family_of(self.category)

    def filter(self):
        query = normalize(self.query.get())
        self.listing.delete(0, "end")
        rows = [label for label, code in self.labels.items() if query in normalize(label)
                and (not self.same.get() or self.matches(code))]
        if rows:
            self.listing.insert("end", *rows)
        self.message.set(f"{len(rows)} Ziele · Wähle eine Zeile. Die Zuordnung gilt für alle Stellen dieser Schreibweise.")

    def validate(self):
        selection = self.listing.curselection()
        if not selection:
            self.message.set("Bitte eine Zielkennung auswählen.")
            return False
        self.choice = self.labels[self.listing.get(selection[0])]
        return self.matches(self.choice) or messagebox.askyesno(
            "Andere Kategorie", f"«{self.value[:55]}» wirklich mit {self.choice} aus einer anderen Kategorie verknüpfen?",
            parent=self)

    def apply(self):
        self.result = self.choice


def main():
    root = TkinterDnD.Tk()
    app = App(root)
    app.detector = Detector()
    Thread(target=app.detector.warm_up, name="Sprachmodell", daemon=True).start()
    if not tutorial_seen():
        root.after(250, lambda: show_tutorial(root))
    root.mainloop()


def files(count):
    return f"{count} Datei" if count == 1 else f"{count} Dateien"
