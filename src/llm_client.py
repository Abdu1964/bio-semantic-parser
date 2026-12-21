"""Shared LLM client — OpenAI-compatible, wall-clock timeout, global concurrency cap.

Answers to temperature-0 requests are kept by request (model, messages, max_tokens, format) in LLM_CACHE_PATH:
the same request gets the same answer without a call, so a re-run of a paper calls the LLM only for what changed.
LLM_CACHE=false turns this off; deleting the file starts over."""
import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import types
from pathlib import Path

import httpx
from openai import OpenAI


# ── Config ───────────────────────────────────────────────────────────────────
BASE_URL     = os.getenv("LLM_BASE_URL",    "http://localhost:11434/v1")
API_KEY      = os.getenv("LLM_API_KEY",     "ollama")
MODEL        = os.getenv("LLM_MODEL",       "gemma2:27b")
TEMPERATURE  = float(os.getenv("LLM_TEMPERATURE",  "0.0"))
MAX_TOKENS   = int(os.getenv("LLM_OUTPUT_TOKENS",  "2048"))
WALL_TIMEOUT = int(os.getenv("LLM_WALL_TIMEOUT",   "300"))

_GLOBAL_CONCURRENCY = int(os.getenv("LLM_GLOBAL_CONCURRENCY", "4"))     # slots per server
# More servers of the same model (same key), comma-separated: each has its own slots and its own submit gap.
SERVERS = [BASE_URL] + [u.strip() for u in os.getenv("LLM_EXTRA_BASE_URLS", "").split(",") if u.strip()]
_busy   = {u: 0 for u in SERVERS}                    # requests in flight per server
_last   = {u: 0.0 for u in SERVERS}                  # last submit time per server
_slots  = threading.Condition()


@contextlib.contextmanager
def llm_slot():
    """A request slot on the least busy server, LLM_GLOBAL_CONCURRENCY per server; yields that server's URL."""
    with _slots:
        _slots.wait_for(lambda: min(_busy.values()) < _GLOBAL_CONCURRENCY)
        url = min(SERVERS, key=_busy.get)
        _busy[url] += 1
    try:
        yield url
    finally:
        with _slots:
            _busy[url] -= 1
            _slots.notify()


def make_client(url: str = "") -> OpenAI:
    # Fresh client per call — keepalive disabled to prevent silent stale-connection hangs.
    return OpenAI(
        api_key     = API_KEY,
        base_url    = url or BASE_URL,
        http_client = httpx.Client(
            limits  = httpx.Limits(
                max_keepalive_connections = 0,
                max_connections           = 1,
            ),
            timeout = httpx.Timeout(600.0, connect=10.0),
        ),
    )


_CACHE_ON   = os.getenv("LLM_CACHE", "true").lower() == "true"
_CACHE_PATH = Path(os.getenv("LLM_CACHE_PATH", "data/llm_cache.db"))
_cache_lock = threading.Lock()


def _cache_key(kw: dict) -> str | None:
    """Key of a request whose answer can be kept: temperature 0 only."""
    if not _CACHE_ON or kw.get("temperature") != 0 or os.getenv("PYTEST_CURRENT_TEST"):     # tests mock the LLM
        return None
    req = {k: kw.get(k) for k in ("model", "messages", "max_tokens", "response_format")}
    return hashlib.sha256(json.dumps(req, sort_keys=True, default=str).encode()).hexdigest()


def _cache(key: str, answer: str | None = None) -> str | None:
    """The kept answer for key; with answer, keep it. None when there is none or the file cannot be used."""
    try:
        with _cache_lock:
            _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(_CACHE_PATH, timeout=30)
            try:
                db.execute("CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, answer TEXT)")
                if answer is not None:
                    db.execute("INSERT OR REPLACE INTO answers VALUES (?, ?)", (key, answer))
                    db.commit()
                    return answer
                row = db.execute("SELECT answer FROM answers WHERE key = ?", (key,)).fetchone()
                return row[0] if row else None
            finally:
                db.close()
    except sqlite3.Error:
        return None


_stats_lock = threading.Lock()
_stats = {"calls": 0, "cached": 0, "wait": 0.0, "busy": 0.0}   # wait = slot + submit gap + completion delay


def _count(**add) -> None:
    with _stats_lock:
        for k, v in add.items():
            _stats[k] += v


def llm_stats() -> dict:
    """Totals since start, all runs together: LLM calls, cache hits, seconds waiting on throttles, seconds in the LLM."""
    with _stats_lock:
        return dict(_stats)


