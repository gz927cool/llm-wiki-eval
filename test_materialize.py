# -*- coding: utf-8 -*-
"""设施自检 A 类：重新物化不得改写入库的 golden。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from materialize import check_output_dir, guard_golden  # noqa: E402


def test_guard_golden_passes_on_identical_and_stops_on_drift(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text('[{"id": "q1"}]\n', encoding="utf-8")
    b.write_text('[{"id": "q1"}]\n', encoding="utf-8")
    guard_golden(str(a), str(b))                       # 一致：不退出
    b.write_text('[{"id": "q2"}]\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="不一致"):
        guard_golden(str(a), str(b))


def test_check_output_dir_refuses_paths_outside_the_eval_tmp(tmp_path):
    root = tmp_path / "evals" / ".tmp"
    root.mkdir(parents=True)
    with pytest.raises(SystemExit, match="tests/evals/.tmp"):
        check_output_dir(str(tmp_path / "elsewhere"), str(root))


def test_check_output_dir_refuses_to_reset_a_directory_that_is_not_materialization_output(tmp_path):
    """手滑把 --output-dir 指到 .tmp 本身或评测栈的部署目录：拒绝重置。"""
    root = tmp_path / "evals" / ".tmp"
    deploy = root / "stack" / "kb-eval-x-b"
    deploy.mkdir(parents=True)
    (deploy / "tokens.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit, match="不像物化产物"):
        check_output_dir(str(deploy), str(root))
    with pytest.raises(SystemExit, match="不像物化产物"):
        check_output_dir(str(root), str(root))       # 里面有东西，但不是物化产物


def test_check_output_dir_accepts_missing_empty_or_own_output_directories(tmp_path):
    root = tmp_path / "evals" / ".tmp"
    (root / "crud_small-b" / "knowledge").mkdir(parents=True)
    check_output_dir(str(root / "frames_small-b"), str(root))     # 还不存在
    check_output_dir(str(root / "crud_small-b"), str(root))        # 自己上次的产物
    (root / "crud_small-b" / "manifest.json").write_text("{}", encoding="utf-8")
    check_output_dir(str(root / "crud_small-b"), str(root))


def test_guard_golden_ignores_line_ending_difference(tmp_path):
    """本机 git 的 autocrlf=true：工作区里的入库文件是 CRLF，脚本写出的是 LF。"""
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_bytes(b'[{"id": "q1"}]\n')
    b.write_bytes(b'[{"id": "q1"}]\r\n')
    guard_golden(str(a), str(b))
