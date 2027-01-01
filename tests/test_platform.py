"""Composition root: OS detection and which sources each OS gets."""
import srcpath  # noqa: F401  (must come first)

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from claude_usage import platform_setup
from claude_usage.domain import ClaudeSession, Window
from claude_usage.infra import HttpResponse, UrllibHttpClient
from claude_usage.platform_setup import (LINUX, MACOS, WINDOWS, Host, build, build_claude_sources,
                                         detect_os)
from claude_usage.sources import (ConfTokenSource, CredentialsFileSource, EnvTokenSource, FallbackSource,
                                  KeychainSource, ShellTokenSource, UserConfig, keychain_service)

from fakes import FakeServer, Plan

P = "anthropic-ratelimit-unified-"


def tok(name):
    return "sk-ant-oat01-" + name


class FakeClock:
    def __init__(self, t=None):
        self.t = time.time() if t is None else t

    def now(self):
        return self.t


def call_build_sources(host, config, clock):
    from claude_usage.i18n import Translator
    return build_claude_sources(host, config, clock, Translator())


class DetectOs(unittest.TestCase):
    def test_platforms(self):
        self.assertEqual(detect_os("darwin"), MACOS)
        self.assertEqual(detect_os("linux"), LINUX)
        self.assertEqual(detect_os("linux2"), LINUX)
        self.assertEqual(detect_os("freebsd13"), LINUX)
        self.assertEqual(detect_os("win32"), WINDOWS)

    def test_current_platform_is_one_of_the_three(self):
        self.assertIn(detect_os(), (MACOS, LINUX, WINDOWS))


class HostTest(unittest.TestCase):
    def test_paths(self):
        h = Host(LINUX, "/home/u", {}, "/p/plugin.py")
        self.assertEqual(h.cache_dir, os.path.join("/home/u", ".cache", "claude-usage"))
        self.assertEqual(h.conf_path, os.path.join("/home/u", ".config", "claude-usage.conf"))

    def test_current_uses_userprofile_on_windows_and_home_elsewhere(self):
        env = {"HOME": "/home/u", "USERPROFILE": "C:\\Users\\u"}
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(platform_setup, "detect_os", return_value=WINDOWS):
                self.assertEqual(Host.current().home, "C:\\Users\\u")
            with mock.patch.object(platform_setup, "detect_os", return_value=LINUX):
                self.assertEqual(Host.current().home, "/home/u")
            with mock.patch.object(platform_setup, "detect_os", return_value=MACOS):
                h = Host.current()
                self.assertEqual((h.os_name, h.home), (MACOS, "/home/u"))


class TempHome(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="cub-plat-"))
        self.addCleanup(shutil.rmtree, self.home, True)

    def write(self, rel, text, mode=None):
        p = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        if mode is not None:
            os.chmod(p, mode)
        return p

    def host(self, os_name, env=None):
        return Host(os_name, self.home, env or {}, os.path.join(self.home, "plugin.py"))

    def sources(self, os_name, config=None, env=None, clock=None):
        return call_build_sources(self.host(os_name, env), config or UserConfig(),
                                  clock or FakeClock())


def kinds(sources):
    return [type(s) for s in sources]


