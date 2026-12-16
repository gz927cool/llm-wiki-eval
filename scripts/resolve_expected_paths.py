# -*- coding: utf-8 -*-
"""解析 golden 期望文档的现路径（C 轮，建库会话之后跑）。

原理：物化时给每篇原文记了正文 sha256（crud_small 由 prepare_crud_small.py
记在 golden.expected_docs；frames 由 prepare_frames_manifest.py 记在 manifest.json，
须在 ingest 前跑）；kb-ingest 的逐字转录红线保证原文 body 不被改写
（frontmatter/目录/文件名都可能变）——剥掉 frontmatter 与标题行后哈希，
即可把文档身份解析成 ingest 之后的现路径。

产物：tests/evals/.tmp/<dataset>/resolved.json
  {golden_id: {"expected_paths": [现路径...], "missing": [找不到的 orig_path...]}}

用法：
  python tests/evals/scripts/resolve_expected_paths.py --dataset crud_small
  python tests/evals/scripts/resolve_expected_paths.py --dataset frames
"""

import argparse
import hashlib
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))

_FRONTMATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.S)


def body_hashes(path: str) -> set[str]:
    """文件内容的候选指纹集合：剥 frontmatter 后，再去掉首个 # 标题行（物化格式）。"""
    with open(path, encoding="utf-8") as f:
        content = f.read()
    content = _FRONTMATTER.sub("", content)
    candidates = {hashlib.sha256(content.strip().encode("utf-8")).hexdigest()}
    m = re.match(r"\A#\s+[^\n]*\n+", content)
    if m:  # 物化写入的 "# 标题\n\n" 行——去掉后再算一次
        stripped = content[m.end():]
        candidates.add(hashlib.sha256(stripped.strip().encode("utf-8")).hexdigest())
    return candidates


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="crud_small")
    args = ap.parse_args()

    sandbox = os.path.join(EVALS, ".tmp", args.dataset)
    kb_root = os.path.join(sandbox, "knowledge")
    manifest = json.load(open(os.path.join(sandbox, "manifest.json"), encoding="utf-8"))
    with open(os.path.join(EVALS, "datasets", f"{args.dataset}.json"), encoding="utf-8") as f:
        goldens = json.load(f)

    # 现库全树 → {指纹: 现路径}（派生物不算：index.md/extra.md/wiki/）
    sha_to_path: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(kb_root):
        dirnames[:] = [d for d in dirnames if d not in ("cache", "scripts", "assets") and d != "wiki"]
        for fn in filenames:
            if fn.startswith(".") or fn in ("index.md", "extra.md"):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), kb_root).replace("\\", "/")
            for h in body_hashes(os.path.join(dirpath, fn)):
                sha_to_path.setdefault(h, rel)

    resolved, n_missing = {}, 0
    for g in goldens:
        paths, missing = [], []
        if "expected_docs" in g:  # crud_small 形：指纹记在 golden 里
            docs = g["expected_docs"]
        else:  # frames 形：expected_paths + manifest 指纹清单（ ingest 前采集）
            docs = [{"orig_path": p, "sha256": manifest[p]}
                    for p in g["expected_paths"] if p in manifest]
            missing.extend(p for p in g["expected_paths"] if p not in manifest)
        for doc in docs:
            cur = sha_to_path.get(doc["sha256"])
            (paths.append(cur) if cur else missing.append(doc["orig_path"]))
        n_missing += len(missing)
        resolved[g["id"]] = {"expected_paths": paths, "missing": missing}

    out = os.path.join(sandbox, "resolved.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(resolved, f, ensure_ascii=False, indent=1)
        f.write("\n")
    n_lost = sum(1 for r in resolved.values() if r["missing"])
    print(f"golden {len(goldens)} 题解析完成；丢失文档 {n_missing} 篇（涉及 {n_lost} 题）→ {out}")
    if n_missing:
        print("⚠ 丢失即 ingest 未保留原文（逐字转录红线被破）或内容被改写——这些题引用召回将记 0")


if __name__ == "__main__":
    sys.exit(main())
