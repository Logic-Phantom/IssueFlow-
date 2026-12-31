"""콘텐츠 작성 엔진.

1) 전개 유형(A~G) 선택: 재료가 갖춰진 유형 중 최근에 덜 쓴 것. 사연형(content.style: story)은 항상 H
2) 초안(Draft) 작성: Gemini(무료 한도 안) → 실패하면 오프라인(시드 문장 그대로)
3) 게시 형식 선택: TEXT/IMAGE/CAROUSEL/VIDEO 목표 비중 × 최근 부족분, 미디어 호스팅 불가면 TEXT
4) 본문·카드 조립: 형식별 Threads 본문과 카드 구성(cover → … → question)
"""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any

from pydantic import ValidationError

from app.ai.gemini import GeminiClient, GeminiError
from app.ai.usage import QuotaExceeded
from app.config import Settings
from app.content import poll as pollmod
from app.content import story as storymod
from app.database.db import Database
from app.schemas import ContentPackage, Contrast, Draft, Fact, PostFormat, Slide, TopicCandidate
from app.utils.logger import get_logger
from app.utils.text import threads_length

log = get_logger("content")

STRUCTURE_HINTS = {
    "A": "첫 문장에서 바로 문제를 제기한다",
    "B": "같은 상황에 서로 다르게 적용되는 기준을 나란히 비교한다",
    "C": "서로 다른 경제적·사회적 조건을 비교한다",
    "D": "실제 생활에서 벌어질 법한 짧은 장면으로 시작한다 (지어낸 실화처럼 쓰지 않는다)",
    "E": "당연하다고 생각했던 상식을 뒤집는 질문을 던진다",
    "F": "검증된 통계 한 가지를 보여주고 그 의미를 해석한다",
    "G": "A와 B 선택지의 장점과 각각의 대가를 보여준다",
    "H": "지어낸 대화 캡처 한 장으로 상황을 보여주고, 어느 편인지 고르게 한다",
}


class WriterError(RuntimeError):
    pass


def _seed(settings: Settings, seed_id: str | None) -> dict[str, Any] | None:
    return settings.seed(seed_id)


def _h(*parts: str) -> int:
    return int(hashlib.sha256(":".join(parts).encode()).hexdigest()[:8], 16)


# ---------------- 전개 유형 ----------------
def available_structures(settings: Settings, draft_like: dict[str, Any], facts: list[Fact]) -> list[str]:
    out = []
    if draft_like.get("story"):  # 대화 캡처가 있으면 사연형으로만 쓴다
        return ["H"]
    for key, conf in (settings.get("structures", {}) or {}).items():
        need = (conf or {}).get("needs")
        if need == "story":
            continue
        c = draft_like.get("contrast") or {}
        if need == "contrast" and not all(c.get(k) for k in ("left_label", "left", "right_label", "right")):
            continue
        if need == "scene" and len(draft_like.get("scene") or []) < 2:
            continue
        if need == "reversal" and not draft_like.get("reversal"):
            continue
        if need == "facts" and not any(f.verification == "verified" for f in facts):
            continue
        out.append(key)
    return out


def choose_structure(db: Database, options: list[str], run_date: str) -> str:
    recent = [r["structure"] for r in db.all("SELECT structure FROM content_posts ORDER BY id DESC LIMIT 7")]
    counts = Counter(recent)
    last = recent[0] if recent else None
    def key(s: str) -> tuple:
        return (s == last, counts.get(s, 0), _h(run_date, s) % 97)
    return sorted(options, key=key)[0] if options else "A"


