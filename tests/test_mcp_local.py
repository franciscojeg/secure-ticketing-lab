"""Optional real MCP stdio round trip against a disposable loopback HTTP stub."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest

class Stub(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.headers.get("Authorization") == "fake-local-test-token"
        payload = {"seats": [{"seat": "A01", "state": "AVAILABLE"}]} if self.path == "/seats" else {"state": "NOT_JOINED"}
        raw = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def log_message(self, *args):
        pass

class McpTests(unittest.TestCase):
    def test_stdio_roundtrip(self):
        try:
            import mcp
        except ImportError:
            self.skipTest("Install scripts/requirements.txt for MCP test")
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub) as srv:
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, LAB_API_URL=f"http://127.0.0.1:{srv.server_port}", LAB_ID_TOKEN="fake-local-test-token")
                script = Path(__file__).resolve().parents[1] / "scripts" / "mcp_smoke.py"
                proc = subprocess.run([sys.executable, str(script)], env=env, timeout=30,
                                      text=True, capture_output=True)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("PASS: MCP", proc.stdout)
            finally:
                srv.shutdown()
                thread.join()
