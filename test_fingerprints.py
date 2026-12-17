# -*- coding: utf-8 -*-
"""fingerprints.py 纯函数单测（无沙箱无裁判，先例 test_metrics.py）。

核心断言三组（U1 Test Scenarios）：
- 指纹对题目内容编辑敏感——键不匹配即不同文件，旧缓存天然不复用（R4）；
- 同内容重复计算稳定——指纹不变时缓存可断点续跑；
- manifest 缺席时按优先级回落替代来源（golden expected_docs → 原文树）。
"""
import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "scripts"))
from fingerprints import (cache_name, corpus_fp, dataset_fp,  # noqa: E402
                          embedding_model_id, file_fp, results_path, skill_fp)

GOLDENS = [
    {"id": "q1", "input": "问题一", "expected_output": "答案一",
     "expected_docs": [{"orig_path": "a.md", "sha256": "0" * 64}]},
    {"id": "q2", "input": "问题二", "expected_output": "答案二",
     "expected_docs": [{"orig_path": "b.md", "sha256": "1" * 64}]},
]


def _write_golden(path, goldens):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(goldens, f, ensure_ascii=False, indent=1)
        f.write("\n")


class TestDatasetFp:
    def test_sensitive_to_question_edit(self, tmp_path):
        p = tmp_path / "d.json"
        _write_golden(p, GOLDENS)
        before = dataset_fp(str(p))
        edited = json.loads(json.dumps(GOLDENS))
        edited[0]["input"] += "（改）"
        _write_golden(p, edited)
        assert dataset_fp(str(p)) != before

    def test_stable_and_content_addressed(self, tmp_path):
        a, b = tmp_path / "a.json", tmp_path / "b.json"
        _write_golden(a, GOLDENS)
        _write_golden(b, GOLDENS)  # 同内容不同文件名——指纹只认内容
        assert dataset_fp(str(a)) == dataset_fp(str(b))
        assert dataset_fp(str(a)) == dataset_fp(str(a))


