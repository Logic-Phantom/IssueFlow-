"""KST 시간 도우미. 테스트에서 ISSUEFLOW_NOW(ISO 8601)로 현재 시각을 고정할 수 있다."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def now() -> datetime:
    fixed = os.environ.get("ISSUEFLOW_NOW")
    if fixed:
        dt = datetime.fromisoformat(fixed)
        return dt if dt.tzinfo else dt.replace(tzinfo=KST)
    return datetime.now(KST)


def today_kst() -> str:
    return now().astimezone(KST).date().isoformat()


def iso(dt: datetime | None = None) -> str:
    return (dt or now()).astimezone(KST).isoformat(timespec="seconds")


def parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        v = value.replace("Z", "+00:00")
        if len(v) >= 5 and (v[-5] in "+-") and v[-3] != ":":  # +0000 → +00:00 (Threads timestamp)
            v = v[:-2] + ":" + v[-2:]
        dt = datetime.fromisoformat(v)
        return dt if dt.tzinfo else dt.replace(tzinfo=KST)
    except ValueError:
        return None


def hhmm_today(hhmm: str, base: datetime | None = None) -> datetime:
    b = (base or now()).astimezone(KST)
    h, m = (int(x) for x in hhmm.split(":"))
    return b.replace(hour=h, minute=m, second=0, microsecond=0)
