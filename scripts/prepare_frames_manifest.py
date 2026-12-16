# -*- coding: utf-8 -*-
"""为 FRAMES 沙箱语料补指纹清单（C 轮前置，必须在 ingest 之前跑）。

prepare_frames.py 物化时没记指纹（当初只有 A 轮，无建库归因需求）；语料已
就位且与 golden 对齐，重跑物化会改 mtime 制造假积压——本脚本直接对现有
平铺语料逐篇算正文 sha256，产出与 prepare_crud_small.py 同形的清单：
  tests/evals/.tmp/frames/manifest.json   {orig_path: sha256}

指纹口径与 resolve_expected_paths.py 一致：剥 frontmatter 与首个 "# 标题" 行后的
正文 strip 哈希（tagged corpus 的成员标签与 ingest 补的 frontmatter 都不影响匹配）。

用法：
  python tests/evals/scripts/prepare_frames_manifest.py
"""

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(os.path.join(_HERE, ".."))
SANDBOX = os.path.join(EVALS, ".tmp", "frames")
KB_ROOT = os.path.join(SANDBOX, "knowledge")
MANIFEST = os.path.join(SANDBOX, "manifest.json")

sys.path.insert(0, _HERE)
import fingerprints  # noqa: E402  正文指纹共用口径（成员标签不进指纹）


def body_sha256(rel: str) -> str:
    with open(os.path.join(KB_ROOT, rel), encoding="utf-8") as f:
        content = f.read()
    return fingerprints.body_sha256(content)


def main() -> None:
    if os.path.exists(os.path.join(KB_ROOT, "index.md")):
        sys.exit("语料已有 index.md——像是建过库，指纹须在 ingest 前的平铺形态下采集")

    manifest = {}
    for dirpath, dirnames, filenames in os.walk(KB_ROOT):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            rel = os.path.relpath(os.path.join(dirpath, fn), KB_ROOT).replace("\\", "/")
            manifest[rel] = body_sha256(rel)

    # golden 完备性校验：期望路径必须全部有指纹，缺一篇 C 轮就没法归因
    with open(os.path.join(EVALS, "datasets", "frames.json"), encoding="utf-8") as f:
        goldens = json.load(f)
    missing = sorted({p for g in goldens for p in g["expected_paths"] if p not in manifest})
    if missing:
        sys.exit(f"golden 期望路径缺指纹 {len(missing)} 篇，例如 {missing[:3]}")

    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"指纹清单: {len(manifest)} 篇 → {MANIFEST}")


if __name__ == "__main__":
    sys.exit(main())