# ---------------- 초안 작성 ----------------
def offline_draft(settings: Settings, cand: TopicCandidate, facts: list[Fact]) -> Draft:
    seed = _seed(settings, cand.seed_id)
    if not seed:
        raise WriterError("오프라인 작성은 시드 주제에서만 가능합니다")
    return Draft(
        title=seed["title"], hook=seed["hook"], problem=seed["problem"], claim=seed["claim"],
        perspectives=list(seed.get("perspectives", [])), core=seed["core"], conclusion=seed["conclusion"],
        question=seed["question"], keywords=list(seed.get("keywords", [])),
        contrast=Contrast(**seed["contrast"]) if seed.get("contrast") else None,
        scene=list(seed.get("scene", []) or []), reversal=seed.get("reversal", "") or "", facts=facts,
        poll=pollmod.clean(settings, seed.get("poll")), story=storymod.parse(seed.get("story")),
    )


def gemini_draft(settings: Settings, gemini: GeminiClient, cand: TopicCandidate, structure: str, facts: list[Fact],
                 feedback: str = "") -> Draft:
    conf = settings.get("structures", {}).get(structure, {})
    facts_txt = "\n".join(f"- {f.claim} (출처: {f.source}, 기준: {f.data_period})" for f in facts) or "- 없음 (숫자를 쓰지 말 것)"
    prompt = settings.prompts["write_story" if structure == "H" else "write_post"].format(
        title=cand.title, category_name=settings.category(cand.category).get("name", cand.category),
        angle=cand.angle or cand.topic, structure_name=conf.get("name", structure),
        structure_hint=STRUCTURE_HINTS.get(structure, ""), facts=facts_txt)
    if feedback:
        prompt += "\n" + feedback
    data = gemini.generate_json(prompt)
    if not isinstance(data, dict):
        raise WriterError("Gemini 응답이 객체가 아닙니다")
    contrast = data.get("contrast") or None
    try:
        d = Draft(
            title=str(data["title"]).strip(), hook=str(data["hook"]).strip(), problem=str(data["problem"]).strip(),
            claim=str(data["claim"]).strip(), perspectives=[str(p).strip() for p in data.get("perspectives", [])][:2],
            core=str(data["core"]).strip(), conclusion=str(data["conclusion"]).strip(),
            question=str(data["question"]).strip(), keywords=[str(k) for k in data.get("keywords", [])][:6],
            contrast=Contrast(**contrast) if isinstance(contrast, dict) and all(contrast.get(k) for k in ("left_label", "left", "right_label", "right")) else None,
            scene=[str(x).strip() for x in (data.get("scene") or []) if str(x).strip()][:3],
            reversal=str(data.get("reversal") or "").strip(), facts=facts,
            poll=pollmod.clean(settings, data.get("poll")),  # 규칙에 안 맞으면 투표 없이 게시
            story=storymod.parse(data.get("story")) if structure == "H" else None,
        )
    except (KeyError, ValidationError, TypeError) as exc:
        raise WriterError(f"Gemini 초안 형식 오류: {exc}") from exc
    if not d.question.endswith("?"):
        d.question = d.question.rstrip(".") + "?"
    return d


# ---------------- 게시 형식 ----------------
def choose_format(settings: Settings, db: Database, run_date: str, media_ok: bool,
                  exclude: set[str] | None = None) -> tuple[PostFormat, str]:
    weights = {k: float(v) for k, v in (settings.get("formats", {}) or {}).items()
               if k in PostFormat.__members__ and k not in (exclude or set())}
    if not media_ok:
        return PostFormat.TEXT, "미디어 공개 호스팅을 쓸 수 없어 TEXT"
    recent = [r["format"] for r in db.all("SELECT format FROM content_posts ORDER BY id DESC LIMIT 10")]
    total = sum(weights.values()) or 1
    n = len(recent) + 1
    def deficit(f: str) -> float:
        target = weights[f] / total * n
        return target - recent.count(f) - (0.6 if recent and recent[0] == f else 0) + (_h(run_date, f) % 100) / 1000
    fmt = max(weights, key=deficit)
    return PostFormat(fmt), f"목표 비중 대비 부족분 우선 (최근 {len(recent)}개)"


# ---------------- 본문·카드 조립 ----------------
def _fact_line(f: Fact) -> str:
    return f"{f.claim} (출처: 한국은행 ECOS, {f.data_period})" if "ECOS" in f.source else f"{f.claim} (출처: {f.source}, {f.data_period})"


