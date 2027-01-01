"""Local usage history: every probe's numbers, one JSON line per limit, in
~/.cache/claude-usage/history.jsonl. It gives pace the recent rate (pace.recent_rate),
--history its CSV, and --report and the menu's last 7 days their numbers. Best effort
throughout: history that cannot be read or written never breaks the menu.

Several processes write at once (SwiftBar's run every minute, the tray, --force), so each
line goes out in one os.write on an O_APPEND descriptor, which POSIX never interleaves.
Windows emulates O_APPEND as a seek and a write, so there the writers also take turns on a
lock (history_append). The file is trimmed to HISTORY_KEEP_SECONDS once its first line is
HISTORY_TRIM_AFTER_SECONDS old or unreadable, or once it outgrows HISTORY_MAX_BYTES (a clock
set back). A line another process appends during a trim can be lost, which costs one sample.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import threading
import time
from contextlib import suppress
from math import isfinite
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .domain import SAME_PERIOD_SECONDS, Clock, Usage, Window
from .pace import Pace, Sample, project_pace

HISTORY_FILE = "history.jsonl"
# Two full weeks, so --report can set the last 7 days against the 7 before.
HISTORY_KEEP_SECONDS = 15 * 86400
HISTORY_TRIM_AFTER_SECONDS = 16 * 86400
# About twice what a dozen accounts write in that time; a trim over it keeps at most half of it.
HISTORY_MAX_BYTES = 64 * 1024 * 1024
# Pace reads only the end of the file: far more than 90 minutes of samples for a dozen accounts.
HISTORY_TAIL_BYTES = 512 * 1024
HISTORY_CSV_COLUMNS = ("time", "account", "key", "kind", "name", "pct", "reset")
# No time in the file is later: near the last year every OS can turn into a date (Windows: 3000).
HISTORY_LAST_EPOCH = 32_000_000_000
# Windows: the byte the writers lock, far past the end of the file so no read or write ever
# touches it (Windows locks are mandatory) and below 2 GB for msvcrt.locking.
HISTORY_LOCK_OFFSET = 0x7FFFFF00

# Lines of one window: (key, kind, name) -> [(t, pct, reset)].
Series = Dict[Tuple[str, str, str], List[Tuple[float, float, int]]]


class UsageHistory:
    def __init__(self, directory: str, clock: Clock):
        self.path = os.path.join(directory, HISTORY_FILE)
        self._clock = clock
        self._series: Optional[Series] = None
        self._writing = threading.Lock()

    def record(self, key: str, usage: Usage) -> None:
        """Append one line per limit of a fresh probe (cache_key key)."""
        now = int(self._clock.now())
        login = {"login": login_mark(usage.email)} if usage.email else {}
        lines = [json.dumps({"t": now, "key": key, "kind": w.kind, "name": w.name,
                             "pct": w.pct, "reset": w.reset, **login}, separators=(",", ":")) + "\n"
                 for w in usage.windows if w.pct is not None]
        self._series = None  # read again with this probe in it
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with self._writing:  # one trim for all the probes that end together, not one each
                history_append(self.path, lines)
                self._trim(now)
        except OSError:
            pass

    def samples(self, key: str, w: Window) -> List[Sample]:
        """(t, pct) of window w of account key in w's period, oldest first."""
        if self._series is None:
            self._series = self._load_tail()
        return sorted((t, pct) for t, pct, reset in self._series.get((key, w.kind, w.name), ())
                      if abs(reset - w.reset) < SAME_PERIOD_SECONDS)

    def pace(self, key: str, w: Window) -> Optional[Pace]:
        """project_pace with this window's history: the pace the menu, the notifications and
        the most-room suggestion all use."""
        return project_pace(w, self._clock.now(), self.samples(key, w))

    def records(self) -> List[Dict[str, Any]]:
        """Every line still on disk, oldest first; unreadable lines are skipped."""
        try:
            with open(self.path, "rb") as f:
                return parse_history_lines(f.read())
        except OSError:
            return []

    def csv(self, labels: Mapping[str, str]) -> str:
        """--history: one CSV row per line, with local times and the account label (labels:
        cache_key -> label) when the account is still around."""
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(HISTORY_CSV_COLUMNS)
        for r in self.records():
            writer.writerow([local_time(r["t"]), labels.get(r["key"], ""), r["key"], r["kind"],
                             r["name"], r["pct"], local_time(r["reset"]) if r["reset"] else ""])
        return out.getvalue()

    def _load_tail(self) -> Series:
        series: Series = {}
        try:
            with open(self.path, "rb") as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - HISTORY_TAIL_BYTES))
                data = f.read()
        except OSError:
            return series
        if size > HISTORY_TAIL_BYTES:
            data = data[data.find(b"\n") + 1:]  # the first line is cut
        for r in of_last_login(parse_history_lines(data)):
            series.setdefault((r["key"], r["kind"], r["name"]), []).append(
                (r["t"], r["pct"], r["reset"]))
        return series

    def _trim(self, now: int) -> None:
        with open(self.path, "rb") as f:
            first = parse_history_lines(f.readline())
            size = os.fstat(f.fileno()).st_size
        # A first line from the future says nothing: the clock may be wrong now, and a trim would
        # delete every line. HISTORY_MAX_BYTES still bounds the file.
        old = not first or first[0]["t"] < now - HISTORY_TRIM_AFTER_SECONDS
        if not old and size <= HISTORY_MAX_BYTES:
            return
        with open(self.path, "rb") as f:  # line by line: the file may be HISTORY_MAX_BYTES long
            kept = [line for line in f for r in parse_history_lines(line)
                    if now - HISTORY_KEEP_SECONDS <= r["t"] <= now + SAME_PERIOD_SECONDS]
        if size > HISTORY_MAX_BYTES:  # keep the newest lines, up to half of it
            room = HISTORY_MAX_BYTES // 2
            for i in range(len(kept) - 1, -1, -1):
                room -= len(kept[i])
                if room < 0:
                    kept = kept[i + 1:]
                    break
        # Per thread too: the tray builds a new UsageHistory for each redraw and refresh.
        tmp = "%s.%d.%d.tmp" % (self.path, os.getpid(), threading.get_ident())
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(tmp, flags, 0o600), "wb") as f:  # private, as history_append
                f.writelines(kept)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass


def history_append(path: str, lines: List[str]) -> None:
    """Append lines to path, each in one write; raises OSError."""
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.name != "nt":
            for line in lines:
                os.write(fd, line.encode("utf-8"))
            if os.fstat(fd).st_mode & 0o077:  # the trim of an earlier version left it 0644
                with suppress(OSError):  # another owner, or a disk without file modes
                    os.fchmod(fd, 0o600)
            return
        import msvcrt  # Windows only
        os.lseek(fd, HISTORY_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # retries for about 10 s, then OSError
        try:
            for line in lines:
                os.write(fd, line.encode("utf-8"))  # O_APPEND: the runtime seeks to the end
        finally:
            os.lseek(fd, HISTORY_LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


def parse_history_lines(data: bytes) -> List[Dict[str, Any]]:
    """The valid lines of history.jsonl, as written by UsageHistory.record."""
    out = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            r = json.loads(line)
            r = {"t": int(r["t"]), "key": str(r["key"]), "kind": str(r["kind"]),
                 "name": str(r.get("name") or ""), "pct": float(r["pct"]),
                 "reset": int(r.get("reset") or 0), "login": str(r.get("login") or "")}
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            continue
        # JSON as Python reads it allows NaN and numbers too big for a percentage or a date.
        if isfinite(r["pct"]) and all(0 <= r[k] <= HISTORY_LAST_EPOCH for k in ("t", "reset")):
            out.append(r)
    return out


def login_mark(email: str) -> str:
    """Tells the logins of one folder apart in the history without writing the email there."""
    return hashlib.sha256(email.encode("utf-8")).hexdigest()[:8] if email else ""


def of_last_login(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """The records (oldest first) without those of an earlier login: another account logged in
    to the same folder has the same key. A line without a mark (the email was not known, or an
    earlier version wrote it) counts for any login."""
    last = {r["key"]: r["login"] for r in records if r.get("login")}
    return [r for r in records if not r.get("login") or r["login"] == last[r["key"]]]


def local_time(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))
