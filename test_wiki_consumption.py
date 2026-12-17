# -*- coding: utf-8 -*-
"""wiki_consumption 会话锚映射单测（KTD9 / U6 Test Scenarios，fixture 驱动）。

临时脚本时代靠 retrieval[:20] 排序启发式把 ~/.claude 轨迹映射回 (run, id)——
升格后的契约是：e2e 记录内嵌会话锚（session_log 字段）直取轨迹，无锚记录
显式跳过并列出，不猜。fixture 造带锚/无锚的 JSONL 记录与最小 stream-json
轨迹文件，断言映射正确与显式跳过；全程 tmp_path，不碰真 ~/.claude 轨迹目录。
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "scripts"))  # wiki_consumption 在 scripts/ 子目录

from wiki_consumption import analyze, is_wiki_path, session_log_abs, wiki_use  # noqa: E402


def _tool_use_event(name: str, input_: dict) -> str:
    """最小 assistant 事件行：一个 tool_use 块（stream-json 轨迹的最小单位）。"""
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": name, "input": input_}]}}, ensure_ascii=False)


WIKI_READ = _tool_use_event("mcp__kb__kb_read", {"path": "wiki/概念.md"})
PLAIN_READ = _tool_use_event("mcp__kb__kb_read", {"path": "news-zh/报道.md"})
WIKI_EN_READ = _tool_use_event("mcp__kb__kb_read", {"path": "wiki-en/frame.md"})
WIKI_SEARCH = _tool_use_event("mcp__kb__kb_search", {"query": "概念", "limit": 8})
# hit 口径：kb 动词的入参里出现 wiki/ 开头的库内路径
WIKI_GREP = _tool_use_event("mcp__kb__kb_grep", {"pattern": "x", "glob_filter": "wiki/概念*"})
# 本地工具误用：不算消费，由效率轴单独报
LOCAL_READ = _tool_use_event("Read", {"file_path": "knowledge/wiki/概念.md"})


def _trajectory(p, lines) -> str:
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(p)


# ---------- wiki_use（轨迹解析）----------

def test_wiki_use_counts_hits_and_reads(tmp_path):
    """kb 动词入参里涉 wiki/ 的调用计 hit，kb_read 的 wiki 页入清单；wiki-en 与本地工具不计。"""
    f = _trajectory(tmp_path / "q1.jsonl",
                    [WIKI_READ, PLAIN_READ, WIKI_EN_READ, WIKI_GREP, WIKI_SEARCH, LOCAL_READ])
    hits, reads = wiki_use(f)
    assert hits == 2  # WIKI_READ 的 path + WIKI_GREP 的 glob_filter
    assert reads == ["wiki/概念.md"]  # wiki-en 是外部语料，不算 OKF 学习包


def test_wiki_use_tolerates_nonjson_lines(tmp_path):
    """轨迹混有非 JSON 行（CLI 横幅等）与 user 事件：跳过，不炸。"""
    f = _trajectory(tmp_path / "q2.jsonl",
                    ["not json", json.dumps({"type": "user", "message": {}}), WIKI_READ])
    hits, reads = wiki_use(f)
    assert (hits, reads) == (1, ["wiki/概念.md"])


def test_is_wiki_path_accepts_prefix_and_backslash_only_for_the_pack():
    """库内相对路径以 wiki/ 开头才是学习包；带 knowledge/ 前缀、反斜杠分隔也认，wiki-en 不算。"""
    assert is_wiki_path("wiki/概念.md") and is_wiki_path("knowledge/wiki/概念.md")
    assert is_wiki_path("wiki\\概念.md")
    assert not is_wiki_path("wiki-en/frame.md") and not is_wiki_path("news-zh/报道.md")


# ---------- session_log_abs（KTD9 会话锚解析）----------

def test_session_log_rel_resolved_against_repo_root(tmp_path):
    """记录内锚是仓库相对路径（runner 写入形态）：按 repo_root 拼绝对路径。"""
    rec = {"id": "q1", "session_log": "tests/evals/.tmp/e2e/sessions/frames_small.q1.jsonl"}
    assert session_log_abs(rec, str(tmp_path)) == os.path.join(
        str(tmp_path), "tests", "evals", ".tmp", "e2e", "sessions", "frames_small.q1.jsonl")


def test_session_log_absent_returns_none():
    """无锚记录（旧缓存轮 / 超时占位）返回 None——调用方显式跳过，不猜。"""
    assert session_log_abs({"id": "q1"}, "E:/repo") is None
    assert session_log_abs({"id": "q1", "session_log": ""}, "E:/repo") is None


# ---------- analyze（记录 → 题目映射）----------

def _records(tmp_path, with_anchor=True, anchor_exists=True):
    """两条记录 + 一条无锚记录的最小 e2e JSONL 场景。"""
    log1 = _trajectory(tmp_path / "frames_small.q1.jsonl", [WIKI_READ, WIKI_GREP])
    log2 = _trajectory(tmp_path / "frames_small.q2.jsonl", [PLAIN_READ, WIKI_SEARCH])
    recs = [
        {"id": "q1", "input": "问题一", "session_log": log1},  # 绝对路径锚也接受
        {"id": "q2", "input": "问题二", "session_log": log2},
        {"id": "q3", "input": "问题三"},  # 旧缓存轮：无锚
        {"id": "q4", "input": "问题四", "session_log": str(tmp_path / "gone.jsonl")},
    ]
    if not anchor_exists:
        os.remove(log1)
    if not with_anchor:
        recs = [{"id": "q1", "input": "问题一"}]
    return recs


def test_anchored_records_map_to_transcripts(tmp_path):
    """带会话锚的记录按锚取轨迹，映射回题目：q1 消费 wiki，q2 未消费。"""
    out = analyze(_records(tmp_path), str(tmp_path))
    rows = {r["id"]: r for r in out["rows"]}
    assert rows["q1"]["hits"] == 2 and rows["q1"]["reads"] == ["wiki/概念.md"]
    assert rows["q2"]["hits"] == 0 and rows["q2"]["reads"] == []


def test_anchorless_records_skipped_and_listed(tmp_path):
    """无锚记录显式跳过并列出原因，不进消费统计（KTD9：不猜）。"""
    out = analyze(_records(tmp_path), str(tmp_path))
    skipped = {s["id"]: s["reason"] for s in out["skipped"]}
    assert "q3" in skipped and "无会话锚" in skipped["q3"]
    assert all(r["id"] != "q3" for r in out["rows"])


def test_missing_transcript_file_skipped_with_reason(tmp_path):
    """锚指向的轨迹文件已被清理（.tmp 清库）：跳过并点名缺失路径。"""
    out = analyze(_records(tmp_path, anchor_exists=False), str(tmp_path))
    skipped = {s["id"]: s["reason"] for s in out["skipped"]}
    assert "q4" in skipped
    assert "gone.jsonl" in skipped["q4"] and "缺失" in skipped["q4"]
    assert all(r["id"] != "q1" for r in out["rows"])  # 轨迹被删的 q1 同样不进统计
