# -*- coding: utf-8 -*-
"""设施自检 B 类：在真实评测栈上过一遍设计第三部分的 B 表。需要 docker 与 kb-eval-pg。

设 KB_EVAL_SELFCHECK=1 才跑；数据集用 KB_EVAL_SELFCHECK_DATASETS 指定（逗号分隔，缺省 frames_small）。
"""
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
_REPO = os.path.dirname(os.path.dirname(_HERE))

pytestmark = pytest.mark.skipif(
    os.environ.get("KB_EVAL_SELFCHECK") != "1", reason="需要评测栈环境：设 KB_EVAL_SELFCHECK=1 才跑")


@pytest.mark.parametrize("dataset", os.environ.get("KB_EVAL_SELFCHECK_DATASETS", "frames_small").split(","))
def test_selfcheck_b_passes(dataset):
    import kb_stack
    from stack_layout import Stack
    st = Stack(dataset, "b")
    kb_stack.ensure_ready(st, _REPO)
    results = kb_stack.selfcheck_b(st, _REPO)
    for r in results:
        print(f"  {'通过' if r.ok else '未过'}｜{r.name}｜{r.detail}")
    bad = [r for r in results if not r.ok]
    assert not bad, "\n".join(f"{r.name}: {r.detail}" for r in bad)
