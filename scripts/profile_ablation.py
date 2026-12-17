# -*- coding: utf-8 -*-
"""检索画像消融：同一 query 集、同一 limit/doc_quota/过滤条件，逐档跑不同画像。

画像按 ADR 2026-12-11-01 决策 1 是**服务端配置**，所以每档通过
`KB_RETRIEVAL_PROFILE` 切换——测的正是「改配置后成员拿到什么」，不给工具面加参数。

hybrid 档**严格**：词面索引没就绪就直接失败，不静默退化成纯向量（决策 9）——
否则这一档测出来的是「伪 hybrid」，结论不可用。

运行（仓库根，需部署实配 bge-m3 与 openGauss 评测库）：
  source tests/evals/.tmp/deploy-opengauss.env
  .venv/Scripts/python.exe tests/evals/scripts/profile_ablation.py --dataset frames_small

判读纪律：确定性指标单轮即可（F10）；延迟含查询嵌入，两档同口径（每档开头清
嵌入缓存），只作量级参考，不与历史轮次横比。
"""
import argparse
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # tests/evals
sys.path.insert(0, _HERE)                    # scripts（复用 evaluate）

from kb_sandbox import MCP_KB, TMP_ROOT, SandboxKB  # noqa: E402  import 即设沙箱 env
from quota_ablation import evaluate, resolve_expectations  # noqa: E402

sys.path.insert(0, MCP_KB)


def _pct(values: list[float], q: float) -> float:
    """最近秩分位（样本少，不插值）。"""
    if not values:
        return 0.0
    rank = max(1, min(len(values), int(round(q * len(values) + 0.5))))
    return sorted(values)[rank - 1]


def hybrid_blocker(sandbox) -> str | None:
    """hybrid 档的前置：引擎要有 bm25、索引要在、词典版本要对。任一不满足返回原因。"""
    import vecdb
    conn = sandbox._pg_connect()
    try:
        if not vecdb.bm25_available(conn):
            return "评测库引擎不提供 bm25 索引类型（需 openGauss 7.0.0+；pgvector 跑不了 hybrid 档）"
        if not vecdb.bm25_index_ready(conn):
            return ("词面索引未就绪（不存在、或词典版本与建索引时不一致）——"
                    "先跑 python mcp/kb/bm25_index.py 补建，再跑消融")
    finally:
        conn.close()
    return None


def run_profile(server, goldens, expected_of, profile: str, limit: int,
                doc_quota: int | None) -> dict:
    """一档跑完，返回 {指标均值, 延迟分位, 逐题明细}。"""
    os.environ["KB_RETRIEVAL_PROFILE"] = profile
    server._EMBED_CACHE.clear()   # 两档同口径：都从冷缓存起跑
    per, lat, channels = [], [], {}
    for g in goldens:
        t0 = time.perf_counter()
        res = json.loads(server.kb_search(g["input"], limit=limit, doc_quota=doc_quota,
                                          include_stats=True))
        lat.append((time.perf_counter() - t0) * 1000)
        m = evaluate(res["hits"], expected_of[g["id"]], k=limit)
        m["backfill"] = res["quota_stats"]["backfill"]
        for name, n in (res.get("channel_hits") or {}).items():
            channels[name] = channels.get(name, 0) + n
        per.append({"id": g["id"], **m})
    n = len(per)
    return {
        "profile": profile,
        "DocRecall": sum(p["DocRecall"] for p in per) / n,
        "HitRate": sum(p["RetrievalHitRate"] for p in per) / n,
        "MRR": sum(p["RetrievalMRR"] for p in per) / n,
        "latency_p50_ms": _pct(lat, 0.5),
        "latency_p95_ms": _pct(lat, 0.95),
        "channel_hits": channels,
        "detail": per,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="frames_small",
                    help="库与语料（决定沙箱 schema）")
    ap.add_argument("--goldens", default=None,
                    help="题集文件名（不含 .json）；缺省同 --dataset。"
                         "字面型子集用 --goldens literal_frames_small，库仍复用 --dataset 的")
    ap.add_argument("--profiles", default="vector,hybrid")
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--doc-quota", default="1",
                    help="文档级配额；none=无配额（候选分布变了，旧结论不可沿用，见任务 6.5）")
    args = ap.parse_args()
    doc_quota = None if args.doc_quota.lower() in ("none", "null", "∞") else int(args.doc_quota)
    profiles = [p.strip() for p in args.profiles.split(",") if p.strip()]

    sandbox = SandboxKB(args.dataset, embedding="real")
    sandbox.build()   # 幂等：库在且无积压即跳过

    data_dir = os.path.join(_HERE, "..", "datasets")
    goldens_name = args.goldens or args.dataset
    with open(os.path.join(data_dir, f"{goldens_name}.json"), encoding="utf-8") as f:
        goldens = json.load(f)
    resolved_p = os.path.join(os.path.dirname(sandbox.state), "resolved.json")
    if goldens_name == args.dataset:
        expected_of = resolve_expectations(goldens, resolved_p)
    else:
        # 另给的题集（如字面型子集）里 expected_paths 本来就是库内路径——它是从库的
        # chunks 直接造出来的，不需要 C 轮的 orig_path→库内路径解析
        expected_of = {g["id"]: g["expected_paths"] for g in goldens}

    if "hybrid" in profiles:
        why = hybrid_blocker(sandbox)
        if why:
            # strict：判不了就不测，绝不静默退化成一档向量冒充 hybrid
            print(f"✖ hybrid 档不可跑：{why}", file=sys.stderr)
            return 2

    import server   # 惰性 import——env 先行纪律

    results = []
    for profile in profiles:
        r = run_profile(server, goldens, expected_of, profile, args.limit, doc_quota)
        results.append(r)
        print(f"{profile:<8} DocRecall@{args.limit}={r['DocRecall']:.3f} "
              f"HitRate={r['HitRate']:.3f} MRR={r['MRR']:.3f} "
              f"p50={r['latency_p50_ms']:.0f}ms p95={r['latency_p95_ms']:.0f}ms "
              f"通道={r['channel_hits']}")

    out_p = os.path.join(TMP_ROOT, f"{args.dataset}_{goldens_name}_profile_ablation.json")
    with open(out_p, "w", encoding="utf-8") as f:
        json.dump({"dataset": args.dataset, "goldens": goldens_name, "limit": args.limit,
                   "doc_quota": doc_quota, "results": results}, f, ensure_ascii=False, indent=1)
    print(f"明细落 {out_p}（不入库）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
