"""Optional disk cache for pure, expensive calls (text extraction, embedding).

Off unless ONCALL_CACHE_DIR is set; the harness and eval set it so that dozens of pipeline
runs on the same corpus do not re-extract and re-embed identical inputs. Keys hash every
input that can change the output, so a changed page, option, model or text is a miss.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
from pathlib import Path

_lock = threading.Lock()
_conns: dict[str, sqlite3.Connection] = {}


def _conn() -> sqlite3.Connection | None:
    root = os.environ.get("ONCALL_CACHE_DIR")
    if not root:
        return None
    path = str(Path(root) / "cache.sqlite")
    with _lock:
        if path not in _conns:
            Path(root).mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(path, timeout=60, check_same_thread=False)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("CREATE TABLE IF NOT EXISTS kv (ns TEXT, key TEXT, value BLOB, PRIMARY KEY (ns, key))")
            _conns[path] = con
        return _conns[path]


def key(*parts: bytes | str) -> str:
    h = hashlib.sha256()
    for p in parts:
        b = p.encode("utf-8") if isinstance(p, str) else p
        h.update(len(b).to_bytes(8, "little") + b)
    return h.hexdigest()


def get(ns: str, k: str) -> bytes | None:
    con = _conn()
    if con is None:
        return None
    with _lock:
        row = con.execute("SELECT value FROM kv WHERE ns = ? AND key = ?", (ns, k)).fetchone()
    return row[0] if row else None


def put(ns: str, k: str, value: bytes) -> None:
    con = _conn()
    if con is None:
        return
    with _lock:
        con.execute("INSERT OR REPLACE INTO kv VALUES (?, ?, ?)", (ns, k, value))
        con.commit()


def enabled() -> bool:
    return bool(os.environ.get("ONCALL_CACHE_DIR"))


_digests: dict[str, str] = {}


def source_digest(module_file: str) -> str:
    """Hash of the source file holding a cached function, so editing that code is a cache miss."""
    if module_file not in _digests:
        _digests[module_file] = hashlib.sha256(Path(module_file).read_bytes()).hexdigest()
    return _digests[module_file]
