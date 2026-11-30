"""성과 보고서와 콘텐츠 개선(최적화).

- 기준 스냅샷: 72시간(h72) → 없으면 24시간(h24). 서로 다른 시점을 섞어 비교하지 않는다.
- 그룹별(카테고리·형식·전개 유형·레이아웃·게시 시각) 조회수 중앙값, 댓글률·공유율, 표본 수. min_samples 미만은 "판단 보류".
- 최적화: 카테고리별 조회 중앙값 / 전체 중앙값 비율을 ±optimizer_max_adjust 안에서 주제 점수 가중치로 반영.
  표본 optimizer_min_samples 미만이면 반영하지 않는다. 정책 위험(policy_risk)이 있던 게시물은 계산에서 뺀다.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Any

from app.config import Settings
from app.database.db import Database
from app.utils.timeutil import iso, parse


def rows_for(db: Database, kind: str) -> list[dict[str, Any]]:
    return db.all(
        "SELECT c.id, c.category, c.format, c.structure, c.layout, c.policy_risk, q.published_at, "
        "p.views, p.likes, p.replies, p.reposts, p.quotes, p.shares FROM performance_snapshots p "
        "JOIN content_posts c ON c.id = p.content_id JOIN publish_queue q ON q.content_id = c.id WHERE p.kind = ?", (kind,))


def _rate(a: int | None, b: int | None) -> float | None:
    return round(a / b * 100, 2) if a is not None and b else None


def group_table(rows: list[dict[str, Any]], key: str, min_samples: int) -> list[dict[str, Any]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        k = r[key] if key != "hour" else (f"{parse(r['published_at']).hour:02d}시" if parse(r["published_at"]) else "?")
        groups[str(k)].append(r)
    out = []
    for k, rs in sorted(groups.items()):
        views = [r["views"] for r in rs if r["views"] is not None]
        reply = [x for x in (_rate(r["replies"], r["views"]) for r in rs) if x is not None]
        share = [x for x in (_rate((r["shares"] or 0) + (r["reposts"] or 0), r["views"]) if r["views"] else None for r in rs) if x is not None]
        out.append({
            "group": k, "n": len(rs), "views_median": statistics.median(views) if views else None,
            "reply_rate_median": statistics.median(reply) if reply else None,
            "share_rate_median": statistics.median(share) if share else None,
            "judgement": "판단 보류 (표본 부족)" if len(rs) < min_samples else "비교 가능",
        })
    return out


def build_report(settings: Settings, db: Database) -> dict[str, Any]:
    min_s = int(settings.get("analytics.min_samples", 5))
    rows = rows_for(db, "h72")
    basis = "h72"
    if not rows:
        rows, basis = rows_for(db, "h24"), "h24"
    acct = db.all("SELECT kind, followers_count, clicks, views FROM performance_snapshots WHERE kind LIKE 'account:%' ORDER BY kind")
    follower_change = None
    fc = [a["followers_count"] for a in acct if a["followers_count"] is not None]
    if len(fc) >= 2:
        follower_change = fc[-1] - fc[0]
    return {
        "generated_at": iso(), "basis": basis, "posts": len(rows), "min_samples": min_s,
        "by_category": group_table(rows, "category", min_s),
        "by_format": group_table(rows, "format", min_s),
        "by_structure": group_table(rows, "structure", min_s),
        "by_layout": group_table(rows, "layout", min_s),
        "by_hour": group_table(rows, "hour", min_s),
        "followers": {"first": fc[0] if fc else None, "last": fc[-1] if fc else None, "change": follower_change},
        "link_clicks_total": sum(a["clicks"] or 0 for a in acct) if acct else None,
        "note": "데이터가 없으면 숫자를 만들지 않는다. 지원되지 않는 지표는 비어 있다.",
    }


def optimize(settings: Settings, db: Database) -> dict[str, Any]:
    min_n = int(settings.get("analytics.optimizer_min_samples", 8))
    cap = float(settings.get("analytics.optimizer_max_adjust", 0.2))
    rows = [r for r in (rows_for(db, "h72") or rows_for(db, "h24")) if not r["policy_risk"] and r["views"] is not None]
    if len(rows) < min_n:
        return {"applied": False, "reason": f"전체 표본 {len(rows)} < {min_n} (판단 보류)", "multipliers": {}}
    overall = statistics.median(r["views"] for r in rows) or 1
    by: dict[str, list[int]] = defaultdict(list)
    for r in rows:
        by[r["category"]].append(r["views"])
    mult = {}
    for cat, vs in by.items():
        if len(vs) < max(3, min_n // 2):
            continue
        ratio = statistics.median(vs) / overall
        mult[cat] = round(min(1 + cap, max(1 - cap, ratio)), 3)
    db.kv_set("optimizer.category_multipliers", mult)
    db.log("INFO", "optimizer", f"category multipliers {mult}")
    return {"applied": bool(mult), "multipliers": mult, "samples": len(rows)}


def to_markdown(rep: dict[str, Any]) -> str:
    lines = [f"# IssueFlow 성과 보고서", "", f"- 생성: {rep['generated_at']}", f"- 기준 스냅샷: {rep['basis']} / 게시물 {rep['posts']}개 / 판단 최소 표본 {rep['min_samples']}",
             f"- 팔로워: {rep['followers']}", ""]
    for title, key in (("카테고리별", "by_category"), ("형식별", "by_format"), ("전개 유형별", "by_structure"),
                       ("레이아웃별", "by_layout"), ("게시 시각별", "by_hour")):
        lines += [f"## {title}", "", "| 그룹 | 표본 | 조회 중앙값 | 댓글률% | 공유율% | 판단 |", "|---|---:|---:|---:|---:|---|"]
        for g in rep[key]:
            lines.append(f"| {g['group']} | {g['n']} | {g['views_median'] if g['views_median'] is not None else '-'} | "
                         f"{g['reply_rate_median'] if g['reply_rate_median'] is not None else '-'} | "
                         f"{g['share_rate_median'] if g['share_rate_median'] is not None else '-'} | {g['judgement']} |")
        if not rep[key]:
            lines.append("| (데이터 없음) | 0 | - | - | - | 판단 보류 |")
        lines.append("")
    lines.append(rep["note"])
    return "\n".join(lines)
