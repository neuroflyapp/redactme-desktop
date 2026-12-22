import os
from pathlib import Path
import tkinter as tk

from tkinterdnd2 import COPY, DND_FILES


def supported_paths(items, suffixes):
    found = {}
    for item in items:
        path = Path(item)
        try:
            if path.is_dir():
                for folder, dirs, files in os.walk(path, followlinks=False):
                    dirs.sort(key=str.casefold)
                    for name in sorted(files, key=str.casefold):
                        candidate = Path(folder) / name
                        if candidate.suffix.lower() in suffixes:
                            found[candidate.resolve()] = None
            elif path.is_file() and path.suffix.lower() in suffixes:
                found[path.resolve()] = None
        except OSError:
            continue
    return list(found)


def register_drop(container, callback):
    try:
        container.tk.call("package", "present", "tkdnd")
    except tk.TclError:
        return False

    def receive(event):
        try:
            paths = event.widget.tk.splitlist(event.data)
        except tk.TclError:
            return "refuse_drop"
        return COPY if callback(paths) else "refuse_drop"

    def visit(widget):
        widget.drop_target_register(DND_FILES)
        widget.dnd_bind("<<Drop>>", receive)
        for child in widget.winfo_children():
            if not isinstance(child, (tk.Menu, tk.Toplevel)):
                visit(child)

    visit(container)
    return True
