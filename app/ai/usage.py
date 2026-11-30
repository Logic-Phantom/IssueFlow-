"""무료 한도 원장 (provider_usage). 한도를 넘으면 QuotaExceeded를 던지고 유료 대체 없이 멈춘다."""

from __future__ import annotations

from app.database.db import Database
from app.utils.timeutil import today_kst


class QuotaExceeded(RuntimeError):
    """무료 한도 초과. 재시도하지 않는다."""


class UsageLedger:
    def __init__(self, db: Database):
        self.db = db

    def _row(self, provider: str, day: str | None = None) -> dict:
        day = day or today_kst()
        r = self.db.one("SELECT * FROM provider_usage WHERE provider = ? AND day = ?", (provider, day))
        return r or {"provider": provider, "day": day, "calls": 0, "units": 0, "bytes": 0, "blocked": 0}

    def calls_today(self, provider: str) -> int:
        return int(self._row(provider)["calls"])

    def is_blocked(self, provider: str) -> bool:
        return bool(self._row(provider)["blocked"])

    def check(self, provider: str, daily_limit: int, run_calls: int = 0, run_limit: int | None = None) -> None:
        row = self._row(provider)
        if row["blocked"]:
            raise QuotaExceeded(f"{provider}: 오늘 한도 초과로 차단됨 ({row['detail'] if 'detail' in row else ''})")
        if row["calls"] >= daily_limit:
            raise QuotaExceeded(f"{provider}: 일일 무료 한도 {daily_limit}회 도달")
        if run_limit is not None and run_calls >= run_limit:
            raise QuotaExceeded(f"{provider}: 실행당 한도 {run_limit}회 도달")

    def add(self, provider: str, calls: int = 1, units: int = 0, nbytes: int = 0) -> None:
        day = today_kst()
        self.db.execute(
            "INSERT INTO provider_usage(provider, day, calls, units, bytes) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(provider, day) DO UPDATE SET calls = calls + excluded.calls, "
            "units = units + excluded.units, bytes = bytes + excluded.bytes",
            (provider, day, calls, units, nbytes),
        )

    def block(self, provider: str, reason: str) -> None:
        day = today_kst()
        self.db.execute(
            "INSERT INTO provider_usage(provider, day, blocked, detail) VALUES (?, ?, 1, ?) "
            "ON CONFLICT(provider, day) DO UPDATE SET blocked = 1, detail = excluded.detail",
            (provider, day, reason[:300]),
        )
        self.db.log("WARN", "quota_blocked", f"{provider}: {reason}")

    def summary(self, days: int = 7) -> list[dict]:
        return self.db.all("SELECT * FROM provider_usage ORDER BY day DESC, provider LIMIT ?", (days * 5,))
