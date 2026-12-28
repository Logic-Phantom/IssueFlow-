"""사회 이슈 트렌드 → 주제: 연예·정치 기사 제외, 갈등 신호 집계, 트렌드 주제 우선, Gemini 없으면 시드 가산, 실패해도 계속."""

from __future__ import annotations

import json
from email.utils import format_datetime
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.ai.gemini import GeminiClient
from app.research.trends import fetch_trends, parse_rss
from app.topics.selector import select_topic

NEWS = {
    "wealth": ["부모 찬스 논란, 청년 자산 격차 더 벌어져", "상속세 개편 찬반 갈등 격화", "자산 격차 역대 최대",
               "증여 늘자 형평성 논란", "배우 OOO♥, 상속 재산 공개"],
    "workplace": ["비정규직 임금 격차 불만 커져", "성과급 차등에 반발", "주4일제 도입 찬반"],
    "marriage": ["가수 OO, 결혼 발표", "아이돌 출신 결혼식 올려", "결혼 비용 부담에 예비부부 한숨"],
    "economy": ["민주당 의원, 물가 대책 촉구", "전세 매물 감소"],
}


def _rss(titles: list[str]) -> bytes:
    now = format_datetime(datetime(2026, 12, 4, tzinfo=timezone.utc))
    items = "".join(f"<item><title>{t} - 테스트일보</title><pubDate>{now}</pubDate><source>테스트일보</source></item>" for t in titles)
    return f"<?xml version='1.0' encoding='UTF-8'?><rss><channel>{items}</channel></rss>".encode()


def _rss_http(settings, fail: bool = False):
    calls = []

    def handler(req: httpx.Request):
        calls.append(str(req.url))
        if fail:
            return httpx.Response(503)
        q = parse_qs(urlparse(str(req.url)).query)["q"][0]
        cat = next((k for k, c in settings.categories.items() if c["trend_terms"][0] in q), None)
        return httpx.Response(200, content=_rss(NEWS.get(cat, [])))

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


@pytest.fixture
def trends_on(settings):
    settings.raw["trends"]["enabled"] = True
    return settings


def _gemini(settings, db, monkeypatch, topics: list[dict], prompts: list[str] | None = None):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    draft = {"title": topics[0]["title"], "hook": "같은 일을 해도 받는 몫은 출발선에 따라 달라진다.",
             "problem": "부모 도움이 있는 출발과 없는 출발은 몇 년 뒤 전혀 다른 자리에 서 있다.",
             "claim": "노력의 차이처럼 보이는 것 중 일부는 출발선의 차이다.",
             "perspectives": ["가족이 돕는 건 자연스러운 일이라는 의견도 있다.", "하지만 그 차이를 실력으로만 부르면 공정하지 않다."],
             "core": "부모 찬스 자체보다 그것을 개인의 능력으로 포장하는 시선이 문제다.",
             "conclusion": "출발선이 다르다는 걸 인정하는 데서 공정 이야기가 시작된다.",
             "question": "부모의 도움, 어디까지가 당연하다고 보시나요?", "keywords": ["부모 찬스", "자산 격차"],
             "contrast": {"left_label": "도움받은 출발", "left": "저축이 자산이 된다", "right_label": "혼자 하는 출발", "right": "저축이 생활비가 된다"},
             "scene": [], "reversal": "", "poll": ["전부 당연하다", "어느 정도까지만", "당연하지 않다"]}

    def handler(req: httpx.Request):
        prompt = json.loads(req.content)["contents"][0]["parts"][0]["text"]
        if prompts is not None:
            prompts.append(prompt)
        body = topics if "뉴스 제목" in prompt else draft
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(body, ensure_ascii=False)}]}}]})

    return GeminiClient(settings, db, http=httpx.Client(transport=httpx.MockTransport(handler)))


TOPIC = {"category": "wealth", "topic": "부모 찬스", "title": "부모 도움으로 시작한 출발, 실력이라 불러도 될까",
         "angle": "출발선 차이를 노력 차이로 착각한다", "trend": "자산 격차와 증여를 둘러싼 형평성 논쟁",
         "keywords": ["부모 찬스", "출발선"], "interest": 0.85, "discussion": 0.95}


