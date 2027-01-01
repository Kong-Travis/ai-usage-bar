"""Local usage history: appends from several processes, trimming, period filtering, CSV."""
import srcpath  # noqa: F401  (must come first)

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from claude_usage import history as history_module
from claude_usage.app import map_parallel
from claude_usage.domain import FIVE_HOUR, FIVE_HOUR_SECONDS, WEEK_SECONDS, WEEKLY, Usage, Window
from claude_usage.history import UsageHistory

DAY = 86400
T0 = 1_700_000_000


class FakeClock:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t


def usage(five, five_reset, weekly=10.0, fable=None):
    windows = [Window(FIVE_HOUR, five, five_reset, FIVE_HOUR_SECONDS),
               Window(WEEKLY, weekly, T0 + 3 * DAY, WEEK_SECONDS),
               Window(FIVE_HOUR, None, 0, FIVE_HOUR_SECONDS, "Opus")]  # no such limit: not kept
    if fable is not None:
        windows.append(Window(WEEKLY, fable, T0 + 3 * DAY, WEEK_SECONDS, "Fable"))
    return Usage(tuple(windows))


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cub-hist-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = FakeClock(T0)
        self.history = UsageHistory(os.path.join(self.dir, "cache"), self.clock)

    def lines(self):
        with open(self.history.path, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def test_each_probe_appends_one_line_per_known_limit(self):
        self.history.record("k1", usage(12.0, T0 + 3600, fable=40.0))
        self.assertEqual(self.lines(), [
            {"t": T0, "key": "k1", "kind": "5h", "name": "", "pct": 12.0, "reset": T0 + 3600},
            {"t": T0, "key": "k1", "kind": "7d", "name": "", "pct": 10.0, "reset": T0 + 3 * DAY},
            {"t": T0, "key": "k1", "kind": "7d", "name": "Fable", "pct": 40.0, "reset": T0 + 3 * DAY}])

    def test_samples_keep_to_one_window_and_its_period(self):
        five = Window(FIVE_HOUR, 30.0, T0 + 4 * 3600, FIVE_HOUR_SECONDS)
        for minutes, pct, reset in ((-300, 90.0, T0 - 60),  # the previous period
                                    (-20, 20.0, T0 + 4 * 3600 + 5), (-50, 10.0, T0 + 4 * 3600)):
            self.clock.t = T0 + minutes * 60
            self.history.record("k1", usage(pct, reset))
            self.history.record("k2", usage(99.0, reset))
        self.clock.t = T0
        # Appended out of order (the -20 minute probe first), read oldest first.
        self.assertEqual(self.history.samples("k1", five), [(T0 - 3000, 10.0), (T0 - 1200, 20.0)])
        fable = Window(WEEKLY, 1.0, T0 + 3 * DAY, WEEK_SECONDS, "Fable")
        self.assertEqual(self.history.samples("k1", fable), [])

    def test_a_new_probe_is_seen_by_the_next_read(self):
        five = Window(FIVE_HOUR, 30.0, T0 + 3600, FIVE_HOUR_SECONDS)
        self.history.record("k1", usage(10.0, T0 + 3600))
        self.assertEqual(len(self.history.samples("k1", five)), 1)
        self.history.record("k1", usage(11.0, T0 + 3600))
        self.assertEqual(len(self.history.samples("k1", five)), 2)

    def test_old_lines_are_trimmed_once_the_first_is_sixteen_days_old(self):
        for day in range(16):
            self.clock.t = T0 + day * DAY
            self.history.record("k1", usage(float(day), T0 + day * DAY + 3600))
        self.assertEqual(self.lines()[0]["t"], T0)  # 15 days old: nothing trimmed yet
        self.clock.t = T0 + 16 * DAY + 60
        self.history.record("k1", usage(9.0, self.clock.t + 3600))
        # Kept: the last 15 days (days 2..16).
        self.assertEqual(sorted({r["t"] for r in self.lines()}),
                         [T0 + d * DAY for d in range(2, 16)] + [T0 + 16 * DAY + 60])

    def test_a_bad_first_line_or_an_oversized_file_still_gets_trimmed(self):
        os.makedirs(os.path.dirname(self.history.path))
        with open(self.history.path, "w") as f:
            f.write("not json\n")
            f.write(json.dumps({"t": T0 + 30 * DAY, "key": "future", "kind": "5h", "name": "",
                                "pct": 1.0, "reset": 0}) + "\n")
        self.history.record("k1", usage(1.0, T0 + 3600))
        self.assertEqual({r["key"] for r in self.lines()}, {"k1"})
        with mock.patch.object(history_module, "HISTORY_MAX_BYTES", 4000):
            for i in range(100):
                self.history.record("k%d" % i, usage(1.0, T0 + 3600))
        self.assertLessEqual(os.path.getsize(self.history.path), 4000)
        self.assertEqual(self.lines()[-1]["key"], "k99")

    def test_a_line_with_impossible_numbers_is_skipped_like_any_damaged_one(self):
        self.history.record("k1", usage(5.0, T0 + 3600))
        good = self.history.records()
        line = '{"t": %s, "key": "k1", "kind": "5h", "name": "", "pct": %s, "reset": %s}\n'
        bad = [line % values for values in (("1e999", 1, 0), (T0, "1e999", 0), (T0, "NaN", 0), (T0, 1, "1e999"),
                                            (10 ** 17, 1, 0), (T0, 1, 10 ** 17), (-10 ** 17, 1, 0))]
        with open(self.history.path, "r+", encoding="utf-8") as f:
            lines = f.read()
            f.seek(0)
            f.write("".join(bad) + "[" * 100000 + "\n" + lines)  # a bad first line is read by every trim
        five = Window(FIVE_HOUR, 5.0, T0 + 3600, FIVE_HOUR_SECONDS)
        self.assertEqual(self.history.records(), good)
        self.assertEqual(self.history.samples("k1", five), [(T0, 5.0)])
        self.assertEqual(len(self.history.csv({}).splitlines()), 1 + len(good))
        self.history.record("k1", usage(6.0, T0 + 3600))
        self.assertEqual(len(self.lines()), 2 * len(good))  # and the bad lines are trimmed away

    def test_a_clock_that_is_wrong_for_a_while_after_a_start_loses_nothing(self):
        for day in range(3):
            self.clock.t = T0 + day * DAY
            self.history.record("k1", usage(1.0, T0 + 3600))
        self.clock.t = T0 - 400 * DAY  # an empty clock battery, before the time is set again
        self.history.record("k1", usage(1.0, T0 + 3600))
        self.assertEqual(len(self.lines()), 4 * 2)

    def test_probes_that_end_together_trim_once_and_lose_nothing(self):
        # A trim reads the whole file; with a dozen accounts each one did, for 39 s and 900 MB.
        self.history.record("old", usage(1.0, T0 + 3600))
        self.clock.t = T0 + 17 * DAY
        with mock.patch.object(history_module.os, "replace", wraps=os.replace) as replace:
            map_parallel(lambda i: self.history.record("k%d" % i, usage(1.0, T0 + 3600)), range(12))
        self.assertEqual(replace.call_count, 1)
        if os.name != "nt":  # the rewritten file stays private
            self.assertEqual(os.stat(self.history.path).st_mode & 0o777, 0o600)
        self.assertEqual([r["key"] for r in self.lines()].count("old"), 0)
        self.assertEqual(len(self.lines()), 12 * 2)

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_a_history_others_can_read_becomes_private_with_the_next_check(self):
        self.history.record("k1", usage(1.0, T0 + 3600))
        os.chmod(self.history.path, 0o644)  # as the trim of an earlier version left it
        self.history.record("k1", usage(2.0, T0 + 3600))
        self.assertEqual(os.stat(self.history.path).st_mode & 0o777, 0o600)
        self.assertEqual(len(self.lines()), 4)

    def test_the_daily_trim_keeps_two_weeks_even_of_a_big_file(self):
        for day in range(18):
            self.clock.t = T0 + day * DAY
            if day == 17:
                size = os.path.getsize(self.history.path)
            with mock.patch.object(history_module, "HISTORY_MAX_BYTES", size + 500 if day == 17 else 10**6):
                self.history.record("k1", usage(1.0, T0 + 3600))
        self.assertGreaterEqual(self.clock.t - self.lines()[0]["t"], 14 * DAY)

    def test_concurrent_processes_never_mix_lines(self):
        src = os.path.dirname(os.path.dirname(history_module.__file__))
        script = ("import sys; sys.path.insert(0, %r)\n"
                  "from claude_usage.history import UsageHistory\n"
                  "from claude_usage.domain import SystemClock, Usage, Window\n"
                  "h = UsageHistory(%r, SystemClock())\n"
                  "u = Usage(tuple(Window('5h', 12.5, 1, 18000, 'n' * 40) for _ in range(3)))\n"
                  "for i in range(150): h.record(sys.argv[1] + '-%%d' %% i, u)\n"
                  % (src, os.path.dirname(self.history.path)))
        procs = [subprocess.Popen([sys.executable, "-c", script, "p%d" % n]) for n in range(4)]
        for p in procs:
            self.assertEqual(p.wait(timeout=60), 0)
        lines = self.lines()  # every line parses
        self.assertEqual(len(lines), 4 * 150 * 3)

    def test_csv_names_the_accounts_it_still_knows(self):
        self.history.record("k1", usage(12.0, 0))
        self.history.record("gone", usage(5.0, 0))
        rows = self.history.csv({"k1": "claude (work)"}).splitlines()
        self.assertEqual(rows[0], "time,account,key,kind,name,pct,reset")
        self.assertEqual(rows[1].split(",")[1:], ["claude (work)", "k1", "5h", "", "12.0", ""])
        self.assertEqual(rows[4].split(",")[1:3], ["", "gone"])
        self.assertEqual(len(rows), 5)

    def test_an_unwritable_place_is_ignored(self):
        blocker = os.path.join(self.dir, "file")
        open(blocker, "w").close()
        h = UsageHistory(os.path.join(blocker, "cache"), self.clock)
        h.record("k1", usage(1.0, T0 + 3600))  # must not raise
        self.assertEqual(h.samples("k1", Window(FIVE_HOUR, 1.0, T0 + 3600, FIVE_HOUR_SECONDS)), [])
        self.assertEqual(h.csv({}), "time,account,key,kind,name,pct,reset\n")


if __name__ == "__main__":
    unittest.main()
