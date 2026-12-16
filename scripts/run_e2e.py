# -*- coding: utf-8 -*-
"""端到端评测 runner：headless claude 驱动 kb-retrieval 检索纪律，回收回答与引用。

每道 golden 题起一次 `claude -p` 会话：
- MCP 只挂沙箱 kb server（--strict-mcp-config，隔离部署库注册）；
- 工具白名单只读（Read/Grep/Glob + kb_search/kb_status），写工具禁用；
- cwd = 沙箱根目录（knowledge/ 相对可及），KB_* env 指向沙箱（插件钩子同源）；
- 回答末尾要求输出 [CITATIONS] 引用块，逐行 路径#标题#行号范围。

产物（JSONL，按 id 幂等缓存，可断点续跑）：tests/evals/.tmp/e2e/<指纹键控名>.jsonl
（文件名段含数据集/语料/剧本指纹与嵌入模型 id，见 fingerprints.py——指纹不同即
不同文件，旧缓存天然不复用；四个 deepeval 套件读同一键）
轮末另落一份时间戳留档副本到 .tmp/e2e/archive/（KTD5）：主缓存被复跑覆盖后
前一轮仍可对读；复跑按需发起（R6），组间差小于噪声带时的判读见 compare_runs.py
每行：{id, input, answer, citations: [{path, heading, line_start, line_end}],
       duration_s, tools: {工具名: 次数},   ← 效率轴观测量，stream-json 轨迹解析，不依赖自报
       session_log}   ← 会话锚（KTD9）：该题轨迹落盘的仓库相对路径，离线分析件
                        （wiki_consumption / recall_breakdown）按锚直取轨迹；
                        旧缓存记录无此字段，消费者显式跳过，不再依赖目录扫描猜映射

用法：
  python tests/evals/scripts/run_e2e.py --dataset crud_rag --limit 3   # 调试
  python tests/evals/scripts/run_e2e.py --dataset crud_rag --limit 20  # 试跑
  python tests/evals/scripts/run_e2e.py --dataset frames_small --tag c --force  # 复跑（R6：前轮已自动留档）
  python tests/evals/scripts/run_e2e.py --dataset frames_small --probe  # 探针（分钟级确定性回归，见 run_probe）
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
sys.path.insert(0, EVALS)
sys.path.insert(0, _HERE)
from fingerprints import (corpus_fp, dataset_fp, embedding_model_id,  # noqa: E402
                          results_path)  # 指纹键控缓存路径（单一构造点）
from kb_sandbox import MCP_KB, SandboxKB, _ENV_KEYS  # noqa: E402  env 键表与沙箱路径

REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
VENV_PY = os.path.join(REPO, ".venv", "Scripts", "python.exe")
KB_SERVER = os.path.join(REPO, "mcp", "kb", "server.py")
E2E_DIR = os.path.join(EVALS, ".tmp", "e2e")
ARCHIVE_DIR = os.path.join(E2E_DIR, "archive")  # 时间戳留档目录（KTD5），与规范缓存并存
SESSIONS_DIR = os.path.join(E2E_DIR, "sessions")  # 无头会话轨迹落盘（KTD9 会话锚的锚点，不入库）
SESSION_TIMEOUT = 420  # 单题会话超时（秒）

# 探针模式（U4）：基线记录入库 baselines/（KTD6），逐题明细落 .tmp/probe/（不入库）
PROBE_TARGET = 20  # KTD3：分层抽样约 20 题（含干扰项——题型混采天然带上多约束题）
PROBE_BASELINE_DIR = os.path.join(EVALS, "baselines")
PROBE_DETAIL_DIR = os.path.join(EVALS, ".tmp", "probe")

ALLOWED_TOOLS = ["Read", "Grep", "Glob", "mcp__kb__kb_search", "mcp__kb__kb_status"]
DISALLOWED_TOOLS = ["Write", "Edit", "NotebookEdit", "Bash", "WebFetch", "WebSearch", "Agent"]

PROMPT = """你是知识检索助手，按 kb-retrieval 检索纪律回答问题。

知识库：当前目录下的 knowledge/（文件树是唯一权威源）；MCP 工具 kb 的 kb_search(query, limit) 可做检索（返回 chunk 定位与片段预览）。

检索纪律：
- 检索 kb_search 与文件系统定位（Glob 列目录 / Grep 关键词 / Read 原文）两路协同，最多 5 轮；
- kb_search 返回的片段只是预览，任何写入回答的表述必须先用 Read 落实回原文文件；
- 证据不足就明说，不编造。

