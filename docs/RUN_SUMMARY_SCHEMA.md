# 공통 실행 요약 스키마 v1

자동화가 한 번 끝날 때 JSON 1개를 남깁니다. `IssueFlow-`, `haru-discovery`, `FactBokAI`, `StrangeRecords`가 같은 형식과 같은 코드(`run_summary.py`)를 씁니다. 형식을 바꿀 때는 네 곳을 함께 바꿉니다.

## 필드

필드 10개가 모두 있어야 하고, 다른 필드는 넣지 않습니다.

| 필드 | 값 | 뜻 |
|---|---|---|
| `schema_version` | `1` | 모르는 버전이면 읽는 쪽은 "판단 불가"로 처리 |
| `repo` | 문자열 | 저장소 이름 |
| `workflow` | 문자열 | GitHub Actions 워크플로의 `name`. 로컬 실행은 기본 이름 |
| `run_at_kst` | `2026-12-23T07:00:00+09:00` | 요약을 만든 한국 시각 |
| `status` | `PASS` `PARTIAL` `FAIL` `BLOCKED` | 아래 표 |
| `model_requested` | 문자열 또는 `null` | 설정한 첫 Gemini 모델. 부르지 않았으면 `null` |
| `model_actual` | 문자열 또는 `null` | 응답의 `modelVersion`. 답을 못 받았으면 `null` |
| `fallback_used` | `true` `false` | 설정한 대체 모델로 넘어갔는지 |
| `analytics_status` | `ok` `api_disabled` `no_scope` `none` | 아래 표 |
| `error_code` | 영문·밑줄 40자 이하 또는 `null` | 원인 분류 이름. 오류 문구는 넣지 않음 |

| `status` | 뜻 |
|---|---|
| `PASS` | 할 일을 마침. 이미 게시해서 건너뛴 경우, 게시 시각 전이라 다음 실행에 넘긴 경우, 만들기만 한 경우도 포함 |
| `PARTIAL` | 일부만 됐거나 게시 여부가 확실하지 않음 |
| `FAIL` | 실행 실패 |
| `BLOCKED` | 검수 보류, 권한·토큰 문제처럼 사람이 봐야 풀림 |

| `analytics_status` | 뜻 |
|---|---|
| `ok` | 이번에 성과 지표를 읽음 |
| `api_disabled` | 프로젝트에서 분석 API가 꺼져 있음 |
| `no_scope` | 권한이나 토큰 때문에 읽지 못함. 자세한 분류는 `error_code` |
| `none` | 수집하지 않았거나, 권한이 아닌 이유로 값을 얻지 못함 |

`PASS`는 결과물까지 확인했다는 뜻이 아닙니다. `none`을 정상이나 0으로 읽으면 안 됩니다.

## 읽는 쪽에서 볼 것

- **폴백 발동:** `fallback_used == true`
- **조용한 모델 교체:** `fallback_used == false`인데 `model_requested`와 `model_actual`이 다름. `-001`, `-preview-09-2026` 같은 버전 꼬리표만 다르면 같은 모델입니다. `-lite`는 다른 모델입니다 (`model_replaced`).
- **성과 수집 이상:** `analytics_status`가 `api_disabled` 또는 `no_scope`

## 넣지 않는 것

비밀 값, 토큰, 프롬프트, 대본·게시 글, 리뷰, 조회 수 같은 지표 수치, 게시물·계정 ID, 개인 자료, 오류 원문. 허용한 필드와 값의 형식을 코드가 검사하고, 어긋나면 파일을 만들지 않습니다.

## 남는 곳

파일은 아래 위치에 생기고, 같은 내용이 실행 로그에 `RUN_SUMMARY_JSON=`으로 시작하는 한 줄로 찍힙니다. 한 실행에 줄이 여러 개면 마지막 줄이 최종입니다. 실행이 시작되기 전에 설치·복원 단계에서 멈추면 요약이 없을 수 있습니다.

| 저장소 | 파일 | 올리는 곳 |
|---|---|---|
| `IssueFlow-` | `output/run-summary.json` | `daily`의 `issueflow-<실행 ID>` 아티팩트. `insights`는 로그만 |
| `haru-discovery` | `output/run-summary.json` | `haru-<실행 ID>` 아티팩트 |
| `FactBokAI` | `work/run-summary.json` | `daily`의 `card-<실행 ID>` 아티팩트. `insights`는 로그만 |
| `StrangeRecords` | `output/ops/run-summary.json` | `ops-summary-<실행 ID>` 아티팩트 |

## 나중에 더할 수 있는 선택 필드 (제안, 아직 없음)

`run_id`, `scheduled_for_kst`, `duration_ms`, `artifact_present`, `artifact_updated_at_kst`. 더할 때는 v1을 읽는 쪽이 깨지지 않게 버전을 올리고 네 곳과 읽는 쪽을 함께 바꿉니다.
