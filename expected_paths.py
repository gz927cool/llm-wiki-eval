# -*- coding: utf-8 -*-
"""期望路径按正文指纹解析。

一篇期望文档的身份是它的正文指纹；期望路径是这篇文档在被测库里的现路径。
两种库状态同一个原则，都以零 missing 为开跑前置条件：

- B 态（没建过库）：文件都在库根、文件名没变——上传只收裸文件名，目录被抹平，
  而 golden 的期望路径带一层目录（如 wiki-en/a.md）。按裸文件名定位，读正文
  核实指纹。
- C 态（建库会话之后）：文件可能被搬动、改名，要列出全树逐一比对（第二步交付）。

指纹来源：crud_small 记在 golden 的 expected_docs；frames_small、frames 记在物化
目录的 manifest.json。指纹算法与物化脚本、scripts/resolve_expected_paths.py 同口径：
剥 frontmatter 后 strip 的哈希，以及再剥首个「# 」标题行后 strip 的哈希，两个候选；
算之前先把换行统一成 LF——物化清单是按 LF 文本算的，而 Windows 上物化出的文件是
CRLF，传进库后服务端原样返回，不统一就全对不上。
"""

import hashlib
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(_HERE)
sys.path.insert(0, _HERE)
from kb_client import KbClient, KbClientError  # noqa: E402

_FRONTMATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.S)
_HEADING = re.compile(r"\A#\s+[^\n]*\n+", re.S)
_PAGE_LINES = 400   # 大文件按行分段读时每段的行数；一段仍超上限就对半缩小


def body_hashes(text: str) -> set[str]:
    """一篇文件的正文的两个候选指纹（见模块头）。换行先统一成 LF。"""
    body = _FRONTMATTER.sub("", text.replace("\r\n", "\n"))
    return {hashlib.sha256(body.strip().encode("utf-8")).hexdigest(),
            hashlib.sha256(_HEADING.sub("", body).strip().encode("utf-8")).hexdigest()}


def docs_by_golden(goldens: list[dict], manifest: dict | None) -> dict[str, list[dict]]:
    """每道题的期望文档清单 {题 id: [{"orig_path": …, "sha256": …}]}。

    题目带 expected_docs 就用它（crud_small）；否则用 expected_paths 去物化清单里
    查指纹，清单里没有的文档 sha256 记 None（解析时按 missing 处理）。
    """
    manifest = manifest or {}
    out: dict[str, list[dict]] = {}
    for g in goldens:
        if "expected_docs" in g:
            out[g["id"]] = [dict(d) for d in g["expected_docs"]]
        else:
            out[g["id"]] = [{"orig_path": p, "sha256": manifest.get(p)}
                            for p in (g.get("expected_paths") or [])]
    return out


def resolve_b(docs: dict[str, list[dict]], read) -> dict:
    """B 态解析。read(裸文件名) 返回正文，文件不存在返回 None。

    返回 {题 id: {"expected_paths": [找到的现路径], "missing": [没找到的 orig_path]}}。
    指纹对不上与读不到同样算 missing。
    """
    resolved: dict = {}
    for gid, items in docs.items():
        paths, missing = [], []
        for doc in items:
            found = None
            if doc.get("sha256"):
                name = os.path.basename(str(doc["orig_path"]).replace("\\", "/"))
                content = read(name)
                if content is not None and doc["sha256"] in body_hashes(content):
                    found = name
            paths.append(found) if found else missing.append(doc["orig_path"])
        resolved[gid] = {"expected_paths": paths, "missing": missing}
    return resolved


def missing_docs(resolved: dict) -> list[tuple[str, str]]:
    """所有没找到的期望文档，(题 id, orig_path)，按题目与文档的原顺序。"""
    return [(gid, p) for gid, r in resolved.items() for p in r["missing"]]


def full_text(client: KbClient, path: str) -> str:
    """经 kb_read 读全一个文件。

    整读被截断（文件超过服务端单次读取的上限）时改按行分段读、拼回全文：只拿前半截的话，
    指纹核对会误报 missing，行数也偏少。
    """
    out = client.call("kb_read", path=path)
    if not out.get("truncated"):
        return out.get("content", "")
    total = int(client.call("kb_read", path=path, offset=1, limit=1).get("total_lines") or 0)
    parts, offset, page = [], 1, _PAGE_LINES
    while offset <= total:
        piece = client.call("kb_read", path=path, offset=offset, limit=page)
        if piece.get("truncated"):
            if page == 1:
                raise KbClientError(f"kb_read: {path} 第 {offset} 行超过单次读取上限，读不全", code=413)
            page = max(1, page // 2)   # 这一段太长（行很长）：段小一点再读
            continue
        parts.append(piece.get("content", ""))
        offset += page
    return "".join(parts)


def reader(client: KbClient):
    """经 kb_read 读文件的函数。404 返回 None；其他错误照常抛出。"""

    def read(path: str) -> str | None:
        try:
            return full_text(client, path)
        except KbClientError as e:
            if e.code == 404:
                return None
            raise

    return read


def resolved_path(dataset: str, state: str, evals_root: str = EVALS) -> str:
    """解析结果文件：<tests/evals>/.tmp/e2e/resolved.<数据集>.<状态>.json。"""
    return os.path.join(evals_root, ".tmp", "e2e", f"resolved.{dataset}.{state}.json")


def save(resolved: dict, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(resolved, f, ensure_ascii=False, indent=1)
        f.write("\n")


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)
