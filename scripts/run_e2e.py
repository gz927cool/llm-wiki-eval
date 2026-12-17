# -*- coding: utf-8 -*-
"""检索 runner：在评测栈上起真实成员会话答题，回收回答与引用。

每道 golden 题起一次会话，会话按真实成员会话装配（见 tests/evals/session.py）：
- 被测服务是评测栈——容器里的 kb-mcp（见 kb_stack.py），开跑前先过设施自检；
- 技能来自仓库（--plugin-dir），常驻指引是 platform/agent-md/成员版-Agent.md；
- 模型由 --model 显式指定，没有缺省值；
- 开头事件核对不符即停（退出码 3）；模型接口错误、超时的会话不落盘，下次运行重试——
  跑完打印「落盘 X / 目标 N 题」，有题没落盘时退出码是 5（评测套件遇到不完整的结果也会退出）；
- 回答末尾要求输出 [CITATIONS] 引用块，逐行 路径#标题路径#行号范围（库内相对路径）。

产物（JSONL，按 id 幂等缓存，可断点续跑）：tests/evals/.tmp/e2e/<七段缓存键>.jsonl
——数据集、语料、剧本、指引、镜像五段指纹，加模型与状态，见 fingerprints.py。评测套件
与分析件经「最近一次运行」指针定位它（runs.py）。轮末另落一份时间戳留档副本到
.tmp/e2e/archive/（前一轮被覆盖后仍可对读）；每题的会话轨迹落 .tmp/e2e/sessions/，
记录内带仓库相对路径锚（离线分析件按锚直取轨迹）。
每行：{id, input, answer, citations, returncode, duration_s, tools, denied, errors,
       skill_loaded, efficiency, assembly, cost_usd, usage, session_log, …}

用法：
  python tests/evals/scripts/run_e2e.py --dataset frames_small --tag b --model <模型>   # 全量
  python tests/evals/scripts/run_e2e.py --dataset frames_small --tag b --model <模型> --limit 2   # 调试
  python tests/evals/scripts/run_e2e.py --dataset frames_small --tag b --model <模型> --force   # 复跑
  python tests/evals/scripts/run_e2e.py --dataset frames_small --probe   # 探针（分钟级确定性回归）
"""

import argparse
import json
import os
import re
import shutil
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
sys.path.insert(0, EVALS)
sys.path.insert(0, _HERE)
from fingerprints import corpus_fp, dataset_fp, embedding_model_id, file_fp, results_path, skill_fp  # noqa: E402
from kb_sandbox import MCP_KB, SandboxKB  # noqa: E402  探针模式用（进程内沙箱，不走评测栈）
from kb_stack import ensure_tokens, git_commit, image_key  # noqa: E402
from runs import write_pointer  # noqa: E402
from selfcheck import run_all  # noqa: E402
from session import RETRIEVAL_PROMPT, assembly_block, guide_path, run_session, should_persist  # noqa: E402
from stack_layout import Stack  # noqa: E402

REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
E2E_DIR = os.path.join(EVALS, ".tmp", "e2e")
ARCHIVE_DIR = os.path.join(E2E_DIR, "archive")  # 时间戳留档目录，与规范缓存并存
SESSIONS_DIR = os.path.join(E2E_DIR, "sessions")  # 每题会话轨迹（记录内路径锚的锚点，不入库）
SESSION_TIMEOUT = 420  # 单题会话超时（秒）

EXIT_USAGE, EXIT_ASSEMBLY, EXIT_SELFCHECK, EXIT_PARTIAL = 2, 3, 4, 5   # 5：有题没落盘，再跑一次补上

# 探针模式（U4）：基线记录入库 baselines/，逐题明细落 .tmp/probe/（不入库）
PROBE_TARGET = 20  # KTD3：分层抽样约 20 题（含干扰项——题型混采天然带上多约束题）
PROBE_BASELINE_DIR = os.path.join(EVALS, "baselines")
PROBE_DETAIL_DIR = os.path.join(EVALS, ".tmp", "probe")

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



def _flush(out_path: str, goldens: list, done: dict) -> None:
    """每题落盘，断点续跑：按题目顺序写出已完成的记录。"""
    with open(out_path, "w", encoding="utf-8") as f:
        for g in goldens:
            if g["id"] in done:
                f.write(json.dumps(done[g["id"]], ensure_ascii=False) + "\n")


