"""SwiftBar output of the shipped plugin, pinned byte for byte.

Run with UPDATE_GOLDEN=1 to rewrite the files in tests/golden/ (only when an output change is
intended).
"""
from __future__ import annotations

import base64
import json
import os
import struct
import sys
import time
import unittest

from fakes import FakeHome, FakeServer, Plan, claude_usage, run_plugin, tok

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden")
HOUR, DAY = 3600, 86400
CONF_NO_KEYCHAIN = "keychain = off\n"


def scenario_two_accounts(home: FakeHome):
    home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "work = ~/tokens/work.txt\n")
    home.write("tokens/work.txt", tok("WORK") + "\n")
    home.write(".zshrc", "# alias claude-old='CLAUDE_CODE_OAUTH_TOKEN=%s claude'\n"
                         "alias claude-token='CLAUDE_CODE_OAUTH_TOKEN=%s claude'\n"
               % (tok("COMMENTED"), tok("TOKEN")))
    return {
        tok("TOKEN"): Plan({"5h": (0.0, 2 * HOUR + 15 * 60), "7d": (0.65, 2 * DAY + 21 * HOUR),
                            "7d_oi": (0.01, 2 * DAY + 21 * HOUR)}),
        # The weekly reset is not a whole day away: with exactly one day gone, 72% runs out in
        # exactly 9h 20m, and a slow run then rounds the run-out warning up to 9h 21m.
        tok("WORK"): Plan({"5h": (0.93, 45 * 60), "7d": (0.72, 6 * DAY - 30 * 60),
                           "7d_oi": (0.5, 6 * DAY - 30 * 60)}, status=429),
    }, "v1.2.2"


def scenario_update_and_haiku_fallback(home: FakeHome):
    home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN)
    home.write("bin/claude-ci", "#!/bin/sh\nexport CLAUDE_CODE_OAUTH_TOKEN=$(cat ~/.ci-token)\n",
               0o755)
    home.write(".ci-token", tok("CI"))
    return {tok("CI"): Plan({"5h": (0.5, HOUR), "7d": (0.2, DAY)}, fable=False)}, "v9.9.9"


def scenario_many_accounts_and_stale(home: FakeHome):
    lines = []
    for i, name in enumerate(["a1", "a2", "a3", "b1"]):
        home.write("t/%s" % name, tok(name.upper()))
        lines.append("claude-%s = ~/t/%s" % (name, name))
    home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "\n".join(lines) + "\n")
    # b1 fails now but has an old cached result to fall back on.
    import hashlib
    key = hashlib.sha256(tok("B1").encode()).hexdigest()[:16]
    now = int(time.time())
    p = home.write(".cache/claude-usage/%s.json" % key, json.dumps(
        claude_usage(10.0, now + 3 * HOUR, 20.0, now + 3 * DAY).to_dict()))
    os.utime(p, (now - 3600, now - 3600))
    win = {"5h": (0.1, HOUR + 30), "7d": (0.2, DAY + 30)}
    return {tok("A1"): Plan(win), tok("A2"): Plan(win), tok("A3"): Plan(win),
            tok("B1"): Plan({}, status=500)}, "v1.0.0"


def scenario_hidden_and_compact(home: FakeHome):
    plans, tag = scenario_two_accounts(home)
    # claude-token is left out of the bar, so the icon takes work's red (93%).
    home.append(".config/claude-usage.conf", "hide = claude-token\ncompact = on\n")
    return plans, tag


def scenario_no_accounts(home: FakeHome):
    home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN)
    return {}, "v1.2.2"


SCENARIOS = {
    "two_accounts": scenario_two_accounts,
    "update_and_haiku_fallback": scenario_update_and_haiku_fallback,
    "many_accounts_and_stale": scenario_many_accounts_and_stale,
    "no_accounts": scenario_no_accounts,
    "hidden_and_compact": scenario_hidden_and_compact,
}


def render(name: str, *args: str, plugin: str | None = None, extra_env=None) -> str:
    with FakeHome() as home:
        plans, tag = SCENARIOS[name](home)
        with FakeServer(plans, latest_tag=tag) as server:
            kw = {"plugin": plugin} if plugin else {}
            return run_plugin(home, server, *args, extra_env=extra_env, **kw)


