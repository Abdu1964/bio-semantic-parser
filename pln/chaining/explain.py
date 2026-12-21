"""How an inferred fact's truth value follows from its proof, step by step: each rule applied, its premises, and
the arithmetic. The formulas are PeTTaChainer's (pettachainer/metta/tv_formulas.metta):

    premises together (And)   strength s1 × s2; confidence from both, lower than either
    rule applied (modus ponens) strength = rule strength × premise strength; confidence from the premise's
                              evidence and the rule's, by second-order uncertainty propagation

Confidence is evidence: c = n/(n+1), n ≈ papers (one paper 0.5, two 0.667); here n = c/(1−c) is shown with it."""
import re

_K = 800.0                                            # PeTTaChainer's evidence scale (count = 800·c/(1−c))


def _clip(s: float) -> float:
    return max(1e-6, min(1 - 1e-6, s))


def _var(s: float, c: float) -> float:
    count = c * _K / (1 - min(c, 0.9999))
    return _clip(s) * (1 - _clip(s)) / (count + 1)


def _conf(s: float, var: float) -> float:
    if var <= 0:
        return 0.9999
    top = _clip(s) * (1 - _clip(s))
    n = top / min(var, top) - 1
    return max(1e-6, n / (n + _K))


def and_tv(a: tuple, b: tuple) -> tuple[float, float]:
    """Both premises hold: PeTTaChainer's AndFormula."""
    (s1, c1), (s2, c2) = a, b
    s = s1 * s2
    if c1 <= 0 or c2 <= 0:
        return s, 0.0
    v1, v2 = _var(s1, c1), _var(s2, c2)
    return s, _conf(s, v1 * v2 + v1 * s2 * s2 + s1 * s1 * v2)


def mp_tv(premise: tuple, rule: tuple) -> tuple[float, float]:
    """A rule applied to its premise(s): PeTTaChainer's modus ponens; a rule's 'otherwise' branch is (0, 1)."""
    (a_s, a_c), (r_s, r_c) = premise, rule
    va, vna, vz = _var(r_s, r_c), _var(0.0, 1.0), _var(a_s, a_c)
    s = r_s * a_s
    var = a_s * a_s * va + (1 - a_s) ** 2 * vna + r_s * r_s * vz + vz * (va + vna)
    return s, _conf(s, var)


def evidence(c: float) -> float:
    """Confidence as papers' worth of evidence: n in c = n/(n+1)."""
    return c / (1 - c) if c < 1 else float('inf')


def _proof_parts(proof: str):
    from pln.chaining.forward_chainer import _proof_parts
    return _proof_parts(proof)


def _split(s: str) -> list[str]:
    from pln.bridge.metta_reader import split_top_level
    return split_top_level(s)


def _shape(rule_text: str):
    """Premise patterns and conclusion pattern of '(Implication (And (P $a $b) …) (R $x $y))'."""
    pats = re.findall(r'\((\w+) \$(\w+) \$(\w+)\)', rule_text)
    return pats[:-1], pats[-1] if pats else None


def steps(proof: str, fact, rule) -> list[dict]:
    """The proof's steps, premises first. fact(name) → (triple, (s, c), note) for a stated fact or None;
    rule(name) → (text, (s, c), meaning). A triple is (relation, subject, object)."""
    out: list[dict] = []

    def walk(p: str):
        stated = fact(p)
        if stated:
            return stated[0], stated[1]
        if p.startswith('(merge/revision '):                # several proofs of one statement merged: their steps
            got = [walk(x) for x in _split(p[1:-1])[1:]]      # are shown; the merged value is PeTTaChainer's
            return next((t for t, _ in got if t), None), None
        parts = _proof_parts(p)
        if not parts:
            return None, None
        name, premises = parts
        text, rtv, meaning = rule(name)
        got = [walk(x) for x in premises]
        if any(t is None for t, _ in got):
            return None, None
        tvs = [tv for _, tv in got]
        if any(tv is None for tv in tvs):
            both = s = c = None
        else:
            both = tvs[0]
            for tv in tvs[1:]:
                both = and_tv(both, tv)
            s, c = mp_tv(both, rtv)
        pats, head = _shape(text)
        bind = {}
        for (rel, x, y), (t, _) in zip(pats, got):
            bind[x], bind[y] = t[1], t[2]
        result = (head[0], bind.get(head[1], '?'), bind.get(head[2], '?')) if head else ('?', '?', '?')
        step = {'rule': name, 'meaning': meaning, 'rule_stv': list(rtv),
                'premises': [{'triple': list(t), 'stv': list(tv) if tv else None, 'stated': bool(fact(x)),
                              'note': fact(x)[2] if fact(x) else ''} for x, (t, tv) in zip(premises, got)],
                'result': list(result), 'stv': [s, c] if s is not None else None}
        out.append(step)
        if s is None:                                     # rests on merged proofs: no arithmetic of its own
            return result, None
        if len(tvs) > 1:
            step['both'] = list(both)
            step['both_calc'] = (f"strength {' × '.join(f'{x[0]:.3f}' for x in tvs)} = {both[0]:.3f}; "
                                 f"confidence {both[1]:.3f}: both must hold, so less evidence than either")
        ps, pc = both
        step['strength_calc'] = f"{rtv[0]:.3f} (rule) × {ps:.3f} (premise{'s' if len(tvs) > 1 else ''}) = {s:.3f}"
        step['confidence_calc'] = (
            f"{c:.3f} = the premise's {pc:.3f} (evidence n = {evidence(pc):.2f}): "
            f"a rule true by definition passes its premise's evidence on" if rtv[1] >= 0.9999 else
            f"{c:.3f} (n = {evidence(c):.2f}) from the premise's {pc:.3f} (n = {evidence(pc):.2f}) and the rule's "
            f"{rtv[1]:.3f}, by PLN's uncertainty propagation")
        return result, (s, c)

    walk(proof)
    return out
