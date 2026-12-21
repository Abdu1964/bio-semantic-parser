"""Stage 1 of PLN: a run's MeTTa files become facts, and each fact one PeTTaChainer atom.

    1. Read     read_facts() in metta_reader.py: each fact with the lines about it (strength, species …)
    2. IDs      _id_key(): an entity is its ontology ID in one form (NCBI:Gene:23411 → ncbi_gene_23411),
                so the same entity from any paper is one symbol and facts from different papers join
    3. Truth    MeTTaAdapter._truth(): strength = the fact's score (1 − score when negated); confidence =
                0.5 for one paper, the staging DB's value when it has the fact (db_truth()); then lowered
                for predicted or cited facts (_weight(), scope.discount())
    4. Atom     Fact.atom: (: upregulates_ncbi_gene_23411_ncbi_gene_2309
                              (Upregulates ncbi_gene_23411 ncbi_gene_2309) (STV 0.900 0.500))
    5. Aside    kept for display and checks, not given to PeTTaChainer: Fact.polarity, .scope, .meta,
                MeTTaAdapter.entities (names, types), labels() (names and synonyms for questions)
f = {
    'pred': 'upregulates',
    'subj': '(gene NCBI_GENE_23411)',
    'obj': '(gene NCBI_GENE_2309)',
    'meta': {
        'strength': '0.9',
        'confidence': '0.8',
        'negated': 'False'
    }
}
there are two transformations
1. MeTTa triple → Python Fact object (MeTTaAdapter).
2. Python Fact object → PeTTaChainer atom string (Fact.atom)

Original MeTTa triple
        |
        v
MeTTaAdapter._fact()
        |
        v
Python Fact object @property atom -fact.atom will create the pettaChainer-compatible atom string
        |
        v
Fact.atom
        |
        v
PeTTaChainer-compatible MeTTa atom string


Remember: _fact() creates the structured object; atom formats that object into the final string.
Entry point: MeTTaAdapter.read_run(run_dir, truth).
"""
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from pln.bridge.metta_reader import read_facts, read_names, term
from pln.scope import discount

_META = ('reasoning', 'source', 'section', 'paper_url',                      # shown in the audit panel
         'evidence_source', 'evidence_kind')
_NO_VALUE = ('', 'none', 'null', 'unknown', 'not stated')


def _pascal(name: str) -> str:
    """'binds_to' → 'BindsTo'."""
    return re.sub(r'(?:^|_)([a-zA-Z0-9])', lambda m: m.group(1).upper(), name)


def _id_key(cid: str) -> str:
    """One form of an entity ID, in MeTTa ('GO_0006955') or in the DB ('GO:0006955'): 'go_0006955'."""
    #re.sub(pattern, replacement, original_string)
    return re.sub(r'[^a-z0-9]+', '_', (cid or '').lower()).strip('_')


#create predicate_subject_object atom name
#returns a unique atom name from predicate, subject and object, safe for MeTTa.
def _make_atom_name(predicate: str, subj: str, obj: str) -> str:
    """Unique atom name from predicate + subject + object, safe for MeTTa."""
    parts = [re.sub(r'[^a-zA-Z0-9_]', '_', p).strip('_') for p in (predicate, subj, obj)]
    name = "_".join(p[:30] for p in parts)
    if any(len(p) > 30 for p in parts):                  # cut parts: a hash keeps different triples apart
        name += "_" + hashlib.md5("|".join(parts).encode()).hexdigest()[:8]
    return name


@dataclass
class Fact:
    """One stated fact."""
    name: str
    relation: str           # upregulates
    subject: str            # entity symbol: ncbi_gene_23411
    object: str
    strength: float         # how true
    confidence: float       # how much evidence
    polarity: set           # {'+'} stated, {'-'} stated as not holding, both: contested
    scope: dict             # species / tissue / condition → set of values
    meta: dict              # reasoning, source, section, paper_url, negated

    # _facts.atom returns the PeTTaChainer-compatible MeTTa atom string for this fact.
    @property
    def atom(self) -> str:
        return (f"(: {self.name} ({_pascal(self.relation)} {self.subject} {self.object}) "
                f"(STV {self.strength:.3f} {self.confidence:.3f}))")


