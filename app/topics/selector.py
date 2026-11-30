"""주제 자동 선정: 후보(시드 + Gemini 아이디어) 최소 5개 → 점수화 → 중복·연속 카테고리 감점 → 최고점 선택.

topic_score = interest*0.20 + discussion*0.25 + freshness*0.15 + relevance*0.15 + evidence*0.15 + originality*0.10
              - duplicate_penalty - policy_risk_penalty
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
    for s in settings.seeds:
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
    prompt = settings.prompts["topic_ideas"].format(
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


def category_adjustments(db: Database) -> dict[str, float]:
    return db.kv_get("optimizer.category_multipliers", {}) or {}


def score_candidates(settings: Settings, db: Database, cands: list[TopicCandidate], run_date: str) -> list[TopicCandidate]:
    tcfg = settings.get("topics", {})
    w = tcfg.get("weights", {})
    window = int(tcfg.get("recent_window", 30))
    thr = float(tcfg.get("duplicate_threshold", 0.42))
    streak_max = int(tcfg.get("same_category_streak_max", 2))
    recent = recent_posts(db, window)
    used_seeds = {r["seed_id"] for r in recent if r.get("seed_id")}
    max_w = max((c.get("weight", 1) for c in settings.categories.values()), default=1) or 1
    adj = category_adjustments(db)
    last_cats = [r["category"] for r in recent[:streak_max]]
    streak_cat = last_cats[0] if len(last_cats) == streak_max and len(set(last_cats)) == 1 else None

    for c in cands:
        c.notes = []
        sims = [similarity(c.title, r["title"]) for r in recent]
        max_sim = max(sims, default=0.0)
        kw = max((keyword_overlap(c.keywords, r["keywords"]) for r in recent), default=0.0)
        c.freshness = round(max(0.0, 1.0 - max_sim), 3)
        weight = settings.category(c.category).get("weight", 1)
        c.relevance = round(min(1.0, weight / max_w * float(adj.get(c.category, 1.0))), 3)
        c.duplicate_penalty = 0.0
        if c.seed_id and c.seed_id in used_seeds:
            c.duplicate_penalty += 1.0
            c.notes.append("최근 30개 안에 같은 시드 사용")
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
                 use_gemini_ideas: bool = True) -> tuple[TopicCandidate, list[TopicCandidate]]:
    cands = seed_candidates(settings)
    fresh_bank = [c for c in score_candidates(settings, db, list(cands), run_date) if c.duplicate_penalty < 1.0]
    # 시드가 부족하거나 다양성을 위해 Gemini 아이디어를 보탠다 (무료 한도 안에서만)
    if gemini is not None and use_gemini_ideas and gemini.available and len(fresh_bank) < 8:
        recent = recent_posts(db, 30)
        cat = _least_recent_category(settings, recent)
        try:
            cands += gemini_candidates(settings, gemini, cat, [r["title"] for r in recent])
        except (GeminiError, QuotaExceeded) as exc:
            log.warning("Gemini 주제 아이디어 생략: %s", exc)
    scored = score_candidates(settings, db, cands, run_date)
    min_c = int(settings.get("topics.min_candidates", 5))
    viable = [c for c in scored if c.duplicate_penalty < 1.0 and c.policy_risk_penalty == 0]
    if len(scored) < min_c:
        raise NoTopicAvailable(f"주제 후보가 {len(scored)}개뿐입니다 (최소 {min_c})")
    if not viable:
        raise NoTopicAvailable("중복·정책 위험이 없는 주제가 없습니다. topic_bank.yaml에 시드를 추가하거나 Gemini를 켜세요.")
    return viable[0], scored


def _least_recent_category(settings: Settings, recent: list[dict]) -> str:
    order = [r["category"] for r in recent]
    best, best_pos = None, -1
    for key in settings.categories:
        pos = order.index(key) if key in order else 10_000
        if pos > best_pos:
            best, best_pos = key, pos
    return best or next(iter(settings.categories))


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