def _sandbox_with_manifest(root, name, manifest):
    """临时沙箱：root/name 下落 manifest.json（键序按传入 dict 序原样写出）。"""
    sb = root / name
    sb.mkdir(parents=True)
    with open(sb / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    return sb


class TestCorpusFp:
    def test_manifest_stable_and_order_independent(self, tmp_path):
        m = {"a.md": "0" * 64, "b.md": "1" * 64}
        sb1 = _sandbox_with_manifest(tmp_path, "sb1", m)
        sb2 = _sandbox_with_manifest(tmp_path, "sb2", dict(reversed(list(m.items()))))  # 键序不同
        fp1 = corpus_fp(str(sb1), [])
        assert fp1 == corpus_fp(str(sb2), [])
        assert fp1 == corpus_fp(str(sb1), [])

    def test_manifest_entry_edit_moves(self, tmp_path):
        sb = _sandbox_with_manifest(tmp_path, "sb", {"a.md": "0" * 64, "b.md": "1" * 64})
        before = corpus_fp(str(sb), [])
        with open(sb / "manifest.json", "w", encoding="utf-8") as f:
            json.dump({"a.md": "0" * 64, "b.md": "2" * 64}, f)
        assert corpus_fp(str(sb), []) != before
        assert corpus_fp(str(sb), []) == corpus_fp(str(sb), [])

    def test_golden_docs_fallback_when_manifest_absent(self, tmp_path):
        sb = tmp_path / "sb"
        sb.mkdir()
        fp = corpus_fp(str(sb), GOLDENS)
        assert fp == corpus_fp(str(sb), GOLDENS)  # 稳定
        edited = json.loads(json.dumps(GOLDENS))
        edited[0]["expected_docs"][0]["sha256"] = "9" * 64
        assert corpus_fp(str(sb), edited) != fp  # 语料内容编辑敏感

    def test_tree_fallback_ignores_derived_artifacts(self, tmp_path):
        sb = tmp_path / "sb"
        kb = sb / "knowledge"
        kb.mkdir(parents=True)
        (kb / "a.md").write_text("# 标题A\n\n正文甲\n", encoding="utf-8")
        (kb / "b.md").write_text("# 标题B\n\n正文乙\n", encoding="utf-8")
        fp = corpus_fp(str(sb), [{"id": "q", "input": "i"}])
        assert fp == corpus_fp(str(sb), [{"id": "q", "input": "i"}])
        # 派生物不算语料：ingest 产物不移动指纹
        (kb / "index.md").write_text("generated index\n", encoding="utf-8")
        (kb / "wiki").mkdir()
        (kb / "wiki" / "learned.md").write_text("learned\n", encoding="utf-8")
        (kb / "cache").mkdir()
        (kb / "cache" / "a.json").write_text("{}", encoding="utf-8")
        assert corpus_fp(str(sb), [{"id": "q", "input": "i"}]) == fp
        # ingest 给原文补 frontmatter：同正文不移动指纹（口径与 manifest 一致）
        (kb / "a.md").write_text("---\ntitle: A\n---\n# 新标题A\n\n正文甲\n", encoding="utf-8")
        assert corpus_fp(str(sb), [{"id": "q", "input": "i"}]) == fp
        # 原文正文被编辑：指纹必须移动
        (kb / "a.md").write_text("---\ntitle: A\n---\n# 新标题A\n\n正文甲（改）\n", encoding="utf-8")
        assert corpus_fp(str(sb), [{"id": "q", "input": "i"}]) != fp

    def test_no_source_raises(self, tmp_path):
        sb = tmp_path / "sb"
        sb.mkdir()
        with pytest.raises(RuntimeError):
            corpus_fp(str(sb), [{"id": "q", "input": "i"}])


class TestSkillFp:
    def test_stable_edit_and_add_sensitive(self, tmp_path):
        (tmp_path / "SKILL.md").write_text("剧本\n", encoding="utf-8")
        refs = tmp_path / "references"
        refs.mkdir()
        (refs / "a.md").write_text("细则\n", encoding="utf-8")
        fp = skill_fp(str(tmp_path))
        assert fp == skill_fp(str(tmp_path))
        (tmp_path / "SKILL.md").write_text("剧本（改）\n", encoding="utf-8")
        assert skill_fp(str(tmp_path)) != fp
        (refs / "b.md").write_text("新增细则\n", encoding="utf-8")
        assert skill_fp(str(tmp_path)) != fp

    def test_empty_dir_raises(self, tmp_path):
        with pytest.raises(RuntimeError):
            skill_fp(str(tmp_path))


class TestCacheKeySegments:
    def test_embedding_model_id_sanitized(self, tmp_path):
        p = tmp_path / "embedding.json"
        p.write_text(json.dumps({"model": "m/1 x"}), encoding="utf-8")
        assert embedding_model_id(str(p)) == "m_1_x"
        p.write_text(json.dumps({"model": ""}), encoding="utf-8")
        assert embedding_model_id(str(p)) == "no-model"

    def test_cache_name_with_and_without_tag(self):
        base = cache_name("d", "aaa", "bbb", "ccc", "ggg", "iii", "m")
        assert base == "d.aaa.bbb.ccc.ggg.iii.m.jsonl"
        assert cache_name("d", "aaa", "bbb", "ccc", "ggg", "iii", "m", "b") == "d.aaa.bbb.ccc.ggg.iii.m.b.jsonl"

    def test_results_path_moves_with_any_segment(self, tmp_path):
        """缓存键七段：数据集、语料、剧本、指引、镜像、模型、状态——任一变动即不同文件。"""
        evals = tmp_path / "evals"
        golden = evals / "datasets" / "d.json"
        golden.parent.mkdir(parents=True)
        _write_golden(golden, GOLDENS)
        sb = evals / ".tmp" / "d-b"
        (sb / "knowledge").mkdir(parents=True)
        (sb / "knowledge" / "a.md").write_text("# A\n\n正文甲\n", encoding="utf-8")
        skill = tmp_path / "skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text("剧本\n", encoding="utf-8")
        guide = tmp_path / "Agent.md"
        guide.write_text("指引\n", encoding="utf-8")

        kwargs = dict(corpus_root=str(sb), guide_path=str(guide), image_key="img0123abcd",
                      model="m/1 x", evals_root=str(evals), skill_dir=str(skill))
        path = results_path("d", "b", **kwargs)
        expected = os.path.join(str(evals), ".tmp", "e2e",
                                "d.%s.%s.%s.%s.img0123abcd.m_1_x.b.jsonl"
                                % (dataset_fp(str(golden)), corpus_fp(str(sb), GOLDENS),
                                   skill_fp(str(skill)), file_fp(str(guide))))
        assert path == expected
        edited = json.loads(json.dumps(GOLDENS))
        edited[0]["input"] += "（改）"
        _write_golden(golden, edited)
        assert results_path("d", "b", **kwargs) != path  # 题目变了即不同文件
        _write_golden(golden, GOLDENS)
        guide.write_text("指引改\n", encoding="utf-8")
        assert results_path("d", "b", **kwargs) != path  # 指引变了也是不同文件

    def test_file_fp_tracks_content(self, tmp_path):
        p = tmp_path / "f.txt"
        p.write_bytes(b"same")
        first = file_fp(str(p))
        assert len(first) == 12 and first == file_fp(str(p))
        p.write_bytes(b"other")
        assert file_fp(str(p)) != first
