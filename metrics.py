# -*- coding: utf-8 -*-
"""kb 检索评测指标。

确定性指标（无 LLM，纯程序计算，path 级）：
- RetrievalHitRate：top-k 检回路径与 golden 期望路径有交集即 1，否则 0；
- RetrievalMRR：首个命中的期望路径的倒数排名（未命中 0）；
- DocRecall：top-k 检回唯一路径对期望路径的覆盖比例（分母=全部期望路径，
  度量文档级召回——同文档 chunk 挤占槽位时 HitRate 虚高而 DocRecall 可分辨）。

数据约定：测试用例经 additional_metadata 传入
  {"expected_paths": [...], "hit_paths": [按相关度排序的检回路径]}。

LLM 裁判指标（内网 DeepSeek-V3，配置在 .deepeval/.deepeval）：
- ContextualRecallMetric：golden 证据（期望路径原文）被检回上下文覆盖的程度。
"""

import os

from deepeval.metrics import BaseMetric, ContextualRecallMetric, GEval
from deepeval.test_case import LLMTestCase, SingleTurnParams

DEFAULT_K = 8  # kb_search 默认 limit


class RetrievalHitRate(BaseMetric):
    def __init__(self, threshold: float = 0.5, k: int = DEFAULT_K, include_reason: bool = True):
        self.threshold = threshold
        self.k = k
        self.include_reason = include_reason

    def measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        meta = test_case.additional_metadata or {}
        expected = set(meta.get("expected_paths", []))
        hits = list(meta.get("hit_paths", []))[: self.k]
        hit = sorted(expected & set(hits))
        self.score = 1.0 if hit else 0.0
        self.success = self.score >= self.threshold
        if self.include_reason:
            rank = next((i + 1 for i, p in enumerate(hits) if p in expected), None)
            self.reason = (f"top-{self.k} 命中期望路径 {hit}（首个命中排名 {rank}）"
                           if hit else f"top-{self.k} 未命中任何期望路径；期望 {sorted(expected)}")

    async def a_measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        return self.measure(test_case, *_args)

    @property
    def __name__(self) -> str:
        return f"RetrievalHitRate@{self.k}"


class RetrievalMRR(BaseMetric):
    def __init__(self, threshold: float = 0.5, k: int = DEFAULT_K, include_reason: bool = True):
        self.threshold = threshold
        self.k = k
        self.include_reason = include_reason

    def measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        meta = test_case.additional_metadata or {}
        expected = set(meta.get("expected_paths", []))
        hits = list(meta.get("hit_paths", []))[: self.k]
        rank = next((i + 1 for i, p in enumerate(hits) if p in expected), None)
        self.score = 1.0 / rank if rank else 0.0
        self.success = self.score >= self.threshold
        if self.include_reason:
            self.reason = (f"首个命中排名 {rank} → 1/{rank}" if rank
                           else f"top-{self.k} 未命中；期望 {sorted(expected)}")

    async def a_measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        return self.measure(test_case, *_args)

    @property
    def __name__(self) -> str:
        return f"RetrievalMRR@{self.k}"


class DocRecall(BaseMetric):
    """文档级召回率（确定性，path 级）：top-k 检回的唯一路径覆盖期望路径的比例。

    分母=全部期望路径（HitRate 是任一交集二值——0.690 的文档召回在它眼里
    是 1.000，两者口径差异见 test_metrics.py）。hit_paths 口径与 HitRate/MRR
    一致：不做 type 过滤，index/wiki 命中路径同样计入（同文档多 chunk 的
    重复路径只算一次）。
    """

    def __init__(self, threshold: float = 0.5, k: int = DEFAULT_K, include_reason: bool = True):
        self.threshold = threshold
        self.k = k
        self.include_reason = include_reason

    def measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        meta = test_case.additional_metadata or {}
        expected = set(meta.get("expected_paths", []))
        hits = list(meta.get("hit_paths", []))[: self.k]
        hit = expected & set(hits)
        self.score = len(hit) / len(expected) if expected else 1.0
        self.success = self.score >= self.threshold
        if self.include_reason:
            miss = sorted(expected - hit)
            self.reason = (f"期望 {len(expected)} 文档命中 {len(hit)}（{sorted(hit)}）"
                           if hit else f"top-{self.k} 未命中任何期望路径；期望 {sorted(expected)}")
            if miss:
                self.reason += f"；缺失 {miss}"

    async def a_measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        return self.measure(test_case, *_args)

    @property
    def __name__(self) -> str:
        return f"DocRecall@{self.k}"


# 每用例指标清单（deepeval test run 逐用例断言）
KB_RETRIEVAL_METRICS = [
    RetrievalHitRate(k=DEFAULT_K),
    RetrievalMRR(k=DEFAULT_K),
    DocRecall(k=DEFAULT_K),
]
# 无裁判模式（KB_EVAL_SKIP_JUDGE=1）：只跑确定性指标——检索命中/排序的验证
# 不需要 LLM 裁判与密钥；离线/CI/迁移召回对照用。LLM 指标另行跑批。
# 条件追加而非事后切片：ContextualRecallMetric 实例化即建模型客户端（要密钥）
if os.environ.get("KB_EVAL_SKIP_JUDGE") != "1":
    KB_RETRIEVAL_METRICS.append(ContextualRecallMetric(threshold=0.5, include_reason=True))


