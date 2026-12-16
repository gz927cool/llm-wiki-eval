# -*- coding: utf-8 -*-
"""建库 runner：headless claude 会话对沙箱执行 kb-ingest 纪律（C 轮）。

与检索 runner（run_e2e.py）的差别：
- 工具放开 Write/Edit/Bash——kb-ingest 要写 index.md/wiki、跑 $KB_PY 流水线脚本；
- 多会话接力：一次会话可能建不完 400 文件的库，runner 循环起会话直到完成态
  （kb_status 积压 0 + staged 0），这也符合 kb-ingest 的真实使用形态（多次调用）；
- 会话后隔离校验：仓库 state/ 与部署库零变化（写工具已放开，必须事后验证）。

用法：
  python tests/evals/scripts/run_ingest.py --dataset crud_small --max-sessions 5
"""

import argparse
import json
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
sys.path.insert(0, EVALS)
from kb_sandbox import SandboxKB, _ENV_KEYS  # noqa: E402

REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
VENV_PY = os.path.join(REPO, ".venv", "Scripts", "python.exe")
KB_SERVER = os.path.join(REPO, "mcp", "kb", "server.py")

ALLOWED_TOOLS = ["Read", "Grep", "Glob", "Write", "Edit", "Bash",
                 "mcp__kb__kb_search", "mcp__kb__kb_status", "mcp__kb__kb_reindex"]
SESSION_TIMEOUT = 3600  # 单会话上限（建库会话长）

PROMPT = """对当前目录下的 knowledge/ 知识库执行 kb:kb-ingest 技能（完整入库流程）。

现状：knowledge/ 下是用户倒入的一批原始文件（平铺，无目录结构、无 frontmatter、无索引）。
请按 kb-ingest 纪律完整建库：
1. 来源解析与目录归类（目录组织由你决策——目录结构本身就是元数据）；
2. 逐字转录落盘（原文红线：不改写；补 OKF frontmatter）；
3. 变动探测 → index.md 生成（各目录五项导航）→ 向量同步（$KB_PY $KB_RUNTIME 流水线脚本）；
4. wiki 学习（knowledge/wiki/ OKF 单包：概念文档 + 纯枚举索引 + 变更日志）；
5. 一致性校验。

完成态（全部满足才算建完）：kb_status 的 backlog_changes=0 且 staged_files=0，各目录 index.md 就位，wiki 包成形。
若单次会话无法完成全部：优先保证已处理部分的完整性（探测→index→向量同步闭环），最后单独一行输出
PROGRESS: <已完成什么/还剩什么>，不要留下半成品状态（例如嵌入了却没生成 index.md）。

注意：不得改动 knowledge/ 以外的任何文件；$KB_PY 与 $KB_RUNTIME 等路径变量按环境提供。"""


def build_mcp_config(sb: SandboxKB, path: str) -> None:
    env = dict(zip(_ENV_KEYS, (sb.knowledge, sb.db, sb.snapshot,
                               sb.lock, sb.emb_config, sb.env_file)))
    cfg = {"mcpServers": {"kb": {"command": VENV_PY, "args": [KB_SERVER], "env": env}}}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)


def sandbox_env(sb: SandboxKB) -> dict:
    env = os.environ.copy()
    for key, val in zip(_ENV_KEYS, (sb.knowledge, sb.db, sb.snapshot,
                                    sb.lock, sb.emb_config, sb.env_file)):
        env[key] = val
    # kb-ingest 剧本命令里的路径变量（技能用 $KB_PY/$KB_RUNTIME 代入）
    env["KB_PY"] = VENV_PY
    env["KB_RUNTIME"] = os.path.join(REPO, "mcp", "kb")
    env["KB_KNOWLEDGE"] = sb.knowledge
    env["KB_STATE"] = sb.state
    env["KB_TIER0_QUIESCE"] = "0"
    return env


