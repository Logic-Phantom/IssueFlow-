"""사연형 콘텐츠 (content.style: story): 대화 캡처 검사와 글 조립.

Threads API는 투표를 텍스트 글에만 허용한다. 그래서 한 사연이 두 가지 모양으로 나간다.
- 투표 글 (TEXT): 사진을 못 올리므로 대화를 글로 옮겨 넣는다 → threads_text()
- 사진 글 (IMAGE): 대화는 사진(design/story.py)에 있고 글에는 상황과 두 입장만 쓴다 → image_text()

대화는 모두 지어낸 상황이다. story.label("각색한 이야기")을 사진 또는 본문에 반드시 붙인다 (정책 검사가 확인).
"""

from __future__ import annotations

import re
from typing import Any

from app.config import Settings
from app.schemas import Draft, Story, StoryLine
from app.utils.text import _is_emoji, threads_length

KINDS = ("chat", "message", "lockscreen", "search")
BUBBLES = ("chat", "message")
_TIME = re.compile(r"^(?:(?:오전|오후) ?\d{1,2}:\d{2}|\d{1,2}:\d{2}|지금|\d{1,2}(?:분|시간) 전|어제)$")
_CLOCK = re.compile(r"^\d{1,2}:\d{2}$")


def label(settings: Settings) -> str:
    return str(settings.get("story.label", "") or "").strip()


def _text(value: Any) -> str:
    """이미지 글꼴에 없는 이모지는 네모로 찍히므로 뺀다."""
    return re.sub(r"\s+", " ", "".join(ch for ch in str(value or "") if not _is_emoji(ch))).strip()


def parse(raw: Any) -> Story | None:
    """시드(YAML)·Gemini(JSON) 입력을 정리한다. 모양이 아예 다르면 None, 규칙 위반은 problems()가 알려준다."""
    if not isinstance(raw, dict):
        return None
    lines = []
    for item in raw.get("lines") or []:
        if not isinstance(item, dict):
            continue
        t = _text(item.get("time"))
        ln = StoryLine(who="me" if item.get("who") == "me" else "other", text=_text(item.get("text")),
                       time=t if _TIME.match(t) else "", sender=_text(item.get("from") or item.get("sender")),
                       typing=bool(item.get("typing")))
        if ln.text or ln.typing:
            lines.append(ln)
    clock = _text(raw.get("clock"))
    return Story(kind=str(raw.get("kind") or ""), name=_text(raw.get("name")), clock=clock if _CLOCK.match(clock) else "",
                 lines=lines, searches=[x for x in (_text(s) for s in (raw.get("searches") or [])) if x])


def problems(settings: Settings, s: Story | None) -> list[str]:
    """화면으로 그릴 수 없거나 사연으로 읽히지 않는 이유. 빈 목록이면 통과."""
    if s is None:
        return ["대화 캡처 없음"]
    if s.kind not in KINDS:
        return [f"모르는 화면 종류 '{s.kind}'"]
    c = settings.get("story", {}) or {}
    out: list[str] = []
    said = [ln for ln in s.lines if ln.text]
    if not int(c.get("min_lines", 1)) <= len(s.lines) <= int(c.get("max_lines", 7)):
        out.append(f"{len(s.lines)}줄 ({c.get('min_lines', 1)}~{c.get('max_lines', 7)})")
    cmax = int(c.get("max_line_chars", 40))
    out += [f"'{ln.text[:12]}…' {len(ln.text)}자 (최대 {cmax})" for ln in said if len(ln.text) > cmax]
    if s.kind in BUBBLES:
        if not s.name:
            out.append("상대 호칭 없음")
        if len(said) < 2 or {ln.who for ln in s.lines} != {"me", "other"}:
            out.append("양쪽이 모두 말해야 함")
    elif any(not ln.sender for ln in said):
        out.append("알림 보낸 사람 없음")
    if s.kind == "lockscreen" and len(said) < 2:
        out.append("알림 2개 이상 필요")
    if s.kind == "search":
        smax, sc = int(c.get("max_searches", 6)), int(c.get("max_search_chars", 18))
        if not 3 <= len(s.searches) <= smax:
            out.append(f"검색어 {len(s.searches)}개 (3~{smax})")
        out += [f"검색어 '{q[:10]}…' {len(q)}자 (최대 {sc})" for q in s.searches if len(q) > sc]
    return out


def words(s: Story | None) -> list[str]:
    """정책 검사 대상이 되는 글. 화면 장식인 시각(time·clock)은 통계가 아니므로 뺀다."""
    if s is None:
        return []
    return [s.name, *[x for ln in s.lines for x in (ln.sender, ln.text)], *s.searches]


def transcript(s: Story) -> str:
    """대화를 글로 옮긴다."""
    rows = [f"{'나' if ln.who == 'me' else ln.sender or s.name}: {ln.text}" for ln in s.lines if ln.text]
    if s.searches:
        rows.append("내 검색 기록: " + " / ".join(s.searches[:4]))
    return "\n".join(rows)


def threads_text(settings: Settings, d: Draft, limit: int) -> str:
    """제목 → (각색 표시) 대화 → 두 입장 → 질문. 길이가 넘치면 덜 중요한 문단부터 뺀다."""
    assert d.story is not None
    head = [d.title, f"[{label(settings)}]\n{transcript(d.story)}"]
    extras = ["\n".join(d.perspectives[:2]), d.claim]
    kept: list[str] = []
    for x in extras:
        if x and threads_length("\n\n".join([*head, *kept, x, d.question])) <= limit:
            kept.append(x)
    return "\n\n".join([*head, *kept, d.question])


def image_text(d: Draft, limit: int) -> str:
    """사진 게시물에 붙는 글. 대화는 사진에 있으므로 상황과 두 입장만 쓴다."""
    blocks = [d.title, f"{d.hook}\n{d.problem}", "\n".join(d.perspectives[:2]), f"{d.claim}\n{d.core}", d.question]
    while threads_length("\n\n".join(blocks)) > limit and len(blocks) > 3:
        blocks.pop(-2)
    return "\n\n".join(blocks)
