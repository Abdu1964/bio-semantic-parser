"""PLN revision: one truth value from two independent pieces of evidence for the same statement."""


def revise(stv1: tuple[float, float], stv2: tuple[float, float]) -> tuple[float, float]:
    """PLN revision (PLN Book p.116): w = c/(1-c) per input; f = Σw·f / Σw; c = Σw / (Σw + 1)."""
    s1, c1 = stv1
    s2, c2 = stv2

    # Guard against confidence=1.0 (infinite weight)
    c1 = min(c1, 0.9999)
    c2 = min(c2, 0.9999)

    w1 = c1 / (1.0 - c1)
    w2 = c2 / (1.0 - c2)
    w  = w1 + w2
    s  = (w1 * s1 + w2 * s2) / w
    c  = w / (w + 1.0)
    # Confidence should be at least as high as either input
    c = max(c, max(c1, c2))
    return min(1.0, s), min(1.0, c)
