from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .config import ROOT, app_config

_LOCK = threading.RLock()
_CONNECTION: Any = None


class PostgresConnection:
    """Thin adapter keeping the repository's ?-placeholder SQL portable."""

    backend = "postgres"

    def __init__(self, url: str):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("psycopg is required for DETECTIVE_DATABASE_URL") from exc
        self._conn = psycopg.connect(url, row_factory=dict_row)

    @staticmethod
    def _translate(sql: str) -> str:
        return sql.replace("?", "%s")

    def execute(self, sql: str, params: tuple | list = ()):
        return self._conn.execute(self._translate(sql), params)

    def executescript(self, script: str) -> None:
        translated = script.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
        translated = translated.replace("BLOB", "BYTEA")
        for statement in translated.split(";"):
            if statement.strip():
                self._conn.execute(statement)

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _db_path() -> Path:
    configured = app_config().get("storage", {}).get("sqlite_path", "storage/detective.db")
    p = Path(configured)
    return p if p.is_absolute() else ROOT / p


def database_url() -> str:
    return (os.getenv("DETECTIVE_DATABASE_URL", "")
            or app_config().get("storage", {}).get("database_url", ""))


def backend_name() -> str:
    return "postgres" if database_url().startswith(("postgres://", "postgresql://")) else "sqlite"


def connect() -> Any:
    """Return one process-wide connection; closing per write is very slow on Windows."""
    global _CONNECTION
    if _CONNECTION is None:
        url = database_url()
        if url.startswith(("postgres://", "postgresql://")):
            _CONNECTION = PostgresConnection(url)
        else:
            _db_path().parent.mkdir(parents=True, exist_ok=True)
            _CONNECTION = sqlite3.connect(_db_path(), timeout=30, check_same_thread=False)
            _CONNECTION.row_factory = sqlite3.Row
            _CONNECTION.execute("PRAGMA foreign_keys = ON")
            _CONNECTION.execute("PRAGMA busy_timeout = 30000")
            _CONNECTION.execute("PRAGMA journal_mode = WAL")
            _CONNECTION.execute("PRAGMA synchronous = NORMAL")
    return _CONNECTION


@contextmanager
def connection():
    with _LOCK:
        yield connect()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: str | None) -> Any:
    return json.loads(value) if value else None


SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sources_case ON sources(case_id);
CREATE TABLE IF NOT EXISTS board (
    case_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    data TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (case_id, kind, id)
);
CREATE INDEX IF NOT EXISTS idx_board_case_kind ON board(case_id, kind);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    data TEXT NOT NULL,
    status TEXT NOT NULL,
    phase TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_case ON runs(case_id);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    payload TEXT NOT NULL,
    ts TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    payload TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    format TEXT NOT NULL,
    content BLOB NOT NULL,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_case_version ON reports(case_id, version);
