"""환경변수 → 설정. 값 검사는 여기서 한 번에 (잘못된 설정은 LLM 을 부르기 전에 실패).

설계: prjoect_Develop/first_step_plan.md 6장 (CronJob 설정 표)
"""
from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_API_URL = "http://mentor-api.mentor.svc.cluster.local:8000"   # 클러스터 내부 — Basic Auth 를 거치지 않음


class ConfigError(Exception):
    pass


def _str(env: dict[str, str], key: str, default: str | None = None) -> str:
    v = (env.get(key) or "").strip()
    if v:
        return v
    if default is None:
        raise ConfigError(f"{key} 가 비어 있음")
    return default


def _url(env: dict[str, str], key: str, default: str | None = None) -> str:
    v = _str(env, key, default).rstrip("/")
    if not v.startswith(("http://", "https://")):
        raise ConfigError(f"{key} 는 http(s) 주소여야 함")
    return v


def _num(env: dict[str, str], key: str, default: float, cast, lo: float, hi: float):
    raw = (env.get(key) or "").strip()
    try:
        v = cast(raw) if raw else cast(default)
    except ValueError:
        raise ConfigError(f"{key} 숫자 형식 오류: {raw!r}") from None
    if not lo <= v <= hi:
        raise ConfigError(f"{key} 는 {lo}~{hi} 범위여야 함: {v}")
    return v


def _bool(env: dict[str, str], key: str, default: bool) -> bool:
    raw = (env.get(key) or "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{key} 는 true/false: {raw!r}")


@dataclass(frozen=True)
class Settings:
    api_url: str
    llm_url: str
    llm_token: str
    llm_model: str
    batch_size: int = 50              # 회차당 댓글 수
    toxic_ratio: float = 0.5          # 생성 요청 중 주의(1) 비율
    temperature: float = 0.9          # 소형 모델의 같은 문장 반복 완화
    interval_sec: float = 1.0         # predict 요청 간격 — 모델 서버 몰림 방지 (B6)
    llm_timeout_sec: float = 600.0    # Caddy read_timeout 10m 과 맞춤
    llm_retry_wait_sec: float = 10.0
    api_timeout_sec: float = 15.0
    auto_label: bool = False          # 정답은 사람만 (결정 6 개정 2026-12-07) — true 는 쓰지 않음
    fail_ratio: float = 0.2           # 전송·저장 실패가 이 비율을 넘으면 exit 1
    job_name: str | None = None
    termination_log: str = "/dev/termination-log"

    def __repr__(self) -> str:        # 로그·예외에 토큰이 찍히지 않게
        return f"Settings(llm_url={self.llm_url!r}, llm_model={self.llm_model!r}, api_url={self.api_url!r})"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        e = dict(os.environ if env is None else env)
        return cls(
            api_url=_url(e, "API_URL", DEFAULT_API_URL),
            llm_url=_url(e, "LLM_URL"),
            llm_token=_str(e, "LLM_TOKEN"),
            llm_model=_str(e, "LLM_MODEL"),
            batch_size=_num(e, "BATCH_SIZE", 50, int, 1, 100),
            toxic_ratio=_num(e, "TOXIC_RATIO", 0.5, float, 0.0, 1.0),
            temperature=_num(e, "TEMPERATURE", 0.9, float, 0.0, 2.0),
            interval_sec=_num(e, "INTERVAL_SEC", 1.0, float, 0.0, 60.0),
            llm_timeout_sec=_num(e, "LLM_TIMEOUT_SEC", 600, float, 10, 1800),
            llm_retry_wait_sec=_num(e, "LLM_RETRY_WAIT_SEC", 10, float, 0, 300),
            api_timeout_sec=_num(e, "API_TIMEOUT_SEC", 15, float, 1, 120),
            auto_label=_bool(e, "AUTO_LABEL", False),
            fail_ratio=_num(e, "FAIL_RATIO", 0.2, float, 0.0, 1.0),
            job_name=(e.get("JOB_NAME") or "").strip() or None,
            termination_log=_str(e, "TERMINATION_LOG", "/dev/termination-log"),
        )
