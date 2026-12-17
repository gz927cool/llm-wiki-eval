# -*- coding: utf-8 -*-
"""物化 FRAMES 的子集沙箱：按题数与语料页上限切出一份数据集（默认 frames_small）。

与 prepare_frames.py 的差别（其余复用其函数与缓存）：
- 语料只装 round-2 golden 的子集所需页 + 干扰页，总量 ~100 页（建库会话可 1-2 个跑完）；
- golden 期望页带 frontmatter tags（tagged corpus，pf.page_tags_of 注入——模拟成员
  源头标签）；golden 记 source_tags 字段（圈定期望：本题期望页全带此标签）；
- 物化时直接记 manifest.json 指纹清单（口径同 prepare_frames_manifest.py：
  剥 frontmatter 与首个 "# 标题" 行后正文 strip 的 sha256——成员标签不进正文指纹），
  免去事后补采步骤；
- golden 抽样分层同 prepare_frames（按 reasoning_types 配额），种子固定可复现；题数加大时
  抽样结果是原题集的延伸（同一种子下，小题集是 大题集的前缀）。

产物（不入库）：.tmp/<name>/{knowledge/wiki-en/*.md, manifest.json}
               datasets/<name>.json

语料页来自 prepare_frames 的原始缓存（.tmp/dl/frames_wiki_raw_cache.json）；题数或页数超出
缓存已有的页时，先用 prepare_frames.fetch_raw 把缺的页抓进缓存再跑本脚本。

给了 --output-dir <目录>：只把语料与清单写到 <目录>（knowledge/wiki-en/ 与
manifest.json），入库的 golden 不动——重新生成的 golden 写到 <目录>/golden.json，
有入库版本时与之比对，不一致就停下。评测栈的 B 态语料这样物化（目录约定见
stack_layout.Stack.corpus_root）。

用法：
  python tests/evals/scripts/prepare_frames_small.py                       # frames_small：20 题、100 页
  python tests/evals/scripts/prepare_frames_small.py --name frames_medium --limit 50 --corpus-cap 300
  python tests/evals/scripts/prepare_frames_small.py --output-dir tests/evals/.tmp/frames_small-b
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
sys.path.insert(0, EVALS)
from materialize import check_output_dir, guard_golden  # noqa: E402  golden 比对与输出目录的护栏


def paths(name: str, output_dir: str = "") -> dict:
    """数据集名 → 落点（语料目录、指纹清单、golden 文件）。

    给了 output_dir：语料与清单都写到该目录，重新生成的 golden 写到其中的
    golden.json（入库的 golden 不动，写完再与入库版本比对）。"""
    sandbox = output_dir or os.path.join(EVALS, ".tmp", name)
    return {
        "corpus": os.path.join(sandbox, "knowledge", "wiki-en"),
        "manifest": os.path.join(sandbox, "manifest.json"),
        "dataset": (os.path.join(sandbox, "golden.json") if output_dir
                    else os.path.join(EVALS, "datasets", f"{name}.json")),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="frames_small", help="数据集名（也是沙箱目录名）")
    ap.add_argument("--limit", type=int, default=20, help="golden 题数")
    ap.add_argument("--corpus-cap", type=int, default=100, help="语料页数上限")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--output-dir", help="只把语料与清单写到这个目录，入库的 golden 不动（评测栈的 B 态语料）")
    args = ap.parse_args()
    rng = random.Random(args.seed)

    # 输出位置：给了 --output-dir 就只写那里，入库的 golden 不动
    if args.output_dir:
        check_output_dir(args.output_dir, os.path.join(EVALS, ".tmp"))   # 只重置其中的语料子目录，但目录仍要落在 .tmp 里
    out = paths(args.name, args.output_dir)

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

    # 给 golden 期望页打 frontmatter 标签的辅助函数在 prepare_frames.py 里；当前检出若不带它们，
    # 本次物化就不加标签、golden 也不记 source_tags（只有按标签圈定的检索评测用到这两样）
    tag_helpers = ("source_tag_of", "page_tags_of", "tags_frontmatter")
    page_tags: dict = {}
    if all(hasattr(pf, n) for n in tag_helpers):
        for g in sampled:
            g["source_tags"] = [pf.source_tag_of(g["id"])]
        page_tags = pf.page_tags_of(sampled)
    else:
        print("提示：prepare_frames.py 未提供标签辅助函数，本次物化不加 frontmatter 标签")

    shutil.rmtree(out["corpus"], ignore_errors=True)
    os.makedirs(out["corpus"], exist_ok=True)
    manifest = {}
    tagged = 0
    for slug in sorted(kept):
        title = pf._title_of(url_by_slug[slug])
        text = f"# {title}\n\n{pf.page_text(raw[title]).strip()}\n"  # 物化时刻清洗
        tags = page_tags.get(slug)
        if tags:
            text = pf.tags_frontmatter(tags) + text
            tagged += 1
        with open(os.path.join(out["corpus"], slug + ".md"), "w", encoding="utf-8") as f:
            f.write(text)
        manifest[f"wiki-en/{slug}.md"] = body_sha256(text)
    print(f"语料物化: {len(kept)} 页（golden {len(golden_slugs)}，干扰 {len(kept) - len(golden_slugs)}，"
          f"带标 {tagged}）→ {out['corpus']}")

    with open(out["manifest"], "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.makedirs(os.path.dirname(out["dataset"]), exist_ok=True)
    with open(out["dataset"], "w", encoding="utf-8") as f:
        json.dump(sampled, f, ensure_ascii=False, indent=1)
        f.write("\n")
    tracked = paths(args.name)["dataset"]   # 入库的 golden；没有入库版本的数据集无从比对
    if args.output_dir and os.path.exists(tracked):
        guard_golden(out["dataset"], tracked)
    n_paths = sum(len(g["expected_paths"]) for g in sampled)
    print(f"golden: {len(sampled)} 题（期望路径共 {n_paths}，平均 {n_paths / len(sampled):.1f}）→ {out['dataset']}")
    print(f"指纹清单: {len(manifest)} 篇 → {out['manifest']}")


if __name__ == "__main__":
    sys.exit(main())
