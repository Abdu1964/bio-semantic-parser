"""Reads Layer 8 MeTTa files. Text only: no IDs, truth values or atoms (those are in metta_adapter.py).

An edge file holds facts and lines about them:
    (upregulates (gene NCBI_GENE_23411) (gene NCBI_GENE_2309))              a fact
    (strength (upregulates (gene NCBI_GENE_23411) (gene NCBI_GENE_2309)) 0.9)  a line about it
A node file holds names: (name (gene NCBI_GENE_23411) "SIRT1"), (synonyms (gene …) "a;b").

    read_facts(path)   each fact with its lines             → [{'pred', 'subj', 'obj', 'meta'}]
    read_names(path)   each entity name and synonym          → (type, ID, label)
-------
1. _expressions() handles reading complete MeTTa expressions, including expressions spanning multiple lines.
2. split_top_level() handles splitting without breaking nested parentheses or quoted strings.
3. _triple() extracts the predicate, subject and object.
4. term() extracts the entity type and ID.
5. read_facts() processes edge files and attaches metadata to facts.
6. read_names() processes node files and extracts entity names and synonyms
"""
import re
from pathlib import Path

# Regular expression for a valid relation name (lowercase letters, digits, underscores)
_RELATION = re.compile(r'[a-z][a-z0-9_]*')

#split on spaces, but not inside brackets or quotes
def split_top_level(s: str) -> list[str]:
    """Split on spaces outside brackets and quoted strings: 'rel (gene A) (gene B)' → 3 parts."""
    parts, depth, buf, quoted = [], 0, [], False
    for ch in s:
        if ch == '"':
            quoted = not quoted
        elif not quoted:
            depth += (ch == '(') - (ch == ')')
            if ch == ' ' and depth == 0:
                if ''.join(buf).strip():
                    parts.append(''.join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    if ''.join(buf).strip():
        parts.append(''.join(buf).strip())
    return parts

#tracks parentheses
def _depth_change(line: str) -> int:
    """count open brackets minus close brackets on one line, ignoring brackets inside quotes"""
    depth, quoted = 0, False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        elif not quoted:
            depth += (ch == '(') - (ch == ')')
    return depth

#reads complete expressions.
#reads complete expressions from a file, handling multi-line expressions and skipping comments.
def _expressions(path: Path):
    """Complete ( … ) expressions of a file; one may span lines; comments are skipped."""
    buf, depth = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(';'):
            if buf:
                yield ' '.join(buf)
                buf, depth = [], 0
            continue
        depth += _depth_change(line)
        buf.append(line)
        if depth <= 0:
            yield ' '.join(buf)
            buf, depth = [], 0
    if buf:
        yield ' '.join(buf)

#extracts predicate, subject and object.
def _triple(expr: str) -> tuple[str, str, str] | None:
    """(relation, subject, object) of '(relation subject object)'; None for anything else."""
    if not expr.startswith('('):
        return None
    parts = split_top_level(expr[1:-1].strip()) # remove the 1st and last parentheses ,then split top-level parts
    if len(parts) < 3 or not _RELATION.fullmatch(parts[0]):
        return None
    return parts[0], parts[1], parts[2]

#extracts entity type and ID.
def term(expr: str) -> tuple[str, str]:
    """(type, ID) of '(gene NCBI_GENE_23411)'; ('', expr) for a bare symbol."""
    parts = expr.strip().strip('()').split()
    return (parts[0], parts[-1]) if len(parts) > 1 else ('', parts[-1] if parts else expr)

#edge facts reader
def read_facts(path: Path) -> list[dict]:
    """Each fact of an edge file with the lines about it in 'meta' ({'negated': 'False', 'strength': '0.9', …}).
    A line is about the fact's latest occurrence, so a finding and its negation in one file keep their own lines."""
    facts, latest = [], {}
    for expr in _expressions(path):
        t = _triple(expr)
        if not t:
            continue
        pred, subj, obj = t
        if subj.startswith('(') and _triple(subj):              # a line about a fact
            if subj in latest:
                latest[subj]['meta'][pred] = obj.strip('"')
        else:                                                   # a fact
            latest[expr] = {'pred': pred, 'subj': subj, 'obj': obj, 'meta': {}}
            facts.append(latest[expr])
    return facts

#node names reader
def read_names(path: Path):
    """read the entity names from a node file"""
    for expr in _expressions(path):
        parts = split_top_level(expr[1:-1].strip()) if expr.startswith('(') else []
        if len(parts) < 3 or parts[0] not in ('name', 'synonyms'):
            continue
        etype, eid = term(parts[1])
        if not etype:
            continue
        labels = [parts[2].strip('"')] if parts[0] == 'name' else parts[2].strip('"').split(';')
        yield from ((etype, eid, label.strip()) for label in labels if label.strip())
