# IssueFlow — Threads 이슈 콘텐츠 자동 제작·게시

> 누구나 당연하다고 생각했던 현실에 질문을 던진다.

연애·결혼·친구·가족·직장에서 **답이 갈리는 상황**을 대화 캡처 한 장면으로 만들어 **매일 07:00(KST) 1개** 올린다. **대화 캡처 사진 글**과 **투표 글**을 섞는다 (사연형, 2027-01-01부터 `content.style: story`).
예전 논설형(군대·결혼·세대 등 사회 이슈)은 `content.style: essay`로 되돌릴 수 있다.
(2027-01-01부터 `poll.required: false` → 투표 글은 7일에 최대 3번, 나머지 날은 사진 글. `true`로 바꾸면 매일 투표 글만 나간다. 카드뉴스·영상은 논설형에서만 쓴다.)
**텍스트·단일 이미지·카드뉴스(캐러셀)·세로 영상**으로 만들고, 품질·정책 검사를 통과한 것만 **Threads 공식 API**로 게시한다.
GitHub Actions에서 돌아가므로 **PC가 꺼져 있어도** 동작한다. 유료 API는 쓰지 않는다 (비용 0원).

- 최우선 원칙: **① 무료 한도 준수 > ② 콘텐츠 안전 > ③ 품질 > ④ 하루 1개 보장**
- 실제 게시는 **기본 OFF** (`THREADS_PUBLISH_ENABLED=false`). 테스트 게시 성공을 확인한 뒤 켠다.
- 상태 표기: `PASS`(검증됨) / `NOT_TESTED`(실환경 미검증) / `BLOCKED`(사람 작업 필요). 모의 테스트 성공을 실제 성공으로 적지 않는다.

---

## 1. 현재 상태 (2027-01-01)

