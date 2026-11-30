# CLAUDE.md — IssueFlow

모든 응답과 문서는 한국어로 작성한다.

## 기준
- 설정 수치는 `config/*.yaml`이 기준이다. 코드에 하드코딩하지 않는다.
- 상태 보고는 `PASS` / `PARTIAL` / `BLOCKED` / `FAIL` / `NOT_TESTED`. 모의 테스트 성공을 실제 게시 성공으로 쓰지 않는다.

## 절대 규칙
1. 무료 한도 준수. 유료 API·모델로 넘어가는 코드 경로를 만들지 않는다 (`config.py`가 유료 플래그를 거부).
2. `THREADS_PUBLISH_ENABLED=false`가 기본. 사용자가 지시하지 않으면 바꾸지 않는다.
3. 토큰·App Secret·STATE_DB_KEY는 `.env` / GitHub Secrets에만. 로그·DB·커밋·테스트 픽스처에 넣지 않는다.
4. 공개 저장소다. DB는 암호화해서만 state 브랜치에 올린다. 결과물(이미지·영상)은 main에 커밋하지 않는다.
5. 게시 요청이 타임아웃되면 재전송하지 말고 조회로 판정한다 (`publish/service.py`).
6. 숫자는 검증된 사실(ECOS)에 있는 것만 쓴다. 정책 검사를 약하게 만들어 테스트를 통과시키지 않는다.

## 개발
- Python 3.11+, `python -m pytest -q`, `python -m app.main doctor`, `python -m app.main today` (dry-run)