CREATE TABLE IF NOT EXISTS overrides (
    id TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS seat_settings (
    id TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS translations (
    cache_key TEXT PRIMARY KEY,
    source_lang TEXT NOT NULL,
    target_lang TEXT NOT NULL,
    source_text TEXT NOT NULL,
    translated_text TEXT NOT NULL,
    method TEXT NOT NULL,
    ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budget (
    case_id TEXT PRIMARY KEY,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS report_confirmations (
    case_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    actor TEXT NOT NULL,
    ts TEXT NOT NULL,
    PRIMARY KEY (case_id, version)
);
"""


def close() -> None:
    global _CONNECTION
    if _CONNECTION is not None:
        _CONNECTION.close()
        _CONNECTION = None


def init_db() -> None:
    with _LOCK, connection() as conn:
        if getattr(conn, "backend", "sqlite") == "postgres":
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        else:
            _db_path().parent.mkdir(parents=True, exist_ok=True)
            conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        conn.commit()


# ---------------------------------------------------------------------------
# cases
# ---------------------------------------------------------------------------


def put_case(case: dict) -> None:
    now = utcnow()
    with _LOCK, connection() as conn:
        conn.execute(
            """INSERT INTO cases(id,title,data,created_at,updated_at) VALUES(?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET title=excluded.title, data=excluded.data,
               updated_at=excluded.updated_at""",
            (case["id"], case.get("title", ""), _dumps(case), case.get("created_at", now), now),
        )
        conn.commit()


def get_case(case_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT data FROM cases WHERE id=?", (case_id,)).fetchone()
    return _loads(row["data"]) if row else None


def list_cases() -> list[dict]:
    with connection() as conn:
        rows = conn.execute("SELECT data FROM cases ORDER BY updated_at DESC").fetchall()
    return [_loads(r["data"]) for r in rows]


# ---------------------------------------------------------------------------
# sources
# ---------------------------------------------------------------------------


def put_source(source: dict) -> None:
    with _LOCK, connection() as conn:
        conn.execute(
            """INSERT INTO sources(id,case_id,sha256,data,created_at) VALUES(?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET sha256=excluded.sha256, data=excluded.data""",
            (
                source["id"],
                source["case_id"],
                source.get("integrity", {}).get("hash", ""),
                _dumps(source),
                source.get("obtained_at", utcnow()),
            ),
        )
        conn.commit()


def get_source(case_id: str, source_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT data FROM sources WHERE case_id=? AND id=?", (case_id, source_id)
        ).fetchone()
    return _loads(row["data"]) if row else None


def list_sources(case_id: str) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT data FROM sources WHERE case_id=? ORDER BY created_at", (case_id,)
        ).fetchall()
    return [_loads(r["data"]) for r in rows]


# ---------------------------------------------------------------------------
# generic board records
# ---------------------------------------------------------------------------


def upsert_board(case_id: str, kind: str, record: dict) -> dict:
    now = utcnow()
    with _LOCK, connection() as conn:
        row = conn.execute(
            "SELECT version,created_at FROM board WHERE case_id=? AND kind=? AND id=?",
            (case_id, kind, record["id"]),
        ).fetchone()
        version = (row["version"] + 1) if row else 1
        created_at = row["created_at"] if row else record.get("created_at", now)
        stored = {**record, "case_id": case_id, "kind": kind,
                  "version": version, "created_at": created_at, "updated_at": now}
        conn.execute(
            """INSERT INTO board(case_id,kind,id,data,version,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(case_id,kind,id) DO UPDATE SET data=excluded.data,
               version=excluded.version, updated_at=excluded.updated_at""",
            (case_id, kind, record["id"], _dumps(stored), version, created_at, now),
        )
        conn.commit()
    return stored


def get_board_record(case_id: str, kind: str, record_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT data FROM board WHERE case_id=? AND kind=? AND id=?",
            (case_id, kind, record_id),
        ).fetchone()
    return _loads(row["data"]) if row else None


def list_board(case_id: str, kind: str | None = None) -> list[dict]:
    with connection() as conn:
        if kind:
            rows = conn.execute(
                "SELECT data FROM board WHERE case_id=? AND kind=? ORDER BY created_at,id",
                (case_id, kind),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT data FROM board WHERE case_id=? ORDER BY kind,created_at,id",
                (case_id,),
            ).fetchall()
    return [_loads(r["data"]) for r in rows]


def delete_board_kind(case_id: str, kind: str) -> None:
    with _LOCK, connection() as conn:
        conn.execute("DELETE FROM board WHERE case_id=? AND kind=?", (case_id, kind))
        conn.commit()


# ---------------------------------------------------------------------------
# runs and events
# ---------------------------------------------------------------------------


def put_run(run: dict) -> None:
    now = utcnow()
    with _LOCK, connection() as conn:
        conn.execute(
            """INSERT INTO runs(id,case_id,data,status,phase,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET data=excluded.data,status=excluded.status,
               phase=excluded.phase,updated_at=excluded.updated_at""",
            (
                run["id"], run["case_id"], _dumps(run), run["status"], run["phase"],
                run.get("created_at", now), now,
            ),
        )
        conn.commit()


def get_run(run_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
    return _loads(row["data"]) if row else None


def list_runs(case_id: str) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT data FROM runs WHERE case_id=? ORDER BY created_at DESC", (case_id,)
        ).fetchall()
    return [_loads(r["data"]) for r in rows]


def append_event(run_id: str, event_type: str, payload: dict) -> dict:
    ts = utcnow()
    with _LOCK, connection() as conn:
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq),0)+1 AS n FROM events WHERE run_id=?", (run_id,)
        ).fetchone()["n"]
        conn.execute(
            "INSERT INTO events(run_id,seq,type,payload,ts) VALUES(?,?,?,?,?)",
            (run_id, seq, event_type, _dumps(payload), ts),
        )
        conn.commit()
    return {"seq": seq, "type": event_type, "ts": ts, **payload}


def list_events(run_id: str, after: int = 0) -> list[dict]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT seq,type,payload,ts FROM events WHERE run_id=? AND seq>? ORDER BY seq",
            (run_id, after),
        ).fetchall()
    return [
        {"seq": r["seq"], "type": r["type"], "ts": r["ts"], **_loads(r["payload"])}
        for r in rows
    ]


# ---------------------------------------------------------------------------
# audit, reports, overrides
# ---------------------------------------------------------------------------


def audit(case_id: str | None, actor: str, action: str, payload: dict) -> None:
    with _LOCK, connection() as conn:
        conn.execute(
            "INSERT INTO audit(case_id,actor,action,payload,ts) VALUES(?,?,?,?,?)",
            (case_id, actor, action, _dumps(payload), utcnow()),
        )
        conn.commit()


def put_report(case_id: str, version: int, fmt: str, content: bytes) -> str:
    report_id = f"rep_{case_id}_{version}_{fmt}"
    with _LOCK, connection() as conn:
        conn.execute(
            """INSERT INTO reports(id,case_id,version,format,content,ts) VALUES(?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET case_id=excluded.case_id,version=excluded.version,
               format=excluded.format,content=excluded.content,ts=excluded.ts""",
            (report_id, case_id, version, fmt, content, utcnow()),
        )
        conn.commit()
    return report_id


def get_report(case_id: str, version: int, fmt: str) -> bytes | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT content FROM reports WHERE case_id=? AND version=? AND format=?",
            (case_id, version, fmt),
        ).fetchone()
    return row["content"] if row else None


def latest_report_version(case_id: str) -> int:
    with connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(version),0) AS v FROM reports WHERE case_id=?", (case_id,)
        ).fetchone()
    return int(row["v"])


def list_report_versions(case_id: str) -> list[int]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT version FROM reports WHERE case_id=? ORDER BY version DESC", (case_id,)
        ).fetchall()
    return [int(row["version"]) for row in rows]


def put_override(role_id: str, data: dict) -> None:
    with _LOCK, connection() as conn:
        conn.execute(
            "INSERT INTO overrides(id,data,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
            (role_id, _dumps(data), utcnow()),
        )
        conn.commit()


def get_override(role_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT data FROM overrides WHERE id=?", (role_id,)).fetchone()
    return _loads(row["data"]) if row else None


def delete_override(role_id: str) -> None:
    with _LOCK, connection() as conn:
        conn.execute("DELETE FROM overrides WHERE id=?", (role_id,))
        conn.commit()


def put_seat_setting(seat_id: str, data: dict) -> None:
    with _LOCK, connection() as conn:
        conn.execute(
            "INSERT INTO seat_settings(id,data,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
            (seat_id, _dumps(data), utcnow()),
        )
        conn.commit()


def get_seat_setting(seat_id: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT data FROM seat_settings WHERE id=?", (seat_id,)).fetchone()
    return _loads(row["data"]) if row else None


def list_seat_settings() -> dict[str, dict]:
    with connection() as conn:
        rows = conn.execute("SELECT id,data FROM seat_settings").fetchall()
    return {row["id"]: (_loads(row["data"]) or {}) for row in rows}


def delete_seat_setting(seat_id: str) -> None:
    with _LOCK, connection() as conn:
        conn.execute("DELETE FROM seat_settings WHERE id=?", (seat_id,))
        conn.commit()


def get_translation(cache_key: str) -> dict | None:
    with connection() as conn:
        row = conn.execute("SELECT * FROM translations WHERE cache_key=?", (cache_key,)).fetchone()
    return dict(row) if row else None


def put_translation(record: dict) -> None:
    with _LOCK, connection() as conn:
        conn.execute(
            """INSERT INTO translations
               (cache_key,source_lang,target_lang,source_text,translated_text,method,ts)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET translated_text=excluded.translated_text,
               method=excluded.method,ts=excluded.ts""",
            (record["cache_key"], record["source_lang"], record["target_lang"],
             record["source_text"], record["translated_text"], record["method"], record.get("ts", utcnow())),
        )
        conn.commit()


def count_recent_audit(case_id: str, action: str, seconds: int) -> int:
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    with connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM audit WHERE case_id=? AND action=? AND ts>=?",
            (case_id, action, cutoff),
        ).fetchone()
    return int(row["n"] if row else 0)


def get_budget(case_id: str) -> dict:
    with connection() as conn:
        row = conn.execute("SELECT tokens_used,updated_at FROM budget WHERE case_id=?", (case_id,)).fetchone()
    return {"case_id": case_id, "tokens_used": int(row["tokens_used"]) if row else 0,
            "updated_at": row["updated_at"] if row else None}


def add_tokens(case_id: str, tokens: int) -> dict:
    tokens = max(0, int(tokens))
    now = utcnow()
    with _LOCK, connection() as conn:
        conn.execute(
            """INSERT INTO budget(case_id,tokens_used,updated_at) VALUES(?,?,?)
               ON CONFLICT(case_id) DO UPDATE SET tokens_used=budget.tokens_used+excluded.tokens_used,
               updated_at=excluded.updated_at""",
            (case_id, tokens, now),
        )
        conn.commit()
    return get_budget(case_id)


def reset_budget(case_id: str) -> None:
    """重跑等于重新分析一遍，预算跟着回到零；单次上限仍然生效。"""
    with _LOCK, connection() as conn:
        conn.execute("DELETE FROM budget WHERE case_id=?", (case_id,))
        conn.commit()


def confirm_report(case_id: str, version: int, actor: str) -> dict:
    now = utcnow()
    with _LOCK, connection() as conn:
        conn.execute(
            "INSERT INTO report_confirmations(case_id,version,actor,ts) VALUES(?,?,?,?) "
            "ON CONFLICT(case_id,version) DO UPDATE SET actor=excluded.actor,ts=excluded.ts",
            (case_id, version, actor, now),
        )
        conn.commit()
    return {"case_id": case_id, "version": version, "actor": actor, "ts": now}


def get_report_confirmation(case_id: str, version: int) -> dict | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT case_id,version,actor,ts FROM report_confirmations WHERE case_id=? AND version=?",
            (case_id, version),
        ).fetchone()
    return dict(row) if row else None


def clear_case_analysis(case_id: str) -> None:
    """Remove derived board records and events before a full re-run."""
    with _LOCK, connection() as conn:
        conn.execute("DELETE FROM board WHERE case_id=?", (case_id,))
        conn.execute("DELETE FROM events WHERE run_id IN (SELECT id FROM runs WHERE case_id=?)", (case_id,))
        conn.execute("DELETE FROM runs WHERE case_id=?", (case_id,))
        conn.commit()


def clear_board_kinds(case_id: str, kinds: list[str]) -> None:
    """只丢掉指定的看板类别，保留已抽取的证据与实体，供增量重跑使用。"""
    if not kinds:
        return
    with _LOCK, connection() as conn:
        conn.executemany("DELETE FROM board WHERE case_id=? AND kind=?",
                         [(case_id, kind) for kind in kinds])
        conn.commit()


def all_board_records(case_ids: Iterable[str]) -> list[dict]:
    result: list[dict] = []
    for case_id in case_ids:
        result.extend(list_board(case_id))
    return result
