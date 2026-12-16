# -*- coding: utf-8 -*-
"""切块策略 A/B 评测脚本的纯函数单测（无沙箱无 DB 无网络）。

汇总与判读复用现有噪声带判据：差值在噪声带内标注「噪声区不可判」、不出优劣
结论；结果文件名按策略名隔离；结构统计由 chunks 行直接算出。
"""

import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "scripts"))

from chunk_strategy_ablation import (arm_result_name, chunk_dump_name,  # noqa: E402
                                     judge_arm, render_chunk_jsonl, render_summary,
                                     schema_for, structure_stats)


class TestNaming:
    def test_schema_derives_from_dataset_and_strategy_and_is_safe(self):
        s = schema_for("frames_small", "ch_table_recursive")
        assert "frames_small" in s and "ch_table_recursive" in s
        assert s != schema_for("frames_small", "line800")
        assert s.replace("_", "").isalnum() and s[0].isalpha()
        assert len(schema_for("x" * 80, "line300")) <= 63
        assert schema_for("a-b c", "line/300") == "a_b_c_line_300"

    def test_arm_result_name_contains_strategy(self):
        assert "line300" in arm_result_name("frames_small", "line300")
        assert arm_result_name("frames_small", "line300") != arm_result_name(
            "frames_small", "line800")
        assert chunk_dump_name("frames_small", "line300").endswith(".chunks.jsonl")

    def test_chunk_dump_is_jsonl_with_locator_and_exact_text(self):
        import json
        chunks = [
            {"path": "B/b.md", "heading": "后", "line_start": 3, "line_end": 3,
             "text": "后段"},
            {"path": "A/a.md", "heading": "标题 > 小节", "line_start": 1, "line_end": 6,
             "text": "# 标题\n正文"},
        ]
        text = render_chunk_jsonl("frames_small", "line800", chunks)
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        assert len(rows) == 2
        assert [r["path"] for r in rows] == ["A/a.md", "B/b.md"]  # 按路径排序
        a = rows[0]
        assert a["dataset"] == "frames_small" and a["strategy"] == "line800"
        assert a["seq"] == 1 and a["heading"] == "标题 > 小节"
        assert (a["line_start"], a["line_end"], a["chars"]) == (1, 6, 7)
        assert a["text"] == "# 标题\n正文"  # 精确保留换行


class TestStructureStats:
    def test_structure_stats_counts_heading_and_lengths(self):
        chunks = [
            {"path": "A/x.md", "heading": "表", "line_start": 1, "line_end": 6,
             "text": "# 表\n\n正文"},
            {"path": "A/x.md", "heading": "表 > 细节", "line_start": 8, "line_end": 8,
             "text": "普通文字。"},
        ]
        stats = structure_stats(chunks)
        assert stats["chunks"] == 2
        assert stats["max_chars"] == max(len(c["text"]) for c in chunks)
        assert stats["avg_chars"] == sum(len(c["text"]) for c in chunks) / 2
        assert stats["heading_share"] == 1.0

    def test_heading_share_ignores_fallback_path_heading(self):
        chunks = [{"path": "A/x.md", "heading": "A/x.md", "line_start": 1, "line_end": 1,
                   "text": "正文"}]
        stats = structure_stats(chunks)
        assert stats["heading_share"] == 0.0


class TestSummaryJudgement:
    BANDS = {("frames_small", "RetrievalHitRate@8"): 0.07,
             ("frames_small", "RetrievalMRR@8"): 0.07,
             ("frames_small", "DocRecall@8"): 0.07}

    def _arms(self, doc_diff=0.02):
        return {
            "line800": {"strategy": "line800", "structure": {
                "chunks": 10, "avg_chars": 500, "max_chars": 900,
                "heading_share": 0.5},
                "build_seconds": 1.0, "embed_requests": 4, "embed_texts": 10,
                "metrics": {"HitRate@8": 0.90, "MRR@8": 0.80, "DocRecall@8": 0.70}},
            "line300": {"strategy": "line300", "structure": {
                "chunks": 20, "avg_chars": 250, "max_chars": 450,
                "heading_share": 0.6},
                "build_seconds": 1.2, "embed_requests": 5, "embed_texts": 20,
                "metrics": {"HitRate@8": 0.92, "MRR@8": 0.82,
                            "DocRecall@8": 0.70 + doc_diff}},
        }

    def test_noise_band_marks_unjudgeable_without_winner(self):
        text = render_summary("frames_small", self._arms(0.02), "line800", self.BANDS)
        assert "噪声区不可判" in text
        assert "优于" not in text

    def test_decisive_diff_names_direction(self):
        text = render_summary("frames_small", self._arms(0.20), "line800", self.BANDS)
        assert "DocRecall@8" in text and "0.200" in text
        assert "本臂优于对照" in text

    def test_summary_includes_structure_and_embedding_cost(self):
        text = render_summary("frames_small", self._arms(), "line800", self.BANDS)
        assert "结构统计" in text and "带标题块占比" in text
        assert "嵌入请求" in text and "建库秒" in text
        assert "line300" in text and "line800" in text

    def test_judge_arm_returns_signed_diff_and_verdict(self):
        rows = judge_arm("frames_small", self._arms(0.20)["line300"]["metrics"],
                         self._arms(0.20)["line800"]["metrics"], self.BANDS)
        by = {r["metric"]: r for r in rows}
        assert by["DocRecall@8"]["diff"] == pytest.approx(0.20)
        assert by["DocRecall@8"]["verdict"] == "decisive"
        assert by["MRR@8"]["verdict"] == "noise"

    def test_docrecall_needs_0_05_effective_difference_even_if_band_is_narrower(self):
        bands = {("frames_small", "DocRecall@8"): 0.03}
        rows = judge_arm("frames_small", self._arms(0.04)["line300"]["metrics"],
                         self._arms(0.04)["line800"]["metrics"], bands)
        by = {r["metric"]: r for r in rows}
        assert by["DocRecall@8"]["verdict"] == "noise"
        assert "有效差异阈值 0.05" in by["DocRecall@8"]["text"]
