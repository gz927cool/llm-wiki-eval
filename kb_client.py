# -*- coding: utf-8 -*-
"""评测侧连评测栈用的客户端：调 MCP 工具、上传语料、探活。

评测脚本属于宿主侧消费方，不 import 被测的 mcp/kb——一律经 HTTP 与容器里的
kb-mcp 说话。只用标准库。地址形如 http://127.0.0.1:18081/knowbase-wikify
（不带末尾斜杠），三个端点：<地址>/mcp、<地址>/upload、<地址>/healthz。

工具的错误有两种来法，都收口成 KbClientError：
- HTTP 层直接报错（401 未带 token、409 撞名、413 超限……）；
- 工具正常返回，但返回体是 {"error": {"code": …, "note": …, …}}
  （接入动词把 404、409 一类错误包成结构化 JSON，不走协议错误）。
code 对齐 HTTP 语义；extra 是错误体里 code、note、message 以外的字段。
"""

import json
import urllib.error
import urllib.parse
import urllib.request

_PROTOCOL_VERSION = "2024-11-05"


class KbClientError(Exception):
    """连不上、被拒绝、工具报错。code 是 HTTP 语义的状态码，拿不到时为 None。"""

    def __init__(self, message: str, code: int | None = None, extra: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.extra = dict(extra or {})


def _structured_error(data) -> KbClientError | None:
    """{"error": {...}} 或 {"error": "文本"} → KbClientError；不是这个形状返回 None。

    错误体的说明文字在 note 里（产品端接入动词的写法），也兼容写成 message 的。
    """
    if not isinstance(data, dict) or "error" not in data:
        return None
    err = data["error"]
    if isinstance(err, dict):
        code = err.get("code")
        extra = {k: v for k, v in err.items() if k not in ("code", "note", "message")}
        note = err.get("note") or err.get("message") or err
        return KbClientError(str(note), code=code if isinstance(code, int) else None, extra=extra)
    return KbClientError(str(err))


def _http_error(status: int, raw: bytes) -> KbClientError:
    """非 2xx 响应：响应体里有结构化错误就用它，状态码补进 code；否则只报状态码。"""
    try:
        err = _structured_error(json.loads(raw.decode("utf-8", errors="replace")))
    except ValueError:
        err = None
    if err is None:
        return KbClientError(f"HTTP {status}", code=status)
    if err.code is None:
        err.code = status
    return err


def _request(url: str, data: bytes | None, headers: dict,
             timeout: float) -> tuple[int, bytes, str]:
    """发一个请求，返回 (状态码, 响应体, 会话号)。出错抛 KbClientError。"""
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("Mcp-Session-Id") or ""
    except urllib.error.HTTPError as e:
        raise _http_error(e.code, e.read()) from None
    except (urllib.error.URLError, OSError) as e:
        raise KbClientError(f"连不上 {url}: {e}", code=None) from None


def parse_sse_or_json(raw: str) -> dict | None:
    """MCP 响应体是 JSON 或 SSE（取 data: 行的最后一行）；空响应返回 None。"""
    raw = raw.strip()
    if not raw:
        return None
    if raw.startswith("{"):
        return json.loads(raw)
    msgs = [ln[5:].strip() for ln in raw.splitlines() if ln.startswith("data:")]
    return json.loads(msgs[-1]) if msgs else None


def tool_result_to_value(result: dict) -> dict:
    """tools/call 的 result → 工具自己的返回值。

    isError 为真抛错；文本能解析成含 error 的字典也抛错；是字典就返回；
    列表包成 {"value": 列表}；其余包成 {"text": 文本}。
    """
    texts = [c.get("text", "") for c in (result.get("content") or [])
             if isinstance(c, dict) and c.get("type") == "text"]
    text = "\n".join(t for t in texts if t)
    if result.get("isError"):
        raise KbClientError(text or "工具调用失败")
    data = None
    if text.strip().startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    err = _structured_error(data)
    if err is not None:
        raise err
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        return {"value": data}
    return {"text": text}


def healthz(base_url: str, timeout: float = 5.0) -> bool:
    """存活探针：端点通且返回 2xx 为真；连不上或被拒为假。"""
    try:
        _request(base_url.rstrip("/") + "/healthz", None, {}, timeout)
        return True
    except KbClientError:
        return False


class KbClient:
    """以一个身份（token 加平台身份头）连评测栈的 kb-mcp。"""

    def __init__(self, base_url: str, token: str, identity: str, timeout: float = 3700.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.identity = identity
        self.timeout = timeout
        self._session_id = ""
        self._ready = False
        self._next_id = 0

    def _headers(self, as_json: bool) -> dict:
        h = {}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if self.identity:
            h["emp-user-id"] = self.identity
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        if as_json:
            h["Content-Type"] = "application/json"
            h["Accept"] = "application/json, text/event-stream"
        return h

    def _rpc(self, method: str, params: dict | None = None, *, notify: bool = False):
        body: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self._next_id += 1
            body["id"] = self._next_id
        _, raw, sid = _request(self.base_url + "/mcp", json.dumps(body).encode("utf-8"),
                               self._headers(as_json=True), self.timeout)
        if sid:
            self._session_id = sid
        if notify:
            return None
        msg = parse_sse_or_json(raw.decode("utf-8", errors="replace"))
        if not isinstance(msg, dict):
            raise KbClientError(f"MCP 响应不是一条 JSON-RPC 消息: {raw[:200]!r}")
        if isinstance(msg.get("error"), dict):
            err = msg["error"]
            raise KbClientError(str(err.get("message") or err), extra=err.get("data") or {})
        return msg.get("result")

    def _initialize(self) -> None:
        """首次调用前的握手：initialize（拿到会话号）加一条 initialized 通知。"""
        self._rpc("initialize", {"protocolVersion": _PROTOCOL_VERSION, "capabilities": {},
                                 "clientInfo": {"name": "kb-eval", "version": "0.1"}})
        self._rpc("notifications/initialized", notify=True)
        self._ready = True

    def call(self, tool: str, **args) -> dict:
        """调一个工具，返回工具自己的返回值（字典）。"""
        if not self._ready:
            self._initialize()
        result = self._rpc("tools/call", {"name": tool, "arguments": args})
        if not isinstance(result, dict):
            raise KbClientError(f"工具 {tool} 没有返回 result")
        return tool_result_to_value(result)

    def upload(self, name: str, data: bytes, library: str = "public") -> dict:
        """把一个文件的原始字节传进库根目录。name 是裸文件名。"""
        headers = {"Content-Type": "application/octet-stream",
                   "X-kb-Filename": urllib.parse.quote(name), "X-kb-Library": library,
                   **self._headers(as_json=False)}
        _, raw, _ = _request(self.base_url + "/upload", data, headers, self.timeout)
        try:
            out = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            raise KbClientError(f"上传端点返回的不是 JSON: {raw[:200]!r}") from None
        err = _structured_error(out)
        if err is not None:
            raise err
        return out

    def close(self) -> None:
        """urllib 不保持连接；这里只清掉握手状态，下次调用会重新握手。"""
        self._session_id = ""
        self._ready = False
