#!/usr/bin/env bash
# state 브랜치 커밋·푸시. 저장소 루트에서 실행, .state가 state 워크트리여야 한다.
#   scripts/state_commit.sh "<커밋 메시지>"
# daily·insights 워크플로는 같은 concurrency 그룹이라 동시에 돌지 않는다. 그래도 푸시가 거절되면 rebase 후 최대 5회 재시도.
# 암호화 DB(바이너리)는 병합할 수 없으므로 rebase 충돌이면 덮어쓰지 않고 실패로 끝낸다.
set -u
msg="$1"
cd .state || { echo "::error::.state 워크트리가 없습니다"; exit 1; }
git config user.name "issueflow-bot"
git config user.email "issueflow-bot@users.noreply.github.com"
git add -A
if git diff --cached --quiet; then echo "state: 변경 없음"; exit 0; fi
git commit -q -m "$msg"
for i in 1 2 3 4 5; do
  if git push -q origin HEAD:state; then echo "state: 푸시 완료 (시도 $i)"; exit 0; fi
  echo "state: 푸시 거절 → rebase 후 재시도 ($i/5)"
  sleep $((i * 3))
  git fetch -q origin state || true
  if ! git rebase -q origin/state; then
    git rebase --abort
    echo "::error::state rebase 충돌 — 데이터를 덮어쓰지 않고 중단"
    exit 1
  fi
done
echo "::error::state 푸시 5회 실패"
exit 1
