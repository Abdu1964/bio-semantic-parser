"""Relations read from a paper's saved figures, shaped like Layer 6 text results."""
# this module recieve saved figures and extracts relations from them and adds them to the paper's facts
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor

from src.figures.extract import figures_dir
from src.figures.vision.grounding import tokens
from src.figures.vision.reader import read_figure
from src.schema.pydantic_model import ExtractionResult

logger = logging.getLogger(__name__)

_MAX_FIGURES = int(os.getenv("FIGURE_MAX_PER_PAPER", "30"))
#number of figures which will be process in parallel
_WORKERS = int(os.getenv("FIGURE_WORKERS", "2"))
_CHUNK_KEYS = ("document_id", "source_name", "source_url", "doi", "original_pdf_hash")


def enabled() -> bool:
    return os.getenv("FIGURE_RELATIONS_ENABLED", "true").lower() == "true"


def _figures(document_id: str) -> list:
    """Saved figures with an image, captioned ones first, at most _MAX_FIGURES."""
    d = figures_dir(document_id)
    index = d / "figures.json"
    if not index.exists():
        return []
    # A PDF figure without a caption (graphical abstract, logo) has nothing to anchor it; uploads are kept.
    figs = [f for f in json.loads(index.read_text(encoding="utf-8"))
            if f.get("file") and (f.get("caption") or f.get("source") != "pdf")]
    figs.sort(key=lambda f: not f.get("caption"))
    return [{**f, "path": str(d / f["file"])} for f in figs[:_MAX_FIGURES]]


_PAPER_EVIDENCE_CHARS = 3000


def _paper_sentences(rels: list, sentences: list) -> list:
    """The paper's own sentences naming both entities of a figure relation, so the text can confirm or
    contradict what was read from the image."""
    out = []
    for r in rels:
        a, b = r.subject_name.lower(), r.object_name.lower()
        out += [x for x in sentences if a in x.lower() and b in x.lower()][:2]
    picked, size = [], 0
    for x in dict.fromkeys(out):
        if size + len(x) > _PAPER_EVIDENCE_CHARS:
            break
        picked.append(x)
        size += len(x)
    return picked


def _chunk(fig: dict, out: dict, rels: list, template: dict, index: int, sentences: list = ()) -> dict:
    """A pseudo-chunk for one figure. Its text is what Layer 7 checks figure facts against:
    caption, summary, the visual evidence for each relation, the figure's own words (OCR), and the
    paper's sentences about the same entities."""
    label = fig.get("label") or fig["fig_id"]
    text = f"{label}. {fig.get('caption', '')}".strip()
    if out["summary"]:
        text += f"\nFigure content: {out['summary']}"
    text += "\nShown in the figure:\n" + "\n".join(
        f"- {r.subject_name} {r.relation.value.replace('_', ' ')} {r.object_name}: {r.reasoning}" for r in rels)
    if out.get("ocr", "").strip():
        text += "\nText in the figure: " + " ".join(out["ocr"].split())[:3000]
    about = _paper_sentences(rels, sentences)
    if about:
        text += "\nThe paper's text about these entities:\n" + "\n".join(f"- {x}" for x in about)
    return {**{k: template.get(k) for k in _CHUNK_KEYS if k in template},
            "text": text, "section": "figure", "chunk_index": index,
            "entities": [], "negated_entities": [], "has_negation": False,
            "figure": {"id": fig["fig_id"], "label": fig.get("label", ""), "page": fig.get("page", 0),
                       "file": fig["path"], "kind": out["kind"]}}


