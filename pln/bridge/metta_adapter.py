"""Layer 8 MeTTa files → PeTTaChainer atoms. A fact (binds_to (protein A) (protein B)) and the lines about it
((negated <fact> False), (species <fact> "Homo sapiens") …) become one record, then one atom
(: binds_to_a_b (BindsTo a b) (STV s c)), a and b the entities' normalised IDs."""
import csv
import hashlib
import json
import re
import sqlite3
from pathlib import Path

_TO_PASCAL = re.compile(r'(?:^|_)([a-zA-Z0-9])')
_RELATION = re.compile(r'[a-z][a-z0-9_]*')


def _pascal(name: str) -> str:
    """'binds_to' → 'BindsTo'."""
    return _TO_PASCAL.sub(lambda m: m.group(1).upper(), name)


def _id_key(cid: str) -> str:
    """Comparable form of an entity ID in MeTTa ('GO_0006955') and in the DB ('GO:0006955')."""
    return re.sub(r'[^a-z0-9]+', '_', (cid or '').lower()).strip('_')


def _name_slug(text: str) -> str:
    """Lowercase underscore slug safe as a MeTTa identifier (max 40 chars)."""
    return re.sub(r'[^a-z0-9]+', '_', (text or '').lower()).strip('_')[:40]


def _make_atom_name(predicate: str, subj: str, obj: str) -> str:
    """Unique atom name from predicate + subject + object, safe for MeTTa."""
    parts = [re.sub(r'[^a-zA-Z0-9_]', '_', p).strip('_') for p in (predicate, subj, obj)]
    name = "_".join(p[:30] for p in parts)
    if any(len(p) > 30 for p in parts):                  # cut parts: a hash keeps different triples apart
        name += "_" + hashlib.md5("|".join(parts).encode()).hexdigest()[:8]
    return name


