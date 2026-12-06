# first_step 계획 — 댓글 트래픽 생성 CronJob

> 요구: `first_step.md` — 2시간마다 댓글 50개를 플랫폼 서버에 POST 해서 실사용자 0명인 플랫폼에 "운영할 데이터"를 만든다.
> 질문 1) 댓글은 어떻게 만드나 (LLM 권장, **비용 0**) 2) 결과는 어떻게 확인하나 (매번 수동?) 3) 그 외 병목
> 상태: **계획 승인 (2026-12-03)** → PoC 계획 `first_step_poc.md` + compose 파일 `llm/` (compose.yaml · Caddyfile · env.example). PoC 결과로 결정 9(모델) 확정 후 생성·트래픽 CronJob 구현

---

## 1. 결론 요약

| 질문 | 제안 |
|---|---|
| 댓글 생성 | CronJob 안에서 LLM 을 부르지 **않는다**. **클러스터 밖에서 LLM 으로 댓글 풀(pool)을 1회 미리 만들어** (도구는 3-3, 결정 4) NFS 에 두고, CronJob 은 풀에서 50개를 꺼내 보내기만 한다 → 비용 0, 클러스터 자원 추가 0, 외부 의존 0 |
| 결과 확인 | 수동 확인 없음. ① Job 종료 메시지에 실행 요약 JSON (기존 dataset Job 과 같은 방식 → 플랫폼 화면이 읽음) ② 이미 있는 Prometheus 메트릭·Grafana MySQL 패널로 추이 확인 |
| 가장 큰 병목 | **정답(true_label) 이 안 쌓인다.** 재학습은 `true_label IS NOT NULL` 행만 쓰는데, 하루 600건을 사람이 라벨링할 수 없음 → 사이클이 "분류"에서 멈춤 (5장 B1) |

---

## 2. 호출 대상 (확인함)

| 항목 | 값 | 근거 |
|---|---|---|
| API | `POST /api/v1/comments/predict` body `{"text": "..."}` | `server/app/api/comments.py:28` |
| 동작 | 모델 추론 → `comment_feedback` 에 INSERT (`true_label = NULL`) → 결과에 `id`·`label`·`toxic_proba`·`uncertain`·`saved` 반환 | 같은 파일 |
| 입력 제한 | 공백 불가, **300자 이하** | `server/app/comments/service.py:22` |
| 정답 입력 | `POST /api/v1/feedback/{id}/label` body `{"true_label": 0\|1}` (한 번만, 두 번째는 409) | `server/app/api/feedback.py:39` |
| 호출 주소 | **클러스터 내부** `http://mentor-api.mentor.svc.cluster.local:8000` | Service `mentor-api` (ClusterIP 8000) |

- 공인 도메인(`mlops.studylink.click`)으로 보내지 않는다 → Ingress Basic Auth 를 거치지 않으므로 **비밀번호를 CronJob 에 넣을 필요가 없다**. 외부망 왕복·인증서도 불필요

---

## 3. 질문 1 — 댓글 생성 (비용 0)

### 3-1. 방안 비교

| 방안 | 비용 | 장점 | 단점 |
|---|---|---|---|
| A. 템플릿 조합 (seed 문장 단어 치환) | 0 | 단순, 의존 없음 | 다양성 낮음. seed 와 거의 같은 문장 → 모델이 이미 잘 맞힘 → **재학습에 새 정보가 없음** |
| B. 클러스터에 Ollama 파드 + CronJob 이 매번 생성 | 0 | 매번 새로운 문장 | CPU 추론용 메모리 2~4GB 상시 점유(공용 클러스터), 이미지 수 GB, 생성 실패가 곧 트래픽 실패 |
| C. 무료 티어 API (Gemini 등) | 0 (한도 내) | 품질 좋음 | API 키 관리, 한도·약관 변경 위험, 입력이 외부로 나감. "비용 0" 이 보장되지 않음 |
| **D. 풀 미리 생성 (권장)** | 0 | 품질은 LLM, 운영은 단순. CronJob 이 가볍고 결정적 | 풀이 떨어지면 다시 생성 (수동 1회, 몇 주 주기) |

### 3-2. D안 구성

```
[1회, 클러스터 밖]  풀 생성 도구 (3-3 에서 선택 — 결정 4)
            └─ pool.csv  (intended_label,category,text) → 정리 스크립트 ─▶ NFS /home/suhan/csv/traffic/pool.csv
[클러스터]  CronJob 2시간마다 → pool.csv 에서 이번 회차 50행 → predict POST → (선택) label POST
```

- 풀 크기: 50 × 12회/일 = 600건/일 → **5,000행 ≈ 8일, 10,000행 ≈ 17일**
- 회차별 선택은 **상태 없이** 계산: `회차 = (현재시각 KST 기준 2시간 단위 번호)`, `start = 회차 × 50 mod 풀크기` → 같은 회차가 재실행돼도 같은 50행 (중복 저장 방지에 유리), NFS 에 "사용한 위치" 파일 불필요
- 생성 프롬프트에 **분포를 지정**: 정상/주의 비율(seed 는 208:250), 카테고리(일상·질문·칭찬 / 욕설·비하·조롱 / **애매한 것**: 비꼬기, 초성·띄어쓰기 변형 욕, 부정적이지만 정당한 비판). 애매한 것이 있어야 `uncertain`(0.4~0.6) 구간이 생기고 재학습할 거리가 생김
- 생성 후 정리: 300자 초과·빈 줄·seed/eval 과 같은 문장 제거 (**eval.csv 와 겹치면 평가 누수** — train.md R1 과 같은 문제)

### 3-3. 풀을 무엇으로 만드나 (결정 4)

**현재 PC 에 로컬 LLM 은 없다** (확인: Ollama 미설치). 아래는 새로 준비해야 하는 선택지다.
PC 사양 (확인): i5-1240P, RAM 16GB, 내장 그래픽(Iris Xe) — **GPU 가속 없이 CPU 추론**.

| 도구 | 비용 | 준비 | 시간 (5,000행 기준, 추정) | 비고 |
|---|---|---|---|---|
| 가. 무료 웹 채팅 (ChatGPT·Claude·Gemini 무료 플랜)에 프롬프트를 넣고 결과를 복사 | 0 | 없음 | 요청 1회 100~200행 → 25~50회 복사, 1~2시간 | 품질 가장 좋음. 사람이 직접 반복. 일일 사용 한도 있음 |
| 나. PC 에 Ollama 설치 + 소형 모델(3B 내외, 약 2GB) | 0 | 설치·모델 다운로드 | CPU 추론 초당 수~10토큰 → **수 시간** (밤새 실행) | 자동화 가능(스크립트). 소형 모델이라 한국어 품질·라벨 정확도가 낮을 수 있음 → 샘플 품질 확인 필요 |
| 다. 무료 API 티어 | 0 (한도 내) | API 키 발급 | 짧음 | 3-1 C 와 같은 단점 (키 관리, 한도·약관 변경, 입력 외부 전송) |

