"""Pace projection: when a limit runs out before it resets."""
import srcpath  # noqa: F401  (must come first)

import unittest

from claude_usage.domain import (AGY, CLAUDE, CODEX, FIVE_HOUR, FIVE_HOUR_SECONDS, WEEK_SECONDS,
                                 WEEKLY, AccountRow, Usage, Window)
from claude_usage.pace import Pace, most_room, project_pace

NOW = 1_000_000
H = 3600


def five(pct, left, seconds=FIVE_HOUR_SECONDS):
    return Window(FIVE_HOUR, pct, NOW + left if left is not None else 0, seconds)


class ProjectPace(unittest.TestCase):
    def test_runs_out_before_the_reset(self):
        # 50% in 2h: 25%/h, so the other 50% last 2h, while the reset is 3h away.
        p = project_pace(five(50.0, 3 * H), NOW)
        self.assertFalse(p.exhausted)
        self.assertAlmostEqual(p.run_out_at, NOW + 2 * H)
        self.assertAlmostEqual(p.projected, 125.0)

    def test_lasts_until_the_reset(self):
        # 30% in 2h projects to 75% at the reset.
        p = project_pace(five(30.0, 3 * H), NOW)
        self.assertEqual(p, Pace(False, None, 75.0))

    def test_reaching_100_exactly_at_the_reset_is_not_a_run_out(self):
        p = project_pace(five(40.0, 3 * H), NOW)
        self.assertIsNone(p.run_out_at)
        self.assertAlmostEqual(p.projected, 100.0)

    def test_exhausted_needs_only_a_future_reset(self):
        self.assertEqual(project_pace(five(100.0, 10), NOW), Pace(True))
        self.assertEqual(project_pace(five(130.0, 10), NOW), Pace(True))
        # Even 1 minute into the window: the elapsed floor applies to projections only.
        self.assertEqual(project_pace(five(100.0, FIVE_HOUR_SECONDS - 60), NOW), Pace(True))

    def test_elapsed_floor(self):
        # 5-hour window: 10% is 30 minutes, more than the 15-minute minimum.
        self.assertIsNone(project_pace(five(50.0, FIVE_HOUR_SECONDS - 29 * 60), NOW))
        self.assertIsNotNone(project_pace(five(50.0, FIVE_HOUR_SECONDS - 30 * 60), NOW))
        # Weekly: 10% is 16.8 hours.
        week = lambda elapsed: Window(WEEKLY, 50.0, NOW + WEEK_SECONDS - elapsed, WEEK_SECONDS)  # noqa: E731
        self.assertIsNone(project_pace(week(16 * H), NOW))
        self.assertIsNotNone(project_pace(week(17 * H), NOW))
        # A short window falls back to the 15-minute minimum.
        self.assertIsNone(project_pace(five(50.0, 50 * 60, seconds=H), NOW))
        self.assertIsNotNone(project_pace(five(50.0, 45 * 60, seconds=H), NOW))

    def test_incomplete_or_stale_data_gives_nothing(self):
        cases = {
            "no limit": five(None, 3 * H),
            "unknown reset": five(50.0, None),
            "unknown length": five(50.0, 3 * H, seconds=0),
            "window already rolled": five(100.0, 0),
            "reset further than the window is long": five(50.0, 6 * H),
            "nothing used": five(0.0, 3 * H),
        }
        for name, w in cases.items():
            with self.subTest(name):
                self.assertIsNone(project_pace(w, NOW))


M = 60


def week(pct, elapsed):
    return Window(WEEKLY, pct, NOW + WEEK_SECONDS - elapsed, WEEK_SECONDS)


def runs_out(w, samples=()):
    p = project_pace(w, NOW, samples)
    return p is not None and p.run_out_at is not None


