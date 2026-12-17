# -*- coding: utf-8 -*-
"""CRUD-RAG 全量端到端评测（150 题）。

评测在真实使用形态上跑，流程与 test_e2e_crud_small.py 同构，数据集换成 crud_rag。

目前跑不了：crud_rag 的 golden 没有期望文档的正文指纹，期望路径无法按指纹解析，
装载时在收集期以「缺少期望路径解析结果」退出。要用评测栈评这个数据集，先给它的
物化清单补上指纹。
"""

import os
import sys

import pytest

from deepeval import assert_test

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
from e2e_suite import load_stage, make_case  # noqa: E402
from metrics import KB_E2E_METRICS  # noqa: E402

STAGE = load_stage("crud_rag")


@pytest.mark.parametrize("run", STAGE.runs, ids=[r["id"] for r in STAGE.runs])
def test_crud_e2e(run: dict):
    assert_test(test_case=make_case(run, STAGE), metrics=KB_E2E_METRICS)
