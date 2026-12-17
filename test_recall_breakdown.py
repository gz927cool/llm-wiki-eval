# -*- coding: utf-8 -*-
"""recall_breakdown 五类归因单测（fixture 驱动，先例 test_wiki_consumption.py）。

分类器原以子串判据比对未解析引用与全文轨迹：期望 a.md 会被 ba.md 的
未解析引用、data.md 的轨迹提及撞中，nosurface 缺口错记成 fmt/hit_unread。
fixture 造最小 stream-json 轨迹与带解析/_unparsed 引用的 run 记录，断言
五类各落其位并钉死 basename 精确匹配口径；全程 tmp_path，不碰真轨迹。
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "scripts"))  # recall_breakdown 在 scripts/ 子目录

from recall_breakdown import classify_run, read_docs  # noqa: E402


def _tool_use_event(name: str, input_: dict) -> str:
    """最小 assistant 事件行：一个 tool_use 块（stream-json 轨迹的最小单位）。"""
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": name, "input": input_}]}}, ensure_ascii=False)


def _trajectory(p, lines) -> str:
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(p)


def _raw(p) -> str:
    with open(p, encoding="utf-8") as f:
        return f.read()


# ---------- read_docs（轨迹 Read 采集）----------

def test_read_docs_collects_basenames_excluding_index_and_wiki(tmp_path):
    """kb_read 读过的知识文档按 basename 入集合；index 派生物与 wiki 学习包不计。"""
    f = _trajectory(tmp_path / "q1.jsonl", [
        _tool_use_event("mcp__kb__kb_read", {"path": "news-zh/报道.md"}),
        _tool_use_event("mcp__kb__kb_read", {"path": "x/index.md"}),
        _tool_use_event("mcp__kb__kb_read", {"path": "wiki/概念.md"}),
    ])
    assert read_docs(_raw(f)) == {"报道.md"}


def test_read_docs_ignores_local_file_tools(tmp_path):
    """本地 Read/Grep 不是知识证据：读没读过知识文档只认 kb_read。"""
    f = _trajectory(tmp_path / "q3.jsonl", [
        _tool_use_event("Read", {"file_path": "knowledge/x/a.md"}),
        _tool_use_event("mcp__kb__kb_grep", {"pattern": "x", "glob_filter": "x/*.md"}),
    ])
    assert read_docs(_raw(f)) == set()


def test_read_docs_tolerates_nonjson_and_non_assistant_lines(tmp_path):
    """轨迹混有非 JSON 行与 user 事件：跳过，不炸，也不计入。"""
    f = _trajectory(tmp_path / "q2.jsonl", [
        "not json",
        json.dumps({"type": "user", "message": {}}),
        _tool_use_event("mcp__kb__kb_read", {"path": "x/a.md"}),
    ])
    assert read_docs(_raw(f)) == {"a.md"}


# ---------- classify_run（五类归因）----------

def _cited(path: str) -> dict:
    """解析成功的引用条目（严格三元组产物，无 _unparsed）。"""
    return {"path": path, "heading": "标题", "line_start": 1, "line_end": 5}


def _fmt(line: str) -> dict:
    """格式未解析的引用条目（run_e2e 对 parse 失败行的落盘形态：path=line 整行）。

    取带 # 标题但缺行号锚的形（如 b.md#标题）：basename(path) 含 #尾巴不等于
    文档名，cited 对不上、落在 _unparsed 里——fmt 类正是为这种 F9 伪影设的。
    """
    return {"path": line, "heading": "", "line_start": 0, "line_end": 0,
            "_unparsed": line}


def test_classify_run_all_five_categories(tmp_path):
    """五类各落其位：cited/fmt 看引用，read_uncited 看 kb_read，hit_unread 看露出。"""
    f = _trajectory(tmp_path / "q1.jsonl", [
        _tool_use_event("mcp__kb__kb_read", {"path": "x/c.md"}),  # 读过没引 → read_uncited
        # kb_search 结果行：d.md 只在预览露出，未 Read 未引用 → hit_unread
        json.dumps({"type": "user", "content": "kb_search 命中 knowledge/x/d.md 片段预览"},
                   ensure_ascii=False),
    ])
    run = {"citations": [_cited("knowledge/x/a.md"),
                         _fmt("knowledge/x/b.md#标题缺行号")]}
    expected = ["a.md", "b.md", "c.md", "d.md", "e.md"]  # e.md 全程未出现
    agg, detail = classify_run(run, _raw(f), expected)
    assert agg == {"cited": 1, "fmt": 1, "read_uncited": 1, "hit_unread": 1, "nosurface": 1}
    # 明细只列未 cited 的四项，类别逐一对应
    assert dict(detail) == {"b.md": "fmt", "c.md": "read_uncited",
                            "d.md": "hit_unread", "e.md": "nosurface"}


def test_classify_run_cited_path_normalization():
    """引用 path 带 knowledge/ 前缀与期望 basename（已剥前缀）对得上。"""
    run = {"citations": [_cited("knowledge/deep/nested/a.md")]}
    agg, detail = classify_run(run, "", ["a.md"])
    assert agg["cited"] == 1 and detail == []


# ---------- basename 撞名（本次修复钉死的口径）----------

def test_fmt_not_matched_by_longer_filename_in_unparsed(tmp_path):
    """期望 a.md 不被 _unparsed 里的 ba.md 撞中：缺口记 nosurface，不记 fmt。"""
    f = _trajectory(tmp_path / "q1.jsonl", [_tool_use_event("kb_search", {"query": "x"})])
    run = {"citations": [_fmt("knowledge/x/ba.md#标题缺行号")]}
    agg, _ = classify_run(run, _raw(f), ["a.md"])
    assert agg["fmt"] == 0 and agg["nosurface"] == 1


def test_hit_unread_not_matched_by_longer_filename_in_transcript(tmp_path):
    """期望 a.md 不被轨迹里 data.md 的提及撞中：记 nosurface，不记 hit_unread。"""
    f = _trajectory(tmp_path / "q2.jsonl", [
        json.dumps({"type": "user", "content": "kb_search 命中 knowledge/x/data.md 预览"},
                   ensure_ascii=False),
    ])
    agg, _ = classify_run({"citations": []}, _raw(f), ["a.md"])
    assert agg["hit_unread"] == 0 and agg["nosurface"] == 1


def test_hit_unread_delimited_mention_still_counts(tmp_path):
    """真实提及（JSON 引号/空格分隔的完整文件名）仍判 hit_unread——撞名修复不误伤。"""
    f = _trajectory(tmp_path / "q3.jsonl", [
        json.dumps({"type": "user", "content": "kb_search 命中 knowledge/x/a.md 预览"},
                   ensure_ascii=False),
    ])
    agg, _ = classify_run({"citations": []}, _raw(f), ["a.md"])
    assert agg["hit_unread"] == 1
