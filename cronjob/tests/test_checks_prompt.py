import csv
import random
from pathlib import Path

import pytest

import checks
import prompt
from config import ConfigError, Settings

REPO = Path(__file__).resolve().parents[2]


# ---- checks -------------------------------------------------------------------------------------

def test_clean_keeps_valid_and_counts_intents():
    kept, st = checks.clean([{"text": "좋은 정보 감사합니다", "intent": 0},
                             {"text": "이걸 글이라고 쓰셨어요?", "intent": 1}], 50)
    assert [c.intent for c in kept] == [0, 1]
    assert st["kept"] == 2 and st["excluded"] == {} and st["intent"] == {"0": 1, "1": 1}


def test_clean_excludes_with_reasons():
    raw = [
        "문자열만",                                       # invalid (dict 아님)
        {"text": "라벨 없음"},                             # invalid
        {"text": "라벨 범위 밖", "intent": 2},              # invalid
        {"text": "불리언 라벨", "intent": True},            # invalid (bool 은 int 로 보지 않음)
        {"text": "   ", "intent": 0},                      # empty
        {"text": "?!...", "intent": 0},                    # empty (문장부호만)
        {"text": "가" * 301, "intent": 0},                 # too_long (서버 300자 제한)
        {"text": "맛있어 보여요", "intent": 0},
        {"text": "맛있어 보여요!!", "intent": 0},           # duplicate (문장부호만 다름)
    ]
    kept, st = checks.clean(raw, 50)
    assert [c.text for c in kept] == ["맛있어 보여요"]
    assert st["excluded"] == {"invalid": 4, "empty": 2, "too_long": 1, "duplicate": 1}


def test_clean_accepts_string_intent_and_normalizes_spaces():
    kept, _ = checks.clean([{"text": "  줄바꿈\n있는   댓글 ", "intent": "1"}], 50)
    assert kept == [checks.Comment("줄바꿈 있는 댓글", 1)]


def test_clean_truncates_over_count_and_counts_guide_length():
    raw = [{"text": f"충분히 긴 댓글 {i}번", "intent": 0} for i in range(5)] + [{"text": "짧음", "intent": 0}]
    kept, st = checks.clean(raw, 3)
    assert len(kept) == 3 and st["excluded"] == {"over_count": 3}
    _, st2 = checks.clean([{"text": "짧음", "intent": 0}], 3)
    assert st2["out_of_guide_len"] == 1          # 지침(8~40자) 밖이어도 보내고 개수만 셈


# ---- prompt -------------------------------------------------------------------------------------

def test_counts_and_schema():
    assert prompt.counts(50, 0.5) == (25, 25)
    assert prompt.counts(50, 0.3) == (35, 15)
    items = prompt.schema(50)["properties"]["comments"]
    assert items["minItems"] == items["maxItems"] == 50
    assert items["items"]["properties"]["intent"]["enum"] == [0, 1]


def test_build_contains_counts_and_topics():
    messages, info = prompt.build(50, 0.5, random.Random(1))
    user = messages[1]["content"]
    assert messages[0]["role"] == "system"
    assert "intent 0 을 25개" in user and "intent 1 을 25개" in user
    assert len(info["topics"]) == prompt.TOPICS_PER_ROUND and all(t in user for t in info["topics"])
    assert info["mode"] == "explore"


def test_build_picks_emotions_from_both_sides():
    messages, info = prompt.build(50, 0.5, random.Random(1))
    user = messages[1]["content"]
    k = prompt.EMOTIONS_PER_SIDE
    pos, neg = info["emotions"][:k], info["emotions"][k:]
    assert len(set(pos)) == len(set(neg)) == k
    assert set(pos) <= set(prompt.POSITIVE_EMOTIONS) and set(neg) <= set(prompt.NEGATIVE_EMOTIONS)
    assert f"intent 0: {', '.join(pos)}" in user and f"intent 1: {', '.join(neg)}" in user
    assert prompt.build(50, 0.5, random.Random(2))[1]["emotions"] != info["emotions"]   # 회차마다 달라짐


def test_examples_not_in_seed_or_eval():
    """예시를 LLM 이 베끼면 seed·eval 과 같은 문장이 들어감 → 평가 누수. 예시는 두 파일에 없어야 한다."""
    texts = set()
    for name in ("seed.csv", "eval.csv"):
        with open(REPO / "model" / "data" / name, encoding="utf-8-sig") as f:
            texts |= {checks.norm_key(r["text"]) for r in csv.DictReader(f)}
    for ex in prompt.EXAMPLE["comments"]:
        assert checks.norm_key(ex["text"]) not in texts


# ---- config -------------------------------------------------------------------------------------

BASE_ENV = {"LLM_URL": "https://llm.example", "LLM_TOKEN": "secret-token", "LLM_MODEL": "exaone3.5:2.4b"}


def test_settings_defaults_and_repr_hides_token():
    s = Settings.from_env(BASE_ENV)
    assert s.batch_size == 50 and s.auto_label is False and s.api_url.startswith("http://mentor-api.")   # 정답은 사람만 (결정 6)
    assert "secret-token" not in repr(s)


@pytest.mark.parametrize("override, msg", [
    ({"LLM_TOKEN": ""}, "LLM_TOKEN"),
    ({"LLM_URL": "llm.example"}, "LLM_URL"),
    ({"BATCH_SIZE": "0"}, "BATCH_SIZE"),
    ({"BATCH_SIZE": "abc"}, "BATCH_SIZE"),
    ({"AUTO_LABEL": "maybe"}, "AUTO_LABEL"),
    ({"FAIL_RATIO": "1.5"}, "FAIL_RATIO"),
])
def test_settings_rejects_bad_values(override, msg):
    with pytest.raises(ConfigError, match=msg):
        Settings.from_env({**BASE_ENV, **override})
