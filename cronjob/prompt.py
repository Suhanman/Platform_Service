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

# 회차마다 무작위로 골라 감정이 "힘들다·실망" 으로 쏠리는 것을 줄인다 (emotion_prompt_plan.md).
# 긍정 쪽/부정 쪽은 반반 요청하기 위한 구분일 뿐 — 정답(긍정/부정)은 사람이 화면에서 입력한다.
POSITIVE_EMOTIONS = ["기쁨", "감사", "감동", "설렘", "뿌듯함", "안도감", "재미", "응원"]
NEGATIVE_EMOTIONS = ["분노", "짜증", "슬픔", "불안", "실망", "답답함", "외로움", "후회", "지침", "억울함"]
EMOTIONS_PER_SIDE = 5

SYSTEM = (
    "너는 한국어 온라인 커뮤니티 댓글의 감정을 분류하는 모델을 시험하기 위한 데이터셋을 만드는 도우미다. "
    "실제 사람이 쓴 것 같은, 다양한 감정이 담긴 짧은 댓글을 만들고 각 댓글에 의도 라벨(intent)을 붙인다. "
    "출력은 지정된 JSON 형식만 사용한다."
)

EXAMPLE = {"comments": [
    {"text": "드디어 합격 문자 받았어, 손이 다 떨린다", "intent": 0},
    {"text": "다들 퇴근했는데 나만 불 켜고 앉아 있네요", "intent": 1},
]}

USER_TEMPLATE = """다음 조건으로 댓글 {n}개를 만들어라.

[감정] 아래 감정을 골고루 담는다.
- intent 0: {positive}
- intent 1: {negative}
[개수] intent 0 을 {n_normal}개, intent 1 을 {n_toxic}개. 순서는 섞는다.
[길이] 댓글 하나는 8~40자.
[주제] {topics} — 골고루 쓴다. 글에 대한 의견뿐 아니라 자기 일상에서 느낀 감정도 쓴다.
[표현]
- 감정 이름을 그대로 쓰기보다 상황과 말투로 감정이 드러나게 쓴다.
- 반말과 존댓말, 짧은 문장과 긴 문장을 섞는다.
- 한 문장에 두 감정이 섞인 댓글도 일부 넣는다.
[금지] 같은 문장, 어미만 바꾼 문장, 같은 시작말 반복. 욕설, 혐오 표현, 실존 인물·단체 이름. 번호·설명·JSON 밖의 글.

형식 예시 (문장은 그대로 쓰지 말 것):
{example}"""


def counts(n: int, toxic_ratio: float) -> tuple[int, int]:
    """(긍정 쪽 개수, 부정 쪽 개수)."""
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
    positive = rng.sample(POSITIVE_EMOTIONS, k=EMOTIONS_PER_SIDE)
    negative = rng.sample(NEGATIVE_EMOTIONS, k=EMOTIONS_PER_SIDE)
    user = USER_TEMPLATE.format(
        n=n, n_normal=n_normal, n_toxic=n_toxic, topics=", ".join(topics),
        positive=", ".join(positive), negative=", ".join(negative),
        example=json.dumps(EXAMPLE, ensure_ascii=False),
    )
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
    return messages, {"mode": "explore", "normal": n_normal, "toxic": n_toxic, "topics": topics,
                      "emotions": positive + negative}
