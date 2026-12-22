"""Gemini 무료 티어 클라이언트 (REST, httpx).

- 한 실행 max_calls_per_run, 하루 max_calls_per_day를 넘지 않는다 (UsageLedger).
- 429/RESOURCE_EXHAUSTED → 그날 차단 기록 후 QuotaExceeded. 다른(유료) 모델로 넘어가지 않는다.
- 5xx는 짧게 1회 재시도, 그래도 실패하면 GeminiError → 호출자는 오프라인 작성기로 대체한다.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from app.ai.usage import QuotaExceeded, UsageLedger
from app.config import Settings
from app.database.db import Database
from app.utils.logger import get_logger, mask

log = get_logger("gemini")
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
PROVIDER = "gemini"


class GeminiError(RuntimeError):
    pass


class GeminiClient:
    def __init__(self, settings: Settings, db: Database, http: httpx.Client | None = None):
        self.s = settings
        self.ledger = UsageLedger(db)
        self.http = http or httpx.Client(timeout=float(settings.get("gemini.timeout", 60)))
        self.model = str(settings.get("gemini.model", "gemini-3.8-flash"))
        self.run_calls = 0

    @property
    def available(self) -> bool:
        return self.s.gemini_available and not self.ledger.is_blocked(PROVIDER)

    def generate_json(self, prompt: str) -> Any:
        text = self.generate(prompt, json_mode=True)
        return parse_json(text)

    def generate(self, prompt: str, json_mode: bool = False) -> str:
        if not self.s.gemini_available:
            raise GeminiError("GEMINI_API_KEY 없음")
        self.ledger.check(
            PROVIDER,
            int(self.s.get("gemini.max_calls_per_day", 15)),
            self.run_calls,
            int(self.s.get("gemini.max_calls_per_run", 3)),
        )
        # temperature·top_p·top_k는 보내지 않는다: Gemini 3.x에서 폐지됐고 이후 모델은 400을 줄 수 있다 (공식 문서, 2026-12-22 확인)
        body: dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}]}
        if json_mode:
            body["generationConfig"] = {"responseMimeType": "application/json"}
        last: Exception | None = None
        for attempt in range(2):
            self.run_calls += 1
            self.ledger.add(PROVIDER)
            try:
                r = self.http.post(API.format(model=self.model), params={"key": self.s.gemini_key}, json=body)
            except httpx.HTTPError as exc:
                last = exc
                time.sleep(2)
                continue
            if r.status_code == 429 or "RESOURCE_EXHAUSTED" in r.text[:500]:
                self.ledger.block(PROVIDER, f"429 {r.text[:150]}")
                raise QuotaExceeded("Gemini 무료 한도 초과 (429) → 오늘은 Gemini를 쓰지 않는다")
            if r.status_code >= 500 and attempt == 0:
                last = GeminiError(f"{r.status_code}")
                time.sleep(3)
                continue
            if r.status_code != 200:
                raise GeminiError(f"Gemini 오류 {r.status_code}: {mask(r.text[:300])}")
            data = r.json()
            self._log_model(data.get("modelVersion"))
            text = response_text(data)
            if not text:
                raise GeminiError(f"Gemini 응답 형식 오류: {mask(json.dumps(data)[:300])}")
            return text
        raise GeminiError(f"Gemini 호출 실패: {mask(str(last))}")

    def _log_model(self, version: str | None) -> None:
        """실제로 응답한 모델을 남긴다. 지원이 끝난 모델은 오류 없이 다른 모델로 넘어가기 때문이다."""
        if version and not version.startswith(self.model):
            log.warning("Gemini 모델이 설정과 다름: 설정 %s, 응답 %s", self.model, version)
        else:
            log.info("Gemini 응답 모델: %s", version or "알 수 없음")


def response_text(data: dict[str, Any]) -> str:
    """답변 글만 모은다. parts에는 생각(thought) 조각이 먼저 오거나 답변이 여러 조각으로 나뉠 수 있다."""
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError):
        return ""
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


def parse_json(text: str) -> Any:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", t, re.S)
        if not m:
            raise GeminiError("JSON을 찾을 수 없음")
        return json.loads(m.group(1))