| 라. **이 작업 세션의 Claude 가 직접 작성** | 0 (추가 비용 없음) | 없음 | 배치 단위(500행씩)로 작성 → 검사 스크립트로 확인 | 가 와 같은 품질, 복사 작업 없음. 생성 기준(4절 분포)을 지키는지 스크립트로 검증 |

- 풀은 **몇 주에 한 번** 만들면 되는 작업이라 자동화 이득이 작다 → **라** 를 제안 (가 와 같지만 사람 손이 안 감). 생성 기준·검사 스크립트는 레포에 남겨 재현 가능하게
- **나** 를 고르면 먼저 30행 정도 생성해 품질과 속도를 확인한 뒤 진행

### 3-4. 풀 CSV 검토 — 몇 개가 필요한가 (2026-12-03)

**확인한 사실**

| 항목 | 값 | 근거 |
|---|---|---|
| seed.csv | 458행 (0 정상 208 / 1 주의 250), 평균 18자, 최대 32자 | 직접 집계 |
| eval.csv | 92행, 평균 18.5자, 최대 28자 | 직접 집계 |
| "주의(1)" 의 의미 | 욕설이 아니라 **무례·비꼼·공격적 지적** 수준 ("논점 파악이 안 되시나요?", "대화가 되질 않네요") | seed 샘플 |
| 모델 | TF-IDF **문자 3~6gram** + 로지스틱 회귀 | `model/train.py:36-49` |
| 소비 속도 | 50 × 12회/일 = **600행/일** | 요구사항 |

**개수별 비교**

| 풀 크기 | 고유 문장으로 버티는 기간 | 비고 |
|---|---|---|
| 1,000 | 1.7일 | 트래픽 목적만이면 순환해도 충분 |
| 3,000 | 5일 | |
| **5,000** | **8.3일** | |
| 10,000 | 16.7일 | 짧은 댓글 1만 개를 서로 다르게 만들기 어려움 (아래 2번) |

**"5,000개면 충분한가" — 목적별로 답이 다르다**

1. **트래픽(운영 데이터) 목적이면 충분하다.** 다 쓰면 처음부터 다시 돌면 된다(계획 3-2의 mod 순환). 같은 문장이 다시 들어와도 학습 Job 이 `text` 기준 중복 제거를 하므로(train.md R3) 학습이 망가지지 않는다. 오히려 **같은 문장을 모델 교체 전후로 다시 보내면 "재학습 후 판정이 바뀌었는지"가 보인다** → 발표 소재.
2. **양보다 다양성이 문제다.** 평균 18자짜리 짧은 댓글은 LLM 이 많이 만들수록 비슷한 문장(어미만 다른 것)이 늘어난다. 문자 n-gram 모델에는 어미만 다른 문장이 거의 같은 데이터다. 5,000개를 만들면 정리 후 실제로 쓸 만한 건 더 적을 것으로 예상(미확인 — 생성 후 측정).
3. **재학습 관점에서는 오히려 많을 수 있다.** 결정 2(자동 라벨)로 8일이면 합성 라벨 행이 약 5,000개 → seed(학습 366행)의 10배 이상. 모델이 seed 가 아니라 **LLM 문체를 학습**하게 되고, seed 기반 eval.csv 점수가 떨어질 수 있다(5장 B4). 학습 데이터 구성에서 합성 행 비율을 조절할 필요가 생길 수 있음 — 이번 범위 밖, 기록만.
4. **"주의" 에 물음표·"~나요?" 어미가 많다** (seed). 문자 n-gram 모델은 이런 어미 자체를 유해 신호로 배울 수 있다 → 풀에 **"~나요?" 로 끝나는 정상 질문**, **공손한 어미의 비꼼** 같은 경계 문장을 일부러 넣어야 재학습할 거리가 생긴다.

**제안: 한 번에 5,000개가 아니라 버전으로 나눠 만든다**

| 단계 | 내용 |
|---|---|
| pool-v1 | **3,000행** (5일분). 아래 분포로 생성 → 검사 통과분만 |
| 관찰 | 며칠 돌린 뒤 회차 요약(의도 라벨 일치율, uncertain 비율)·카테고리별 오답을 본다 |
| pool-v2 | 모델이 틀리는 카테고리 위주로 추가 (데이터를 보고 다음 데이터를 정함 = MLOps 사이클 이야기) |

- 한 번에 5,000개도 가능하다. 운영 기간이 1~2주로 정해져 있고 관찰 후 추가할 시간이 없다면 5,000 이 낫다 → **결정 5**

**분포 (제안)**

| 그룹 | 비율 | 카테고리 예 | 의도 라벨 |
|---|---|---|---|
| 정상 | 45% | 일상·인사, 감사·칭찬, 질문, 정보 공유, 가벼운 의견, 사용 후기 | 0 |
| 주의 | 40% | 비꼼, 무례한 지적, 인신공격성 표현, 깔보는 말투, 조롱, 공격적 반문 (seed 수준 — 심한 욕설·혐오 표현·실존 인물 언급 제외) | 1 |
| 경계 | 15% | 정중한 비판(0), "~나요?" 정상 질문(0), 부정어가 있는 정상 문장(0), 공손한 어미의 비꼼(1), 칭찬처럼 보이는 조롱(1) | 0 또는 1 — 모델이 헷갈릴 가능성이 높아 **uncertain → 사람 라벨** 대상이 되기 쉬움 |

- 길이: seed 에 맞춰 **8~40자** 위주 (API 상한 300자보다 훨씬 짧게)
- 형식: `id,label,category,text` (`id` = `p1-00001` 처럼 버전 포함, 순서 고정 → 회차 계산이 안정적)

**검사 (스크립트, 레포에 남김)**

| 검사 | 기준 |
|---|---|
| 형식 | 헤더, label ∈ {0,1}, category 가 정해진 목록 안, 빈 문장 없음 |
| 길이 | 5~60자 (벗어나면 제외) |
| 중복 | 완전 중복 + 공백·문장부호 제거 후 중복 제외 |
| 누수 | **seed.csv·eval.csv 와 같은 문장 제외** (eval 과 겹치면 평가가 부풀려짐) |
| 유사 문장 | 문자 3gram 유사도 0.8 이상 쌍의 비율 보고 (제외는 하지 않고 수치로 판단) |
| 분포 | 라벨·카테고리별 개수, 길이 분포 보고 |
| 품질 | 사람이 무작위 100행을 보고 의도 라벨이 맞는지 확인 (자동 라벨의 정확도 = 학습 데이터 품질) |

### 3-5. 재검토 — CronJob 이 매번 LLM 으로 50개를 생성하면? (2026-12-03)

전제 변경: **CronJob 은 기간 제한 없이 계속 운영** (사용자 확인). → 고정 풀은 결국 순환하거나 사람이 주기적으로 보충해야 함 (운영 부담).

**확인한 사실 / 미확인**

