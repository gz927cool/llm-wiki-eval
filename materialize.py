# -*- coding: utf-8 -*-
"""物化脚本共用的护栏。"""

import os
import sys


def guard_golden(regenerated_path: str, tracked_path: str) -> None:
    """重新生成的 golden 必须与入库版本内容一致，否则停下（不入库的 golden 不动）。

    比较前把换行统一成 LF：本机 git 的 autocrlf=true，工作区里的入库文件是 CRLF，
    脚本写出的是 LF，逐字节比会把同一份内容误判成不一致。
    """
    def _normalized(path: str) -> bytes:
        with open(path, "rb") as f:
            return f.read().replace(b"\r\n", b"\n")

    if _normalized(regenerated_path) != _normalized(tracked_path):
        sys.exit(
            "重新生成的 golden 与入库版本不一致：\n"
            f"  重新生成：{regenerated_path}\n"
            f"  入库版本：{tracked_path}\n"
            "入库文件没有改动。先查物化缓存（tests/evals/.tmp/dl、.tmp/frames）自上次物化以来"
            "是否变过，再决定是更新 golden 还是重取缓存（设计取舍清单第 14 项）。")


def check_output_dir(path: str, tmp_root: str) -> None:
    """--output-dir 的护栏（物化脚本会把这个目录整个重置，所以先看清它是什么）。

    只能落在评测的 .tmp 目录之内；目录已存在且非空时，必须像一份物化产物
    （有 manifest.json 或 knowledge/）——手滑指到 .tmp 本身或评测栈的部署目录就停下。
    """
    target, root = os.path.realpath(path), os.path.realpath(tmp_root)
    try:
        inside = os.path.commonpath([target, root]) == root
    except ValueError:   # 不在同一个盘上等，没法比
        inside = False
    if not inside:
        sys.exit(f"--output-dir 只能落在 tests/evals/.tmp/ 之内，给的是 {path}——"
                 f"物化目录是评测产物，脚本会把它整个重置，不能指向别处")
    if not os.path.isdir(target) or not os.listdir(target):
        return
    looks_like_output = (os.path.exists(os.path.join(target, "manifest.json"))
                         or os.path.isdir(os.path.join(target, "knowledge")))
    if not looks_like_output:
        sys.exit(f"--output-dir 指向的目录里有东西，但不像物化产物（没有 manifest.json，"
                 f"也没有 knowledge/），拒绝重置它: {path}")
