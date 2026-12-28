"""The provider's own service status in the menu, through the shipped plugin."""
from __future__ import annotations

import json
import os
import sys
import time
import unittest

from fakes import DOWN, FakeHome, FakeServer, Plan, run_plugin, tok

HOUR, DAY = 3600, 86400
EN = {"CLAUDE_USAGE_LANG": "en"}
CLAUDE_AI, CLAUDE_API, CLAUDE_CODE = "rwppv331jlwc", "k8w3r06qmzrp", "yyzkbfz2thpt"
CODEX_CLI, CODEX_WEB = "01KMKFAMWKNQ84Z1766MV08ZDE", "01JVCV8YSWZFRSM1G5CVP253SK"
CODEX_API = "01KMP3KP5MGE23B80K1EK4S8PV"


class ServiceStatusInTheMenu(unittest.TestCase):
    def setUp(self):
        self.home = FakeHome()
        self.addCleanup(self.home.cleanup)
        self.home.write(".config/claude-usage.conf", "keychain = off\nnotify = off\nw = ~/t/w\n")
        self.home.write("t/w", tok("W"))
        self.plans = {tok("W"): Plan({"5h": (0.1, HOUR), "7d": (0.2, DAY)})}

    def menu(self, server, *args):
        return run_plugin(self.home, server, *args, extra_env=EN)

    def status_requests(self, server):
        return [r for r in server.requests if r[1] == "/api/v2/summary.json"]

    def test_the_worst_trouble_of_the_used_services_shows_under_the_provider(self):
        parts = {CLAUDE_AI: "operational", CLAUDE_API: "degraded_performance",
                 CLAUDE_CODE: "major_outage"}
        with FakeServer(self.plans, components=parts) as server:
            lines = self.menu(server).splitlines()
            self.menu(server)
            self.assertEqual(len(self.status_requests(server)), 1)  # redraws use the cache
        head = next(i for i, x in enumerate(lines) if x.startswith("Claude Code |"))
        self.assertEqual(lines[head + 1],
                         "Service status: major outage | size=11 sfimage=exclamationmark.triangle "
                         "sfcolor=#c93400,#ff9f0a href=https://status.claude.com")
        self.assertIn("5-hour: 10%", "\n".join(lines))

    def test_trouble_elsewhere_shows_nothing(self):
        parts = {CLAUDE_AI: "major_outage", CLAUDE_CODE: "operational"}
        with FakeServer(self.plans, components=parts) as server:
            self.assertNotIn("Service status", self.menu(server))
            self.assertEqual(len(self.status_requests(server)), 1)

    def test_a_status_word_this_version_does_not_know_is_still_trouble(self):
        with FakeServer(self.plans, components={CLAUDE_CODE: "new_word"}) as server:
            self.assertIn("Service status: having problems |", self.menu(server))

    def test_a_full_outage_is_a_major_outage_and_outranks_a_degraded_part(self):
        parts = {CLAUDE_API: "degraded_performance", CLAUDE_CODE: "full_outage"}
        with FakeServer(self.plans, components=parts) as server:
            self.assertIn("Service status: major outage |", self.menu(server))

    def test_a_dead_status_page_hides_the_old_trouble_and_is_not_asked_every_minute(self):
        path = self.home.write(".cache/claude-usage/status-claude.json",
                               '{"status": "major_outage"}')
        os.utime(path, (time.time() - HOUR,) * 2)
        with FakeServer(self.plans, components=DOWN) as server:
            first = self.menu(server)
            self.menu(server)
            self.assertEqual(len(self.status_requests(server)), 1)
        self.assertNotIn("Service status", first)
        self.assertIn("5-hour: 10%", first)

    def test_refresh_now_asks_the_status_page_again(self):
        with FakeServer(self.plans, components={CLAUDE_API: "major_outage"}) as server:
            self.assertIn("Service status: major outage", self.menu(server))
            server.components = {CLAUDE_API: "operational"}
            self.menu(server, "--force")
            self.assertNotIn("Service status", self.menu(server))
            self.assertEqual(len(self.status_requests(server)), 2)  # the redraw uses the cache

    def test_cache_only_commands_never_ask_the_status_page(self):
        with FakeServer(self.plans, components={CLAUDE_CODE: "major_outage"}) as server:
            for args in (["--statusline"], ["--statusline", "--session"], ["--json"]):
                self.menu(server, *args)
            self.assertEqual(server.requests, [])

    @unittest.skipIf(os.name == "nt", "the fake CLI is a shell script")
    def test_codex_shows_its_own_trouble_only(self):
        here = os.path.dirname(os.path.abspath(__file__))
        self.home.write(".local/bin/codex", "#!/bin/sh\nexec '%s' '%s' \"$@\"\n"
                        % (sys.executable, os.path.join(here, "fake_codex.py")), 0o755)
        self.home.write(".codex/auth.json", json.dumps({"auth_mode": "chatgpt", "tokens": {"a": "b"}}))
        parts = {CLAUDE_CODE: "operational", CODEX_CLI: "partial_outage", CODEX_WEB: "major_outage"}
        with FakeServer(self.plans, components=parts) as server:
            lines = self.menu(server).splitlines()
            server.components = {CODEX_API: "degraded_performance"}
            self.menu(server, "--force")
            self.assertIn("Service status: degraded performance", self.menu(server))
        status = [x for x in lines if x.startswith("Service status")]
        self.assertEqual(len(status), 1, lines)
        self.assertIn("partial outage", status[0])
        self.assertIn("href=https://status.openai.com", status[0])
        self.assertTrue(lines[lines.index(status[0]) - 1].startswith("Codex |"))


if __name__ == "__main__":
    unittest.main()