class CacheOnlyFlags(unittest.TestCase):
    """--statusline and --json read the cache alone: no probe, no profile or release check,
    even when every cached entry is stale."""

    def test_they_never_reach_the_network(self):
        with FakeHome() as home:
            plans, tag = scenario_two_accounts(home)
            with FakeServer(plans, latest_tag=tag) as server:
                # Nothing cached yet: accounts without numbers, still exit 0 with a line.
                self.assertEqual(run_plugin(home, server, "--statusline"), "T ?  W ?\n")
                self.assertEqual(server.requests, [])

                menu = run_plugin(home, server)
                self.assertTrue(server.requests)  # the plain menu does probe
                cache = os.path.join(home.path, ".cache", "claude-usage")
                os.remove(os.path.join(cache, "update.json"))
                old = time.time() - DAY
                for name in os.listdir(cache):
                    os.utime(os.path.join(cache, name), (old, old))
                seen = len(server.requests)

                line = run_plugin(home, server, "--statusline")
                rows = json.loads(run_plugin(home, server, "--json"))
                # A Claude Code session started with work's token: only that account.
                session = run_plugin(home, server, "--statusline", "--session",
                                     extra_env={"CLAUDE_CODE_OAUTH_TOKEN": tok("WORK")})
                self.assertEqual(len(server.requests), seen)

        self.assertTrue(session.startswith("E 93/72/50  5 giờ: 93%  (reset sau 4"), session)

        self.assertEqual(line, menu.split(" |", 1)[0] + "\n")
        self.assertEqual(line, "T 0/65/1  W 93/72/50\n")
        self.assertEqual([(r["short"], r["label"], r["detail"], r["error"]) for r in rows],
                         [("T", "claude-token", "token", None), ("W", "work", "token", None)])
        work = rows[1]["usage"]["windows"]
        self.assertEqual([(w["kind"], w["name"], round(w["pct"])) for w in work],
                         [("5h", "", 93), ("7d", "", 72), ("7d", "Fable", 50)])


class GoldenSwiftBar(unittest.TestCase):
    def check(self, name: str, lang: str = ""):
        got = render(name, extra_env={"CLAUDE_USAGE_LANG": lang} if lang else None)
        path = os.path.join(GOLDEN, "swiftbar_%s%s.txt" % (name, "_" + lang if lang else ""))
        if os.environ.get("UPDATE_GOLDEN"):
            os.makedirs(GOLDEN, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(got)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), got)

    def test_two_accounts(self):
        self.check("two_accounts")

    def test_update_and_haiku_fallback(self):
        self.check("update_and_haiku_fallback")

    def test_many_accounts_and_stale(self):
        self.check("many_accounts_and_stale")

    def test_no_accounts(self):
        self.check("no_accounts")

    def test_hidden_and_compact(self):
        self.check("hidden_and_compact")

    def test_two_accounts_english(self):
        self.check("two_accounts", lang="en")

    def test_many_accounts_and_stale_english(self):
        self.check("many_accounts_and_stale", lang="en")


class LanguageSwitch(unittest.TestCase):
    def test_lang_flag_persists_in_conf_and_keeps_other_lines(self):
        with FakeHome() as home:
            plans, tag = scenario_two_accounts(home)
            with FakeServer(plans, latest_tag=tag) as server:
                self.assertEqual(run_plugin(home, server, "--lang", "en"), "")
                self.assertIn("5-hour: 0%", run_plugin(home, server))
                run_plugin(home, server, "--lang", "vi")
                self.assertIn("5 giờ: 0%", run_plugin(home, server))
            with open(os.path.join(home.path, ".config", "claude-usage.conf"), encoding="utf-8") as f:
                conf = f.read()
            self.assertEqual(conf, "keychain = off\nwork = ~/tokens/work.txt\nlanguage = vi\n")