def compose_text(d: Draft, structure: str, limit: int) -> str:
    """Threads 본문. 구성: Hook → 현실 문제 → 핵심 주장 → (근거) → 의견 질문. 유형별로 첫 부분을 바꾼다."""
    blocks: list[str] = []
    c = d.contrast
    if structure == "D" and d.scene:
        blocks.append("\n".join(d.scene))
        blocks.append(d.problem)
    elif structure in ("B", "C") and c:
        blocks.append(d.hook)
        blocks.append(f"{c.left_label}: {c.left}\n{c.right_label}: {c.right}")
    elif structure == "G" and c:
        blocks.append(d.hook)
        blocks.append(f"A. {c.left_label} — {c.left}\nB. {c.right_label} — {c.right}")
    elif structure == "E" and d.reversal:
        blocks.append(d.hook)
        blocks.append(d.reversal)
    elif structure == "F" and d.facts:
        blocks.append(d.hook)
        blocks.append(_fact_line(d.facts[0]))
    else:
        blocks.append(d.hook)
        blocks.append(d.problem)
    blocks.append(d.claim)
    optional = [d.core, d.conclusion]  # 사실 문장은 통계형(F)에서만 본문에 넣는다 (맥락 없는 숫자 나열 방지)
    for extra in optional:
        candidate = "\n\n".join(blocks + [extra, d.question])
        if threads_length(candidate) <= limit:
            blocks.append(extra)
    text = "\n\n".join(blocks + [d.question])
    while threads_length(text) > limit and len(blocks) > 2:
        blocks.pop()
        text = "\n\n".join(blocks + [d.question])
    return text


def build_slides(d: Draft, structure: str, fmt: PostFormat) -> list[Slide]:
    if fmt == PostFormat.TEXT:
        return []
    if fmt == PostFormat.IMAGE and structure == "H" and d.story:
        return [Slide(role="story", title=d.title, body=storymod.transcript(d.story))]  # 그림은 design/story.py가 그린다
    if fmt == PostFormat.IMAGE:
        return [Slide(role="cover", title=d.title, emphasis=d.claim, body=d.core, source_note=d.question)]
    c = d.contrast
    slides = [Slide(role="cover", title=d.title, body=d.hook)]
    if structure == "D" and d.scene:
        slides.append(Slide(role="scene", title="어느 날", body="\n".join(d.scene)))
    else:
        slides.append(Slide(role="problem", title="문제는", body=d.problem))
    if d.facts:
        f = d.facts[0]
        slides.append(Slide(role="fact", title="숫자로 보면", emphasis=f"{f.value}{f.unit}", body=f.claim,
                            source_note=f"출처: {f.source} · 기준 {f.data_period} · 조회 {f.retrieved_at[:10]}"))
    if c and c.filled():
        slides.append(Slide(role="perspectives", title="같은 상황, 다른 기준" if structure == "B" else "두 개의 시선",
                            left_label=c.left_label, left=c.left, right_label=c.right_label, right=c.right))
    elif len(d.perspectives) >= 2:
        slides.append(Slide(role="perspectives", title="서로 다른 시선", left_label="한쪽에서는", left=d.perspectives[0],
                            right_label="다른 쪽에서는", right=d.perspectives[1]))
    slides.append(Slide(role="core", title="핵심은", body=d.reversal if structure == "E" and d.reversal else d.core, emphasis=d.claim))
    slides.append(Slide(role="conclusion", title="그래서", body=d.conclusion))
    slides.append(Slide(role="question", title="당신의 생각은?", body=d.question))
    return slides[:7]


def made_with_ai_flag(settings: Settings, writer: str) -> bool:
    """실제 제작 방식과 표시를 일치시킨다. auto: Gemini가 쓴 글이면 true, 사람이 검토한 시드 문장이면 false."""
    mode = settings.get("threads.made_with_ai", "auto")
    if isinstance(mode, bool):
        return mode
    return writer == "gemini"