| 항목 | 상태 |
|---|---|
| 로컬 LLM | **없음** — PC·클러스터 모두 미설치. 어느 방안이든 새로 도입 |
| 클러스터 | 워커 2대, 각 6 CPU / 9.4 GiB (`k8sapimd/job_plan.md:34` 기록 시점). **현재 남은 자원은 미확인** (`kubectl describe nodes` 로 확인 필요) |
| GPU | 없음 → CPU 추론 |
| 소형 한국어 모델의 CPU 속도·품질 | **미확인** — 1.5B~3B, 4bit 양자화 기준 메모리 약 1~2.5GB, 속도 초당 수~십여 토큰으로 추정. 측정 필요 |

**방식 비교**

| | P. 고정 풀 (기존 계획) | L1. CronJob 안에서 매번 생성 (제안하신 방식) | **L2. 생성 CronJob + 트래픽 CronJob 분리 (제안)** |
|---|---|---|---|
| 구조 | 2시간마다 풀에서 50개 → POST | 2시간마다 파드 안에서 모델 로드 → 50개 생성 → POST → 종료 | 매일 밤 생성 Job 이 다음 날분(600+여유) 생성 → NFS 풀에 추가 / 트래픽 CronJob 은 기존 계획 그대로 풀에서 50개 |
| 상시 자원 | 없음 | 없음 (Job 이라 끝나면 반환 — Ollama Deployment 상시 운영보다 훨씬 나음) | 없음 |
| 실행당 자원 | cpu 100m / 64Mi, 1분 | cpu 2~3 / 2~3Gi, **수 분** (추정) × 하루 12회 | 생성: cpu 2~3 / 2~3Gi, 하루 1회 **새벽** 약 1시간 (추정) / 트래픽: P 와 같음 |
| 사람 작업 | 풀 보충 (1~2주마다) 또는 순환 허용 | 없음 | 없음 |
| LLM 장애 시 | 해당 없음 | **그 회차 트래픽 0건** | 트래픽은 남은 풀로 계속 (풀이 비면 순환) → 장애가 트래픽으로 번지지 않음 |
| 품질 검사 | 생성 시 한 번, 사람 검수 가능 | 회차당 50개라 중복·이전 회차와의 반복 검사가 어려움 | 하루 분량을 모아 중복·누수·형식 검사 후 통과분만 풀에 추가 |
| 관리 포인트 | 적음 | 모델 파일(NFS)·LLM 이미지·프롬프트 | L1 과 같음 + CronJob 1개 더 |

- L1 도 **가능하다**. 다만 "트래픽을 보내는 일"과 "문장을 만드는 일"이 묶여 있어, 무겁고 실패하기 쉬운 쪽(LLM)이 가벼운 쪽(트래픽)을 멈추게 한다. L2 는 둘을 풀(버퍼)로 분리해 이 문제를 없애고, 무거운 작업을 클러스터가 한가한 시간에 한 번만 돌린다
- L2 는 기존 계획(P)의 트래픽 CronJob 을 그대로 쓰고 생성 쪽만 붙이는 구조라 **단계적으로 만들 수 있다**: ① P + 초기 풀(3-3 라) 로 먼저 운영 시작 → ② 생성 Job PoC → ③ 생성 CronJob 추가

**LLM 자동 생성에서 새로 생기는 문제 — 라벨 품질 (결정 2 재검토 필요)**

소형 모델은 "주의 댓글을 만들어"라고 해도 정상 문장을 내거나 반대로 할 수 있다. 사람이 매번 검수하지 않으므로 **의도 라벨 자동 입력(결정 2)이 틀린 라벨을 학습 데이터에 계속 넣는다.**

| 경우 | 의미 | 처리 (제안) |
|---|---|---|
| 의도 = 모델 판정, uncertain 아님 | 모델이 이미 맞힘 | 자동 라벨 (학습 효과는 작지만 데이터 유지) |
| uncertain (0.4~0.6) | 모델이 헷갈림 | 사람 (기존 결정 2) |
| **의도 ≠ 모델 판정 (확신 있게 다름)** | 모델이 틀렸거나 **생성기가 틀렸거나** | **사람** — 자동 라벨 금지. 재학습에 가장 가치 있는 데이터이자 가장 위험한 데이터 |

- 이렇게 하면 사람 작업이 늘어난다 (회차당 불일치 건수만큼, 미확인 — PoC 에서 측정). 이 규칙은 P 방식에도 똑같이 적용하는 게 맞다

**L3. LLM 을 클러스터 밖 별도 PC 에서 돌리는 경우 (사용자 질문, 2026-12-03)**

| 항목 | 내용 |
|---|---|
| 장점 | 공용 클러스터 자원 사용 0. 그 PC 에 GPU 가 있으면 더 큰 모델·빠른 생성 → 라벨 품질 문제 완화 |
| 구조 (제안) | PC 는 **모델 서버 역할만** (Ollama API). 일정·생성 로직·검사·풀 기록은 클러스터의 생성 CronJob 이 담당 (L2 구조 유지) |
| 클러스터에서 부르는 주소 | selector 없는 Service + EndpointSlice 로 PC IP 를 등록 → 파드는 `http://llm.mentor.svc.cluster.local:11434` 로 호출. PC IP 가 바뀌어도 매니페스트 한 곳만 수정 (외부 DB 연결과 같은 방식 — 선언형으로 관리) |
| PC 가 꺼졌을 때 | 그날 생성 Job 만 실패 (화면·메트릭에 Failed 로 보임). 트래픽은 풀 버퍼로 계속 → **L2 분리가 더 중요해짐**. L1(매 회차 생성)과 묶으면 PC 가 꺼지는 순간 트래픽이 멈춤 |
| 보안 | Ollama API 는 **인증이 없다**. 기본은 127.0.0.1 만 열림 → 외부에서 받으려면 `OLLAMA_HOST=0.0.0.0` + **PC 방화벽에서 클러스터 노드 IP 만 허용**. 공인 인터넷·Ingress 로 노출 금지 |
| 운영 부담 | PC 는 쿠버네티스 밖이라 매니페스트로 관리되지 않음 → 설치 절차·Ollama 버전·모델 태그를 문서(스크립트)로 고정. 24시간 켜짐(절전 해제), IP 고정(공유기 DHCP 예약) 필요 |
| 다른 방향 (비추천) | PC 의 작업 스케줄러가 직접 생성 → NFS 업로드 또는 API 호출: 일정·로직이 클러스터 밖으로 흩어지고, PC 가 NFS 쓰기 권한이나 플랫폼 비밀번호를 가져야 함 |

**L3 전 확인할 것 (미확인)**: 그 PC 의 사양(GPU·RAM), 위치(클러스터와 같은 내부망 192.168.2.0/24 인지, VPN 인지), 24시간 켜둘 수 있는지, 클러스터 노드 → PC 포트 접근 가능 여부

**결정 전 확인할 것 (PoC)**

1. 클러스터 남은 자원 — `kubectl describe nodes` 의 Allocated resources (사람 실행 또는 승인 시 Claude 실행)
2. 소형 한국어 모델 1~2개로 50문장 생성: 걸린 시간, 메모리, 형식 준수율, **의도 라벨 정확도**(사람이 50개 확인) — PC 에 Ollama 설치 필요 (사용자 승인)
3. 결과로 L1/L2 의 실행당 자원·시간 추정치를 실제 값으로 바꾼 뒤 결정

