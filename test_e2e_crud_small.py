# -*- coding: utf-8 -*-
"""CRUD-RAG 小规模端到端评测（B/C 轮归因实验，同一语料两个阶段）。

B 轮（裸库：平铺文件+向量，无 index.md/wiki）：
  KB_EVAL_STAGE=b .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset crud_small --tag b
C 轮（完整建库后：目录归类+index.md+wiki）：
  .venv/Scripts/python.exe tests/evals/scripts/run_ingest.py --dataset crud_small
  .venv/Scripts/python.exe tests/evals/scripts/resolve_expected_paths.py --dataset crud_small
  .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset crud_small --tag c

打分（stage 决定期望路径来源）：
  KB_EVAL_STAGE=b .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_crud_small.py ...
  KB_EVAL_STAGE=c .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_crud_small.py ...

期望路径来源：b=golden.expected_docs 的原始平铺路径（未建库，文件未动）；
c=resolved.json 的指纹解析现路径（建库会话可能移动过文件）。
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

STAGE = os.environ.get("KB_EVAL_STAGE", "c")
SANDBOX = SandboxKB("crud_small", embedding="real")
try:
    RESULTS = results_path("crud_small", STAGE)
except Exception as e:  # 指纹源缺席（未物化/未建沙箱）同样 import 期退场
    pytest.exit(f"评测缓存键不可计算：{e}", returncode=4)
if not os.path.exists(RESULTS):
    pytest.exit(f"端到端会话结果不存在：{RESULTS}\n先跑 run_e2e.py --dataset crud_small --tag {STAGE}",
                returncode=4)

with open(os.path.join(_HERE, "datasets", "crud_small.json"), encoding="utf-8") as f:
    _GOLDENS = {g["id"]: g for g in json.load(f)}

if STAGE == "c":
    with open(os.path.join(_HERE, ".tmp", "crud_small", "resolved.json"), encoding="utf-8") as f:
        _RESOLVED = json.load(f)

    def expected_of(gid: str) -> list[str]:
        return _RESOLVED.get(gid, {}).get("expected_paths", [])
else:
    def expected_of(gid: str) -> list[str]:
        return [d["orig_path"] for d in _GOLDENS[gid]["expected_docs"]]

with open(RESULTS, encoding="utf-8") as f:
    _RUNS = [json.loads(line) for line in f if line.strip()]
DATASET = [r for r in _RUNS if r["id"] in _GOLDENS and r.get("returncode") == 0]


@pytest.mark.parametrize("run", DATASET, ids=[r["id"] for r in DATASET])
def test_crud_small_e2e(run: dict):
    golden = _GOLDENS[run["id"]]
    test_case = LLMTestCase(
        input=run["input"],
        actual_output=run["answer"] or "（会话无输出）",
        expected_output=golden["expected_output"],
        additional_metadata={
            "expected_paths": expected_of(run["id"]),
            "citations": run["citations"],
            "knowledge_root": SANDBOX.knowledge,
            "duration_s": run.get("duration_s"),
            "tools": run.get("tools", {}),
        },
    )
    assert_test(test_case=test_case, metrics=KB_E2E_METRICS)
