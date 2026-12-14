import unittest
from pathlib import Path
from unittest import mock
from cvt import engine


class FallbackTest(unittest.TestCase):
    def setUp(self):
        engine._COOLDOWN.clear()

    def test_switches_when_exhausted(self):
        calls, switched = [], []
        def fake(system, prompt, sch, m, workdir, tag="", timeout=0):
            calls.append(m)
            if m == "groq":
                raise RuntimeError("Groq API error 429: rate limit reached")
            return {"ok": m}
        with mock.patch.object(engine, "chain", return_value=["groq", "gemini"]), mock.patch.object(engine, "call", fake):
            data, used = engine.call_fallback("s", "p", {}, "groq", Path("."), on_switch=lambda a, b: switched.append((a, b)))
        self.assertEqual(used, "gemini"); self.assertEqual(calls, ["groq", "gemini"]); self.assertEqual(switched, [("groq", "gemini")])
        # the exhausted engine is skipped straight away next time
        with mock.patch.object(engine, "chain", return_value=["groq", "gemini"]), mock.patch.object(engine, "call", fake):
            calls.clear(); engine.call_fallback("s", "p", {}, "groq", Path("."))
        self.assertEqual(calls, ["gemini"])

    def test_other_errors_are_not_hidden(self):
        def fake(*a, **k):
            raise RuntimeError("bad schema")
        with mock.patch.object(engine, "chain", return_value=["groq", "gemini"]), mock.patch.object(engine, "call", fake):
            with self.assertRaises(RuntimeError):
                engine.call_fallback("s", "p", {}, "groq", Path("."))

    def test_claude_limit_cools_all_claude_models(self):
        self.assertTrue(engine.is_exhausted("Claude Code error: Claude AI usage limit reached"))
        engine._cool("")
        self.assertTrue(all(engine._COOLDOWN.get(m, 0) > 0 for m in engine.CLAUDE_MODELS))
        self.assertFalse(engine.is_exhausted("Invalid JSON in response"))