### 3-6. 외부 미니 PC LLM 설계 (사용자 요구, 2026-12-03)

> 요구: 미니 PC(**Firebat, Intel N150**)에 로컬 LLM 을 **Docker 컨테이너**로 띄워 현 k8s 클러스터가 쓰는 LLM 으로 사용. 여유 메모리 약 6.9GB, **LLM 에 4GB 이상** 투자 가능, 다른 큰 프로세스 없음.
> → 결정 8 은 **외부 PC** 로 정해진 것으로 보고, 구조는 3-5 L2 + L3 (생성 CronJob 이 미니 PC 를 호출, 트래픽 CronJob 은 풀만 사용)

#### 3-6-1. 하드웨어 전제

| 항목 | 값 | 상태 |
|---|---|---|
| CPU | Intel N150 — 4코어 4스레드, 최대 3.6GHz, AVX2 지원 (AVX-512 없음) | 제품 사양 (공개 정보) |
| GPU | 내장 Intel UHD — **Ollama 의 GPU 가속 대상 아님** → CPU 추론 | 제품 사양 |
| 메모리 | 여유 약 6.9GB, LLM 에 4GB+ | 사용자 제공 |
| 메모리 대역폭 | 단일 채널 → CPU 추론 속도의 실제 병목 (생성 속도 ≈ 대역폭 ÷ 모델 크기) | 사양상 추정 |
| OS | **Ubuntu** | 사용자 확인 (2026-12-03) |
| 네트워크 | **클러스터와 다른 외부 네트워크, 공인 IP 로 통신** | 사용자 결정 (2026-12-03) → 3-6-7 |

- Windows 에서 Docker Desktop 을 쓰면 WSL2 VM 이 메모리를 따로 잡아 여유가 줄어든다 → **리눅스(Ubuntu Server 등) + Docker Engine** 권장

#### 3-6-2. 모델 추천

용도: **8~40자 한국어 댓글을 카테고리별로 20~25개씩 JSON 으로 생성**. 긴 추론·지식이 필요 없고 **한국어 자연스러움·지시(라벨·형식) 준수**가 중요.

| 모델 (Ollama 태그) | 크기 (Q4) | 실행 메모리 (ctx 4096, 추정) | 속도 N150 (추정) | 한국어 | 비고 |
|---|---|---|---|---|---|
| **EXAONE 3.5 2.4B** (`exaone3.5:2.4b`) | 약 1.6GB | 약 2.2GB | 초당 8~12토큰 | **한국어 특화** (LG AI연구원) | **1순위**. 라이선스가 비상업·연구용 — 학습 프로젝트라 해당 없음, 상업 전환 시 재검토 |
| **Qwen2.5 3B Instruct** (`qwen2.5:3b`) | 약 1.9GB | 약 2.5GB | 초당 6~10토큰 | 양호 | **2순위 (비교군)**. JSON 형식 준수가 좋음. Apache 계열 라이선스 아님(Qwen 라이선스) — 연구용 문제없음 |
| Gemma 3 4B (`gemma3:4b`) | 약 3.3GB | 약 4GB | 초당 4~6토큰 | 양호 | 품질↑ 속도↓. 4GB 예산 상한 — 위 두 모델의 라벨 정확도가 낮을 때 후보 |
| 7B·8B 급 (Qwen2.5 7B 등) | 약 4.7GB | 5.5GB+ | 초당 2~3토큰 | 좋음 | **비추천** — 여유 6.9GB 에 너무 빠듯하고 느림 |
| Llama 3.2 3B | 약 2GB | 약 2.5GB | 초당 6~10토큰 | 약함 | 비추천 (한국어) |

- 속도·메모리는 **추정치** — PoC 에서 측정해 바꾼다 (Ollama 응답의 `eval_count`·`eval_duration` 으로 정확히 계산 가능)
- 모델은 빠르게 바뀌는 분야라, PoC 시점에 같은 크기대의 더 새로운 한국어 모델이 Ollama 에 있으면 비교군에 추가
- **필요 처리량 계산**: 하루 600 + 여유 100 = 700문장 × 약 30토큰(JSON 포함) ≈ 21,000토큰 → 초당 8토큰이면 **약 45분**, 초당 5토큰이면 약 70분 + 프롬프트 처리 → 새벽 1회 실행으로 충분. **모델 크기를 키우는 것보다 1순위 모델로 라벨 정확도를 확인하는 게 먼저**

#### 3-6-3. 실행 엔진 — Ollama

| | **Ollama (제안)** | llama.cpp server |
|---|---|---|
| 모델 받기·교체 | `ollama pull <태그>` — 간단 | GGUF 파일 직접 관리 |
| 형식 강제 | `format` 에 **JSON 스키마** → 파싱 실패 거의 없음 | grammar / json schema 지원 |
| 메모리 | `keep_alive` 로 **사용 안 할 때 모델 자동 해제** → 하루 23시간은 메모리 반환 | 서버가 떠 있는 동안 상주 |
| 인증 | 없음 | `--api-key` 지원 |
| 측정값 | 응답에 토큰 수·소요 시간 포함 | 포함 |

- Ollama 를 쓰되 인증이 없는 점은 **방화벽(필수)** 으로 막는다 (3-6-5)

#### 3-6-4. Docker Compose (제안 — 승인 후 파일로 작성)

> ⚠ 이 절과 3-6-5 ①·② 는 **같은 내부망** 가정. 외부망(공인 IP) 결정에 따라 **3-6-7 이 대체**한다 (모델·엔진 설정값, 3-6-5 ③·④ 호출 방식은 그대로 유효)

```yaml
# ~/llm/compose.yaml (미니 PC)
#   docker compose up -d
#   docker exec ollama ollama pull exaone3.5:2.4b      # 모델은 볼륨에 저장 → 컨테이너 재생성해도 유지
#   docker exec ollama ollama pull qwen2.5:3b          # PoC 비교군 (결정 후 안 쓰는 모델은 ollama rm)
services:
  ollama:
    image: ollama/ollama:<버전>          # latest 금지 — PoC 때 검증한 버전으로 고정 (미확인)
    container_name: ollama
    restart: unless-stopped              # 미니 PC 재부팅 후 자동 시작 (docker 서비스 enable 필요)
    ports:
      - "<미니PC 내부 IP>:11434:11434"   # 내부망 인터페이스에만 바인딩 (0.0.0.0 금지)
    environment:
      OLLAMA_KEEP_ALIVE: "10m"           # 마지막 요청 10분 뒤 모델 해제 → 생성 Job 이 끝나면 메모리 반환
      OLLAMA_NUM_PARALLEL: "1"           # CPU 4코어 — 동시 처리는 처리량을 늘리지 않고 메모리만 씀
      OLLAMA_MAX_LOADED_MODELS: "1"      # 모델 2개 동시 상주 방지 (메모리 예산)
      OLLAMA_MAX_QUEUE: "4"              # 대기 요청 상한 — 넘치면 503 (요청 폭주 방지)
      OLLAMA_CONTEXT_LENGTH: "4096"      # 프롬프트 + 25문장 출력에 충분. 키우면 KV 캐시 메모리 증가
    volumes:
      - ollama-models:/root/.ollama
    deploy:
      resources:
        limits:
          cpus: "3.5"                    # 0.5코어는 OS·sshd·docker 몫
          memory: 5g                     # 4GB 예산 + 여유. 넘으면 컨테이너만 OOM (호스트 보호)
    healthcheck:
      test: ["CMD", "ollama", "list"]    # 이미지에 curl 없음 → CLI 로 서버 응답 확인
      interval: 30s
      timeout: 5s
      retries: 3
    logging:
      driver: json-file
      options: {max-size: "10m", max-file: "3"}   # 로그로 디스크가 차지 않게

volumes:
  ollama-models:
```

