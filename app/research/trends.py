"""사회 이슈 트렌드 읽기 (무료, API 키 없음).

카테고리마다 config/categories.yaml 의 trend_terms 로 Google 뉴스 RSS를 검색해 최근 기사 제목을 모은다.
- 연예·스포츠·정치 인물·범죄 사건 기사는 버린다 (settings.yaml trends.exclude_*). 주제가 개인·정파 공방으로 흐르지 않게.
- 남은 제목에서 갈등 신호(논란·갈등·찬반·형평성 …)를 세어 카테고리별 "열기"를 낸다.
- 기사 제목은 주제 발상의 재료로만 쓴다. 게시 본문에 인용하지 않고, 기사 속 숫자는 쓰지 않는다 (숫자는 ECOS만).
- 같은 날 다시 실행되면 DB(kv_store)에 저장한 결과를 쓴다. 실패하면 빈 결과 → 시드로 계속.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from app.config import Settings
from app.utils.logger import get_logger

log = get_logger("trends")
USER_AGENT = "Mozilla/5.0 (compatible; IssueFlow/1.0; +https://github.com/Logic-Phantom/IssueFlow-)"


@dataclass
class CategoryTrend:
    category: str
    headlines: list[dict[str, str]] = field(default_factory=list)  # {title, source, published}
    division: int = 0           # 갈등 신호가 있는 제목 수
    hot_terms: list[str] = field(default_factory=list)  # 제목에 실제로 나온 trend_terms
    error: str = ""

    @property
    def heat(self) -> float:
        """갈등 신호 비중을 앞세운 열기 점수."""
        return self.division * 1.0 + len(self.headlines) * 0.1


@dataclass
class TrendReport:
    day: str
    categories: dict[str, CategoryTrend] = field(default_factory=dict)

    def ranked(self, min_headlines: int, weights: dict[str, float] | None = None) -> list[CategoryTrend]:
        """열기 순. weights(카테고리 가중치)를 주면 열기에 곱해, 편이 갈리는 카테고리를 앞세운다."""
        w = weights or {}
        rows = [t for t in self.categories.values() if len(t.headlines) >= min_headlines]
        return sorted(rows, key=lambda t: t.heat * float(w.get(t.category, 1.0)), reverse=True)

    def hot_terms(self) -> set[str]:
        return {term for t in self.categories.values() for term in t.hot_terms}

    def to_json(self) -> dict[str, Any]:
        return {"day": self.day, "categories": {k: v.__dict__ for k, v in self.categories.items()}}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "TrendReport":
        return cls(day=data.get("day", ""), categories={k: CategoryTrend(**v) for k, v in (data.get("categories") or {}).items()})


def build_query(terms: list[str], days: int) -> str:
    quoted = [f'"{t}"' if " " in t else t for t in terms]
    return " OR ".join(quoted) + f" when:{days}d"


def split_title(raw: str) -> tuple[str, str]:
    """'기사 제목 - 언론사' → (제목, 언론사)."""
    if " - " in raw:
        title, src = raw.rsplit(" - ", 1)
        return title.strip(), src.strip()
    return raw.strip(), ""


def excluded(settings: Settings, title: str, source: str) -> bool:
    words = [str(w) for w in (settings.get("trends.exclude_words", []) or [])]
    sources = [str(w) for w in (settings.get("trends.exclude_sources", []) or [])]
    return any(w and w in title for w in words) or any(s and s in source for s in sources)


def parse_rss(settings: Settings, content: bytes, terms: list[str], limit: int) -> CategoryTrend:
    trend = CategoryTrend(category="")
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        trend.error = f"RSS 파싱 실패: {exc}"
        return trend
    division_words = [str(w) for w in (settings.get("trends.division_words", []) or [])]
    seen: set[str] = set()
    for item in root.findall(".//item"):
        title, src = split_title(item.findtext("title") or "")
        src = (item.findtext("source") or src or "").strip()
        key = re.sub(r"\W", "", title)[:40]
        if not title or key in seen or excluded(settings, title, src):
            continue
        seen.add(key)
        trend.headlines.append({"title": title, "source": src, "published": (item.findtext("pubDate") or "").strip()})
        if any(w in title for w in division_words):
            trend.division += 1
        for t in terms:
            if t in title and t not in trend.hot_terms:
                trend.hot_terms.append(t)
        if len(trend.headlines) >= limit:
            break
    return trend


def fetch_trends(settings: Settings, day: str, http: httpx.Client | None = None, db: Any = None) -> TrendReport:
    """카테고리별 트렌드. db가 있으면 같은 날 결과를 다시 쓴다."""
    if db is not None:
        cached = db.kv_get(f"trends:{day}")
        if cached:
            return TrendReport.from_json(cached)
    report = TrendReport(day=day)
    if not settings.get("trends.enabled", True):
        return report
    client = http or httpx.Client(timeout=float(settings.get("trends.timeout", 20)), follow_redirects=True,
                                  headers={"User-Agent": USER_AGENT})
    base = str(settings.get("trends.rss_url"))
    params = settings.get("trends.params", {}) or {}
    days = int(settings.get("trends.days", 3))
    limit = int(settings.get("trends.max_items_per_category", 30))
    ok = 0
    for key, cat in settings.categories.items():
        terms = [str(t) for t in (cat.get("trend_terms") or [])]
        if not terms:
            continue
        url = f"{base}?q={quote(build_query(terms, days))}&" + "&".join(f"{k}={quote(str(v))}" for k, v in params.items())
        try:
            r = client.get(url)
            r.raise_for_status()
            t = parse_rss(settings, r.content, terms, limit)
            ok += int(not t.error)
        except httpx.HTTPError as exc:
            t = CategoryTrend(category=key, error=f"조회 실패: {type(exc).__name__}")
        t.category = key
        report.categories[key] = t
    if db is not None and ok:
        db.kv_set(f"trends:{day}", report.to_json())
    log.info("트렌드: %s", ", ".join(f"{k} {len(v.headlines)}건/갈등 {v.division}" for k, v in report.categories.items()))
    return report
