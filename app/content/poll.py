"""Threads 투표(poll_attachment) 도우미.

공식 문서(2026-12-04 확인, developers.facebook.com/docs/threads/create-posts/polls):
- POST /{user-id}/threads 에 poll_attachment = {"option_a": "...", "option_b": "...", "option_c"?: "...", "option_d"?: "..."}
- 텍스트 전용 게시물에만 붙일 수 있다. 선택지 2~4개, 각 1~25자.
- 결과: GET /{media-id}?fields=poll_attachment{option_a..d, option_a..d_votes_percentage, total_votes, expiration_timestamp}

결과는 IssueFlow가 따로 게시하지 않는다. 누가 결과를 보는지는 Threads 앱이 정한다.
수치는 config/settings.yaml 의 poll 항목이 기준이다.
"""

from __future__ import annotations

import json
from typing import Any

from app.config import Settings

KEYS = ["option_a", "option_b", "option_c", "option_d"]


def limits(settings: Settings) -> tuple[int, int, int]:
    return (int(settings.get("poll.min_options", 2)), int(settings.get("poll.max_options", 4)),
            int(settings.get("poll.option_max_chars", 25)))


def problems(settings: Settings, options: list[str]) -> list[str]:
    """선택지 규칙 위반 사유. 빈 목록이면 통과."""
    lo, hi, cmax = limits(settings)
    out: list[str] = []
    if not lo <= len(options) <= hi:
        out.append(f"선택지 {len(options)}개 ({lo}~{hi})")
    for i, o in enumerate(options, 1):
        if not o.strip():
            out.append(f"{i}번 빈 선택지")
        elif len(o) > cmax:
            out.append(f"{i}번 {len(o)}자 (최대 {cmax})")
    if len({o.strip() for o in options}) != len(options):
        out.append("중복 선택지")
    return out


def clean(settings: Settings, raw: Any) -> list[str]:
    """외부(Gemini) 입력을 정리한다. 규칙을 못 맞추면 빈 목록 → 투표 없이 게시."""
    if not isinstance(raw, list):
        return []
    opts = [str(x).strip() for x in raw if str(x).strip()]
    return opts if not problems(settings, opts) else []


def applies(settings: Settings, fmt: str, options: list[str]) -> bool:
    """이 게시물에 투표를 붙이는가."""
    allowed = [str(f) for f in (settings.get("poll.formats", ["TEXT"]) or [])]
    return bool(settings.get("poll.enabled", False)) and fmt in allowed and bool(options)


def attachment(options: list[str]) -> str:
    """poll_attachment 파라미터 값 (JSON 문자열)."""
    return json.dumps({k: v for k, v in zip(KEYS, options)}, ensure_ascii=False)


def fields_query() -> str:
    pct = [f"{k}_votes_percentage" for k in KEYS]
    return "id,poll_attachment{" + ",".join(KEYS + pct + ["total_votes", "expiration_timestamp"]) + "}"


def parse_result(body: dict[str, Any]) -> dict[str, Any] | None:
    """조회 응답 → {"options": [...], "percentages": [...], "total_votes": n, "expiration": ts}. 투표 없으면 None."""
    poll = body.get("poll_attachment")
    if isinstance(poll, dict) and isinstance(poll.get("data"), list):  # 중첩 필드가 data 배열로 올 때
        poll = (poll["data"] or [None])[0]
    if not isinstance(poll, dict):
        return None
    opts, pcts = [], []
    for k in KEYS:
        if poll.get(k) is None:
            continue  # C·D는 있을 때만 온다
        opts.append(str(poll[k]))
        v = poll.get(f"{k}_votes_percentage")
        pcts.append(float(v) if v is not None else None)
    tv = poll.get("total_votes")
    return {"options": opts, "percentages": pcts, "total_votes": int(tv) if tv is not None else None,
            "expiration": str(poll.get("expiration_timestamp") or "")}
