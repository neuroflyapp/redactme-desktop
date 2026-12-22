from hashlib import sha256
from pathlib import Path
import struct

from .documents import WORD_FILES, digest, open_images, prepare
from .identifiers import IdentifierDraft
from .model import Box, Document, Hit, Page, Region, Word, WorkError


def identity(document):
    return str(document.source), document.source_digest or document.digest


def layout_digest(document, cancelled):
    result = sha256()
    with open_images(document, dpi=96) as render:
        for page in document.pages:
            if cancelled():
                raise WorkError("Fallspeicherung oder Wiederherstellung abgebrochen.")
            image, size = render(page.index)
            result.update(struct.pack("<ddII", *size, image.width, image.height))
            result.update(image.tobytes())
    return result.hexdigest()


def rectangle(box):
    return [box.left, box.top, box.right, box.bottom]


def page_record(page):
    return {
        "index": page.index, "text": page.text, "note": page.note, "approved": page.approved,
        "language": page.language,
        "words": [[word.start, word.end, rectangle(word.box) if word.box else None, *([word.conf] if word.conf >= 0 else [])]
                  for word in page.words],
        "hits": [[hit.start, hit.end, hit.category, hit.source, hit.scope, hit.conflict,
                  *([hit.canonical] if hit.canonical else [])] for hit in page.hits],
        "masks": [rectangle(box) for box in page.masks],
        "regions": [[*rectangle(region.box), region.kind, region.source, region.score] for region in page.regions],
    }


def load_page(record):
    return Page(
        index=record["index"], text=record["text"], note=record["note"],
        approved=record["approved"], language=record["language"],
        words=[Word(item[0], item[1], Box(*item[2]) if item[2] else None, float(item[3]) if len(item) > 3 else -1.0)
               for item in record["words"]],
        hits=[Hit(*hit) for hit in record["hits"]],
        masks=[Box(*box) for box in record["masks"]],
        regions=[Region(Box(*item[:4]), *item[4:7]) for item in record.get("regions", [])],
    )


def document_record(document, cancelled):
    if document.source_digest and document.pages and not document.layout_digest:
        document.layout_digest = layout_digest(document, cancelled)
    return {
        "source": str(document.source), "digest": document.digest, "source_digest": document.source_digest,
        "layout": document.layout_digest, "complete": document.complete, "error": document.error,
        "pages": [page_record(page) for page in document.pages],
    }


def save(vault, sources, documents, draft, actions, terms, settings, exported, cancelled, extra=None):
    records = []
    for document in documents:
        if cancelled():
            raise WorkError("Fallspeicherung abgebrochen.")
        records.append(document_record(document, cancelled))
    state = {
        "schema": 1,
        "sources": [str(source) for source in sources],
        "documents": records,
        "actions": [[*key, action] for key, action in actions.items()],
        "terms": terms,
        "settings": settings,
        "exported": sorted(exported),
        "draft": {"assignments": draft.assignments.copy(), "originals": draft.originals.copy(),
                  "confirmed": sorted(draft.confirmed), "pinned": sorted(draft.pinned)},
    }
    for key, value in (extra or {}).items():
        state.setdefault(key, value)
    if cancelled():
        raise WorkError("Fallspeicherung abgebrochen.")
    vault.save_case(state)


def load(vault, scratch, notify, cancelled):
    state = vault.case_state
    if state is None:
        return [], vault.draft()
    if state.get("schema") != 1:
        raise WorkError("Diese Fallakte benötigt eine neuere Version von RedactMe.")
    saved = state["draft"]
    pinned = saved.get("pinned")
    draft = IdentifierDraft(
        {**saved["assignments"], **vault.assignments}, {**saved["originals"], **vault.originals},
        vault.originals, set(saved["confirmed"]) | vault.assignments.keys(),
        None if pinned is None else set(pinned) | vault.assignments.keys(),
        exported=vault.assignments,
    )
    documents = []
    for index, record in enumerate(state["documents"], 1):
        if cancelled():
            raise WorkError("Öffnen des Falls abgebrochen.")
        source = Path(record["source"])
        notify(index, len(state["documents"]))
        try:
            if record["error"]:
                raise WorkError(record["error"])
            if digest(source) != (record["source_digest"] or record["digest"]):
                raise WorkError("Originaldatei wurde geändert. Für den Export erneut analysieren.")
            pages = [load_page(page) for page in record["pages"]]
            if source.suffix.lower() in WORD_FILES:
                result = prepare(source, scratch, index)
                result.pages = pages
                if not record["layout"] or layout_digest(result, cancelled) != record["layout"]:
                    raise WorkError("Darstellung der Word-Datei hat sich geändert. Bitte erneut analysieren.")
                result.layout_digest = record["layout"]
            else:
                result = Document(source, source, record["digest"], pages)
            result.complete = record["complete"]
        except (OSError, WorkError, ValueError) as error:
            message = str(error) if isinstance(error, WorkError) else "Originaldatei ist derzeit nicht erreichbar."
            result = Document(source, source, record["digest"], error=message, source_digest=record["source_digest"])
        documents.append(result)
    if cancelled():
        raise WorkError("Öffnen des Falls abgebrochen.")
    return documents, draft
