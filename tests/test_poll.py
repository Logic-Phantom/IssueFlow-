"""Threads 투표(poll_attachment): TEXT에만 첨부, 선택지 규칙, 정책 검사, 결과는 내부 DB에만 (공개 후속 글 없음)."""

from __future__ import annotations

import json
from datetime import timedelta, timezone

import pytest

from app.analytics.collector import collect
from app.content import poll as pollmod
from app.pipeline.daily import step_check, step_generate, step_render
from app.publish.service import PublishService
from app.quality.policy import check_policy
from app.quality.quality import check_quality
from app.schemas import PostFormat
from app.utils.timeutil import now


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("THREADS_PUBLISH_ENABLED", "true")


@pytest.fixture
def optional_poll(settings):
    """poll.required: false (지금 기본값) → 투표일/카드형 날을 나누고, 선택지가 거부되면 투표 없이 게시."""
    settings.raw["poll"]["required"] = False


@pytest.fixture
def required_poll(settings):
    """poll.required: true → 모든 글이 TEXT+투표."""
    settings.raw["poll"]["required"] = True


def _make(settings, db, fmt):
    cid, pkg = step_generate(settings, db, "2026-11-30", None, True, offline_research=True, force_format=fmt)
    if fmt != PostFormat.TEXT:
        step_render(settings, db, pkg)
    q, p = step_check(settings, db, pkg)
    assert q.passed and p.passed, (q.summary(), p.summary())
    return cid, pkg


def _created(fake):
    return [b for m, p, b in fake.calls if m == "POST" and p.endswith("/threads")]


def test_all_seed_polls_follow_official_limits(settings):
    for seed in settings.seeds:
        assert not pollmod.problems(settings, seed["poll"]), seed["id"]
        assert not any(ch.isdigit() for o in seed["poll"] for ch in o), seed["id"]  # 출처 없는 숫자 금지


def test_text_post_has_poll_attachment(settings, db, fake, public_host, live):
    cid, pkg = _make(settings, db, PostFormat.TEXT)
    assert pkg.draft.poll
    res = PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    assert res.status == "PUBLISHED"
    body = _created(fake)[0]
    att = json.loads(body["poll_attachment"])
    assert list(att) == pollmod.KEYS[: len(pkg.draft.poll)] and list(att.values()) == pkg.draft.poll


@pytest.mark.parametrize("fmt", [PostFormat.IMAGE, PostFormat.CAROUSEL])
def test_media_posts_never_get_poll(settings, db, fake, public_host, live, fmt):
    """공식 문서: 투표는 텍스트 전용 게시물에만. 다른 형식에 넣으면 API 오류."""
    cid, _ = _make(settings, db, fmt)
    PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    assert all("poll_attachment" not in b for b in _created(fake))


def test_poll_disabled_by_config(settings, db, fake, public_host, live):
    settings.raw["poll"]["enabled"] = False
    cid, _ = _make(settings, db, PostFormat.TEXT)
    PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    assert "poll_attachment" not in _created(fake)[0]


def test_dry_run_payload_includes_poll(settings, db, public_host):
    cid, _ = _make(settings, db, PostFormat.TEXT)
    res = PublishService(settings, db, None, public_host).publish(cid, live=False)
    assert res.status == "READY" and "poll_attachment" in res.payloads[0]


def test_invalid_poll_blocks_quality(settings, db):
    _, pkg = step_generate(settings, db, "2026-11-30", None, True, offline_research=True, force_format=PostFormat.TEXT)
    pkg.draft.poll = ["가" * 26, "나"]
    rep = check_quality(settings, pkg)
    assert not rep.passed and any(c.name == "투표 선택지" for c in rep.failures())
    pkg.draft.poll = ["하나뿐"]
    assert not check_quality(settings, pkg).passed


def test_poll_options_get_policy_check(settings, db):
    _, pkg = step_generate(settings, db, "2026-11-30", None, True, offline_research=True, force_format=PostFormat.TEXT)
    pkg.draft.poll = ["맘충 때문", "잘 모르겠다"]
    assert any(c.name == "집단 비하·혐오 표현" for c in check_policy(settings, pkg).failures())
    pkg.draft.poll = ["대부분 그렇다", "3명 중 1명"]
    assert any(c.name.startswith("출처 없는 수치") for c in check_policy(settings, pkg).failures())


