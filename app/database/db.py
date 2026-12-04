"""SQLite 저장소. 스키마는 MIGRATIONS 순서대로 적용하고 schema_migrations에 기록한다.

비밀값(Access Token 원문·App Secret)은 이 DB에 저장하지 않는다. token_metadata에는 지문(SHA-256 앞 12자)과 만료일만 둔다.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.utils.timeutil import iso

MIGRATIONS: list[tuple[int, str]] = [
    (1, """
    CREATE TABLE IF NOT EXISTS topics (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_date TEXT NOT NULL,
        seed_id TEXT,
        category TEXT NOT NULL,
        topic TEXT NOT NULL,
        title TEXT NOT NULL,
        angle TEXT DEFAULT '',
        keywords TEXT DEFAULT '[]',
        source TEXT DEFAULT 'bank',
        score REAL DEFAULT 0,
        breakdown TEXT DEFAULT '{}',
        selected INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS research_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER,
        series_id TEXT,
        source TEXT NOT NULL,
        source_url TEXT NOT NULL,
        published_at TEXT DEFAULT '',
        data_period TEXT NOT NULL,
        retrieved_at TEXT NOT NULL,
        claim TEXT NOT NULL,
        value TEXT DEFAULT '',
        unit TEXT DEFAULT '',
        verification TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS content_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_date TEXT NOT NULL,
        topic_id INTEGER,
        seed_id TEXT,
        category TEXT NOT NULL,
        topic TEXT NOT NULL,
        title TEXT NOT NULL,
        structure TEXT NOT NULL,
        format TEXT NOT NULL,
        writer TEXT NOT NULL,
        layout TEXT DEFAULT '',
        palette TEXT DEFAULT '',
        topic_tag TEXT DEFAULT '',
        text TEXT NOT NULL,
        draft_json TEXT NOT NULL,
        slides_json TEXT DEFAULT '[]',
        keywords TEXT DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'PENDING',
        made_with_ai INTEGER NOT NULL DEFAULT 1,
        policy_risk INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS ix_content_run_date ON content_posts(run_date);
    CREATE TABLE IF NOT EXISTS content_assets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        path TEXT NOT NULL,
        width INTEGER, height INTEGER, bytes INTEGER,
        ord INTEGER DEFAULT 0,
        public_url TEXT DEFAULT '',
        host_file_id TEXT DEFAULT '',
        uploaded_at TEXT DEFAULT '',
        cleaned_at TEXT DEFAULT '',
        meta TEXT DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS content_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER NOT NULL,
        version INTEGER NOT NULL,
        text TEXT NOT NULL,
        draft_json TEXT NOT NULL,
        reason TEXT DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS design_templates (
        layout TEXT NOT NULL,
        palette TEXT NOT NULL,
        used_count INTEGER DEFAULT 0,
        last_used_at TEXT DEFAULT '',
        PRIMARY KEY (layout, palette)
    );
    CREATE TABLE IF NOT EXISTS render_jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER NOT NULL,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT DEFAULT '',
        started_at TEXT NOT NULL,
        finished_at TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS quality_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER NOT NULL,
        passed INTEGER NOT NULL,
        score REAL,
        checks TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS policy_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER NOT NULL,
        passed INTEGER NOT NULL,
        score REAL,
        checks TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS publish_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER NOT NULL UNIQUE,
        run_date TEXT NOT NULL,
        status TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'dry',
        scheduled_at TEXT DEFAULT '',
        container_id TEXT DEFAULT '',
        children TEXT DEFAULT '[]',
        threads_media_id TEXT DEFAULT '',
        permalink TEXT DEFAULT '',
        text_fingerprint TEXT DEFAULT '',
        attempts INTEGER DEFAULT 0,
        last_error TEXT DEFAULT '',
        error_kind TEXT DEFAULT '',
        publishing_started_at TEXT DEFAULT '',
        published_at TEXT DEFAULT '',
        next_retry_at TEXT DEFAULT '',
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS publish_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        queue_id INTEGER NOT NULL,
        step TEXT NOT NULL,
        status TEXT NOT NULL,
        http_status INTEGER,
        error_kind TEXT DEFAULT '',
        detail TEXT DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS threads_accounts (
        user_id TEXT PRIMARY KEY,
        username TEXT DEFAULT '',
        connected_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS token_metadata (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        fingerprint TEXT DEFAULT '',
        source TEXT DEFAULT '',
        issued_at TEXT DEFAULT '',
        refreshed_at TEXT DEFAULT '',
        expires_at TEXT DEFAULT '',
        status TEXT DEFAULT 'unknown',
        last_checked_at TEXT DEFAULT '',
        last_error TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS performance_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        content_id INTEGER,
        threads_media_id TEXT,
        kind TEXT NOT NULL,
        collected_at TEXT NOT NULL,
        views INTEGER, likes INTEGER, replies INTEGER, reposts INTEGER, quotes INTEGER, shares INTEGER,
        clicks INTEGER, followers_count INTEGER, profile_views INTEGER,
        status TEXT DEFAULT '{}',
        UNIQUE (content_id, kind)
    );
    CREATE TABLE IF NOT EXISTS provider_usage (
        provider TEXT NOT NULL,
        day TEXT NOT NULL,
        calls INTEGER DEFAULT 0,
        units INTEGER DEFAULT 0,
        bytes INTEGER DEFAULT 0,
        blocked INTEGER DEFAULT 0,
        detail TEXT DEFAULT '',
        PRIMARY KEY (provider, day)
    );
    CREATE TABLE IF NOT EXISTS daily_operations (
        run_date TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        content_id INTEGER,
        steps TEXT DEFAULT '[]',
        started_at TEXT NOT NULL,
        finished_at TEXT DEFAULT '',
        note TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS system_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        level TEXT NOT NULL,
        event TEXT NOT NULL,
        detail TEXT DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS kv_store (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """),
    (2, """
    -- Threads 투표 결과 (내부 분석용, 공개 게시하지 않음). 게시물마다 최신 값 1행.
    CREATE TABLE IF NOT EXISTS poll_results (
        content_id INTEGER PRIMARY KEY,
        threads_media_id TEXT NOT NULL,
        options TEXT DEFAULT '[]',
        percentages TEXT DEFAULT '[]',
        total_votes INTEGER,
        expiration TEXT DEFAULT '',
        final INTEGER DEFAULT 0,
        collected_at TEXT NOT NULL
    );
    """),
]


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def migrate(self) -> list[int]:
        applied: list[int] = []
        with self.connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            done = {r[0] for r in c.execute("SELECT version FROM schema_migrations")}
            for version, sql in MIGRATIONS:
                if version in done:
                    continue
                c.executescript(sql)
                c.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, iso()))
                applied.append(version)
        return applied

    # ---- 범용 도우미 ----
    def execute(self, sql: str, params: tuple | dict = ()) -> int:
        with self.connect() as c:
            cur = c.execute(sql, params)
            return int(cur.lastrowid or 0)

    def one(self, sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
        with self.connect() as c:
            r = c.execute(sql, params).fetchone()
            return dict(r) if r else None

    def all(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        with self.connect() as c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]

    def insert(self, table: str, row: dict[str, Any]) -> int:
        row = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in row.items()}
        cols = ", ".join(row)
        qs = ", ".join("?" for _ in row)
        return self.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", tuple(row.values()))

    def update(self, table: str, where: dict[str, Any], values: dict[str, Any]) -> None:
        values = {k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in values.items()}
        sets = ", ".join(f"{k} = ?" for k in values)
        cond = " AND ".join(f"{k} = ?" for k in where)
        self.execute(f"UPDATE {table} SET {sets} WHERE {cond}", tuple(values.values()) + tuple(where.values()))

    def log(self, level: str, event: str, detail: str = "") -> None:
        from app.utils.logger import mask

        self.insert("system_logs", {"level": level, "event": event, "detail": mask(detail)[:2000], "created_at": iso()})

    def kv_get(self, key: str, default: Any = None) -> Any:
        r = self.one("SELECT value FROM kv_store WHERE key = ?", (key,))
        return json.loads(r["value"]) if r else default

    def kv_set(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO kv_store(key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), iso()),
        )

    def tables(self) -> list[str]:
        return [r["name"] for r in self.all("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]


def get_db(settings: Any = None) -> Database:
    from app.config import get_settings

    s = settings or get_settings()
    return Database(s.db_path)
