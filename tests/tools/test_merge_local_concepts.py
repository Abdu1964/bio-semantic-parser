"""merge_local_concepts: KG names are the node's own; every merge needs an LLM SAME verdict."""
import sqlite3

from tools import merge_local_concepts as M


def _db(tmp_path, name, typ):
    p = tmp_path / "s.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE triples (subject_id, subject_name, subject_type, object_id, object_name, object_type)")
    con.execute("INSERT INTO triples VALUES (?,?,?,?,?,?)", ("LOCAL:p/x", name, typ, "GO:1", "b", "BIOLOGICAL_PROCESS"))
    con.commit()
    con.close()
    return str(p)


def _kg(monkeypatch, label, names, syns=""):
    node = {"id": "CL:0000160", "key": "CL:0000160", "prefix": "cl", "rank": 1, "fam": M.en._TYPE_FAMILY.get("CELL_TYPE", "concept"), "label": label,
            "type": "CELL_TYPE", "names": set(names), "evidence": [], "mentions": 1, "origin": "kg",
            "rec": {"id": "CL:0000160", "synonyms": syns}, "definition": "", "xrefs": set()}
    monkeypatch.setattr(M.aa, "_kg_concepts", lambda: {"CL:0000160": node})
    monkeypatch.setattr(M.ca, "_lookup", lambda cid: (set(), "def"))
    monkeypatch.setattr(M.ca, "_semantic_candidates", lambda *a, **k: [])
    monkeypatch.setattr(M.en, "_verified_candidate", lambda *a, **k: None)


def test_name_papers_attached_is_ignored(tmp_path, monkeypatch):
    _kg(monkeypatch, "goblet cell", {"goblet cell", "eroded cells"})
    monkeypatch.setattr(M.ca, "_verify", lambda a, b: {"relation": "SAME"})
    assert M.plan([_db(tmp_path, "eroded cells", "CELL_TYPE")]) == {}


def test_same_name_needs_llm_same(tmp_path, monkeypatch):
    _kg(monkeypatch, "goblet cell", {"goblet cell"})
    db = _db(tmp_path, "goblet cells", "CELL_TYPE")
    monkeypatch.setattr(M.ca, "_verify", lambda a, b: {"relation": "NARROWER"})
    assert M.plan([db]) == {}
    monkeypatch.setattr(M.ca, "_verify", lambda a, b: {"relation": "SAME"})
    assert M.plan([db])["LOCAL:p/x"]["id"] == "CL:0000160"


def test_merged_page_keeps_one_node_per_id(tmp_path):
    page = tmp_path / "graph.html"
    page.write_text('const NODES_DATA = [{"id": "LOCAL:p/a"}, {"id": "LOCAL:p/b"}];\nconst X = 1;\n')
    M._rewrite_files(str(tmp_path), {"LOCAL:p/a": {"id": "LOCAL:p/b"}})
    assert page.read_text().count('"LOCAL:p/b"') == 1