class BuildSourcesTest(TempHome):
    def test_macos_has_the_keychain_first(self):
        # The credentials file is only a fallback for an empty keychain on macOS.
        sources = self.sources(MACOS)
        self.assertEqual(kinds(sources), [FallbackSource, ShellTokenSource, EnvTokenSource,
                                          ConfTokenSource])
        self.assertIsInstance(sources[0]._primary, KeychainSource)
        self.assertIsInstance(sources[0]._fallback, CredentialsFileSource)

    def test_linux_and_windows_have_no_keychain(self):
        for os_name in (LINUX, WINDOWS):
            with self.subTest(os=os_name):
                self.assertEqual(kinds(self.sources(os_name)),
                                 [CredentialsFileSource, ShellTokenSource, EnvTokenSource,
                                  ConfTokenSource])

    def test_hiding_logins_drops_the_login_sources(self):
        for os_name in (MACOS, LINUX, WINDOWS):
            with self.subTest(os=os_name):
                got = kinds(self.sources(os_name, UserConfig(show_logins=False)))
                self.assertEqual(got, [ShellTokenSource, EnvTokenSource, ConfTokenSource])

    def credentials_file_account_labels(self, os_name, expires_ms):
        self.write(".claude/.credentials.json",
                   json.dumps({"claudeAiOauth": {"accessToken": "A", "expiresAt": expires_ms}}))
        clock = FakeClock(1000.0)
        sources = [s._fallback if isinstance(s, FallbackSource) else s
                   for s in self.sources(os_name, clock=clock)]
        source = [s for s in sources if isinstance(s, CredentialsFileSource)][0]
        return [a.label for a in source.accounts()]

    def test_macos_hides_an_expired_credentials_file(self):
        self.assertEqual(self.credentials_file_account_labels(MACOS, 500_000), [])
        self.assertEqual(self.credentials_file_account_labels(MACOS, 2_000_000), ["claude"])

    def test_linux_and_windows_keep_an_expired_credentials_file(self):
        for os_name in (LINUX, WINDOWS):
            with self.subTest(os=os_name):
                self.assertEqual(self.credentials_file_account_labels(os_name, 500_000), ["claude"])

    def test_claude_config_dir_from_the_environment_is_searched(self):
        custom = os.path.join(self.home, "elsewhere")
        self.write("elsewhere/.credentials.json",
                   json.dumps({"claudeAiOauth": {"accessToken": "A"}}))
        env = {"CLAUDE_CONFIG_DIR": custom}
        source = [s for s in self.sources(LINUX, env=env) if isinstance(s, CredentialsFileSource)][0]
        self.assertEqual([os.path.dirname(a.path) for a in source.accounts()], [custom])

    def test_environment_token_source(self):
        env = {"CLAUDE_CODE_OAUTH_TOKEN": tok("ENV")}
        source = [s for s in self.sources(LINUX, env=env) if isinstance(s, EnvTokenSource)][0]
        self.assertEqual([(a.label, a.token()) for a in source.accounts()], [("env", tok("ENV"))])

    def test_conf_token_source_uses_the_given_config(self):
        self.write("t.txt", tok("CONF"))
        cfg = UserConfig((("work", os.path.join(self.home, "t.txt")),))
        source = [s for s in self.sources(LINUX, cfg) if isinstance(s, ConfTokenSource)][0]
        self.assertEqual([(a.label, a.token()) for a in source.accounts()], [("work", tok("CONF"))])

    def test_shell_scan_reads_posix_rc_files_on_every_os(self):
        self.write(".zshrc", "alias claude-w='CLAUDE_CODE_OAUTH_TOKEN=%s claude'\n" % tok("RC"))
        for os_name in (LINUX, WINDOWS, MACOS):
            with self.subTest(os=os_name):
                source = [s for s in self.sources(os_name) if isinstance(s, ShellTokenSource)][0]
                self.assertEqual([a.label for a in source.accounts()], ["claude-w"])

    def test_powershell_profile_and_scripts_are_scanned_only_on_windows(self):
        self.write(os.path.join("Documents", "PowerShell", "Microsoft.PowerShell_profile.ps1"),
                   'function claude-ps { $env:CLAUDE_CODE_OAUTH_TOKEN = "%s"; claude @args }\n'
                   % tok("PS"))
        self.write(os.path.join("bin", "claude-ci.cmd"), "set CLAUDE_CODE_OAUTH_TOKEN=%s\n" % tok("CMD"))

        def labels(os_name):
            source = [s for s in self.sources(os_name) if isinstance(s, ShellTokenSource)][0]
            return [a.label for a in source.accounts()]

        self.assertEqual(labels(WINDOWS), ["claude-ps", "claude-ci.cmd"])
        if os.name != "nt":  # Windows reports .cmd files as executable, so posix rules match too
            self.assertEqual(labels(LINUX), [])

    @unittest.skipIf(os.name == "nt", "exec bits are not meaningful on Windows")
    def test_posix_scripts_need_the_exec_bit(self):
        self.write("bin/claude-ci", "export CLAUDE_CODE_OAUTH_TOKEN=%s\n" % tok("X"), 0o755)
        self.write("bin/not-exec", "export CLAUDE_CODE_OAUTH_TOKEN=%s\n" % tok("Y"), 0o644)
        source = [s for s in self.sources(LINUX) if isinstance(s, ShellTokenSource)][0]
        self.assertEqual([a.label for a in source.accounts()], ["claude-ci"])


class FakeHttp:
    """Anthropic answers rate-limit headers; everything else (GitHub) is an error."""

    def __init__(self, clock):
        self.clock = clock
        self.requests = []

    def request(self, url, method="GET", headers=None, body=None, timeout=15):
        self.requests.append((method, url))
        if url.endswith("/v1/messages"):
            now = int(self.clock.now())
            return HttpResponse(200, {
                P + "5h-utilization": "0.1", P + "5h-reset": str(now + 3600),
                P + "7d-utilization": "0.2", P + "7d-reset": str(now + 86400)})
        return HttpResponse(404)


