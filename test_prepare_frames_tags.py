# -*- coding: utf-8 -*-
"""设施自检 A 类：frames 语料的源头标签——题号定标签、期望页带标签、标签写法产品端读得回。

prepare_frames_small.py 自 2026-11-18 起调用这三个函数，但它们没有随那次提交入库，
脚本在 main 上一直跑不了；这里按入库 golden 的 source_tags 写法与产品端读取规则补回。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "scripts"))
sys.path.insert(0, os.path.join(_HERE, "..", "..", "mcp", "kb"))
import prepare_frames as pf  # noqa: E402
import rebuild_vectors  # noqa: E402  标签读取的产品端单一实现


def test_source_tag_is_the_question_id():
    assert pf.source_tag_of("frames-404") == "q-frames-404"      # 与入库 golden 的 source_tags 同形


def test_expected_pages_carry_the_tags_of_their_questions():
    sampled = [{"id": "q1", "expected_paths": ["wiki-en/a.md", "wiki-en/b.md"]},
               {"id": "q2", "expected_paths": ["wiki-en/b.md"]}]
    assert pf.page_tags_of(sampled) == {"a": ["q-q1"], "b": ["q-q1", "q-q2"]}


def test_tags_frontmatter_is_read_back_by_the_product_reader():
    text = pf.tags_frontmatter(["q-a", "q-b"]) + "# 标题\n\n正文\n"
    lines = text.splitlines()
    assert rebuild_vectors.read_tags("wiki-en/x.md", lines) == ["q-a", "q-b"]
    assert not rebuild_vectors.is_placeholder(lines)
    assert lines[0] == "---" and "tags: [q-a, q-b]" in lines
