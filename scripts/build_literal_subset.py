# -*- coding: utf-8 -*-
"""从已建好的评测库生成「字面型」query 子集：专名、编号、代码式 token。

为什么另造子集：现有 golden 以语义型问题为主（改写、同义、多跳），字面型收益会被
平均掉，看起来「BM25 没提升」（见任务 6.3 与 2026-12-11 方案问答）。字面型查询的
定义是「措辞必须一致」——用只出现在**一篇**文档里的罕见 token 造题，正确文档唯一
且可判，不掺语义成分。

生成规则全部确定性（同一份库重复跑输出逐字一致）：
1. 只取 type='original' 的 chunk（原文才是证据）；
2. token 形态 `[A-Za-z][A-Za-z0-9_.-]{4,}`（英文术语、版本号、错误码、型号）；
3. 跨文档 df==1 才算罕见；命中多篇的 token 有歧义，不能用；
4. 每篇文档取字典序最小的那个 token（保证可复现），一文档一题；
5. query 就是 token 原样，不加任何修饰——它们测的是词面命中，不是语义。

用法：
  .venv/Scripts/python.exe tests/evals/scripts/build_literal_subset.py --dataset frames_small
产物：tests/evals/datasets/literal_<dataset>.json
"""
import argparse
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # tests/evals

from kb_sandbox import SandboxKB  # noqa: E402  import 即设沙箱 env

TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{3,}[A-Za-z0-9]")   # 收尾必须是字母数字（吃掉句点）

# 高频功能词与常见技术词：df 可能恰为 1，但对人不是「专名」，留着会造出无意义题目
STOP = frozenset("""
about after again against because before being below between could doing during
every first found great http https index other shall should since still their
there these thing think those through under until using value where which while
whole would write years
""".split())


def _tokens(text: str) -> set[str]:
    return {t for t in TOKEN.findall(text or "") if t.lower() not in STOP}


def _name_score(t: str) -> int:
    """越像专名分越高：带数字（型号/编号）、带连字符或点（`bge-m3`、`ADUG.`）、
    全大写缩写、首字母大写、够长。按字典序取最小会让整份题集全是 A 开头的词，
    那不是「字面型」，那是「字母表」——所以先按这个分排序。"""
    s = 0
    if any(c.isdigit() for c in t):
        s += 3
    if any(c in t for c in "-_."):
        s += 2
    if len(t) >= 3 and t.isupper():
        s += 2
    if t[:1].isupper():
        s += 1
    if len(t) >= 8:
        s += 1
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="frames_small")
    ap.add_argument("--max-per-doc", type=int, default=1,
                    help="每篇文档最多出几题（默认 1，保持题集不被长文档主导）")
    args = ap.parse_args()

    sandbox = SandboxKB(args.dataset, embedding="real")

    conn = sandbox._pg_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT path, text FROM chunks WHERE type = 'original' ORDER BY path")
        rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        # 不靠 _built() 判：它把「重建标记在场」也算未建，而中断留下的标记不影响
        # 已灌满的库读原文——这里只关心原文 chunk 有没有
        print(f"✖ {args.dataset} 库内没有 type=original 的 chunk：先建库再生成字面型子集",
              file=sys.stderr)
        return 2

    df: dict[str, set[str]] = {}
    per_doc: dict[str, set[str]] = {}
    for path, text in rows:
        toks = _tokens(text)
        per_doc.setdefault(path, set()).update(toks)
        for t in toks:
            df.setdefault(t, set()).add(path)

    items = []
    for path in sorted(per_doc):
        rare = sorted(t for t in per_doc[path] if len(df[t]) == 1)
        best = sorted(rare, key=lambda t: (-_name_score(t), t))[:args.max_per_doc]
        for i, token in enumerate(best):
            items.append({
                "id": f"literal-{path}-{i}",
                "input": token,                      # 原样送入，不做任何改写
                "expected_output": token,
                "expected_paths": [path],
                "task": "literal-token",
            })

    if not items:
        print("✖ 没有造出字面型题目：语料里没有 df==1 的英文/编号 token", file=sys.stderr)
        return 2

    out_p = os.path.join(_HERE, "..", "datasets", f"literal_{args.dataset}.json")
    with open(out_p, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    print(f"字面型子集：{len(items)} 题 / {len(per_doc)} 篇文档 → {os.path.normpath(out_p)}")
    print(f"样例题：{items[0]['input']} → {items[0]['expected_paths'][0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