class BuildTest(TempHome):
    def test_build_wires_a_working_app(self):
        self.write(".config/claude-usage.conf", "keychain = off\nci = ~/t.txt\n")
        self.write("t.txt", tok("CI"))
        clock = FakeClock()
        http = FakeHttp(clock)
        services = build(self.host(LINUX), clock=clock, http=http)
        menu = services.app.menu()
        self.assertEqual(menu.title, "C 10/20")
        self.assertIn("C: ci - token", [i.text for i in menu.items])
        self.assertFalse(menu.update_available)
        # The result is cached under the home dir, and the run log is written next to it.
        self.assertTrue(os.path.isfile(os.path.join(self.home, ".cache", "claude-usage", "last-run.log")))

    def fake_cli(self, name, script):
        """An executable `name` in ~/.local/bin that runs tests/<script> like the real CLI."""
        here = os.path.dirname(os.path.abspath(__file__))
        path = self.write(".local/bin/" + name, "#!/bin/sh\nexec '%s' '%s' \"$@\"\n"
                          % (sys.executable, os.path.join(here, script)))
        os.chmod(path, 0o755)

    @unittest.skipIf(os.name == "nt", "fake CLIs are shell scripts")
    def test_codex_and_agy_accounts_flow_from_discovery_to_the_menu(self):
        # The real flow with the real CLIs replaced: found on a minimal PATH (as SwiftBar runs
        # it), discovered from their home folders, read over their own protocols, then shown.
        self.write(".config/claude-usage.conf", "keychain = off\nci = ~/t.txt\n")
        self.write("t.txt", tok("CI"))
        self.write(".codex/auth.json", json.dumps({"auth_mode": "chatgpt", "tokens": {"a": "b"}}))
        os.makedirs(os.path.join(self.home, ".gemini", "antigravity-cli"))
        self.fake_cli("codex", "fake_codex.py")
        self.fake_cli("agy", "fake_agy.py")
        clock = FakeClock()
        env = {"PATH": "/usr/bin:/bin", "HOME": self.home}
        services = build(self.host(MACOS, env), clock=clock, http=FakeHttp(clock))
        menu = services.app.menu()
        texts = [i.text for i in menu.items]
        self.assertEqual(menu.title.split()[0::2], ["C", "Cx", "Ag"])
        self.assertTrue(any("x@y.com" in t for t in texts), texts)
        self.assertTrue(any("Gemini" in t for t in texts), texts)

    @unittest.skipIf(os.name == "nt", "fake CLIs are shell scripts")
    def test_a_failing_cli_is_run_again_by_the_next_check_not_by_every_redraw(self):
        self.write(".config/claude-usage.conf", "keychain = off\n")
        os.makedirs(os.path.join(self.home, ".gemini", "antigravity-cli"))
        self.fake_cli("agy", "fake_agy.py")
        cache = os.path.join(self.home, ".cache", "claude-usage")
        ran = os.path.join(self.home, "agy-ran")

        def redraw(mode, minutes_later=0, refresh=False):
            """(whether agy ran, whether the menu shows its numbers, its error)"""
            if os.path.exists(ran):
                os.remove(ran)
            for name in os.listdir(cache) if os.path.isdir(cache) else ():
                path = os.path.join(cache, name)
                os.utime(path, (os.path.getmtime(path) - 60 * minutes_later,) * 2)
            clock = FakeClock()
            clock.t = time.time()
            app = build(self.host(MACOS, {"PATH": "/usr/bin:/bin", "HOME": self.home,
                                          "FAKE_AGY_MODE": mode, "FAKE_AGY_ARGS": ran}),
                        clock=clock, http=FakeHttp(clock)).app
            if refresh:
                app.refresh()
                self.assertTrue(os.path.exists(ran))
                os.remove(ran)
            row = app.rows()[0]
            return os.path.exists(ran), row.usage is not None, "/credits failed" in (row.error or "")

        self.assertEqual(redraw("missing_fraction"), (True, True, False))
        self.assertEqual(redraw("error_status", minutes_later=4), (True, True, True))
        self.assertEqual(redraw("error_status", minutes_later=1), (False, True, True))
        self.assertEqual(redraw("error_status", minutes_later=4), (True, True, True))
        # "Refresh now" always asks, and the redraw after it does not ask a second time.
        self.assertEqual(redraw("error_status", refresh=True), (False, True, True))
        self.assertEqual(redraw("missing_fraction", refresh=True), (False, True, False))
        self.assertEqual(redraw("missing_fraction", minutes_later=4), (True, True, False))

    @unittest.skipIf(os.name == "nt", "fake CLIs are shell scripts")
    def test_a_limit_past_crit_notifies_once_unless_the_account_is_hidden(self):
        # The fake Codex reports 78% of its 5-hour limit, past crit = 75, and 73% of its weekly
        # limit with 3 of 7 days left, on pace to run out before that reset.
        self.write(".codex/auth.json", json.dumps({"auth_mode": "chatgpt", "tokens": {"a": "b"}}))
        self.fake_cli("codex", "fake_codex.py")
        clock = FakeClock()
        host = self.host(MACOS, {"PATH": "/usr/bin:/bin", "HOME": self.home})

        class Recorder:
            def __init__(self):
                self.sent = []

            def notify(self, title, body):
                self.sent.append((title, body))

        hidden = Recorder()
        self.write(".config/claude-usage.conf", "keychain = off\ncrit = 75\nhide = codex\n")
        build(host, clock=clock, http=FakeHttp(clock), notifier=hidden).app.menu()
        self.assertEqual(hidden.sent, [])

        shown = Recorder()
        self.write(".config/claude-usage.conf", "keychain = off\ncrit = 75\n")
        for _ in range(2):  # the second menu must not repeat the alert
            build(host, clock=clock, http=FakeHttp(clock), notifier=shown).app.menu()
        self.assertEqual([title for title, _ in shown.sent], ["Codex", "Codex"])
        self.assertIn("78%", shown.sent[0][1])
        self.assertIn("theo đà này sẽ hết", shown.sent[1][1])

    def test_providers_can_be_switched_off(self):
        self.write(".config/claude-usage.conf", "keychain = off\ncodex = off\nagy = off\n")
        self.write(".codex/auth.json", json.dumps({"auth_mode": "chatgpt", "tokens": {"a": "b"}}))
        os.makedirs(os.path.join(self.home, ".gemini", "antigravity-cli"))
        self.fake_cli("codex", "fake_codex.py")
        self.fake_cli("agy", "fake_agy.py")
        clock = FakeClock()
        services = build(self.host(MACOS, {"PATH": "/usr/bin:/bin", "HOME": self.home}),
                         clock=clock, http=FakeHttp(clock))
        self.assertEqual(services.app.menu().title, "AI ?")

    @unittest.skipIf(os.name == "nt", "nvm's folders are POSIX")
    def test_a_dangling_nvm_link_does_not_stop_the_menu(self):
        os.makedirs(os.path.join(self.home, ".nvm", "versions", "node", "v20"))
        os.symlink("/nowhere", os.path.join(self.home, ".nvm", "versions", "node", "v20", "bin"))
        self.assertEqual(build(self.host(LINUX), http=FakeHttp(FakeClock())).app.menu().title, "AI ?")

    @unittest.skipUnless(hasattr(time, "tzset"), "no tzset")
    def test_a_tray_that_keeps_running_follows_a_change_of_time_zone(self):
        self.write(".config/claude-usage.conf", "keychain = off\nci = ~/t.txt\n")
        self.write("t.txt", tok("CI"))
        clock = FakeClock(1_800_000_000)  # Friday 2027-01-15 08:00 UTC

        class Http(FakeHttp):
            def request(self, *args, **kw):
                r = super().request(*args, **kw)
                r.headers[P + "7d-reset"] = str(int(clock.now()) + 3 * 86400)
                return r

        def weekly():  # what the tray's process does each minute
            menu = build(self.host(LINUX), clock=clock, http=Http(clock)).app.menu()
            return next(i.text for i in menu.items if i.text.startswith("Tuần: "))

        self.addCleanup(time.tzset)
        with mock.patch.dict(os.environ, {"TZ": "UTC0"}):
            time.tzset()
            self.assertIn("08:00 thứ Hai", weekly())
            os.environ["TZ"] = "ICT-7"  # the process is not told
            self.assertIn("15:00 thứ Hai", weekly())

    def test_build_without_any_account(self):
        self.write(".config/claude-usage.conf", "keychain = off\n")
        clock = FakeClock()
        services = build(self.host(LINUX), clock=clock, http=FakeHttp(clock))
        self.assertEqual(services.app.menu().title, "AI ?")

    def test_updater_targets_the_plugin_file(self):
        self.write(".config/claude-usage.conf", "keychain = off\n")
        clock = FakeClock()
        services = build(self.host(LINUX), clock=clock, http=FakeHttp(clock))
        self.assertFalse(services.updater.update())  # GitHub says 404: nothing to install


