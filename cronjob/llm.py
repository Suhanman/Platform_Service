"""미니 PC LLM 호출 — Caddy(TLS · IP 제한 · 토큰 · 경로 허용) 뒤의 Ollama.

허용 경로: /api/version, /api/tags, /api/chat (llm/Caddyfile)
요청은 회차당 1회(50문장), 실패 시 재시도 1회 — first_step_plan.md 3-6-4, 결정 12
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx


class LLMError(Exception):
    """reason: 종료 메시지·집계용 짧은 코드 / retryable: 재시도하면 나아질 수 있는 오류인가."""

    def __init__(self, reason: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.reason = reason
        self.retryable = retryable


@dataclass
class Generation:
    comments: list[Any]
    stats: dict[str, Any] = field(default_factory=dict)


def _sec(ns: Any) -> float | None:
    return round(ns / 1e9, 2) if isinstance(ns, (int, float)) else None


def _stats(data: dict[str, Any], wall: float) -> dict[str, Any]:
    """Ollama 응답의 측정값 → 처리량 (PoC 와 운영에서 같은 지표)."""
    eval_count = data.get("eval_count")
    eval_sec = _sec(data.get("eval_duration"))
    tps = round(eval_count / eval_sec, 2) if eval_count and eval_sec else None
    return {
        "seconds": round(wall, 1),
        "load_sec": _sec(data.get("load_duration")),
        "prompt_tokens": data.get("prompt_eval_count"),
        "eval_tokens": eval_count,
        "tokens_per_sec": tps,
        "done_reason": data.get("done_reason"),
    }


class LLMClient:
    def __init__(self, base_url: str, token: str, model: str, timeout_sec: float,
                 transport: httpx.BaseTransport | None = None) -> None:
        self.model = model
        self._http = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(timeout_sec, connect=10.0),
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, **kw: Any) -> httpx.Response:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.TimeoutException as e:
            raise LLMError("timeout", f"{path} 시간 초과 ({type(e).__name__})", retryable=True) from None
        except httpx.TransportError as e:
            raise LLMError("connect", f"{path} 연결 실패 ({type(e).__name__})", retryable=True) from None
        code = r.status_code
        if code < 400:
            return r
        if code == 401:
            raise LLMError("http_401", "토큰 거부 — Secret mentor-llm 의 LLM_TOKEN 과 미니 PC .env 확인", retryable=False)
        if code == 403:
            raise LLMError("http_403", "출발지 IP 거부 — 미니 PC .env 의 CLUSTER_PUBLIC_IP 확인", retryable=False)
        if code == 404:
            raise LLMError("http_404", f"{path} 없음 — Caddy 허용 경로·모델 이름 확인", retryable=False)
        # 429·5xx: 대기열 가득(OLLAMA_MAX_QUEUE)·일시 장애 → 재시도 가치 있음
        raise LLMError(f"http_{code}", f"{path} 응답 {code}", retryable=code == 429 or code >= 500)

    def check(self) -> str:
        """회차 시작 전 확인 (fail fast): 서버 응답 + 모델 존재. 반환: Ollama 버전."""
        try:
            version = self._request("GET", "/api/version").json().get("version", "?")
            models = self._request("GET", "/api/tags").json().get("models") or []
        except ValueError:
            raise LLMError("bad_response", "LLM 서버 응답이 JSON 이 아님", retryable=False) from None
        names = {m.get(k) for m in models if isinstance(m, dict) for k in ("name", "model")}
        want = self.model if ":" in self.model else f"{self.model}:latest"   # Ollama: 태그 생략 = latest
        if self.model not in names and want not in names:
            raise LLMError("model_missing", f"모델 {self.model} 없음 — 미니 PC 에서 ollama pull 필요", retryable=False)
        return str(version)

    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any], temperature: float) -> Generation:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,                       # 응답 한 번에 — 측정값(eval_count 등) 포함
            "format": schema,
            "options": {"temperature": temperature},
        }
        t0 = time.monotonic()
        r = self._request("POST", "/api/chat", json=body)
        try:
            data = r.json()
        except ValueError:
            raise LLMError("bad_response", "/api/chat 응답이 JSON 이 아님", retryable=True) from None
        stats = _stats(data, time.monotonic() - t0)
        content = (data.get("message") or {}).get("content") or ""
        try:
            parsed = json.loads(content)
        except ValueError:
            # done_reason=length 면 컨텍스트(OLLAMA_CONTEXT_LENGTH) 부족으로 잘린 것
            raise LLMError("bad_json", f"생성 결과 JSON 파싱 실패 (done_reason={stats['done_reason']})",
                           retryable=True) from None
        comments = parsed.get("comments") if isinstance(parsed, dict) else None
        if not isinstance(comments, list):
            raise LLMError("bad_json", "생성 결과에 comments 배열 없음", retryable=True)
        return Generation(comments, stats)


def generate(client: LLMClient, messages: list[dict[str, str]], schema: dict[str, Any], temperature: float,
             *, retries: int = 1, wait_sec: float = 10.0,
             sleep: Callable[[float], None] = time.sleep) -> Generation:
    """chat + 재시도. 재시도 불가 오류(인증·IP·경로)는 바로 실패. stats 에 attempts·errors 기록."""
    errors: list[str] = []
    for attempt in range(1, retries + 2):
        try:
            gen = client.chat(messages, schema, temperature)
        except LLMError as e:
            errors.append(e.reason)
            if not e.retryable or attempt > retries:
                e.args = (f"{e.args[0]} (시도 {attempt}회: {', '.join(errors)})",)
                raise
            sleep(wait_sec)
            continue
        gen.stats.update(attempts=attempt, errors=errors)
        return gen
    raise AssertionError("unreachable")
