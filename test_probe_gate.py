# -*- coding: utf-8 -*-
"""探针模式纯函数单测（R1/R2/R3 + KTD2/3/6，U4 Test Scenarios）。

全部纯函数（monkeypatch/tmp_path，无沙箱无 DB 无网络）：
- 指纹闸：数据集指纹、语料指纹与嵌入模型 id 匹配时放行；任一不符（含旧
  格式基线缺语料指纹字段）拒绝比较并提示重新定基线（AE4）；
- 题集锁定：分层抽样确定性、题型全覆盖；装载按 id 而非位置——题目插入
  不使选择位移（KTD3）；
- 就绪判据：语料文件未被 chunk 覆盖 / meta 模型与当次配置不符 → 报错（KTD2）；
- 基线记录读写（KTD6 字段）与比对行。

实跑探针（真沙箱 + 真嵌入端点）不在本文件范围：本机无部署锚点与嵌入
端点，由集成时实测。
"""
import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "scripts"))

from kb_sandbox import readiness_error  # noqa: E402
from run_e2e import (compare_baseline_rows, load_goldens,  # noqa: E402
                     load_probe_baseline, probe_gate, select_probe_goldens,
                     stratified_probe_ids, write_probe_baseline)


def _goldens(n: int = 6) -> list[dict]:
    """两个题型的最小 golden 集（reasoning_type 字段名与 frames_small 一致）。"""
    out = []
    for i in range(n):
        out.append({"id": f"q{i}", "input": f"问题{i}", "expected_paths": [f"a{i}.md"],
                    "reasoning_type": "Multiple constraints" if i % 2 else "Numerical reasoning"})
    return out


# ---------- probe_gate（R2 指纹闸，AE4）----------

def _baseline(**overrides) -> dict:
    """三段（数据集/语料指纹、模型 id）都匹配当前跑的基线记录样例。"""
    rec = {"dataset_fp": "abc123def456", "corpus_fp": "111222333444",
           "embedding_model": "openai_bge-m3"}
    rec.update(overrides)
    return rec


def test_gate_passes_on_matching_fp_and_model():
    """指纹与模型 id 都匹配基线：闸放行（返回 None，可比）。"""
    assert probe_gate("abc123def456", "111222333444", "openai_bge-m3",
                      _baseline()) is None


def test_gate_rejects_changed_dataset_fp_ae4(tmp_path):
    """AE4：题目内容编辑使数据集指纹变化 → 拒绝比较并提示重新定基线。"""
    refusal = probe_gate("fff999eee888", "111222333444", "openai_bge-m3",
                         _baseline())
    assert refusal is not None
    assert "重新定基线" in refusal
    assert "指纹" in refusal


def test_gate_rejects_changed_corpus_fp():
    """语料内容变动使语料指纹变化（仅此一段不符）→ 同样拒绝比较。"""
    refusal = probe_gate("abc123def456", "999888777666", "openai_bge-m3",
                         _baseline())
    assert refusal is not None
    assert "重新定基线" in refusal
    assert "语料指纹" in refusal


def test_gate_rejects_baseline_without_corpus_fp():
    """旧格式基线记录无 corpus_fp 字段 → 按不匹配拒比，删文件重跑即重定。"""
    baseline = {"dataset_fp": "abc123def456", "embedding_model": "openai_bge-m3"}
    refusal = probe_gate("abc123def456", "111222333444", "openai_bge-m3", baseline)
    assert refusal is not None
    assert "语料指纹" in refusal and "重新定基线" in refusal


def test_gate_rejects_model_mismatch():
    """嵌入模型 id 与基线不符（换模未重定基线）→ 同样拒绝比较。"""
    refusal = probe_gate("abc123def456", "111222333444", "openai_bge-large",
                         _baseline())
    assert refusal is not None
    assert "重新定基线" in refusal


def test_gate_names_both_mismatches():
    """指纹与模型同时不符：拒绝原因每件事都点名，不静默漏报。"""
    refusal = probe_gate("fff999eee888", "999888777666", "openai_bge-large",
                         _baseline())
    assert "数据集指纹" in refusal and "语料指纹" in refusal and "模型" in refusal


# ---------- stratified_probe_ids / select_probe_goldens（KTD3）----------

def test_stratified_ids_deterministic_and_type_covering():
    """分层抽样确定性：同输入两次结果一致；题量足够时每个题型至少 1 题。"""
    goldens = _goldens(6)
    ids1 = stratified_probe_ids(goldens, total=4)
    ids2 = stratified_probe_ids(goldens, total=4)
    assert ids1 == ids2
    assert len(ids1) == 4
    picked = {g["reasoning_type"] for g in goldens if g["id"] in set(ids1)}
    assert picked == {"Multiple constraints", "Numerical reasoning"}


