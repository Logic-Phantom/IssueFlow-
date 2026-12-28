"""주제 선정·중복·자료 조사·작성·품질/정책 검사."""

from __future__ import annotations

import pytest

from app.config import load_yaml
from app.content.composer import (build_slides, compose_text, made_with_ai_flag, offline_draft, write_content)
from app.quality.policy import check_policy, unsourced_numbers
from app.quality.quality import check_quality, slide_order_ok
from app.research.researcher import research
from app.schemas import ContentPackage, Fact, PostFormat, TopicCandidate
from app.topics.selector import NoTopicAvailable, score_candidates, seed_candidates, select_topic
from app.utils.text import similarity, threads_length


SEED_IDS = [s["id"] for s in load_yaml("topic_bank.yaml")["seeds"]]


def _cand(settings, seed_id):
    s = next(x for x in settings.seeds if x["id"] == seed_id)
    return TopicCandidate(seed_id=s["id"], category=s["category"], topic=s["topic"], title=s["title"], keywords=s["keywords"])


def _insert_post(db, seed, run_date="2026-11-01", status="PUBLISHED"):
    db.insert("content_posts", {"run_date": run_date, "seed_id": seed["id"], "category": seed["category"], "topic": seed["topic"],
                                "title": seed["title"], "structure": "A", "format": "TEXT", "writer": "offline", "text": "x",
                                "draft_json": "{}", "keywords": seed["keywords"], "status": status, "created_at": run_date, "updated_at": run_date})


def test_seed_bank_has_enough_candidates(settings):
    cands = seed_candidates(settings)
    assert len(cands) >= settings.get("topics.min_candidates")
    assert {c.category for c in cands} == set(settings.categories)  # 모든 카테고리에 시드가 있다


def test_topic_scoring_and_selection(settings, db):
    chosen, scored = select_topic(settings, db, "2026-11-30")
    assert len(scored) >= 5
    assert chosen.score == max(c.score for c in scored if c.duplicate_penalty < 1)
    w = settings.get("topics.weights")
    assert abs(sum(w.values()) - 1.0) < 1e-9


def test_duplicate_topic_blocked(settings, db):
    """완료 기준 3: 최근 30개 안에 쓴 시드·유사 제목은 감점되어 선택되지 않는다."""
    first, _ = select_topic(settings, db, "2026-11-30")
    seed = next(s for s in settings.seeds if s["id"] == first.seed_id)
    _insert_post(db, seed)
    second, scored = select_topic(settings, db, "2026-12-01")
    assert second.seed_id != first.seed_id
    dup = next(c for c in scored if c.seed_id == first.seed_id)
    assert dup.duplicate_penalty >= 1.0 and any("같은 시드" in n for n in dup.notes)
    # 제목만 살짝 바꾼 Gemini 후보도 유사도로 걸린다
    near = TopicCandidate(category=seed["category"], topic="x", title=seed["title"].replace("왜", "도대체 왜"), source="gemini")
    scored = score_candidates(settings, db, [near], "2026-12-01")
    assert scored[0].duplicate_penalty >= 1.0


def test_category_streak_penalty(settings, db):
    seeds = [s for s in settings.seeds if s["category"] == "economy"][:2]
    for s in seeds:
        _insert_post(db, s)
    cands = [c for c in seed_candidates(settings) if c.category == "economy" and c.seed_id not in {s["id"] for s in seeds}]
    scored = score_candidates(settings, db, cands, "2026-12-01")
    assert all(any("연속" in n for n in c.notes) for c in scored)


def test_no_topic_when_all_used(settings, db):
    settings.raw["topics"]["seed_reuse_window"] = settings.raw["topics"]["recent_window"] = len(settings.seeds)  # 모든 시드가 재사용 금지 구간 안
    for s in settings.seeds:
        _insert_post(db, s)
    with pytest.raises(NoTopicAvailable):
        select_topic(settings, db, "2026-12-30")


def test_old_seed_reusable_after_window(settings, db):
    """시드를 한 바퀴 다 써도 고갈되지 않는다: seed_reuse_window보다 오래된 시드는 다시 쓴다."""
    win = int(settings.get("topics.seed_reuse_window"))
    seeds = settings.seeds
    for i, s in enumerate(seeds):  # 앞쪽 시드일수록 오래 전에 씀
        _insert_post(db, s, run_date=f"2026-11-{i + 1:02d}")
    chosen, _ = select_topic(settings, db, "2026-12-30")
    assert chosen.seed_id in {s["id"] for s in seeds[: len(seeds) - win]}


