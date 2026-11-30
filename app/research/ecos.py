"""한국은행 ECOS Open API (무료). ECOS_API_KEY가 없으면 공식 테스트 키 'sample'(최대 10행)을 쓴다.

URL: {base}/StatisticSearch/{KEY}/json/kr/{start}/{end}/{STAT_CODE}/{CYCLE}/{FROM}/{TO}/{ITEM}
derive: yoy → 최신 월 값과 12개월 전 값을 각각 1행씩 조회해 전년동월대비(%)를 계산한다 (계산식은 claim에 명시).
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import httpx

from app.config import env
from app.schemas import Fact
from app.utils.logger import get_logger, mask
from app.utils.timeutil import iso, now

log = get_logger("ecos")
PORTAL = "https://ecos.bok.or.kr/"


class EcosError(RuntimeError):
    pass


def _ym_shift(ym: str, months: int) -> str:
    y, m = int(ym[:4]), int(ym[4:6])
    total = y * 12 + (m - 1) + months
    return f"{total // 12:04d}{total % 12 + 1:02d}"


def _period_label(ym: str) -> str:
    return f"{ym[:4]}년 {int(ym[4:6])}월"


class EcosClient:
    def __init__(self, base_url: str, http: httpx.Client | None = None, key: str | None = None):
        self.base = base_url.rstrip("/")
        self.key = key or env("ECOS_API_KEY") or "sample"
        self.http = http or httpx.Client(timeout=20)

    def rows(self, stat_code: str, cycle: str, start: str, end: str, item: str, limit: int = 10) -> list[dict[str, Any]]:
        url = f"{self.base}/StatisticSearch/{self.key}/json/kr/1/{limit}/{stat_code}/{cycle}/{start}/{end}/{item}"
        try:
            r = self.http.get(url)
        except httpx.HTTPError as exc:
            raise EcosError(f"ECOS 연결 실패: {mask(str(exc))}") from exc
        if r.status_code != 200:
            raise EcosError(f"ECOS HTTP {r.status_code}")
        data = r.json()
        if "StatisticSearch" not in data:
            msg = (data.get("RESULT") or {}).get("MESSAGE", str(data)[:200])
            raise EcosError(f"ECOS 응답 없음: {msg}")
        return data["StatisticSearch"].get("row", [])

    def latest(self, stat_code: str, cycle: str, item: str, today: date | None = None) -> dict[str, Any]:
        t = today or now().date()
        end = f"{t.year:04d}{t.month:02d}"
        start = _ym_shift(end, -8)
        rows = [r for r in self.rows(stat_code, cycle, start, end, item) if r.get("DATA_VALUE") not in (None, "")]
        if not rows:
            raise EcosError(f"{stat_code} 최근 데이터 없음")
        return sorted(rows, key=lambda r: r["TIME"])[-1]

    def fact(self, series: dict[str, Any]) -> Fact:
        code, cycle, item = series["stat_code"], series.get("cycle", "M"), series["item_code"]
        row = self.latest(code, cycle, item)
        period = row["TIME"]
        unit = series.get("unit", row.get("UNIT_NAME", ""))
        stat_name = re.sub(r"^[\d\.]+\s*", "", str(row.get("STAT_NAME") or series.get("label", code)))  # 통계표 번호 제거
        if series.get("derive") == "yoy":
            prev_ym = _ym_shift(period, -12)
            prev = self.rows(code, cycle, prev_ym, prev_ym, item, limit=1)
            if not prev:
                raise EcosError(f"{code} 12개월 전 값 없음")
            cur, old = float(row["DATA_VALUE"]), float(prev[0]["DATA_VALUE"])
            value = f"{(cur / old - 1) * 100:.1f}"
            method = f" (ECOS {stat_name} {_period_label(period)}과 {_period_label(prev_ym)} 비교 계산)"
        else:
            value = f"{float(row['DATA_VALUE']):.{int(series.get('decimals', 2))}f}"
            method = ""
        claim = series["claim_template"].format(period=_period_label(period), value=value)
        return Fact(
            source=f"한국은행 경제통계시스템(ECOS) {stat_name}",
            source_url=f"{PORTAL}#/SearchStat?statCode={code}",
            published_at=method.strip(" ()"),  # 파생 계산이면 계산 근거를 남긴다
            data_period=_period_label(period),
            retrieved_at=iso(),
            claim=claim,
            value=value,
            unit=unit,
            verification="verified",
            series_id=series["id"],
        )