class BarChoices(unittest.TestCase):
    """Picking the accounts shown in the bar and collapsing it to an icon, through the menu's
    own commands, as SwiftBar runs them."""

    def conf(self, home: FakeHome) -> str:
        with open(os.path.join(home.path, ".config", "claude-usage.conf"), encoding="utf-8") as f:
            return f.read()

    def test_hide_compact_and_back_through_the_menu_commands(self):
        with FakeHome() as home:
            plans, tag = scenario_two_accounts(home)
            with FakeServer(plans, latest_tag=tag) as server:
                before = run_plugin(home, server)
                self.assertTrue(before.startswith("T 0/65/1  W 93/72/50 |\n"))
                self.assertIn('Hiện trên thanh menu | checked=true bash="<SELF>" param1=--hide '
                              'param2=work ', before)

                self.assertEqual(run_plugin(home, server, "--hide", "work"), "")
                hidden = run_plugin(home, server)
                self.assertTrue(hidden.startswith("T 0/65/1 |\n"), hidden[:40])
                self.assertIn("W: work", hidden)  # still in the menu, to show it again
                self.assertIn('Hiện trên thanh menu | bash="<SELF>" param1=--show param2=work ',
                              hidden)
                self.assertNotIn("H: hide", hidden)  # the setting is not read as a token

                run_plugin(home, server, "--compact", "on")
                compact = run_plugin(home, server)
                self.assertTrue(compact.startswith(
                    ' | sfimage=speedometer sfcolor=#248a3d,#30d158 tooltip="T 0/65/1"\n---\n'
                    'Mở rộng (hiện số liệu) | bash="<SELF>" param1=--compact param2=off '),
                    compact[:160])

                run_plugin(home, server, "--compact", "off")
                run_plugin(home, server, "--show", "work")
                self.assertEqual(run_plugin(home, server), before)
                self.assertEqual(self.conf(home), "keychain = off\nwork = ~/tokens/work.txt\n"
                                                  "compact = off\n")
                probes = [r for r in server.requests if r[1] == "/v1/messages"]
                self.assertEqual(len(probes), 2)  # one per account: settings never re-probe

    def test_colors_setting_colors_the_numbers_and_turns_back_off(self):
        with FakeHome() as home:
            plans, tag = scenario_two_accounts(home)
            with FakeServer(plans, latest_tag=tag) as server:
                plain = run_plugin(home, server)
                self.assertIn('Tô màu số liệu theo mức | bash="<SELF>" param1=--colors param2=on ', plain)
                self.assertNotIn("color=#c93400", plain.replace("sfcolor=", ""))

                self.assertEqual(run_plugin(home, server, "--colors", "on"), "")
                self.assertIn("colors = on", self.conf(home))
                colored = run_plugin(home, server)
                self.assertTrue(colored.startswith("T 0/65/1  W 93/72/50 | color=#c93400,#ff9f0a\n"),
                                colored[:60])
                self.assertIn("5 giờ: 93%  (reset sau 45 phút) | color=#c93400,#ff9f0a", colored)
                self.assertIn('Tô màu số liệu theo mức | checked=true bash="<SELF>" param1=--colors '
                              'param2=off ', colored)

                run_plugin(home, server, "--colors", "off")
                self.assertEqual(run_plugin(home, server), plain)
                self.assertEqual(self.conf(home), "keychain = off\nwork = ~/tokens/work.txt\n"
                                                  "colors = off\n")
                probes = [r for r in server.requests if r[1] == "/v1/messages"]
                self.assertEqual(len(probes), 2)  # one per account: settings never re-probe

    def test_hiding_every_account_leaves_an_icon_to_click(self):
        with FakeHome() as home:
            plans, tag = scenario_two_accounts(home)
            home.append(".config/claude-usage.conf", "hide = work, claude-token\n")
            with FakeServer(plans, latest_tag=tag) as server:
                out = run_plugin(home, server)
        self.assertTrue(out.startswith(' | sfimage=speedometer tooltip=AI\n'), out[:60])

    def test_a_label_with_spaces_round_trips(self):
        with FakeHome() as home:
            home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "my work = ~/t/w\n")
            home.write("t/w", tok("W"))
            plans = {tok("W"): Plan({"5h": (0.1, HOUR), "7d": (0.2, DAY)})}
            with FakeServer(plans) as server:
                self.assertIn('param1=--hide param2="my work" ', run_plugin(home, server))
                run_plugin(home, server, "--hide", "my work")
                self.assertTrue(run_plugin(home, server).startswith(" | sfimage=speedometer"))
            self.assertIn("hide = my work\n", self.conf(home))


class RejectedToken(unittest.TestCase):
    """Bug fixed after v1.3.1: an expired token showed only "no rate-limit headers"."""

    def test_the_menu_shows_the_api_reason_and_the_token_is_probed_once(self):
        expired = "OAuth access token has expired. Re-authenticate to continue."
        with FakeHome() as home:
            home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "old = ~/t/old\n"
                                                    "ok = ~/t/ok\n")
            home.write("t/old", tok("OLD"))
            home.write("t/ok", tok("OK"))
            plans = {tok("OLD"): Plan(status=401, error=expired),
                     tok("OK"): Plan({"5h": (0.1, HOUR), "7d": (0.2, DAY)})}
            with FakeServer(plans) as server:
                out = run_plugin(home, server, extra_env={"CLAUDE_USAGE_LANG": "en"})
                probes = [r for r in server.requests if r[1] == "/v1/messages"]
        self.assertIn("Error: RuntimeError: HTTP 401: " + expired, out)
        self.assertIn("5-hour: 10%", out)  # the other account is unaffected
        self.assertEqual(len(probes), 2)  # the rejected token is not retried on another model


