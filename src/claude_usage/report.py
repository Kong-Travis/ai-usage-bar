"""Weekly usage report (--report): per account and limit, the peak, the average and the
hours spent at or above 100 percent over the last 7 days and the 7 days before, from the
recorded history. Pure functions; the history is read by the caller."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .domain import Window
from .i18n import Translator

REPORT_DAYS = 7
# A reading speaks for the time up to the next one, but for at most this long: probes stop
# while the machine sleeps or no menu is open, and that gap is unknown, not "still at 100".
REPORT_MAX_GAP_SECONDS = 15 * 60
AT_LIMIT_PCT = 100.0


@dataclass(frozen=True)
class PeriodStats:
    peak: float
    average: float        # weighted by the time each reading covers
    hours_at_limit: float  # time at or above AT_LIMIT_PCT, in hours


@dataclass(frozen=True)
class LimitReport:
    key: str
    kind: str
    name: str
    this_week: Optional[PeriodStats]
    week_before: Optional[PeriodStats]


Reading = Tuple[int, float, int]  # (t, pct, reset), as in history.py


def period_stats(readings: Sequence[Reading], start: float, end: float) -> Optional[PeriodStats]:
    """Stats of the readings (oldest first) with start <= t < end; None when there are none.
    Each reading covers the time to the next one, capped at REPORT_MAX_GAP_SECONDS and cut at
    the period's end and at the reset of its limit (the percentage starts over there)."""
    peak, weighted, covered, at_limit = None, 0.0, 0.0, 0.0
    for i, (t, pct, reset) in enumerate(readings):
        if not start <= t < end:
            continue
        until = min(end, t + REPORT_MAX_GAP_SECONDS)
        if i + 1 < len(readings):
            until = min(until, readings[i + 1][0])
        if reset > t:
            until = min(until, reset)
        seconds = max(0.0, until - t)
        peak = pct if peak is None else max(peak, pct)
        weighted += pct * seconds
        covered += seconds
        if pct >= AT_LIMIT_PCT:
            at_limit += seconds
    if peak is None:
        return None
    count = sum(1 for t, _, _ in readings if start <= t < end)
    average = weighted / covered if covered else sum(
        p for t, p, _ in readings if start <= t < end) / count
    return PeriodStats(peak, average, at_limit / 3600)


def weekly_report(records: Sequence[Mapping], now: float) -> List[LimitReport]:
    """records: UsageHistory.records(). One row per account limit seen in the last 14 days,
    accounts in the order of their first line, then 5-hour before weekly, then by name."""
    week = REPORT_DAYS * 86400
    series: Dict[Tuple[str, str, str], List[Reading]] = {}
    order: Dict[str, int] = {}
    for r in sorted(records, key=lambda r: r["t"]):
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


def format_report(rows: Sequence[LimitReport], labels: Mapping[str, str], tr: Translator,
                  window_name: Callable[[Window], str]) -> str:
    """The plain-text table of --report. labels: cache_key -> account label."""
    if not rows:
        return tr("report_empty") + "\n"
    stat_cols = [tr("report_peak"), tr("report_avg"), tr("report_hours")]

    def cells(s: Optional[PeriodStats]) -> List[str]:
        if s is None:
            return ["-", "-", "-"]
        return ["%d%%" % round(s.peak), "%d%%" % round(s.average), "%.1f" % s.hours_at_limit]

    table = [[tr("report_account"), tr("report_limit")] + stat_cols + stat_cols]
    for r in rows:
        table.append([labels.get(r.key, r.key[:8]),
                      window_name(Window(r.kind, None, 0, 0, r.name))]
                     + cells(r.this_week) + cells(r.week_before))
    widths = [max(len(line[i]) for line in table) for i in range(len(table[0]))]

    def line(parts: List[str]) -> str:
        return "  ".join(p.ljust(w) if i < 2 else p.rjust(w)
                         for i, (p, w) in enumerate(zip(parts, widths))).rstrip()

    first_stat = sum(widths[:2]) + 4
    span = sum(widths[2:5]) + 4
    head = " " * first_stat + tr("report_this_week").ljust(span + 2) + tr("report_week_before")
    return "\n".join([tr("report_title"), "", head.rstrip()] + [line(p) for p in table]) + "\n"
