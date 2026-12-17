# -*- coding: utf-8 -*-
"""设施自检 A 类：评测栈的命名规则与路径约定。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stack_layout import (Stack, StackError, Tokens, eval_pg, identity, is_eval_project,  # noqa: E402
                          load_manifest, load_tokens, save_tokens)


def test_names_and_paths():
    st = Stack("frames_small", "b")
    assert st.project == "kb-eval-frames_small-b"
    assert st.db_name == "kb_eval_frames_small_b"
    assert st.base_url == "http://127.0.0.1:18081/knowbase-wikify"
    assert st.corpus_dir.endswith(os.path.join(".tmp", "frames_small-b", "knowledge"))
    assert st.manifest_path.endswith(os.path.join(".tmp", "frames_small-b", "manifest.json"))
    assert st.deploy_dir.endswith(os.path.join(".tmp", "stack", "kb-eval-frames_small-b"))


def test_rejects_names_outside_the_eval_namespace():
    for bad in ("Frames", "frames-small", "../x", ""):
        with pytest.raises(ValueError):
            Stack(bad, "b")
    with pytest.raises(ValueError):
        Stack("frames_small", "d")
    # 数据集名 kb 本身合法：它的项目名是 kb-eval-kb-b，仍在评测栈的命名范围里
    assert Stack("kb", "b").project == "kb-eval-kb-b"


def test_is_eval_project_only_accepts_prefix():
    assert is_eval_project("kb-eval-frames_small-b")
    assert not is_eval_project("kb")


def test_eval_pg_requires_all_keys(monkeypatch):
    for k in ("KB_PG_HOST", "KB_PG_PORT", "KB_PG_NAME", "KB_PG_USER", "KB_PG_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("KB_PG_HOST", "h")
    monkeypatch.setenv("KB_PG_PORT", "5432")
    monkeypatch.setenv("KB_PG_NAME", "kb_eval")
    monkeypatch.setenv("KB_PG_USER", "kb_eval")
    with pytest.raises(StackError, match="KB_PG_PASSWORD"):
        eval_pg()
    monkeypatch.setenv("KB_PG_PASSWORD", "pw")
    assert eval_pg() == {"host": "h", "port": "5432", "name": "kb_eval",
                         "user": "kb_eval", "password": "pw"}


def test_tokens_round_trip_through_explicit_path(tmp_path):
    st = Stack("crud_small", "b")
    p = str(tmp_path / "tokens.json")
    assert load_tokens(st, p) is None
    save_tokens(st, Tokens(member="m1", admin="a1"), p)
    assert load_tokens(st, p) == Tokens(member="m1", admin="a1")


def test_missing_manifest_is_an_error():
    with pytest.raises(StackError, match="manifest.json"):
        load_manifest(Stack("no_such_dataset", "b"))


def test_identity_maps_roles_to_platform_user_names():
    assert identity("member") == "eval-member" and identity("admin") == "eval-admin"
    with pytest.raises(ValueError):
        identity("root")
