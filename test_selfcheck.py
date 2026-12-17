# -*- coding: utf-8 -*-
"""设施自检 A 类：自检入口的编排——栈没就绪就停，后面的不再跑。"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "scripts"))
import kb_stack  # noqa: E402
import selfcheck  # noqa: E402
from kb_stack import CheckResult  # noqa: E402
from stack_layout import Stack, StackError, Tokens  # noqa: E402


def test_run_all_stops_right_after_failed_unit_tests(monkeypatch):
    monkeypatch.setattr(selfcheck, "run_a", lambda python, repo: CheckResult("A 类单测", False, "1 failed"))
    monkeypatch.setattr(kb_stack, "ensure_ready", lambda st, repo: pytest.fail("A 类没过就不该起栈"))
    checks = selfcheck.run_all(Stack("frames_small", "b"), ".", with_session=True, model="m")
    assert [(c.name, c.ok) for c in checks] == [("A 类单测", False)]


def test_run_all_skips_the_paid_session_when_container_checks_fail(monkeypatch):
    monkeypatch.setattr(selfcheck, "run_a", lambda python, repo: CheckResult("A 类单测", True, ""))
    monkeypatch.setattr(kb_stack, "ensure_ready", lambda st, repo: Tokens(member="m", admin="a"))
    monkeypatch.setattr(kb_stack, "selfcheck_b",
                        lambda st, repo: [CheckResult("起栈", False, "探针不通")])
    monkeypatch.setattr(kb_stack, "selfcheck_c", lambda *a: pytest.fail("B 类没过就不该花钱起会话"))
    checks = selfcheck.run_all(Stack("frames_small", "b"), ".", with_session=True, model="m")
    assert [c.ok for c in checks] == [True, True, False]
    assert all(c.name != "装配自检" for c in checks)


def test_run_all_stops_when_the_stack_is_not_ready(monkeypatch):
    def not_ready(st, repo):
        raise StackError("B 态就绪核对未过")

    monkeypatch.setattr(kb_stack, "ensure_ready", not_ready)
    monkeypatch.setattr(selfcheck, "run_a", lambda python, repo: CheckResult("A 类单测", True, ""))
    ran = []
    monkeypatch.setattr(kb_stack, "selfcheck_b", lambda st, repo: ran.append("B") or [])
    monkeypatch.setattr(kb_stack, "selfcheck_c", lambda st, tokens, model, repo: ran.append("C"))

    checks = selfcheck.run_all(Stack("frames_small", "b"), ".", with_session=True, model="m")

    assert [c.name for c in checks] == ["A 类单测", "评测栈就绪"]
    assert checks[1].ok is False and "就绪核对未过" in checks[1].detail
    assert ran == []          # 栈没就绪：B 类、C 类都不跑


def _fake_run(returncode: int, stdout: str):
    class Fake:
        pass
    Fake.returncode, Fake.stdout, Fake.stderr = returncode, stdout, ""
    return lambda *a, **k: Fake()


def test_run_a_reports_only_the_summary_line_when_tests_pass(monkeypatch):
    monkeypatch.setattr(selfcheck.subprocess, "run", _fake_run(0, "line A\nline B\n2 passed in 0.01s\n"))
    assert selfcheck.run_a("py", ".") == CheckResult("A 类单测", True, "2 passed in 0.01s")


def test_run_a_reports_the_tail_when_tests_fail(monkeypatch):
    monkeypatch.setattr(selfcheck.subprocess, "run", _fake_run(1, "FAILED test_x\n1 failed in 0.02s\n"))
    result = selfcheck.run_a("py", ".")
    assert result.ok is False and result.detail == "FAILED test_x\n1 failed in 0.02s"