class MeTTaAdapter:
    """Reads a run's MeTTa files into Facts."""

    def __init__(self, confidence: float = 0.5, default_strength: float = 0.5, weights: dict | None = None):
        self.confidence = confidence                # a fact's confidence when none is given: one paper
        self.default_strength = default_strength
        self.weights = weights or {}                # 'predicted' / 'cited' → how much of one source such a fact counts
        self.entities: dict[str, dict] = {}         # entity symbol → {'name', 'type'}, from every run read

    def read_run(self, run_dir: str | Path, truth: dict | None = None) -> list[Fact]:
        """Every fact of a run's edge files. truth: (relation, subject, object, negated) → (s, c) from staging DBs."""
        names = {}                                                          # ID → this paper's name for it
        for path in self._files(run_dir, "nodes"):
            for _, eid, label in read_names(path): # taking entity id and label from the tuple returned by read_names
                names.setdefault(eid, label)
        return [fact for path in self._files(run_dir, "edges") for fact in self.read_file(path, names, truth)]

    def read_file(self, path: str | Path, names: dict | None = None, truth: dict | None = None) -> list[Fact]:
        return [self._fact(f, names or {}, truth or {}) for f in read_facts(Path(path))]

    def labels(self, run_dir: str | Path) -> dict[str, tuple[str, str]]:
        """Lowercase entity name or synonym → (type, ID): how a question's words find entities."""
        return {label.lower(): (etype, eid) for path in self._files(run_dir, "nodes")
                for etype, eid, label in read_names(path)}

    def _fact(self, f: dict, names: dict, truth: dict) -> Fact:
        m = f['meta']
        #take the id out of entity
        (stype, sid), (otype, oid) = term(f['subj']), term(f['obj'])
        subject, obj = _id_key(sid), _id_key(oid)                                       # step 2
        self.entities.setdefault(subject, {'name': names.get(sid) or sid, 'type': stype})
        self.entities.setdefault(obj, {'name': names.get(oid) or oid, 'type': otype})
        negated = m.get('negated', 'False').lower() == 'true'
        strength, confidence = self._truth(m, negated, truth.get((f['pred'].lower(), subject, obj, negated)))
        return Fact(name=_make_atom_name(f['pred'], subject, obj), relation=f['pred'], subject=subject, object=obj,
                    strength=round(strength, 3), confidence=round(confidence, 3),
                    polarity={'-' if negated else '+'},
                    scope={k: {v} for k in ('species', 'tissue', 'condition')
                           if (v := str(m.get(k) or '').strip().strip('"').strip()) and v.lower() not in _NO_VALUE},
                    meta={**{k: m.get(k, '') for k in _META}, 'negated': negated})

    def _truth(self, m: dict, negated: bool, from_db: tuple | None) -> tuple[float, float]:
        """Step 3. A negative finding is the same statement with low strength: PLN's "does not hold"."""
        if from_db:
            strength, confidence = from_db
        else:
            strength = float(m.get('strength', self.default_strength))
            if negated:
                strength = 1.0 - strength if 'strength' in m else 0.0
            confidence = float(m.get('confidence', self.confidence))
        return strength, discount(confidence, self._weight(m))

    def _weight(self, m: dict) -> float:
        """How much of one source a fact counts: less when predicted or cited."""
        w = 1.0
        if m.get('evidence_kind', '').strip('"').lower() == 'predicted':
            w *= self.weights.get('predicted', 1.0)
        if m.get('evidence_source', '').strip('"').lower() == 'cited':
            w *= self.weights.get('cited', 1.0)
        return w

    @staticmethod
    def _files(run_dir: str | Path, kind: str) -> list[Path]:
        root = Path(run_dir) / "metta"
        return sorted(root.rglob(f"{kind}_*.metta")) if root.exists() else []

    # ── Staging DB: truth values after Layer 7 merged a fact from several papers ──

    def db_truth(self, staging_db: str | Path) -> dict:
        """(relation, subject ID, object ID, negated) → (strength, confidence) of the DB's published triples.
        Strength = the fact's score (1 − score when negated); confidence = the DB's evidence confidence, or
        N/(N+1) over its N source papers."""
        try:
            conn = sqlite3.connect(str(staging_db), timeout=10)
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM triples WHERE flagged_for_review=0").fetchall()
            conn.close()
        except Exception:
            return {}
        truth = {}
        for r in rows:
            negated = "negated" in r.keys() and bool(r["negated"])
            score = float(r["confidence"]) if r["confidence"] is not None else 0.5     # 0 is a real score
            truth[(str(r["relation"]).lower(), _id_key(r["subject_id"]), _id_key(r["object_id"]), negated)] = \
                (1.0 - score if negated else score, self._db_confidence(r))
        return truth

    @staticmethod
    def _db_confidence(r) -> float:
        if "evidence_confidence" in r.keys() and r["evidence_confidence"] is not None:
            return float(r["evidence_confidence"])
        try:
            n = max(1, len(json.loads(r["source_papers"] or "[]")))
        except (ValueError, TypeError):
            n = 1
        return round(n / (n + 1), 4)
