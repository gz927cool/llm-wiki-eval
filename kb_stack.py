# -*- coding: utf-8 -*-
"""评测栈：按仓库的 compose 起真实形态的服务，装入语料、核对就绪、跑 B 类自检。

被测的服务不是在宿主上起的进程，而是容器：镜像从工作区构建（devops/Dockerfile），
用仓库的 devops/docker-compose.yml 加一份当次生成的 override 起起来，env 键与挂载
布局沿用仓库 compose（对齐线上）。每个数据集的每种库状态各一套（命名见 stack_layout）。

隔离靠产品自己的部署单元，不靠评测自造的环境变量注入：
- 数据卷与数据库随 compose 项目走，一套栈一个库；
- 鉴权按真实形态开启，runner 发两个真 token（成员、管理员）；
- 语料经上传端点进库（真实通道），向量经 kb_sync 首建。

就绪核对是硬门：B 态四条判据（快照就绪且积压为零、文件数对上、每篇语料都有向量、
期望路径解析零 missing）都成立才开始跑会话。staged_files 不参与判断——裸库里它
等于原件数，是真实状态。

本模块里的纯规则（部署文件内容、就绪判据、装入计划等）可以脱离容器单测；
起容器、连库件的函数只在真实评测栈上验（test_stack_selfcheck_b.py）。
"""

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(_HERE)
REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))
sys.path.insert(0, _HERE)
from expected_paths import docs_by_golden, missing_docs, reader, resolve_b, save  # noqa: E402
from expected_paths import resolved_path  # noqa: E402
from kb_client import KbClient, KbClientError, healthz  # noqa: E402
from stack_layout import EVAL_PREFIX, IMAGE_TAG, STACK_PORT, TASK_TIMEOUT  # noqa: E402
from stack_layout import Stack, StackError, Tokens, eval_pg, identity  # noqa: E402
from stack_layout import is_eval_project, load_manifest  # noqa: E402
from stack_layout import load_tokens, save_tokens  # noqa: E402  测试按 kb_stack.load_tokens 替换
from session import AssemblyError, run_session  # noqa: E402  C 类自检起一个真实的成员会话

LIBRARY = "public"                 # 评测栈只有这一座库，会话调用不传 library
_IMAGE_LEAK_PATH = "/opt/kb/mcp/kb/embedding.json"   # 镜像里不该有的文件（本机嵌入实配）


@dataclass
class CheckResult:
    """一项自检的结果。"""

    name: str
    ok: bool
    detail: str = ""


# ---------- 纯规则 ----------

def container_embedding_config(cfg: dict) -> dict:
    """把宿主上的嵌入配置改成容器里能用的：端点里的本机地址换成 host.docker.internal，
    超时不足 300 秒的抬到 300 秒。返回新字典，不改传入的。"""
    out = json.loads(json.dumps(cfg))
    opts = out.setdefault("options", {})
    base = str(opts.get("base_url") or "")
    for host in ("localhost", "127.0.0.1"):
        base = re.sub(r"(?<=//)" + re.escape(host) + r"(?=[/:]|$)", "host.docker.internal", base)
    opts["base_url"] = base
    opts["timeout_seconds"] = max(int(opts.get("timeout_seconds") or 0), 300)
    return out


def env_file_contents(pg: dict, db_name: str) -> str:
    """评测栈的 .env：数据库指向这套栈自己的库，同步时限放宽，不设免鉴权开关。"""
    lines = [
        "# 评测栈的运行环境（runner 当次生成，不入库）",
        "KB_PG_HOST=host.docker.internal",
        f"KB_PG_PORT={pg['port']}",
        f"KB_PG_NAME={db_name}",
        f"KB_PG_USER={pg['user']}",
        f"KB_PG_PASSWORD={pg['password']}",
        "KB_STALE_TTL=15",
        "KB_QUERY_EMBED_TTL=60",
        f"KB_TASK_TIMEOUT={TASK_TIMEOUT}",
        "KB_TIER0_INTERVAL=300",
        "KB_ALERT_INTERVAL=900",
        "KB_ALERT_WEBHOOK=",
        "KB_ALERT_MAX_AGE_MIN=15",
    ]
    return "\n".join(lines) + "\n"


