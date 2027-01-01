"""Weekly usage report: peak, time-weighted average, hours at 100 percent and hours measured."""
import srcpath  # noqa: F401  (must come first)

import unittest

from claude_usage.i18n import EN, Translator
from claude_usage.report import format_report, period_stats, weekly_report

DAY = 86400
NOW = 1_700_000_000


def rec(age_seconds, pct, key="k1", kind="5h", name="", reset=NOW + 3 * DAY):
    return {"t": NOW - age_seconds, "key": key, "kind": kind, "name": name, "pct": pct,
            "reset": reset}


class ReportTest(unittest.TestCase):
    def test_peak_average_and_hours_at_100_for_both_weeks(self):
        records = [
            # This week, one 5-hour limit: readings 5 minutes apart, then a long gap (the
            # reading at 60% covers only the 15 minute cap) and a last one, also capped.
            rec(3600, 40.0), rec(3300, 100.0), rec(3000, 100.0), rec(2700, 60.0), rec(1000, 25.0),
            rec(8 * DAY, 30.0),            # the week before
            rec(20 * DAY, 99.0)]           # older than both: ignored
        (row,) = weekly_report(records, NOW)
        # Seconds covered: 300 + 300 + 300 + 900 + 900 = 2700; weighted by pct:
        # (40 + 100 + 100) * 300 + 60 * 900 + 25 * 900 = 148500 -> 55.0
        self.assertEqual((row.this_week.peak, row.this_week.average), (100.0, 55.0))
        self.assertAlmostEqual(row.this_week.hours_at_limit, 600 / 3600)
        self.assertEqual((row.this_week.hours_measured, row.week_before.hours_measured), (0.75, 0.25))
        self.assertEqual((row.week_before.peak, row.week_before.average,
                          row.week_before.hours_at_limit), (30.0, 30.0, 0.0))

    def test_time_at_a_limit_stops_at_its_reset(self):
        # At 100% with the reset 2 minutes away; the next reading comes 5 minutes later.
        readings = [(NOW - 600, 100.0, NOW - 480), (NOW - 300, 10.0, NOW + 3600)]
        stats = period_stats(readings, NOW - DAY, NOW + 1)
        self.assertAlmostEqual(stats.hours_at_limit, 120 / 3600)

    def test_time_that_crosses_the_start_of_the_week_is_split_between_the_weeks(self):
        # At 100% from 5 minutes before the boundary to 10 minutes after it.
        start = NOW - 7 * DAY
        records = [rec(7 * DAY + 300, 100.0, reset=NOW), rec(7 * DAY - 600, 20.0, reset=NOW)]
        (row,) = weekly_report(records, NOW)
        self.assertEqual((row.week_before.peak, row.this_week.peak), (100.0, 100.0))
        self.assertAlmostEqual(row.week_before.hours_at_limit, 300 / 3600)
        self.assertAlmostEqual(row.this_week.hours_at_limit, 600 / 3600)
        self.assertAlmostEqual(row.this_week.hours_measured, (600 + 900) / 3600)
        # One that ends before the week starts is not part of it.
        self.assertIsNone(period_stats([(start - 1000, 100.0, NOW)], start, NOW))

    def test_a_reading_from_a_period_already_over_does_not_count(self):
        # The provider still answers with the old week two minutes after its reset.
        readings = [(NOW - 600, 100.0, NOW - 720), (NOW - 300, 1.0, NOW + 7 * DAY)]
        stats = period_stats(readings, NOW - DAY, NOW + 1)
        self.assertEqual((stats.peak, stats.average, stats.hours_at_limit), (1.0, 1.0, 0.0))
        self.assertIsNone(period_stats(readings[:1], NOW - DAY, NOW + 1))

    def test_readings_of_an_unknown_login_count_and_those_of_an_earlier_login_do_not(self):
        records = [dict(rec(7200, 99.0), login="old"), rec(3600, 40.0), dict(rec(1800, 20.0), login="new")]
        (row,) = weekly_report(records, NOW)
        self.assertEqual((row.this_week.peak, row.this_week.hours_measured), (40.0, 0.5))

    def test_table_lists_each_account_and_marks_what_is_missing(self):
        records = [rec(3600, 50.0, key="a"), rec(3600, 70.0, key="b", kind="7d", name="Fable"),
                   rec(8 * DAY, 10.0, key="b", kind="7d", name="Fable")]
        text = format_report(weekly_report(records, NOW), {"a": "claude", "c": "codex"}, Translator(EN),
                             lambda w: w.name or w.kind)
        by_account = {line.split()[0]: line for line in text.splitlines()[4:-2]}
        self.assertEqual(by_account["claude"].split()[-8:],
                         ["50%", "50%", "0.0", "0.2", "-", "-", "-", "-"])  # no week before
        self.assertEqual(by_account["codex"].split()[1:], ["-"] * 9)  # no reading at all
        self.assertIn("Fable", by_account["b"])  # no label: the cache key
        self.assertIn("10%", by_account["b"])  # its week before


if __name__ == "__main__":
    unittest.main()
