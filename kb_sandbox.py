# -*- coding: utf-8 -*-
"""kb 评测沙箱——环境变量先行隔离的临时 KB 实例。

纪律（来自 kbenv.py 的路径权威性）：kb 所有模块在 import 时解析路径
（env > ~/.kb/config.json > 仓库默认），本机存在部署锚点 config.json，
因此沙箱必须**路径变量全部显式设置**——缺任何一个都会静默漏到部署库，
造成真实库被评测污染。

隔离形态（openGauss 整体迁移定案后）：路径键管 knowledge/ 与 state/ 文件；
向量库隔离靠**数据库侧的 schema 机制**——沙箱在评测库内为每个数据集建一个
同名 schema（CREATE SCHEMA），连接经 PGOPTIONS 的 search_path 指过去，
测完 DROP SCHEMA CASCADE。生产代码（mcp/kb/）对此零感知、零改动：
KB_PG_* 与 PGOPTIONS 都是客户端侧标准 libpq 语义。

前置资源（一次性，DBA 提供）：专用评测库（如 kb_eval）+ 本账号库内全权；
或等效的 schema 建删权限。未就绪时沙箱报错并指名缺什么。

所有 kb 模块的 import 一律放在方法内（env 先行）；本模块顶层只 import stdlib。
建库走子进程 rebuild_vectors.py（索引侧写库唯一入口），快照由 scan 模块
（stdlib-only，import 安全）直接产出。
"""

import json
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(_HERE, "..", ".."))
MCP_KB = os.path.join(REPO, "mcp", "kb")
TMP_ROOT = os.path.join(_HERE, ".tmp")

# 与 kbenv._ENV_KEYS 的路径键一致（全设才不漏到 config.json 部署锚点）
_ENV_KEYS = ("KB_ROOT", "KB_SNAPSHOT", "KB_LOCK",
             "KB_EMBEDDING_CONFIG", "KB_ENV_FILE")

# 提取引擎配置键（无独立配置文件，见 mcp/kb/extract.py；base_url 设了即已配置）
EXTRACT_ENV_KEYS = ("KB_EXTRACT_BASE_URL", "KB_EXTRACT_API_KEY")

PLACEHOLDER_CFG = {"provider": "placeholder", "model": "bag-of-words-hash-64"}


def _read_deployment(rel: str, loader):
    cfg_path = os.environ.get(
        "KB_CONFIG", os.path.join(os.path.expanduser("~"), ".kb", "config.json"))
    try:
        with open(cfg_path, encoding="utf-8") as f:
            data_root = json.load(f).get("data_root")
        if not data_root:
            return None
        with open(os.path.join(data_root, rel), encoding="utf-8") as f:
            return loader(f)
    except (OSError, json.JSONDecodeError):
        return None


def real_embedding_config() -> dict | None:
    """读部署形态实配的 embedding.json（经 ~/.kb/config.json 的 data_root 定位）。"""
    return _read_deployment(os.path.join("state", "embedding.json"), json.load)


def real_extraction_env() -> dict:
    """读部署形态实配的 KB_EXTRACT_*（state/.env 的行，提取引擎无独立配置文件）；
    base_url 未设（未配置态）返回 {}——调用方按"提取引擎未配置"处理
    （评测跳过提取链，非故障）。"""
    content = _read_deployment(os.path.join("state", ".env"), lambda f: f.read())
    out: dict[str, str] = {}
    if not content:
        return out
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key in EXTRACT_ENV_KEYS:
            out[key] = value.strip().strip("\"'")
    if not (out.get("KB_EXTRACT_BASE_URL") or "").strip():
        return {}
    return out


def deployment_db_config() -> dict | None:
    """读部署锚点的 database 块（openGauss 连接信息，键与 kbenv 的 config 解析一致）。"""
    cfg_path = os.environ.get(
        "KB_CONFIG", os.path.join(os.path.expanduser("~"), ".kb", "config.json"))
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    db = cfg.get("database")
    return db if isinstance(db, dict) else None


