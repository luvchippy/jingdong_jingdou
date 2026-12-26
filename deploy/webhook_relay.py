#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Forward signed Webhook requests from mainland servers to Cloudflare Workers."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ["UPSTREAM_URL"]
SECRET = os.environ.get("WEBHOOK_SECRET", "")
HOST = os.environ.get("LISTEN_HOST", "127.0.0.1")
PORT = int(os.environ.get("LISTEN_PORT", "18080"))
MAX_BODY = 1024 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "WebhookRelay/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args))

    def _send(self, code, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/healthz":
            self._send(200, {"ok": True, "service": "webhook-relay"})
        else:
            self._send(405, {"ok": False, "error": "POST only"})

    def do_POST(self):
        if self.path != "/hooks/channel":
            self._send(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            self._send(400, {"ok": False, "error": "bad body size"})
            return
        body = self.rfile.read(length)
        ts = self.headers.get("X-Webhook-Timestamp", "")
        sig = self.headers.get("X-Webhook-Signature", "")
        delivery = self.headers.get("X-Delivery-Id", "")
        if not ts or not sig or not delivery:
            self._send(400, {"ok": False, "error": "missing webhook headers"})
            return
        if SECRET:
            expected = "sha256=" + hmac.new(
                SECRET.encode("utf-8"),
                ts.encode("utf-8") + b"." + body,
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(sig, expected):
                self._send(401, {"ok": False, "error": "bad signature"})
                return
        request = urllib.request.Request(
            UPSTREAM,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "jd-bean-checkin-relay/1.0",
                "X-Webhook-Timestamp": ts,
                "X-Webhook-Signature": sig,
                "X-Delivery-Id": delivery,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                status = response.status
                payload = response.read(8192)
        except urllib.error.HTTPError as exc:
            status = exc.code
            payload = exc.read(8192)
        except Exception as exc:  # noqa: BLE001
            self._send(502, {"ok": False, "error": str(exc)[:200]})
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"webhook relay listening on {HOST}:{PORT} -> {UPSTREAM}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
