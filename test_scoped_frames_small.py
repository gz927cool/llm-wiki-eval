# -*- coding: utf-8 -*-
"""frames_small 标签圈定确定性评测（U5 scoped 用例，无 LLM 裁判）。

带标签语料（prepare_frames_small.py 物化时注入 frontmatter tags）的平铺形态
（B 轮语料）上验证检索面标签机制：
- 圈定（tag_include）：命中全部带标（无标不可见），scoped HitRate/MRR/DocRecall
  沿用 metrics.py 确定性口径（期望路径=golden expected_paths）；
- 排除（tag_exclude）：带标文件不进结果（断言，不进指标）；
- 过滤回显：tag_filter.included_files 与磁盘 frontmatter 标签事实一致
  （file_tags 摄取全链路对读——frontmatter → rebuild → kb_search 回显）。

C 轮重组后的期望路径走 resolved 口径（test_e2e_frames_small.py），本套不覆盖。

运行（仓库根，需评测库与嵌入端点）：
  .venv/Scripts/deepeval.exe test run tests/evals/test_scoped_frames_small.py -n 5 -i -s
环境开关：
  KB_EVAL_EMBEDDING=placeholder  离线冒烟（词袋哈希，仍需 DB）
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
sys.path.insert(0, os.path.join(_HERE, "scripts"))
from kb_sandbox import MCP_KB, SandboxKB  # noqa: E402  import 即设沙箱 env（先于任何 kb 模块）
from metrics import DocRecall, RetrievalHitRate, RetrievalMRR  # noqa: E402  确定性指标，不依赖裁判
from run_e2e import corpus_tag_paths  # noqa: E402  磁盘标签事实（期望源）

SANDBOX = SandboxKB("frames_small", embedding=os.environ.get("KB_EVAL_EMBEDDING", "real"))

with open(os.path.join(_HERE, "datasets", "frames_small.json"), encoding="utf-8") as f:
    DATASET = [g for g in json.load(f) if g.get("source_tags")]
if not DATASET:
    pytest.exit("数据集无 source_tags 字段——先重物化 tagged 语料"
                "（tests/evals/scripts/prepare_frames_small.py）", returncode=4)
_limit = int(os.environ.get("KB_EVAL_LIMIT", "0") or 0)
if _limit > 0:
    DATASET = DATASET[:_limit]

SANDBOX.build()
TAG_MAP = corpus_tag_paths(SANDBOX)
sys.path.insert(0, MCP_KB)
import server  # noqa: E402  惰性不可行（模块级要用）；env 已由 SandboxKB 先行

METRICS = [RetrievalHitRate(), RetrievalMRR(), DocRecall()]


@pytest.mark.parametrize("golden", DATASET, ids=[g["id"] for g in DATASET])
def test_scoped_retrieval(golden: dict):
    tags = golden["source_tags"]
    tagged = set().union(*(TAG_MAP.get(t, set()) for t in tags))
    assert tagged, f"语料缺标签 {tags}——物化（prepare_frames_small.py）与数据集不同步"
    assert set(golden["expected_paths"]) <= tagged

    scoped = json.loads(server.kb_search(golden["input"], limit=8, tag_include=tags))
    hits = scoped["hits"]
    # 圈定只见带标文件；过滤回显与磁盘标签事实一致（摄取对读）
    assert {h["path"] for h in hits} <= tagged
    assert scoped.get("tag_filter", {}).get("included_files") == len(tagged)

    # 排除生效：带任一所列标签的文件不进结果（无标文件保留面不在本题断言范围）
    excluded = json.loads(server.kb_search(golden["input"], limit=8, tag_exclude=tags))
    assert not tagged & {h["path"] for h in excluded["hits"]}

    test_case = LLMTestCase(
        input=golden["input"],
        actual_output="\n\n---\n\n".join(h["text"] for h in hits) or "（无检回）",
        expected_output=golden["expected_output"],
        additional_metadata={
            "expected_paths": golden["expected_paths"],
            "hit_paths": [h["path"] for h in hits],
        },
    )
    assert_test(test_case=test_case, metrics=METRICS)
