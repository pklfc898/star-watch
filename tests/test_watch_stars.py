"""watch_stars.py 的本地单元测试（不访问网络）。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "watch_stars.py"


def load_module():
    spec = importlib.util.spec_from_file_location("watch_stars_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class WatchStarsTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mod.STATE_FILE = Path(self.tmp.name) / "state.json"
        self.mod.PUSHPLUS_TOKEN = "unit-test-token"
        self.mod.USER = "pklfc898"
        self.mod.RELEASES_PER_REPO = 30
        self.mod.time.sleep = lambda _s: None
        self.sent = []
        self.mod.post_pushplus = self._fake_post
        self.repos = ["acme/alpha", "acme/beta"]
        self.releases = {
            "acme/alpha": [
                {"id": 1, "tag_name": "v1.0.0", "name": "Alpha 1.0", "html_url": "https://github.com/acme/alpha/releases/tag/v1.0.0", "draft": False, "prerelease": False}
            ],
            "acme/beta": [],
        }

    def _fake_post(self, payload):
        self.sent.append(payload)
        return 200, json.dumps({"code": 200, "msg": "请求成功"})

    def _fake_get(self, url, allow=()):
        if "/starred?" in url:
            return [{"full_name": name} for name in self.repos]
        for name, rels in self.releases.items():
            if url.startswith(f"https://api.github.com/repos/{name}/releases"):
                return list(rels)
        raise AssertionError(f"unexpected url: {url}")

    def run_main(self):
        self.mod.api_get = self._fake_get
        self.mod.main([])
        return json.loads(self.mod.STATE_FILE.read_text(encoding="utf-8"))

    def test_first_run_builds_baseline_without_notify(self):
        state = self.run_main()
        self.assertEqual(self.sent, [])
        self.assertEqual(state["repos"]["acme/alpha"]["releases"], ["1"])
        self.assertEqual(state["repos"]["acme/beta"]["releases"], [])

    def test_new_release_notifies_once_and_updates_state(self):
        self.run_main()
        self.releases["acme/alpha"].insert(0, {
            "id": 2, "tag_name": "v1.1.0", "name": "Alpha 1.1", "html_url": "https://github.com/acme/alpha/releases/tag/v1.1.0", "draft": False, "prerelease": True,
        })
        state = self.run_main()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("acme/alpha", self.sent[0]["content"])
        self.assertIn("v1.1.0", self.sent[0]["content"])
        self.assertIn("预发布", self.sent[0]["content"])
        self.assertEqual(state["repos"]["acme/alpha"]["releases"], ["2", "1"])
        # 再跑一次：没有新 Release，不应重复通知
        self.run_main()
        self.assertEqual(len(self.sent), 1)

    def test_draft_release_ignored(self):
        self.run_main()
        self.releases["acme/beta"].append({
            "id": 9, "tag_name": "v0.1.0", "name": "draft", "html_url": "", "draft": True, "prerelease": False,
        })
        self.run_main()
        self.assertEqual(self.sent, [])

    def test_no_token_exits(self):
        self.mod.PUSHPLUS_TOKEN = ""
        self.mod.api_get = self._fake_get
        with self.assertRaises(SystemExit) as ctx:
            self.mod.main([])
        self.assertIn("PUSHPLUS_TOKEN", str(ctx.exception))

    def test_notify_failure_does_not_save_state(self):
        self.run_main()
        self.releases["acme/alpha"].insert(0, {
            "id": 3, "tag_name": "v2.0.0", "name": "Alpha 2.0", "html_url": "https://github.com/acme/alpha/releases/tag/v2.0.0", "draft": False, "prerelease": False,
        })
        before = self.mod.STATE_FILE.read_text(encoding="utf-8")
        self.mod.post_pushplus = mock.Mock(return_value=(200, json.dumps({"code": 500, "msg": "失败"})))
        self.mod.api_get = self._fake_get
        with self.assertRaises(RuntimeError):
            self.mod.main([])
        self.assertEqual(self.mod.STATE_FILE.read_text(encoding="utf-8"), before)

    def test_rate_limit_preserves_state_and_stops_scanning(self):
        self.run_main()
        self.releases["acme/alpha"].insert(0, {
            "id": 4, "tag_name": "v2.1.0", "name": "Alpha 2.1", "html_url": "https://github.com/acme/alpha/releases/tag/v2.1.0", "draft": False, "prerelease": False,
        })
        calls = []

        def fake_get(url, allow=()):
            calls.append(url)
            if "/starred?" in url:
                return [{"full_name": name} for name in self.repos]
            if "acme/alpha" in url:
                return list(self.releases["acme/alpha"])
            raise self.mod.RateLimitError("rate limited")

        self.mod.api_get = fake_get
        self.mod.main([])
        state = json.loads(self.mod.STATE_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(state["repos"]["acme/alpha"]["releases"], ["4", "1"])
        self.assertEqual(state["repos"]["acme/beta"]["releases"], [])

    def test_chunking_keeps_each_message_under_limit(self):
        events = [{"kind": "release", "repo": "acme/alpha", "tag": f"v{i}.0.0", "name": "x" * 120, "url": "https://github.com/acme/alpha/releases/tag/v" + str(i), "prerelease": False} for i in range(60)]
        chunks = self.mod.chunk_events(events, limit=800)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(sum(len(c) for c in chunks), 60)
        for chunk in chunks:
            size = len("\n\n".join(self.mod.render_event(e) for e in chunk).encode("utf-8"))
            if len(chunk) > 1:
                self.assertLessEqual(size, 800)


if __name__ == "__main__":
    unittest.main()
