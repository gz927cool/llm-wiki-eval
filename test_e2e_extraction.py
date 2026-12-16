# -*- coding: utf-8 -*-
"""非文本原件提取链端到端评测（PDF/DOCX → 提取 → 入向量 → 检索 → 读原件路径）。

数据集零新增采集：样本取 datasets/20261021/ 既有 PDF/DOCX golden 文件，
清单见 datasets/extraction.json。断言提取链的检索面契约（KTD2/KTD3/KTD5）：

1. 提取成功：kb_extract 触发后逐文件状态 extracted；
2. 匹配路命中：样本内容词 kb_search 命中 chunk type=extracted、path=**原件路径**
   （非 cache 路径——重锚定契约）；
3. 读面解析层：kb_read 原件路径返回提取层内容与 layer=extracted；
4. 引用可锚回原件：三元组路径即原件路径，行号取提取层行号。

提取失败链（占位、重试、未配置降级）由单测覆盖（mcp/kb/tests），本套只测
成功链——因此**只在真供应商验收环境跑**：沙箱提取引擎未配置
（base_url 未设）时整文件跳过，不算失败。

用法（验收环境，真提取端点 + 真嵌入端点）：
  .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_extraction.py -n 4 -i -s
本地/CI（无真供应商）：自动 skip。
"""

import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

try:
    from kb_sandbox import SandboxKB  # noqa: E402  import 即设沙箱 env
    SANDBOX = SandboxKB("extraction", embedding="real")
except RuntimeError as e:  # 无部署锚点且环境未提供嵌入配置——验收资源未就绪
    pytest.skip(f"评测资源未就绪（{e}）", allow_module_level=True)

if not SANDBOX.extraction_configured():
    pytest.skip("提取引擎未配置（KB_EXTRACT_BASE_URL 未设）——真供应商验收环境跑本套；"
                "非文本失败链由 mcp/kb 单测覆盖", allow_module_level=True)

with open(os.path.join(_HERE, "datasets", "extraction.json"), encoding="utf-8") as f:
    GOLDENS = {g["orig_path"]: g for g in json.load(f)}

SAMPLE_DIR = os.path.join(_HERE, "datasets", "20261021")

# ---- 一次性建库 + 提取（模块级，与既有 e2e 套件的沙箱纪律一致） ----
_RELS = SANDBOX.inject_files([os.path.join(SAMPLE_DIR, p) for p in GOLDENS])
SANDBOX.build()
_TRIG = SANDBOX.extract(_RELS)
if not isinstance(_TRIG, dict) or _TRIG.get("status") not in ("ok", "noop"):
    pytest.exit(f"kb_extract 触发未成功：{json.dumps(_TRIG, ensure_ascii=False)[:500]}",
                returncode=4)

# 提取后逐文件读提取层，取内容探针词（最长内容行前 12 字及其所在行号）供检索断言
_PROBES: dict[str, tuple[str, int]] = {}
sys.path.insert(0, os.path.join(_HERE, "..", "..", "mcp", "kb"))
import server  # noqa: E402  惰性 import——env 先行纪律（沙箱已设）
for _rel in _RELS:
    _r = json.loads(server.kb_read(_rel))
    if not isinstance(_r, dict) or _r.get("error"):
        pytest.exit(f"kb_read 原件路径未返回提取层：{_rel} → "
                    f"{json.dumps(_r, ensure_ascii=False)[:300]}", returncode=4)
    _lines = [ln.strip().lstrip("#>- ").strip() for ln in _r["content"].splitlines()]
    _cand = [i for i, ln in enumerate(_lines, 1) if len(ln) >= 8]
    if _cand:
        _best = max(_cand, key=lambda i: len(_lines[i - 1]))
        _PROBES[_rel] = (_lines[_best - 1][:12], _best)
    else:
        _PROBES[_rel] = ("", 0)


@pytest.mark.parametrize("rel", _RELS, ids=[GOLDENS[r]["id"] for r in _RELS])
def test_extraction_chain(rel: str):
    """单样本走完：状态 extracted → 读原件路径得提取层 → 检索命中锚原件路径。"""
    # 1. 提取状态 extracted（查询模式逐文件）
    states = json.loads(server.kb_extract())
    per_file = {e["path"]: e for e in states.get("files", [])}
    assert per_file.get(rel, {}).get("extraction_state") == "extracted", \
        f"{rel} 状态非 extracted: {per_file.get(rel)}"

    # 2. 读面解析层：原件路径 → 提取层内容 + layer 标记
    r = json.loads(server.kb_read(rel))
    assert r.get("layer") == "extracted" and r.get("error") is None, r.get("error")
    assert r.get("content", "").strip(), f"{rel} 提取层内容为空"

    # 3. 匹配路命中：内容探针词检索，chunk type=extracted 且 path=原件路径（重锚定）
    probe, probe_line = _PROBES[rel]
    assert probe, f"{rel} 提取层无可作探针的内容行"
    hits = SANDBOX.search(probe, limit=8).get("hits", [])
    anchored = [h for h in hits if h.get("type") == "extracted" and h.get("path") == rel]
    assert anchored, f"探针词「{probe}」未命中锚定 {rel} 的 extracted chunk: {hits[:3]}"
    hit = anchored[0]
    assert int(hit["line_start"]) <= probe_line <= int(hit["line_end"]), hit  # 探针行在 chunk 行域内
