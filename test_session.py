# -*- coding: utf-8 -*-
"""设施自检 A 类：会话装配的参数、开头事件核对、轨迹解析。

样本开头事件按 2026-12-01 实测的真实形状构造（Claude Code 2.1.331，stream-json 的 system/init）。
"""
import json
import os
import sys
from dataclasses import replace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from session import (AssemblyError, Expectation, RETRIEVAL_PROMPT, allowed_tools, assembly_block,  # noqa: E402
                     build_command, efficiency, kb_tools, mcp_config, parse_stream, session_env,
                     should_persist, verify_init)

ROOT = os.sep + "kb-eval-t"
PLUGIN_DIR, WORK, CFG = (os.path.join(ROOT, n) for n in ("repo", "work", "cfg"))


def _exp(role="member", model="m1", env=None):
    return Expectation(plugin_dir=PLUGIN_DIR, work_dir=WORK, config_dir=CFG, model=model, role=role,
                       env=env or {})


def _init(**over):
    e = {"type": "system", "subtype": "init", "cwd": WORK, "model": "m1", "claude_code_version": "9.9.9",
         "plugins": [{"name": "kb", "path": PLUGIN_DIR, "source": "kb@kb-eval"},
                     {"name": "cc-plugin-privacy", "path": "builtin", "source": "builtin"}],
         "skills": ["deep-research", "kb:kb-ingest", "kb:kb-library", "kb:kb-retrieval", "dataviz"],
         "tools": ["Glob", "Grep", "Read", "Skill", *kb_tools("member")],
         "mcp_servers": [{"name": "kb", "status": "connected"}],
         "memory_paths": {"auto": os.path.join(CFG, "projects", "x", "memory")}}
    e.update(over)
    return e


# ---------- 工具面与提示词 ----------

def test_member_tools_and_admin_additions():
    assert kb_tools("member") == ["mcp__kb__" + t for t in (
        "kb_status", "kb_search", "kb_tags", "kb_reindex", "kb_ls", "kb_glob", "kb_grep", "kb_read")]
    assert set(kb_tools("admin")) - set(kb_tools("member")) == {"mcp__kb__" + t for t in (
        "kb_write", "kb_edit", "kb_scan", "kb_sync", "kb_extract", "kb_move",
        "kb_delete", "kb_create_library", "kb_list_libraries")}
    assert "mcp__kb__kb_visualize" not in kb_tools("admin")
    assert allowed_tools("member")[0] == "Skill"


def test_retrieval_prompt_has_only_question_and_instrument():
    p = RETRIEVAL_PROMPT.format(question="库里怎么说？")
    assert p.startswith("库里怎么说？\n\n请查知识库回答。")
    assert "[CITATIONS]" in p and "kb-retrieval" not in p and "knowledge/" not in p


def test_mcp_config_carries_bearer_and_identity():
    assert mcp_config("http://127.0.0.1:18081/knowbase-wikify", "t0k", "eval-member") == {
        "mcpServers": {"kb": {"type": "http",
                              "url": "http://127.0.0.1:18081/knowbase-wikify/mcp",
                              "headers": {"Authorization": "Bearer t0k", "emp-user-id": "eval-member"}}}}


def test_build_command_pins_the_assembly():
    cmd = build_command("claude.exe", prompt="问题", plugin_dir="P", guide="G.md", model="m1",
                        mcp_config_path="M.json", role="member")
    assert cmd == ["claude.exe", "-p", "问题", "--output-format", "stream-json", "--verbose",
                   "--plugin-dir", "P", "--append-system-prompt-file", "G.md", "--model", "m1",
                   "--tools", "Read,Grep,Glob,Skill", "--allowedTools", ",".join(allowed_tools("member")),
                   "--strict-mcp-config", "--mcp-config", "M.json",
                   "--permission-prompts", "none", "--no-session-persistence"]


# ---------- 认证环境 ----------

