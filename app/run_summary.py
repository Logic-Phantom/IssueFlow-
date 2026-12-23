"""공통 실행 요약 v1 (docs/RUN_SUMMARY_SCHEMA.md). 네 저장소가 똑같은 파일을 쓴다.

실행이 끝날 때 JSON 1개를 파일로 남기고, 같은 내용을 로그 한 줄(RUN_SUMMARY_JSON=...)로 찍는다.
정해진 필드만 담는다. 프롬프트·게시 글·지표 수치·오류 문구·토큰은 넣지 않는다.
요약을 만들다 실패해도 원래 실행 결과(종료 코드)는 바꾸지 않는다.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MARKER = "RUN_SUMMARY_JSON="
KST = timezone(timedelta(hours=9))
STATUSES = ("PASS", "PARTIAL", "FAIL", "BLOCKED")
ANALYTICS = ("ok", "api_disabled", "no_scope", "none")
FIELDS = ("schema_version", "repo", "workflow", "run_at_kst", "status", "model_requested", "model_actual",
          "fallback_used", "analytics_status", "error_code")
_CODE = re.compile(r"[A-Za-z][A-Za-z_]{0,39}")          # 숫자를 막아 토큰·ID가 섞이지 못하게 한다
_MODEL = re.compile(r"(?:gemini|gemma)-[a-z0-9.\-]{1,50}")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.\-]{0,49}")
_VERSION_SUFFIX = re.compile(r"-(?:\d{3}|preview(?:-[\d\-]+)?)")


def same_model(requested: str | None, actual: str | None) -> bool:
    """버전 꼬리표(-001, -preview-09-2026)만 다르면 같은 모델. '-lite'는 다른 모델이다."""
    if not requested or not actual:
        return requested == actual
    return actual == requested or (actual.startswith(requested) and bool(_VERSION_SUFFIX.fullmatch(actual[len(requested):])))


def model_replaced(summary: dict[str, Any]) -> bool:
    """대체 호출을 하지 않았는데 다른 모델이 답한 경우(조용한 교체)."""
    asked, got = summary.get("model_requested"), summary.get("model_actual")
    return bool(asked and got) and not summary.get("fallback_used") and not same_model(asked, got)


def build(repo: str, status: str, *, workflow: str, model: dict[str, Any] | None = None, analytics_status: str = "none",
          error_code: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    model = model or {}

    def name(key: str) -> str | None:
        value = model.get(key)
        return value if isinstance(value, str) and _MODEL.fullmatch(value) else None

    return {
        "schema_version": SCHEMA_VERSION, "repo": repo, "workflow": os.environ.get("GITHUB_WORKFLOW") or workflow,
        "run_at_kst": (now or datetime.now(KST)).astimezone(KST).isoformat(timespec="seconds"), "status": status,
        "model_requested": name("model_requested"), "model_actual": name("model_actual"),
        "fallback_used": bool(model.get("fallback_used")), "analytics_status": analytics_status,
        "error_code": None if not error_code else (error_code if _CODE.fullmatch(error_code) else "unknown"),
    }


def problems(summary: Any) -> list[str]:
    """스키마 위반 목록. 비어 있으면 정상."""
    if not isinstance(summary, dict):
        return ["객체가 아님"]
    out = [f"없는 필드: {k}" for k in FIELDS if k not in summary] + [f"허용하지 않는 필드: {k}" for k in summary if k not in FIELDS]
    if out:
        return out
    if summary["schema_version"] != SCHEMA_VERSION:
        out.append("모르는 schema_version")
    for key in ("repo", "workflow"):
        if not (isinstance(summary[key], str) and _LABEL.fullmatch(summary[key])):
            out.append(f"{key} 형식")
    try:
        if datetime.fromisoformat(summary["run_at_kst"]).utcoffset() != timedelta(hours=9):
            out.append("run_at_kst가 KST가 아님")
    except (TypeError, ValueError):
        out.append("run_at_kst 형식")
    if summary["status"] not in STATUSES:
        out.append("status 값")
    if summary["analytics_status"] not in ANALYTICS:
        out.append("analytics_status 값")
    if not isinstance(summary["fallback_used"], bool):
        out.append("fallback_used 형식")
    for key in ("model_requested", "model_actual"):
        if summary[key] is not None and not (isinstance(summary[key], str) and _MODEL.fullmatch(summary[key])):
            out.append(f"{key} 형식")
    if summary["error_code"] is not None and not (isinstance(summary["error_code"], str) and _CODE.fullmatch(summary["error_code"])):
        out.append("error_code 형식")
    return out


def write(path: Path | str, summary: dict[str, Any]) -> bool:
    """검사를 통과한 요약만 파일과 로그에 남긴다. 실패해도 예외를 올리지 않는다."""
    try:
        if bad := problems(summary):
            print(f"::warning::실행 요약을 남기지 않음: {', '.join(bad)}")
            return False
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(MARKER + json.dumps(summary, ensure_ascii=True, separators=(",", ":")), flush=True)
        return True
    except Exception as exc:  # noqa: BLE001 - 요약 실패가 실행 결과를 바꾸면 안 된다
        print(f"::warning::실행 요약 저장 실패: {type(exc).__name__}")
        return False


@contextmanager
def recording(path: Path | str, repo: str, workflow: str) -> Iterator[dict[str, Any]]:
    """with 블록이 끝나면 요약 1개를 남긴다. 블록 안에서 status·model·analytics_status·error_code를 채운다.

    예외로 끝나거나 status를 채우지 못하면 FAIL이다. 예외는 그대로 다시 올린다.
    """
    facts: dict[str, Any] = {}
    try:
        yield facts
    except BaseException as exc:
        facts.setdefault("status", "FAIL")
        facts.setdefault("error_code", type(exc).__name__)
        raise
    finally:
        if "status" not in facts:
            facts.update(status="FAIL", error_code="unknown")
        write(path, build(repo, workflow=workflow, **facts))


def add_analytics(path: Path | str, repo: str, workflow: str, *, status: str, analytics_status: str,
                  error_code: str | None = None, now: datetime | None = None) -> bool:
    """성과 수집 결과. 같은 날 같은 워크플로의 요약이 이미 있으면 analytics_status만 채우고, 없으면 새로 만든다."""
    fresh = build(repo, status, workflow=workflow, analytics_status=analytics_status, error_code=error_code, now=now)
    try:
        old = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    if old and not problems(old) and old["workflow"] == fresh["workflow"] and old["run_at_kst"][:10] == fresh["run_at_kst"][:10]:
        fresh = {**old, "analytics_status": analytics_status, "error_code": old["error_code"] or fresh["error_code"]}
    return write(path, fresh)
