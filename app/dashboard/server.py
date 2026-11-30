"""로컬 운영 대시보드 (FastAPI, 127.0.0.1 전용).  python -m app.main dashboard → http://127.0.0.1:8787

보기: 오늘 콘텐츠·다음 게시 시각·게시 현황·인증 상태·무료 사용량·검수 결과·최근 게시물·성과 보고서·재시도 대기
미리보기: 텍스트·단일 이미지·카드뉴스 넘기기·영상·게시 설명
실행: 주제 생성·콘텐츠 생성·이미지 재생성·전체 검수·수동 게시(dry-run / live)·일일 자동 운영·성과 수집
실제 게시 버튼은 THREADS_PUBLISH_ENABLED=true 일 때만 동작한다 (기본 dry-run).
"""

from __future__ import annotations

import html
import json
import threading
import traceback
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from app.config import get_settings
from app.database.db import Database
from app.utils.timeutil import today_kst

_jobs: list[dict] = []


def _db() -> Database:
    return Database(get_settings().db_path)


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""))


CSS = """
:root{--bg:#F4F1EA;--fg:#151515;--muted:#8A867D;--line:#D9D4C8;--acc:#F4C542;--card:#FFFFFF}
@media (prefers-color-scheme:dark){:root{--bg:#151515;--fg:#F2F0EB;--muted:#A0A0A0;--line:#2E2E2C;--card:#1D1D1C}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 'Pretendard','Malgun Gothic',system-ui,sans-serif}
header{display:flex;justify-content:space-between;align-items:baseline;padding:28px 32px 12px;border-bottom:2px solid var(--fg)}
h1{font-size:20px;margin:0;letter-spacing:.04em}h2{font-size:13px;letter-spacing:.08em;color:var(--muted);margin:0 0 10px;text-transform:uppercase}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px;padding:20px 32px 48px}
section{background:var(--card);border:1px solid var(--line);padding:18px 20px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:6px 4px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.tag{display:inline-block;padding:1px 8px;border:1px solid var(--fg);font-size:12px}.ok{background:var(--acc);color:#151515;border-color:var(--acc)}
.bad{background:#151515;color:#F4C542}pre{white-space:pre-wrap;font:inherit;margin:0}
button{font:inherit;border:1px solid var(--fg);background:transparent;color:var(--fg);padding:6px 12px;cursor:pointer;margin:2px 4px 2px 0}
button:hover{background:var(--acc);color:#151515}.wide{grid-column:1/-1}
.cards{display:flex;gap:10px;overflow-x:auto;scroll-snap-type:x mandatory}.cards img{height:360px;scroll-snap-align:start;border:1px solid var(--line)}
video{max-height:480px;border:1px solid var(--line)}a{color:inherit}
"""


def _tag(status: str) -> str:
    cls = "ok" if status in ("PUBLISHED", "READY", "valid", "DONE") else ("bad" if status in ("FAILED", "REVIEW_REQUIRED", "expired", "invalid") else "")
    return f'<span class="tag {cls}">{_e(status)}</span>'


def _link(url: str | None) -> str:
    return f"<a href='{_e(url)}' target='_blank' rel='noopener'>열기</a>" if url else ""


def _run_job(name: str, fn) -> None:
    job = {"name": name, "status": "RUNNING", "detail": ""}
    _jobs.insert(0, job)
    del _jobs[20:]

    def work():
        try:
            job["detail"] = str(fn())[:2000]
            job["status"] = "DONE"
        except Exception as exc:  # 대시보드 작업 오류는 화면에 표시
            job["status"] = "FAILED"
            job["detail"] = f"{exc}\n{traceback.format_exc()[-800:]}"

    threading.Thread(target=work, daemon=True).start()


