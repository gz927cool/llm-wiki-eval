# -*- coding: utf-8 -*-
"""评测栈的命名规则与路径约定（纯规则，不起容器）。

评测栈是一套按仓库 compose 起的真实形态服务：每个数据集的每种库状态各一套。
compose 项目名、数据库名、地址、语料目录都由这里定，别处不自己拼——
runner 只操作 kb-eval- 开头的 compose 项目，这条边界靠这里的命名规则守住。

路径都以 tests/evals/ 为根（不入库的 .tmp/ 下）：
- 语料：.tmp/<数据集>-b/{knowledge/, manifest.json}（物化脚本 --output-dir 的产物）
- 部署目录：.tmp/stack/<项目名>/（compose 文件副本、override、.env、secrets、tokens.json）
"""

import json
import os
import re
from collections import namedtuple
from dataclasses import dataclass
from typing import Mapping

EVALS = os.path.dirname(os.path.abspath(__file__))

EVAL_PREFIX = "kb-eval-"                     # runner 只碰这个开头的 compose 项目
URL_PREFIX = "knowbase-wikify"               # 服务端点统一带的项目前缀
STACK_PORT = int(os.environ.get("KB_EVAL_STACK_PORT", "18081"))
IMAGE_TAG = "kb-eval:local"                  # 评测镜像的标签，不占手工测试栈的 latest
TASK_TIMEOUT = "3600"                        # 同步子进程的等待上限（缺省 600 秒）

STATES = ("b", "c")
IDENTITIES = {"member": "eval-member", "admin": "eval-admin"}

_PG_KEYS = (("host", "KB_PG_HOST"), ("port", "KB_PG_PORT"), ("name", "KB_PG_NAME"),
            ("user", "KB_PG_USER"), ("password", "KB_PG_PASSWORD"))
_DATASET_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")


class StackError(Exception):
    """评测栈相关的错误：环境缺键、文件缺失、命令失败、就绪核对未过。"""


Tokens = namedtuple("Tokens", "member admin")


@dataclass(frozen=True)
class Stack:
    """一套评测栈：数据集加库状态确定它的全部名字与路径。"""

    dataset: str
    state: str

    def __post_init__(self) -> None:
        if not _DATASET_RE.match(self.dataset):
            raise ValueError(f"数据集名只能用小写字母、数字、下划线，且以字母或数字开头: {self.dataset!r}")
        if self.state not in STATES:
            raise ValueError(f"库状态只能是 b 或 c: {self.state!r}")

    @property
    def project(self) -> str:
        return f"{EVAL_PREFIX}{self.dataset}-{self.state}"

    @property
    def db_name(self) -> str:
        return f"kb_eval_{self.dataset}_{self.state}"

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{STACK_PORT}/{URL_PREFIX}"

    @property
    def corpus_root(self) -> str:
        return os.path.join(EVALS, ".tmp", f"{self.dataset}-b")

    @property
    def corpus_dir(self) -> str:
        return os.path.join(self.corpus_root, "knowledge")

    @property
    def manifest_path(self) -> str:
        return os.path.join(self.corpus_root, "manifest.json")

    @property
    def deploy_dir(self) -> str:
        return os.path.join(EVALS, ".tmp", "stack", self.project)

    @property
    def tokens_path(self) -> str:
        return os.path.join(self.deploy_dir, "tokens.json")


def is_eval_project(name: str) -> bool:
    """只有 kb-eval- 开头的 compose 项目才是评测栈，runner 才能操作。"""
    return name.startswith(EVAL_PREFIX)


def identity(role: str) -> str:
    """角色到平台身份头的值：member → eval-member，admin → eval-admin。"""
    try:
        return IDENTITIES[role]
    except KeyError:
        raise ValueError(f"未知的角色: {role!r}（只有 member、admin）") from None


def load_tokens(st: Stack, path: str | None = None) -> Tokens | None:
    """读这套栈登记过的 token；没有登记过返回 None。"""
    p = path or st.tokens_path
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    if not data.get("member") or not data.get("admin"):
        raise StackError(f"token 文件缺 member 或 admin: {p}")
    return Tokens(member=data["member"], admin=data["admin"])


def save_tokens(st: Stack, tokens: Tokens, path: str | None = None) -> None:
    p = path or st.tokens_path
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump({"member": tokens.member, "admin": tokens.admin}, f)


def load_manifest(st: Stack) -> dict:
    """物化清单 {orig_path: sha256}；没有就说明这个数据集的 B 态语料还没物化。"""
    if not os.path.exists(st.manifest_path):
        raise StackError(f"缺少物化清单 {st.manifest_path}：先用物化脚本的 --output-dir "
                         f"把 {st.dataset} 的 B 态语料物化到 {st.corpus_root}")
    with open(st.manifest_path, encoding="utf-8") as f:
        return json.load(f)


def eval_pg(env: Mapping[str, str] | None = None) -> dict:
    """评测向量库的连接信息，取自评测环境变量 KB_PG_*；缺哪个键就点名哪个键。"""
    env = os.environ if env is None else env
    out = {}
    for key, env_name in _PG_KEYS:
        value = str(env.get(env_name) or "").strip()
        if not value:
            raise StackError(f"评测环境缺少 {env_name}：先 source tests/evals/.tmp/deploy-local.env")
        out[key] = value
    return out
