"""Menu model: what to show, independent of how a frontend draws it."""
from __future__ import annotations

import re
import textwrap
import time
from dataclasses import dataclass
from typing import Callable, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .domain import (AGY, CLAUDE, CODEX, FIVE_HOUR, PROVIDER_NAMES, PROVIDERS, SERVICE_TROUBLES, WEEKLY,
                     AccountRow, Clock, ServiceTrouble, Window)
from .i18n import EN, VI, Translator
from .pace import Pace, most_room, project_pace
from .report import REPORT_WEEK_HOURS, LimitReport

REFRESH, UPDATE, OPEN, QUIT, LANGUAGE = "refresh", "update", "open", "quit", "language"
CHECK_UPDATE = "check_update"  # ask GitHub for the latest release now, then redraw
# Settings written to the conf file: show or hide one account in the bar title (value: its
# label), and the icon-only bar (value: "on" or "off").
SHOW_ACCOUNT, HIDE_ACCOUNT, COMPACT = "show_account", "hide_account", "compact"
# Color the bar numbers and limit lines by level (value: "on" or "off"; off by default).
COLORS = "colors"
SETTINGS = (LANGUAGE, SHOW_ACCOUNT, HIDE_ACCOUNT, COMPACT, COLORS)
GRAY, GREEN = "gray", "#2e7d32"
# Limit levels: below warn, from warn, from crit. Tuned for a dark background (the GNOME top
# bar, a dark menu); frontends that know the appearance map each one to their own shade.
OK_COLOR, WARN_COLOR, CRIT_COLOR = "#30d158", "#ffd60a", "#ff9f0a"


@dataclass(frozen=True)
class Action:
    kind: str       # REFRESH | UPDATE | CHECK_UPDATE | OPEN | QUIT | one of SETTINGS
    url: str = ""   # for OPEN
    value: str = ""  # for SETTINGS: the language, the account label, or "on" / "off"


@dataclass(frozen=True)
class MenuItem:
    text: str = ""
    color: Optional[str] = None
    size: Optional[int] = None
    action: Optional[Action] = None
    separator: bool = False
    checked: bool = False  # drawn with the frontend's native checkmark
    # A semantic icon: a provider key (CLAUDE, CODEX, AGY) or WARNING_ICON. The xbar renderer
    # maps it to a SwiftBar / Argos icon; the tray frontends ignore it.
    icon: Optional[str] = None


SEPARATOR = MenuItem(separator=True)
# The menu is as wide as its longest line: about the longest fixed text (no_accounts_hint).
MENU_LINE_CHARS = 105


def note_items(text: str) -> List[MenuItem]:
    """A small gray note of any length, e.g. an error: one item per line of the menu."""
    return [MenuItem(line, color=GRAY, size=11)
            for line in textwrap.wrap(text, MENU_LINE_CHARS, subsequent_indent="... ")]


@dataclass(frozen=True)
class Menu:
    title: str                    # e.g. "C 13/8/1  T 0/65/1"
    title_color: Optional[str]    # the level color of the worst limit, None when nothing is known
    update_available: bool
    worst: Optional[float]        # highest known percentage, None when nothing is known
    items: Tuple[MenuItem, ...]
    # Draw only an icon in the bar. title still holds the numbers, for tooltips.
    compact: bool = False
    # Color text with the level colors too. Off, they tint icons only and text keeps the
    # system color (colored numbers were too glaring for some users).
    colored: bool = False


WARNING_ICON = "warning"
# Product names, the same in every language.
# The provider-neutral brand of the bar title when it cannot name accounts.
TITLE_BRAND = "AI"

# Bar-title prefix of each provider's accounts: Claude keeps its plain letters (C, T, W...).
SHORT_PREFIX = {CLAUDE: "", CODEX: "Cx", AGY: "Ag"}


