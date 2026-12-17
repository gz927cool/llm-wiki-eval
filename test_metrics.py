# -*- coding: utf-8 -*-
"""metrics.py 确定性指标的直接单测（不经 deepeval 断言层）。

DocRecall 与 RetrievalHitRate 的口径差异是本文件的核心断言：
HitRate 任一交集即 1.0（0.690 的文档召回在它眼里是 1.000），
DocRecall 分母=全部期望路径——两指标在同输入下必须给出可分辨的不同分数。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from metrics import DocRecall, RetrievalHitRate  # noqa: E402


def _case(expected: list[str], hits: list[str]):
    from deepeval.test_case import LLMTestCase
    return LLMTestCase(input="q", actual_output="a",
                       additional_metadata={"expected_paths": expected, "hit_paths": hits})


class TestDocRecall(unittest.TestCase):
    def test_partial_coverage(self):
        m = DocRecall(k=8)
        m.measure(_case(["a.md", "b.md", "c.md"], ["a.md", "x.md", "b.md"]))
        self.assertAlmostEqual(m.score, 2 / 3)
        self.assertIn("c.md", m.reason)

    def test_full_coverage(self):
        m = DocRecall(k=8)
        m.measure(_case(["a.md", "b.md"], ["b.md", "a.md"]))
        self.assertEqual(m.score, 1.0)

    def test_no_intersection(self):
        m = DocRecall(k=8)
        m.measure(_case(["a.md"], ["x.md", "y.md"]))
        self.assertEqual(m.score, 0.0)

    def test_diverges_from_hitrate(self):
        """命中 1/3 期望：HitRate=1.0（任一交集），DocRecall=1/3——口径差异的固化。"""
        exp, hits = ["a.md", "b.md", "c.md"], ["a.md"]
        hr = RetrievalHitRate(k=8)
        hr.measure(_case(exp, hits))
        dr = DocRecall(k=8)
        dr.measure(_case(exp, hits))
        self.assertEqual(hr.score, 1.0)
        self.assertAlmostEqual(dr.score, 1 / 3)

    def test_duplicate_hit_paths_counted_once(self):
        m = DocRecall(k=8)
        m.measure(_case(["a.md", "b.md"], ["a.md", "a.md", "a.md"]))
        self.assertAlmostEqual(m.score, 0.5)

    def test_empty_expected_scores_one(self):
        m = DocRecall(k=8)
        m.measure(_case([], ["a.md"]))
        self.assertEqual(m.score, 1.0)

    def test_k_truncation(self):
        m = DocRecall(k=2)
        m.measure(_case(["a.md", "b.md"], ["x.md", "x2.md", "a.md"]))
        self.assertEqual(m.score, 0.0)  # a.md 在第 3 位，top-2 之外

    def test_name_carries_k(self):
        self.assertEqual(DocRecall(k=8).__name__, "DocRecall@8")


class TestCitationValidity(unittest.TestCase):
    """引用有效性经读取函数核对文件（评测栈形态下文件只在容器里，经 MCP 读）。"""

    def _measure(self, citations, files):
        from deepeval.test_case import LLMTestCase
        from metrics import CitationValidity
        m = CitationValidity()
        m.measure(LLMTestCase(input="q", actual_output="a", additional_metadata={
            "citations": citations, "read_file": files.get if files else None}))
        return m

    def test_reads_through_reader_and_normalizes_prefix(self):
        files = {"a.md": "# 标题\n\n正文\n"}
        m = self._measure([{"path": "knowledge/a.md", "heading": "标题", "line_start": 1, "line_end": 3}], files)
        self.assertEqual(m.score, 1.0)

    def test_missing_file_and_bad_lines_are_invalid(self):
        files = {"a.md": "# 标题\n\n正文\n"}
        m = self._measure([{"path": "gone.md", "heading": "", "line_start": 1, "line_end": 1},
                           {"path": "a.md", "heading": "标题", "line_start": 1, "line_end": 99}], files)
        self.assertEqual(m.score, 0.0)
        self.assertIn("路径不存在", m.reason)
        self.assertIn("行号越界", m.reason)

    def test_without_reader_scores_zero_with_reason(self):
        m = self._measure([{"path": "a.md", "heading": "", "line_start": 1, "line_end": 1}], None)
        self.assertEqual(m.score, 0.0)
        self.assertIn("未提供读文件方式", m.reason)


if __name__ == "__main__":
    unittest.main()