def coverage(goldens: list, done: dict) -> dict:
    """这一轮的覆盖面：目标几题、落盘几题、哪些题没有落盘的记录。只数这次的题。

    会话没有正常收尾的题不落盘（下次重试），所以跑完之后可能有题缺记录；
    不点名的话，打分侧会拿 95/100 题的结果当全量。
    """
    missing = [g["id"] for g in goldens if g["id"] not in done]
    return {"target": len(goldens), "persisted": len(goldens) - len(missing), "missing": missing}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dataset", required=True, help="数据集名，如 frames_small")
    ap.add_argument("--tag", default="b", choices=["b", "c"],
                    help="库状态：b=裸库，c=建库后（缺省 b；同时是缓存键末段与 KB_EVAL_STAGE 的取值）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（0=全量；已缓存的跳过）")
    ap.add_argument("--force", action="store_true",
                    help="忽略缓存重跑所选题目（覆盖主缓存；前几轮的留档副本仍在 archive/）")
    ap.add_argument("--model", help="会话用的模型，没有缺省值")
    ap.add_argument("--probe", action="store_true",
                    help="探针模式：进程内直调 kb_search 的分钟级确定性回归，不起会话；"
                         "与 --tag/--limit/--force/--model 互不相干")
    args = ap.parse_args()
    if args.probe:
        return run_probe(args.dataset)
    if not args.model:
        ap.error("会话评测必须用 --model 指定模型")
    if args.tag != "b":
        print("✖ C 态在第二步交付")
        return EXIT_USAGE

    # 开跑前先过设施自检（A 类单测、评测栈就绪与 B 类、C 类装配自检）——
    # 自检不过就不起评测会话：设施坏了的时候跑出来的分数没有意义
    st = Stack(args.dataset, args.tag)
    print(f"自检（{st.project}）…", flush=True)
    checks = run_all(st, REPO, with_session=True, model=args.model)
    for c in checks:
        for line in (c.detail.splitlines() or [""]):
            print(f"  {'通过' if c.ok else '未过'}｜{c.name}｜{line}")
    if not all(c.ok for c in checks):
        print("✖ 自检未过，评测不开跑")
        return EXIT_SELFCHECK

    tokens = ensure_tokens(st)
    image, commit = image_key(), git_commit(REPO)
    guide = guide_path("member")
    os.makedirs(E2E_DIR, exist_ok=True)
    # 缓存键七段：数据集、语料、剧本、指引、镜像五段指纹，加模型与状态
    out_path = results_path(args.dataset, args.tag, corpus_root=st.corpus_root, guide_path=guide,
                            image_key=image, model=args.model)
    extra = {"model": args.model, "image_key": image, "git_commit": commit}
    print(f"缓存键 → {os.path.basename(out_path)}")
    goldens = load_goldens(args.dataset)
    if args.limit > 0:
        goldens = goldens[: args.limit]
    done: dict[str, dict] = {}
    if os.path.exists(out_path):
        for line in open(out_path, encoding="utf-8"):
            line = line.strip()
            if line:
                rec = json.loads(line)
                done[rec["id"]] = rec

    todo = [g for g in goldens if args.force or g["id"] not in done]
    print(f"目标 {len(goldens)} 题｜已缓存 {len(done) and sum(1 for g in goldens if g['id'] in done)}"
          f"｜本次运行 {len(todo)}")
    # 会话轨迹与缓存同键：指纹或状态不同的轮各落各的轨迹文件，不互相覆盖
    session_stem = os.path.splitext(os.path.basename(out_path))[0]
    for i, g in enumerate(todo):
        slog = os.path.join(SESSIONS_DIR, f"{session_stem}.{g['id']}.jsonl")
        rec = run_session(RETRIEVAL_PROMPT.format(question=g["input"]), role="member",
                          model=args.model, base_url=st.base_url, token=tokens.member,
                          plugin_dir=REPO, base_env=dict(os.environ),
                          session_log=slog, timeout=SESSION_TIMEOUT)
        init = rec.pop("init")
        answer, citations = parse_citations(rec.pop("answer") or "")
        rec.update(id=g["id"], input=g["input"], answer=answer, citations=citations,
                   session_log=os.path.relpath(slog, REPO).replace("\\", "/"),
                   assembly=assembly_block(init, image_key=image, git_commit=commit,
                                           skill_fp=skill_fp(), guide_fp=file_fp(guide),
                                           requested_model=args.model) if init else None)
        if rec["assembly_error"] is not None:
            # 装配不符：记下这一条（退出码 3，评测套件不取）就停，不留下看起来正常的结果
            rec["returncode"] = EXIT_ASSEMBLY
            done[g["id"]] = rec
            _flush(out_path, goldens, done)
            write_pointer(args.dataset, args.tag, out_path,
                          {**extra, "coverage": coverage(goldens, done)})
            print(f"  ✖ [{i + 1}/{len(todo)}] {g['id']} 会话装配不符，停下：{rec['assembly_error']}")
            return EXIT_ASSEMBLY
        if not should_persist(rec):
            print(f"  [{i + 1}/{len(todo)}] {g['id']} 会话没有正常收尾"
                  f"（{'超时' if rec.get('timed_out') else '模型接口错误或 CLI 中途退出'}），"
                  f"不落盘，下次运行重试", flush=True)
            continue
        done[g["id"]] = rec
        _flush(out_path, goldens, done)
        eff = rec["efficiency"]
        print(f"  [{i + 1}/{len(todo)}] {g['id']} 引用 {len(rec['citations'])} 条"
              f"｜技能{'已' if rec['skill_loaded'] else '未'}加载"
              f"｜kb_search {eff['search']} 次｜读原文 {eff['read']} 次｜探查 {eff['probe']} 次"
              f"｜本地工具 {eff['local']} 次｜{rec['duration_s']}s｜答案 {len(answer)} 字", flush=True)
    cov = coverage(goldens, done)
    write_pointer(args.dataset, args.tag, out_path, {**extra, "coverage": cov})
    if cov["missing"]:
        print(f"落盘 {cov['persisted']} / 目标 {cov['target']} 题；{len(cov['missing'])} 题没有落盘: "
              f"{cov['missing'][:10]}{'…' if len(cov['missing']) > 10 else ''}"
              f"（会话没有正常收尾，再跑一次同样的命令会补上）")
    else:
        print(f"落盘 {cov['persisted']} / 目标 {cov['target']} 题")
    print(f"完成 → {out_path}")
    if os.path.exists(out_path):
        print(f"留档 → {write_archive(out_path)}")
    return EXIT_PARTIAL if cov["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
