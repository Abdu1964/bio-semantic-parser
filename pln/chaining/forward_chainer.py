"""Forward chaining over the facts and the rules (from the schema and learned from the facts). PeTTaChainer derives each rule's conclusions
(PLN truth formulas, multi-step chains, proofs); derived atoms are kept apart from the KB so
later queries do not count them twice."""
import itertools
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pln.config import PLNConfig

_CONCLUSION_RE = re.compile(r'\(Implication\s+\(And\s.*\)\s+\((\w+)\s+\$\w+\s+\$\w+\)\s*\)\s*\(STV', re.S)
_STATEMENT_RE = re.compile(r'^\(:\s+(\S+)\s+\((\w+)\s+(.*?)\)\s+\(STV\s+([\d.]+)\s+([\d.]+)\)\)$')


def _collect_exprs(lines: list[str]):
    buf, depth = [], 0
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(';'):
            if buf and depth == 0:
                buf, depth = [], 0
            continue
        buf.append(stripped)
        for ch in stripped:
            if ch == '(':
                depth += 1
            elif ch == ')':
                depth -= 1
        if depth <= 0 and buf:
            yield ' '.join(buf).strip()
            buf, depth = [], 0
    if buf:
        yield ' '.join(buf).strip()


from pln.bridge.metta_reader import split_top_level as _split_top      # top-level parts of an expression body


def _parse_result(result: str):
    """(proof, predicate, subject, object, s, c) of a query result '(: proof (P s o) (STV s c))'."""
    body = result.strip()
    if not body.startswith('(:') or not body.endswith(')'):
        return None
    parts = _split_top(body[1:-1].strip())
    if len(parts) != 4:
        return None
    _, proof, statement, stv = parts
    st = _split_top(statement[1:-1]) if statement.startswith('(') else []
    tv = re.match(r'\(STV\s+([\d.eE-]+)\s+([\d.eE-]+)\)', stv)
    if len(st) != 3 or not tv:
        return None
    return proof, st[0], st[1], st[2], float(tv.group(1)), float(tv.group(2))


def _proof_parts(proof: str):
    """(rule name, premise proofs) of '(by rule (conjunction p1 p2 ...))'; None for a plain fact."""
    if not proof.startswith('(by '):
        return None
    parts = _split_top(proof[1:-1])
    rule = parts[1] if len(parts) > 1 else ''
    premises = []
    if len(parts) > 2:
        inner = parts[2]
        premises = _split_top(inner[1:-1])[1:] if inner.startswith('(conjunction') else [inner]
    return rule, premises


_KB_IDS = itertools.count(1)


class _ScopedKB:
    """A PeTTaChainer whose statement names carry a prefix of their own. The pinned PeTTaChainer removes a
    statement by name from every knowledge base in the process, and per-paper and all-papers atomspaces share
    fact and rule names; the prefix keeps a removal in one from deleting the other's. Callers see plain names."""

    def __init__(self, handler):
        self._h, self._tag = handler, f"kb{next(_KB_IDS)}__"

    def _tagged(self, atom: str) -> str:
        return re.sub(r'^\(:\s+(\S+)', lambda m: f"(: {self._tag}{m.group(1)}", atom.strip(), count=1)

    def add_atom(self, atom: str, *a, **k):
        return self._h.add_atom(self._tagged(atom), *a, **k)

    def remove_statement(self, name: str):
        return self._h.remove_statement(self._tag + name)

    def query(self, *a, **k):
        return [str(r).replace(self._tag, '') for r in (self._h.query(*a, **k) or [])]

    def __getattr__(self, attr):
        return getattr(self._h, attr)


