# -*- coding: utf-8 -*-
"""三指纹与评测缓存键——指纹键控缓存的单一计算入口（R4）。

KTD4 定案的三来源：
- 数据集指纹 = golden JSON 文件内容 sha256；
- 语料指纹 = 沙箱 manifest（path→sha256）聚合哈希；manifest 缺席时依次回落
  golden 侧 expected_docs 指纹、knowledge/ 原文树正文哈希——保证任何数据集
  （如 crud_rag 既无 manifest 又无 golden 指纹）都有稳定键；
- 剧本指纹 = skills/kb-retrieval/ 剧本文件内容哈希。
缓存键另含嵌入模型 id（模型变更同样移动跑分）。指纹入缓存文件名段：
指纹不同即不同文件，天然不复用旧缓存冒充新跑分。

runner 写缓存、四个 deepeval 套件读缓存，都经 results_path 构造同名文件——
"同步换键"由共用此函数保证，不靠各处手拼文件名。纯函数、stdlib-only。
"""

import hashlib
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
SKILL_DIR = os.path.join(REPO, "skills", "kb-retrieval")

_SHORT = 12  # 文件名段取 sha256 前 12 hex——可读且 48bit 抗碰撞

# 树回落口径与物化侧 manifest 一致：剥 frontmatter 与首行 "# 标题" 后 strip，
# ingest 补 frontmatter/改标题不移动指纹；派生物排除同 resolve_expected_paths.py
_FRONTMATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.S)
_HEADING = re.compile(r"\A#\s+[^\n]*\n+", re.S)
_SKIP_DIRS = ("cache", "scripts", "assets", "wiki")
_SKIP_FILES = ("index.md", "extra.md")


def _short(h: str) -> str:
    return h[:_SHORT]


def body_sha256(text: str) -> str:
    """剥 frontmatter 与首行标题后的正文 sha256——指纹共用口径（树回落、
    manifest、解析候选同此，成员补写的头部标签不进正文指纹）。"""
    return hashlib.sha256(_HEADING.sub("", _FRONTMATTER.sub("", text)).strip()
                          .encode("utf-8")).hexdigest()


def dataset_fp(golden_path: str) -> str:
    """数据集指纹：golden JSON 文件内容的 sha256（短段）。"""
    with open(golden_path, "rb") as f:
        return _short(hashlib.sha256(f.read()).hexdigest())


def _aggregate(entries) -> str:
    """聚合哈希：条目按 path 排序后逐行 path\x00sha——与采集/落盘顺序无关。"""
    lines = sorted(f"{p}\x00{s}" for p, s in entries)
    return _short(hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest())


def corpus_fp_from_tree(kb_root: str) -> str:
    """树回落：逐文件正文哈希（口径同 manifest，见模块头）。"""
    entries = []
    for dirpath, dirnames, filenames in os.walk(kb_root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in sorted(filenames):
            if fn.startswith(".") or fn in _SKIP_FILES:
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), kb_root).replace("\\", "/")
            with open(os.path.join(dirpath, fn), "rb") as f:
                text = f.read().decode("utf-8", errors="replace")
            entries.append((rel, body_sha256(text)))
    return _aggregate(entries)


def corpus_fp(sandbox: str, goldens: list[dict]) -> str:
    """语料指纹（短段）。来源优先级：沙箱 manifest > golden 侧 expected_docs
    指纹 > knowledge/ 原文树——前者缺席才回落，凑不出任何来源即报错。"""
    manifest = os.path.join(sandbox, "manifest.json")
    if os.path.exists(manifest):
        with open(manifest, encoding="utf-8") as f:
            return _aggregate(json.load(f).items())
    docs = [d for g in goldens for d in g.get("expected_docs") or []]
    if docs:
        return _aggregate((d["orig_path"], d["sha256"]) for d in docs)
    kb_root = os.path.join(sandbox, "knowledge")
    if os.path.isdir(kb_root):
        return corpus_fp_from_tree(kb_root)
    raise RuntimeError(f"无法计算语料指纹：{sandbox} 无 manifest、golden 无 "
                       f"expected_docs 指纹、也无 knowledge/ 原文树")


def skill_fp(skill_dir: str = SKILL_DIR) -> str:
    """剧本指纹：剧本目录全部文件按相对路径序聚合内容哈希——剧本任何
    改动（含 references/ 细则）都移动跑分缓存。"""
    entries = []
    for dirpath, dirnames, filenames in os.walk(skill_dir):
        dirnames.sort()
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), skill_dir).replace("\\", "/")
            with open(os.path.join(dirpath, fn), "rb") as f:
                entries.append((rel, hashlib.sha256(f.read()).hexdigest()))
    if not entries:
        raise RuntimeError(f"剧本目录为空: {skill_dir}")
    return _aggregate(entries)


def embedding_model_id(emb_path: str) -> str:
    """缓存键的嵌入模型段：embedding.json 的 model 字段，清洗成文件名安全字符。"""
    with open(emb_path, encoding="utf-8") as f:
        model = (json.load(f).get("model") or "").strip()
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", model)[:32]
    return safe or "no-model"


def cache_name(dataset: str, dseg: str, cseg: str, sseg: str,
               model: str, tag: str = "") -> str:
    """缓存文件名：dataset.数据集段.语料段.剧本段.模型段[.tag].jsonl。"""
    parts = [dataset, dseg, cseg, sseg, model]
    if tag:
        parts.append(tag)
    return ".".join(parts) + ".jsonl"


def results_path(dataset: str, tag: str = "", *, evals_root: str = EVALS,
                 skill_dir: str = SKILL_DIR) -> str:
    """指纹键控的评测缓存路径——runner 写、四套件读，同键锁步的唯一定义点。"""
    golden = os.path.join(evals_root, "datasets", f"{dataset}.json")
    with open(golden, encoding="utf-8") as f:
        goldens = json.load(f)
    emb = os.path.join(evals_root, ".tmp", dataset, "state", "embedding.json")
    name = cache_name(dataset, dataset_fp(golden),
                      corpus_fp(os.path.join(evals_root, ".tmp", dataset), goldens),
                      skill_fp(skill_dir), embedding_model_id(emb), tag)
    return os.path.join(evals_root, ".tmp", "e2e", name)
