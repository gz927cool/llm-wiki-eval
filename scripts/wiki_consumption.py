# -*- coding: utf-8 -*-
"""wiki 消费率离线分析（只读离线件）。

统计一轮评测里消费了 wiki 学习包（库内 wiki/ 目录）的会话占比，并把消费明细映射回题目。
口径按真实使用形态：只认 kb 动词——kb_read / kb_grep / kb_glob / kb_ls 的入参里出现
wiki/ 开头的库内路径算一次涉 wiki 的调用，kb_read 读的 wiki 页进清单。本地 Read / Grep /
Glob 不是知识证据，不计（拿本地工具查知识库是效率轴单独报的误用）。wiki-en 是外部语料，
不算学习包。

按评测记录内的会话锚（session_log 字段，runner 写入）直取轨迹；无锚记录与锚指向文件
已失的记录显式跳过并列出，不猜。轨迹即 runner 落盘的会话 stream-json 原始 stdout。
结果文件按「最近一次运行」指针定位。

用法（仓库根）：
  .venv/Scripts/python.exe tests/evals/scripts/wiki_consumption.py --dataset frames_small --tag b
"""

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
sys.path.insert(0, _HERE)
sys.path.insert(0, EVALS)
from runs import RunNotFound, current_results  # noqa: E402  最近一次运行的指针（runner 写）

KB_PREFIX = "mcp__kb__"
# 入参里带库内路径的 kb 动词，以及各自哪个入参是路径
WIKI_PATH_ARGS = {"kb_read": ("path",), "kb_grep": ("glob_filter", "path"),
                  "kb_glob": ("pattern", "path"), "kb_ls": ("path",)}


def _library_path(value: str) -> str:
    """库内相对路径的规范写法：正斜杠分隔、不带 knowledge/ 前缀。"""
    p = str(value).replace("\\", "/")
    return p[len("knowledge/"):] if p.startswith("knowledge/") else p


def is_wiki_path(value: str) -> bool:
    """是不是 wiki 学习包里的路径：以 wiki/ 开头才是；wiki-en 一类不算。"""
    return _library_path(value).startswith("wiki/")


def wiki_use(path: str) -> tuple[int, list[str]]:
    """一条轨迹的 wiki 消费观测量：(涉 wiki 的 kb 动词调用次数, kb_read 读过的 wiki 页清单)。

    逐行解析容错非 JSON 行——轨迹是 CLI 原始 stdout，可能混横幅与残行。
    """
    hits, reads = 0, []
    for line in open(path, encoding="utf-8", errors="replace"):
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("type") != "assistant":
            continue
        for blk in (e.get("message") or {}).get("content") or []:
            if not (isinstance(blk, dict) and blk.get("type") == "tool_use"):
                continue
            name = str(blk.get("name") or "")
            inp = blk.get("input") or {}
            if not name.startswith(KB_PREFIX) or not isinstance(inp, dict):
                continue
            args = WIKI_PATH_ARGS.get(name[len(KB_PREFIX):], ())
            touched = [_library_path(inp[k]) for k in args if inp.get(k) and is_wiki_path(inp[k])]
            if touched:
                hits += 1
                if name == KB_PREFIX + "kb_read":
                    reads.append(touched[0])
    return hits, reads


def session_log_abs(rec: dict, repo_root: str) -> str | None:
    """记录内会话锚 → 绝对路径；无锚返回 None（调用方显式跳过，不猜）。

    runner 写入的是仓库相对路径（正斜杠），绝对路径（手造 fixture 等）原样接受。
    """
    p = rec.get("session_log")
    if not p:
        return None
    return p if os.path.isabs(p) else os.path.join(repo_root, *p.split("/"))


def analyze(records: list[dict], repo_root: str) -> dict:
    """逐记录按会话锚取轨迹，返回 {rows: [{id,hits,reads}], skipped: [{id,reason}]}。

    无锚（旧缓存轮）与轨迹文件已失（.tmp 清库）都进 skipped 并带原因——
    两类都取不到轨迹，参与统计只会把消费率往低处猜。
    """
    rows, skipped = [], []
    for rec in records:
        log = session_log_abs(rec, repo_root)
        if log is None:
            skipped.append({"id": rec.get("id", "?"), "reason": "无会话锚（旧缓存轮记录，KTD9 不猜）"})
            continue
        if not os.path.exists(log):
            skipped.append({"id": rec.get("id", "?"), "reason": f"轨迹文件缺失: {log}"})
            continue
        hits, reads = wiki_use(log)
        rows.append({"id": rec.get("id", "?"), "hits": hits, "reads": reads})
    return {"rows": rows, "skipped": skipped}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dataset", default="frames_small")
    ap.add_argument("--tag", default="b", help="库状态 b 或 c（与 run_e2e --tag 同键）")
    args = ap.parse_args()

    try:
        results_p = current_results(args.dataset, args.tag)
    except RunNotFound as e:
        print(f"✖ {e}")
        return 1
    with open(results_p, encoding="utf-8") as f:
        records = [json.loads(ln) for ln in f if ln.strip()]

    out = analyze(records, REPO)
    rows, skipped = out["rows"], out["skipped"]
    consumed = [r for r in rows if r["hits"] or r["reads"]]
    n_reads = sum(len(r["reads"]) for r in rows)
    print(f"缓存键 → {os.path.basename(results_p)}｜记录 {len(records)} 条"
          f"（有锚 {len(rows)}，跳过 {len(skipped)}）")
    print(f"kb 动词调用涉 wiki/ 的会话 {len(consumed)}/{len(rows)}"
          f"（消费率 {len(consumed) / len(rows):.1%}），kb_read 读 wiki 页 {n_reads} 次")
    for r in consumed:
        print(f"  {r['id']} | hit {r['hits']} | {sorted(set(r['reads']))}")
    if skipped:
        print("跳过（无会话锚/轨迹已失，不参与消费率）：")
        for s in skipped:
            print(f"  {s['id']}: {s['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