class PerTokenHttp(FakeHttp):
    """Anthropic answers each token with its own 5-hour % (weekly 20%, resets in 1h and 1d)."""

    def __init__(self, clock, five_by_token):
        super().__init__(clock)
        self.five = five_by_token
        self.weekly = "0.2"

    def request(self, url, method="GET", headers=None, body=None, timeout=15):
        r = super().request(url, method, headers, body, timeout)
        if url.endswith("/v1/messages"):
            token = (headers or {}).get("Authorization", "")[len("Bearer "):]
            r.headers[P + "5h-utilization"] = str(self.five[token])
            r.headers[P + "7d-utilization"] = self.weekly
        return r


class FakeKeychain:
    """The macOS keychain with a login per service name, never the real one. A token of None:
    the item holds only the login of an MCP server. asked: every secret looked up."""

    def __init__(self, tokens_by_service):
        self.tokens = tokens_by_service
        self.asked = []
        self.answering = True

    def services(self, prefix):
        return sorted(s for s in self.tokens if s.startswith(prefix))

    def password(self, service):
        self.asked.append(service)
        if not self.answering:  # e.g. an unlock dialog nobody clicks
            raise subprocess.TimeoutExpired("security", 10)
        token = self.tokens[service]
        return json.dumps({"claudeAiOauth": {"accessToken": token}} if token else {"mcpOAuth": {}})


class ClaudeDirsTest(TempHome):
    """Helpers for flows over Claude config dirs; no tests of its own."""

    def login(self, rel_dir, token):
        self.write(os.path.join(rel_dir, ".credentials.json"),
                   json.dumps({"claudeAiOauth": {"accessToken": token}}))

    def session_line(self, os_name, http, env):
        """Probe once through the menu, then the session line from the cache alone."""
        host = self.host(os_name, env)
        build(host, clock=http.clock, http=http).app.menu()
        probed = len(http.requests)
        line = build(host, clock=http.clock, http=http).app.session_statusline(
            ClaudeSession.from_env(env, self.home))
        self.assertEqual(len(http.requests), probed)  # cache only: no probe, no profile
        return line


