# -*- coding: utf-8 -*-
"""会话装配、开头事件核对、轨迹解析。

评测起的每一个会话都按真实成员（或管理员）会话的四样东西装配，且只带这四样：
- 常驻指引：仓库里 platform/agent-md/ 的文件，原样经 --append-system-prompt-file 传入；
- 技能：kb 插件，经 --plugin-dir 指向仓库根（会话读的就是工作区里的现行文本）；
- 工具：经 MCP 连评测栈（--mcp-config 当次生成、--strict-mcp-config），内置工具收窄到
  Read/Grep/Glob/Skill；
- 模型：--model 显式指定，没有缺省值。

宿主的状态一律不带：每题一个全新的空目录作 CLAUDE_CONFIG_DIR（宿主的插件、技能、
记忆、凭据都不进会话），工作目录是仓库之外的空目录。配置目录是空的，所以认证与模型
映射必须由调用方经环境变量传入（session_env）。

每个会话开头有一个 system/init 事件，列出实际加载的插件、技能、工具、模型、工作目录——
verify_init 拿它逐条核对，不符即记下原因（调用方据此停下），不存在静默降级。

实测依据（Claude Code 2.1.331，2026-12-01）：--bare 精简模式挡不住宿主插件、还拿走了
加载技能用的 Skill 工具，不能用；全新的 CLAUDE_CONFIG_DIR 加 --plugin-dir 能把宿主状态
隔离干净。
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Mapping

_HERE = os.path.dirname(os.path.abspath(__file__))
EVALS = os.path.normpath(_HERE)
REPO = os.path.normpath(os.path.join(EVALS, "..", ".."))

import sys  # noqa: E402

sys.path.insert(0, _HERE)
from stack_layout import identity  # noqa: E402

GUIDE_DIR = os.path.join(REPO, "platform", "agent-md")
GUIDES = {"member": "成员版-Agent.md", "admin": "管理员版-Agent.md"}

KB_PREFIX = "mcp__kb__"
BUILTIN_TOOLS = "Read,Grep,Glob,Skill"
# 成员（member scope）的只读检索动词；管理员在成员的基础上增加写回动词与管理面工具
MEMBER_KB_TOOLS = ("kb_status", "kb_search", "kb_tags", "kb_reindex",
                   "kb_ls", "kb_glob", "kb_grep", "kb_read")
ADMIN_EXTRA_KB_TOOLS = ("kb_write", "kb_edit", "kb_scan", "kb_sync", "kb_extract", "kb_move",
                        "kb_delete", "kb_create_library", "kb_list_libraries")
REQUIRED_SKILLS = ("kb:kb-retrieval", "kb:kb-ingest", "kb:kb-library")
LOCAL_TOOLS = ("Read", "Grep", "Glob")

# 检索轮的用户消息：只有题目与输出格式（仪器），不点名技能——走不走技能由常驻指引管，
# 会话有没有加载技能是观测量。
RETRIEVAL_PROMPT = (
    "{question}\n\n"
    "请查知识库回答。输出格式（严格遵守）：\n"
    "1. 答案正文；\n"
    "2. 单独一行 [CITATIONS]，随后每行一条引用：路径#标题路径#行号范围"
    "（路径用 kb 工具返回的库内相对路径）；\n"
    "3. 若无任何证据支撑，[CITATIONS] 后输出 NONE。")

_DENIED_MARK = "requested permissions"   # 没预先放行的调用被拒时，工具返回里的固定说法
_AUTH_KEYS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")


class AssemblyError(Exception):
    """会话装配的前提不满足（如没有可用的认证）。"""


def kb_tools(role: str) -> list[str]:
    """这个角色预先放行的 kb 工具（带 mcp__kb__ 前缀）。"""
    if role == "member":
        names = MEMBER_KB_TOOLS
    elif role == "admin":
        names = MEMBER_KB_TOOLS + ADMIN_EXTRA_KB_TOOLS
    else:
        raise ValueError(f"未知的角色: {role!r}（只有 member、admin）")
    return [KB_PREFIX + t for t in names]


def allowed_tools(role: str) -> list[str]:
    """--allowedTools 的内容：加载技能用的 Skill，加该角色的 kb 工具。"""
    return ["Skill", *kb_tools(role)]


def guide_path(role: str) -> str:
    """该角色的常驻指引文件。"""
    try:
        return os.path.join(GUIDE_DIR, GUIDES[role])
    except KeyError:
        raise ValueError(f"未知的角色: {role!r}（只有 member、admin）") from None


def mcp_config(base_url: str, token: str, identity: str) -> dict:
    """传给 --mcp-config 的内容：只挂 kb 一个服务，带 Bearer 与平台身份头。"""
    return {"mcpServers": {"kb": {
        "type": "http", "url": base_url.rstrip("/") + "/mcp",
        "headers": {"Authorization": f"Bearer {token}", "emp-user-id": identity}}}}


def build_command(claude: str, *, prompt: str, plugin_dir: str, guide: str, model: str,
                  mcp_config_path: str, role: str) -> list[str]:
    """一次会话的完整命令行。参数的顺序与取值就是装配本身，不留给调用方拼。"""
    return [claude, "-p", prompt,
            "--output-format", "stream-json", "--verbose",
            "--plugin-dir", plugin_dir,
            "--append-system-prompt-file", guide,
            "--model", model,
            "--tools", BUILTIN_TOOLS,
            "--allowedTools", ",".join(allowed_tools(role)),
            "--strict-mcp-config", "--mcp-config", mcp_config_path,
            "--permission-prompts", "none",
            "--no-session-persistence"]


def resolve_claude() -> str:
    """claude CLI 可执行路径。Windows npm 形态的 claude.CMD 壳经 cmd.exe %* 转发
    参数，多行提示词的引号会被改写——实测后续 --mcp-config/--output-format 被
    吞，会话失去 MCP 与 stream-json（模型自报 kb 工具不可用、stdout 退纯文本）。
    解析壳内声明的 claude.exe 直调绕开 cmd.exe；原生 .exe 与 Linux 直名不受影响。"""
    exe = shutil.which("claude")
    if not exe or exe.lower().endswith(".exe"):
        return exe or "claude"
    if exe.lower().endswith((".cmd", ".bat")):
        try:
            with open(exe, encoding="utf-8", errors="replace") as f:
                m = re.search(r'"([^"]+\.exe)"', f.read())
            if m:  # 壳内 %dp0% 即壳所在目录
                cand = os.path.normpath(m.group(1).replace("%dp0%", os.path.dirname(exe)))
                if os.path.exists(cand):
                    return cand
        except OSError:
            pass
    return exe


def load_settings_env(path: str | None = None) -> dict:
    """用户自己的 Claude 设置里 env 块的内容（网关地址、认证、模型映射）；文件不存在给空字典。"""
    p = path or os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    env = data.get("env") if isinstance(data, dict) else None
    return {k: str(v) for k, v in env.items()} if isinstance(env, dict) else {}


def session_env(base_env: Mapping[str, str], settings_env: Mapping[str, str]) -> dict:
    """会话进程的环境变量：不带宿主会话的 CLAUDE* 变量；认证与模型映射由这里显式给。

    ANTHROPIC_* 与 API_TIMEOUT_MS 以 base_env 优先、settings_env 补缺。
    两边都没有认证就停下——配置目录是空的，会话没有办法自己找到凭据。
    """
    env = {k: v for k, v in base_env.items() if not k.startswith("CLAUDE")}
    for k, v in settings_env.items():
        if (k.startswith("ANTHROPIC_") or k == "API_TIMEOUT_MS") and k not in env:
            env[k] = v
    if not any(env.get(k) for k in _AUTH_KEYS):
        raise AssemblyError(
            "会话没有可用的认证：会话的配置目录是空的，认证必须经环境变量传入"
            "（ANTHROPIC_AUTH_TOKEN 或 ANTHROPIC_API_KEY，取自运行环境或 "
            "~/.claude/settings.json 的 env 块）")
    return env


@dataclass(frozen=True)
class Expectation:
    """一个会话应当呈现的样子：技能来自哪个目录、在哪个目录工作、配置目录在哪、
    用哪个模型、什么角色。env 是会话进程的环境（核对模型别名时查网关映射）。"""

    plugin_dir: str
    work_dir: str
    config_dir: str
    model: str
    role: str
    env: Mapping[str, str]


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _under(path, root: str) -> bool:
    """path 是否落在 root 目录之下（盘符不同等无法比较时按「不在」处理）。"""
    try:
        return os.path.commonpath([_norm(path), _norm(root)]) == _norm(root)
    except ValueError:
        return False


def verify_init(init: dict | None, exp: Expectation) -> list[str]:
    """拿会话开头的事件逐条核对装配，返回不符之处（空列表表示通过）。

    核对的是「技能能被加载」「工具在」「模型对」——会话有没有真的去加载技能是观测量，
    不在这里判。
    """
    if not isinstance(init, dict):
        return ["没有会话开头事件"]
    problems: list[str] = []
    plugins = [p for p in (init.get("plugins") or []) if isinstance(p, dict)]
    kb_plugins = [p for p in plugins if p.get("name") == "kb"]
    if len(kb_plugins) != 1 or _norm(kb_plugins[0].get("path", "")) != _norm(exp.plugin_dir):
        problems.append(f"kb 插件不是来自指定的仓库目录（应为 {exp.plugin_dir}）: "
                        + json.dumps(kb_plugins, ensure_ascii=False))
    # 除 kb 之外只许有运行时自带的插件（path 为 builtin）：宿主装的插件不管从哪个目录来都不该有
    cache_root = os.path.expanduser("~/.claude/plugins/cache")
    for p in plugins:
        path = str(p.get("path") or "")
        if p.get("name") != "kb" and path != "builtin":
            where = "来自宿主缓存" if _under(path, cache_root) else path
            problems.append(f"带了不该带的插件: {p.get('name')}（{where}）")

    skills = init.get("skills") or []
    lacking = [s for s in REQUIRED_SKILLS if s not in skills]
    if lacking:
        problems.append("开头事件的技能清单缺少: " + "、".join(lacking))

    accepted = {exp.model, exp.env.get(f"ANTHROPIC_DEFAULT_{exp.model.upper()}_MODEL")}
    if init.get("model") not in accepted:
        problems.append(f"模型不符: 指定 {exp.model}，实际 {init.get('model')}")

    if _norm(init.get("cwd", "")) != _norm(exp.work_dir):
        problems.append(f"工作目录不符: 应为 {exp.work_dir}，实际 {init.get('cwd')}")

    servers = [s for s in (init.get("mcp_servers") or []) if isinstance(s, dict)]
    if not any(s.get("name") == "kb" and s.get("status") == "connected" for s in servers):
        problems.append("kb 未连接: " + json.dumps(servers, ensure_ascii=False))

    lacking = sorted({"Skill", *LOCAL_TOOLS, *kb_tools(exp.role)} - set(init.get("tools") or []))
    if lacking:
        problems.append("开头事件的工具清单缺少: " + "、".join(lacking))

    mem = init.get("memory_paths")
    if isinstance(mem, dict):
        paths = [v for v in mem.values() if isinstance(v, str)]
    elif isinstance(mem, (list, tuple)):
        paths = [v for v in mem if isinstance(v, str)]
    else:
        paths = [mem] if isinstance(mem, str) else []
    problems += [f"记忆目录落在临时配置目录之外: {p}" for p in paths if not _under(p, exp.config_dir)]
    return problems


@dataclass
class StreamStats:
    """一条会话轨迹（stream-json 原始 stdout）解析出的观测量。"""

    answer: str | None
    tools: dict                 # 调用成功的次数，按工具名
    denied: dict                # 因没有预先放行而被拒绝的调用次数
    errors: dict                # 其他失败的调用次数
    skill_loads: list           # 加载成功过的技能名
    init: dict | None           # 开头事件
    result: dict | None         # 结尾事件
    api_error: bool             # 没有正常收尾（模型接口错误、CLI 中途退出等）

    @property
    def skill_loaded(self) -> bool:
        """是否加载成功过 kb-retrieval。"""
        return "kb:kb-retrieval" in self.skill_loads

    @property
    def cost_usd(self):
        return self.result.get("total_cost_usd") if isinstance(self.result, dict) else None

    @property
    def usage(self):
        return self.result.get("usage") if isinstance(self.result, dict) else None


def _result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return "" if content is None else str(content)


def parse_stream(raw: str) -> StreamStats:
    """stream-json 事件流 → 观测量。逐行容错非 JSON 行（CLI 可能混入横幅）。

    一次调用算成功、被拒还是失败，看它的 tool_result：is_error 且文本含
    「requested permissions」记被拒，其余 is_error 记失败，否则记成功。
    """
    names: dict[str, str] = {}            # tool_use id → 工具名
    pending_skills: dict[str, str] = {}   # tool_use id → 要加载的技能名
    tools, denied, errors, skill_loads = {}, {}, {}, []
    init = result = None
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        kind = e.get("type")
        if kind == "system" and e.get("subtype") == "init":
            init = e
        elif kind == "assistant":
            msg = e.get("message")
            for blk in ((msg.get("content") or []) if isinstance(msg, dict) else []):
                if isinstance(blk, dict) and blk.get("type") == "tool_use":
                    name = blk.get("name", "?")
                    names[blk.get("id")] = name
                    if name == "Skill" and isinstance(blk.get("input"), dict):
                        pending_skills[blk.get("id")] = str(blk["input"].get("skill"))
        elif kind == "user":
            # message 可能是对象也可能是字符串；tool_result 在 message.content 里
            msg = e.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            for blk in (content if isinstance(content, list) else []):
                if not (isinstance(blk, dict) and blk.get("type") == "tool_result"):
                    continue
                tid = blk.get("tool_use_id")
                name = names.get(tid, "?")
                if blk.get("is_error"):
                    text = _result_text(blk.get("content"))
                    bucket = denied if _DENIED_MARK in text else errors
                    bucket[name] = bucket.get(name, 0) + 1
                else:
                    tools[name] = tools.get(name, 0) + 1
                    if tid in pending_skills:
                        skill_loads.append(pending_skills.pop(tid))
        elif kind == "result":
            result = e
    answer = result.get("result") if isinstance(result, dict) else None
    return StreamStats(answer=answer if isinstance(answer, str) else None,
                       tools=tools, denied=denied, errors=errors, skill_loads=skill_loads,
                       init=init, result=result,
                       api_error=not (isinstance(result, dict) and result.get("subtype") == "success"))


def efficiency(tools: dict) -> dict:
    """效率轴四项（设计第一部分第 5 条的口径），只数调用成功的。"""
    def count(*names: str) -> int:
        return sum(tools.get(KB_PREFIX + n, 0) for n in names)
    return {"probe": count("kb_glob", "kb_grep", "kb_ls"),
            "read": count("kb_read"),
            "search": count("kb_search"),
            "local": sum(tools.get(t, 0) for t in LOCAL_TOOLS)}


def should_persist(record: dict) -> bool:
    """只有干净的会话才进结果文件：装配无误、CLI 正常退出、正常收尾。其余下次运行重试。

    落了盘的记录会被当缓存、同一道题不再重跑——所以退出码非零的会话也不能落，
    哪怕轨迹里恰好有一条 success 结尾。
    """
    return (record.get("returncode") == 0 and not record.get("api_error")
            and record.get("assembly_error") is None)


def assembly_block(init: dict, *, image_key: str, git_commit: str, skill_fp: str, guide_fp: str,
                   requested_model: str) -> dict:
    """结果记录里的装配信息：这个会话实际跑在什么上面。"""
    return {"requested_model": requested_model,
            "model": init.get("model"),
            "cli": init.get("claude_code_version"),
            "image_key": image_key,
            "git_commit": git_commit,
            "skill_fp": skill_fp,
            "guide_fp": guide_fp,
            "plugins": [{"name": p.get("name"), "path": p.get("path")}
                        for p in (init.get("plugins") or []) if isinstance(p, dict)]}


def run_session(prompt: str, *, role: str, model: str, base_url: str, token: str, plugin_dir: str,
                base_env: Mapping[str, str], session_log: str | None = None,
                timeout: int = 420) -> dict:
    """起一个会话并返回它的记录（先核对开头事件，不符写进 assembly_error）。

    每次调用新建一个配置目录和一个工作目录，用完删除；MCP 配置写在配置目录里，
    随目录一起消失（token 不落别处）。session_log 给了就先把原始 stdout 落盘。
    """
    cfg = tempfile.mkdtemp(prefix="kb-eval-cfg-")
    work = tempfile.mkdtemp(prefix="kb-eval-work-")
    try:
        env = session_env(base_env, load_settings_env())
        env["CLAUDE_CONFIG_DIR"] = cfg
        mcp_path = os.path.join(cfg, "mcp.json")
        with open(mcp_path, "w", encoding="utf-8") as f:
            json.dump(mcp_config(base_url, token, identity(role)), f, ensure_ascii=False)
        exp = Expectation(plugin_dir=plugin_dir, work_dir=work, config_dir=cfg, model=model,
                          role=role, env=env)
        cmd = build_command(resolve_claude(), prompt=prompt, plugin_dir=plugin_dir,
                            guide=guide_path(role), model=model, mcp_config_path=mcp_path,
                            role=role)
        t0 = time.monotonic()
        timed_out = False
        launch_error = ""      # CLI 本身没起来（可执行文件不存在等）时的原因
        try:
            proc = subprocess.run(cmd, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
            out, err, rc = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as e:
            timed_out, rc = True, -1
            out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        except OSError as e:   # 可执行文件不存在之类：记成装配错误，不以 traceback 收场
            out, err, rc = "", f"claude CLI 起不来: {e}", -1
            launch_error = f"claude CLI 起不来: {e}"
        duration = round(time.monotonic() - t0, 1)
        if session_log:
            os.makedirs(os.path.dirname(session_log), exist_ok=True)
            with open(session_log, "w", encoding="utf-8") as f:
                f.write(out)
        stats = parse_stream(out)
        problems = verify_init(stats.init, exp)
        if launch_error:
            problems.append(launch_error)
        return {"returncode": rc, "timed_out": timed_out, "duration_s": duration,
                "answer": stats.answer, "tools": stats.tools, "denied": stats.denied,
                "errors": stats.errors, "skill_loaded": stats.skill_loaded,
                "efficiency": efficiency(stats.tools), "api_error": stats.api_error,
                "init": stats.init, "cost_usd": stats.cost_usd, "usage": stats.usage,
                "assembly_error": "；".join(problems) if problems else None,
                "stderr_tail": err.strip()[-300:]}
    finally:
        _remove_temp_dir(cfg)
        _remove_temp_dir(work)


def _remove_temp_dir(path: str) -> None:
    """删掉会话用过的临时目录。没删掉时要说出来——配置目录里留着带 token 的 MCP 配置。"""
    shutil.rmtree(path, ignore_errors=True)
    if os.path.exists(path):
        print(f"警告：临时目录没有删掉，里面有当次生成的 MCP 配置（含 token），请手动删除: {path}",
              flush=True)