def test_session_env_forwards_auth_and_drops_claude_vars():
    base = {"PATH": "p", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "ANTHROPIC_MODEL": "m"}
    settings = {"ANTHROPIC_AUTH_TOKEN": "t", "ANTHROPIC_BASE_URL": "http://gw",
                "API_TIMEOUT_MS": "60000", "ANTHROPIC_MODEL": "other"}
    env = session_env(base, settings)
    assert env["ANTHROPIC_MODEL"] == "m"                 # runner 自己的环境优先
    assert env["ANTHROPIC_AUTH_TOKEN"] == "t" and env["API_TIMEOUT_MS"] == "60000"
    assert not [k for k in env if k.startswith("CLAUDE")]
    assert "PATH" in env


def test_session_env_without_auth_stops():
    with pytest.raises(AssemblyError, match="认证"):
        session_env({"PATH": "p"}, {})


# ---------- 开头事件核对 ----------

def test_verify_init_accepts_a_correctly_assembled_session():
    assert verify_init(_init(), _exp()) == []


@pytest.mark.parametrize("override,fragment", [
    ({"plugins": [{"name": "kb", "path": os.path.join(ROOT, "elsewhere")}]}, "kb 插件不是来自"),
    ({"model": "other"}, "模型"),
    ({"cwd": os.path.join(ROOT, "somewhere-else")}, "工作目录"),
    ({"mcp_servers": [{"name": "kb", "status": "failed"}]}, "kb 未连接"),
    ({"skills": ["deep-research"]}, "技能"),
    ({"tools": ["Read"]}, "工具"),
    ({"memory_paths": {"auto": os.path.join(ROOT, "home", "mem")}}, "记忆目录"),
])
def test_verify_init_rejects_each_misassembly(override, fragment):
    assert fragment in "".join(verify_init(_init(**override), _exp()))


def test_verify_init_rejects_plugin_from_host_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    cache = os.path.join(str(tmp_path), ".claude", "plugins", "cache", "superpowers", "7.0.2")
    plugins = _init()["plugins"] + [{"name": "superpowers", "path": cache}]
    assert "宿主缓存" in "".join(verify_init(_init(plugins=plugins), _exp()))


def test_verify_init_rejects_any_plugin_that_is_neither_kb_nor_builtin():
    """会话只许带 kb 插件与运行时自带的插件；来自别的目录的插件（不在宿主缓存里）同样不该有。"""
    plugins = _init()["plugins"] + [{"name": "superpowers",
                                     "path": os.path.join(ROOT, "elsewhere", "superpowers")}]
    problems = "".join(verify_init(_init(plugins=plugins), _exp()))
    assert "不该带的插件" in problems and "superpowers" in problems


def test_verify_init_checks_memory_paths_given_as_a_list():
    problems = "".join(verify_init(_init(memory_paths=[os.path.join(ROOT, "home", "mem")]), _exp()))
    assert "记忆目录" in problems


def _run_without_cli(monkeypatch, base_env=None):
    """让 CLI 可执行文件指向不存在的路径：会话起不来，不该以 traceback 收场，也不花钱。"""
    import session
    monkeypatch.setattr(session, "resolve_claude", lambda: os.path.join(ROOT, "no-such-claude.exe"))
    return session.run_session("问题", role="member", model="m1",
                               base_url="http://127.0.0.1:1/knowbase-wikify", token="t",
                               plugin_dir=PLUGIN_DIR,
                               base_env=base_env or {"ANTHROPIC_AUTH_TOKEN": "x"})


def test_run_session_records_a_missing_cli_as_an_assembly_error(monkeypatch):
    rec = _run_without_cli(monkeypatch)
    assert rec["api_error"] is True and "起不来" in rec["assembly_error"]
    assert should_persist(rec) is False