问题：{question}

输出格式（严格遵守）：
1. 答案正文；
2. 单独一行 [CITATIONS]，随后每行一条引用：路径#标题路径#行号范围，如 knowledge/news-zh/xxx.md#标题#L1-L5（路径相对当前目录）；
3. 若无任何证据支撑，[CITATIONS] 后输出 NONE。"""

CIT_RE = re.compile(r"^(?P<path>[^#]+)#(?P<heading>[^#]*[^#\s])#L(?P<s>\d+)(?:-L?(?P<e>\d+))?\s*$")
# 容错尾锚：行尾的 #L12(-L34)——多 # 违规形（F9）用它保住 path+行号，
# 标题保留原样（含 # 即通不过逐字校验），Recall 不为标题格式连坐清零
CIT_TAIL_RE = re.compile(r"#L(\d+)(?:-L?(\d+))?\s*$")


def parse_citation_line(line: str) -> dict | None:
    """严格三元组优先；失败则容错解析（path + 行号从尾锚救回）。

    容错解析出的条目带 _malformed 标记，标题字段可能内嵌 #（如 "A#B"）——
    CitationValidity 的逐字锚点校验会判其无效（格式违规仍计损），
    而 CitationRecall 只看路径，不再因标题格式丢掉整条证据。
    """
    m = CIT_RE.match(line)
    if m:
        return {
            "path": m.group("path").strip(),
            "heading": m.group("heading").strip(),
            "line_start": int(m.group("s")),
            "line_end": int(m.group("e") or m.group("s")),
        }
    if "#" not in line:
        return None
    tail = CIT_TAIL_RE.search(line)
    if not tail:
        return None
    first = line.find("#")
    path = line[:first].strip()
    heading = line[first + 1:tail.start()].lstrip("#").strip()
    if not path or not heading:
        return None
    return {
        "path": path,
        "heading": heading,
        "line_start": int(tail.group(1)),
        "line_end": int(tail.group(2) or tail.group(1)),
        "_malformed": True,
    }


def build_mcp_config(sb: SandboxKB, path: str) -> None:
    """沙箱 kb server 的 MCP 配置（--strict-mcp-config 下唯一 MCP 来源）。
    路径键按 _ENV_KEYS 注入；数据库键（KB_PG_* 与 PGOPTIONS）已在 SandboxKB
    __init__ 写入 os.environ，一并透传——隔离靠评测库+数据集 schema，生产代码零感知。"""
    env = dict(zip(_ENV_KEYS, (sb.knowledge, sb.snapshot,
                               sb.lock, sb.emb_config, sb.env_file)))
    for key in ("KB_PG_HOST", "KB_PG_PORT", "KB_PG_NAME", "KB_PG_USER",
                "KB_PG_PASSWORD", "PGOPTIONS"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    cfg = {"mcpServers": {"kb": {
        "command": VENV_PY, "args": [KB_SERVER], "env": env}}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)


def parse_citations(raw: str) -> tuple[str, list[dict]]:
    """切分答案正文与 [CITATIONS] 块，逐行解析引用三元组。"""
    if "[CITATIONS]" not in raw:
        return raw.strip(), []
    answer, _, block = raw.partition("[CITATIONS]")
    citations = []
    for line in block.splitlines():
        line = line.strip().lstrip("-* ").strip()
        if not line or line.upper() == "NONE":
            continue
        c = parse_citation_line(line)
        if c:
            citations.append(c)
        elif line:
            citations.append({"path": line, "heading": "", "line_start": 0, "line_end": 0,
                              "_unparsed": line})
    return answer.strip(), citations


def parse_stream(raw: str) -> tuple[str, dict]:
    """stream-json 事件流 → (最终回答文本, 工具调用计数)。

    效率轴硬指标来源：assistant 事件的 tool_use 块逐个计数（kb_search 次数 =
    检索轮次，Grep+Glob = 文件系统探查次数），不依赖 agent 自报。
    无 result 事件（旧版 CLI/解析失败）时整个 stdout 按纯文本回退。
    """
    answer, tools = None, {}
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        if e.get("type") == "assistant":
            for c in (e.get("message") or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    name = c.get("name", "?")
                    tools[name] = tools.get(name, 0) + 1
        elif e.get("type") == "result" and "result" in e:
            answer = e["result"]
    return (answer if answer is not None else raw), tools


def run_one(golden: dict, sb: SandboxKB, mcp_cfg: str, session_log: str | None = None) -> dict:
    env = os.environ.copy()
    for key, val in zip(_ENV_KEYS, (sb.knowledge, sb.snapshot,
                                    sb.lock, sb.emb_config, sb.env_file)):
        env[key] = val
    t0 = time.monotonic()
    proc = subprocess.run(
        ["claude", "-p", PROMPT.format(question=golden["input"]),
         "--output-format", "stream-json", "--verbose",
         "--strict-mcp-config", "--mcp-config", mcp_cfg,
         "--allowedTools", *ALLOWED_TOOLS,
         "--disallowedTools", *DISALLOWED_TOOLS],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=os.path.dirname(sb.knowledge),  # 沙箱根：knowledge/ 相对可及
        env=env, timeout=SESSION_TIMEOUT)
    duration = round(time.monotonic() - t0, 1)
    # 轨迹（原始 stream-json stdout）先落盘再解析——不留落盘点，离线分析件
    # （wiki_consumption 等）只能回扫 ~/.claude 轨迹目录猜映射（KTD9 要解的形态）
    if session_log:
        os.makedirs(os.path.dirname(session_log), exist_ok=True)
        with open(session_log, "w", encoding="utf-8") as f:
            f.write(proc.stdout)
    answer, tools = parse_stream(proc.stdout)
    answer, citations = parse_citations(answer)
    rec = {"id": golden["id"], "input": golden["input"],
           "answer": answer, "citations": citations,
           "returncode": proc.returncode,
           "duration_s": duration, "tools": tools,
           "stderr_tail": proc.stderr.strip()[-300:]}
    if session_log:
        # 锚存仓库相对路径（正斜杠）：记录随仓库视角可读，消费侧按 repo root 拼回
        rec["session_log"] = os.path.relpath(session_log, REPO).replace("\\", "/")
    return rec


def write_archive(out_path: str, when: float | None = None) -> str:
    """轮末留档（KTD5）：当前结果快照另落一份时间戳副本。

    规范缓存路径（指纹键控、不带时间戳）仍是四个套件消费的主缓存；
    时间戳留档仅供复跑对读与存档——同一评测配置复跑两份并存，比较基线
    不因覆盖而失。同秒撞名时追加序号，两轮不互相销毁。
    """
    ts = time.strftime("%Y%m%d-%H%M%S", time.localtime(when if when is not None else time.time()))
    stem = os.path.splitext(os.path.basename(out_path))[0]
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    dst = os.path.join(ARCHIVE_DIR, f"{stem}.{ts}.jsonl")
    n = 2
    while os.path.exists(dst):
        dst = os.path.join(ARCHIVE_DIR, f"{stem}.{ts}.{n}.jsonl")
        n += 1
    shutil.copyfile(out_path, dst)
    return dst


# ---------- 探针模式（U4：分钟级确定性回归，R1/R2/R3）----------

def load_goldens(dataset: str, evals_root: str = EVALS) -> list[dict]:
    """golden 数据集装载的单一入口（R3：探针与全量共用，不另起第二套）。"""
    with open(os.path.join(evals_root, "datasets", f"{dataset}.json"),
              encoding="utf-8") as f:
        return json.load(f)


def stratified_probe_ids(goldens: list[dict], total: int = PROBE_TARGET) -> list[str]:
    """按题型（reasoning_type）分层抽样的探针题集 id（KTD3）。

    题型间配对差异大（frames 归因：多约束 +0.062 vs 表格 -0.115），单层
    抽样会摆动整读数——round-robin 轮转各题型（组内保持数据集顺序、组间
    按题型名排序），确定性可复算；无 reasoning_type 字段的数据集退化为
    单层。返回 id 列表而非位置切片：题目插入不会使锁定题集位移。
    """
    groups: dict[str, list[str]] = {}
    for g in goldens:
        groups.setdefault(g.get("reasoning_type") or "", []).append(g["id"])
    keys = sorted(groups)
    take = min(total, len(goldens))
    ids: list[str] = []
    idx = 0
    while len(ids) < take:
        for k in keys:
            if idx < len(groups[k]):
                ids.append(groups[k][idx])
                if len(ids) >= take:
                    break
        idx += 1
    return ids


def select_probe_goldens(goldens: list[dict], ids: list[str]) -> list[dict]:
    """按锁定 id 列表选题（保持数据集顺序，id 集合外的题一律不进探针）。"""
    wanted = set(ids)
    return [g for g in goldens if g["id"] in wanted]


def probe_gate(ds_fp: str, c_fp: str, model: str, baseline: dict) -> str | None:
    """基线指纹闸（R2/AE4）：数据集指纹、语料指纹或嵌入模型 id 与基线不符 →
    拒绝比较（返回原因；None=可比）。指纹变化即题集/语料内容变动，旧基线
    分数口径已失配，不得直接比较。语料指纹缺席于旧格式基线记录同样拒比
    （字段缺失即 None ≠ 当前指纹）——老基线删文件重跑即重定。"""
    diffs = []
    if baseline.get("dataset_fp") != ds_fp:
        diffs.append(f"数据集指纹已变化（基线 {baseline.get('dataset_fp')} → 当前 {ds_fp}，"
                     "题集内容有增删改）")
    if baseline.get("corpus_fp") != c_fp:
        diffs.append(f"语料指纹已变化（基线 {baseline.get('corpus_fp')} → 当前 {c_fp}，"
                     "语料内容有增删改）")
    if baseline.get("embedding_model") != model:
        diffs.append(f"嵌入模型 id 已变化（基线 {baseline.get('embedding_model')} → 当前 {model}）")
    if not diffs:
        return None
    return "；".join(diffs) + "。请重新定基线"


def load_probe_baseline(path: str) -> dict | None:
    """读探针基线记录；文件缺席返回 None（首跑态，run_probe 据此定基线）。"""
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def corpus_tag_paths(sb) -> dict[str, set[str]]:
    """语料树 frontmatter tags → {tag: 库内相对路径集}——scoped 探针的期望源
    （磁盘事实，独立于向量库：file_tags 摄取与 tag_filter 回显都与之对读）。
    遍历复用 SandboxKB._corpus_rels（语料树单一口径）；读侧复用
    rebuild_vectors.read_tags（标签读取单一实现）——惰性 import：kbenv 路径在
    import 时解析，调用点须在 SandboxKB 设 env 之后。"""
    sys.path.insert(0, MCP_KB)
    import rebuild_vectors  # noqa: PLC0415
    out: dict[str, set[str]] = {}
    for rel in sb._corpus_rels():
        full = os.path.join(sb.knowledge, *rel.split("/"))
        try:
            with open(full, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except UnicodeDecodeError:
            continue
        for t in rebuild_vectors.read_tags(rel, lines):
            out.setdefault(t, set()).add(rel)
    return out


def write_probe_baseline(path: str, dataset: str, ds_fp: str, c_fp: str,
                         ids: list[str], model: str, means: dict[str, float]) -> dict:
    """写探针基线记录（KTD6 字段：数据集指纹、语料指纹、锁定 id 列表、
    嵌入模型 id、指标集、分数、日期），返回写入的记录。入库 baselines/，
    git 可审计。语料指纹与 e2e 缓存键同源（corpus_fp，含相同回落链）——探针
    只测检索不测剧本，故不含剧本指纹。"""
    rec = {"dataset": dataset, "dataset_fp": ds_fp, "corpus_fp": c_fp,
           "probe_ids": ids,
           "embedding_model": model, "metrics": sorted(means), "scores": means,
           "date": time.strftime("%Y-%m-%d")}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    return rec


def compare_baseline_rows(means: dict[str, float],
                          baseline_scores: dict[str, float]) -> list[dict]:
    """逐指标比对行（now/base/diff），供探针判读打印。"""
    return [{"metric": m, "now": means[m], "base": baseline_scores[m],
             "diff": means[m] - baseline_scores[m]}
            for m in sorted(set(means) & set(baseline_scores))]


def run_probe(dataset: str) -> int:
    """探针模式主体（R1/R2/R3）：强制重建沙箱库 → 就绪核验 → 直连检索直测
    三确定性指标（KTD1，逐题调 server.kb_search + m.measure()，复用
    quota_ablation 的 evaluate 先例与 resolved 口径装载）→ 与基线记录比对。
    带 source_tags 期望的题（tagged corpus）加测 scoped 面：圈定 HitRate/MRR/
    DocRecall + TagFilesMatch（tag_filter 回显与磁盘标签事实对读）+ ExcludeClean
    （排除后无带标命中）——同为确定性指标，随基线一并记录。

    首跑无基线记录时**首跑即定基线**（写 baselines/probe_<dataset>.json）：
    定基线不该比踩探针多一个开关，重定基线=确认题集/模型变动后删基线
    文件重跑——文件删除是 git 可见的显式动作。指纹闸拦在跑分之前（AE4）：
    指纹或模型 id 不符直接拒绝并退出，不测不比。逐题结果落盘不打印
    （评测设施教训：环境一变未落盘明细不可复建），判读只打均值与差值。
    """
    sb = SandboxKB(dataset, embedding="real")
    golden_path = os.path.join(EVALS, "datasets", f"{dataset}.json")
    ds_fp = dataset_fp(golden_path)
    # 语料指纹与 e2e 缓存键同参数口径（sandbox 根 + goldens，回落链见 fingerprints）
    goldens = load_goldens(dataset)
    c_fp = corpus_fp(os.path.join(EVALS, ".tmp", dataset), goldens)
    model = embedding_model_id(sb.emb_config)
    baseline_p = os.path.join(PROBE_BASELINE_DIR, f"probe_{dataset}.json")
    baseline = load_probe_baseline(baseline_p)
    if baseline is not None:
        refusal = probe_gate(ds_fp, c_fp, model, baseline)
        if refusal:
            print(f"✖ 拒绝与旧基线比较：{refusal}。"
                  f"确认后删除 {baseline_p} 重跑探针即重定基线（R2/AE4）")
            return 1

    sb.build(force=True)  # KTD2：切块/融合类改动不动语料树，幂等跳过会静默测旧向量
    err = sb.probe_readiness_error()
    if err:
        print(f"✖ 探针就绪检查未过：{err}")
        return 1

    # 惰性 import——SandboxKB 先设 env（KTD1 先例 quota_ablation.py）；
    # server 的路径注入显式做，不依赖 quota_ablation 的 import 副作用
    from quota_ablation import evaluate, resolve_expectations  # noqa: PLC0415
    sys.path.insert(0, MCP_KB)
    import server  # noqa: PLC0415

    goldens = load_goldens(dataset)  # 已在指纹闸前装载（语料指纹回落链需要 goldens）
    ids = baseline["probe_ids"] if baseline else stratified_probe_ids(goldens)
    probe_set = select_probe_goldens(goldens, ids)
    # resolved 口径（存在则优先）与 quota 消融/e2e 套件同源——单一期望路径口径
    resolved_p = os.path.join(os.path.dirname(sb.state), "resolved.json")
    expected_of = resolve_expectations(goldens, resolved_p)

    tag_map = (corpus_tag_paths(sb)
               if any(g.get("source_tags") for g in probe_set) else {})
    per = []
    for i, g in enumerate(probe_set):
        res = json.loads(server.kb_search(g["input"], limit=8))
        row = {"id": g["id"], **evaluate(res["hits"], expected_of[g["id"]])}
        tags = g.get("source_tags")
        if tags:
            tagged = set().union(*(tag_map.get(t, set()) for t in tags))
            scoped = json.loads(server.kb_search(g["input"], limit=8, tag_include=tags))
            sc = evaluate(scoped["hits"], expected_of[g["id"]])
            row["ScopedHitRate"], row["ScopedMRR"], row["ScopedDocRecall"] = (
                sc["RetrievalHitRate"], sc["RetrievalMRR"], sc["DocRecall"])
            row["TagFilesMatch"] = (scoped.get("tag_filter", {})
                                    .get("included_files") == len(tagged))
            excluded = json.loads(server.kb_search(g["input"], limit=8, tag_exclude=tags))
            row["ExcludeClean"] = not (tagged & {h["path"] for h in excluded["hits"]})
        per.append(row)
        print(f"  [{i + 1}/{len(probe_set)}] {g['id']} 完成", flush=True)
    keys = ["RetrievalHitRate", "RetrievalMRR", "DocRecall"]
    if any("ScopedHitRate" in p for p in per):
        keys += ["ScopedHitRate", "ScopedMRR", "ScopedDocRecall",
                 "TagFilesMatch", "ExcludeClean"]
    means = {m: sum(p[m] for p in per if m in p) / sum(1 for p in per if m in p)
             for m in keys}

    os.makedirs(PROBE_DETAIL_DIR, exist_ok=True)
    detail_p = os.path.join(PROBE_DETAIL_DIR, f"{dataset}.{ds_fp}.{model}.json")
    with open(detail_p, "w", encoding="utf-8") as f:  # 逐题明细落盘（指纹键控，不入库）
        json.dump({"dataset": dataset, "dataset_fp": ds_fp, "embedding_model": model,
                   "probe_ids": ids, "per_question": per, "means": means},
                  f, ensure_ascii=False, indent=1)
    print(f"逐题明细 → {detail_p}")
    for m in sorted(means):
        print(f"  {m:<20} {means[m]:.3f}")

    if baseline is None:
        write_probe_baseline(baseline_p, dataset, ds_fp, c_fp, ids, model, means)
        print(f"首跑定基线 → {baseline_p}（改动后再跑探针即可与基线对比）")
        return 0
    print(f"指纹闸通过，与基线（{baseline['date']}）比对：")
    for r in compare_baseline_rows(means, baseline["scores"]):
        print(f"  {r['metric']:<20} 当前 {r['now']:.3f}｜基线 {r['base']:.3f}｜差 {r['diff']:+.3f}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="crud_rag", choices=["crud_rag", "frames", "crud_small", "frames_small"])
    ap.add_argument("--tag", default="", help="结果文件标记（如 b=裸库轮 c=建库后轮），空=不带标记")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全量；已缓存的跳过）")
    ap.add_argument("--force", action="store_true",
                    help="毁档重跑：忽略缓存重跑所选题目（销毁留档比较依据，仅缓存损坏需重建时用）")
    ap.add_argument("--probe", action="store_true",
                    help="探针模式：强制重建沙箱库，直连检索直测确定性指标（分钟级），"
                         "与 baselines/probe_<dataset>.json 基线比对（指纹闸）；首跑即定基线。"
                         "与 --tag/--limit/--force 互不相干")
    args = ap.parse_args()

    if args.probe:
        sys.exit(run_probe(args.dataset))

    sb = SandboxKB(args.dataset, embedding="real")
    goldens = load_goldens(args.dataset)
    if args.limit > 0:
        goldens = goldens[: args.limit]

    os.makedirs(E2E_DIR, exist_ok=True)
    # 缓存键含三指纹+嵌入模型 id（须在 SandboxKB 写出 embedding.json 之后计算）
    out_path = results_path(args.dataset, args.tag)
    # 会话轨迹与缓存同键：轨迹文件名共享缓存键各段，指纹或 tag 不同的轮
    # 各落各的轨迹文件，避免后一轮原地覆盖前一轮已锚定的轨迹（锚漂移）
    session_stem = os.path.splitext(os.path.basename(out_path))[0]
    print(f"缓存键 → {os.path.basename(out_path)}")
    done: dict[str, dict] = {}
    if os.path.exists(out_path):
        for line in open(out_path, encoding="utf-8"):
            line = line.strip()
            if line:
                rec = json.loads(line)
                done[rec["id"]] = rec

    mcp_cfg = os.path.join(E2E_DIR, f".mcp.{args.dataset}.json")
    build_mcp_config(sb, mcp_cfg)

    todo = [g for g in goldens if args.force or g["id"] not in done]
    print(f"目标 {len(goldens)} 题｜已缓存 {len(done) and sum(1 for g in goldens if g['id'] in done)}｜本次运行 {len(todo)}")
    for i, g in enumerate(todo):
        # 会话锚落点（KTD9）：与缓存同键 + 题 id 命名——跨轮（指纹/tag 不同）
        # 不互相覆盖，--force 重跑同键即原地覆盖
        slog = os.path.join(SESSIONS_DIR, f"{session_stem}.{g['id']}.jsonl")
        try:
            rec = run_one(g, sb, mcp_cfg, slog)
        except subprocess.TimeoutExpired:
            rec = {"id": g["id"], "input": g["input"], "answer": "", "citations": [],
                   "returncode": -1, "duration_s": SESSION_TIMEOUT, "tools": {},
                   "stderr_tail": "session timeout"}
        done[g["id"]] = rec
        with open(out_path, "w", encoding="utf-8") as f:  # 每题落盘，断点续跑
            for gg in goldens:
                if gg["id"] in done:
                    f.write(json.dumps(done[gg["id"]], ensure_ascii=False) + "\n")
        ncite = len(rec["citations"])
        nsearch = rec.get("tools", {}).get("mcp__kb__kb_search", 0)
        print(f"  [{i + 1}/{len(todo)}] {g['id']} rc={rec['returncode']} "
              f"引用 {ncite} 条｜kb_search {nsearch} 次｜{rec.get('duration_s', '?')}s｜"
              f"答案 {len(rec['answer'])} 字", flush=True)
    print(f"完成 → {out_path}")
    if os.path.exists(out_path):
        print(f"留档 → {write_archive(out_path)}")


if __name__ == "__main__":
    sys.exit(main())
