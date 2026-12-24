"""Offline regression tests. Run with python3 -I test_probe.py."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("probe", Path(__file__).with_name("probe.py"))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def message(mid, tokens):
    return json.dumps({"message": {
        "role": "assistant", "id": mid, "model": "claude",
        "usage": {"input_tokens": tokens, "output_tokens": 1},
    }}) + "\n"


class ProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.cache = home / "cache.json"
        config = patch.multiple(probe, HOME=tmp.name, CACHE_PATH=str(self.cache))
        config.start()
        self.addCleanup(config.stop)
        self.claude = home / ".claude/projects/-x/session.jsonl"
        self.claude.parent.mkdir(parents=True)
        self.sessions = home / ".codex/sessions" / time.strftime("%Y/%m/%d", time.localtime(probe.NOW))
        self.sessions.mkdir(parents=True)

    def run_probe(self, ids, meta):
        agents = [{"id": aid, "app": aid[:-1], "cwd": "/x"} for aid in ids]
        args = ["probe.py", json.dumps({"agents": agents, "quota": False})]
        with patch.object(probe, "agent_meta", return_value=meta), patch.object(sys, "argv", args):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                probe.main()
        return json.loads(output.getvalue())

    def test_partial_line_and_repeated_message_across_refreshes(self):
        self.cache.write_text(json.dumps({"tok:" + str(self.claude): {"total": 999}}))
        second = message("b", 13)
        self.claude.write_text(message("a", 11) + second[:10])
        def total():
            return self.run_probe(["claude1"], {})["agents"]["claude1"]["session_tokens"]
        self.assertEqual(total(), 12)
        with self.claude.open("a") as f:
            f.write(second[10:] + message("a", 11))
        self.assertEqual(total(), 26)
        self.assertEqual(total(), 26)
        self.claude.write_text(message("c", 2))
        self.assertEqual(total(), 3)

    def test_malformed_records_and_unmatched_agent(self):
        self.claude.write_text(message("a", 10) + '[]\nnull\n{"message":42}\nbad json\n')
        agents = self.run_probe(["claude1", "claude2"], {})["agents"]
        self.assertEqual(len(agents), 1)
        self.assertEqual(agents["claude1"]["context"]["used"], 10)
        self.assertNotIn("base_url", agents["claude1"])

    def rollout(self, name, second, percent):
        path = self.sessions / ("rollout-" + name + ".jsonl")
        rows = [{"type": "session_meta", "payload": {"cwd": "/x"}}]
        for offset in range(2):
            rows.append({
                "timestamp": f"2026-01-01T00:00:0{second + offset}Z",
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"input_tokens": 10 + offset}},
                    "rate_limits": None if offset else {"primary": {"used_percent": percent}},
                },
            })
        path.write_text("".join(json.dumps(row) + "\n" for row in rows) + '{"payload":42}\n')
        return {"path": str(path)}

    def test_exact_rollout_first_and_freshest_quota_in_either_order(self):
        meta = {"codex1": self.rollout("new", 5, 91), "codex2": self.rollout("old", 1, 12)}
        for ids in (list(meta), list(reversed(meta))):
            data = self.run_probe(["codex0"] + ids, meta)
            self.assertEqual(set(data["agents"]), set(meta))
            self.assertEqual(data["agents"]["codex1"]["context"]["used"], 11)
            self.assertEqual(data["providers"]["openai"]["windows"][0]["used_percent"], 91)

    def test_background_review_is_not_a_terminal_fallback(self):
        path = Path(self.rollout("review", 1, 12)["path"])
        lines = path.read_text().splitlines()
        meta = json.loads(lines[0])
        meta["payload"]["source"] = {"subagent": {"other": "guardian"}}
        lines[0] = json.dumps(meta)
        path.write_text("\n".join(lines) + "\n")
        self.assertEqual(self.run_probe(["codex1"], {})["agents"], {})

    def test_provider_uses_hostname_not_compatibility_path(self):
        base = "https://token-plan.maas.qwencloudapi.com/anthropic"
        self.assertEqual(probe.provider_of("deepseek-v4", base), "qwen")
        self.assertEqual(probe.provider_of("claude", "https://proxy.example/anthropic"), "custom")
        self.assertEqual(probe.provider_of("claude", "https://api.anthropic.com"), "anthropic")

    def test_stable_windows_and_safe_errors(self):
        response = {"extra": "private", "data": {"limits": [
            {"unit": 6, "number": 1, "nextResetTime": (probe.NOW + 60) * 1000},
            {"unit": 3, "number": 5},
        ]}}
        cache = {}
        with patch.object(probe, "http_json", return_value=response):
            result = probe.fetch_zai_quota("api.z.ai", "private", cache)
        self.assertEqual([w["label"] for w in result["windows"]], ["weekly", "5h"])
        self.assertNotIn("private", json.dumps(cache))
        with patch.object(probe, "http_json", side_effect=ValueError("private")):
            result = probe.fetch_zai_quota("api.z.ai", "private", {})
        self.assertIn("error", result)
        self.assertNotIn("private", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
