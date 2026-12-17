# -*- coding: utf-8 -*-
"""设施自检 A 类：B 态期望路径按裸文件名定位、按正文指纹核实。"""
import hashlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from expected_paths import body_hashes, docs_by_golden, missing_docs, resolve_b, reader  # noqa: E402
from kb_client import KbClientError  # noqa: E402

BODY = "正文第一行\n\n正文第二行"
H = hashlib.sha256(BODY.encode()).hexdigest()


def test_body_hashes_covers_frontmatter_and_heading_variants():
    assert H in body_hashes(f"---\ntags: [a]\n---\n# 标题\n\n{BODY}\n")
    assert H in body_hashes(f"# 标题\n\n{BODY}\n")
    assert H in body_hashes(f"{BODY}\n")


def test_body_hashes_ignores_line_ending_style():
    """语料在 Windows 上物化时文件是 CRLF，传进库后服务端原样返回；
    物化清单里的指纹是按 LF 文本算的。指纹只认正文，不认换行风格。"""
    crlf = f"---\ntags: [a]\n---\n# 标题\n\n{BODY}\n".replace("\n", "\r\n")
    assert H in body_hashes(crlf)


def test_docs_by_golden_prefers_expected_docs_then_manifest():
    goldens = [{"id": "q1", "expected_docs": [{"orig_path": "a.md", "sha256": "s1"}]},
               {"id": "q2", "expected_paths": ["wiki-en/b.md", "wiki-en/gone.md"]}]
    assert docs_by_golden(goldens, {"wiki-en/b.md": "s2"}) == {
        "q1": [{"orig_path": "a.md", "sha256": "s1"}],
        "q2": [{"orig_path": "wiki-en/b.md", "sha256": "s2"},
               {"orig_path": "wiki-en/gone.md", "sha256": None}]}


def test_resolve_b_locates_by_basename_and_verifies_fingerprint():
    files = {"b.md": f"---\ntags: [x]\n---\n# B\n\n{BODY}\n"}
    docs = {"q2": [{"orig_path": "wiki-en/b.md", "sha256": H}]}
    assert resolve_b(docs, files.get) == {"q2": {"expected_paths": ["b.md"], "missing": []}}


def test_resolve_b_reports_missing_on_404_and_on_hash_mismatch():
    files = {"b.md": f"# B\n\n{BODY}\n", "c.md": "# C\n\n别的内容\n"}
    docs = {"q": [{"orig_path": "wiki-en/b.md", "sha256": "0" * 64},                # 指纹对不上
                  {"orig_path": "wiki-en/c.md", "sha256": hashlib.sha256("别的内容".encode()).hexdigest()},
                  {"orig_path": "wiki-en/d.md", "sha256": H}]}                     # 库里没有
    out = resolve_b(docs, files.get)
    assert out["q"]["expected_paths"] == ["c.md"]
    assert out["q"]["missing"] == ["wiki-en/b.md", "wiki-en/d.md"]
    assert missing_docs(out) == [("q", "wiki-en/b.md"), ("q", "wiki-en/d.md")]


def test_reader_swallows_only_404():
    class Fake:
        def __init__(self, code):
            self.code = code

        def call(self, tool, **kw):
            if self.code:
                raise KbClientError("x", code=self.code)
            return {"content": "hello"}

    assert reader(Fake(None))("a.md") == "hello"
    assert reader(Fake(404))("a.md") is None
    with pytest.raises(KbClientError):
        reader(Fake(403))("a.md")


class _PagedFake:
    """kb_read 的假服务：整读只给前 5 个字符并标 truncated；按行读超过 12 字节也标 truncated
    （产品端的 READ_CAP 是 512KB，这里把上限缩小以便测试）。"""

    def __init__(self, lines):
        self.lines, self.calls = lines, []

    def call(self, tool, **kw):
        assert tool == "kb_read"
        self.calls.append(kw)
        if "offset" not in kw and "limit" not in kw:
            return {"content": "".join(self.lines)[:5], "truncated": True}
        off, lim = kw.get("offset", 1), kw.get("limit")
        chunk = "".join(self.lines[off - 1: off - 1 + lim])
        return {"content": chunk, "truncated": len(chunk) > 12, "total_lines": len(self.lines)}


def test_reader_pages_through_a_file_that_is_truncated_on_full_read():
    """超过单次读取上限的文件，整读只拿到前半截——指纹会对不上、行数会偏少。要按行分段读全。"""
    lines = [f"第{i}行\n" for i in range(20)]
    fake = _PagedFake(lines)
    assert reader(fake)("big.md") == "".join(lines)
    assert fake.calls[0] == {"path": "big.md"} and all("offset" in c for c in fake.calls[1:])
