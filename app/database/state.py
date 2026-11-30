"""GitHub Actions 실행 사이에 DB·토큰을 이어 쓰기 위한 state 브랜치 입출력.

공개 저장소이므로 평문 저장을 허용하지 않는다: STATE_DB_KEY로 암호화한 파일만 .state/ 에 둔다.
  .state/issueflow.db.enc        ← data/issueflow.db
  .state/threads_token.enc       ← data/secrets/threads_token.enc (이미 암호화된 파일 그대로)
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from app.config import Settings, env
from app.utils.crypto import decrypt_file, encrypt_file


class StateError(RuntimeError):
    pass


def restore(settings: Settings, state_dir: Path) -> list[str]:
    notes = []
    enc = state_dir / "issueflow.db.enc"
    if enc.exists():
        if not env("STATE_DB_KEY"):
            raise StateError("암호화된 DB가 있는데 STATE_DB_KEY가 없습니다")
        decrypt_file(enc, settings.db_path, env("STATE_DB_KEY"))
        notes.append(f"DB 복원 {settings.db_path.stat().st_size}B")
    else:
        notes.append("state에 DB 없음 → 새 DB로 시작")
    tok = state_dir / "threads_token.enc"
    if tok.exists():
        dst = settings.data_dir / "secrets" / "threads_token.enc"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(tok, dst)
        notes.append("토큰 저장소 복원")
    return notes


def save(settings: Settings, state_dir: Path) -> list[str]:
    key = env("STATE_DB_KEY")
    if not key:
        raise StateError("STATE_DB_KEY가 없어 공개 state 브랜치에 DB를 저장하지 않습니다 (평문 저장 금지)")
    state_dir.mkdir(parents=True, exist_ok=True)
    notes = []
    if settings.db_path.exists():
        snap = settings.db_path.with_suffix(".snapshot")
        src = sqlite3.connect(settings.db_path)
        dst = sqlite3.connect(snap)
        with dst:
            src.backup(dst)  # 일관된 사본
        src.close()
        dst.close()
        encrypt_file(snap, state_dir / "issueflow.db.enc", key)
        snap.unlink(missing_ok=True)
        notes.append("DB 암호화 저장")
    tok = settings.data_dir / "secrets" / "threads_token.enc"
    if tok.exists():
        shutil.copyfile(tok, state_dir / "threads_token.enc")
        notes.append("토큰 저장소 저장")
    write_status(settings, state_dir)
    return notes


def write_status(settings: Settings, state_dir: Path) -> None:
    """정시 트리거(scripts/dispatch_daily.py)가 읽는 비민감 상태: 날짜·오늘 상태만 평문으로."""
    import json

    from app.database.db import Database
    from app.utils.timeutil import iso, today_kst

    status = "NONE"
    if settings.db_path.exists():
        db = Database(settings.db_path)
        published = db.one("SELECT COUNT(*) AS n FROM publish_queue WHERE status='PUBLISHED' AND mode='live' "
                           "AND substr(published_at,1,10)=?", (today_kst(),))
        op = db.one("SELECT status FROM daily_operations WHERE run_date = ?", (today_kst(),))
        status = "PUBLISHED" if published and published["n"] else (op["status"] if op else "NONE")
    (state_dir / "status.json").write_text(json.dumps({"date": today_kst(), "status": status, "updated_at": iso()}), encoding="utf-8")
