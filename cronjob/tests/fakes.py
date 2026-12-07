"""가짜 Ollama(Caddy 뒤) · 가짜 플랫폼 API — httpx.MockTransport. 실제 서버·토큰 불필요."""
from __future__ import annotations

import json
from typing import Any

import httpx

TOKEN = "test-token-0123456789"


def comments(n: int, intent_of=lambda i: i % 2) -> list[dict[str, Any]]:
    return [{"text": f"테스트 댓글 번호 {i} 입니다", "intent": intent_of(i)} for i in range(n)]


class FakeOllama:
    """chat_replies 를 차례로 돌려준다. 원소가 Exception 이면 raise, int 면 그 상태코드, list 면 정상 응답."""

    def __init__(self, chat_replies: list[Any] | None = None, models=("exaone3.5:2.4b",),
                 version_status: int = 200) -> None:
        self.chat_replies = list(chat_replies or [])
        self.models = models
        self.version_status = version_status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401)
        path = request.url.path
        if path == "/api/version":
            return httpx.Response(self.version_status, json={"version": "0.40.19"})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": m, "model": m} for m in self.models]})
        if path == "/api/chat":
            reply = self.chat_replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            if isinstance(reply, int):
                return httpx.Response(reply)
            if isinstance(reply, str):          # 그대로 content 로 (깨진 JSON 시험)
                content = reply
            else:
                content = json.dumps({"comments": reply}, ensure_ascii=False)
            return httpx.Response(200, json={
                "message": {"role": "assistant", "content": content},
                "done_reason": "stop", "eval_count": 2000, "eval_duration": 250_000_000_000,
                "prompt_eval_count": 900, "load_duration": 30_000_000_000,
            })
        return httpx.Response(404)

    def chat_bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests if r.url.path == "/api/chat"]


class FakePlatform:
    """predict: verdict(text) → (label, proba). saved=False 로 DB 장애 흉내. fail_texts 는 500."""

    def __init__(self, verdict=None, saved: bool = True, fail_texts: set[str] | None = None,
                 label_status: int = 200) -> None:
        self.verdict = verdict or (lambda text: (1, 0.9) if "주의" in text else (0, 0.1))
        self.saved = saved
        self.fail_texts = fail_texts or set()
        self.label_status = label_status
        self.predicted: list[str] = []
        self.labels: list[tuple[str, int]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        if path == "/api/v1/comments/predict":
            text = body["text"]
            self.predicted.append(text)
            if text in self.fail_texts:
                return httpx.Response(500)
            label, proba = self.verdict(text)
            item_id = f"id-{len(self.predicted)}" if self.saved else None
            return httpx.Response(200, json={
                "text": text, "label": label, "toxic_proba": proba, "uncertain": 0.4 <= proba <= 0.6,
                "id": item_id, "saved": self.saved,
            })
        if path.startswith("/api/v1/feedback/") and path.endswith("/label"):
            self.labels.append((path.split("/")[4], body["true_label"]))
            return httpx.Response(self.label_status)
        return httpx.Response(404)
