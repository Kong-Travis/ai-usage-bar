"""SwiftBar output of the shipped plugin, pinned byte for byte.

Run with UPDATE_GOLDEN=1 to rewrite the files in tests/golden/ (only when an output change is
intended).
"""
from __future__ import annotations

import json
import os
import re
import time
import unittest

from fakes import BUNDLE, FakeHome, FakeServer, Plan, claude_usage, run_plugin, tok

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden")
HOUR, DAY = 3600, 86400
# notify = off: the plugin runs for real here, and its alerts would show on this desktop.
CONF_NO_KEYCHAIN = "keychain = off\nnotify = off\n"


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


class CurrentNumbers(unittest.TestCase):
    """What the menu and the status line say about a limit is true now, not when it was read."""

    def setUp(self):
        self.home = FakeHome()
        self.addCleanup(self.home.cleanup)
        self.home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "work = ~/work.txt\n")
        self.home.write("work.txt", tok("WORK"))
        self.plan = Plan({"5h": (0.13, 2 * HOUR), "7d": (0.08, 3 * DAY), "7d_oi": (0.5, 3 * DAY)})
        self.now = int(time.time())

    def cache(self, usage, age):
        import hashlib
        key = hashlib.sha256(tok("WORK").encode()).hexdigest()[:16]
        path = self.home.write(".cache/claude-usage/%s.json" % key, json.dumps(usage.to_dict()))
        os.utime(path, (self.now - age, self.now - age))

    def title(self, *args, **kw):
        with FakeServer({tok("WORK"): self.plan}) as server:
            return run_plugin(self.home, server, *args, **kw).splitlines()[0].split(" |")[0]

    def test_a_reset_days_away_says_its_local_weekday_and_hour(self):
        # Midnight UTC three days on, which is 07:00 in Vietnam.
        reset = (self.now // DAY + 3) * DAY
        self.cache(claude_usage(10.0, self.now + HOUR, 8.0, reset), age=60)
        with FakeServer() as server:
            menu = run_plugin(self.home, server, extra_env={"TZ": "ICT-7", "CLAUDE_USAGE_LANG": "en"})
        self.assertRegex(menu, r"Weekly: 8%%  \(resets in [23]d.*, %s 07:00\)\n"
                         % time.strftime("%a", time.gmtime(reset)))

    def test_a_limit_that_reset_since_the_last_check_is_checked_again_at_once(self):
        self.cache(claude_usage(100.0, self.now - 10, 8.0, self.now + 3 * DAY), age=60)
        self.assertEqual(self.title(), "W 13/8/50")

    def test_a_limit_that_reset_since_the_last_reading_is_unknown_not_used_up(self):
        self.cache(claude_usage(100.0, self.now - HOUR, 8.0, self.now + 3 * DAY), age=2 * HOUR)
        self.assertEqual(self.title("--statusline"), "W ?/8")
        self.plan = Plan({}, status=500)
        self.assertEqual(self.title(), "W ?/8")

    def test_fable_keeps_its_last_number_while_fable_is_overloaded(self):
        self.cache(claude_usage(10.0, self.now + 2 * HOUR, 8.0, self.now + 3 * DAY,
                                [("Fable", 50.0, self.now + 3 * DAY)]), age=HOUR)
        self.plan.fable = 529
        self.assertEqual(self.title(), "W 13/8/50")

    def test_the_status_line_takes_the_newer_numbers_claude_code_sends_it(self):
        self.cache(claude_usage(10.0, self.now + HOUR, 30.0, self.now + 3 * DAY), age=HOUR)
        env = {"CLAUDE_CODE_OAUTH_TOKEN": tok("WORK")}

        def line(five, weekly, *args, **kw):
            limits = {"five_hour": {"used_percentage": five, "resets_at": self.now + HOUR},
                      "seven_day": {"used_percentage": weekly, "resets_at": self.now + 3 * DAY}}
            return self.title("--statusline", *args, stdin=json.dumps({"rate_limits": limits}), **kw)

        # Within a period a number only grows, so the higher one is the newer one.
        self.assertEqual(line(23.5, 12, extra_env=env), "E 24/30")
        self.assertTrue(line(42, 31, "--session", extra_env=env).startswith("E 42/31  5 "))
        # Another account's session changes only its own numbers, here never read before.
        self.assertEqual(line(42, 31, extra_env={"CLAUDE_CODE_OAUTH_TOKEN": tok("OTHER")}),
                         "E 42/31  W 10/30")
        for junk in ("not json", "[]", '{"rate_limits": {"five_hour": {"used_percentage": "x"}}}'):
            self.assertEqual(self.title("--statusline", stdin=junk, extra_env=env), "E 10/30")


# The weekday and hour of a reset days away: they depend on when and where the test runs.
RESET_DAY = re.compile(r"(?<=, )(\d\d:\d\d (thứ \w+|Chủ nhật)|(Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d\d:\d\d)(?=\))")


class GoldenSwiftBar(unittest.TestCase):
    def check(self, name: str, lang: str = ""):
        got = RESET_DAY.sub("<RESET DAY>", render(name, extra_env={"CLAUDE_USAGE_LANG": lang} if lang else None))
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
            self.assertEqual(conf, CONF_NO_KEYCHAIN + "work = ~/tokens/work.txt\nlanguage = vi\n")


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
                self.assertEqual(self.conf(home), CONF_NO_KEYCHAIN + "work = ~/tokens/work.txt\n"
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
                self.assertEqual(self.conf(home), CONF_NO_KEYCHAIN + "work = ~/tokens/work.txt\n"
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


class UpdateNow(unittest.TestCase):
    """The menu's Update now under SwiftBar, which drops stderr and redraws only after exit 0."""

    def test_a_failure_shows_in_the_menu_until_an_update_works(self):
        with open(BUNDLE, encoding="utf-8") as f:
            code = f.read()
        with FakeHome() as home:
            home.write(".config/claude-usage.conf", CONF_NO_KEYCHAIN + "language = en\nw = ~/t/w\n")
            home.write("t/w", tok("W"))
            plugin = home.write("claude-usage.1m.py", code)
            plans = {tok("W"): Plan({"5h": (0.1, HOUR), "7d": (0.2, DAY)})}
            with FakeServer(plans, latest_tag="v9.9.9") as server:
                def run(*args):
                    return run_plugin(home, server, *args, plugin=plugin, extra_env={
                        "CLAUDE_USAGE_GITHUB_RAW": server.url, "SWIFTBAR_PLUGIN_PATH": plugin})

                self.assertNotIn("failed", run())
                run("--update")
                self.assertIn("The update failed: RuntimeError: download HTTP 404 | color=gray size=11\n",
                              run())
                server.plugin_code = re.sub(r'(?m)^VERSION = ".*"$', 'VERSION = "9.9.9"', code)
                run("--update")
                menu = run()
            self.assertNotIn("failed", menu)
            self.assertNotIn("New version", menu)
            with open(plugin, encoding="utf-8") as f:
                self.assertEqual(f.read(), server.plugin_code)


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