def repo_state_fingerprint() -> tuple:
    """仓库 state/ 与部署库的 (路径, mtime) 指纹——会话前后比对，零变化才放行。"""
    paths = []
    repo_state = os.path.join(REPO, "state")
    for fn in os.listdir(repo_state) if os.path.isdir(repo_state) else []:
        fp = os.path.join(repo_state, fn)
        paths.append((fp, os.path.getmtime(fp)))
    home = os.path.expanduser("~")
    dep = os.path.join(home, "kb-data", "state")
    for fn in ("kb.db", "kb-index-snapshot.json", "write-log.json"):
        fp = os.path.join(dep, fn)
        if os.path.exists(fp):
            paths.append((fp, os.path.getmtime(fp)))
    return tuple(paths)


def run_session(sb: SandboxKB, mcp_cfg: str) -> str:
    proc = subprocess.run(
        ["claude", "-p", PROMPT,
         "--strict-mcp-config", "--mcp-config", mcp_cfg,
         "--allowedTools", *ALLOWED_TOOLS],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=os.path.dirname(sb.knowledge), env=sandbox_env(sb),
        timeout=SESSION_TIMEOUT)
    if proc.returncode != 0:
        print(f"  会话退出码 {proc.returncode}：{proc.stderr.strip()[-300:]}")
    return proc.stdout


def ingest_done(sb: SandboxKB) -> bool:
    """kb-ingest 完成态 = 向量同步干净 **且** 建库产出物在位（根 index.md + wiki 包）。

    只查 backlog/staged 不够——沙箱若预建过向量（如 B 轮裸库形态），同步状态
    本来就是干净的，会把「还没建库」误判为「已建完」。
    """
    st = sb.status()
    if st.get("status") != "ok" or not st.get("chunks"):
        return False
    if st.get("backlog_changes") or st.get("staged_files"):
        return False
    return (os.path.exists(os.path.join(sb.knowledge, "index.md"))
            and os.path.isdir(os.path.join(sb.knowledge, "wiki"))
            and os.path.exists(os.path.join(sb.knowledge, "wiki", "log.md")))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="crud_small")
    ap.add_argument("--max-sessions", type=int, default=5)
    args = ap.parse_args()

    sb = SandboxKB(args.dataset, embedding="real")
    mcp_dir = os.path.join(EVALS, ".tmp", "e2e")
    os.makedirs(mcp_dir, exist_ok=True)
    mcp_cfg = os.path.join(mcp_dir, f".mcp.ingest.{args.dataset}.json")
    build_mcp_config(sb, mcp_cfg)

    before = repo_state_fingerprint()
    for i in range(args.max_sessions):
        st = sb.status()
        print(f"[会话 {i + 1}/{args.max_sessions}] 现状: backlog={st.get('backlog_changes')} "
              f"staged={st.get('staged_files')} chunks={st.get('chunks')} files={st.get('files')} "
              f"根index={'有' if os.path.exists(os.path.join(sb.knowledge, 'index.md')) else '无'} "
              f"wiki={'有' if os.path.isdir(os.path.join(sb.knowledge, 'wiki')) else '无'}")
        if i > 0 and ingest_done(sb):  # 至少跑一个会话再判完成（防预建向量假完成态）
            print("完成态已达成：同步干净 + 根 index.md + wiki 包在位")
            break
        try:
            out = run_session(sb, mcp_cfg)
        except subprocess.TimeoutExpired:
            print(f"  会话超时（{SESSION_TIMEOUT}s）——已完成部分保留，接力下一会话")
            continue
        tail = [ln for ln in out.splitlines() if ln.strip()][-5:]
        print("  会话输出尾部:", "\n    ".join(tail))

    after = repo_state_fingerprint()
    if before != after:
        print("⚠ 隔离校验失败：仓库/部署库状态被改动！差异：")
        for b, a in zip(before, after):
            if b != a:
                print(f"   {b[0]}: {b[1]} → {a[1]}")
        sys.exit(2)
    print("隔离校验通过：仓库 state/ 与部署库零变化")

    st = sb.status()
    print(f"最终: {json.dumps(st, ensure_ascii=False)}")


if __name__ == "__main__":
    sys.exit(main())
