"""Stage 2 of PLN: the stated facts of every loaded paper, one per triple, each with one truth value.

    1. Merge in a paper   merge_repeats(): a fact a paper states more than once (also as found and as not
                          found) is one fact, truth values combined by PLN revision
    2. Merge papers       FactStore.add(): a fact another paper already gave stays one fact; its truth value
                          comes from every paper stating it (combined())
    3. Look up            which papers and organisms a fact or a proof rests on (papers_of(), scope_of())
"""
from __future__ import annotations

import re
from dataclasses import replace

from pln.bridge.metta_adapter import Fact, _pascal
from pln.chaining.truth_revision import revise


def merge_repeats(facts: list[Fact]) -> list[Fact]:
    """One Fact per name: truth values revised, polarities and scopes joined, the latest lines kept."""
    groups: dict[str, list[Fact]] = {}
    for f in facts:
        groups.setdefault(f.name, []).append(f)
    merged = []
    for same in groups.values():
        stv = (same[0].strength, same[0].confidence)
        for f in same[1:]:
            stv = revise(stv, (f.strength, f.confidence))
        scope: dict[str, set] = {}
        for f in same:
            for k, v in f.scope.items():
                scope.setdefault(k, set()).update(v)
        merged.append(replace(same[0], strength=round(stv[0], 3), confidence=round(stv[1], 3), scope=scope,
                              polarity=set().union(*(f.polarity for f in same)), meta=same[-1].meta))
    return merged


def combined(stated: list[tuple]) -> tuple[float, float]:
    """One truth value from every paper's (polarity, strength, confidence) for a fact: papers that agree give the
    mean strength and the highest confidence (the store's N/(N+1) already counts them); opposite stances are
    combined by PLN revision."""
    groups: dict = {}
    for pol, s, c in stated:
        groups.setdefault(pol, []).append((s, c))
    stvs = [(sum(s for s, _ in g) / len(g), max(c for _, c in g)) for g in groups.values()]
    out = stvs[0]
    for x in stvs[1:]:
        out = revise(out, x)
    return out


class FactStore:
    """Fact name → the Fact as loaded, and what each paper said about it."""

    def __init__(self):
        self.facts: dict[str, Fact] = {}
        self._stated: dict[str, list] = {}          # name → each paper's (paper, polarity, strength, confidence)

    def add(self, fact: Fact, paper: str) -> str:
        """'new' for a fact no paper gave yet; for a known one 'revised' when its truth value changed, else ''."""
        pol = '±' if len(fact.polarity) == 2 else next(iter(fact.polarity))
        self._stated.setdefault(fact.name, []).append((paper, pol, fact.strength, fact.confidence))
        known = self.facts.get(fact.name)
        if known is None:
            self.facts[fact.name] = fact
            return 'new'
        known.polarity |= fact.polarity
        for k, v in fact.scope.items():
            known.scope.setdefault(k, set()).update(v)
        s, c = combined([x[1:] for x in self._stated[fact.name]])
        if (round(s, 3), round(c, 3)) == (known.strength, known.confidence):
            return ''
        known.strength, known.confidence = round(s, 3), round(c, 3)
        return 'revised'

    def atoms(self) -> list[str]:
        return [f.atom for f in self.facts.values()]

    def triples(self, skip: set = frozenset()) -> list[tuple[str, str, str]]:
        """(Predicate, subject, object) of every fact whose name is not in skip."""
        return [(_pascal(f.relation), f.subject, f.object) for n, f in self.facts.items() if n not in skip]

    def negative(self) -> set[str]:
        return {n for n, f in self.facts.items() if f.polarity == {'-'}}

    def contested(self) -> set[str]:
        return {n for n, f in self.facts.items() if len(f.polarity) == 2}

    def species(self) -> dict[str, set]:
        return {n: f.scope['species'] for n, f in self.facts.items() if f.scope.get('species')}

    def papers(self, name: str) -> list[str]:
        """Papers that state a fact."""
        return [x[0] for x in self._stated.get(name, [])]

    def papers_of(self, proof: str) -> list[str]:
        """Papers whose facts a proof uses, down through nested (by …) steps."""
        found = []
        for n in re.findall(r'[A-Za-z0-9_]+', proof):
            for p in self.papers(n):
                if p not in found:
                    found.append(p)
        return found

    def scope_of(self, proof: str) -> dict:
        """Species, tissues and conditions of the facts a proof uses."""
        out = {'species': set(), 'tissue': set(), 'condition': set()}
        for n in set(re.findall(r'[A-Za-z0-9_]+', proof)):
            for k, v in (self.facts[n].scope if n in self.facts else {}).items():
                out[k] |= v
        return {k: sorted(v) for k, v in out.items()}