# ---------------------------------------------------------------- 수집
def test_parse_filters_entertainment_and_politics(trends_on):
    s = trends_on
    t = parse_rss(s, _rss(NEWS["wealth"] + NEWS["marriage"] + NEWS["economy"]), ["상속세", "자산 격차", "결혼"], 30)
    titles = [h["title"] for h in t.headlines]
    assert "배우 OOO♥, 상속 재산 공개" not in titles        # 연예
    assert not any("결혼 발표" in x or "아이돌" in x for x in titles)
    assert not any("민주당" in x for x in titles)            # 정치 인물·정당
    assert "결혼 비용 부담에 예비부부 한숨" in titles
    assert t.division >= 4 and {"상속세", "자산 격차"} <= set(t.hot_terms)
    assert all(" - 테스트일보" not in x for x in titles)    # 언론사 꼬리 제거


def test_fetch_ranks_by_division_and_caches(trends_on, db):
    http, calls = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http, db=db)
    assert len(calls) == len(trends_on.categories)
    top = r.ranked(int(trends_on.get("trends.min_headlines")))
    assert top[0].category == "wealth" and top[1].category == "workplace"
    assert "q=" in calls[0] and "when%3A3d" in calls[0]
    fetch_trends(trends_on, "2026-12-04", http=http, db=db)
    assert len(calls) == len(trends_on.categories)  # 같은 날은 저장된 결과 재사용


def test_fetch_failure_is_empty_not_fatal(trends_on, db):
    http, _ = _rss_http(trends_on, fail=True)
    r = fetch_trends(trends_on, "2026-12-04", http=http, db=db)
    assert r.ranked(1) == [] and all(t.error for t in r.categories.values())
    assert db.kv_get("trends:2026-12-04") is None  # 실패 결과는 저장하지 않는다 (다음 실행에서 다시 시도)
    chosen, _ = select_topic(trends_on, db, "2026-12-04", None, trends=r)
    assert chosen.source == "bank"


def test_disabled_makes_no_requests(settings, db):
    http, calls = _rss_http(settings)
    settings.raw["trends"]["enabled"] = False
    assert fetch_trends(settings, "2026-12-04", http=http).categories == {} and calls == []


# ---------------------------------------------------------------- 주제
def test_trend_topic_preferred_over_seeds(trends_on, db, monkeypatch):
    prompts: list[str] = []
    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http)
    bad = dict(TOPIC, category="sports", title="엉뚱한 카테고리")
    g = _gemini(trends_on, db, monkeypatch, [TOPIC, bad], prompts)
    chosen, scored = select_topic(trends_on, db, "2026-12-04", g, trends=r)
    assert chosen.source == "trend" and chosen.title == TOPIC["title"] and chosen.category == "wealth"
    assert not any(c.title == "엉뚱한 카테고리" for c in scored)
    assert any(n.startswith("트렌드:") for n in chosen.notes)
    p = prompts[0]
    assert "상속세 개편 찬반 갈등 격화" in p and "비정규직 임금 격차 불만 커져" in p  # 갈등 상위 2개 카테고리
    assert "전세 매물 감소" not in p
    assert "배우 OOO♥" not in p


def test_trend_topic_still_checked_for_duplicates(trends_on, db, monkeypatch):
    from tests.test_content import _insert_post

    _insert_post(db, {"id": None, "category": "wealth", "topic": "x", "title": TOPIC["title"], "keywords": []})
    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-05", http=http)
    chosen, _ = select_topic(trends_on, db, "2026-12-05", _gemini(trends_on, db, monkeypatch, [TOPIC]), trends=r)
    assert chosen.source == "bank"  # 최근에 같은 제목을 썼으면 트렌드 주제라도 버린다


def test_trend_topic_with_policy_risk_dropped(trends_on, db, monkeypatch):
    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http)
    risky = dict(TOPIC, title="결국 개저씨들이 문제다")
    chosen, _ = select_topic(trends_on, db, "2026-12-04", _gemini(trends_on, db, monkeypatch, [risky]), trends=r)
    assert chosen.source == "bank"