def short_name(label: str, taken: Set[str], provider: str = CLAUDE) -> str:
    """A short bar-title name per account, unique across all accounts.

    Claude: one letter ("claude-token" -> T, "claude (work)" -> W, plain "claude" keeps its C).
    Other providers: their prefix plus the label's first letter after the provider name
    ("codex" -> Cx, "codex-work" -> CxW, "agy" -> Ag). A digit is added when names collide.
    """
    prefix = SHORT_PREFIX.get(provider, "")
    base = re.sub(r"^%s[\s(_.-]*" % (provider if prefix else "claude"), "", label, flags=re.I)
    base = re.sub(r"^\d+\)$", "", base)  # "claude (2)", the second "claude": AccountRegistry
    if prefix:
        first = base[:1].upper()
    else:
        first = (base or label)[:1].upper() or "?"
    s, n = prefix + first, 2
    while s in taken:
        s = prefix + first + str(n)
        n += 1
    taken.add(s)
    return s


def provider_order(rows: Sequence[AccountRow]) -> List[AccountRow]:
    """Rows grouped by provider in PROVIDERS order (unknown providers last), each group in
    its original order."""
    rank = {p: i for i, p in enumerate(PROVIDERS)}
    return sorted(rows, key=lambda r: rank.get(r.provider, len(PROVIDERS)))


def title_token(r: AccountRow, now: float, worst_only: bool = False) -> str:
    """One account in the bar title: "C 13/8/1", or "C 13" with worst_only. A limit the plan
    does not have is left out, never written as 0; one that has reset since it was read is
    "?", and so is unreadable usage."""
    if r.usage is None:
        return r.short + " ?"
    windows = [w for w in r.usage.windows if w.pct is not None]
    if worst_only:
        windows = sorted(r.usage.known(now) or windows, key=lambda w: w.pct or 0)[-1:]
    numbers = ["?" if w.ended(now) else "%d" % round(w.pct or 0) for w in windows]
    return "%s %s" % (r.short, "/".join(numbers)) if numbers else r.short


