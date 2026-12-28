"""Gemini 무료 티어 클라이언트 (REST, httpx).

- 한 실행 max_calls_per_run, 하루 max_calls_per_day를 넘지 않는다 (UsageLedger).
- 429/RESOURCE_EXHAUSTED → 그 모델을 그날 막고 gemini.fallback_models의 다음 무료 모델로. 유료 모델로는 넘어가지 않는다.
- 5xx·시간 초과면 바로 다음 모델로 가고, 그 모델은 이번 실행에서 다시 부르지 않는다. 남은 모델이 하나면 짧게 1회 재시도한다.
  모두 실패하면 호출자는 오프라인 작성기로 대체한다.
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
from app.run_summary import same_model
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
        self.models = list(dict.fromkeys([self.model, *(settings.get("gemini.fallback_models") or [])]))
        self.last: dict[str, Any] | None = None  # 마지막 호출 결과(모델 이름만, 프롬프트·키 없음)
        self.run_calls = 0
        self.run_down: set[str] = set()  # 이번 실행에서 5xx·시간 초과가 난 모델

    @property
    def available(self) -> bool:
        return self.s.gemini_available and not self.ledger.is_blocked(PROVIDER)

    def generate_json(self, prompt: str) -> Any:
        text = self.generate(prompt, json_mode=True)
        return parse_json(text)

    def generate(self, prompt: str, json_mode: bool = False) -> str:
        """설정 순서대로 무료 모델을 부른다. 모두 안 되면 첫 모델의 오류를 올려 호출자가 오프라인 작성기로 넘어가게 한다."""
        if not self.s.gemini_available:
            raise GeminiError("GEMINI_API_KEY 없음")
        self._check_limits()
        # temperature·top_p·top_k는 보내지 않는다: Gemini 3.x에서 폐지됐고 이후 모델은 400을 줄 수 있다 (공식 문서, 2026-12-22 확인)
        body: dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}]}
        if json_mode:
            body["generationConfig"] = {"responseMimeType": "application/json"}
        first: Exception | None = None
        # 혼잡한 모델을 거듭 불러 실행당 상한을 다 쓰면 본문을 못 쓴다 (2026-12-23~28: 5일 중 4일) → 실패한 모델은 건너뛴다
        free = [m for m in self.models if not self.ledger.is_blocked(_key(m))]
        order = [m for m in free if m not in self.run_down] or free
        for model in order:
            try:
                text, version = self._call(model, body, attempts=2 if model == order[-1] else 1)
            except (GeminiError, QuotaExceeded) as exc:
                first = first or exc
                log.warning("Gemini %s 실패: %s", model, mask(str(exc)))
                continue
            self._record("PASS", version, model != self.model)
            return text
        if all(self.ledger.is_blocked(_key(m)) for m in self.models):
            self.ledger.block(PROVIDER, "무료 모델 모두 429")
            first = first or QuotaExceeded("Gemini 무료 한도 초과 (429)")
        self._record("FAIL", None, len(self.models) > 1)
        raise first or GeminiError("부를 수 있는 Gemini 모델 없음")

    def _check_limits(self) -> None:
        self.ledger.check(
            PROVIDER,
            int(self.s.get("gemini.max_calls_per_day", 15)),
            self.run_calls,
            int(self.s.get("gemini.max_calls_per_run", 3)),
        )

    def _call(self, model: str, body: dict[str, Any], attempts: int = 2) -> tuple[str, str | None]:
        last: Exception | None = None
        for attempt in range(attempts):
            more = attempt + 1 < attempts
            self._check_limits()  # 재시도와 대체 모델 호출도 상한에 센다
            self.run_calls += 1
            self.ledger.add(PROVIDER)
            try:
                r = self.http.post(API.format(model=model), params={"key": self.s.gemini_key}, json=body)
            except httpx.HTTPError as exc:
                last = exc
                self.run_down.add(model)
                if more:
                    time.sleep(2)
                continue
            if r.status_code == 429 or "RESOURCE_EXHAUSTED" in r.text[:500]:
                self.ledger.block(_key(model), f"429 {r.text[:150]}")
                raise QuotaExceeded(f"{model} 무료 한도 초과 (429) → 오늘은 이 모델을 쓰지 않는다")
            if r.status_code >= 500:
                self.run_down.add(model)
                if more:
                    time.sleep(3)
                    continue
            if r.status_code != 200:
                raise GeminiError(f"Gemini 오류 {r.status_code}: {mask(r.text[:300])}")
            data = r.json()
            self._log_model(model, data.get("modelVersion"))
            text = response_text(data)
            if not text:
                raise GeminiError(f"Gemini 응답 형식 오류: {mask(json.dumps(data)[:300])}")
            return text, data.get("modelVersion")
        raise GeminiError(f"Gemini 호출 실패: {mask(str(last))}")

    def _record(self, status: str, actual: str | None, fallback: bool) -> None:
        self.last = {"model_requested": self.model, "model_actual": actual, "fallback_used": fallback, "status": status}
        log.info("Gemini 결과: %s", json.dumps(self.last))

    def _log_model(self, model: str, version: str | None) -> None:
        """실제로 응답한 모델을 남긴다. 지원이 끝난 모델은 오류 없이 다른 모델로 넘어가기 때문이다."""
        if version and not same_model(model, version):
            log.warning("Gemini 모델이 설정과 다름: 설정 %s, 응답 %s", model, version)
        else:
            log.info("Gemini 응답 모델: %s", version or "알 수 없음")


def _key(model: str) -> str:
    """모델마다 따로 막기 위한 원장 이름. 호출 수는 PROVIDER 하나로 합쳐 센다."""
    return f"{PROVIDER}:{model}"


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
