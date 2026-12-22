"""Tesseract über die mitgelieferte Bibliothek, mit eigener Instanz je Arbeitsthread."""
import atexit
import ctypes
import os
from threading import Lock, local
from weakref import WeakSet

from .model import RESOURCES


TESSERACT = RESOURCES / "tesseract"
STATE = local()
REGISTRY = WeakSet()
LOCK = Lock()
FAILED = set()


def bind(library, name, arguments, result=None):
    function = getattr(library, name)
    function.argtypes = arguments
    function.restype = result
    return function


class Engine:
    def __init__(self, language):
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")
        with os.add_dll_directory(str(TESSERACT)):
            dll = ctypes.CDLL(str(TESSERACT / "libtesseract-5.dll"))
        pointer, integer, string = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
        create = bind(dll, "TessBaseAPICreate", [], pointer)
        initialize = bind(dll, "TessBaseAPIInit3", [pointer, string, string], integer)
        self.delete = bind(dll, "TessBaseAPIDelete", [pointer])
        self.clear = bind(dll, "TessBaseAPIClear", [pointer])
        self.segmentation = bind(dll, "TessBaseAPISetPageSegMode", [pointer, integer])
        self.set_image = bind(dll, "TessBaseAPISetImage", [pointer, string, integer, integer, integer, integer])
        self.resolution = bind(dll, "TessBaseAPISetSourceResolution", [pointer, integer])
        self.get_tsv = bind(dll, "TessBaseAPIGetTsvText", [pointer, integer], pointer)
        self.delete_text = bind(dll, "TessDeleteText", [pointer])
        self.variable = bind(dll, "TessBaseAPISetVariable", [pointer, string, string], integer)
        self.handle = create()
        if not self.handle:
            raise OSError("Tesseract konnte nicht geladen werden.")
        if initialize(self.handle, os.fsencode(TESSERACT / "tessdata"), language.encode("ascii")):
            self.close()
            raise OSError("Tesseract-Sprachdaten konnten nicht geladen werden.")
        # Wörterbuchkorrekturen verfälschen Namen, Nummern und Aktenzeichen kaum, verbessern aber Fliesstext.
        self.variable(self.handle, b"preserve_interword_spaces", b"0")

    def close(self):
        handle = getattr(self, "handle", None)
        if handle:
            self.handle = None
            self.delete(handle)

    def __del__(self):
        self.close()

    def recognize(self, image, mode, dpi=300):
        gray = image if image.mode == "L" else image.convert("L")
        pixels = gray.tobytes()
        self.segmentation(self.handle, mode)
        self.set_image(self.handle, pixels, gray.width, gray.height, 1, gray.width)
        self.resolution(self.handle, int(max(70, min(600, dpi))))
        result = None
        try:
            result = self.get_tsv(self.handle, 0)
            if not result:
                raise OSError("Tesseract hat kein Ergebnis zurückgegeben.")
            header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            output = ctypes.string_at(result).decode("utf-8", "replace")
            return output if output.startswith("level\t") else header + output
        finally:
            if result:
                self.delete_text(result)
            self.clear(self.handle)


def engine(language):
    engines = getattr(STATE, "engines", None)
    if engines is None:
        engines = STATE.engines = {}
    if language not in engines:
        if language in FAILED:
            engines[language] = None
        else:
            try:
                created = Engine(language)
                with LOCK:
                    REGISTRY.add(created)
                engines[language] = created
            except (OSError, AttributeError):
                FAILED.add(language)
                engines[language] = None
    return engines[language]


def recognize(image, language, mode, dpi=300):
    current = engine(language)
    if not current:
        raise OSError("Die interne OCR ist nicht verfügbar.")
    return current.recognize(image, mode, dpi)


@atexit.register
def close_engines():
    with LOCK:
        for created in list(REGISTRY):
            created.close()
        REGISTRY.clear()