def topic_tag_for(settings: Settings, category: str) -> str:
    if not settings.get("threads.use_topic_tag", True):
        return ""
    tag = str(settings.category(category).get("topic_tag", "")).replace(".", "").replace("&", "").strip()
    return tag[:50]


def write_content(settings: Settings, db: Database, cand: TopicCandidate, facts: list[Fact], run_date: str,
                  gemini: GeminiClient | None, media_ok: bool, force_format: PostFormat | None = None) -> ContentPackage:
    seed = _seed(settings, cand.seed_id) or {}
    notes: list[str] = []
    # 전개 유형은 재료 기준으로 고른다 (Gemini 초안은 contrast·scene·reversal을 모두 채우도록 요청)
    material = seed if seed else {"contrast": {"left_label": "x", "left": "x", "right_label": "x", "right": "x"},
                                   "scene": ["x", "x"], "reversal": "x"}
    if not seed and settings.story_mode:
        material = {"story": True}
    structure = choose_structure(db, available_structures(settings, material, facts), run_date)

    draft: Draft | None = None
    writer = "offline"
    reviewed = bool(seed.get("story")) and not settings.get("story.rewrite_seeds", False)  # 검토한 사연은 그대로 쓴다
    if gemini is not None and gemini.available and not reviewed:
        try:
            draft = gemini_draft(settings, gemini, cand, structure, facts)
            writer = "gemini"
        except (GeminiError, QuotaExceeded, WriterError) as exc:
            notes.append(f"Gemini 작성 실패 → 오프라인: {exc}")
            log.warning("Gemini 작성 실패 → 오프라인 작성기: %s", exc)
    if draft is None:
        draft = offline_draft(settings, cand, facts)
    # Gemini 초안에 필요한 재료가 빠졌으면 전개 유형을 다시 고른다
    opts = ["H"] if structure == "H" else available_structures(settings, draft.model_dump(), facts)
    if structure not in opts:
        notes.append(f"전개 유형 {structure} 재료 부족 → 재선택")
        structure = choose_structure(db, opts, run_date)

    no_cards = {"CAROUSEL", "VIDEO"} if structure == "H" else set()  # 사연형은 캡처 한 장이 전부다
    if force_format is not None:
        fmt, why = force_format, "지정 형식"
        if fmt != PostFormat.TEXT and not media_ok and settings.get("formats.fallback_to_text_when_no_host", True):
            fmt, why = PostFormat.TEXT, "지정 형식이지만 미디어 호스팅 불가 → TEXT"
        poll_day = fmt == PostFormat.TEXT  # 테스트 게시로 TEXT를 지정하면 투표도 함께 확인한다
    elif settings.get("poll.enabled", False):
        # poll.required면 매일 TEXT+투표, 아니면 논쟁이 붙을 만한 날만 TEXT+투표하고 나머지 날은 카드형
        poll_day, pwhy = pollmod.decide_poll_day(settings, db, run_date, draft.poll, cand.discussion,
                                                 bool(draft.story or (draft.contrast and draft.contrast.filled())), structure)
        notes.append(pwhy)
        if poll_day:
            fmt, why = PostFormat.TEXT, "투표일"
        else:
            skip = {"TEXT"} if settings.get("poll.day.text_only_on_poll_days", True) else set()
            fmt, why = choose_format(settings, db, run_date, media_ok, exclude=skip | no_cards)
    else:
        poll_day = False
        fmt, why = choose_format(settings, db, run_date, media_ok, exclude=no_cards)
    notes.append(f"형식 {fmt.value}: {why}")

    if not poll_day:
        draft.poll = []  # 투표일이 아니면 선택지를 남기지 않는다 (나중에 TEXT로 바뀌어도 투표가 붙지 않게)
    limit = int(settings.get("threads.text_internal_limit", 450))

    def body(d: Draft) -> str:
        if structure != "H" or d.story is None:
            return compose_text(d, structure, limit)
        return storymod.threads_text(settings, d, limit) if fmt == PostFormat.TEXT else storymod.image_text(d, limit)

    def package(d: Draft, w: str) -> ContentPackage:
        return ContentPackage(
            run_date=run_date, category=cand.category, topic=cand.topic, structure=structure, format=fmt, draft=d,
            text=body(d), slides=build_slides(d, structure, fmt),
            topic_tag=topic_tag_for(settings, cand.category), made_with_ai=made_with_ai_flag(settings, w),
            writer=w, notes=notes,
        )

    pkg = package(draft, writer)
    if writer == "gemini":
        pkg = _rewrite_until_quality(settings, gemini, cand, structure, facts, pkg, package, poll_day)
    if pollmod.fill_required(settings, pkg.draft, fmt.value):  # 다시 써도 쓸 만한 선택지가 없을 때
        pkg.notes.append("쓸 수 있는 투표 선택지 없음 → 기본 선택지")
    if pollmod.applies(settings, fmt.value, pkg.draft.poll):
        pkg.notes.append(f"투표 첨부: {' / '.join(pkg.draft.poll)}")
    return pkg


