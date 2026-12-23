"""성과 수집 (Threads Insights API, threads_manage_insights).

- 게시 후 24시간·72시간·7일 시점 스냅샷을 한 번씩 (content_id, kind) UNIQUE.
- 누적(cumulative)은 실행할 때마다 갱신. 계정 지표(followers_count·clicks·views)는 날짜별 account 스냅샷.
- 지원되지 않거나 실패한 지표는 NULL + 사유(status). 값을 추정하지 않는다.
- profile views 지표는 Threads API에 없다 → 항상 NULL(unsupported).
- 투표가 붙은 게시물은 투표 결과를 poll_results에 저장한다 (암호화 DB 안에서만, 공개 후속 글 없음).
  마감(expiration) 뒤 한 번 더 받아 final=1로 두고 그 뒤로는 조회하지 않는다.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from app.config import Settings
from app.database.db import Database
from app.publish.base import ErrorKind, PublishError
from app.publish.threads import ThreadsClient
from app.utils.timeutil import iso, now, parse, today_kst

MEDIA_METRICS = ["views", "likes", "replies", "reposts", "quotes", "shares"]
USER_METRICS = ["views", "clicks", "followers_count"]


def due_kinds(settings: Settings, published_at: str, existing: set[str]) -> list[str]:
    snaps = settings.get("analytics.snapshots", {"h24": 24, "h72": 72, "d7": 168})
    pub = parse(published_at)
    if not pub:
        return []
    age = now() - pub
    out = [k for k, hours in snaps.items() if k not in existing and age >= timedelta(hours=float(hours))]
    out.append("cumulative")
    return out


def collect_polls(db: Database, client: ThreadsClient, result: dict[str, Any]) -> None:
    rows = db.all("SELECT q.content_id, q.threads_media_id, c.draft_json FROM publish_queue q JOIN content_posts c ON c.id = q.content_id "
                  "LEFT JOIN poll_results p ON p.content_id = q.content_id "
                  "WHERE q.status = 'PUBLISHED' AND q.mode = 'live' AND q.threads_media_id != '' AND c.format = 'TEXT' "
                  "AND COALESCE(p.final, 0) = 0")
    result.setdefault("polls", 0)
    for r in rows:
        try:
            if not (json.loads(r["draft_json"] or "{}").get("poll")):
                continue
        except ValueError:
            continue
        try:
            res = client.poll_result(r["threads_media_id"])
        except PublishError as exc:
            result["errors"].append(f"poll {r['content_id']}: {exc.kind.value}")
            if exc.kind == ErrorKind.AUTH:
                return
            continue
        if res is None:
            continue
        exp = parse(res["expiration"])
        db.execute("DELETE FROM poll_results WHERE content_id = ?", (r["content_id"],))
        db.insert("poll_results", {"content_id": r["content_id"], "threads_media_id": r["threads_media_id"],
                                   "options": res["options"], "percentages": res["percentages"],
                                   "total_votes": res["total_votes"], "expiration": res["expiration"],
                                   "final": int(bool(exp and now() >= exp)), "collected_at": iso()})
        result["polls"] += 1


def collect(settings: Settings, db: Database, client: ThreadsClient) -> dict[str, Any]:
    rows = db.all("SELECT q.content_id, q.threads_media_id, q.published_at FROM publish_queue q "
                  "WHERE q.status = 'PUBLISHED' AND q.mode = 'live' AND q.threads_media_id != ''")
    result = {"posts": 0, "snapshots": 0, "errors": [], "account": None}
    for r in rows:
        existing = {s["kind"] for s in db.all("SELECT kind FROM performance_snapshots WHERE content_id = ?", (r["content_id"],))}
        kinds = due_kinds(settings, r["published_at"], existing)
        pub = parse(r["published_at"])
        if pub and now() - pub > timedelta(days=30) and "cumulative" in existing:
            kinds = [k for k in kinds if k != "cumulative"]  # 30일 지난 게시물은 누적 갱신 중단
        if not kinds:
            continue
        try:
            m = client.media_insights(r["threads_media_id"], MEDIA_METRICS)
        except PublishError as exc:
            result["errors"].append(f"{r['content_id']}: {exc.kind.value}")
            if exc.kind == ErrorKind.AUTH:
                break
            continue
        if "PERMISSION" in (m.get("_errors") or {}).values():
            result["errors"].append(f"{r['content_id']}: {ErrorKind.PERMISSION.value}")  # 지표별 권한 거부도 남긴다
        result["posts"] += 1
        status = {k: ("no_value" if m.get(k) is None else "ok") for k in MEDIA_METRICS} | {k: v for k, v in (m.get("_errors") or {}).items()}
        status["profile_views"] = "unsupported"
        for kind in kinds:
            row = {"content_id": r["content_id"], "threads_media_id": r["threads_media_id"], "kind": kind, "collected_at": iso(),
                   **{k: m.get(k) for k in MEDIA_METRICS}, "clicks": None, "followers_count": None, "profile_views": None,
                   "status": json.dumps(status, ensure_ascii=False)}
            if kind == "cumulative":
                db.execute("DELETE FROM performance_snapshots WHERE content_id = ? AND kind = 'cumulative'", (r["content_id"],))
            db.insert("performance_snapshots", row)
            result["snapshots"] += 1
    if settings.get("poll.collect_results", True):
        collect_polls(db, client, result)
    # 계정 지표 (하루 1회)
    day_kind = f"account:{today_kst()}"
    if not db.one("SELECT id FROM performance_snapshots WHERE kind = ?", (day_kind,)):
        try:
            u = client.user_insights(USER_METRICS)
            status = {k: ("no_value" if u.get(k) is None else "ok") for k in USER_METRICS} | (u.get("_errors") or {})
            status["profile_views"] = "unsupported"
            db.insert("performance_snapshots", {"content_id": None, "threads_media_id": None, "kind": day_kind, "collected_at": iso(),
                                                "views": u.get("views"), "clicks": u.get("clicks"),
                                                "followers_count": u.get("followers_count"), "profile_views": None,
                                                "status": json.dumps(status, ensure_ascii=False)})
            result["account"] = {k: u.get(k) for k in USER_METRICS}
            if "PERMISSION" in (u.get("_errors") or {}).values():
                result["errors"].append(f"account: {ErrorKind.PERMISSION.value}")
        except PublishError as exc:
            result["errors"].append(f"account: {exc.kind.value}")
    db.log("INFO", "analytics_sync", json.dumps({k: v for k, v in result.items() if k != "account"}, ensure_ascii=False))
    return result