class SessionStatuslineTest(ClaudeDirsTest):
    """--statusline --session: the cached limits of the account the Claude Code session that
    runs the command uses, found from its CLAUDE_CONFIG_DIR or CLAUDE_CODE_OAUTH_TOKEN."""

    def test_credentials_dirs_are_matched_by_claude_config_dir(self):
        self.write(".config/claude-usage.conf", "ci = ~/t.txt\n")
        self.write("t.txt", tok("CI"))
        self.login(".claude", "DEFAULT")
        self.login(".claude-work", "WORK")
        http = PerTokenHttp(FakeClock(), {"DEFAULT": "0.11", "WORK": "0.42", tok("CI"): "0.07"})
        work = os.path.join(self.home, ".claude-work")
        self.assertEqual(self.session_line(LINUX, http, {"CLAUDE_CONFIG_DIR": work + "/"}),
                         "W 42/20  5 giờ: 42%  (reset sau 1 giờ)")
        self.assertEqual(self.session_line(LINUX, http, {}), "C 11/20  Tuần: 20%  (reset sau 1 ngày)")
        # The session's own token wins over any stored login, as in Claude Code. It is the
        # environment's token, so the env source names it first.
        self.assertEqual(self.session_line(LINUX, http, {"CLAUDE_CONFIG_DIR": work,
                                                         "CLAUDE_CODE_OAUTH_TOKEN": tok("CI")}),
                         "E 7/20  Tuần: 20%  (reset sau 1 ngày)")
        # A config dir no account belongs to: the whole status line.
        self.assertEqual(self.session_line(LINUX, http, {"CLAUDE_CONFIG_DIR": "/nowhere"}),
                         "C 11/20  W 42/20  C2 7/20")

    def test_keychain_logins_are_matched_by_the_hashed_service_name(self):
        # Claude Code names the keychain item of CLAUDE_CONFIG_DIR=/Users/someone/.claude-work
        # "Claude Code-credentials-18cc900a": sha256 of the value as set, first 8 hex digits.
        keychain = FakeKeychain({"Claude Code-credentials": "DEFAULT",
                                 "Claude Code-credentials-18cc900a": "WORK"})
        self.write(".config/claude-usage.conf", "")
        http = PerTokenHttp(FakeClock(), {"DEFAULT": "0.11", "WORK": "0.42"})
        with mock.patch.object(platform_setup, "Keychain", return_value=keychain):
            work = self.session_line(MACOS, http, {"CLAUDE_CONFIG_DIR": "/Users/someone/.claude-work"})
            default = self.session_line(MACOS, http, {})
            # A trailing slash is another value, so another keychain item: no match.
            other = self.session_line(MACOS, http, {"CLAUDE_CONFIG_DIR": "/Users/someone/.claude-work/"})
        self.assertEqual(work, "1 42/20  5 giờ: 42%  (reset sau 1 giờ)")
        self.assertEqual(default, "C 11/20  Tuần: 20%  (reset sau 1 ngày)")
        self.assertEqual(other, "C 11/20  1 42/20")


class KeychainLookupTest(ClaudeDirsTest):
    """Each secret is a process that can wait 10 s for a locked keychain, so only a probe asks
    for one: not a redraw from the cache, the status line or --json."""

    def setUp(self):
        super().setUp()
        self.write(".config/claude-usage.conf", "")
        self.keychain = FakeKeychain({"Claude Code-credentials": "DEFAULT",
                                      "Claude Code-credentials-mcp": None,
                                      "Claude Code-credentials-work": "WORK"})
        patch = mock.patch.object(platform_setup, "Keychain", return_value=self.keychain)
        patch.start()
        self.addCleanup(patch.stop)
        self.clock = FakeClock()
        self.http = PerTokenHttp(self.clock, {"DEFAULT": "0.11", "WORK": "0.42"})

    def app(self):
        self.keychain.asked.clear()
        return build(self.host(MACOS), clock=self.clock, http=self.http).app

    def test_only_a_probe_looks_a_secret_up_and_once(self):
        # The item without a Claude login has no account anywhere, not even a "?".
        self.assertEqual(self.app().menu().title, "C 11/20  W 42/20")
        self.assertEqual(sorted(self.keychain.asked), sorted(self.keychain.tokens))
        self.keychain.answering = False
        self.assertEqual(self.app().menu().title, "C 11/20  W 42/20")
        self.assertEqual(self.keychain.asked, [])
        session = ClaudeSession("", "", self.home)
        self.assertEqual(self.app().statusline(session), "C 11/20  W 42/20")
        self.assertTrue(self.app().session_statusline(session).startswith("C 11/20  "))
        self.assertEqual([r.label for r in self.app().cached_rows()], ["claude", "claude (work)"])
        self.assertEqual(self.keychain.asked, [])
        # Refresh now with a keychain that does not answer: one wait each, all at the same time.
        self.app().refresh()
        self.assertEqual(sorted(self.keychain.asked), sorted(self.keychain.tokens))

    def test_a_login_added_to_an_item_without_one_shows_up_with_its_error(self):
        self.app().menu()
        self.keychain.tokens["Claude Code-credentials-mcp"] = "NEW"
        self.http.five["NEW"] = "0.3"
        self.assertEqual(self.app().menu(force=True).title, "C 11/20  M 30/20  W 42/20")

    def test_an_item_without_a_login_leaves_the_one_in_the_credentials_file(self):
        work = os.path.join(self.home, ".claude-work")
        for service, folder in (("Claude Code-credentials", ".claude"),
                                (keychain_service(work), ".claude-work")):
            with self.subTest(folder=folder):
                self.keychain.tokens = {service: None}
                self.login(folder, "FILE")
                self.http.five["FILE"] = "0.3"
                for _ in range(2):  # the second one from the cache
                    menu = self.app().menu()
                    self.assertTrue(menu.title.endswith(" 30/20"), menu.title)
                self.assertEqual(self.keychain.asked, [])
                (row,) = self.app().cached_rows()
                self.assertEqual(row.config_dir, os.path.join(self.home, folder))
                self.write(folder + "/.credentials.json", json.dumps(
                    {"claudeAiOauth": {"accessToken": "FILE", "expiresAt": 1000}}))
                self.assertEqual(self.app().menu(force=True).title, "AI ?")  # left behind, expired


