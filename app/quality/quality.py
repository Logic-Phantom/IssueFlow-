"""콘텐츠 품질 검사: 길이·구성·제목-본문 일치·반대 관점·질문 마무리·카드 순서·전개 유형 요건."""

from __future__ import annotations

from app.config import Settings
from app.content import poll as pollmod
from app.content import story as storymod
from app.schemas import CheckResult, ContentPackage, PostFormat, Report
from app.utils.text import bigrams, threads_length

ROLE_ORDER = ["cover", "problem", "scene", "fact", "perspectives", "core", "conclusion", "question"]


def check_quality(settings: Settings, pkg: ContentPackage) -> Report:
    q = settings.get("quality", {})
    d = pkg.draft
    checks: list[CheckResult] = []

    tmax = int(q.get("title_max_chars", 40))
    checks.append(CheckResult(name="제목 길이", passed=0 < len(d.title) <= tmax, detail=f"{len(d.title)}자 (최대 {tmax})"))

    limit = int(settings.get("threads.text_internal_limit", 450))
    n = threads_length(pkg.text)
    checks.append(CheckResult(name="게시글 길이(Threads)", passed=0 < n <= limit, detail=f"{n}/{limit} (공식 500)"))

    first = pkg.text.strip().splitlines()[0] if pkg.text.strip() else ""
    checks.append(CheckResult(name="첫 문장 Hook", passed=len(first) >= 8, detail=first[:40]))

    last = pkg.text.strip().splitlines()[-1] if pkg.text.strip() else ""
    checks.append(CheckResult(name="논점 질문으로 마무리", passed=last.rstrip().endswith("?"), detail=last[:40]))

    tb = bigrams(d.title)
    extra = [d.reversal] + d.perspectives + d.scene
    if d.contrast:
        extra += [d.contrast.left_label, d.contrast.left, d.contrast.right_label, d.contrast.right]
    body = " ".join([d.hook, d.problem, d.claim, d.core, d.conclusion, d.question] + d.keywords + extra)
    match = len(tb & bigrams(body)) / max(1, len(tb))
    thr = float(settings.get("quality.title_body_min_overlap", 0.15))
    checks.append(CheckResult(name="제목-본문 일치", passed=match >= thr, detail=f"제목 2-gram 겹침 {match:.2f} (최소 {thr})"))

    checks.append(CheckResult(name="독자적 관점(주장)", passed=len(d.claim) >= 15, detail=d.claim[:40]))
    checks.append(CheckResult(name="반대 관점 소개", passed=len(d.perspectives) >= 2 and all(len(p) >= 10 for p in d.perspectives),
                              detail=f"{len(d.perspectives)}개"))

    sents = [s for s in [d.hook, d.problem, d.claim, d.core, d.conclusion, d.question] + d.perspectives if s]
    dup = len(sents) - len(set(sents))
    checks.append(CheckResult(name="문장 중복", passed=dup == 0, severity="warn", detail=f"{dup}건"))

    need = (settings.get("structures", {}).get(pkg.structure, {}) or {}).get("needs")
    ok = True
    if need == "contrast":
        ok = bool(d.contrast and d.contrast.filled())
    elif need == "scene":
        ok = len(d.scene) >= 2
    elif need == "reversal":
        ok = bool(d.reversal)
    elif need == "facts":
        ok = any(f.verification == "verified" for f in d.facts)
    detail = str(need or "-")
    if need == "story":
        bad = storymod.problems(settings, d.story)
        ok, detail = not bad, "; ".join(bad) or f"{d.story.kind} {len(d.story.lines)}줄"
    checks.append(CheckResult(name=f"전개 유형 {pkg.structure} 요건", passed=ok, detail=detail))

    if pkg.format in (PostFormat.CAROUSEL, PostFormat.VIDEO):
        cmin, cmax = int(q.get("carousel_min", 4)), int(q.get("carousel_max", 7))
        cnt = len(pkg.slides)
        checks.append(CheckResult(name="카드 수", passed=cmin <= cnt <= cmax and 2 <= cnt <= 20, detail=f"{cnt}장 ({cmin}~{cmax})"))
        checks.append(CheckResult(name="카드 순서", passed=slide_order_ok([s.role for s in pkg.slides]),
                                  detail=" → ".join(s.role for s in pkg.slides)))
        bmax = int(q.get("slide_body_max_chars", 120))
        long_ = [i + 1 for i, s in enumerate(pkg.slides) if len(s.body) > bmax]
        checks.append(CheckResult(name="카드 본문 길이", passed=not long_, detail=f"초과 카드 {long_}" if long_ else ""))
    if pollmod.required(settings) and pkg.format == PostFormat.TEXT:
        checks.append(CheckResult(name="투표 필수", passed=bool(d.poll), detail="" if d.poll else "쓸 수 있는 투표 선택지 없음"))
    if pollmod.applies(settings, pkg.format.value, d.poll):
        bad = pollmod.problems(settings, d.poll)
        checks.append(CheckResult(name="투표 선택지", passed=not bad, detail="; ".join(bad) or " / ".join(d.poll)))
    if pkg.format == PostFormat.IMAGE:
        checks.append(CheckResult(name="단일 이미지 구성", passed=len(pkg.slides) == 1, detail=f"{len(pkg.slides)}장"))

    fails = [c for c in checks if not c.passed and c.severity == "block"]
    warns = [c for c in checks if not c.passed and c.severity == "warn"]
    return Report(kind="quality", passed=not fails, score=max(0.0, 1 - 0.25 * len(fails) - 0.05 * len(warns)), checks=checks)


def slide_order_ok(roles: list[str]) -> bool:
    """표지가 처음, 질문이 마지막, 나머지는 정해진 순서를 거스르지 않는다."""
    if len(roles) < 2 or roles[0] != "cover" or roles[-1] != "question":
        return False
    idx = [ROLE_ORDER.index(r) if r in ROLE_ORDER else -1 for r in roles]
    return -1 not in idx and all(a < b for a, b in zip(idx, idx[1:]))
