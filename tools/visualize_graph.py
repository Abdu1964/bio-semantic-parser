#!/usr/bin/env python3
"""
tools/visualize_graph.py
─────────────────────────
Reads Neo4j CSV files and generates an interactive knowledge graph HTML.

Features (like Neo4j Browser):
  • Click node   → side panel: name, type, ID, all connected relations
  • Click edge   → side panel: subject → predicate → object, confidence,
                               species, condition, source paper, reasoning
  • Hover        → quick tooltip
  • Search box   → filter nodes by name
  • Legend       → node type / relation type colours
  • Dark theme   → same aesthetic as Neo4j Browser

Usage:
  python tools/visualize_graph.py                     # most recent run
  python tools/visualize_graph.py --all               # all runs merged
  python tools/visualize_graph.py --run-dir <path>
"""
from __future__ import annotations

import argparse
import csv
from html import escape as _html_escape
import json
import re
from pathlib import Path

try:                                                    # PLN proof view (steps and arithmetic); none without pln/
    from pln.writer.proof_html import PROOF_JS as _PROOF_JS
except ImportError:
    _PROOF_JS = ""


# ── Colour palette ─────────────────────────────────────────────────────────────

NODE_COLORS: dict = {
    "gene":                "#4F9CF9",
    "protein":             "#6366F1",
    "transcript":          "#818CF8",
    "rna":                 "#A78BFA",
    "genomic_variant":     "#C084FC",
    "small_molecule":      "#34D399",
    "drug":                "#10B981",
    "disease":             "#F87171",
    "cancer":              "#EF4444",
    "phenotype":           "#FBBF24",
    "symptom":             "#F59E0B",
    "pathway":             "#E879F9",
    "biological_process":  "#D946EF",
    "molecular_function":  "#A855F7",
    "cellular_component":  "#7C3AED",
    "tissue":              "#2DD4BF",
    "cell_type":           "#14B8A6",
    "cell_line":           "#0D9488",
    "organism":            "#FB7185",
    "enhancer":            "#F472B6",
    "other":               "#64748B",
}

EDGE_COLORS: dict = {
    "inhibits":            "#E74C3C",
    "downregulates":       "#E74C3C",
    "prevents":            "#E74C3C",
    "activates":           "#27AE60",
    "upregulates":         "#27AE60",
    "promotes":            "#2ECC71",
    "regulates":           "#F39C12",
    "deacetylates":        "#3498DB",
    "acetylates":          "#85C1E9",
    "phosphorylates":      "#2E86C1",
    "dephosphorylates":    "#A9CCE3",
    "methylates":          "#1A5276",
    "demethylates":        "#2471A3",
    "ubiquitinates":       "#154360",
    "sumoylates":          "#1B4F72",
    "binds_to":            "#8E44AD",
    "interacts_with":      "#9B59B6",
    "is_target_of":        "#7D3C98",
    "extends_lifespan":    "#1E8449",
    "reduces_lifespan":    "#922B21",
    "extends_healthspan":  "#239B56",
    "reduces_healthspan":  "#A93226",
    "treats":              "#2980B9",
    "palliates":           "#5DADE2",
    "biomarker_for":       "#16A085",
    "causes":              "#E67E22",
    "associates_with":     "#A569BD",
    "correlates_with":     "#BB8FCE",
    "predicts":            "#7FB3D3",
    "expressed_in":        "#45B39D",
    "participates_in":     "#76D7C4",
    "part_of":             "#48C9B0",
    "catalyzes":           "#F7DC6F",
    "secretes":            "#F0E68C",
    "infects":             "#FF6347",
    "_default":            "#7F8C8D",
}


