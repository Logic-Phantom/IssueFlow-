"""품질 검사 실패 시 재작성·같은 날 재생성 (2026-12-13 비유형 제목 → 하루 종일 REVIEW_REQUIRED 재발 방지)."""

from __future__ import annotations

from app.content.composer import offline_draft, write_content
from app.quality.policy import check_policy
from app.quality.quality import check_quality
from app.schemas import PostFormat, TopicCandidate

BAD_TITLE = "흐르는 강물 위의 조각배"  # 비유만 있는 제목: 본문과 2-gram이 거의 겹치지 않는다


class FakeGemini:
    available = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.prompts: list[str] = []

    def generate_json(self, prompt):
        self.prompts.append(prompt)
        return self.responses.pop(0)


def _cand(settings):
    s = settings.seeds[0]
    return TopicCandidate(seed_id=s["id"], category=s["category"], topic=s["topic"], title=s["title"], keywords=s["keywords"])


def _good(settings, cand):
    d = offline_draft(settings, cand, []).model_dump()
    d.pop("facts", None)
    d["contrast"] = d.get("contrast") or {"left_label": "한쪽", "left": "부담이 너무 크다고 본다", "right_label": "다른 쪽", "right": "선택의 문제라고 본다"}
    d["scene"] = d.get("scene") or ["퇴근길에 문득 떠올린 생각이다", "주변 사람들도 비슷한 고민을 한다"]
    d["reversal"] = d.get("reversal") or "당연하다고 여긴 기준이 사실은 최근에 생긴 것이다"
    d["poll"] = ["그렇다", "아니다"]
    return d


def test_quality_fail_is_rewritten_with_feedback(settings, db):
    cand = _cand(settings)
    good = _good(settings, cand)
    bad = {**good, "title": BAD_TITLE}
    g = FakeGemini([bad, good])
    pkg = write_content(settings, db, cand, [], "2026-12-13", g, media_ok=False, force_format=PostFormat.TEXT)
    assert len(g.prompts) == 2
    assert "제목-본문 일치" in g.prompts[1] and "품질 검사에서 떨어졌다" in g.prompts[1]
    assert pkg.draft.title == good["title"]
    assert any(n.startswith("품질 재작성 1회") for n in pkg.notes)
    assert check_quality(settings, pkg).passed and check_policy(settings, pkg).passed


def test_rewrite_stops_after_attempts(settings, db):
    cand = _cand(settings)
    bad = {**_good(settings, cand), "title": BAD_TITLE}
    g = FakeGemini([bad] * 5)
    pkg = write_content(settings, db, cand, [], "2026-12-13", g, media_ok=False, force_format=PostFormat.TEXT)
    assert len(g.prompts) == 1 + int(settings.get("quality.rewrite_attempts"))
    assert not check_quality(settings, pkg).passed  # 기준을 낮춰 통과시키지 않는다 → 그대로 검수 보류로 간다


def test_policy_fail_is_not_rewritten(settings, db):
    cand = _cand(settings)
    bad = {**_good(settings, cand), "title": BAD_TITLE}
    bad["core"] = bad["core"] + " 실제로 73%가 그렇게 답했다."  # 출처 없는 수치 = 정책 위반
    g = FakeGemini([bad, bad])
    pkg = write_content(settings, db, cand, [], "2026-12-13", g, media_ok=False, force_format=PostFormat.TEXT)
    assert not check_policy(settings, pkg).passed
    assert len(g.prompts) == 1  # 정책 위반은 사람이 본다


def _hold(db, cid, policy_ok=True):
    db.execute("UPDATE content_posts SET status = 'REVIEW_REQUIRED' WHERE id = ?", (cid,))
    db.execute("UPDATE quality_reports SET passed = 0 WHERE content_id = ?", (cid,))
    if not policy_ok:
        db.execute("UPDATE policy_reports SET passed = 0 WHERE content_id = ?", (cid,))


def test_quality_only_hold_regenerates_next_run(settings, db):
    from app.pipeline.daily import run_today

    s1 = run_today(settings, db, live=False, offline_research=True)
    _hold(db, s1.content_id)
    s2 = run_today(settings, db, live=False, offline_research=True)
    assert s2.content_id != s1.content_id and s2.status == "READY" and s2.exit_code == 0, s2.steps
    # 하루 재생성 한도(1회)를 넘으면 다시 사람 확인으로
    _hold(db, s2.content_id)
    s3 = run_today(settings, db, live=False, offline_research=True)
    assert s3.content_id == s2.content_id and s3.exit_code == 3


def test_policy_hold_still_needs_human(settings, db):
    from app.pipeline.daily import run_today

    s1 = run_today(settings, db, live=False, offline_research=True)
    _hold(db, s1.content_id, policy_ok=False)
    s2 = run_today(settings, db, live=False, offline_research=True)
    assert s2.content_id == s1.content_id and s2.exit_code == 3
    assert db.one("SELECT COUNT(*) AS n FROM content_posts")["n"] == 1