# ---------- 端到端轮（headless claude 回答 + 引用）----------

class CitationRecall(BaseMetric):
    """golden 期望路径被回答引用覆盖的比例（确定性，path 级）。"""

    def __init__(self, threshold: float = 0.5, include_reason: bool = True):
        self.threshold = threshold
        self.include_reason = include_reason

    def measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        meta = test_case.additional_metadata or {}
        expected = set(meta.get("expected_paths", []))
        cited = {c["path"] for c in meta.get("citations", []) if c.get("path")}
        # 引用路径可能带 knowledge/ 前缀，期望路径是库内相对形——归一后比对
        norm = lambda p: p[len("knowledge/"):] if p.startswith("knowledge/") else p  # noqa: E731
        cited_norm = {norm(c) for c in cited}
        hit = expected & cited_norm
        self.score = len(hit) / len(expected) if expected else 1.0
        self.success = self.score >= self.threshold
        if self.include_reason:
            self.reason = (f"期望 {sorted(expected)}，引用命中 {sorted(hit)}"
                           if hit else f"引用 {sorted(cited_norm)} 未覆盖任何期望路径 {sorted(expected)}")

    async def a_measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        return self.measure(test_case, *_args)

    @property
    def __name__(self) -> str:
        return "CitationRecall"


class CitationValidity(BaseMetric):
    """引用锚点机械校验（确定性）：路径存在 + 行号范围合法 + 标题在文中出现。
    metadata 需带 knowledge_root（沙箱语料根）。"""

    def __init__(self, threshold: float = 0.5, include_reason: bool = True):
        self.threshold = threshold
        self.include_reason = include_reason

    def measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        meta = test_case.additional_metadata or {}
        root = meta.get("knowledge_root", "")
        citations = meta.get("citations", [])
        if not citations:
            self.score, self.success = 0.0, False
            if self.include_reason:
                self.reason = "回答未给出任何引用"
            return
        problems, ok = [], 0
        for c in citations:
            rel = c.get("path", "")
            rel = rel[len("knowledge/"):] if rel.startswith("knowledge/") else rel
            fp = os.path.join(root, *rel.split("/")) if root else rel
            if not os.path.exists(fp):
                problems.append(f"路径不存在: {c['path']}")
                continue
            try:
                with open(fp, encoding="utf-8") as f:
                    content = f.read()
            except OSError as e:
                problems.append(f"不可读 {c['path']}: {e}")
                continue
            n_lines = content.count("\n") + 1
            ls, le = c.get("line_start", 0), c.get("line_end", 0)
            if not (1 <= ls <= le <= n_lines):
                problems.append(f"行号越界 {c['path']}#L{ls}-L{le}（文件 {n_lines} 行）")
                continue
            head = c.get("heading", "")
            if head:
                # 标题路径是 "A > B" 连接形，文件里只有分级 markdown 标题——
                # 逐段校验（每段都须在文中）；单段形与整串匹配等价（CRUD 兼容）
                segs = [s.strip() for s in head.split(">") if s.strip()]
                absent = [s for s in segs if s not in content]
                if absent:
                    problems.append(f"标题不在文中: {c['path']}#{head[:40]}（缺 {' > '.join(absent)[:40]}）")
                    continue
            ok += 1
        self.score = ok / len(citations)
        self.success = self.score >= self.threshold
        if self.include_reason:
            self.reason = f"{ok}/{len(citations)} 条引用有效" + (f"；问题: {'; '.join(problems[:3])}" if problems else "")

    async def a_measure(self, test_case: LLMTestCase, *_args) -> None:  # noqa: ANN002
        return self.measure(test_case, *_args)

    @property
    def __name__(self) -> str:
        return "CitationValidity"


# 无裁判模式（KB_EVAL_SKIP_JUDGE=1）：端到端轮的 GEval 裁判同样不实例化
# （实例化即建模型客户端要密钥）；e2e 轮无裁判跑不了，只服务 A 轮确定性指标。
if os.environ.get("KB_EVAL_SKIP_JUDGE") != "1":
    AnswerCorrectness = GEval(
        name="AnswerCorrectness",
        criteria="判断 'actual output' 是否正确回答了 'input' 的问题，以 'expected output' 为参考答案——语义等价即可，不要求逐字一致。",
        evaluation_params=[SingleTurnParams.ACTUAL_OUTPUT, SingleTurnParams.EXPECTED_OUTPUT],
        threshold=0.5,
    )

    # 端到端轮每用例指标清单
    KB_E2E_METRICS = [CitationRecall(), CitationValidity(), AnswerCorrectness]
else:
    AnswerCorrectness = None
    KB_E2E_METRICS = []