class Presenter:
    def __init__(self, clock: Clock, tr: Translator, version: str, repo_url: str, warn: float,
                 crit: float, max_in_title: int, show_support: bool = False,
                 hidden: Iterable[str] = (), compact: bool = False, colored: bool = False,
                 pace: Optional[Callable[[str, Window], Optional[Pace]]] = None):
        """hidden: labels of the accounts left out of the bar title. compact: icon-only bar.
        colored: level colors on the text, not only on icons. pace: (cache key, Window) ->
        its Pace (UsageHistory.pace); without it, the average since the window started.
        max_in_title: up to this many visible accounts show every number in the bar; up to
        twice as many show each account's highest number; more show the single highest."""
        self._clock = clock
        self._hidden = frozenset(hidden)
        self._compact = compact
        self._colored = colored
        self._show_support = show_support
        self._tr = tr
        self._version = version
        self._repo_url = repo_url
        self._warn = warn
        self._crit = crit
        self._max_in_title = max_in_title
        self._pace = pace or (lambda key, w: project_pace(w, self._clock.now()))

    def color(self, pct: Optional[float]) -> Optional[str]:
        """The level color of a percentage; None when it is unknown (no data is not 0%)."""
        if pct is None:
            return None
        return CRIT_COLOR if pct >= self._crit else WARN_COLOR if pct >= self._warn else OK_COLOR

    def duration(self, seconds: float) -> str:
        """A span of time, e.g. "2 giờ 15 phút" / "2h 15m", minutes rounded up."""
        tr = self._tr
        mins = max(1, -(-int(seconds) // 60))
        days, rest = divmod(mins, 1440)
        hours, mins = divmod(rest, 60)
        if days:
            parts = [(days, "unit_day"), (hours, "unit_hour")]
        elif hours:
            parts = [(hours, "unit_hour"), (mins, "unit_minute")]
        else:
            parts = [(mins, "unit_minute")]
        return " ".join(tr(unit, n=n) for n, unit in parts if n)

    def time_left(self, epoch: float) -> str:
        """Time left until a reset, e.g. "sau 2 giờ 15 phút" / "in 2h 15m". Frontends redraw
        every minute, so the countdown stays current between probes."""
        left = int(epoch) - int(self._clock.now())
        if left <= 0:  # never "0 minutes" early: duration() rounds up
            return self._tr("left_now")
        return self._tr("left_prefix") + self.duration(left)

    def reset_time(self, epoch: int) -> str:
        """time_left of a reset and, more than a day away, its weekday and local time to the
        nearest minute: "sau 2 ngày 21 giờ, 14:00 thứ Hai" / "in 2d 21h, Mon 14:00"."""
        left = self.time_left(epoch)
        if epoch - self._clock.now() <= 86400:
            return left
        try:
            local = time.localtime(epoch + 30)
        except (OverflowError, ValueError, OSError):  # bad data: no calendar holds it
            return left
        return self._tr("reset_day", left=left, time=time.strftime("%H:%M", local),
                        day=self._tr("weekdays").split(",")[local.tm_wday])

    def session_line(self, r: AccountRow) -> str:
        """One account for a Claude Code status line: its bar numbers, then its tightest limit
        and when that resets, e.g. "C 13/8/1  5-hour: 13%  (resets in 2h 15m)". The tightest is
        a used-up limit, else the one that runs out first at the current pace, with the menu's
        warning after it, else the most used one."""
        now = self._clock.now()
        known = r.usage.known(now) if r.usage else []
        if not known:
            return title_token(r, now)
        w = max(known, key=lambda x: (x.pct, -(x.reset or float("inf"))))
        ends = [] if (w.pct or 0) >= 100 else [
            (pace.run_out_at, i) for i, pace in enumerate(self._pace(r.key, x) for x in known)
            if pace and pace.run_out_at is not None]
        if ends:
            w = known[min(ends)[1]]
        text = self._tr("model_line", name=self.window_name(w), pct="%d" % round(w.pct or 0))
        if w.reset:
            text += self._tr("reset_suffix", left=self.time_left(w.reset))
        if ends:
            text += "  " + self.run_out_text(min(ends)[0])
        return "%s  %s" % (title_token(r, now), text)

    def run_out_text(self, run_out_at: float) -> str:
        return self._tr("pace_runs_out", left=self.duration(run_out_at - self._clock.now()))

    def update_items(self, tag: Optional[str], error: str = "") -> List[MenuItem]:
        """error: why the last "Update now" failed, "" when it did not."""
        if not tag:
            return []
        tr = self._tr
        failed = note_items(tr("update_failed", error=error)) if error else []
        return [
            MenuItem(tr("update_available", tag=tag, version=self._version), color=GREEN),
            MenuItem(tr("update_now"), action=Action(UPDATE)),
            *failed,
            MenuItem(tr("view_changes"), action=Action(OPEN, "%s/releases/tag/%s" % (self._repo_url, tag))),
            SEPARATOR,
        ]

    def language_item(self) -> MenuItem:
        """Switches to the other language. Written in the target language, so a user who
        cannot read the current one still finds it."""
        target = EN if self._tr.lang == VI else VI
        return MenuItem(Translator(target)("switch_language"), action=Action(LANGUAGE, value=target))

    def title(self, shown: Sequence[AccountRow], worst: Optional[float]) -> Tuple[str, Optional[str]]:
        """The bar title for the visible rows, and the footer key that explains its numbers
        (None when it has none)."""
        if not shown:
            return TITLE_BRAND, None
        now = self._clock.now()
        if len(shown) <= self._max_in_title:
            return "  ".join(title_token(r, now) for r in shown), "number_order"
        if len(shown) <= 2 * self._max_in_title:
            return "  ".join(title_token(r, now, worst_only=True) for r in shown), "number_worst_each"
        if worst is None:  # nothing known: no number, never "0%"
            return TITLE_BRAND, None
        return "%s %d%%" % (TITLE_BRAND, round(worst)), "number_worst_all"

    def present(self, rows: Sequence[AccountRow], new_tag: Optional[str],
                up_to_date: bool = False,
                troubles: Mapping[str, ServiceTrouble] = {}, update_error: str = "",
                last_week: Mapping[str, Sequence[LimitReport]] = {}) -> Menu:
        """new_tag: the newer release to offer, or None. up_to_date: the last release check
        found nothing newer (False when it could not tell). troubles: provider -> what its
        status page reports, only for providers in trouble. update_error: why installing
        new_tag failed, "" when it did not. last_week: cache key -> the account's last 7 days."""
        tr = self._tr
        update = self.update_items(new_tag, update_error)
        if not rows:
            return Menu(TITLE_BRAND + " ?", None, bool(new_tag), None, tuple(update + [
                MenuItem(tr("no_accounts")),
                MenuItem(tr("no_accounts_hint"), size=11),
                SEPARATOR,
                self.language_item(),
            ]))

        rows = provider_order(rows)
        # The bar (title, color, worst) covers the visible accounts; the menu lists them all,
        # so a hidden account can be shown again.
        shown = [r for r in rows if r.label not in self._hidden]
        now = self._clock.now()
        worst = max((w.pct or 0 for r in shown if r.usage for w in r.usage.known(now)),
                    default=None)
        title, legend = self.title(shown, worst)
        # With nothing to show, the bar keeps an icon so the menu can still be opened.
        compact = self._compact or not shown

        items = list(update)
        if self._compact:
            # First in the menu: the way back from the icon-only bar.
            items += [MenuItem(tr("expand"), action=Action(COMPACT, value="off")), SEPARATOR]
        provider = None
        for r in rows:
            if r.provider != provider:
                provider = r.provider
                items.append(MenuItem(PROVIDER_NAMES.get(provider, provider), color=GRAY, size=12,
                                      icon=provider))
                if provider in troubles:
                    items.append(self.trouble_item(troubles[provider]))
            items += self.account_items(r, last_week.get(r.key, ()))
        best = self.most_room(rows) if sum(r.provider == CLAUDE for r in rows) > 1 else None
        if best:
            items.append(MenuItem(tr("most_room", account="%s %s" % (best.short, best.label)),
                                  color=GRAY, size=11))
        items.append(MenuItem(tr("refresh_every"), color=GRAY, size=11))
        if legend:
            items.append(MenuItem(tr(legend), color=GRAY, size=11))
        items.append(MenuItem(tr("version", version=self._version), color=GRAY, size=11,
                              action=Action(OPEN, self._repo_url)))
        if self._show_support:
            items.append(MenuItem(tr("support"), action=Action(OPEN, self._repo_url + "#support")))
        if not self._compact:
            items.append(MenuItem(tr("collapse"), action=Action(COMPACT, value="on")))
        items.append(MenuItem(tr("color_by_level"), checked=self._colored,
                              action=Action(COLORS, value="off" if self._colored else "on")))
        items.append(self.language_item())
        if not new_tag:  # with a newer release, the update items at the top stand in for it
            items.append(MenuItem(tr("check_update_done" if up_to_date else "check_update"),
                                  action=Action(CHECK_UPDATE)))
        items.append(MenuItem(tr("refresh_now"), action=Action(REFRESH)))
        return Menu(title, self.color(worst), bool(new_tag), worst, tuple(items), compact,
                    self._colored)

    def most_room(self, rows: Sequence[AccountRow]) -> Optional[AccountRow]:
        """The Claude account with the most room left (pace.most_room)."""
        return most_room(rows, self._clock.now(), lambda r, w: self._pace(r.key, w))

    def window_name(self, w: Window) -> str:
        """"5 giờ", "Tuần", "Fable (tuần)", "Gemini (5 giờ)"; another cadence keeps the
        provider's own word: "Gemini (daily)"."""
        tr = self._tr
        if w.kind == FIVE_HOUR:
            return tr("model_five_hour", name=w.name) if w.name else tr("five_hour")
        if w.kind == WEEKLY:
            return tr("model_weekly", name=w.name) if w.name else tr("weekly")
        if not w.kind:  # a provider that names no cadence
            return w.name or "?"
        return "%s (%s)" % (w.name, w.kind) if w.name else w.kind

    def pace_item(self, r: AccountRow, w: Window) -> Optional[MenuItem]:
        """A warning under a window line, only when it calls for action: the limit is used up,
        or the current rate uses it up before the reset."""
        pace = self._pace(r.key, w)
        if pace is None:
            return None
        if pace.exhausted:
            text, color = self._tr("pace_exhausted", left=self.time_left(w.reset)), CRIT_COLOR
        elif pace.run_out_at is not None:
            # A warning is never green: at least the warn color, even below warn.
            color = CRIT_COLOR if (w.pct or 0) >= self._crit else WARN_COLOR
            text = self.run_out_text(pace.run_out_at)
        else:
            return None
        return MenuItem(text, color=color, size=11, icon=WARNING_ICON)

    def trouble_item(self, t: ServiceTrouble) -> MenuItem:
        """The provider itself is in trouble: a click opens its status page."""
        return MenuItem(self._tr("service_status", status=self._tr(t.status)), size=11,
                        color=CRIT_COLOR if t.status == SERVICE_TROUBLES[0] else WARN_COLOR,
                        icon=WARNING_ICON, action=Action(OPEN, t.url))

    def last_week_items(self, r: AccountRow, limits: Sequence[LimitReport]) -> List[MenuItem]:
        """The peak of each limit and the hours at 100% over the last 7 days, and how much of
        them was measured. Nothing below an hour: it would only repeat the lines above."""
        weeks = [(x, x.this_week) for x in limits if x.this_week]
        measured = max((s.hours_measured for _, s in weeks), default=0)
        if measured < 1:
            return []
        tr = self._tr
        # The summary may be older than the reading above it, and a peak is never below that one.
        now = {(w.kind, w.name): w.pct or 0 for w in r.usage.known(self._clock.now())} if r.usage else {}
        parts = []
        for x, s in weeks:
            text = tr("model_line", name=self.window_name(Window(x.kind, None, name=x.name)),
                      pct="%d" % round(max(s.peak, now.get((x.kind, x.name), 0))))
            hours = "%.1f" % s.hours_at_limit
            parts.append(text if hours == "0.0" else tr("last_week_at_limit", limit=text, hours=hours))
        return note_items(tr("last_week", measured="%d" % round(measured), hours=REPORT_WEEK_HOURS,
                             limits=", ".join(parts)))

    def account_items(self, r: AccountRow, last_week: Sequence[LimitReport] = ()) -> List[MenuItem]:
        u = r.usage
        head = "%s: %s" % (r.short, r.label)
        if r.detail:
            head += " - " + r.detail
        if u is not None and u.plan:
            head += " (%s)" % u.plan
        tr = self._tr
        items = [MenuItem(head, size=13)]
        if u is None:
            items.append(MenuItem(tr("usage_unreadable"), color=GRAY))
        else:
            for w in u.windows:
                name = self.window_name(w)
                if w.pct is None:  # the plan has no such limit
                    items.append(MenuItem(tr("no_limit_line", name=name)))
                    continue
                if w.ended(self._clock.now()):
                    items.append(MenuItem(tr("no_reading_yet", name=name)))
                    continue
                text = tr("model_line", name=name, pct="%d" % round(w.pct))
                if w.reset:  # 0: unknown
                    text += tr("reset_suffix", left=self.reset_time(w.reset))
                items.append(MenuItem(text, color=self.color(w.pct)))
                warning = self.pace_item(r, w)
                if warning:
                    items.append(warning)
            if r.error:
                items.append(MenuItem(tr("stale_data"), color=GRAY, size=11))
        if r.error:
            items += note_items(tr("error_line", error=r.error))
        items += self.last_week_items(r, last_week)
        shown = r.label not in self._hidden
        items.append(MenuItem(tr("show_in_bar"), checked=shown,
                              action=Action(HIDE_ACCOUNT if shown else SHOW_ACCOUNT, value=r.label)))
        items.append(SEPARATOR)
        return items
