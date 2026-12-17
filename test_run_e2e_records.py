# -*- coding: utf-8 -*-
"""设施自检 A 类：runner 的覆盖面汇总——没落盘的题要点名，不能拿部分结果当全量。"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "scripts"))
from run_e2e import coverage  # noqa: E402


def test_coverage_lists_questions_without_a_persisted_record():
    goldens = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    done = {"a": {}, "c": {}, "zzz": {}}          # zzz 不在这次的题里，不算
    assert coverage(goldens, done) == {"target": 3, "persisted": 2, "missing": ["b"]}


def test_coverage_is_complete_when_every_question_has_a_record():
    assert coverage([{"id": "a"}, {"id": "b"}], {"a": {}, "b": {}}) == {
        "target": 2, "persisted": 2, "missing": []}
