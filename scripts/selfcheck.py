# -*- coding: utf-8 -*-
"""设施自检入口：一条命令跑完评测设施的测试（设计第三部分）。

评测回答「效果好坏」，设施自检回答「设施是否正常、是否按预期运转」。评测开跑前先过自检；
分数异常时也先跑自检，分清是设施坏了还是效果差了。三类，按成本从低到高：

- A 类，纯程序可判：不用模型、不用容器，就是一批单测（FACILITY_TESTS）；
- B 类，要容器：在真实评测栈上过一遍起栈、鉴权、身份、装入语料、就绪、隔离等；
- C 类，要一次小会话（约 0.1 美元）：起一个只问一句的成员会话，验技能真的读得到、
  MCP 真的通。只有这一项必须用模型才能验。

用法（仓库根；先 docker start kb-eval-pg 并 source tests/evals/.tmp/deploy-local.env）：
  python tests/evals/scripts/selfcheck.py --dataset frames_small
  python tests/evals/scripts/selfcheck.py --dataset frames_small --dataset crud_small --with-session --model <模型>
run_e2e.py 开跑前会自动调用同一套自检（含 C 类）。
"""

import argparse
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
sys.path.insert(0, EVALS)
import kb_stack  # noqa: E402
from kb_stack import CheckResult  # noqa: E402
from stack_layout import Stack, StackError  # noqa: E402

# 设施自检 A 类的文件（tests/evals/ 下）。改名或新增时同步这里——清单里有没有的文件，
# pytest 会报找不到，A 类就不会通过。
FACILITY_TESTS = [
    "test_kb_client.py", "test_expected_paths.py", "test_stack_layout.py",
    "test_materialize.py", "test_prepare_frames_tags.py", "test_prepare_crud_small.py",
    "test_runs.py",
    "test_e2e_suite.py", "test_session.py", "test_kb_stack.py", "test_selfcheck.py",
    "test_run_e2e_records.py",
    "test_fingerprints.py", "test_metrics.py", "test_recall_breakdown.py",
    "test_wiki_consumption.py", "test_band_judgement.py", "test_quota_guard.py",
    "test_probe_gate.py",
]


def run_a(python: str, repo: str) -> CheckResult:
    """A 类：跑一批单测。"""
    cmd = [python, "-m", "pytest",
           *[os.path.join(repo, "tests", "evals", name) for name in FACILITY_TESTS],
           "-q", "-p", "no:cacheprovider"]
    env = {**os.environ, "KB_EVAL_SKIP_JUDGE": "1", "PYTHONUTF8": "1"}
    try:
        proc = subprocess.run(cmd, cwd=repo, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        return CheckResult("A 类单测", False, f"测试跑不起来: {e}")
    lines = proc.stdout.strip().splitlines()
    # 通过时只留最后一行汇总；失败时留末尾若干行供排查
    tail = "\n".join(lines[-1:] if proc.returncode == 0 else lines[-15:])
    return CheckResult("A 类单测", proc.returncode == 0, tail)


def run_all(st: Stack, repo: str, *, with_session: bool = False, model: str | None = None,
            skip_a: bool = False) -> list:
    """按 A、B、（可选）C 的顺序自检。前一步没过就停：单测没过不起栈，容器内的检查没过
    不起那个要花钱的会话。"""
    checks = [] if skip_a else [run_a(sys.executable, repo)]
    if checks and not checks[0].ok:
        return checks
    try:
        tokens = kb_stack.ensure_ready(st, repo)
    except StackError as e:
        checks.append(CheckResult("评测栈就绪", False, str(e)))
        return checks
    checks.append(CheckResult("评测栈就绪", True, f"{st.project}（{st.base_url}）"))
    checks += kb_stack.selfcheck_b(st, repo)
    if with_session and all(c.ok for c in checks):
        checks.append(kb_stack.selfcheck_c(st, tokens, model, repo))
    return checks


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dataset", action="append", required=True, help="数据集名，可重复")
    ap.add_argument("--tag", default="b", choices=["b", "c"], help="库状态，缺省 b")
    ap.add_argument("--skip-a", action="store_true", help="不跑 A 类单测")
    ap.add_argument("--with-session", action="store_true", help="加跑 C 类（起一次小会话，约 0.1 美元）")
    ap.add_argument("--model", help="C 类会话用的模型；--with-session 时必填")
    args = ap.parse_args(argv)
    if args.with_session and not args.model:
        ap.error("--with-session 时必须用 --model 指定模型")
    failed = 0
    for dataset in args.dataset:
        print(f"== {dataset}（状态 {args.tag}）")
        checks = run_all(Stack(dataset, args.tag), REPO, with_session=args.with_session,
                         model=args.model, skip_a=args.skip_a)
        for c in checks:
            if not c.ok:
                failed += 1
            for line in (c.detail.splitlines() or [""]):
                print(f"  {'通过' if c.ok else '未过'}｜{c.name}｜{line}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