def _parse_channels(raw) -> dict:
    """Parse confidence_channels from CSV cell (JSON string or dict)."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return {}


def _node_color(entity_type: str) -> str:
    return NODE_COLORS.get(entity_type.lower(), NODE_COLORS["other"])


def _edge_color(relation: str) -> str:
    return EDGE_COLORS.get(relation.lower(), EDGE_COLORS["_default"])


def _display_name(entity_id: str, name: str) -> str:
    label = name or entity_id
    if label.startswith("TEXT:"):
        label = label[5:].replace("_", " ").title()
    return label


def _read_nodes(neo4j_dir: Path) -> dict:
    """Read all nodes_*.csv from any subfolder depth."""
    nodes = {}
    for csv_path in neo4j_dir.rglob("nodes_*.csv"):
        with open(csv_path, encoding="utf-8") as f:
            for row in csv.DictReader(f, delimiter="|"):
                nid = row.get("id", "")
                if not nid:
                    continue
                props = {k: v for k, v in row.items() if v is not None}
                props.setdefault("entity_type", "OTHER")
                nodes[nid] = props
    return nodes


def _read_edges(neo4j_dir: Path) -> list:
    """
    Read all edges_*.csv from any subfolder depth.
    New structure: {entity_type}/edges_{relation}.csv
    Old structure: {entity_type}_{relation}_{target_type}/edges_*.csv
    Both work — we just rglob for edges_*.csv.
    """
    edges = []
    eid   = 0
    seen  = set()   # deduplicate (source_id, relation, target_id)
    for csv_path in neo4j_dir.rglob("edges_*.csv"):
        with open(csv_path, encoding="utf-8") as f:
            for row in csv.DictReader(f, delimiter="|"):
                sid = row.get("source_id", "")
                tid = row.get("target_id", "")
                rel = row.get("relation", "related_to")
                if not sid or not tid:
                    continue
                key = (sid, rel, tid)
                if key in seen:
                    continue
                seen.add(key)
                eid += 1
                # CSV uses 'source_papers' (plural); 'source_paper' is the legacy single-paper field.
                # Value can be a raw hash string or a JSON-encoded array — normalize to a single ID.
                _sp_raw = row.get("source_paper", "") or row.get("source_papers", "")
                if _sp_raw.startswith("["):
                    try:
                        import json as _j; _sp = (_j.loads(_sp_raw) or [""])[0]
                    except Exception:
                        _sp = _sp_raw
                else:
                    _sp = _sp_raw
                edges.append({
                    "id":           eid,
                    "source_id":    sid,
                    "source_name":  row.get("source_name", ""),
                    "target_id":    tid,
                    "target_name":  row.get("target_name", ""),
                    "relation":     rel,
                    "confidence":   float(row.get("confidence", 0.0) or 0.0),
                    "negated":      row.get("negated", "false").lower() == "true",
                    "source_paper":  _sp,
                    "source_papers": row.get("source_papers", ""),
                    "section":       row.get("section", ""),
                    "species":       row.get("species", ""),
                    "tissue":        row.get("tissue", ""),
                    "condition":     row.get("condition", ""),
                    "effect_size":   row.get("effect_size", ""),
                    "reasoning":     row.get("reasoning", ""),
                    "validation":    row.get("validation_verdict", ""),
                    "review_reason": row.get("review_reason", ""),
                    "_paper":        _sp,
                    "_paper_url":    row.get("paper_url", ""),
                    "_source_name":  row.get("paper_source", ""),
                    "_conf_channels": _parse_channels(row.get("confidence_channels", "")),
                })
    return edges


def _paren_balance(line: str) -> int:
    """Open minus close parentheses outside quoted strings (reasoning and evidence text may hold either)."""
    depth, quoted = 0, False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        elif not quoted:
            depth += (ch == "(") - (ch == ")")
    return depth


def _sexprs(path: Path):
    """Top-level s-expressions of a MeTTa file, as (head, args) with quotes kept on string args."""
    depth, buf = 0, []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(";"):
            continue
        buf.append(line)
        depth += _paren_balance(line)
        if depth <= 0:
            expr, buf, depth = " ".join(buf), [], 0
            parts, d, cur, q = [], 0, [], False
            for ch in expr[1:-1]:
                if ch == '"':
                    q = not q
                elif not q and ch in "()":
                    d += 1 if ch == "(" else -1
                elif not q and ch == " " and d == 0:
                    if cur:
                        parts.append("".join(cur))
                    cur = []
                    continue
                cur.append(ch)
            if cur:
                parts.append("".join(cur))
            if parts:
                yield parts[0], parts[1:]


def _term(expr: str) -> tuple:
    """(entity type, ID) of '(gene HGNC_1)'; ('', '') for anything else."""
    p = expr.strip("()").split()
    return (p[0], p[-1]) if expr.startswith("(") and len(p) == 2 else ("", "")


def _score(fact: dict) -> float:
    """A fact's 5-channel score from its MeTTa lines: (strength …), or in files written before that line,
    (stv score …) or (confidence score)."""
    raw = fact.get("strength") or (fact.get("stv") or "").split(" ")[0] or fact.get("confidence") or 0.0
    try:
        return float(raw)
    except ValueError:
        return 0.0


def _read_metta(metta_dir: Path) -> tuple:
    """Nodes and edges of a run's MeTTa files, with the same fields as the Neo4j CSV readers give, so a run
    written only as MeTTa draws the same graph."""
    unq = lambda v: v[1:-1] if len(v) > 1 and v[0] == v[-1] == '"' else v
    nodes: dict = {}
    for path in metta_dir.rglob("nodes_*.metta"):
        for head, args in _sexprs(path):
            etype, nid = _term(args[0]) if args else ("", "")
            if not nid and len(args) == 1:                          # (gene HGNC_1): the node itself
                etype, nid = head, args[0]
                nodes.setdefault(nid, {"id": nid, "entity_type": etype.upper()})
                continue
            if nid and len(args) > 1:
                n = nodes.setdefault(nid, {"id": nid, "entity_type": etype.upper()})
                key = {"node_source_url": "source_url"}.get(head, head)
                n[key] = unq(args[1])
    edges, latest, seen = [], {}, set()
    for path in metta_dir.rglob("edges_*.metta"):
        for head, args in _sexprs(path):
            if len(args) < 2:
                continue
            if args[0].startswith("(") and not _term(args[0])[1]:  # a line about a fact: (key <fact> value)
                fact = latest.get(args[0])
                if fact is not None:
                    fact[head] = unq(args[1])
                continue
            (st, sid), (ot, tid) = _term(args[0]), _term(args[1])
            if not sid or not tid or (sid, head, tid) in seen:
                continue
            seen.add((sid, head, tid))
            for nid, et in ((sid, st), (tid, ot)):
                nodes.setdefault(nid, {"id": nid, "entity_type": et.upper()})
            latest[f"({head} {args[0]} {args[1]})"] = fact = {"relation": head, "source_id": sid, "target_id": tid}
            edges.append(fact)
    out = []
    for f in edges:
        name = lambda i: nodes.get(i, {}).get("name", "")
        out.append({
            "id": 0, "source_id": f["source_id"], "source_name": name(f["source_id"]),
            "target_id": f["target_id"], "target_name": name(f["target_id"]), "relation": f["relation"],
            "confidence": _score(f), "negated": f.get("negated", "False").lower() == "true",
            "source_paper": f.get("source", ""), "source_papers": f.get("source", ""), "section": f.get("section", ""),
            "species": f.get("species", ""), "tissue": f.get("tissue", ""), "condition": f.get("condition", ""),
            "effect_size": f.get("effect_size", ""), "reasoning": f.get("reasoning", ""), "validation": "",
            "review_reason": "", "_paper": f.get("source", ""), "_paper_url": f.get("paper_url", ""),
            "_source_name": f.get("paper_source", ""), "_conf_channels": {},
        })
    return nodes, out


def build_graph_data(neo4j_dirs: list) -> tuple:
    """Nodes and edges of each run: its Neo4j CSVs, or its MeTTa files (run/metta) when it has no CSVs, so a run
    written in either format draws the same graph."""
    all_nodes: dict = {}
    all_edges: list = []
    for neo4j_dir in neo4j_dirs:
        metta_dir = Path(neo4j_dir).parent / "metta"
        if neo4j_dir.exists() and any(neo4j_dir.rglob("edges_*.csv")):
            print(f"  Loading: {neo4j_dir}")
            nodes, edges = _read_nodes(neo4j_dir), _read_edges(neo4j_dir)
        elif metta_dir.exists():
            print(f"  Loading: {metta_dir}")
            nodes, edges = _read_metta(metta_dir)
        else:
            continue
        all_nodes.update(nodes)
        all_edges.extend(edges)
    for i, e in enumerate(all_edges, 1):          # each folder numbers its edges from 1
        e["id"] = i
    return all_nodes, all_edges


def render_html(nodes: dict, edges: list, output_path: Path, title: str,
                paper_meta: dict = None, papers_panel: list = None,
                fast_physics: bool = False, paper_order: list = None) -> None:
    """
    Generate a rich interactive HTML graph with click panels.

    papers_panel: list of dicts with keys:
        paper_id, pct, n_conf, n_total, ver_html_uri, source_url
    When provided, adds a Papers tab to the header for the unified graph.
    """
    _vis_inline = (
        '<script src="/static/js/vis-network.min.js" '
        'onerror="this.onerror=null;this.src='
        "'https://unpkg.com/vis-network/standalone/umd/vis-network.min.js'\""
        '></script>'
    )

    big = len(nodes) > 400          # large graphs: lighter layout and drawing, so pan and zoom stay smooth
    degrees: dict = {}
    for e in edges:
        degrees[e["source_id"]] = degrees.get(e["source_id"], 0) + 1
        degrees[e["target_id"]] = degrees.get(e["target_id"], 0) + 1

    vis_nodes = []
    for nid, n in nodes.items():
        etype  = n.get("entity_type", "OTHER")
        name   = _display_name(nid, n.get("name", ""))
        color  = _node_color(etype)
        degree = degrees.get(nid, 0)
        type_label = etype.replace("_", " ").title()
        all_props = {k: v for k, v in n.items() if v is not None and str(v).strip()}

        vis_nodes.append({
            "id":    nid,
            "label": name,
            "title": f"{name} ({type_label})",
            "color": {"background": color,
                      "border": color,
                      "highlight": {"background": "#FFFFFF", "border": color},
                      "hover":     {"background": "#FFFFFF", "border": color}},
            "size":  (min(34, 10 + 4 * degree ** 0.5) if big else min(60, max(18, 12 + degree * 5))),
            "font":  {"color": "#ffffff", "size": 12, "face": "Inter, sans-serif",
                      "strokeWidth": 3, "strokeColor": "#00000066"},
            "shadow": {"enabled": not big, "color": color + "88", "size": 16, "x": 0, "y": 0},
            "borderWidth": 2,
            "borderWidthSelected": 3,
            "_name":  name,
            "_type":  etype,
            "_props": all_props,
        })

    vis_edges = []
    for e in edges:
        rel     = e["relation"]
        neg     = e["negated"]
        # Human-approved: has review_reason (was flagged by Layer 7) but passed human review
        _review_reason = e.get("review_reason", "") or e.get("_review_reason", "")
        _verdict = e.get("validation", "") or e.get("_validation", "")
        _human   = bool(_review_reason) or _verdict in ("REVIEW", "REJECT")
        inf     = bool(e.get("inferred"))                # derived by PLN, not stated in a paper
        color   = "#a855f7" if inf else "#888888" if neg else ("#F59E0B" if _human else _edge_color(rel))
        label   = ("⛓ " if inf else "") + ("✗ " if neg else "") + ("👤 " if _human else "") + rel.replace("_", " ")
        conf    = e["confidence"]
        vis_edges.append({
            "id":     e["id"],
            "from":   e["source_id"],
            "to":     e["target_id"],
            "label":  label,
            "title":  f"{rel} ({conf:.0%})",
            "color":  {"color": color + "cc", "highlight": "#ffffff", "hover": "#ffffff",
                       "opacity": 0.85},
            "width":  max(1.5, conf * 3.5),
            "dashes": [6, 4] if inf else neg,
            "arrows": {"to": {"enabled": True, "scaleFactor": 0.6}},
            "font":   {"color": "#ffffff", "size": 11, "align": "middle",
                       "face": "Inter, sans-serif",
                       "strokeWidth": 3, "strokeColor": "#00000066"},
            "shadow": {"enabled": not big, "color": color + "55", "size": 8, "x": 0, "y": 0},
            "_relation":     rel,
            "_subject_name": _display_name(e["source_id"], e.get("source_name", "")),
            "_object_name":  _display_name(e["target_id"], e.get("target_name", "")),
            "_subject_id":   e["source_id"],
            "_object_id":    e["target_id"],
            "_confidence":   conf,
            "_negated":      neg,
            "_inferred":     inf,
            "_via":          e.get("inferred_via", ""),
            "_trace":        e.get("trace"),
            "_pln":          e.get("pln"),
            # source_paper may be empty when rebuilt from unified DB (uses source_papers JSON)
            # fall back to first entry of source_papers JSON array
            "_paper":        (e.get("source_paper", "") or
                              (__import__('json').loads(e.get("source_papers","[]") or "[]") or [""])[0]),
            "_section":      e.get("section", ""),
            "_species":      e.get("species", ""),
            "_tissue":       e.get("tissue", ""),
            "_condition":    e.get("condition", ""),
            "_effect_size":  e.get("effect_size", ""),
            "_reasoning":      e.get("reasoning", ""),
            "_validation":     e.get("validation", ""),
            "_conf_channels":  e.get("_conf_channels", {}),
        })

    shown_etypes = {n.get("entity_type", "OTHER") for n in nodes.values()}
    shown_rels   = {e["relation"] for e in edges}
    legend_nodes = [(t, NODE_COLORS.get(t.lower(), "#95A5A6"))
                    for t in sorted(shown_etypes)]
    legend_edges = [(r, _edge_color(r)) for r in sorted(shown_rels)]

    nodes_json = json.dumps(vis_nodes)
    edges_json = json.dumps(vis_edges)

    # ── Build doc_id → human title from checkpoints ──────────────────────────
    # Rule: PDF papers → filename without .pdf  (e.g. "Cell.pdf" → "Cell")
    #       Database papers → their ID          (e.g. "PMC6746067")
    _ckpt_root = Path(__file__).resolve().parent.parent / "data" / "checkpoints"
    _kg_root   = Path(__file__).resolve().parent.parent / "data" / "kg_output"
    _title_map: dict = {}
    if _ckpt_root.exists():
        for _mf in _ckpt_root.glob("*/meta.json"):
            try:
                _m    = json.loads(_mf.read_text())
                _did  = _m.get("doc_id", "")
                _src  = _m.get("source_name", "")
                _url  = _m.get("url", "")
                if not _did:
                    continue
                if _src == "pdf":
                    _fname = Path(_url).stem if _url else _m.get("paper_title", _did)
                    _label = _fname or _did
                    _title_map[_did] = _label
                    # Also map every source_paper DOI/ID that the DOI extractor
                    # produced from this PDF — found in the run folder CSV files.
                    # The run folder name contains the first 12 chars of the hash.
                    _hash_prefix = _did[:12]
                    for _run in sorted(_kg_root.glob(f"*_{_hash_prefix}*"), reverse=True):
                        for _csv in _run.rglob("edges_*.csv"):
                            try:
                                import csv as _csv_mod
                                with open(_csv, newline="", encoding="utf-8") as _cf:
                                    for _row in _csv_mod.DictReader(_cf, delimiter="|"):
                                        _sp = (_row.get("source_paper") or
                                               _row.get("source_papers") or "").strip()
                                        if _sp and _sp != _did:
                                            _title_map.setdefault(_sp, _label)
                            except Exception:
                                pass
                        break  # only most recent run needed
                else:
                    _title_map[_did] = _did
            except Exception:
                pass
    # Also add paper IDs from the unified DB that have no checkpoint
    _main_db = Path(__file__).resolve().parent.parent / "data" / "triple_store_neo4j.db"
    _kg_run_root = Path(__file__).resolve().parent.parent / "data" / "kg_output"
    if _main_db.exists():
        try:
            import sqlite3 as _sq, re as _re_db
            _c = _sq.connect(str(_main_db))
            for _row in _c.execute("SELECT DISTINCT source_papers FROM triples").fetchall():
                try:
                    _sps = json.loads(_row[0] or "[]")
                    for _sp in _sps:
                        if not _sp or _sp in _title_map: continue
                        if _re_db.match(r'^[0-9a-f]{32,}$', _sp):
                            # PDF hash with no checkpoint — use short hash as label
                            _title_map[_sp] = f"PDF·{_sp[:8]}"
                        elif not _sp.startswith("10."):
                            # Database paper (PMC, PMID) → use ID as label
                            _title_map[_sp] = _sp
                except Exception:
                    pass
            _c.close()
        except Exception:
            pass

    # Final fallback: any ID in the graph edges that co-occurs with a known title
    for _e in edges:
        _sp = _e.get("_paper", "")
        if not _sp:
            continue
        try:
            _ids = json.loads(_sp) if _sp.startswith("[") else [_sp]
        except Exception:
            _ids = [_sp]
        _found = next((_title_map[_i] for _i in _ids if _i in _title_map), None)
        if _found:
            for _i in _ids:
                _title_map.setdefault(_i, _found)
    _title_map_json = json.dumps(_title_map)

    _meta = paper_meta or {}
    if not _meta and edges:
        # Auto-collect from the first edge that has source info
        for _e in edges:
            if _e.get("_paper"):
                _meta.setdefault("doc_id",     _e.get("_paper", ""))
            if _e.get("_paper_url"):
                _meta.setdefault("paper_url",  _e.get("_paper_url", ""))
            if _e.get("_source_name"):
                _meta.setdefault("source",     _e.get("_source_name", ""))
            if _meta.get("doc_id"): break

    def _source_url(doc_id: str, source: str) -> str:
        import re as _re
        if not doc_id: return ""
        if doc_id.startswith("http"): return doc_id
        if _re.match(r"PMC\d+", doc_id, _re.I):
            return f"https://www.ncbi.nlm.nih.gov/pmc/articles/{doc_id.upper()}/"
        if _re.fullmatch(r"\d{6,9}", doc_id):
            return f"https://pubmed.ncbi.nlm.nih.gov/{doc_id}/"
        if doc_id.startswith("10."):
            return f"https://doi.org/{doc_id}"
        if _re.match(r"GSE\d+", doc_id, _re.I):
            return f"https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={doc_id}"
        if _re.match(r"NCT\d+", doc_id, _re.I):
            return f"https://clinicaltrials.gov/study/{doc_id}"
        # SHA256 = local PDF — no external URL
        return ""

    def _display_id(doc_id: str) -> str:
        """Short display version of doc_id — use paper title from checkpoint if available."""
        if not doc_id: return "—"
        if doc_id in _title_map:
            return f"PDF · {_title_map[doc_id]}" if (len(doc_id) == 64 and doc_id.isalnum()) else _title_map[doc_id]
        if len(doc_id) == 64 and doc_id.isalnum():  # SHA256 with no title
            return f"PDF · {doc_id[:12]}…"
        return doc_id[:50]

    _doc_id     = _meta.get("doc_id", "")
    _paper_url  = _meta.get("paper_url", "") or _source_url(_doc_id, _meta.get("source",""))
    _src_name   = _meta.get("source", "").upper() or "—"
    _src_badge  = ""
    if _doc_id:
        _badge_text  = _display_id(_doc_id)
        _badge_color = "#2563eb" if "pmc" in _src_name.lower() else \
                       "#059669" if "pubmed" in _src_name.lower() else \
                       "#7c3aed" if "biorxiv" in _src_name.lower() or "medrxiv" in _src_name.lower() else \
                       "#0284c7" if "geo" in _src_name.lower() else \
                       "#d97706" if "clinical" in _src_name.lower() else \
                       "#6b7280"
        _paper_url_esc = _html_escape(_paper_url, quote=True) if _paper_url else ""
        _open_link = f"href='{_paper_url_esc}' target='_blank' rel='noopener noreferrer'" if _paper_url else ""
        _src_badge   = (
            f"<a id='src-badge' {_open_link} style='display:inline-flex;align-items:center;gap:6px;"
            f"background:{_badge_color}18;border:1px solid {_badge_color}44;"
            f"border-radius:6px;padding:4px 10px;text-decoration:none;color:{_badge_color};"
            f"font-size:11px;font-weight:600;font-family:monospace;transition:all .15s;' "
            f"onmouseover=\"this.style.background='{_badge_color}30'\" "
            f"onmouseout=\"this.style.background='{_badge_color}18'\">"
            f"<span style='opacity:.7'>{_src_name}</span>"
            f"<span>{_badge_text}</span>"
            + ("&nbsp;🔗" if _paper_url else "")
            + "</a>"
        )

    _papers_btn  = ""
    _papers_html = ""
    if papers_panel:
        _papers_btn = '<button id="papers-btn" onclick="togglePapersPanel()">📄 Papers (' + str(len(papers_panel)) + ')</button>'
        items = ""
        for p in papers_panel:
            pid   = p.get("paper_id","")
            pct   = p.get("pct", 0)
            nconf = p.get("n_conf", 0)
            ntot  = p.get("n_total", 0)
            ver   = p.get("ver_html_uri","")
            src   = p.get("source_url","")
            col   = "#3fb950" if pct >= 90 else ("#d29922" if pct >= 70 else "#f85149")
            items += f"""<div class="paper-item" onclick="filterByPaper('{pid}')">
  <div class="paper-id">{pid}</div>
  <div class="paper-score" style="color:{col}">{nconf}/{ntot} verified ({pct}%)</div>
  <div class="paper-actions">
    {"<a class='paper-link' href='" + ver + "' target='_blank'>✓ Verification</a>" if ver else ""}
    {"<a class='paper-link' href='" + src + "' target='_blank'>🔗 Source</a>" if src else ""}
  </div>
</div>"""
        _papers_html = f"""<div id="papers-panel">
  <div id="papers-panel-head">
    <h3>📄 Processed Papers</h3>
    <span style="cursor:pointer;color:#4a7fa5;font-size:16px" onclick="togglePapersPanel()">✕</span>
  </div>
  {items}
