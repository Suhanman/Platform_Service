"""고정 평가셋 eval.csv 만들기 (k8sapimd/train.md 4-3) — 한 번만 실행해 NFS /csv/eval.csv 로 복사한다.

    python make_eval.py                      # data/seed.csv → data/eval.csv
    python make_eval.py --seed x.csv --out y.csv
    python make_eval.py --source dataset-20261215-120000.csv --out eval-v2.csv   # 감정 분류 평가셋 (sentiment_plan.md 0-2 T2)

seed.csv 를 가이드와 같은 설정(test_size 0.2, random_state 42, stratify)으로 나눈 평가용 92행.
→ 기존 모델(model_v1)의 평가 데이터와 같은 문장이라 기준 지표가 이어진다.
eval.csv 는 바꾸지 않는다 (바꾸면 버전 간 지표 비교가 무의미 — 학습 Job 이 sha256 을 기록).
※ 예외 1회 (2026-12-15): 라벨 기준이 '무례' → '긍정/부정' 으로 바뀌어 seed 출신 평가셋이 무효 →
  DB 사람 정답(--source)으로 새로 만든다. 기존 파일은 NFS 에 eval-v1-toxic.csv 로 보관.
"""

from __future__ import annotations

import argparse
import csv
import pathlib

import pandas as pd

from train import PARAMS, split_eval


def clean_source(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int]]:
    """피드백 데이터셋 정리 — 같은 문장이 평가셋에 두 번 들어가거나 라벨이 엇갈리는 것을 막는다.

    - 앞뒤 공백 제거 후 같은 문장 + 같은 라벨 → 하나만 남김
    - 같은 문장인데 라벨이 다른 것(사람 판단이 갈림) → 전부 제외 (시험지 정답이 모호)
    """
    d = df.copy()
    d["text"] = d["text"].astype(str).str.strip()
    d = d[d["text"] != ""]
    n0 = len(d)
    conflict = d.groupby("text")["label"].nunique()
    conflict_texts = set(conflict[conflict > 1].index)
    d = d[~d["text"].isin(conflict_texts)]
    n1 = len(d)
    d = d.drop_duplicates(subset=["text"], keep="first")
    return d, {"rows_in": n0, "conflict_texts": len(conflict_texts), "conflict_rows": n0 - n1,
               "duplicate_rows": n1 - len(d), "rows_out": len(d)}


def make_eval(seed: pathlib.Path, out: pathlib.Path, source: pathlib.Path | None = None) -> int:
    """seed(기본) 또는 source(피드백 데이터셋 csv) → 같은 분할 설정의 평가용 20%."""
    df = pd.read_csv(source or seed, dtype={"text": str}, keep_default_na=False)
    if source is not None:
        df, stats = clean_source(df)
        print("정리:", stats)
        print("라벨 분포 (정리 후):", df["label"].value_counts().sort_index().to_dict())
    _, test = split_eval(df, PARAMS)
    test = test.sort_index()   # seed 순서 유지 (사람이 비교하기 쉽게)
    out.parent.mkdir(parents=True, exist_ok=True)
    # seed.csv 와 같은 모양: label 은 따옴표 없이, text 는 따옴표
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_NONNUMERIC, lineterminator="\n")
        f.write("label,text\n")
        for label, text in zip(test["label"].astype(int), test["text"]):
            w.writerow([label, text])
    return len(test)


def main() -> None:
    here = pathlib.Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="고정 평가셋 eval.csv 생성")
    ap.add_argument("--seed", type=pathlib.Path, default=here / "data" / "seed.csv")
    ap.add_argument("--out", type=pathlib.Path, default=here / "data" / "eval.csv")
    ap.add_argument("--source", type=pathlib.Path, default=None,
                    help="피드백 데이터셋 csv (SEED_FILE 빈 값으로 만든 dataset-*.csv). 주면 seed 대신 사용, 중복·라벨 충돌 정리")
    args = ap.parse_args()
    n = make_eval(args.seed, args.out, args.source)
    print("saved:", args.out, f"({n}행)", "라벨:", pd.read_csv(args.out)["label"].value_counts().sort_index().to_dict())


if __name__ == "__main__":
    main()
