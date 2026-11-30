"""자체 예약 게시 스케줄러.

Threads 게시 API는 즉시 게시만 된다 → 예약 시각(07:00 KST)을 기록해 두고, GitHub Actions가 실행될 때 게시 가능 여부를 판단한다.
GitHub cron은 수 시간 늦을 수 있다 (FactBokAI 실측 3~6시간). 그래서
- 07:00 이전 실행: 만들기는 하되 게시하지 않는다 (WAIT)
- 07:00 ~ publish_window_end(23:00): 게시 (오늘 아직 안 올렸으면)
- 그 이후: 오늘은 게시하지 않는다 (새벽 게시 방지, 다음 날 07:00에)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.config import Settings
from app.utils.timeutil import hhmm_today, now


@dataclass
class WindowDecision:
    can_publish: bool
    reason: str
    scheduled_at: str


def publish_window(settings: Settings, at: datetime | None = None) -> WindowDecision:
    t = at or now()
    start = hhmm_today(str(settings.get("schedule.daily_time", "07:00")), t)
    end = hhmm_today(str(settings.get("schedule.publish_window_end", "23:00")), t)
    if t < start:
        return WindowDecision(False, f"게시 시각 전 ({start:%H:%M} KST부터)", start.isoformat())
    if t > end:
        return WindowDecision(False, f"게시 허용 시간 지남 ({end:%H:%M} KST까지) → 다음 날로", (start + timedelta(days=1)).isoformat())
    return WindowDecision(True, "게시 허용 시간", start.isoformat())


def next_publish_at(settings: Settings, published_today: bool, at: datetime | None = None) -> str:
    """대시보드 표시용 다음 게시 시각."""
    t = at or now()
    start = hhmm_today(str(settings.get("schedule.daily_time", "07:00")), t)
    w = publish_window(settings, t)
    if published_today or (not w.can_publish and t >= start):
        return (start + timedelta(days=1)).isoformat()
    return start.isoformat() if t < start else t.isoformat()