class RecentPace(unittest.TestCase):
    """History samples (minutes ago, %), the current reading included as the newest."""

    @staticmethod
    def samples(*points):
        return [(NOW - ago * M, pct) for ago, pct in points]

    def test_burst_then_idle_stops_warning(self):
        # 70% after 3 of 5 hours: the average (23%/h) runs out in 1.3h, before the reset in
        # 2h; nothing was used in the last 85 minutes, so the recent rate never runs out.
        w = five(70.0, 2 * H)
        self.assertTrue(runs_out(w))
        p = project_pace(w, NOW, self.samples((85, 70.0), (45, 70.0), (0, 70.0)))
        self.assertEqual(p, Pace(False, None, 70.0))

    def test_idle_then_burst_warns(self):
        # 50% after 3 hours projects to 83% on average, but 40% went in the last 75 minutes:
        # 32%/h runs out in about 1h 34m, before the reset in 2h.
        w = five(50.0, 2 * H)
        self.assertFalse(runs_out(w))
        p = project_pace(w, NOW, self.samples((75, 10.0), (40, 30.0), (0, 50.0)))
        self.assertAlmostEqual(p.run_out_at, NOW + 50 / 32 * H)

    def test_too_few_or_too_close_samples_fall_back_to_the_average(self):
        w = five(70.0, 2 * H)
        average = project_pace(w, NOW)
        for name, points in {"two samples": ((85, 70.0), (0, 70.0)),
                             "50 minutes": ((50, 70.0), (25, 70.0), (0, 70.0)),
                             "older than 90 minutes": ((120, 70.0), (100, 70.0), (0, 70.0))}.items():
            with self.subTest(name):
                self.assertEqual(project_pace(w, NOW, self.samples(*points)), average)

    def test_one_busy_hour_of_a_week_does_not_warn(self):
        # Day 2 of the week at 20%, +1.5% in the last hour. Held for 5 days that would run
        # out in 53h; it holds for 5 hours, then the average does: about 75% by the reset.
        w = week(20.0, 2 * 86400)
        p = project_pace(w, NOW, self.samples((60, 18.5), (30, 19.2), (0, 20.0)))
        self.assertIsNone(p.run_out_at)
        self.assertAlmostEqual(p.projected, 20 + 1.5 * 5 + 20 / 48 * (5 * 24 - 5))

    def test_a_burst_late_in_the_week_warns(self):
        # 2 days left at 60%, +10% in the last hour: out in 4 hours.
        w = week(60.0, 5 * 86400)
        self.assertFalse(runs_out(w))
        p = project_pace(w, NOW, self.samples((60, 50.0), (30, 55.0), (0, 60.0)))
        self.assertAlmostEqual(p.run_out_at, NOW + 4 * H)

    def test_early_in_a_week_only_the_near_term_counts(self):
        # 2 hours into the week there is no average yet; a burst that runs out within the
        # horizon still warns, an idle hour does not.
        w = week(30.0, 2 * H)
        self.assertIsNone(project_pace(w, NOW))
        self.assertAlmostEqual(project_pace(w, NOW, self.samples((60, 10.0), (30, 20.0), (0, 30.0))).run_out_at,
                               NOW + 3.5 * H)
        self.assertEqual(project_pace(w, NOW, self.samples((60, 30.0), (30, 30.0), (0, 30.0))),
                         Pace(False, None, 30.0))


def account(label, five_pct, five_left, week_pct=10.0, fable=None, provider=CLAUDE, error=None):
    """A row with a 5-hour and a weekly window (weekly: 3 of 7 days gone), and optionally a
    Fable weekly one."""
    windows = [Window(FIVE_HOUR, five_pct, NOW + five_left, FIVE_HOUR_SECONDS),
               Window(WEEKLY, week_pct, NOW + 4 * 86400, WEEK_SECONDS)]
    if fable is not None:
        windows.append(Window(WEEKLY, fable, NOW + 4 * 86400, WEEK_SECONDS, "Fable"))
    return AccountRow(label[0].upper(), label, "", Usage(tuple(windows)), error, provider)


def best(rows):
    found = most_room(rows, NOW, lambda r, w: project_pace(w, NOW))
    return found.label if found else None


class MostRoom(unittest.TestCase):
    def test_the_pace_outranks_the_percentage_used_now(self):
        # burst: 30% one hour into the 5-hour window, 120% by the reset at that pace.
        # steady: 50% four hours in, 62.5% by the reset.
        self.assertEqual(best([account("burst", 30.0, 4 * H), account("steady", 50.0, H)]),
                         "steady")

    def test_used_up_accounts_and_other_providers_are_left_out(self):
        rows = [account("full", 100.0, H), account("weekfull", 5.0, 4 * H, week_pct=100.0),
                account("codex", 1.0, 4 * H, provider=CODEX), account("agy", 0.0, 4 * H, provider=AGY),
                account("stale", 1.0, 4 * H, error="HTTP 500"), account("busy", 90.0, H)]
        self.assertEqual(best(rows), "busy")
        self.assertIsNone(best(rows[:5]))
        self.assertIsNone(best([AccountRow("N", "none", "", None, "x")]))

    def test_a_limit_that_already_reset_counts_as_empty(self):
        self.assertEqual(best([account("low", 20.0, H), account("rolled", 95.0, -60)]), "rolled")

    def test_per_model_limits_do_not_count_and_ties_keep_the_order(self):
        rows = [account("a", 10.0, 4 * H, fable=100.0), account("b", 10.0, 4 * H, fable=0.0)]
        self.assertEqual(best(rows), "a")
        self.assertEqual(best(rows[::-1]), "b")


if __name__ == "__main__":
    unittest.main()
