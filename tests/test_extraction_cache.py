"""Layer 6 keeps complete answers and reuses them for the same request."""
import types

from src.extraction import extractor as E


def _reply(content, finish="stop"):
    msg = types.SimpleNamespace(content=content)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg, finish_reason=finish)])


def test_complete_answer_is_kept_and_reused(monkeypatch):
    store, calls = {}, []
    monkeypatch.setattr(E, "_cache_key", lambda kw: str(kw["messages"]))
    monkeypatch.setattr(E, "_cache", lambda k, a=None: store.setdefault(k, a) if a is not None else store.get(k))
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(
        create=lambda **kw: calls.append(1) or _reply('{"relations": []}'))))
    monkeypatch.setattr(E, "_client", lambda url="": client)
    msgs = [{"role": "user", "content": "x"}]
    assert E._kept(msgs) is None
    E._completion(msgs)
    assert E._kept(msgs).choices[0].message.content == '{"relations": []}' and len(calls) == 1


def test_cut_off_answer_is_not_kept(monkeypatch):
    store = {}
    monkeypatch.setattr(E, "_cache_key", lambda kw: "k")
    monkeypatch.setattr(E, "_cache", lambda k, a=None: store.setdefault(k, a) if a is not None else store.get(k))
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(
        create=lambda **kw: _reply('{"relations": [', "length"))))
    monkeypatch.setattr(E, "_client", lambda url="": client)
    E._completion([{"role": "user", "content": "y"}])
    assert E._kept([{"role": "user", "content": "y"}]) is None


def test_prompt_differs_only_in_its_last_part():
    import os
    a, b = E._system_prompt(frozenset()), E._system_prompt(frozenset({next(iter(E.TAXONOMY)).value}))
    assert a != b and len(os.path.commonprefix([a, b])) >= a.index("RELATION TYPES")
