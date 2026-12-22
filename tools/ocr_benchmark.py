"""Synthetischer OCR-Vergleich: erzeugt verschlechterte Scans und misst Zeichenfehler und Schlüsselwerte."""
from io import BytesIO
import os
from pathlib import Path
import sys
import time

# Aufruf aus dem Projektordner: .venv\Scripts\python.exe tools\ocr_benchmark.py [Fälle …]
# RM_ROOT kann auf einen anderen Quellstand zeigen, um zwei Fassungen zu vergleichen.
sys.path.insert(0, os.environ.get("RM_ROOT", str(Path(__file__).resolve().parents[1])))
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import numpy as np

from redactme.documents import scan_picture
from redactme.model import Page

LINES = [
    "Obergericht des Kantons Zürich, II. Zivilkammer",
    "Geschäftsnummer: LB230045-O/U, Urteil vom 14. März 2024",
    "Klägerin: Anna Weber-Meier, Bahnhofstrasse 12, 8001 Zürich",
    "vertreten durch Rechtsanwalt Dr. iur. Thomas Brunner",
    "Beklagter: Jordan Müller, 44 Baker Street, London",
    "IBAN CH93 0076 2011 6238 5295 7, AHV 756.1234.5678.97",
    "E-Mail: anna.weber@example.test, Tel. +41 44 123 45 67",
    "Die Beschwerdeführerin rügt eine Verletzung von Art. 29 BV.",
    "Geburtsdatum: 03.07.1981; Versichertennummer 80756001234",
    "Mit freundlichen Grüssen, Kanzlei Huber & Partner AG",
]
KEYS = ["LB230045-O/U", "Anna Weber-Meier", "Bahnhofstrasse 12", "8001 Zürich", "Thomas Brunner", "Jordan Müller",
        "CH93 0076 2011 6238 5295 7", "756.1234.5678.97", "anna.weber@example.test", "+41 44 123 45 67",
        "03.07.1981", "80756001234", "Huber & Partner AG", "44 Baker Street"]


def render(size=34, face="arial.ttf"):
    image = Image.new("L", (2480, 1700), 255)
    draw = ImageDraw.Draw(image)
    f = ImageFont.truetype(face, size)
    y = 120
    for line in LINES:
        draw.text((160, y), line, font=f, fill=0)
        y += int(size * 1.9)
    return image


def jpeg(image, quality):
    b = BytesIO()
    image.save(b, "JPEG", quality=quality)
    return Image.open(BytesIO(b.getvalue())).convert("RGB")


def degrade(image, kind, seed=1):
    rng = np.random.default_rng(seed)
    if kind == "clean":
        return image.convert("RGB")
    if kind == "skew":
        return image.rotate(2.7, expand=True, fillcolor=255).convert("RGB")
    if kind == "noise":
        a = np.asarray(image).astype(np.float32)
        a += rng.normal(0, 55, a.shape)
        a[rng.random(a.shape) < 0.012] = 0
        return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8)).convert("RGB")
    if kind == "shadow":
        a = np.asarray(image).astype(np.float32)
        h, w = a.shape
        grad = np.linspace(0.25, 1.0, w)[None, :] * np.linspace(0.6, 1.0, h)[:, None]
        a = a * grad * 0.85 + 30 * (1 - grad)
        return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).convert("RGB")
    if kind == "lowres":
        small = image.resize((image.width // 3, image.height // 3), Image.Resampling.BILINEAR)
        return small.filter(ImageFilter.GaussianBlur(0.5)).convert("RGB")
    if kind == "faint":
        a = 150 + np.asarray(image).astype(np.float32) * (105 / 255)
        return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.1)).convert("RGB")
    if kind == "jpeg":
        return jpeg(image.resize((image.width // 2, image.height // 2)).convert("RGB"), 18)
    if kind == "fax":
        small = image.resize((image.width * 2 // 5, image.height * 2 // 5), Image.Resampling.BILINEAR)
        a = np.asarray(small).astype(np.float32) + rng.normal(0, 40, (small.height, small.width))
        return Image.fromarray(((a > 150) * 255).astype(np.uint8)).convert("RGB")
    if kind == "photo":
        a = np.asarray(image.rotate(-4.5, expand=True, fillcolor=255)).astype(np.float32)
        h, w = a.shape
        grad = np.linspace(0.35, 1.0, w)[None, :] * np.linspace(0.55, 1.0, h)[::-1, None]
        a = a * grad * 0.8 + 40 * (1 - grad) + rng.normal(0, 18, a.shape)
        im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.3))
        return jpeg(im.resize((im.width * 3 // 5, im.height * 3 // 5)), 35)
    if kind == "small":
        return image.resize((image.width // 2, image.height // 2), Image.Resampling.LANCZOS).filter(
            ImageFilter.GaussianBlur(0.6)).convert("RGB")
    if kind == "rot90":
        return image.rotate(90, expand=True).convert("RGB")
    raise ValueError(kind)


def distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def cer(truth, text):
    t = " ".join(" ".join(truth).split())
    r = " ".join(text.split())
    return distance(t, r) / len(t)


def recall(text):
    flat = " ".join(text.split())
    return sum(key in flat for key in KEYS) / len(KEYS)


def main():
    kinds = sys.argv[1:] or ["clean", "skew", "noise", "shadow", "lowres", "faint", "jpeg", "fax", "photo", "small", "rot90"]
    total, keys = 0, []
    start = time.time()
    for face in ("arial.ttf", "times.ttf"):
        base = render(face=face)
        for kind in kinds:
            img = degrade(base, kind)
            page = Page(0, "", [])
            t0 = time.time()
            scan_picture(page, img, "auto")
            score, hit = cer(LINES, page.text), recall(page.text)
            total += score
            keys.append(hit)
            print(f"{face:10} {kind:7} CER {score:6.3f} keys {hit:4.2f} {time.time()-t0:5.1f}s "
                  f"words {len(page.words):3} {page.note[:38]}", flush=True)
    print(f"MEAN CER {total / len(keys):.4f} keys {sum(keys) / len(keys):.3f} time {time.time() - start:.0f}s")


if __name__ == "__main__":
    main()
