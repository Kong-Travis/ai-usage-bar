"""Pace of a limit: is it on track to run out before it resets? Pure maths, no I/O."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple

from .domain import CLAUDE, AccountRow, Window

# No projection until this much of the window has passed: the larger of 15 minutes and 10% of
# the window (30 minutes of a 5-hour window, about 17 hours of a week). Earlier, one burst of
# work is most of the elapsed time, so the straight-line rate swings wildly between probes and
# would warn about nothing; a week also needs most of a day before nights and idle hours count.
PACE_MIN_ELAPSED_SECONDS = 15 * 60
PACE_MIN_ELAPSED_SHARE = 0.10
# The recent rate: the change over the samples of the last PACE_RECENT_SECONDS, once they are
# at least PACE_RECENT_MIN_SAMPLES (the current one included) spanning PACE_RECENT_MIN_SPAN.
# It is trusted for the next PACE_RECENT_HORIZON only; after that the window's own average
# holds, so one busy hour of a weekly window is not projected over the nights ahead.
PACE_RECENT_SECONDS = 90 * 60
PACE_RECENT_MIN_SPAN = 60 * 60
PACE_RECENT_MIN_SAMPLES = 3
PACE_RECENT_HORIZON = 5 * 3600

# (epoch, % used) of one window in its current period, oldest first.
Sample = Tuple[float, float]


@dataclass(frozen=True)
class Pace:
    """exhausted: the limit is used up (pct >= 100).
    run_out_at: epoch when the current rate reaches 100%, None when it lasts until the reset
    (or the limit is already exhausted).
    projected: % used at the reset if the rate holds, None when exhausted."""
    exhausted: bool
    run_out_at: Optional[float] = None
    projected: Optional[float] = None


def project_pace(w: Window, now: float, samples: Sequence[Sample] = ()) -> Optional[Pace]:
    """The pace of window w at time now, or None when the data cannot tell: no percentage,
    unknown reset or length, a window that has already rolled over, or too little elapsed
    and too few recent samples.

    samples: the window's earlier readings in this period (UsageHistory). With enough recent
    ones, the recent rate drives the next PACE_RECENT_HORIZON and the average the rest, so a
    burst that has stopped no longer warns and one that has just started does."""
    if w.pct is None or not w.reset or not w.seconds or w.reset <= now:
        return None
    if w.pct >= 100:
        return Pace(exhausted=True)
    if w.pct <= 0:
        return None
    elapsed = w.seconds - (w.reset - now)
    average = None  # % per second since the window started
    if PACE_MIN_ELAPSED_SECONDS <= elapsed and PACE_MIN_ELAPSED_SHARE * w.seconds <= elapsed:
        average = w.pct / elapsed  # elapsed past the window length is bad data: no average
    recent = recent_rate(samples, w.pct, now)
    if recent is None:
        if average is None:
            return None
        recent = average
    left = w.reset - now
    near = min(left, PACE_RECENT_HORIZON)
    # Too early for an average: only the near term is projected.
    far_rate = average if average is not None else 0.0
    at_horizon = w.pct + recent * near
    if recent > 0 and at_horizon >= 100:
        run_out_at = now + (100 - w.pct) / recent
    elif far_rate > 0 and left > near:
        run_out_at = now + near + (100 - at_horizon) / far_rate
    else:
        run_out_at = None
    projected = at_horizon + far_rate * (left - near)
    return Pace(False, run_out_at if run_out_at is not None and run_out_at < w.reset else None,
                projected)


def recent_rate(samples: Sequence[Sample], pct: float, now: float) -> Optional[float]:
    """% per second from the oldest sample of the last PACE_RECENT_SECONDS to pct now, or
    None when there are too few samples or they span too little time. Never negative."""
    recent = [s for s in samples if now - PACE_RECENT_SECONDS <= s[0] <= now]
    if len(recent) < PACE_RECENT_MIN_SAMPLES:
        return None
    t0, pct0 = min(recent)
    if now - t0 < PACE_RECENT_MIN_SPAN:
        return None
    return max(0.0, (pct - pct0) / (now - t0))


def most_room(rows: Sequence[AccountRow], now: float,
              pace_of: Callable[[AccountRow, Window], Optional[Pace]]) -> Optional[AccountRow]:
    """The Claude account with the most room left, None when none has any.

    Each account is ranked by its tightest plan-wide limit: the % it reaches by the reset at
    the current pace (pace_of), or the % used now while there is no pace yet; a limit that has
    already reset counts as 0. Lowest wins, in whole percent so that a second of jitter in the
    reset times cannot reorder equal accounts; ties go to the earlier row. Left out: other
    providers (Codex, Antigravity), rows without numbers or with an error (old numbers), and
    accounts with a plan-wide limit used up. Per-model limits (Fable) bound one model, not the
    account, so they do not count."""
    best, best_rank = None, None
    for row in rows:
        if row.provider != CLAUDE or row.usage is None or row.error:
            continue
        pressures = []
        for w in row.usage.windows:
            if w.name or w.pct is None:
                continue
            if w.reset and w.reset <= now:
                pressures.append(0.0)
                continue
            if w.pct >= 100:
                break  # used up
            pace = pace_of(row, w)
            pressures.append(pace.projected if pace and pace.projected is not None else w.pct)
        else:
            if pressures:
                rank = (round(max(pressures)),
                        round(max(w.pct or 0 for w in row.usage.windows if not w.name)))
                if best_rank is None or rank < best_rank:
                    best, best_rank = row, rank
    return best