def override_yaml(image: str, port: int) -> str:
    """compose override：镜像换成评测镜像，宿主端口只发布在本机回环地址。"""
    return ("services:\n"
            "  kb-mcp:\n"
            f"    image: {image}\n"
            "    ports:\n"
            f'      - "127.0.0.1:{port}:8080"\n'
            "  kb-tier0:\n"
            f"    image: {image}\n")


def readiness_problems(status: dict, n_files: int, n_manifest: int, chunk_paths: set,
                       manifest_names: list, n_missing: int, db_problem: str = "") -> list:
    """B 态就绪的四条判据，返回不符之处（空列表表示就绪）。

    staged_files 不参与判断：首建后原件都是「已进向量、待 index.md 补完」，它等于原件数。
    db_problem 非空表示向量库没查成——这时如实说查不了，不把「没查到」说成「没有 chunk」。
    """
    problems = []
    if not status.get("snapshot_ready"):
        problems.append(f"snapshot_ready 为假（kb_status 报 {status.get('status')}："
                        f"{status.get('note') or '快照还没建立'}）")
    if status.get("backlog_changes"):
        problems.append(f"backlog_changes={status.get('backlog_changes')}（还有没同步的改动）")
    if n_files != n_manifest:
        problems.append(f"库内文件数 {n_files} 不等于物化清单条数 {n_manifest}")
    if db_problem:
        problems.append(f"查不了向量库（{db_problem}），无法确认每篇语料是否都有 chunk")
    else:
        uncovered = sorted(n for n in manifest_names if n not in chunk_paths)
        if uncovered:
            problems.append(f"{len(uncovered)} 篇语料在向量库里没有 chunk，例如 {uncovered[:5]}")
    if n_missing:
        problems.append(f"期望路径解析有 {n_missing} 篇 missing")
    return problems


def bare_library_problems(paths: list) -> list:
    """B 态不该有派生物：没有 index.md，没有 wiki 目录。"""
    derived = [p for p in paths
               if p.startswith("wiki/") or p.rsplit("/", 1)[-1] == "index.md"]
    return [f"B 态不该有派生物: {p}" for p in derived]


def upload_plan(corpus_dir: str) -> list:
    """要上传的文件：(裸文件名, 绝对路径)。上传只收裸文件名、只落库根，目录会被抹平，
    所以两个文件同名就会在库里互相覆盖——在这里先报出来。"""
    plan, seen = [], {}
    for dirpath, _dirnames, filenames in os.walk(corpus_dir):
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            full = os.path.join(dirpath, fn)
            if fn in seen:
                raise StackError(f"语料里有重名的文件，上传后会在库根互相覆盖: {fn}"
                                 f"（{seen[fn]} 与 {full}）")
            seen[fn] = full
            plan.append((fn, full))
    if not plan:
        raise StackError(f"语料目录是空的: {corpus_dir}（先跑物化脚本的 --output-dir）")
    return plan


def port_open(host: str, port: int) -> bool:
    """端口上有没有人在监听（一次 TCP 连接试探）。"""
    import socket
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except OSError:
        return False


def foreign_service_problem(occupied: bool, container_ids: str) -> str | None:
    """端口被占、却没有这套栈的容器：占着的是别的服务，不能拿来当被测对象。"""
    if occupied and not container_ids.strip():
        return (f"端口 {STACK_PORT} 已被别的服务占用，而它不是评测栈的容器——"
                f"换个端口（环境变量 KB_EVAL_STACK_PORT）或先停掉它")
    return None


# 评测栈的容器名：<项目名>-kb-mcp-1、<项目名>-kb-tier0-1。只认这个形状——
# 别的容器名也可能以 kb-eval- 开头（如评测向量库容器 kb-eval-pg），那不是评测栈。
_STACK_CONTAINER = re.compile(r"^(?P<project>" + re.escape(EVAL_PREFIX) + r".+)-kb-(?:mcp|tier0)-\d+$")


def other_eval_projects(st: Stack, container_names: list) -> list:
    """除这套栈之外、还在运行的评测栈。只认评测栈自己形状的容器名。"""
    out = []
    for name in container_names:
        m = _STACK_CONTAINER.match(name)
        if not m:
            continue
        project = m.group("project")
        if is_eval_project(project) and project != st.project and project not in out:
            out.append(project)
    return out