def _failed_quality(settings: Settings, pkg: ContentPackage) -> list[str]:
    """정책은 통과했는데 품질 검사(block)만 실패한 항목. 정책 위반은 다시 쓰지 않고 사람 검수로 넘긴다."""
    from app.quality.policy import check_policy
    from app.quality.quality import check_quality

    qr = check_quality(settings, pkg)
    if qr.passed or not check_policy(settings, pkg).passed:
        return []
    return [f"{c.name}: {c.detail}" for c in qr.checks if not c.passed and c.severity == "block"]


def _rewrite_until_quality(settings: Settings, gemini: GeminiClient | None, cand: TopicCandidate, structure: str,
                           facts: list[Fact], pkg: ContentPackage, package, poll_day: bool) -> ContentPackage:
    """Gemini 초안이 품질 검사에서 떨어지면 실패 사유를 알려주고 다시 쓰게 한다 (검사 기준은 그대로).

    2026-12-13: 비유형 제목("다 같이 달리고 있는데, 왜 나만 제자리일까")이 본문과 2-gram 0.06만 겹쳐
    REVIEW_REQUIRED → 같은 날 실행 3번이 모두 종료 코드 3으로 실패하고 게시가 빠졌다.
    """
    attempts = int(settings.get("quality.rewrite_attempts", 2))
    for i in range(attempts):
        bad = _failed_quality(settings, pkg)
        if not bad or gemini is None or not gemini.available:
            return pkg
        hints = [f"- {b}" for b in bad]
        if any(b.startswith("제목-본문 일치") for b in bad):
            hints.append("- 제목의 핵심 단어(명사)를 hook·problem·claim·core 중 두 곳 이상에 같은 표기로 다시 쓴다. 비유만으로 된 제목 금지.")
        if any(b.startswith("투표 필수") for b in bad):
            hints.append("- poll에 마지막 질문에 답하는 선택지 2~4개를 넣는다. 각 한글 8자 이내(공백 포함, UTF-8 25바이트 이하), 숫자 금지.")
        feedback = "[이전 초안이 품질 검사에서 떨어졌다. 아래를 고쳐 처음부터 다시 쓴다]\n" + "\n".join(hints)
        try:
            d = gemini_draft(settings, gemini, cand, structure, facts, feedback=feedback)
        except (GeminiError, QuotaExceeded, WriterError) as exc:
            pkg.notes.append(f"품질 재작성 실패 → 원래 초안 유지: {exc}")
            return pkg
        if not poll_day:
            d.poll = []
        log.info("품질 검사 실패 → Gemini 재작성 %d회: %s", i + 1, "; ".join(bad))
        new = package(d, "gemini")
        new.notes = pkg.notes + [f"품질 재작성 {i + 1}회: {'; '.join(bad)}"]
        pkg = new
    return pkg
