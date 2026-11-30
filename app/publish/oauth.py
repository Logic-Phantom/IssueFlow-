"""Threads OAuth·토큰 관리.

흐름: 인증 URL → (사용자 승인) → code(1시간·1회용) → 단기 토큰(1시간) → 장기 토큰(60일) → 24시간 이후부터 갱신 가능(다시 60일)
- 토큰 원문은 DB·로그에 남기지 않는다. DB(token_metadata)에는 지문(SHA-256 앞 12자)·만료일만.
- 갱신한 토큰은 STATE_DB_KEY로 암호화한 data/secrets/threads_token.enc에 보관한다
  (GitHub Actions는 Secrets를 스스로 고칠 수 없으므로 암호화 파일을 state 브랜치로 이어 쓴다).
- 사용자가 GitHub Secret THREADS_ACCESS_TOKEN을 새로 넣으면(저장소 토큰과 다른 토큰) 그것을 새 기준으로 쓴다.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from app.config import Settings, env
from app.database.db import Database
from app.publish.base import ErrorKind, PublishError, classify
from app.utils.crypto import CryptoError, decrypt_bytes, encrypt_bytes
from app.utils.logger import get_logger, mask, register_secret
from app.utils.timeutil import iso, now, parse

log = get_logger("oauth")


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:12] if token else ""


@dataclass
class TokenInfo:
    token: str
    source: str  # env | store
    refreshed_at: str = ""
    expires_at: str = ""


class TokenManager:
    def __init__(self, settings: Settings, db: Database, http: httpx.Client | None = None):
        self.s = settings
        self.db = db
        self.http = http or httpx.Client(timeout=30)
        self.store_path = settings.data_dir / "secrets" / "threads_token.enc"

    # ---------------- 인증 URL·코드 교환 ----------------
    def authorize_url(self, state: str | None = None) -> tuple[str, str]:
        state = state or secrets.token_urlsafe(16)
        q = {
            "client_id": env("THREADS_APP_ID"),
            "redirect_uri": env("THREADS_REDIRECT_URI") or self.s.get("threads.redirect_uri"),
            "scope": ",".join(self.s.get("threads.permissions", [])),
            "response_type": "code",
            "state": state,
        }
        return f"{self.s.get('threads.oauth_authorize_url')}?{urlencode(q)}", state

    @staticmethod
    def code_from_redirect(value: str) -> str:
        """리디렉션 URL 전체 또는 code 값을 받는다. 끝의 '#_' 는 Meta가 붙이는 값이라 제거."""
        v = value.strip()
        if v.startswith("http"):
            q = parse_qs(urlparse(v).query)
            v = (q.get("code") or [""])[0]
        return v.split("#")[0]

    def exchange_code(self, code: str) -> dict[str, Any]:
        r = self.http.post(self.s.get("threads.oauth_token_url"), data={
            "client_id": env("THREADS_APP_ID"), "client_secret": env("THREADS_APP_SECRET"), "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": env("THREADS_REDIRECT_URI") or self.s.get("threads.redirect_uri"),
        })
        body = self._json(r, "코드 교환")
        register_secret(body.get("access_token"))
        return body

    def to_long_lived(self, short_token: str) -> dict[str, Any]:
        r = self.http.get(self.s.get("threads.long_lived_url"), params={
            "grant_type": "th_exchange_token", "client_secret": env("THREADS_APP_SECRET"), "access_token": short_token})
        body = self._json(r, "장기 토큰 교환")
        register_secret(body.get("access_token"))
        return body

    def _json(self, r: httpx.Response, what: str) -> dict[str, Any]:
        try:
            body = r.json()
        except ValueError:
            body = {"raw": r.text[:200]}
        if r.status_code >= 400 or "error" in body or "error_message" in body:
            kind = classify(r.status_code, body)
            raise PublishError(f"{what} 실패 ({r.status_code}): {mask(str(body)[:300])}", kind, r.status_code)
        return body

    # ---------------- 저장소 ----------------
    def _key(self) -> str:
        return env("STATE_DB_KEY")

    def load_store(self) -> dict[str, Any] | None:
        if not self.store_path.exists() or not self._key():
            return None
        try:
            data = json.loads(decrypt_bytes(self.store_path.read_bytes(), self._key()))
            register_secret(data.get("token"))
            return data
        except (CryptoError, ValueError) as exc:
            log.warning("토큰 저장소를 읽을 수 없음: %s", exc)
            return None

    def save_store(self, token: str, origin_fp: str, refreshed_at: str, expires_at: str) -> bool:
        if not self._key():
            log.warning("STATE_DB_KEY가 없어 갱신 토큰을 저장하지 못했습니다 → GitHub Secret을 직접 갱신해야 합니다")
            return False
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"token": token, "origin_fp": origin_fp, "refreshed_at": refreshed_at, "expires_at": expires_at})
        self.store_path.write_bytes(encrypt_bytes(payload.encode(), self._key()))
        return True

    def current(self) -> TokenInfo | None:
        env_tok = env("THREADS_ACCESS_TOKEN")
        register_secret(env_tok)
        store = self.load_store()
        if store and store.get("token"):
            if not env_tok or fingerprint(env_tok) in (store.get("origin_fp"), fingerprint(store["token"])):
                return TokenInfo(store["token"], "store", store.get("refreshed_at", ""), store.get("expires_at", ""))
        if env_tok:
            meta = self.metadata()
            same = meta and meta.get("fingerprint") == fingerprint(env_tok)
            return TokenInfo(env_tok, "env", meta.get("refreshed_at", "") if same else "", meta.get("expires_at", "") if same else "")
        return None

    def metadata(self) -> dict[str, Any]:
        return self.db.one("SELECT * FROM token_metadata WHERE id = 1") or {}

    def record(self, token: str, source: str, *, refreshed_at: str | None = None, expires_at: str | None = None,
               status: str | None = None, error: str = "") -> None:
        meta = self.metadata()
        same = meta.get("fingerprint") == fingerprint(token)
        row = {
            "id": 1, "fingerprint": fingerprint(token), "source": source,
            "issued_at": meta.get("issued_at") if same and meta.get("issued_at") else iso(),
            "refreshed_at": refreshed_at if refreshed_at is not None else (meta.get("refreshed_at", "") if same else ""),
            "expires_at": expires_at if expires_at is not None else (meta.get("expires_at", "") if same else ""),
            "status": status or meta.get("status", "unknown"), "last_checked_at": iso(), "last_error": mask(error)[:300],
        }
        self.db.execute(
            "INSERT INTO token_metadata(id, fingerprint, source, issued_at, refreshed_at, expires_at, status, last_checked_at, last_error) "
            "VALUES (:id, :fingerprint, :source, :issued_at, :refreshed_at, :expires_at, :status, :last_checked_at, :last_error) "
            "ON CONFLICT(id) DO UPDATE SET fingerprint=excluded.fingerprint, source=excluded.source, issued_at=excluded.issued_at, "
            "refreshed_at=excluded.refreshed_at, expires_at=excluded.expires_at, status=excluded.status, "
            "last_checked_at=excluded.last_checked_at, last_error=excluded.last_error", row)

    # ---------------- 상태·갱신 ----------------
    def status(self, client_factory) -> dict[str, Any]:
        """토큰으로 /me 조회. 결과: {status: valid|expired|invalid|missing|error, days_left, username, ...}"""
        info = self.current()
        if not info:
            return {"status": "missing", "detail": "THREADS_ACCESS_TOKEN 없음"}
        out: dict[str, Any] = {"source": info.source, "fingerprint": fingerprint(info.token)}
        exp = parse(info.expires_at)
        if exp:
            out["days_left"] = round((exp - now()).total_seconds() / 86400, 1)
            out["expires_at"] = info.expires_at
        try:
            me = client_factory(info.token).me()
            out.update(status="valid", username=me.get("username", ""), user_id=me.get("id", ""))
            self.record(info.token, info.source, status="valid")
            if me.get("id"):
                self.db.execute(
                    "INSERT INTO threads_accounts(user_id, username, connected_at, updated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(user_id) DO UPDATE SET username = excluded.username, updated_at = excluded.updated_at",
                    (str(me["id"]), me.get("username", ""), iso(), iso()))
        except PublishError as exc:
            st = "expired" if exc.kind == ErrorKind.AUTH else ("invalid" if exc.kind == ErrorKind.PERMISSION else "error")
            out.update(status=st, detail=str(exc))
            self.record(info.token, info.source, status=st, error=str(exc))
            self.db.log("ERROR" if st != "error" else "WARN", "auth_check_failed", str(exc))
        warn_days = float(self.s.get("threads.token_warn_days", 14))
        if out.get("days_left") is not None and out["days_left"] < warn_days:
            out["warning"] = f"토큰 만료까지 {out['days_left']}일"
        return out

    def needs_refresh(self, info: TokenInfo) -> bool:
        after = float(self.s.get("threads.token_refresh_after_days", 7))
        last = parse(info.refreshed_at) or parse(self.metadata().get("issued_at") or "")
        if last is None:
            return True  # 언제 발급됐는지 모르면 갱신해 본다 (24시간 미만이면 Meta가 거절 → 다음 실행에서 재시도)
        age = now() - last
        if age < timedelta(hours=24):
            return False
        exp = parse(info.expires_at)
        if exp and (exp - now()) < timedelta(days=60 - after):
            return True
        return age >= timedelta(days=after)

    def refresh(self, force: bool = False) -> dict[str, Any]:
        info = self.current()
        if not info:
            return {"status": "missing"}
        if not force and not self.needs_refresh(info):
            return {"status": "skipped", "reason": "아직 갱신할 때가 아님"}
        r = self.http.get(self.s.get("threads.refresh_url"), params={"grant_type": "th_refresh_token", "access_token": info.token})
        try:
            body = self._json(r, "토큰 갱신")
        except PublishError as exc:
            self.record(info.token, info.source, status="refresh_failed", error=str(exc))
            self.db.log("ERROR", "token_refresh_failed", str(exc))
            return {"status": "failed", "kind": exc.kind.value, "detail": str(exc)}
        new = body.get("access_token", "")
        register_secret(new)
        expires_at = iso(now() + timedelta(seconds=int(body.get("expires_in") or 60 * 86400)))
        origin = (self.load_store() or {}).get("origin_fp") or fingerprint(env("THREADS_ACCESS_TOKEN") or info.token)
        saved = self.save_store(new, origin, iso(), expires_at)
        self.record(new, "store" if saved else "memory", refreshed_at=iso(), expires_at=expires_at, status="valid")
        self.db.log("INFO", "token_refreshed", f"만료 {expires_at}, 저장 {'암호화 파일' if saved else '불가'}")
        return {"status": "refreshed", "expires_at": expires_at, "saved": saved, "token": new}

    def save_initial(self, long_token: str, expires_in: int) -> dict[str, Any]:
        expires_at = iso(now() + timedelta(seconds=int(expires_in or 60 * 86400)))
        saved = self.save_store(long_token, fingerprint(long_token), iso(), expires_at)
        self.record(long_token, "store" if saved else "env", refreshed_at=iso(), expires_at=expires_at, status="valid")
        return {"expires_at": expires_at, "saved": saved}


def write_env_token(env_path: Path, token: str, user_id: str = "") -> None:
    """로컬 .env에 토큰을 기록한다 (Git 제외 파일). 화면·로그에는 출력하지 않는다."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    def put(key: str, value: str) -> None:
        for i, line in enumerate(lines):
            if line.startswith(f"{key}="):
                lines[i] = f"{key}={value}"
                return
        lines.append(f"{key}={value}")
    put("THREADS_ACCESS_TOKEN", token)
    if user_id:
        put("THREADS_USER_ID", user_id)
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
