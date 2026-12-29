"""Entry point. Without arguments it prints BitBar output (SwiftBar, Argos)."""
from __future__ import annotations

import json
import sys
import time
from typing import List, Optional

from .domain import AccountRow, ClaudeSession
from .i18n import LANGUAGES, Translator, normalize_language
from .infra import CliLocator, read_stdin
from .notify import Notifier, macos_notifier, notify_send_notifier
from .platform_setup import LINUX, MACOS, WINDOWS, Host, build
from .report import format_report, weekly_report
from .sources import COLORS_KEY, COMPACT_KEY, set_account_hidden, set_conf_value
from .tray import TrayBackend, TrayController, TrayNotifier, relaunch
from .usage import describe_error, session_windows
from .view import COLORS, COMPACT, HIDE_ACCOUNT, LANGUAGE, SHOW_ACCOUNT, Action
from .xbar import ARGOS, SETTING_FLAGS, SWIFTBAR, XbarRenderer

USAGE = """usage: claude-usage [--force | --statusline [--session] | --json | --best | --history | --report |
                     --update | --check-update | --tray |
                     --lang vi|en | --show LABEL | --hide LABEL | --compact on|off |
                     --colors on|off]
  (none)          print the menu for SwiftBar (macOS) or Argos (GNOME)
  --force         probe every account now, ignoring the cache
  --statusline    print the bar title as one line, from the cache only (e.g. Claude Code's
                  statusLine); never probes, so it spends no quota. The limits Claude Code
                  pipes to it are used for that session's account when they are newer
  --statusline --session
                  only the account of the Claude Code session that runs it (matched by its
                  CLAUDE_CONFIG_DIR or CLAUDE_CODE_OAUTH_TOKEN), when its tightest limit
                  resets and whether it runs out before that; the whole line when no account
                  matches. Cache only too
  --json          print every account's cached limits as JSON; never probes either
  --best          print the config folder of the Claude account with the most room left
                  (the menu's suggestion), from the cache; exit 1 when it has none (a token)
  --history       print the recorded history of every probe as CSV (kept about 15 days)
  --report        print a weekly table per account and limit: peak, average, hours at 100% and
                  hours measured, for the last 7 days and the 7 days before, from the
                  recorded history
  --update        install the latest release over this file
  --check-update  ask GitHub for the latest release now (the menu then offers it)
  --tray          run as a tray icon (Windows, Linux desktops without Argos)
  --lang LANG     menu language: vi (default) or en
  --show LABEL    show this account in the bar title again
  --hide LABEL    leave this account out of the bar title (it stays in the menu)
  --compact on    show only an icon in the bar; off shows the numbers again
  --colors on     color the numbers by level; off (default) keeps them in the text color"""


def tray_backend(os_name: str, tr: Translator) -> TrayBackend:
    if os_name == WINDOWS:
        from .tray_win32 import Win32TrayBackend
        return Win32TrayBackend(tr)
    if os_name == LINUX:
        from .tray_gtk import GtkTrayBackend
        return GtkTrayBackend(tr)
    raise SystemExit("--tray is for Windows and Linux; on macOS use SwiftBar")


def change_setting(host: Host, action: Action) -> None:
    """Write a settings action from the menu to the conf file."""
    if action.kind == LANGUAGE:
        set_conf_value(host.conf_path, "language", action.value)
    elif action.kind in (SHOW_ACCOUNT, HIDE_ACCOUNT):
        set_account_hidden(host.conf_path, host.home, action.value, action.kind == HIDE_ACCOUNT)
    elif action.kind in (COMPACT, COLORS):
        set_conf_value(host.conf_path, COMPACT_KEY if action.kind == COMPACT else COLORS_KEY,
                       action.value)


