"""PLN reasoning over the papers' facts. Entry point: PLNModule (on when ENABLE_PLN=true).

PLNModule is the orchestrator: Layer 8 and the PLN tab call only it. It runs the 4 stages in order, holds
their state, and hands the results to the UI; the work itself is done by the files named below.

    Stage 1  Facts in      load_paper(): each paper's MeTTa facts become atoms     pln/bridge/metta_adapter.py
    Stage 2  Truth values  one truth value per fact from every paper stating it   pln/facts.py
    Stage 3  Rules         refresh_rules(): from the schema and from the facts    pln/rules/
    Stage 4  Proofs out    inferred(): forward chaining derives new facts         pln/chaining/forward_chainer.py
                           ask(): a question answered by backward chaining        pln/query/, backward_chainer.py
    Output                 save_inferred(), generate_visualization()              pln/writer/

Flow
    _ensure_components()   once: adapter, forward + backward chainer (one PeTTaChainer atomspace), reasoner, writer
    load_paper()           per paper: truth from DBs → read facts → merge repeats → FactStore.add → _update_chainer
    refresh_rules()        when facts changed: schema rules + learned rules → forward chainer
    run_inference()        forward chaining over all facts           → inferred(), all_facts()
    ask(question)          backward chaining; answers get papers, organisms, names
    UI lookups             original_atoms, facts, names, papers, fact_papers, rule_counts, backward_found
"""
from __future__ import annotations

from pathlib import Path

from pln.config import PLNConfig