def test_without_gemini_seeds_boosted_by_trend(trends_on, db):
    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http)
    _, scored = select_topic(trends_on, db, "2026-12-04", None, trends=r)
    boosted = [c for c in scored if any(n.startswith("트렌드 연관") for n in c.notes)]
    assert {c.seed_id for c in boosted} >= {"parent_support_start", "inheritance_fair", "contract_same_work"}
    assert all(c.category in ("wealth", "workplace") for c in boosted)  # 갈등 신호 상위 2개 카테고리만


def test_step_generate_end_to_end_from_trend(trends_on, db, monkeypatch):
    """트렌드 → Gemini 주제 → Gemini 작성 → 품질·정책 통과, AI 표시 true, 기사 숫자 없음."""
    from app.pipeline.daily import step_check, step_generate

    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http)
    g = _gemini(trends_on, db, monkeypatch, [TOPIC])
    cid, pkg = step_generate(trends_on, db, "2026-12-04", g, True, offline_research=True, trends=r)
    assert pkg.notes[0].startswith("주제 출처: 뉴스 트렌드")
    assert pkg.writer == "gemini" and pkg.made_with_ai is True and pkg.category == "wealth"
    q, p = step_check(trends_on, db, pkg)
    assert q.passed and p.passed, (q.summary(), p.summary())
    row = db.one("SELECT source FROM topics WHERE selected = 1 AND run_date = '2026-12-04'")
    assert row["source"] == "trend"


def test_gemini_write_failure_falls_back_to_seed(trends_on, db, monkeypatch):
    """트렌드 주제를 Gemini가 못 쓰면(한도 초과 등) 시드 주제로 그날 게시를 이어 간다."""
    from app.pipeline.daily import step_generate

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFAKEKEY1234567890")
    n = {"i": 0}

    def handler(req):
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps([TOPIC], ensure_ascii=False)}]}}]})
        return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}})

    g = GeminiClient(trends_on, db, http=httpx.Client(transport=httpx.MockTransport(handler)))
    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http)
    _, pkg = step_generate(trends_on, db, "2026-12-04", g, True, offline_research=True, trends=r)
    assert pkg.writer == "offline" and pkg.notes[0].startswith("주제 출처: 시드")


def test_category_weight_puts_divisive_news_first(trends_on, db):
    """갈등 신호 수가 비슷하면 편이 갈리는 카테고리(가중치 큰 쪽) 뉴스를 주제 재료로 먼저 쓴다."""
    from app.research.trends import CategoryTrend, TrendReport
    from app.topics.selector import _top_trends

    h = [{"title": "x", "source": "", "published": ""}] * 5
    r = TrendReport("2026-12-28", {k: CategoryTrend(k, h, division=n) for k, n in
                                   {"economy": 5, "lifestyle": 5, "military": 4, "gender_roles": 3}.items()})
    assert [t.category for t in _top_trends(trends_on, r)] == ["military", "gender_roles"]


def test_trend_topic_with_number_dropped(trends_on, db, monkeypatch):
    """2026-12-28 실호출에서 나온 "50대 50": 숫자가 든 주제는 게시 전 정책 검사에서 막히므로 후보에서 뺀다."""
    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http)
    bad = dict(TOPIC, title="맞벌이라면 집안일도 50대 50으로 나눠야 할까")
    chosen, _ = select_topic(trends_on, db, "2026-12-04", _gemini(trends_on, db, monkeypatch, [bad, TOPIC]), trends=r)
    assert chosen.title == TOPIC["title"]


@pytest.mark.parametrize("score,source", [(0.82, "trend"), (0.7, "bank")])
def test_trend_topic_uses_its_own_discussion_threshold(trends_on, db, monkeypatch, score, source):
    """Gemini는 갈리는 주제에도 0.82~0.89를 준다: 시드 기준(0.9)으로 버리지 않되, 밋밋한 주제는 버린다."""
    http, _ = _rss_http(trends_on)
    r = fetch_trends(trends_on, "2026-12-04", http=http)
    g = _gemini(trends_on, db, monkeypatch, [dict(TOPIC, discussion=score)])
    assert select_topic(trends_on, db, "2026-12-04", g, trends=r)[0].source == source
