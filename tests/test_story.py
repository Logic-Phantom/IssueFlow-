"""사연형 콘텐츠: 시드 품질, 글 조립, 지어낸 대화 표시, 이미지, 투표 글/사진 글 게시."""

from __future__ import annotations

import json

import pytest
from PIL import Image

from app.content import poll as pollmod
from app.content import story as sm
from app.content.composer import WriterError, gemini_draft, offline_draft, write_content
from app.design.layouts import TextOverflow
from app.design.story import render_story
from app.pipeline.daily import run_today
from app.quality.policy import check_policy
from app.quality.quality import check_quality
from app.schemas import PostFormat, TopicCandidate
from app.topics.selector import seed_candidates, select_topic
from app.utils.text import threads_length

DAY = "2027-01-04"


def _cand(s, seed_id):
    return next(c for c in seed_candidates(s) if c.seed_id == seed_id)


def _write(s, db, seed_id, fmt=None, gemini=None):
    return write_content(s, db, _cand(s, seed_id), [], DAY, gemini, True, fmt)


class FakeGemini:
    available = True
    last = None

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def generate_json(self, prompt):
        self.prompts.append(prompt)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _reply(**over):
    base = {
        "title": "생일을 잊은 애인, 서운해해도 될까", "hook": "생일은 하루지만 서운함은 오래 갑니다.",
        "problem": "한 사람은 기다렸고 한 사람은 생일을 몰랐습니다.",
        "perspectives": ["바쁘면 잊을 수도 있다는 사람이 있고", "좋아하면 잊을 수가 없다는 사람이 있습니다."],
        "claim": "잊은 것보다 잊고도 아무렇지 않은 게 더 서운합니다.", "core": "서운하다는 말은 애인에게 거는 기대입니다.",
        "conclusion": "말해야 압니다.", "question": "여러분이라면 서운하다고 말하시겠나요?", "keywords": ["생일", "애인", "서운함"],
        "poll": ["말한다", "참는다"],
        "story": {"kind": "chat", "name": "애인", "lines": [
            {"who": "me", "text": "오늘 무슨 날인지 알아?", "time": "오후 9:10"},
            {"who": "other", "text": "월요일? ㅋㅋ", "time": "오후 9:30"}]},
    }
    return base | over


# ---------------------------------------------------------------- 시드
def test_seed_bank_is_large_enough_and_polarizing(story_settings):
    s = story_settings
    ids = [x["id"] for x in s.story_seeds]
    assert len(ids) == len(set(ids)) and not set(ids) & {x["id"] for x in s.seeds}
    strong = [x for x in s.story_seeds if x["scores"]["discussion"] >= s.get("topics.min_discussion")]
    assert len(strong) > int(s.get("topics.seed_reuse_window"))  # 재사용 금지 구간보다 많아야 고갈되지 않는다
    assert {x["category"] for x in s.story_seeds} == set(s.story_categories)
    assert {x["story"]["kind"] for x in s.story_seeds} == set(sm.KINDS)


def test_every_seed_passes_checks_in_both_forms(story_settings, db):
    for seed in story_settings.story_seeds:
        for fmt in (PostFormat.TEXT, PostFormat.IMAGE):
            pkg = _write(story_settings, db, seed["id"], fmt)
            qr, pr = check_quality(story_settings, pkg), check_policy(story_settings, pkg)
            assert qr.passed and pr.passed, (seed["id"], fmt, qr.summary(), pr.summary())
            assert not pr.warnings(), (seed["id"], pr.warnings())
        assert not pollmod.problems(story_settings, seed["poll"]), seed["id"]


# ---------------------------------------------------------------- 글
def test_text_post_carries_dialogue_label_and_poll(story_settings, db):
    pkg = _write(story_settings, db, "st_location_share")
    assert pkg.format == PostFormat.TEXT and pkg.structure == "H" and pkg.draft.poll == ["당연히 공유", "그건 집착"]
    assert pkg.text.startswith("위치 공유해 달라는 말") and pkg.text.endswith("?")
    assert "[각색한 이야기]" in pkg.text and "나: 위치도 공유해 줘" in pkg.text and "애인: 나 못 믿어?" in pkg.text
    assert threads_length(pkg.text) <= story_settings.get("threads.text_internal_limit")


def test_image_post_leaves_dialogue_to_the_picture(story_settings, db):
    pkg = _write(story_settings, db, "st_location_share", PostFormat.IMAGE)
    assert "애인: " not in pkg.text and pkg.draft.perspectives[0] in pkg.text and [x.role for x in pkg.slides] == ["story"]
    assert pkg.draft.poll == []  # 사진 글에는 투표를 붙일 수 없다


