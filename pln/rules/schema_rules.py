"""Stage 3a of PLN: rules true by the schema's definition, as MeTTa rules PeTTaChainer runs, each (STV 1.0 1.0).

Read from src/schema/biolink_generated.py, so a schema update changes the rules; nothing is listed here.

    Parent (Biolink)       (PartOf $a $b)                          → (Overlaps $a $b)
    Symmetric (Biolink)    (Overlaps $a $b)                        → (Overlaps $b $a)
    Transitive (RO)        (PartOf $a $b) ∧ (PartOf $b $c)         → (PartOf $a $c)
    Property chain (RO)    (Catalyzes $a $b) ∧ (PartOf $b $c)      → (ActivelyInvolvedIn $a $c)

Flow of schema_rules(present)
    1. Read the schema     parents, symmetric, transitive, chains
    2. Relations in use    present = relations the facts state (from refresh_rules in pln/__init__.py), grown by
                           what rules conclude from them (BindsTo → InteractsWith) until nothing new is added
    3. Build the rules     one per parent, symmetric, transitive and chain relation in present; others never fire
    4. Truth value         every rule (STV 1.0 1.0): a conclusion is as certain as the facts it starts from
    → [{'name', 'text' (MeTTa), 'meaning' (shown in the UI), 'stv'}] → refresh_rules adds the learned rules
      (mined_rules.py) and hands both to the forward chainer
"""
#This module is responsible for generating inference rules dynamically 
# from the BioLink schema and converting them into MeTTa rules that 
# the PLN reasoning engine can execute.
from pln.bridge.metta_adapter import _pascal

DEFINITIONAL = "(STV 1.0 1.0)"          # true by the schema's definition whenever the premises hold


# present: the origional realtions comes from the triple
def schema_rules(present: set[str]) -> list[dict]:
    """Rules whose premises use a relation the facts hold (others can never fire): name, MeTTa text, meaning."""
   #1. Read the schema
    try:
        from src.schema import biolink_generated as schema
        RELATION_PARENTS, SYMMETRIC, TRANSITIVE = schema.RELATION_PARENTS, schema.SYMMETRIC, schema.TRANSITIVE
    except (ImportError, AttributeError):                 # a schema without relation semantics: no schema rules
        return []
    
    #2. Keep only the relations in use
    CHAINS = getattr(schema, "CHAINS", [])                # (P, Q, R): P(a,b) ∧ Q(b,c) → R(a,c), from RO
    present, grew = set(present), True               # relations other rules conclude count too: BindsTo facts
    while grew:                                      # give InteractsWith, so its symmetry rule is needed
        grew = False
        concluded = [p for rel, parents in RELATION_PARENTS.items() if _pascal(rel) in present for p in parents] + \
                    [r for p, q, r in CHAINS if _pascal(p) in present and _pascal(q) in present]
        for rel in concluded:
            if _pascal(rel) not in present:
                present.add(_pascal(rel))
                grew = True
    rules = []
    for rel, parents in RELATION_PARENTS.items():
        # For each relation, generate rules for its parent relations (is-a hierarchy)
        #Its responsibility is to convert relation names into the naming convention used in Metta
        r = _pascal(rel)
        if r not in present:
            continue
        for parent in parents:
            p = _pascal(parent)
            rules.append({'name': f"schema_isa_{rel}_{parent}",
                          'text': f"(Implication (And ({r} $a $b)) ({p} $a $b))",
                          'meaning': f"{rel.replace('_', ' ')} is a kind of {parent.replace('_', ' ')} (Biolink)"})
    # For each symmetric relation, generate a rule that it holds both ways
    #take the symmetric relations defined in the schema (SYMMETRIC) and 
    #check them against the relations currently present in the KG (present)
    for rel in SYMMETRIC:
        r = _pascal(rel)
        if r in present:
            rules.append({'name': f"schema_symmetric_{rel}",
                          'text': f"(Implication (And ({r} $a $b)) ({r} $b $a))",
                          'meaning': f"{rel.replace('_', ' ')} holds both ways (Biolink: symmetric)"})
    for rel in TRANSITIVE:
        r = _pascal(rel)
        if r in present:
            rules.append({'name': f"schema_transitive_{rel}",
                          'text': f"(Implication (And ({r} $a $b) ({r} $b $c)) ({r} $a $c))",
                          'meaning': f"{rel.replace('_', ' ')} chains: a→b and b→c give a→c (RO: transitive)"})
    for p, q, r in CHAINS:
        P, Q, R = _pascal(p), _pascal(q), _pascal(r)
        if P in present and Q in present:
            rules.append({'name': f"schema_chain_{p}_{q}_{r}",
                          'text': f"(Implication (And ({P} $a $b) ({Q} $b $c)) ({R} $a $c))",
                          'meaning': f"{p.replace('_', ' ')} then {q.replace('_', ' ')} gives "
                                     f"{r.replace('_', ' ')} (RO: property chain)"})
    for r in rules:
        r['stv'] = DEFINITIONAL
    return rules
