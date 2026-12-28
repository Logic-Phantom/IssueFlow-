"""Threads 투표(poll_attachment) 도우미.

공식 문서(2026-12-04 확인, developers.facebook.com/docs/threads/create-posts/polls):
- POST /{user-id}/threads 에 poll_attachment = {"option_a": "...", "option_b": "...", "option_c"?: "...", "option_d"?: "..."}
- 텍스트 전용 게시물에만 붙일 수 있다. 선택지 2~4개, 각 1~25자.
- 주의: "25자"는 UTF-8 **바이트** 기준이다 (2026-12-07 실측: 한글 8자+영문 1자=25바이트 통과, 26바이트부터
  400 'Poll Option Has Invalid Length'). 한글 1자=3바이트라 한글만 쓰면 8자가 한도다.
- 결과: GET /{media-id}?fields=poll_attachment{option_a..d, option_a..d_votes_percentage, total_votes, expiration_timestamp}

결과는 IssueFlow가 따로 게시하지 않는다. 누가 결과를 보는지는 Threads 앱이 정한다.
수치는 config/settings.yaml 의 poll 항목이 기준이다.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from app.config import Settings

KEYS = ["option_a", "option_b", "option_c", "option_d"]


def limits(settings: Settings) -> tuple[int, int, int]:
    return (int(settings.get("poll.min_options", 2)), int(settings.get("poll.max_options", 4)),
            int(settings.get("poll.option_max_bytes", 25)))


def option_size(option: str) -> int:
    """Threads가 세는 선택지 길이 = UTF-8 바이트 수."""
    return len(option.encode("utf-8"))


def problems(settings: Settings, options: list[str]) -> list[str]:
    """선택지 규칙 위반 사유. 빈 목록이면 통과."""
    lo, hi, cmax = limits(settings)
    out: list[str] = []
    if not lo <= len(options) <= hi:
        out.append(f"선택지 {len(options)}개 ({lo}~{hi})")
    for i, o in enumerate(options, 1):
        if not o.strip():
            out.append(f"{i}번 빈 선택지")
        elif option_size(o) > cmax:
            out.append(f"{i}번 '{o}' {option_size(o)}바이트 (최대 {cmax}바이트, 한글 1자=3바이트)")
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


def required(settings: Settings) -> bool:
    """모든 글에 투표가 있어야 하는가 (poll.required). 투표 기능이 꺼져 있으면 필수도 아니다."""
    return bool(settings.get("poll.enabled", False)) and bool(settings.get("poll.required", False))


def default_options(settings: Settings) -> list[str]:
    """쓸 수 있는 선택지가 없을 때 붙이는, 어느 글에나 맞는 선택지 (poll.default_options)."""
    return clean(settings, settings.get("poll.default_options", []))


def fill_required(settings: Settings, draft: Any, fmt: str) -> bool:
    """투표 필수인데 이 글에 쓸 수 있는 선택지가 없으면 기본 선택지로 채운다. 채웠으면 True."""
    allowed = [str(f) for f in (settings.get("poll.formats", ["TEXT"]) or [])]
    if not required(settings) or fmt not in allowed or not problems(settings, draft.poll):
        return False
    draft.poll = default_options(settings)
    return True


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


# ---------------- 투표일 선정 ----------------
def debate_score(settings: Settings, discussion: float, has_contrast: bool, structure: str) -> float:
    """논쟁이 붙을 만한 정도 (0~1). 토론성 점수 + 두 입장이 맞서는 구도 + 편이 갈리는 전개 유형."""
    w = settings.get("poll.day.weights", {}) or {}
    hot = [str(x) for x in (settings.get("poll.day.hot_structures", ["B", "C", "G"]) or [])]
    return round(float(w.get("discussion", 0.6)) * float(discussion) + float(w.get("contrast", 0.2)) * float(has_contrast)
                 + float(w.get("structure", 0.2)) * float(structure in hot), 4)


def poll_days(db: Any, before: str, days: int) -> list[str]:
    """run_date 이전 days일 안에 투표가 붙은 콘텐츠의 날짜 (검수 보류 제외)."""
    out = []
    for r in db.all("SELECT run_date, draft_json FROM content_posts WHERE format = 'TEXT' AND run_date < ? "
                    "AND status != 'REVIEW_REQUIRED' ORDER BY run_date DESC LIMIT 30", (before,)):
        if (date.fromisoformat(before) - date.fromisoformat(r["run_date"])).days > days:
            break
        try:
            if json.loads(r["draft_json"] or "{}").get("poll"):
                out.append(r["run_date"])
        except ValueError:
            continue
    return out


def decide_poll_day(settings: Settings, db: Any, run_date: str, options: list[str], discussion: float,
                    has_contrast: bool, structure: str) -> tuple[bool, str]:
    """오늘을 투표일로 할지. (결정, 이유)"""
    if not settings.get("poll.enabled", False):
        return False, "투표 꺼짐"
    if required(settings):
        return True, "투표일: 매일 투표 필수 (poll.required)"
    if not options or problems(settings, options):
        return False, "쓸 수 있는 투표 선택지 없음"
    score = debate_score(settings, discussion, has_contrast, structure)
    need = float(settings.get("poll.day.min_debate_score", 0.75))
    if score < need:
        return False, f"토론 점수 {score:.2f} < {need} → 카드형"
    gap = int(settings.get("poll.day.min_gap_days", 2))
    recent = poll_days(db, run_date, max(7, gap))
    if recent and (date.fromisoformat(run_date) - date.fromisoformat(recent[0])).days < gap:
        return False, f"토론 점수 {score:.2f}이지만 최근 투표일 {recent[0]} → 연속 방지, 카드형"
    cap = int(settings.get("poll.day.max_per_7days", 3))
    week = [d for d in recent if (date.fromisoformat(run_date) - date.fromisoformat(d)).days <= 7]
    if len(week) >= cap:
        return False, f"토론 점수 {score:.2f}이지만 최근 7일 투표일 {len(week)}회 (최대 {cap}) → 카드형"
    return True, f"투표일: 토론 점수 {score:.2f} (토론성 {discussion:.2f}, 대립 구도 {'있음' if has_contrast else '없음'}, 전개 {structure})"
