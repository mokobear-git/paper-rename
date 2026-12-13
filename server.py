# -*- coding: utf-8 -*-
"""論文ファイル名変更 ローカルサーバー (標準ライブラリ + PyMuPDF / python-docx)

  py server.py            → http://127.0.0.1:4378/ をブラウザで開く
  py server.py --no-browser
"""
import json
import mimetypes
import os
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import analyze

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(APP_DIR, "static")
PORT = int(os.environ.get("PORT", "4380"))
MAX_BYTES = 200 * 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "PaperRename/1.0"

    def log_message(self, fmt, *a):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/config":
            return self._send(200, {"llm": bool(analyze.llm_key())})
        if path == "/":
            path = "/index.html"
        full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
        if not full.startswith(STATIC) or not os.path.isfile(full):
            return self._send(404, {"error": "not found"})
        with open(full, "rb") as f:
            body = f.read()
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, body, ctype)

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        if urllib.parse.urlparse(self.path).path != "/api/analyze":
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_BYTES:
            return self._send(413, {"error": "ファイルサイズが大きすぎます"})
        name = urllib.parse.unquote(self.headers.get("X-Filename") or "paper.pdf")
        data = self.rfile.read(n)
        try:
            res = analyze.analyze(name, data)
        except Exception as e:  # 想定外でもサーバーは落とさない
            res = {"original": name, "status": "要確認", "problems": ["解析中にエラーが起きました: %s" % e], "notes": []}
        self._send(200, res)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = "http://127.0.0.1:%d/" % PORT
    print("論文ファイル名変更 起動中: " + url)
    print("終了するには、このウィンドウで Ctrl+C を押すか、ウィンドウを閉じてください。")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