def _running_containers() -> list:
    return [ln.split()[0] for ln in docker("ps", "--format", "{{.Names}}").splitlines() if ln.strip()]


def stop_other_eval_stacks(st: Stack, container_names: list) -> list:
    """一次只起一套：端口上跑着别的评测栈时先停掉它（compose down，数据卷与数据库保留）。

    只碰 kb-eval- 开头的项目，且不含这套栈自己。返回停掉的项目名。
    """
    stopped = []
    for project in other_eval_projects(st, container_names):
        deploy = os.path.join(EVALS, ".tmp", "stack", project)
        if os.path.isdir(deploy):
            _run(["docker", "compose", "-p", project, "down"], cwd=deploy)
        else:  # 没有部署目录的残留容器（部署目录被手工清过）：只删这个项目自己形状的容器
            ids = [n for n in container_names
                   if (m := _STACK_CONTAINER.match(n)) and m.group("project") == project]
            if ids:
                _run(["docker", "rm", "-f", *ids])
        stopped.append(project)
    return stopped


def needs_sync(status: dict) -> bool:
    """要不要显式调一次 kb_sync：还没有快照（首建），或者有没同步完的改动。"""
    return not status.get("snapshot_ready") or bool(status.get("backlog_changes"))


# kb_sync 的状态分三类（值域见产品端 kb_scan 的说明）
_SYNC_DONE = ("ok", "noop", "bootstrapped")          # 做完了（bootstrapped 是首建完成）
_SYNC_TRANSIENT = ("pending", "debounce", "held")    # 一时做不了：到时被中断、树未静默、锁被占
_SYNC_REJECTED = ("stalled", "error", "needs_bootstrap")   # 换模拦截、自检失败、无快照


def first_build(admin: KbClient, max_attempts: int = 5, poll_interval: float = 5.0) -> dict:
    """首建向量。做完的状态直接返回；一时做不了的状态（到时被中断、树未静默、锁被占）
    等一会儿重调，重试有限次；要停下的状态（换模、自检失败）立刻报错。"""
    for _attempt in range(1, max_attempts + 1):
        out = admin.call("kb_sync")
        status = out.get("status")
        if status in _SYNC_DONE:
            return out
        if status not in _SYNC_TRANSIENT:
            raise StackError(f"kb_sync 返回 {status}: {out.get('note') or out.get('message') or out}")
        time.sleep(poll_interval)
    raise StackError(f"kb_sync 调了 {max_attempts} 次仍没有做完（每次都返回 pending/debounce/held），"
                     f"仍未完成")


def ensure_tokens(st: Stack) -> Tokens:
    """这套栈可用的 token：登记过且还有效就用；没有或失效（数据卷被清过）就重发。"""
    tokens = load_tokens(st)
    if tokens is not None and tokens_work(st, tokens):
        return tokens
    tokens = issue_tokens(st)
    save_tokens(st, tokens)
    return tokens


# ---------- 外部命令 ----------

def _run(cmd: list, *, check: bool = True, cwd: str | None = None,
         redact: tuple = ()) -> tuple[int, str]:
    """跑一个外部命令，返回 (退出码, 标准输出)。check 时非零退出抛 StackError。

    redact 里的字符串（token）不会出现在错误信息里——命令行与命令的输出里都隐去。
    """
    def scrub(text: str) -> str:
        for secret in redact:
            if secret:
                text = text.replace(secret, "<已隐去>")
        return text

    shown = " ".join("<已隐去>" if part in redact else part for part in cmd)[:300]
    try:
        proc = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        raise StackError(f"命令起不来 {cmd[0]}: {e}") from None
    tail = scrub(proc.stderr.strip())[-800:] or scrub(proc.stdout.strip())[-800:]
    if check and proc.returncode != 0:
        raise StackError(f"命令失败（退出码 {proc.returncode}）: {shown}\n{tail}")
    return proc.returncode, proc.stdout


def docker(*args: str, check: bool = True) -> str:
    return _run(["docker", *args], check=check)[1]


