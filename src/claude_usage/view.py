"""Menu model: what to show, independent of how a frontend draws it."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Iterable, List, Optional, Sequence, Set, Tuple

from .domain import (AGY, CLAUDE, CODEX, FIVE_HOUR, PROVIDER_NAMES, PROVIDERS, WEEKLY, AccountRow,
                     Clock, Window)
from .i18n import EN, VI, Translator
from .pace import Pace, most_room, project_pace

REFRESH, UPDATE, OPEN, QUIT, LANGUAGE = "refresh", "update", "open", "quit", "language"
CHECK_UPDATE = "check_update"  # ask GitHub for the latest release now, then redraw
# Settings written to the conf file: show or hide one account in the bar title (value: its
# label), and the icon-only bar (value: "on" or "off").
SHOW_ACCOUNT, HIDE_ACCOUNT, COMPACT = "show_account", "hide_account", "compact"
# Color the bar numbers and limit lines by level (value: "on" or "off"; off by default).
COLORS = "colors"
# Draw each account as a card and the bar as a meter, where the frontend can (value: "on" or
# "off"; on by default).
CARDS = "cards"
SETTINGS = (LANGUAGE, SHOW_ACCOUNT, HIDE_ACCOUNT, COMPACT, COLORS, CARDS)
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
class CardLimit:
    """One limit on an account card. pct None: the plan has no such limit. value: "73%", or
    "Không giới hạn" without pct. reset: "Reset sau 2 giờ" / "Resets in 2h", "" when unknown.
    color: its level color, None without pct. hot: at the current rate it runs out before the
    reset."""
    name: str
    pct: Optional[float]
    value: str
    reset: str = ""
    color: Optional[str] = None
    hot: bool = False


@dataclass(frozen=True)
class Card:
    """An account drawn as one card: the same facts as its head and limit lines.
    badge: the level word of its most-used limit ("Cảnh báo", "Nguy cấp"), "" below warn;
    badge_color: that level's color. note: shown instead of limits ("Không đọc được hạn mức")."""
    short: str
    label: str
    detail: str
    limits: Tuple[CardLimit, ...]
    badge: str = ""
    badge_color: Optional[str] = None
    note: str = ""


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
    # The account card that stands in for the items marked in_card, when the frontend can draw
    # it; a frontend that cannot skips this item and shows those items instead.
    card: Optional[Card] = None
    in_card: bool = False


SEPARATOR = MenuItem(separator=True)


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
    # Draw the account cards and a meter of the worst limit in the bar, where the frontend can.
    cards: bool = False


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


def title_token(r: AccountRow, worst_only: bool = False) -> str:
    """One account in the bar title: "C 13/8/1", or "C 13" with worst_only. A limit the plan
    does not have is left out, never written as 0; unreadable usage is "C ?"."""
    if r.usage is None:
        return r.short + " ?"
    known = [x for x in r.usage.percentages() if x is not None]
    if worst_only:
        known = [max(known)] if known else []
    return "%s %s" % (r.short, "/".join("%d" % round(x) for x in known)) if known else r.short


