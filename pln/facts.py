"""Stage 2 of PLN: the stated facts of every loaded paper, one per triple, each with one truth value.
   the adapter gives each statement its own STV, and facts.py merges the STVs of the same fact. 
   Agreement raises confidence, and disagreement pulls strength toward 0.5.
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

#takes several truth values for the same fact and returns one truth value. It's the book's §5.10.2 rule
def revise(stvs: list[tuple[float, float]], c: float = 0.0) -> tuple[float, float]:
    """PLN revision: one truth value from several pieces of evidence for one statement.
    Goertzel et al., Probabilistic Logic Networks (Springer 2008), §5.10.2 p.116, doi:10.1007/978-0-387-76872-4
    draft PDF: https://people.csail.mit.edu/zucker/PLN_BOOK_6_27_08.pdf (PDF page 120)

    The book, for evidence (s1, n1) and (s2, n2), n = evidence count:
      Step 2  weights     w1 = n1/(n1+n2),  w2 = n2/(n1+n2)
      Step 3  strength    s = w1·s1 + w2·s2
      Step 4  count       n = n1 + n2 − c·min(n1, n2)
                          c = overlap, as in the book: 0 = separate evidence, 1 = the same evidence
    An STV holds a confidence, not a count, so two steps convert (PLN: confidence = n/(n+k), k = 1):
      Step 1  count       n = conf/(1 − conf)
      Step 5  confidence  conf = n/(n + 1)
    More than two inputs: w_i = n_i/Σn, and n = Σn − c·(Σn − max n), the same rule for two."""
    #conf = n/n+1
    # this is simply n=conf/(1-conf) for each evidence piece, use 0.9999 becasue if confidence is 1, n=conf/(1-conf) can't devide by zero
    counts = [min(conf, 0.9999) / (1.0 - min(conf, 0.9999)) for _, conf in stvs]  #       # 1  (conf 1 = infinite count)
    total = sum(counts)
    if total == 0:
        return sum(s for s, _ in stvs) / len(stvs), 0.0
    s = sum(n / total * s for n, (s, _) in zip(counts, stvs))                      # 2, 3
    n = total - c * (total - max(counts))                                    # 4
    return min(1.0, s), n / (n + 1.0)                                              # 5


#one paper repeats a fact,S
def merge_repeats(facts: list[Fact]) -> list[Fact]:
    """One Fact per name: truth values revised, polarities and scopes joined, the latest lines kept."""
    #step 1 : group facts by name
    groups: dict[str, list[Fact]] = {}
    for f in facts:
        #give me the list for this name
        groups.setdefault(f.name, []).append(f)
    merged = []
    #step2 : handle each group of facts with the same name
    for same in groups.values():
        #Step 3: combine the truth values (same stance: one paper's evidence once; opposite: revised)
        pol = lambda f: '±' if len(f.polarity) == 2 else next(iter(f.polarity))
        stv = combined([(pol(f), f.strength, f.confidence) for f in same])
        #Step 4: combine the scopes and polarities
        scope: dict[str, set] = {}
        for f in same:
            for k, v in f.scope.items():
                scope.setdefault(k, set()).update(v)
        #step 5 build the merged fact
        merged.append(replace(same[0], strength=round(stv[0], 3), confidence=round(stv[1], 3), scope=scope,
                              polarity=set().union(*(f.polarity for f in same)), meta=same[-1].meta))
    return merged

#two papers agree,
def combined(stated: list[tuple]) -> tuple[float, float]:
    """One truth value from (polarity, strength, confidence) statements of a fact.
    Same stance: c = 1 (overlap). Each statement's confidence already counts every paper on that side (DB N/(N+1)),
    so they share their evidence: count = the largest, strength = count-weighted mean.
    Opposite stances: c = 0. Different papers, separate evidence."""
    sides: dict = {}
    for pol, s, conf in stated:
        sides.setdefault(pol, []).append((s, conf))
    return revise([revise(g, c=1.0) for g in sides.values()], c=0.0)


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
        s, conf = combined([x[1:] for x in self._stated[fact.name]])
        if (round(s, 3), round(conf, 3)) == (known.strength, known.confidence):
            return ''
        known.strength, known.confidence = round(s, 3), round(conf, 3)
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