class MostRoomFlowTest(ClaudeDirsTest):
    """The menu's most-room line and --best, from discovery through the cache."""

    def test_the_menu_names_it_and_best_gives_its_folder(self):
        self.write(".config/claude-usage.conf", "ci = ~/t.txt\n")
        self.write("t.txt", tok("CI"))
        self.login(".claude", "DEFAULT")
        self.login(".claude-work", "WORK")
        clock = FakeClock()
        # 5-hour % with 1 of 5 hours left: 95% paces to 119%, past every weekly 20% (23% by
        # its reset). work and ci then tie on the weekly limit and the earlier row wins.
        http = PerTokenHttp(clock, {"DEFAULT": "0.95", "WORK": "0.12", tok("CI"): "0.07"})
        host = self.host(LINUX)
        menu = build(host, clock=clock, http=http).app.menu()
        self.assertIn("Còn dư nhiều nhất: W claude (work)", [i.text for i in menu.items])
        best = build(host, clock=clock, http=http).app.most_room()
        self.assertEqual(best.config_dir, os.path.join(self.home, ".claude-work"))

    def test_keychain_items_map_back_to_their_folders(self):
        work = os.path.join(self.home, ".claude-work")
        os.makedirs(work)
        keychain = FakeKeychain({"Claude Code-credentials": "DEFAULT",
                                 keychain_service(work): "WORK",
                                 keychain_service("/gone"): "GONE"})
        self.write(".config/claude-usage.conf", "")
        clock = FakeClock()
        http = PerTokenHttp(clock, {"DEFAULT": "0.95", "WORK": "0.12", "GONE": "0.5"})
        with mock.patch.object(platform_setup, "Keychain", return_value=keychain):
            app = build(self.host(MACOS), clock=clock, http=http).app
            app.menu()
            rows = app.cached_rows()
            best = app.most_room()
        self.assertEqual({r.label: r.config_dir for r in rows},
                         {"claude": os.path.join(self.home, ".claude"),
                          "claude (%s)" % keychain_service(work)[-8:]: work,
                          "claude (%s)" % keychain_service("/gone")[-8:]: ""})
        self.assertEqual(best.config_dir, work)


class ApiOutageFlowTest(ClaudeDirsTest):
    """The Claude API takes requests and never answers, then is back."""

    class Impatient(UrllibHttpClient):
        """Real requests with every timeout cut to a twentieth; records the full one."""

        def __init__(self):
            self.waits = []

        def request(self, url, method="GET", headers=None, body=None, timeout=15):
            if "/v1/messages" in url or "/profile" in url:
                self.waits.append((url.rsplit("/", 1)[1], timeout))
            return super().request(url, method, headers, body, timeout / 20)

    def redraw(self):
        """(bar title, whether it shows an error, what the redraw waited for at most)"""
        self.http.waits.clear()
        app = build(self.host(LINUX, self.env), http=self.http).app
        menu = app.menu(force=True)  # force: as if the cached numbers were too old
        texts = " / ".join(i.text for i in menu.items)
        self.assertIn("C: claude - me@x.y", texts)  # the email stays
        failed = "Số liệu cũ, lần cập nhật vừa rồi bị lỗi / Lỗi: " in texts
        return menu.title, failed, self.http.waits[:]

    def test_redraws_stay_quick_and_the_first_one_after_the_outage_has_the_numbers(self):
        self.write(".config/claude-usage.conf", "")
        self.login(".claude", "LOGIN")
        self.http = self.Impatient()
        plan = Plan({"5h": (0.1, 3600), "7d": (0.2, 86400)}, email="me@x.y")
        with FakeServer({"LOGIN": plan}) as server:
            self.env = {"CLAUDE_USAGE_API": server.url, "CLAUDE_USAGE_GITHUB": server.url,
                        "CLAUDE_USAGE_STATUS": server.url}
            self.assertEqual(self.redraw(), ("C 10/20", False, [("messages", 20), ("profile", 15)]))
            cache = os.path.join(self.home, ".cache", "claude-usage")
            for name in os.listdir(cache):  # a day later the email is due for a check as well
                os.utime(os.path.join(cache, name), (time.time() - 90000,) * 2)
            server.answering.clear()
            self.assertEqual(self.redraw(), ("C 10/20", True, [("messages", 20)]))
            for _ in range(2):
                self.assertEqual(self.redraw(), ("C 10/20", True, [("messages", 5)]))
            self.login(".claude", "OTHER")  # not known whose: the last numbers, marked as old
            self.assertEqual(self.redraw(), ("C 10/20", True, [("messages", 5)]))
            self.login(".claude", "LOGIN")
            # An API that is only slow gets the full wait again every five minutes.
            os.utime(os.path.join(cache, "claude-no-answer.json"), (time.time() - 301,) * 2)
            self.assertEqual(self.redraw(), ("C 10/20", True, [("messages", 20)]))
            plan.windows["5h"] = (0.6, 3600)
            server.answering.set()
            self.assertEqual(self.redraw(), ("C 60/20", False, [("messages", 5), ("profile", 15)]))
            self.assertEqual(self.redraw(), ("C 60/20", False, [("messages", 20)]))
        # A refused connection costs no wait, so it shortens none.
        for _ in range(2):
            self.assertEqual(self.redraw(), ("C 60/20", True, [("messages", 20)]))


