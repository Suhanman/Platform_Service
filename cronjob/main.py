"""댓글 트래픽 CronJob — 미니 PC LLM 이 댓글 50개를 만들고, 플랫폼 서버에 순차 전송한다.

설계: prjoect_Develop/first_step_plan.md (3-2 회차 흐름, 3-5 라벨 규칙, 4장 결과 확인, 6장 1단계)

  1. LLM 확인        GET /api/version, /api/tags  → 실패 시 이 회차 건너뜀 (결정 5)
  2. 생성             POST /api/chat 1회 (재시도 1회)   — 1단계는 탐색 몫만
  3. 검사             형식 · 길이 · 중복 · 개수
  4. 전송 · 라벨      POST /api/v1/comments/predict → 3-5 규칙 → POST /api/v1/feedback/{id}/label
  5. 요약             종료 메시지(/dev/termination-log) 한 줄 JSON → 플랫폼 화면 · 파드 상태에서 확인

exit 0 = 정상 / 1 = 건너뜀·실패 (Job Failed 로 표시 → 플랫폼 Job 결과 메트릭)
"""
from __future__ import annotations

import json
import os
import random
import sys
import time
from typing import Any, Callable

import checks
import llm
import prompt
import send
from config import ConfigError, Settings

TERMINATION_MAX = 4000      # 쿠버네티스 종료 메시지 상한 4096 바이트


def run(s: Settings, llm_client: llm.LLMClient, platform: send.PlatformClient, *,
        rng: random.Random, sleep: Callable[[float], None] = time.sleep) -> tuple[dict[str, Any], int]:
    summary: dict[str, Any] = {"ok": False, "status": "failed", "job": s.job_name, "model": s.llm_model}

    # 1·2. LLM — 여기서 실패하면 이 회차는 트래픽 0건 (결정 5: 건너뛰고 실패로 표시)
    try:
        summary["ollama"] = llm_client.check()
        messages, summary["prompt"] = prompt.build(s.batch_size, s.toxic_ratio, rng)
        gen = llm.generate(llm_client, messages, prompt.schema(s.batch_size), s.temperature,
                           retries=1, wait_sec=s.llm_retry_wait_sec, sleep=sleep)
    except llm.LLMError as e:
        summary.update(status="skipped", reason=e.reason, error=str(e))
        return summary, 1
    summary["llm"] = gen.stats

    # 3. 검사
    comments, summary["check"] = checks.clean(gen.comments, s.batch_size)
    if not comments:
        summary.update(reason="no_valid_comments", error="보낼 수 있는 댓글이 없음")
        return summary, 1

    # 4. 전송 · 라벨
    result = send.send_all(platform, comments, auto_label=s.auto_label, interval_sec=s.interval_sec, sleep=sleep)
    summary["send"] = result
    bad = sum(result["failed"].values()) + result["not_saved"]          # 저장까지 돼야 운영 데이터
    if bad / result["attempted"] > s.fail_ratio:
        summary.update(reason="send_failed", error=f"전송·저장 실패 {bad}/{result['attempted']} > {s.fail_ratio}")
        return summary, 1

    summary.update(ok=True, status="ok")
    return summary, 0


def to_line(summary: dict[str, Any]) -> str:
    """종료 메시지 한 줄. 상한을 넘으면 세부 항목부터 뺀다."""
    line = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    for key in ("prompt", "check", "llm"):
        if len(line.encode()) <= TERMINATION_MAX:
            break
        summary = {k: v for k, v in summary.items() if k != key}
        line = json.dumps(summary, ensure_ascii=False, separators=(",", ":"))
    return line


def report(path: str, line: str) -> None:
    print(line, flush=True)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass                                    # 로컬 실행 등 — 표준 출력에는 남음


def main() -> int:
    try:
        s = Settings.from_env()
    except ConfigError as e:
        path = os.getenv("TERMINATION_LOG") or "/dev/termination-log"
        report(path, to_line({"ok": False, "status": "failed", "reason": "config", "error": str(e)}))
        return 1
    llm_client = llm.LLMClient(s.llm_url, s.llm_token, s.llm_model, s.llm_timeout_sec)
    platform = send.PlatformClient(s.api_url, s.api_timeout_sec)
    try:
        summary, code = run(s, llm_client, platform, rng=random.Random())
    finally:
        llm_client.close()
        platform.close()
    report(s.termination_log, to_line(summary))
    return code


if __name__ == "__main__":
    sys.exit(main())
