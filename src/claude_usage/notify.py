"""Desktop notifications when a usage limit is on pace to run out, gets close or runs out, and
when a limit that got close is available again after its reset.

LimitAlerts decides when to alert (once per level and limit period, remembered in the JSON
cache, because SwiftBar and Argos start a fresh process every minute). A Notifier only shows
the text: osascript on macOS, notify-send on Linux, the tray icon's balloon on Windows.
"""
from __future__ import annotations

import json
import os
import subprocess
from urllib.parse import quote, urlencode
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from .domain import PROVIDER_NAMES, SAME_PERIOD_SECONDS, AccountRow, Clock, Window
from .i18n import EN, VI, Translator
from .infra import Cli, CliLocator, JsonCache
from .pace import Pace, project_pace

NOTIFY_TIMEOUT_SECONDS = 3
NOTIFY_OSASCRIPT = "/usr/bin/osascript"  # Apple's own, never a shim earlier on PATH
NOTIFY_OPEN = "/usr/bin/open"
NOTIFY_CACHE_NAME = "alerts"
# An alert for a limit without a known reset is forgotten after this long, or as soon as the
# limit is seen below the level again.
NOTIFY_FORGET_SECONDS = 8 * 86400
NOTIFY_PACE, NOTIFY_CRIT, NOTIFY_FULL = "pace", "crit", "full"
# Lowest first: an alert also stands for every level below it in the same period.
NOTIFY_LEVELS = (NOTIFY_PACE, NOTIFY_CRIT, NOTIFY_FULL)
# Not a stored level: the message after a crit or full alert's period has reset.
NOTIFY_BACK = "back"

NOTIFY_TEXT = {
    # {left}: "sau 3 giờ" / "in 3h" (Presenter.time_left).
    "notify_pace": {VI: "{account}, {window}: theo đà này sẽ hết {left}",
                    EN: "{account}, {window}: at this pace it runs out {left}"},
    "notify_crit": {VI: "{account}, {window}: đã dùng {pct}%",
                    EN: "{account}, {window}: {pct}% used"},
    "notify_full": {VI: "{account}, {window}: đã hết hạn mức",
                    EN: "{account}, {window}: limit reached"},
    "notify_reset": {VI: ", reset {left}", EN: ", resets {left}"},
    "notify_back": {VI: "{account}, {window}: đã dùng lại được (hiện {pct}%)",
                    EN: "{account}, {window}: available again (now {pct}%)"},
}


class Notifier(Protocol):
    def notify(self, title: str, body: str) -> None:
        """Show a desktop notification. Never raises."""


class NullNotifier:
    """No notifications (an OS without a notifier, or `notify = off`)."""

    def notify(self, title: str, body: str) -> None:
        pass


def osascript_args(title: str, body: str) -> List[str]:
    """osascript arguments that show a notification. The text goes in as run-handler
    arguments after `--`, never into the script source, so nothing in it is interpreted."""
    return ["-e", "on run argv",
            "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
            "-e", "end run", "--", title, body]


def notify_send_args(title: str, body: str) -> List[str]:
    """notify-send arguments; `--` keeps a text starting with "-" from reading as an option."""
    return ["--", title, body]


class CommandNotifier:
    """Shows a notification by running a command-line tool, e.g. osascript or notify-send."""

    def __init__(self, cli: Cli, args: Callable[[str, str], List[str]],
                 timeout: float = NOTIFY_TIMEOUT_SECONDS):
        self._cli = cli
        self._args = args
        self._timeout = timeout

    def notify(self, title: str, body: str) -> None:
        try:
            self._cli.run(self._args(title, body), self._timeout)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass  # a notification is a nicety: never break the menu for it


def osascript_notifier() -> Notifier:
    """macOS notifications through Apple's osascript."""
    return CommandNotifier(Cli((NOTIFY_OSASCRIPT,), os.environ), osascript_args)


def swiftbar_notify_args(plugin: str) -> Callable[[str, str], List[str]]:
    """`open -g swiftbar://notify?...` arguments: SwiftBar shows the notification as itself,
    with the permission the user already gave it, and -g keeps the active app in front."""
    def args(title: str, body: str) -> List[str]:
        query = urlencode({"plugin": plugin, "title": title, "body": body}, quote_via=quote)
        return ["-g", "swiftbar://notify?" + query]
    return args


def macos_notifier(env: Mapping[str, str]) -> Notifier:
    """Through SwiftBar when it runs the plugin (SWIFTBAR_PLUGIN_PATH names the file, and
    SwiftBar addresses a plugin by its file name up to the first dot), else osascript."""
    plugin = os.path.basename(env.get("SWIFTBAR_PLUGIN_PATH") or "").split(".")[0]
    if not plugin:
        return osascript_notifier()
    return CommandNotifier(Cli((NOTIFY_OPEN,), env), swiftbar_notify_args(plugin))


def notify_send_notifier(locator: CliLocator) -> Notifier:
    """Linux notifications through libnotify's notify-send, when it is installed."""
    cli = locator.find("notify-send")
    return CommandNotifier(cli, notify_send_args) if cli else NullNotifier()


