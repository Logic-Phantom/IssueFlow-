"""테스트 공통: 임시 data/output 폴더, 비밀값 비우기, 가짜 Threads API (httpx.MockTransport)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app.config import get_settings, reset_settings_cache
from app.database.db import Database

SECRET_VARS = ["GEMINI_API_KEY", "THREADS_ACCESS_TOKEN", "THREADS_USER_ID", "THREADS_APP_ID", "THREADS_APP_SECRET",
               "STATE_DB_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_R2_ACCESS_KEY_ID", "CLOUDFLARE_R2_SECRET_ACCESS_KEY",
               "CLOUDFLARE_R2_BUCKET", "CLOUDFLARE_R2_PUBLIC_URL", "ECOS_API_KEY", "THREADS_PUBLISH_ENABLED", "ISSUEFLOW_NOW"]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for v in SECRET_VARS:
        monkeypatch.setenv(v, "")  # 로컬 .env 값이 테스트에 섞이지 않게 빈 값으로 고정
    monkeypatch.setenv("ISSUEFLOW_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ISSUEFLOW_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("ISSUEFLOW_REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("ISSUEFLOW_MEDIA_HOST", "local")
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def settings():
    s = get_settings()
    s.raw["threads"]["container_wait_seconds"] = 0
    s.raw["threads"]["status_poll_interval"] = 0
    s.raw["threads"]["status_poll_max_seconds"] = 1
    s.raw["schedule"]["retry"]["delay_minutes"] = [0, 0]
    s.raw["content"]["style"] = "essay"  # 기존 테스트는 논설형 기준. 사연형은 story_settings를 쓴다 (test_story.py)
    s.raw["trends"]["enabled"] = False  # 테스트는 실제 뉴스 RSS를 부르지 않는다 (트렌드 테스트는 가짜 RSS로 켠다)
    return s


@pytest.fixture
def story_settings(settings):
    settings.raw["content"]["style"] = "story"
    return settings


@pytest.fixture
def db(settings):
    return Database(settings.db_path)


class FakeThreads:
    """Threads Graph API 흉내. 컨테이너·게시물·호출 기록을 메모리에 둔다."""

    def __init__(self):
        self.containers: dict[str, dict] = {}
        self.posts: list[dict] = []
        self.calls: list[tuple[str, str, dict]] = []
        self.seq = 1000
        self.fail_publish_timeout_once = False   # 게시 POST 후 응답 유실 (실제로는 게시됨)
        self.fail_publish_5xx = 0                # 게시 POST 5xx 횟수 (게시 안 됨)
        self.token_expired = False
        self.quota_usage = 0
        self.insights_unsupported = {"shares"}
        self.container_status_seq: dict[str, list[str]] = {}
        self.poll_votes = 30
        self.poll_expiration = "2099-01-01T00:00:00+0000"

    def _id(self) -> str:
        self.seq += 1
        return str(self.seq)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/v1.0/")[-1]
        params = dict(request.url.params)
        body = {k: v[0] for k, v in parse_qs(request.content.decode()).items()} if request.content else {}
        self.calls.append((request.method, path, body or params))
        if self.token_expired:
            return httpx.Response(400, json={"error": {"message": "Error validating access token: Session has expired",
                                                       "type": "OAuthException", "code": 190}})
        if request.method == "GET" and path == "me":
            return httpx.Response(200, json={"id": "777", "username": "issueflow_tester"})
        if request.method == "POST" and path.endswith("/threads"):
            mt = body.get("media_type")
            if mt == "CAROUSEL":
                kids = body.get("children", "").split(",")
                if len(kids) < 2 or any(self.containers.get(k, {}).get("status") != "FINISHED" for k in kids):
                    return httpx.Response(400, json={"error": {"message": "children not ready", "code": 100}})
            if body.get("is_carousel_item") == "true" and "is_made_with_ai" in body:
                return httpx.Response(400, json={"error": {"message": "is_made_with_ai not allowed on carousel item", "code": 100}})
            if body.get("poll_attachment"):  # 실제 API와 같게: 선택지는 UTF-8 1~25바이트 (2026-12-07 실측)
                opts = json.loads(body["poll_attachment"]).values()
                if any(not 1 <= len(str(o).encode("utf-8")) <= 25 for o in opts):
                    return httpx.Response(400, json={"error": {
                        "message": "Invalid parameter", "code": 100, "type": "OAuthException", "error_subcode": 4279063,
                        "is_transient": False, "error_user_title": "Poll Option Has Invalid Length",
                        "error_user_msg": "Options for poll attachments must have between 1 and 25 characters, inclusive."}})
            cid = self._id()
            self.containers[cid] = {"status": "FINISHED", "params": body}
            return httpx.Response(200, json={"id": cid})
        if request.method == "POST" and path.endswith("/threads_publish"):
            cid = body["creation_id"]
            c = self.containers.get(cid)
            if not c or c["status"] not in ("FINISHED",):
                return httpx.Response(400, json={"error": {"message": f"container {c and c['status']}", "code": 24}})
            if self.fail_publish_5xx > 0:
                self.fail_publish_5xx -= 1
                return httpx.Response(500, json={"error": {"message": "temporary", "code": 2, "is_transient": True}})
            mid = self._id()
            c["status"] = "PUBLISHED"
            post = {"id": mid, "text": c["params"].get("text", ""), "permalink": f"https://www.threads.com/@issueflow_tester/post/{mid}",
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime()), "media_type": c["params"].get("media_type"),
                    "poll": c["params"].get("poll_attachment", "")}
            self.posts.insert(0, post)
            if self.fail_publish_timeout_once:
                self.fail_publish_timeout_once = False
                raise httpx.ReadTimeout("simulated timeout after publish", request=request)
            return httpx.Response(200, json={"id": mid})
        if request.method == "GET" and path.endswith("/threads_publishing_limit"):
            return httpx.Response(200, json={"data": [{"quota_usage": self.quota_usage, "config": {"quota_total": 250, "quota_duration": 86400}}]})
        if request.method == "GET" and path.endswith("/threads_insights"):
            m = params.get("metric")
            if m == "followers_count":
                return httpx.Response(200, json={"data": [{"name": m, "total_value": {"value": 120}}]})
            if m == "clicks":
                return httpx.Response(200, json={"data": [{"name": m, "total_value": {"value": 3}}]})
            return httpx.Response(200, json={"data": [{"name": m, "values": [{"value": 10}, {"value": 15}]}]})
        if request.method == "GET" and path.endswith("/insights"):
            ms = params.get("metric", "").split(",")
            if any(m in self.insights_unsupported for m in ms) and len(ms) > 1:
                return httpx.Response(400, json={"error": {"message": "metric not supported", "code": 100}})
            if any(m in self.insights_unsupported for m in ms):
                return httpx.Response(400, json={"error": {"message": "metric not supported", "code": 100}})
            vals = {"views": 1500, "likes": 40, "replies": 12, "reposts": 3, "quotes": 1}
            return httpx.Response(200, json={"data": [{"name": m, "values": [{"value": vals.get(m, 0)}]} for m in ms]})
        if request.method == "GET" and path.endswith("/threads"):
            return httpx.Response(200, json={"data": [{k: v for k, v in p.items() if k != "poll"} for p in self.posts[: int(params.get("limit", 25))]]})
        if request.method == "GET" and path in self.containers:
            seq = self.container_status_seq.get(path)
            if seq:
                return httpx.Response(200, json={"id": path, "status": seq.pop(0)})
            return httpx.Response(200, json={"id": path, "status": self.containers[path]["status"]})
        if request.method == "GET" and any(p["id"] == path for p in self.posts):
            p = next(p for p in self.posts if p["id"] == path)
            if "poll_attachment" in params.get("fields", ""):
                opts = json.loads(p.get("poll") or "{}")
                if not opts:
                    return httpx.Response(200, json={"id": path})
                pct = {f"{k}_votes_percentage": round(1 / len(opts), 2) for k in opts}
                return httpx.Response(200, json={"id": path, "poll_attachment": {
                    **opts, **pct, "total_votes": self.poll_votes, "expiration_timestamp": self.poll_expiration}})
            return httpx.Response(200, json={k: v for k, v in p.items() if k != "poll"})
        return httpx.Response(404, json={"error": {"message": f"unknown {request.method} {path}", "code": 100}})

    def client(self, token: str = "TESTTOKEN123456"):
        from app.publish.threads import ThreadsClient

        return ThreadsClient("https://graph.threads.com/v1.0", "777", token, http=httpx.Client(transport=httpx.MockTransport(self.handler)))

    def count(self, method: str, suffix: str) -> int:
        return sum(1 for m, p, _ in self.calls if m == method and p.endswith(suffix))


@pytest.fixture
def fake():
    return FakeThreads()


class PublicFakeHost:
    """공개 URL을 주는 가짜 호스트 (업로드 기록만)."""

    name = "fake_public"
    is_public = True

    def __init__(self):
        self.uploaded: list[str] = []

    def available(self):
        return True, "fake"

    def upload_many(self, files):
        from app.media_host.base import Uploaded

        out = []
        for p, key in files:
            self.uploaded.append(key)
            out.append(Uploaded(key, f"https://media.example.test/{key}", Path(p).stat().st_size))
        return out

    def cleanup(self, file_id):
        pass


@pytest.fixture
def public_host():
    return PublicFakeHost()


def fake_ecos_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")
        stat, start = parts[-5], parts[-3]
        if stat == "722Y001":
            return httpx.Response(200, json={"StatisticSearch": {"row": [
                {"TIME": "202609", "DATA_VALUE": "2.75", "STAT_NAME": "한국은행 기준금리", "UNIT_NAME": "연%"},
                {"TIME": "202610", "DATA_VALUE": "2.5", "STAT_NAME": "한국은행 기준금리", "UNIT_NAME": "연%"}]}})
        if stat == "901Y009":
            if start == "202510":
                return httpx.Response(200, json={"StatisticSearch": {"row": [{"TIME": "202510", "DATA_VALUE": "100.0", "STAT_NAME": "소비자물가지수"}]}})
            return httpx.Response(200, json={"StatisticSearch": {"row": [{"TIME": "202610", "DATA_VALUE": "102.1", "STAT_NAME": "소비자물가지수"}]}})
        return httpx.Response(200, json={"RESULT": {"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}})
    return httpx.MockTransport(handler)


@pytest.fixture
def ecos():
    from app.research.ecos import EcosClient

    return EcosClient("https://ecos.bok.or.kr/api", http=httpx.Client(transport=fake_ecos_transport()), key="test")
