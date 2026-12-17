# -*- coding: utf-8 -*-
"""物化 FRAMES 数据集为 kb 评测沙箱语料 + golden 数据集。

来源：HF google/frames-benchmark（test.tsv，824 题，Apache-2.0）。
数据集只带 wiki URL，正文需抓取（Wikipedia API explaintext，限速+本地缓存）。

产物（均可重跑重建，不入库）：
  tests/evals/.tmp/frames/knowledge/wiki-en/<slug>.md   全量并集语料（兼作干扰项）
  tests/evals/datasets/frames.json                       golden（入库）

用法：
  python tests/evals/scripts/prepare_frames.py [--limit 150] [--seed 42]
"""

import argparse
import ast
import csv
import html
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
DL = os.path.join(EVALS, ".tmp", "dl")
TSV = os.path.join(DL, "frames_test.tsv")
RAW_CACHE = os.path.join(DL, "frames_wiki_raw_cache.json")  # raw wikitext 缓存（清洗发生在物化时刻）
KB_CORPUS = os.path.join(EVALS, ".tmp", "frames", "knowledge", "wiki-en")
DATASET_OUT = os.path.join(EVALS, "datasets", "frames.json")

TSV_URL = "https://huggingface.co/datasets/google/frames-benchmark/resolve/main/test.tsv"
API = ("https://en.wikipedia.org/w/api.php?action=query&prop=extracts"
       "&explaintext=1&redirects=1&format=json&titles={titles}")
BATCH = 10  # 旧 extracts 批量路径的参数（已被 raw 路径取代，保留给缓存格式兼容）


def _wikitable(m) -> str:
    """{| ... |} 块 → markdown 表格：内容全保留（F 语料缺口——roster/奖牌表曾被
    整块丢弃），嵌套表格/rowspan/样式属性丢弃，首行作表头。不求完备，可 Grep/Read 即可。
    兼容两种单元格写法：单行多格（!! / || 分隔）与每格一行（连续 |-less 单格行并为同一行）。"""
    rows: list[list[str]] = []
    row: list[str] = []

    def flush() -> None:
        nonlocal row
        if row:
            rows.append(row)
            row = []

    for ln in m.group(0).splitlines():
        s = ln.strip()
        if s.startswith("{|") or s.startswith("|}") or s.startswith("|-"):
            flush()
            continue
        if s.startswith("!") or s.startswith("|"):
            cells = [c.strip() for c in re.split(r"\!\!|\|\|", s.lstrip("!|"))]
            if len(cells) > 1:
                flush()
                rows.append(cells)
            else:
                row.append(cells[0])
    flush()
    if not rows:
        return ""
    out = []
    for i, r in enumerate(rows):
        out.append("| " + " | ".join(r) + " |")
        if i == 0:
            out.append("|" + "---|" * len(r))
    return "\n".join(out)


def _clean_wikitext(raw: str) -> str:
    """raw wikitext → 可检索纯文本：去 ref/模板/注释，表格转 markdown，
    链接取显示词，标题 == X == 转 markdown ##（利用 kb 按标题切块）。不求完备，语料够干净即可。"""
    import re
    t = raw
    t = re.sub(r"<!--.*?-->", "", t, flags=re.S)
    t = re.sub(r"<ref[^>/]*?/>", "", t, flags=re.I)
    t = re.sub(r"<ref.*?</ref>", "", t, flags=re.S | re.I)
    t = re.sub(r"<[^>\n]+>", "", t)                      # 其余 HTML 标签
    for _ in range(8):                                    # 模板可嵌套，反复剥内层
        t2 = re.sub(r"\{\{[^{}]*\}\}", "", t)
        if t2 == t:
            break
        t = t2
    t = re.sub(r"\{\|.*?\|\}", _wikitable, t, flags=re.S)  # 表格 → markdown
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]|]+)\]\]", r"\1", t)  # [[a|b]]/[[b]] → b
    t = re.sub(r"'{2,}", "", t)                           # 粗斜体标记
    t = re.sub(r"^\s*=+\s*(.+?)\s*=+\s*$", _heading, t, flags=re.M)  # == X == → ## X
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def _heading(m) -> str:
    return "#" * min(m.group(0).count("=") // 2, 6) + " " + m.group(1)


# ---------- 渲染 HTML 侧数据表格（模板转译表格的来源——roster/奖牌表等不在 raw wikitext 里） ----------

_HTML_TABLE_RE = re.compile(r"<table\b([^>]*)>(.*?)</table>", re.S | re.I)
_HTML_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_HTML_CELL_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.S | re.I)
_NOISE_TABLE = re.compile(r"class=\"[^\"]*\b(navbox|metadata|ambox|sidebar|mbox-small|toc)\b",
                          re.I)  # 词边界——"toccolours"（roster 表惯用样式）不是目录表