def compose(st: Stack, *args: str, redact: tuple = ()) -> str:
    """在这套栈的部署目录下跑 docker compose；只操作评测栈自己的项目。

    命令行里带 token 时经 redact 传进来，失败时的错误信息里不会出现它。
    """
    if not is_eval_project(st.project):
        raise StackError(f"拒绝操作 compose 项目 {st.project}：runner 只操作 kb-eval- 开头的项目")
    if not os.path.isdir(st.deploy_dir):
        raise StackError(f"评测栈 {st.project} 还没有起过（没有部署目录 {st.deploy_dir}）")
    return _run(["docker", "compose", "-p", st.project, *args], cwd=st.deploy_dir,
                redact=redact)[1]


def build_image(repo: str, tag: str = IMAGE_TAG) -> str:
    """从工作区构建评测镜像，返回镜像编号。有层缓存时很快。"""
    _run(["docker", "build", "-f", os.path.join(repo, "devops", "Dockerfile"), "-t", tag, repo],
         cwd=repo)
    return image_key(tag)


def image_key(tag: str = IMAGE_TAG) -> str:
    """镜像编号：image ID 的前 12 位。服务端代码变了它就变。"""
    return docker("image", "inspect", "--format", "{{.Id}}", tag).strip().split(":", 1)[-1][:12]


def image_contains(tag: str, path: str) -> bool:
    code, _ = _run(["docker", "run", "--rm", "--entrypoint", "sh", tag, "-c", f"test -e '{path}'"],
                   check=False)
    return code == 0


def git_commit(repo: str) -> str:
    """工作区的提交号；服务端代码（mcp/kb）有未提交改动时加 +dirty。"""
    commit = _run(["git", "rev-parse", "--short", "HEAD"], cwd=repo)[1].strip()
    dirty = _run(["git", "status", "--porcelain", "--", "mcp/kb"], cwd=repo)[1].strip()
    return f"{commit}+dirty" if dirty else commit


def _git_status(repo: str) -> str:
    return _run(["git", "status", "--porcelain"], cwd=repo)[1]


# ---------- 起栈 ----------

