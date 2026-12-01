"""07:00 KST 정시 트리거 — GitHub cron 지연·조기 실행 보강용. 표준 라이브러리 + gh CLI만 사용.

GitHub Actions schedule은 PC가 꺼져 있어도 돌지만 정각에 정확히 시작하지 않는다 (수 분 일찍 또는 수 시간 늦게).
정시에 깨어나는 Claude Cloud 예약 작업이 이 스크립트로 daily 워크플로를 workflow_dispatch(mode=today)로 한 번 시작한다.

- **REST API만 쓴다** (`gh api repos/...`). Claude Code 클라우드 세션에서는 GitHub GraphQL이 막혀 있어
  `gh run list`·`gh workflow run`(내부적으로 GraphQL로 기본 브랜치 조회)이 403으로 실패했다 (2026-12-02 07:03).
- 비밀값을 쓰지 않는다 (gh 인증만 필요: actions:write).
- state 브랜치 status.json(비민감: 날짜·상태만)으로 오늘 이미 게시됐으면 dispatch 안 함.
- 오늘 daily 실행이 대기·진행 중이면 dispatch 안 함.
- 두 번 게시될 수 없다: today 명령이 오늘 게시 기록·Threads 최근 게시물을 확인하고, 워크플로 concurrency가 실행을 직렬화한다.

사용: python3 scripts/dispatch_daily.py --repo Logic-Phantom/IssueFlow-
출력 마지막 줄: dispatched / already_published / already_running / config_error: ...
종료 코드: 0 = dispatch 했거나 필요 없음, 2 = 설정·권한 오류
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Callable

KST = timezone(timedelta(hours=9))
ACTIVE = {"queued", "in_progress", "waiting", "requested", "pending"}
Runner = Callable[[list[str]], "tuple[int, str, str]"]


def gh(args: list[str]) -> tuple[int, str, str]:
    p = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, p.stdout, p.stderr


def run(repo: str, workflow: str = "daily.yml", ref: str = "main", runner: Runner = gh,
        now: datetime | None = None) -> tuple[int, str]:
    t = (now or datetime.now(KST)).astimezone(KST)
    today = t.date().isoformat()

    code, out, _ = runner(["api", "-H", "Accept: application/vnd.github.raw+json", f"repos/{repo}/contents/status.json?ref=state"])
    if code == 0:
        try:
            st = json.loads(out)
            if st.get("date") == today and st.get("status") in ("PUBLISHED", "SKIPPED"):
                return 0, "already_published"
        except ValueError:
            pass

    code, out, err = runner(["api", f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=10"])
    if code != 0:
        return 2, f"config_error: 실행 목록 조회 실패: {err.strip()[:300]}"
    since = t.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        runs = json.loads(out or "{}").get("workflow_runs", [])
    except ValueError:
        return 2, "config_error: 실행 목록 응답을 읽을 수 없음"
    for r in runs:
        created = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
        if created >= since and r.get("status") in ACTIVE:
            return 0, "already_running"

    code, out, err = runner(["api", "-X", "POST", f"repos/{repo}/actions/workflows/{workflow}/dispatches",
                             "-f", f"ref={ref}", "-f", "inputs[mode]=today"])
    if code != 0:
        return 2, f"config_error: dispatch 실패: {err.strip()[:300]}"
    return 0, "dispatched"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--workflow", default="daily.yml")
    ap.add_argument("--ref", default="main")
    a = ap.parse_args(argv)
    code, msg = run(a.repo, a.workflow, a.ref)
    print(msg)
    return code


if __name__ == "__main__":
    sys.exit(main())
