"""Backward chainer: run PeTTaChainer query() for proof-goal search."""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pln.config import PLNConfig
    from pettachainer.pettachainer import PeTTaChainer


class BackwardChainer:
    """Wraps PeTTaChainer query() for goal-directed proof search."""

    def __init__(self, cfg: "PLNConfig", handler: "PeTTaChainer"):
        self._cfg = cfg
        self._handler = handler  # shared with ForwardChainer
        self.found: dict[str, dict] = {}    # triples a rule proved for a question: name → {atom, question, rule, …}

    def keep(self, answer: dict, question: str, forward) -> None:
        """A triple a rule proved while answering a question joins the inferred ones, with its proof. A fact only
        restated by one is-a step is an answer, not a new inferred triple."""
        from pln.bridge.metta_adapter import _make_atom_name
        from pln.chaining.forward_chainer import _proof_parts
        name = "inferred_" + _make_atom_name(answer['predicate'], answer['subject'], answer['object'])
        if name in self.found or forward.relabel(answer['proof']):
            return
        rule, premises = _proof_parts(answer['proof']) or ('', [])
        self.found[name] = {
            'atom': f"(: {name} ({answer['predicate']} {answer['subject']} {answer['object']}) "
                    f"(STV {answer['strength']:.3f} {answer['confidence']:.3f}))",
            'via': 'backward', 'question': question, 'rule': rule,
            'premises': [forward.premise_label(p) for p in premises],
            'premise_proofs': premises, 'proof': answer['proof'], 'steps': forward.explain(answer['proof'], (answer['strength'], answer['confidence']))}

    def query(self, pln_query: str, timeout: int | None = None) -> list[str]:
        """Backward-chain a query '(: $prf (Predicate subj $target) $tv)'; PeTTaChainer applies the rules."""
        t = timeout if timeout is not None else self._cfg.backward_timeout
        try:
            results = self._handler.query(pln_query, timeout_sec=t)
            return [str(r) for r in (results or [])]
        except Exception:
            return []

    def query_target(self, predicate: str, subject: str,
                     timeout: int | None = None) -> list[str]:
        """Proofs for every $target of (predicate subject $target)."""
        q = f"(: $prf ({predicate} {subject} $target) $tv)"
        return self.query(q, timeout)

    def query_source(self, predicate: str, target: str,
                     timeout: int | None = None) -> list[str]:
        """Proofs for every $source of (predicate $source target)."""
        q = f"(: $prf ({predicate} $source {target}) $tv)"
        return self.query(q, timeout)
