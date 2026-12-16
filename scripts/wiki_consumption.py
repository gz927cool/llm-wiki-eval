# -*- coding: utf-8 -*-
"""wiki 消费率离线分析（R12：只读离线件，不动 kb_search/kb_read 采集面）。

合并升格自两支临时脚本（.tmp/frames_small_wiki_q.py + frames_small_wiki_use.py）：
统计一轮 e2e 里消费 knowledge/wiki/ 学习包的会话占比，并把消费明细映射回题目。
临时脚本靠 retrieval[:20] 类排序启发式把 ~/.claude 轨迹目录映射回 (run, id)，
升格后改为按 e2e 记录内会话锚（session_log 字段，runner 写入，见 KTD9）直取
轨迹；无锚记录（旧缓存轮、超时占位）与锚指向文件已失的记录显式跳过并列出，
不猜。轨迹即 run_one 落盘的 headless claude stream-json 原始 stdout。

用法（仓库根）：
  .venv/Scripts/python.exe tests/evals/scripts/wiki_consumption.py --dataset frames_small --tag c
"""
import argparse
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
sys.path.insert(0, _HERE)
from fingerprints import results_path  # noqa: E402  e2e 结果路径唯一构造点（与 runner 同键）

WIKI = re.compile(r"knowledge[/\\]wiki[/\\]")  # 工具入参里的 wiki 学习包路径（斜杠两写都认）


def wiki_use(path: str) -> tuple[int, list[str]]:
    """一条轨迹的 wiki 消费观测量：(涉 wiki 的工具调用次数, Read 的 wiki 页清单)。

    口径保留自临时脚本：任何 tool_use 入参 JSON 里出现 knowledge/wiki/ 计一次
    hit；Read 的路径含 wiki 即消费，wiki-en 是外部语料不算 OKF 学习包。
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
            inp = blk.get("input") or {}
            if blk.get("name") == "Read":
                fp = str(inp.get("file_path", ""))
                if "wiki" in fp and "wiki-en" not in fp:
                    reads.append(fp)
            if WIKI.search(json.dumps(inp, ensure_ascii=False)):
                hits += 1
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
    ap.add_argument("--tag", default="", help="结果文件标记（与 run_e2e --tag 同键定位缓存）")
    args = ap.parse_args()

    results_p = results_path(args.dataset, args.tag)
    if not os.path.exists(results_p):
        print(f"✖ 无 e2e 结果缓存 {results_p}（先跑 run_e2e.py --dataset {args.dataset} --tag {args.tag}）")
        return 1
    with open(results_p, encoding="utf-8") as f:
        records = [json.loads(ln) for ln in f if ln.strip()]

    out = analyze(records, REPO)
    rows, skipped = out["rows"], out["skipped"]
    consumed = [r for r in rows if r["hits"] or r["reads"]]
    n_reads = sum(len(r["reads"]) for r in rows)
    print(f"缓存键 → {os.path.basename(results_p)}｜记录 {len(records)} 条"
          f"（有锚 {len(rows)}，跳过 {len(skipped)}）")
    print(f"工具调用涉 knowledge/wiki/ 的会话 {len(consumed)}/{len(rows)}"
          f"（消费率 {len(consumed) / len(rows):.1%}），Read wiki 页 {n_reads} 次")
    for r in consumed:
        print(f"  {r['id']} | hit {r['hits']} | {sorted(set(r['reads']))}")
    if skipped:
        print("跳过（无会话锚/轨迹已失，不参与消费率）：")
        for s in skipped:
            print(f"  {s['id']}: {s['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
