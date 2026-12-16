# -*- coding: utf-8 -*-
"""物化 CRUD-RAG 小规模语料（C 轮：完整建库归因实验）。

与 prepare_crud_rag.py 的关键差异——目录决策权归建库对象：
- 语料**平铺**倒入 knowledge/ 根（模拟用户扔进一堆原始文件），不做任何目录归类；
- golden 不写死路径，记录期望文档的 {orig_path, sha256}，ingest 后由
  resolve_expected_paths.py 用内容指纹解析成现路径（逐字转录红线保证
  原文 body 不被改写，剥 frontmatter 后哈希精确匹配）。

产物：
  tests/evals/.tmp/crud_small/knowledge/*.md     平铺原始语料（含干扰）
  tests/evals/datasets/crud_small.json           golden（带 expected_docs 指纹）
  tests/evals/.tmp/crud_small/manifest.json      {orig_path: sha256} 全语料清单

用法：
  python tests/evals/scripts/prepare_crud_small.py [--qa1 50] [--qa2 30] [--distractors 400] [--seed 42]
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
DL = os.path.join(EVALS, ".tmp", "dl")
SPLIT = os.path.join(DL, "crud_split_merged.json")
SHARD = os.path.join(DL, "crud_docs_shard1")
SANDBOX = os.path.join(EVALS, ".tmp", "crud_small")
KB = os.path.join(SANDBOX, "knowledge")
DATASET_OUT = os.path.join(EVALS, "datasets", "crud_small.json")
MANIFEST = os.path.join(SANDBOX, "manifest.json")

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


def dump_flat(name: str, title: str, text: str, manifest: dict) -> str:
    """平铺写入 knowledge/ 根（# 标题 + 正文），登记指纹。"""
    rel = name + ".md"
    with open(os.path.join(KB, rel), "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n{text.strip()}\n")
    manifest[rel] = body_sha256(text)
    return rel


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qa1", type=int, default=50)
    ap.add_argument("--qa2", type=int, default=30)
    ap.add_argument("--distractors", type=int, default=400)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    _get(SPLIT_URL, SPLIT)
    _get(SHARD_URL, SHARD)
    data = json.load(open(SPLIT, encoding="utf-8"))

    # 重置沙箱（C 轮语料是评测产物，可整体重建）
    import shutil
    shutil.rmtree(SANDBOX, ignore_errors=True)
    os.makedirs(KB, exist_ok=True)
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
                docs.append({"orig_path": dump_flat(stem, title, text, manifest),
                             "sha256": manifest[stem + ".md"]})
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
            dump_flat(f"distractor_{n_d:05d}", _SAFE.sub(" ", line[:60]).strip(), line, manifest)
            n_d += 1
            if n_d >= args.distractors:
                break

    json.dump(manifest, open(MANIFEST, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.makedirs(os.path.dirname(DATASET_OUT), exist_ok=True)
    with open(DATASET_OUT, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"golden: {len(items)} 题（qa1 {sum(1 for x in items if x['task']=='qa1')}"
          f" / qa2 {sum(1 for x in items if x['task']=='qa2')}）")
    print(f"语料平铺: {len(manifest)} 篇（干扰 {n_d}）→ {KB}")
    print(f"指纹清单 → {MANIFEST}\ngolden → {DATASET_OUT}")


if __name__ == "__main__":
    sys.exit(main())
