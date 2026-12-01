"""Threads 게시 (가짜 Graph API): 형식별 게시, AI 표시, 게시 ID 확인, 타임아웃 중복 방지, 오류 분류, 재시작."""

from __future__ import annotations

import json

import pytest

from app.pipeline.daily import step_check, step_generate, step_render
from app.publish.base import ErrorKind, classify
from app.publish.service import PublishService
from app.schemas import PostFormat


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("THREADS_PUBLISH_ENABLED", "true")


def _make(settings, db, fmt, run_date="2026-11-30"):
    cid, pkg = step_generate(settings, db, run_date, None, True, offline_research=True, force_format=fmt)
    if fmt != PostFormat.TEXT:
        step_render(settings, db, pkg)
    q, p = step_check(settings, db, pkg)
    assert q.passed and p.passed, (q.summary(), p.summary())
    return cid


def _svc(settings, db, fake, host):
    return PublishService(settings, db, fake.client(), host, sleep=lambda s: None)


def _created(fake):
    return [b for m, p, b in fake.calls if m == "POST" and p.endswith("/threads")]


def test_text_publish(settings, db, fake, public_host, live):
    """완료 기준 11·15: TEXT 게시 + 실제 게시 ID 확인."""
    cid = _make(settings, db, PostFormat.TEXT)
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED" and res.media_id == fake.posts[0]["id"]
    assert res.permalink.startswith("https://www.threads.com/")
    body = _created(fake)[0]
    assert body["media_type"] == "TEXT" and body["topic_tag"] and "is_made_with_ai" in body
    assert fake.count("GET", res.media_id) == 1  # 게시 후 게시물 조회로 ID 확인
    q = db.one("SELECT * FROM publish_queue WHERE content_id = ?", (cid,))
    assert q["status"] == "PUBLISHED" and q["threads_media_id"] == res.media_id and q["mode"] == "live"
    assert db.one("SELECT status FROM content_posts WHERE id = ?", (cid,))["status"] == "PUBLISHED"


def test_image_publish(settings, db, fake, public_host, live):
    """완료 기준 12."""
    cid = _make(settings, db, PostFormat.IMAGE)
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED"
    body = _created(fake)[0]
    assert body["media_type"] == "IMAGE" and body["image_url"].startswith("https://media.example.test/")
    assert len(public_host.uploaded) == 1


def test_carousel_publish_ai_flag_on_parent_only(settings, db, fake, public_host, live, monkeypatch):
    """완료 기준 13·8: 자식 컨테이너 → 처리 확인 → 부모 CAROUSEL(+is_made_with_ai) → 게시."""
    monkeypatch.setitem(settings.raw["threads"], "made_with_ai", True)
    cid = _make(settings, db, PostFormat.CAROUSEL)
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED", res.detail
    created = _created(fake)
    kids, parent = created[:-1], created[-1]
    assert 4 <= len(kids) <= 7 and all(k["is_carousel_item"] == "true" and "is_made_with_ai" not in k for k in kids)
    assert parent["media_type"] == "CAROUSEL" and parent["is_made_with_ai"] == "true"
    assert len(parent["children"].split(",")) == len(kids)
    assert fake.count("POST", "/threads_publish") == 1


def test_video_publish(settings, db, fake, public_host, live):
    """완료 기준 14."""
    cid = _make(settings, db, PostFormat.VIDEO)
    assets = db.all("SELECT kind FROM content_assets WHERE content_id = ?", (cid,))
    assert any(a["kind"] == "video" for a in assets)
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED"
    body = _created(fake)[0]
    assert body["media_type"] == "VIDEO" and body["video_url"].endswith(".mp4")


def test_publish_timeout_no_duplicate(settings, db, fake, public_host, live):
    """완료 기준 16: 게시 POST가 응답 없이 끊겨도(실제로는 게시됨) 다시 보내지 않고 조회로 확인."""
    cid = _make(settings, db, PostFormat.TEXT)
    fake.fail_publish_timeout_once = True
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED"
    assert fake.count("POST", "/threads_publish") == 1 and len(fake.posts) == 1
    attempts = [r["step"] for r in db.all("SELECT step FROM publish_attempts")]
    assert "publish" in attempts and "verify" in attempts


def test_transient_error_retries_same_container(settings, db, fake, public_host, live):
    cid = _make(settings, db, PostFormat.TEXT)
    fake.fail_publish_5xx = 1
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED" and len(fake.posts) == 1
    assert len(_created(fake)) == 1  # 컨테이너를 새로 만들지 않고 같은 컨테이너로 재시도


def test_never_republish_and_daily_limit(settings, db, fake, public_host, live):
    svc = _svc(settings, db, fake, public_host)
    cid = _make(settings, db, PostFormat.TEXT)
    assert svc.publish(cid, live=True).status == "PUBLISHED"
    again = svc.publish(cid, live=True)
    assert again.status == "SKIPPED" and len(fake.posts) == 1
    cid2 = _make(settings, db, PostFormat.TEXT, run_date="2026-11-30")
    res = svc.publish(cid2, live=True)
    assert res.status == "SKIPPED" and "하루 한도" in res.detail and len(fake.posts) == 1


def test_lost_db_still_no_duplicate(settings, db, fake, public_host, live):
    """동일 워크플로가 두 번 실행됐는데 DB 기록이 사라진 경우: Threads 최근 게시물에서 같은 본문을 찾아 게시하지 않는다."""
    cid = _make(settings, db, PostFormat.TEXT)
    _svc(settings, db, fake, public_host).publish(cid, live=True)
    db.execute("DELETE FROM publish_queue")
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED" and "중복" in res.detail and len(fake.posts) == 1
    assert fake.count("POST", "/threads_publish") == 1


