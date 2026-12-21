"""Read a figure with the vision model: its kind, a short summary and the relations it shows."""
import base64
import json
import logging
import os
import re

from pydantic import ValidationError

from src.figures.vision.grounding import figure_text, grounded, tokens
from src.llm_client import call_llm, parse_json
from src.schema.pydantic_model import BiologicalRelation
from src.extraction.extractor import _canonical_direction
from src.schema.taxonomy import ENTITY_TAXONOMY, TAXONOMY, RelationType

logger = logging.getLogger(__name__)

KINDS = ("diagram", "chart", "table", "photo", "text", "other")
_MAX_SIDE = int(os.getenv("FIGURE_MAX_SIDE", "1600"))        # pixels per image sent to the model
_TILE_FROM = int(os.getenv("FIGURE_TILE_FROM", "1200"))      # larger figures also go as 4 zoomed tiles
_MAX_TOKENS = int(os.getenv("FIGURE_OUTPUT_TOKENS", "3000"))
_MAX_RELATIONS = int(os.getenv("FIGURE_MAX_RELATIONS", "30"))   # keeps dense figures within the output limit
_TIMEOUT = int(os.getenv("FIGURE_TIMEOUT", "240"))              # seconds per model call
_TIMEOUT = max(_TIMEOUT, _MAX_TOKENS // 10 + 60)                 # a full answer at 10 tokens/s still fits
_MAX_OCR_CHARS = 4000
# expressed_in is for genes and their products; a cell type in a tissue is part_of it.
_MOLECULAR = {"GENE", "PROTEIN", "TRANSCRIPT", "EXON", "NON_CODING_RNA", "MICRO_RNA", "SI_RNA"}
_PLACES = {"ANATOMY", "TISSUE", "GROSS_ANATOMICAL_STRUCTURE", "CELL_TYPE"}
# Plural heads that make a name a group, not one entity ("target genes", "top sequence motifs").
_GROUP_HEADS = {"genes", "snps", "variants", "motifs", "modules", "tfs", "proteins", "peaks", "regions",
                "loci", "sites", "factors", "traits", "diseases", "pathways", "groups", "clusters", "samples"}


# Last word of an analysis result named like an entity: a gene set, signature or score ("AD-GWAS", "aQTL",
# "erosion DEGs", "core cCRE signature", "erosion score").
_SET_HEADS = {"gwas", "qtl", "qtls", "eqtl", "aqtl", "sqtl", "caqtl", "deg", "degs", "dars", "signature",
              "signatures", "score", "scores", "set", "sets"}


def _not_an_entity(name: str, etype: str = "") -> str:
    """Why a figure name is a group, gene set, signature or score rather than one entity, else ''."""
    from src.postextraction.entity_normalization import _non_canonical_reason
    words = name.lower().split()
    if words and words[-1] in _GROUP_HEADS:
        return "group of entities"
    parts = re.split(r"[\s\-_/]+", name.lower().strip()) or [""]
    last = parts[-1]
    if last in _GROUP_HEADS:
        return "group of entities"
    symbol = len(parts) == 1 and etype in _MOLECULAR                     # a gene or protein symbol: SET, DEG…
    if last in _SET_HEADS and not symbol and not (last.startswith("score") and etype == "CLINICAL_MEASUREMENT"):
        return "gene set, signature or score"
    return _non_canonical_reason(name, "")


# A trailing source tag on a figure label: "(30061737)" (a PubMed ID) or "(UKB)" — not "(CD8+)" or "(Ovarian)".
_SOURCE_TAG = re.compile(r"\s*\((?:\d+|[A-Z]{2,5})\)\s*$")


def _organism(text: str) -> str:
    """The text if the taxonomy knows it as an organism ('Homo sapiens', 'rat'), else '' ('not stated')."""
    text = text.strip()
    if not text or len(text.split()) > 4:
        return ""
    from src.postextraction.entity_normalization import normalize_entity
    try:
        hit = normalize_entity(text, "ORGANISM")
    except Exception:
        return ""
    if not hit.get("canonical_id", "").startswith("NCBITaxon:"):
        return ""
    return hit.get("canonical_name") or text          # the taxonomy's name: 'Homo sapiens', not the caption phrase


# A trailing parenthesis on a label line: "Inflammatory response (DisGeNET)".
_TRAILING_PAREN = re.compile(r"\s*\([^()+\-−±]{2,30}\)\s*$")    # not a marker like "(CD8+)" or "(CD8−)"
# A duration or time point written with a name: "5 days RTD-1", "RTD-1 24 h", "day 3 PIA".
_TIME = r"(?:day|week|month)\s*\d+|\d+(?:\.\d+)?\s*-?\s*(?:h|hr|hrs|hours?|d|days?|wk|wks|weeks?|mo|months?|min|mins|minutes?)"
_TIME_IN_NAME = re.compile(rf"^\s*({_TIME})\b\s+|\s+({_TIME})\s*$", re.I)


def _tags_label_convention(ocr: str) -> bool:
    """Whether the figure labels its items with a trailing source in brackets ('X (GO)', 'Y (MSigDB)'):
    three or more different label lines end that way, so a trailing bracket on a name is a source, not part of
    it. Lines OCR repeats (axis scales, legends read twice) count once. Not when dropping the brackets would
    make different labels the same ('Cancer (Ovarian)', 'Cancer (Breast)'): there the bracket is part of the name."""
    lines = {line.strip() for line in (ocr or "").splitlines() if _TRAILING_PAREN.search(line)}
    bases = {_TRAILING_PAREN.sub("", line).strip().lower() for line in lines}
    return len(lines) >= 3 and len(bases) == len(lines)


def _clean_name(name: str, tagged: bool = False) -> str:
    cleaned = _SOURCE_TAG.sub("", name).strip()
    if tagged:
        cleaned = _TRAILING_PAREN.sub("", cleaned).strip()
    return cleaned or name


_HOLDERS = {"DISEASE", "CANCER", "PHENOTYPE", "CELL_TYPE", "TISSUE", "ANATOMY", "GROSS_ANATOMICAL_STRUCTURE",
            "DEVELOPMENTAL_STAGE", "POPULATION", "COHORT", "STUDY_POPULATION"}


def _amount_if_holder(rel: BiologicalRelation) -> BiologicalRelation:
    """A disease, stage, cell state or tissue with more or less of B has_increased/decreased_amount B; up- and
    downregulates need an agent that causes the change (the taxonomy's definitions)."""
    flip = {RelationType.UPREGULATES: RelationType.HAS_INCREASED_AMOUNT,
            RelationType.DOWNREGULATES: RelationType.HAS_DECREASED_AMOUNT}.get(rel.relation)
    if not flip or rel.subject_type.value not in _HOLDERS:
        return rel
    try:
        return BiologicalRelation(**{**rel.model_dump(), "relation": flip})
    except (ValidationError, TypeError):
        return rel


def amount_if_holder_record(r: dict) -> dict:
    """The same rule on a Layer 7 record, whose subject type is final only after normalization."""
    flip = {"upregulates": "has_increased_amount", "downregulates": "has_decreased_amount"}.get(r.get("relation"))
    if flip and r.get("subject_type") in _HOLDERS:
        r["relation"] = flip
    return r


def _time_out_of_name(r: dict) -> dict:
    """A time point written with a name moves to the condition: '5 days RTD-1' → RTD-1, condition '5 days'."""
    for side in ("subject_name", "object_name"):
        name = r.get(side)
        if not isinstance(name, str):
            continue
        m = _TIME_IN_NAME.search(name)
        rest = _TIME_IN_NAME.sub(" ", name).strip() if m else name
        if m and len(rest) > 1:
            when = (m.group(1) or m.group(2)).strip()
            r[side] = rest
            r["condition"] = "; ".join(x for x in (str(r.get("condition") or "").strip(), when) if x)
    return r


# Analyses whose results are associations (an over-represented set, motif or heritability), and ones that
# predict activity from expression (upstream regulators, z-scores): both are predicted, not measured.
# "motif" only as an analysis (motif analysis, enriched motifs), not in a name ("C-C motif chemokine 7").
_ASSOCIATION_ANALYSIS = re.compile(
    r"enrich|over-?represent|heritab|\bldsc\b|\bgsea\b|gene[- ]set"
    r"|\bmotifs?\s+(?:analysis|enrichment|scan|search|discovery|logo|hits?|occurrence)"
    r"|\b(?:enriched|known|de novo|top)\s+(?:\w+\s+)?motifs?\b", re.I)
_ACTIVITY_PREDICTION = re.compile(r"upstream regulator|z-?score|predicted (?:activ|inhib)|\bipa\b", re.I)


def _association_if_enrichment(rel: BiologicalRelation) -> BiologicalRelation:
    """An enrichment, motif or heritability result is an association: a causal, regulatory or binding relation
    the model gave for it becomes associates_with, predicted. Activity predicted from expression keeps its
    relation and is marked predicted."""
    why = rel.reasoning or ""
    group = r"(?:module|cluster|gene[- ]set|program)"
    grouped = any(re.match(rf"{group}\b", n, re.I)                     # the name already says it: "Module M2"
                  or re.search(rf"\b{group}\s+{re.escape(n)}\b", why, re.I)   # or the reading does: "module M2"
                  for n in (rel.subject_name, rel.object_name))     # an edge to a gene module is an association
    if not (_ASSOCIATION_ANALYSIS.search(why) or grouped):
        return rel.model_copy(update={"evidence": "predicted"}) if _ACTIVITY_PREDICTION.search(why) else rel
    if rel.relation.value.startswith(("associat", "correlat", "genetically_associated")):
        return rel.model_copy(update={"evidence": "predicted"})          # an association, still inferred
    return rel.model_copy(update={"relation": RelationType.ASSOCIATES_WITH, "evidence": "predicted"})


def _fix_type(rel: BiologicalRelation):
    """The relation with a type its subject allows, or None when no valid type applies."""
    if rel.relation.value != "expressed_in" or rel.subject_type.value in _MOLECULAR:
        return rel
    if rel.subject_type.value == "CELL_TYPE" and rel.object_type.value in _PLACES:
        return rel.model_copy(update={"relation": RelationType.PART_OF})
    return None


def _salvage(raw: str):
    """Kind, summary and every complete relation from a reply cut off at the output limit."""
    start = raw.find("[", raw.find('"relations"'))
    if start < 0:
        return None
    dec, rels, i = json.JSONDecoder(), [], start + 1
    while True:
        while i < len(raw) and raw[i] in " \t\r\n,":
            i += 1
        try:
            obj, i = dec.raw_decode(raw, i)
        except ValueError:
            break
        rels.append(obj)
    field = lambda k: (m.group(1) if (m := re.search(rf'"{k}"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)) else "")
    return {"kind": field("kind") or "other", "summary": field("summary"), "species": field("species"),
            "relations": rels, "truncated": True}

_FORMAT = """\
Return ONLY this JSON:
{
  "kind": "diagram | chart | table | photo | text | other",
  "summary": "<2-5 sentences: what each panel shows, in words>",
  "species": "<organism the figure's data come from, as the caption or labels state it; empty if not stated>",
  "relations": [
    {
      "extraction_viable": true,
      "panel": "<panel letter, or empty>",
      "subject_name": "<entity exactly as labelled in the figure>",
      "subject_type": "<EntityType value>",
      "relation": "<RelationType value>",
      "object_name": "<entity exactly as labelled in the figure>",
      "object_type": "<EntityType value>",
      "negated": false,
      "confidence": 0.0,
      "reasoning": "<min 50 chars — what in the figure shows this (arrow, link, highlighted cell, significant bar)>",
      "species": "", "tissue": "", "condition": "", "effect_size": "",
      "evidence": "measured"
    }
  ]
}"""

_RULES = """\
RULES:
1. kind: diagram = pathway, mechanism, network, genome-track or schematic; chart = plot or heatmap;
   table = a table of findings; photo = microscopy, blot, gel or photograph; text = a page of text;
   other = logo or decoration. Give relations only for diagram, chart and table.
2. Extract only relations the FIGURE shows — arrows, drawn links, labelled associations, cells marked
   as significant or supported. Never add background knowledge or relations found only in the caption.
3. Subjects and objects are named biological entities as labelled in the figure (genes, variants such
   as rs IDs, proteins, cell types, diseases, chemicals). Never numbers, p-values, axis labels,
   method names or panel titles.
4. relation, subject_type and object_type MUST be values from the lists above.
5. One object per distinct subject–relation–object triple; be precise. Give every relation the figure
   shows, up to {max_relations}: a chart comparing conditions across several genes gives one relation per
   gene it shows as significantly changed.
6. If the figure shows no relation, return an empty relations list.
7. The first image is the whole figure; any further images are zoomed quarters of it — use them to
   read small labels. Spell every name exactly as in TEXT FOUND IN THE FIGURE.
8. In tables, pair values from the SAME row only; follow each row across before moving to the next.
9. Charts and heatmaps: include the results the figure marks as significant (beyond a threshold line,
   starred, highlighted or labelled enriched); skip the ones it shows as not significant.
10. Never relate an entity to itself. A similarity or correlation matrix comparing the same kinds of
   things (cell types vs cell types, samples vs samples) shows no biological relation — skip it.
11. Each name must be one specific entity, never a group or category ('target genes', 'SNPs',
   'altered TFs', 'top motifs', 'modules'). A cell type found in a tissue is part_of that tissue.
12. Two items are related only where the figure links them: an arrow or line, the same row of one
   table, or the cell where a row and a column of one matrix meet. Items in separate panels, or in
   lists or columns placed side by side, are never related by their position. In a table row, each
   value describes the row's subject (its first column); two values from other columns of that row
   (e.g. a process and a motif) are not related to each other.
13. A colour, cluster, box or legend group shows only that its items share the group — never a relation
   between an item and the group.
14. evidence: predicted for activity an analysis infers (upstream regulator or pathway analysis,
   z-scores, enrichment); measured for observed results.
15. Enrichment charts (gene-set, pathway or GO enrichment; –log10 P bars; enrichment heatmaps) show that the
   genes changed in a condition fall in a category more often than by chance — an association. Use
   associates_with, never a causal or regulatory relation (upstream of, regulates, activates, causes).
16. A name holds the entity only. A time point, dose or duration written with it ('5 days RTD-1',
   '10 uM drug', 'day 3 cohort') goes in condition; the name is the entity ('RTD-1').
17. When the caption states the direction of an effect the figure shows ('suppresses', 'increased',
   'reduced'), use that direction (downregulates, upregulates, decreases…), not an undirected relation.
18. Grouped or paired bars (a legend names the groups, e.g. filled vs open bars): read only the bars of the
   group the relation is about. For scores centred on zero (z-score, log fold change), above zero means
   activated or increased in that group, below zero inhibited or decreased.
19. A stimulus or treatment the figure compares (columns marked – and +, or with and without it) is an agent
   too: give its own effect (stimulus upregulates the gene) as well as the effects measured under it; the
   stimulus also goes in condition for those."""


def _compact(title: str, taxonomy: dict) -> str:
    """One line per type: definition and what it is not (the full examples would double the prompt)."""
    lines = [f"{title} — use ONLY values from this list:"]
    for key, entry in taxonomy.items():
        not_this = f" [NOT: {entry['not_this']}]" if entry.get("not_this") else ""
        lines.append(f"  {key.value}: {entry['definition']}{not_this}")
    return "\n".join(lines)


def _system_prompt() -> str:
    return ("You are a biomedical relation extraction expert reading a FIGURE from a scientific paper.\n\n"
            + _compact("RELATION TYPES", TAXONOMY) + "\n\n" + _compact("ENTITY TYPES", ENTITY_TAXONOMY)
            + "\n\n" + _FORMAT + "\n\n" + _RULES.replace("{max_relations}", str(_MAX_RELATIONS)))


def _rgb(image: bytes):
    import pymupdf
    pix = pymupdf.Pixmap(image)
    if pix.alpha or pix.n > 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix) if pix.n - pix.alpha > 3 else pymupdf.Pixmap(pix, 0)
    return pix


def _fit(pix, clip=None) -> bytes:
    """PNG of the pixmap (or a clip of it), scaled down to at most _MAX_SIDE."""
    import pymupdf
    w, h = (clip.width, clip.height) if clip else (pix.width, pix.height)
    f = min(1.0, _MAX_SIDE / max(w, h))
    out = pymupdf.Pixmap(pix, max(1, int(w * f)), max(1, int(h * f)), clip) if (clip or f < 1) else pix
    return out.tobytes("png")


def _images(image: bytes) -> list:
    """The whole figure, plus 4 overlapping zoomed quarters when it is large."""
    import pymupdf
    pix = _rgb(image)
    out = [_fit(pix)]
    if max(pix.width, pix.height) >= _TILE_FROM:
        w, h = pix.width, pix.height
        ox, oy = w // 10, h // 10                                      # 10% overlap
        for x0, y0 in ((0, 0), (w // 2 - ox, 0), (0, h // 2 - oy), (w // 2 - ox, h // 2 - oy)):
            out.append(_fit(pix, pymupdf.IRect(x0, y0, min(w, x0 + w // 2 + ox), min(h, y0 + h // 2 + oy))))
    return out


def _ask(messages: list) -> dict:
    """The model's JSON answer. A reply cut off at the output limit keeps its complete relations;
    any other malformed reply is retried once."""
    for attempt in (1, 2):
        raw = call_llm(messages, max_tokens=_MAX_TOKENS, wall_timeout=_TIMEOUT)
        try:
            data = parse_json(raw)
            if isinstance(data, dict):
                return data
        except ValueError as e:                                  # JSONDecodeError is a ValueError
            salvaged = _salvage(raw)
            if salvaged and salvaged["relations"]:
                logger.info("Figure reply cut off; kept %d complete relations", len(salvaged["relations"]))
                return salvaged
            if attempt == 2:
                raise
            logger.info("Figure reply was not valid JSON, retrying: %s", e)
    raise ValueError("figure reply is not a JSON object")


def read_figure(image: bytes, caption: str = "", label: str = "", context: set = None) -> dict:
    """{'kind', 'summary', 'relations': [(panel, BiologicalRelation)], 'invalid': n, 'ungrounded': n}.

    context: words of the paper's text; names found there are accepted too."""
    user = (f"{label}. {caption}" if label else caption) or "(no caption)"
    ocr = figure_text(image)
    text = f"Caption: {user}"
    if ocr.strip():
        text += "\n\nTEXT FOUND IN THE FIGURE (OCR, exact spelling):\n" + " ".join(ocr.split())[:_MAX_OCR_CHARS]
    content = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}
               for png in _images(image)]
    data = _ask([
        {"role": "system", "content": _system_prompt()},
        {"role": "user", "content": content + [{"type": "text", "text": text + "\n\nReturn JSON only."}]},
    ])
    kind = str(data.get("kind", "other")).strip().lower()
    kind = kind if kind in KINDS else "other"
    # Names must exist in the figure, its caption or the paper. Only without Tesseract and paper text is nothing checkable.
    from src.figures.ocr import available
    checkable = available() or context or (caption or "").strip()          # OCR, paper text or a caption
    known = (tokens(ocr + " " + user) | (context or set())) if checkable else None
    relations, invalid, ungrounded, not_entities = [], 0, 0, 0
    names = [r.get(s) for r in data.get("relations") or [] if isinstance(r, dict)
             for s in ("subject_name", "object_name") if isinstance(r.get(s), str)]
    tagged = _tags_label_convention(ocr) or _tags_label_convention("\n".join(names))   # OCR, else the names read
    figure_species = _organism(str(data.get("species") or ""))
    if kind in ("diagram", "chart", "table"):
        for r in data.get("relations") or []:
            if len(relations) >= _MAX_RELATIONS:                       # the per-figure cap, enforced
                break
            if not isinstance(r, dict) or r.get("extraction_viable") is False:
                continue
            panel = str(r.pop("panel", "") or "").strip()
            if not str(r.get("species") or "").strip():
                r["species"] = figure_species         # the figure's organism unless the relation names one
            for side in ("subject_name", "object_name"):
                if isinstance(r.get(side), str):
                    r[side] = _clean_name(r[side], tagged)
            r = _time_out_of_name(r)
            try:
                rel = _fix_type(BiologicalRelation(**_canonical_direction(r)))
                rel = _amount_if_holder(_association_if_enrichment(rel)) if rel else rel
            except (ValidationError, TypeError) as e:
                invalid += 1
                logger.info("Figure relation dropped (invalid): %s", str(e)[:200])
                continue
            if rel is None:                                           # no relation type fits this subject
                invalid += 1
                continue
            if known is not None and not (grounded(rel.subject_name, known) and grounded(rel.object_name, known)):
                ungrounded += 1                                       # a name the source doesn't contain
                logger.info("Figure relation dropped (name not in figure or paper): %s -> %s",
                            rel.subject_name, rel.object_name)
                continue
            same = lambda a, b: re.sub(r"\s+", "", a.lower()) == re.sub(r"\s+", "", b.lower())   # keeps CD4+ vs CD4-
            why = ("self-loop" if same(rel.subject_name, rel.object_name)
                   else _not_an_entity(rel.subject_name, rel.subject_type.value)
                   or _not_an_entity(rel.object_name, rel.object_type.value))
            if why:
                not_entities += 1
                logger.info("Figure relation dropped (%s): %s -> %s", why, rel.subject_name, rel.object_name)
                continue
            relations.append((panel, rel))
    return {"kind": kind, "summary": str(data.get("summary", "")).strip(), "relations": relations,
            "invalid": invalid, "ungrounded": ungrounded, "not_entities": not_entities, "ocr": ocr}
