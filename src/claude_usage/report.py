"""Weekly usage (--report and the menu's line per account): per account and limit, the peak,
the average, the hours spent at or above 100 percent and the hours that were measured at all,
over the last 7 days and the 7 days before, from the recorded history."""
from __future__ import annotations

from dataclasses import astuple, dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .domain import AccountRow, Clock, Window
from .history import login_mark, of_last_login
from .i18n import Translator
from .infra import JsonCache

REPORT_DAYS = 7
REPORT_WEEK_HOURS = REPORT_DAYS * 24
# A reading speaks for the time up to the next one, but for at most this long: probes stop
# while the machine sleeps or no menu is open, and that gap is unknown, not "still at 100".
REPORT_MAX_GAP_SECONDS = 15 * 60
AT_LIMIT_PCT = 100.0
LAST_WEEK_CACHE = "last-week"


@dataclass(frozen=True)
class PeriodStats:
    peak: float
    average: float        # weighted by the time each reading covers
    hours_at_limit: float  # time at or above AT_LIMIT_PCT, in hours
    hours_measured: float  # time the readings cover; the rest of the week is unknown


@dataclass(frozen=True)
class LimitReport:
    key: str
    kind: str
    name: str
    this_week: Optional[PeriodStats]
    week_before: Optional[PeriodStats]


Reading = Tuple[int, float, int]  # (t, pct, reset), as in history.py


def period_stats(readings: Sequence[Reading], start: float, end: float) -> Optional[PeriodStats]:
    """Stats of the readings (oldest first) that say something about start <= time < end; None
    when none does. Each reading covers the time to the next one, capped at
    REPORT_MAX_GAP_SECONDS and cut at the period and at the reset of its limit (the percentage
    starts over there). One taken before the start counts for its time after it. One taken
    after its own reset is left out: it is about a period that was over."""
    weighted, covered, at_limit = 0.0, 0.0, 0.0
    known = []
    for i, (t, pct, reset) in enumerate(readings):
        if t >= end or 0 < reset <= t:
            continue
        until = min(end, t + REPORT_MAX_GAP_SECONDS)
        if i + 1 < len(readings):
            until = min(until, readings[i + 1][0])
        if reset:
            until = min(until, reset)
        if t < start and until <= start:
            continue
        known.append(pct)
        seconds = max(0.0, until - max(t, start))
        weighted += pct * seconds
        covered += seconds
        if pct >= AT_LIMIT_PCT:
            at_limit += seconds
    if not known:
        return None
    average = weighted / covered if covered else sum(known) / len(known)
    return PeriodStats(max(known), average, at_limit / 3600, covered / 3600)


def weekly_report(records: Sequence[Mapping], now: float) -> List[LimitReport]:
    """records: UsageHistory.records(). One row per account limit seen in the last 14 days,
    accounts in the order of their first line, then 5-hour before weekly, then by name. Only
    the last login of an account counts."""
    week = REPORT_DAYS * 86400
    series: Dict[Tuple[str, str, str], List[Reading]] = {}
    order: Dict[str, int] = {}
    for r in of_last_login(sorted(records, key=lambda r: r["t"])):
        order.setdefault(r["key"], len(order))
        series.setdefault((r["key"], r["kind"], r["name"]), []).append(
            (r["t"], r["pct"], r["reset"]))
    rows = []
    for (key, kind, name), readings in sorted(
            series.items(), key=lambda kv: (order[kv[0][0]], kv[0][1], kv[0][2])):
        this_week = period_stats(readings, now - week, now + 1)
        week_before = period_stats(readings, now - 2 * week, now - week)
        if this_week or week_before:
            rows.append(LimitReport(key, kind, name, this_week, week_before))
    return rows


class LastWeek:
    """The last 7 days of every account, for the menu. Reading two weeks of history takes up to
    a second, so it is done at most every max_age seconds and not by every redraw."""

    def __init__(self, records: Callable[[], Sequence[Mapping]], cache: JsonCache, clock: Clock,
                 max_age: float):
        """records: UsageHistory.records."""
        self._records = records
        self._cache = cache
        self._clock = clock
        self._max_age = max_age

    def by_account(self, rows: Sequence[AccountRow]) -> Dict[str, List[LimitReport]]:
        """cache_key -> its limits with a reading in the last 7 days (week_before is not set).
        rows: the accounts shown; another login in one of them makes the saved summary old."""
        logins = {r.key: login_mark(r.usage.email) for r in rows if r.usage}
        saved = self._cache.fresh(LAST_WEEK_CACHE, self._max_age)
        try:
            if saved["logins"] == logins:
                return self._grouped(saved["limits"])
        except (KeyError, TypeError, ValueError):  # missing, or written by another version
            pass
        saved = [[r.key, r.kind, r.name, astuple(r.this_week)]
                 for r in weekly_report(self._records(), self._clock.now()) if r.this_week]
        self._cache.save(LAST_WEEK_CACHE, {"logins": logins, "limits": saved})
        return self._grouped(saved)

    @staticmethod
    def _grouped(saved: Any) -> Dict[str, List[LimitReport]]:
        found: Dict[str, List[LimitReport]] = {}
        for key, kind, name, stats in saved:
            found.setdefault(key, []).append(
                LimitReport(key, kind, name, PeriodStats(*map(float, stats)), None))
        return found


def format_report(rows: Sequence[LimitReport], labels: Mapping[str, str], tr: Translator,
                  window_name: Callable[[Window], str]) -> str:
    """The plain-text table of --report. labels: cache_key -> account label; an account without
    any reading is listed too, with dashes."""
    if not rows:
        return tr("report_empty") + "\n"
    stat_cols = [tr("report_peak"), tr("report_avg"), tr("report_hours"),
                 tr("report_measured")]

    def cells(s: Optional[PeriodStats]) -> List[str]:
        if s is None:
            return ["-"] * len(stat_cols)
        return ["%d%%" % round(s.peak), "%d%%" % round(s.average), "%.1f" % s.hours_at_limit,
                "%.1f" % s.hours_measured]

    table = [[tr("report_account"), tr("report_limit")] + stat_cols + stat_cols]
    for r in rows:
        table.append([labels.get(r.key, r.key[:8]),
                      window_name(Window(r.kind, None, 0, 0, r.name))]
                     + cells(r.this_week) + cells(r.week_before))
    read = {r.key for r in rows}
    table += [[label, "-"] + cells(None) * 2 for key, label in labels.items() if key not in read]
    widths = [max(len(line[i]) for line in table) for i in range(len(table[0]))]

    def line(parts: List[str]) -> str:
        return "  ".join(p.ljust(w) if i < 2 else p.rjust(w)
                         for i, (p, w) in enumerate(zip(parts, widths))).rstrip()

    first_stat = sum(widths[:2]) + 4
    span = sum(widths[2:2 + len(stat_cols)]) + 2 * (len(stat_cols) - 1)
    head = " " * first_stat + tr("report_this_week").ljust(span + 2) + tr("report_week_before")
    return "\n".join([tr("report_title"), "", head.rstrip()] + [line(p) for p in table]
                     + ["", tr("report_measured_note", hours=REPORT_WEEK_HOURS)]) + "\n"
