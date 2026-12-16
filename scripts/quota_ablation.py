# -*- coding: utf-8 -*-
"""kb_search 文档级配额消融：frames_small 上 quota∈{None,1,2,3} 确定性对照。

每档跑全部 golden（C 轮 resolved 期望路径口径，与调研实测 0.690 同源），
输出 DocRecall@8（选档主指标）+ HitRate@8/MRR@8（反指标：同文档互补 chunk
被裁掉的代价）+ 回填率/命中不足率（窗口与小语料效应）。确定性指标无方差
带（F10 纪律），单轮即可判读。

运行（仓库根，需部署实配 bge-m3）：
  .venv/Scripts/python.exe tests/evals/scripts/quota_ablation.py [--quotas None,1,2,3]
判读护栏（见 docs/plans/2026-10-21-001）：档间 DocRecall 差 <0.05 且 HitRate
下降时取小 quota（平局取简）；选定后在 crud_rag 沙箱跑同口径确认。
"""
import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))  # tests/evals

from deepeval.test_case import LLMTestCase  # noqa: E402  无 env 依赖，顶层导入安全
from kb_sandbox import MCP_KB, TMP_ROOT, SandboxKB  # noqa: E402  import 即设沙箱 env（先于 server import）
from metrics import DocRecall, RetrievalHitRate, RetrievalMRR  # noqa: E402

sys.path.insert(0, MCP_KB)


def evaluate(hits: list[dict], expected: list[str], k: int = 8):
    """直接量指标值（不经 deepeval 断言层）。"""
    meta = {"expected_paths": expected, "hit_paths": [h["path"] for h in hits]}
    case = LLMTestCase(input="q", actual_output="a", additional_metadata=meta)
    out = {}
    for m in (DocRecall(k=k), RetrievalHitRate(k=k), RetrievalMRR(k=k)):
        m.measure(case)
        out[type(m).__name__] = m.score
    return out


def resolve_expectations(goldens: list[dict], resolved_p: str) -> dict[str, list[str]]:
    """装载 resolved.json（存在时）并校验可落实性，返回 {golden_id: expected_paths}。

    resolved 条目的 missing 非空、或题 id 不在 resolved 中（文件存在时），
    都意味着期望口径无法落实——逐题打印 id 与缺失 orig_paths 后 SystemExit(1)，
    不静默回落 golden 原值：消融结论宁可红灯带原因，不可绿灯带假设。
    """
    if not os.path.exists(resolved_p):
        return {g["id"]: g["expected_paths"] for g in goldens}  # B 轮态：无 resolve 产物
    with open(resolved_p, encoding="utf-8") as f:
        resolved = json.load(f)
    problems = []
    for g in goldens:
        entry = resolved.get(g["id"])
        if entry is None:
            problems.append(f"  {g['id']}: 不在 resolved.json 中")
        elif entry.get("missing"):
            problems.append(f"  {g['id']}: missing={entry['missing']}")
    if problems:
        print(f"✖ resolved.json 有无法落实的期望路径（涉及 {len(problems)}/{len(goldens)} 题），"
              "中止消融——不回落 golden 口径：")
        print("\n".join(problems))
        print("（丢失即 ingest 未保留原文或内容被改写，见 resolve_expected_paths.py 输出；"
              "先重建 resolved.json 再消融）")
        raise SystemExit(1)
    return {g["id"]: resolved[g["id"]]["expected_paths"] for g in goldens}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="frames_small")
    ap.add_argument("--quotas", default="None,1,2,3",
                    help="逗号分隔；None=无配额基线档")
    ap.add_argument("--limit", type=int, default=8)
    args = ap.parse_args()
    quotas = [None if q.strip() in ("None", "none", "∞") else int(q)
              for q in args.quotas.split(",")]

    sandbox = SandboxKB(args.dataset, embedding="real")
    sandbox.build()  # 幂等：库在且无积压即跳过
    import server  # 惰性 import——env 先行纪律（绕过 SandboxKB.search，直调全参形态）

    data_dir = os.path.join(_HERE, "..", "datasets")
    with open(os.path.join(data_dir, f"{args.dataset}.json"), encoding="utf-8") as f:
        goldens = json.load(f)
    # C 轮 resolved 口径（存在则优先——与调研 0.690 基线同源）；B 轮态回落 golden 原值。
    # 路径与 resolve_expected_paths.py 及 e2e 消费者同约定：.tmp/<dataset>/resolved.json
    resolved_p = os.path.join(os.path.dirname(sandbox.state), "resolved.json")
    expected_of = resolve_expectations(goldens, resolved_p)

    detail, n = {}, len(goldens)
    for q in quotas:
        per = []
        for g in goldens:
            res = json.loads(server.kb_search(g["input"], limit=args.limit, doc_quota=q,
                                              include_stats=True))
            m = evaluate(res["hits"], expected_of[g["id"]], k=args.limit)
            m["backfill"] = res["quota_stats"]["backfill"]
            m["window_exhausted"] = res["quota_stats"]["window_exhausted"]
            per.append({"id": g["id"], **m})
        detail[str(q)] = per
        mean = lambda key: sum(p[key] for p in per) / n  # noqa: E731
        print(f"quota={q}: DocRecall={mean('DocRecall'):.3f} "
              f"HitRate={mean('RetrievalHitRate'):.3f} MRR={mean('RetrievalMRR'):.3f} "
              f"backfill率={sum(1 for p in per if p['backfill']) / n:.2f} "
              f"窗口耗尽率={sum(1 for p in per if p['window_exhausted']) / n:.2f}")

    out_p = os.path.join(TMP_ROOT, f"{args.dataset}_quota_ablation.json")
    with open(out_p, "w", encoding="utf-8") as f:
        json.dump({"dataset": args.dataset, "limit": args.limit, "detail": detail}, f,
                  ensure_ascii=False, indent=1)
    print(f"明细落 {out_p}（不入库）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
