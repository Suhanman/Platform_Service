"""LLM 출력 검사 — 서버에 보내기 전에 거른다.

1단계 범위: 형식 · 길이 · 회차 안 중복 · 개수.
2단계에서 최근 200행 중복 · seed/eval 겹침 검사가 추가된다 (first_step_plan.md 6-3).
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

MAX_LEN = 300            # 서버 입력 제한 (server/app/comments/service.py)
GUIDE_LEN = (8, 40)      # 프롬프트 지침 — 벗어나도 보내되 개수만 센다 (지침 준수율 지표)

_NOISE = re.compile(r"[\s\W_]+")   # 공백·문장부호 — 한글·영문·숫자는 남김


@dataclass(frozen=True)
class Comment:
    text: str
    intent: int          # LLM 이 의도한 라벨 0 정상 / 1 주의


def norm_key(text: str) -> str:
    """중복 판정 키 — "좋네요!!" 와 "좋네요" 를 같은 문장으로 본다."""
    return _NOISE.sub("", text).lower()


def _intent(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int) and v in (0, 1):
        return v
    if isinstance(v, str) and v.strip() in ("0", "1"):
        return int(v.strip())
    return None


def clean(raw: list[Any], n: int) -> tuple[list[Comment], dict[str, Any]]:
    """(보낼 댓글, 통계). 순서는 LLM 출력 순서 유지, n 개 초과분은 뒤에서 자른다."""
    excluded: Counter[str] = Counter()
    kept: list[Comment] = []
    seen: set[str] = set()
    out_of_guide = 0
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            excluded["invalid"] += 1
            continue
        intent = _intent(item.get("intent"))
        if intent is None:
            excluded["invalid"] += 1
            continue
        text = " ".join(item["text"].split())        # 줄바꿈·연속 공백 정리
        key = norm_key(text)
        if not key:
            excluded["empty"] += 1
            continue
        if len(text) > MAX_LEN:
            excluded["too_long"] += 1
            continue
        if key in seen:
            excluded["duplicate"] += 1
            continue
        if len(kept) >= n:
            excluded["over_count"] += 1
            continue
        seen.add(key)
        if not GUIDE_LEN[0] <= len(text) <= GUIDE_LEN[1]:
            out_of_guide += 1
        kept.append(Comment(text, intent))
    stats = {
        "generated": len(raw),
        "kept": len(kept),
        "excluded": dict(excluded),
        "out_of_guide_len": out_of_guide,
        "intent": {"0": sum(c.intent == 0 for c in kept), "1": sum(c.intent == 1 for c in kept)},
    }
    return kept, stats
