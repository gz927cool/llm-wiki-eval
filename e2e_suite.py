# -*- coding: utf-8 -*-
"""评测套件共用的装载逻辑。

四个 deepeval 评测套件（test_e2e_*.py）都从这里取一轮评测的三样东西，自己只剩一层薄壳：
- 结果文件：按「最近一次运行」指针定位（runner 每轮写）；
- 期望路径：按解析结果文件（评测栈就绪时按正文指纹解析写出），不再拿 golden 的原始路径直接比；
- 读文件的方式：经 MCP 客户端读评测栈里的被测库——引用有效性核对要用正文。

前置条件不满足时在收集期用 pytest.exit 退出并说明原因（pytest 把它报成收集错误、进程退出码 2），
不带着残缺的条件往下打分。
"""

import json
import os
import sys
from dataclasses import dataclass
from typing import Callable

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(_HERE)
sys.path.insert(0, _HERE)
import pytest  # noqa: E402
from deepeval.test_case import LLMTestCase  # noqa: E402

from expected_paths import load as load_resolved  # noqa: E402
from expected_paths import missing_docs, reader, resolved_path  # noqa: E402
from kb_client import KbClient, KbClientError, healthz  # noqa: E402
from runs import RunNotFound, current_results  # noqa: E402
from stack_layout import Stack, identity, load_tokens  # noqa: E402

SCORING_TIMEOUT = 120   # 打分时经 MCP 读文件的客户端超时（秒）：只是读几个文件，不该等一小时


@dataclass
class Stage:
    """一轮评测的装载结果：某个数据集在某种库状态下的一次运行。"""

    dataset: str
    state: str
    goldens: dict            # {题 id: golden}
    resolved: dict           # {题 id: {"expected_paths": [...], "missing": [...]}}
    results_path: str
    runs: list               # 参与打分的会话记录（退出码为 0 的）
    reader: Callable[[str], "str | None"]   # 库内相对路径 → 正文；文件不存在返回 None


def _exit(message: str) -> None:
    pytest.exit(message, returncode=4)


def _stack_reader(dataset: str, state: str) -> Callable[[str], "str | None"]:
    """评测栈在运行、token 有效：经 MCP 读被测库。否则退出并说明怎么办。"""
    st = Stack(dataset, state)
    tokens = load_tokens(st)
    if tokens is None or not healthz(st.base_url):
        _exit(f"评测栈未运行（{st.base_url}）：先起栈并过自检——"
              f"python tests/evals/kb_stack.py up {dataset} {state}")
    # 打分只是读几个文件，不该等一个小时的超时；token 失效（数据卷被清过）时直接说，不给一串 401
    client = KbClient(st.base_url, tokens.admin, identity("admin"), timeout=SCORING_TIMEOUT)
    try:
        client.call("kb_status")
    except KbClientError as e:
        if e.code == 401:
            _exit(f"评测栈的 token 已失效（数据卷被清过之后旧的 token 就不作数了）："
                  f"重起栈会重新发 token——python tests/evals/kb_stack.py up {dataset} {state}")
        raise
    return reader(client)


def load_stage(dataset: str, state: str | None = None, *, reader: Callable | None = None,
               evals_root: str = EVALS) -> Stage:
    """装载一轮评测。state 缺省取环境变量 KB_EVAL_STAGE，再缺省为 b。

    reader 缺省从评测栈取；测试里可以传入自己的读取函数。
    结果文件缺省按「最近一次运行」指针定位；环境变量 KB_EVAL_RESULTS 可显式指定一份。
    结果没有覆盖全部题目时退出——除非设了 KB_EVAL_ALLOW_PARTIAL=1，那时打印警告照常打分。
    """
    state = state or os.environ.get("KB_EVAL_STAGE", "b")

    resolved_file = resolved_path(dataset, state, evals_root)
    if not os.path.exists(resolved_file):
        _exit(f"缺少期望路径解析结果 {resolved_file}：评测栈就绪时会把它写出来；"
              f"数据集没有期望文档指纹时无法解析，评测栈形态下暂不可评")
    resolved = load_resolved(resolved_file)
    miss = missing_docs(resolved)
    if miss:
        _exit("期望路径解析有 missing（库里有期望文档找不到，先查装入语料与建库环节）："
              + "；".join(f"{gid} ← {p}" for gid, p in miss[:10]))

    explicit = os.environ.get("KB_EVAL_RESULTS")
    if explicit:
        if not os.path.exists(explicit):
            _exit(f"KB_EVAL_RESULTS 指定的结果文件不存在: {explicit}")
        results_path = os.path.abspath(explicit)
    else:
        try:
            results_path = current_results(dataset, state, evals_root)
        except RunNotFound as e:
            _exit(str(e))
    with open(results_path, encoding="utf-8") as f:
        records = [json.loads(ln) for ln in f if ln.strip()]
    with open(os.path.join(evals_root, "datasets", f"{dataset}.json"), encoding="utf-8") as f:
        goldens = {g["id"]: g for g in json.load(f)}

    by_id = {r["id"]: r for r in records if r.get("returncode") == 0 and r.get("id") in goldens}
    lacking = [gid for gid in goldens if gid not in by_id]
    if lacking:
        note = (f"这一轮的结果只覆盖 {len(by_id)}/{len(goldens)} 题，缺 {len(lacking)} 题: "
                f"{lacking[:10]}{'…' if len(lacking) > 10 else ''}")
        if os.environ.get("KB_EVAL_ALLOW_PARTIAL") != "1":
            _exit(note + "。会话没有正常收尾的题不落盘——重跑 run_e2e.py 会补上；"
                        "确要按部分结果打分，设 KB_EVAL_ALLOW_PARTIAL=1")
        print(f"⚠ {note}（KB_EVAL_ALLOW_PARTIAL=1：按部分结果打分，分数不能当全量的用）", flush=True)

    return Stage(dataset=dataset, state=state, goldens=goldens, resolved=resolved,
                 results_path=results_path,
                 runs=[by_id[gid] for gid in goldens if gid in by_id],
                 reader=reader if reader is not None else _stack_reader(dataset, state))


def expected_of(stage: Stage, gid: str) -> list[str]:
    """这道题的期望文档在被测库里的现路径。"""
    return list(stage.resolved.get(gid, {}).get("expected_paths", []))


def make_case(run: dict, stage: Stage) -> LLMTestCase:
    """一条会话记录 → deepeval 用例。"""
    golden = stage.goldens[run["id"]]
    meta = {"expected_paths": expected_of(stage, run["id"]),
            "citations": run.get("citations", []),
            "read_file": stage.reader,
            "duration_s": run.get("duration_s"),
            "tools": run.get("tools", {})}
    if "efficiency" in run:
        meta["efficiency"] = run["efficiency"]
    return LLMTestCase(input=run["input"],
                       actual_output=run.get("answer") or "（会话无输出）",
                       expected_output=golden["expected_output"],
                       additional_metadata=meta)
