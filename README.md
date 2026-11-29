# ai-skills-collector

공개된 AI 스킬·플러그인·코드를 매주 찾아서 후보 목록(CSV)으로 쌓는 수집기입니다.

## 무엇을 하나

매주 월요일 오전 9시(한국 시간)에 자동으로 실행됩니다.

- `anthropics`, `openai` 조직의 공개 저장소를 확인해 새 항목을 "후보"로 추가합니다.
- 커뮤니티 목록 2곳을 순찰하고, 거르는 기준을 통과한 것만 후보로 추가합니다.
- 이미 있는 항목은 지우거나 덮어쓰지 않고, 확인일·별 수·최근 변경일만 갱신합니다.
- 결과 요약을 `collection-runs/날짜-weekly.md`에 남깁니다.

설치, 삭제, 적용은 하지 않습니다.

## 폴더

| 위치 | 내용 |
|---|---|
| `collector/collect.py` | 수집 스크립트 (파이썬 기본 기능만 사용) |
| `collector/sources.json` | 순찰 대상과 거르는 기준 |
| `catalog/*.csv` | 쌓인 후보 목록 |
| `collection-runs/` | 주간 수집 요약 |
| `.github/workflows/weekly-collect.yml` | 자동 실행 설정 |

## 거르는 기준 (커뮤니티 항목)

라이선스 명시, 최근 180일 내 업데이트, 별 500개 이상, 스킬·플러그인 형태일 것.

## 직접 실행해 보기

GitHub의 Actions 탭에서 `weekly-collect`를 고른 뒤 Run workflow를 누릅니다.

## 주의

이 저장소는 공개입니다. 비밀번호, API 키, `.env` 파일을 올리지 마세요.