def readiness_error(corpus_paths: set[str], chunk_paths: set[str],
                    meta_model: str | None, want_model: str) -> str | None:
    """探针就绪判据（KTD2，纯函数）：None=就绪；否则返回未就绪原因。

    两条判据对应"探针会静默测旧向量"的两个来源：
    - 语料文件在向量库无任何 chunk（chunk 覆盖与语料树不符——切块代码
      改动后未重建，或重建半途而废）；
    - meta 的 embedding_model 与当次配置不一致（换模未重建的旧向量集）。
    路径比较统一用库内相对形（/ 分隔）——chunk 路径是 norm_rel 规范形。
    """
    if meta_model != want_model:
        return (f"向量库 meta 的 embedding_model={meta_model!r} 与当次配置 "
                f"{want_model!r} 不一致（换模未重建，库里是旧模型的向量）")
    uncovered = sorted(p for p in corpus_paths if p not in chunk_paths)
    if uncovered:
        return (f"语料 {len(uncovered)}/{len(corpus_paths)} 个文件在向量库无任何 "
                f"chunk（未重建或重建不完整）: {uncovered[:5]}"
                + ("…" if len(uncovered) > 5 else ""))
    return None


class SandboxKB:
    """一个数据集一个沙箱实例：.tmp/<name>/{knowledge,state} + 评测库内 <name> schema。

    embedding="real" 用部署实配（真实向量检索，出基线用）；
    embedding="placeholder" 用词袋哈希（离线确定性，冒烟用）。
    schema 默认取数据集名；传入已有 schema（如 wiki_harness）时用于冒烟，
    此时**不要调用 drop()**——drop() 会 DROP SCHEMA CASCADE。
    """

    def __init__(self, name: str, embedding: str = "real",
                 tmp_root: str = TMP_ROOT, schema: str | None = None):
        base = os.path.join(tmp_root, name)
        self.knowledge = os.path.join(base, "knowledge")
        self.state = os.path.join(base, "state")
        self.snapshot = os.path.join(self.state, "kb-index-snapshot.json")
        self.lock = os.path.join(self.state, "kb.lock")
        self.emb_config = os.path.join(self.state, "embedding.json")
        self.env_file = os.path.join(self.state, ".env")
        # schema 覆盖序：显式参数 > KB_EVAL_SCHEMA env > 数据集名。当前库按评测库
        # 使用时设 KB_EVAL_SCHEMA=wiki_harness（串行跑各数据集，不建新 schema）
        self.schema = schema or os.environ.get("KB_EVAL_SCHEMA") or name
        os.makedirs(self.knowledge, exist_ok=True)
        os.makedirs(self.state, exist_ok=True)

        # env 先行——在任何 kb 模块 import 之前。真实嵌入配置若由环境提供
        # （KB_EMBEDDING_CONFIG 指向现成 embedding.json，评测机无部署锚点时用），
        # 先取走原文再覆盖沙箱路径
        ambient_emb = os.environ.get("KB_EMBEDDING_CONFIG")
        for key, val in zip(_ENV_KEYS, (self.knowledge, self.snapshot,
                                        self.lock, self.emb_config,
                                        self.env_file)):
            os.environ[key] = val
        os.environ["KB_TIER0_QUIESCE"] = "0"

        # 提取引擎（环境变量面，无独立配置文件）：真实环境变量 > 部署 state/.env 的
        # KB_EXTRACT_* 行 > 未配置态。base_url 设了才算已配置；未配置时清掉全部
        # 提取键（隔离宿主残值），评测按「提取引擎未配置」跳过提取链——非故障
        extract_env = {k: os.environ[k] for k in EXTRACT_ENV_KEYS if k in os.environ}
        if not extract_env:
            extract_env = real_extraction_env()
        for key in EXTRACT_ENV_KEYS:
            os.environ.pop(key, None)
        if (extract_env.get("KB_EXTRACT_BASE_URL") or "").strip():
            for key, val in extract_env.items():
                os.environ[key] = val

        # 数据库连接（KB_PG_*）：真实环境变量优先（CI/评测机可自行覆盖），
        # 否则读部署锚点的 database 块——与 kbenv 解析序同纪律
        db_cfg = deployment_db_config() or {}
        for key, env_name in (("host", "KB_PG_HOST"), ("port", "KB_PG_PORT"),
                              ("name", "KB_PG_NAME"), ("user", "KB_PG_USER"),
                              ("password", "KB_PG_PASSWORD")):
            os.environ.setdefault(env_name, str(db_cfg.get(key, "")))
        # 向量库隔离：PGOPTIONS search_path 指向本数据集 schema（标准 libpq 语义，
        # psycopg2/psql/rebuild 子进程统一生效；生产代码零感知）。尾挂 public：
        # pgvector 扩展对象（vector 类型与距离算子）库内只装一份、在 public——
        # 不挂则 schema 内建表报 type "vector" does not exist；表仍建在首位 schema
        os.environ["PGOPTIONS"] = f"-c search_path={self.schema},public"

        if embedding == "placeholder":
            cfg = PLACEHOLDER_CFG
        elif embedding == "real":
            cfg = real_embedding_config()
            if cfg is None and ambient_emb:
                try:
                    with open(ambient_emb, encoding="utf-8") as f:
                        cfg = json.load(f)
                except (OSError, json.JSONDecodeError):
                    cfg = None
            if cfg is None:
                raise RuntimeError("未找到部署实配 embedding.json（~/.kb/config.json 的 data_root），"
                                   "且环境未提供 KB_EMBEDDING_CONFIG；或改用 embedding='placeholder'")
        else:
            raise ValueError(f"未知 embedding 模式: {embedding}")
        if embedding == "real":
            cfg.setdefault("options", {})["timeout_seconds"] = max(
                int(cfg.get("options", {}).get("timeout_seconds", 30)), 300)
        with open(self.emb_config, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)

        # 密钥：部署实配若把密钥放 state/.env（KB_EMBEDDING_API_KEY），连带复制——
        # 沙箱 KB_ENV_FILE 指向空文件时端点 401
        if embedding == "real" and not os.path.exists(self.env_file):
            env_content = _read_deployment(os.path.join("state", ".env"), lambda f: f.read())
            if env_content:
                with open(self.env_file, "w", encoding="utf-8") as f:
                    f.write(env_content)

    def extraction_configured(self) -> bool:
        """沙箱提取引擎是否已配置（评测判跳依据）：base_url 设了即已配置。
        配置是环境变量面（KB_EXTRACT_BASE_URL），沙箱 __init__ 已显式定值。"""
        return bool(os.environ.get("KB_EXTRACT_BASE_URL", "").strip())

    def inject_files(self, paths) -> list[str]:
        """把样本文件原样拷入沙箱库根（字节不动，返回库内相对路径清单）——
        非文本原件评测的语料注入（PDF/DOCX 等任何格式，提取支持域外的
        格式会由引擎报 unsupported_format，注入方自行选样）。"""
        import shutil
        rels = []
        for p in paths:
            dest = os.path.join(self.knowledge, os.path.basename(p))
            shutil.copyfile(p, dest)
            rels.append(os.path.basename(p))
        return rels

    def extract(self, paths: list[str]) -> dict:
        """kb_extract 触发模式原样调用（admin scope 上下文内直调，返回解析 dict）。"""
        sys.path.insert(0, MCP_KB)
        import server  # noqa: PLC0415  惰性 import——env 先行纪律
        return json.loads(server.kb_extract(paths=paths))

    def _corpus_rels(self):
        """语料树遍历的单一口径：库内相对路径（/ 分隔），排除 cache/scripts/assets
        目录与点开头项——corpus_files 计数与探针就绪检查的路径集都从这里取，
        排除口径不会两处漂移。"""
        for dirpath, dirnames, filenames in os.walk(self.knowledge):
            dirnames[:] = [d for d in dirnames if d not in ("cache", "scripts", "assets")
                           and not d.startswith(".")]
            for fn in filenames:
                if not fn.startswith("."):
                    rel = os.path.relpath(os.path.join(dirpath, fn), self.knowledge)
                    yield rel.replace("\\", "/")

    def corpus_files(self) -> int:
        return sum(1 for _ in self._corpus_rels())

    def _pg_connect(self):
        import psycopg2

        return psycopg2.connect(
            host=os.environ.get("KB_PG_HOST"),
            port=int(os.environ.get("KB_PG_PORT") or 5432),
            dbname=os.environ.get("KB_PG_NAME"),
            user=os.environ.get("KB_PG_USER"),
            password=os.environ.get("KB_PG_PASSWORD") or None,
            connect_timeout=8,
        )

    def probe_readiness_error(self) -> str | None:
        """探针跑分前的就绪健全检查（KTD2）：重建标记在场、语料未被 chunk
        覆盖、meta 模型与当次配置不符，任一即未就绪（返回原因；None=就绪）。
        判据本身是模块级纯函数 readiness_error；此处只负责取两侧事实——
        语料树路径集（与 corpus_files() 同排除口径）与向量库 chunk 路径集。
        """
        sys.path.insert(0, MCP_KB)
        import scan  # noqa: PLC0415  stdlib-only，import 安全；标记文件名按名镜像
        if self._rebuilding():
            return (f"重建 standoff 标记在场（{scan.REBUILD_STANDOFF_NAME}）——"
                    "库处于重建中间态")
        corpus = set(self._corpus_rels())
        import embedding as emb  # noqa: PLC0415  惰性 import——env 先行纪律
        import vecdb  # noqa: PLC0415
        with open(self.emb_config, encoding="utf-8") as f:
            want_model = emb.model_id(json.load(f))
        conn = self._pg_connect()
        try:
            cur = conn.cursor()
            cur.execute("SELECT DISTINCT path FROM chunks")
            chunk_paths = {r[0] for r in cur.fetchall()}
            meta_model = vecdb.meta_get(conn, "embedding_model")
        finally:
            conn.close()
        return readiness_error(corpus, chunk_paths, meta_model, want_model)

    def _rebuilding(self) -> bool:
        """state/ 的重建 standoff 标记在场＝一次未完成的全量重建（写者
        rebuild_vectors，文件名常量经 scan 按名镜像，KTD8）：chunks 表即使
        部分已灌也是重建中间态，不得当已建用。"""
        sys.path.insert(0, MCP_KB)
        import scan  # noqa: PLC0415  stdlib-only，import 安全
        return os.path.exists(os.path.join(self.state, scan.REBUILD_STANDOFF_NAME))

    def _built(self) -> bool:
        """库已就绪判据：本数据集 schema 内 chunks 表存在（快照积压另查）。
        重建标记在场一律未建——中断建库不能被 build() 的幂等跳过放行，
        重跑 rebuild 子进程即从检查点续跑。"""
        if self._rebuilding():
            return False
        try:
            conn = self._pg_connect()
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM information_schema.tables "
                        "WHERE table_schema=%s AND table_name='chunks'", (self.schema,))
            return cur.fetchone() is not None
        except Exception:
            return False

    def build(self, force: bool = False) -> None:
        """建 schema → 物化语料 → 快照 → 子进程全量建库。库已建且无积压时跳过（幂等）。

        跨进程互斥：pytest-xdist 多 worker 同时 import 测试模块会并发建库，
        而 rebuild_vectors 持流水线锁时撞锁即退——用 O_EXCL 建锁文件串行化，
        后来者轮询等库就绪后直接返回；15 分钟未完成按残锁强拆。
        """
        if self.corpus_files() == 0:
            raise RuntimeError(f"沙箱语料为空: {self.knowledge}——先跑物化脚本")
        if not force and self._built() and not self._backlog():
            return

        import time
        build_lock = os.path.join(self.state, "build.lock")
        deadline = time.monotonic() + 900
        while True:
            try:
                fd = os.open(build_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                if self._built() and not self._backlog():
                    return  # 建库者已完成
                if time.monotonic() > deadline:
                    os.remove(build_lock)  # 残锁强拆（进程崩溃遗留）
                    continue
                time.sleep(2)
        try:
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
        except OSError:
            pass
        try:
            # 数据集 schema 生命周期归沙箱：建→用→弃（drop()）；生产 schema 无涉。
            # 已存在的 schema（DBA 预建或冒烟借用）不要求 CREATE 权限；缺失才建，
            # 建不了即报错并指名一次性 DBA 资源——不静默降级
            conn = self._pg_connect()
            conn.autocommit = True
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name=%s",
                        (self.schema,))
            if cur.fetchone() is None:
                try:
                    cur.execute(f"CREATE SCHEMA {self.schema}")
                except Exception as e:
                    raise RuntimeError(
                        f"沙箱 schema {self.schema} 不存在且账号无建 schema 权限（{e}）。"
                        f"需 DBA 一次性提供：专用评测库（kb_eval）+ 本账号库内全权"
                        f"（推荐），或预建 {self.schema} schema 并授权。") from e
            conn.close()

            sys.path.insert(0, MCP_KB)
            import scan  # stdlib-only，import 安全；路径经环境变量已隔离
            tree = scan.scan_tree(self.knowledge)
            scan.save_snapshot(self.snapshot,
                               {rel: {"size": v["size"], "mtime": v["mtime"]}
                                for rel, v in tree.items() if v["text"]})

            proc = subprocess.run(
                [sys.executable, os.path.join(MCP_KB, "rebuild_vectors.py")],
                capture_output=True, text=True, encoding="utf-8", env=os.environ.copy())
            if proc.returncode != 0:
                raise RuntimeError(f"rebuild_vectors 失败（{proc.returncode}）:\n"
                                   f"{proc.stdout}\n{proc.stderr}")
            print(proc.stdout.strip().splitlines()[-1])
        finally:
            try:
                os.remove(build_lock)
            except OSError:
                pass

    def _backlog(self) -> bool:
        """库 vs 树 vs 快照是否有积压（快照缺失视为有积压；重建标记在场视为
        有积压——未完成重建期间树快照一致也不能算就绪）。"""
        if self._rebuilding():
            return True
        if not os.path.exists(self.snapshot):
            return True
        sys.path.insert(0, MCP_KB)
        import scan
        snap = scan.load_snapshot(self.snapshot)
        if snap is None:
            return True
        diff = scan.compare(scan.scan_tree(self.knowledge), snap)
        return bool(scan.backlog_counts(diff)["backlog_changes"])

    def drop(self) -> None:
        """测完即弃：DROP 本数据集 schema（含 chunks/meta 与索引）。
        仅用于沙箱自建 schema；传入既有 schema 的冒烟实例不要调用。"""
        conn = self._pg_connect()
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")
        conn.close()
        print(f"沙箱 schema {self.schema} 已清理")

    def search(self, query: str, limit: int = 8) -> dict:
        """kb_search 原样调用（返回解析后的 dict，hits 带 type/path/heading/行号/score）。"""
        sys.path.insert(0, MCP_KB)
        import server  # noqa: PLC0415  惰性 import——env 先行纪律
        return json.loads(server.kb_search(query, limit))

    def status(self) -> dict:
        sys.path.insert(0, MCP_KB)
        import server  # noqa: PLC0415
        return json.loads(server.kb_status())
