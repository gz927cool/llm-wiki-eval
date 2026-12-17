# -*- coding: utf-8 -*-
"""切块策略 A/B 评测：同一语料、同一题集、每臂一个沙箱 schema。

对每个策略臂：
- 以该臂为环境变量 KB_CHUNK_STRATEGY 建沙箱 schema（名 = 数据集 + 策略名），
  使各臂并存、可反复对比、测完可整体丢弃；
- 按题型分层选题、直调 kb_search 出确定性指标（题数由 --probe-size 定，缺省 20；
  题集题数不足时全用），结果文件名含
  策略名——评测缓存的指纹不含切块策略，所以各臂结果绝不复用同一文件；
- 落盘该臂的通用结构统计（块数、平均/最大块长、带标题块占比）、
  建库耗时与嵌入调用次数（语义臂逐句调嵌入接口的预算依据）；
- 渲染一份汇总：每臂三指标 + 相对对照臂（缺省 line800）的差 + 判读（复用现有
  噪声带：差小于带宽标注「噪声区不可判」，不出优劣结论）。

运行（仓库根，需部署实配 bge-m3 与评测库；Chonkie 系策略需先装 chonkie==1.7.0）：
  source tests/evals/.tmp/deploy-opengauss.env
  .venv/Scripts/python.exe tests/evals/scripts/chunk_strategy_ablation.py \
      --dataset frames_small --strategies line800,line300,ch_recursive

产物在 tests/evals/.tmp/chunk_ablation/（不入库）：
  <dataset>.<strategy>.json       每臂明细（结构统计 + 探针指标 + 逐题）
  <dataset>.<strategy>.chunks.jsonl 每臂分块结果（每行一块：定位字段 + 精确正文）
  <dataset>.summary.md            汇总
脚本不写 baselines/probe_<dataset>.json，也不读 tests/evals/.tmp/e2e/ 的缓存——
评测缓存指纹不含切块策略，所有结果文件按策略名隔离，绝不共用。
已有各臂 schema 时可用 --dump-only 只重新导出分块结果（不重建、不跑探针）。
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
MCP_KB = os.path.join(REPO, "mcp", "kb")
sys.path.insert(0, EVALS)
sys.path.insert(0, _HERE)

from kb_sandbox import TMP_ROOT  # noqa: E402

OUT_DIR = os.path.join(TMP_ROOT, "chunk_ablation")
_DISPLAY_METRICS = ("HitRate@8", "MRR@8", "DocRecall@8")
_METRIC_BAND_KEYS = {
    "HitRate@8": "RetrievalHitRate@8",
    "MRR@8": "RetrievalMRR@8",
    "DocRecall@8": "DocRecall@8",
}


def schema_for(dataset: str, strategy: str) -> str:
    """各臂沙箱 schema：数据集 + 策略名，清洗为合法 SQL 标识符（≤63 字节）。"""
    raw = f"{dataset}_{strategy}"
    clean = re.sub(r"[^A-Za-z0-9_]", "_", raw)
    if not clean or not (clean[0].isalpha() or clean[0] == "_"):
        clean = "kb_" + clean
    if len(clean) > 60:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
        clean = clean[:51] + "_" + digest
    return clean


def arm_result_name(dataset: str, strategy: str) -> str:
    """每臂结果文件名——含切块策略名，绝不与别臂共用。"""
    return f"{dataset}.{strategy}.json"


def chunk_dump_name(dataset: str, strategy: str) -> str:
    """每臂分块结果 JSONL 文件名（按策略隔离）。"""
    return f"{dataset}.{strategy}.chunks.jsonl"


def render_chunk_jsonl(dataset: str, strategy: str, chunks: list[dict]) -> str:
    """把某策略臂的 chunk 行渲染成 JSONL：每行一个块，保留精确定位与正文。"""
    ordered = sorted(
        chunks,
        key=lambda c: (c.get("path") or "", c.get("line_start") or 0,
                       c.get("line_end") or 0))
    lines = []
    for i, c in enumerate(ordered, 1):
        text = c.get("text") or ""
        rec = {
            "dataset": dataset,
            "strategy": strategy,
            "seq": i,
            "path": c.get("path", ""),
            "heading": c.get("heading", ""),
            "line_start": c.get("line_start", 0),
            "line_end": c.get("line_end", 0),
            "chars": len(text),
            "text": text,
        }
        lines.append(json.dumps(rec, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")


def structure_stats(chunks: list[dict]) -> dict:
    """通用结构统计：块数、平均/最大块长、带标题块占比。"""
    n = len(chunks)
    lengths = [len(c.get("text") or "") for c in chunks]
    heading_n = sum(
        1 for c in chunks
        if c.get("heading") and c.get("heading") != c.get("path"))
    return {
        "chunks": n,
        "avg_chars": round(sum(lengths) / n, 1) if n else 0.0,
        "max_chars": max(lengths) if lengths else 0,
        "heading_share": round(heading_n / n, 3) if n else 0.0,
    }


def judge_arm(dataset: str, arm_metrics: dict, control_metrics: dict,
              bands: dict) -> list[dict]:
    """逐指标相对对照臂判读：复用现有噪声带判据，差为 臂 - 对照（带符号）。

    另按设计保留 DocRecall 差 ≥ 0.05 为有效差异的门槛：带判为 decisive 但
    绝对差仍小于 0.05 时也标注「噪声区不可判」。"""
    from compare_runs import judge  # noqa: PLC0415  纯 stdlib
    control_band = {bk: control_metrics[d] for d, bk in _METRIC_BAND_KEYS.items()
                    if d in control_metrics}
    arm_band = {bk: arm_metrics[d] for d, bk in _METRIC_BAND_KEYS.items()
                if d in arm_metrics}
    raw = judge(dataset, control_band, arm_band, bands)
    by_band = {_METRIC_BAND_KEYS[d]: d for d in arm_metrics
               if d in _METRIC_BAND_KEYS}
    out = []
    for r in raw:
        display = by_band.get(r["metric"], r["metric"])
        if display not in arm_metrics or display not in control_metrics:
            continue
        diff = arm_metrics[display] - control_metrics[display]
        abs_diff = abs(diff)
        verdict, text = r["verdict"], r["text"]
        if verdict == "decisive" and display == "DocRecall@8" and abs_diff < 0.05:
            verdict = "noise"
            text = f"噪声区不可判（差 {abs_diff:.3f} < 有效差异阈值 0.05）"
        elif verdict == "noise":
            text = f"噪声区不可判（差 {abs_diff:.3f} < 带宽 {r['band']}）"
        elif verdict == "no_band":
            text = "无噪声带记录，不可自动判"
        elif verdict == "decisive":
            direction = "本臂优于对照" if diff > 0 else "对照优于本臂"
            text = f"差 {diff:+.3f} ≥ 带宽 {r['band']}：{direction}"
        out.append({
            "metric": display,
            "arm": arm_metrics[display],
            "control": control_metrics[display],
            "diff": diff,
            "band": r["band"],
            "verdict": verdict,
            "text": text,
        })
    order = {m: i for i, m in enumerate(_DISPLAY_METRICS)}
    out.sort(key=lambda r: order.get(r["metric"], 99))
    return out


def render_summary(dataset: str, arms: dict[str, dict], control: str,
                   bands: dict) -> str:
    """纯函数汇总渲染：结构统计表 + 探针指标表（每臂三指标、差值、判读）。"""
    lines = [
        f"# 切块策略 A/B 汇总（{dataset}，对照臂 {control}）",
        "",
        "## 结构统计",
        "",
        "| 策略 | 块数 | 平均块长 | 最大块长 | 带标题块占比 |"
        " 建库秒 | 嵌入请求 | 嵌入请求/文件 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, arm in arms.items():
        s = arm.get("structure", {})
        req = arm.get("embed_requests", 0)
        files = arm.get("files") or 0
        per_file = req / files if files else 0.0
        lines.append(
            f"| {name} | {s.get('chunks', 0)} | {s.get('avg_chars', 0):.1f} |"
            f" {s.get('max_chars', 0)} | {s.get('heading_share', 0):.2f} |"
            f" {arm.get('build_seconds', 0.0):.1f} |"
            f" {req} | {per_file:.1f} |")
    control_metrics = arms.get(control, {}).get("metrics", {})
    lines += [
        "",
        "## 探针指标（limit=8，差 = 本臂 - 对照）",
        "",
        "| 策略 | HitRate@8 | Δ | MRR@8 | Δ | DocRecall@8 | Δ | 判读 |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for name, arm in arms.items():
        m = arm.get("metrics", {})
        if name == control:
            lines.append(
                f"| {name} | {m.get('HitRate@8', 0):.3f} | 0.000 |"
                f" {m.get('MRR@8', 0):.3f} | 0.000 |"
                f" {m.get('DocRecall@8', 0):.3f} | 0.000 | 对照臂 |")
            continue
        rows = judge_arm(dataset, m, control_metrics, bands)
        by = {r["metric"]: r for r in rows}
        verdict_text = "；".join(
            f"{k}：{by[k]['text']}" for k in _DISPLAY_METRICS if k in by)
        if not verdict_text:
            verdict_text = "无共同指标，不可自动判"
        lines.append(
            f"| {name} | {m.get('HitRate@8', 0):.3f} |"
            f" {by.get('HitRate@8', {}).get('diff', 0):+.3f} |"
            f" {m.get('MRR@8', 0):.3f} |"
            f" {by.get('MRR@8', {}).get('diff', 0):+.3f} |"
            f" {m.get('DocRecall@8', 0):.3f} |"
            f" {by.get('DocRecall@8', {}).get('diff', 0):+.3f} |"
            f" {verdict_text} |")
    return "\n".join(lines) + "\n"


# ---------- 运行侧（建库与探针；手动跑，不进纯函数单测） ----------

_WRAPPER = r"""
import json, os, sys
sys.path.insert(0, os.environ["KB_MCP_KB"])
stats = {"embed_requests": 0, "embed_texts": 0}
try:
    import embedding, kbenv, rebuild_vectors
    orig_post = embedding._post_embeddings
    def counted_post(*a, **k):
        stats["embed_requests"] += 1
        return orig_post(*a, **k)
    embedding._post_embeddings = counted_post
    orig_embed = embedding.embed_texts
    def counted_embed(texts, cfg=None, **kw):
        stats["embed_texts"] += len(texts)
        return orig_embed(texts, cfg, **kw)
    embedding.embed_texts = counted_embed
    ctx = kbenv.resolve_current()
    cfg, metas, texts, tag_rows = rebuild_vectors.collect(ctx)
    stats["chunks"] = len(metas)
    stats["files"] = len({m[1] for m in metas})
    rebuild_vectors.rebuild_resumable(metas, texts, cfg, tag_rows, ctx)