def test_label_is_required(story_settings, db):
    pkg = _write(story_settings, db, "st_location_share")
    pkg.text = pkg.text.replace("[각색한 이야기]\n", "")
    assert "지어낸 대화 표시" in check_policy(story_settings, pkg).summary()
    story_settings.raw["story"]["label"] = ""
    img = _write(story_settings, db, "st_location_share", PostFormat.IMAGE)
    assert not check_policy(story_settings, img).passed


def test_policy_reads_words_inside_the_picture(story_settings, db):
    pkg = _write(story_settings, db, "st_location_share", PostFormat.IMAGE)
    pkg.draft.story.lines[0].text = "맘충이라는 말 들었어"
    assert "집단 비하" in check_policy(story_settings, pkg).summary()
    pkg.draft.story.lines[0].text = "축의금 5만원만 했대"  # 시각(time)은 허용, 대화 속 숫자는 차단
    assert "출처 없는 수치" in check_policy(story_settings, pkg).summary()


# ---------------------------------------------------------------- 대화 검사
@pytest.mark.parametrize("raw,why", [
    (None, "없음"),
    ({"kind": "tiktok", "lines": []}, "모르는 화면"),
    ({"kind": "chat", "name": "친구", "lines": [{"who": "me", "text": "야"}, {"who": "me", "text": "뭐해"}]}, "양쪽"),
    ({"kind": "chat", "lines": [{"who": "me", "text": "야"}, {"who": "other", "text": "왜"}]}, "호칭"),
    ({"kind": "chat", "name": "친구", "lines": [{"who": "me", "text": "가" * 41}, {"who": "other", "text": "왜"}]}, "41자"),
    ({"kind": "lockscreen", "lines": [{"text": "안녕"}, {"text": "안녕"}]}, "보낸 사람"),
    ({"kind": "search", "lines": [{"from": "엄마", "text": "딸"}], "searches": ["하나"]}, "검색어 1개"),
])
def test_story_problems(story_settings, raw, why):
    assert why in "; ".join(sm.problems(story_settings, sm.parse(raw)))


def test_parse_drops_emoji_and_bad_times():
    s = sm.parse({"kind": "chat", "name": "엄마❤️", "lines": [{"who": "other", "text": "밥 먹자 🍖", "time": "2027년"}]})
    assert (s.name, s.lines[0].text, s.lines[0].time) == ("엄마", "밥 먹자", "")


# ---------------------------------------------------------------- 주제 선정·Gemini
def test_selection_stays_in_story_bank_and_never_runs_dry(story_settings, db):
    from app.pipeline.daily import save_package

    seen = []
    for i in range(40):
        day = f"2027-{1 + i // 28:02d}-{1 + i % 28:02d}"
        chosen, scored = select_topic(story_settings, db, day)
        assert {c.category for c in scored} <= set(story_settings.story_categories)
        assert chosen.seed_id not in seen[-20:]
        seen.append(chosen.seed_id)
        save_package(db, write_content(story_settings, db, chosen, [], day, None, True), None, chosen.seed_id)


def test_reviewed_seed_is_not_rewritten_by_gemini(story_settings, db):
    g = FakeGemini()
    pkg = _write(story_settings, db, "st_door_code", gemini=g)
    assert pkg.writer == "offline" and not pkg.made_with_ai and g.prompts == []


def test_gemini_idea_becomes_story_post(story_settings, db):
    g = FakeGemini([{"topic": "생일", "title": "생일을 잊은 애인, 서운해해도 될까", "angle": "생일을 잊은 대화", "interest": 1.0, "discussion": 1.0}], _reply())
    chosen, _ = select_topic(story_settings, db, DAY, g)
    assert chosen.source == "gemini" and "대화 캡처" in g.prompts[0]
    pkg = write_content(story_settings, db, chosen, [], DAY, g, True)
    assert pkg.writer == "gemini" and pkg.made_with_ai and pkg.draft.story.name == "애인"
    assert check_quality(story_settings, pkg).passed and check_policy(story_settings, pkg).passed


def test_broken_gemini_story_is_rewritten(story_settings, db):
    cand = TopicCandidate(category="dating", topic="생일", title="생일을 잊은 애인, 서운해해도 될까", source="gemini", discussion=0.95)
    g = FakeGemini(_reply(story={"kind": "chat", "name": "애인", "lines": []}), _reply())
    pkg = write_content(story_settings, db, cand, [], DAY, g, True)
    assert len(g.prompts) == 2 and "전개 유형 H" in g.prompts[1]
    assert check_quality(story_settings, pkg).passed