def _html_cell_text(cell: str) -> str:
    t = re.sub(r"<[^>]+>", " ", cell)
    t = html.unescape(t)
    return " ".join(t.split())


def _html_tables(html_text: str, already: str) -> str:
    """渲染 HTML 里的数据表格 → markdown。跳过导航/维护类表格，以及表头已出现在
    wikitext 清洗产物中的表（内联表已由 _wikitable 就地转换，避免双份）。"""
    out = []
    for tm in _HTML_TABLE_RE.finditer(html_text):
        if _NOISE_TABLE.search(tm.group(1)):
            continue
        rows = []
        for rm in _HTML_ROW_RE.finditer(tm.group(2)):
            cells = [_html_cell_text(c.group(1)) for c in _HTML_CELL_RE.finditer(rm.group(1))]
            cells = [c for c in cells if c]
            if cells:
                rows.append(cells)
        if not rows:
            continue
        if " ".join(rows[0])[:60] in already:  # 与内联表重复
            continue
        md = []
        for i, r in enumerate(rows):
            md.append("| " + " | ".join(r) + " |")
            if i == 0:
                md.append("|" + "---|" * len(r))
        out.append("\n".join(md))
    return "\n\n".join(out)


def _get(url: str, retries: int = 8) -> bytes:
    wait = 5.0
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "kb-evals/0.1 (research)"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < retries - 1:
                retry_after = float(e.headers.get("Retry-After") or 0) or wait
                print(f"  429 限速，等 {retry_after:.0f}s 后重试（{i + 1}/{retries}）")
                time.sleep(retry_after)
                wait = min(wait * 2, 90)
                continue
            raise
        except OSError as e:
            if i == retries - 1:
                raise
            print(f"  重试 {i + 1}/{retries}: {e}")
            time.sleep(2 * (i + 1))
    raise AssertionError("unreachable")