class PLNModule:
    """The atomspace of the loaded papers: their facts, the rules, and what PeTTaChainer derives from them."""

    def __init__(self, cfg: PLNConfig):
        from pln.facts import FactStore
        self._cfg = cfg
        self._forward = self._backward = self._reasoner = self._writer = self._adapter = None
        self._store = FactStore()
        self._label_map: dict[str, tuple[str, str]] = {}       # entity name or synonym → (type, ID)
        self._atom_meta: dict[str, dict] = {}                  # fact name → reasoning, section, paper … (audit panel)
        self._sources: list[dict] = []                         # one entry per loaded paper
        self._rules_stale = False
        self._rule_counts = {'schema': 0, 'learned': 0}

    @classmethod
    def from_env(cls) -> "PLNModule":
        return cls(PLNConfig.from_env())

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled
    
    # step-1: Sets up the parts once
    def _ensure_components(self) -> None:
        if self._forward is not None:
            return
        from pln.bridge.metta_adapter import MeTTaAdapter
        from pln.chaining.backward_chainer import BackwardChainer
        from pln.chaining.forward_chainer import ForwardChainer
        from pln.query.reasoner import PLNReasoner
        from pln.scope import species_compatible, types_fit
        from pln.writer.pln_writer import PLNWriter

        self._adapter = MeTTaAdapter(confidence=self._cfg.min_confidence,
                                     weights={'predicted': self._cfg.predicted_weight, 'cited': self._cfg.cited_weight})
        self._forward = ForwardChainer(self._cfg)
        self._forward.compatible = species_compatible
        self._forward.type_fits = types_fit
        self._forward.entity_type = lambda term: self._adapter.entities.get(term, {}).get('type', '')
        self._forward.entity_name = lambda term: self._adapter.entities.get(term, {}).get('name', term)
        self._forward.fact_note = self._truth_note
        self._forward.load_rules_file(self._cfg.lib_path)          # PLN helper functions
        self._backward = BackwardChainer(self._cfg, self._forward.handler())   # shares the atomspace
        self._reasoner = PLNReasoner(self._cfg, self._forward, self._backward)
        self._writer = PLNWriter()

    # ── Stage 1 and 2: facts in, each with one truth value ────────────────────
    # step-2: Load a paper's facts into the system
    def load_paper(self, run_dir: str | Path, staging_db: str | Path | list | None = None) -> int:
        """Load one paper's facts; returns how many are new.

            1. Truth   _truth_from_dbs(): truth values from the staging DBs, the paper's own first
            2. Read    MeTTaAdapter.read_run(): the paper's facts
            3. Merge   merge_repeats(): a fact the paper states more than once is one
            4. Add     FactStore.add(): new, or a known fact whose truth value now comes from every paper
            5. Update  _update_chainer(): PeTTaChainer gets the new and revised facts
        """
        if not self._cfg.enabled:
            return 0
        from pln.facts import merge_repeats
        self._ensure_components()
        dbs = [str(d) for d in (staging_db if isinstance(staging_db, list) else [staging_db]) if d and Path(d).exists()]
        truth = self._truth_from_dbs(dbs)                                                # 1
        facts = self._adapter.read_run(run_dir, truth) if run_dir else []                # 2
        paper = Path(run_dir).name if run_dir else Path(' + '.join(dbs)).stem
        self._sources.append({'paper': paper, 'run_dir': str(run_dir or ''), 'staging_db': ' + '.join(dbs),
                              'files': sorted(str(f.relative_to(run_dir)) for f in self._adapter._files(run_dir, "edges"))
                              if run_dir else [], 'truth_values_from_db': len(truth)})
        if run_dir:
            self._label_map.update(self._adapter.labels(run_dir))
            self._atom_meta.update({f.name: {**f.meta, 'paper_id': paper} for f in facts})
        if not facts:
            return 0
        new, revised = [], []
        for fact in merge_repeats(facts):                                                # 3
            added = self._store.add(fact, paper)                                         # 4
            if added == 'new':
                new.append(fact)
            elif added == 'revised':
                revised.append(self._store.facts[fact.name])
        self._update_chainer(new, revised)                                               # 5
        return len(new)

    def _truth_from_dbs(self, dbs: list[str]) -> dict:
        """(relation, subject, object, negated) → (s, c): strength from the first DB holding the fact (the paper's
        own score), confidence the highest any of them gives (the most papers counted)."""
        truth: dict = {}
        for db in dbs:
            for k, (s, c) in self._adapter.db_truth(db).items():
                truth[k] = (truth[k][0], max(truth[k][1], c)) if k in truth else (s, c)
        return truth

    def _truth_note(self, name: str) -> str:
        """Where a stated fact's truth value comes from: its papers, how much each counts, and c = n/(n+1)."""
        from pln.chaining.explain import evidence
        f = self._store.facts.get(name)
        if not f:
            return ''
        m = self._atom_meta.get(name, {})
        papers = len(set(self._store.papers(name)))
        kinds = [f"{k} counts {w:g}" for k, w in
                 (('cited', self._cfg.cited_weight), ('predicted', self._cfg.predicted_weight))
                 if k in (str(m.get('evidence_source', '')).lower(), str(m.get('evidence_kind', '')).lower())]
        score = ("1 − the extraction's confidence score: papers state it does not hold" if f.polarity == {'-'}
                 else "the extraction's confidence score (Layer 7)")
        counts = f" ({', '.join(kinds)})" if kinds else ''
        contested = " · stated in some papers and denied in others: revised" if f.name in self._store.contested() else ''
        return (f"strength {f.strength:.3f}: {score}. confidence: {papers} paper{'s' if papers != 1 else ''}{counts}"
                f" → evidence n = {evidence(f.confidence):.2f} → c = n/(n+1) = {f.confidence:.3f}{contested}")

    def _update_chainer(self, new: list, revised: list) -> None:
        from pln.bridge.metta_adapter import _pascal
        fwd = self._forward
        for f in revised:
            fwd.replace_fact(f.name, f.atom)
        fwd.load_atoms([f.atom for f in new])
        fwd.species = self._store.species()
        fwd.negative = self._store.negative()            # never a rule's premise
        fwd.contested = self._store.contested()
        fwd.invalidate(premises={_pascal(f.relation) for f in new + revised})        # derive again only what they affect
        self._reasoner.invalidate()
        self._rules_stale = True                         # rules follow the facts' relations and patterns
        if new or revised:
            self._backward.found = {}                    # proofs for earlier questions may rest on rules that change

    # ── Stage 3: build the rules ─────────────────────────────────────────────────────────
    
    def refresh_rules(self) -> None:
        """Rules for the loaded facts: from the schema (Biolink parents and symmetry, RO transitivity) and learned
        from the facts' own patterns. Rebuilt only after facts were added."""
        if not self._rules_stale:
            return
        from pln.rules.mined_rules import mine_rules
        from pln.rules.schema_rules import schema_rules
        facts = self._store.triples(skip=self._forward.negative)                  # a denial supports no rule
        schema = schema_rules({f[0] for f in facts})
        known = {r['text'] for r in schema}
        mined = [r for r in mine_rules(facts, self._cfg.mine_min_support, self._cfg.mine_min_coverage,
                                       self._cfg.mine_min_lift, self._cfg.mine_min_strength) if r['text'] not in known]
        self._forward.set_rules(schema + mined)
        self._rule_counts = {'schema': len(schema), 'learned': len(mined)}
        self._rules_stale = False

    def rule_counts(self) -> dict:
        """How many rules came from the schema and how many were learned from the facts."""
        return dict(self._rule_counts)

    # ── Stage 4a: drive new facts - proofs out ────────────────────────────────────────────────────

    def run_inference(self) -> None:
        """Forward chaining: derive every fact the rules imply."""
        if not self._cfg.enabled:
            return
        self._ensure_components()
        self.refresh_rules()
        self._forward.materialize(steps=self._cfg.forward_steps)
   #forward chaining over all facts
    def inferred(self) -> list[str]:
        """Atoms derived by the rules: forward chaining's, then those proved for questions."""
        if self._forward is None:
            return []
        self.refresh_rules()
        from pln.chaining.forward_chainer import _parse_result
        forward = self._forward.run()
        seen = {tuple(_parse_result(a)[1:4]) for a in forward}            # same triple found both ways: once
        return forward + [v['atom'] for v in self._backward.found.values()
                          if tuple(_parse_result(v['atom'])[1:4]) not in seen]
    #stage 4b - answer questions -backward chaining
    def ask(self, question: str, raw_pln_query: str | None = None):
        """Answer a question by backward chaining. Returns a ReasoningResult."""
        from pln.query.reasoner import ReasoningResult, knowledge_step
        if not self._cfg.enabled:
            r = ReasoningResult()
            r.query = question
            return r
        self._ensure_components()
        self.refresh_rules()
        names = self.names()
        # relations stated in facts, and those only rules conclude (asking for them needs the rules)
        predicates = sorted({f[0] for f in self.facts()} | self._forward._conclusions)
        result = self._reasoner.ask(question, raw_pln_query, names=names, predicates=predicates)
        for a in result.answers:
            a['papers'] = self._store.papers_of(a['proof'])
            a.update(self._store.scope_of(a['proof']))
            if a['inferred']:
                self._backward.keep(a, question, self._forward)
            for side in ('subject', 'object'):              # display name and type of the entity symbol
                e = self._adapter.entities.get(a[side], {})
                a[f'{side}_name'], a[f'{side}_type'] = e.get('name', a[side]), e.get('type', '')
        result.trace.insert(0, knowledge_step(self.original_atoms(), len(names), len(predicates), self._sources))
        return result

    def backward_found(self) -> dict[str, dict]:
        """Triples rules proved for questions: name → {atom, question, rule, premises, proof}."""
        return dict(self._backward.found) if self._backward else {}

    def restore_backward(self, found: dict[str, dict]) -> None:
        """Triples proved for earlier questions, saved with the atomspace."""
        self._ensure_components()
        self._backward.found.update(found or {})

    # ── What is loaded ─────────────────────────────────────────────────────────

    def original_atoms(self) -> list[str]:
        """The stated facts as atoms, each with its truth value from every paper."""
        return self._store.atoms()

    def all_facts(self) -> list[str]:
        """Stated and inferred atoms."""
        return self.original_atoms() + self.inferred() if self._forward else []

    def facts(self) -> list[tuple[str, str, str]]:
        """(Predicate, subject, object) of every stated fact."""
        return self._store.triples()

    def papers(self) -> list[str]:
        """Papers loaded into this atomspace."""
        return [s['paper'] for s in self._sources]

    def fact_papers(self, name: str) -> list[str]:
        """Papers that state a fact."""
        return self._store.papers(name)

    def names(self) -> dict[str, set]:
        """Entity symbol → its names and synonyms, from every loaded paper's node files."""
        from pln.bridge.metta_adapter import _id_key
        names = {t: {e['name']} for t, e in self._adapter.entities.items()} if self._adapter else {}
        for label, (_type, eid) in self._label_map.items():
            if _id_key(eid) in names:
                names[_id_key(eid)].add(label)
        return names

    # ── answers lookups for the UI- Output files ───────────────────────────────────────────────────────────

    def save_inferred(self, run_dir: str | Path) -> Path | None:
        """Write inferred-only atoms to run_dir/pln_inferred.metta."""
        if not self._cfg.enabled or self._forward is None:
            return None
        return self._writer.write_inferred_only(
            self.original_atoms(), self._forward.all_facts(),
            metta_path=Path(run_dir) / "pln_inferred.metta", json_path=Path(run_dir) / "pln_inferred.json",
        ) and (Path(run_dir) / "pln_inferred.metta")
    #generate visualization
    def generate_visualization(self, run_dir: str | Path, paper_id: str = '', out_path: str | Path | None = None) -> Path | None:
        """Forward-chain and write the PLN page (pln/writer/pln_visualizer.py): one paper's, at run_dir/pln_graph.html,
        or all papers' at out_path. Stated facts carry their truth note and 5 confidence channels, inferred ones
        their proof steps. None when PLN is disabled."""
        if not self._cfg.enabled:
            return None
        from pln.bridge.metta_adapter import _pascal
        from pln.writer.pln_visualizer import channels_by_fact, generate_pln_html
        from pln.writer.pln_writer import graph_meta
        self.run_inference()
        channels = channels_by_fact([s['run_dir'] for s in self._sources if s['run_dir']])
        key = lambda f: (_pascal(f.relation), f.subject, f.object)
        stated = {n: {**m, '_truth_note': self._truth_note(n),
                      '_channels': channels.get(key(self._store.facts[n]), {}) if n in self._store.facts else {}}
                  for n, m in self._atom_meta.items()}
        meta = graph_meta(stated, self._forward.derivations(), self._backward.found)
        return generate_pln_html(original_atoms=self.original_atoms(), all_atoms=self.all_facts(),
                                 out_path=Path(out_path) if out_path else Path(run_dir) / "pln_graph.html",
                                 paper_id=paper_id, atom_meta=meta, label_map=self._label_map,
                                 entities=self._adapter.entities)
