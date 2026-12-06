"""Scope of a fact for PLN: the organism a rule may not mix, and the weight of indirect evidence.

A rule's premises must come from organisms in one lineage: a rat fact and a human fact do not chain, a mammal
fact chains with either, and a fact with no organism stated chains with any. Lineages come from NCBI Taxonomy
(the pipeline's local copy first)."""
from functools import lru_cache


def _taxon_id(species: str) -> str:
    from src.postextraction.entity_normalization import _local_taxon, _ncbi_taxon_search
    return _local_taxon(species) or ((_ncbi_taxon_search(species) or ("", "", ""))[0].split(":")[-1])


@lru_cache(maxsize=None)
def _taxon(species: str) -> tuple[str, frozenset]:
    """(taxon ID, IDs of it and its ancestors); ('', ∅) when the name is no known organism."""
    from src.postextraction.entity_normalization import _lineage
    try:
        own = _taxon_id(species)
        return (own, frozenset(_lineage(species))) if own else ("", frozenset())
    except Exception:
        return "", frozenset()


@lru_cache(maxsize=None)
def species_compatible(a: str, b: str) -> bool:
    """Whether facts stated for organisms a and b may be combined: one lies in the other's lineage. An
    organism that cannot be resolved is not a conflict."""
    if not a or not b or a.lower() == b.lower():
        return True
    (ta, la), (tb, lb) = _taxon(a), _taxon(b)
    return not ta or not tb or ta in lb or tb in la


def types_fit(relation: str, subject_type: str, object_type: str) -> bool:
    """Whether the entities' types fit the relation's Biolink domain and range ('expressed_in' needs a gene or
    gene product subject and an anatomical object). An unknown type, relation or schema is no conflict."""
    try:
        from src.schema.biolink_generated import ANCESTORS, DOMAIN_RANGE, ENTITY_CLASS
    except ImportError:
        return True
    domain, range_ = DOMAIN_RANGE.get(relation, ("", ""))

    def fits(etype: str, required: str) -> bool:
        cls = ENTITY_CLASS.get(str(etype or "").upper())
        return not required or not cls or required in ANCESTORS.get(cls, [cls])
    return fits(subject_type, domain) and fits(object_type, range_)


def discount(confidence: float, weight: float) -> float:
    """Confidence when each source counts as `weight` of one: PLN's evidence count n = c/(1−c) is scaled
    by the weight and turned back into a confidence."""
    if weight >= 1.0:
        return confidence
    c = min(confidence, 0.9999)
    n = c / (1.0 - c) * weight
    return n / (n + 1.0)