- 컨테이너 밖에서 할 일 (절차 문서·스크립트로 고정): Docker Engine 설치, 절전 해제, 공유기 DHCP 예약(IP 고정), 방화벽(3-6-5), 모델 pull
- 모델 태그도 버전처럼 고정: `ollama list` 의 ID(digest)를 문서에 기록 → 같은 태그가 갱신돼도 바뀐 걸 알 수 있음

#### 3-6-5. 클러스터 ↔ 미니 PC 통신 — 분석과 제안

**① 주소 연결 방식**

| 방식 | 내용 | 판단 |
|---|---|---|
| A. 파드 환경변수에 PC IP 직접 | `LLM_URL=http://192.168.2.x:11434` | 간단하지만 IP 가 여러 매니페스트에 흩어짐. 바뀌면 전부 수정 |
| **B. selector 없는 Service + EndpointSlice (제안)** | Service `llm` (포트 11434) + EndpointSlice 에 PC IP → 파드는 `http://llm.mentor.svc.cluster.local:11434` | IP 는 **한 파일에만**. 클러스터 밖 자원도 클러스터 안 Service 처럼 선언형으로 관리 — 프로젝트 주제(선언형 관리)와 맞음 |
| C. ExternalName Service | DNS 이름이 있어야 함 | PC 에 DNS 이름 없음 → 해당 없음 |
| D. Ingress·공인 도메인 경유 | | **금지** — 인증 없는 LLM 이 인터넷에 노출 |

```yaml
# 제안 (승인 후 mentor-manifests/platform/ 에 작성)
apiVersion: v1
kind: Service
metadata: {name: llm, namespace: mentor, labels: {app.kubernetes.io/part-of: mlops-platform}}
spec:
  ports: [{name: http, port: 11434, targetPort: 11434, protocol: TCP}]
  # selector 없음 → 엔드포인트를 아래에서 직접 지정
---
apiVersion: discovery.k8s.io/v1
kind: EndpointSlice
metadata:
  name: llm-minipc
  namespace: mentor
  labels: {kubernetes.io/service-name: llm, app.kubernetes.io/part-of: mlops-platform}
addressType: IPv4
ports: [{name: http, port: 11434, protocol: TCP}]
endpoints:
  - addresses: ["<미니PC 내부 IP>"]
```
- ⚠ 플랫폼 Role 에 `endpointslices` 권한이 없다 (`infra_guide.md` 4-1) → 이 파일은 **kubectl 로만** 적용 (화면 적용 대상 아님). 권한을 늘리지 않는 쪽 제안

**② 방화벽 (필수)**

- 파드가 클러스터 밖으로 나갈 때 출발지 IP 는 보통 **노드 IP 로 바뀐다**(CNI 의 masquerade) — 이 클러스터에서 그런지 **미확인** → PoC 때 미니 PC 에서 접속 IP 를 확인
- 미니 PC 방화벽: 11434 는 **워커 노드 IP 만 허용**, 나머지 거부. (관리용 SSH 는 내부망·VPN 만)

**③ 호출 방식 (효율)**

| 항목 | 제안 | 이유 |
|---|---|---|
| 누가 부르나 | **생성 CronJob 만** (플랫폼 API·트래픽 CronJob 은 부르지 않음) | LLM 이 느리거나 꺼져도 다른 기능에 영향 없음 |
| 언제 | 매일 새벽 1회 (예: 03:00 KST) | 미니 PC·클러스터 모두 한가한 시간. 1회 약 1시간 추정 |
| API | Ollama 기본 `POST /api/chat`, `stream: false` | 응답에 토큰 수·시간 포함 → 처리량 측정. (OpenAI 호환 `/v1` 도 있으나 측정값이 적음) |
| 형식 | `format` 에 JSON 스키마 (`{"comments":[{"text": string}]}`) | 파싱 실패·잡담 출력 제거 |
| 묶음 크기 | **요청 1회에 20~25문장** (카테고리 하나) → 약 30회 요청 | 1문장씩이면 프롬프트 처리(요청마다 수~십 초)가 700번 반복. 100개씩이면 뒤로 갈수록 반복·잘림. 20~25 가 균형 (PoC 로 확인) |
| 다양성 | 요청마다 seed 에서 예시 3~5개 무작위 + 주제 무작위(게임·요리·IT·여행 등) + temperature 0.9 내외 | 소형 모델의 같은 문장 반복 완화 |
| 순서 | **순차 요청** (동시 요청 안 함) | CPU 4코어 — 동시 요청은 처리량을 늘리지 않고 메모리·지연만 늘림 (`NUM_PARALLEL=1` 과 일치) |
| 시작 확인 | 첫 단계에서 `GET /api/version`, `GET /api/tags`(모델 존재) → 실패 시 즉시 종료, 종료 메시지에 "LLM 서버 응답 없음/모델 없음" | 원인을 바로 알 수 있게 (fail fast) |
| 타임아웃·재시도 | 요청당 5분, 실패 시 1회 재시도. Job `activeDeadlineSeconds` 3시간, `backoffLimit: 0` | 모델 첫 로드(수십 초) 포함. 반쯤 만든 결과는 검사 통과분만 풀에 추가 |
| 메모리 반환 | 마지막 요청 후 `keep_alive` 10분 → 모델 해제 | 하루 대부분 미니 PC 메모리 비움 |

**④ 관측**

- 생성 Job 종료 메시지: 요청 수, 생성 수, 통과/제외(사유별), **토큰/초**, 모델 태그 → 플랫폼 화면에서 확인 (dataset Job 과 같은 패턴)
- 미니 PC 자체 상태(CPU·메모리)는 이번 범위 밖 — 필요하면 node-exporter 를 compose 에 추가하고 기존 Prometheus 가 수집하는 방안 (결정 필요 시 별도)

#### 3-6-6. PoC 절차 (승인 후, 미니 PC 에서)