class LoginSwitchFlowTest(ClaudeDirsTest):
    """Another login in the same config folder: the email and the numbers in the menu always
    belong to the same one."""

    def setUp(self):
        super().setUp()
        self.write(".config/claude-usage.conf", "")
        self.server = FakeServer({
            "OLD": Plan({"5h": (0.95, 3600), "7d": (0.2, 86400), "7d_oi": (0.7, 86400)}, email="old@x.y"),
            "NEW": Plan({"5h": (0.1, 3600), "7d": (0.3, 86400)}, email="new@x.y")})
        self.server.__enter__()
        self.addCleanup(self.server.__exit__)
        self.login(".claude", "OLD")
        self.assertEqual(self.redraw(force=True), ("C 95/20/70", "C: claude - old@x.y"))
        self.login(".claude", "NEW")

    def menu(self, force=False):
        env = {"CLAUDE_USAGE_API": self.server.url, "CLAUDE_USAGE_GITHUB": self.server.url,
               "CLAUDE_USAGE_STATUS": self.server.url}
        app = build(self.host(LINUX, env)).app
        if force:
            app.refresh()
        return app.menu()

    def redraw(self, force=False):
        menu = self.menu(force)
        return menu.title, next(i.text for i in menu.items if i.text.startswith("C: "))

    def test_the_email_changes_together_with_the_numbers(self):
        self.assertEqual(self.redraw(), ("C 95/20/70", "C: claude - old@x.y"))  # from the cache
        self.assertEqual(self.redraw(force=True), ("C 10/30", "C: claude - new@x.y"))

    def test_the_last_7_days_and_the_pace_are_those_of_the_login_shown(self):
        # Measured under the old login for two hours.
        path = os.path.join(self.home, ".cache", "claude-usage", "history.jsonl")
        with open(path, encoding="utf-8") as f:
            old = json.loads(f.readline())
        now = int(time.time())
        with open(path, "w", encoding="utf-8") as f:
            for minutes in range(120, 0, -5):
                f.write(json.dumps(dict(old, t=now - minutes * 60)) + "\n")

        def last_week():
            return [i.text for i in self.menu().items if i.text.startswith("7 ngày qua")]

        os.remove(os.path.join(self.home, ".cache", "claude-usage", "last-week.json"))
        self.assertEqual(last_week(), ["7 ngày qua (đo được 2/168 giờ), cao nhất: 5 giờ: 95%"])
        self.redraw(force=True)  # reads the new login, within the hour the summary is kept
        self.assertEqual(last_week(), [])
        history = build(self.host(LINUX)).history
        key = old["key"]
        self.assertEqual([pct for _, pct in history.samples(key, Window("5h", 10.0, old["reset"]))], [10.0])
        self.assertEqual(len(history.records()), 24 + 2)  # --history still lists every reading

    def test_a_refused_new_login_does_not_show_the_old_account(self):
        self.server.plans["NEW"].status = 403
        self.server.plans["NEW"].error = "not allowed"
        for _ in range(2):
            self.assertEqual(self.redraw(force=True), ("C ?", "C: claude"))

    def test_a_renewed_token_keeps_the_last_numbers_through_an_error(self):
        self.server.plans["NEW"] = Plan(status=500, error="oops", email="old@x.y")
        self.assertEqual(self.redraw(force=True), ("C 95/20/70", "C: claude - old@x.y"))

    def test_the_old_accounts_model_limit_is_not_filled_in_for_the_new_one(self):
        self.server.plans["NEW"].fable = 529
        self.assertEqual(self.redraw(force=True), ("C 10/30", "C: claude - new@x.y"))


class SameNameFlowTest(ClaudeDirsTest):
    """Two accounts found under one name, e.g. two tokens in one script."""

    def setUp(self):
        super().setUp()
        self.write(".config/claude-usage.conf", "keychain = off\n")
        self.write("bin/claude-any", "#!/bin/sh\ncase $1 in\n"
                   "a) CLAUDE_CODE_OAUTH_TOKEN=%s claude ;;\nb) CLAUDE_CODE_OAUTH_TOKEN=%s claude ;;\nesac\n"
                   % (tok("A"), tok("B")), 0o755)
        self.clock = FakeClock()
        outer = self

        class Http(PerTokenHttp):
            def request(self, url, method="GET", headers=None, body=None, timeout=15):
                r = super().request(url, method, headers, body, timeout)
                if (headers or {}).get("Authorization", "").endswith(tok("B")):
                    r.headers[P + "5h-reset"] = str(outer.end_of_b)
                return r

        self.end_of_b = int(self.clock.now()) + 4 * 3600
        self.http = Http(self.clock, {tok("A"): "0.95", tok("B"): "0.96"})

    @unittest.skipIf(os.name == "nt", "scripts are found by their mode")
    def test_each_alerts_once_and_can_be_hidden_alone(self):
        notes = []
        notifier = mock.Mock(notify=lambda title, body: notes.append(body))
        for _ in range(3):
            menu = build(self.host(LINUX), clock=self.clock, http=self.http, notifier=notifier).app.menu()
            self.clock.t += 60
        self.assertEqual(menu.title, "A 95/20  A2 96/20")
        self.assertEqual(len(notes), 2, notes)
        labels = [i.action.value for i in menu.items if i.action and i.action.kind == "hide_account"]
        self.assertEqual(labels, ["claude-any", "claude-any (2)"])
        self.write(".config/claude-usage.conf", "keychain = off\nhide = %s\n" % labels[1])
        self.assertEqual(build(self.host(LINUX), clock=self.clock, http=self.http).app.menu().title, "A 95/20")


