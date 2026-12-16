# -*- coding: utf-8 -*-
"""FRAMES 小规模端到端评测（wiki 机制更新轮，B/C 同构归因）。

与 test_e2e_frames.py 同构，数据集换 frames_small（prepare_frames_small.py 物化，
指纹清单随物化产出，无需 prepare_frames_manifest.py 前置）。

用法：
B 轮（裸库）：
  KB_EVAL_STAGE=b .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames_small --tag b
  KB_EVAL_STAGE=b .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames_small.py -n 5 -i -s
C 轮（完整建库，新 wiki 机制）：
  .venv/Scripts/python.exe tests/evals/scripts/run_ingest.py --dataset frames_small
  .venv/Scripts/python.exe tests/evals/scripts/resolve_expected_paths.py --dataset frames_small
  KB_EVAL_STAGE=c .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames_small --tag c
  KB_EVAL_STAGE=c .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames_small.py -n 5 -i -s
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

STAGE = os.environ.get("KB_EVAL_STAGE", "b")
SANDBOX = SandboxKB("frames_small", embedding="real")
try:
    RESULTS = results_path("frames_small", STAGE)
except Exception as e:  # 指纹源缺席（未物化/未建沙箱）同样 import 期退场
    pytest.exit(f"评测缓存键不可计算：{e}", returncode=4)
if not os.path.exists(RESULTS):
    pytest.exit(f"端到端会话结果不存在：{RESULTS}\n先跑 run_e2e.py --dataset frames_small --tag {STAGE}",
                returncode=4)

with open(os.path.join(_HERE, "datasets", "frames_small.json"), encoding="utf-8") as f:
    _GOLDENS = {g["id"]: g for g in json.load(f)}

if STAGE == "c":
    with open(os.path.join(_HERE, ".tmp", "frames_small", "resolved.json"), encoding="utf-8") as f:
        _RESOLVED = json.load(f)

    def expected_of(gid: str) -> list[str]:
        return _RESOLVED.get(gid, {}).get("expected_paths", [])
else:
    def expected_of(gid: str) -> list[str]:
        return list(_GOLDENS[gid]["expected_paths"])

with open(RESULTS, encoding="utf-8") as f:
    _RUNS = [json.loads(line) for line in f if line.strip()]
DATASET = [r for r in _RUNS if r["id"] in _GOLDENS and r.get("returncode") == 0]


@pytest.mark.parametrize("run", DATASET, ids=[r["id"] for r in DATASET])
def test_frames_small_e2e(run: dict):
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