1. 네트워크 (3-6-7 기준): CGNAT 아님 확인(ipTIME WAN IP = `curl ifconfig.me`), ipTIME DDNS·포트포워딩(80·443), Route 53 CNAME, 휴대폰 LTE 로 80·443 도달 확인(ISP 차단 여부)
2. compose 기동(Ollama + Caddy), 인증서 발급, `DOCKER-USER` 규칙 → 클러스터 파드에서 `curl -H "Authorization: Bearer …" https://llm.studylink.click/api/version` 성공 / 토큰 없이 401 / 다른 IP 에서 연결 거부 / `/api/pull` 404 확인. 모델 2개(EXAONE 3.5 2.4B, Qwen2.5 3B) pull
3. 같은 프롬프트로 정상/주의/경계 각 25문장 생성 × 모델 2개 → 측정: 토큰/초, `docker stats` 최대 메모리, JSON 준수율, 중복률
4. **사람이 생성 결과의 의도 라벨 정확도 확인** (모델당 75문장)
5. 결과를 이 절에 기록 → 모델 결정(결정 9), 처리 시간 추정치 갱신

#### 3-6-7. 외부망(공인 IP) 통신 설계 (사용자 결정, 2026-12-03)

**바뀌는 점**: 미니 PC 가 인터넷에서 접근 가능한 서버가 된다. Ollama API 는 인증이 없고, 모델 다운로드·삭제(`/api/pull`, `/api/delete`, `/api/create`)까지 열려 있다 → 그대로 공개하면 **누구나 미니 PC 의 CPU 를 쓰고 모델을 지우거나 디스크를 채울 수 있다.** 그래서 Ollama 앞에 **문지기(리버스 프록시)** 를 둔다.

```
[클러스터 생성 CronJob 파드]
   │ HTTPS  https://llm.studylink.click   Authorization: Bearer <토큰 — k8s Secret>
   ▼ (노드 → 클러스터 쪽 공유기 → 인터넷: 출발지 = 클러스터 쪽 공인 IP)
[미니 PC 쪽 공유기]  443 만 포트포워딩 → 미니 PC
   ▼
[미니 PC]  ufw: 443 은 클러스터 쪽 공인 IP 만 허용
   └ Caddy 컨테이너 (443): TLS 자동 발급 · 출발지 IP 검사 · 토큰 검사 · 경로 허용 목록
        └ Ollama 컨테이너 (11434, 외부 포트 없음 — Docker 내부망에서만)
```

**방어 단계 (모두 적용)**

| 단계 | 내용 | 막는 것 |
|---|---|---|
| 1. 공유기·ufw | 443 만 열고, 출발지 = **클러스터 쪽 공인 IP** 만 허용 | 인터넷 스캐너·무작위 접근 |
| 2. TLS | Let's Encrypt 인증서 (Caddy 자동 발급·갱신) | 토큰·데이터 도청 |
| 3. 토큰 | `Authorization: Bearer` 고정 토큰 (k8s Secret, 값 공란 규칙) | 1단계를 우회한 접근 (IP 변경 등) |
| 4. 경로 허용 목록 | `/api/chat`, `/api/version`, `/api/tags` 만. 나머지 404 | 토큰이 새도 모델 삭제·다운로드·생성 불가 |
| 5. Ollama 비공개 | Ollama 는 호스트 포트를 열지 않음 (Caddy 만 접근) | 프록시 우회 |

**Docker Compose (3-6-4 대체)**

```yaml
# ~/llm/compose.yaml (미니 PC, Ubuntu)
#   .env 에 LLM_TOKEN=<openssl rand -hex 32 결과>, CLUSTER_PUBLIC_IP=<클러스터 쪽 공인 IP>  (git 금지, 권한 600)
#   docker compose up -d && docker exec ollama ollama pull exaone3.5:2.4b
services:
  ollama:
    image: ollama/ollama:<버전>              # latest 금지 — PoC 검증 버전 고정
    restart: unless-stopped
    # ports 없음 — 외부 노출은 caddy 만
    environment:
      OLLAMA_KEEP_ALIVE: "10m"
      OLLAMA_NUM_PARALLEL: "1"
      OLLAMA_MAX_LOADED_MODELS: "1"
      OLLAMA_MAX_QUEUE: "4"
      OLLAMA_CONTEXT_LENGTH: "4096"
    volumes: [ollama-models:/root/.ollama]
    deploy: {resources: {limits: {cpus: "3.5", memory: 5g}}}
    healthcheck: {test: ["CMD", "ollama", "list"], interval: 30s, timeout: 5s, retries: 3}
    logging: {driver: json-file, options: {max-size: "10m", max-file: "3"}}

  caddy:
    image: caddy:<버전>                      # latest 금지
    restart: unless-stopped
    ports: ["80:80", "443:443"]              # 80 은 인증서 발급·갱신(HTTP-01)용
    environment:
      LLM_TOKEN: ${LLM_TOKEN}
      CLUSTER_PUBLIC_IP: ${CLUSTER_PUBLIC_IP}
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data                     # 인증서 보관 (재생성해도 재발급 안 함 — 발급 한도 보호)
    deploy: {resources: {limits: {cpus: "0.5", memory: 128m}}}
    depends_on: [ollama]
    logging: {driver: json-file, options: {max-size: "10m", max-file: "3"}}

volumes:
  ollama-models:
  caddy-data:
```

```
# ~/llm/Caddyfile
llm.studylink.click {
    @not_cluster not remote_ip {$CLUSTER_PUBLIC_IP}
    respond @not_cluster 403

    @no_token not header Authorization "Bearer {$LLM_TOKEN}"
    respond @no_token 401

    @allowed path /api/chat /api/version /api/tags
    handle @allowed {
        reverse_proxy ollama:11434 {
            transport http {
                read_timeout 10m             # CPU 생성이 느림 (요청 1회 수 분)
            }
        }
    }
    respond 404
}
```

- 정확한 Caddy 문법·인증서 발급 동작(IP 제한이 있어도 HTTP-01 이 통과하는지)은 **PoC 에서 검증** (미확인)
- ⚠ **위 Caddyfile 초안에는 순서 버그가 있다** (파일 작성 중 발견, 2026-12-03): Caddyfile 은 지시어를 종류별로 재정렬해서 `handle` 이 `respond` 보다 먼저 실행된다 → 허용 경로 요청이 **IP·토큰 검사 없이** 프록시될 수 있음. 실제 파일 `llm/Caddyfile` 은 `route { }` 로 감싸 적힌 순서대로 실행하게 고쳤고, 443 이 방화벽으로 막혀 TLS-ALPN 검증이 실패하므로 `disable_tlsalpn_challenge` 를 추가했다. **이 절의 초안이 아니라 `llm/Caddyfile` 이 기준**
- 실제 파일 차이: Ollama 는 `127.0.0.1:11434` 에만 열어 미니 PC 안에서 측정·관리 가능하게 함 (외부 비공개는 동일)

**클러스터 쪽**