| 영역 | 내용 | 상태 |
|---|---|---|
| 사연형 콘텐츠 | `content.style: story`. 시드 26개(`config/story_bank.yaml`) + Gemini 사연 제안. 화면 4종(노란 말풍선·파란 말풍선·잠금화면 알림·최근 검색어). 투표 글은 대화를 글로 옮기고, 사진 글은 대화 캡처 이미지 1장. 지어낸 대화 표시 "각색한 이야기" 필수. 아래 트렌드·카드뉴스 행은 `essay`일 때의 동작이다 | PASS (모의 테스트·CLI dry-run) / 실제 게시·실제 Gemini 사연 작성 **NOT_TESTED** |
| 주제 자동 선정 | **사회 이슈 트렌드 우선**: 카테고리별 검색어로 Google 뉴스 RSS(무료·키 없음) 최근 3일 기사 제목 수집 → 연예·정치 인물·범죄 기사 제외 → 갈등 신호(논란·찬반·형평성…) × 카테고리 가중치 상위 2개 카테고리의 제목을 Gemini에 넘겨 **편이 갈리는** 질문형 주제 생성(인물·사건 단정·기사 숫자 금지). 토론성이 낮은 주제(시드 0.9, Gemini 0.8 미만)는 다른 후보가 없을 때만 사용 → 중복·정책 감점 후 트렌드 주제 우선. Gemini가 없으면 갈등 상위 카테고리의 시드에 가산점. 시드는 최근 20개 안에서만 재사용 금지(고갈 방지) | 트렌드 수집 PASS (실제 RSS, 12-04: 빈부격차 갈등 신호 11·직장 6) / 트렌드→Gemini 주제 **PASS (로컬 실호출)** — GitHub Secret 등록(12-04), Actions 실행은 12-05 07:00 첫 확인 (NOT_TESTED) |
| 자료 조사 | 한국은행 ECOS 공식 API (기준금리·소비자물가 전년동월비). 출처·URL·기준 시점·조회 시각·계산 근거 저장. 실패하면 숫자 없는 의견형 | PASS — **실제 ECOS 조회 성공** (소비자물가 2026년 10월 기준 전년비 2.8%, 기준금리 2026년 10월 연 3.00%) |
| 콘텐츠 작성 | 전개 유형 A~G(현실 직격·이중잣대·비교·상황극·반전·통계·선택)를 재료에 맞춰 순환. Gemini 실패·한도 초과 시 오프라인 작성기 | PASS (오프라인) / Gemini 실호출 PASS (2026-12-28 로컬, 무료 모델 `gemini-3.8-flash` → `gemini-3.5-flash-lite`) |
| 품질·정책 검사 | 길이(이모지 UTF-8 바이트)·Hook·질문 마무리·제목-본문 일치·반대 관점·카드 순서·유형 요건 / 집단 비하·일반화·명예훼손·허위 뉴스 형식·댓글 강요·개인정보·**출처 없는 수치**·AI 표시. 실패하면 `REVIEW_REQUIRED` (게시 안 함) | PASS (시드 45개 × 3형식 전부 통과) |
| 디자인 | 미니멀 에디토리얼 레이아웃 8종 × 팔레트 6종. 최근 3개 레이아웃 회피, 카드마다 다른 배경, 텍스트 넘침 = 렌더 실패(다른 레이아웃으로 재시도 → 그래도 넘치면 TEXT로 대체), PNG+JPG, 1080×1350 | PASS |
| 영상 | 카드 → 1080×1920 · H.264 yuv420p · 30fps · AAC(무음) · faststart · 4초/장 + 0.6초 디졸브. ffmpeg로 규격 자동 검사, 실패 시 캐러셀로 대체 | PASS (로컬 9초) |
| Threads 게시 | TEXT·IMAGE·CAROUSEL(자식 → 처리 확인 → 부모)·VIDEO, topic_tag, is_made_with_ai(캐러셀은 부모만), 게시 후 ID 조회 확인 | **4개 형식 모두 실제 게시 PASS** — CAROUSEL·TEXT·IMAGE(12-01), VIDEO(12-02) / 13장 |
| Threads 투표 | **투표 글과 사진 글을 섞음**(`poll.required: false`, 2027-01-01): 논쟁이 붙을 만한 날(토론 점수 ≥ 0.75, 연속 금지, 7일 최대 3회)만 TEXT+투표, 나머지 날은 사진 글(사연형은 IMAGE, 논설형은 IMAGE·CAROUSEL·VIDEO). `true`면 매일 TEXT+투표: 선택지를 못 쓰면 다시 쓰기 → 기본 선택지, 기본 선택지까지 API가 거부하면 투표 없이 올리지 않고 실패. TEXT 게시물에 마지막 질문과 짝을 이루는 투표(`poll_attachment`, 선택지 2~4개·각 **UTF-8 25바이트 이하 = 한글 약 8자**) 첨부. 시드 45개 모두 선택지 보유. 선택지도 품질·정책 검사 대상. 결과는 **공개 후속 글 없이** 암호화 DB(`poll_results`)에만 저장 | PASS (모의 테스트·CLI dry-run 페이로드, 길이 기준은 2026-12-07 실제 API 컨테이너 생성으로 확인) / **실제 투표 게시 PASS** (12-28 media `18252761890313988`, 선택지 4개, 게시 직후 투표 결과 조회 확인) |
| 중복 게시 방지 | 상태 머신 8단계, 타임아웃 시 재전송 대신 컨테이너 상태·최근 게시물 조회, DB 유실 시에도 Threads 최근 게시물 본문 지문으로 차단, 하루 1개 | PASS (모의: 타임아웃·5xx·중단 재시작·DB 유실·3회 실행) |
| OAuth·토큰 | 인증 URL → 코드 → 단기 → 장기(60일) → 7일마다 자동 갱신, 갱신 토큰 암호화 보관, 만료 감지·경고 | **실제 연결 PASS** (Meta 앱 IssueFlow, @lim_loni, 장기 토큰 만료 2027-01-30, Actions `auth status` valid) / 자동 갱신 NOT_TESTED (발급 24시간 이후 첫 실행) |
| 미디어 호스팅 | GitHub Pages(기본, 무료) / Cloudflare R2(선택) / local(dry-run). 덮어쓰기 금지, 무료 한도 초과 시 중단, 공개 URL 열림 확인 후 게시, 보관 14일 | **PASS** — Pages 활성화(https://logic-phantom.github.io/IssueFlow-/), 카드 7장 업로드 후 Threads가 가져감 |
| 성과 분석 | 24h·72h·7일·누적 스냅샷, 계정 팔로워·클릭·조회, 미지원 지표 NULL, 표본 부족 판단 보류, 카테고리 가중치 ±20% 자동 조정(표본 8개 이상) | **실제 Insights 수집 PASS** (게시물 3개 누적 스냅샷·계정 지표, 오류 0) / 24h·72h 스냅샷은 시점 도래 후 확인 |
| 대시보드 | `python -m app.main dashboard` → 오늘 콘텐츠·다음 게시·인증·사용량·검수·카드 넘기기·영상·성과·실행 버튼 | PASS (크롬에서 화면 확인) |
| 자동 실행 | GitHub Actions `daily`(07:00 KST + 12:40·19:40 재시도), `insights`(09:10), `ci` + 07:00 정시 시작(`morning-dispatch`, MorningBrief 저장소) | PASS — `ci`·`daily`(dry-run·publish-now·test-post)·`insights` 모두 GitHub 서버에서 성공, 실행 간 암호화 DB 이어 쓰기 확인 / 07:00 정시 실행 PASS (2026-12-29 07:00:07 시작, 07:01:23 게시) |
| 테스트 | `python -m pytest -q` | **281 passed** (로컬 macOS, 2027-01-01) |

---

## 2. 원본 프롬프트 대비 개선·변경 사항

기존 운영 프로젝트(FactBokAI 인스타그램, StrangeRecords 유튜브)에서 실제로 겪은 문제를 반영했다.

| # | 원본 요구 | 변경·개선 | 이유 |
|---|---|---|---|
| 1 | cron 07:00 KST | **3개 슬롯(07:00·12:40·19:40) + 게시 허용 시간(07:00~23:00) + 같은 날 재실행은 이어서 처리** | GitHub cron은 실측 3~6시간 늦게 시작했다(FactBokAI 11-16·11-17). 늦게 도착한 실행이 새벽에 올리거나 하루 2개 올리는 것을 막는다. 정시가 꼭 필요하면 `scripts/dispatch_daily.py`(7장) |
| 2 | SQLite 저장 | SQLite를 **STATE_DB_KEY로 암호화해 `state` 브랜치**에 보관. 키가 없으면 저장 거부 | 저장소가 **공개**다. 평문 DB를 올리면 성과·운영 이력이 노출된다 (StrangeRecords 방식) |
| 3 | 토큰 60일 관리 | 7일마다 자동 갱신 + **갱신 토큰을 암호화 파일로 이어 쓰기** + Secret이 바뀌면 새 토큰 우선 | Actions는 GitHub Secrets를 스스로 고칠 수 없다. 갱신 결과를 저장하지 않으면 60일 뒤 끊긴다 |
| 4 | `is_made_with_ai=true` 고정 | `auto`: Gemini가 쓴 글은 true, 사람이 검토한 시드 문장은 false | 원본 8-4 "실제 제작 방식과 표시가 다르지 않도록" 규칙. 고정값은 오프라인 콘텐츠에서 사실과 다르다 |
| 5 | 게시 실패 재시도 | 타임아웃이면 **재전송 금지** → 컨테이너 `status`(PUBLISHED/FINISHED) 조회로 판정. DB가 사라져도 게시 전 최근 게시물 본문 지문 대조 | 공식 문서의 컨테이너 상태값을 이용하면 "보냈는지 모르는" 상황을 확정할 수 있다 |
| 6 | 미디어 호스팅 1순위 R2 | **기본 GitHub Pages**, R2는 선택 | R2는 무료 한도 안이어도 결제 수단 등록이 필요하다(자동 과금 위험 원칙과 충돌). 저장소가 공개라 Pages가 추가 비용·계정 없이 된다 |
| 7 | 통계 조사 | **ECOS 공식 API만** 숫자 출처로 인정, 검증된 사실 문자열에 없는 숫자는 정책 검사에서 차단, 사실 문장은 통계형(F)에서만 본문에 | LLM이 숫자를 지어내는 것을 코드로 막는다. 맥락 없는 숫자 나열도 막는다 |
| 8 | 매일 Gemini 생성 | **뉴스 트렌드 → Gemini 주제**(같은 결, 갈등 신호 큰 카테고리) 우선 + 사람이 검토한 **시드 은행**은 예비, Gemini 실패 시 시드로 계속 | 무료 RPD(실측 20회)가 작다. 키가 없어도 매일 게시가 끊기지 않는다 (FactBokAI 3.0의 "승인된 재료" 원칙) |
| 9 | 디자인 | "AI 포스터 느낌" 금지: 그라데이션·글로우 없음, 여백·타이포그래피 중심, 노란 강조 1색, 작은 메타 라벨·페이지 번호·가는 선, 형광펜 강조, 아주 약한 종이 질감 | 사용자 요청 (자연스럽고 트렌디한 미니멀) |
| 10 | 게시 형식 | **투표 글과 사진 글을 섞음** (`poll.required: false`, 2027-01-01 사용자 결정). 투표일이면 TEXT+투표, 아니면 사연형은 IMAGE, 논설형은 카드형 비중(IMAGE 25·CAROUSEL 35·VIDEO 10) × 최근 부족분 (TEXT 비중 30은 투표가 꺼졌을 때만 쓰임), 공개 호스팅이 없으면 자동 TEXT, 렌더·영상 실패 시 한 단계 단순 형식으로 대체 | 이미지 호스팅 문제로 하루 게시가 통째로 빠지지 않게 |
| 11 | 주제 태그 | 카테고리별 `topic_tag`(군대·결혼·연애·세대·빈부격차·경제·직장·육아·소비) | 2025-07 추가된 공식 파라미터. 주제 피드 노출 |
| 12 | 동시 실행 | daily·insights가 **같은 concurrency 그룹** | 둘 다 같은 암호화 DB를 쓰므로 병합 불가능한 충돌을 원천 차단 (FactBokAI는 파일을 나눠 해결) |
| 13 | 성과 개선 | 카테고리 가중치 자동 조정은 ±20% 상한, 표본 8개 미만이면 보류, 정책 경고가 있던 게시물은 계산 제외 | 조회수만 높은 위험 콘텐츠를 확대하지 않는다 |
| 14 | — | `REVIEW_REQUIRED`면 종료 코드 3으로 Actions가 실패 표시 → 알림 | 사람이 볼 일이 생기면 바로 안다 |
| 15 | — | **Threads 투표 첨부 (TEXT 전용)**, 2026-12-28 매일 필수 → 2027-01-01부터 사진 글과 섞음, 결과 후속 글은 만들지 않음 | 토론형 주제와 잘 맞는다. 결과는 투표한 사람이 Threads에서 실시간으로 보게 두고(사용자 결정 2026-12-04), 공개 게시는 하지 않는다 |

투표 공식 문서 확인(2026-12-04, `docs/threads/create-posts/polls`): 컨테이너 생성 시 `poll_attachment={"option_a","option_b","option_c"?,"option_d"?}`, **텍스트 전용 게시물에만**, 선택지 2~4개·각 1~25자(**실제로는 UTF-8 바이트 기준**, 2026-12-07 실측), 권한 `threads_basic`·`threads_content_publish`(추가 권한 없음). 결과는 `GET /{media-id}?fields=poll_attachment{option_a..d, option_*_votes_percentage, total_votes, expiration_timestamp}`. 투표 기간을 정하는 파라미터와 결과 공개 범위 옵션은 문서에 없다 (Threads 앱 기본 동작을 따른다).

공식 문서 확인(2026-11-30, developers.facebook.com/docs/threads): 호스트 `graph.threads.com`(또는 `.net`) v1.0, 텍스트 500자(이모지는 UTF-8 바이트), 캐러셀 2~20장(게시 한도 1개로 계산), 컨테이너 상태 `IN_PROGRESS/FINISHED/PUBLISHED/ERROR/EXPIRED(24시간)`, 생성 후 약 30초 뒤 게시, 상태 조회는 1분 간격 최대 5분, 24시간 250개, `is_made_with_ai`는 캐러셀 부모에만, 장기 토큰 60일·발급 24시간 뒤부터 갱신, 이미지 JPEG/PNG 8MB, 영상 MP4/MOV·H.264/HEVC·23~60fps·AAC·최대 5분·1GB. **프로필 조회수(profile views) 지표는 API에 없다 → 항상 NULL.**

---

## 3. 아키텍처

```
GitHub Actions (ubuntu-24.04, PC 불필요)
 daily.yml  07:00 / 12:40 / 19:40 KST ─┐            insights.yml 09:10 KST
                                       ▼                      │
 state 브랜치 ──복원──▶ data/issueflow.db (암호화 해제)          │
                                       │                      │
  today ─▶ ① 이력 확인 (오늘 게시됨? 오늘 콘텐츠 있음? → 이어서)    │
           ② 주제 선정  topics/selector.py  (시드 + Gemini, 점수·중복)
           ③ 자료 조사  research/ (ECOS 공식 통계, 캐시)
           ④ 작성      content/composer.py (A~G 유형, 형식 선택, 본문·카드)
           ⑤ 렌더      design/ (8 레이아웃) · video/ (ffmpeg)
           ⑥ 품질 검사 quality/quality.py   ⑦ 정책 검사 quality/policy.py
           ⑧ 게시 창   scheduler/ (07:00~23:00, 하루 1개)
           ⑨ 게시      media_host/ (gh-pages) → publish/service.py (상태 머신) → threads.py
           ⑩ 확인      게시물 ID 조회   ⑪ 기록 (publish_queue·attempts·daily_operations)
                                       │                      ▼
                                       │        analytics/ 24h·72h·7d 스냅샷 → 보고서 → 가중치
 state 브랜치 ◀──암호화 저장 (+ status.json: 날짜·상태만) ◀──────┘
```

```
app/
  main.py              CLI
  config.py schemas.py 설정(YAML+env)·Pydantic 모델
  ai/                  gemini.py(무료 한도·429 차단) usage.py(provider_usage 원장)
  topics/              selector.py (후보·점수·중복·연속 카테고리)
  research/            ecos.py researcher.py trends.py (뉴스 RSS 트렌드·갈등 신호)
  content/             composer.py (전개 유형·형식·본문·카드) story.py (사연형 대화 검사·글 조립) poll.py (투표 선택지 검사·poll_attachment·결과 파싱)
  design/              layouts.py(8종) renderer.py story.py(대화 캡처 이미지) fonts.py
  video/               builder.py (ffmpeg·규격 검사)
  quality/             quality.py policy.py
  publish/             base.py(오류 분류) threads.py(API) oauth.py(토큰) service.py(상태 머신)
  media_host/          base.py github_pages.py cloudflare_r2.py(SigV4) local.py
  analytics/           collector.py report.py(보고서·최적화)
  scheduler/           scheduler.py (게시 창)
  database/            db.py(18+2 테이블·마이그레이션) state.py(암호화 저장·복원)
  dashboard/           server.py (FastAPI, 127.0.0.1)
  pipeline/            daily.py (today 오케스트레이션)
config/  settings.yaml categories.yaml topic_bank.yaml story_bank.yaml(사연형 분류·시드) prompts.yaml designs.yaml policy.yaml
scripts/ state_commit.sh dispatch_daily.py
.github/workflows/  ci.yml daily.yml insights.yml
```

DB 테이블: topics · research_sources · content_posts · content_assets · content_versions · design_templates · render_jobs · quality_reports · policy_reports · publish_queue · publish_attempts · threads_accounts · token_metadata · performance_snapshots · provider_usage · daily_operations · system_logs · schema_migrations (+ kv_store · poll_results(마이그레이션 2)). 토큰 원문·App Secret은 DB에 없다 (지문·만료일만).

게시 상태: `PENDING → CREATING_CONTAINER → PROCESSING → READY → PUBLISHING → PUBLISHED` / `FAILED` / `REVIEW_REQUIRED`
오류 분류: `AUTH`(190·401) · `PERMISSION`(10·403) · `RATE_LIMIT`(4·17·32·613·429) · `VALIDATION`(400) · `MEDIA`(컨테이너 ERROR) · `TRANSIENT`(5xx·네트워크, 재시도) · `UNCERTAIN`(게시 응답 유실, 재전송 금지) · `QUOTA`(무료 호스팅 한도)

---

## 4. 설치 (Windows 11)

```powershell
setup_windows.bat
```
또는
```powershell
python -m venv .venv; .venv\Scripts\activate; pip install -r requirements.txt; python -m app.main init; python -m app.main doctor
```
- 한글 폰트: `assets/fonts/`의 Pretendard(OFL)를 먼저 쓴다 → Windows·macOS·Actions에서 같은 모양. 없으면 Windows는 맑은 고딕·Noto Serif KR을 자동으로 찾는다. Ubuntu(Actions)는 `fonts-nanum`.
- FFmpeg: `imageio-ffmpeg`에 포함 (별도 설치 불필요).

## 5. 명령어

| 명령 | 내용 |
|---|---|
| `python -m app.main init` / `doctor` | 폴더·DB 준비 / 환경 점검 |
| `auth` · `auth status` · `auth refresh [--force]` | Threads 연결(브라우저 승인 → 리디렉션 주소 붙여넣기) / 토큰 확인 / 갱신 |
| `topic [-n 10] [--gemini]` | 주제 후보와 점수 |
| `generate [--format TEXT\|IMAGE\|CAROUSEL\|VIDEO] [--offline]` | 콘텐츠 생성 |
| `render [--id N] [--layout L]` · `preview` · `check` | 렌더 / 미리보기 시트 / 품질·정책 검사 |
| `publish --dry-run` · `publish --live [--ignore-window] [--force]` | 페이로드 검증 / 실제 게시 (게시 플래그 필요) |
| `queue` · `status` · `retry JOB_ID [--live]` | 게시 큐 / 운영 상태 / 재시도 (게시된 작업은 재게시 안 함) |
| `analytics sync` · `analytics report` | 성과 수집(+가중치 조정) / 보고서 `reports/` |
| `today [--live] [--ignore-window]` | 일일 전체 실행 (1~11단계) |
| `testpost --format TEXT\|IMAGE\|CAROUSEL\|VIDEO` | 형식 지정 실제 테스트 게시 (게시 플래그 필요, 하루 한도 무시) |
| `state restore\|save --dir .state` · `cleanup` · `dashboard` | 상태 입출력 / 오래된 공개 미디어 정리 / 대시보드 |

종료 코드: 0 정상(게시·대기·SKIP), 1 설정 오류, 2 게시 실패, 3 검수 보류(REVIEW_REQUIRED).

---

## 6. 운영 설정 현황 (2026-12-01 완료)

| 항목 | 값 |
|---|---|
| Meta 앱 | IssueFlow (개발 모드, Threads 앱 ID 3033525937047044, 리디렉션 `https://localhost:8765/callback`) |
| 게시 계정 | Threads **@issue.plow** (구 @lim_loni, Threads 테스터 수락). @fact.ssam 초대는 대기 중으로 남아 있음 (쓰지 않음) |
| GitHub Secrets | THREADS_ACCESS_TOKEN · THREADS_USER_ID · STATE_DB_KEY · THREADS_APP_ID · THREADS_APP_SECRET |
| GitHub Variables | THREADS_PUBLISH_ENABLED=true |
| GitHub Pages | gh-pages 브랜치 → https://logic-phantom.github.io/IssueFlow-/ |
| 정시 트리거 | Claude Cloud 예약 작업 07:00 KST (7장) + GitHub schedule 백업 |

`STATE_DB_KEY`는 로컬 `.env`와 GitHub Secret에만 있다. 잃어버리면 state 브랜치의 이력을 복원할 수 없으니 따로 보관해 둔다.
게시를 멈추려면 Variables의 `THREADS_PUBLISH_ENABLED`를 `false`로 바꾼다.

### 처음부터 다시 설정할 때의 순서

PC를 끄고도 돌려면 아래를 한 번만 하면 된다. 1~5를 마치기 전까지 Actions는 **dry-run(만들기만)** 으로 돈다.

1. **Meta 앱 만들기** — developers.facebook.com → 앱 만들기 → 사용 사례 "Threads API 액세스" → 권한 `threads_basic`, `threads_content_publish`, `threads_manage_insights` 추가. 리디렉션 URI에 `https://localhost:8765/callback` 등록.
2. **Threads Tester 등록** — 앱 역할 → Threads 테스터에 본인 Threads 계정 추가 → Threads 앱(웹) 설정 → 계정 → 웹사이트 권한 → 초대 수락. (개발 모드에서는 테스터 계정만 연결 가능, 다른 사람 계정은 App Review 필요)
3. **로컬에서 토큰 받기** — `.env`에 `THREADS_APP_ID`, `THREADS_APP_SECRET` 입력 → `python -m app.main auth` → 주소를 열어 승인 → 리디렉션된 주소 전체를 붙여넣기. 장기 토큰과 사용자 ID가 `.env`에 저장된다(화면에 출력 안 함).
4. **GitHub Secrets 등록** (저장소 Settings → Secrets and variables → Actions)
   - 필수: `THREADS_ACCESS_TOKEN`, `THREADS_USER_ID`, `STATE_DB_KEY`(아무 긴 무작위 문자열, 잃어버리면 이력 복원 불가)
   - 권장: `THREADS_APP_ID`, `THREADS_APP_SECRET`, `GEMINI_API_KEY`(무료, **없으면 트렌드 기반 새 주제를 만들 수 없고 시드만 씀**), `ECOS_API_KEY`(무료, 없으면 sample 키)
   - R2를 쓸 때만: `CLOUDFLARE_*` 5개 + Variable `ISSUEFLOW_MEDIA_HOST=cloudflare_r2`
5. **GitHub Pages 켜기** (이미지·영상 공개 URL용) — 첫 `daily` 실행이 `gh-pages` 브랜치를 만든 뒤 Settings → Pages → Source: Deploy from a branch → `gh-pages` / root. 주소: `https://logic-phantom.github.io/IssueFlow-/`. (Pages를 안 켜면 자동으로 TEXT 게시만 한다)
6. **테스트 게시** — Variables에 `THREADS_PUBLISH_ENABLED=true` → Actions → `daily` → Run workflow → mode `publish-now` → 요약의 `PUBLISHED <id> <permalink>`와 Threads 앱에서 실제 게시물 확인.
7. 그 뒤로는 매일 07:00 KST 예약 실행이 **자동 생성 → 검수 → 게시 → ID 확인**까지 한다. 끄려면 `THREADS_PUBLISH_ENABLED=false`.

### 7. 07:00 정시 트리거 — 설정됨 (2026-11-30)
Claude Cloud 예약 작업 **"IssueFlow 07:00 Threads 게시 트리거"** (`trig_01Xjbx7JPHoZYrx88hGUitQa`, cron `0 22 * * *` = 매일 07:00 KST, 실제 시작은 수 분 이내 지연 가능)가
아래 스크립트로 `daily`를 1회 dispatch 한다. 관리: https://claude.ai/code/routines/trig_01Xjbx7JPHoZYrx88hGUitQa
- 첫 실행: 2026-12-01 07:0x KST. 게시 플래그가 꺼져 있으면 dry-run으로 돈다. 클라우드에서의 실제 dispatch 권한은 이 첫 실행에서 확인된다 (NOT_TESTED, 같은 방식의 FactBokAI 트리거는 정상 동작 중).
- GitHub schedule(07:00·12:40·19:40)은 백업으로 그대로 둔다. 둘 다 돌아도 오늘 게시가 끝났으면 SKIP이라 2개 게시되지 않는다.

#### 정시 트리거 동작 방식
GitHub cron은 PC와 무관하게 돌지만 정각 혼잡으로 늦을 수 있다. 늦게 와도 07:00~23:00 안이면 그날 1개를 올리고, 12:40·19:40 슬롯이 백업이다.
정시를 맞추려면 정각에 깨어나는 예약 작업(예: Claude Cloud 예약 작업)이 다음을 실행하게 한다 (비밀값 불필요, gh 권한만):
```powershell
python scripts/dispatch_daily.py --repo Logic-Phantom/IssueFlow-
```
오늘 이미 게시됐거나 실행 중이면 아무것도 하지 않는다 (state 브랜치 `status.json`: 날짜·상태만 평문).

> 참고: 공개 저장소의 예약 워크플로는 저장소 활동이 60일 없으면 GitHub가 멈춘다. 매일 state 커밋이 생기므로 보통 문제없지만, 멈추면 Actions 탭에서 다시 켠다.

---

## 8. 디자인

| 레이아웃 | 느낌 | 팔레트 |
|---|---|---|
| cinematic_poster | 어두운 화면, 아래쪽 큰 제목, 가는 하단 선 | ink, graphite |
| editorial_magazine | 잡지: 상단 굵은 선·카테고리·호수, 명조 제목, 큰 페이지 번호 | paper, white |
| bold_typography | 화면을 채우는 큰 글자 | butter(노랑), ink, white |
| split_comparison | 가로 분할 선과 점 | white, ink, stone |
| newspaper | 이중 선 머리글, 날짜·면, 가운데 정렬 명조 | paper, stone |
| statistic_focus | 옅은 대형 번호, 큰 숫자 | white, ink, butter |
| documentary | 얇은 테두리, 기록 번호·날짜, 자막처럼 가운데 아래 | ink, graphite |
| minimal_infographic | 아주 옅은 점 격자, 원형 번호 | stone, white, paper |

색: 검정 `#151515` · 흰색 · 노랑 `#F4C542` · 회색 `#A0A0A0` + 종이색·돌색. 강조는 노란 형광펜(밝은 배경) 또는 노란 글자(어두운 배경).
카드 구성: 표지 → 문제(또는 장면) → 숫자(검증된 사실이 있을 때만, 출처·기준 시점 표기) → 두 시선 → 핵심 → 그래서 → 질문.

### 사연형 (`content.style: story`)

Threads API는 투표를 텍스트 글에만 허용한다([공식 문서](https://developers.facebook.com/docs/threads/create-posts/polls), 2027-01-01 다시 확인). **사진과 투표를 한 글에 같이 올릴 수 없어서** 둘 중 하나로 나간다.

| `poll.required` | 나가는 글 |
|---|---|
| `true` | 매일 글+투표. 대화를 글로 옮겨 넣는다. 사진 없음 |
| `false` (지금) | 글+투표와 대화 캡처 사진+글을 섞는다. 투표는 연속으로 나오지 않고 7일에 최대 3회 (`poll.day`) |

- 사진은 Pillow로 그린다(생성형 이미지 아님, 비용 0원). 휴대폰을 책상에 놓고 찍은 듯한 모양이고, 특정 앱의 로고나 이름은 넣지 않는다.
- 시드가 뽑히면 문장을 그대로 쓴다. Gemini가 있으면 새 사연 주제를 하루 4개 제안받아 시드와 점수로 겨룬다 (`story.gemini_ideas`).
- 시드 추가: `config/story_bank.yaml`. 대화 문장은 반드시 따옴표로 감싼다(`?`가 YAML 문법으로 읽힌다).
- 사진 글 미리 보기: `python -m app.main generate --format IMAGE` → `render` → `preview`

## 9. 콘텐츠 안전
- 사연형: 지어낸 대화임을 알리는 "각색한 이야기"가 사진과 투표 글 본문에 붙는다. 없으면 정책 검사에서 막힌다. 사진 속 대화도 같은 정책 검사를 받는다.
- 사연형의 편은 처지와 가치관으로 가른다. 성별·세대 같은 집단을 편으로 나누는 주제는 넣지 않는다.
- 집단(성별·세대·혼인 여부·계층) 자체를 공격하는 표현은 차단, 이슈에 대한 강한 비판은 허용.
- 숫자는 ECOS에서 받은 검증된 사실 문자열에 있는 것만. "가정·예를 들어" 문장의 숫자는 가정으로 허용.
- 자동 답글·자동 팔로우·좋아요 기능은 없다. 댓글·공유 강요 문구는 차단.
- 투표 선택지(`poll`)도 같은 정책 검사(집단 비하·출처 없는 숫자 등)를 받는다. 한쪽을 조롱하거나 유도하는 선택지는 쓰지 않는다.
- 투표 결과로 후속 글·답글을 자동 게시하지 않는다. 결과는 `insights` 실행 때 암호화 DB에만 저장하고, 마감 뒤 한 번 더 받아 확정(`final=1`)한다.
- 시드 추가: `config/topic_bank.yaml`에 항목 추가 (숫자 없이, `poll` 선택지 2~4개·각 UTF-8 25바이트 이하 = 한글 약 8자, 공백 1바이트). `scores.discussion`이 0.9 이상이어야 평소에 뽑힌다. 카테고리 추가: `config/categories.yaml`.

## 10. 테스트 (2026-12-01, Windows 11 · Ubuntu CI · Python 3.12)

`python -m pytest -q` → **115 passed** (실제 외부 API 호출 없음: 가짜 Threads Graph API·ECOS·Gemini). 실제 서비스 검증은 13장.

| # | 완료 기준 | 결과 |
|---|---|---|
| 1 | API 키 없이 오프라인 샘플 제작 | PASS (실제 폴더 dry-run도 PASS) |
| 2 | Gemini 무료 한도 초과 시 중단 | PASS (429 → 차단, 다른 모델 호출 0, 오프라인 계속) |
| 3 | 중복 주제 차단 | PASS |
| 4 | 통계 출처 누락 차단 | PASS |
| 5 | 이미지 텍스트 넘침 검사 | PASS |
| 6 | 카드뉴스 순서 검사 | PASS |
| 7 | 영상 코덱·규격 검사 | PASS (실제 ffmpeg 인코딩) |
| 8 | AI 활용 표시 검사 | PASS (캐러셀 부모만) |
| 9 | OAuth 인증 | PASS (실제) |
| 10 | Threads Tester 계정 연결 | PASS (@lim_loni) |
| 11~14 | TEXT·IMAGE·CAROUSEL·VIDEO 테스트 게시 | **4개 형식 모두 실제 PASS** |
| 15 | 실제 게시 ID 확인 | PASS (실제: 게시 후 조회로 ID·permalink 확인) |
| 16 | 게시 타임아웃 시 중복 방지 | PASS |
| 17 | API 오류 분류 | PASS |
| 18 | Token 만료 감지 | PASS |
| 19 | 무료 미디어 호스팅 한도 | PASS |
| 20 | Insights 수집 | PASS (실제: 게시물 3개·계정 지표 수집, profile views는 API 미지원으로 NULL) |
| 21 | GitHub Actions 실행 | PASS (`ci`·`daily`·`insights` 실제 실행) / 07:00 예약 실행은 12-02 첫 확인 |
| 22 | 상태 복원 | PASS (테스트 + 실제: 3번의 Actions 실행에 걸쳐 암호화 DB에 콘텐츠 3건·게시 기록·성과가 이어서 쌓임) |
| 23 | 전체 파이프라인 재시작 | PASS (07:00·12:40·19:40 3회 실행 → 게시 1회, 중단된 게시 재조정) |

실제 게시가 성공하지 않은 항목은 성공으로 기록하지 않았다.

## 11. GitHub Actions
- `ci` — 푸시마다 Ubuntu에서 전체 테스트.
- `daily` — 07:00·12:40·19:40 KST. mode: `today`(설정대로) · `dry-run` · `publish-now`(게시 시간 무시) · `test-post` + `format`(TEXT·IMAGE·CAROUSEL·VIDEO 지정 추가 게시, 하루 한도 무시 — 같은 콘텐츠 재게시는 여전히 차단). 로컬: `python -m app.main testpost --format TEXT`.
- `insights` — 09:10 KST 성과 수집·보고서·공개 미디어 정리.
- Variables: `THREADS_PUBLISH_ENABLED`(기본 false), `ISSUEFLOW_MEDIA_HOST`(기본 github_pages).

## 12. 참고한 기존 프로젝트
- **FactBokAI (Instagram)**: cron 지연 → 게시 허용 시간·재시도 슬롯·정시 dispatch, state 브랜치 rebase 재시도, Meta 컨테이너 상태 폴링, 캡션 기준 중복 확인, 승인된 재료만 게시, PASS/NOT_TESTED 보고 규칙.
- **StrangeRecords (YouTube)**: SQLite를 암호화해 state 브랜치에 보관, Gemini 429 즉시 중단, 검수 보류 종료 코드 3, 운영 요약.
코드는 공유하지 않는 독립 프로젝트다.

## 13. 작업 내역

### 2026-11-30 — 설계·구현·검증
- 원본 프롬프트(`쓰레드 자동화 프롬프트.md`)를 FactBokAI(Instagram)·StrangeRecords(YouTube) 운영 경험과 Threads 공식 문서(2026-11-30 확인)에 대조해 14개 항목을 바꿨다 (2장).
- 독립 프로젝트로 전체 구현: 주제 선정·ECOS 자료 조사·작성 엔진(A~G)·품질/정책 검사·디자인 8종·영상·Threads 게시 상태 머신·OAuth·미디어 호스팅·Insights·대시보드·CLI·GitHub Actions 3종.
- 디자인을 사용자 요청에 맞춰 "AI 포스터처럼 보이지 않는" 미니멀 에디토리얼로 조정 (그라데이션·글로우 없음, 형광펜 강조, 메타 라벨).
- 테스트 109개(로컬·CI), 실제 ECOS 조회, 크롬에서 대시보드 확인, GitHub 서버에서 daily dry-run 성공.
- 07:00 정시 트리거: Claude Cloud 예약 작업 생성 (7장).

### 2026-12-01 — 실제 연결·게시
| 시각(KST) | 작업 | 결과 |
|---|---|---|
| 09:2x | Meta 앱 **IssueFlow** 생성 (Threads API 이용 사례, 권한 3개, 리디렉션 URL, 연락처 dlacoaud96@gmail.com) | PASS |
| 09:3x | Threads 테스터 @lim_loni 추가·수락 → OAuth로 장기 토큰 발급 (`.env`, 만료 2027-01-30) | PASS |
| 09:33 | GitHub Secrets 5개 등록(값 비출력), Variables `THREADS_PUBLISH_ENABLED=true`, GitHub Pages 활성화 | PASS |
| 09:36 | `daily` publish-now → **CAROUSEL** "신혼집이 결혼의 입장권이 된 사회" (7장, 태그 결혼, 기준금리 ECOS 출처) — media `18094434011243560` | PASS ([게시물](https://www.threads.com/@lim_loni/post/DgYtJ68munX2S_zgE-TLrW_D6VblpVyBYhRLW00)) |
| 10:0x | `testpost` 명령·`test-post` 모드 추가 (형식 지정 테스트 게시) | 테스트 111 passed |
| 10:0x | `daily` test-post TEXT → **TEXT** "월급은 그대로인데 생활비만 오른다" (태그 경제) — media `17896751640615940` | PASS ([게시물](https://www.threads.com/@lim_loni/post/DgYwK8JFg6Up2p962eNxCl6CDRPMaAea7PQpkc0)) |
| 10:0x | `daily` test-post IMAGE → **IMAGE** "부모 지원을 받은 출발과 아닌 출발, 정말 같은 선일까" (1080×1350, 태그 빈부격차) — media `18145786354622454` | PASS ([게시물](https://www.threads.com/@lim_loni/post/DgYwaiokdmspD2cURV40TWZ4eAlvkA597PTpQg0)) |
| 10:1x | `insights` 수동 실행 → 게시물 3개 누적 스냅샷·계정 지표, 오류 0 (새 게시물이라 값은 0) / 보고서 "판단 보류" | PASS |
| 10:1x | state 브랜치 암호화 DB를 로컬에서 복호화해 확인: 콘텐츠 3건 PUBLISHED·media ID·성과 기록 일치, `status.json` = PUBLISHED | PASS |

**전수 테스트 결과 (2026-12-01)**
| 범위 | 결과 |
|---|---|
| 단위·통합 테스트 (`pytest`, 가짜 API) | 111 passed (Windows 로컬, Ubuntu CI) |
| 실제 Threads 게시 | CAROUSEL·TEXT·IMAGE PASS / VIDEO PASS (12-02) |
| 실제 게시 ID 확인·중복 방지 | 게시 후 조회로 ID·permalink 확인 PASS, 같은 날 추가 `today` 실행은 SKIP (설계상) |
| 실제 Insights | PASS (24h·72h 스냅샷은 시점 도래 후 확인) |
| GitHub Pages 공개 URL | PASS (카드 업로드 → Threads가 가져감) |
| 상태 이어 쓰기 (암호화 DB) | PASS (Actions 4회 실행) |
| 07:00 예약 실행·Claude Cloud 트리거 | NOT_TESTED — 2026-12-02 07:00 첫 실행 |
| 토큰 자동 갱신 | NOT_TESTED — 발급 7일 뒤 첫 갱신 |

**남은 확인 / 사람이 할 일**
- 12-02 07:00 첫 자동 게시 확인 (Actions `daily` 요약 또는 Threads @lim_loni).
- VIDEO 형식 실게시는 형식 비중(10%)에 따라 자동으로 돌아오거나, Actions → `daily` → `test-post` + `VIDEO`로 확인.
- App Secret이 대화 기록에 남아 있다. 필요하면 Meta 앱에서 시크릿을 재설정하고 `.env`·GitHub Secret `THREADS_APP_SECRET`을 함께 바꾼다.
- @fact.ssam 테스터 초대는 대기 중으로 남아 있다 (쓰지 않음).

### 2026-12-02 — 07:00 게시 누락 장애와 수정
| 시각(KST) | 내용 |
|---|---|
| 06:58 | GitHub 예약 실행이 **정각보다 일찍** 시작 → 콘텐츠 4 "데이트 비용, 누가 내느냐보다 중요한 것"을 만들고 07:00 전이라 `WAITING`(게시 대기)로 종료 (설계대로지만 결과적으로 누락) |
| 07:03 | Claude Cloud 정시 트리거 실행 → `dispatch_daily.py`가 쓰던 `gh run list`·`gh workflow run`이 내부적으로 **GitHub GraphQL**을 호출 → 클라우드 세션에서 403 → dispatch 안 됨 (`config_error`, 푸시 알림 발송). 지시문의 `\|\| python` 대체 실행으로 스크립트가 두 번 돌았음 (둘 다 실패라 영향 없음) |
| 08:41 | 수동 복구 1차 실패: 06:58 실행이 만든 카드 이미지 파일은 그 서버와 함께 사라졌는데 DB에는 렌더 완료로 남아 있어 업로드 단계에서 `FileNotFoundError` |
| 08:45 | 수정 3건 배포 후 복구 → **CAROUSEL 게시 PASS** — media `17951378139420338` ([게시물](https://www.threads.com/@issue.plow/post/DgbMRLilV0r1gceGUnVvHzwioaOCuoG9CgMTlE0)) |

수정 내용
1. `scripts/dispatch_daily.py`를 **REST API(`gh api`)만** 쓰도록 변경 (실행 목록 `actions/workflows/daily.yml/runs`, 시작 `.../dispatches`). 로컬에서 같은 스크립트로 실제 dispatch PASS.
2. `today --wait-window 45`: 예약 실행이 07:00 전 45분 안에 도착하면 **07:00까지 기다렸다가** 게시 (daily.yml 기본 모드에 적용).
3. 같은 날 콘텐츠를 이어서 처리할 때 결과 파일이 없으면 **같은 레이아웃으로 다시 렌더**. 업로드 중 파일 오류는 잡아서 `MEDIA` 실패로 기록.
4. 클라우드 트리거 지시문: 파이썬 경로를 한 번에 고르고 실패해도 재실행하지 않도록 수정.
5. 재발 방지 테스트 4개 (REST 전용 dispatch·이미 게시/진행 중 SKIP·조기 도착 대기·파일 없는 이어받기) → **115 passed**.

참고: 게시 계정의 Threads 사용자 이름이 @lim_loni → **@issue.plow**로 바뀌어 있다 (같은 user_id, 토큰 그대로 유효).

### 2026-12-02 — VIDEO 실제 테스트 게시
- `daily` test-post VIDEO (run 46774150056) → "결혼식은 하루인데 비용은 왜 몇 년치일까" 1080×1920 H.264/AAC 세로 영상 — media `18144724099744384` ([게시물](https://www.threads.com/@issue.plow/post/DgbNaWVJ0Y8oqtGpGsnFzF5sneyiab5lfbtkhI0)) **PASS**
- 확인: Threads API 조회 결과 `media_type=VIDEO`, Threads CDN mp4로 처리 완료. 최근 게시물 목록에 VIDEO·CAROUSEL_ALBUM×2·IMAGE·TEXT_POST 5개 모두 존재.
- 이로써 완료 기준 11~14(TEXT·IMAGE·CAROUSEL·VIDEO 테스트 게시) 모두 실제 PASS.

### 2026-12-04 — Threads 투표 첨부
- 공식 문서 확인: 투표(`poll_attachment`)는 **텍스트 전용 게시물에만**, 선택지 2~4개·각 1~25자, 추가 권한 없음. 결과는 게시물 조회 필드 `poll_attachment{…}`.
- 결정: 다음 날 결과 후속 글은 **만들지 않는다**. 결과는 투표한 사람이 Threads에서 실시간으로 보게 둔다 (사용자 요청). IssueFlow는 결과를 암호화 DB에만 기록한다.
- 구현
  - `config/settings.yaml` `poll` 항목(켜기·형식·선택지 수·글자 수·결과 수집), `app/content/poll.py`.
  - 시드 24개에 마지막 질문과 짝을 이루는 `poll` 선택지 추가 (숫자 없음). Gemini 프롬프트에 `poll` 필드 추가, 규칙 위반이면 버리고 투표 없이 게시.
  - 품질 검사 "투표 선택지"(TEXT일 때), 정책 검사 대상에 선택지 포함. 게시 페이로드에 `poll_attachment`(TEXT만, IMAGE·CAROUSEL·VIDEO에는 넣지 않음).
  - `insights` 성과 수집이 `poll_results`(DB 마이그레이션 2)에 득표율·총 투표 수·마감 시각 저장.
- 검증: `pytest` **126 passed** (투표 테스트 11개 추가). CLI dry-run에서 TEXT 페이로드에 `poll_attachment` 확인.
- 남은 확인: **실제 투표 게시 NOT_TESTED** — 다음 TEXT 형식 날(형식 비중 30%) 자동 게시 또는 Actions `daily` → `test-post` + `TEXT`로 확인. 실제 결과 조회 응답 형식도 그때 확인한다.

### 2026-12-04 — 투표일 / 카드형 날 구분
- 사용자 요청: 어떤 날은 투표, 어떤 날은 지금처럼 카드형. 투표는 논쟁이 붙을 만한 날에 쓴다.
- 규칙 (`config/settings.yaml` `poll.day`, `app/content/poll.py` `decide_poll_day`)
  - **토론 점수** = 토론성(시드·Gemini의 discussion)×0.6 + 대립 구도(두 입장 contrast)×0.2 + 편이 갈리는 전개(B 이중잣대·C 비교·G 선택)×0.2
  - 점수 ≥ 0.75이고, 쓸 수 있는 선택지가 있고, 전날이 투표일이 아니고(`min_gap_days: 2`), 최근 7일 투표일이 3회 미만이면 **투표일 → TEXT+투표**
  - 그 밖의 날은 **카드형**(IMAGE·CAROUSEL·VIDEO 비중대로). 투표일이 아닌 날은 선택지를 지워, 나중에 TEXT로 바뀌어도(호스팅 불가·렌더 실패) 투표가 붙지 않는다
  - `testpost --format TEXT`(지정 형식)는 투표도 함께 붙여 실제 확인에 쓴다
  - 위험 주제는 주제 선정 단계에서 이미 빠지므로(정책 감점) 투표일 후보가 되지 않는다
- 모의 실행(빈 DB, 오프라인, 30일): 22일 중 8일 투표일, 연속 없음, 7일 상한 작동. 판단 이유는 콘텐츠 notes에 남는다 (예: "투표일: 토론 점수 0.94 …", "토론 점수 0.48 < 0.75 → 카드형").
- 검증: `pytest` **134 passed** (투표일 테스트 8개 추가).

### 2026-12-04 — 사회 이슈 트렌드로 주제 만들기
- 사용자 요청: 정해 둔 주제만 돌리지 말고 사회 분열 이슈 트렌드를 읽어 만들 것, 단 기존 주제와 결이 비슷한 것으로.
- 트렌드 소스 검토: Google 트렌드 인기 검색어(RSS)는 연예·스포츠 위주라 제외. **Google 뉴스 RSS 검색**(무료, 키 없음)을 카테고리별 `trend_terms`(config/categories.yaml)로 조회.
- 흐름 (`app/research/trends.py`, `app/topics/selector.py`)
  1. 8개 카테고리 × 최근 3일 기사 제목 최대 30건. 연예(♥·열애·아이돌…)·정치 인물(정당·의원·장관…)·범죄 사건 기사, 연예·스포츠 매체 제외 (`trends.exclude_*`).
  2. 제목의 갈등 신호(`trends.division_words`) 수로 카테고리 열기 → 상위 2개 카테고리 제목 10건씩을 Gemini `trend_topics` 프롬프트에 넣어 주제 4개 생성. 기존 주제의 결(일상의 구조적 불공정·이중잣대·압박)을 예시로 주고, 특정 사건·인물·정당·기사 숫자 금지.
  3. 트렌드 주제도 같은 중복(최근 제목 유사도)·정책 감점을 받고, 통과하면 시드보다 먼저 고른다. 이후 작성·품질·정책 검사·투표일 판단은 기존과 같다.
  4. Gemini가 없거나 한도 초과면: 갈등 상위 카테고리에서 지금 뉴스에 나오는 키워드를 가진 시드에 interest +0.15. 트렌드 주제를 Gemini가 못 쓰면 시드 주제로 그날 게시를 이어 간다.
  5. 기사 제목은 발상 재료로만 쓰고 게시 본문에 인용하지 않는다. 같은 날 재실행은 DB에 저장한 트렌드를 다시 쓴다(실패 결과는 저장 안 함).
- 시드 고갈 수정: 시드 24개 < 최근 창 30이라 약 25일 뒤 `NoTopicAvailable`로 멈추던 문제 → 시드는 최근 20개(`topics.seed_reuse_window`) 안에서만 재사용 금지. 오프라인 60일 모의 실행 끝까지 PASS.
- 실제 확인: `python -m app.main topic` — 실제 RSS 수집 PASS (빈부격차 갈등 신호 11·직장 6 상위), Gemini 없이 빈부격차 시드가 트렌드 연관으로 선택됨.
- 검증: `pytest` **145 passed** (트렌드 테스트 10개 추가, 테스트는 가짜 RSS·가짜 Gemini만 사용).
- **BLOCKED (사람 작업)**: `GEMINI_API_KEY`가 GitHub Secrets·로컬 `.env` 모두 없음 → 트렌드에서 새 주제를 만드는 부분은 키를 넣어야 동작. Google AI Studio(aistudio.google.com)에서 무료 키 발급 → 저장소 Settings → Secrets → `GEMINI_API_KEY`. 결제 수단 연결 없는 무료 등급으로 둔다 (원칙 ① 무료 한도).
- 12-04 추가: `GEMINI_API_KEY`를 GitHub Secret에 등록 (기존 무료 키 재사용, 값 비출력). 로컬 실호출 확인 — 실제 뉴스(빈부격차 갈등 신호 11건) → Gemini 트렌드 주제 4개 → "노력으로 메울 수 없는 출발선의 차이, 어디까지 공정하다고 봐야 할까요?" 선택 → Gemini 본문 → 투표일(토론 점수 0.97, TEXT+투표) → 품질·정책 PASS. Gemini 본문이 "~습니다"체라 작성 프롬프트에 기존 시드와 같은 "~다"체 규칙 추가. Actions에서의 첫 실행은 12-05 07:00 (NOT_TESTED).

### 2026-12-07 — 투표 선택지 길이 오류로 게시 실패 (12-05·12-07) 와 수정
- 증상: `daily` 실행 2건(12-05 run 47520296184, 12-07 run 47707561165)이 `TEXT 컨테이너 생성 실패 (400) Poll Option Has Invalid Length`로 FAILED. 두 날 모두 그날 글이 올라가지 않음.
- 원인: Threads 문서의 "선택지 1~25자"는 **UTF-8 바이트** 기준인데 IssueFlow는 파이썬 글자 수로 검사했다. Gemini 선택지 "성실함이 여전히 가장 중요하다"는 16자지만 44바이트라 검사를 통과하고 API에서 거부됐다. 시드 24개 중 12개도 같은 이유로 실제로는 거부될 선택지였다.
- 확인: 실제 API에 **컨테이너만 생성(게시하지 않음)** 해 경계를 실측 — 영문 25자·한글 8자+영문 1자(25바이트) 통과, 26바이트·한글 9자(27바이트) 거부. **PASS**
- 수정
  - `app/content/poll.py` 길이 = UTF-8 바이트, 설정 `poll.option_max_bytes: 25` (기존 `option_max_chars` 대체). Gemini 프롬프트에 "한글 8자 이내" 명시. 넘는 선택지는 버리고 투표 없이 게시.
  - 시드 12개 선택지를 25바이트 이내로 수정.
  - 같은 날 이어서 처리할 때 예전 규칙으로 저장된 선택지는 버리고 진행 (검수 보류로 멈추지 않게).
  - 안전망: 투표를 붙인 컨테이너가 400 검증 오류면 투표를 떼고 **한 번만** 다시 생성 (400은 컨테이너가 안 만들어진 것이 확실해 중복 게시 위험 없음. 타임아웃 규칙과 별개). `publish_attempts`에 `poll_rejected` 기록.
  - 모의 Threads 서버도 실제와 같이 25바이트 초과 선택지를 400으로 거부.
- 검증: `pytest` **150 passed** (실패 선택지 재현·바이트 경계·API 거부 시 투표 없이 게시·실패한 날 이어서 게시 테스트 추가).
- 12-07 콘텐츠 10: 수동 실행(run 47718331196)에서 저장된 선택지(42·40바이트)를 버리고 투표 없이 게시 — media `18127151386942862` ([게시물](https://www.threads.com/@issue.plow/post/DgoEieoDr8y)) **PASS**

### 2026-12-13 — 비유형 제목이 품질 검사에 걸려 하루 종일 게시 누락 와 수정
- 증상: 12-13 `daily` 실행 3건(03:53 schedule run 49012724317 · 07:02 dispatch run 49031888513 · 11:17 schedule run 49055571086)이 모두 `오늘 실행` 단계에서 **종료 코드 3**(REVIEW_REQUIRED)으로 실패. 그날 글이 올라가지 않음.
- 원인
  1. 03:53 실행(12-12 19:40 schedule이 8시간 늦게 도착 → 12-13 날짜)에서 Gemini가 쓴 제목 "다 같이 달리고 있는데, 왜 나만 제자리일까"가 비유만으로 되어 있어 **제목-본문 2-gram 겹침 0.06 (최소 0.15)** 으로 품질 검사 FAIL. 정책 검사는 PASS.
  2. 같은 날 다음 실행은 "검수 보류 → 사람 확인 필요 (재생성하지 않음)"으로 바로 멈추게 되어 있어서, 품질 사유 하나로 07:02·11:17 실행까지 실패했다.
- 수정 (검사 기준은 그대로, 정책 위반은 지금처럼 사람 확인)
  - 작성 프롬프트에 "제목의 핵심 단어를 hook·problem·claim·core 중 두 곳 이상에 같은 표기로 다시 쓴다. 비유만으로 된 제목 금지" 규칙 추가.
  - `app/content/composer.py`: Gemini 초안이 **품질만** 떨어지면(정책은 통과) 실패 항목과 고칠 방향을 프롬프트에 붙여 같은 실행 안에서 다시 쓴다. 설정 `quality.rewrite_attempts: 2`. Gemini 실패·한도 초과면 원래 초안을 그대로 두고 검수 보류로 간다.
  - `app/pipeline/daily.py`: 오늘 콘텐츠가 **품질 사유로만** 보류돼 있으면 다음 실행에서 새 콘텐츠를 만든다. 설정 `quality.regenerate_per_day: 1`. 한도를 넘거나 정책 위반 보류면 지금처럼 종료 코드 3으로 사람 확인.
- 검증: `tests/test_rewrite.py` 5개 추가 — 품질 실패 → 피드백 담아 재작성 후 통과 / 재작성 횟수 한도 / 정책 위반은 재작성 안 함 / 품질 보류는 다음 실행에서 재생성(하루 1회) / 정책 보류는 계속 사람 확인. 로컬(macOS, Python 3.11) `pytest` 134 passed, 21 failed는 모두 한글 폰트 미설치(`FontMissing`)로 이번 수정과 무관 (CI는 `fonts-nanum` 설치).
- 12-13 수동 실행(run 49063612938, `e5368a7`): "오늘 콘텐츠 16이 품질 사유로만 보류 → 새 콘텐츠로 다시 만듦" → 새 주제 "거주지가 곧 삶의 격차가 되는 이유"(CAROUSEL) 품질·정책 PASS → media `18021631598967612` ([게시물](https://www.threads.com/@issue.plow/post/Dg39P5UDhaA)) **PASS**

### 2026-12-22 — Gemini 모델 교체 (`gemini-2.5-flash` → `gemini-3.8-flash`)
- 이유: `gemini-2.5-flash`는 2026-12-01부터 오류 없이 `gemini-3.5-flash-lite`로 넘어간다. 품질이 바뀌어도 알 수 없었다. `gemini-3.8-flash`는 무료 등급에서 입출력이 무료인 안정판이다. 근거: [모델 지원 종료](https://ai.google.dev/gemini-api/docs/deprecations)·[가격](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.8-flash)·[3.8 변경점](https://ai.google.dev/gemini-api/docs/whats-new-gemini-3.8) (2026-12-22 확인)
- 수정: `config/settings.yaml`(모델, 응답 대기 60 → 120초), `app/ai/gemini.py`
  - 폐지된 `temperature`를 보내지 않는다.
  - 응답의 생각(thought) 조각은 버리고, 나뉜 답변은 이어 붙인다. 답변이 비면 오류로 보고 오프라인 작성기로 넘어간다.
  - 응답의 `modelVersion`을 로그에 남기고, 설정과 다르면 경고한다.
- 한도: 공식 문서에 새 모델의 하루 무료 호출 수가 숫자로 나와 있지 않다. `max_calls_per_day: 15`는 그대로 두었고, 429를 받으면 지금처럼 그날은 오프라인으로 계속한다.
- 검증: `python -m pytest -q` **157 passed** (2개 추가, 가짜 응답). 실제 Gemini 호출은 **NOT_TESTED** (로컬 `.env`에 키 없음).
- 직접 할 일: [AI Studio 한도 화면](https://aistudio.google.com/rate-limit)에서 `gemini-3.8-flash`의 하루 한도가 15회보다 큰지 확인. 병합 뒤 첫 `daily` 로그에서 `Gemini 응답 모델`을 확인.

### 2026-12-23 — Gemini 무료 모델 차례로 부르기
- 이유: `gemini-3.8-flash`가 한도 초과나 오류면 바로 오프라인 작성기로 넘어갔다. 무료 모델이 더 있으므로 먼저 써 본다.
- 순서: `gemini-3.8-flash` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`(2027-05-07 종료 예정) → 오프라인 작성기. 세 모델 모두 무료 등급에서 입출력이 무료다. 근거: [가격](https://aistudio.google.com/docs/pricing)·[지원 종료](https://aistudio.google.com/docs/deprecations)·[한도](https://aistudio.google.com/docs/rate-limits)·[결제](https://aistudio.google.com/docs/billing) (2026-12-23 확인)
- 수정: `config/settings.yaml`의 `gemini.fallback_models`, `app/ai/gemini.py`
  - 429를 받은 모델만 그날 막는다. 모두 막히면 그날은 Gemini를 부르지 않는다.
  - 대체 모델 호출도 `max_calls_per_run`·`max_calls_per_day`에 함께 센다. 상한은 올리지 않았다.
  - `model_requested`·`model_actual`·`fallback_used`·`status`를 로그에 남긴다. 프롬프트와 키는 남기지 않는다.
- 키는 **결제를 연결하지 않은 무료 전용 Google Cloud 프로젝트**에서 만든다. 한도와 등급은 키가 아니라 프로젝트 단위이고, 결제를 연결하면 무료 등급에서 유료 등급으로 바뀐다. 코드는 결제 여부를 알 수 없다. `gemini-3.8-flash`의 유료 단가는 2027-01-01부터 두 배다(무료 등급에는 해당 없음).
- 바뀐 테스트: "429면 다른 모델을 부르지 않음"을 "설정에 적은 무료 모델만 한 번씩 부름"으로 바꿨다.
- 검증: `python -m pytest -q` **160 passed** (3개 추가, 가짜 응답). 실제 Gemini 호출은 **NOT_TESTED** (로컬에 키 없음).

### 2026-12-23 — 공통 실행 요약 JSON
- 이유: 자동화 네 곳(IssueFlow-, haru-discovery, FactBokAI, StrangeRecords)의 결과, 대체 모델 사용, 성과 수집 상태를 같은 형식으로 보기 위해서다.
- 수정: `app/run_summary.py`(신규), `app/main.py`, `app/analytics/collector.py`, `daily.yml` 아티팩트 경로. 형식은 [docs/RUN_SUMMARY_SCHEMA.md](docs/RUN_SUMMARY_SCHEMA.md).
  - `today`·`testpost`·`analytics sync`가 끝나면 `output/run-summary.json`과 로그 한 줄(`RUN_SUMMARY_JSON=`)을 남긴다. 종료 코드와 게시 동작은 그대로다.
  - 게시 글, 지표 수치, 오류 문구, 토큰은 넣지 않는다. 형식에 어긋나면 파일을 만들지 않는다.
  - 지표별 권한 거부(`PERMISSION`)도 수집 결과의 `errors`에 남긴다. 전에는 DB에만 있었다.
  - 모델 비교를 고쳤다. `gemini-3.8-flash` 대신 `gemini-3.8-flash-lite`가 답해도 같은 모델로 보던 문제다.
- 검증: `python -m pytest -q` **206 passed** (46개 추가). 실제 Actions 실행은 **NOT_TESTED**.

### 2026-12-28 — 편이 갈리는 논쟁 주제 + 매일 투표 필수
- 사용자 요청: 군대·결혼·남녀·세대처럼 읽자마자 편이 갈리는 주제로 바꾸고, 투표는 꼭 넣는다.
- 주제
  - `military`(군대와 병역) 카테고리 추가. 가중치: 군대·결혼·남녀·세대 15, 빈부격차·직장·가족 10, 경제·소비 5. 뉴스 트렌드 순위에도 가중치를 곱한다.
  - 논쟁형 시드 21개 추가 (여성 징병, 군 가산점, 군대와 출산, 신혼집은 누구 몫, 첫 데이트 비용, 여성 할당제, 명절 시댁·처가, 정년 연장, 노키즈존 등). 시드 45개 중 29개가 토론성 0.9 이상.
  - `topics.min_discussion: 0.9` — 이보다 낮은 주제는 다른 후보가 없을 때만 쓴다. 점수 비중은 discussion 0.25 → 0.35, evidence 0.15 → 0.05.
  - 프롬프트: 주제는 "어느 편인지 고르게 하는 질문"으로, 본문은 한쪽 편을 분명히 들고 양비론으로 끝내지 않게 했다. 반대편 논리도 가장 강한 형태로 싣는다.
- 투표: `poll.required: true` → 모든 글이 TEXT+투표. Threads가 투표를 텍스트 글에만 허용하므로 **카드뉴스·이미지·영상은 자동 게시되지 않는다** (`false`로 되돌리면 예전 방식).
  - Gemini 선택지가 규칙에 어긋나면 품질 검사 "투표 필수"에 걸려 다시 쓰고, 그래도 안 되면 `poll.default_options`를 붙인다. API가 거부하면 기본 선택지로 한 번 더 만들고, 그것도 거부되면 투표 없이 올리지 않고 `FAILED`로 남긴다.
- 정책 검사는 약하게 하지 않았다. 공격 대상은 제도·관행·이중잣대이고, 성별·병역·세대 비하 표현 10개(군무새·취집·연금충 등)를 차단어에 추가했다.
- 바뀐 테스트: 투표일/카드형 날 테스트는 `poll.required: false`에서 돌린다. 모든 시드를 검사하던 테스트가 앞 23개만 보던 것을 전체로 고쳤다.
- 숫자가 든 주제 후보는 주제 선정 단계에서 뺀다. 실제 호출에서 "50대 50"이 든 주제가 나왔는데, 그대로 쓰면 게시 전 정책 검사("출처 없는 수치")에 걸려 그날 게시가 멈춘다.
- 검증: `python -m pytest -q` **247 passed** (파일별로 나눠 실행). `python -m app.main today` dry-run **PASS** (실제 뉴스 수집).
- 실제 Gemini 호출 **PARTIAL** (로컬, 게시 안 함): `gemini-3.5-flash-lite`로 주제 4개 생성, 본문+투표 작성, 품질·정책 검사 PASS. `gemini-3.8-flash`는 503(혼잡)으로 확인하지 못했다. 한 번의 `today`에서 주제와 본문을 모두 Gemini로 쓰는 것은 못 봤다: 3.8의 503 재시도 2회 + 대체 모델 1회로 `max_calls_per_run: 3`을 다 써서 본문은 시드로 넘어갔다.
- 실제 투표 게시 **PASS** — 이 변경 전의 자동 게시에서 확인: 12-28 콘텐츠 32(선택지 4개) → media `18252761890313988` ([게시물](https://www.threads.com/@issue.plow/post/Dhd9vCNGy5e)), 직후 성과 수집에서 투표 1건 조회. 12-09~12-28 실행 기록에 선택지 거부 없음.

### 2026-12-28 — 혼잡한 Gemini 모델이 호출 한도를 다 쓰던 문제
- 증상: 12-23~12-27 UTC 실행 5번 중 4번이 Gemini 대신 시드로 글을 썼다. `gemini-3.8-flash`가 503이나 시간 초과면 두 번 부르고 대체 모델까지 불러, 주제 단계에서 `max_calls_per_run: 3`을 다 썼다.
- 수정: `app/ai/gemini.py` — 대체 모델이 남아 있으면 재시도 없이 바로 다음 모델로 가고, 실패한 모델은 같은 실행에서 다시 부르지 않는다. **한도는 올리지 않았다.** 다음 실행에서는 첫 모델부터 다시 시도한다.
- 함께 수정: Gemini가 갈리는 주제에도 토론성을 0.82~0.89로 매겨 0.9 기준에 모두 탈락했다. Gemini 주제의 기준을 `topics.min_discussion_gemini: 0.8`로 따로 둔다.
- 검증: `python -m pytest -q` **252 passed** (5개 추가, 파일별로 나눠 실행). 로컬 실제 호출 dry-run: 3.8이 두 번째 호출에서 503이었지만 주제 → 본문 → 투표를 3회 안에 Gemini로 완료, 품질·정책 검사 **PASS**.
- 모델 두 개가 동시에 혼잡하면 3회로는 본문까지 못 쓰고 시드로 나갔다 (12-28 로컬에서 1번 확인). → 사용자 결정으로 `max_calls_per_run`을 **3 → 5**로 올렸다. 하루 상한 15회와 무료 모델만 쓰는 규칙은 그대로다.
- 5회 검증: `python -m pytest -q` **253 passed** (1개 추가: 두 모델이 503이어도 주제·본문·수정까지 호출). 실제 호출에서 두 모델이 동시에 혼잡한 경우는 **NOT_TESTED**.

### 2026-12-29 — 폰트 설치가 느려 실행이 길어지던 문제
- 증상: 12-27 19:40 실행이 평소 50초 → 280초. HQ에 ‘실행 시간이 계속 늘고 있음’으로 올라왔다.
- 원인: 글 작성이 아니라 우분투 미러가 느려(48.5kB/s) `fonts-nanum` 10MB를 받는 데 213초가 걸렸다.
- 수정: `daily.yml` — 받은 `.deb`를 Actions 캐시에 보관하고, 있으면 미러에 접속하지 않는다. 보관본이 깨졌으면 예전처럼 미러에서 설치한다.
- 검증: 설치 스크립트를 가짜 명령으로 세 경우(첫 실행·보관본 있음·보관본 깨짐) 확인, `python -m pytest -q` **253 passed**. 실제 Actions 실행 **PASS** (12-29 dry-run 2회: 두 번째 실행은 캐시에서 설치했고 전체 45초).
- 오늘 자동 게시 **PASS**: 07:00:07에 `morning-dispatch`가 시작해 07:01:23에 투표 글을 올림([게시물](https://www.threads.com/@issue.plow/post/DhghsKHGnAH)).

### 2027-01-01 — 사연형으로 주제 변경 (대화 캡처 + 투표)
- 사용자 요청: 인스타에서 반응이 큰 대화 캡처형 게시물처럼, 사람들이 바로 편을 고르고 싶어지는 주제로 바꾼다. 올리는 곳은 그대로 Threads다.
- 추가: `config/story_bank.yaml`(분류 6개·시드 26개), `app/content/story.py`, `app/design/story.py`, 전개 유형 H, 프롬프트 `story_topics`·`write_story`.
- 바뀐 기본값: `content.style: story`, `poll.required: false`(사용자 결정). 투표 글과 대화 캡처 사진 글이 섞여 나간다. 투표는 이틀 연속 나오지 않고 7일에 최대 3회.
- 바뀐 테스트: 매일 투표 필수 테스트 8개는 `poll.required: true`를 직접 켜고 돌린다.
- 정책 검사는 약하게 하지 않았다. "지어낸 대화 표시" 검사를 더했고, 사진 속 대화도 검사 대상에 넣었다. 대화 속 숫자는 지금처럼 막고, 화면 장식인 시각만 뺐다.
- 사진을 못 올려 글로 바뀌면 사진에 있던 대화를 본문으로 옮기고, 중복 게시 확인용 지문도 함께 고친다.
- 폰트: Pretendard Regular·Bold를 `assets/fonts/`에 넣었다. macOS에서 폰트가 없어 실패하던 테스트 24개가 통과한다. **논설형 카드뉴스의 글꼴도 나눔고딕·맑은 고딕에서 Pretendard로 바뀐다.**
- 검증: `python -m pytest -q` **281 passed** (28개 추가, 파일별로 나눠 실행). 나흘 연속 `today` dry-run에서 투표 글 → 사진 글 → 투표 글 → 사진 글 순서로 **PASS**. 실제 Threads 게시와 실제 Gemini 호출은 **NOT_TESTED** (로컬에 키 없음).
