"""配信（OBSブラウザソース）・VR（ウィンドウ取り込み）向けのローカルWebオーバーレイ。

- /stream  : 配信用。背景透過。OBSの「ブラウザ」ソースにURLを貼る
- /vr      : VR用。不透明でコンパクト。XSOverlay / OVR Toolkit / Desktop+ 等でウィンドウを取り込む
- /state   : 現在の状態（JSON）
- /events  : 状態の変化をリアルタイムに送る（Server-Sent Events）

外部から見えないよう 127.0.0.1 でのみ待ち受ける。標準ライブラリのみで動く。
"""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SSE_KEEPALIVE_SEC = 15


class OverlayServer:
    def __init__(self, host: str, port: int, html_path: str):
        self.host = host
        self.port = port
        self.html_path = html_path
        self._cond = threading.Condition()
        self._version = 0
        self._state_json = b"{}"
        self._httpd = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def publish(self, snapshot: dict):
        data = json.dumps(snapshot, ensure_ascii=False).encode("utf-8")
        with self._cond:
            self._state_json = data
            self._version += 1
            self._cond.notify_all()

    def _read_html(self) -> bytes:
        # 毎回読み込むので、overlay.html を編集したらブラウザの再読み込みだけで反映される
        with open(self.html_path, "rb") as f:
            return f.read()

    def start(self):
        server = self
        allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # アクセスログは出さない
                pass

            def _send(self, code: int, body: bytes, ctype: str):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                # DNSリバインディング対策：ローカル以外のHost名で来たリクエストは断る
                if self.headers.get("Host", "") not in allowed_hosts:
                    self._send(403, b"forbidden", "text/plain")
                    return
                path = self.path.split("?", 1)[0]
                try:
                    if path in ("/", "/stream", "/vr"):
                        self._send(200, server._read_html(), "text/html; charset=utf-8")
                    elif path == "/state":
                        with server._cond:
                            body = server._state_json
                        self._send(200, body, "application/json; charset=utf-8")
                    elif path == "/events":
                        self._serve_events()
                    else:
                        self._send(404, b"not found", "text/plain")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def _serve_events(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.close_connection = True
                seen = -1
                while True:
                    with server._cond:
                        if server._version == seen:
                            server._cond.wait(timeout=SSE_KEEPALIVE_SEC)
                        changed = server._version != seen
                        seen = server._version
                        body = server._state_json
                    if changed:
                        self.wfile.write(b"data: " + body + b"\n\n")
                    else:
                        self.wfile.write(b": keepalive\n\n")  # 接続維持用
                    self.wfile.flush()

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            # Linux/macOS: 再起動直後（TIME_WAIT中）でも開けるようにする
            # Windows: SO_REUSEADDR は同じポートの二重使用を許してしまうので使わない
            allow_reuse_address = sys.platform != "win32"

        self._httpd = Server((self.host, self.port), Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="web-overlay").start()

    def stop(self):
        if self._httpd:
            self._httpd.shutdown()
