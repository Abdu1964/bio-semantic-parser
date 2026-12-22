"""Database-lookup caches kept on disk between runs (only when LOOKUP_CACHE_PATH is set)."""
import json
import os
import sqlite3
import threading
import time

_PATH    = os.getenv("LOOKUP_CACHE_PATH", "")
_TTL     = float(os.getenv("LOOKUP_CACHE_DAYS", "30")) * 86400
_VERSION = "1"                      # bump when lookup logic changes, so old results are ignored
_lock = threading.Lock()
_conn = None


def _db():
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(_PATH) or ".", exist_ok=True)
        _conn = sqlite3.connect(_PATH, check_same_thread=False, timeout=30)
        _conn.execute("CREATE TABLE IF NOT EXISTS lookups "
                      "(name TEXT, key TEXT, value TEXT, ts REAL, PRIMARY KEY (name, key))")
    return _conn


def _enc(v):
    if isinstance(v, tuple):
        return {"__t": [_enc(x) for x in v]}
    if isinstance(v, set):
        return {"__s": [_enc(x) for x in sorted(v, key=str)]}
    if isinstance(v, list):
        return [_enc(x) for x in v]
    return v


def _dec(v):
    if isinstance(v, dict) and "__t" in v:
        return tuple(_dec(x) for x in v["__t"])
    if isinstance(v, dict) and "__s" in v:
        return {_dec(x) for x in v["__s"]}
    if isinstance(v, list):
        return [_dec(x) for x in v]
    return v


class PersistentCache(dict):
    """A dict whose entries are also stored on disk and reloaded on a miss."""

    def __init__(self, name: str):
        super().__init__()
        self.name = f"{name}:v{_VERSION}"

    def _load(self, key) -> bool:
        if not _PATH:
            return False
        try:
            with _lock:
                row = _db().execute("SELECT value, ts FROM lookups WHERE name=? AND key=?",
                                    (self.name, repr(key))).fetchone()
        except Exception:
            return False
        if not row or time.time() - row[1] > _TTL:
            return False
        super().__setitem__(key, _dec(json.loads(row[0])))
        return True

    def __contains__(self, key):
        return super().__contains__(key) or self._load(key)

    def __getitem__(self, key):
        if not super().__contains__(key):
            self._load(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        return self[key] if key in self else default

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if not _PATH:
            return
        try:
            with _lock:
                _db().execute("INSERT OR REPLACE INTO lookups VALUES (?, ?, ?, ?)",
                              (self.name, repr(key), json.dumps(_enc(value)), time.time()))
                _db().commit()
        except Exception:
            pass
