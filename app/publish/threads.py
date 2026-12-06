"""Threads 공식 API 클라이언트 (graph.threads.com/v1.0).

공식 문서 확인 (2026-11-30, developers.facebook.com/docs/threads):
- 컨테이너: POST /{user-id}/threads  media_type=TEXT|IMAGE|VIDEO|CAROUSEL, text, image_url, video_url,
  is_carousel_item, children, topic_tag, is_made_with_ai (캐러셀은 부모에만, 자식에 넣으면 오류)
- 게시: POST /{user-id}/threads_publish creation_id → {"id": media_id}. 생성 후 약 30초 뒤 게시 권장
- 상태: GET /{container-id}?fields=status,error_message → IN_PROGRESS|FINISHED|PUBLISHED|ERROR|EXPIRED(24h)
- 한도: GET /{user-id}/threads_publishing_limit?fields=quota_usage,config (24시간 250개, 캐러셀=1개)
- 조회: GET /{user-id}/threads?fields=id,text,timestamp,permalink,media_type
- 투표 (2026-12-04 확인): 컨테이너 poll_attachment={"option_a".."option_d"} (TEXT 전용, 2~4개, 각 1~25 UTF-8 바이트)
            GET /{media-id}?fields=poll_attachment{option_a,...,option_a_votes_percentage,...,total_votes,expiration_timestamp}
- 인사이트: GET /{media-id}/insights?metric=views,likes,replies,reposts,quotes,shares
            GET /{user-id}/threads_insights?metric=views,likes,replies,reposts,quotes,clicks,followers_count
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.publish.base import ErrorKind, PublishError, Publisher, classify
from app.utils.logger import get_logger, mask, register_secret
from app.utils.text import text_fingerprint
from app.utils.timeutil import parse

log = get_logger("threads")


class ThreadsClient(Publisher):
    def __init__(self, base_url: str, user_id: str, token: str, http: httpx.Client | None = None, timeout: float = 120):
        self.base = base_url.rstrip("/")
        self.user_id = user_id or "me"
        self.token = token
        register_secret(token)
        self.http = http or httpx.Client(timeout=timeout)

    # ---------------- 저수준 ----------------
    def _req(self, method: str, path: str, params: dict[str, Any] | None = None, data: dict[str, Any] | None = None,
             what: str = "") -> dict[str, Any]:
        url = f"{self.base}/{path.lstrip('/')}"
        q = dict(params or {})
        q["access_token"] = self.token
        try:
            r = self.http.request(method, url, params=q, data=data)
        except httpx.TimeoutException as exc:
            raise PublishError(f"{what} 시간 초과", ErrorKind.UNCERTAIN if method == "POST" else ErrorKind.TRANSIENT) from exc
        except httpx.HTTPError as exc:
            kind = ErrorKind.UNCERTAIN if method == "POST" and "publish" in path else ErrorKind.TRANSIENT
            raise PublishError(f"{what} 네트워크 오류: {mask(str(exc))}", kind) from exc
        try:
            body = r.json()
        except ValueError:
            body = {"raw": r.text[:300]}
        if r.status_code >= 400 or (isinstance(body, dict) and "error" in body):
            kind = classify(r.status_code, body)
            err = body.get("error", {}) if isinstance(body, dict) else {}
            code = err.get("code") if isinstance(err, dict) else None
            raise PublishError(f"{what} 실패 ({r.status_code}, {kind.value}): {mask(str(body)[:300])}", kind, r.status_code, code)
        return body

    # ---------------- 계정 ----------------
    def me(self) -> dict[str, Any]:
        return self._req("GET", "me", {"fields": "id,username"}, what="계정 조회")

    def publishing_limit(self) -> dict[str, Any]:
        data = self._req("GET", f"{self.user_id}/threads_publishing_limit", {"fields": "quota_usage,config"}, what="게시 한도 조회")
        rows = data.get("data") or [{}]
        return rows[0]

    # ---------------- 게시 ----------------
    def create_container(self, params: dict[str, Any]) -> str:
        data = {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in params.items() if v not in (None, "")}
        body = self._req("POST", f"{self.user_id}/threads", data=data, what=f"{params.get('media_type')} 컨테이너 생성")
        cid = str(body.get("id") or "")
        if not cid:
            raise PublishError(f"컨테이너 ID 없음: {body}", ErrorKind.UNKNOWN)
        return cid

    def container_status(self, container_id: str) -> dict[str, Any]:
        return self._req("GET", container_id, {"fields": "id,status,error_message"}, what="컨테이너 상태 조회")

    def wait_finished(self, container_id: str, interval: float, max_seconds: float) -> dict[str, Any]:
        deadline = time.monotonic() + max_seconds
        while True:
            st = self.container_status(container_id)
            status = st.get("status")
            if status in ("FINISHED", "PUBLISHED"):
                return st
            if status in ("ERROR", "EXPIRED"):
                raise PublishError(f"컨테이너 {status}: {st.get('error_message', '')}", ErrorKind.MEDIA)
            if time.monotonic() >= deadline:
                raise PublishError(f"컨테이너 처리 대기 시간 초과 ({status})", ErrorKind.TRANSIENT)
            time.sleep(interval)

    def publish(self, creation_id: str) -> str:
        body = self._req("POST", f"{self.user_id}/threads_publish", data={"creation_id": creation_id}, what="게시")
        mid = str(body.get("id") or "")
        if not mid:
            raise PublishError(f"게시 응답에 ID 없음: {body}", ErrorKind.UNCERTAIN)
        return mid

    def get_media(self, media_id: str) -> dict[str, Any]:
        return self._req("GET", media_id, {"fields": "id,permalink,timestamp,media_type,text,topic_tag"}, what="게시물 조회")

    def poll_result(self, media_id: str) -> dict[str, Any] | None:
        """투표 결과 조회 (내부 분석용). 투표가 없으면 None."""
        from app.content.poll import fields_query, parse_result

        return parse_result(self._req("GET", media_id, {"fields": fields_query()}, what="투표 결과 조회"))

    def list_threads(self, limit: int = 25, since: str | None = None) -> list[dict[str, Any]]:
        params = {"fields": "id,text,timestamp,permalink,media_type", "limit": limit}
        if since:
            params["since"] = since
        return self._req("GET", f"{self.user_id}/threads", params, what="최근 게시물 조회").get("data", [])

    def find_recent_by_fingerprint(self, fingerprint: str, since_ts: float) -> dict[str, Any] | None:
        """최근 게시물 중 같은 본문(앞부분 지문)이 있으면 돌려준다 → 중복 게시 방지·불확실한 게시 판정."""
        if not fingerprint:
            return None
        for item in self.list_threads(limit=25):
            ts = parse(item.get("timestamp"))
            if ts and ts.timestamp() < since_ts:
                continue
            fp = text_fingerprint(item.get("text") or "")
            n = min(len(fp), len(fingerprint), 60)
            if n >= 20 and fp[:n] == fingerprint[:n]:
                return item
        return None

    # ---------------- 인사이트 ----------------
    def media_insights(self, media_id: str, metrics: list[str]) -> dict[str, Any]:
        """지원되지 않거나 실패한 지표는 None. {metric: value|None, '_errors': {...}}"""
        out: dict[str, Any] = {m: None for m in metrics}
        errors: dict[str, str] = {}
        try:
            body = self._req("GET", f"{media_id}/insights", {"metric": ",".join(metrics)}, what="게시물 인사이트")
            for row in body.get("data", []):
                vals = row.get("values") or []
                v = vals[0].get("value") if vals else (row.get("total_value") or {}).get("value")
                out[row.get("name")] = v
        except PublishError as exc:
            if exc.kind == ErrorKind.AUTH:
                raise
            # 묶음 요청이 실패하면 지표별로 다시 시도해 지원되는 값만 받는다
            for m in metrics:
                try:
                    body = self._req("GET", f"{media_id}/insights", {"metric": m}, what=f"인사이트 {m}")
                    row = (body.get("data") or [{}])[0]
                    vals = row.get("values") or []
                    out[m] = vals[0].get("value") if vals else (row.get("total_value") or {}).get("value")
                except PublishError as e2:
                    if e2.kind == ErrorKind.AUTH:
                        raise
                    errors[m] = e2.kind.value
        out["_errors"] = errors
        return out

    def user_insights(self, metrics: list[str]) -> dict[str, Any]:
        out: dict[str, Any] = {m: None for m in metrics}
        errors: dict[str, str] = {}
        for m in metrics:
            try:
                body = self._req("GET", f"{self.user_id}/threads_insights", {"metric": m}, what=f"계정 인사이트 {m}")
                row = (body.get("data") or [{}])[0]
                if row.get("total_value"):
                    out[m] = row["total_value"].get("value")
                elif row.get("values"):
                    out[m] = sum(int(v.get("value") or 0) for v in row["values"])
            except PublishError as exc:
                if exc.kind == ErrorKind.AUTH:
                    raise
                errors[m] = exc.kind.value
        out["_errors"] = errors
        return out
