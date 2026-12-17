# -*- coding: utf-8 -*-
"""设施自检 A 类：「最近一次运行」指针的读写与缺失。"""
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
from runs import RunNotFound, current_results, pointer_path, read_pointer, write_pointer  # noqa: E402


def test_pointer_round_trip_and_missing(tmp_path):
    with pytest.raises(RunNotFound):
        read_pointer("d", "b", evals_root=str(tmp_path))
    res = tmp_path / ".tmp" / "e2e" / "d.jsonl"
    res.parent.mkdir(parents=True)
    res.write_text("{}\n", encoding="utf-8")
    write_pointer("d", "b", str(res), {"model": "m"}, evals_root=str(tmp_path))
    pointer = read_pointer("d", "b", evals_root=str(tmp_path))
    assert pointer["results"] == str(res) and pointer["model"] == "m"
    assert pointer_path("d", "b", evals_root=str(tmp_path)) == str(
        tmp_path / ".tmp" / "e2e" / "current.d.b.json")
    assert current_results("d", "b", evals_root=str(tmp_path)) == str(res)
    res.unlink()
    with pytest.raises(RunNotFound):
        current_results("d", "b", evals_root=str(tmp_path))