def _split_top_level(s: str) -> list[str]:
    """Split on spaces outside parentheses and quoted strings."""
    parts, depth, buf, in_quote = [], 0, [], False
    for ch in s:
        if ch == '"':
            in_quote = not in_quote
        elif not in_quote:
            depth += (ch == '(') - (ch == ')')
            if ch == ' ' and depth == 0:
                if ''.join(buf).strip():
                    parts.append(''.join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    if ''.join(buf).strip():
        parts.append(''.join(buf).strip())
    return parts


def _collect_exprs(lines: list[str]):
    """Complete s-expressions from raw lines (multi-line ones joined, comments skipped)."""
    buf, depth = [], 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith(';'):
            if buf:
                yield ' '.join(buf).strip()
                buf, depth = [], 0
            continue
        depth += line.count('(') - line.count(')')
        buf.append(line)
        if depth <= 0:
            yield ' '.join(buf).strip()
            buf, depth = [], 0
    if buf:
        yield ' '.join(buf).strip()


def _parse_triple(expr: str) -> tuple[str, str, str] | None:
    """(relation, subject, object) of '(relation subject object …)'; None for anything else."""
    if not expr.startswith('('):
        return None
    parts = _split_top_level(expr[1:-1].strip())
    if len(parts) < 3 or not _RELATION.fullmatch(parts[0]):
        return None
    return parts[0], parts[1], parts[2]


def _term(expr: str) -> tuple[str, str]:
    """(type, ID) of '(protein HGNC_17761)'; ('', expr) for a bare symbol."""
    parts = expr.strip().strip('()').split()
    return (parts[0], parts[-1]) if len(parts) > 1 else ('', parts[-1] if parts else expr)


def _facts(path: Path) -> list[dict]:
    """One record per fact in an edge file: relation, subject, object and the lines about it ({'negated': 'True',
    'species': 'Homo sapiens', …}). A line whose subject is itself a fact is about that fact's latest occurrence,
    so a finding and its negation written in one file keep their own lines."""
    facts, latest = [], {}
    for expr in _collect_exprs(path.read_text(encoding="utf-8").splitlines()):
        t = _parse_triple(expr)
        if not t:
            continue
        pred, subj, obj = t
        if subj.startswith('(') and _parse_triple(subj):
            if subj in latest:
                latest[subj]['meta'][pred] = obj.strip('"')
        else:
            f = {'expr': expr, 'pred': pred, 'subj': subj, 'obj': obj, 'meta': {},
                 'name': _make_atom_name(pred, _id_key(_term(subj)[1]), _id_key(_term(obj)[1]))}
            facts.append(f)
            latest[expr] = f
    return facts


def _node_labels(path: Path):
    """(type, ID, label) for every name and synonym in a nodes_*.metta file."""
    for expr in _collect_exprs(path.read_text(encoding="utf-8").splitlines()):
        parts = _split_top_level(expr[1:-1].strip()) if expr.startswith('(') else []
        if len(parts) < 3 or parts[0] not in ('name', 'synonyms'):
            continue
        etype, eid = _term(parts[1])
        if not etype:
            continue
        labels = [parts[2].strip('"')] if parts[0] == 'name' else parts[2].strip('"').split(';')
        yield from ((etype, eid, label.strip()) for label in labels if label.strip())


class MeTTaAdapter:
    """Reads Layer 8 MeTTa files from a run directory and yields PeTTaChainer atom strings."""

    def __init__(self, confidence: float = 0.5, default_strength: float = 0.5,
                 weights: dict | None = None):
        self.confidence       = confidence        # default STV confidence
        self.default_strength = default_strength  # default STV strength
        self.weights = weights or {}               # 'predicted' / 'cited' → how much of one source such a fact counts
        self.entities: dict[str, dict] = {}       # entity symbol → {'name', 'type'} for display
        self.polarity: dict[str, set] = {}         # atom name → {'+'} stated, {'-'} stated as not holding, or both
        self.scope: dict[str, dict] = {}           # atom name → {'species'|'tissue'|'condition': set of values}

    def _weight(self, evidence: str, source: str) -> float:
        """How much of one source a fact counts: less when predicted or cited."""
        w = 1.0
        if (evidence or '').strip('"').lower() == 'predicted':
            w *= self.weights.get('predicted', 1.0)
        if (source or '').strip('"').lower() == 'cited':
            w *= self.weights.get('cited', 1.0)
        return w

    def _note_scope(self, name: str, species, tissue, condition) -> None:
        sc = self.scope.setdefault(name, {'species': set(), 'tissue': set(), 'condition': set()})
        for k, v in (('species', species), ('tissue', tissue), ('condition', condition)):
            v = str(v or '').strip().strip('"').strip()
            if v and v.lower() not in ('none', 'null', 'unknown', 'not stated'):
                sc[k].add(v)

    # ── MeTTa files ──────────────────────────────────────────────────────────

    def csv_truth(self, run_dir: str | Path) -> dict:
        """(relation, subject ID, object ID, negated) → (strength, default confidence) from the run's Neo4j edge
        CSVs, which keep each fact's pipeline score for every run. A negative finding scored 0.9 makes the
        statement 0.1 likely: strength 1 − score."""
        truth = {}
        for f in sorted((Path(run_dir) / "neo4j").rglob("edges_*.csv")):
            try:
                for row in csv.DictReader(open(f, newline="", encoding="utf-8"), delimiter="|"):
                    rel = (row.get("relation") or row.get("label") or "").lower()
                    if rel and row.get("confidence"):
                        neg = str(row.get("negated", "")).strip().lower() == "true"
                        key = (rel, _id_key(row.get("source_id", "")), _id_key(row.get("target_id", "")), neg)
                        score = float(row["confidence"])
                        truth[key] = (1.0 - score if neg else score, self.confidence)
            except (OSError, ValueError):
                continue
        return truth

    def _parse_file(self, path: Path, id_to_name: dict[str, str] | None = None, truth: dict | None = None) -> list[str]:
        """Atoms of one edge file. A negative finding is the same statement with low strength, as PLN (and
        PeTTaChainer's spec) writes "does not hold"; predicted and cited facts count as less evidence."""
        from pln.scope import discount
        atoms = []
        for f in _facts(Path(path)):
            m = f['meta']
            negated = m.get('negated', 'False').lower() == 'true'
            strength = float(m.get('strength', self.default_strength))
            if negated:                                                # the finding's score, read as "does not hold"
                strength = 1.0 - strength if 'strength' in m else 0.0
            confidence = float(m.get('confidence', self.confidence))
            key = (f['pred'].lower(), _id_key(_term(f['subj'])[1]), _id_key(_term(f['obj'])[1]), negated)
            if truth and key in truth:
                strength, confidence = truth[key]
            confidence = discount(confidence, self._weight(m.get('evidence_kind', ''), m.get('evidence_source', '')))
            self.polarity.setdefault(f['name'], set()).add('-' if negated else '+')
            self._note_scope(f['name'], m.get('species'), m.get('tissue'), m.get('condition'))
            atoms.append(self._make_atom(f['pred'], f['subj'], f['obj'], strength, confidence, id_to_name))
        return atoms

    def _parse_file_meta(self, path: Path) -> dict[str, dict]:
        """{atom name: {reasoning, source, section, paper_url, negated}} of one edge file, for the audit panel."""
        return {f['name']: {**{k: f['meta'].get(k, '') for k in ('reasoning', 'source', 'section', 'paper_url')},
                            'negated': f['meta'].get('negated', 'False').lower() == 'true'}
                for f in _facts(Path(path))}

    def _files(self, run_dir: str | Path, kind: str) -> list[Path]:
        root = Path(run_dir) / "metta"
        return sorted(root.rglob(f"{kind}_*.metta")) if root.exists() else []

    def load_run_dir(self, run_dir: str | Path, truth: dict | None = None) -> list[str]:
        """Atoms from a run's MeTTa edge files; truth maps (relation, subject, object, negated) to (s, c)."""
        id_to_name: dict[str, str] = {}                       # this paper's names (Layer 7 canonical names)
        for f in self._files(run_dir, "nodes"):
            for _, eid, label in _node_labels(f):
                id_to_name.setdefault(eid, label)
        return [a for f in self._files(run_dir, "edges") for a in self._parse_file(f, id_to_name, truth)]

    def load_atom_meta(self, run_dir: str | Path) -> dict[str, dict]:
        """{atom name: {reasoning, source, section, paper_url, negated}} for the run's facts."""
        return {k: v for f in self._files(run_dir, "edges") for k, v in self._parse_file_meta(f).items()}

    def load_labels(self, run_dir: str | Path) -> dict[str, tuple[str, str]]:
        """Lowercase entity name or synonym → (type, id), from nodes_*.metta files."""
        return {label.lower(): (etype, eid) for f in self._files(run_dir, "nodes") for etype, eid, label in _node_labels(f)}

    def load_file(self, path: str | Path) -> list[str]:
        """Atoms of a single MeTTa file."""
        return self._parse_file(Path(path))

    def _make_atom(self, predicate: str, subj: str, obj: str, strength: float, confidence: float,
                   id_to_name: dict[str, str] | None = None) -> str:
        """One triple as a PeTTaChainer atom. An entity is its ontology ID in one form (mesh_d006331), so the
        same entity from any paper is one atom; its name and type are kept aside for display."""
        terms = []
        for expr in (subj, obj):
            etype, eid = _term(expr)
            self.entities.setdefault(_id_key(eid), {'name': (id_to_name or {}).get(eid) or eid, 'type': etype})
            terms.append(_id_key(eid))
        return (f"(: {_make_atom_name(predicate, *terms)} ({_pascal(predicate)} {terms[0]} {terms[1]}) "
                f"(STV {strength:.3f} {confidence:.3f}))")

    # ── Staging DB ───────────────────────────────────────────────────────────

    def _db_rows(self, staging_db: str | Path) -> list:
        """Published triples of a staging DB, negative findings included."""
        try:
            conn = sqlite3.connect(str(staging_db), timeout=10)
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM triples WHERE flagged_for_review=0").fetchall()
            conn.close()
            return rows
        except Exception:
            return []

    @staticmethod
    def _negated(row) -> bool:
        return "negated" in row.keys() and bool(row["negated"])

    @staticmethod
    def _db_stv(row) -> tuple[float, float]:
        """Strength = the fact's 5-channel score (1 − score for a negative finding); confidence = the store's
        per-triple evidence confidence, or N/(N+1) over its sources for a store without it."""
        score = float(row["confidence"]) if row["confidence"] is not None else 0.5     # 0 is a real score
        s = 1.0 - score if MeTTaAdapter._negated(row) else score
        if "evidence_confidence" in row.keys() and row["evidence_confidence"] is not None:
            return s, float(row["evidence_confidence"])
        try:
            n = max(1, len(json.loads(row["source_papers"] or "[]")))
        except (ValueError, TypeError):
            n = 1
        return s, round(n / (n + 1), 4)

    def db_truth(self, staging_db: str | Path) -> dict:
        """(relation, subject ID, object ID, negated) → (strength, confidence) from the staging DB."""
        return {(str(r["relation"]).lower(), _id_key(r["subject_id"]), _id_key(r["object_id"]), self._negated(r)):
                self._db_stv(r) for r in self._db_rows(staging_db)}

    def db_to_atoms(self, staging_db: str | Path) -> list[str]:
        """Atoms from a staging DB, for runs without MeTTa files: entities by ontology ID, as when loading MeTTa
        (a fact without an ID uses its name)."""
        from pln.scope import discount
        atoms = []
        for r in self._db_rows(staging_db):
            s, c = self._db_stv(r)
            col = lambda k: r[k] if k in r.keys() else ''
            c = discount(c, self._weight(col('evidence'), col('source')))
            sid = str(col('subject_id') or _name_slug(r['subject_name']))
            oid = str(col('object_id') or _name_slug(r['object_name']))
            names = {sid: r['subject_name'], oid: r['object_name']}
            atom = self._make_atom(r["relation"], f"({str(r['subject_type']).lower()} {sid})",
                                   f"({str(r['object_type']).lower()} {oid})", s, c, names)
            name = _make_atom_name(r["relation"], _id_key(sid), _id_key(oid))
            self.polarity.setdefault(name, set()).add('-' if self._negated(r) else '+')
            self._note_scope(name, col('species'), col('tissue'), col('condition'))
            atoms.append(atom)
        return atoms
