# cronjob — 댓글 트래픽 CronJob

실사용자가 없는 플랫폼에 "운영할 데이터"를 만든다. 매일 03:00 KST (현재 24시간 주기, 계획은 2시간) **외부 미니 PC 의 로컬 LLM** 이 한국어 댓글 50개를 만들고, 이 Job 이 플랫폼 서버에 순차로 분류 요청을 보낸다.

- 설계·결정: `prjoect_Develop/first_step_plan.md` (3-2 회차 흐름, 3-5 라벨 규칙, 4장 결과 확인, 6장 구현 범위)
- 미니 PC 쪽(Ollama + Caddy): `llm/` — 이 Job 은 클라이언트일 뿐, 미니 PC 에 별도 서버는 없다 (6-0)
- **현재 1단계**: 프롬프트는 탐색 몫만. 2단계에서 피드백 API 재료(오답 변형·경계)와 중복·누수 검사 추가

## 흐름

```
CronJob 파드 (클러스터)
 1. GET  {LLM_URL}/api/version, /api/tags    실패 → 회차 건너뜀 (exit 1, status=skipped)
 2. POST {LLM_URL}/api/chat  1회 (50문장, JSON 스키마)   일시 오류면 재시도 1회
 3. 검사: 형식 · 300자 · 회차 안 중복 · 개수
 4. POST {API_URL}/api/v1/comments/predict  × 50 (순차, INTERVAL_SEC 간격)
    → 정답 입력은 하지 않음 — 전부 사람이 피드백 화면에서 검증 (결정 6, AUTO_LABEL=false)
 5. 종료 메시지 한 줄 JSON (/dev/termination-log + 표준 출력)
```

| 파일 | 역할 |
|---|---|
| `main.py` | 흐름 · 요약 · exit code |
| `config.py` | 환경변수 검사 (토큰은 repr·로그에 안 나옴) |
| `llm.py` | Ollama 호출, 재시도 판단(401·403·404 는 재시도 안 함), 토큰/초 측정 |
| `prompt.py` | 탐색 프롬프트 (회차마다 주제 5개 · 감정 10개 무작위) + 출력 JSON 스키마 |
| `checks.py` | LLM 출력 검사 |
| `send.py` | predict 순차 전송 (기본: 정답 입력 없음 — 결정 6) |
| `cronjob.yaml` | CronJob 명세 원본 (NFS `manifests/job/traffic.yaml`) |

## 환경변수

| 이름 | 기본값 | 설명 |
|---|---|---|
| `LLM_URL` | (필수) | `https://llm.studylink.click` |
| `LLM_TOKEN` | (필수) | Secret `mentor-llm` 의 `LLM_TOKEN` — 미니 PC `.env` 와 같은 값 |
| `LLM_MODEL` | (필수) | 예 `exaone3.5:2.4b` (결정 9 — PoC 후 확정) |
| `API_URL` | `http://mentor-api.mentor.svc.cluster.local:8000` | 클러스터 내부 주소 → Basic Auth 없음 |
| `BATCH_SIZE` | 50 | 회차당 댓글 수 (1~100) |
| `TOXIC_RATIO` | 0.5 | 생성 요청 중 부정 쪽 감정(1) 비율 (이름은 옛것) |
| `TEMPERATURE` | 0.9 | |
| `INTERVAL_SEC` | 1 | predict 요청 간격 |
| `LLM_TIMEOUT_SEC` / `LLM_RETRY_WAIT_SEC` | 600 / 10 | Caddy `read_timeout 10m` 과 맞춤 |
| `API_TIMEOUT_SEC` | 15 | |
| `AUTO_LABEL` | false | **false 유지** — 정답은 사람만 (결정 6). true 면 의도 = 판정 & 확신인 행에 자동 라벨 (첫 실행에서 오답 발생, 사용 안 함) |
| `FAIL_RATIO` | 0.2 | 전송·저장 실패 비율이 넘으면 exit 1 |
| `TERMINATION_LOG` | `/dev/termination-log` | |

## 종료 메시지 (예)

```json
{"ok":true,"status":"ok","job":"traffic-29012345","model":"exaone3.5:2.4b","ollama":"0.40.19",
 "prompt":{"mode":"explore","normal":25,"toxic":25,"topics":["게임","여행","책","날씨","육아"],
           "emotions":["기쁨","감사","설렘","안도감","응원","분노","불안","외로움","후회","지침"]},
 "llm":{"seconds":290.1,"load_sec":30.0,"prompt_tokens":900,"eval_tokens":2000,"tokens_per_sec":8.0,"done_reason":"stop","attempts":1,"errors":[]},
 "check":{"generated":50,"kept":49,"excluded":{"duplicate":1},"out_of_guide_len":2,"intent":{"0":25,"1":24}},
 "send":{"attempted":49,"sent_ok":49,"failed":{},"not_saved":0,"uncertain":6,"match_rate":0.816,"auto_labeled":0,
         "human_pending":49,"human_reasons":{"auto_label_off":49},"label_conflict":0,"label_failed":0,"avg_latency_ms":45.2}}
```

> **해석 주의 (2026-12-17, `prjoect_Develop/emotion_prompt_plan.md`)**: 생성 프롬프트의 `intent` 는 0 긍정 쪽 감정 / 1 부정 쪽 감정을 반반 **요청하기 위한 값**이다 (요약의 `normal`·`toxic` 은 이름만 옛것). `match_rate` 는 LLM 의도와 모델 판정의 일치율일 뿐 모델 정확도가 아니다. 긍정/부정 정답은 **사람이** 화면에서 입력한다 (`AUTO_LABEL=false`).

| status | exit | 의미 |
|---|---|---|
| `ok` | 0 | 정상 |
| `skipped` | 1 | LLM 확인·생성 실패 → 이 회차 트래픽 0건 (결정 5, `reason` 에 원인: `connect`·`timeout`·`http_401`·`http_403`·`model_missing`·`bad_json` …) |
| `failed` | 1 | 설정 오류(`config`), 보낼 댓글 없음, 전송·저장 실패 비율 초과 |

## 로컬 개발

```bash
cd cronjob
python -m venv .venv && .venv/Scripts/activate      # (리눅스: source .venv/bin/activate)
pip install -r requirements-dev.txt
pytest -q                                            # 가짜 LLM·가짜 플랫폼 — 실제 서버·토큰 불필요
```

실제 LLM 은 Caddy 가 클러스터 공인 IP 만 허용하므로 **로컬 PC 에서는 403** — 실제 연결 확인은 클러스터에서.

## 배포 (사람 — 순서대로)

1. 미니 PC: `LLM_MODEL` 모델 pull, 토큰 확인 (`first_step_poc.md`)
2. 최상위 인프라 디렉터리: Secret `mentor-llm` (키 `LLM_TOKEN`, 값 공란 규칙 — `infra_guide.md` 4-4) 적용
3. 이미지: `docker build -t suhannugul/mentor:cronjob_v3 . && docker push suhannugul/mentor:cronjob_v3`
4. `cronjob.yaml` → NFS `/home/suhan/manifests/job/traffic.yaml` → 매니페스트 관리 화면에서 apply (**`suspend: true` 상태**)
5. 수동 1회: `kubectl -n mentor create job traffic-manual-1 --from=cronjob/traffic` → 종료 메시지 확인
6. 정상이면 `suspend: false` 로 바꿔 apply → 매일 03:00 KST 실행

되돌리기: `suspend: true` 로 apply (기록 유지) 또는 CronJob 삭제. 이미 저장된 댓글은 DB 에 남는다.