def load_tsv() -> list[dict]:
    if not os.path.exists(TSV):
        os.makedirs(DL, exist_ok=True)
        print(f"下载 {TSV_URL}")
        open(TSV, "wb").write(_get(TSV_URL))
    with open(TSV, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    print(f"FRAMES 行数: {len(rows)}")
    return rows


def row_links(row: dict) -> list[str]:
    """wiki_links 列是 "['url', ...]" 字符串；空值回退到 wikipedia_link_N 列。"""
    raw = (row.get("wiki_links") or "").strip()
    if raw:
        return [u.strip() for u in ast.literal_eval(raw) if u.strip()]
    return [v.strip() for k, v in sorted(row.items())
            if k.startswith("wikipedia_link_") and v.strip()]


def slug_of(url: str) -> str:
    title = urllib.parse.unquote(url.rsplit("/", 1)[-1])
    for ch in '\\/:*?"<>|#':
        title = title.replace(ch, "_")
    return "_".join(title.split())[:120] or "untitled"


def fetch_raw(pages: dict[str, str]) -> dict[str, dict]:
    """逐页抓双原始形态（title → {"wt": wikitext源码, "html": 渲染HTML}），带本地缓存。

    缓存只存 raw、永不存清洗产物——清洗器改进后重物化无需重抓。
    wikitext 走 action=raw（静态端点，实测不触发 429）；HTML 走 action=parse
    （模板转译的表格——roster/奖牌表等——只存在于渲染产物中，wikitext 源码没有）。
    重定向页跟随一跳（redirects=1 由 parse 侧自动处理，wt 侧手动跟）。
    清洗发生在物化时刻（page_text）。
    """
    cache = load_raw_cache()
    titles = [t for t in pages if t not in cache]
    print(f"待抓取 wiki 页面: {len(titles)}（raw 缓存 {len(cache)}）")
    raw_url = "https://en.wikipedia.org/w/index.php?title={t}&action=raw"
    parse_url = ("https://en.wikipedia.org/w/api.php?action=parse&page={t}"
                 "&prop=text&format=json&redirects=1")
    failed = 0
    for i, title in enumerate(titles):
        try:
            body = _get(raw_url.format(t=urllib.parse.quote(title))).decode("utf-8", "replace")
            m = re.match(r"\s*#REDIRECT\s*\[\[([^\]|]+)", body, flags=re.I)
            if m:  # 重定向页：跟随一跳（与 parse 的 redirects=1 对齐）
                body = _get(raw_url.format(t=urllib.parse.quote(m.group(1).strip()))
                            ).decode("utf-8", "replace")
            try:
                pd = json.loads(_get(parse_url.format(t=urllib.parse.quote(title))
                                     ).decode("utf-8"))
                rendered = pd["parse"]["text"]["*"]
            except (KeyError, urllib.error.HTTPError):
                rendered = ""  # HTML 侧单点失败不致命——表格缺失但正文仍在
            if len(_clean_wikitext(body)) > 100:  # 清洗后仍有实质内容才收
                cache[title] = {"wt": body, "html": rendered}
        except urllib.error.HTTPError as e:
            if e.code == 404:  # 已删页面/锚点标题等，跳过并计失败
                failed += 1
                continue
            raise
        except OSError:  # 网络瞬断等：单页失败不致命（缓存已覆盖其余页）
            failed += 1
            continue
        if i % 10 == 0:
            json.dump(cache, open(RAW_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
            print(f"  {i + 1}/{len(titles)}（缓存 {len(cache)}，失败 {failed}）", flush=True)
        time.sleep(0.3)
    json.dump(cache, open(RAW_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"抓取完成：成功 {len(cache)}，失败(404) {failed}")
    return cache


def page_text(entry: dict | str) -> str:
    """raw 缓存条目 → 语料正文：wikitext 清洗 + 渲染数据表格追加（去重）。"""
    wt = entry["wt"] if isinstance(entry, dict) else entry
    body = _clean_wikitext(wt)
    rendered = entry.get("html", "") if isinstance(entry, dict) else ""
    if rendered:
        tables = _html_tables(rendered, body)
        if tables:
            body += "\n\n## Data tables (rendered)\n\n" + tables
    return body


def load_raw_cache() -> dict[str, dict]:
    if os.path.exists(RAW_CACHE):
        return json.load(open(RAW_CACHE, encoding="utf-8"))
    return {}


def _title_of(url: str) -> str:
    return urllib.parse.unquote(url.rsplit("/", 1)[-1]).replace("_", " ")


def source_tag_of(gid: str) -> str:
    """一道 golden 题的源头标签：q-<题 id>（golden 的 source_tags 字段记的就是它）。"""
    return f"q-{gid}"


def page_tags_of(sampled: list[dict]) -> dict[str, list[str]]:
    """语料页（slug）→ 把它列为期望页的那些 golden 题的源头标签。

    物化时写进页面文件头，模拟成员给文件打的源头标签；干扰页不带标签。
    """
    out: dict[str, list[str]] = {}
    for g in sampled:
        for p in g.get("expected_paths") or []:
            slug = p[:-3].rsplit("/", 1)[-1]
            tag = source_tag_of(g["id"])
            if tag not in out.setdefault(slug, []):
                out[slug].append(tag)
    return out


def tags_frontmatter(tags: list[str]) -> str:
    """标签写成文件头 frontmatter（tags 行内数组），后面直接接正文。

    写法对齐产品端的读取规则（mcp/kb/rebuild_vectors.read_tags）：首行 ---、
    闭合 ---、`tags: [a, b]` 行内数组。
    """
    return "---\ntags: [" + ", ".join(tags) + "]\n---\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=150, help="抽样题数")
    ap.add_argument("--corpus-cap", type=int, default=1200,
                    help="语料页数上限（抽样题的 golden 页全保留，其余页随机采样作干扰；"
                         "kb_search 是全表扫描余弦，语料过大查询会过慢）")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    rows = load_tsv()

    # 全量 URL 并集 → 抓取（抽样在抓取之后做，缓存照常全量积累，重跑免重抓）
    url_by_slug: dict[str, str] = {}
    for row in rows:
        for url in row_links(row):
            url_by_slug.setdefault(slug_of(url), url)
    raw = fetch_raw({_title_of(u): u for u in url_by_slug.values()})
    clean = {t: page_text(e) for t, e in raw.items()}  # 物化时刻清洗

    # 按 reasoning_types 分层抽样（只留 golden 页至少一页抓取成功的题）
    by_type: dict[str, list[dict]] = {}
    for idx, row in enumerate(rows):
        by_type.setdefault(row["reasoning_types"].strip(), []).append({**row, "_i": idx})
    quota = {t: max(1, round(args.limit * len(v) / len(rows))) for t, v in by_type.items()}
    sampled = []
    for t, v in sorted(by_type.items()):
        rng.shuffle(v)
        sampled.extend(v[:quota[t]])

    goldens, golden_slugs = [], set()
    for row in sampled:
        paths = sorted({f"wiki-en/{slug_of(u)}.md" for u in row_links(row)
                        if clean.get(_title_of(u))})
        if not paths:
            continue  # golden 页全部抓取失败 → 该题不可判，弃
        golden_slugs.update(p[:-3].rsplit("/", 1)[-1] for p in paths)
        goldens.append({
            "id": f"frames-{row['_i']}",
            "input": row["Prompt"].strip(),
            "expected_output": row["Answer"].strip(),
            "expected_paths": paths,
            "reasoning_type": row["reasoning_types"].strip(),
        })
    goldens = goldens[:args.limit]

    # 语料页集合：抽样题 golden 页全保留 + 其余已抓页随机采样至 corpus-cap
    kept = {s for s in golden_slugs if clean.get(_title_of(url_by_slug[s]))}
    other = [s for s in url_by_slug if s not in kept and clean.get(_title_of(url_by_slug[s]))]
    rng.shuffle(other)
    kept.update(other[: max(0, args.corpus_cap - len(kept))])

    # 物化语料：slug.md = "# 标题\n\n正文"（先清空，防旧版超额页残留入库）
    import shutil
    shutil.rmtree(KB_CORPUS, ignore_errors=True)
    os.makedirs(KB_CORPUS, exist_ok=True)
    written = 0
    for slug in sorted(kept):
        title = _title_of(url_by_slug[slug])
        with open(os.path.join(KB_CORPUS, slug + ".md"), "w", encoding="utf-8") as f:
            f.write(f"# {title}\n\n{cache[title].strip()}\n")
        written += 1
    print(f"语料物化: {written} 页（golden {len(kept & golden_slugs)}，干扰 {len(kept) - len(kept & golden_slugs)}）→ {KB_CORPUS}")

    os.makedirs(os.path.dirname(DATASET_OUT), exist_ok=True)
    with open(DATASET_OUT, "w", encoding="utf-8") as f:
        json.dump(goldens, f, ensure_ascii=False, indent=1)
        f.write("\n")
    n_paths = sum(len(g["expected_paths"]) for g in goldens)
    print(f"golden: {len(goldens)} 题（期望路径共 {n_paths}，平均 {n_paths / len(goldens):.1f}）→ {DATASET_OUT}")


if __name__ == "__main__":
    sys.exit(main())
