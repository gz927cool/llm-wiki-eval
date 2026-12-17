# -*- coding: utf-8 -*-
"""设施自检 A 类：crud_small 物化时，同 ID 的不同文章不能互相覆盖。"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "scripts"))
import prepare_crud_small as pcs  # noqa: E402


def test_same_id_with_a_different_article_gets_its_own_file(tmp_path):
    """CRUD-RAG 源数据里有同 ID、不同文章的条目。早先后来者直接覆盖同名文件，
    先写的那篇文章就不在语料里了，以它为期望文档的题永远对不上。"""
    kb = tmp_path / "knowledge"
    kb.mkdir()
    manifest = {}
    first = pcs.dump_flat(str(kb), "id-1__n1", "标题一", "第一篇文章。", manifest)
    again = pcs.dump_flat(str(kb), "id-1__n1", "标题一", "第一篇文章。", manifest)   # 同名同内容：复用
    second = pcs.dump_flat(str(kb), "id-1__n1", "标题二", "另一篇文章。", manifest)
    assert first == again == "id-1__n1.md"
    assert second != first and second.startswith("id-1__n1-") and second.endswith(".md")
    assert sorted(os.listdir(kb)) == sorted([first, second])
    assert manifest[first] != manifest[second]
    assert (kb / first).read_text(encoding="utf-8").endswith("第一篇文章。\n")
    assert (kb / second).read_text(encoding="utf-8").endswith("另一篇文章。\n")