</div>"""

    _smooth = "false" if big else "{type: 'curvedCW', roundness: 0.2}"
    _solver = ("solver: 'forceAtlas2Based', forceAtlas2Based: {gravitationalConstant: -80, centralGravity: 0.008, "
               "springLength: 140, springConstant: 0.06, damping: 0.6, avoidOverlap: 1}, minVelocity: 1.5,"
               if big else
               "barnesHut: {gravitationalConstant: -12000, centralGravity: 0.1, springLength: 220, "
               "springConstant: 0.04, damping: 0.12, avoidOverlap: 0.3},")
    _n_fwd = sum(1 for e in edges if e.get("inferred") and e.get("inferred_via") != "backward")
    _n_bwd = sum(1 for e in edges if e.get("inferred_via") in ("backward", "both"))
    _chip = ('style="margin-left:8px;padding:4px 10px;border-radius:14px;border:1px solid #a855f766;'
             'background:none;color:#c4b5fd;font-size:12px;cursor:pointer"')
    _inf_chips = (f'<button {_chip} onclick="showInferred(\'\')">All</button>'
                  f'<button id="chip-fwd" {_chip} onclick="showInferred(\'forward\')">⛓ Forward-inferred ({_n_fwd})</button>'
                  f'<button id="chip-bwd" {_chip} onclick="showInferred(\'backward\')">↩ Backward-inferred ({_n_bwd})</button>'
                  if _n_fwd or _n_bwd else '')
    _inf_legend = ('<h4 style="color:#a855f7">Purple dashed = inferred by PLN</h4>'
                   if any(e.get("inferred") for e in edges) else '')
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{title}</title>
{_vis_inline}
<style>
  /* system font stack — no CDN dependency */
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 100%; height: 100%; overflow: hidden; }}
  body {{ background: #060d1a; color: #e2e8f0; font-family: 'Inter', 'Segoe UI', system-ui, sans-serif; display: flex; flex-direction: column; }}
  #header {{ background: linear-gradient(135deg, #0d1929 0%, #0f2136 100%); border-bottom: 1px solid #1a3350; padding: 0 20px; display: flex; align-items: center; gap: 14px; flex-shrink: 0; height: 52px; box-shadow: 0 2px 20px rgba(0,0,0,.5); }}
  #header h1 {{ font-size: 15px; font-weight: 700; color: #00c9b1; letter-spacing: -0.3px; }}
  #stats  {{ font-size: 12px; color: #4a7fa5; margin-left: auto; font-weight: 500; }}
  #search-box {{ background: #0d1f2f; border: 1px solid #1a3350; border-radius: 8px; padding: 6px 12px; color: #e2e8f0; font-size: 12px; width: 240px; font-family: inherit; transition: border-color .2s; }}
  #search-box:focus {{ outline: none; border-color: #00c9b1; box-shadow: 0 0 0 3px rgba(0,201,177,.15); }}
  #main {{ display: flex; height: calc(100vh - 52px); overflow: hidden; }}
  #graph-container {{ flex: 1; position: relative; height: calc(100vh - 52px); overflow: hidden; background: radial-gradient(ellipse at center, #0a1628 0%, #060d1a 70%); }}
  #network {{ width: 100%; height: calc(100vh - 52px); }}
  #side-panel {{ width: 360px; background: linear-gradient(180deg, #0d1929 0%, #0a1421 100%); border-left: 1px solid #1a3350; overflow-y: auto; flex-shrink: 0; transition: width 0.25s cubic-bezier(.4,0,.2,1); box-shadow: -4px 0 24px rgba(0,0,0,.4); }}
  #side-panel.hidden {{ width: 0; overflow: hidden; }}
  #panel-content {{ padding: 20px; }}
  #panel-title {{ font-size: 13px; font-weight: 700; color: #00c9b1; margin-bottom: 16px; border-bottom: 1px solid #1a3350; padding-bottom: 10px; display: flex; align-items: center; gap: 8px; letter-spacing: .3px; text-transform: uppercase; }}
  .badge {{ display: inline-block; padding: 3px 10px; border-radius: 20px; font-size: 10px; font-weight: 700; letter-spacing: .5px; }}
  .field-group {{ margin-bottom: 16px; }}
  .field-label {{ font-size: 10px; color: #4a7fa5; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 5px; font-weight: 600; }}
  .field-value {{ font-size: 12px; color: #cbd5e1; background: rgba(255,255,255,.04); padding: 8px 12px; border-radius: 8px; border: 1px solid #1a3350; word-break: break-word; line-height: 1.5; }}
  .field-value.canonical {{ font-family: 'JetBrains Mono', monospace; font-size: 11px; color: #38bdf8; }}
  .relation-row {{ background: rgba(255,255,255,.03); border: 1px solid #1a3350; border-radius: 8px; padding: 10px 12px; margin-bottom: 8px; cursor: pointer; transition: all .15s; }}
  .relation-row:hover {{ border-color: #00c9b1; background: rgba(0,201,177,.06); transform: translateX(2px); }}
  .relation-arrow {{ color: #00c9b1; font-size: 12px; }}
  .conf-bar {{ height: 3px; border-radius: 2px; background: #1a3350; margin-top: 6px; }}
  .conf-fill {{ height: 100%; border-radius: 2px; background: linear-gradient(90deg, #00c9b1, #4f9cf9); }}
  #placeholder {{ color: #2d5a80; font-size: 13px; text-align: center; padding: 60px 20px; }}
  #placeholder .icon {{ font-size: 48px; margin-bottom: 16px; opacity: .5; }}
  #legend {{ position: absolute; top: 16px; left: 16px; background: rgba(6,13,26,.88); border: 1px solid #1a3350; border-radius: 12px; padding: 12px 16px; font-size: 11px; max-width: 210px; backdrop-filter: blur(8px); }}
  #legend h4 {{ color: #4a7fa5; margin-bottom: 8px; font-size: 10px; text-transform: uppercase; letter-spacing: 1px; font-weight: 600; }}
  .legend-item {{ display: flex; align-items: center; gap: 6px; margin-bottom: 3px; color: #c9d1d9; }}
  .legend-dot {{ width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }}
  .legend-line {{ width: 20px; height: 3px; border-radius: 2px; flex-shrink: 0; }}
  #close-panel {{ cursor: pointer; color: #8b949e; font-size: 18px; margin-left: auto; }}
  #close-panel:hover {{ color: #e6edf3; }}
  .negated-badge {{ color: #f85149; font-size: 11px; }}

  /* ── Node property panel ──────────────────────────────────────────── */
  .node-hero {{ display: flex; align-items: flex-start; gap: 14px; padding: 14px 0 16px; }}
  .node-avatar {{ width: 50px; height: 50px; border-radius: 15px; display: flex; align-items: center; justify-content: center; font-size: 20px; font-weight: 800; color: #04121c; flex-shrink: 0; box-shadow: 0 4px 18px rgba(0,0,0,.4); }}
  .node-hero-info {{ min-width: 0; flex: 1; padding-top: 2px; }}
  .node-hero-name {{ font-size: 16px; font-weight: 700; color: #f1f5f9; line-height: 1.35; word-break: break-word; }}
  .node-hero-caption {{ font-size: 11px; color: #7c94ad; margin-top: 5px; font-style: italic; line-height: 1.5; }}
  .pill {{ display: inline-flex; align-items: center; gap: 4px; padding: 3px 10px; border-radius: 20px; font-size: 10px; font-weight: 700; letter-spacing: .3px; white-space: nowrap; }}
  .pill-ok   {{ background: rgba(52,211,153,.12); color: #34d399; border: 1px solid rgba(52,211,153,.35); }}
  .pill-warn {{ background: rgba(245,158,11,.14); color: #f59e0b; border: 1px solid rgba(245,158,11,.4); }}
  /* Properties — a real key/value table so both columns line up and scan cleanly */
  .prop-table-wrap {{ background: rgba(255,255,255,.03); border: 1px solid #1a3350; border-radius: 10px; overflow: hidden; margin-top: 4px; }}
  .prop-table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
  .prop-table tr {{ border-bottom: 1px solid #16283f; transition: background .15s; }}
  .prop-table tr:last-child {{ border-bottom: none; }}
  .prop-table tr:hover {{ background: rgba(255,255,255,.035); }}
  .prop-table td {{ padding: 9px 12px; vertical-align: top; }}
  .prop-table td.k {{ width: 32%; color: #4a7fa5; font-size: 10.5px; text-transform: uppercase; letter-spacing: .6px; font-weight: 700; white-space: nowrap; }}
  .prop-table td.v {{ color: #e2e8f0; word-break: break-word; }}
  .prop-mono {{ font-family: 'JetBrains Mono', monospace; font-size: 11.5px; color: #7dd3fc; }}
  .copy-btn {{ cursor: pointer; opacity: .45; transition: opacity .15s, transform .15s; font-size: 12px; margin-left: 8px; }}
  .copy-btn:hover {{ opacity: 1; transform: scale(1.15); }}
  .source-btn {{ display: inline-flex; align-items: center; gap: 7px; background: rgba(0,201,177,.1); border: 1px solid rgba(0,201,177,.35); color: #00c9b1; padding: 6px 12px; border-radius: 8px; font-size: 12px; font-weight: 700; text-decoration: none; transition: all .15s; }}
  .source-btn:hover {{ background: rgba(0,201,177,.2); transform: translateY(-1px); box-shadow: 0 4px 14px rgba(0,201,177,.18); }}
  .chip {{ display: inline-block; background: rgba(56,189,248,.1); color: #93d6fb; border: 1px solid rgba(56,189,248,.28); border-radius: 20px; padding: 3px 11px; font-size: 11px; margin: 0 5px 5px 0; }}
  .chip-more {{ cursor: pointer; background: rgba(255,255,255,.05); color: #8ca3bd; border: 1px dashed #3a5a7d; }}
  .chip-more:hover {{ color: #e2e8f0; border-color: #5a86ad; }}
  #paper-filter {{ background: #0d1f2f; border: 1px solid #1a3350; border-radius: 8px; padding: 5px 10px; color: #e2e8f0; font-size: 12px; font-family: inherit; cursor: pointer; max-width: 220px; transition: border-color .2s; }}
  #paper-filter:focus {{ outline: none; border-color: #00c9b1; }}
  #paper-filter option {{ background: #0d1929; }}
  #papers-btn {{ background: rgba(0,201,177,.12); border: 1px solid rgba(0,201,177,.3); border-radius: 8px; padding: 5px 12px; color: #00c9b1; font-size: 12px; font-family: inherit; cursor: pointer; transition: all .2s; white-space: nowrap; }}
  #papers-btn:hover {{ background: rgba(0,201,177,.2); }}
  #logo-home {{ border-radius: 8px; padding: 4px 8px; margin-left: -8px; transition: background .2s; }}
  #logo-home:hover {{ background: rgba(0,201,177,.12); }}
  #papers-panel {{ position: fixed; top: 52px; right: 0; width: 320px; height: calc(100vh - 52px); background: linear-gradient(180deg,#0d1929 0%,#0a1421 100%); border-left: 1px solid #1a3350; overflow-y: auto; z-index: 100; transform: translateX(100%); transition: transform .3s cubic-bezier(.4,0,.2,1); box-shadow: -4px 0 24px rgba(0,0,0,.5); }}
  #papers-panel.open {{ transform: translateX(0); }}
  #papers-panel-head {{ padding: 16px 20px; border-bottom: 1px solid #1a3350; display: flex; align-items: center; justify-content: space-between; }}
  #papers-panel-head h3 {{ font-size: 12px; font-weight: 700; color: #00c9b1; text-transform: uppercase; letter-spacing: 1px; }}
  .paper-item {{ padding: 12px 16px; border-bottom: 1px solid #0f1f30; cursor: pointer; transition: background .15s; }}
  .paper-item:hover {{ background: rgba(0,201,177,.06); }}
  .paper-id {{ font-size: 12px; font-weight: 600; color: #e2e8f0; margin-bottom: 4px; }}
  .paper-score {{ font-size: 11px; margin-bottom: 6px; }}
  .paper-actions {{ display: flex; gap: 6px; flex-wrap: wrap; }}
  .paper-link {{ font-size: 10px; padding: 3px 8px; border-radius: 4px; border: 1px solid #1a3350; color: #4a7fa5; text-decoration: none; transition: all .15s; }}
  .paper-link:hover {{ border-color: #00c9b1; color: #00c9b1; }}

  /* ── Source grounding panel ────────────────────────────────────────── */
  .sg-btn {{ display: inline-flex; align-items: center; gap: 7px; background: rgba(88,166,255,.12); border: 1px solid rgba(88,166,255,.35); color: #58a6ff; padding: 6px 14px; border-radius: 8px; font-size: 12px; font-weight: 700; cursor: pointer; transition: all .15s; font-family: inherit; }}
  .sg-btn:hover {{ background: rgba(88,166,255,.22); transform: translateY(-1px); box-shadow: 0 4px 14px rgba(88,166,255,.15); }}
  .sg-btn:disabled {{ opacity: .5; cursor: wait; }}
  .sg-loading {{ color: #4a7fa5; font-size: 12px; padding: 12px 0; display: flex; align-items: center; gap: 8px; }}
  .spinner {{ width: 16px; height: 16px; border: 2px solid #1a3350; border-top-color: #58a6ff; border-radius: 50%; animation: sg-spin .7s linear infinite; }}
  @keyframes sg-spin {{ to {{ transform: rotate(360deg); }} }}
  .sg-chunk {{ background: rgba(255,255,255,.03); border: 1px solid #1a3350; border-radius: 10px; padding: 14px 16px; margin-bottom: 10px; transition: border-color .2s; }}
  .sg-chunk:hover {{ border-color: #58a6ff44; }}
  .sg-chunk-header {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }}
  .sg-chunk-section {{ font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: .8px; color: #58a6ff; background: rgba(88,166,255,.1); padding: 2px 8px; border-radius: 4px; }}
  .sg-chunk-badge {{ font-size: 9px; font-weight: 700; padding: 2px 7px; border-radius: 4px; }}
  .sg-chunk-badge.both {{ background: rgba(35,134,54,.15); color: #3fb950; border: 1px solid rgba(35,134,54,.35); }}
  .sg-chunk-badge.partial {{ background: rgba(210,153,34,.12); color: #d29922; border: 1px solid rgba(210,153,34,.3); }}
  .sg-chunk-text {{ font-size: 12.5px; color: #000000; background: #ffffff; line-height: 1.65; }}
  .sg-chunk-text .sg-subject, .sg-chunk-text .sg-object {{ background: #ffff00; color: #000000; border-bottom: none; padding: 1px 4px; border-radius: 3px; font-weight: 700; }}
  .sg-chunk-text .sg-source-sentence {{ background: rgba(255, 235, 59, 0.25); border-left: 3px solid #fbc02d; padding: 2px 6px; border-radius: 4px; display: inline; }}
  .sg-empty {{ color: #4a7fa5; font-size: 12px; padding: 16px 0; text-align: center; }}
  .sg-paper-link {{ display: inline-flex; align-items: center; gap: 6px; color: #58a6ff; font-size: 11px; text-decoration: none; margin-top: 8px; padding: 4px 0; transition: color .15s; }}
  .sg-paper-link:hover {{ color: #79c0ff; }}
</style>
</head>
<body>

<div id="header">
  <div id="logo-home" onclick="goHome()" title="Back to pipeline" style="display:flex;align-items:center;gap:8px;cursor:pointer">
    <span style="font-size:20px">🧬</span>
    <h1>{title}</h1>
  </div>
  {_src_badge}
  <select id="paper-filter" onchange="filterByPaper(this.value)" title="Filter by source paper">
    <option value="">📄 All papers</option>
  </select>
  {_papers_btn}
  <input id="search-box" type="text" placeholder="Search nodes…" oninput="searchNodes(this.value)">
  {_inf_chips}
  <span id="stats">{len(nodes)} nodes · {len(edges)} edges</span>
</div>
{_papers_html}

<div id="main">
  <div id="graph-container">
    <div id="network"></div>
    <div id="inf-drawer"><div id="ifd-grip" title="Drag to resize"></div><div class="ifd-head" id="ifd-head"></div><div class="ifd-body" id="ifd-body"></div></div>
    <div id="legend">
      <h4>Node types</h4>
      {"".join(f'<div class="legend-item"><div class="legend-dot" style="background:{c}"></div>{t.replace("_"," ").title()}</div>' for t, c in legend_nodes[:10])}
      <h4 style="margin-top:8px">Edge width = confidence</h4>
      <h4>Dashed = negated</h4>
      {_inf_legend}
    </div>
  </div>

  <div id="side-panel" class="hidden">
    <div id="panel-content">
      <div id="placeholder">
        <div class="icon">👆</div>
        Click a <strong>node</strong> or <strong>edge</strong><br>to see details here
      </div>
    </div>
  </div>
</div>

<script>
{_PROOF_JS}
// Debug: show error visually if vis fails
window.onerror = function(msg, src, line) {{
  var el = document.getElementById('network');
  if (el) el.innerHTML = '<div style="color:#f85149;padding:20px;font-family:monospace;font-size:13px">JS ERROR: ' + msg + '<br>Line: ' + line + '</div>';
}};
if (typeof vis === 'undefined') {{
  var el = document.getElementById('network');
  if (el) el.innerHTML = '<div style="color:#f85149;padding:20px;font-family:monospace;font-size:13px">ERROR: vis-network failed to load. Check network/CSP.</div>';
}}

const NODES_DATA = {nodes_json};
const EDGES_DATA = {edges_json};
const PAPER_ORDER = {json.dumps(paper_order or [])};   // paper IDs, newest run first

function esc(s) {{
  return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}}

// Collapsed-by-default "show more / less" toggle — used for long synonym
// lists and the original full-sentence text behind a compressed node name,
// so the properties panel stays readable without hiding the data entirely.
let _expToggleId = 0;
function expandable(shortHtml, fullHtml) {{
  const id = 'exp' + (_expToggleId++);
  return `<span id="${{id}}-s">${{shortHtml}} <a href="#" onclick="document.getElementById('${{id}}-s').style.display='none';document.getElementById('${{id}}-f').style.display='inline';return false" style="color:#58a6ff;font-size:11px;white-space:nowrap">▾ more</a></span>` +
         `<span id="${{id}}-f" style="display:none">${{fullHtml}} <a href="#" onclick="document.getElementById('${{id}}-f').style.display='none';document.getElementById('${{id}}-s').style.display='inline';return false" style="color:#58a6ff;font-size:11px;white-space:nowrap">▴ less</a></span>`;
}}

// Copies pre-decoded text (read from a data-* attribute, never from an
// inline-onclick string) so canonical IDs with quotes/special chars can't
// break out of the handler.
function copyToClipboard(el, text) {{
  const flash = () => {{
    const prev = el.textContent;
    el.textContent = '✅';
    setTimeout(() => {{ el.textContent = prev; }}, 900);
  }};
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(text).then(flash).catch(flash);
    return;
  }}
  try {{
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
  }} catch (e) {{}}
  flash();
}}

const nodeMap = {{}};
NODES_DATA.forEach(n => nodeMap[n.id] = n);
const edgeMap = {{}};
EDGES_DATA.forEach(e => edgeMap[e.id] = e);

// Global title map and label resolver — used by dropdown AND filterByPaper
const TITLE_MAP = {_title_map_json};
function paperLabel(p) {{
  if (TITLE_MAP[p]) return TITLE_MAP[p];
  if (/^[0-9a-f]{{64}}$/.test(p)) return 'PDF · ' + p.slice(0,12) + '…';
  return p.length > 40 ? p.slice(0,38)+'…' : p;
}}

// Populate paper filter dropdown — unique paper IDs only
(function() {{
  const seen = new Set();
  // Collect all source paper IDs from edges
  const allIds = new Set();
  EDGES_DATA.forEach(e => {{
    const p = e._paper || '';
    if (p.startsWith('[')) {{
      try {{ JSON.parse(p).forEach(x => {{ if (x.trim()) allIds.add(x.trim()); }}); return; }} catch(x) {{}}
    }}
    if (p.trim()) allIds.add(p.trim());
  }});
  // Deduplicate by label — keep only one representative ID per paper name
  const labelToId = new Map();
  allIds.forEach(id => {{
    const label = paperLabel(id);
    // Prefer hash IDs over DOIs as the representative — hashes are stable
    if (!labelToId.has(label) || /^[0-9a-f]{{64}}$/.test(id)) {{
      labelToId.set(label, id);
    }}
  }});
  const sel = document.getElementById('paper-filter');
  const rank = new Map();                          // newest run first; papers with no run date after, by name
  PAPER_ORDER.forEach((id, i) => {{ const l = paperLabel(id); if (!rank.has(l)) rank.set(l, i); }});
  const at = l => rank.has(l) ? rank.get(l) : Infinity;
  [...labelToId.keys()].sort((a, b) => at(a) - at(b) || a.localeCompare(b)).forEach(label => {{
    const opt = document.createElement('option');
    opt.value = label;   // use label as value so filter can match by name
    opt.textContent = '📄 ' + label;
    sel.appendChild(opt);
  }});
}})();

// ── Dynamic paper badge ────────────────────────────────────────────────────
// The header badge used to be static (always pointing at the first paper).
// Rebuild it from edge data whenever the paper filter changes.
const PAPER_URLS = {{}};
function urlForPaperId(id) {{
  const v = (id || '').trim();
  if (!v) return '';
  if (/^https?:/i.test(v)) return v;
  if (/^PMC\d+$/i.test(v)) return 'https://www.ncbi.nlm.nih.gov/pmc/articles/' + v.toUpperCase() + '/';
  if (/^\d{{6,9}}$/.test(v)) return 'https://pubmed.ncbi.nlm.nih.gov/' + v + '/';
  if (v.startsWith('10.')) return 'https://doi.org/' + v;
  if (/^GSE\d+$/i.test(v)) return 'https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=' + v;
  if (/^NCT\d+$/i.test(v)) return 'https://clinicaltrials.gov/study/' + v;
  return '';  // SHA256 = local PDF — no external URL
}}
function regPaperUrl(id, url) {{
  id = (id || '').trim();
  if (!id) return;
  const u = /^https?:\\/\\//i.test(url) ? url : urlForPaperId(id);
  if (!u) return;
  PAPER_URLS[id] = u;              // by raw ID
  PAPER_URLS[paperLabel(id)] = u;  // by display label (dropdown value)
}}
EDGES_DATA.forEach(e => {{
  const url = e._paper_url || '';
  const p = e._paper || '';
  const ids = p.startsWith('[') ? (()=>{{ try{{return JSON.parse(p)}}catch(x){{return [p]}} }})() : [p];
  ids.forEach(id => regPaperUrl(id, url));
}});
const DEFAULT_BADGE = document.getElementById('src-badge') ? document.getElementById('src-badge').outerHTML : '';

function badgeColorForUrl(url) {{
  const u = (url || '').toLowerCase();
  if (u.includes('pmc')) return '#2563eb';
  if (u.includes('pubmed')) return '#059669';
  if (u.includes('doi.org')) return '#7c3aed';
  if (u.includes('/geo/')) return '#0284c7';
  if (u.includes('clinicaltrials')) return '#d97706';
  return '#6b7280';
}}

function badgeSrcName(url) {{
  const u = (url || '').toLowerCase();
  if (u.includes('pmc')) return 'PMC';
  if (u.includes('pubmed')) return 'PMID';
  if (u.includes('doi.org')) return 'DOI';
  if (u.includes('/geo/')) return 'GEO';
  if (u.includes('clinicaltrials')) return 'NCT';
  return 'PAPER';
}}

function badgeForPaper(paperId) {{
  if (!paperId) return DEFAULT_BADGE;
  const url = PAPER_URLS[paperId] || PAPER_URLS[paperLabel(paperId)] || '';
  if (!url) return DEFAULT_BADGE;
  const color = badgeColorForUrl(url);
  return '<a id="src-badge" href="' + esc(url) + '" target="_blank" rel="noopener noreferrer" ' +
    'style="display:inline-flex;align-items:center;gap:6px;' +
    'background:' + color + '18;border:1px solid ' + color + '44;' +
    'border-radius:6px;padding:4px 10px;text-decoration:none;color:' + color + ';' +
    'font-size:11px;font-weight:600;font-family:monospace;transition:all .15s;">' +
    '<span style="opacity:.7">' + badgeSrcName(url) + '</span>' +
    '<span>' + esc(paperLabel(paperId)) + '</span>&nbsp;🔗</a>';
}}

function updatePaperBadge(paperId) {{
  const el = document.getElementById('src-badge');
  if (!el) return;
  el.outerHTML = badgeForPaper(paperId);
}}

// ── Inferred triples: scope follows the selected paper; a drawer lists them, one opens as its derivation ──
let _curPaper = '', _infVia = '', _infSel = null, _factSel = null, _drawerOpen = true;   // _factSel: a stated fact clicked
(function () {{
  const st = document.createElement('style');
  st.textContent = `
  #inf-drawer {{ position:absolute; left:14px; right:14px; bottom:14px; max-height:46%; display:none; flex-direction:column;
    background:rgba(13,17,23,.93); backdrop-filter:blur(10px); border:1px solid rgba(168,85,247,.35); border-radius:14px;
    box-shadow:0 14px 44px rgba(0,0,0,.55); z-index:6; font:12px Inter,system-ui,sans-serif; color:#c9d1d9; overflow:hidden }}
  .ifd-head {{ display:flex; align-items:center; gap:10px; padding:10px 14px; border-bottom:1px solid rgba(255,255,255,.06) }}
  #ifd-grip {{ height:12px; cursor:ns-resize; flex:none; display:flex; align-items:center; justify-content:center }}
  #ifd-grip::after {{ content:''; width:44px; height:4px; border-radius:2px; background:rgba(168,85,247,.45); transition:background .15s, width .15s }}
  #ifd-grip:hover::after, #inf-drawer.ifd-drag #ifd-grip::after {{ background:#c084fc; width:64px }}
  #inf-drawer.ifd-drag {{ user-select:none }}
  .ifd-body {{ scroll-behavior:smooth }}
  .ifd-title {{ font-weight:700; color:#e9d5ff; font-size:13px }}
  .ifd-scope {{ padding:2px 9px; border-radius:10px; background:rgba(168,85,247,.15); color:#c4b5fd }}
  .ifd-hint {{ color:#6e7681 }}
  .ifd-btn {{ background:none; border:1px solid rgba(255,255,255,.12); color:#c4b5fd; border-radius:8px; padding:3px 10px; cursor:pointer }}
  .ifd-btn:hover {{ background:rgba(168,85,247,.15) }}
  .ifd-toggle {{ margin-left:auto; width:30px; height:26px; padding:0; font-size:14px }}
  .ifd-body {{ overflow:auto; padding:6px 8px 10px }}
  .ifd-row {{ display:grid; grid-template-columns:30px 1fr auto auto; gap:10px; align-items:center; padding:10px 12px;
    margin:0 0 6px; border-radius:11px; cursor:pointer; background:rgba(255,255,255,.025);
    border:1px solid rgba(255,255,255,.06); transition:background .15s, border-color .15s, transform .15s }}
  .ifd-row:hover {{ background:rgba(168,85,247,.10); border-color:rgba(168,85,247,.45); transform:translateY(-1px) }}
  .ifd-n {{ color:#6e7681; text-align:right; font-variant-numeric:tabular-nums }}
  .ifd-ent {{ color:#f0f6fc; font-weight:600 }}
  .ifd-rel {{ color:#c4b5fd; margin:0 4px }}
  .ifd-pill {{ padding:2px 8px; border-radius:10px; background:rgba(255,255,255,.06); color:#8b949e; font-variant-numeric:tabular-nums; white-space:nowrap }}
  .ifd-kind {{ padding:2px 9px; border-radius:10px; background:rgba(168,85,247,.18); color:#d8b4fe; white-space:nowrap }}
  .ifd-detail {{ display:grid; grid-template-columns:minmax(0,3fr) minmax(0,2fr); gap:12px; padding:6px 6px 8px }}
  .ifd-card {{ background:rgba(255,255,255,.03); border:1px solid rgba(255,255,255,.07); border-radius:12px; padding:12px 14px }}
  .ifd-h {{ font-size:10px; letter-spacing:.08em; text-transform:uppercase; color:#8b949e; margin-bottom:8px }}
  .ifd-step {{ display:flex; gap:10px; align-items:flex-start; margin:7px 0 }}
  .ifd-num {{ width:20px; height:20px; border-radius:50%; background:#a855f7; color:#fff; display:inline-flex;
    align-items:center; justify-content:center; font-size:11px; flex:none }}
  .ifd-src {{ color:#6e7681; font-size:11px; margin-top:2px }}
  .ifd-result {{ margin-top:10px; padding-top:10px; border-top:1px dashed rgba(168,85,247,.4); color:#e9d5ff }}
  .ifd-mono {{ font-family:ui-monospace,Menlo,monospace; color:#e6edf3; word-break:break-all }}
  .ifd-muted {{ color:#8b949e; margin-top:6px }}`;
  document.head.appendChild(st);
}})();
(function () {{                     // the drawer's height follows its grip; the height is kept for next time
  const KEY = 'pln-drawer-height';
  const box = () => document.getElementById('inf-drawer');
  const apply = h => {{ const b = box(); if (b && h) {{ b.style.maxHeight = 'none'; b.style.height = h + 'px'; }} }};
  document.addEventListener('DOMContentLoaded', () => {{
    try {{ apply(parseInt(localStorage.getItem(KEY), 10) || 0); }} catch (x) {{}}
    const grip = document.getElementById('ifd-grip');
    if (!grip) return;
    grip.addEventListener('pointerdown', ev => {{
      const b = box(), area = b.parentElement.getBoundingClientRect();
      b.classList.add('ifd-drag'); grip.setPointerCapture(ev.pointerId);
      const move = e => apply(Math.round(Math.max(120, Math.min(area.height * 0.85, area.bottom - 14 - e.clientY))));
      const up = () => {{
        b.classList.remove('ifd-drag');
        grip.removeEventListener('pointermove', move); grip.removeEventListener('pointerup', up);
        try {{ localStorage.setItem(KEY, parseInt(b.style.height, 10)); }} catch (x) {{}}
        const ids = new Set();                                   // keep what is shown in view above the drawer
        edgesDS.get({{filter: e => !e.hidden}}).forEach(e => {{ ids.add(e.from); ids.add(e.to); }});
        if (ids.size && ids.size < NODES_DATA.length) _fitAbove([...ids], true);
      }};
      grip.addEventListener('pointermove', move); grip.addEventListener('pointerup', up);
    }});
  }});
}})();
const _esc = t => String(t == null ? '' : t).replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}})[c]);
const _nameOf = id => (NODES_DATA.find(n => n.id === id) || {{}})._name || id;
const _words = r => String(r || '').replace(/_/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase();
const _relText = t => _esc(String(t || '').replace(/ \(inferred\)$/, '')).replace(/—\[(\w+)\]→/g, (m, r) => `<span class="ifd-rel">—[${{_words(r)}}]→</span>`);
const _KINDS = [['schema_isa', 'parent relation'], ['schema_symmetric', 'symmetric'], ['schema_transitive', 'transitive'], ['mined_', 'learned pattern']];
const _kind = t => {{ const k = _KINDS.find(([p]) => (t.rule || '').startsWith(p)); const n = (t.premises || []).length;
  return `${{k ? k[1] : 'rule'}} · ${{n}} premise${{n === 1 ? '' : 's'}}`; }};
function _inPaper(e, label) {{
  const p = e._paper || '';
  if (!p) return false;
  const ids = p.startsWith('[') ? (() => {{ try {{ return JSON.parse(p); }} catch (x) {{ return [p]; }} }})() : [p];
  return ids.some(id => paperLabel(String(id).trim()) === label);
}}
function _premiseEdges(e) {{
  const prem = ((e._trace || {{}}).premises || []).filter(p => p.from && p.to);
  return EDGES_DATA.filter(x => prem.some(p => p.from === x.from && p.to === x.to && p.rel === x._relation));
}}
const _key = s => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');
function _usesFact(e, f) {{        // whether an inferred triple's proof starts from this stated fact
  const rel = String(f._relation || '').replace(/_/g, ' '), a = _key(f.from), b = _key(f.to);
  return ((e._trace || {{}}).steps || []).some(st => st.premises.some(p => p.stated && p.ids
      && _key(p.ids[0]) === a && _key(p.ids[1]) === b && p.triple[0] === rel))
    || _premiseEdges(e).some(x => x.id === f.id);
}}
function _infEdges(via) {{        // inferred triples of one direction ('' = both), within the selected paper
  const ways = v => v === 'both' ? ['forward', 'backward'] : [v || 'forward'];      // found both ways: under both
  return EDGES_DATA.filter(e => e._inferred && (!via || ways(e._via).includes(via))
    && (!_curPaper || _inPaper(e, _curPaper) || _premiseEdges(e).some(x => _inPaper(x, _curPaper))));
}}
function _updateChips() {{
  const f = document.getElementById('chip-fwd'), b = document.getElementById('chip-bwd');
  if (f) f.textContent = `⛓ Forward-inferred (${{_infEdges('forward').length}})`;
  if (b) b.textContent = `↩ Backward-inferred (${{_infEdges('backward').length}})`;
}}
function _showEdges(list, animate) {{      // these edges with their premise facts, and nothing else
  const shown = new Set();
  list.forEach(e => {{ shown.add(e.id); _premiseEdges(e).forEach(x => shown.add(x.id)); }});
  const ids = new Set();
  EDGES_DATA.forEach(e => {{ if (shown.has(e.id)) {{ ids.add(e.from); ids.add(e.to); }} }});
  nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: !ids.has(n.id)}})));
  edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: !shown.has(e.id)}})));
  if (ids.size) _fitAbove([...ids], animate);
  return ids;
}}
function _fitAbove(ids, animate) {{      // fit into the area the drawer leaves free
  network.fit({{nodes: ids, animation: false}});
  const d = document.getElementById('inf-drawer');
  const h = d && d.style.display === 'flex' ? d.offsetHeight + 14 : 0;
  if (!h) return;
  const sc = network.getScale() * Math.max(0.35, 1 - h / network.body.container.clientHeight);
  const pos = network.getViewPosition();
  network.moveTo({{position: {{x: pos.x, y: pos.y + (h / 2) / sc}}, scale: sc,
                  animation: animate ? {{duration: 450, easingFunction: 'easeInOutQuad'}} : false}});
}}
function showReasoned() {{ _showEdges(_infEdges(''), false); }}
function showInferred(via) {{
  _infVia = via; _infSel = null; _factSel = null;
  if (!via) {{
    document.getElementById('inf-drawer').style.display = 'none';
    if (_curPaper) filterByPaper(_curPaper); else {{
      nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: false}})));
      edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: false}})));
      network.fit({{animation: false}});
    }}
    return;
  }}
  renderInfTable(via);
  _showEdges(_infEdges(via), true);
}}
function toggleDrawer() {{
  _drawerOpen = !_drawerOpen;
  renderInfTable(_infVia);
  _showEdges(_infSel != null ? [EDGES_DATA.find(x => String(x.id) === String(_infSel))] : _infEdges(_infVia), true);
}}
function renderInfTable(via) {{
  const box = document.getElementById('inf-drawer'), head = document.getElementById('ifd-head'), body = document.getElementById('ifd-body');
  const fact = _factSel != null ? EDGES_DATA.find(x => String(x.id) === String(_factSel)) : null;
  const rows = fact ? EDGES_DATA.filter(e => e._inferred && _usesFact(e, fact)) : _infEdges(via);
  const sel = _infSel != null ? EDGES_DATA.find(x => String(x.id) === String(_infSel)) : null;
  const title = fact ? '⛓ Inferred from this fact' : via === 'backward' ? '↩ Backward-inferred' : '⛓ Forward-inferred';
  head.innerHTML = (sel || fact ? `<button class="ifd-btn" onclick="backToList()">← All ${{fact ? 'inferred' : rows.length}}</button>` : '')
    + `<span class="ifd-title">${{title}} · ${{rows.length}}</span>`
    + (fact ? `<span class="ifd-scope">${{_esc(_nameOf(fact.from))}} —[${{_esc(_words(fact._relation))}}]→ ${{_esc(_nameOf(fact.to))}}</span>`
            : `<span class="ifd-scope">${{_curPaper ? _esc(_curPaper) : 'all papers'}}</span>`)
    + (sel ? '' : '<span class="ifd-hint">click a triple to see how it was inferred</span>')
    + `<button class="ifd-btn ifd-toggle" title="${{_drawerOpen ? 'Hide' : 'Show'}}" onclick="toggleDrawer()">${{_drawerOpen ? '▾' : '▴'}}</button>`;
  body.style.display = _drawerOpen ? '' : 'none';
  if (sel) {{
    const t = sel._trace || {{}};
    const steps = (t.premises || []).map((p, k) => `<div class="ifd-step"><span class="ifd-num">${{k + 1}}</span><div>
        ${{_relText(p.text)}}${{/ \(inferred\)$/.test(p.text || '') ? ' <span class="ifd-kind">inferred earlier</span>' : ''}} <span class="ifd-pill">${{_esc(p.stv)}}</span>
        ${{p.papers && p.papers.length ? `<div class="ifd-src">from ${{_esc(p.papers.join(', '))}}</div>` : ''}}</div></div>`).join('');
    const proofSteps = t.steps || [];
    const tv = (String(t.derived_stv || '').match(/[\\d.]+/g) || []).map(Number);
    body.innerHTML = proofSteps.length && typeof plnStepsHtml === 'function' ? `<div class="ifd-detail">
      <div class="ifd-card"><div class="ifd-h">How it was inferred</div>${{plnProofHtml(proofSteps, tv[0] || 0, tv[1] || 0, sel._via, t.question)}}</div>
      <div class="ifd-card"><div class="ifd-h">Rule${{proofSteps.length > 1 ? 's' : ''}}</div>
        ${{proofSteps.map(st => `<div style="margin-bottom:10px"><span class="ifd-kind">${{_kind({{rule: st.rule, premises: st.premises}})}}</span>
          <div class="ifd-mono" style="margin-top:6px">${{_esc(st.rule)}}</div><div class="ifd-muted">${{_esc(st.meaning)}}</div>
          <div class="ifd-muted">rule truth value <span class="ifd-pill">stv ${{st.rule_stv.map(x => x.toFixed(2)).join(' ')}}</span></div></div>`).join('')}}
        ${{t.question ? `<div class="ifd-muted">proved for the question: “${{_esc(t.question)}}”</div>` : ''}}</div></div>` : `<div class="ifd-detail">
      <div class="ifd-card"><div class="ifd-h">How it was inferred</div>${{steps || '<div class="ifd-muted">no premises recorded</div>'}}
        <div class="ifd-result">⟹ <span class="ifd-ent">${{_esc(_nameOf(sel.from))}}</span><span class="ifd-rel">—[${{_esc(_words(sel._relation))}}]→</span><span class="ifd-ent">${{_esc(_nameOf(sel.to))}}</span>
          <span class="ifd-pill">${{_esc(t.derived_stv)}}</span></div></div>
      <div class="ifd-card"><div class="ifd-h">Rule</div><span class="ifd-kind">${{_kind(t)}}</span>
        <div class="ifd-mono" style="margin-top:8px">${{_esc(t.rule)}}</div>
        <div class="ifd-muted">${{_esc(t.meaning)}}</div><div class="ifd-muted">rule truth value <span class="ifd-pill">${{_esc(t.rule_stv)}}</span></div>
        ${{t.question ? `<div class="ifd-muted">proved for the question: “${{_esc(t.question)}}”</div>` : ''}}</div></div>`;
  }} else {{
    body.innerHTML = rows.length ? rows.map((e, i) => {{ const t = e._trace || {{}};
      return `<div class="ifd-row" onclick="focusEdge('${{e.id}}')"><span class="ifd-n">${{i + 1}}</span>
        <span><span class="ifd-ent">${{_esc(_nameOf(e.from))}}</span><span class="ifd-rel">—[${{_esc(_words(e._relation))}}]→</span><span class="ifd-ent">${{_esc(_nameOf(e.to))}}</span></span>
        <span class="ifd-kind">${{_kind(t)}}</span><span class="ifd-pill">${{_esc(t.derived_stv)}}</span></div>`; }}).join('')
      : `<div class="ifd-muted" style="padding:10px">${{fact ? 'No inferred triple uses this fact.' : 'No inferred triples here.'}}</div>`;
  }}
  box.style.display = 'flex';
}}
function focusEdge(id) {{
  const e = EDGES_DATA.find(x => String(x.id) === String(id));
  if (!e) return;
  _infSel = e.id; _factSel = null;
  renderInfTable(_infVia || (e._via === 'backward' ? 'backward' : 'forward'));
  _showEdges([e], true);
  network.selectEdges([e.id]);
}}
function backToList() {{ _infSel = null; _factSel = null; renderInfTable(_infVia); _showEdges(_infEdges(_infVia), true); }}

function filterByPaper(paperId) {{
  _focusedNode = null;
  updatePaperBadge(paperId);
  _curPaper = paperId || '';
  _updateChips();
  if (_infVia) {{ showInferred(_infVia); return; }}
  if (!paperId) {{
    // Show all
    nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: false}})));
    edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: false}})));
    return;
  }}
  // Match by paper label — any ID in the edge's source array that maps to this label
  function edgeMatchesPaper(e, label) {{
    const p = e._paper || '';
    if (!p) return false;
    const ids = p.startsWith('[') ? (()=>{{ try{{return JSON.parse(p)}}catch(x){{return [p]}} }})() : [p];
    return ids.some(id => paperLabel(id.trim()) === label);
  }}
  const visibleEdgeIds = new Set(
    EDGES_DATA.filter(e => edgeMatchesPaper(e, paperId)).map(e => e.id)
  );
  // Find nodes involved in those edges
  const visibleNodeIds = new Set();
  EDGES_DATA.forEach(e => {{
    if (visibleEdgeIds.has(e.id)) {{
      visibleNodeIds.add(e.from);
      visibleNodeIds.add(e.to);
    }}
  }});
  nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: !visibleNodeIds.has(n.id)}})));
  edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: !visibleEdgeIds.has(e.id)}})));
  network.fit({{nodes: [...visibleNodeIds], animation: {{duration: 500, easingFunction: 'easeInOutQuad'}}}});
}}

// vis.js datasets
const nodesDS = new vis.DataSet(NODES_DATA);
const edgesDS = new vis.DataSet(EDGES_DATA);

let network;
function initNetwork() {{
  const container = document.getElementById('network');
  network = new vis.Network(container, {{nodes: nodesDS, edges: edgesDS}}, {{
  layout: {{improvedLayout: {'false' if big else 'true'}}},
  physics: {{
    {_solver}
    stabilization: {{iterations: {'400' if big else '80' if fast_physics else '300'}, updateInterval: 50}}
  }},
  interaction: {{
    hover: true,
    tooltipDelay: 200,
    navigationButtons: true,
    keyboard: true,
    zoomView: true,
    multiselect: false,
    hideEdgesOnDrag: {'true' if big else 'false'},
    hideEdgesOnZoom: {'true' if big else 'false'}
  }},
  edges: {{
    smooth: {_smooth},
    scaling: {{
      label: {{
        enabled: true,
        drawThreshold: 0.8,
        maxVisible: 16
      }}
    }}
  }},
  nodes: {{
    shape: 'dot',
    borderWidth: 2,
    scaling: {{
      label: {{
        enabled: true,
        min: 10,
        max: 18,
        drawThreshold: 0.4,
        maxVisible: 20
      }}
    }}
  }}
}});

// The graph appears once laid out, already fitted: no zoom in and out while the layout settles
const _net = document.getElementById('network');
_net.style.visibility = 'hidden';
let _shown = false;
const _wait = document.createElement('div');
_wait.textContent = 'Laying out ' + NODES_DATA.length + ' nodes…';
_wait.style.cssText = 'position:absolute;top:45%;width:100%;text-align:center;color:#8b949e;font-size:14px';
_net.parentNode.appendChild(_wait);
function _showGraph() {{
  if (_shown) return;
  _shown = true;
  network.setOptions({{ physics: {{ enabled: false }} }});
  if (NODES_DATA.length > 400 && EDGES_DATA.some(e => e._inferred)) showReasoned();   // what PLN added, and why
  else network.fit({{ animation: false }});
  _wait.remove();
  _net.style.visibility = 'visible';
}}
// Dragging a node pulls its neighbours along for a moment, so edges do not stretch across the graph
network.on('dragStart', p => {{ if (p.nodes.length) network.setOptions({{ physics: {{ enabled: true }} }}); }});
network.on('dragEnd', p => {{ if (p.nodes.length) setTimeout(() => network.setOptions({{ physics: {{ enabled: false }} }}), 1200); }});
network.once('stabilizationIterationsDone', _showGraph);
setTimeout(_showGraph, 15000);          // never stay hidden

// ── Click node ──────────────────────────────────────────────────────────────
let _focusedNode = null;

function focusNode(nodeId) {{
  if (_focusedNode === nodeId) {{
    // second click on same node → restore full graph
    _focusedNode = null;
    nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: false}})));
    edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: false}})));
    return;
  }}
  _focusedNode = nodeId;
  // Find all edges connected to this node
  const connectedEdgeIds = new Set(
    EDGES_DATA.filter(e => e.from === nodeId || e.to === nodeId).map(e => e.id)
  );
  // Find all neighbor node IDs
  const neighborIds = new Set([nodeId]);
  EDGES_DATA.forEach(e => {{
    if (e.from === nodeId) neighborIds.add(e.to);
    if (e.to   === nodeId) neighborIds.add(e.from);
  }});
  // Hide/show nodes and edges
  nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: !neighborIds.has(n.id)}})));
  edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: !connectedEdgeIds.has(e.id)}})));
  // Fit view to visible nodes
  network.fit({{nodes: [...neighborIds], animation: {{duration: 400, easingFunction: 'easeInOutQuad'}}}});
}}

network.on('click', function(params) {{
  if (params.nodes.length > 0) {{
    const clickedId = params.nodes[0];
    if (_focusedNode && clickedId !== _focusedNode) {{
      // Already in focus mode — just show this node's panel, keep subgraph unchanged
      showNodePanel(clickedId);
    }} else {{
      // No focus OR clicking the focused node again → toggle focus
      focusNode(clickedId);
      showNodePanel(clickedId);
    }}
  }} else if (params.edges.length > 0) {{
    showEdgePanel(params.edges[0]);
    const ce = EDGES_DATA.find(x => String(x.id) === String(params.edges[0]));
    if (ce && document.getElementById('inf-drawer') && EDGES_DATA.some(x => x._inferred)) {{
      // the drawer follows the graph: an inferred triple opens its proof, a stated fact lists what it was used to infer
      if (ce._inferred) {{ _infSel = ce.id; _factSel = null; }} else {{ _factSel = ce.id; _infSel = null; }}
      _drawerOpen = true;
      _infVia = _infVia || (ce._via === 'backward' ? 'backward' : 'forward');
      renderInfTable(_infVia);
    }}
  }} else {{
    // clicking empty space restores full graph
    if (_focusedNode) {{
      _focusedNode = null;
      nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: false}})));
      edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: false}})));
    }}
    hidePanel();
  }}
}});

function showNodePanel(nodeId) {{
  const n = nodeMap[nodeId];
  if (!n) return;
  document.getElementById('side-panel').classList.remove('hidden');

  const outEdges  = EDGES_DATA.filter(e => e.from === nodeId);
  const inEdges   = EDGES_DATA.filter(e => e.to   === nodeId);
  const typeDisp  = n._type.replace(/_/g, ' ');
  const bg        = n.color.background;

  const props    = n._props || {{}};
  const isReview = String(props.needs_review) === 'true';
  const initial  = (typeDisp.trim().charAt(0) || '?').toUpperCase();

  // ── Hero: avatar + name (+ original full text if compressed) ──────────
  let html = `
    <div style="display:flex;justify-content:flex-end">
      <span id="close-panel" onclick="hidePanel()">✕</span>
    </div>
    <div class="node-hero">
      <div class="node-avatar" style="background:linear-gradient(135deg, ${{bg}}, ${{bg}}bb)">${{initial}}</div>
      <div class="node-hero-info">
        <div class="node-hero-name">${{esc(props.name || n._name || '')}}</div>
        ${{props.full_name ? `<div class="node-hero-caption">${{
          expandable(esc(props.full_name.split(' ').slice(0, 6).join(' ')) + '…', esc(props.full_name))
        }}</div>` : ''}}
      </div>
    </div>
    <div style="font-size:10px;color:#4a7fa5;margin-bottom:14px;padding:6px 10px;background:rgba(0,201,177,.08);border-radius:6px;border:1px solid rgba(0,201,177,.2)">
      🔍 Showing subgraph — click node again or empty space to restore full graph
    </div>`;

  // ── Properties — one clean key/value table, easy to scan at a glance ──
  const rows = [];
  rows.push(['Type', `<span class="pill" style="background:${{bg}}22;color:${{bg}};border:1px solid ${{bg}}55">${{esc(typeDisp)}}</span>`]);
  if (props.id) {{
    rows.push(['ID', `<span class="prop-mono">${{esc(props.id)}}</span><span class="copy-btn" title="Copy ID" data-copy="${{esc(props.id)}}">📋</span>`]);
  }}
  if (props.id_source) {{
    rows.push(['Source', `<span class="pill" style="background:rgba(56,189,248,.1);color:#7dd3fc;border:1px solid rgba(56,189,248,.3)">${{esc(String(props.id_source).toUpperCase())}}</span>`]);
  }}
  const u = String(props.source_url);
  if (/^https?:\/\//i.test(u)) {{
    rows.push(['Record', `<a href="${{esc(u)}}" target="_blank" rel="noopener noreferrer" class="source-btn">🔗 View source ↗</a>`]);
  }}
  if (props.evidence) {{
    const quotes = String(props.evidence).split('\\n').map(s => s.trim()).filter(Boolean);
    if (quotes.length) {{
      const quote = q => `<div style="font-style:italic;color:#a8c5e0;padding:6px 10px;margin:0 0 4px;border-left:2px solid #2a5580;background:rgba(255,255,255,.02);border-radius:0 6px 6px 0">&ldquo;${{esc(q)}}&rdquo;</div>`;
      const val = quotes.length > 1
        ? expandable(quote(quotes[0]) + `<span class="chip chip-more">+${{quotes.length - 1}} more</span>`, quotes.map(quote).join(''))
        : quote(quotes[0]);
      rows.push(['Evidence', val]);
    }}
  }}
  if (props.synonyms) {{
    const items    = String(props.synonyms).split(';').map(s => s.trim()).filter(Boolean);
    const chip     = s => `<span class="chip">${{esc(s)}}</span>`;
    const moreChip = `<span class="chip chip-more">+${{items.length - 2}} more</span>`;
    const val = items.length > 2
      ? expandable(items.slice(0, 2).map(chip).join('') + moreChip, items.map(chip).join(''))
      : items.map(chip).join('');
    rows.push(['Synonyms', val]);
  }}
  if (props.needs_review !== undefined) {{
    rows.push(['Review', isReview ? `<span class="pill pill-warn">⚠ Needs review</span>` : `<span class="pill pill-ok">✓ Verified</span>`]);
  }}
  // Anything else the CSV carries that isn't already shown above
  const shownKeys = ['name', 'full_name', 'synonyms', 'entity_type', 'id', 'id_source', 'source_url', 'needs_review', 'evidence'];
  Object.keys(props).filter(k => !shownKeys.includes(k)).sort().forEach(k => {{
    rows.push([esc(k.replace(/_/g, ' ')), esc(props[k])]);
  }});

  html += `<div class="field-group">
    <div class="field-label">Properties</div>
    <div class="prop-table-wrap">
      <table class="prop-table">
        ${{rows.map(([k, v]) => `<tr><td class="k">${{k}}</td><td class="v">${{v}}</td></tr>`).join('')}}
      </table>
    </div>
  </div>`;

  // ── Relations ──────────────────────────────────────────────────────
  if (outEdges.length > 0) {{
    html += `<div class="field-group">
      <div class="field-label">Outgoing (${{outEdges.length}})</div>`;
    outEdges.forEach(e => {{
      html += `<div class="relation-row" data-edge-id="${{e.id}}" style="cursor:pointer">
        <span class="relation-arrow">→</span>
        <strong style="color:${{e.color.color}}">${{e._relation.replace(/_/g,' ')}}</strong>
        ${{e._negated ? '<span class="negated-badge">[NEG]</span>' : ''}}
        <br><span style="color:#8b949e;font-size:11px">${{e._object_name}}</span>
        <div class="conf-bar"><div class="conf-fill" style="width:${{e._confidence*100}}%"></div></div>
      </div>`;
    }});
    html += `</div>`;
  }}

  if (inEdges.length > 0) {{
    html += `<div class="field-group">
      <div class="field-label">Incoming (${{inEdges.length}})</div>`;
    inEdges.forEach(e => {{
      html += `<div class="relation-row" data-edge-id="${{e.id}}" style="cursor:pointer">
        <span class="relation-arrow">←</span>
        <strong style="color:${{e.color.color}}">${{e._relation.replace(/_/g,' ')}}</strong>
        ${{e._negated ? '<span class="negated-badge">[NEG]</span>' : ''}}
        <br><span style="color:#8b949e;font-size:11px">${{e._subject_name}}</span>
        <div class="conf-bar"><div class="conf-fill" style="width:${{e._confidence*100}}%"></div></div>
      </div>`;
    }});
    html += `</div>`;
  }}

  document.getElementById('panel-content').innerHTML = html;
  // Use delegated listeners — avoids inline onclick scope issues in iframes/innerHTML
  document.getElementById('panel-content').querySelectorAll('[data-edge-id]').forEach(el => {{
    el.addEventListener('click', () => showEdgePanel(parseInt(el.dataset.edgeId)));
  }});
  document.getElementById('panel-content').querySelectorAll('.copy-btn[data-copy]').forEach(el => {{
    el.addEventListener('click', () => copyToClipboard(el, el.dataset.copy));
  }});
}}

// ── Click edge ──────────────────────────────────────────────────────────────
function _channelsHtml(e) {{      // C1-C5 of a stated fact's Layer 7 score
            const ch = e._conf_channels || {{}};
            const channels = [
              ['C1', 'Section weight',        ch.C1_section_weight,        0.20,
               'Results/Tables=100% · Abstract=60% · Discussion=40% · Methods=20%'],
              ['C2', 'Factuality',             ch.C2_factuality || ch.C2_factuality_nli, 0.30,
               '"demonstrated"=95% · "suggests"=75% · "may"=50% · "unlikely"=20%'],
              ['C3', 'Quantitative evidence',  ch.C3_quantitative_evidence, 0.25,
               'p≤0.001=100% · p≤0.05=75% · fold-change/OR=70% · none=40%'],
              ['C4', 'Direct co-sentence',     ch.C4_direct_claim,          0.15,
               'Both entities in same sentence=90% · inferred across sentences=35%'],
              ['C5', 'NLI entailment',         ch.C5_nli_entailment || ch.C5_llm_reliability, 0.10,
               'Does the source sentence support the extracted relation?'],
            ];
            return channels.map(([id, label, val, weight, desc]) => {{
              const v = val != null ? val : null;
              const pct = v != null ? Math.round(v * 100) : null;
              const wPct = Math.round(weight * 100);
              const clr = v == null ? '#484f58' : v >= 0.75 ? '#238636' : v >= 0.5 ? '#d29922' : '#f85149';
              const bar = v != null ? `<div style="background:#21262d;border-radius:2px;height:4px;margin-top:4px;width:100%">
                <div style="background:${{clr}};height:4px;border-radius:2px;width:${{pct}}%"></div></div>` : '';
              return `<div style="padding:8px 10px;background:#161b22;border-radius:6px;margin-bottom:6px">
                <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:3px">
                  <span style="color:#58a6ff;font-weight:700;font-family:monospace">${{id}}</span>
                  <span style="color:#c9d1d9;font-size:11px">${{label}}</span>
                  <span style="color:${{clr}};font-weight:700;font-family:monospace;margin-left:auto;padding-left:8px">
                    ${{pct != null ? pct + '%' : '—'}}
                  </span>
                  <span style="color:#484f58;font-size:10px;margin-left:6px">w=${{wPct}}%</span>
                </div>
                <div style="color:#484f58;font-size:10px;line-height:1.4">${{desc}}</div>
                ${{bar}}
              </div>`;
            }}).join('');
}}

function showEdgePanel(edgeId) {{
  const e = edgeMap[edgeId];
  if (!e) return;
  const panel = document.getElementById('side-panel');
  panel.classList.remove('hidden');

  const subjectNode = nodeMap[e.from] || {{}};
  const objectNode  = nodeMap[e.to]   || {{}};
  const subjColor   = (subjectNode.color || {{}}).background || '#888';
  const objColor    = (objectNode.color  || {{}}).background || '#888';
  const relColor    = e.color.color;

  const confPct = Math.round(e._confidence * 100);
  const proofSteps = (e._trace || {{}}).steps || [];
  const tvOf = t => (String((t || {{}}).derived_stv || '').match(/[\\d.]+/g) || []).map(Number);
  const isPln = typeof plnProofHtml === 'function' && (proofSteps.length > 0 || !!e._pln);   // a PLN page's edge
  const tv = e._inferred ? tvOf(e._trace) : (e._pln ? e._pln.stv : []);
  const tvColor = (tv[1] || 0) >= 0.75 ? '#238636' : (tv[1] || 0) >= 0.55 ? '#d29922' : '#8b949e';
  const plnDetail = e._inferred
    ? plnProofHtml(proofSteps, tv[0] || 0, tv[1] || 0, e._via, (e._trace || {{}}).question)
    : (e._pln ? plnFactHtml(e._pln.stv, e._pln.note) : '') +
      `<div style="margin-top:10px;padding:10px 12px;background:#0d1117;border-radius:8px;border:1px solid #21262d;font-size:11px">
         <div style="color:#8b949e;font-size:10px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;margin-bottom:10px">
           Strength: the 5-channel score (Layer 7) · ${{Math.round(e._confidence * 100)}}%</div>${{_channelsHtml(e)}}
         <div style="color:#484f58;font-size:10px;margin-top:8px">Combined via Open Targets weighted harmonic sum (Ochoa et al. NAR 2021)</div></div>`;
  const plnBox = !isPln ? '' : `
    <div class="field-group">
      <div class="field-label" style="color:#8b949e;cursor:pointer;user-select:none;display:flex;align-items:center;justify-content:space-between"
           onclick="(function(el){{ var d = el.closest('.field-group').querySelector('.conf-detail'), a = el.querySelector('.arr-txt');
             var open = d.style.display === 'none'; d.style.display = open ? 'block' : 'none'; a.textContent = open ? '▲' : '▼'; }})(this)"
           title="Click to see how this truth value was computed">
        PLN Truth Value
        <span style="font-size:10px;color:#a855f7;font-weight:600;border:1px solid #a855f744;border-radius:4px;padding:2px 8px;background:#a855f710">
          ▶ how it’s calculated? <span class="arr-txt">${{e._inferred ? '▲' : '▼'}}</span></span>
      </div>
      <div class="field-value">
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
          <span style="font-size:15px;font-weight:800;font-family:monospace;color:${{tvColor}}">(stv ${{(tv[0] || 0).toFixed(2)}} ${{(tv[1] || 0).toFixed(2)}})</span>
          <div style="flex:1"><div style="background:#21262d;border-radius:3px;height:6px">
            <div style="background:${{tvColor}};height:6px;border-radius:3px;width:${{Math.round((tv[0] || 0) * 100)}}%"></div></div>
            <div style="font-size:10px;color:#484f58;margin-top:3px">strength · confidence ${{e._inferred ? '· PLN inferred' : '· stated in the papers'}}</div></div>
        </div>
        <div class="conf-detail" style="display:${{e._inferred ? 'block' : 'none'}}">${{plnDetail}}</div>
      </div>
    </div>`;
  const chain = e._inferred && proofSteps.length
    ? _esc(proofSteps[0].premises.map(p => p.triple.join(' ')).join(' + ')) +
      proofSteps.map(st => '<br>⟹ <span style="color:#a855f7">' + _esc(st.rule) + '</span><br>' + _esc(st.result.join(' '))).join('')
    : '';

  let html = `
    <div id="panel-title">
      <span style="color:${{relColor}};font-size:18px">⟶</span>
      ${{isPln ? (e._inferred ? '🔮 PLN Inferred' : '📐 Extracted') : 'Relation'}}
      <span id="close-panel" onclick="hidePanel()">✕</span>
    </div>

    <div class="field-group">
      <div class="field-label">Triple (S → P → O)</div>
      <div class="field-value" style="line-height:1.8">
        <span style="background:${{subjColor}}22;color:${{subjColor}};padding:2px 6px;border-radius:4px;font-size:12px">
          ${{e._subject_name}}
        </span>
        <br>
        <span style="color:${{relColor}};font-weight:600;padding:2px 6px">
          ${{e._negated ? '✗ ' : ''}}${{e._relation.replace(/_/g,' ')}}
          ${{e._negated ? '<span class="negated-badge">[NEGATED]</span>' : ''}}
        </span>
        <br>
        <span style="background:${{objColor}}22;color:${{objColor}};padding:2px 6px;border-radius:4px;font-size:12px">
          ${{e._object_name}}
        </span>
        <div style="font-size:10px;color:#6e7681;font-family:monospace;margin-top:4px">${{e._subject_id}} → ${{e._object_id}}</div>
      </div>
    </div>
    ${{plnBox}}
    <div class="field-group" style="${{isPln ? 'display:none' : ''}}">
      <div class="field-label" style="color:#8b949e;cursor:pointer;user-select:none;
           display:flex;align-items:center;justify-content:space-between"
           onclick="(function(el){{
             var d=el.closest('.field-group').querySelector('.conf-detail');
             var arrow=el.querySelector('.arr span:last-child');
             if(d.style.display==='none'){{d.style.display='block';arrow.textContent='▲';}}
             else{{d.style.display='none';arrow.textContent='▼';}}
           }})(this)"
           title="Click to see how this score was computed">
        Extraction confidence
        <span style="font-size:10px;color:#00c9b1;font-weight:600;
          border:1px solid #00c9b133;border-radius:4px;padding:2px 8px;
          background:#00c9b108;display:flex;align-items:center;gap:4px" class="arr">
          <span>How is this computed?</span><span>▼</span>
        </span>
      </div>
      <div class="field-value">
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px">
          <span style="font-size:20px;font-weight:800;font-family:monospace;
            color:${{e._confidence>=0.75?'#238636':e._confidence>=0.55?'#d29922':'#8b949e'}}">
            ${{Math.round(e._confidence*100)}}%
          </span>
          <div style="flex:1">
            <div style="background:#21262d;border-radius:3px;height:6px">
              <div style="background:${{e._confidence>=0.75?'#238636':e._confidence>=0.55?'#d29922':'#8b949e'}};
                height:6px;border-radius:3px;width:${{Math.round(e._confidence*100)}}%"></div>
            </div>
            <div style="font-size:10px;color:#484f58;margin-top:3px">5-channel score · Layer 7</div>
          </div>
        </div>

        <!-- C1-C5 expandable breakdown -->
        <div class="conf-detail" style="display:none;background:#0d1117;border-radius:8px;
          padding:12px;border:1px solid #21262d;font-size:11px">
          <div style="color:#8b949e;font-size:10px;font-weight:700;letter-spacing:.06em;
            text-transform:uppercase;margin-bottom:10px">How the score is computed</div>

          ${{_channelsHtml(e)}}

          <div style="color:#484f58;font-size:10px;margin-top:8px;padding-top:8px;border-top:1px solid #21262d">
            Combined via Open Targets weighted harmonic sum (Ochoa et al. NAR 2021)
          </div>
        </div>
      </div>
    </div>`;

  if (e._paper) html += `
    <div class="field-group">
      <div class="field-label">Source paper</div>
      <div class="field-value canonical">${{e._paper}}${{e._section ? '  ·  ' + e._section : ''}}</div>
    </div>`;

  html += `
    <div class="field-group">
      <button class="sg-btn" id="sg-verify-btn" onclick="verifySourceGrounding()">
        &#128269; Verify source text
      </button>
      <div id="sg-result"></div>
    </div>`;

  const ctx = [e._species, e._tissue, e._condition, e._effect_size].filter(Boolean);
  if (ctx.length > 0) html += `
    <div class="field-group">
      <div class="field-label">Biological context</div>
      <div class="field-value">${{ctx.join('  ·  ')}}</div>
    </div>`;

  if (e._reasoning) html += `
    <div class="field-group">
      <div class="field-label">Reasoning trace (from extraction LLM)</div>
      <div class="field-value" style="font-style:italic;color:#c9d1d9">"${{e._reasoning}}"</div>
    </div>`;

  if (e._validation) html += `
    <div class="field-group">
      <div class="field-label">Semantic validation</div>
      <div class="field-value">
        <span class="badge" style="background:${{e._validation==='VALID'?'#238636':'#b62324'}}33;color:${{e._validation==='VALID'?'#3fb950':'#ff7b72'}};border:1px solid ${{e._validation==='VALID'?'#238636':'#b62324'}}55">
          ${{e._validation}}
        </span>
      </div>
    </div>`;

  if (chain) html += `
    <div class="field-group">
      <div class="field-label">Derivation chain</div>
      <div class="field-value canonical" style="color:#c084fc;line-height:1.6">${{chain}}</div>
      <div style="color:#484f58;font-size:10px;margin-top:4px">PeTTaChainer · rules from the schema and learned from the facts</div>
    </div>`;
  html += `
    <div class="field-group">
      <div class="field-label">Subject canonical ID</div>
      <div class="field-value canonical">${{e._subject_id}}</div>
    </div>
    <div class="field-group">
      <div class="field-label">Object canonical ID</div>
      <div class="field-value canonical">${{e._object_id}}</div>
    </div>`;

  document.getElementById('panel-content').innerHTML = html;
  // Highlight the clicked edge
  network.selectEdges([edgeId]);
}}

// ── Source grounding verification (Modal popup) ─────────────────────────────
function openSgModal(title, content) {{
  let m = document.getElementById('sg-modal-overlay');
  if (!m) {{
    m = document.createElement('div');
    m.id = 'sg-modal-overlay';
    m.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.75);z-index:999999;display:flex;align-items:center;justify-content:center;backdrop-filter:blur(4px);padding:20px;box-sizing:border-box;';
    m.innerHTML = `
      <style>
        #sg-modal-body .sg-chunk {{ background: #ffffff !important; border: 1px solid #d0d7de !important; box-shadow: 0 1px 3px rgba(0,0,0,0.08) !important; }}
        #sg-modal-body .sg-chunk-text {{ color: #000000 !important; background: #ffffff !important; }}
        #sg-modal-body .sg-subject, #sg-modal-body .sg-object {{
          background: #ffff00 !important;
          color: #000000 !important;
          font-weight: 700 !important;
          border-bottom: none !important;
          padding: 1px 4px !important;
          border-radius: 3px !important;
        }}
        #sg-modal-body .sg-source-sentence {{
          background: rgba(255, 235, 59, 0.25) !important;
          border-left: 3px solid #fbc02d !important;
          padding: 2px 6px !important;
          border-radius: 4px !important;
          display: inline !important;
        }}
      </style>
      <div style="background:#0d1117;border:1px solid #30363d;border-radius:12px;width:100%;max-width:800px;max-height:85vh;display:flex;flex-direction:column;box-shadow:0 25px 50px -12px rgba(0,0,0,0.85);overflow:hidden;">
        <div style="padding:16px 20px;border-bottom:1px solid #21262d;display:flex;align-items:center;justify-content:space-between;background:#161b22;">
          <div id="sg-modal-title" style="font-size:15px;font-weight:700;color:#e6edf3;display:flex;align-items:center;gap:8px;"></div>
          <button onclick="closeSgModal()" style="background:transparent;border:none;color:#8b949e;font-size:20px;cursor:pointer;padding:4px 8px;line-height:1;">✕</button>
        </div>
        <div id="sg-modal-body" style="padding:20px;overflow-y:auto;flex:1;"></div>
      </div>
    `;
    m.addEventListener('click', (e) => {{ if (e.target === m) closeSgModal(); }});
    document.body.appendChild(m);
  }}
  document.getElementById('sg-modal-title').innerHTML = title || '🔍 Source Text Verification';
  document.getElementById('sg-modal-body').innerHTML = content || '';
  m.style.display = 'flex';
}}

function closeSgModal() {{
  const m = document.getElementById('sg-modal-overlay');
  if (m) m.style.display = 'none';
}}

function verifySourceGrounding() {{
  // Find the currently selected edge
  const selectedEdges = network.getSelectedEdges();
  if (!selectedEdges.length) return;
  const edgeId = selectedEdges[0];
  const e = edgeMap[edgeId];
  if (!e) return;

  const btn = document.getElementById('sg-verify-btn');
  if (btn) {{
    btn.disabled = true;
    btn.innerHTML = '<span class="spinner"></span> Searching…';
  }}

  // Determine doc_id: prefer the edge's paper, fall back to header badge
  let docId = e._paper || '';
  if (!docId) {{
    const badge = document.querySelector('#src-badge');
    if (badge) docId = badge.textContent.trim();
  }}

  if (!docId) {{
    if (btn) {{
      btn.disabled = false;
      btn.innerHTML = '&#128269; Verify source text';
    }}
    openSgModal('🔍 Source Text Verification', '<div class="sg-empty" style="padding:20px;text-align:center;color:#8b949e;">No source paper identified for this relation.</div>');
    return;
  }}

  openSgModal(
    `🔍 Grounding: <span style="color:#58a6ff;">${{esc(e._subject_name)}}</span> ⟶ <span style="color:#f59e0b;">${{esc(e._relation.replace(/_/g,' '))}}</span> ⟶ <span style="color:#3fb950;">${{esc(e._object_name)}}</span>`,
    `<div style="display:flex;align-items:center;justify-content:center;padding:40px;color:#8b949e;gap:10px;"><span class="spinner"></span> Searching text chunks in <strong>${{esc(docId)}}</strong>…</div>`
  );

  fetch('/api/source-grounding', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json' }},
    body: JSON.stringify({{
      doc_id: docId,
      subject_name: e._subject_name,
      object_name: e._object_name,
      relation: e._relation
    }})
  }})
  .then(r => r.json())
  .then(data => {{
    if (btn) {{
      btn.disabled = false;
      btn.innerHTML = '&#128269; Verify source text';
    }}

    if (data.error) {{
      document.getElementById('sg-modal-body').innerHTML = `<div class="sg-empty" style="color:#f85149;padding:20px;">${{esc(data.error)}}</div>`;
      return;
    }}

    if (!data.chunks || data.chunks.length === 0) {{
      document.getElementById('sg-modal-body').innerHTML = `<div class="sg-empty" style="padding:30px;text-align:center;color:#8b949e;">No text chunks found mentioning "${{esc(e._subject_name)}}" or "${{esc(e._object_name)}}" in document <strong>${{esc(docId)}}</strong>.</div>`;
      return;
    }}

    let html = `<div style="margin-bottom:12px;display:flex;align-items:center;justify-content:space-between;">`;
    html += `<div style="font-size:11px;color:#4a7fa5;font-weight:700;text-transform:uppercase;letter-spacing:.8px;">Source Document: <strong style="color:#e6edf3;">${{esc(docId)}}</strong> · ${{data.matched_count}} of ${{data.total_chunks}} chunks matched</div>`;
    if (data.source_url) {{
      html += `<a class="sg-paper-link" href="${{esc(data.source_url)}}" target="_blank" style="color:#58a6ff;text-decoration:none;font-size:12px;font-weight:600;">View original paper ↗</a>`;
    }}
    html += `</div>`;

    for (const chunk of data.chunks) {{
      const badgeText = chunk.has_both ? 'S + O' : chunk.subject_spans.length ? 'S only' : 'O only';
      const badgeStyle = chunk.has_both 
        ? 'background:rgba(35,134,54,.2);color:#3fb950;border:1px solid rgba(35,134,54,.4);padding:2px 8px;border-radius:4px;font-size:10px;font-weight:700;'
        : 'background:rgba(210,153,34,.15);color:#d29922;border:1px solid rgba(210,153,34,.3);padding:2px 8px;border-radius:4px;font-size:10px;font-weight:700;';
      
      html += `
        <div class="sg-chunk" style="background:#ffffff;border:1px solid #d0d7de;box-shadow:0 1px 3px rgba(0,0,0,0.08);border-radius:8px;padding:14px;margin-bottom:12px;">
          <div class="sg-chunk-header" style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;">
            <span class="sg-chunk-section" style="font-size:11px;font-weight:700;color:#0969da;background:rgba(9,105,218,.1);padding:2px 8px;border-radius:4px;text-transform:uppercase;">${{esc(chunk.section)}}</span>
            <span style="${{badgeStyle}}">${{badgeText}}</span>
          </div>
          <div class="sg-chunk-text" style="font-size:13px;line-height:1.7;color:#000000;background:#ffffff;word-break:break-word;">${{chunk.highlighted_html}}</div>
        </div>`;
    }}

    document.getElementById('sg-modal-body').innerHTML = html;
  }})
  .catch(err => {{
    if (btn) {{
      btn.disabled = false;
      btn.innerHTML = '&#128269; Verify source text';
    }}
    const body = document.getElementById('sg-modal-body');
    if (body) body.innerHTML = `<div class="sg-empty" style="color:#f85149;padding:20px;">Error: ${{esc(err.message)}}</div>`;
  }});
}}

function togglePapersPanel() {{
  const p = document.getElementById('papers-panel');
  if (p) p.classList.toggle('open');
}}

function hidePanel() {{
  document.getElementById('side-panel').classList.add('hidden');
  network.unselectAll();
}}

// ── Search ──────────────────────────────────────────────────────────────────
function searchNodes(query) {{
  if (!query) {{
    nodesDS.update(NODES_DATA.map(n => ({{id: n.id, hidden: false}})));
    edgesDS.update(EDGES_DATA.map(e => ({{id: e.id, hidden: false}})));
    return;
  }}
  const q = query.toLowerCase();
  const visibleIds = new Set(
    NODES_DATA.filter(n => n._name.toLowerCase().includes(q) || n._type.toLowerCase().includes(q))
              .map(n => n.id)
  );
  nodesDS.update(NODES_DATA.map(n => ({{
    id: n.id,
    hidden: !visibleIds.has(n.id)
  }})));
  // Hide edges whose endpoints aren't both visible — otherwise an edge to a
  // filtered-out node keeps rendering, producing the distorted/stray lines
  // that made separate matched subgraphs look tangled/overlapping.
  edgesDS.update(EDGES_DATA.map(e => ({{
    id: e.id,
    hidden: !(visibleIds.has(e.from) && visibleIds.has(e.to))
  }})));
}}

// Double-click → focus on node
network.on('doubleClick', function(params) {{
  if (params.nodes.length > 0) {{
    network.focus(params.nodes[0], {{scale: 1.5, animation: true}});
  }}
}});
  // Expose panel functions on window from INSIDE initNetwork where they are in scope.
  // These are defined as inner functions of initNetwork, so they must be exported here.
  window.showNodePanel         = showNodePanel;
  window.showEdgePanel         = showEdgePanel;
  window.hidePanel             = hidePanel;
  window.searchNodes           = searchNodes;
  window.verifySourceGrounding = verifySourceGrounding;
  window.openSgModal           = openSgModal;
  window.closeSgModal          = closeSgModal;
}} // end initNetwork

window.addEventListener('load', function() {{
  requestAnimationFrame(function() {{
    requestAnimationFrame(initNetwork);
  }});
}});

// Home button — navigates the top-level window (not just this frame) back to
// the pipeline dashboard, so it works whether this graph is opened standalone
// or embedded in an iframe from the main frontend.
function goHome() {{
  const top = window.top || window.self;
  top.location.href = '/';
}}
</script>
</body>
</html>"""

    output_path.write_text(html, encoding="utf-8")


