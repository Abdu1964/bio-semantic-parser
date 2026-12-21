"""Inference rules learned from the facts (path rule mining): a pattern of relations that the knowledge graph
keeps closing becomes a rule. Strength is how often it closes, confidence n/(n+1) over the cases seen — the same
evidence formula as each fact's. Nothing is listed: the rules change as papers are added.

A case counts only when the conclusion's subject has some fact of that relation (PCA, the partial completeness
assumption): a paper that names a gene's targets is taken to name them all, while for a gene with no known target
a missing R(a, c) is unknown, not a miss — so rules are not underrated where the graph is simply silent.

Counting, not listing: closed paths are found from each fact's two ends through an index, and paths are counted
per start entity, so the cost grows with the number of facts, not with paths through hub entities.

Sources:
  strength k/n (PCA) PCA confidence: AMIE, Galárraga et al., WWW 2013
  confidence n/(n+1) PLN c = n/(n+k), k=1: Goertzel et al., Probabilistic Logic Networks, 2008; NARS, Wang 2013
  head coverage      AMIE
  lift               "interest": Brin et al., SIGMOD 1997
  Wilson lower bound Wilson, JASA 1927

Limits:
  PCA trusts a subject's R facts to be complete once one is known; a partly reported subject overrates the rule.
  k=1 makes confidence rise fast (5 cases → 0.83).
  Thresholds are hand-set defaults, not tuned.
  Each case counts 1, not weighted by its facts' strength."""
import math
from collections import Counter, defaultdict


def lower_bound(k: int, n: int, z: float = 1.96) -> float:
    """Wilson 95% lower bound of k/n: what the rate is at least, given how many cases back it."""
    if not n:
        return 0.0
    p = k / n
    return (p + z * z / (2 * n) - z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n)


def mine_rules(facts: list[tuple[str, str, str]], min_support: int = 2, min_coverage: float = 0.01,
               min_lift: float = 2.0, min_strength: float = 0.1) -> list[dict]:
    """Rules from (predicate, subject, object) facts: P(a,b) → R(a,b), P(a,b) → R(b,a), and
    P(a,b) ∧ Q(b,c) → R(a,c). A rule is kept when its conclusion holds in at least min_support cases, those explain
    at least min_coverage of R's facts (head coverage, as in AMIE), the 95% lower bound of its rate is at least
    min_strength, and that bound is min_lift times above how often R holds between connected entities anyway —
    coincidences and rates resting on few cases fail one of these."""
    #1. Build lookup tables (L43–54)
    pairs = defaultdict(set)                                   # R → {(a, b)}
    between = defaultdict(set)                                 # (a, b) → relations from a to b
    outs, ins = defaultdict(set), defaultdict(set)             # a → entities it points to / c → entities pointing to c
    q_out = defaultdict(Counter)                               # b → facts per relation starting at b
    for p, s, o in facts:
        if s == o or (s, o) in pairs[p]:
            continue
        pairs[p].add((s, o))
        between[(s, o)].add(p)
        outs[s].add(o)
        ins[o].add(s)
        q_out[s][p] += 1
    #all indices are now populated for fast lookup of facts and relations
    #compute base rates for each relation R, i.e., how often R holds between any pair of entities
    base = {R: len(rs) / (len(between) or 1) for R, rs in pairs.items()}   # how often R holds anyway
    rules = []

    #helper function to add a mined rule if it passes thresholds
    #decides whether each candidate deserves to be kept.
    def rule(name, body, head, k, n):
        """Keeps body → head if it passes support, coverage, Wilson bound and lift; atoms are (relation, x, y)."""
        R, x, y = head
        if k < min_support or k < min_coverage * len(pairs[R]) or not n \
                or lower_bound(k, n) < max(min_strength, min_lift * base[R]):
            return
        premises = " ".join(f"({r} ${a} ${b})" for r, a, b in body)
        meaning = " ∧ ".join(f"{r}({a}, {b})" for r, a, b in body) + f" → {R}({x}, {y})"
        rules.append({'name': name, 'text': f"(Implication (And {premises}) ({R} ${x} ${y}))",
                      'stv': f"(STV {k / n:.4f} {n / (n + 1):.4f})",
                      'meaning': f"{meaning} — learned: holds in {k} of {n} cases"})

    subjects = {R: {s for s, _ in rs} for R, rs in pairs.items()}   # entities with at least one R fact (PCA)

    for P, ps in pairs.items():                                # one premise: same pair or reversed
        same = Counter(R for s, o in ps for R in between[(s, o)] - {P})
        back = Counter(R for s, o in ps for R in between.get((o, s), ()))
        for R, k in same.items():                              # cases: P pairs whose a has some R fact
            n = sum(1 for s, _ in ps if s in subjects[R])
            rule(f"mined_{P}_{R}", [(P, 'a', 'b')], (R, 'a', 'b'), k, n)
        for R, k in back.items():                              # cases: P pairs whose b has some R fact
            n = sum(1 for _, o in ps if o in subjects[R])
            rule(f"mined_{P}_{R}_reversed", [(P, 'a', 'b')], (R, 'b', 'a'), k, n)

    # closed paths: P(a,b) ∧ Q(b,c) with an R(a,c) fact; outs[a] & ins[c] walks the smaller side, so hubs stay cheap
    closed = Counter((P, Q, R) for (a, c), heads in between.items() for b in outs[a] & ins[c]
                     for P in between[(a, b)] for Q in between[(b, c)] for R in heads)
    # paths per start entity, only for the (P, Q) pairs that close: from a, each P(a,b) and each Q fact from b
    # other than one back to a
    wanted = {(P, Q) for P, Q, _ in closed}
    starts = defaultdict(Counter)                              # a → (P, Q) → paths starting at a
    for (a, b), ps in between.items():
        for P in ps:
            for Q, j in q_out[b].items():
                if (P, Q) in wanted:
                    starts[a][(P, Q)] += j - (Q in between.get((b, a), ()))
    for (P, Q, R), k in closed.items():                        # cases: paths whose a has some R fact
        n = sum(starts[a][(P, Q)] for a in subjects[R] if a in starts)
        rule(f"mined_{P}_{Q}_{R}", [(P, 'a', 'b'), (Q, 'b', 'c')], (R, 'a', 'c'), k, n)
    return rules
