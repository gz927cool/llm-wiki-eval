# -*- coding: utf-8 -*-
"""「最近一次运行」指针。

runner 每跑完一轮就写一份：指向这一轮的结果文件，并记下模型、镜像编号等。
评测套件与分析件默认读它来定位结果文件，不必各自重拼指纹文件名；
也可以显式指定结果文件。
"""

import json
import os
import time

EVALS = os.path.dirname(os.path.abspath(__file__))


class RunNotFound(FileNotFoundError):
    """没有指针，或指针指向的结果文件已经不在。"""


def pointer_path(dataset: str, tag: str, evals_root: str = EVALS) -> str:
    """指针文件：<tests/evals>/.tmp/e2e/current.<数据集>.<状态>.json。"""
    return os.path.join(evals_root, ".tmp", "e2e", f"current.{dataset}.{tag}.json")


def write_pointer(dataset: str, tag: str, results_path: str, extra: dict | None = None,
                  evals_root: str = EVALS) -> dict:
    """写下这一轮的指针，返回写进去的内容。"""
    payload = {"results": os.path.abspath(results_path), "dataset": dataset, "state": tag,
               "written_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **(extra or {})}
    p = pointer_path(dataset, tag, evals_root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
        f.write("\n")
    return payload


def read_pointer(dataset: str, tag: str, evals_root: str = EVALS) -> dict:
    """读这一轮的指针；没有就抛 RunNotFound。"""
    p = pointer_path(dataset, tag, evals_root)
    if not os.path.exists(p):
        raise RunNotFound(f"没有最近一次运行的指针（{p}）：先跑 run_e2e.py --dataset {dataset} --tag {tag}")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def current_results(dataset: str, tag: str, evals_root: str = EVALS) -> str:
    """这一轮结果文件的绝对路径；指针或结果文件不在都抛 RunNotFound。"""
    res = read_pointer(dataset, tag, evals_root)["results"]
    if not os.path.exists(res):
        raise RunNotFound(f"指针指向的结果文件已不在：{res}（重跑 run_e2e.py）")
    return res