def embedding_config() -> dict:
    """宿主上的嵌入配置：环境变量 KB_EMBEDDING_CONFIG 指向的文件，没有就是仓库里本机的实配。"""
    p = os.environ.get("KB_EMBEDDING_CONFIG") or os.path.join(REPO, "mcp", "kb", "embedding.json")
    if not os.path.exists(p):
        raise StackError(f"找不到嵌入配置 {p}：设 KB_EMBEDDING_CONFIG 指向 embedding.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_deploy_files(st: Stack, repo: str, pg: dict, embedding_cfg: dict) -> None:
    """部署目录：仓库 compose 的逐字节副本、override、.env、secrets/embedding.json。"""
    d = st.deploy_dir
    os.makedirs(os.path.join(d, "secrets"), exist_ok=True)
    shutil.copyfile(os.path.join(repo, "devops", "docker-compose.yml"),
                    os.path.join(d, "docker-compose.yml"))
    with open(os.path.join(d, "docker-compose.override.yml"), "w", encoding="utf-8", newline="\n") as f:
        f.write(override_yaml(IMAGE_TAG, STACK_PORT))
    with open(os.path.join(d, ".env"), "w", encoding="utf-8", newline="\n") as f:
        f.write(env_file_contents(pg, st.db_name))
    cfg = container_embedding_config(embedding_cfg)
    cfg.pop("_comment", None)
    with open(os.path.join(d, "secrets", "embedding.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)


def _connect(pg: dict, dbname: str):
    import psycopg2  # 惰性 import——评测环境之外不必装

    return psycopg2.connect(host=pg["host"], port=int(pg["port"]), dbname=dbname,
                            user=pg["user"], password=pg["password"] or None, connect_timeout=8)


def _admin_connection(pg: dict):
    try:
        conn = _connect(pg, pg["name"])
    except Exception as e:  # psycopg2 的连接错误与套接字错误都收口成一种说明
        raise StackError(f"连不上评测向量库 {pg['host']}:{pg['port']}/{pg['name']}（{e}）。"
                         f"确认 kb-eval-pg 在运行（docker start kb-eval-pg），"
                         f"并已 source tests/evals/.tmp/deploy-local.env") from None
    conn.autocommit = True
    return conn


def ensure_database(st: Stack, pg: dict) -> None:
    """这套栈自己的数据库：没有就建；pgvector 的向量扩展装进 pg_catalog（DEPLOY.md A4）。"""
    conn = _admin_connection(pg)
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (st.db_name,))
        if cur.fetchone() is None:
            cur.execute(f'CREATE DATABASE "{st.db_name}"')
    finally:
        conn.close()
    try:
        conn = _connect(pg, st.db_name)
    except Exception as e:
        raise StackError(f"刚建的库 {st.db_name} 连不上: {e}") from None
    conn.autocommit = True
    try:
        conn.cursor().execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA pg_catalog")
    except Exception as e:
        raise StackError(f"在 {st.db_name} 里装 vector 扩展失败（需要该账号是数据库超级用户，"
                         f"见 DEPLOY.md A4）: {e}") from None
    finally:
        conn.close()


def drop_database(st: Stack, pg: dict) -> None:
    conn = _admin_connection(pg)
    try:
        conn.cursor().execute(f'DROP DATABASE IF EXISTS "{st.db_name}" WITH (FORCE)')
    finally:
        conn.close()


def issue_tokens(st: Stack) -> Tokens:
    """生成两个随机 token，经容器里的 auth.py 登记为成员与管理员。"""
    tokens = Tokens(member=secrets.token_hex(32), admin=secrets.token_hex(32))
    for role, token in (("member", tokens.member), ("admin", tokens.admin)):
        compose(st, "exec", "-T", "kb-mcp", "python", "mcp/kb/auth.py", "add",
                identity(role), token, "--scope", role, redact=(token,))
    return tokens


def tokens_work(st: Stack, tokens: Tokens) -> bool:
    try:
        admin_client(st, tokens).call("kb_status")
        return True
    except KbClientError as e:
        if e.code == 401:
            return False
        raise


def admin_client(st: Stack, tokens: Tokens) -> KbClient:
    return KbClient(st.base_url, tokens.admin, identity("admin"))


def member_client(st: Stack, tokens: Tokens) -> KbClient:
    return KbClient(st.base_url, tokens.member, identity("member"))


def wait_healthy(st: Stack, timeout: float = 180.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if healthz(st.base_url, timeout=3):
            return
        time.sleep(2)
    logs = _run(["docker", "compose", "-p", st.project, "logs", "--tail", "40", "kb-mcp"],
                check=False, cwd=st.deploy_dir)[1]
    raise StackError(f"评测栈 {st.project} 没有在 {timeout:.0f} 秒内起来（{st.base_url}）。"
                     f"kb-mcp 日志尾部:\n{logs[-1500:]}")


def up(st: Stack, repo: str) -> Tokens:
    """构建镜像、写部署文件、建库、起容器、发 token。栈已经在运行时是幂等的。

    一次只起一套：端口上跑着别的评测栈时先停掉它（数据卷与数据库保留）；占着端口的
    要是不是评测栈，就停下报错，不拿别人的服务当被测对象。
    """
    build_image(repo)
    pg = eval_pg()
    write_deploy_files(st, repo, pg, embedding_config())
    ensure_database(st, pg)
    stopped = stop_other_eval_stacks(st, _running_containers())
    if stopped:
        print(f"端口 {STACK_PORT} 上跑着另一套评测栈（{'、'.join(stopped)}），已先停掉"
              f"（数据卷与数据库保留，要用时再 up）")
    problem = foreign_service_problem(port_open("127.0.0.1", STACK_PORT),
                                      compose(st, "ps", "-q", "kb-mcp").strip())
    if problem:
        raise StackError(problem)
    # 先单独起 kb-mcp，再起其余服务：全新的数据卷第一次挂载时，由先起的那个容器完成
    # 初始化（从镜像拷入目录并设属主）；两个容器同时起会抢这一步，实测报
    # 「mkdir …/_data/state: file exists」。
    compose(st, "up", "-d", "kb-mcp")
    wait_healthy(st)
    compose(st, "up", "-d")
    return ensure_tokens(st)


def stop(st: Stack) -> None:
    """停栈：容器删掉，数据卷与数据库保留，下次 up 直接可用。"""
    compose(st, "down")


def destroy(st: Stack) -> None:
    """清栈：连数据卷与数据库一起删。"""
    compose(st, "down", "-v", "--remove-orphans")
    drop_database(st, eval_pg())
    shutil.rmtree(st.deploy_dir, ignore_errors=True)


# ---------- 装入语料与就绪 ----------

def load_corpus(st: Stack, admin: KbClient) -> dict:
    """把物化目录里的文件逐个传进库根目录。重复装入是幂等的：
    已在库里的同名同内容文件跳过；同名而内容不同报错停下。"""
    uploaded = skipped = 0
    for name, full in upload_plan(st.corpus_dir):
        with open(full, "rb") as f:
            data = f.read()
        try:
            admin.upload(name, data, library=LIBRARY)
            uploaded += 1
        except KbClientError as e:
            if e.code != 409:
                raise
            if e.extra.get("current_sha256") != hashlib.sha256(data).hexdigest():
                raise StackError(f"库里已有同名而内容不同的文件: {name}") from None
            skipped += 1
    return {"uploaded": uploaded, "skipped": skipped}


def library_files(client: KbClient) -> list:
    out = client.call("kb_glob", pattern="*", limit=1000000)
    return sorted(f["path"] for f in (out.get("files") or []) if isinstance(f, dict))


def chunk_paths(st: Stack, pg: dict) -> tuple:
    """向量库里出现过的文件路径 → (路径集合, 没查成的原因)。库或表还没建、连不上时原因是异常原文，
    就绪核对据此如实说「查不了向量库」，不把没查到说成没有 chunk。"""
    try:
        conn = _connect(pg, st.db_name)
    except Exception as e:
        return set(), f"{e}"
    try:
        cur = conn.cursor()
        cur.execute("SELECT DISTINCT path FROM chunks")
        return {row[0] for row in cur.fetchall()}, ""
    except Exception as e:
        return set(), f"{e}"
    finally:
        conn.close()


def _goldens(dataset: str) -> list:
    with open(os.path.join(EVALS, "datasets", f"{dataset}.json"), encoding="utf-8") as f:
        return json.load(f)


def resolve_expected(st: Stack, admin: KbClient, read=None) -> dict:
    """按正文指纹把每道题的期望文档解析成库里的现路径（B 态：按裸文件名定位）。"""
    docs = docs_by_golden(_goldens(st.dataset), load_manifest(st))
    return resolve_b(docs, read if read is not None else reader(admin))


def readiness(st: Stack, admin: KbClient, pg: dict, resolved: dict | None = None) -> list:
    """B 态就绪核对；解析结果顺带落盘，评测套件与分析件读它。返回不符之处。"""
    manifest = load_manifest(st)
    if resolved is None:
        resolved = resolve_expected(st, admin)
    save(resolved, resolved_path(st.dataset, st.state))
    chunks, db_problem = chunk_paths(st, pg)
    return readiness_problems(admin.call("kb_status"), len(library_files(admin)), len(manifest),
                              chunks,
                              [os.path.basename(k.replace("\\", "/")) for k in manifest],
                              len(missing_docs(resolved)), db_problem)


def ensure_ready(st: Stack, repo: str) -> Tokens:
    """起栈、装入语料、必要时首建向量、核对就绪。任何一步不过都抛 StackError。"""
    if st.state != "b":
        raise StackError("C 态在第二步交付：建库会话与 C 态就绪核对还没有实现")
    tokens = up(st, repo)
    admin = admin_client(st, tokens)
    load_corpus(st, admin)
    # 还没有快照（首建），或者改了语料重传之后还有没同步完的改动：显式调 kb_sync。
    # 写后即触的后台同步可能正占着锁，所以给足重试预算（约 6 分钟），不把「正在同步」误报成未就绪。
    if needs_sync(admin.call("kb_status")):
        first_build(admin, max_attempts=72)
    problems = readiness(st, admin, eval_pg())
    if problems:
        raise StackError("B 态就绪核对未过:\n  " + "\n  ".join(problems))
    return tokens


# ---------- B 类自检 ----------

def _outside_databases(st: Stack, pg: dict) -> list:
    """评测向量库里除这套栈自己的库之外的数据库名（查不了时记下原因）。"""
    try:
        conn = _connect(pg, pg["name"])
    except Exception as e:
        return [f"查不了: {e}"]
    try:
        cur = conn.cursor()
        cur.execute("SELECT datname FROM pg_database "
                    "WHERE datname NOT IN ('template0', 'template1') AND datname <> %s",
                    (st.db_name,))
        return sorted(row[0] for row in cur.fetchall())
    except Exception as e:
        return [f"查不了: {e}"]
    finally:
        conn.close()


def _outside_snapshot(st: Stack, pg: dict) -> tuple:
    """栈外快照：不属于这套评测栈的容器（名字、编号、镜像）、数据卷名、评测向量库里的其他数据库。"""
    containers = docker("ps", "-a", "--format", "{{.Names}} {{.ID}} {{.Image}}").split("\n")
    volumes = docker("volume", "ls", "--format", "{{.Name}}").split("\n")
    keep = lambda lines: sorted(ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith(st.project))  # noqa: E731
    return keep(containers), keep(volumes), _outside_databases(st, pg)


def selfcheck_b(st: Stack, repo: str) -> list:
    """设计第三部分 B 表的逐项自检（栈已就绪时调用）。失败项的 detail 写原因。"""
    pg = eval_pg()
    results: list[CheckResult] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        results.append(CheckResult(name, bool(ok), detail))

    before = (_outside_snapshot(st, pg), _git_status(repo))

    alive, running = healthz(st.base_url), compose(st, "ps", "--status", "running", "-q").split()
    add("起栈", alive and len(running) == 2,
        f"探针{'通' if alive else '不通'}，运行中的容器 {len(running)} 个（应为 2）")

    try:
        KbClient(st.base_url, "", "").call("kb_status")
        add("鉴权真的开着", False, "不带 token 的请求居然通过了")
    except KbClientError as e:
        add("鉴权真的开着", e.code == 401, f"不带 token 的请求被拒，code={e.code}")

    tokens = ensure_tokens(st)
    admin, member = admin_client(st, tokens), member_client(st, tokens)
    ms, ad = member.call("kb_status"), admin.call("kb_status")
    add("身份对得上",
        (ms.get("scope"), ms.get("role"), ms.get("library")) == ("member", "contributor", LIBRARY)
        and (ad.get("scope"), ad.get("role")) == ("admin", "admin"),
        f"成员: scope={ms.get('scope')} role={ms.get('role')} library={ms.get('library')}；"
        f"管理员: scope={ad.get('scope')} role={ad.get('role')}")

    manifest, files = load_manifest(st), library_files(admin)
    add("装入语料", len(files) == len(manifest),
        f"库内 {len(files)} 个文件，物化清单 {len(manifest)} 条")

    resolved = resolve_expected(st, admin)
    problems = readiness(st, admin, pg, resolved)
    add("B 态就绪", not problems, "；".join(problems) or "四条判据都成立")

    derived = bare_library_problems(files)
    add("B 态没有派生物", not derived, "；".join(derived) or "没有 index.md，没有 wiki 目录")

    staged = ad.get("staged_files") or 0
    add("裸库放行", staged > 0 and not problems,
        f"staged_files={staged}，就绪核对{'通过' if not problems else '未过'}")

    again = load_corpus(st, admin)
    add("重复装入", again["uploaded"] == 0,
        f"第二次装入: 新传 {again['uploaded']} 个，跳过 {again['skipped']} 个")

    miss = missing_docs(resolved)
    add("期望路径解析", not miss,
        f"{len(miss)} 篇 missing，例如 {[p for _, p in miss[:3]]}" if miss else "零 missing")

    docs = docs_by_golden(_goldens(st.dataset), manifest)
    first = next((d for items in docs.values() for d in items if d.get("sha256")), None)
    real_read = reader(admin)
    hidden = os.path.basename(first["orig_path"]) if first else None
    lost = missing_docs(resolve_b(docs, lambda p: None if p == hidden else real_read(p)))
    add("丢文档能发现", bool(lost),
        f"把 {first['orig_path']} 当作读不到后，解析报出 missing" if lost else "模拟读不到之后解析没有报 missing")

    leak = image_contains(IMAGE_TAG, _IMAGE_LEAK_PATH)
    add("镜像", not leak, "镜像里带着本机的 mcp/kb/embedding.json" if leak
        else "镜像里没有 mcp/kb/embedding.json")

    after = (_outside_snapshot(st, pg), _git_status(repo))
    add("隔离", before[0] == after[0],
        "" if before[0] == after[0] else f"栈外的容器、数据卷或数据库前后不同:\n  前 {before[0]}\n  后 {after[0]}")
    add("仓库", before[1] == after[1],
        "" if before[1] == after[1] else "自检期间仓库里入库文件的状态变了")
    return results


# ---------- C 类自检 ----------

# 这是唯一必须用模型才能验的事：技能是否真的读得到、MCP 是否真的通。
_SELFCHECK_PROMPT = "先用 Skill 工具加载 kb:kb-retrieval，再调用 kb_status，然后只回复一行：kb_status 返回的 library 值。"


def judge_selfcheck_session(record: dict) -> tuple:
    """装配自检会话的记录 → (是否通过, 不通过的原因)。五项都成立才通过：
    开头事件核对无误、正常收尾、加载成功 kb-retrieval、成功调用 kb_status、库是 public。"""
    if record.get("assembly_error"):
        return False, f"装配不符: {record['assembly_error']}"
    if record.get("api_error"):
        return False, f"会话没有正常收尾: {record.get('stderr_tail') or ''}"
    if not record.get("skill_loaded"):
        return False, "会话没有加载成功 kb-retrieval（Skill 工具）"
    if (record.get("tools") or {}).get("mcp__kb__kb_status", 0) < 1:
        return False, "会话没有成功调用 kb_status"
    answer = record.get("answer") or ""
    if LIBRARY not in answer:
        return False, f"kb_status 返回的 library 不是 {LIBRARY}: {answer[:80]!r}"
    return True, ""


def selfcheck_c(st: Stack, tokens: Tokens, model: str, repo: str) -> CheckResult:
    """起一个只问一句的成员会话，验技能读得到、MCP 通。会话轨迹落在 .tmp/e2e/sessions/。"""
    log = os.path.join(EVALS, ".tmp", "e2e", "sessions",
                       f"selfcheck.{st.dataset}.{st.state}.{time.strftime('%Y%m%d-%H%M%S')}.jsonl")
    try:
        record = run_session(_SELFCHECK_PROMPT, role="member", model=model,
                             base_url=st.base_url, token=tokens.member, plugin_dir=repo,
                             base_env=dict(os.environ), session_log=log)
    except AssemblyError as e:
        return CheckResult("装配自检", False, f"会话起不来: {e}")
    ok, why = judge_selfcheck_session(record)
    return CheckResult("装配自检", ok, why or (
        f"技能能加载、kb_status 调得通（{record['duration_s']} 秒，"
        f"轨迹 {os.path.relpath(log, REPO).replace(chr(92), '/')}）"))


# ---------- 命令行 ----------

def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("verb", choices=["up", "stop", "destroy", "status"])
    ap.add_argument("dataset", help="数据集名，如 frames_small")
    ap.add_argument("state", nargs="?", default="b", choices=["b", "c"], help="库状态，缺省 b")
    args = ap.parse_args(argv)
    st = Stack(args.dataset, args.state)
    try:
        if args.verb == "up":
            ensure_ready(st, REPO)
            print(f"评测栈 {st.project} 已就绪：{st.base_url}（库 {st.db_name}）")
        elif args.verb == "stop":
            stop(st)
            print(f"评测栈 {st.project} 已停（数据卷与数据库保留）")
        elif args.verb == "destroy":
            destroy(st)
            print(f"评测栈 {st.project} 已清（连数据卷与数据库）")
        else:
            running = compose(st, "ps", "--status", "running", "-q").split() \
                if os.path.isdir(st.deploy_dir) else []
            print(f"评测栈 {st.project}：探针{'通' if healthz(st.base_url) else '不通'}，"
                  f"运行中的容器 {len(running)} 个，"
                  f"token{'已登记' if load_tokens(st) else '未登记'}")
    except StackError as e:
        print(f"✖ {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