| 항목 | 제안 | 이유 |
|---|---|---|
| 주소 | ConfigMap 에 `LLM_URL: "https://llm.studylink.click"` | 외부 도메인이 생겼으므로 Service+EndpointSlice 불필요. HTTPS 는 인증서 이름이 도메인과 맞아야 해서 **실제 도메인으로 직접** 호출 (클러스터 내부 별칭을 쓰면 인증서 불일치) |
| 토큰 | Secret `mentor-llm` 의 `LLM_TOKEN` (`./secret/`, 값 공란 — `infra_guide.md` 4-4) | 생성 CronJob 만 `secretRef` |
| DNS | Route 53 `llm.studylink.click` A 레코드 → 미니 PC 쪽 공인 IP | 기존 서비스들과 같은 존. 사람 작업 |
| 플랫폼 Role | 변경 없음 | 기존 방식(3-6-5 B)과 달리 EndpointSlice 가 필요 없음 |

**외부망이라 새로 확인해야 하는 것 (모두 미확인)**

| # | 확인 | 안 되면 |
|---|---|---|
| 1 | 미니 PC 쪽 회선이 **공인 IP 를 직접 받는지** (공유기 WAN IP = 외부에서 보이는 IP). 아파트·모바일 회선은 CGNAT 일 수 있음 | 포트포워딩 불가 → 공인 IP 방식 자체가 안 됨 → VPN 방식(아래)만 가능 |
| 2 | 미니 PC 쪽 공인 IP 가 고정인지 | 바뀌면 DNS 가 틀어짐 → DDNS(Route 53 갱신 스크립트) 필요 = 관리 포인트 추가 |
| 3 | **클러스터 쪽 공인 IP**(파드가 인터넷으로 나갈 때 보이는 IP)와 고정 여부 | 바뀌면 1단계 IP 제한에 막힘 → 토큰만 남음. 확인: 클러스터 파드에서 `curl https://ifconfig.me` |
| 4 | 미니 PC 쪽 ISP 가 80·443 수신을 막는지 | 다른 포트 + DNS-01 인증서 발급으로 변경 |
| 5 | 클러스터 파드의 인터넷 출구(egress) 허용 여부 | 막혀 있으면 호출 불가 |

**비교 — 공인 IP 대신 기존 VPN 에 미니 PC 를 붙이는 방식 (참고)**

| | 공인 IP + 프록시 (결정) | 기존 VPN(10.0.0.0/24) 클라이언트로 참여 |
|---|---|---|
| 미니 PC 포트 개방 | 80·443 (인터넷) | **없음** (미니 PC 가 바깥으로만 연결) |
| CGNAT·IP 변경 | 영향 받음 (확인 1·2) | 영향 없음 |
| 추가 구성 | Caddy, DNS, 인증서, (DDNS) | VPN 클라이언트 설정 1개, VPN 서버에 피어 추가 |
| 클러스터 연결 | HTTPS 도메인 | 3-6-5 B (Service+EndpointSlice, 내부 IP) 그대로 |
| 약점 | 인터넷 노출면이 생김 | VPN 서버 설정 권한 필요 (미확인), VPN 장애 시 끊김 |

- 공인 IP 방식으로 진행하되, 확인 1(CGNAT)에서 막히면 VPN 방식이 대안. 보안·운영 부담만 보면 VPN 방식이 더 가볍다 — 결정 11 판단에 참고

**확인 결과 (사용자 제공, 2026-12-03)**

| # | 결과 | 설계 반영 |
|---|---|---|
| 1 | 미니 PC 는 **ipTIME 공유기 한 대**를 거쳐 공인 IP 를 받음 | 포트포워딩 가능 (ipTIME 443·80 → 미니 PC). ⚠ CGNAT 아님을 PoC 에서 한 번 확인: ipTIME 관리 화면의 WAN IP = 미니 PC 에서 `curl https://ifconfig.me` 결과 |
| 2 | 미니 PC 쪽 공인 IP **유동 → DDNS 사용** | ipTIME 내장 DDNS(`<이름>.iptime.org`) 사용 시 Route 53 에 **`llm.studylink.click` → CNAME `<이름>.iptime.org`** (TTL 60~300초). IP 갱신은 공유기가 함 → 갱신 스크립트 불필요. IP 가 바뀌는 순간 몇 분 실패할 수 있음 → 생성 Job 재시도(요청 1회)로 흡수, 실패하면 다음 날 실행 (풀 버퍼가 있음) |
| 3 | 클러스터 쪽 공인 IP **고정** | Caddy `remote_ip`·방화벽에 **IP 한 개만 허용** 확정 |
| 4 | ISP 80·443 수신 차단 여부 | **미확인** — PoC 1단계에서 외부(휴대폰 LTE)로 접속 시험. 막혀 있으면 다른 포트 + DNS-01 발급 |
| 5 | 클러스터 파드 인터넷 출구 **가능** | 추가 작업 없음 |

**추가로 발견한 주의점 — Ubuntu ufw 는 Docker 포트를 막지 못한다**

- Docker 는 `ports:` 로 연 포트를 iptables 에 직접 등록해 **ufw 규칙보다 먼저 통과**시킨다 → "ufw 에서 클러스터 IP 만 허용" 이 Docker 컨테이너(Caddy 443)에는 **적용되지 않는다**
- 대책: `DOCKER-USER` 체인에 규칙 추가 (Docker 가 컨테이너로 보내기 전에 거치는 체인)
  ```bash
  # 443 은 클러스터 공인 IP 만, 80 은 인증서 발급용으로 전체 허용 (Caddy 가 80 에서 다른 응답은 하지 않음)
  iptables -I DOCKER-USER -i <외부 인터페이스> -p tcp --dport 443 ! -s <클러스터 공인 IP> -j DROP
  ```
  ※ Docker 는 컨테이너 포트로 바꾼 뒤(DNAT 후) 이 체인을 거치므로 `--dport` 는 컨테이너 포트 기준 — 여기선 443 그대로. 재부팅 후에도 유지되도록 저장(`iptables-persistent`) — PoC 에서 검증
- 이 규칙이 없어도 Caddy 의 `remote_ip` 검사(403)·토큰(401)이 막지만, 연결 자체를 받지 않는 쪽이 노출면이 작다 (방어 단계 1)
- 공유기 포트포워딩은 출발지 IP 를 바꾸지 않으므로(DNAT) Caddy·iptables 가 **실제 클러스터 IP 를 본다** — PoC 에서 Caddy 접근 로그로 확인

---

## 4. 질문 2 — 결과 확인 (자동)

| 어디서 | 무엇을 | 새로 만들 것 |
|---|---|---|
| Job 종료 메시지 (`/dev/termination-log`) | 회차 요약 JSON: 보낸 수, 성공/실패, 저장 실패, 평균 지연, **의도 라벨 대비 일치율**, uncertain 수 | CronJob 코드만 (dataset Job 과 같은 패턴 → 플랫폼 인프라 화면에서 바로 보임) |
| Prometheus (기존) | `mentor_platform_classify`, `mentor_platform_feedback_save` 카운터가 2시간마다 50씩 증가 | 없음 |
| Grafana MySQL 패널 (기존 데이터소스) | 시간대별 건수, 판정 비율, (라벨 있으면) 정확도 추이 | 패널 쿼리 1~2개 |
| Job 실패 | 플랫폼 API 의 Job 결과 메트릭(StateCollector) | 없음 |

