import json
import random

import httpx

import main
import send
from checks import Comment
from config import Settings
from fakes import TOKEN, FakeOllama, FakePlatform, comments
import llm


def platform(fake: FakePlatform) -> send.PlatformClient:
    return send.PlatformClient("http://mentor-api.test:8000", 15, transport=httpx.MockTransport(fake))


def run_send(fake: FakePlatform, items: list[Comment], auto_label: bool = True) -> dict:
    sleeps: list = []
    out = send.send_all(platform(fake), items, auto_label=auto_label, interval_sec=1, sleep=sleeps.append)
    assert sleeps == [1] * (len(items) - 1)          # 순차 + 간격 (첫 요청 전에는 쉬지 않음)
    return out


# ---- 3-5 라벨 규칙 ---------------------------------------------------------------------------------

def test_label_rule_three_cases():
    fake = FakePlatform(verdict=lambda t: {"일치": (0, 0.1), "애매": (0, 0.5), "불일치": (1, 0.9)}[t])
    out = run_send(fake, [Comment("일치", 0), Comment("애매", 0), Comment("불일치", 0)])
    assert fake.labels == [("id-1", 0)]               # 일치 + 확신만 자동 라벨
    assert out["auto_labeled"] == 1 and out["human_pending"] == 2
    assert out["human_reasons"] == {"uncertain": 1, "mismatch": 1}
    assert out["uncertain"] == 1 and out["match_rate"] == round(2 / 3, 3)


def test_auto_label_is_always_equal_to_prediction():
    """자동 라벨 = 판정 → 피드백 '오답' 필터에는 사람 라벨만 남는다 (결정 6·7 의 전제)."""
    fake = FakePlatform(verdict=lambda t: (int(t[-1]), 0.05 if t[-1] == "0" else 0.95))
    run_send(fake, [Comment(f"문장{i}{i % 2}", i % 2) for i in range(6)] + [Comment("반대1", 0)])
    for item_id, true_label in fake.labels:
        idx = int(item_id.split("-")[1]) - 1
        assert true_label == int(fake.predicted[idx][-1])


def test_auto_label_off_sends_all_to_human():
    fake = FakePlatform()
    out = run_send(fake, [Comment("정상 문장", 0)], auto_label=False)
    assert fake.labels == [] and out["human_reasons"] == {"auto_label_off": 1}


def test_not_saved_is_not_labeled():
    fake = FakePlatform(saved=False)
    out = run_send(fake, [Comment("정상 문장", 0)])
    assert out["not_saved"] == 1 and fake.labels == [] and out["sent_ok"] == 1


def test_predict_failure_and_label_conflict_counted():
    fake = FakePlatform(fail_texts={"실패"}, label_status=409)
    out = run_send(fake, [Comment("실패", 0), Comment("정상 문장", 0)])
    assert out["failed"] == {"http_500": 1} and out["label_conflict"] == 1 and out["auto_labeled"] == 0


# ---- main.run 전체 흐름 ------------------------------------------------------------------------------

def settings(tmp_path, **kw) -> Settings:
    env = {"LLM_URL": "https://llm.example", "LLM_TOKEN": TOKEN, "LLM_MODEL": "exaone3.5:2.4b",
           "INTERVAL_SEC": "0", "TERMINATION_LOG": str(tmp_path / "term.log"), "JOB_NAME": "traffic-123"}
    return Settings.from_env({**env, **{k.upper(): str(v) for k, v in kw.items()}})


def run_main(s: Settings, ollama: FakeOllama, plat: FakePlatform):
    lc = llm.LLMClient(s.llm_url, s.llm_token, s.llm_model, 600, transport=httpx.MockTransport(ollama))
    return main.run(s, lc, platform(plat), rng=random.Random(0), sleep=lambda x: None)


def test_run_ok(tmp_path):
    ollama = FakeOllama([comments(50)])
    plat = FakePlatform()
    summary, code = run_main(settings(tmp_path), ollama, plat)
    assert code == 0 and summary["ok"] is True and summary["status"] == "ok"
    assert len(plat.predicted) == 50
    assert summary["check"]["kept"] == 50 and summary["send"]["sent_ok"] == 50
    assert summary["llm"]["attempts"] == 1 and summary["job"] == "traffic-123"
    assert summary["prompt"]["normal"] == 25


def test_run_skips_when_llm_down(tmp_path):
    plat = FakePlatform()
    summary, code = run_main(settings(tmp_path), FakeOllama(version_status=502), plat)
    assert code == 1 and summary["status"] == "skipped" and summary["reason"] == "http_502"
    assert plat.predicted == []                       # 결정 5: 이 회차는 트래픽 0건


def test_run_fails_when_nothing_valid(tmp_path):
    summary, code = run_main(settings(tmp_path), FakeOllama([[{"text": "", "intent": 0}]]), FakePlatform())
    assert code == 1 and summary["reason"] == "no_valid_comments"


def test_run_fails_over_fail_ratio(tmp_path):
    items = comments(10)
    plat = FakePlatform(fail_texts={c["text"] for c in items[:3]})       # 30% > 20%
    summary, code = run_main(settings(tmp_path, batch_size=10), FakeOllama([items]), plat)
    assert code == 1 and summary["reason"] == "send_failed"
    plat2 = FakePlatform(fail_texts={items[0]["text"]})                 # 10% ≤ 20%
    _, code2 = run_main(settings(tmp_path, batch_size=10), FakeOllama([items]), plat2)
    assert code2 == 0


def test_db_down_counts_as_failure(tmp_path):
    summary, code = run_main(settings(tmp_path), FakeOllama([comments(50)]), FakePlatform(saved=False))
    assert code == 1 and summary["send"]["not_saved"] == 50


# ---- 종료 메시지 ----------------------------------------------------------------------------------

def test_termination_line_fits_and_hides_token(tmp_path):
    summary, _ = run_main(settings(tmp_path), FakeOllama([comments(50)]), FakePlatform())
    line = main.to_line(summary)
    assert len(line.encode()) <= main.TERMINATION_MAX and TOKEN not in line
    assert json.loads(line)["ok"] is True


def test_termination_line_drops_details_when_too_long():
    big = {"ok": True, "status": "ok", "send": {"x": 1}, "prompt": {"pad": "가" * 3000}, "check": {"pad": "나" * 3000}}
    out = json.loads(main.to_line(big))
    assert "prompt" not in out and "send" in out


def test_main_config_error_writes_termination(tmp_path, monkeypatch, capsys):
    for k in ("LLM_URL", "LLM_TOKEN", "LLM_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TERMINATION_LOG", str(tmp_path / "t.log"))
    assert main.main() == 1
    out = json.loads((tmp_path / "t.log").read_text(encoding="utf-8"))
    assert out == {"ok": False, "status": "failed", "reason": "config", "error": "LLM_URL 가 비어 있음"}


def test_default_run_never_writes_labels(tmp_path):
    """결정 6 (2026-12-07 개정): 기본 설정의 CronJob 은 정답(true_label)을 절대 쓰지 않는다."""
    plat = FakePlatform()
    summary, code = run_main(settings(tmp_path), FakeOllama([comments(50)]), plat)
    assert code == 0 and plat.labels == []
    assert summary["send"]["auto_labeled"] == 0 and summary["send"]["human_pending"] == 50
