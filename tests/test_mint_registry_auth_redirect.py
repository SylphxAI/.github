#!/usr/bin/env python3
"""Real TLS loopback redirect-refusal tests for scripts/mint-registry-auth.py."""

from __future__ import annotations

import http.server
import importlib.util
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_mint():
    path = ROOT / "scripts/mint-registry-auth.py"
    spec = importlib.util.spec_from_file_location("image_lane_mint_redirect", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


mint = load_mint()


class MintRedirectRefusalTests(unittest.TestCase):
    def test_refuses_redirects_before_sending_token_to_target(self) -> None:
        hits = []
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = Path(tmp) / "c.pem", Path(tmp) / "k.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", str(key),
                 "-out", str(cert), "-days", "1", "-nodes", "-subj", "/CN=127.0.0.1",
                 "-addext", "subjectAltName=IP:127.0.0.1"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *_args):
                    return

                def do_GET(self):
                    hits.append((self.path, self.headers.get("Authorization")))
                    if self.path.startswith("/r/"):
                        code = int(self.path.split("?", 1)[0].rsplit("/", 1)[1])
                        self.send_response(code)
                        self.send_header("Location", f"https://127.0.0.1:{self.server.server_port}/leak")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.end_headers()

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.daemon_threads = True
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
            server.socket = ctx.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                base = f"https://127.0.0.1:{server.server_port}"
                for code in (301, 302, 307, 308):
                    url = f"{base}/r/{code}"
                    hits.clear()
                    req = mint.urllib.request.Request(url, headers={"Authorization": "Bearer publisher-svid"})
                    with mock.patch.dict(mint.os.environ, {"SSL_CERT_FILE": str(cert)}),                             self.assertRaisesRegex(RuntimeError, f"HTTP {code}"):
                        mint._request_registry_token(req, url, 5)
                    self.assertEqual(hits, [(f"/r/{code}", "Bearer publisher-svid")])
                    hits.clear()
                    env = {"ACTIONS_ID_TOKEN_REQUEST_URL": url, "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "gh-req-tok",
                           "SSL_CERT_FILE": str(cert)}
                    with mock.patch.dict(mint.os.environ, env),                             self.assertRaisesRegex(RuntimeError, f"HTTP {code}"):
                        mint._fetch_github_oidc_token(5)
                    self.assertEqual(len(hits), 1)
                    self.assertTrue(hits[0][0].startswith(f"/r/{code}?"))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