def test_stratified_ids_caps_at_total_and_corpus():
    """题量上限取 min(total, 语料题数)，不越界也不虚报。"""
    assert len(stratified_probe_ids(_goldens(6), total=3)) == 3
    assert len(stratified_probe_ids(_goldens(4), total=20)) == 4


def test_select_by_id_survives_question_insertion():
    """id 列表锁定（KTD3）：题目前插新题不使锁定题集位移（按 id 而非切片）。"""
    goldens = _goldens(6)
    locked = stratified_probe_ids(goldens, total=4)
    inserted = [{"id": "q-new", "input": "新题", "expected_paths": ["n.md"],
                 "reasoning_type": "Numerical reasoning"}] + goldens
    assert {g["id"] for g in select_probe_goldens(inserted, locked)} == set(locked)


def test_stratified_ids_handles_missing_reasoning_type():
    """无 reasoning_type 字段的数据集（如 crud 系）退化为单层，仍可锁定。"""
    goldens = [{"id": f"c{i}", "input": f"问{i}", "expected_paths": [f"c{i}.md"]}
               for i in range(5)]
    assert len(stratified_probe_ids(goldens, total=3)) == 3


# ---------- readiness_error（KTD2 就绪判据）----------

def test_readiness_ok_when_covered_and_model_match():
    """全覆盖 + 模型一致：就绪（None）。"""
    err = readiness_error({"a.md", "dir/b.md"}, {"a.md", "dir/b.md", "cache/x.md"},
                          "openai/bge-m3", "openai/bge-m3")
    assert err is None


def test_readiness_error_on_uncovered_corpus():
    """语料有文件在向量库无任何 chunk（chunk 数与语料不符）→ 报错点名。"""
    err = readiness_error({"a.md", "b.md"}, {"a.md"}, "m", "m")
    assert err is not None and "b.md" in err


def test_readiness_error_on_model_mismatch():
    """meta 的 embedding_model 与当次配置不一致（旧向量）→ 报错。"""
    err = readiness_error({"a.md"}, {"a.md"}, "openai/old", "openai/new")
    assert err is not None and "old" in err and "new" in err


# ---------- 基线记录读写（KTD6 字段）与比对行 ----------

def test_baseline_roundtrip_ktd6_fields(tmp_path):
    """基线记录读写往返：KTD6 字段（指纹/锁定 id/模型 id/指标集/分数/日期）齐备。"""
    p = str(tmp_path / "probe_frames_small.json")
    rec = write_probe_baseline(p, "frames_small", "abc123def456",
                               "111222333444", ["q1", "q2"], "openai_bge-m3",
                               {"RetrievalHitRate": 0.9, "DocRecall": 0.7})
    loaded = load_probe_baseline(p)
    assert loaded == rec
    for key in ("dataset", "dataset_fp", "corpus_fp", "probe_ids",
                "embedding_model", "metrics", "scores", "date"):
        assert key in loaded
    assert loaded["probe_ids"] == ["q1", "q2"]
    assert loaded["metrics"] == sorted(["RetrievalHitRate", "DocRecall"])


def test_load_baseline_absent_returns_none(tmp_path):
    """首跑无基线记录：装载返回 None（run_probe 据此走定基线路径）。"""
    assert load_probe_baseline(str(tmp_path / "nope.json")) is None


def test_compare_rows_show_per_metric_diff():
    """比对行逐指标带 差值（now-base，回归为负），供判读打印。"""
    rows = compare_baseline_rows({"DocRecall": 0.62},
                                 {"DocRecall": 0.70})
    assert len(rows) == 1
    r = rows[0]
    assert (r["metric"], r["now"], r["base"]) == ("DocRecall", 0.62, 0.70)
    assert r["diff"] == pytest.approx(-0.08)


# ---------- load_goldens（R3 单一装载入口）----------

def test_load_goldens_reads_dataset_json(tmp_path):
    """数据集装载单一入口：探针与全量共用（R3），读 datasets/<name>.json。"""
    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()
    (ds_dir / "demo.json").write_text(
        json.dumps([{"id": "q1", "input": "问", "expected_paths": ["a.md"]}]),
        encoding="utf-8")
    assert load_goldens("demo", evals_root=str(tmp_path))[0]["id"] == "q1"
