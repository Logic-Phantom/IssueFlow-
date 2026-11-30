"""07:00 KST 정시 트리거 (선택) — GitHub cron 지연 보강용. 표준 라이브러리 + gh CLI만 사용.

GitHub Actions의 schedule은 PC가 꺼져 있어도 돌지만, 혼잡 시간에는 수 분~수 시간 늦게 시작할 수 있다
(FactBokAI 실측 3~6시간). 정시에 깨어나는 외부 예약 작업(Claude Cloud 예약 작업 등)이 이 스크립트로
daily 워크플로를 workflow_dispatch(mode=today)로 한 번 시작하면 07:00에 맞춰 게시된다.

- 비밀값을 쓰지 않는다 (gh 인증만 필요: actions:write).
- state 브랜치의 status.json(비민감: 날짜·상태만)으로 오늘 이미 게시됐는지 확인 → 게시됐으면 dispatch 안 함.
- 오늘 daily 실행이 대기·진행 중이면 dispatch 안 함.
- 두 번 게시될 수 없다: today 명령이 오늘 게시 기록·Threads 최근 게시물을 확인하고, 워크플로 concurrency가 실행을 직렬화한다.

사용: python scripts/dispatch_daily.py --repo Logic-Phantom/IssueFlow-
종료 코드: 0 = dispatch 했거나 필요 없음, 2 = 설정·권한 오류
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
ACTIVE = {"queued", "in_progress", "waiting", "requested", "pending"}


def gh(args: list[str]) -> tuple[int, str, str]:
    p = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, p.stdout, p.stderr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--workflow", default="daily.yml")
    a = ap.parse_args(argv)
    today = datetime.now(KST).date().isoformat()

    code, out, err = gh(["api", "-H", "Accept: application/vnd.github.raw+json", f"repos/{a.repo}/contents/status.json?ref=state"])
    if code == 0:
        try:
            st = json.loads(out)
            if st.get("date") == today and st.get("status") in ("PUBLISHED", "SKIPPED"):
                print(f"already_published: {today}")
                return 0
        except ValueError:
            pass

    code, out, err = gh(["run", "list", "-R", a.repo, "--workflow", a.workflow, "--limit", "10", "--json", "status,createdAt,event"])
    if code != 0:
        print(f"config_error: {err.strip()[:300]}")
        return 2
    since = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0)
    for run in json.loads(out or "[]"):
        created = datetime.fromisoformat(run["createdAt"].replace("Z", "+00:00"))
        if created >= since and run["status"] in ACTIVE:
            print("already_running")
            return 0

    code, out, err = gh(["workflow", "run", a.workflow, "-R", a.repo, "-f", "mode=today"])
    if code != 0:
        print(f"config_error: {err.strip()[:300]}")
        return 2
    print(f"dispatched: {today}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
