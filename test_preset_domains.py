# -*- coding: utf-8 -*-
"""管理员预设域结构确定性评测（U5，无 LLM 裁判）。

沙箱预建两个业务域（各带 AGENTS.md 规则文件）后验证域规则机制的确定性面：
- 流水线零特判：AGENTS.md 以 original 类型进向量库；带 frontmatter 标签时
  与普通原件同规入 file_tags（read_tags 只读 original 类型，入表反证判定）；
- 发现通道：kb_glob 裸名一次枚举全部域规则（巡检预设清单的锚点）；
- 保护面：member 写 AGENTS.md 403、读照常（管理员专有、成员只读）；
- 软约束基线（有意行为，钉成可复现证据）：成员不经剧本直写普通文件照常
  落盘、无报错——违例不拦截是既定决策，本断言供将来评估是否升级拦截面时对照。

域 index.md 的规则文件摘要条目属判断力产物（index 生成走 kb-ingest 会话），
不在确定性面——由入库侧评测（轨迹断言 / frames_small 回归）覆盖。

运行（仓库根，需评测库；装载本地评测环境后）：
  .venv/Scripts/python.exe -m pytest tests/evals/test_preset_domains.py -v
断言语义与嵌入质量无关，默认词袋哈希离线跑；KB_EVAL_EMBEDDING=real 可切实嵌。
"""

import json
import os
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, "scripts"))
from kb_sandbox import MCP_KB, SandboxKB  # noqa: E402  import 即设沙箱 env（先于任何 kb 模块）

SANDBOX = SandboxKB("preset_domains", embedding=os.environ.get("KB_EVAL_EMBEDDING", "placeholder"))

FINANCE_RULE = """# 财务域使用规则

## 使用指引

- 术语口径：金额一律注明币种；

## 写入规范

- 报销类文件放本域根目录，文件名带年份前缀（如 2026-xxx.md）。
"""

LEGAL_RULE = """---
title: 法务域使用规则
tags: [域规则]
---
# 法务域使用规则

## 使用指引

- 引用合同条款须给条款号；

## 写入规范

- 合同类文件放本域根目录。
"""


def _materialize():
    """预建两域：各一份 AGENTS.md（法务那份带头部标签，验证 original 待遇连
    标签摄取也同规）+ 一份普通知识文件。"""
    def w(rel: str, text: str):
        full = os.path.join(SANDBOX.knowledge, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    w("财务/AGENTS.md", FINANCE_RULE)
    w("财务/2026-差旅报销标准.md", "# 差旅报销标准\n经济舱实报实销。\n")
    w("法务/AGENTS.md", LEGAL_RULE)
    w("法务/劳动合同模板说明.md", "# 劳动合同模板说明\n试用期条款见第 3 条。\n")


_materialize()
SANDBOX.build()
sys.path.insert(0, MCP_KB)
import server  # noqa: E402  惰性不可行（模块级要用）；env 已由 SandboxKB 先行


def _db_rows(sql: str, params=()) -> list:
    conn = SANDBOX._pg_connect()
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        return cur.fetchall()
    finally:
        conn.close()


def test_rule_file_original_in_vector():
    """规则文件零特判进向量库：两域 AGENTS.md 的 chunk 类型都是 original。"""
    rows = _db_rows("SELECT DISTINCT path, type FROM chunks "
                    "WHERE path IN (%s, %s)", ("财务/AGENTS.md", "法务/AGENTS.md"))
    by_path = dict(rows)
    assert set(by_path) == {"财务/AGENTS.md", "法务/AGENTS.md"}
    assert set(by_path.values()) == {"original"}


def test_rule_file_tags_ingested_like_original():
    """original 待遇连标签摄取也同规：带头部 tags 的规则文件与普通原件一样进
    file_tags（read_tags 只读 original 类型，入表即类型判定反证）。"""
    rows = _db_rows("SELECT tag FROM file_tags WHERE path = %s", ("法务/AGENTS.md",))
    assert {r[0] for r in rows} == {"域规则"}
    # 无标签的规则文件不产生行（不误造标签）
    assert not _db_rows("SELECT 1 FROM file_tags WHERE path = %s", ("财务/AGENTS.md",))


def test_glob_enumerates_all_domain_rules():
    """发现通道与巡检锚点：kb_glob 裸名一次枚举全部域规则文件。"""
    out = json.loads(server.kb_glob("AGENTS.md"))
    assert {f["path"] for f in out["files"]} == {"财务/AGENTS.md", "法务/AGENTS.md"}
    assert out["total_matches"] == 2


def test_rule_file_member_read_ok_write_forbidden():
    """保护面：成员读规则照常（先读后行纪律可达），写改被按名门禁 403。"""
    import auth
    with auth.subject("alice", "member"):
        out = json.loads(server.kb_read("财务/AGENTS.md"))
        assert "写入规范" in out["content"]
        denied = json.loads(server.kb_write("财务/AGENTS.md", "成员改的规则\n", "absent"))
    assert denied["error"]["code"] == 403
    assert "域规则" in denied["error"]["message"]


def test_member_plain_write_lands_silently():
    """软约束基线（有意行为记录）：成员不经剧本直写普通文件照常落盘、无报错
    ——违例不拦截是既定决策（ADR 2026-11-18-01 决策 4），此处钉成可复现证据。"""
    import auth
    with auth.subject("alice", "member"):
        out = json.loads(server.kb_write("财务/未读规则直写.md",
                                         "# 未读规则直写\n落位不合规范。\n", "absent"))
    assert out.get("status") == "written"
    assert os.path.exists(os.path.join(SANDBOX.knowledge, "财务", "未读规则直写.md"))
