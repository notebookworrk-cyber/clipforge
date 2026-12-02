"""SQLite persistence. One connection per operation, WAL, JSON payload columns."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config, util

_LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    source_path   TEXT NOT NULL,
    created       REAL NOT NULL,
    updated       REAL NOT NULL,
    stage         TEXT NOT NULL DEFAULT 'ingested',
    error         TEXT,
    info_json     TEXT,
    transcript_json TEXT,
    analysis_json TEXT,
    warnings_json TEXT
);
CREATE TABLE IF NOT EXISTS clips (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    start         REAL NOT NULL,
    "end"         REAL NOT NULL,
    title         TEXT NOT NULL,
    reason        TEXT NOT NULL,
    score         REAL NOT NULL,
    selected      INTEGER NOT NULL DEFAULT 1,
    payload_json  TEXT,
    updated       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS clips_project ON clips(project_id);
CREATE TABLE IF NOT EXISTS renders (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    clip_id       TEXT,
    kind          TEXT NOT NULL,
    status        TEXT NOT NULL,
    stage         TEXT,
    progress      REAL NOT NULL DEFAULT 0,
    params_json   TEXT,
    output_path   TEXT,
    error         TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created       REAL NOT NULL,
    started       REAL,
    finished      REAL
);
CREATE INDEX IF NOT EXISTS renders_status ON renders(status);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with _LOCK:
            yield conn
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
    # Anything that was running when the process died is now interrupted.
    with connect() as conn:
        conn.execute(
            "UPDATE renders SET status='interrupted', finished=? "
            "WHERE status IN ('queued','running')", (time.time(),)
        )
        # Projects can also be left mid-stage. Without this they sit in the UI
        # saying "transcribing" forever, which looks like a hang rather than a
        # crash. Drop them back to a stage the user can act on and say why.
        conn.execute(
            "UPDATE projects SET stage='ingested', error=? "
            "WHERE stage IN ('ingesting','transcribing','analysing')",
            ("The app stopped before this stage finished. Re-run the analysis.",)
        )


def _row(row: sqlite3.Row, json_fields: tuple[str, ...] = ()) -> dict:
    data = dict(row)
    for field in json_fields:
        key = field.replace("_json", "")
        raw = data.pop(field, None)
        data[key] = json.loads(raw) if raw else None
    return data


# --------------------------------------------------------------------------- projects

def create_project(project_id: str, name: str, source_path: str, info: dict) -> dict:
    now = time.time()
    with connect() as conn:
        conn.execute(
            "INSERT INTO projects(id,name,source_path,created,updated,stage,info_json) "
            "VALUES(?,?,?,?,?,?,?)",
            (project_id, name, source_path, now, now, "ingested", json.dumps(info)),
        )
    return get_project(project_id)


def get_project(project_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return _row(row, ("info_json", "transcript_json", "analysis_json", "warnings_json")) if row else None


def list_projects() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY updated DESC").fetchall()
    return [_row(r, ("info_json", "transcript_json", "analysis_json", "warnings_json")) for r in rows]


def update_project(project_id: str, **fields: Any) -> None:
    allowed = {"name", "stage", "error", "transcript", "analysis", "warnings", "info"}
    sets, values = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        column = key if key in ("name", "stage", "error") else f"{key}_json"
        sets.append(f"{column}=?")
        values.append(value if isinstance(value, str) or value is None else json.dumps(value))
    if not sets:
        return
    sets.append("updated=?")
    values.append(time.time())
    values.append(project_id)
    with connect() as conn:
        conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id=?", values)


def delete_project(project_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM projects WHERE id=?", (project_id,))


# --------------------------------------------------------------------------- clips

def replace_clips(project_id: str, clips: list[dict]) -> None:
    now = time.time()
    with connect() as conn:
        conn.execute("DELETE FROM clips WHERE project_id=?", (project_id,))
        for clip in clips:
            conn.execute(
                'INSERT INTO clips(id,project_id,start,"end",title,reason,score,selected,payload_json,updated) '
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    clip["id"], project_id, clip["start"], clip["end"], clip["title"],
                    clip["reason"], clip["score"], int(clip.get("selected", 1)),
                    json.dumps(clip.get("payload", {})), now,
                ),
            )


def get_clips(project_id: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            'SELECT * FROM clips WHERE project_id=? ORDER BY score DESC', (project_id,)
        ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json") or "{}")
        item["selected"] = bool(item["selected"])
        out.append(item)
    return out


def get_clip(clip_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["payload"] = json.loads(item.pop("payload_json") or "{}")
    item["selected"] = bool(item["selected"])
    return item


def update_clip(clip_id: str, **fields: Any) -> dict | None:
    allowed = {"start", "end", "title", "reason", "selected", "payload"}
    sets, values = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        column = '"end"' if key == "end" else key
        if key == "payload":
            value = json.dumps(value)
        if key == "selected":
            value = int(bool(value))
        sets.append(f"{column}=?")
        values.append(value)
    if sets:
        sets.append("updated=?")
        values.append(time.time())
        values.append(clip_id)
        with connect() as conn:
            conn.execute(f"UPDATE clips SET {', '.join(sets)} WHERE id=?", values)
    return get_clip(clip_id)


# --------------------------------------------------------------------------- renders

def create_render(render_id: str, project_id: str, kind: str, clip_id: str | None,
                  params: dict) -> dict:
    with connect() as conn:
        conn.execute(
            "INSERT INTO renders(id,project_id,clip_id,kind,status,progress,params_json,created) "
            "VALUES(?,?,?,?,'queued',0,?,?)",
            (render_id, project_id, clip_id, kind, json.dumps(params), time.time()),
        )
    return get_render(render_id)


def get_render(render_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM renders WHERE id=?", (render_id,)).fetchone()
    if not row:
        return None
    item = dict(row)
    item["params"] = json.loads(item.pop("params_json") or "{}")
    item["cancel_requested"] = bool(item["cancel_requested"])
    return item


def list_renders(limit: int = 50, project_id: str | None = None) -> list[dict]:
    query = "SELECT * FROM renders"
    args: list[Any] = []
    if project_id:
        query += " WHERE project_id=?"
        args.append(project_id)
    query += " ORDER BY created DESC LIMIT ?"
    args.append(limit)
    with connect() as conn:
        rows = conn.execute(query, args).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["params"] = json.loads(item.pop("params_json") or "{}")
        item["cancel_requested"] = bool(item["cancel_requested"])
        out.append(item)
    return out


def update_render(render_id: str, **fields: Any) -> None:
    allowed = {"status", "stage", "progress", "output_path", "error", "started",
               "finished", "cancel_requested", "clip_id", "params"}
    sets, values = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        column = "params_json" if key == "params" else key
        if key == "params":
            value = json.dumps(value)
        sets.append(f"{column}=?")
        values.append(value)
    if not sets:
        return
    values.append(render_id)
    with connect() as conn:
        conn.execute(f"UPDATE renders SET {', '.join(sets)} WHERE id=?", values)


def request_cancel(render_id: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE renders SET cancel_requested=1 WHERE id=? AND status IN ('queued','running')",
                     (render_id,))


# --------------------------------------------------------------------------- settings

def get_settings() -> dict:
    settings = dict(config.DEFAULT_SETTINGS)
    with connect() as conn:
        for row in conn.execute("SELECT key,value FROM settings").fetchall():
            try:
                settings[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                settings[row["key"]] = row["value"]
    return settings


def set_settings(values: dict) -> dict:
    with connect() as conn:
        for key, value in values.items():
            if key not in config.DEFAULT_SETTINGS:
                continue
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )
    return get_settings()