def test_essay_mode_ignores_story(settings, db):
    assert not {c.category for c in seed_candidates(settings)} & (set(settings.story_categories) - set(settings.categories))
    seed = settings.seeds[0]
    assert offline_draft(settings, _cand(settings, seed["id"]), []).story is None
    with pytest.raises(WriterError):
        gemini_draft(settings, FakeGemini([]), _cand(settings, seed["id"]), "A", [])


# ---------------------------------------------------------------- 이미지
@pytest.mark.parametrize("part", range(4))
def test_every_seed_renders(story_settings, tmp_path, part):
    for seed in story_settings.story_seeds[part::4]:
        a = render_story(story_settings, sm.parse(seed["story"]), tmp_path / f"{seed['id']}.jpg", seed["id"])
        im = Image.open(a.path)
        assert im.size == (1080, 1350) and im.format == "JPEG" and a.bytes < 8_000_000 and a.meta["label"] == "각색한 이야기"


def test_render_refuses_without_label_and_on_overflow(story_settings, tmp_path):
    st = sm.parse(story_settings.story_seeds[0]["story"])
    story_settings.raw["story"]["label"] = ""
    with pytest.raises(TextOverflow):
        render_story(story_settings, st, tmp_path / "a.jpg", "k")
    story_settings.raw["story"]["label"] = "각색한 이야기"
    st.lines = [st.lines[0].model_copy(update={"text": "긴 문장입니다 " * 12}) for _ in range(9)]
    with pytest.raises(TextOverflow):
        render_story(story_settings, st, tmp_path / "b.jpg", "k")


# ---------------------------------------------------------------- 하루 실행
@pytest.fixture
def live(monkeypatch, story_settings):
    monkeypatch.setenv("THREADS_PUBLISH_ENABLED", "true")
    monkeypatch.setenv("ISSUEFLOW_NOW", f"{DAY}T09:00:00+09:00")
    return story_settings


def test_daily_text_poll_post(live, db, fake, public_host):
    r = run_today(live, db, live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda _: None)
    assert r.status == "PUBLISHED", r.steps
    assert fake.posts[0]["media_type"] == "TEXT" and "각색한 이야기" in fake.posts[0]["text"] and json.loads(fake.posts[0]["poll"])
    assert public_host.uploaded == []


def test_daily_photo_post_on_photo_day(live, db, fake, public_host):
    live.raw["poll"]["day"]["max_per_7days"] = 0  # 오늘은 사진 날
    r = run_today(live, db, live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda _: None)
    assert r.status == "PUBLISHED", r.steps
    sent = next(b for m, p, b in fake.calls if m == "POST" and p.endswith("/threads"))
    assert sent["media_type"] == "IMAGE" and sent["image_url"].endswith("story.jpg") and "poll_attachment" not in sent
    assert len(public_host.uploaded) == 1


def test_story_mixes_poll_and_photo_days(live, db):
    """설정 파일의 기본값 그대로 2주를 돌리면 투표 글과 사진 글이 섞이고 투표는 이틀 연속 나오지 않는다."""
    from app.pipeline.daily import save_package

    assert not pollmod.required(live)
    fmts = []
    for i in range(1, 15):
        day = f"2027-01-{i:02d}"
        chosen, _ = select_topic(live, db, day)
        pkg = write_content(live, db, chosen, [], day, None, True)
        save_package(db, pkg, None, chosen.seed_id)
        fmts.append(pkg.format.value)
    assert set(fmts) == {"TEXT", "IMAGE"} and 4 <= fmts.count("TEXT") <= 7
    assert "TEXT TEXT" not in " ".join(fmts)


def test_render_failure_moves_dialogue_into_text(live, db, fake, public_host, monkeypatch):
    live.raw["poll"]["day"]["max_per_7days"] = 0

    def boom(*a, **k):
        raise TextOverflow("테스트")
    monkeypatch.setattr("app.pipeline.daily.render_story", boom)
    r = run_today(live, db, live=True, client=fake.client(), host=public_host, offline_research=True, sleep=lambda _: None)
    assert r.status == "PUBLISHED", r.steps
    assert fake.posts[0]["media_type"] == "TEXT" and "각색한 이야기" in fake.posts[0]["text"]
