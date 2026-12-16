# -*- coding: utf-8 -*-
"""CRUD-RAG 端到端评测（headless claude 回答轮）。

前置：先跑 runner 产生会话结果（幂等缓存，可断点续跑）：
  .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset crud_rag --limit 20
然后本套件只做打分（不再起 claude 会话）：
  .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_crud.py --identifier e2e-crud-pilot -n 5 -i -s

指标见 metrics.py KB_E2E_METRICS：CitationRecall / CitationValidity（确定性）
+ AnswerCorrectness（LLM 裁判）。
"""

import json
import os
import sys

import pytest

from deepeval import assert_test
from deepeval.test_case import LLMTestCase

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "scripts"))
from kb_sandbox import SandboxKB  # noqa: E402  import 即设沙箱 env
from metrics import KB_E2E_METRICS  # noqa: E402
from fingerprints import results_path  # noqa: E402  指纹键控缓存路径（与 runner 同键）

SANDBOX = SandboxKB("crud_rag", embedding="real")
try:
    RESULTS = results_path("crud_rag")
except Exception as e:  # 指纹源缺席（未物化/未建沙箱）同样 import 期退场
    pytest.exit(f"评测缓存键不可计算：{e}", returncode=4)
if not os.path.exists(RESULTS):
    pytest.exit(f"端到端会话结果不存在：{RESULTS}\n"
                "先跑：.venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset crud_rag --limit 20",
                returncode=4)

with open(os.path.join(_HERE, "datasets", "crud_rag.json"), encoding="utf-8") as f:
    _GOLDENS = {g["id"]: g for g in json.load(f)}
with open(RESULTS, encoding="utf-8") as f:
    _RUNS = [json.loads(line) for line in f if line.strip()]
DATASET = [r for r in _RUNS if r["id"] in _GOLDENS and r.get("returncode") == 0]


@pytest.mark.parametrize("run", DATASET, ids=[r["id"] for r in DATASET])
def test_crud_e2e(run: dict):
    golden = _GOLDENS[run["id"]]
    test_case = LLMTestCase(
        input=run["input"],
        actual_output=run["answer"] or "（会话无输出）",
        expected_output=golden["expected_output"],
        additional_metadata={
            "expected_paths": golden["expected_paths"],
            "citations": run["citations"],
            "knowledge_root": SANDBOX.knowledge,
        },
    )
    assert_test(test_case=test_case, metrics=KB_E2E_METRICS)