class LimitAlerts:
    """Alerts once when a limit is on pace to run out before its reset (the menu's "runs out"
    warning), once when it reaches `crit` percent and once more when it is used up.

    An alert is remembered per account, limit and level until its period resets, so the next
    period alerts again. After a crit or full alert's reset, the first fresh numbers of the new
    period say once that the limit is available again; an alert whose reset is over
    SAME_PERIOD_SECONDS old by then (a computer asleep through it) is dropped silently. Rows with an error are skipped: their numbers are old.
    time_left: epoch -> "in 1h 10m" (Presenter.time_left). window_name: Window -> "5-hour"
    (Presenter.window_name). pace: (cache key, Window) -> its Pace, the one the menu shows
    (UsageHistory.pace); without it, the average since the window started.
    """

    def __init__(self, notifier: Notifier, cache: JsonCache, tr: Translator, crit: float,
                 time_left: Callable[[int], str], window_name: Callable[[Window], str],
                 clock: Clock, pace: Optional[Callable[[str, Window], Optional[Pace]]] = None):
        self._notifier = notifier
        self._cache = cache
        self._tr = tr.with_catalog(NOTIFY_TEXT)
        self._crit = crit
        self._time_left = time_left
        self._window_name = window_name
        self._clock = clock
        self._pace = pace or (lambda key, w: project_pace(w, self._clock.now()))

    def check(self, rows: Sequence[AccountRow]) -> None:
        now = int(self._clock.now())
        loaded = self._cache.load(NOTIFY_CACHE_NAME)
        sent: Dict[str, Dict[str, int]] = loaded if isinstance(loaded, dict) else {}
        before = dict(sent)
        sent = {k: v for k, v in sent.items() if self._valid(v) and not self._expired(v, now)}
        messages = []
        for row in rows:
            if row.error or row.usage is None:
                continue
            for w in row.usage.windows:
                message = self._check_window(row, w, now, sent)
                if message:
                    messages.append(message)
        if sent != before and not self._cache.save(NOTIFY_CACHE_NAME, sent):
            return  # unsaved alerts would repeat every minute: stay quiet instead
        for title, body in messages:
            try:
                self._notifier.notify(title, body)
            except Exception:
                pass

    def _check_window(self, row: AccountRow, w: Window, now: int,
                      sent: Dict[str, Dict[str, int]]) -> Optional[Tuple[str, str]]:
        """Update `sent` for one limit; the (title, body) to show, or None."""
        if w.pct is None or (w.reset and w.reset <= now):
            return None  # no such limit, or numbers from a period that has already ended
        keys = {level: json.dumps([row.provider, row.label, w.kind, w.name, level])
                for level in NOTIFY_LEVELS}
        if self._back(w, now, keys, sent):
            return self._message(row, w, NOTIFY_BACK)
        if not w.reset:  # no reset to tell periods apart: below the level again starts anew
            for level, threshold in ((NOTIFY_CRIT, self._crit), (NOTIFY_FULL, 100.0)):
                if w.pct < threshold:
                    sent.pop(keys[level], None)
        level = self._level(row, w)
        if level is None or self._same_period(sent.get(keys[level]), w.reset):
            return None
        record = {"reset": w.reset, "at": now}
        # One toast, not "runs out", "92%" and "used up" at once, and no "runs out" after a
        # dip below crit later in the same period.
        for lower in NOTIFY_LEVELS[:NOTIFY_LEVELS.index(level) + 1]:
            sent[keys[lower]] = record
        return self._message(row, w, level)

    def _back(self, w: Window, now: int, keys: Mapping[str, str],
              sent: Dict[str, Dict[str, int]]) -> bool:
        """Whether w is the first fresh look at a limit whose crit or full alert's period has
        since reset. Forgets that period's alerts, so it is said once."""
        assert w.pct is not None
        if w.pct >= self._crit:  # still close: the crit alert speaks instead
            return False
        # w.reset may be 0: an idle Antigravity window reports no reset time.
        old = [k for k in keys.values()
               if k in sent and not self._same_period(sent[k], w.reset)]
        if not any(k != keys[NOTIFY_PACE] and 0 < sent[k]["reset"] <= now for k in old):
            return False
        for k in old:
            del sent[k]
        return True

    def _level(self, row: AccountRow, w: Window) -> Optional[str]:
        assert w.pct is not None
        if w.pct >= 100:
            return NOTIFY_FULL
        if w.pct >= self._crit:
            return NOTIFY_CRIT
        pace = self._pace(row.key, w)
        return NOTIFY_PACE if pace is not None and pace.run_out_at is not None else None

    @staticmethod
    def _valid(entry: Any) -> bool:
        """A remembered alert as written by check(); anything else in the file is dropped."""
        return (isinstance(entry, dict) and isinstance(entry.get("reset"), int)
                and isinstance(entry.get("at"), int))

    @staticmethod
    def _same_period(entry: Optional[Dict[str, int]], reset: int) -> bool:
        return entry is not None and abs(entry["reset"] - reset) < SAME_PERIOD_SECONDS

    @staticmethod
    def _expired(entry: Dict[str, int], now: int) -> bool:
        if entry["reset"]:
            return entry["reset"] + SAME_PERIOD_SECONDS < now
        return entry["at"] + NOTIFY_FORGET_SECONDS < now

    def _message(self, row: AccountRow, w: Window, level: str) -> Tuple[str, str]:
        tr = self._tr
        account = "%s %s" % (row.short, row.label)
        window = self._window_name(w)
        title = PROVIDER_NAMES.get(row.provider, row.provider)
        if level == NOTIFY_BACK:
            return title, tr("notify_back", account=account, window=window,
                             pct="%d" % round(w.pct or 0))
        if level == NOTIFY_FULL:
            body = tr("notify_full", account=account, window=window)
        elif level == NOTIFY_PACE:
            pace = self._pace(row.key, w)
            assert pace is not None and pace.run_out_at is not None
            body = tr("notify_pace", account=account, window=window,
                      left=self._time_left(int(pace.run_out_at)))
        else:
            body = tr("notify_crit", account=account, window=window, pct="%d" % round(w.pct))
        if w.reset:
            body += tr("notify_reset", left=self._time_left(w.reset))
        return title, body
