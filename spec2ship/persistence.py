from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict


def _db_path() -> Path:
    raw = os.getenv("SPEC2SHIP_DB_PATH", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.cwd() / ".spec2ship" / "spec2ship.db"


def _connect() -> sqlite3.Connection:
    db_path = _db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS runtime_state_by_project (
            project_id TEXT PRIMARY KEY,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            state_json TEXT NOT NULL
        )
        """
    )
    return conn


def load_runtime_state(project_id: str) -> Dict[str, Any] | None:
    pid = project_id.strip()
    if not pid:
        return None
    try:
        conn = _connect()
        row = conn.execute(
            "SELECT state_json FROM runtime_state_by_project WHERE project_id = ?",
            (pid,),
        ).fetchone()
        conn.close()
    except sqlite3.Error:
        return None
    if not row or not row[0]:
        return None
    try:
        data = json.loads(str(row[0]))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def save_runtime_state(project_id: str, state: Dict[str, Any]) -> None:
    pid = project_id.strip()
    if not pid:
        return
    try:
        payload = json.dumps(state, ensure_ascii=False)
        conn = _connect()
        conn.execute(
            """
            INSERT INTO runtime_state_by_project (project_id, updated_at, state_json)
            VALUES (?, CURRENT_TIMESTAMP, ?)
            ON CONFLICT(project_id) DO UPDATE SET
                updated_at = CURRENT_TIMESTAMP,
                state_json = excluded.state_json
            """,
            (pid, payload),
        )
        conn.commit()
        conn.close()
    except (TypeError, sqlite3.Error):
        # Best-effort persistence; runtime should keep working even if storage fails.
        return