def _has_output(run: Path) -> bool:
    """A run folder with Neo4j CSVs or MeTTa files (whichever format the run was written in)."""
    return run.is_dir() and ((run / "neo4j").exists() or (run / "metta").exists())


def main() -> None:
    parser = argparse.ArgumentParser(description="Visualize the bio-semantic-parser KG.")
    parser.add_argument("--run-dir", default=None)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--output", default=None)
    parser.add_argument("--kg-root", default=None,
                        help="Path to data/kg_output — enables papers panel in unified graph")
    args = parser.parse_args()

    kg_root = Path(args.kg_root) if args.kg_root else Path("data/kg_output")

    if args.all:
        run_dirs = [d / "neo4j" for d in sorted(kg_root.iterdir()) if _has_output(d)]
        title  = "Bio Semantic Parser — Complete Knowledge Graph"
        output = kg_root / "graph_all.html"
    elif args.run_dir:
        run_dirs = [Path(args.run_dir) / "neo4j"]
        title  = f"Bio Semantic Parser — {Path(args.run_dir).name}"
        output = Path(args.run_dir) / "graph.html"
    else:
        runs = sorted(
            [d for d in kg_root.iterdir() if _has_output(d)],
            key=lambda d: d.name, reverse=True,
        )
        if not runs:
            print("No runs found. Run the pipeline first.")
            return
        run_dirs = [runs[0] / "neo4j"]
        title  = f"Bio Semantic Parser — {runs[0].name}"
        output = runs[0] / "graph.html"

    if args.output:
        output = Path(args.output)

    nodes, edges = build_graph_data(run_dirs)
    if not nodes:
        print("No nodes found.")
        return

    paper_meta = {}
    if args.run_dir:
        import sys as _sys; _sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        try:
            from src.pipeline_checkpoint import get_paper_title as _gpt
            _ckpt_dir = Path(args.run_dir).resolve()
            # Try to find doc_id from verification JSON
            _vj = _ckpt_dir / "verification_report.json"
            if _vj.exists():
                import json as _j
                _recs = _j.loads(_vj.read_text())
                for _rec in _recs:
                    for _src in _rec.get("sources", []):
                        if _src.get("doc_id"):
                            paper_meta["doc_id"] = _src["doc_id"]
                            paper_meta["paper_url"] = _src.get("paper_url","") or _src.get("source_url","")
                            paper_meta["source"] = _src.get("paper_source","")
                            break
                    if paper_meta.get("doc_id"): break
        except Exception:
            pass

    print(f"\n  Graph: {len(nodes)} nodes  {len(edges)} edges")
    print(f"  Rendering → {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    render_html(nodes, edges, output, title, paper_meta=paper_meta)
    print(f"\n  ✓ Open: file://{output.resolve()}")
    print(f"    Or:  open {output}")


if __name__ == "__main__":
    main()
