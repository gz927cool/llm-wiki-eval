# -*- coding: utf-8 -*-
"""分单元建库编排（评测设施，应对内网网关熔断特性）。

背景（README 发现清单 F3）：网关在持续批量嵌入负载下会熔断（批量 404），
轰炸不停就一直不开；负载停了数分钟即恢复。rebuild_vectors 全量单进程
无法在这种网关上完成大库。本脚本改用 sync_vectors.py 的 manifest 单元
机制（kb-ingest 会话同款策略）：语料按文件分单元增量同步，单元间冷却，
失败单元冷却后重试——失败不回滚已成功单元。

用法：
  python tests/evals/scripts/build_kb_chunked.py --dataset frames [--unit-size 30] [--cooldown 75]
"""

import argparse
import json
import os
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
sys.path.insert(0, EVALS)
from kb_sandbox import SandboxKB, MCP_KB  # noqa: E402


def corpus_files(kb_root: str) -> list[str]:
    """树规则与 rebuild_vectors 一致（剪 cache/scripts/assets 与隐藏文件）。"""
    out = []
    for dirpath, dirnames, filenames in os.walk(kb_root):
        dirnames[:] = [d for d in dirnames if d not in ("cache", "scripts", "assets")
                       and not d.startswith(".")]
        for fn in sorted(filenames):
            if not fn.startswith("."):
                rel = os.path.relpath(os.path.join(dirpath, fn), kb_root)
                out.append(rel.replace("\\", "/"))
    return sorted(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="frames")
    ap.add_argument("--unit-size", type=int, default=30, help="每单元文件数")
    ap.add_argument("--cooldown", type=float, default=75, help="单元间冷却秒数")
    ap.add_argument("--retry", type=int, default=5, help="单单元重试次数")
    args = ap.parse_args()

    sb = SandboxKB(args.dataset, embedding="real")
    files = corpus_files(sb.knowledge)
    if not files:
        sys.exit(f"语料为空: {sb.knowledge}")
    if os.path.exists(sb.db):
        os.remove(sb.db)  # 分单元建库从零开始（幂等）

    units = [files[i:i + args.unit_size] for i in range(0, len(files), args.unit_size)]
    manifest_path = os.path.join(sb.state, "sync-manifest.eval-unit.json")
    print(f"语料 {len(files)} 文件 → {len(units)} 单元（{args.unit_size} 文件/单元，冷却 {args.cooldown}s）")

    for ui, unit in enumerate(units):
        for attempt in range(1, args.retry + 1):
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump({"sync": unit, "delete": []}, f, ensure_ascii=False)
            proc = subprocess.run(
                [sys.executable, os.path.join(MCP_KB, "sync_vectors.py"), manifest_path],
                capture_output=True, text=True, encoding="utf-8", env=os.environ.copy())
            if proc.returncode == 0:
                total = [ln for ln in proc.stdout.splitlines() if "总数" in ln]
                print(f"[{ui + 1}/{len(units)}] OK {total[-1] if total else ''}", flush=True)
                break
            print(f"[{ui + 1}/{len(units)}] 失败(尝试 {attempt}/{args.retry}) rc={proc.returncode}："
                  f"{proc.stderr.strip()[-160:]}", flush=True)
            print(f"  冷却 {args.cooldown}s 后重试本单元…", flush=True)
            time.sleep(args.cooldown)
        else:
            sys.exit(f"单元 {ui + 1} 连续 {args.retry} 次失败，中止（已成功单元保留在库中，可重跑续传）")
        time.sleep(args.cooldown)

    # 快照（stage=full，与全量重建口径一致）
    sys.path.insert(0, MCP_KB)
    import scan
    tree = scan.scan_tree(sb.knowledge)
    scan.save_snapshot(sb.snapshot,
                       {rel: {"size": v["size"], "mtime": v["mtime"]}
                        for rel, v in tree.items() if v["text"]})
    st = sb.status()
    print(f"完成：{st['chunks']} chunks / {st['files']} files / {st['embedding_model']}")


if __name__ == "__main__":
    main()
