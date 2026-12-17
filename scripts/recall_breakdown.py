# -*- coding: utf-8 -*-
"""逐题 CitationRecall 缺口归因分解。

对每题每个期望文档分类（五类口径与临时脚本一致）：
  cited        引用命中（解析成功）
  fmt          引用里有但格式未解析（F9 伪影——_unparsed 行真提及该文档名）
  read_uncited 会话用 kb_read 读过该文件但引用里没有
  hit_unread   只在 kb_search 结果里露出过，未读未引用
  nosurface    全程未出现（向量检索基底未召回）

会话轨迹按评测记录内会话锚（session_log 字段）直取；无锚或轨迹已失的题显式跳过并列出：
缺轨迹时 read_uncited / hit_unread / nosurface 三类无法区分，硬算只会把缺口
错记到 nosurface。口径按真实使用形态：读没读过只认 kb_read，本地 Read / Grep 不是知识证据。

期望路径一律取解析结果文件（评测栈就绪时按正文指纹解析写出，B 态、C 态同一原则）；
解析文件缺失或有 missing 就退出，不回落到 golden 的原始路径。

用法（仓库根）：
  .venv/Scripts/python.exe tests/evals/scripts/recall_breakdown.py --dataset frames_small --tag b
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
sys.path.insert(0, EVALS)
from expected_paths import load as load_resolved  # noqa: E402
from expected_paths import missing_docs, resolved_path  # noqa: E402
from runs import RunNotFound, current_results  # noqa: E402  最近一次运行的指针（runner 写）
from wiki_consumption import is_wiki_path, session_log_abs  # noqa: E402  会话锚解析的唯一定义点

CATS = ("cited", "fmt", "read_uncited", "hit_unread", "nosurface")

# 文件名字符集（ASCII 词符加 . -）：提及命中处紧贴这些字符，即属更长文件名的一部分
_NAMECH = re.compile(r"[A-Za-z0-9_.\-]")


def read_docs(raw: str) -> set[str]:
    """轨迹里用 kb_read 读过的知识文档名集合（index 派生物与 wiki 学习包不计）。"""
    docs = set()
    for line in raw.splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("type") != "assistant":
            continue
        for blk in (e.get("message") or {}).get("content") or []:
            if not (isinstance(blk, dict) and blk.get("type") == "tool_use"
                    and blk.get("name") == "mcp__kb__kb_read"):
                continue
            fp = str((blk.get("input") or {}).get("path", ""))
            base = os.path.basename(fp.replace("\\", "/"))
            if "index" not in base and not is_wiki_path(fp):
                docs.add(base)
    return docs


def _mentioned(raw: str, base: str) -> bool:
    """文本里是否真提及该文档名（fmt 与 hit_unread 共用判据）。

    直接子串判会撞名：期望 a.md 被 ba.md / data.md 的提及命中，缺口错记
    fmt / hit_unread。此处要求命中处两侧不是文件名字符——真实提及（JSON
    路径、路径分隔、行内文本、#锚点）天然带分隔边界，判类口径对正常
    引用与轨迹不变，仅更长文件名的子串撞中被拒。
    """
    for m in re.finditer(re.escape(base), raw):
        s, e = m.span()
        before = raw[s - 1] if s else ""
        after = raw[e] if e < len(raw) else ""
        if not (before and _NAMECH.match(before)) and not (after and _NAMECH.match(after)):
            return True
    return False


def classify_run(run: dict, raw: str, expected: list[str]) -> tuple[dict, list]:
    """单题归因：返回 (五类计数, 未 cited 的 (文档, 类别) 明细)。"""
    cited, unparsed = set(), ""
    for c in run["citations"]:
        p = c["path"]
        if p.startswith("knowledge/"):
            p = p[len("knowledge/"):]
        if c.get("_unparsed"):
            unparsed += c["_unparsed"] + "\n"
        cited.add(os.path.basename(p))
    rdocs = read_docs(raw)  # 全文 raw 另判 hit_unread（kb_search 预览露出）
    agg = dict.fromkeys(CATS, 0)
    detail = []
    for d in expected:
        if d in cited:
            k = "cited"
        elif _mentioned(unparsed, d):
            k = "fmt"
        elif d in rdocs:
            k = "read_uncited"
        elif _mentioned(raw, d):
            k = "hit_unread"
        else:
            k = "nosurface"
        agg[k] += 1
        if k != "cited":
            detail.append((d[:38], k))
    return agg, detail


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dataset", default="frames_small")
    ap.add_argument("--tag", default="b", help="库状态 b 或 c（与 run_e2e --tag 同键）")
    args = ap.parse_args()

    resolved_file = resolved_path(args.dataset, args.tag)
    if not os.path.exists(resolved_file):
        print(f"✖ 缺少期望路径解析结果 {resolved_file}（评测栈就绪时会写出来）")
        return 1
    resolved = load_resolved(resolved_file)
    miss = missing_docs(resolved)
    if miss:
        print(f"✖ 期望路径解析有 missing（{len(miss)} 篇），归因会把缺口错记到 nosurface："
              f"例如 {[p for _, p in miss[:3]]}")
        return 1
    expected_of = {gid: r["expected_paths"] for gid, r in resolved.items()}

    try:
        results_p = current_results(args.dataset, args.tag)
    except RunNotFound as e:
        print(f"✖ {e}")
        return 1
    with open(results_p, encoding="utf-8") as f:
        records = [json.loads(ln) for ln in f if ln.strip()]

    agg = dict.fromkeys(CATS, 0)
    detail, skipped = [], []
    for rec in records:
        log = session_log_abs(rec, REPO)
        if log is None or not os.path.exists(log):
            reason = "无会话锚（旧缓存轮记录）" if log is None else f"轨迹文件缺失: {log}"
            skipped.append((rec["id"], reason))
            continue
        with open(log, encoding="utf-8", errors="replace") as f:
            raw = f.read()
        expected = [os.path.basename(p) for p in expected_of.get(rec["id"], [])]
        a, d = classify_run(rec, raw, expected)
        for k, v in a.items():
            agg[k] += v
        if d:
            detail.append((rec["id"], d))

    total = sum(agg.values())
    print(f"== {args.dataset}（状态 {args.tag}，期望路径取解析结果）：期望文档 {total} 个")
    if total:
        for k in CATS:
            print(f"   {k:13s} {agg[k]:3d} ({agg[k] / total:.1%})")
    for gid, d in detail:
        print(f"   {gid}: " + "; ".join(f"{doc}[{k}]" for doc, k in d))
    if skipped:
        print(f"跳过 {len(skipped)} 题（缺轨迹无法区分后三类，不硬算）：")
        for gid, reason in skipped:
            print(f"   {gid}: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
