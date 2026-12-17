# -*- coding: utf-8 -*-
"""设施自检 A 类：kb_client 的协议解析、身份头、错误映射。用进程内的假服务，不用容器。"""
import http.server
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kb_client import KbClient, KbClientError, healthz  # noqa: E402


def _serve(handler):
    """handler(路径, 小写请求头字典, 请求体字节) -> (状态码, Content-Type, 响应体字节, 额外响应头)。"""
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _dispatch(self, body):
            seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                         "body": body})
            status, ctype, payload, extra = handler(self.path, seen[-1]["headers"], body)
            self.send_response(status)
            for k, v in {**extra, "Content-Type": ctype}.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._dispatch(b"")

        def do_POST(self):
            self._dispatch(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def _sse(result, sid="s1"):
    body = f'event: message\ndata: {json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})}\n\n'
    return 200, "text/event-stream", body.encode(), {"Mcp-Session-Id": sid}


def _mcp(text, is_error=False):
    def handler(path, headers, body):
        if path.endswith("/healthz"):
            return 200, "application/json", b'{"status": "alive"}', {}
        msg = json.loads(body or b"{}")
        if msg.get("method") == "notifications/initialized":
            return 202, "application/json", b"", {}
        if msg.get("method") == "initialize":
            return _sse({"protocolVersion": "2024-11-05",
                         "serverInfo": {"name": "kb", "version": "0"}}, sid="s-77")
        return _sse({"content": [{"type": "text", "text": text}], "isError": is_error})
    return handler


def _base(srv):
    return f"http://127.0.0.1:{srv.server_port}/knowbase-wikify"


def test_call_returns_tool_json_with_identity_and_session():
    srv, seen = _serve(_mcp('{"status": "ok", "library": "public"}'))
    c = KbClient(_base(srv), token="t0k", identity="eval-member")
    assert c.call("kb_status") == {"status": "ok", "library": "public"}
    init, notice, call = seen[0], seen[1], seen[2]
    assert init["path"] == "/knowbase-wikify/mcp"
    assert init["headers"]["authorization"] == "Bearer t0k"
    assert init["headers"]["emp-user-id"] == "eval-member"
    assert json.loads(notice["body"])["method"] == "notifications/initialized"
    assert call["headers"]["mcp-session-id"] == "s-77"
    assert json.loads(call["body"])["params"] == {"name": "kb_status", "arguments": {}}


def test_structured_error_raises_with_code():
    srv, _ = _serve(_mcp('{"error": {"code": 404, "message": "文件不存在"}}'))
    c = KbClient(_base(srv), token="t0k", identity="eval-member")
    with pytest.raises(KbClientError) as e:
        c.call("kb_read", path="x.md")
    assert e.value.code == 404 and str(e.value) == "文件不存在"


def test_structured_error_uses_the_note_field_of_tool_errors():
    """产品端的接入动词把错误写成 {"error": {"code": …, "note": …, …附加字段}}。"""
    srv, _ = _serve(_mcp('{"error": {"code": 404, "note": "文件不存在", "path": "x.md"}}'))
    c = KbClient(_base(srv), token="t0k", identity="eval-member")
    with pytest.raises(KbClientError) as e:
        c.call("kb_read", path="x.md")
    assert e.value.code == 404 and str(e.value) == "文件不存在"
    assert e.value.extra == {"path": "x.md"}


def test_is_error_result_raises():
    srv, _ = _serve(_mcp("boom", is_error=True))
    c = KbClient(_base(srv), token="t0k", identity="eval-member")
    with pytest.raises(KbClientError, match="boom"):
        c.call("kb_status")


def test_upload_posts_raw_bytes_and_encoded_name():
    def handler(path, headers, body):
        if path.endswith("/upload"):
            return 200, "application/json", json.dumps({"path": "a b.md", "sha256": "x"}).encode(), {}
        return 404, "application/json", b"{}", {}
    srv, seen = _serve(handler)
    c = KbClient(_base(srv), token="t0k", identity="eval-admin")
    assert c.upload("a b.md", b"# hi\n", library="public") == {"path": "a b.md", "sha256": "x"}
    req = seen[0]
    assert req["path"] == "/knowbase-wikify/upload"
    assert req["headers"]["x-kb-filename"] == "a%20b.md"
    assert req["headers"]["x-kb-library"] == "public"
    assert req["headers"]["authorization"] == "Bearer t0k"
    assert req["body"] == b"# hi\n"


def test_upload_409_raises_with_current_sha():
    body = json.dumps({"error": {"code": 409, "message": "新建撞名", "current_sha256": "abc"}}).encode()
    srv, _ = _serve(lambda p, h, b: (409, "application/json", body, {}))
    c = KbClient(_base(srv), token="t0k", identity="eval-admin")
    with pytest.raises(KbClientError) as e:
        c.upload("a.md", b"x")
    assert e.value.code == 409 and e.value.extra == {"current_sha256": "abc"}


def test_missing_token_is_rejected_401():
    srv, _ = _serve(lambda p, h, b: (401, "application/json", b'{"error": "invalid_token"}', {}))
    c = KbClient(_base(srv), token="", identity="")
    with pytest.raises(KbClientError) as e:
        c.call("kb_status")
    assert e.value.code == 401


def test_healthz_reports_liveness():
    srv, _ = _serve(_mcp("{}"))
    assert healthz(_base(srv), timeout=2) is True
    srv.shutdown()
    srv.server_close()
    assert healthz(_base(srv), timeout=2) is False
