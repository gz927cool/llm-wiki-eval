# -*- coding: utf-8 -*-
"""噪声带判读与轮末留档纯函数单测（R5/R6，U3 Test Scenarios）。

三组断言（无沙箱无裁判，先例 test_quota_guard.py）：
- 组间差小于带阈值即标注"噪声区不可判"，不输出优劣结论（AE1）；
- 无带记录的 (dataset, metric) 组合拒绝自动标注，输出"无噪声带记录，不可自动判"；
- 同一评测配置两次运行的时间戳留档两份并存（KTD5）。

带的读写一律走 tmp_path，不写真库 tests/evals/baselines/bands.json；
对真文件仅有一条只读断言（守入库种子值不被无声改坏）。
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "scripts"))
from compare_runs import judge, load_bands, metric_means  # noqa: E402
import run_e2e  # noqa: E402  write_archive 的留档目的地是模块级 ARCHIVE_DIR，测试需改指它
from run_e2e import write_archive  # noqa: E402

BANDS_PATH = os.path.join(_HERE, "baselines", "bands.json")


def _bands(tmp_path, bands: dict) -> str:
    """tmp_path 下造一份带文件，返回路径。"""
    p = tmp_path / "bands.json"
    p.write_text(json.dumps({"bands": bands}, ensure_ascii=False, indent=1),
                 encoding="utf-8")
    return str(p)


# ---------- load_bands ----------

def test_load_bands_flattens_to_dataset_metric(tmp_path):
    """带文件按 dataset→metric 嵌套存储，装载后展平为 (dataset, metric) → 带宽。"""
    bands = load_bands(_bands(tmp_path, {"frames_small": {"DocRecall@8": 0.07}}))
    assert bands[("frames_small", "DocRecall@8")] == 0.07


def test_load_bands_real_file_readonly():
    """只读守入库种子：真 bands.json 可装载，frames_small 的 DocRecall@8 带在。"""
    bands = load_bands(BANDS_PATH)
    assert ("frames_small", "DocRecall@8") in bands
    assert bands[("frames_small", "DocRecall@8")] == 0.07


# ---------- judge（R5 判读核心）----------

def test_diff_below_band_marks_noise_ae1(tmp_path):
    """AE1：DocRecall 差 0.03 小于带宽 0.07 → 噪声区不可判，不输出优劣。"""
    bands = load_bands(_bands(tmp_path, {"frames_small": {"DocRecall@8": 0.07}}))
    rows = judge("frames_small", {"DocRecall@8": 0.66}, {"DocRecall@8": 0.69}, bands)
    assert len(rows) == 1
    r = rows[0]
    assert r["verdict"] == "noise"
    assert r["winner"] is None
    assert "噪声区不可判" in r["text"]
    assert "优于" not in r["text"]  # 不作为优劣结论输出


def test_no_band_refuses_judgement(tmp_path):
    """无带组合拒判：输出"无噪声带记录，不可自动判"，不给 winner。"""
    bands = load_bands(_bands(tmp_path, {"frames_small": {"DocRecall@8": 0.07}}))
    rows = judge("frames_small", {"CitationRecall": 0.5}, {"CitationRecall": 0.9}, bands)
    r = rows[0]
    assert r["verdict"] == "no_band"
    assert r["winner"] is None
    assert "无噪声带记录，不可自动判" in r["text"]
    assert "优于" not in r["text"]


def test_diff_beyond_band_is_decisive(tmp_path):
    """差 ≥ 带宽时才可判优劣，方向随均值大小。"""
    bands = load_bands(_bands(tmp_path, {"frames_small": {"DocRecall@8": 0.07}}))
    rows = judge("frames_small", {"DocRecall@8": 0.60}, {"DocRecall@8": 0.70}, bands)
    r = rows[0]
    assert r["verdict"] == "decisive"
    assert r["winner"] == "B"
    assert "优于" in r["text"]
    # 反向同理
    rows = judge("frames_small", {"DocRecall@8": 0.70}, {"DocRecall@8": 0.60}, bands)
    assert rows[0]["winner"] == "A"


def test_judge_mixes_banded_and_unbanded(tmp_path):
    """一轮多个指标：有带的照常判，无带的逐指标拒判，互不连坐。"""
    bands = load_bands(_bands(tmp_path, {"frames_small": {"DocRecall@8": 0.07,
                                                          "CitationRecall": 0.07}}))
    rows = judge("frames_small",
                 {"DocRecall@8": 0.66, "CitationRecall": 0.50, "AnswerCorrectness": 0.90},
                 {"DocRecall@8": 0.69, "CitationRecall": 0.70, "AnswerCorrectness": 0.85},
                 bands)
    by_metric = {r["metric"]: r for r in rows}
    assert by_metric["DocRecall@8"]["verdict"] == "noise"
    assert by_metric["CitationRecall"]["verdict"] == "decisive"
    assert by_metric["AnswerCorrectness"]["verdict"] == "no_band"


# ---------- metric_means（deepeval 评分留档 → 指标均值）----------

def test_metric_means_averages_scores_and_normalizes_name():
    """deepeval score JSON 的 metricsScores 逐指标求均值；裁判指标名剥 [GEval] 尾缀。"""
    score = {"metricsScores": [
        {"metric": "DocRecall@8", "scores": [0.5, 1.0]},
        {"metric": "AnswerCorrectness [GEval]", "scores": [1.0, 0.0]},
    ]}
    means = metric_means(score)
    assert means["DocRecall@8"] == 0.75
    assert means["AnswerCorrectness"] == 0.5


def test_metric_means_skips_empty_scores():
    """errors 指标可能 scores 为空：跳过而非除零。"""
    means = metric_means({"metricsScores": [
        {"metric": "DocRecall@8", "scores": [0.5]},
        {"metric": "Broken", "scores": []},
    ]})
    assert means == {"DocRecall@8": 0.5}


# ---------- write_archive（KTD5 轮末留档）----------

def test_two_runs_two_archives_coexist(tmp_path, monkeypatch):
    """同一评测配置两次运行：时间戳留档两份并存，前一轮内容不失。"""
    # write_archive 的目的地读的是 run_e2e.ARCHIVE_DIR（真库 .tmp）而非入参——
    # 改指 tmp_path，固定时间戳复跑才不会在真库堆积 .2/.3 撞名副本
    monkeypatch.setattr(run_e2e, "ARCHIVE_DIR", str(tmp_path / "archive"))
    cache = tmp_path / "frames_small.cache.jsonl"
    cache.write_text('{"id": "q1"}\n', encoding="utf-8")
    a1 = write_archive(str(cache), when=1_800_000_000)  # 2027-01-15 附近，固定时刻
    cache.write_text('{"id": "q1"}\n{"id": "q2"}\n', encoding="utf-8")
    a2 = write_archive(str(cache), when=1_800_000_100)
    assert a1 != a2 and os.path.exists(a1) and os.path.exists(a2)
    with open(a1, encoding="utf-8") as f:
        assert f.read() == '{"id": "q1"}\n'  # 复跑不毁前一轮留档
    with open(a2, encoding="utf-8") as f:
        assert "q2" in f.read()