def test_gemini_poll_cleaned(settings):
    assert pollmod.clean(settings, ["그렇다", "아니다"]) == ["그렇다", "아니다"]
    assert pollmod.clean(settings, ["그렇다"]) == []
    assert pollmod.clean(settings, ["a", "b", "c", "d", "e"]) == []
    assert pollmod.clean(settings, ["같다", "같다"]) == []
    assert pollmod.clean(settings, "그렇다") == []


def test_option_length_is_utf8_bytes(settings):
    """2026-12-07 실측: Threads는 선택지를 UTF-8 바이트로 센다 (한글 1자=3바이트, 25바이트까지)."""
    assert not pollmod.problems(settings, ["a" * 25, "예"])
    assert not pollmod.problems(settings, ["가나다라마바사아a", "예"])       # 25바이트
    assert pollmod.problems(settings, ["가나다라마바사아 a", "예"])          # 26바이트
    assert pollmod.problems(settings, ["가나다라마바사아자", "예"])          # 9자 27바이트


@pytest.mark.parametrize("options", [
    ["노동의 성실함을 지킨다", "자산 증식의 속도를 쫓는다"],               # 2026-12-05 실게시 거부
    ["성실함이 여전히 가장 중요하다", "구조적 격차가 더 큰 원인이다"],       # 2026-12-07 실게시 거부
])
def test_rejected_gemini_options_are_dropped(settings, options):
    """글자 수로는 25자 이하라 통과했던 선택지: 이제 버리고 투표 없이 게시한다."""
    assert pollmod.problems(settings, options)
    assert pollmod.clean(settings, options) == []


def test_poll_rejected_by_api_posts_without_poll(settings, db, fake, public_host, live, optional_poll):
    """검사를 빠져나간 선택지를 API가 거부해도(규칙 변경 등) 그날 글은 투표 없이 게시된다. 재시도는 한 번뿐."""
    cid, pkg = _make(settings, db, PostFormat.TEXT)
    settings.raw["poll"]["option_max_bytes"] = 100  # 로컬 검사가 놓친 상황을 흉내
    db.update("content_posts", {"id": cid}, {"draft_json": json.dumps(
        {**json.loads(db.one("SELECT draft_json FROM content_posts WHERE id = ?", (cid,))["draft_json"]),
         "poll": ["노동의 성실함을 지킨다", "자산 증식의 속도를 쫓는다"]}, ensure_ascii=False)})
    res = PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    assert res.status == "PUBLISHED"
    created = _created(fake)
    assert len(created) == 2 and "poll_attachment" in created[0] and "poll_attachment" not in created[1]
    assert json.loads(db.one("SELECT draft_json FROM content_posts WHERE id = ?", (cid,))["draft_json"])["poll"] == []
    assert db.one("SELECT 1 FROM publish_attempts WHERE status = 'poll_rejected'")