def figure_results(document_id: str, template: dict, first_index: int, log=None, paper_text: str = "",
                   failed: list | None = None) -> tuple:
    """([ExtractionResult], [chunk]) for every figure that shows relations. failed, when given, collects the
    figures that could not be read (image or model error), so a caller can tell a partial read apart."""
    log = log or (lambda m: None)
    figs = _figures(document_id)
    if not figs:
        return [], []
    log(f"Reading {len(figs)} figure(s) with the vision model…")
    context = tokens(paper_text) if paper_text else None           # once per paper, shared by all figures
    sentences = re.split(r"(?<=[.!?])\s+", paper_text) if paper_text else []

    def one(fig):
        try:
            with open(fig["path"], "rb") as fh:
                return fig, read_figure(fh.read(), fig.get("caption", ""), fig.get("label", ""), context)
        except Exception as e:
            logger.warning("Figure %s skipped: %s", fig["fig_id"], e)
            return fig, None

    with ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        read = list(ex.map(one, figs))

    results, chunks = [], []
    for fig, out in read:
        name = fig.get("label") or fig["fig_id"]
        if out is None:
            log(f"  {name}: could not be read")
            if failed is not None:
                failed.append(name)
            continue
        rels = []
        for panel, rel in out["relations"]:
            where = f"[{name}{', panel ' + panel if panel else ''}] "
            rels.append(rel.model_copy(update={"reasoning": where + rel.reasoning}))
        log(f"  {name} (page {fig.get('page') or '?'}): {out['kind']} — {len(rels)} relation(s)"
            + (f", {out['invalid']} invalid dropped" if out["invalid"] else "")
            + (f", {out['ungrounded']} with names not in the figure or paper dropped" if out.get("ungrounded") else "")
            + (f", {out['not_entities']} self-loops or group names dropped" if out.get("not_entities") else ""))
        if rels:
            results.append(ExtractionResult(relations=rels))
            chunks.append(_chunk(fig, out, rels, template, first_index + len(chunks), sentences))
    return results, chunks


def start_figure_relations(document_id: str, tagged_chunks: list, log=None):
    """Start reading the figures in the background — they need only the paper's text, not its results.
    Returns finish(results, save_path) that adds them once the text results are in; finish returns the count."""
    log = log or (lambda m: None)
    if not enabled():
        return lambda results, save_path=None: 0
    template = tagged_chunks[0] if tagged_chunks else {"document_id": document_id}
    paper_text = " ".join(str(c.get("text", "")) for c in tagged_chunks if c.get("section") != "figure")
    pool = ThreadPoolExecutor(max_workers=1)
    reading = pool.submit(figure_results, document_id, template, len(tagged_chunks), log, paper_text)
    pool.shutdown(wait=False)

    def finish(results: list, save_path=None) -> int:
        try:
            fig_results, fig_chunks = reading.result()
        except Exception as e:
            log(f"Figure relations skipped: {e}")
            return 0
        return _attach(tagged_chunks, results, fig_results, fig_chunks, save_path, log)
    return finish


def add_figure_relations(document_id: str, tagged_chunks: list, results: list, save_path=None, log=None) -> int:
    """Append figure results and figure chunks in place (kept 1:1 for Layer 7); returns the relation count."""
    return start_figure_relations(document_id, tagged_chunks, log)(results, save_path)


def _attach(tagged_chunks: list, results: list, fig_results: list, fig_chunks: list, save_path, log) -> int:
    """Figure results and their chunks after the text ones, kept 1:1."""
    if len(results) > len(tagged_chunks):
        log("Figure relations skipped: results and chunks are out of step")
        return 0
    n_results, n_chunks = len(results), len(tagged_chunks)
    try:
        results.extend(ExtractionResult(relations=[]) for _ in range(len(tagged_chunks) - len(results)))
        results.extend(fig_results)
        tagged_chunks.extend(fig_chunks)
        if save_path:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_text(json.dumps(fig_chunks, default=str), encoding="utf-8")
    except Exception as e:                              # figures are optional: keep the text results as they were
        del results[n_results:], tagged_chunks[n_chunks:]
        log(f"Figure relations skipped: {e}")
        return 0
    return sum(len(r.relations) for r in fig_results)