- CronJob 은 자기가 보낸 댓글의 **의도 라벨을 알고 있으므로** 매 회차 "모델이 의도와 얼마나 일치했나"를 바로 계산할 수 있다 → 사람이 화면을 눌러 볼 필요 없음
- 실패 판정: 50건 중 실패가 일정 비율(예: 20%) 넘으면 exit 1 → Job Failed 로 표시

---

## 5. 그 외 병목 (제안)

| # | 병목 | 영향 | 제안 |
|---|---|---|---|
| **B1** | **정답 라벨이 안 쌓임** | 재학습 데이터(`true_label` 있는 행)가 늘지 않음 → 사이클이 분류에서 끝남 | 결정 2 — 의도 라벨 자동 입력 / uncertain 만 사람 / 전부 사람 중 선택 |
| B2 | 봇 데이터와 실데이터 구분 불가 | `comment_feedback` 에 출처 컬럼이 없음 → 나중에 실사용자가 생겨도 분리 못 함, 메트릭도 섞임 | **결정 3: 구분 안 함** (서버·DB 변경 없음). 감수: 실사용자가 생기면 봇 데이터와 분리 불가 — 필요해지면 그때 컬럼 추가 (이전 행은 created_at·풀 문장 대조로만 추정 가능) |
| B3 | 합성 라벨의 품질 | LLM 이 "주의"로 의도했지만 실제론 애매한 문장 → 자동 라벨이면 **노이즈가 학습에 들어감** | 풀 생성 후 샘플 검수 (100행 정도 눈으로), 애매한 카테고리는 자동 라벨 제외 |
| B4 | 데이터 분포 편향 | 재학습 데이터 대부분이 LLM 문체 → 실제 댓글과 다른 분포를 학습 | 평가는 고정 `eval.csv` 로 계속 → 성능 하락이 보이면 감지 가능 (train.md 4-3). 발표 때 한계로 언급 |
| B5 | 사이클의 나머지가 수동 | 데이터셋 생성 → 학습 → 교체는 여전히 화면 버튼 | 이번 범위 밖. 다음 단계(second_step) 후보 |
| B6 | 동시 실행·몰림 | 이전 회차가 안 끝났는데 다음 회차 시작, 50건 동시 호출로 모델 타임아웃(3초) | `concurrencyPolicy: Forbid`, 요청은 **순차 + 0.5~1초 간격**(50건 ≈ 1분) |
| B7 | 시간대 | CronJob 기본은 UTC (dataset 파일명은 KST) | `timeZone: Asia/Seoul` (클러스터 v1.31 — 지원) |
| B8 | 풀 소진 | 다 쓰면 같은 문장 반복 | mod 로 순환 + 요약 JSON 에 "풀 몇 바퀴째" 표시 → 2바퀴째부터 재생성 신호 |

---

## 6. 구현 범위 (계획 승인 후)

```
jobs/traffic/
  PROMPT.md          풀 생성 프롬프트 (분포·카테고리·출력 형식 고정)
  clean_pool.py      PC 에서 1회: 생성 결과 → 정리(300자·중복·seed/eval 겹침 제거) → pool.csv
                     (결정 4 가 "나"면 Ollama 호출부 gen_pool.py 추가)
  send.py            CronJob 본체: 풀 읽기 → 회차 50행 → predict (→ label) → 요약 JSON
  Dockerfile         python:3.14-slim, httpx 만, uid 1000
  cronjob.yaml       원본 → NFS manifests/job/traffic.yaml
  tests/             회차 계산, 풀 검사, 요약 JSON (서버 불필요)
  README.md
```

| CronJob 설정 | 값 | 이유 |
|---|---|---|
| schedule / timeZone | `0 */2 * * *` / `Asia/Seoul` | 2시간마다 정각 |
| concurrencyPolicy | `Forbid` | B6 |
| startingDeadlineSeconds | 600 | 컨트롤러 지연 시 너무 늦은 실행 방지 |
| jobTemplate backoffLimit / activeDeadlineSeconds | 0 / 600 | 실패 재시도로 같은 댓글 중복 저장 방지 |
| successful/failedJobsHistoryLimit | 3 / 3 | 화면에서 최근 결과 확인 |
| automountServiceAccountToken | false | 쿠버네티스 권한 불필요 |
| 환경변수 | `API_URL`, `POOL_FILE`, `BATCH_SIZE=50`, `INTERVAL_SEC`, `AUTO_LABEL` | ConfigMap 없이 명세에 직접 (비밀값 없음) |
| 볼륨 | `mentor-csv` PVC **읽기 전용** (`/csv/traffic/pool.csv`) | 기존 PVC 재사용 |
| 이미지 | `suhannugul/mentor:job-traffic_v1` | 기존 태그 규칙 |
| 라벨 | `app.kubernetes.io/part-of: mlops-platform`, `platform.mentor/job-type: traffic` | 플랫폼 화면 목록 |

---

## 7. 결정

| # | 내용 | 결정 |
|---|---|---|
| 1 | 댓글 생성 방식 | **D. 풀 미리 생성** (2026-12-03) |
| 2 | 정답 라벨 (B1) | **uncertain(0.4~0.6) 만 사람, 나머지는 의도 라벨 자동 입력** (2026-12-03) — ⚠ 3-5 에서 재검토 제안: **의도 ≠ 판정인 행도 사람에게** |
| 3 | 봇 데이터 구분 (B2) | **구분 안 함** — 서버·DB 변경 없음 (2026-12-03) |
| 4 | 풀 생성 도구 (3-3) | **미정** — 제안: 라. 이 세션의 Claude 가 직접 작성 |
| 5 | 풀 크기 (3-4) | **미정** — 운영 기간 무기한 확인 (2026-12-03). 제안: 초기 풀 3,000행 (L2 로 가면 생성 Job 이 매일 보충) |
| 7 | 생성 방식 (3-5) | **미정** — P 고정 풀 / L1 CronJob 안에서 매번 생성 / **L2 생성·트래픽 분리 (제안)**. PoC 후 결정 |
| 8 | LLM 실행 위치 (3-5 L3) | **외부 미니 PC (Firebat N150) 에 Docker 로 배포** — 사용자 요구 (2026-12-03). 설계 3-6 |
| 9 | LLM 모델 (3-6-2) | **미정** — 제안: EXAONE 3.5 2.4B (1순위) vs Qwen2.5 3B, PoC 후 결정 |
| 10 | 미니 PC OS (3-6-1) | **Ubuntu** (사용자 확인, 2026-12-03) — Docker Engine 사용 |
| 11 | 클러스터 연결 (3-6-7) | **외부망 공인 IP 로 통신** (사용자 결정, 2026-12-03). 설계: Caddy(TLS·IP 제한·토큰·경로 허용) + `https://llm.studylink.click`(→ CNAME ipTIME DDNS) + `DOCKER-USER` 방화벽. 확인 1~5 중 4(ISP 80·443)만 미확인 → PoC 1단계에서 확인 |
| 6 | 분포 (3-4) | **미정** — 제안: 정상 45 / 주의 40 / 경계 15 |
