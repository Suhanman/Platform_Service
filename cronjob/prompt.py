"""LLM 프롬프트 — 1단계는 '탐색' 몫만 (first_step_plan.md 3-3, 6-1).

2단계에서 오답 변형 · 경계 몫(피드백 API 재료)이 추가된다.
예시 문장은 seed.csv · eval.csv 에 없는 문장만 쓴다 (테스트로 확인) — LLM 이 예시를 베끼면 평가 누수.
"""
from __future__ import annotations

import json
import random
from typing import Any

TOPICS = [
    "게임", "요리·맛집", "IT·스마트폰", "여행", "영화·드라마", "음악", "운동·헬스", "반려동물",
    "쇼핑·택배", "공부·시험", "회사·직장", "육아", "자동차", "날씨", "책", "부동산·이사",
]
TOPICS_PER_ROUND = 5

SYSTEM = (
    "너는 한국어 온라인 커뮤니티 댓글을 분류하는 모델을 시험하기 위한 데이터셋을 만드는 도우미다. "
    "실제 사람이 쓴 것 같은 짧은 댓글을 만들고 각 댓글에 의도 라벨(intent)을 붙인다. "
    "출력은 지정된 JSON 형식만 사용한다."
)

EXAMPLE = {"comments": [
    {"text": "배송이 생각보다 빨라서 만족스러웠어요", "intent": 0},
    {"text": "이걸 설명이라고 올리신 건가요?", "intent": 1},
]}

USER_TEMPLATE = """다음 조건으로 댓글 {n}개를 만들어라.

[라벨]
- intent 0 (정상): 일상 대화, 감사·칭찬, 질문, 정보 공유, 가벼운 의견, 사용 후기, 예의 있는 비판
- intent 1 (주의): 무례한 말투, 비꼼, 깔보는 말투, 공격적인 반문, 인신공격성 지적
- 주의는 심한 욕설이 아니라 '상대를 불쾌하게 만드는 말투' 수준이다. 심한 욕설, 혐오 표현, 실존 인물·단체 이름은 넣지 않는다.

[개수] intent 0 을 {n_normal}개, intent 1 을 {n_toxic}개. 순서는 섞는다.
[길이] 댓글 하나는 8~40자.
[주제] {topics} — 골고루 쓴다.
[헷갈리는 문장도 일부 섞는다]
- "~나요?" 로 끝나는 평범한 질문 (intent 0)
- 부정적이지만 예의 있는 비판 (intent 0)
- 공손한 말투 속에 비꼼이 담긴 말 (intent 1)
- 칭찬처럼 들리지만 조롱하는 말 (intent 1)
[금지] 같은 문장, 어미만 바꾼 문장 반복. 번호·설명·JSON 밖의 글.

형식 예시 (문장은 그대로 쓰지 말 것):
{example}"""


def counts(n: int, toxic_ratio: float) -> tuple[int, int]:
    """(정상 개수, 주의 개수)."""
    n_toxic = round(n * toxic_ratio)
    return n - n_toxic, n_toxic


def schema(n: int) -> dict[str, Any]:
    """Ollama `format` 에 넣는 JSON 스키마 — 형식 밖 출력(잡담·번호)을 막는다.

    minItems/maxItems 로 개수를 유도하지만 소형 모델이 지키는지는 PoC 확인 사항 → checks 가 다시 맞춘다.
    """
    return {
        "type": "object",
        "properties": {
            "comments": {
                "type": "array",
                "minItems": n,
                "maxItems": n,
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "intent": {"type": "integer", "enum": [0, 1]},
                    },
                    "required": ["text", "intent"],
                },
            },
        },
        "required": ["comments"],
    }


def build(n: int, toxic_ratio: float, rng: random.Random) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """(chat messages, 프롬프트 요약 — 종료 메시지에 남김)."""
    n_normal, n_toxic = counts(n, toxic_ratio)
    topics = rng.sample(TOPICS, k=min(TOPICS_PER_ROUND, len(TOPICS)))
    user = USER_TEMPLATE.format(
        n=n, n_normal=n_normal, n_toxic=n_toxic, topics=", ".join(topics),
        example=json.dumps(EXAMPLE, ensure_ascii=False),
    )
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    return messages, {"mode": "explore", "normal": n_normal, "toxic": n_toxic, "topics": topics}
