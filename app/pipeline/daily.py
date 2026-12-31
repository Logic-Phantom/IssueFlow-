"""일일 파이프라인: 이력 확인 → 주제 → 자료 조사 → 작성 → 렌더 → 품질·정책 검사 → 게시 가능 확인 → 게시 → 확인 → 기록.

같은 날 다시 실행되면 새로 만들지 않고 오늘 콘텐츠를 이어서 처리한다 (Gemini 한도 절약, 중복 방지).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.ai.gemini import GeminiClient
from app.config import Settings, env
from app.content import poll as pollmod
from app.content import story as storymod
from app.content.composer import write_content
from app.database.db import Database
from app.design.layouts import TextOverflow
from app.design.renderer import RenderError, render_package, render_slides
from app.design.story import render_story
from app.media_host.base import MediaHost, get_host
from app.publish.oauth import TokenManager
from app.publish.service import PublishResult, PublishService
from app.publish.threads import ThreadsClient
from app.quality.policy import check_policy
from app.quality.quality import check_quality
from app.research.ecos import EcosClient
from app.research.researcher import research
from app.research.trends import TrendReport, fetch_trends
from app.scheduler.scheduler import publish_window
from app.schemas import Asset, ContentPackage, Draft, PostFormat, Report, Slide
from app.schemas import PublishStatus as S
from app.topics.selector import save_candidates, select_topic
from app.utils.logger import get_logger
from app.utils.text import text_fingerprint
from app.utils.timeutil import iso, today_kst
from app.video.builder import VideoError, build_video, check_spec, probe

log = get_logger("pipeline")


@dataclass
class RunSummary:
    run_date: str
    status: str
    content_id: int | None = None
    steps: list[str] = field(default_factory=list)
    publish: dict[str, Any] | None = None
    exit_code: int = 0

    def add(self, msg: str) -> None:
        log.info(msg)
        self.steps.append(msg)


# ---------------------------------------------------------------- 저장
def save_package(db: Database, pkg: ContentPackage, topic_id: int | None, seed_id: str | None) -> int:
    cid = db.insert("content_posts", {
        "run_date": pkg.run_date, "topic_id": topic_id, "seed_id": seed_id, "category": pkg.category, "topic": pkg.topic,
        "title": pkg.draft.title, "structure": pkg.structure, "format": pkg.format.value, "writer": pkg.writer,
        "layout": pkg.layout, "palette": pkg.palette, "topic_tag": pkg.topic_tag, "text": pkg.text,
        "draft_json": pkg.draft.model_dump_json(), "slides_json": json.dumps([s.model_dump() for s in pkg.slides], ensure_ascii=False),
        "keywords": pkg.draft.keywords, "status": S.PENDING.value, "made_with_ai": int(pkg.made_with_ai),
        "created_at": iso(), "updated_at": iso(),
    })
    db.insert("content_versions", {"content_id": cid, "version": 1, "text": pkg.text, "draft_json": pkg.draft.model_dump_json(),
                                   "reason": "; ".join(pkg.notes), "created_at": iso()})
    for f in pkg.draft.facts:
        db.execute("UPDATE research_sources SET content_id = ? WHERE content_id IS NULL AND series_id = ? AND claim = ?",
                   (cid, f.series_id, f.claim))
    return cid


def load_package(db: Database, content_id: int) -> ContentPackage:
    c = db.one("SELECT * FROM content_posts WHERE id = ?", (content_id,))
    if not c:
        raise KeyError(content_id)
    return ContentPackage(
        content_id=c["id"], run_date=c["run_date"], category=c["category"], topic=c["topic"], structure=c["structure"],
        format=PostFormat(c["format"]), draft=Draft.model_validate_json(c["draft_json"]), text=c["text"],
        slides=[Slide(**s) for s in json.loads(c["slides_json"] or "[]")], layout=c["layout"], palette=c["palette"],
        topic_tag=c["topic_tag"], made_with_ai=bool(c["made_with_ai"]), writer=c["writer"],
    )


def update_package(db: Database, pkg: ContentPackage) -> None:
    db.update("content_posts", {"id": pkg.content_id}, {
        "format": pkg.format.value, "layout": pkg.layout, "palette": pkg.palette, "text": pkg.text,
        "draft_json": pkg.draft.model_dump_json(), "slides_json": json.dumps([s.model_dump() for s in pkg.slides], ensure_ascii=False), "updated_at": iso()})
    # 본문이 바뀌면(사진 글 → 투표 글) 중복 게시 확인용 지문도 맞춘다. 게시 여부가 불확실한 건은 예전 본문으로 찾아야 하므로 두고 간다
    db.execute("UPDATE publish_queue SET text_fingerprint = ? WHERE content_id = ? AND status IN ('PENDING', 'READY', 'FAILED') "
               "AND error_kind != 'UNCERTAIN'", (text_fingerprint(pkg.text), pkg.content_id))


# ---------------------------------------------------------------- 단계
def step_generate(settings: Settings, db: Database, run_date: str, gemini: GeminiClient | None, media_ok: bool,
                  offline_research: bool = False, ecos: EcosClient | None = None,
                  force_format: PostFormat | None = None, trends: TrendReport | None = None) -> tuple[int, ContentPackage]:
    if trends is None and not offline_research and not settings.story_mode and settings.get("trends.enabled", True):
        try:
            trends = fetch_trends(settings, run_date, db=db)
        except Exception as exc:  # 트렌드는 보조 재료: 실패해도 시드로 계속
            log.warning("트렌드 수집 실패 → 시드로 계속: %s", exc)
    chosen, scored = select_topic(settings, db, run_date, gemini, trends=trends)
    topic_id = save_candidates(db, run_date, scored, chosen)
    facts = research(settings, db, chosen, client=ecos, offline=offline_research)
    try:
        pkg = write_content(settings, db, chosen, facts, run_date, gemini, media_ok, force_format)
    except Exception:
        # Gemini 아이디어 주제인데 작성이 불가능하면 다음 시드 주제로
        alt = next((c for c in scored if c.seed_id and c.duplicate_penalty < 1 and c.policy_risk_penalty == 0), None)
        if alt is None or alt is chosen:
            raise
        facts = research(settings, db, alt, client=ecos, offline=offline_research)
        pkg = write_content(settings, db, alt, facts, run_date, None, media_ok, force_format)
        chosen = alt
    src = {"trend": "뉴스 트렌드", "gemini": "Gemini 아이디어", "bank": "시드"}.get(chosen.source, chosen.source)
    pkg.notes.insert(0, f"주제 출처: {src}" + (f" — {chosen.notes[0]}" if chosen.notes and chosen.notes[0].startswith("트렌드") else ""))
    cid = save_package(db, pkg, topic_id, chosen.seed_id)
    pkg.content_id = cid
    return cid, pkg


def _story_image(settings: Settings, pkg: ContentPackage, out_dir: Path) -> Asset:
    """사연형 사진 글의 대화 캡처 1장."""
    try:
        asset = render_story(settings, pkg.draft.story, out_dir / "story.jpg", key=f"{pkg.run_date}:{pkg.draft.title}")
    except TextOverflow as exc:
        raise RenderError(f"대화 캡처: {exc}") from exc
    pkg.layout, pkg.palette = f"story_{pkg.draft.story.kind}", asset.meta["surface"]
    return asset


def _to_text(settings: Settings, pkg: ContentPackage) -> None:
    """사진을 못 올릴 때 글로 바꾼다. 사연형은 사진에 있던 대화를 본문으로 옮긴다."""
    pkg.format, pkg.slides = PostFormat.TEXT, []
    if pkg.draft.story:
        pkg.text = storymod.threads_text(settings, pkg.draft, int(settings.get("threads.text_internal_limit", 450)))
    pollmod.fill_required(settings, pkg.draft, pkg.format.value)


def step_render(settings: Settings, db: Database, pkg: ContentPackage) -> list[str]:
    """형식별 자산 생성. 실패하면 한 단계 단순한 형식으로 대체한다 (VIDEO → CAROUSEL → TEXT)."""
    assert pkg.content_id
    notes: list[str] = []
    out_dir = settings.output_dir / pkg.run_date / f"c{pkg.content_id}"
    db.execute("DELETE FROM content_assets WHERE content_id = ? AND public_url = ''", (pkg.content_id,))
    issue_no = int((db.one("SELECT COUNT(*) AS n FROM content_posts WHERE id <= ?", (pkg.content_id,)) or {"n": 1})["n"])
    job = db.insert("render_jobs", {"content_id": pkg.content_id, "kind": pkg.format.value, "status": "RUNNING", "started_at": iso()})
    try:
        if pkg.format in (PostFormat.IMAGE, PostFormat.CAROUSEL, PostFormat.VIDEO):
            if pkg.format == PostFormat.IMAGE and pkg.draft.story:
                assets = [_story_image(settings, pkg, out_dir)]
            else:
                assets = render_package(settings, db, pkg, out_dir, issue_no)
            if pkg.format == PostFormat.VIDEO:
                frames = render_slides(settings, pkg.slides, pkg.layout, pkg.palette, out_dir / "vertical",
                                       category=settings.category(pkg.category).get("name", pkg.category), issue_no=issue_no,
                                       date=pkg.run_date.replace("-", "."), vertical=True, prefix="frame")
                mp4 = build_video(settings, [Path(a.meta["png"]) for a in frames], out_dir / "video.mp4")
                info = probe(mp4)
                errs = check_spec(settings, info)
                if errs:
                    raise VideoError(f"영상 규격 위반: {errs}")
                db.insert("content_assets", {"content_id": pkg.content_id, "kind": "video", "path": str(mp4), "width": info.width,
                                             "height": info.height, "bytes": info.bytes, "ord": 0, "created_at": iso(),
                                             "meta": {"duration": info.duration, "fps": info.fps, "vcodec": info.vcodec, "acodec": info.acodec}})
                for a in frames:
                    db.insert("content_assets", {"content_id": pkg.content_id, "kind": "frame", "path": a.path, "width": a.width,
                                                 "height": a.height, "bytes": a.bytes, "ord": a.order, "created_at": iso(), "meta": a.meta})
            kind = "cover" if pkg.format == PostFormat.VIDEO else "image"
            for a in assets:
                db.insert("content_assets", {"content_id": pkg.content_id, "kind": kind, "path": a.path, "width": a.width,
                                             "height": a.height, "bytes": a.bytes, "ord": a.order, "created_at": iso(), "meta": a.meta})
        db.update("render_jobs", {"id": job}, {"status": "DONE", "finished_at": iso(), "detail": f"{pkg.layout}/{pkg.palette}"})
    except VideoError as exc:
        db.update("render_jobs", {"id": job}, {"status": "FAILED", "finished_at": iso(), "detail": str(exc)[:500]})
        notes.append(f"영상 실패 → CAROUSEL: {exc}")
        db.execute("DELETE FROM content_assets WHERE content_id = ?", (pkg.content_id,))
        pkg.format = PostFormat.CAROUSEL
        update_package(db, pkg)
        return notes + step_render(settings, db, pkg)
    except RenderError as exc:
        db.update("render_jobs", {"id": job}, {"status": "FAILED", "finished_at": iso(), "detail": str(exc)[:500]})
        notes.append(f"렌더 실패 → TEXT: {exc}")
        db.execute("DELETE FROM content_assets WHERE content_id = ?", (pkg.content_id,))
        pkg.layout = pkg.palette = ""
        _to_text(settings, pkg)
    update_package(db, pkg)
    return notes


def step_check(settings: Settings, db: Database, pkg: ContentPackage) -> tuple[Report, Report]:
    qr, pr = check_quality(settings, pkg), check_policy(settings, pkg)
    for table, rep in (("quality_reports", qr), ("policy_reports", pr)):
        db.insert(table, {"content_id": pkg.content_id, "passed": int(rep.passed), "score": rep.score,
                          "checks": [c.model_dump() for c in rep.checks], "created_at": iso()})
    ok = qr.passed and pr.passed
    status = S.READY.value if ok else S.REVIEW_REQUIRED.value
    db.update("content_posts", {"id": pkg.content_id}, {"status": status, "policy_risk": int(not pr.passed or bool(pr.warnings())),
                                                        "updated_at": iso()})
    q = db.one("SELECT id, status FROM publish_queue WHERE content_id = ?", (pkg.content_id,))
    if q and q["status"] not in (S.PUBLISHED.value,):
        db.update("publish_queue", {"id": q["id"]}, {"status": S.PENDING.value if ok else S.REVIEW_REQUIRED.value, "updated_at": iso()})
    return qr, pr


def make_client(settings: Settings, db: Database, tm: TokenManager | None = None) -> ThreadsClient | None:
    tm = tm or TokenManager(settings, db)
    info = tm.current()
    if not info:
        return None
    return ThreadsClient(settings.get("threads.api_base_url"), env("THREADS_USER_ID") or "me", info.token,
                         timeout=float(settings.get("threads.timeout", 120)))


def _quality_only_hold(db: Database, content_id: int) -> bool:
    """마지막 검수에서 정책은 통과하고 품질만 떨어졌는가 (정책 위반 보류는 사람이 본다)."""
    q = db.one("SELECT passed FROM quality_reports WHERE content_id = ? ORDER BY id DESC LIMIT 1", (content_id,))
    p = db.one("SELECT passed FROM policy_reports WHERE content_id = ? ORDER BY id DESC LIMIT 1", (content_id,))
    return bool(q and p and not q["passed"] and p["passed"])


def _regenerations_today(db: Database, run_date: str) -> int:
    n = db.one("SELECT COUNT(*) AS n FROM content_posts WHERE run_date = ?", (run_date,))
    return max(0, int(n["n"] if n else 0) - 1)


# ---------------------------------------------------------------- 오늘 실행
def run_today(settings: Settings, db: Database, *, live: bool, gemini: GeminiClient | None = None,
              client: ThreadsClient | None = None, host: MediaHost | None = None, ecos: EcosClient | None = None,
              offline_research: bool = False, ignore_window: bool = False, force_format: PostFormat | None = None,
              sleep=None) -> RunSummary:
    run_date = today_kst()
    summary = RunSummary(run_date=run_date, status="RUNNING")
    op = db.one("SELECT * FROM daily_operations WHERE run_date = ?", (run_date,))
    if not op:
        db.insert("daily_operations", {"run_date": run_date, "status": "RUNNING", "started_at": iso()})

    live = live and settings.publishing_enabled
    host = host or get_host(settings)
    host_ok, host_why = host.available()
    media_ok = (host_ok and host.is_public) if live else True
    summary.add(f"1. 이력 확인 · 게시 모드: {'LIVE' if live else 'DRY-RUN'} · 미디어 호스팅: {host.name} ({host_why})")

    svc = PublishService(settings, db, client, host, **({"sleep": sleep} if sleep else {}))
    if live and svc.published_today(run_date) >= int(settings.get("threads.max_daily_posts", 1)):
        summary.status = "SKIPPED"
        summary.add("오늘 이미 게시 완료 → 아무것도 하지 않음 (하루 1개)")
        return _finish(db, summary)

    existing = db.one("SELECT * FROM content_posts WHERE run_date = ? ORDER BY id DESC LIMIT 1", (run_date,))
    if existing and existing["status"] == S.REVIEW_REQUIRED.value:
        if _quality_only_hold(db, existing["id"]) and _regenerations_today(db, run_date) < int(settings.get("quality.regenerate_per_day", 1)):
            # 정책은 통과하고 품질 검사(제목-본문 일치 등)만 떨어진 보류는 새로 만든다.
            # 2026-12-13: 03:53 실행의 보류 하나 때문에 07:02·11:17 실행까지 종료 코드 3으로 멈추고 그날 게시가 빠졌다.
            summary.add(f"오늘 콘텐츠 {existing['id']}이 품질 사유로만 보류 → 새 콘텐츠로 다시 만듦")
            existing = None
        else:
            summary.content_id, summary.status, summary.exit_code = existing["id"], S.REVIEW_REQUIRED.value, 3
            summary.add(f"오늘 콘텐츠 {existing['id']}이 검수 보류 상태 → 사람 확인 필요 (재생성하지 않음)")
            return _finish(db, summary)

    if existing and existing["status"] in (S.PUBLISHED.value,) and not live:
        summary.content_id, summary.status = existing["id"], "SKIPPED"
        summary.add("오늘 콘텐츠가 이미 처리됨")
        return _finish(db, summary)

    if existing:
        cid = existing["id"]
        pkg = load_package(db, cid)
        summary.add(f"2~4. 오늘 콘텐츠 {cid} 이어서 처리 ({pkg.format.value}, {pkg.draft.title})")
        # 규칙이 바뀌기 전에 저장된 선택지(2026-12-07: 글자 수 → UTF-8 바이트)는 버린다. 투표 필수면 기본 선택지로 바꾼다
        why = "; ".join(pollmod.problems(settings, pkg.draft.poll))
        if pollmod.fill_required(settings, pkg.draft, pkg.format.value):
            summary.add(f"저장된 투표 선택지를 쓸 수 없음 → 기본 선택지로 진행 ({why})")
            update_package(db, pkg)
        elif pkg.draft.poll and why:
            summary.add(f"저장된 투표 선택지가 규칙 위반 → 투표 없이 진행 ({why})")
            pkg.draft.poll = []
            update_package(db, pkg)
        if live and pkg.format != PostFormat.TEXT and not media_ok:
            pkg.layout = ""
            _to_text(settings, pkg)
            update_package(db, pkg)
            summary.add("미디어 호스팅 불가 → TEXT로 전환")
    else:
        cid, pkg = step_generate(settings, db, run_date, gemini, media_ok, offline_research, ecos, force_format)
        summary.add(f"2. 주제: [{pkg.category}] {pkg.draft.title}")
        summary.add(f"3. 자료 조사: 검증된 사실 {len(pkg.draft.facts)}건" + (f" ({pkg.draft.facts[0].claim})" if pkg.draft.facts else " → 의견형"))
        summary.add(f"4. 작성: {pkg.writer} · 전개 {pkg.structure} · 형식 {pkg.format.value} · {'; '.join(pkg.notes)}")
    summary.content_id = cid

    # Actions는 실행마다 서버가 바뀌어 이전 실행의 결과 파일(output/)이 없다. DB에 기록만 있고 파일이 없으면 다시 그린다
    # (2026-12-02: 06:58 실행이 만든 카드를 07:00 이후 실행이 이어받다가 파일이 없어 업로드 실패).
    rows = db.all("SELECT path, public_url FROM content_assets WHERE content_id = ?", (cid,))
    missing = [r for r in rows if not r["public_url"] and not Path(r["path"]).exists()]
    if pkg.format != PostFormat.TEXT and (not rows or missing):
        if missing:
            summary.add(f"이전 실행의 결과 파일 {len(missing)}개 없음 → 같은 레이아웃으로 다시 렌더")
        for n in step_render(settings, db, pkg):
            summary.add(n)
        summary.add(f"5. 렌더: {pkg.format.value} {pkg.layout}/{pkg.palette}")
    qr, pr = step_check(settings, db, pkg)
    summary.add(f"6. {qr.summary()}")
    summary.add(f"7. {pr.summary()}")
    if not (qr.passed and pr.passed):
        summary.status, summary.exit_code = S.REVIEW_REQUIRED.value, 3
        return _finish(db, summary)

    win = publish_window(settings)
    if live and not (win.can_publish or ignore_window):
        summary.status = "WAITING"
        summary.add(f"8. 게시 대기: {win.reason}")
        return _finish(db, summary)
    summary.add(f"8. 게시 가능: {win.reason if live else 'dry-run'}")

    res: PublishResult = svc.publish(cid, live=live)
    summary.publish = {"status": res.status, "media_id": res.media_id, "permalink": res.permalink, "detail": res.detail, "mode": res.mode}
    summary.add(f"9~10. 게시 결과: {res.status} {res.media_id or ''} {res.permalink or ''} — {res.detail}")
    summary.status = res.status
    if res.status in (S.FAILED.value, "UNCERTAIN", "BLOCKED"):
        summary.exit_code = 2 if res.status == S.FAILED.value else 0
    return _finish(db, summary)


def _finish(db: Database, summary: RunSummary) -> RunSummary:
    db.execute("UPDATE daily_operations SET status = ?, content_id = ?, steps = ?, finished_at = ? WHERE run_date = ?",
               (summary.status, summary.content_id, json.dumps(summary.steps, ensure_ascii=False), iso(), summary.run_date))
    summary.add(f"11. 기록 완료: {summary.status}")
    return summary