except BaseException as e:
    stats["error"] = f"{type(e).__name__}: {e}"
    raise
finally:
    with open(os.environ["KB_ARM_STATS_PATH"], "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=1)
"""


def _ensure_schema(sb) -> None:
    conn = sb._pg_connect()
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name=%s",
                    (sb.schema,))
        if cur.fetchone() is None:
            cur.execute(f"CREATE SCHEMA {sb.schema}")
    finally:
        conn.close()


def _build_arm(sb, strategy: str, stats_path: str) -> dict:
    """子进程按该臂策略全量建库，并统计建库耗时与嵌入调用次数。"""
    sys.path.insert(0, MCP_KB)
    import scan  # noqa: PLC0415
    for fn in (scan.REBUILD_STANDOFF_NAME, "rebuild-checkpoint.json"):
        p = os.path.join(sb.state, fn)
        if os.path.exists(p):
            os.remove(p)
    tree = scan.scan_tree(sb.knowledge)
    scan.save_snapshot(sb.snapshot,
                       {rel: {"size": v["size"], "mtime": v["mtime"]}
                        for rel, v in tree.items() if v["text"]})
    env = os.environ.copy()
    env["KB_CHUNK_STRATEGY"] = strategy
    env["KB_ARM_STATS_PATH"] = stats_path
    env["KB_MCP_KB"] = MCP_KB
    t0 = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", _WRAPPER], capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env)
    elapsed = round(time.monotonic() - t0, 2)
    if proc.returncode != 0:
        raise RuntimeError(
            f"建库子进程失败（rc={proc.returncode}）：\n{proc.stdout[-1000:]}\n"
            f"{proc.stderr[-1500:]}")
    with open(stats_path, encoding="utf-8") as f:
        stats = json.load(f)
    stats["build_seconds"] = elapsed
    return stats


def _fetch_chunks(sb) -> list[dict]:
    conn = sb._pg_connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT path, heading, line_start, line_end, text FROM chunks "
                    "ORDER BY path, line_start, line_end, id")
        rows = cur.fetchall()
    finally:
        conn.close()
    return [{"path": r[0], "heading": r[1], "line_start": int(r[2]),
             "line_end": int(r[3]), "text": r[4] or ""} for r in rows]


def _probe(goldens, expected_of, ids, limit=8):
    from quota_ablation import evaluate  # noqa: PLC0415  deepeval 在函数内导入
    sys.path.insert(0, MCP_KB)
    import server  # noqa: PLC0415  env 先行
    from run_e2e import select_probe_goldens  # noqa: PLC0415
    server._EMBED_CACHE.clear()
    per = []
    for g in select_probe_goldens(goldens, ids):
        res = json.loads(server.kb_search(g["input"], limit=limit))
        m = evaluate(res["hits"], expected_of[g["id"]], k=limit)
        per.append({"id": g["id"], **m})
    n = len(per) or 1
    metrics = {
        "HitRate@8": sum(p["RetrievalHitRate"] for p in per) / n,
        "MRR@8": sum(p["RetrievalMRR"] for p in per) / n,
        "DocRecall@8": sum(p["DocRecall"] for p in per) / n,
    }
    return metrics, per


def _drop_schema(sb, schema: str) -> None:
    conn = sb._pg_connect()
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="frames_small")
    ap.add_argument("--strategies",
                    default="line800,line300,ch_recursive,ch_semantic,"
                            "ch_table_recursive,ch_table_semantic")
    ap.add_argument("--control", default="line800")
    ap.add_argument("--probe-size", type=int, default=20,
                    help="每臂测多少道题（按题型分层抽取；大于题集题数时全用）")
    ap.add_argument("--drop-schemas", action="store_true",
                    help="汇总后丢弃各臂沙箱 schema（默认保留，供反复对比）")
    ap.add_argument("--dump-only", action="store_true",
                    help="不重建、不跑探针，只把已有各臂 schema 里的分块结果导出成 JSONL")
    args = ap.parse_args()

    from compare_runs import load_bands, DEFAULT_BANDS  # noqa: PLC0415
    from fingerprints import dataset_fp, corpus_fp, embedding_model_id  # noqa: PLC0415
    from kb_sandbox import SandboxKB  # noqa: PLC0415
    from run_e2e import load_goldens, stratified_probe_ids  # noqa: PLC0415
    sys.path.insert(0, MCP_KB)
    import chunking  # noqa: PLC0415

    strategies = [s.strip() for s in args.strategies.split(",") if s.strip()]
    for s in strategies:
        if s not in chunking.STRATEGIES:
            print(f"✖ 未知切块策略 {s}，可用：{'、'.join(sorted(chunking.STRATEGIES))}",
                  file=sys.stderr)
            return 2
    if args.control not in strategies:
        strategies.insert(0, args.control)
    os.makedirs(OUT_DIR, exist_ok=True)

    if args.dump_only:
        for strategy in strategies:
            schema = schema_for(args.dataset, strategy)
            os.environ["KB_CHUNK_STRATEGY"] = strategy
            sb = SandboxKB(args.dataset, embedding="real", schema=schema)
            try:
                chunks = _fetch_chunks(sb)
            except Exception as e:
                print(f"✖ 读取 schema {schema} 的分块失败（先跑一次 A/B 建库）："
                      f"{type(e).__name__}: {e}", file=sys.stderr)
                return 1
            dump_p = os.path.join(OUT_DIR, chunk_dump_name(args.dataset, strategy))
            with open(dump_p, "w", encoding="utf-8") as f:
                f.write(render_chunk_jsonl(args.dataset, strategy, chunks))
            print(f"[{strategy}] {len(chunks)} 块 → {dump_p}")
        return 0

    goldens = load_goldens(args.dataset)
    ids = stratified_probe_ids(goldens, total=max(1, args.probe_size))
    saved_env = os.environ.get("KB_CHUNK_STRATEGY")
    arms, schemas, last_sb = {}, [], None
    try:
        for strategy in strategies:
            schema = schema_for(args.dataset, strategy)
            os.environ["KB_CHUNK_STRATEGY"] = strategy
            sb = SandboxKB(args.dataset, embedding="real", schema=schema)
            last_sb = sb
            if sb.corpus_files() == 0:
                print(f"✖ 沙箱语料为空：{sb.knowledge}（先跑物化脚本）", file=sys.stderr)
                return 1
            print(f"[{strategy}] 建库 → schema {schema}", flush=True)
            _ensure_schema(sb)
            stats_path = os.path.join(OUT_DIR, f".stats.{args.dataset}.{strategy}.json")
            try:
                build = _build_arm(sb, strategy, stats_path)
            finally:
                if os.path.exists(stats_path):
                    os.remove(stats_path)
            resolved_p = os.path.join(os.path.dirname(sb.state), "resolved.json")
            from quota_ablation import resolve_expectations  # noqa: PLC0415
            expected_of = resolve_expectations(goldens, resolved_p)
            metrics, per = _probe(goldens, expected_of, ids)
            chunks = _fetch_chunks(sb)
            structure = structure_stats(chunks)
            dump_p = os.path.join(OUT_DIR, chunk_dump_name(args.dataset, strategy))
            with open(dump_p, "w", encoding="utf-8") as f:
                f.write(render_chunk_jsonl(args.dataset, strategy, chunks))
            result = {
                "dataset": args.dataset,
                "strategy": strategy,
                "schema": schema,
                "probe_ids": ids,
                "metrics": metrics,
                "structure": structure,
                "build_seconds": build.get("build_seconds", 0.0),
                "embed_requests": build.get("embed_requests", 0),
                "embed_texts": build.get("embed_texts", 0),
                "files": build.get("files", 0),
                "per_question": per,
                "date": time.strftime("%Y-%m-%d"),
                "dataset_fp": dataset_fp(
                    os.path.join(EVALS, "datasets", f"{args.dataset}.json")),
                "corpus_fp": corpus_fp(os.path.join(EVALS, ".tmp", args.dataset),
                                       goldens),
                "embedding_model": embedding_model_id(sb.emb_config),
            }
            arms[strategy] = result
            schemas.append(schema)
            out_p = os.path.join(OUT_DIR, arm_result_name(args.dataset, strategy))
            with open(out_p, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=1)
            print(f"[{strategy}] 完成：DocRecall@8={metrics['DocRecall@8']:.3f} "
                  f"块数={structure['chunks']} 嵌入请求={result['embed_requests']} "
                  f"→ {out_p}（分块 JSONL → {dump_p}）", flush=True)
    finally:
        if saved_env is None:
            os.environ.pop("KB_CHUNK_STRATEGY", None)
        else:
            os.environ["KB_CHUNK_STRATEGY"] = saved_env

    bands = load_bands(DEFAULT_BANDS)
    summary = render_summary(args.dataset, arms, args.control, bands)
    summary_p = os.path.join(OUT_DIR, f"{args.dataset}.summary.md")
    with open(summary_p, "w", encoding="utf-8") as f:
        f.write(summary)
    print(summary)
    print(f"汇总 → {summary_p}")
    if args.drop_schemas and last_sb is not None:
        for schema in schemas:
            _drop_schema(last_sb, schema)
        print(f"已丢弃 schema：{', '.join(schemas)}")
    else:
        print(f"保留 schema（供反复对比；测完可删）：{', '.join(schemas)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
