"""주제 자동 선정: 후보(트렌드 주제 + 시드 + Gemini 아이디어) 최소 5개 → 점수화 → 중복·연속 카테고리 감점 → 최고점 선택.

트렌드 우선 (trends.prefer_trend_topics):
- Gemini가 있으면 뉴스 트렌드(app/research/trends.py)에서 갈등 신호가 큰 카테고리의 기사 제목을 넘겨
  기존 주제와 같은 결의 질문형 주제를 만든다 (source="trend"). 쓸 만한 트렌드 주제가 있으면 그중 최고점을 고른다.
- Gemini가 없으면 시드 중 지금 뉴스에 나오는 키워드와 겹치는 것에 가산점(seed_trend_boost)을 준다.
- 시드는 최근 seed_reuse_window 개 안에서만 재사용을 막는다 (시드 수보다 작게 두어 고갈 방지).
- 사연형(content.style: story)은 뉴스를 보지 않는다. story_bank.yaml의 시드와 Gemini 사연 제안(story.gemini_ideas)이 점수로 겨룬다.

topic_score = Σ(항목 × topics.weights) - duplicate_penalty - policy_risk_penalty  (비중은 config/settings.yaml)
편이 갈리는 주제만: discussion이 topics.min_discussion(Gemini 주제는 min_discussion_gemini)보다 낮은 후보는 다른 후보가 없을 때만 고른다.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.ai.gemini import GeminiClient, GeminiError
from app.ai.usage import QuotaExceeded
from app.config import Settings
from app.database.db import Database
from app.quality.policy import quick_policy_risk
from app.research.trends import CategoryTrend, TrendReport
from app.schemas import TopicCandidate
from app.utils.logger import get_logger
from app.utils.text import keyword_overlap, similarity

log = get_logger("topics")


class NoTopicAvailable(RuntimeError):
    pass


def recent_posts(db: Database, n: int) -> list[dict[str, Any]]:
    rows = db.all(
        "SELECT id, run_date, seed_id, category, title, keywords, structure, format, layout, status "
        "FROM content_posts ORDER BY id DESC LIMIT ?", (n,))
    for r in rows:
        r["keywords"] = json.loads(r.get("keywords") or "[]")
    return rows


def _jitter(run_date: str, key: str) -> float:
    h = hashlib.sha256(f"{run_date}:{key}".encode()).hexdigest()
    return int(h[:6], 16) / 0xFFFFFF * 0.02  # 동점 깨기용 아주 작은 값


def seed_candidates(settings: Settings) -> list[TopicCandidate]:
    out = []
    ecos_on = bool(settings.get("research.ecos.enabled", True))
    for s in settings.active_seeds:
        sc = s.get("scores", {}) or {}
        out.append(TopicCandidate(
            seed_id=s["id"], category=s["category"], topic=s["topic"], title=s["title"],
            angle=s.get("claim", ""), keywords=s.get("keywords", []), source="bank",
            interest=float(sc.get("interest", 0.6)), discussion=float(sc.get("discussion", 0.6)),
            evidence=0.8 if (s.get("fact_series") and ecos_on) else 0.5, originality=0.6,
        ))
    return out


def gemini_candidates(settings: Settings, gemini: GeminiClient, category: str, recent_titles: list[str], count: int = 3) -> list[TopicCandidate]:
    cat = settings.category(category)
    prompt = settings.prompts["story_topics" if settings.story_mode else "topic_ideas"].format(
        category_name=cat.get("name", category), subtopics=", ".join(cat.get("topics", [])),
        recent_titles="\n".join(f"- {t}" for t in recent_titles[:30]) or "- (없음)", count=count)
    data = gemini.generate_json(prompt)
    out = []
    for item in data if isinstance(data, list) else []:
        try:
            out.append(TopicCandidate(
                category=category, topic=str(item["topic"]), title=str(item["title"])[:60],
                angle=str(item.get("angle", "")), source="gemini",
                interest=float(item.get("interest", 0.6)), discussion=float(item.get("discussion", 0.6)),
                evidence=0.4, originality=0.85,
            ))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def category_weights(settings: Settings) -> dict[str, float]:
    return {k: float(c.get("weight", 1)) for k, c in settings.active_categories.items()}


def _top_trends(settings: Settings, report: TrendReport) -> list[CategoryTrend]:
    """주제 재료로 쓸 상위 카테고리: 갈등 신호 × 카테고리 가중치(편이 갈리는 정도)."""
    ranked = report.ranked(int(settings.get("trends.min_headlines", 3)), category_weights(settings))
    return ranked[: int(settings.get("trends.top_categories", 2))]


def trend_candidates(settings: Settings, gemini: GeminiClient, report: TrendReport, recent_titles: list[str],
                     count: int = 4) -> list[TopicCandidate]:
    """뉴스 트렌드 → 같은 결의 질문형 주제 (Gemini 1회)."""
    top = _top_trends(settings, report)
    if not top:
        return []
    per = int(settings.get("trends.headlines_per_category", 10))
    blocks = []
    for t in top:
        name = settings.category(t.category).get("name", t.category)
        lines = "\n".join(f"  - {h['title']}" for h in t.headlines[:per])
        blocks.append(f"[{t.category} · {name}]\n{lines}")
    prompt = settings.prompts["trend_topics"].format(
        headlines="\n".join(blocks), recent_titles="\n".join(f"- {x}" for x in recent_titles[:30]) or "- (없음)",
        category_keys=", ".join(settings.categories), count=count)
    data = gemini.generate_json(prompt)
    heat = {t.category: t for t in top}
    out = []
    for item in data if isinstance(data, list) else []:
        try:
            cat = str(item["category"])
            if cat not in settings.categories:
                continue
            c = TopicCandidate(
                category=cat, topic=str(item["topic"]), title=str(item["title"])[:60], angle=str(item.get("angle", "")),
                keywords=[str(k) for k in (item.get("keywords") or [])][:6], source="trend",
                interest=float(item.get("interest", 0.7)), discussion=float(item.get("discussion", 0.7)),
                evidence=0.4, originality=0.9,
            )
        except (KeyError, TypeError, ValueError):
            continue
        t = heat.get(cat)
        c.notes = [f"트렌드: {str(item.get('trend', ''))[:80]}" + (f" (갈등 신호 {t.division}건/{len(t.headlines)}건)" if t else "")]
        out.append(c)
    return out


def boost_seeds_by_trend(settings: Settings, cands: list[TopicCandidate], report: TrendReport | None) -> None:
    """Gemini 없이도 갈등 신호가 큰 카테고리(상위 top_categories)에서 지금 뉴스에 나오는 키워드를 가진 시드를 앞세운다."""
    if not report:
        return
    top = {t.category: t for t in _top_trends(settings, report) if t.division > 0}
    if not top:
        return
    boost = float(settings.get("trends.seed_trend_boost", 0.15))
    for c in cands:
        if c.source != "bank":
            continue
        cat = top.get(c.category)
        text = " ".join([c.title, c.topic, *c.keywords])
        hits = [t for t in (cat.hot_terms if cat else []) if t in text or any(t in k or k in t for k in c.keywords)]
        if hits:
            c.interest = round(min(1.0, c.interest + boost), 3)
            c.notes.append(f"트렌드 연관: {', '.join(hits[:3])}")


def category_adjustments(db: Database) -> dict[str, float]:
    return db.kv_get("optimizer.category_multipliers", {}) or {}


def score_candidates(settings: Settings, db: Database, cands: list[TopicCandidate], run_date: str) -> list[TopicCandidate]:
    tcfg = settings.get("topics", {})
    w = tcfg.get("weights", {})
    window = int(tcfg.get("recent_window", 30))
    thr = float(tcfg.get("duplicate_threshold", 0.42))
    streak_max = int(tcfg.get("same_category_streak_max", 2))
    recent = recent_posts(db, window)
    reuse = int(tcfg.get("seed_reuse_window", window))
    used_seeds = {r["seed_id"] for r in recent[:reuse] if r.get("seed_id")}
    max_w = max((c.get("weight", 1) for c in settings.active_categories.values()), default=1) or 1
    adj = category_adjustments(db)
    last_cats = [r["category"] for r in recent[:streak_max]]
    streak_cat = last_cats[0] if len(last_cats) == streak_max and len(set(last_cats)) == 1 else None

    for c in cands:
        c.notes = [n for n in c.notes if n.startswith("트렌드")]
        # 같은 시드의 옛 게시물은 재사용 규칙(seed_reuse_window)으로만 판단한다
        others = [r for r in recent if not (c.seed_id and r.get("seed_id") == c.seed_id)]
        sims = [similarity(c.title, r["title"]) for r in others]
        max_sim = max(sims, default=0.0)
        kw = max((keyword_overlap(c.keywords, r["keywords"]) for r in others), default=0.0)
        c.freshness = round(max(0.0, 1.0 - max_sim), 3)
        weight = settings.category(c.category).get("weight", 1)
        c.relevance = round(min(1.0, weight / max_w * float(adj.get(c.category, 1.0))), 3)
        c.duplicate_penalty = 0.0
        if c.seed_id and c.seed_id in used_seeds:
            c.duplicate_penalty += 1.0
            c.notes.append(f"최근 {reuse}개 안에 같은 시드 사용")
        if max_sim >= thr:
            c.duplicate_penalty += 1.0
            c.notes.append(f"최근 제목과 유사 {max_sim:.2f}")
        elif kw >= 0.75:
            c.duplicate_penalty += 0.15
            c.notes.append(f"키워드 겹침 {kw:.2f}")
        if recent and c.category == recent[0]["category"]:
            c.duplicate_penalty += 0.08
            c.notes.append("어제와 같은 카테고리")
        if streak_cat and c.category == streak_cat:
            c.duplicate_penalty += 0.5
            c.notes.append(f"{streak_max}회 연속 카테고리")
        risk = quick_policy_risk(settings, f"{c.title} {c.angle}")
        c.policy_risk_penalty = 1.0 if risk else 0.0
        if risk:
            c.notes.append(f"정책 위험: {risk}")
        c.score = round(
            c.interest * w.get("interest", 0.2) + c.discussion * w.get("discussion", 0.25)
            + c.freshness * w.get("freshness", 0.15) + c.relevance * w.get("relevance", 0.15)
            + c.evidence * w.get("evidence", 0.15) + c.originality * w.get("originality", 0.1)
            - c.duplicate_penalty - c.policy_risk_penalty + _jitter(run_date, c.seed_id or c.title), 4)
    return sorted(cands, key=lambda x: x.score, reverse=True)


def select_topic(settings: Settings, db: Database, run_date: str, gemini: GeminiClient | None = None,
                 use_gemini_ideas: bool = True, trends: TrendReport | None = None) -> tuple[TopicCandidate, list[TopicCandidate]]:
    cands = seed_candidates(settings)
    boost_seeds_by_trend(settings, cands, trends)
    got_trend = False
    if gemini is not None and use_gemini_ideas and gemini.available and trends is not None:
        try:
            tc = trend_candidates(settings, gemini, trends, [r["title"] for r in recent_posts(db, 30)])
            cands += tc
            got_trend = bool(tc)
        except (GeminiError, QuotaExceeded) as exc:
            log.warning("트렌드 주제 생략 → 시드: %s", exc)
    fresh_bank = [c for c in score_candidates(settings, db, list(cands), run_date) if c.duplicate_penalty < 1.0]
    # 시드가 부족하거나 다양성을 위해 Gemini 아이디어를 보탠다 (무료 한도 안에서만, 트렌드 주제가 없을 때)
    ideas = int(settings.get("story.gemini_ideas", 4)) if settings.story_mode else 3
    if (gemini is not None and use_gemini_ideas and gemini.available and not got_trend and ideas
            and (settings.story_mode or len(fresh_bank) < 8)):
        recent = recent_posts(db, 30)
        cat = _least_recent_category(settings, recent)
        try:
            cands += gemini_candidates(settings, gemini, cat, [r["title"] for r in recent], count=ideas)
        except (GeminiError, QuotaExceeded) as exc:
            log.warning("Gemini 주제 아이디어 생략: %s", exc)
    scored = score_candidates(settings, db, cands, run_date)
    min_c = int(settings.get("topics.min_candidates", 5))
    viable = [c for c in scored if c.duplicate_penalty < 1.0 and c.policy_risk_penalty == 0]
    if len(scored) < min_c:
        raise NoTopicAvailable(f"주제 후보가 {len(scored)}개뿐입니다 (최소 {min_c})")
    if not viable:
        raise NoTopicAvailable("중복·정책 위험이 없는 주제가 없습니다. topic_bank.yaml에 시드를 추가하거나 Gemini를 켜세요.")
    min_seed = float(settings.get("topics.min_discussion", 0.0))
    min_gemini = float(settings.get("topics.min_discussion_gemini", min_seed))
    viable = [c for c in viable if c.discussion >= (min_seed if c.source == "bank" else min_gemini)] or viable
    if settings.get("trends.prefer_trend_topics", True):
        trend = [c for c in viable if c.source == "trend"]
        if trend:
            return trend[0], scored
    return viable[0], scored


def _least_recent_category(settings: Settings, recent: list[dict]) -> str:
    order = [r["category"] for r in recent]
    best, best_pos = None, -1
    for key in settings.active_categories:
        pos = order.index(key) if key in order else 10_000
        if pos > best_pos:
            best, best_pos = key, pos
    return best or next(iter(settings.active_categories))


def save_candidates(db: Database, run_date: str, scored: list[TopicCandidate], chosen: TopicCandidate) -> int:
    chosen_id = 0
    for c in scored:
        tid = db.insert("topics", {
            "run_date": run_date, "seed_id": c.seed_id, "category": c.category, "topic": c.topic, "title": c.title,
            "angle": c.angle, "keywords": c.keywords, "source": c.source, "score": c.score,
            "breakdown": {k: getattr(c, k) for k in ("interest", "discussion", "freshness", "relevance", "evidence",
                                                      "originality", "duplicate_penalty", "policy_risk_penalty")} | {"notes": c.notes},
            "selected": int(c is chosen), "created_at": run_date,
        })
        if c is chosen:
            chosen_id = tid
    return chosen_id
