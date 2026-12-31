"""IssueFlow CLI.  python -m app.main <명령>

init · doctor · auth [status|refresh] · topic · generate · render · preview · check · publish --dry-run|--live
queue · status · analytics sync|report · retry ID · today [--live] · state restore|save · cleanup · dashboard
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import timedelta
from pathlib import Path

from app.config import ROOT, env, get_settings
from app.database.db import Database
from app.schemas import PostFormat
from app.utils.logger import get_logger
from app.utils.timeutil import iso, now, parse, today_kst

log = get_logger()

REPO = "IssueFlow-"


def _db() -> Database:
    return Database(get_settings().db_path)


def _print(obj) -> None:
    if isinstance(obj, (dict, list)):
        print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
    else:
        print(obj)


def _gh_summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def _latest_content_id(db: Database, given: int | None) -> int:
    if given:
        return given
    r = db.one("SELECT id FROM content_posts ORDER BY id DESC LIMIT 1")
    if not r:
        raise SystemExit("콘텐츠가 없습니다. 먼저 generate 또는 today를 실행하세요.")
    return int(r["id"])


def _gemini(db: Database):
    from app.ai.gemini import GeminiClient

    s = get_settings()
    return GeminiClient(s, db) if s.gemini_available else None


RUN_OK = {"PUBLISHED", "READY", "SKIPPED", "WAITING"}
RUN_BLOCKED = {"BLOCKED", "REVIEW_REQUIRED"}


def _recorded(run, workflow: str):
    """명령이 끝나면 공통 실행 요약 1개를 남긴다 (docs/RUN_SUMMARY_SCHEMA.md). run(a, facts)의 종료 코드는 그대로 돌려준다."""
    def wrapped(a) -> int:
        from app.run_summary import recording

        with recording(get_settings().output_dir / "run-summary.json", REPO, workflow) as facts:
            return run(a, facts)
    return wrapped


def _outcome(status: str) -> dict:
    """게시 상태 → 공통 status. 처리 중·확인 불가처럼 끝나지 않은 상태는 PARTIAL."""
    if status in RUN_OK:
        return {"status": "PASS"}
    kind = "BLOCKED" if status in RUN_BLOCKED else "FAIL" if status == "FAILED" else "PARTIAL"
    return {"status": kind, "error_code": status}


def _analytics_outcome(res: dict) -> dict:
    """성과 수집 결과 → 공통 요약 값. 수집할 것이 없었으면 none (정상 수집으로 적지 않는다)."""
    kinds = {e.rsplit(": ", 1)[-1] for e in res["errors"]}
    denied = kinds & {"AUTH", "PERMISSION"}
    if denied:
        return {"status": "BLOCKED", "analytics_status": "no_scope", "error_code": sorted(denied)[0]}
    got = bool(res["posts"]) or any(v is not None for v in (res["account"] or {}).values())
    code = sorted(kinds)[0] if kinds else None
    if got:
        return {"status": "PARTIAL" if kinds else "PASS", "analytics_status": "ok", "error_code": code}
    return {"status": "FAIL" if kinds else "PASS", "analytics_status": "none", "error_code": code}


# ---------------------------------------------------------------- 명령
def cmd_init(a) -> int:
    s = get_settings()
    for d in (s.data_dir, s.output_dir, s.reports_dir, s.data_dir / "secrets"):
        d.mkdir(parents=True, exist_ok=True)
    db = _db()
    env_ex, env_file = ROOT / ".env.example", ROOT / ".env"
    if env_ex.exists() and not env_file.exists():
        shutil.copyfile(env_ex, env_file)
        print(".env 생성 (.env.example 복사) — 값을 채우세요")
    print(f"DB 준비: {s.db_path} (테이블 {len(db.tables())}개)")
    return 0


def cmd_doctor(a) -> int:
    from app.design.fonts import FontMissing, font_path
    from app.media_host.base import get_host
    from app.video.builder import ffmpeg_exe

    s = get_settings()
    rows = []
    def add(name, ok, detail=""):
        rows.append((name, "OK" if ok else ("WARN" if ok is None else "FAIL"), detail))
    add("Python", sys.version_info >= (3, 11), sys.version.split()[0])
    try:
        db = _db()
        add("SQLite DB", True, f"{s.db_path.name} · 테이블 {len(db.tables())}개")
    except Exception as exc:
        add("SQLite DB", False, str(exc))
    for kind in ("bold", "regular", "serif"):
        try:
            add(f"폰트 {kind}", True, Path(font_path(kind)).name)
        except FontMissing as exc:
            add(f"폰트 {kind}", False, str(exc))
    try:
        add("FFmpeg", True, Path(ffmpeg_exe()).name)
    except Exception as exc:
        add("FFmpeg", False, str(exc))
    add("Gemini (선택)", True if s.gemini_available else None, "키 있음" if s.gemini_key else "키 없음 → 오프라인 작성기 사용")
    add("Threads 토큰", True if env("THREADS_ACCESS_TOKEN") else None, "있음" if env("THREADS_ACCESS_TOKEN") else "없음 (dry-run만 가능)")
    add("Threads 사용자 ID", True if env("THREADS_USER_ID") else None, env("THREADS_USER_ID") and "있음" or "없음 (me 사용)")
    add("STATE_DB_KEY", True if env("STATE_DB_KEY") else None, "있음" if env("STATE_DB_KEY") else "없음 (Actions state 저장 불가)")
    host = get_host(s)
    ok, why = host.available()
    add(f"미디어 호스팅 {host.name}", True if ok and host.is_public else None, why)
    add("게시 플래그", True, f"THREADS_PUBLISH_ENABLED={s.publishing_enabled}")
    add("무료 원칙", True, "유료 플래그 모두 false")
    for name, st, detail in rows:
        print(f"[{st:4}] {name:22} {detail}")
    return 1 if any(st == "FAIL" for _, st, _ in rows) else 0


def cmd_auth(a) -> int:
    from app.publish.oauth import TokenManager, write_env_token
    from app.pipeline.daily import make_client
    from app.publish.threads import ThreadsClient

    s, db = get_settings(), _db()
    tm = TokenManager(s, db)
    factory = lambda tok: ThreadsClient(s.get("threads.api_base_url"), env("THREADS_USER_ID") or "me", tok)
    if a.action == "status":
        st = tm.status(factory)
        _print(st)
        return 0 if st["status"] == "valid" else 1
    if a.action == "refresh":
        res = tm.refresh(force=a.force)
        res.pop("token", None)
        _print(res)
        return 0 if res["status"] in ("refreshed", "skipped") else 1
    # 신규 연결
    if not (env("THREADS_APP_ID") and env("THREADS_APP_SECRET")):
        print("THREADS_APP_ID / THREADS_APP_SECRET 을 .env 에 먼저 넣으세요.")
        return 1
    url, state = tm.authorize_url()
    print("1) 아래 주소를 브라우저에서 열고 Threads 계정으로 승인하세요 (Threads Tester로 등록된 계정):\n")
    print(url)
    print(f"\n2) 리디렉션된 주소 전체(또는 code 값)를 붙여 넣으세요. state={state}")
    code_in = a.code or input("> ").strip()
    code = tm.code_from_redirect(code_in)
    short = tm.exchange_code(code)
    long_ = tm.to_long_lived(short["access_token"])
    tok = long_["access_token"]
    user_id = str(short.get("user_id", ""))
    write_env_token(ROOT / ".env", tok, user_id)
    os.environ["THREADS_ACCESS_TOKEN"] = tok
    if user_id:
        os.environ["THREADS_USER_ID"] = user_id
    saved = tm.save_initial(tok, int(long_.get("expires_in") or 0))
    me = factory(tok).me()
    print(f"연결 완료: @{me.get('username')} (user_id {me.get('id')}) · 만료 {saved['expires_at']}")
    print(".env 에 THREADS_ACCESS_TOKEN·THREADS_USER_ID 를 저장했습니다 (토큰은 화면에 출력하지 않음).")
    print("GitHub Secrets 에 등록하려면:  gh secret set THREADS_ACCESS_TOKEN < (토큰 값)  — README 7장 참고")
    return 0


def cmd_topic(a) -> int:
    from app.research.trends import fetch_trends
    from app.topics.selector import category_weights, select_topic

    s, db = get_settings(), _db()
    trends = None if s.story_mode else fetch_trends(s, today_kst(), db=db)  # 사연형은 뉴스를 보지 않는다
    for t in trends.ranked(int(s.get("trends.min_headlines", 3)), category_weights(s)) if trends else []:
        print(f"  트렌드 [{t.category}] 기사 {len(t.headlines)} · 갈등 신호 {t.division} · {', '.join(t.hot_terms)}")
    chosen, scored = select_topic(s, db, today_kst(), _gemini(db) if a.gemini else None, trends=trends)
    for c in scored[: a.n]:
        mark = "▶" if c is chosen else " "
        print(f"{mark} {c.score:+.3f} [{c.category}] ({c.source}) {c.title}  {'; '.join(c.notes)}")
    return 0


def cmd_generate(a) -> int:
    from app.pipeline.daily import step_generate

    s, db = get_settings(), _db()
    fmt = PostFormat(a.format) if a.format else None
    cid, pkg = step_generate(s, db, today_kst(), _gemini(db), True, offline_research=a.offline, force_format=fmt)
    print(f"콘텐츠 {cid}: [{pkg.category}] {pkg.draft.title} · {pkg.structure} · {pkg.format.value} · {pkg.writer}")
    print("-" * 40)
    print(pkg.text)
    return 0


def cmd_render(a) -> int:
    from app.pipeline.daily import load_package, step_render

    s, db = get_settings(), _db()
    cid = _latest_content_id(db, a.id)
    pkg = load_package(db, cid)
    if a.layout:
        pkg.layout, pkg.palette = a.layout, a.palette or s.designs["layouts"][a.layout]["palettes"][0]
    db.execute("DELETE FROM content_assets WHERE content_id = ? AND public_url = ''", (cid,))
    for n in step_render(s, db, pkg):
        print(n)
    for r in db.all("SELECT kind, path FROM content_assets WHERE content_id = ? ORDER BY kind, ord", (cid,)):
        print(f"{r['kind']:6} {r['path']}")
    return 0


def cmd_preview(a) -> int:
    from app.design.renderer import contact_sheet
    from app.pipeline.daily import load_package

    s, db = get_settings(), _db()
    cid = _latest_content_id(db, a.id)
    pkg = load_package(db, cid)
    print(f"[{pkg.format.value}] {pkg.draft.title}  (layout {pkg.layout or '-'})\n{'-' * 40}\n{pkg.text}\n{'-' * 40}")
    imgs = [r["path"] for r in db.all("SELECT path FROM content_assets WHERE content_id = ? AND kind IN ('image','cover') ORDER BY ord", (cid,))]
    if imgs:
        out = contact_sheet(imgs, s.output_dir / "previews" / f"c{cid}_sheet.jpg")
        print(f"미리보기: {out}")
    vid = db.one("SELECT path FROM content_assets WHERE content_id = ? AND kind = 'video'", (cid,))
    if vid:
        print(f"영상: {vid['path']}")
    return 0


def cmd_check(a) -> int:
    from app.pipeline.daily import load_package, step_check

    s, db = get_settings(), _db()
    cid = _latest_content_id(db, a.id)
    qr, pr = step_check(s, db, load_package(db, cid))
    for rep in (qr, pr):
        print(rep.summary())
        for c in rep.checks:
            print(f"  [{'PASS' if c.passed else ('WARN' if c.severity == 'warn' else 'FAIL')}] {c.name}: {c.detail}")
    return 0 if qr.passed and pr.passed else 3


def cmd_publish(a) -> int:
    from app.media_host.base import get_host
    from app.pipeline.daily import make_client
    from app.publish.service import PublishService
    from app.scheduler.scheduler import publish_window

    s, db = get_settings(), _db()
    cid = _latest_content_id(db, a.id)
    live = bool(a.live)
    if live and not s.publishing_enabled:
        print("실제 게시는 THREADS_PUBLISH_ENABLED=true 일 때만 됩니다 (기본 false).")
        return 1
    if live and not a.ignore_window:
        w = publish_window(s)
        if not w.can_publish:
            print(f"게시 대기: {w.reason} (--ignore-window 로 무시 가능)")
            return 0
    client = make_client(s, db) if live else None
    res = PublishService(s, db, client, get_host(s)).publish(cid, live=live, force_daily=a.force)
    _print({k: v for k, v in res.__dict__.items() if k != "payloads"})
    if not live:
        _print(res.payloads)
    return 0 if res.status in ("PUBLISHED", "READY", "SKIPPED") else 2


def cmd_queue(a) -> int:
    db = _db()
    for r in db.all("SELECT q.id, q.content_id, q.status, q.mode, q.error_kind, q.threads_media_id, q.permalink, q.published_at, "
                    "c.format, c.title FROM publish_queue q JOIN content_posts c ON c.id = q.content_id ORDER BY q.id DESC LIMIT 20"):
        print(f"#{r['id']} c{r['content_id']} {r['status']:15} {r['mode']:4} {r['format']:8} {r['title'][:28]} "
              f"{r['error_kind'] or ''} {r['threads_media_id'] or ''} {r['permalink'] or ''}")
    return 0


def cmd_status(a) -> int:
    from app.ai.usage import UsageLedger
    from app.publish.oauth import TokenManager
    from app.scheduler.scheduler import publish_window

    s, db = get_settings(), _db()
    tm = TokenManager(s, db)
    meta = tm.metadata()
    today = db.one("SELECT * FROM daily_operations WHERE run_date = ?", (today_kst(),))
    _print({
        "오늘": today_kst(), "오늘 실행": today and {k: today[k] for k in ("status", "content_id", "finished_at")},
        "게시 창": publish_window(s).__dict__, "게시 플래그": s.publishing_enabled,
        "토큰": {k: meta.get(k) for k in ("fingerprint", "source", "status", "expires_at", "refreshed_at", "last_checked_at")} if meta else "기록 없음",
        "무료 사용량(오늘)": [r for r in UsageLedger(db).summary(1) if r["day"] == today_kst()],
        "최근 게시": db.all("SELECT content_id, status, mode, threads_media_id, published_at FROM publish_queue ORDER BY id DESC LIMIT 5"),
    })
    return 0


def cmd_analytics(a) -> int:
    from app.analytics.collector import collect
    from app.analytics.report import build_report, optimize, to_markdown
    from app.pipeline.daily import make_client

    s, db = get_settings(), _db()
    if a.action == "sync":
        from app.run_summary import add_analytics

        out = s.output_dir / "run-summary.json"
        client = make_client(s, db)
        if client is None:
            print("토큰이 없어 성과를 수집할 수 없습니다.")
            add_analytics(out, REPO, "insights", status="BLOCKED", analytics_status="no_scope", error_code="token_missing")
            return 1
        try:
            res = collect(s, db, client)
        except Exception as exc:
            add_analytics(out, REPO, "insights", status="FAIL", analytics_status="none", error_code=type(exc).__name__)
            raise
        add_analytics(out, REPO, "insights", **_analytics_outcome(res))
        _print(res)
        opt = optimize(s, db)
        _print({"optimizer": opt})
        return 0
    rep = build_report(s, db)
    md = to_markdown(rep)
    s.reports_dir.mkdir(parents=True, exist_ok=True)
    out = s.reports_dir / f"report_{today_kst()}.md"
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"\n저장: {out}")
    _gh_summary([md])
    return 0


def cmd_retry(a) -> int:
    from app.media_host.base import get_host
    from app.pipeline.daily import make_client
    from app.publish.service import PublishService

    s, db = get_settings(), _db()
    q = db.one("SELECT * FROM publish_queue WHERE id = ? OR content_id = ? ORDER BY id LIMIT 1", (a.job_id, a.job_id))
    if not q:
        print(f"작업 {a.job_id} 없음")
        return 1
    if q["status"] == "PUBLISHED":
        print("이미 게시된 작업은 다시 게시하지 않습니다.")
        return 0
    live = s.publishing_enabled and a.live
    res = PublishService(s, db, make_client(s, db) if live else None, get_host(s)).publish(q["content_id"], live=live, force_daily=a.force)
    _print({k: v for k, v in res.__dict__.items() if k != "payloads"})
    return 0 if res.status in ("PUBLISHED", "READY", "SKIPPED") else 2


def _testpost(a, facts: dict) -> int:
    """형식을 지정한 실제 테스트 게시 (하루 1개 한도·게시 시간 무시). 검수 통과한 것만 올린다."""
    from app.media_host.base import get_host
    from app.pipeline.daily import make_client, step_check, step_generate, step_render
    from app.publish.service import PublishService

    s, db = get_settings(), _db()
    facts.update(status="BLOCKED", error_code="publish_blocked")
    if not s.publishing_enabled:
        print("THREADS_PUBLISH_ENABLED=false → 테스트 게시를 하지 않습니다.")
        return 1
    client = make_client(s, db)
    if client is None:
        print("::error::THREADS_ACCESS_TOKEN 없음")
        return 1
    fmt = PostFormat(a.format)
    host = get_host(s)
    ok, why = host.available()
    if fmt != PostFormat.TEXT and not (ok and host.is_public):
        print(f"::error::{fmt.value} 테스트에는 공개 미디어 호스팅이 필요합니다: {why}")
        return 1
    gemini = _gemini(db)
    facts.clear()  # 여기부터 예외는 FAIL
    cid, pkg = step_generate(s, db, today_kst(), gemini, True, force_format=fmt)
    facts["model"] = gemini.last if gemini else None
    if pkg.format != PostFormat.TEXT:
        for n in step_render(s, db, pkg):
            print(n)
    if pkg.format != fmt:
        print(f"::error::요청 형식 {fmt.value}가 {pkg.format.value}로 대체됨 (렌더 실패)")
        facts.update(status="FAIL", error_code="render_failed")
        return 2
    qr, pr = step_check(s, db, pkg)
    print(f"[{pkg.format.value}] {pkg.draft.title} · {qr.summary()} · {pr.summary()}")
    if not (qr.passed and pr.passed):
        facts.update(_outcome("REVIEW_REQUIRED"))
        return 3
    db.log("INFO", "test_post", f"content {cid} format {fmt.value}")
    res = PublishService(s, db, client, host).publish(cid, live=True, force_daily=True)
    facts.update(_outcome(res.status))
    line = f"테스트 게시 {fmt.value}: {res.status} {res.media_id} {res.permalink} — {res.detail}"
    print(line)
    _gh_summary([f"## IssueFlow test-post · {fmt.value} · **{res.status}**", "", f"- {pkg.draft.title}", f"- {line}"])
    return 0 if res.status == "PUBLISHED" else 2


cmd_testpost = _recorded(_testpost, "daily")


def _today(a, facts: dict) -> int:
    from app.pipeline.daily import make_client, run_today
    from app.publish.oauth import TokenManager

    import time

    from app.scheduler.scheduler import wait_seconds_before_start

    s, db = get_settings(), _db()
    live = bool(a.live) and s.publishing_enabled
    if live and a.wait_window:
        wait = wait_seconds_before_start(s, a.wait_window)
        if wait:
            print(f"게시 시각 전 도착 → {wait / 60:.1f}분 기다렸다가 진행합니다")
            time.sleep(wait)
    client = None
    if live:
        tm = TokenManager(s, db)
        r = tm.refresh()  # 7일마다 장기 토큰 갱신 (60일 만료 방지)
        if r["status"] not in ("skipped", "missing"):
            log.info("토큰 갱신: %s", r["status"])
        client = make_client(s, db, tm)
        if client is None:
            print("::error::THREADS_ACCESS_TOKEN 없음 → 실제 게시 불가")
            facts.update(status="BLOCKED", error_code="token_missing")
            return 1
    gemini = _gemini(db)
    try:
        summary = run_today(s, db, live=live, gemini=gemini, client=client, ignore_window=a.ignore_window,
                            offline_research=a.offline)
    finally:
        facts["model"] = gemini.last if gemini else None
    facts.update(_outcome(summary.status))
    print("\n".join(summary.steps))
    _gh_summary([f"## IssueFlow today · {summary.run_date} · **{summary.status}**", ""] + [f"- {x}" for x in summary.steps])
    return summary.exit_code


cmd_today = _recorded(_today, "daily")


def cmd_state(a) -> int:
    from app.database.state import restore, save

    s = get_settings()
    d = Path(a.dir)
    notes = restore(s, d) if a.action == "restore" else save(s, d)
    print("; ".join(notes))
    return 0


def cmd_cleanup(a) -> int:
    from app.media_host.base import get_host

    s, db = get_settings(), _db()
    host = get_host(s)
    days = int(s.get("media_host.retention_days", 14))
    cutoff = now() - timedelta(days=days)
    n = 0
    for r in db.all("SELECT id, host_file_id, uploaded_at FROM content_assets WHERE host_file_id != '' AND cleaned_at = ''"):
        up = parse(r["uploaded_at"])
        if up and up < cutoff:
            host.cleanup(r["host_file_id"])
            db.update("content_assets", {"id": r["id"]}, {"cleaned_at": iso()})
            n += 1
    print(f"보관 기간({days}일) 지난 공개 미디어 {n}개 정리")
    return 0


def cmd_dashboard(a) -> int:
    import uvicorn

    from app.dashboard.server import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=a.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.main", description="IssueFlow — Threads 자동 콘텐츠·게시")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("doctor")
    sp = sub.add_parser("auth")
    sp.add_argument("action", nargs="?", choices=["connect", "status", "refresh"], default="connect")
    sp.add_argument("--code", default="")
    sp.add_argument("--force", action="store_true")
    sp = sub.add_parser("topic")
    sp.add_argument("-n", type=int, default=10)
    sp.add_argument("--gemini", action="store_true")
    sp = sub.add_parser("generate")
    sp.add_argument("--format", choices=[f.value for f in PostFormat])
    sp.add_argument("--offline", action="store_true", help="외부 통계 조회 없이")
    for name in ("render", "preview", "check"):
        sp = sub.add_parser(name)
        sp.add_argument("--id", type=int)
        if name == "render":
            sp.add_argument("--layout")
            sp.add_argument("--palette")
    sp = sub.add_parser("publish")
    g = sp.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True)
    g.add_argument("--live", action="store_true")
    sp.add_argument("--id", type=int)
    sp.add_argument("--ignore-window", action="store_true")
    sp.add_argument("--force", action="store_true", help="하루 한도 무시 (수동 테스트 게시용)")
    sub.add_parser("queue")
    sub.add_parser("status")
    sp = sub.add_parser("analytics")
    sp.add_argument("action", choices=["sync", "report"])
    sp = sub.add_parser("retry")
    sp.add_argument("job_id", type=int)
    sp.add_argument("--live", action="store_true")
    sp.add_argument("--force", action="store_true")
    sp = sub.add_parser("testpost", help="형식 지정 실제 테스트 게시 (하루 한도 무시)")
    sp.add_argument("--format", required=True, choices=[f.value for f in PostFormat])
    sp = sub.add_parser("today")
    sp.add_argument("--live", action="store_true", help="THREADS_PUBLISH_ENABLED=true 일 때만 실제 게시")
    sp.add_argument("--ignore-window", action="store_true")
    sp.add_argument("--offline", action="store_true")
    sp.add_argument("--wait-window", type=float, default=0, help="게시 시각 N분 전 안에 도착하면 그때까지 기다림")
    sp = sub.add_parser("state")
    sp.add_argument("action", choices=["restore", "save"])
    sp.add_argument("--dir", default=".state")
    sub.add_parser("cleanup")
    sp = sub.add_parser("dashboard")
    sp.add_argument("--port", type=int, default=8787)
    return p


COMMANDS = {
    "init": cmd_init, "doctor": cmd_doctor, "auth": cmd_auth, "topic": cmd_topic, "generate": cmd_generate,
    "render": cmd_render, "preview": cmd_preview, "check": cmd_check, "publish": cmd_publish, "queue": cmd_queue,
    "status": cmd_status, "analytics": cmd_analytics, "retry": cmd_retry, "today": cmd_today, "testpost": cmd_testpost, "state": cmd_state,
    "cleanup": cmd_cleanup, "dashboard": cmd_dashboard,
}


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    return COMMANDS[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
