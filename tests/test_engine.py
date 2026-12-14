"""AI engine fallback against a fake provider API: rate-limit retries, quota fallback + cooldown, JSON-mode retry."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from cvt import engine

GOOD = {"choices": [{"message": {"content": json.dumps({"ok": True})}}]}
SCH = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}


class Fake(BaseHTTPRequestHandler):
    """Path /<name>/chat/completions; each name has a script of responses: (code, headers, body)."""
    script, calls = {}, []

    def log_message(self, *a):
        pass

    def do_POST(self):
        name = self.path.strip("/").split("/")[0]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.calls.append((name, "response_format" in body, time.time()))
        steps = Fake.script[name]
        code, headers, out = steps.pop(0) if len(steps) > 1 else steps[0]
        data = json.dumps(out).encode()
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class EngineFallback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.srv.server_port}"
        cls.env = mock.patch.dict(os.environ, {"GROQ_API_KEY": "x", "GROQ_BASE_URL": base + "/groq",
                                               "OPENAI_API_KEY": "x", "OPENAI_BASE_URL": base + "/openai"})
        cls.env.start()
        cls.tmp = Path(tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        cls.srv.shutdown()

    def setUp(self):
        Fake.calls.clear()
        engine._COOLDOWN.clear()

    def test_rate_limit_switches_engine_at_once(self):
        Fake.script = {"groq": [(429, {"Retry-After": "1"}, {"error": "slow down"})], "openai": [(200, {}, GOOD)]}
        data, used = engine.call_chain(["groq", "openai"], "s", "p", SCH, self.tmp)
        self.assertEqual((data, used), ({"ok": True}, "openai"))
        self.assertEqual(len(Fake.calls), 2)
        self.assertLess(Fake.calls[1][2] - Fake.calls[0][2], 0.9)            # no waiting: switched straight away

    def test_quota_falls_back_and_cools_down(self):
        Fake.script = {"groq": [(429, {"Retry-After": "3600"}, {"error": "daily quota"})], "openai": [(200, {}, GOOD)]}
        data, used = engine.call_chain(["groq", "openai"], "s", "p", SCH, self.tmp)
        self.assertEqual(used, "openai")
        self.assertEqual([c[0] for c in Fake.calls], ["groq", "openai"])     # no long wait, no retry on a quota
        self.assertGreater(engine._COOLDOWN.get("groq", 0), time.time() + 500)
        Fake.calls.clear()
        _, used = engine.call_chain(["groq", "openai"], "s", "p", SCH, self.tmp)
        self.assertEqual(used, "openai")
        self.assertEqual([c[0] for c in Fake.calls], ["openai"])             # groq skipped while cooling down

    def test_server_errors_retried_then_fallback(self):
        Fake.script = {"groq": [(503, {"Retry-After": "0"}, {"error": "down"})], "openai": [(200, {}, GOOD)]}
        _, used = engine.call_chain(["groq", "openai"], "s", "p", SCH, self.tmp)
        self.assertEqual(used, "openai")
        self.assertEqual([c[0] for c in Fake.calls], ["groq"] * 3 + ["openai"])
        self.assertNotIn("groq", engine._COOLDOWN)                           # not a rate limit: no cooldown

    def test_no_json_mode_retries_without_it(self):
        Fake.script = {"groq": [(400, {}, {"error": "response_format is not supported"}), (200, {}, GOOD)]}
        data, used = engine.call_chain(["groq"], "s", "p", SCH, self.tmp)
        self.assertEqual(used, "groq")
        self.assertEqual([c[1] for c in Fake.calls], [True, False])

    def test_bad_json_gets_one_repair_retry(self):
        bad = {"choices": [{"message": {"content": "not json at all"}}]}
        Fake.script = {"groq": [(200, {}, bad), (200, {}, GOOD)]}
        _, used = engine.call_chain(["groq"], "s", "p", SCH, self.tmp)
        self.assertEqual(used, "groq")
        self.assertEqual(len(Fake.calls), 2)

    def test_all_fail_gives_clear_error(self):
        Fake.script = {"groq": [(401, {}, {"error": "bad key"})], "openai": [(401, {}, {"error": "bad key"})]}
        with self.assertRaises(RuntimeError) as cm:
            engine.call_chain(["groq", "openai"], "s", "p", SCH, self.tmp)
        self.assertIn("All AI engines failed", str(cm.exception))
        self.assertIn("401", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
