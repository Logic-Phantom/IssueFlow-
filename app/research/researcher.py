"""자료 조사: 주제와 연결된 공식 통계를 가져와 검증된 사실(Fact)로 만든다.

- 시드의 fact_series 또는 카테고리에 연결된 ECOS 시리즈만 조회한다.
- 같은 날 이미 받은 시리즈는 DB 캐시(research_sources)를 쓴다 (API 호출 절약).
- 실패하면 사실 없이 진행한다 → 콘텐츠는 의견형으로 쓰고, 통계형(F)은 고르지 않는다. 수치를 지어내지 않는다.
- 2개 이상 사실이 있으면 모두 붙여 비교할 수 있게 한다.
"""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.database.db import Database
from app.research.ecos import EcosClient, EcosError
from app.schemas import Fact, TopicCandidate
from app.utils.logger import get_logger
from app.utils.timeutil import today_kst

log = get_logger("research")


def series_for(settings: Settings, cand: TopicCandidate) -> list[dict[str, Any]]:
    all_series = settings.get("research.ecos.series", []) or []
    wanted: list[str] = []
    if cand.seed_id:  # 시드는 사람이 관련 있다고 지정한 통계만 쓴다 (없으면 의견형)
        seed = next((s for s in settings.seeds if s["id"] == cand.seed_id), {})
        wanted = list(seed.get("fact_series", []) or [])
    else:
        wanted = [s["id"] for s in all_series if cand.category in (s.get("categories") or [])][:1]
    return [s for s in all_series if s["id"] in wanted]


def _cached(db: Database, series_id: str) -> Fact | None:
    r = db.one(
        "SELECT * FROM research_sources WHERE series_id = ? AND verification = 'verified' AND substr(retrieved_at, 1, 10) = ? "
        "ORDER BY id DESC LIMIT 1", (series_id, today_kst()))
    if not r:
        return None
    return Fact(**{k: r[k] for k in ("source", "source_url", "published_at", "data_period", "retrieved_at", "claim",
                                       "value", "unit", "verification", "series_id")})


def research(settings: Settings, db: Database, cand: TopicCandidate, client: EcosClient | None = None,
             offline: bool = False) -> list[Fact]:
    if not settings.get("research.ecos.enabled", True):
        return []
    facts: list[Fact] = []
    for s in series_for(settings, cand):
        cached = _cached(db, s["id"])
        if cached:
            facts.append(cached)
            continue
        if offline:
            continue
        try:
            client = client or EcosClient(settings.get("research.ecos.base_url"))
            fact = client.fact(s)
            facts.append(fact)
            db.insert("research_sources", fact.model_dump() | {"content_id": None})
        except (EcosError, KeyError, ValueError) as exc:
            log.warning("자료 조사 실패(%s): %s → 사실 없이 의견형으로 진행", s["id"], exc)
            db.log("WARN", "research_failed", f"{s['id']}: {exc}")
    return facts
