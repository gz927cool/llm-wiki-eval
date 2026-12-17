# -*- coding: utf-8 -*-
"""设施自检 A 类：评测套件从指针取结果、从解析文件取期望路径、经读取函数核对引用。"""
import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
from e2e_suite import expected_of, load_stage, make_case  # noqa: E402
from runs import write_pointer  # noqa: E402

GOLDEN = [{"id": "q1", "input": "问题", "expected_output": "答案", "expected_paths": ["wiki-en/a.md"]}]


def _stage_dir(tmp_path, missing=False, golden=GOLDEN):
    (tmp_path / "datasets").mkdir()
    (tmp_path / "datasets" / "d.json").write_text(json.dumps(golden, ensure_ascii=False), encoding="utf-8")
    e2e = tmp_path / ".tmp" / "e2e"
    e2e.mkdir(parents=True)
    res = e2e / "d.jsonl"
    rows = [{"id": "q1", "input": "问题", "answer": "答", "citations": [], "returncode": 0,
             "duration_s": 1.0, "tools": {}},
            {"id": "q1", "input": "问题", "answer": "", "citations": [], "returncode": 3}]
    res.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    write_pointer("d", "b", str(res), evals_root=str(tmp_path))
    (e2e / "resolved.d.b.json").write_text(json.dumps(
        {"q1": {"expected_paths": ["a.md"], "missing": ["wiki-en/z.md"] if missing else []}}), encoding="utf-8")


def test_stage_reads_pointer_and_resolved_paths_not_golden(tmp_path):
    _stage_dir(tmp_path)
    st = load_stage("d", "b", reader=lambda p: "# a\n", evals_root=str(tmp_path))
    assert [r["returncode"] for r in st.runs] == [0]            # 非零退出码的会话不参与打分
    assert expected_of(st, "q1") == ["a.md"]
    meta = make_case(st.runs[0], st).additional_metadata
    assert meta["expected_paths"] == ["a.md"]
    assert meta["read_file"]("a.md") == "# a\n"
    assert "knowledge_root" not in meta


def test_stage_refuses_unresolved_documents(tmp_path):
    _stage_dir(tmp_path, missing=True)
    with pytest.raises(pytest.exit.Exception) as e:
        load_stage("d", "b", reader=lambda p: None, evals_root=str(tmp_path))
    assert "期望路径解析有 missing" in e.value.msg


def test_stage_refuses_dataset_without_resolution(tmp_path):
    _stage_dir(tmp_path)
    os.remove(tmp_path / ".tmp" / "e2e" / "resolved.d.b.json")
    with pytest.raises(pytest.exit.Exception) as e:
        load_stage("d", "b", reader=lambda p: None, evals_root=str(tmp_path))
    assert "缺少期望路径解析结果" in e.value.msg


def _two_questions_with_a_one_question_result(tmp_path):
    """golden 有两道题，结果文件里只有 q1——会话没正常收尾的题不落盘之后就是这种形态。"""
    golden = GOLDEN + [{"id": "q2", "input": "问题二", "expected_output": "答案二",
                        "expected_paths": ["wiki-en/b.md"]}]
    _stage_dir(tmp_path, golden=golden)
    (tmp_path / ".tmp" / "e2e" / "resolved.d.b.json").write_text(json.dumps(
        {"q1": {"expected_paths": ["a.md"], "missing": []},
         "q2": {"expected_paths": ["b.md"], "missing": []}}), encoding="utf-8")


def test_stage_refuses_to_score_a_partial_run(tmp_path):
    _two_questions_with_a_one_question_result(tmp_path)
    with pytest.raises(pytest.exit.Exception) as e:
        load_stage("d", "b", reader=lambda p: None, evals_root=str(tmp_path))
    assert "只覆盖 1/2 题" in e.value.msg and "q2" in e.value.msg


def test_stage_scores_a_partial_run_only_when_allowed(tmp_path, monkeypatch, capsys):
    _two_questions_with_a_one_question_result(tmp_path)
    monkeypatch.setenv("KB_EVAL_ALLOW_PARTIAL", "1")
    st = load_stage("d", "b", reader=lambda p: None, evals_root=str(tmp_path))
    assert [r["id"] for r in st.runs] == ["q1"]
    assert "只覆盖 1/2 题" in capsys.readouterr().out


def test_stage_takes_an_explicit_results_file(tmp_path, monkeypatch):
    _stage_dir(tmp_path)
    other = tmp_path / "other.jsonl"
    other.write_text((tmp_path / ".tmp" / "e2e" / "d.jsonl").read_text(encoding="utf-8"),
                     encoding="utf-8")
    monkeypatch.setenv("KB_EVAL_RESULTS", str(other))
    st = load_stage("d", "b", reader=lambda p: None, evals_root=str(tmp_path))
    assert st.results_path == str(other) and [r["id"] for r in st.runs] == ["q1"]


def _scoring_env(monkeypatch, client):
    import e2e_suite
    from stack_layout import Tokens
    monkeypatch.setattr(e2e_suite, "healthz", lambda url, timeout=5.0: True)
    monkeypatch.setattr(e2e_suite, "load_tokens", lambda st: Tokens(member="m", admin="a"))
    monkeypatch.setattr(e2e_suite, "KbClient", client)


def test_scoring_client_uses_a_short_timeout(monkeypatch):
    import e2e_suite
    seen = {}

    class Ok:
        def __init__(self, base, token, identity, timeout=None):
            seen["timeout"] = timeout

        def call(self, tool, **kw):
            return {"status": "ok"}

    _scoring_env(monkeypatch, Ok)
    assert callable(e2e_suite._stack_reader("d", "b")) and seen["timeout"] == 120


def test_scoring_exits_with_a_hint_when_the_token_is_stale(tmp_path, monkeypatch):
    from kb_client import KbClientError

    class Stale:
        def __init__(self, *a, **k):
            pass

        def call(self, tool, **kw):
            raise KbClientError("invalid_token", code=401)

    _scoring_env(monkeypatch, Stale)
    _stage_dir(tmp_path)
    with pytest.raises(pytest.exit.Exception) as e:
        load_stage("d", "b", evals_root=str(tmp_path))
    assert "token 已失效" in e.value.msg and "kb_stack.py up" in e.value.msg
