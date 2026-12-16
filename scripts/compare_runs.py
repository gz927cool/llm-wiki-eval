# -*- coding: utf-8 -*-
"""两份跑分留档对读 + 噪声带自动标注（R5）。

输入是 deepeval 套件的评分留档（`deepeval test run --output` 产出的 score
JSON，历史先例 tests/evals/.tmp/e2e/score_b2.json / score_c2.json——全量轮
跑分由套件消费 runner 的 JSONL 产出，本脚本只对读两份跑分，不自己跑分）。
逐指标求均值、比对组间差与噪声带（tests/evals/baselines/bands.json，按
(dataset, metric) 参数化）：
- 差 < 带宽 → "噪声区不可判"，不输出优劣结论（单次跑分是常态后的主防线）；
- 无带记录的 (dataset, metric) 组合 → "无噪声带记录，不可自动判"，同样拒判；
- 差 ≥ 带宽才输出谁优于谁。
复跑按需不强制（R6）：要复跑就再跑一轮 run_e2e.py，时间戳留档两份并存后
用本脚本对读。

用法（仓库根）：
  .venv/Scripts/python.exe tests/evals/scripts/compare_runs.py frames_small \
      tests/evals/.tmp/e2e/score_b2.json tests/evals/.tmp/e2e/score_c2.json
"""
import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
DEFAULT_BANDS = os.path.join(EVALS, "baselines", "bands.json")

NOISE_TEXT = "噪声区不可判"          # 差 < 带宽：不可作为优劣结论
NO_BAND_TEXT = "无噪声带记录，不可自动判"  # 带库未覆盖该组合：拒绝自动标注


def load_bands(path: str) -> dict[tuple[str, str], float]:
    """带文件 {bands: {dataset: {metric: 带宽}}} → 展平 (dataset, metric) → 带宽。"""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f).get("bands", {})
    return {(ds, m): float(v) for ds, metrics in raw.items()
            for m, v in metrics.items()}


def metric_means(score: dict) -> dict[str, float]:
    """deepeval score JSON 的 metricsScores 逐指标求均值。

    裁判指标名带 " [GEval]" 之类尾缀，剥掉后与带库/指标面的裸名对齐；
    scores 为空（errors 路径）跳过该指标，不除零。
    """
    means = {}
    for entry in score.get("metricsScores", []):
        scores = entry.get("scores") or []
        if not scores:
            continue
        name = entry.get("metric", "?").split(" [")[0]
        means[name] = sum(scores) / len(scores)
    return means


def judge(dataset: str, means_a: dict[str, float], means_b: dict[str, float],
          bands: dict[tuple[str, str], float]) -> list[dict]:
    """逐指标比对组间差与噪声带，返回判读行（纯函数，不打分数值以外的折扣）。

    verdict ∈ {noise, no_band, decisive}；winner 仅 decisive 时非 None
    （"A"/"B" 指传入的两组均值）。noise/no_band 一律不出优劣结论。
    """
    rows = []
    for metric in sorted(set(means_a) & set(means_b)):
        a, b = means_a[metric], means_b[metric]
        diff = abs(b - a)
        band = bands.get((dataset, metric))
        if band is None:
            verdict, winner, text = "no_band", None, NO_BAND_TEXT
        elif diff < band:
            verdict, winner = "noise", None
            text = f"{NOISE_TEXT}（差 {diff:.3f} < 带宽 {band}）"
        else:
            winner = "B" if b > a else "A"
            verdict = "decisive"
            text = f"{diff:.3f} ≥ 带宽 {band}：{winner} 组优于 {'A' if winner == 'B' else 'B'} 组"
        rows.append({"metric": metric, "a": a, "b": b, "diff": diff,
                     "band": band, "verdict": verdict, "winner": winner,
                     "text": text})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dataset", help="带库键：如 frames_small")
    ap.add_argument("score_a", help="A 组评分留档（deepeval score JSON）")
    ap.add_argument("score_b", help="B 组评分留档（deepeval score JSON）")
    args = ap.parse_args()

    bands = load_bands(DEFAULT_BANDS)  # KTD6：带唯一存储 baselines/bands.json
    with open(args.score_a, encoding="utf-8") as f:
        means_a = metric_means(json.load(f))
    with open(args.score_b, encoding="utf-8") as f:
        means_b = metric_means(json.load(f))

    rows = judge(args.dataset, means_a, means_b, bands)
    if not rows:
        print("✖ 两份留档无共同指标，无法对读")
        return 1
    print(f"对读 {args.score_a}（A）vs {args.score_b}（B）｜带库 {DEFAULT_BANDS}")
    for r in rows:
        band_s = f"{r['band']}" if r["band"] is not None else "（无）"
        print(f"  {r['metric']:<24} A={r['a']:.3f} B={r['b']:.3f} "
              f"差={r['diff']:.3f} 带宽={band_s:<6} → {r['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
