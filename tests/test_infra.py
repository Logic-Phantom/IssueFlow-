"""OAuth·토큰, Gemini 무료 한도, 상태 암호화·복원, 미디어 호스팅 한도, 성과 수집, 전체 파이프라인, 워크플로, 대시보드."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import yaml

from app.ai.gemini import GeminiClient
from app.ai.usage import QuotaExceeded, UsageLedger
from app.config import ROOT
from app.database.db import Database
from app.publish.oauth import TokenManager, fingerprint
from app.schemas import PostFormat
from app.utils.timeutil import iso, now


# ---------------------------------------------------------------- OAuth·토큰
def _oauth_transport(log: list):
    def handler(req: httpx.Request) -> httpx.Response:
        log.append((req.method, req.url.path, dict(req.url.params), req.content.decode()))
        if req.url.path == "/oauth/access_token":
            body = parse_qs(req.content.decode())
            if body.get("code") != ["GOODCODE"]:
                return httpx.Response(400, json={"error_type": "OAuthException", "code": 400, "error_message": "Matching code was not found or was already used"})
            return httpx.Response(200, json={"access_token": "SHORTTOKEN_aaaaaaaaaaaa", "token_type": "bearer", "user_id": 777})
        if req.url.path == "/access_token":
            assert req.url.params["grant_type"] == "th_exchange_token"
            return httpx.Response(200, json={"access_token": "LONGTOKEN_bbbbbbbbbbbbbb", "token_type": "bearer", "expires_in": 5183944})
        if req.url.path == "/refresh_access_token":
            assert req.url.params["grant_type"] == "th_refresh_token"
            return httpx.Response(200, json={"access_token": "REFRESHED_cccccccccccccc", "token_type": "bearer", "expires_in": 5183944})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_oauth_full_flow_and_encrypted_store(settings, db, monkeypatch):
    """완료 기준 9: 인증 URL → 코드 교환 → 장기 토큰 → 암호화 저장 → 갱신. 원문은 DB에 남지 않는다."""
    monkeypatch.setenv("THREADS_APP_ID", "123")
    monkeypatch.setenv("THREADS_APP_SECRET", "appsecret_xyz123456")
    monkeypatch.setenv("STATE_DB_KEY", "test-state-key")
    log: list = []
    tm = TokenManager(settings, db, http=httpx.Client(transport=_oauth_transport(log)))
    url, state = tm.authorize_url()
    q = parse_qs(urlparse(url).query)
    assert url.startswith("https://threads.com/oauth/authorize") and q["response_type"] == ["code"]
    assert set(q["scope"][0].split(",")) == {"threads_basic", "threads_content_publish", "threads_manage_insights"}
    assert tm.code_from_redirect("https://localhost:8765/callback?code=GOODCODE#_") == "GOODCODE"
    short = tm.exchange_code("GOODCODE")
    long_ = tm.to_long_lived(short["access_token"])
    saved = tm.save_initial(long_["access_token"], long_["expires_in"])
    assert saved["saved"]
    raw = (settings.data_dir / "secrets" / "threads_token.enc").read_bytes()
    assert b"LONGTOKEN" not in raw  # 암호화됨
    info = tm.current()
    assert info.token == "LONGTOKEN_bbbbbbbbbbbbbb" and info.source == "store"
    dump = json.dumps(db.all("SELECT * FROM token_metadata"))
    assert "LONGTOKEN" not in dump and fingerprint("LONGTOKEN_bbbbbbbbbbbbbb") in dump
    # 24시간 안에는 갱신하지 않는다
    assert tm.refresh()["status"] == "skipped"
    monkeypatch.setenv("ISSUEFLOW_NOW", (now() + timedelta(days=8)).isoformat())
    res = tm.refresh()
    assert res["status"] == "refreshed" and tm.current().token == "REFRESHED_cccccccccccccc"
    # 사용자가 GitHub Secret을 새 토큰으로 바꾸면 그 토큰을 쓴다
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "BRANDNEW_dddddddddddddd")
    assert tm.current().token == "BRANDNEW_dddddddddddddd"


def test_oauth_bad_code(settings, db, monkeypatch):
    from app.publish.base import PublishError

    tm = TokenManager(settings, db, http=httpx.Client(transport=_oauth_transport([])))
    with pytest.raises(PublishError):
        tm.exchange_code("WRONG")


def test_token_status_and_expiry_detection(settings, db, fake, monkeypatch):
    """완료 기준 10(모의)·18: /me 성공이면 valid, 190이면 expired."""
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "ENVTOKEN_eeeeeeeeeeeeee")
    tm = TokenManager(settings, db)
    st = tm.status(lambda tok: fake.client(tok))
    assert st["status"] == "valid" and st["username"] == "issueflow_tester"
    assert db.one("SELECT username FROM threads_accounts")["username"] == "issueflow_tester"
    fake.token_expired = True
    st = tm.status(lambda tok: fake.client(tok))
    assert st["status"] == "expired"
    assert db.one("SELECT status FROM token_metadata")["status"] == "expired"


def test_token_warning_near_expiry(settings, db, fake, monkeypatch):
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "ENVTOKEN_ffffffffffffff")
    tm = TokenManager(settings, db)
    tm.record("ENVTOKEN_ffffffffffffff", "env", refreshed_at=iso(now() - timedelta(days=50)), expires_at=iso(now() + timedelta(days=5)), status="valid")
    st = tm.status(lambda tok: fake.client(tok))
    assert st["days_left"] < 6 and "warning" in st
    assert tm.needs_refresh(tm.current())


def test_secrets_masked_in_logs(monkeypatch):
    from app.utils.logger import mask, register_secret

    monkeypatch.setenv("THREADS_APP_SECRET", "supersecretvalue123")
    register_secret("THAAvery_long_token_value_for_test")
    text = "url?access_token=abcdef123456&client_secret=supersecretvalue123 THAAvery_long_token_value_for_test"
    out = mask(text)
    assert "abcdef123456" not in out and "supersecretvalue123" not in out and "THAAvery_long_token" not in out


# ---------------------------------------------------------------- Gemini 무료 한도
def test_gemini_quota_exceeded_stops(settings, db, monkeypatch):
    """완료 기준 2: 429 → 그날 차단, 유료 모델로 넘어가지 않음, 오프라인 작성기로 계속."""
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota"}})

    from app.config import reset_settings_cache, get_settings

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(QuotaExceeded):
        g.generate("hi")
    assert UsageLedger(db).is_blocked("gemini") and not g.available
    free = [settings.get("gemini.model"), *settings.get("gemini.fallback_models")]
    assert [c.rsplit("/", 1)[-1].split(":")[0] for c in calls] == free  # 설정에 적은 무료 모델만 한 번씩
    with pytest.raises(QuotaExceeded):
        g.generate("again")
    assert len(calls) == len(free)  # 차단 후에는 호출 자체를 하지 않음
    # 파이프라인은 오프라인으로 계속 만든다
    from app.pipeline.daily import step_generate

    cid, pkg = step_generate(settings, db, "2026-11-30", g, True, offline_research=True)
    assert pkg.writer == "offline" and cid


@pytest.mark.parametrize("status", [429, 400, 500])
def test_gemini_falls_back_to_next_free_model(settings, db, monkeypatch, status):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    monkeypatch.setattr("app.ai.gemini.time.sleep", lambda s: None)
    second = settings.get("gemini.fallback_models")[0]
    calls = []

    def handler(req):
        calls.append(req)
        if second not in req.url.path:
            return httpx.Response(status, json={"error": {"message": "x"}})
        return httpx.Response(200, json={"modelVersion": second, "candidates": [{"content": {"parts": [{"text": "ok"}]}}]})

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert g.generate("비밀 프롬프트") == "ok"
    assert g.last == {"model_requested": settings.get("gemini.model"), "model_actual": second, "fallback_used": True, "status": "PASS"}
    assert "generationConfig" not in json.loads(calls[-1].content)
    assert g.available and UsageLedger(db).calls_today("gemini") == len(calls)  # 대체 호출도 하루 상한에 센다


@pytest.mark.parametrize("busy", ["503", "timeout"])
def test_gemini_busy_model_leaves_budget_for_writing(settings, db, monkeypatch, busy):
    """2026-12-23~28: 혼잡한 첫 모델을 두 번씩 불러 주제 단계에서 상한 3회를 다 쓰고 본문은 시드로 나갔다.

    상한은 그대로 두고, 실패한 모델은 같은 실행에서 다시 부르지 않아 주제와 본문을 모두 쓴다."""
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    monkeypatch.setattr("app.ai.gemini.time.sleep", lambda s: None)
    first, second = settings.get("gemini.model"), settings.get("gemini.fallback_models")[0]
    calls = []

    def handler(req):
        model = req.url.path.split("/models/")[1].split(":")[0]
        calls.append(model)
        if model == first:
            if busy == "timeout":
                raise httpx.ReadTimeout("busy", request=req)
            return httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})
        return httpx.Response(200, json={"modelVersion": model, "candidates": [{"content": {"parts": [{"text": "[]"}]}}]})

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert g.generate_json("주제") == [] and g.generate_json("본문") == []
    assert calls == [first, second, second] and len(calls) <= int(settings.get("gemini.max_calls_per_run"))
    g2 = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    g2.generate_json("다음 실행")
    assert calls[3] == first  # 다음 실행에서는 첫 모델부터 다시 시도한다


def test_gemini_two_busy_models_still_write_and_rewrite(settings, db, monkeypatch):
    """무료 모델 두 개가 동시에 혼잡해도 상한 안에서 주제·본문·수정까지 부른다 (max_calls_per_run 3 → 5)."""
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    monkeypatch.setattr("app.ai.gemini.time.sleep", lambda s: None)
    models = [settings.get("gemini.model"), *settings.get("gemini.fallback_models")]
    calls = []

    def handler(req):
        model = req.url.path.split("/models/")[1].split(":")[0]
        calls.append(model)
        if model != models[-1]:
            return httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})
        return httpx.Response(200, json={"modelVersion": model, "candidates": [{"content": {"parts": [{"text": "[]"}]}}]})

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    for step in ("주제", "본문", "수정"):
        assert g.generate_json(step) == []
    assert calls == [*models, models[-1], models[-1]]


def test_gemini_single_model_still_retries_once(settings, db, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    monkeypatch.setattr("app.ai.gemini.time.sleep", lambda s: None)
    settings.raw["gemini"]["fallback_models"] = []
    n = {"i": 0}

    def handler(req):
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(503, json={})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert g.generate_json("x") == {} and n["i"] == 2


def test_gemini_daily_and_run_limits(settings, db, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    ok = lambda req: httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{\"a\": 1}"}]}}]})
    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(ok)))
    for _ in range(int(settings.get("gemini.max_calls_per_run"))):
        assert g.generate_json("x") == {"a": 1}
    with pytest.raises(QuotaExceeded):
        g.generate("over run limit")
    UsageLedger(db).add("gemini", calls=100)
    g2 = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(ok)))
    with pytest.raises(QuotaExceeded):
        g2.generate("over day limit")


def test_gemini_request_and_parts_for_3x(settings, db, monkeypatch, caplog):
    """3.x 형식: 폐지된 temperature를 보내지 않고, 생각 조각은 버리고, 나뉜 답변은 이어 붙이고, 모델이 바뀌면 경고한다."""
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    bodies = []

    def handler(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"modelVersion": "gemini-other-lite", "candidates": [{"content": {"parts": [
            {"text": "생각 중", "thought": True}, {"text": "{\"a\":"}, {"text": " 1}", "thoughtSignature": "sig"}]}}]})

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr("app.ai.gemini.log.propagate", True)
    with caplog.at_level("INFO"):
        assert g.generate_json("x") == {"a": 1}
    assert bodies[0]["generationConfig"] == {"responseMimeType": "application/json"}
    assert "gemini-other-lite" in caplog.text
    assert g.last["model_actual"] == "gemini-other-lite" and g.last["fallback_used"] is False  # 조용한 교체와 폴백을 구분


def test_gemini_empty_answer_is_error(settings, db, monkeypatch):
    from app.ai.gemini import GeminiError

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    only_thought = lambda req: httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "생각", "thought": True}]}}]})
    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(only_thought)))
    with pytest.raises(GeminiError):
        g.generate("x")


def test_gemini_writer_output_validated(settings, db, monkeypatch):
    """Gemini 초안도 같은 품질·정책 검사를 거치고, 숫자를 지어내면 검수 보류."""
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    draft = {"title": "회사 회식은 왜 아직도 업무의 연장일까", "hook": "퇴근 시간이 지났는데 회식 자리는 끝나지 않는다.",
             "problem": "참석이 자유라고 하지만 빠지면 눈치가 보인다.", "claim": "자유라는 말과 실제 분위기가 다르면 그건 업무다.",
             "perspectives": ["팀워크를 다지는 시간이라는 의견도 있다.", "하지만 원하지 않는 사람에게는 보상 없는 근무다."],
             "core": "회식 문화는 회사 회식의 참석 여부보다 거절할 수 있는 분위기가 핵심이다.", "conclusion": "거절해도 괜찮은 회식이 진짜 자유다.",
             "question": "회식, 업무라고 보시나요?", "keywords": ["회식", "직장 문화"],
             "contrast": {"left_label": "회사가 말하는 회식", "left": "자유 참석", "right_label": "실제 회식", "right": "빠지면 눈치"},
             "scene": ["금요일 저녁 여섯 시.", "팀장이 말한다. \"다들 가지?\""], "reversal": ""}
    def handler(req):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(draft, ensure_ascii=False)}]}}]})
    from app.content.composer import write_content
    from app.quality.policy import check_policy
    from app.quality.quality import check_quality
    from app.schemas import TopicCandidate

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    cand = TopicCandidate(category="workplace", topic="회식", title=draft["title"], source="gemini")
    pkg = write_content(settings, db, cand, [], "2026-11-30", g, True, PostFormat.TEXT)
    assert pkg.writer == "gemini" and pkg.made_with_ai is True
    assert check_quality(settings, pkg).passed and check_policy(settings, pkg).passed
    draft["problem"] = "직장인 67%가 회식을 업무로 느낀다."
    g2 = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    pkg = write_content(settings, db, cand, [], "2026-11-30", g2, True, PostFormat.CAROUSEL)
    assert not check_policy(settings, pkg).passed


# ---------------------------------------------------------------- 상태 저장·복원
def test_state_encrypt_restore_roundtrip(settings, db, tmp_path, monkeypatch):
    """완료 기준 22: 암호화 DB를 state 폴더에 저장 → 새 환경에서 복원하면 이력이 그대로."""
    from app.database.state import StateError, restore, save

    db.insert("system_logs", {"level": "INFO", "event": "marker", "detail": "x", "created_at": iso()})
    with pytest.raises(StateError):
        save(settings, tmp_path / "state")  # 키 없으면 공개 브랜치에 저장하지 않음
    monkeypatch.setenv("STATE_DB_KEY", "k-123")
    save(settings, tmp_path / "state")
    enc = (tmp_path / "state" / "issueflow.db.enc").read_bytes()
    assert b"SQLite format" not in enc and b"marker" not in enc
    st = json.loads((tmp_path / "state" / "status.json").read_text(encoding="utf-8"))
    assert set(st) == {"date", "status", "updated_at"}  # 정시 트리거용 비민감 상태만 평문
    settings.db_path.unlink()
    restore(settings, tmp_path / "state")
    assert Database(settings.db_path).one("SELECT event FROM system_logs WHERE event='marker'")
    monkeypatch.setenv("STATE_DB_KEY", "wrong")
    from app.utils.crypto import CryptoError

    with pytest.raises(CryptoError):
        restore(settings, tmp_path / "state")


def test_schema_has_all_tables(db):
    need = {"topics", "research_sources", "content_posts", "content_assets", "content_versions", "design_templates", "render_jobs",
            "quality_reports", "policy_reports", "publish_queue", "publish_attempts", "threads_accounts", "token_metadata",
            "performance_snapshots", "provider_usage", "daily_operations", "system_logs", "schema_migrations"}
    assert need <= set(db.tables())
    assert db.migrate() == []  # 다시 실행해도 안전


# ---------------------------------------------------------------- 미디어 호스팅
def test_github_pages_quota_and_no_overwrite(settings, tmp_path, monkeypatch):
    """완료 기준 19: 무료 한도를 넘으면 업로드 중단, 기존 파일 덮어쓰지 않음."""
    from app.media_host.base import HostQuotaExceeded
    from app.media_host.github_pages import GitHubPagesHost

    pages = tmp_path / "pages"
    (pages / ".git").mkdir(parents=True)
    settings.raw["media_host"]["github_pages"]["worktree"] = str(pages)
    settings.raw["media_host"]["github_pages"]["max_total_bytes"] = 1000
    host = GitHubPagesHost(settings)
    host._checked = (True, "test")  # Pages 공개 여부 확인은 건너뜀
    f = tmp_path / "a.jpg"
    f.write_bytes(b"x" * 600)
    (pages / "media" / "2026-11-30").mkdir(parents=True)
    (pages / "media" / "2026-11-30" / "a.jpg").write_bytes(b"y" * 600)
    with pytest.raises(HostQuotaExceeded):
        host.upload_many([(f, "2026-11-30/a.jpg")])
    assert host._target("2026-11-30/a.jpg").name == "a-1.jpg"
    assert (pages / "media" / "2026-11-30" / "a.jpg").read_bytes() == b"y" * 600


def test_r2_sigv4_signature_shape(monkeypatch):
    from datetime import datetime, timezone

    from app.media_host.cloudflare_r2 import sigv4_headers

    h = sigv4_headers("PUT", "acc.r2.cloudflarestorage.com", "/bucket/media/a.jpg", "UNSIGNED", "AKID", "SECRET",
                      now=datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert h["x-amz-date"] == "20261130T000000Z"
    assert h["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKID/20261130/auto/s3/aws4_request")
    h2 = sigv4_headers("PUT", "acc.r2.cloudflarestorage.com", "/bucket/media/a.jpg", "UNSIGNED", "AKID", "SECRET",
                       now=datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert h == h2  # 결정적


def test_r2_requires_config(settings):
    from app.media_host.cloudflare_r2 import R2Host

    ok, why = R2Host(settings).available()
    assert not ok and "CLOUDFLARE_R2_BUCKET" in why


def test_public_url_wait(settings):
    from app.media_host.base import HostError, MediaHost

    seen = {"n": 0}

    def handler(req):
        seen["n"] += 1
        return httpx.Response(200 if seen["n"] >= 2 else 404)
    MediaHost().wait_public(["https://x.test/a.jpg"], timeout=5, http=httpx.Client(transport=httpx.MockTransport(handler)), interval=0)
    with pytest.raises(HostError):
        MediaHost().wait_public(["https://x.test/b.jpg"], timeout=0, http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404))), interval=0)


# ---------------------------------------------------------------- 성과
def test_insights_collection_and_report(settings, db, fake, public_host, monkeypatch):
    """완료 기준 20: 24h·72h 스냅샷, 지원 안 되는 지표는 NULL, 표본 부족은 판단 보류."""
    from app.analytics.collector import collect
    from app.analytics.report import build_report, optimize, to_markdown
    from app.pipeline.daily import step_check, step_generate
    from app.publish.service import PublishService

    monkeypatch.setenv("THREADS_PUBLISH_ENABLED", "true")
    cid, pkg = step_generate(settings, db, "2026-11-30", None, True, offline_research=True, force_format=PostFormat.TEXT)
    step_check(settings, db, pkg)
    PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    res = collect(settings, db, fake.client())
    assert res["snapshots"] == 1  # 아직 24시간 전 → 누적만
    monkeypatch.setenv("ISSUEFLOW_NOW", (now() + timedelta(hours=73)).isoformat())
    res = collect(settings, db, fake.client())
    kinds = {r["kind"] for r in db.all("SELECT kind FROM performance_snapshots WHERE content_id = ?", (cid,))}
    assert {"h24", "h72", "cumulative"} <= kinds and "d7" not in kinds
    snap = db.one("SELECT * FROM performance_snapshots WHERE content_id = ? AND kind = 'h72'", (cid,))
    assert snap["views"] == 1500 and snap["replies"] == 12 and snap["shares"] is None and snap["profile_views"] is None
    st = json.loads(snap["status"])
    assert st["shares"] != "ok" and st["profile_views"] == "unsupported"
    collect(settings, db, fake.client())
    assert db.one("SELECT COUNT(*) AS n FROM performance_snapshots WHERE content_id = ? AND kind = 'h72'", (cid,))["n"] == 1
    acct = db.one("SELECT * FROM performance_snapshots WHERE kind LIKE 'account:%'")
    assert acct["followers_count"] == 120 and acct["views"] == 25
    rep = build_report(settings, db)
    assert rep["basis"] == "h72" and rep["by_category"][0]["judgement"].startswith("판단 보류")
    assert "판단 보류" in to_markdown(rep)
    assert optimize(settings, db)["applied"] is False


def test_optimizer_bounded(settings, db):
    from app.analytics.report import optimize

    for i in range(12):
        cat = "economy" if i < 6 else "wealth"
        cid = db.insert("content_posts", {"run_date": f"2026-10-{i + 1:02d}", "category": cat, "topic": "t", "title": f"t{i}", "structure": "A",
                                          "format": "TEXT", "writer": "offline", "text": "x", "draft_json": "{}", "status": "PUBLISHED",
                                          "created_at": "x", "updated_at": "x"})
        db.insert("publish_queue", {"content_id": cid, "run_date": "x", "status": "PUBLISHED", "mode": "live", "published_at": "2026-10-01T07:00:00+09:00", "updated_at": "x"})
        db.insert("performance_snapshots", {"content_id": cid, "kind": "h72", "collected_at": "x", "views": 10000 if cat == "economy" else 100})
    res = optimize(settings, db)
    assert res["applied"] and res["multipliers"]["economy"] == 1.2 and res["multipliers"]["wealth"] == 0.8
    assert db.kv_get("optimizer.category_multipliers")["economy"] == 1.2


# ---------------------------------------------------------------- 파이프라인
def test_offline_full_pipeline_without_keys(settings, db):
    """완료 기준 1: API 키 없이 오프라인 샘플 제작 (dry-run)."""
    from app.pipeline.daily import run_today

    s = run_today(settings, db, live=False, offline_research=True)
    assert s.status == "READY", s.steps
    c = db.one("SELECT * FROM content_posts WHERE id = ?", (s.content_id,))
    assert c["status"] == "READY" and c["writer"] == "offline"
    if c["format"] != "TEXT":
        assert db.one("SELECT COUNT(*) AS n FROM content_assets WHERE content_id = ?", (s.content_id,))["n"] >= 1
    # 같은 날 다시 실행하면 새로 만들지 않는다
    s2 = run_today(settings, db, live=False, offline_research=True)
    assert s2.content_id == s.content_id
    assert db.one("SELECT COUNT(*) AS n FROM content_posts")["n"] == 1


def test_pipeline_restart_live(settings, db, fake, public_host, monkeypatch):
    """완료 기준 23: 같은 날 여러 번(07:00·12:40·19:40) 실행돼도 게시는 1번."""
    from app.pipeline.daily import run_today

    monkeypatch.setenv("THREADS_PUBLISH_ENABLED", "true")
    monkeypatch.setenv("ISSUEFLOW_NOW", now().replace(hour=7, minute=5).isoformat())
    kw = dict(live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda s: None)
    s1 = run_today(settings, db, **kw)
    assert s1.status == "PUBLISHED", s1.steps
    s2 = run_today(settings, db, **kw)
    s3 = run_today(settings, db, **kw)
    assert s2.status == s3.status == "SKIPPED"
    assert len(fake.posts) == 1 and fake.count("POST", "/threads_publish") == 1


def test_publish_window(settings, monkeypatch):
    from app.scheduler.scheduler import publish_window

    base = now()
    assert not publish_window(settings, base.replace(hour=6, minute=59)).can_publish
    assert publish_window(settings, base.replace(hour=7, minute=0)).can_publish
    assert publish_window(settings, base.replace(hour=19, minute=40)).can_publish
    assert not publish_window(settings, base.replace(hour=23, minute=30)).can_publish  # 늦은 cron → 다음 날


def test_late_cron_waits(settings, db, fake, public_host, monkeypatch):
    from app.pipeline.daily import run_today

    monkeypatch.setenv("THREADS_PUBLISH_ENABLED", "true")
    monkeypatch.setenv("ISSUEFLOW_NOW", now().replace(hour=23, minute=50).isoformat())
    s = run_today(settings, db, live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda s: None)
    assert s.status == "WAITING" and not fake.posts


# ---------------------------------------------------------------- 워크플로·CLI·대시보드
def test_workflows_valid():
    """완료 기준 21(정적 검사): cron 07:00 KST = 22:00 UTC, concurrency, 게시 기본 false."""
    wf = yaml.safe_load((ROOT / ".github/workflows/daily.yml").read_text(encoding="utf-8"))
    on = wf.get(True) or wf.get("on")
    crons = [c["cron"] for c in on["schedule"]]
    assert "0 22 * * *" in crons
    assert wf["concurrency"]["group"] == "issueflow-state" and wf["concurrency"]["cancel-in-progress"] is False
    assert "vars.THREADS_PUBLISH_ENABLED || 'false'" in wf["jobs"]["run"]["env"]["THREADS_PUBLISH_ENABLED"]
    ins = yaml.safe_load((ROOT / ".github/workflows/insights.yml").read_text(encoding="utf-8"))
    assert ins["concurrency"]["group"] == "issueflow-state"
    yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))


def test_cli_smoke(settings, capsys):
    from app.main import main

    assert main(["init"]) == 0
    assert main(["topic", "-n", "5"]) == 0
    assert main(["generate", "--offline", "--format", "TEXT"]) == 0
    assert main(["check"]) == 0
    assert main(["publish", "--dry-run"]) == 0
    assert main(["queue"]) == 0
    assert main(["status"]) == 0
    assert main(["analytics", "report"]) == 0
    assert main(["publish", "--live"]) == 1  # 게시 플래그 꺼짐
    out = capsys.readouterr().out
    assert "THREADS_PUBLISH_ENABLED" in out


def test_dashboard_pages(settings, db):
    from fastapi.testclient import TestClient

    from app.dashboard.server import create_app
    from app.pipeline.daily import run_today

    s = run_today(settings, db, live=False, offline_research=True)
    client = TestClient(create_app())
    r = client.get("/")
    assert r.status_code == 200 and "ISSUE FLOW" in r.text and "다음 게시" in r.text
    r = client.get(f"/content/{s.content_id}")
    assert r.status_code == 200 and "게시 설명 미리보기" in r.text
    a = db.one("SELECT id FROM content_assets WHERE content_id = ? LIMIT 1", (s.content_id,))
    if a:
        assert client.get(f"/asset/{a['id']}").status_code == 200
    assert client.post("/actions/publish_live").status_code == 403  # 게시 플래그 꺼짐


def test_github_pages_not_enabled_falls_back(settings, tmp_path, monkeypatch):
    """Pages가 꺼져 있으면 호스트 사용 불가 → 파이프라인은 TEXT로 게시한다."""
    from app.media_host import github_pages
    from app.media_host.github_pages import GitHubPagesHost

    pages = tmp_path / "pages"
    (pages / ".git").mkdir(parents=True)
    settings.raw["media_host"]["github_pages"]["worktree"] = str(pages)
    monkeypatch.setattr(GitHubPagesHost, "_commit_push", lambda self, m: None)
    monkeypatch.setattr(github_pages.httpx, "head", lambda *a, **k: httpx.Response(404))
    ok, why = GitHubPagesHost(settings).available()
    assert not ok and "Pages" in why and (pages / "pages-check.txt").exists()


def test_early_cron_waits_until_start(settings):
    from app.scheduler.scheduler import wait_seconds_before_start

    base = now()
    assert 115 <= wait_seconds_before_start(settings, 45, base.replace(hour=6, minute=58, second=0)) <= 130
    assert wait_seconds_before_start(settings, 45, base.replace(hour=5, minute=0)) == 0  # 너무 이르면 기다리지 않음
    assert wait_seconds_before_start(settings, 45, base.replace(hour=7, minute=1)) == 0


def _load_dispatch():
    import importlib.util

    spec = importlib.util.spec_from_file_location("dispatch_daily", ROOT / "scripts" / "dispatch_daily.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_dispatch_uses_rest_only_and_dispatches():
    """2026-12-02 장애 재발 방지: GraphQL을 쓰는 gh run list / gh workflow run 대신 gh api(REST)만 쓴다."""
    from datetime import datetime, timezone

    mod = _load_dispatch()
    calls = []

    def runner(args):
        calls.append(args)
        if "status.json" in args[-1]:
            return 0, '{"date": "2026-12-01", "status": "PUBLISHED"}', ""
        if args[-1].endswith("runs?per_page=10"):
            return 0, json.dumps({"workflow_runs": [{"created_at": "2026-12-01T21:54:32Z", "status": "completed"}]}), ""
        return 0, "", ""
    now_ = datetime(2026, 12, 1, 22, 3, tzinfo=timezone.utc)
    code, msg = mod.run("o/r", runner=runner, now=now_)
    assert (code, msg) == (0, "dispatched")
    assert all(c[0] == "api" for c in calls)  # REST만
    assert calls[-1][:3] == ["api", "-X", "POST"] and "inputs[mode]=today" in calls[-1]


def test_dispatch_skips_when_published_or_running():
    from datetime import datetime, timezone

    mod = _load_dispatch()
    now_ = datetime(2026, 12, 1, 22, 3, tzinfo=timezone.utc)
    pub = lambda a: (0, '{"date": "2026-12-02", "status": "PUBLISHED"}', "") if "status.json" in a[-1] else (0, "{}", "")
    assert mod.run("o/r", runner=pub, now=now_) == (0, "already_published")
    def running(a):
        if "status.json" in a[-1]:
            return 1, "", "404"
        return 0, json.dumps({"workflow_runs": [{"created_at": "2026-12-01T22:01:00Z", "status": "in_progress"}]}), ""
    assert mod.run("o/r", runner=running, now=now_) == (0, "already_running")
    denied = lambda a: (1, "", "HTTP 403") if "runs" in a[-1] else (1, "", "404")
    assert mod.run("o/r", runner=denied, now=now_)[0] == 2


def test_resume_rerenders_missing_files(settings, db, fake, public_host, monkeypatch):
    """2026-12-02 장애 재현: 06:58 실행이 만든 콘텐츠를 다음 실행(새 서버, output 없음)이 이어받아도 다시 렌더해 게시한다."""
    import shutil

    from app.pipeline.daily import run_today

    monkeypatch.setenv("THREADS_PUBLISH_ENABLED", "true")
    monkeypatch.setenv("ISSUEFLOW_NOW", now().replace(hour=6, minute=58).isoformat())
    kw = dict(live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda s: None)
    s1 = run_today(settings, db, **kw, force_format=PostFormat.CAROUSEL)
    assert s1.status == "WAITING" and not fake.posts
    shutil.rmtree(settings.output_dir)  # 다음 실행은 다른 서버
    monkeypatch.setenv("ISSUEFLOW_NOW", now().replace(hour=7, minute=40).isoformat())
    s2 = run_today(settings, db, **kw)
    assert s2.status == "PUBLISHED", s2.steps
    assert any("다시 렌더" in x for x in s2.steps) and len(fake.posts) == 1