def test_restart_after_crash_mid_publish(settings, db, fake, public_host, live):
    """완료 기준 22·23: PUBLISHING 상태로 중단된 실행 → 재시작 시 조회로 판정 (재전송 없음)."""
    cid = _make(settings, db, PostFormat.TEXT)
    client = fake.client()
    svc = PublishService(settings, db, client, public_host, sleep=lambda s: None)
    q = svc.queue_row(cid)
    container = client.create_container({"media_type": "TEXT", "text": db.one("SELECT text FROM content_posts WHERE id=?", (cid,))["text"]})
    client.publish(container)  # 게시는 됐는데 기록 전에 프로세스가 죽었다고 가정
    db.update("publish_queue", {"id": q["id"]}, {"status": "PUBLISHING", "container_id": container, "mode": "live"})
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED" and len(fake.posts) == 1 and fake.count("POST", "/threads_publish") == 1


def test_restart_when_container_finished_but_not_published(settings, db, fake, public_host, live):
    cid = _make(settings, db, PostFormat.TEXT)
    client = fake.client()
    svc = PublishService(settings, db, client, public_host, sleep=lambda s: None)
    q = svc.queue_row(cid)
    container = client.create_container({"media_type": "TEXT", "text": "x"})
    db.update("publish_queue", {"id": q["id"]}, {"status": "PROCESSING", "container_id": container, "mode": "live"})
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "PUBLISHED" and len(fake.posts) == 1
    assert len(_created(fake)) == 1  # 기존 컨테이너 재사용


def test_review_required_never_published(settings, db, fake, public_host, live):
    cid = _make(settings, db, PostFormat.TEXT)
    db.update("content_posts", {"id": cid}, {"status": "REVIEW_REQUIRED"})
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "REVIEW_REQUIRED" and not fake.posts


def test_publish_flag_off_blocks(settings, db, fake, public_host):
    cid = _make(settings, db, PostFormat.TEXT)
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "BLOCKED" and not fake.calls


def test_dry_run_builds_payload_only(settings, db, fake, public_host):
    cid = _make(settings, db, PostFormat.CAROUSEL)
    res = PublishService(settings, db, None, public_host).publish(cid, live=False)
    assert res.status == "READY" and res.payloads[-1]["media_type"] == "CAROUSEL"
    assert not fake.calls and not public_host.uploaded


def test_quota_exhausted_stops(settings, db, fake, public_host, live):
    cid = _make(settings, db, PostFormat.TEXT)
    fake.quota_usage = 250
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "FAILED" and not fake.posts


def test_token_expired_is_auth_error(settings, db, fake, public_host, live):
    """완료 기준 18: 만료 토큰 → AUTH 분류, 재시도하지 않음."""
    cid = _make(settings, db, PostFormat.TEXT)
    fake.token_expired = True
    res = _svc(settings, db, fake, public_host).publish(cid, live=True)
    assert res.status == "FAILED" and "AUTH" in res.detail
    q = db.one("SELECT error_kind FROM publish_queue WHERE content_id = ?", (cid,))
    assert q["error_kind"] == "AUTH"


def test_no_public_host_blocks_media_post(settings, db, fake, live):
    from app.media_host.local import LocalHost

    cid = _make(settings, db, PostFormat.IMAGE)
    res = PublishService(settings, db, fake.client(), LocalHost(settings), sleep=lambda s: None).publish(cid, live=True)
    assert res.status == "FAILED" and not fake.posts


@pytest.mark.parametrize("status,body,kind", [
    (401, {"error": {"code": 190, "type": "OAuthException", "message": "Session has expired"}}, ErrorKind.AUTH),
    (400, {"error": {"code": 190, "message": "Error validating access token"}}, ErrorKind.AUTH),
    (403, {"error": {"code": 10, "message": "Application does not have permission"}}, ErrorKind.PERMISSION),
    (400, {"error": {"code": 4, "message": "Application request limit reached"}}, ErrorKind.RATE_LIMIT),
    (429, {}, ErrorKind.RATE_LIMIT),
    (500, {"error": {"code": 2, "is_transient": True}}, ErrorKind.TRANSIENT),
    (503, {}, ErrorKind.TRANSIENT),
    (400, {"error": {"code": 100, "message": "THREADS_API__LINK_LIMIT_EXCEEDED"}}, ErrorKind.VALIDATION),
])
def test_error_classification(status, body, kind):
    """완료 기준 17."""
    assert classify(status, body) == kind


def test_force_daily_allows_test_post(settings, db, fake, public_host, live):
    """testpost 명령용: 하루 한도를 넘겨 다른 콘텐츠를 올릴 수 있지만, 같은 콘텐츠 재게시는 여전히 막힌다."""
    svc = _svc(settings, db, fake, public_host)
    c1 = _make(settings, db, PostFormat.TEXT)
    assert svc.publish(c1, live=True).status == "PUBLISHED"
    c2 = _make(settings, db, PostFormat.IMAGE)
    assert svc.publish(c2, live=True, force_daily=True).status == "PUBLISHED"
    assert svc.publish(c2, live=True, force_daily=True).status == "SKIPPED"
    assert len(fake.posts) == 2


def test_testpost_cli_refuses_when_flag_off(settings):
    from app.main import main

    assert main(["testpost", "--format", "TEXT"]) == 1
