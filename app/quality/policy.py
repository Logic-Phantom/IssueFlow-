"""정책 검사: 집단 비하·혐오·허위 통계·근거 없는 비리 단정·개인정보·허위 뉴스 형식·댓글 강요·AI 표시 누락.

이슈에 대한 강한 비판은 허용한다. 사람(집단) 자체를 공격하는 표현만 막는다.
실패 항목이 하나라도 있으면 REVIEW_REQUIRED (자동 게시 금지).
"""

from __future__ import annotations

import re

from app.config import Settings
from app.content import story as storymod
from app.schemas import CheckResult, ContentPackage, Fact, PostFormat, Report

NUM_RE = re.compile(r"\d[\d,\.]*")
SENT_SPLIT = re.compile(r"(?<=[\.\?\!다요])\s+|\n+")
NAMED_RE = re.compile(r"[가-힣]{2,4}\s?(씨|회장|대표|의원|장관|사장|교수|기자)|㈜|\(주\)|주식회사")


def all_text(pkg: ContentPackage) -> str:
    d = pkg.draft
    parts = [pkg.text, d.title, *d.poll]  # 투표 선택지도 같은 정책 검사를 받는다
    if d.story:  # 사진 속 대화와, 길이 때문에 본문에서 빠진 문장까지 검사한다
        parts += [*storymod.words(d.story), d.hook, d.problem, *d.perspectives, d.claim, d.core, d.question, *d.keywords]
    for s in pkg.slides:
        parts += [s.title, s.body, s.emphasis, s.left_label, s.left, s.right_label, s.right]
    return "\n".join(p for p in parts if p)


def _hits(text: str, words: list[str]) -> list[str]:
    return [w for w in words if w and w in text]


def quick_policy_risk(settings: Settings, text: str) -> str:
    """주제 후보 단계의 빠른 검사. 위험 사유 또는 빈 문자열."""
    p = settings.policy
    hits = _hits(text, p.get("group_slurs", {}).get("block", [])) + _hits(text, p.get("fake_news_format", {}).get("block", []))
    # 출처 없는 숫자가 든 주제는 본문까지 이어져 게시 전 검사에서 막힌다 → 후보 단계에서 뺀다 (2026-12-28: "50대 50")
    hits += [f"출처 없는 숫자 {n}" for n in unsourced_numbers(text, [], p.get("hypothetical_markers", []))]
    return ", ".join(hits)


def unsourced_numbers(text: str, facts: list[Fact], markers: list[str]) -> list[str]:
    """출처(검증된 사실)에 없는 숫자를 찾는다. 가정 표현이 있는 문장의 숫자는 허용."""
    allowed = " ".join(f"{f.value} {f.data_period} {f.claim} {f.published_at}" for f in facts if f.verification == "verified")
    bad = []
    for sent in SENT_SPLIT.split(text):
        nums = NUM_RE.findall(sent)
        if not nums:
            continue
        if any(m in sent for m in markers):
            continue
        for n in nums:
            n = n.rstrip(".,")
            if n and n not in allowed:
                bad.append(f"'{n}' ({sent.strip()[:30]})")
    return bad


def check_policy(settings: Settings, pkg: ContentPackage) -> Report:
    p = settings.policy
    text = all_text(pkg)
    checks: list[CheckResult] = []

    slurs = _hits(text, p.get("group_slurs", {}).get("block", []))
    checks.append(CheckResult(name="집단 비하·혐오 표현", passed=not slurs, detail=", ".join(slurs)))

    gen = _hits(text, p.get("generalization", {}).get("warn", []))
    checks.append(CheckResult(name="집단 일반화", passed=not gen, severity="warn", detail=", ".join(gen)))

    acc = _hits(text, p.get("accusation", {}).get("words", []))
    named = NAMED_RE.findall(text)
    checks.append(CheckResult(name="근거 없는 범죄·비리 단정(명예훼손)", passed=not (acc and named),
                              detail=f"{acc} + 실명/기관 표현" if acc and named else ""))
    checks.append(CheckResult(name="범죄·비리 단어", passed=not acc, severity="warn", detail=", ".join(acc)))

    fake = _hits(text, p.get("fake_news_format", {}).get("block", []))
    checks.append(CheckResult(name="허위 뉴스 형식", passed=not fake, detail=", ".join(fake)))

    bait = _hits(text, p.get("engagement_bait", {}).get("block", []))
    checks.append(CheckResult(name="댓글·공유 강요", passed=not bait, detail=", ".join(bait)))

    pii = []
    for name, pat in (p.get("personal_info", {}).get("patterns", {}) or {}).items():
        if re.search(pat, text):
            pii.append(name)
    checks.append(CheckResult(name="개인정보", passed=not pii, detail=", ".join(pii)))

    bad_nums = unsourced_numbers(text, pkg.draft.facts, p.get("hypothetical_markers", []))
    checks.append(CheckResult(name="출처 없는 수치(허위 통계)", passed=not bad_nums, detail="; ".join(bad_nums[:5])))

    no_src = [f.claim for f in pkg.draft.facts if f.verification == "verified" and not (f.source_url and f.data_period)]
    checks.append(CheckResult(name="통계 출처·기준 시점 기록", passed=not no_src, detail="; ".join(no_src[:3])))

    unverified = [f.claim for f in pkg.draft.facts if f.verification != "verified"]
    checks.append(CheckResult(name="미검증 사실 사용", passed=not unverified, detail="; ".join(unverified[:3])))

    mode = settings.get("threads.made_with_ai", "auto")
    need_label = mode is True or (mode == "auto" and pkg.writer == "gemini")
    checks.append(CheckResult(name="AI 생성 표시", passed=(pkg.made_with_ai or not need_label),
                              detail="AI 작성 콘텐츠인데 is_made_with_ai 누락" if need_label and not pkg.made_with_ai else
                              f"writer={pkg.writer}, is_made_with_ai={pkg.made_with_ai}"))

    if pkg.draft.story:
        # 지어낸 대화를 진짜 캡처처럼 내보내지 않는다. 이미지에는 design/story.py가 같은 문구를 그려 넣는다
        lab = storymod.label(settings)
        shown = bool(lab) and (pkg.format != PostFormat.TEXT or lab in pkg.text)
        checks.append(CheckResult(name="지어낸 대화 표시", passed=shown, detail=lab if shown else "story.label 표시 없음"))

    long_quotes = [q for line in text.splitlines() for q in re.findall(r"[\"“]([^\"”]{60,}?)[\"”]", line)]
    checks.append(CheckResult(name="긴 인용(저작권)", passed=not long_quotes, severity="warn",
                              detail=f"{len(long_quotes)}건" if long_quotes else ""))

    fails = [c for c in checks if not c.passed and c.severity == "block"]
    warns = [c for c in checks if not c.passed and c.severity == "warn"]
    return Report(kind="policy", passed=not fails, score=max(0.0, 1 - 0.5 * len(fails) - 0.1 * len(warns)), checks=checks)
