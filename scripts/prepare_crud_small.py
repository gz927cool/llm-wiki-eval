# -*- coding: utf-8 -*-
"""物化 CRUD-RAG 小规模语料（B/C 轮归因实验用的平铺原始语料）。

与 prepare_crud_rag.py 的关键差异——目录决策权归建库对象：
- 语料**平铺**倒入 knowledge/ 根（模拟用户扔进一堆原始文件），不做任何目录归类；
- golden 不写死路径，记录期望文档的 {orig_path, sha256}，建库后由
  resolve_expected_paths 用内容指纹解析成现路径（逐字转录红线保证原文 body
  不被改写，剥 frontmatter 后哈希精确匹配）。

产物（不给 --output-dir 时）：
  tests/evals/.tmp/crud_small/knowledge/*.md     平铺原始语料（含干扰）
  tests/evals/datasets/crud_small.json           golden（带 expected_docs 指纹）
  tests/evals/.tmp/crud_small/manifest.json      {orig_path: sha256} 全语料清单

给了 --output-dir <目录>：只把语料与清单写到 <目录>（knowledge/ 与 manifest.json），
入库的 golden 不动——重新生成的 golden 写到 <目录>/golden.json，与入库版本比对，
不一致就停下。评测栈的 B 态语料这样物化（目录约定见 stack_layout.Stack.corpus_root）。

用法：
  python tests/evals/scripts/prepare_crud_small.py [--qa1 50] [--qa2 30] [--distractors 400] [--seed 42]
  python tests/evals/scripts/prepare_crud_small.py --output-dir tests/evals/.tmp/crud_small-b
"""

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
sys.path.insert(0, EVALS)
from materialize import check_output_dir, guard_golden  # noqa: E402  golden 比对与输出目录的护栏
DL = os.path.join(EVALS, ".tmp", "dl")
SPLIT = os.path.join(DL, "crud_split_merged.json")
SHARD = os.path.join(DL, "crud_docs_shard1")
SANDBOX = os.path.join(EVALS, ".tmp", "crud_small")
DATASET_OUT = os.path.join(EVALS, "datasets", "crud_small.json")

SPLIT_URL = ("https://raw.githubusercontent.com/IAAR-Shanghai/CRUD_RAG/"
             "main/data/crud_split/split_merged.json")
SHARD_URL = ("https://raw.githubusercontent.com/IAAR-Shanghai/CRUD_RAG/"
             "main/data/80000_docs/documents_dup_part_1_part_1")

_SAFE = re.compile(r'[\\/:*?"<>|\r\n\t]')


def _get(url: str, dest: str) -> None:
    if os.path.exists(dest):
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    print(f"下载 {url}")
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "kb-evals/0.1 (research)"})
            with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
                f.write(r.read())
            return
        except OSError as e:
            if i == 2:
                raise
            time.sleep(3)


def body_sha256(text: str) -> str:
    """正文指纹：strip 后哈希（ingest 补 frontmatter 不影响）。"""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def dump_flat(kb_dir: str, name: str, title: str, text: str, manifest: dict) -> str:
    """平铺写入语料目录（# 标题 + 正文），登记指纹，返回相对路径。

    同名文件已写过且内容不同时，给后来者加一段内容指纹作后缀。CRUD-RAG 源数据里有
    同 ID、不同文章的条目——直接覆盖的话，先写的那篇就不在语料里了，以它为期望文档的
    题永远对不上。同名同内容则复用同一个文件。
    """
    sha = body_sha256(text)
    rel = name + ".md"
    if manifest.get(rel) not in (None, sha):
        rel = f"{name}-{sha[:8]}.md"
        while manifest.get(rel) not in (None, sha):   # 极罕见：后缀也撞上了别的文章
            rel = rel[:-3] + "_.md"
    if manifest.get(rel) != sha:
        with open(os.path.join(kb_dir, rel), "w", encoding="utf-8") as f:
            f.write(f"# {title}\n\n{text.strip()}\n")
        manifest[rel] = sha
    return rel


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qa1", type=int, default=50)
    ap.add_argument("--qa2", type=int, default=30)
    ap.add_argument("--distractors", type=int, default=400)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--output-dir", help="只把语料与清单写到这个目录，入库的 golden 不动（评测栈的 B 态语料）")
    args = ap.parse_args()
    rng = random.Random(args.seed)

    _get(SPLIT_URL, SPLIT)
    _get(SHARD_URL, SHARD)
    data = json.load(open(SPLIT, encoding="utf-8"))

    # 输出位置：给了 --output-dir 就只写那里，入库的 golden 不动
    if args.output_dir:
        check_output_dir(args.output_dir, os.path.join(EVALS, ".tmp"))   # 这个目录会被整个重置
    sandbox = args.output_dir or SANDBOX
    kb = os.path.join(sandbox, "knowledge")
    manifest_path = os.path.join(sandbox, "manifest.json")
    golden_out = os.path.join(sandbox, "golden.json") if args.output_dir else DATASET_OUT

    # 重置输出目录（物化语料是评测产物，可整体重建）
    import shutil
    shutil.rmtree(sandbox, ignore_errors=True)
    os.makedirs(kb, exist_ok=True)
    manifest: dict[str, str] = {}

    items = []
    for cat, n, news_keys in (("qa1", args.qa1, ("news1",)),
                              ("qa2", args.qa2, ("news1", "news2"))):
        pool = data["questanswer_1doc"] if cat == "qa1" else data["questanswer_2docs"]
        rng.shuffle(pool)
        for it in pool:
            q = "".join(it.get("questions") or []).strip()
            a = "".join(it.get("answers") or []).strip()
            if len(q) < 8 or len(a) < 2:
                continue
            docs = []
            for k in news_keys:
                text = (it.get(k) or "").strip()
                if not text:
                    break
                stem = f"{it['ID']}__n{k[-1]}"
                title = _SAFE.sub(" ", (it.get("event") or it["ID"]))[:60].strip()
                rel = dump_flat(kb, stem, title, text, manifest)
                docs.append({"orig_path": rel, "sha256": manifest[rel]})
            if len(docs) != len(news_keys):
                continue
            items.append({
                "id": f"crud-{cat}-{it['ID']}",
                "input": q,
                "expected_output": a,
                "expected_docs": docs,  # 指纹而非路径——ingest 后再解析
                "task": cat,
            })
            if sum(1 for x in items if x["task"] == cat) >= n:
                break

    # 干扰语料：一行一篇，平铺同层
    n_d = 0
    with open(SHARD, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if len(line) < 200:
                continue
            dump_flat(kb, f"distractor_{n_d:05d}", _SAFE.sub(" ", line[:60]).strip(), line, manifest)
            n_d += 1
            if n_d >= args.distractors:
                break

    json.dump(manifest, open(manifest_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.makedirs(os.path.dirname(golden_out), exist_ok=True)
    with open(golden_out, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
        f.write("\n")
    if args.output_dir:
        guard_golden(golden_out, DATASET_OUT)
    print(f"golden: {len(items)} 题（qa1 {sum(1 for x in items if x['task']=='qa1')}"
          f" / qa2 {sum(1 for x in items if x['task']=='qa2')}）")
    print(f"语料平铺: {len(manifest)} 篇（干扰 {n_d}）→ {kb}")
    print(f"指纹清单 → {manifest_path}\ngolden → {golden_out}")


if __name__ == "__main__":
    sys.exit(main())
