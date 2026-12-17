# -*- coding: utf-8 -*-
"""FRAMES 小规模端到端评测（B/C 两态：同一份语料的两种库状态）。

评测在真实使用形态上跑：被测服务是评测栈（按仓库 compose 起的容器），答题会话按
真实成员会话装配（常驻指引 + 技能 + 经 MCP 连栈 + 指定模型）。

流程（仓库根）：
  python tests/evals/scripts/selfcheck.py --dataset frames_small --with-session --model <模型>
  python tests/evals/scripts/run_e2e.py --dataset frames_small --tag b --model <模型>
  deepeval test run tests/evals/test_e2e_frames_small.py -n 5 -i -s

库状态（b 或 c）取环境变量 KB_EVAL_STAGE，缺省 b。结果文件按「最近一次运行」指针定位；
期望路径取解析结果文件；引用核对经 MCP 读评测栈里的库——打分时评测栈要在运行。
装载逻辑在 e2e_suite.py，四个评测套件共用。
"""

import os
import sys

import pytest

from deepeval import assert_test

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
from e2e_suite import load_stage, make_case  # noqa: E402
from metrics import KB_E2E_METRICS  # noqa: E402

STAGE = load_stage("frames_small")


@pytest.mark.parametrize("run", STAGE.runs, ids=[r["id"] for r in STAGE.runs])
def test_frames_small_e2e(run: dict):
    assert_test(test_case=make_case(run, STAGE), metrics=KB_E2E_METRICS)