def cached_create(client, **kw):
    """client.chat.completions.create(**kw), answered from the kept answers when the same request was made before."""
    key = _cache_key(kw)
    if key and (answer := _cache(key)) is not None:
        _count(cached=1)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=answer))])
    if str(getattr(client, "base_url", "")).rstrip("/") == BASE_URL.rstrip("/"):   # a pool server takes it
        with llm_slot() as url:
            t0 = time.time()
            response = (client if url == BASE_URL else client.with_options(base_url=url)).chat.completions.create(**kw)
    else:
        t0 = time.time()
        response = client.chat.completions.create(**kw)
    _count(calls=1, busy=time.time() - t0)
    if key and (response.choices[0].message.content or ""):
        _cache(key, response.choices[0].message.content)
    return response


_RETRY_WAIT       = int(os.getenv("LLM_RETRY_WAIT",       "60"))
_RETRY_BUDGET     = int(os.getenv("LLM_RETRY_BUDGET",     "5"))
# Stagger completions to prevent burst arrivals that trigger vLLM scheduler freeze.
_COMPLETION_DELAY = float(os.getenv("LLM_COMPLETION_DELAY", "2"))

# Minimum gap between submissions to one server — prevents burst re-submissions that cause Running:0 Waiting:N freeze.
_submit_lock      = {u: threading.Lock() for u in SERVERS}
_SUBMIT_INTERVAL  = float(os.getenv("LLM_SUBMIT_INTERVAL", "2.0"))


def call_llm(
    messages:     list,
    model:        str  = "",
    temperature:  float = None,
    max_tokens:   int   = None,
    wall_timeout: int   = None,
    json_mode:    bool  = True,
) -> str:
    import time as _time

    _model        = model        or MODEL
    _temperature  = temperature  if temperature  is not None else TEMPERATURE
    _max_tokens   = max_tokens   if max_tokens   is not None else MAX_TOKENS
    _wall_timeout = wall_timeout if wall_timeout is not None else WALL_TIMEOUT

    kwargs: dict = dict(
        model       = _model,
        messages    = messages,
        temperature = _temperature,
        max_tokens  = _max_tokens,
    )
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    key = _cache_key(kwargs)
    if key and (answer := _cache(key)) is not None:
        _count(cached=1)
        return answer

    for attempt in range(_RETRY_BUDGET + 1):
        # Single throttle point for all users/layers: a slot on the least busy server.
        t_wait = time.time()
        slot   = llm_slot()
        url    = slot.__enter__()
        held   = True
        client = make_client(url)

        def _call(kw=kwargs, _client=client):
            kw = {**kw, "messages": messages}
            return _client.chat.completions.create(**kw)

        # Enforce minimum gap between submissions to this server to prevent the vLLM scheduler freeze.
        with _submit_lock[url]:
            gap = _SUBMIT_INTERVAL - (time.time() - _last[url])
            if gap > 0:
                time.sleep(gap)
            _last[url] = time.time()
        t_call = time.time()
        pool   = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = pool.submit(_call)
        try:
            response = future.result(timeout=_wall_timeout)
            _count(calls=1, busy=time.time() - t_call, wait=t_call - t_wait + max(_COMPLETION_DELAY, 0))
            slot.__exit__(None, None, None)          # the slot is free during the delay; the submit gap still spaces requests
            held = False
            if _COMPLETION_DELAY > 0:
                _time.sleep(_COMPLETION_DELAY)
            answer = response.choices[0].message.content or ""
            if key and answer and (not json_mode or _is_json(answer)):     # a cut-off answer is asked again
                _cache(key, answer)
            return answer
        except concurrent.futures.TimeoutError:
            # Best-effort cancellation; the underlying request may still be in flight.
            future.cancel()
            if attempt < _RETRY_BUDGET:
                print(
                    f"[llm_client] vLLM timeout (attempt {attempt+1}/{_RETRY_BUDGET+1}). "
                    f"Waiting {_RETRY_WAIT}s then retrying — restart vLLM if stuck.",
                    flush=True,
                )
                _time.sleep(_RETRY_WAIT)
                continue
            raise TimeoutError(
                f"LLM did not respond within {_wall_timeout}s after {_RETRY_BUDGET+1} attempts"
            )
        finally:
            try:
                client.close()
            except Exception:
                pass
            pool.shutdown(wait=False, cancel_futures=True)
            if held:
                slot.__exit__(None, None, None)


def _is_json(raw: str) -> bool:
    try:
        parse_json(raw)
        return True
    except (ValueError, TypeError):
        return False


def parse_json(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```\s*$",        "", raw)
    return json.loads(raw.strip())


def check_server() -> None:
    server_root = BASE_URL.rstrip("/").removesuffix("v1").rstrip("/")
    try:
        httpx.get(f"{server_root}/health", timeout=8.0)
        return
    except Exception:
        pass
    try:
        httpx.get(f"{server_root}/v1/models",
                  headers={"Authorization": f"Bearer {API_KEY}"}, timeout=8.0)
    except Exception as e:
        raise ConnectionError(f"LLM server unreachable at {BASE_URL} — {e}")