class Presenter:
    def __init__(self, clock: Clock, tr: Translator, version: str, repo_url: str, warn: float,
                 crit: float, max_in_title: int, show_support: bool = False,
                 hidden: Iterable[str] = (), compact: bool = False, colored: bool = False,
                 pace: Optional[Callable[[str, Window], Optional[Pace]]] = None,
                 cards: Optional[bool] = None):
        """hidden: labels of the accounts left out of the bar title. compact: icon-only bar.
        colored: level colors on the text, not only on icons. cards: account cards on or off,
        None for a frontend that cannot draw them (no setting offered). pace: (cache key, Window) ->
        its Pace (UsageHistory.pace); without it, the average since the window started.
        max_in_title: up to this many visible accounts show every number in the bar; up to
        twice as many show each account's highest number; more show the single highest."""
        self._clock = clock
        self._hidden = frozenset(hidden)
        self._compact = compact
        self._colored = colored
        self._cards = cards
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

    def session_line(self, r: AccountRow) -> str:
        """One account for a Claude Code status line: its bar numbers, then its tightest
        limit (the most used one) and when that resets, e.g.
        "C 13/8/1  5-hour: 13%  (resets in 2h 15m)"."""
        known = [w for w in r.usage.windows if w.pct is not None] if r.usage else []
        if not known:
            return title_token(r)
        w = max(known, key=lambda x: (x.pct, -(x.reset or float("inf"))))
        text = self._tr("model_line", name=self.window_name(w), pct="%d" % round(w.pct or 0))
        if w.reset:
            text += self._tr("reset_suffix", left=self.time_left(w.reset))
        return "%s  %s" % (title_token(r), text)

    def update_items(self, tag: Optional[str]) -> List[MenuItem]:
        if not tag:
            return []
        tr = self._tr
        return [
            MenuItem(tr("update_available", tag=tag, version=self._version), color=GREEN),
            MenuItem(tr("update_now"), action=Action(UPDATE)),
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
        if len(shown) <= self._max_in_title:
            return "  ".join(title_token(r) for r in shown), "number_order"
        if len(shown) <= 2 * self._max_in_title:
            return "  ".join(title_token(r, worst_only=True) for r in shown), "number_worst_each"
        if worst is None:  # nothing known: no number, never "0%"
            return TITLE_BRAND, None
        return "%s %d%%" % (TITLE_BRAND, round(worst)), "number_worst_all"

    def present(self, rows: Sequence[AccountRow], new_tag: Optional[str],
                up_to_date: bool = False) -> Menu:
        """new_tag: the newer release to offer, or None. up_to_date: the last release check
        found nothing newer (False when it could not tell)."""
        tr = self._tr
        update = self.update_items(new_tag)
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
        known = [x for r in shown if r.usage for x in r.usage.percentages() if x is not None]
        worst = max(known) if known else None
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
            items += self.account_items(r)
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
        if self._cards is not None:
            items.append(MenuItem(tr("show_cards"), checked=self._cards,
                                  action=Action(CARDS, value="off" if self._cards else "on")))
        items.append(MenuItem(tr("color_by_level"), checked=self._colored,
                              action=Action(COLORS, value="off" if self._colored else "on")))
        items.append(self.language_item())
        if not new_tag:  # with a newer release, the update items at the top stand in for it
            items.append(MenuItem(tr("check_update_done" if up_to_date else "check_update"),
                                  action=Action(CHECK_UPDATE)))
        items.append(MenuItem(tr("refresh_now"), action=Action(REFRESH)))
        return Menu(title, self.color(worst), bool(new_tag), worst, tuple(items), compact,
                    self._colored, bool(self._cards))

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

    def pace_item(self, w: Window, pace: Optional[Pace]) -> Optional[MenuItem]:
        """A warning under a window line, only when it calls for action: the limit is used up,
        or the current rate uses it up before the reset."""
        if pace is None:
            return None
        if pace.exhausted:
            text, color = self._tr("pace_exhausted", left=self.time_left(w.reset)), CRIT_COLOR
        elif pace.run_out_at is not None:
            left = self.duration(pace.run_out_at - self._clock.now())
            # A warning is never green: at least the warn color, even below warn.
            color = CRIT_COLOR if (w.pct or 0) >= self._crit else WARN_COLOR
            text = self._tr("pace_runs_out", left=left)
        else:
            return None
        return MenuItem(text, color=color, size=11, icon=WARNING_ICON)

    def account_items(self, r: AccountRow) -> List[MenuItem]:
        """The account's lines. With cards on, a card item comes first and the head and limit
        lines it repeats are marked in_card; warnings, errors and the bar toggle stay lines."""
        u = r.usage
        plan = "(%s)" % u.plan if u is not None and u.plan else ""
        head = "%s: %s" % (r.short, r.label)
        if r.detail:
            head += " - " + r.detail
        if plan:
            head += " " + plan
        tr = self._tr
        carded = bool(self._cards)
        items = [MenuItem(head, size=13, in_card=carded)]
        limits: List[CardLimit] = []
        note = ""
        if u is None:
            note = tr("usage_unreadable")
            items.append(MenuItem(note, color=GRAY, in_card=carded))
        else:
            for w in u.windows:
                name = self.window_name(w)
                if w.pct is None:  # the plan has no such limit
                    items.append(MenuItem(tr("no_limit_line", name=name), in_card=carded))
                    limits.append(CardLimit(name, None, tr("card_no_limit")))
                    continue
                text = tr("model_line", name=name, pct="%d" % round(w.pct))
                if w.reset:  # 0: unknown
                    text += tr("reset_suffix", left=self.time_left(w.reset))
                items.append(MenuItem(text, color=self.color(w.pct), in_card=carded))
                pace = self._pace(r.key, w)
                warning = self.pace_item(w, pace)
                if warning:
                    items.append(warning)
                hot = bool(pace and not pace.exhausted and pace.run_out_at is not None)
                reset = tr("card_reset", left=self.time_left(w.reset)) if w.reset else ""
                limits.append(CardLimit(name, w.pct, "%d%%" % round(w.pct), reset,
                                        self.color(w.pct), hot))
            if r.error:
                items.append(MenuItem(tr("stale_data"), color=GRAY, size=11))
        if r.error:
            items.append(MenuItem(tr("error_line", error=r.error), color=GRAY, size=11))
        shown = r.label not in self._hidden
        items.append(MenuItem(tr("show_in_bar"), checked=shown,
                              action=Action(HIDE_ACCOUNT if shown else SHOW_ACCOUNT, value=r.label)))
        items.append(SEPARATOR)
        if not carded:
            return items
        return [MenuItem(head, card=self.card(r, " ".join(x for x in (r.detail, plan) if x),
                                              limits, note))] + items

    def card(self, r: AccountRow, detail: str, limits: List[CardLimit], note: str) -> Card:
        """The card of an account, badged with the level of its most-used limit from warn up."""
        known = [x.pct for x in limits if x.pct is not None]
        worst = max(known) if known else None
        level = self.color(worst) if worst is not None and worst >= self._warn else None
        badge = self._tr("level_crit" if level == CRIT_COLOR else "level_warn") if level else ""
        return Card(r.short, r.label, detail, tuple(limits), badge, level, note)
