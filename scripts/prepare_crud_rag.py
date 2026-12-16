# -*- coding: utf-8 -*-
"""物化 CRUD-RAG 数据集为 kb 评测沙箱语料 + golden 数据集。

来源：GitHub IAAR-Shanghai/CRUD_RAG（Apache-2.0）。
- 查询集 data/crud_split/split_merged.json：questanswer_1doc/2docs 子集，
  文档正文内嵌于查询（news1/news2 字段），golden 路径直接可得；
- 干扰语料 data/80000_docs/ 分片：一行一篇新闻文档（约 1930 篇/片），
  取一片采样至 ~2000 篇兼作干扰项。

产物（均可重跑重建，不入库）：
  tests/evals/.tmp/crud_rag/knowledge/news-zh/*.md
  tests/evals/datasets/crud_rag.json   （golden，入库）

用法：
  python tests/evals/scripts/prepare_crud_rag.py [--qa1 100] [--qa2 50] [--distractors 2000] [--seed 42]
"""

import argparse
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
KB_CORPUS = os.path.join(EVALS, ".tmp", "crud_rag", "knowledge", "news-zh")
DATASET_OUT = os.path.join(EVALS, "datasets", "crud_rag.json")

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
            print(f"  重试 {i + 1}/3: {e}")
            time.sleep(3)


def safe_name(s: str) -> str:
    return "_".join(_SAFE.sub(" ", s).split())[:80] or "untitled"


def write_doc(rel_stem: str, title: str, text: str) -> None:
    path = os.path.join(KB_CORPUS, rel_stem + ".md")
    if os.path.exists(path):  # 同 ID 同位文件幂等覆盖，重跑安全
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n{text.strip()}\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qa1", type=int, default=100, help="单文档 QA 抽样数")
    ap.add_argument("--qa2", type=int, default=50, help="双文档 QA 抽样数")
    ap.add_argument("--distractors", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    _get(SPLIT_URL, SPLIT)
    _get(SHARD_URL, SHARD)
    data = json.load(open(SPLIT, encoding="utf-8"))
    os.makedirs(KB_CORPUS, exist_ok=True)
    os.makedirs(os.path.dirname(DATASET_OUT), exist_ok=True)

    # golden 文档 + 查询：qa1 单文档（news1），qa2 双文档（news1+news2）
    items = []
    for cat, n, news_keys in (("qa1", args.qa1, ("news1",)),
                              ("qa2", args.qa2, ("news1", "news2"))):
        pool = data["questanswer_1doc"] if cat == "qa1" else data["questanswer_2docs"]
        rng.shuffle(pool)
        for it in pool:
            q_list, a_list = it.get("questions") or [], it.get("answers") or []
            if not q_list or not a_list:
                continue
            # questions/answers 是按字拆分的字符数组（中位数 50 字/条），join 还原整句
            question = "".join(q_list).strip()
            answer = "".join(a_list).strip()
            if len(question) < 8 or len(answer) < 2:
                continue  # 还原后仍过短 → 数据噪声，弃
            paths = []
            for k in news_keys:
                text = it.get(k)
                if not text or not text.strip():
                    break
                stem = f"{it['ID']}__n{k[-1]}"
                write_doc(stem, safe_name(it.get("event") or it["ID"]), text)
                paths.append(f"news-zh/{stem}.md")
            if len(paths) != len(news_keys):
                continue  # 任一 golden 文档缺失即弃该题
            items.append({
                "id": f"crud-{cat}-{it['ID']}",
                "input": question,
                "expected_output": answer,
                "expected_paths": paths,
                "task": cat,
            })
            if sum(1 for x in items if x["task"] == cat) >= n:
                break

    # 干扰语料：一行一篇，过滤过短行
    n_d = 0
    with open(SHARD, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if len(line) < 200:
                continue
            write_doc(f"distractor_{n_d:05d}", safe_name(line[:60]), line)
            n_d += 1
            if n_d >= args.distractors:
                break

    with open(DATASET_OUT, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
        f.write("\n")
    n_docs = len([fn for fn in os.listdir(KB_CORPUS) if fn.endswith(".md")])
    print(f"golden: {len(items)} 题（qa1 {sum(1 for x in items if x['task'] == 'qa1')}"
          f" / qa2 {sum(1 for x in items if x['task'] == 'qa2')}）")
    print(f"语料物化: {n_docs} 篇（干扰 {n_d}）→ {KB_CORPUS}")
    print(f"→ {DATASET_OUT}")


if __name__ == "__main__":
    sys.exit(main())
