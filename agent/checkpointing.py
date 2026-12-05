"""
Persistent LangGraph checkpointing (Week 3).

Backends (CHECKPOINTER env var):
  postgres : langgraph PostgresSaver on the project's PostgreSQL (tables checkpoints*, created by setup())
  sqlite   : SqliteSaver file (dev / tests / USE_SQLITE=1)
  memory   : MemorySaver (volatile)
  auto     : postgres unless USE_SQLITE=1; falls back to sqlite, then memory, if the backend is unreachable.
A checkpoint is written after every node, so a crashed or interrupted run (human approval gate) can be resumed
with the same thread_id.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Tuple

from langgraph.checkpoint.memory import MemorySaver

log = logging.getLogger("tunisovereign.checkpoint")
_lock = threading.Lock()
_cache: dict = {}


def _pg_uri() -> str:
    return os.getenv("DATABASE_URL") or (
        "postgresql://{u}:{p}@{h}:{port}/{db}".format(
            u=os.getenv("POSTGRES_USER", "postgres"), p=os.getenv("POSTGRES_PASSWORD", "postgres"),
            h=os.getenv("POSTGRES_HOST", "localhost"), port=os.getenv("POSTGRES_PORT", "5432"),
            db=os.getenv("POSTGRES_DB", "tunisovereign_db")))


def _postgres():
    import psycopg
    from psycopg.rows import dict_row
    from langgraph.checkpoint.postgres import PostgresSaver
    conn = psycopg.connect(_pg_uri(), autocommit=True, prepare_threshold=0, row_factory=dict_row, connect_timeout=4)
    saver = PostgresSaver(conn)
    saver.setup()
    return saver


def _sqlite():
    from langgraph.checkpoint.sqlite import SqliteSaver
    path = os.getenv("AGENT_CHECKPOINT_DB") or str(Path(__file__).resolve().parent.parent / "backend" / "agent_checkpoints.sqlite3")
    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


def get_checkpointer(backend: str | None = None) -> Tuple[object, str]:
    """Return (saver, label). Cached per backend so connections are reused."""
    want = (backend or os.getenv("CHECKPOINTER", "auto")).lower()
    if want == "auto":
        want = "sqlite" if os.getenv("USE_SQLITE") == "1" else "postgres"
    with _lock:
        if want in _cache:
            return _cache[want]
        order = {"postgres": ["postgres", "sqlite", "memory"], "sqlite": ["sqlite", "memory"],
                 "memory": ["memory"]}.get(want, ["memory"])
        for kind in order:
            try:
                saver = {"postgres": _postgres, "sqlite": _sqlite, "memory": MemorySaver}[kind]()
                if kind != want:
                    log.warning("Checkpointer %s unavailable -> using %s", want, kind)
                _cache[want] = (saver, kind)
                return _cache[want]
            except Exception as exc:
                log.warning("Checkpointer %s failed: %s", kind, exc)
        raise RuntimeError("no checkpointer available")  # unreachable: memory never fails


def reset_cache() -> None:
    with _lock:
        _cache.clear()