class ForwardChainer:
    """PeTTaChainer KB with rule-based derivation of every rule conclusion."""

    def __init__(self, cfg: "PLNConfig"):
        self._cfg = cfg
        self._handler = None
        self._rules: dict[str, tuple[float, float]] = {}      # rule name → (s, c)
        self._rule_info: dict[str, dict] = {}                # rule name → {'text', 'meaning'}
        self._generated: dict[str, str] = {}                 # rules set by set_rules: name → its STV and text
        self._conclusions: set[str] = set()                   # predicates rules conclude
        self._facts: dict[str, str] = {}
        self.negative: set[str] = set()      # facts papers state only as not holding: answers, never premises
        self.contested: set[str] = set()     # facts papers both state and deny: truth values revised
        self.species: dict[str, set] = {}    # fact name → organisms its papers state it for
        self.compatible = None               # (species a, species b) → may they be combined; None: always
        self.entity_type = lambda term: ''   # entity symbol → its type ('gene', 'disease'…), set by PLNModule
        self.entity_name = lambda term: term  # entity symbol → its name, set by PLNModule
        self.fact_note = lambda name: ''     # fact name → where its truth value comes from, set by PLNModule
        self.type_fits = None                # (relation, subject type, object type) → fits; None: always
        self._derived_atoms: list[str] = []
        self._derivations: dict[str, dict] = {}
        self.materialized = False                             # derived once; also when nothing follows
        self._by_pred: dict[str, list] = {}                   # conclusion → [(name, atom, derivation)]
        self._stale: set[str] = set()                         # conclusions to derive again
        self.last_derived: list[str] = []                     # conclusions the last run derived again

    def _ensure_handler(self):
        if self._handler is not None:
            return
        from pettachainer.pettachainer import PeTTaChainer
        self._handler = _ScopedKB(PeTTaChainer())

    def load_atoms(self, atoms: list[str]) -> None:
        """Add fact atoms to the atomspace."""
        self._ensure_handler()
        for atom in atoms:
            try:
                self._handler.add_atom(atom)
            except Exception:
                continue
            m = _STATEMENT_RE.match(atom.strip())
            if m:
                self._facts[m.group(1)] = atom

    def fact(self, name: str) -> str | None:
        """The loaded fact atom with this name."""
        return self._facts.get(name)

    def replace_fact(self, name: str, atom: str) -> None:
        """Swap a fact for the same statement with a revised truth value."""
        self._ensure_handler()
        try:
            self._handler.remove_statement(name)
        except Exception:
            passprevi
        self._handler.add_atom(atom)
        self._facts[name] = atom

    def uses_negative(self, proof: str) -> bool:
        """Whether a proof rests on a negative finding: 'A does not bind B' says nothing about what follows."""
        return bool(self.negative) and bool(self.negative & set(re.findall(r'[A-Za-z0-9_]+', proof)))

    def wrong_types(self, predicate: str, subject: str, obj: str) -> bool:
        """Whether an inferred triple's entities fall outside its relation's Biolink domain or range, i.e. a rule
        fired on the wrong kinds of entities ('expressed_in' concluded for a disease)."""
        rel = re.sub(r'(?<!^)(?=[A-Z])', '_', predicate).lower()
        return bool(self.type_fits) and not self.type_fits(rel, self.entity_type(subject), self.entity_type(obj))

    def mixes_species(self, proof: str) -> bool:
        """Whether a proof combines facts from organisms outside each other's lineage (a rat fact with a human
        one). A fact with no organism stated, or one stated for several, is no conflict on its own."""
        if not self.compatible:
            return False
        sets = [self.species[t] for t in dict.fromkeys(re.findall(r'[A-Za-z0-9_]+', proof)) if self.species.get(t)]
        return any(not any(self.compatible(a, b) for a in x for b in y)
                   for i, x in enumerate(sets) for y in sets[i + 1:])

    def load_rules_file(self, rules_path: Path) -> None:
        """Add the file's rules to PeTTaChainer and note each rule's conclusion predicate."""
        path = rules_path
        if not path or not path.exists():
            return
        self._ensure_handler()
        lines = path.read_text(encoding='utf-8').splitlines()
        meaning, meanings = '', {}                           # the comment line right above each rule
        for line in lines:
            t = line.strip()
            if t.startswith(';') and not set(t) <= set('; ─'):
                meaning = t.lstrip('; ').strip()
            elif t.startswith('(:'):
                meanings[t.split()[1]] = meaning
        for expr in _collect_exprs(lines):
            if not expr.startswith('(:'):
                continue
            try:
                self._handler.add_atom(expr)
            except Exception:
                continue
            name = re.match(r'^\(:\s+(\S+)', expr).group(1)
            self._rule_info[name] = {'text': ' '.join(expr.split()), 'meaning': meanings.get(name, '')}
            stv = re.search(r'\(STV\s+([\d.]+)\s+([\d.]+)\)\s*\)\s*$', expr)
            if stv:
                self._rules[name] = (float(stv.group(1)), float(stv.group(2)))
            m = _CONCLUSION_RE.search(expr)
            if m:
                self._conclusions.add(m.group(1))

    def set_rules(self, rules: list[dict]) -> None:
        """Make these the rules (each: name, text, stv, meaning). New ones are added, changed ones replaced, and
        ones no longer given removed; derived results are dropped, since what follows has changed."""
        self._ensure_handler()
        wanted = {r['name']: r for r in rules}
        changed = set()                                       # conclusions of rules added, replaced or removed
        for name in [n for n, key in self._generated.items()
                     if n not in wanted or key != wanted[n]['stv'] + wanted[n]['text']]:
            self._handler.remove_statement(name)
            changed.add(self._rule_info.get(name, {}).get('conclusion'))
            for d in (self._generated, self._rules, self._rule_info):
                d.pop(name, None)
        for name, r in wanted.items():
            if name in self._generated:
                continue
            expr = f"(: {name} {r['text']} {r['stv']})"
            try:
                self._handler.add_atom(expr)
            except Exception:
                continue
            s, c = re.findall(r'[\d.]+', r['stv'])
            self._generated[name] = r['stv'] + r['text']
            self._rules[name] = (float(s), float(c))
            m = _CONCLUSION_RE.search(expr)
            premises = set(re.findall(r'\((\w+) \$\w+ \$\w+\)', r['text'].split('(And', 1)[1].rsplit(') (', 1)[0]))
            self._rule_info[name] = {'text': expr, 'meaning': r['meaning'], 'premises': premises,
                                     'conclusion': m.group(1) if m else ''}
            changed.add(self._rule_info[name]['conclusion'])
        self._conclusions = {i['conclusion'] for i in self._rule_info.values() if i.get('conclusion')}
        if changed - {None, ''}:
            self.invalidate(premises=set(), conclusions=changed - {None, ''})

    def relabel(self, proof: str) -> bool:
        """Whether a proof only restates one fact with a parent relation (one is-a step over a stated fact): true by
        definition, so it is used in chains and answers but not listed as a new inferred triple."""
        parts = _proof_parts(proof)
        return bool(parts) and parts[0].startswith('schema_isa_') and len(parts[1]) == 1 and parts[1][0] in self._facts

    def _label(self, proof: str) -> tuple[str, str]:
        """'subject —[P]→ object' and its STV for a premise proof: a fact, or a fact restated by an is-a step."""
        if self.relabel(proof):                               # the fact's own ends, under the rule's conclusion
            rule, (fact,) = _proof_parts(proof)
            text, stv = self._label(fact)
            parent = self._rule_info.get(rule, {}).get('conclusion', '')
            return (re.sub(r'—\[\w+\]→', f'—[{parent}]→', text, count=1) if parent else text), stv
        atom = self._facts.get(proof)
        if atom:
            m = _STATEMENT_RE.match(atom.strip())
            s, o = _split_top(m.group(3))[:2]
            return f"{_entity_id(s)} —[{m.group(2)}]→ {_entity_id(o)}", f"(stv {float(m.group(4)):.2f} {float(m.group(5)):.2f})"
        return "derived relation", ""

    def materialize(self, steps: int | None = None) -> None:
        """Derive rule conclusions with PeTTaChainer, keeping the best proof per relation. Only conclusions not
        derived yet, or that new facts or changed rules can affect, are derived again; the rest are kept."""
        for p in [p for p in self._by_pred if p not in self._conclusions]:
            del self._by_pred[p]
        todo = sorted(p for p in self._conclusions if p in self._stale or p not in self._by_pred)
        self._stale, self.materialized = set(), True
        self.last_derived = todo
        if not todo:
            self._flatten()                                   # a conclusion may have lost its last rule above
            return
        n = steps if steps is not None else self._cfg.forward_steps
        known = set()
        for atom in self._facts.values():
            m = _STATEMENT_RE.match(atom.strip())
            s, o = _split_top(m.group(3))[:2]
            known.add((m.group(2), s, o))
        safe = lambda x: re.sub(r'[^a-zA-Z0-9_]', '_', _entity_id(x)).strip('_')[:28]
        for pred in todo:
            best: dict[tuple, tuple] = {}
            try:
                results = self._handler.query(f"(: $prf ({pred} $x $y) $tv)", steps=n * 20,
                                              timeout_sec=self._cfg.backward_timeout)
            except Exception:
                continue
            for r in results or []:
                parsed = _parse_result(str(r))
                if not parsed:
                    continue
                proof, p, s, o, sv, cv = parsed
                parts = _proof_parts(proof)
                if (not parts or (p, s, o) in known or s == o or self.relabel(proof) or self.uses_negative(proof)
                        or self.mixes_species(proof) or self.wrong_types(p, s, o)):
                    continue
                key = (p, s, o)
                if key not in best or cv > best[key][4]:
                    best[key] = (proof, parts, s, o, cv, sv)
            found = []
            for (p, s, o), (proof, (rule, premises), _, _, cv, sv) in best.items():
                name = f"inferred_{safe(p)}_{safe(s)}_{safe(o)}"
                labels = [self._label(x) for x in premises[:2]] + [("", "")] * 2
                rs, rc = self._rules.get(rule, (0.0, 0.0))
                found.append((name, f"(: {name} ({p} {s} {o}) (STV {sv:.3f} {cv:.3f}))", {
                    'rule': rule, 'rule_s': rs, 'rule_c': rc,
                    'premise1': labels[0][0], 'premise1_stv': labels[0][1],
                    'premise2': labels[1][0], 'premise2_stv': labels[1][1],
                    'conclusion': f"{_entity_id(s)} —[{p}]→ {_entity_id(o)}",
                    'derived_s': sv, 'derived_c': cv, 'proof': proof, 'steps': self.explain(proof, (sv, cv)),
                }))
            self._by_pred[pred] = found
        self._flatten()

    def _flatten(self) -> None:
        """The derived atoms and their derivations, from the per-conclusion results."""
        self._derived_atoms = [a for found in self._by_pred.values() for _, a, _ in found]
        self._derivations = {n: d for found in self._by_pred.values() for n, _, d in found}

    def derived(self) -> list[str]:
        """Relations the last run derived; empty before any run."""
        return list(self._derived_atoms)

    def _affected(self, premises: set, conclusions: set) -> set:
        """Conclusions to derive again: the given ones, those of rules with a premise among these relations, and
        on through rules whose premises are such conclusions."""
        out, frontier = set(conclusions), set(premises) | set(conclusions)
        while frontier:
            nxt = {i['conclusion'] for i in self._rule_info.values() if i.get('premises', set()) & frontier} - out
            out |= nxt
            frontier = nxt
        return out & self._conclusions

    def invalidate(self, premises: set | None = None, conclusions: set = frozenset()) -> None:
        """Facts or rules changed. Given the relations of new facts (premises) or of changed rules (conclusions),
        only what they can affect is derived again; with nothing given, everything is."""
        self._stale |= set(self._conclusions) if premises is None else self._affected(premises, conclusions)
        if premises is None:
            self._by_pred.clear()
        self.materialized = not self._stale and bool(self._by_pred or not self._conclusions)

    def rules(self) -> dict[str, tuple[float, float]]:
        """Loaded rule names → (s, c)."""
        return dict(self._rules)

    def rule_info(self) -> list[dict]:
        """Each rule: name, STV, its MeTTa text and the plain meaning written above it."""
        return [{'name': n, 'stv': list(self._rules.get(n, (0, 0))),
                 **{k: sorted(v) if isinstance(v, set) else v for k, v in i.items()}}     # JSON has no sets
                for n, i in self._rule_info.items()]

    def explain(self, proof: str, final: tuple | None = None) -> list[dict]:
        """Each rule step of a proof with its premises and arithmetic (pln/chaining/explain.py), named for reading.
        final: PeTTaChainer's truth value; when the steps' arithmetic does not reproduce it, the steps are marked
        not exact and the last one carries PeTTaChainer's value."""
        from pln.chaining.explain import steps

        def fact(name):
            atom = self._facts.get(name)
            m = atom and _STATEMENT_RE.match(atom.strip())
            if not m:
                return None
            s, o = _split_top(m.group(3))[:2]
            return (m.group(2), _entity_id(s), _entity_id(o)), (float(m.group(4)), float(m.group(5))), self.fact_note(name)

        def rule(name):
            info = self._rule_info.get(name, {})
            return info.get('text', ''), self._rules.get(name, (1.0, 1.0)), info.get('meaning', '')

        named = lambda t: [re.sub(r'(?<!^)(?=[A-Z])', ' ', t[0]).lower(), self.entity_name(t[1]), self.entity_name(t[2])]
        out = steps(proof, fact, rule)
        last = out[-1]['stv'] if out else None
        exact = not final or not out or (last is not None and abs(last[0] - final[0]) <= 0.005
                                         and abs(last[1] - final[1]) <= 0.005)
        for st in out:
            st['exact'] = exact
            st['result_ids'] = st['result'][1:]
            st['result'] = named(st['result'])
            for p in st['premises']:
                p['ids'] = p['triple'][1:]
                p['triple'] = named(p['triple'])
        if out and not exact:
            out[-1]['stv'] = list(final)
            out[-1]['petta'] = self._petta_terms(out[-1], final)
        return out

    @staticmethod
    def _petta_terms(step: dict, final: tuple) -> dict | None:
        """PeTTaChainer's modus ponens: s = s_rule·s_premise + s_otherwise·(1 − s_premise), where s_otherwise is how
        often the conclusion holds when the premise does not. Its result gives every term but s_otherwise, which is
        read back from it; None when the premise's value is unknown or the read-back is out of range (merged proofs)."""
        prem = step.get('both') or (step['premises'][0]['stv'] if len(step['premises']) == 1 else None)
        if not prem or prem[0] >= 0.99:
            return None
        rs, ps = step['rule_stv'][0], prem[0]
        other = (final[0] - rs * ps) / (1 - ps)
        if not -0.01 <= other <= 1.01:
            return None
        return {'rule_s': rs, 'rule_c': step['rule_stv'][1], 'premise_s': ps, 'premise_c': prem[1],
                'otherwise': min(1.0, max(0.0, other)), 'strength': final[0], 'confidence': final[1]}

    def premise_label(self, proof: str) -> str:
        """'subject —[P]→ object (stv s c)' for a premise proof."""
        text, stv = self._label(proof)
        return f"{text} {stv}".strip()

    def derivations(self) -> dict[str, dict]:
        """Return {atom_name: proof_trace} for all derived atoms."""
        return dict(self._derivations)

    def run(self, steps: int | None = None) -> list[str]:
        """Derive and return the inferred atoms."""
        self.materialize(steps)
        return list(self._derived_atoms)

    def all_facts(self) -> list[str]:
        """Original facts plus derived atoms."""
        return list(self._facts.values()) + list(self._derived_atoms)

    def handler(self):
        """Direct access to the underlying PeTTaChainer handler (for query reuse)."""
        self._ensure_handler()
        return self._handler


def _entity_id(expr: str) -> str:
    m = re.match(r'^\((\w+)\s+(.+?)\)$', expr.strip())
    return m.group(2).strip() if m else expr.strip()