def test_run_session_warns_when_the_temp_config_dir_survives(monkeypatch, capsys):
    """临时配置目录里有带 token 的 MCP 配置：没删掉时要说出它留在哪。"""
    import shutil
    import session
    real_rmtree = shutil.rmtree
    monkeypatch.setattr(session.shutil, "rmtree", lambda path, ignore_errors=False: None)
    created = []
    real_mkdtemp = session.tempfile.mkdtemp

    def spying_mkdtemp(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        created.append(path)
        return path

    monkeypatch.setattr(session.tempfile, "mkdtemp", spying_mkdtemp)
    try:
        _run_without_cli(monkeypatch)
        out = capsys.readouterr().out
        cfg_dirs = [p for p in created if "kb-eval-cfg-" in p]
        assert cfg_dirs and "没有删掉" in out
        assert all(p in out for p in cfg_dirs)
    finally:
        for path in created:
            real_rmtree(path, ignore_errors=True)


def test_verify_init_accepts_gateway_mapping_of_requested_alias():
    exp = replace(_exp(model="sonnet"), env={"ANTHROPIC_DEFAULT_SONNET_MODEL": "m1"})
    assert verify_init(_init(model="m1"), exp) == []
    assert "模型" in "".join(verify_init(_init(model="m1"), replace(exp, env={})))


def test_verify_init_without_init_event_is_an_error():
    assert verify_init(None, _exp()) == ["没有会话开头事件"]


# ---------- 轨迹解析 ----------

def _ev(e):
    return json.dumps(e, ensure_ascii=False)


def _use(i, name, inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": inp}]}}


def _res(i, text, err=False):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": i, "is_error": err, "content": text}]}}


STREAM = [
    _init(),
    _use("t1", "mcp__kb__kb_read", {"path": "a.md"}), _use("t2", "Skill", {"skill": "kb:kb-retrieval"}),
    _use("t3", "mcp__kb__kb_scan", {}), _use("t4", "mcp__kb__kb_grep", {"pattern": "x"}),
    _res("t1", "正文"), _res("t2", "已加载"),
    _res("t3", "Claude requested permissions to use mcp__kb__kb_scan, but you haven't granted it yet.", err=True),
    _res("t4", "工具内部错误", err=True),
    {"type": "result", "subtype": "success", "result": "答案", "total_cost_usd": 0.08,
     "usage": {"input_tokens": 10}},
]


def test_parse_stream_separates_ok_denied_and_failed_calls():
    s = parse_stream("\n".join(_ev(e) for e in STREAM) + "\n不是 JSON 的横幅\n")
    assert s.answer == "答案" and s.init["model"] == "m1"
    assert s.tools == {"mcp__kb__kb_read": 1, "Skill": 1}
    assert s.denied == {"mcp__kb__kb_scan": 1} and s.errors == {"mcp__kb__kb_grep": 1}
    assert s.skill_loaded is True and s.cost_usd == 0.08 and s.usage == {"input_tokens": 10}
    assert s.api_error is False


def test_parse_stream_flags_api_error_and_empty_output():
    s = parse_stream(_ev({"type": "result", "subtype": "error_during_execution",
                          "is_error": True, "result": "API error: 529"}))
    assert s.api_error is True and s.answer == "API error: 529"
    s0 = parse_stream("")
    assert s0.answer is None and s0.api_error is True


def test_efficiency_axis_counts():
    assert efficiency({"mcp__kb__kb_read": 1, "Skill": 1}) == {"probe": 0, "read": 1, "search": 0, "local": 0}
    assert efficiency({"mcp__kb__kb_glob": 1, "mcp__kb__kb_grep": 2, "mcp__kb__kb_ls": 1,
                       "mcp__kb__kb_search": 3, "Read": 1, "Grep": 1, "Glob": 1}) == {
        "probe": 4, "read": 0, "search": 3, "local": 3}


# ---------- 落盘判定与装配记录 ----------

def test_only_clean_sessions_are_persisted():
    ok = {"returncode": 0, "api_error": False, "assembly_error": None}
    assert should_persist(ok) is True
    assert should_persist({**ok, "api_error": True}) is False
    assert should_persist({**ok, "assembly_error": "模型不符"}) is False
    # CLI 非零退出而轨迹里恰好有一条 success 结尾：也不能落盘（落了会被当缓存、永不重试）
    assert should_persist({**ok, "returncode": 1}) is False


def test_assembly_block_records_what_the_session_ran_on():
    a = assembly_block(_init(), image_key="img123", git_commit="abc1234", skill_fp="s1",
                       guide_fp="g1", requested_model="m1")
    assert a == {"requested_model": "m1", "model": "m1", "cli": "9.9.9", "image_key": "img123",
                 "git_commit": "abc1234", "skill_fp": "s1", "guide_fp": "g1",
                 "plugins": [{"name": "kb", "path": PLUGIN_DIR},
                             {"name": "cc-plugin-privacy", "path": "builtin"}]}