class BrokenLoginFlowTest(ClaudeDirsTest):
    def test_a_login_with_a_null_token_keeps_the_other_accounts_in_the_menu(self):
        self.write(".config/claude-usage.conf", "work = ~/t.txt\n")
        self.write("t.txt", tok("WORK"))
        self.login(".claude", None)
        http = PerTokenHttp(FakeClock(), {tok("WORK"): "0.42"})
        menu = build(self.host(LINUX), clock=http.clock, http=http).app.menu()
        self.assertEqual(menu.title, "C ?  W 42/20")
        self.assertTrue(any(i.text.startswith("Lỗi: TypeError") for i in menu.items))


class HistoryPaceFlowTest(ClaudeDirsTest):
    """The recent rate from the history reaches both the menu warning and the notification."""

    def test_a_burst_in_the_history_warns_in_the_menu_and_notifies(self):
        self.write(".config/claude-usage.conf", "keychain = off\nci = ~/t.txt\n")
        self.write("t.txt", tok("CI"))
        clock = FakeClock()
        # 80% after 4 of 5 hours: on average it lasts exactly until the reset in 1h.
        http = PerTokenHttp(clock, {tok("CI"): "0.8"})
        host = self.host(LINUX)

        class Recorder:
            def __init__(self):
                self.sent = []

            def notify(self, title, body):
                self.sent.append(body)

        quiet = Recorder()
        menu = build(host, clock=clock, http=http, notifier=quiet).app.menu()
        self.assertFalse(any("Theo đà này" in i.text for i in menu.items))
        self.assertEqual(quiet.sent, [])

        # Earlier probes of this period: 20% 80 minutes ago, 50% 40 minutes ago. Probed again
        # 200 s later, the rate is 60% in 83 minutes, so the last 20% go in about 28 minutes.
        key = build(host, clock=clock, http=http).app.cached_rows()[0].key
        now = int(clock.now())
        with open(os.path.join(self.home, ".cache", "claude-usage", "history.jsonl"), "a") as f:
            for ago, pct in ((80, 20.0), (40, 50.0)):
                f.write(json.dumps({"t": now - ago * 60, "key": key, "kind": "5h", "name": "",
                                    "pct": pct, "reset": now + 3600}) + "\n")
        clock.t += 200  # past the cache: probe again (still 80%)
        loud = Recorder()
        menu = build(host, clock=clock, http=http, notifier=loud).app.menu()
        self.assertIn("Theo đà này sẽ hết sau ~28 phút, trước khi reset", [i.text for i in menu.items])
        self.assertEqual(len(loud.sent), 1)
        self.assertIn("5 giờ: theo đà này sẽ hết sau 28 phút", loud.sent[0])
        # So does the status line of a session of that account.
        line = build(host, clock=clock, http=http).app.session_statusline(
            ClaudeSession("", tok("CI"), self.home))
        self.assertEqual(line, "C 80/20  5 giờ: 80%  (reset sau 1 giờ)  "
                               "Theo đà này sẽ hết sau ~28 phút, trước khi reset")
        # --history lists every probe with the account's label.
        services = build(host, clock=clock, http=http)
        csv_rows = services.history.csv(services.app.labels()).splitlines()
        self.assertEqual(len(csv_rows), 1 + 2 + 2 * 2)  # header, the two written, two probes x 2
        self.assertTrue(all(",ci," in r for r in csv_rows[1:]))


class LastWeekFlowTest(ClaudeDirsTest):
    """The last 7 days, from the history to the menu line and --report."""

    def test_the_menu_sums_up_what_was_measured_and_reads_the_history_once_an_hour(self):
        self.write(".config/claude-usage.conf", "keychain = off\nci = ~/t.txt\nnew = ~/n.txt\n")
        self.write("t.txt", tok("CI"))
        self.write("n.txt", tok("NEW"))
        clock = FakeClock()
        http = PerTokenHttp(clock, {tok("CI"): "0.5", tok("NEW"): "0.1"})
        host = self.host(LINUX)
        key = build(host, clock=clock, http=http).app.cached_rows()[0].key
        now = int(clock.now())
        # Two days ago, every 3 minutes for 2.9 hours; at 100% for the last hour, then nothing.
        self.write(".cache/claude-usage/history.jsonl", "".join(
            json.dumps({"t": now - 2 * 86400 + i * 180, "key": key, "kind": "5h", "name": "",
                        "pct": min(100, 60 + i), "reset": now - 2 * 86400 + 3 * 3600}) + "\n"
            for i in range(2, 60)))

        def lines(http):
            return [i.text for i in build(host, clock=clock, http=http).app.menu().items
                    if i.text.startswith("7 ngày qua")]

        # 100% from i = 40 to the reset: 20 * 3 minutes. The account without history has no line.
        want = ["7 ngày qua (đo được 3/168 giờ), cao nhất: 5 giờ: 100% (1.0 giờ ở 100%), Tuần: 20%"]
        self.assertEqual(lines(http), want)
        with mock.patch.object(platform_setup.UsageHistory, "records", side_effect=AssertionError):
            self.assertEqual(lines(http), want)
        # A reading newer than the summary: the peak is never below the line above it.
        clock.t += 200
        http.weekly = "0.45"  # past the 3 minutes between checks
        self.assertEqual(lines(http), [want[0].replace("20%", "45%")])
        self.write(".cache/claude-usage/last-week.json", '[["another", "shape"]]')
        self.assertEqual(lines(http), [want[0].replace("20%", "45%")])


if __name__ == "__main__":
    unittest.main()
