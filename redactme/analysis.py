from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from dataclasses import replace
from itertools import islice
from time import monotonic

from .detect import Detector, PERSONAL, detection_text, find_repetitions
from .documents import check_source, convert_words, digest, ocr_workers, page_count, prepare, read_pages
from .glossary import apply_rules
from .model import Document, WorkError


def snapshot(document):
    pages = [replace(page, hits=page.hits[:], masks=page.masks[:], regions=page.regions[:])
             for page in document.pages]
    return replace(document, pages=pages)


def estimated_pages(path):
    """Seitenzahl für die Fortschrittsanzeige; Word-Dateien werden erst beim Öffnen gezählt."""
    try:
        if path.suffix.lower() in (".doc", ".docx"):
            return max(1, round(path.stat().st_size / 30_000))
        from .model import Document as Probe

        return max(1, page_count(Probe(path, path, "")))
    except Exception:
        return 1


def scan_batch(paths, existing, reusable, work, ordinal, language, intensive, detector,
               rules, draft, decisions, notify, publish, cancelled, scope=PERSONAL):
    """Liest Dateien der Reihe nach und übergibt fertige Prüfansichten an die Oberfläche.

    Der Fortschritt wird nach Seiten gewichtet: Jede Seite zählt gleich, das Öffnen einer Datei zählt wie eine
    Seite, Word-Dateien zusätzlich wie zwei Seiten (Umwandlung). So stimmen Prozent und Restzeit auch bei
    gemischten Stapeln.
    """
    updated = []
    total = len(paths)
    estimates = {}
    for path in paths:
        if cancelled():
            return [], True
        estimates[path] = (len(reusable[path].pages) if path in reusable and reusable[path].complete
                           else estimated_pages(path))
    opening = {path: 3 if path.suffix.lower() in (".doc", ".docx") and path not in reusable else 1 for path in paths}
    finished_units = 0.0
    found_total = 0
    words = [path for path in paths if path.suffix.lower() in (".doc", ".docx") and path not in reusable
             and not (existing.get(path) and existing[path].path.suffix.lower() == ".pdf"
                      and existing[path].path.exists())]
    total_units = sum(estimates.values()) + sum(opening.values())
    workers = ocr_workers()
    ocr = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ocr")
    readers = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="capture")
    office = ThreadPoolExecutor(max_workers=1, thread_name_prefix="word")
    conversions, pending_reads, predictions = {}, {}, {}
    window = min(12, workers * 3)

    def detect_batch(number, pages, single):
        engine = detector()
        if number in predictions:
            return [predictions.pop(number)]
        if single and isinstance(engine, Detector):
            # Nur fertige Einseiter bündeln. Keine Wartezeit auf langsame Scans, keine Kopplung
            # der Namensregeln über Dateigrenzen und keine Wiederverwendung im nächsten Fall.
            ready = {number: pages[0]}
            for position, future in pending_reads.items():
                if future.done() and not future.cancelled() and not future.exception():
                    captured = future.result()[2]
                    if captured and position not in predictions:
                        ready[position] = captured[0]
            if len(ready) > 1:
                try:
                    found = engine.scan_pages([detection_text(page) for page in ready.values()], language,
                                              [page.ocr for page in ready.values()], scope, independent=True)
                except Exception:
                    # Bei einem Lesefehler einzeln prüfen, damit der Rest des Stapels nutzbar bleibt.
                    pass
                else:
                    predictions.update(zip(ready, found, strict=True))
                    return [predictions.pop(number)]
        return engine.scan_pages([detection_text(page) for page in pages], language,
                                 [page.ocr for page in pages], scope)


    def convert(chunk, number):
        try:
            return convert_words(chunk, work / f"stapel-{ordinal:04}-{number:04}", cancelled=cancelled)
        except (WorkError, OSError):
            return {}

    def capture(index, path):
        # Nur kurze Dateien vorab vollständig lesen. Lange Dokumente bleiben ein begrenzter Seitenstrom.
        document = reusable.get(path)
        if document:
            try:
                check_source(document)
            except (OSError, WorkError):
                document = None
        if document is None:
            rendered = existing.get(path)
            batch = conversions[path].result().get(path.resolve()) if path in conversions else None
            if batch:
                pdf, fingerprint = batch
                rendered = Document(path.resolve(), pdf, digest(pdf), source_digest=fingerprint)
            document = prepare(path, work, ordinal + index, rendered=rendered, cancelled=cancelled)
        count = page_count(document)
        if count < 1:
            raise WorkError("Das Dokument enthält keine Seiten.")
        prefetched = None
        if count == 1 and not document.pages:
            with closing(read_pages(document, language, intensive, cancelled=cancelled, shared_pool=ocr)) as stream:
                prefetched = list(islice(stream, 2))
            if len(prefetched) != 1 and not cancelled():
                raise WorkError("Seitenzahl hat sich geändert. Bitte erneut analysieren.")
        return document, count, prefetched

    def schedule(number):
        if number <= total and not cancelled():
            pending_reads[number] = readers.submit(capture, number, paths[number - 1])

    try:
        if len(words) > 1 and not cancelled():
            notify(f"{len(words)} Word-Dateien werden gemeinsam umgewandelt", 0, total_units)
            for offset in range(0, len(words), 32):
                chunk = words[offset:offset + 32]
                result = office.submit(convert, chunk, offset)
                conversions.update(dict.fromkeys(chunk, result))
        for number in range(1, window):
            schedule(number)
        for index, path in enumerate(paths, 1):
            if cancelled():
                break
            label = f"Datei {index}/{total} · {path.name[:47]}"
            schedule(index + window - 1)

            def tick(phase, pages_done=0.0, opened=False):
                done = finished_units + (opening[path] if opened else 0) + pages_done
                suffix = f" · {found_total} Vorschläge" if found_total else ""
                notify(f"{label} · {phase}{suffix}", done, total_units)

            tick("Word wird geöffnet" if path in conversions else "Öffnen und Texterfassung")
            document = None
            try:
                document, count, prefetched = pending_reads.pop(index).result()
                if cancelled():
                    break
                total_units += count - estimates[path]
                estimates[path] = count
                already = len(document.pages)
                tick(f"Texterfassung · Seite {min(already + 1, count)}/{count}", already, True)
                last_update = monotonic()
                stream = (iter(prefetched) if prefetched is not None else
                          read_pages(document, language, intensive, start=already, cancelled=cancelled, shared_pool=ocr))
                with closing(stream) if prefetched is None else nullcontext(stream) as pages:
                    while not cancelled():
                        batch = []
                        for page in islice(pages, 6 if intensive else 8):
                            batch.append(page)
                            done = len(document.pages) + len(batch)
                            now = monotonic()
                            if now - last_update >= 0.2:
                                phase = "OCR" if page.ocr else "Texterfassung"
                                tick(f"{phase} · Seite {min(done + 1, count)}/{count}", done - 0.5, True)
                                last_update = now
                            if cancelled():
                                break
                        if not batch or cancelled():
                            break
                        first, last = batch[0].index + 1, batch[-1].index + 1
                        span = str(first) if first == last else f"{first}–{last}"
                        tick(f"Vorschläge ermitteln · Seite {span}/{count}", len(document.pages) + len(batch) * 0.8, True)
                        hits = detect_batch(index, batch, prefetched is not None)
                        for page, found in zip(batch, hits, strict=True):
                            page.hits = found
                            apply_rules(page, rules)
                            document.pages.append(page)
                            found_total += len(page.hits) + len(page.regions)
                        tick(f"Seite {len(document.pages)}/{count} analysiert", len(document.pages), True)
                document.complete = len(document.pages) == count
            except Exception as error:
                if cancelled():
                    if document is None:
                        break
                    document.complete = False
                else:
                    detail = str(error) if isinstance(error, WorkError) else f"Datei unlesbar ({type(error).__name__})."
                    document = Document(path, path, "", error=detail)
                    total_units -= estimates[path]
                    estimates[path] = 0
            if document is not None:
                updated.append(document)
                publish(snapshot(document))
            finished_units += opening[path] + estimates[path]
            if not cancelled():
                tick("Datei analysiert" if not document.error else "Lesefehler")

    finally:
        office.shutdown(cancel_futures=True)
        readers.shutdown(cancel_futures=True)
        ocr.shutdown(wait=not cancelled(), cancel_futures=True)

    done = {document.source for document in updated}
    pending = set(paths) - done
    for path in pending:
        if path in reusable:
            publish(snapshot(reusable[path]))
    newest = [document for document in updated if document.pages]
    earlier = [document for source, document in reusable.items() if source not in done]
    # Der Fallabgleich umfasst alle Dokumente: Namen aus neuen Dateien werden auch in früheren gefunden.
    before = [(document, page, page.hits[:]) for document in [*earlier, *newest] for page in document.pages]
    if before:
        notify("Fallabgleich · Namen und Angaben in allen Dokumenten vereinheitlichen",
               finished_units * 0.995, finished_units)
        find_repetitions([*earlier, *newest], draft, decisions, excluded=rules.excluded)
    changes = [(document.source, page.index, original, page.hits)
               for document, page, original in before if original != page.hits]
    return changes, cancelled()


def merge_suggestions(page, before, after, decisions):
    """Übernimmt den Fallabgleich und schützt zwischenzeitliche Prüfentscheidungen."""
    original, automatic, current = set(before), set(after), set(page.hits)
    protected = (original - current) | {hit for hit in current
                                       if hit not in original or hit.key(page.text) in decisions}
    kept = [hit for hit in page.hits if hit not in original or hit in automatic or hit in protected]
    kept.extend(hit for hit in after if hit not in original and hit not in current and
                not any(hit.start < other.end and hit.end > other.start for other in protected))
    result = sorted(kept, key=lambda hit: (hit.start, hit.end, hit.category))
    if result != page.hits:
        page.hits = result
        return True
    return False