def create_app() -> FastAPI:
    app = FastAPI(title="IssueFlow")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        from app.ai.usage import UsageLedger
        from app.analytics.report import build_report
        from app.publish.oauth import TokenManager
        from app.scheduler.scheduler import publish_window

        s, db = get_settings(), _db()
        today = db.all("SELECT * FROM content_posts WHERE run_date = ? ORDER BY id DESC", (today_kst(),))
        recent = db.all("SELECT c.id, c.run_date, c.title, c.format, c.status, q.permalink, q.threads_media_id FROM content_posts c "
                        "LEFT JOIN publish_queue q ON q.content_id = c.id ORDER BY c.id DESC LIMIT 12")
        counts = {r["status"]: r["n"] for r in db.all("SELECT status, COUNT(*) AS n FROM publish_queue GROUP BY status")}
        retry = db.all("SELECT id, content_id, status, error_kind, last_error FROM publish_queue WHERE status IN ('FAILED','PUBLISHING','PROCESSING','CREATING_CONTAINER') ORDER BY id DESC LIMIT 10")
        meta = TokenManager(s, db).metadata()
        usage = UsageLedger(db).summary(7)
        win = publish_window(s)
        rep = build_report(s, db)
        live_ok = s.publishing_enabled
        h = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
             f"<title>IssueFlow</title><style>{CSS}</style></head><body>",
             f"<header><h1>ISSUE FLOW</h1><span>{_e(today_kst())} · 게시 {'LIVE 가능' if live_ok else 'DRY-RUN (게시 플래그 꺼짐)'}</span></header><main>"]
        h.append("<section><h2>오늘 제작된 콘텐츠</h2>" + ("".join(
            f"<p>{_tag(c['status'])} <a href='/content/{c['id']}'>{_e(c['title'])}</a><br><small>{_e(c['format'])} · {_e(c['structure'])} · {_e(c['writer'])} · {_e(c['layout'])}</small></p>"
            for c in today) or "<p>아직 없음</p>") + "</section>")
        from app.publish.service import PublishService
        from app.scheduler.scheduler import next_publish_at

        nxt = next_publish_at(s, PublishService(s, db, None, None).published_today() > 0)
        h.append(f"<section><h2>다음 게시</h2><p>{_e(nxt[:16].replace('T', ' '))} KST<br><small>지금: {_e(win.reason)} · 게시 {'켜짐' if live_ok else '꺼짐(dry-run)'}</small></p>"
                 f"<h2>게시 현황</h2><p>{' '.join(f'{_tag(k)} {v}' for k, v in counts.items()) or '기록 없음'}</p></section>")
        h.append(f"<section><h2>API 인증 상태</h2><p>{_tag(meta.get('status', 'unknown')) if meta else _tag('기록 없음')}</p>"
                 f"<small>만료 {_e(meta.get('expires_at', '-') if meta else '-')} · 갱신 {_e(meta.get('refreshed_at', '-') if meta else '-')} · 지문 {_e(meta.get('fingerprint', '-') if meta else '-')}</small>"
                 "<h2 style='margin-top:14px'>무료 API 사용량 (7일)</h2><table>" + "".join(
                     f"<tr><td>{_e(u['day'])}</td><td>{_e(u['provider'])}</td><td>{_e(u['calls'])}회</td><td>{'차단' if u['blocked'] else ''}</td></tr>" for u in usage) + "</table></section>")
        btn = lambda act, label, extra="": f"<form method='post' action='/actions/{act}' style='display:inline'>{extra}<button>{label}</button></form>"
        h.append("<section><h2>실행</h2>" + btn("topic", "주제 생성") + btn("generate", "콘텐츠 생성") + btn("render", "이미지 재생성")
                 + btn("check", "전체 검수") + btn("publish_dry", "수동 게시 (dry-run)")
                 + (btn("publish_live", "수동 게시 (LIVE)") if live_ok else "") + btn("today", "일일 자동 운영") + btn("analytics", "성과 수집")
                 + "<h2 style='margin-top:14px'>작업</h2><table>" + "".join(
                     f"<tr><td>{_e(j['name'])}</td><td>{_tag(j['status'])}</td><td><pre>{_e(j['detail'][:400])}</pre></td></tr>" for j in _jobs[:6]) + "</table></section>")
        h.append("<section class='wide'><h2>최근 게시물</h2><table><tr><th>ID</th><th>날짜</th><th>제목</th><th>형식</th><th>상태</th><th>링크</th></tr>" + "".join(
            f"<tr><td>{r['id']}</td><td>{_e(r['run_date'])}</td><td><a href='/content/{r['id']}'>{_e(r['title'])}</a></td><td>{_e(r['format'])}</td>"
            f"<td>{_tag(r['status'])}</td><td>{_link(r['permalink'])}</td></tr>"
            for r in recent) + "</table></section>")
        h.append("<section><h2>재시도 대기 작업</h2><table>" + ("".join(
            f"<tr><td>#{r['id']}</td><td>{_tag(r['status'])}</td><td>{_e(r['error_kind'])}</td><td><small>{_e(r['last_error'][:120])}</small></td></tr>" for r in retry)
            or "<tr><td>없음</td></tr>") + "</table></section>")
        h.append(f"<section><h2>성과 보고서 ({_e(rep['basis'])}, {rep['posts']}개)</h2><table><tr><th>카테고리</th><th>표본</th><th>조회 중앙값</th><th>판단</th></tr>" + "".join(
            f"<tr><td>{_e(g['group'])}</td><td>{g['n']}</td><td>{_e(g['views_median'] if g['views_median'] is not None else '-')}</td><td>{_e(g['judgement'])}</td></tr>"
            for g in rep["by_category"]) + "</table><small>표본이 부족하면 판단 보류. 지원되지 않는 지표는 비어 있음.</small></section>")
        h.append("</main></body></html>")
        return "".join(h)

    @app.get("/content/{cid}", response_class=HTMLResponse)
    def content(cid: int) -> str:
        db = _db()
        c = db.one("SELECT * FROM content_posts WHERE id = ?", (cid,))
        if not c:
            raise HTTPException(404)
        assets = db.all("SELECT * FROM content_assets WHERE content_id = ? ORDER BY kind, ord", (cid,))
        imgs = [a for a in assets if a["kind"] in ("image", "cover")]
        vid = next((a for a in assets if a["kind"] == "video"), None)
        qr = db.one("SELECT * FROM quality_reports WHERE content_id = ? ORDER BY id DESC LIMIT 1", (cid,))
        pr = db.one("SELECT * FROM policy_reports WHERE content_id = ? ORDER BY id DESC LIMIT 1", (cid,))
        draft = json.loads(c["draft_json"])
        facts = draft.get("facts") or []
        def checks(rep):
            if not rep:
                return "<p>검수 전</p>"
            return "<table>" + "".join(f"<tr><td>{'PASS' if x['passed'] else ('WARN' if x['severity'] == 'warn' else 'FAIL')}</td><td>{_e(x['name'])}</td><td><small>{_e(x['detail'])}</small></td></tr>"
                                       for x in json.loads(rep["checks"])) + "</table>"
        h = [f"<!doctype html><html lang='ko'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>IssueFlow #{cid}</title><style>{CSS}</style></head><body>",
             f"<header><h1><a href='/'>ISSUE FLOW</a> / #{cid}</h1><span>{_tag(c['status'])} {_e(c['format'])} · {_e(c['structure'])} · {_e(c['layout'])}/{_e(c['palette'])} · AI표시 {bool(c['made_with_ai'])}</span></header><main>",
             f"<section><h2>게시 설명 미리보기</h2><pre>{_e(c['text'])}</pre><p><small>topic_tag: {_e(c['topic_tag'])} · 작성: {_e(c['writer'])}</small></p></section>"]
        if imgs:
            h.append("<section class='wide'><h2>카드 미리보기 (옆으로 넘기기)</h2><div class='cards'>" + "".join(
                f"<img src='/asset/{a['id']}' alt='card {a['ord'] + 1}'>" for a in imgs) + "</div></section>")
        if vid:
            h.append(f"<section><h2>영상 미리보기</h2><video controls src='/asset/{vid['id']}'></video></section>")
        h.append("<section><h2>근거 자료</h2>" + ("".join(f"<p>{_e(f['claim'])}<br><small>{_e(f['source'])} · 기준 {_e(f['data_period'])} · 조회 {_e(f['retrieved_at'][:10])} · <a href='{_e(f['source_url'])}' target=_blank>출처</a></small></p>" for f in facts) or "<p>없음 (의견형)</p>") + "</section>")
        h.append(f"<section><h2>품질 검사</h2>{checks(qr)}</section><section><h2>정책 검사</h2>{checks(pr)}</section></main></body></html>")
        return "".join(h)

    @app.get("/asset/{aid}")
    def asset(aid: int):
        a = _db().one("SELECT path FROM content_assets WHERE id = ?", (aid,))
        if not a or not Path(a["path"]).exists():
            raise HTTPException(404)
        out = get_settings().output_dir.resolve()
        p = Path(a["path"]).resolve()
        if out not in p.parents:
            raise HTTPException(403)
        return FileResponse(p)

    @app.post("/actions/{name}")
    def action(name: str):
        from app.main import main as cli

        mapping = {
            "topic": ["topic"], "generate": ["generate"], "render": ["render"], "check": ["check"],
            "publish_dry": ["publish", "--dry-run"], "publish_live": ["publish", "--live"], "today": ["today"] + (["--live"] if get_settings().publishing_enabled else []),
            "analytics": ["analytics", "sync"],
        }
        if name not in mapping:
            raise HTTPException(404)
        if name == "publish_live" and not get_settings().publishing_enabled:
            raise HTTPException(403, "게시 플래그가 꺼져 있습니다")
        _run_job(name, lambda: cli(mapping[name]))
        return RedirectResponse("/", status_code=303)

    return app