def setting_from_args(args: List[str]) -> Optional[Action]:
    """["--hide", "c-m"] -> Action(HIDE_ACCOUNT, value="c-m"); None for anything else."""
    if len(args) != 2:
        return None
    kind = next((k for k, flag in SETTING_FLAGS.items() if flag == args[0]), None)
    value = args[1].strip()
    if kind == LANGUAGE:
        value = normalize_language(value) or ""
        return Action(kind, value=value) if value in LANGUAGES else None
    if kind in (COMPACT, COLORS):
        return Action(kind, value=value.lower()) if value.lower() in ("on", "off") else None
    return Action(kind, value=value) if kind and value else None


def run_tray(host: Host) -> None:
    # Services are rebuilt on every refresh so edits to the conf file (language, tokens)
    # apply without restarting the tray.
    services = build(host)
    backend = tray_backend(host.os_name, services.tr)
    notifier = TrayNotifier(backend)
    TrayController(
        backend=backend,
        build_menu=lambda force: build(host, notifier=notifier).app.menu(force=force),
        refresh=lambda: build(host).app.refresh(),
        update=services.updater.update,
        check_update=lambda: build(host).app.newer_release(fresh=True),
        restart=relaunch,
        translator=lambda: build(host).tr,
        change_setting=lambda action: change_setting(host, action),
    ).run()


def xbar_notifier(host: Host) -> Notifier:
    """SwiftBar (or osascript) on macOS, notify-send under Argos."""
    if host.os_name == MACOS:
        return macos_notifier(host.env)
    return notify_send_notifier(CliLocator(host.home, host.env, host.os_name == WINDOWS))


def write_utf8(text: str) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # the menu text is not ASCII
    sys.stdout.write(text)


def print_menu(host: Host) -> None:
    flavor = ARGOS if "ARGOS_MENU_OPEN" in host.env else SWIFTBAR
    menu = build(host, notifier=xbar_notifier(host)).app.menu()
    write_utf8(XbarRenderer(host.self_path, flavor).render(menu))


def print_best(row: Optional[AccountRow]) -> int:
    """--best: the config folder to start Claude Code with. Without CLAUDE_CONFIG_DIR it is
    ~/.claude; setting it, even to that folder, makes Claude Code use another keychain item."""
    if row is None:
        print("no Claude account with room left", file=sys.stderr)
        return 1
    if not row.config_dir:
        print("%s %s has the most room but no config folder (a token or an unknown keychain "
              "item)" % (row.short, row.label), file=sys.stderr)
        return 1
    write_utf8(row.config_dir + "\n")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    host = Host.current()
    if args == ["--update"]:
        try:
            build(host).updater.update()
        except Exception as e:
            print(describe_error(e), file=sys.stderr)
            # SwiftBar redraws the menu, which now says why, only after an action that exits 0.
            return 0 if "SWIFTBAR_PLUGIN_PATH" in host.env else 1
    elif args == ["--check-update"]:
        build(host).app.newer_release(fresh=True)
    elif args == ["--force"]:
        build(host).app.refresh()
    elif sorted(args) in (["--statusline"], ["--session", "--statusline"]):
        app = build(host).app
        line = app.session_statusline if "--session" in args else app.statusline
        write_utf8(line(ClaudeSession.from_env(host.env, host.home),
                        session_windows(read_stdin())) + "\n")
    elif args == ["--json"]:
        rows = build(host).app.cached_rows()
        write_utf8(json.dumps([r.to_dict() for r in rows], indent=2, ensure_ascii=False) + "\n")
    elif args == ["--best"]:
        return print_best(build(host).app.most_room())
    elif args == ["--history"]:
        services = build(host)
        write_utf8(services.history.csv(services.app.labels()))
    elif args == ["--report"]:
        services = build(host)
        rows = weekly_report(services.history.records(), time.time())
        labels = {r.key: r.label for r in services.app.cached_rows()}  # the menu's accounts
        write_utf8(format_report(rows, labels, services.tr,
                                 services.presenter.window_name))
    elif args == ["--tray"]:
        run_tray(host)
    elif setting_from_args(args):
        change_setting(host, setting_from_args(args))
    elif not args:
        print_menu(host)
    else:
        print(USAGE, file=sys.stderr)
        return 2
    return 0