def test_poll_results_saved_internally_only(settings, db, fake, public_host, live, monkeypatch):
    """결과는 암호화 DB(poll_results)에만. 후속 글·답글을 게시하지 않는다. 마감 뒤에는 더 조회하지 않는다."""
    cid, pkg = _make(settings, db, PostFormat.TEXT)
    PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    posts_before = len(_created(fake))
    fake.poll_expiration = (now() + timedelta(hours=24)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
    res = collect(settings, db, fake.client())
    assert res["polls"] == 1
    row = db.one("SELECT * FROM poll_results WHERE content_id = ?", (cid,))
    assert json.loads(row["options"]) == pkg.draft.poll and row["total_votes"] == 30 and row["final"] == 0
    monkeypatch.setenv("ISSUEFLOW_NOW", (now() + timedelta(hours=25)).isoformat())
    fake.poll_votes = 41
    collect(settings, db, fake.client())
    row = db.one("SELECT * FROM poll_results WHERE content_id = ?", (cid,))
    assert row["final"] == 1 and row["total_votes"] == 41
    assert collect(settings, db, fake.client())["polls"] == 0  # 마감 확정 뒤 재조회 없음
    assert len(_created(fake)) == posts_before  # 결과로 새 글·답글을 올리지 않는다
    assert not any("reply_to_id" in b or "quote_post_id" in b for b in _created(fake))


def test_parse_result_only_ab():
    r = pollmod.parse_result({"poll_attachment": {"option_a": "예", "option_b": "아니오", "option_a_votes_percentage": 0.7,
                                                  "option_b_votes_percentage": 0.3, "total_votes": 10,
                                                  "expiration_timestamp": "2026-12-05T07:00:00+0000"}})
    assert r == {"options": ["예", "아니오"], "percentages": [0.7, 0.3], "total_votes": 10, "expiration": "2026-12-05T07:00:00+0000"}
    assert pollmod.parse_result({"id": "1"}) is None


# ---------------- 투표일 선정 ----------------
def _cand(settings, seed_id, discussion):
    from app.schemas import TopicCandidate

    s = next(x for x in settings.seeds if x["id"] == seed_id)
    return TopicCandidate(seed_id=s["id"], category=s["category"], topic=s["topic"], title=s["title"],
                          keywords=s["keywords"], discussion=discussion)


def _past_poll_day(db, run_date, poll=True, status="PUBLISHED"):
    db.insert("content_posts", {"run_date": run_date, "seed_id": "x", "category": "economy", "topic": "x", "title": "x",
                                "structure": "G", "format": "TEXT", "writer": "offline", "text": "x",
                                "draft_json": json.dumps({"poll": ["예", "아니오"] if poll else []}), "keywords": [],
                                "status": status, "created_at": run_date, "updated_at": run_date})


def test_debate_score_weights(settings):
    hot = pollmod.debate_score(settings, 0.95, True, "G")
    calm = pollmod.debate_score(settings, 0.95, False, "A")
    assert hot >= settings.get("poll.day.min_debate_score") > calm


def test_hot_topic_becomes_poll_day(settings, db, optional_poll):
    """대립 구도가 있고 토론성이 높은 주제 → TEXT + 투표."""
    from app.content.composer import write_content

    for i in range(5):  # 토론성 0.95 × 0.6 + 대립 구도 0.2 = 0.77 ≥ 0.75 → 전개 유형과 무관하게 투표일
        pkg = write_content(settings, db, _cand(settings, "date_cost_balance", 0.95), [], f"2026-12-{10 + i}", None, True)
        assert pkg.format == PostFormat.TEXT and pkg.draft.poll
        assert any(n.startswith("투표일") for n in pkg.notes)


def test_calm_topic_is_card_day_never_text(settings, db, optional_poll):
    """논쟁 점수가 낮은 날은 카드형(IMAGE·CAROUSEL·VIDEO)만, 투표 선택지도 남기지 않는다."""
    from app.content.composer import write_content

    for i in range(6):
        pkg = write_content(settings, db, _cand(settings, "salary_vs_living", 0.5), [], f"2026-12-{10 + i}", None, True)
        assert pkg.format != PostFormat.TEXT and pkg.draft.poll == []


def test_no_consecutive_poll_days(settings, db, optional_poll):
    _past_poll_day(db, "2026-12-09")
    ok, why = pollmod.decide_poll_day(settings, db, "2026-12-10", ["예", "아니오"], 0.95, True, "G")
    assert not ok and "연속" in why
    ok, _ = pollmod.decide_poll_day(settings, db, "2026-12-11", ["예", "아니오"], 0.95, True, "G")
    assert ok


def test_weekly_poll_cap(settings, db, optional_poll):
    for d in ("2026-12-03", "2026-12-05", "2026-12-07"):
        _past_poll_day(db, d)
    ok, why = pollmod.decide_poll_day(settings, db, "2026-12-09", ["예", "아니오"], 0.95, True, "G")
    assert not ok and "최근 7일" in why
    ok, _ = pollmod.decide_poll_day(settings, db, "2026-12-11", ["예", "아니오"], 0.95, True, "G")  # 12-03이 창 밖
    assert ok


def test_review_required_and_pollless_text_do_not_count(settings, db, optional_poll):
    _past_poll_day(db, "2026-12-09", status="REVIEW_REQUIRED")
    _past_poll_day(db, "2026-12-08", poll=False)
    assert pollmod.decide_poll_day(settings, db, "2026-12-10", ["예", "아니오"], 0.95, True, "G")[0]


def test_poll_day_needs_valid_options(settings, db, optional_poll):
    assert not pollmod.decide_poll_day(settings, db, "2026-12-10", [], 0.95, True, "G")[0]
    assert not pollmod.decide_poll_day(settings, db, "2026-12-10", ["가" * 26, "나"], 0.95, True, "G")[0]


def test_card_day_switched_to_text_gets_no_poll(settings, db, fake, public_host, live, monkeypatch, optional_poll):
    """카드형 날 콘텐츠가 나중에 TEXT로 바뀌어도(호스팅 불가·렌더 실패) 투표가 붙지 않는다."""
    from app.content.composer import write_content
    from app.pipeline.daily import save_package

    pkg = write_content(settings, db, _cand(settings, "salary_vs_living", 0.5), [], "2026-11-30", None, True)
    assert pkg.format != PostFormat.TEXT
    pkg.format, pkg.slides = PostFormat.TEXT, []
    cid = save_package(db, pkg, None, "salary_vs_living")
    pkg.content_id = cid
    step_check(settings, db, pkg)
    PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    assert "poll_attachment" not in _created(fake)[0]


def test_resume_failed_day_with_old_rule_options(settings, db, fake, public_host, live, monkeypatch, optional_poll):
    """2026-12-07 재현: 예전 규칙(글자 수)으로 저장된 선택지 때문에 FAILED → 다음 실행이 투표 없이 게시한다 (검수 보류로 멈추지 않음)."""
    from app.pipeline.daily import run_today
    from app.utils.timeutil import today_kst

    monkeypatch.setenv("ISSUEFLOW_NOW", now().replace(hour=12, minute=40).isoformat())
    cid, _ = step_generate(settings, db, today_kst(), None, True, offline_research=True, force_format=PostFormat.TEXT)
    draft = json.loads(db.one("SELECT draft_json FROM content_posts WHERE id = ?", (cid,))["draft_json"])
    draft["poll"] = ["성실함이 여전히 가장 중요하다", "구조적 격차가 더 큰 원인이다"]
    db.update("content_posts", {"id": cid}, {"draft_json": json.dumps(draft, ensure_ascii=False), "status": "FAILED"})
    s = run_today(settings, db, live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda s: None)
    assert s.status == "PUBLISHED", s.steps
    assert all("poll_attachment" not in b for b in _created(fake)) and len(_created(fake)) == 1


# ---------------- 매일 투표 필수 (poll.required: true) ----------------
def _set_poll(db, cid, options, **cols):
    draft = json.loads(db.one("SELECT draft_json FROM content_posts WHERE id = ?", (cid,))["draft_json"])
    db.update("content_posts", {"id": cid}, {"draft_json": json.dumps({**draft, "poll": options}, ensure_ascii=False), **cols})


def test_required_every_seed_every_day_is_text_with_poll(settings, db, required_poll):
    """어떤 주제든, 연속된 날이든 항상 TEXT + 투표."""
    from app.content.composer import write_content

    assert pollmod.required(settings)
    for i, seed in enumerate(settings.seeds):
        day = f"2027-{1 + i // 28:02d}-{1 + i % 28:02d}"
        pkg = write_content(settings, db, _cand(settings, seed["id"], 0.1), [], day, None, True)
        assert pkg.format == PostFormat.TEXT and pkg.draft.poll == seed["poll"], seed["id"]
        _past_poll_day(db, day)


def test_required_missing_poll_blocks_quality(settings, db, required_poll):
    _, pkg = _make(settings, db, PostFormat.TEXT)
    pkg.draft.poll = []
    assert any(c.name == "투표 필수" for c in check_quality(settings, pkg).failures())


@pytest.mark.parametrize("second,expected", [
    (["찬성한다", "반대한다"], ["찬성한다", "반대한다"]),                                # 다시 쓴 초안의 선택지를 쓴다
    (["구조적 격차가 더 큰 원인이다", "성실함이 여전히 중요하다"], "default"),            # 또 길면 기본 선택지
])
def test_required_bad_gemini_poll_is_rewritten_then_defaulted(settings, db, monkeypatch, second, expected, required_poll):
    import httpx

    from app.ai.gemini import GeminiClient
    from app.content.composer import offline_draft, write_content

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    cand = _cand(settings, "newlywed_house_by_man", 0.97)
    base = offline_draft(settings, cand, []).model_dump()
    prompts = []

    def handler(req):
        prompts.append(json.loads(req.content)["contents"][0]["parts"][0]["text"])
        poll = ["성실함이 여전히 가장 중요하다", "아니다"] if len(prompts) == 1 else second
        body = json.dumps({**base, "poll": poll}, ensure_ascii=False)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": body}]}}]})

    g = GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    pkg = write_content(settings, db, cand, [], "2026-12-28", g, True)
    assert pkg.writer == "gemini" and "투표 필수" in prompts[1]
    assert pkg.draft.poll == (settings.get("poll.default_options") if expected == "default" else expected)
    assert check_quality(settings, pkg).passed


def test_required_api_rejection_uses_default_options(settings, db, fake, public_host, live, required_poll):
    cid, _ = _make(settings, db, PostFormat.TEXT)
    settings.raw["poll"]["option_max_bytes"] = 100  # 로컬 검사가 놓친 상황을 흉내
    _set_poll(db, cid, ["노동의 성실함을 지킨다", "자산 증식의 속도를 쫓는다"])
    res = PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    assert res.status == "PUBLISHED"
    created, default = _created(fake), settings.get("poll.default_options")
    assert len(created) == 2 and list(json.loads(created[1]["poll_attachment"]).values()) == default
    assert json.loads(db.one("SELECT draft_json FROM content_posts WHERE id = ?", (cid,))["draft_json"])["poll"] == default


def test_required_never_posts_without_poll(settings, db, fake, public_host, live, required_poll):
    """기본 선택지까지 API가 거부하면 투표 없는 글을 올리지 않고 실패로 남긴다."""
    cid, _ = _make(settings, db, PostFormat.TEXT)
    settings.raw["poll"]["option_max_bytes"] = 100
    settings.raw["poll"]["default_options"] = ["노동의 성실함을 지킨다", "자산 증식의 속도를 쫓는다"]
    _set_poll(db, cid, ["성실함이 여전히 가장 중요하다", "구조적 격차가 더 큰 원인이다"])
    res = PublishService(settings, db, fake.client(), public_host, sleep=lambda s: None).publish(cid, live=True)
    assert res.status == "FAILED" and not fake.posts
    assert all("poll_attachment" in b for b in _created(fake))


@pytest.mark.parametrize("stored", [[], ["성실함이 여전히 가장 중요하다", "구조적 격차가 더 큰 원인이다"]])
def test_required_resume_fills_poll(settings, db, fake, public_host, live, monkeypatch, stored, required_poll):
    """투표 필수로 바꾸기 전에 만든 글을 이어받아도 투표를 붙여 게시한다."""
    from app.pipeline.daily import run_today
    from app.utils.timeutil import today_kst

    monkeypatch.setenv("ISSUEFLOW_NOW", now().replace(hour=12, minute=40).isoformat())
    cid, _ = step_generate(settings, db, today_kst(), None, True, offline_research=True, force_format=PostFormat.TEXT)
    _set_poll(db, cid, stored, status="FAILED")
    s = run_today(settings, db, live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda s: None)
    assert s.status == "PUBLISHED", s.steps
    assert list(json.loads(_created(fake)[0]["poll_attachment"]).values()) == settings.get("poll.default_options")
