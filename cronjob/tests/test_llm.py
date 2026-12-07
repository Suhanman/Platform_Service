import httpx
import pytest

import llm
import prompt
from fakes import TOKEN, FakeOllama, comments


def client(fake: FakeOllama, token: str = TOKEN, model: str = "exaone3.5:2.4b") -> llm.LLMClient:
    return llm.LLMClient("https://llm.example", token, model, 600, transport=httpx.MockTransport(fake))


def gen(c: llm.LLMClient, sleeps: list | None = None) -> llm.Generation:
    return llm.generate(c, [{"role": "user", "content": "x"}], prompt.schema(50), 0.9,
                        retries=1, wait_sec=10, sleep=(sleeps.append if sleeps is not None else lambda s: None))


def test_check_ok_returns_version():
    assert client(FakeOllama()).check() == "0.40.19"


def test_check_accepts_model_without_tag_as_latest():
    assert client(FakeOllama(models=("qwen2.5:latest",)), model="qwen2.5").check()


def test_check_model_missing():
    with pytest.raises(llm.LLMError) as e:
        client(FakeOllama(models=("qwen2.5:3b",))).check()
    assert e.value.reason == "model_missing" and not e.value.retryable


@pytest.mark.parametrize("status, reason", [(401, "http_401"), (403, "http_403")])
def test_auth_and_ip_errors_are_not_retryable(status, reason):
    with pytest.raises(llm.LLMError) as e:
        client(FakeOllama(version_status=status)).check()
    assert e.value.reason == reason and not e.value.retryable


def test_wrong_token_is_401():
    with pytest.raises(llm.LLMError, match="토큰"):
        client(FakeOllama(), token="wrong").check()


def test_chat_sends_schema_and_parses_with_stats():
    fake = FakeOllama([comments(50)])
    g = gen(client(fake))
    assert len(g.comments) == 50
    body = fake.chat_bodies()[0]
    assert body["stream"] is False and body["model"] == "exaone3.5:2.4b"
    assert body["format"]["properties"]["comments"]["maxItems"] == 50
    assert body["options"]["temperature"] == 0.9
    assert g.stats["tokens_per_sec"] == 8.0 and g.stats["load_sec"] == 30.0
    assert g.stats["attempts"] == 1 and g.stats["errors"] == []


@pytest.mark.parametrize("first", [503, "{깨진 json", httpx.ReadTimeout("t"), httpx.ConnectError("c")])
def test_retry_once_on_transient_error(first):
    fake = FakeOllama([first, comments(50)])
    sleeps: list = []
    g = gen(client(fake), sleeps)
    assert g.stats["attempts"] == 2 and len(g.stats["errors"]) == 1
    assert sleeps == [10]


def test_gives_up_after_one_retry():
    fake = FakeOllama([503, 503, comments(50)])
    with pytest.raises(llm.LLMError) as e:
        gen(client(fake))
    assert e.value.reason == "http_503" and "시도 2회" in str(e.value)
    assert len(fake.chat_bodies()) == 2


def test_no_retry_on_404():
    fake = FakeOllama([404, comments(50)])
    with pytest.raises(llm.LLMError):
        gen(client(fake))
    assert len(fake.chat_bodies()) == 1


def test_missing_comments_key_is_bad_json():
    fake = FakeOllama(['{"items": []}', '{"items": []}'])
    with pytest.raises(llm.LLMError) as e:
        gen(client(fake))
    assert e.value.reason == "bad_json"
