"""플랫폼 서버로 전송 + 3-5 라벨 규칙 (first_step_plan.md 3-5, 결정 6).

  predict 결과                         처리
  의도 = 판정, uncertain 아님            자동 라벨 (true_label = 의도)
  uncertain (서버 기준 0.4~0.6)          사람 대기
  의도 ≠ 판정                           사람 대기 — 모델이 틀렸는지 LLM 이 틀렸는지 모름

자동 라벨은 항상 true_label = pred_label → 피드백 화면의 '오답(wrong)' 에는 사람 라벨만 남는다.
전송은 순차 + 간격 (모델 서버 몰림·타임아웃 방지, B6).
"""
from __future__ import annotations

import time
from collections import Counter
from typing import Any, Callable

import httpx

from checks import Comment


class PlatformClient:
    def __init__(self, base_url: str, timeout_sec: float, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=timeout_sec, transport=transport)

    def close(self) -> None:
        self._http.close()

    def predict(self, text: str) -> httpx.Response:
        return self._http.post("/api/v1/comments/predict", json={"text": text})

    def label(self, item_id: str, true_label: int) -> httpx.Response:
        return self._http.post(f"/api/v1/feedback/{item_id}/label", json={"true_label": true_label})


def _err(e: Exception) -> str:
    if isinstance(e, httpx.TimeoutException):
        return "timeout"
    if isinstance(e, httpx.TransportError):
        return "connect"
    return type(e).__name__


def send_all(client: PlatformClient, comments: list[Comment], *, auto_label: bool, interval_sec: float,
             sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    failed: Counter[str] = Counter()          # 분류 요청 실패 사유
    human: Counter[str] = Counter()           # 사람 대기 사유
    sent_ok = not_saved = matched = uncertain = auto_labeled = label_conflict = label_failed = 0
    latencies: list[float] = []

    for i, c in enumerate(comments):
        if i and interval_sec:
            sleep(interval_sec)
        t0 = clock()
        try:
            r = client.predict(c.text)
        except httpx.HTTPError as e:
            failed[_err(e)] += 1
            continue
        latencies.append(clock() - t0)
        if r.status_code != 200:
            failed[f"http_{r.status_code}"] += 1
            continue
        try:
            res = r.json()
            label = int(res["label"])
        except (ValueError, KeyError, TypeError):
            failed["bad_response"] += 1
            continue
        sent_ok += 1
        is_uncertain = bool(res.get("uncertain"))
        uncertain += is_uncertain
        match = label == c.intent
        matched += match

        item_id = res.get("id")
        if not res.get("saved") or not item_id:
            not_saved += 1                    # DB 장애 — 분류는 됐지만 재학습 데이터로 남지 않음
            continue
        if is_uncertain:
            human["uncertain"] += 1
        elif not match:
            human["mismatch"] += 1
        elif not auto_label:
            human["auto_label_off"] += 1
        else:
            try:
                lr = client.label(str(item_id), c.intent)
            except httpx.HTTPError:
                label_failed += 1
                continue
            if lr.status_code == 200:
                auto_labeled += 1
            elif lr.status_code == 409:
                label_conflict += 1           # 이미 라벨 있음 (한 번만 저장되는 규칙)
            else:
                label_failed += 1

    attempted = len(comments)
    return {
        "attempted": attempted,
        "sent_ok": sent_ok,
        "failed": dict(failed),
        "not_saved": not_saved,
        "uncertain": uncertain,
        "match_rate": round(matched / sent_ok, 3) if sent_ok else None,   # 의도 대비 모델 판정 일치율
        "auto_labeled": auto_labeled,
        "human_pending": sum(human.values()),
        "human_reasons": dict(human),
        "label_conflict": label_conflict,
        "label_failed": label_failed,
        "avg_latency_ms": round(sum(latencies) / len(latencies) * 1000, 1) if latencies else None,
    }