class CheckForUpdates(unittest.TestCase):
    """The menu's Check for updates asks GitHub at once instead of waiting for the hourly
    check, then shows the newer release, or says this one is the latest."""

    def run_with_cached_tag(self, latest, cached="v0.0.1"):
        with FakeHome() as home:
            home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "w = ~/t/w\n")
            home.write("t/w", tok("W"))
            home.write(".cache/claude-usage/update.json", '{"tag": "%s"}' % cached)
            plans = {tok("W"): Plan({"5h": (0.1, HOUR), "7d": (0.2, DAY)})}
            env = {"CLAUDE_USAGE_LANG": "en"}
            with FakeServer(plans, latest_tag=latest) as server:
                before = run_plugin(home, server, extra_env=env)
                run_plugin(home, server, "--check-update", extra_env=env)
                after = run_plugin(home, server, extra_env=env)
        return before, after

    def test_a_new_release_shows_up_without_waiting_for_the_hourly_check(self):
        before, after = self.run_with_cached_tag("v9.9.9")
        self.assertIn('Check for updates (up to date) | bash="<SELF>" param1=--check-update '
                      'terminal=false refresh=true\n', before)
        self.assertNotIn("New version", before)
        self.assertIn("New version v9.9.9", after)
        self.assertNotIn("Check for updates", after)  # Update now stands in for it

    def test_no_newer_release_says_up_to_date(self):
        _, after = self.run_with_cached_tag("v0.0.2", cached="v9.9.9")
        self.assertIn("Check for updates (up to date) |", after)
        self.assertNotIn("New version", after)


class NoFiveHourLimit(unittest.TestCase):
    """Bug fixed after v1.3.2: a verified Ultra account has no 5-hour limit, so the API sends
    only the weekly headers, and the menu showed stale data with "no rate-limit headers"."""

    def test_the_menu_shows_the_weekly_usage_and_no_five_hour_limit(self):
        with FakeHome() as home:
            home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "ultra = ~/t/ultra\n")
            home.write("t/ultra", tok("ULTRA"))
            plans = {tok("ULTRA"): Plan({"7d": (0.58, DAY), "7d_oi": (0.53, DAY)})}
            with FakeServer(plans) as server:
                out = run_plugin(home, server, extra_env={"CLAUDE_USAGE_LANG": "en"})
        lines = out.splitlines()
        self.assertEqual(lines[0], "U 58/53 |")  # no 5-hour number, not a 0
        self.assertNotIn("Error", out)
        self.assertIn("5-hour: no limit", lines)
        self.assertIn("Weekly: 58%  (resets in 1d)", lines)
        self.assertIn("Fable (weekly): 53%  (resets in 1d)", lines)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(sys.platform == "darwin" and os.path.exists("/usr/bin/osascript"),
                     "cards are drawn by AppKit, macOS only")
class Cards(unittest.TestCase):
    """The plugin as SwiftBar runs it on macOS: each account a card image, the bar a meter,
    and back to the plain lines through the menu's own setting."""

    def png(self, data: str) -> tuple:
        """(width, height, dpi) of a base64 PNG, from its IHDR and pHYs chunks."""
        raw = base64.b64decode(data)
        self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
        w, h = struct.unpack(">II", raw[16:24])
        i = raw.index(b"pHYs")
        return w, h, round(struct.unpack(">I", raw[i + 4:i + 8])[0] * 0.0254)

    def test_cards_and_meter_then_plain_lines_through_the_setting(self):
        real = {"CLAUDE_USAGE_OSASCRIPT": "/usr/bin/osascript"}
        with FakeHome() as home:
            plans, tag = scenario_two_accounts(home)
            with FakeServer(plans, latest_tag=tag) as server:
                cards = run_plugin(home, server, extra_env=real)
                self.assertEqual(run_plugin(home, server, "--cards", "off"), "")
                plain = run_plugin(home, server, extra_env=real)

        title, *lines = cards.splitlines()
        self.assertTrue(title.startswith("T 0/65/1  W 93/72/50 | image="), title[:60])
        images = [x[len("| image="):].split(" ")[0].split(",") for x in lines
                  if x.startswith("| image=")]
        self.assertEqual(len(images), 2)  # one card per account
        for pair in images + [title.split("image=")[1].split(",")]:
            for data in pair:
                w, h, dpi = self.png(data)
                self.assertEqual(dpi, 144)  # 2x pixels: sharp on Retina at its point size
        self.assertEqual(self.png(images[0][0])[0], 680)  # a 340-point card
        # The card stands in for the head and limit lines; the rest of the menu stays.
        for gone in ("T: claude-token", "5 giờ: 0%", "Tuần: 72%"):
            self.assertNotIn(gone, cards)
        self.assertEqual(cards.count("Hiện trên thanh menu"), 2)
        self.assertIn("Theo đà này sẽ hết sau", cards)
        self.assertIn('Hiện dạng thẻ | checked=true bash="<SELF>" param1=--cards param2=off', cards)

        self.assertNotIn(" image=", plain)
        self.assertIn("5 giờ: 0%  (reset sau 2 giờ 15 phút)", plain)
        self.assertIn('Hiện dạng thẻ | bash="<SELF>" param1=--cards param2=on', plain)
