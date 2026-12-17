# -*- coding: utf-8 -*-
"""设施自检 A 类：评测栈的纯规则——部署文件生成、就绪判据、装入计划、端口占用、kb_sync 状态、token 失效。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kb_stack  # noqa: E402
from kb_client import KbClientError  # noqa: E402
from kb_stack import (StackError, bare_library_problems, chunk_paths, container_embedding_config,  # noqa: E402
                      ensure_tokens, env_file_contents, first_build, foreign_service_problem,
                      issue_tokens, needs_sync, other_eval_projects, override_yaml, port_open,
                      readiness_problems, stop_other_eval_stacks, upload_plan)
from stack_layout import Stack, Tokens  # noqa: E402


def test_container_embedding_config_rewrites_host_and_timeout():
    cfg = {"provider": "openai", "model": "bge-m3", "api_key": "k",
           "options": {"base_url": "http://localhost:8000/v1", "timeout_seconds": 30}}
    out = container_embedding_config(cfg)
    assert out["options"]["base_url"] == "http://host.docker.internal:8000/v1"
    assert out["options"]["timeout_seconds"] == 300 and out["api_key"] == "k"
    assert cfg["options"]["timeout_seconds"] == 30                # 不改传入的字典


def test_env_file_points_at_instance_db_and_keeps_auth_on():
    text = env_file_contents({"host": "127.0.0.1", "port": "5432", "user": "kb_eval",
                              "password": "pw"}, db_name="kb_eval_frames_small_b")
    assert "KB_PG_HOST=host.docker.internal" in text and "KB_PG_PORT=5432" in text
    assert "KB_PG_NAME=kb_eval_frames_small_b" in text and "KB_TASK_TIMEOUT=3600" in text
    assert "KB_AUTH_DISABLED" not in text and "KB_ALERT_WEBHOOK=\n" in text


def test_override_yaml_pins_image_and_local_port():
    assert override_yaml("kb-eval:local", 18081) == (
        "services:\n"
        "  kb-mcp:\n"
        "    image: kb-eval:local\n"
        "    ports:\n"
        '      - "127.0.0.1:18081:8080"\n'
        "  kb-tier0:\n"
        "    image: kb-eval:local\n")


def _status(**over):
    s = {"status": "ok", "snapshot_ready": True, "backlog_changes": 0, "staged_files": 3}
    s.update(over)
    return s


NAMES = ["a.md", "b.md", "c.md"]
FULL = set(NAMES)


def test_readiness_passes_for_a_bare_library_whose_files_are_all_staged():
    assert readiness_problems(_status(), 3, 3, FULL, NAMES, 0) == []


@pytest.mark.parametrize("status,n_files,chunk_paths,n_missing,fragment", [
    (_status(snapshot_ready=False), 3, FULL, 0, "snapshot_ready"),
    (_status(backlog_changes=2), 3, FULL, 0, "backlog_changes"),
    (_status(), 2, FULL, 0, "文件数"),
    (_status(), 3, {"a.md", "b.md"}, 0, "没有 chunk"),
    (_status(), 3, FULL, 1, "期望路径解析"),
])
def test_readiness_reports_each_unmet_criterion(status, n_files, chunk_paths, n_missing, fragment):
    assert fragment in "".join(readiness_problems(status, n_files, 3, chunk_paths, NAMES, n_missing))


def test_bare_library_has_no_derived_files():
    assert bare_library_problems(["a.md", "b.md"]) == []
    assert "index.md" in "".join(bare_library_problems(["a.md", "index.md"]))
    assert "wiki" in "".join(bare_library_problems(["a.md", "wiki/log.md"]))


def test_upload_plan_flattens_and_refuses_duplicate_basenames(tmp_path):
    (tmp_path / "wiki-en").mkdir()
    (tmp_path / "wiki-en" / "a.md").write_text("a", encoding="utf-8")
    (tmp_path / "b.md").write_text("b", encoding="utf-8")
    plan = upload_plan(str(tmp_path))
    assert sorted(name for name, _ in plan) == ["a.md", "b.md"]
    (tmp_path / "wiki-en" / "b.md").write_text("again", encoding="utf-8")
    with pytest.raises(StackError, match="重名"):
        upload_plan(str(tmp_path))


def test_foreign_service_on_the_port_is_refused():
    assert foreign_service_problem(True, "").startswith("端口 18081 已被")
    assert foreign_service_problem(True, "abc123") is None
    assert foreign_service_problem(False, "") is None


class _Fake:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def call(self, tool, **kw):
        self.calls.append(tool)
        return self.outputs.pop(0)


def test_first_build_retries_transient_and_stops_on_permanent_states(monkeypatch):
    """kb_sync 的状态值域（kb_scan 的说明）：ok/noop/bootstrapped 是做完；
    pending/debounce/held 是一时做不了、等一等再做；stalled/error/needs_bootstrap 要停下。"""
    monkeypatch.setattr(kb_stack.time, "sleep", lambda s: None)
    done = _Fake([{"status": "held"}, {"status": "debounce"}, {"status": "pending"},
                  {"status": "bootstrapped"}])
    assert first_build(done)["status"] == "bootstrapped" and len(done.calls) == 4
    assert first_build(_Fake([{"status": "ok"}]))["status"] == "ok"
    assert first_build(_Fake([{"status": "noop"}]))["status"] == "noop"
    with pytest.raises(StackError, match="换模拦截"):
        first_build(_Fake([{"status": "stalled", "note": "换模拦截停摆"}]))
    with pytest.raises(StackError, match="环境自检失败"):
        first_build(_Fake([{"status": "error", "note": "环境自检失败"}]))
    with pytest.raises(StackError, match="needs_bootstrap"):
        first_build(_Fake([{"status": "needs_bootstrap"}]))
    with pytest.raises(StackError, match="仍未完成"):
        first_build(_Fake([{"status": "held"}] * 50))   # 一直做不了：重试有限次后停下


def _tokens(ok_when):
    """按 token 是否还有效给出两种客户端。"""
    class Expired:
        def call(self, tool, **kw):
            raise KbClientError("invalid_token", code=401)

    class Ok:
        def call(self, tool, **kw):
            return {"status": "ok"}
    return lambda st, t: Ok() if t is ok_when else Expired()


def test_ensure_tokens_reissues_when_stale(monkeypatch):
    stale, fresh = Tokens(member="m1", admin="a1"), Tokens(member="m2", admin="a2")
    monkeypatch.setattr(kb_stack, "load_tokens", lambda st: stale)
    monkeypatch.setattr(kb_stack, "issue_tokens", lambda st: fresh)
    saved = []
    monkeypatch.setattr(kb_stack, "save_tokens", lambda st, t: saved.append(t))
    monkeypatch.setattr(kb_stack, "admin_client", _tokens(fresh))
    st = Stack("frames_small", "b")
    assert ensure_tokens(st) is fresh and saved == [fresh]


def test_ensure_tokens_keeps_tokens_that_still_work(monkeypatch):
    live = Tokens(member="m1", admin="a1")
    monkeypatch.setattr(kb_stack, "load_tokens", lambda st: live)
    monkeypatch.setattr(kb_stack, "issue_tokens", lambda st: pytest.fail("不该重发"))
    monkeypatch.setattr(kb_stack, "save_tokens", lambda st, t: pytest.fail("不该重写"))
    monkeypatch.setattr(kb_stack, "admin_client", _tokens(live))
    assert ensure_tokens(Stack("frames_small", "b")) is live


def test_selfcheck_session_judgement():
    from kb_stack import judge_selfcheck_session
    good = {"assembly_error": None, "api_error": False, "skill_loaded": True,
            "tools": {"mcp__kb__kb_status": 1}, "answer": "public"}
    assert judge_selfcheck_session(good) == (True, "")
    assert judge_selfcheck_session({**good, "skill_loaded": False})[0] is False
    assert judge_selfcheck_session({**good, "tools": {}})[0] is False
    assert judge_selfcheck_session({**good, "answer": "别的"})[0] is False
    assert judge_selfcheck_session({**good, "assembly_error": "模型不符"})[0] is False
    assert judge_selfcheck_session({**good, "api_error": True})[0] is False


# ---------- 审阅后修复 ----------

def test_run_redacts_secrets_from_command_and_stderr(monkeypatch):
    """登记 token 的命令失败时，错误信息里不能出现 token（命令行与 stderr 都要隐去）。"""
    token = "s3cr3t-token-value"

    class Failed:
        returncode, stdout, stderr = 1, "", f"auth.py: rejected {token}"

    monkeypatch.setattr(kb_stack.subprocess, "run", lambda *a, **k: Failed())
    with pytest.raises(StackError) as e:
        kb_stack._run(["docker", "exec", "add", "eval-member", token], redact=(token,))
    assert token not in str(e.value) and "<已隐去>" in str(e.value)


def test_issue_tokens_marks_each_token_for_redaction(monkeypatch):
    st = Stack("frames_small", "b")
    os.makedirs(st.deploy_dir, exist_ok=True)
    seen = []
    monkeypatch.setattr(kb_stack, "compose", lambda st_, *args, redact=(): seen.append((args, redact)) or "")
    tokens = issue_tokens(st)
    assert [r for _, r in seen] == [(tokens.member,), (tokens.admin,)]


def test_other_eval_projects_are_read_from_container_names():
    names = ["kb-eval-frames_small-b-kb-mcp-1", "kb-eval-frames_small-b-kb-tier0-1",
             "kb-kb-mcp-1", "kb-eval-crud_small-b-kb-mcp-1", "bge-m3",
             "kb-eval-pg"]   # 评测向量库容器：前缀撞上了，但它不是评测栈
    assert other_eval_projects(Stack("frames_small", "b"), names) == ["kb-eval-crud_small-b"]


def test_port_open_detects_a_listener():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        assert port_open("127.0.0.1", port) is True
    finally:
        s.close()
    assert port_open("127.0.0.1", port) is False


def test_switching_stops_only_the_other_eval_stack(monkeypatch, tmp_path):
    mine = Stack("frames_small", "b")
    other = Stack("crud_small", "b")
    cmds = []
    monkeypatch.setattr(kb_stack, "_run", lambda cmd, **kw: cmds.append(cmd) or (0, ""))
    monkeypatch.setattr(kb_stack, "EVALS", str(tmp_path), raising=False)
    os.makedirs(os.path.join(str(tmp_path), ".tmp", "stack", other.project), exist_ok=True)
    running = [other.project + "-kb-mcp-1", mine.project + "-kb-mcp-1", "kb-kb-mcp-1",
               "kb-eval-pg"]                      # 评测向量库容器：前缀像，但不是评测栈
    assert stop_other_eval_stacks(mine, running) == [other.project]
    assert cmds == [["docker", "compose", "-p", other.project, "down"]]   # 自己的、手工测试栈、向量库容器都不碰


def test_orphan_stack_containers_are_removed_only_by_their_own_shape(monkeypatch, tmp_path):
    """部署目录被手工清过的残留评测栈容器：只删这个项目自己形状的容器，别的名字一律不删。"""
    mine = Stack("frames_small", "b")
    orphan = Stack("crud_small", "b").project
    cmds = []
    monkeypatch.setattr(kb_stack, "_run", lambda cmd, **kw: cmds.append(cmd) or (0, ""))
    monkeypatch.setattr(kb_stack, "EVALS", str(tmp_path), raising=False)     # 没有部署目录
    running = [orphan + "-kb-mcp-1", orphan + "-kb-tier0-1", orphan + "-data", "kb-eval-pg",
               mine.project + "-kb-mcp-1"]
    assert stop_other_eval_stacks(mine, running) == [orphan]
    assert cmds == [["docker", "rm", "-f", orphan + "-kb-mcp-1", orphan + "-kb-tier0-1"]]


def test_needs_sync_when_no_snapshot_or_backlog():
    assert needs_sync({"snapshot_ready": False}) is True
    assert needs_sync({"snapshot_ready": True, "backlog_changes": 3}) is True      # 改了语料重传之后
    assert needs_sync({"snapshot_ready": True, "backlog_changes": 0, "staged_files": 100}) is False


def test_readiness_says_so_when_the_vector_db_cannot_be_queried():
    problems = readiness_problems(_status(), 3, 3, set(), NAMES, 0, db_problem="连不上 5432")
    assert len(problems) == 1 and "查不了向量库" in problems[0] and "没有 chunk" not in problems[0]


def test_chunk_paths_reports_why_it_could_not_query(monkeypatch):
    def boom(pg, dbname):
        raise RuntimeError("password authentication failed")

    monkeypatch.setattr(kb_stack, "_connect", boom)
    assert chunk_paths(Stack("frames_small", "b"), {}) == (set(), "password authentication failed")


def test_up_starts_the_mcp_service_alone_before_the_rest(monkeypatch):
    """新数据卷第一次挂载时，由先起的那个容器完成初始化（从镜像拷入目录并设属主）。
    两个容器同时起会抢这一步——实测报 mkdir …/_data/state: file exists。
    所以先单独起 kb-mcp、等它健康，再起其余服务。"""
    calls = []
    monkeypatch.setattr(kb_stack, "build_image", lambda repo, tag=kb_stack.IMAGE_TAG: "img")
    monkeypatch.setattr(kb_stack, "write_deploy_files", lambda *a: None)
    monkeypatch.setattr(kb_stack, "ensure_database", lambda *a: None)
    monkeypatch.setattr(kb_stack, "embedding_config", lambda: {})
    monkeypatch.setattr(kb_stack, "eval_pg", lambda: {})
    monkeypatch.setattr(kb_stack, "_running_containers", lambda: [])
    monkeypatch.setattr(kb_stack, "port_open", lambda host, port: False)
    monkeypatch.setattr(kb_stack, "compose", lambda st, *args, redact=(): calls.append(args) or "")
    monkeypatch.setattr(kb_stack, "wait_healthy", lambda st, timeout=180.0: calls.append("healthy"))
    monkeypatch.setattr(kb_stack, "ensure_tokens", lambda st: "tokens")
    assert kb_stack.up(Stack("crud_small", "b"), ".") == "tokens"
    assert calls == [("ps", "-q", "kb-mcp"), ("up", "-d", "kb-mcp"), "healthy", ("up", "-d")]
