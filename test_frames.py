# -*- coding: utf-8 -*-
"""FRAMES 端到端检索评测（无 tracing 形态）。

链路：沙箱 KB（.tmp/frames）→ kb_search → LLMTestCase → deepeval。
指标见 metrics.py：RetrievalHitRate/MRR（确定性 path 级）+ ContextualRecall（LLM 裁判）。

运行（仓库根）：
  deepeval test run tests/evals/test_frames.py --identifier baseline-frames-round-1 -n 5 -i -s
环境开关：
  KB_EVAL_EMBEDDING=placeholder  离线冒烟（词袋哈希，无语义）；默认 real（部署实配 bge-m3）
  KB_EVAL_LIMIT=5                只跑前 N 题（冒烟）
"""

import json
import os
import sys

import pytest

from deepeval import assert_test
from deepeval.test_case import LLMTestCase

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
from kb_sandbox import SandboxKB  # noqa: E402  import 即设沙箱 env（先于任何 kb 模块）
from metrics import KB_RETRIEVAL_METRICS  # noqa: E402

SANDBOX = SandboxKB(os.environ.get("KB_EVAL_SANDBOX", "frames"),
                    embedding=os.environ.get("KB_EVAL_EMBEDDING", "real"))
SANDBOX.build()

with open(os.path.join(_HERE, "datasets", "frames.json"), encoding="utf-8") as f:
    DATASET = json.load(f)
_limit = int(os.environ.get("KB_EVAL_LIMIT", "0") or 0)
if _limit > 0:
    DATASET = DATASET[:_limit]


def _expected_context(paths: list[str], max_chars: int = 4000) -> list[str]:
    """golden 期望路径 → 原文段落（裁判指标的期望上下文）。"""
    out = []
    for p in paths:
        fp = os.path.join(SANDBOX.knowledge, *p.split("/"))
        with open(fp, encoding="utf-8") as f:
            out.append(f.read()[:max_chars])
    return out


@pytest.mark.parametrize("golden", DATASET, ids=[g["id"] for g in DATASET])
def test_frames_retrieval(golden: dict):
    res = SANDBOX.search(golden["input"], limit=8)
    hits = res["hits"]
    test_case = LLMTestCase(
        input=golden["input"],
        actual_output="\n\n---\n\n".join(h["text"] for h in hits) or "（无检回）",
        expected_output=golden["expected_output"],
        retrieval_context=[h["text"] for h in hits],
        expected_retrieval_context=_expected_context(golden["expected_paths"]),
        additional_metadata={
            "expected_paths": golden["expected_paths"],
            "hit_paths": [h["path"] for h in hits],
        },
    )
    assert_test(test_case=test_case, metrics=KB_RETRIEVAL_METRICS)
