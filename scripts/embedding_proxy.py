# -*- coding: utf-8 -*-
"""嵌入端点本地重试代理（评测设施，不改产品代码）。

背景：内网嵌入网关随机卡批（连接挂起直到超时），而 rebuild_vectors 的嵌入
调用无重试——40k/20k chunk 的全量建库单次卡批即整体重来。本代理在本机
拦截 /embeddings，对上游做指数退避重试，让大库建库可存活。

用法：
  python tests/evals/scripts/embedding_proxy.py --upstream http://192.168.0.151:3001/v1 --port 18100
然后把沙箱 embedding.json 的 options.base_url 指到 http://127.0.0.1:18100/v1。
"""

import argparse
import json
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Proxy(BaseHTTPRequestHandler):
    upstream = ""
    retries = 12
    pace = 2.0  # 每次成功请求后的节流（网关在持续批量负载下会进入长故障窗）

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        headers = {"Content-Type": "application/json"}
        auth = self.headers.get("Authorization")
        if auth:
            headers["Authorization"] = auth
        url = self.upstream.rstrip("/") + self.path
        wait = 10.0
        for i in range(self.retries):
            try:
                req = urllib.request.Request(url, data=body, headers=headers)
                with urllib.request.urlopen(req, timeout=300) as r:
                    resp = r.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                time.sleep(self.pace)
                return
            except OSError as e:
                print(f"  上游失败({i + 1}/{self.retries}): {e}，{wait:.0f}s 后重试", flush=True)
                if i == self.retries - 1:
                    self.send_error(502, f"upstream failed after {self.retries} retries")
                    return
                time.sleep(wait)
                wait = min(wait * 2, 120)

    def log_message(self, fmt, *args):  # 静默访问日志，失败重试才打
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", required=True)
    ap.add_argument("--port", type=int, default=18100)
    args = ap.parse_args()
    Proxy.upstream = args.upstream
    print(f"嵌入重试代理: 127.0.0.1:{args.port} → {args.upstream}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Proxy).serve_forever()


if __name__ == "__main__":
    main()
