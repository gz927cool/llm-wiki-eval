# -*- coding: utf-8 -*-
"""物化 frames_small：FRAMES 小规模端到端沙箱（wiki 机制更新后的快速验证轮）。

与 prepare_frames.py 的差别（其余复用其函数与缓存，全离线）：
- 语料只装 round-2 golden 的子集所需页 + 干扰页，总量 ~100 页（建库会话可 1-2 个跑完）；
- golden 期望页带 frontmatter tags（tagged corpus，pf.page_tags_of 注入——模拟成员
  源头标签）；golden 记 source_tags 字段（圈定期望：本题期望页全带此标签）；
- 物化时直接记 manifest.json 指纹清单（口径同 prepare_frames_manifest.py：
  剥 frontmatter 与首个 "# 标题" 行后正文 strip 的 sha256——成员标签不进正文指纹），
  免去事后补采步骤；
- golden 抽样分层同 prepare_frames（按 reasoning_types 配额），种子固定可复现。

产物（不入库）：.tmp/frames_small/{knowledge/wiki-en/*.md, manifest.json}
               datasets/frames_small.json（入库）

用法：
  python tests/evals/scripts/prepare_frames_small.py [--limit 20] [--corpus-cap 100] [--seed 42]
"""

import argparse
import json
import os
import random
import shutil
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
import prepare_frames as pf  # noqa: E402  复用 load_tsv/row_links/slug_of/_title_of/load_raw_cache/_clean_wikitext
from fingerprints import body_sha256  # noqa: E402  正文指纹共用口径（成员标签不进指纹）

EVALS = os.path.normpath(os.path.join(_HERE, ".."))
SANDBOX = os.path.join(EVALS, ".tmp", "frames_small")
KB_ROOT = os.path.join(SANDBOX, "knowledge")
KB_CORPUS = os.path.join(KB_ROOT, "wiki-en")
MANIFEST = os.path.join(SANDBOX, "manifest.json")
DATASET_OUT = os.path.join(EVALS, "datasets", "frames_small.json")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=20, help="golden 题数")
    ap.add_argument("--corpus-cap", type=int, default=100, help="语料页数上限")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    with open(os.path.join(EVALS, "datasets", "frames.json"), encoding="utf-8") as f:
        goldens = json.load(f)
    raw = pf.load_raw_cache()

    # round-2 golden 里分层抽样（缓存全命中，不需要再过 TSV 的题级筛选）
    by_type: dict[str, list[dict]] = {}
    for g in goldens:
        by_type.setdefault(g["reasoning_type"], []).append(g)
    quota = {t: max(1, round(args.limit * len(v) / len(goldens))) for t, v in by_type.items()}
    sampled = []
    for t, v in sorted(by_type.items()):
        rng.shuffle(v)
        sampled.extend(v[: quota[t]])
    sampled = sampled[: args.limit]
    print(f"抽样 {len(sampled)} 题（{len(by_type)} 个 reasoning 类型）")

    # golden 页 slug → 从缓存还原正文需要的 title 映射（slug 不可逆，走 TSV 的 url 并集）
    rows = pf.load_tsv()
    url_by_slug: dict[str, str] = {}
    for row in rows:
        for url in pf.row_links(row):
            url_by_slug.setdefault(pf.slug_of(url), url)

    golden_slugs, missing_cache = set(), []
    for g in sampled:
        for p in g["expected_paths"]:
            slug = p[:-3].rsplit("/", 1)[-1]
            if pf._title_of(url_by_slug[slug]) not in raw:
                missing_cache.append(slug)
            golden_slugs.add(slug)
    if missing_cache:
        sys.exit(f"golden 页缺缓存 {len(missing_cache)} 篇，例如 {missing_cache[:3]}")

    # 语料：golden 页全保留 + 干扰页随机补足（round-2 golden 之外其余页）
    other = [s for s in url_by_slug
             if s not in golden_slugs and pf._title_of(url_by_slug[s]) in raw
             and s not in {p[:-3].rsplit("/", 1)[-1] for g in goldens for p in g["expected_paths"]}]
    rng.shuffle(other)
    kept = golden_slugs | set(other[: max(0, args.corpus_cap - len(golden_slugs))])

    for g in sampled:
        g["source_tags"] = [pf.source_tag_of(g["id"])]
    page_tags = pf.page_tags_of(sampled)

    shutil.rmtree(KB_CORPUS, ignore_errors=True)
    os.makedirs(KB_CORPUS, exist_ok=True)
    manifest = {}
    tagged = 0
    for slug in sorted(kept):
        title = pf._title_of(url_by_slug[slug])
        text = f"# {title}\n\n{pf.page_text(raw[title]).strip()}\n"  # 物化时刻清洗
        tags = page_tags.get(slug)
        if tags:
            text = pf.tags_frontmatter(tags) + text
            tagged += 1
        with open(os.path.join(KB_CORPUS, slug + ".md"), "w", encoding="utf-8") as f:
            f.write(text)
        manifest[f"wiki-en/{slug}.md"] = body_sha256(text)
    print(f"语料物化: {len(kept)} 页（golden {len(golden_slugs)}，干扰 {len(kept) - len(golden_slugs)}，"
          f"带标 {tagged}）→ {KB_CORPUS}")

    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    with open(DATASET_OUT, "w", encoding="utf-8") as f:
        json.dump(sampled, f, ensure_ascii=False, indent=1)
        f.write("\n")
    n_paths = sum(len(g["expected_paths"]) for g in sampled)
    print(f"golden: {len(sampled)} 题（期望路径共 {n_paths}，平均 {n_paths / len(sampled):.1f}）→ {DATASET_OUT}")
    print(f"指纹清单: {len(manifest)} 篇 → {MANIFEST}")


if __name__ == "__main__":
    sys.exit(main())
