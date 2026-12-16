# -*- coding: utf-8 -*-
"""quota_ablation 的 resolved 口径护栏单测（R7：missing 即红灯，不静默回落）。

消融脚本曾对 resolved 条目的 missing 键视而不见、题缺失即回落 golden
原值——green-while-red 潜雷。本文件固化新契约：resolved.json 存在时，
任何无法落实的期望路径（missing 非空、题不在 resolved 中）都必须让
脚本带逐题原因清单非零退出；全部落实与无 resolved.json 的回落不受影响。
"""
import json
import os
import sys

import pytest

_EVALS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_EVALS, "scripts"))  # quota_ablation 在 scripts/ 子目录

from quota_ablation import resolve_expectations  # noqa: E402


def _goldens() -> list[dict]:
    return [
        {"id": "q1", "input": "问题一", "expected_paths": ["a.md", "b.md"]},
        {"id": "q2", "input": "问题二", "expected_paths": ["c.md"]},
    ]


def _write_resolved(tmp_path, resolved: dict) -> str:
    p = tmp_path / "resolved.json"
    p.write_text(json.dumps(resolved, ensure_ascii=False), encoding="utf-8")
    return str(p)


def test_missing_nonempty_exits_with_reasons(tmp_path, capsys):
    """missing 非空：非零退出，原因清单逐题带 id 与缺失 orig_paths。"""
    resolved_p = _write_resolved(tmp_path, {
        "q1": {"expected_paths": ["knowledge/a.md"], "missing": []},
        "q2": {"expected_paths": [], "missing": ["orig/c.md"]},
    })
    with pytest.raises(SystemExit) as ei:
        resolve_expectations(_goldens(), resolved_p)
    assert ei.value.code == 1
    out = capsys.readouterr().out
    assert "q2" in out and "orig/c.md" in out  # 涉及题目与原因都在清单里
    assert "q1" not in out  # 落实正常的题不进原因清单


def test_golden_absent_from_resolved_exits(tmp_path, capsys):
    """resolved.json 存在但缺某题：非零退出并点名该题（不得回落 golden 口径）。"""
    resolved_p = _write_resolved(tmp_path, {
        "q1": {"expected_paths": ["knowledge/a.md"], "missing": []},
    })
    with pytest.raises(SystemExit) as ei:
        resolve_expectations(_goldens(), resolved_p)
    assert ei.value.code == 1
    assert "q2" in capsys.readouterr().out


def test_all_resolved_returns_resolved_paths(tmp_path):
    """全部落实：返回 resolved 现路径，正常路径不受影响。"""
    resolved_p = _write_resolved(tmp_path, {
        "q1": {"expected_paths": ["knowledge/a.md"], "missing": []},
        "q2": {"expected_paths": ["knowledge/c.md"], "missing": []},
    })
    assert resolve_expectations(_goldens(), resolved_p) == {
        "q1": ["knowledge/a.md"], "q2": ["knowledge/c.md"],
    }


def test_no_resolved_file_falls_back_to_golden(tmp_path):
    """无 resolved.json（B 轮态）：回落 golden 原值——该回落通道保持不变。"""
    absent = str(tmp_path / "resolved.json")
    assert resolve_expectations(_goldens(), absent) == {
        "q1": ["a.md", "b.md"], "q2": ["c.md"],
    }