def test_research_ecos_facts_have_source(settings, db, ecos):
    cand = _cand(settings, "loan_interest_life")
    facts = research(settings, db, cand, client=ecos)
    assert len(facts) == 1
    f = facts[0]
    assert f.verification == "verified" and f.source_url.startswith("https://ecos.bok.or.kr")
    assert f.data_period == "2026년 10월" and f.value == "2.50" and "2.50%" in f.claim
    assert f.retrieved_at
    # 같은 날 두 번째 조사는 캐시 (API 호출 없음)
    facts2 = research(settings, db, cand, client=None, offline=True)
    assert facts2 and facts2[0].claim == f.claim


def test_research_yoy_derivation(settings, db, ecos):
    facts = research(settings, db, _cand(settings, "salary_vs_living"), client=ecos)
    assert facts[0].value == "2.1" and "2.1%" in facts[0].claim and "비교 계산" in facts[0].published_at


def test_research_failure_means_no_numbers(settings, db):
    import httpx

    from app.research.ecos import EcosClient

    broken = EcosClient("https://ecos.bok.or.kr/api", http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    assert research(settings, db, _cand(settings, "loan_interest_life"), client=broken) == []


def test_text_length_rules():
    assert threads_length("가나다") == 3
    assert threads_length("👍") == 4  # 이모지는 UTF-8 바이트 수
    assert similarity("결혼 비용 문제", "결혼 비용 문제") == 1.0


@pytest.mark.parametrize("seed_id", SEED_IDS)
def test_every_seed_passes_quality_and_policy_in_all_formats(settings, db, seed_id):
    """오프라인(키 없음)으로 만든 모든 시드 콘텐츠가 품질·정책 검사를 통과한다."""
    seed = next(s for s in settings.seeds if s["id"] == seed_id)
    cand = _cand(settings, seed["id"])
    for fmt in (PostFormat.TEXT, PostFormat.IMAGE, PostFormat.CAROUSEL):
        pkg = write_content(settings, db, cand, [], "2026-11-30", None, True, fmt)
        q, p = check_quality(settings, pkg), check_policy(settings, pkg)
        assert q.passed, (seed["id"], fmt, q.summary())
        assert p.passed, (seed["id"], fmt, p.summary())


def test_structures_rotate(settings, db):
    cand = _cand(settings, "dual_income_chores")  # contrast·scene 모두 있음
    seen = set()
    for i in range(5):
        pkg = write_content(settings, db, cand, [], f"2026-11-{10 + i}", None, True, PostFormat.TEXT)
        seen.add(pkg.structure)
        db.insert("content_posts", {"run_date": f"2026-11-{10 + i}", "category": pkg.category, "topic": pkg.topic, "title": f"t{i}",
                                    "structure": pkg.structure, "format": "TEXT", "writer": "offline", "text": "x", "draft_json": "{}",
                                    "status": "PUBLISHED", "created_at": "x", "updated_at": "x"})
    assert len(seen) >= 4  # 매번 다른 전개 유형


def test_fact_structure_only_with_verified_facts(settings, db):
    cand = _cand(settings, "salary_vs_living")
    from app.content.composer import available_structures

    seed = next(s for s in settings.seeds if s["id"] == "salary_vs_living")
    assert "F" not in available_structures(settings, seed, [])
    f = Fact(source="ECOS", source_url="https://ecos.bok.or.kr/", data_period="2026년 10월", retrieved_at="x", claim="물가는 2.1% 올랐다.", value="2.1")
    assert "F" in available_structures(settings, seed, [f])


def test_unsourced_statistics_blocked(settings, db):
    """완료 기준 4: 출처 없는 수치는 정책 검사에서 차단, 출처 있는 수치·가정 문장은 통과."""
    assert unsourced_numbers("청년 70%가 결혼을 포기했다.", [], ["가정"])
    assert not unsourced_numbers("월급이 300만 원이라고 가정해 보자.", [], ["가정"])
    f = Fact(source="ECOS", source_url="https://ecos.bok.or.kr/", data_period="2026년 10월", retrieved_at="x",
             claim="소비자물가는 2026년 10월 기준 1년 전보다 2.1% 올랐다.", value="2.1")
    assert not unsourced_numbers("물가는 2026년 10월 기준 2.1% 올랐다.", [f], [])
    cand = _cand(settings, "salary_vs_living")
    pkg = write_content(settings, db, cand, [], "2026-11-30", None, True, PostFormat.TEXT)
    pkg.text = "직장인 83%가 생활비 부족을 겪는다.\n\n" + pkg.text
    rep = check_policy(settings, pkg)
    assert not rep.passed and any(c.name.startswith("출처 없는 수치") and not c.passed for c in rep.checks)
    # 출처 URL·기준 시점이 없는 사실도 차단
    pkg = write_content(settings, db, cand, [Fact(source="?", source_url="", data_period="", retrieved_at="x", claim="c", value="1")], "2026-11-30", None, True, PostFormat.TEXT)
    assert not check_policy(settings, pkg).passed


@pytest.mark.parametrize("bad", ["한남들은 이래서 안 된다", "[속보] 결혼 비용 폭등", "댓글 안 달면 손해", "연락처 010-1234-5678",
                                 "김철수 회장의 횡령 의혹"])
def test_policy_blocks(settings, db, bad):
    pkg = write_content(settings, db, _cand(settings, "wedding_cost_who"), [], "2026-11-30", None, True, PostFormat.TEXT)
    pkg.text = bad + "\n\n" + pkg.text
    assert not check_policy(settings, pkg).passed


def test_policy_allows_strong_issue_criticism(settings, db):
    pkg = write_content(settings, db, _cand(settings, "bonus_gap_same_company"), [], "2026-11-30", None, True, PostFormat.TEXT)
    pkg.text = "설명할 수 없는 보상 구조는 불공정하다.\n\n" + pkg.text
    assert check_policy(settings, pkg).passed


def test_ai_label_rule(settings, db):
    """완료 기준 8: Gemini가 쓴 글은 is_made_with_ai=true가 필수, 사람이 쓴 시드는 false로 표시 (실제 제작 방식과 일치)."""
    assert made_with_ai_flag(settings, "gemini") is True
    assert made_with_ai_flag(settings, "offline") is False
    pkg = write_content(settings, db, _cand(settings, "wedding_cost_who"), [], "2026-11-30", None, True, PostFormat.TEXT)
    pkg.writer, pkg.made_with_ai = "gemini", False
    rep = check_policy(settings, pkg)
    assert not rep.passed and any(c.name == "AI 생성 표시" and not c.passed for c in rep.checks)


def test_carousel_order_check():
    """완료 기준 6."""
    assert slide_order_ok(["cover", "problem", "fact", "perspectives", "core", "conclusion", "question"])
    assert not slide_order_ok(["problem", "cover", "question"])
    assert not slide_order_ok(["cover", "core", "problem", "question"])
    assert not slide_order_ok(["cover", "problem", "core"])


def test_text_limit_respected(settings, db):
    d = offline_draft(settings, _cand(settings, "dual_income_chores"), [])
    d.core = d.core * 8
    text = compose_text(d, "A", 450)
    assert threads_length(text) <= 450 and text.endswith("?")


def test_carousel_slides_4_to_7(settings, db):
    for seed in settings.seeds:
        d = offline_draft(settings, _cand(settings, seed["id"]), [])
        slides = build_slides(d, "A", PostFormat.CAROUSEL)
        assert 4 <= len(slides) <= 7 and slide_order_ok([s.role for s in slides])


# ---------------- 논쟁형 주제 (2026-12-28) ----------------
def test_only_divisive_topics_for_60_days(settings, db):
    """오프라인 60일: 편이 갈리는 주제(discussion ≥ min_discussion)만 나오고, 군대·남녀·세대가 모두 등장한다."""
    need = float(settings.get("topics.min_discussion"))
    cats = set()
    for i in range(60):
        chosen, _ = select_topic(settings, db, f"2027-{1 + i // 28:02d}-{1 + i % 28:02d}")
        assert chosen.discussion >= need, (i, chosen.title)
        cats.add(chosen.category)
        _insert_post(db, next(s for s in settings.seeds if s["id"] == chosen.seed_id))
    assert {"military", "gender_roles", "marriage", "generation"} <= cats


def test_calm_topics_used_only_when_nothing_else(settings, db):
    settings.raw["topics"]["min_discussion"] = 1.1  # 기준을 넘는 주제가 하나도 없는 날
    assert select_topic(settings, db, "2026-12-29")[0].title  # 멈추지 않고 남은 주제로 진행


@pytest.mark.parametrize("bad", ["군무새들 또 시작", "취집하려고", "연금충들이", "퐁퐁남이라서"])
def test_policy_blocks_group_slurs_of_new_topics(settings, db, bad):
    """논쟁은 세게 붙여도 성별·병역·세대 비하 표현은 게시하지 않는다."""
    pkg = write_content(settings, db, _cand(settings, "military_women_draft"), [], "2026-12-28", None, True, PostFormat.TEXT)
    pkg.text = bad + "\n\n" + pkg.text
    assert not check_policy(settings, pkg).passed
