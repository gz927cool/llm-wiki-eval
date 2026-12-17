# -*- coding: utf-8 -*-
"""建库 runner（C 态：管理员会话在评测栈上建库）——第二步按真实形态重写，当前不可用。

原先的本地文件形态（Write/Edit/Bash 加 .venv 里的流水线脚本）已随产品迁到远端动词形态
而作废，它引用的沙箱属性也已不存在。C 态的评测栈、建库会话与完成态核对在第二步交付，
设计见 docs/superpowers/specs/2026-12-01-kb-eval-real-form-design.md 第四部分。
"""

import argparse
import sys

_MESSAGE = "建库 runner 在第二步按真实形态重写，当前不可用"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dataset", default="crud_small")
    ap.add_argument("--max-sessions", type=int, default=5)
    _ = ap.parse_args()
    print(_MESSAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
