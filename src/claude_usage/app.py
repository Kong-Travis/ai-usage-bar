"""Use cases: build the menu, refresh every account. Frontends depend on this, not on I/O."""
from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, TypeVar

from .domain import (NO_LOGIN, Account, AccountRow, ClaudeSession, Clock, ServiceTrouble, Usage,
                     Window)
from .report import LimitReport
from .sources import AccountRegistry
from .updater import ReleaseChecker, is_newer
from .usage import UsageService, with_session_windows
from .view import Menu, Presenter, short_name


T = TypeVar("T")
R = TypeVar("R")
MAX_PARALLEL_PROBES = 16


def map_parallel(fn: Callable[[T], R], items: Iterable[T]) -> List[R]:
    """fn over items on a thread pool, results in input order. Each account's probe is one
    blocking HTTP call, so ten accounts take about as long as one."""
    items = list(items)
    if len(items) <= 1:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_PROBES, len(items))) as pool:
        return list(pool.map(fn, items))


class RunLog:
    """Keeps the last run's errors on disk so a blank menu can be diagnosed."""

    def __init__(self, directory: str, clock: Clock, version: str):
        self.path = os.path.join(directory, "last-run.log")
        self._clock = clock
        self._version = version

    def write(self, rows: Sequence[AccountRow]) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as f:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self._clock.now()))
                f.write("%s v%s python=%s\n" % (stamp, self._version, sys.executable))
                for r in rows:
                    f.write("%s %s: %s\n" % (r.short, r.label, r.error or "ok"))
        except OSError:
            pass


class UsageApp:
    def __init__(self, registry: AccountRegistry, usage: UsageService,
                 releases: ReleaseChecker, presenter: Presenter, run_log: RunLog, version: str,
                 mapper: Callable[[Callable, Iterable], List] = map_parallel,
                 alerts: Callable[[Sequence[AccountRow]], None] = lambda rows: None,
                 trouble: Callable[..., Optional[ServiceTrouble]] = lambda provider, force=False: None,
                 last_week: Callable[[Sequence[AccountRow]],
                                     Mapping[str, Sequence[LimitReport]]] = lambda rows: {}):
        """alerts: shown the fresh rows of every menu, to notify when a limit gets close.
        trouble: provider -> what its status page reports (ServiceStatus.trouble).
        last_week: the last 7 days of each account (LastWeek.by_account), asked after the probes."""
        self._map = mapper
        self._alerts = alerts
        self._trouble = trouble
        self._last_week = last_week
        self._registry = registry
        self._usage = usage
        self._releases = releases
        self._presenter = presenter
        self._run_log = run_log
        self._version = version

    def rows(self, force: bool = False) -> List[AccountRow]:
        return self._rows(self._registry.accounts(),
                          lambda acc: self._usage.usage(acc, force=force))

    def cached_rows(self) -> List[AccountRow]:
        """The rows from the cache alone, however old: no probe, no profile or keychain lookup,
        no cache write, so nothing spends quota or waits (--statusline, --json)."""
        return self._cached_rows(self._registry.accounts())

    def statusline(self, session: ClaudeSession, live: Sequence[Window] = ()) -> str:
        """The bar title from the cache alone, e.g. "C 13/8/1  Cx 78/73". live: the limits the
        Claude Code session that runs the status line reports for its account."""
        return self._presenter.present(self._session_rows(session, live)[0], None).title

    def session_statusline(self, session: ClaudeSession, live: Sequence[Window] = ()) -> str:
        """The limits of the account a Claude Code session uses and when its tightest limit
        resets (--statusline --session); the whole bar title when no account matches."""
        rows, own = self._session_rows(session, live)
        return self._presenter.session_line(own) if own else self._presenter.present(rows, None).title

    def _session_rows(self, session: ClaudeSession,
                      live: Sequence[Window]) -> Tuple[List[AccountRow], Optional[AccountRow]]:
        """The cached rows with the session's own limits in its account's row, and that row."""
        accounts = self._registry.accounts()
        rows = self._cached_rows(accounts)
        key = next((acc.cache_key for acc in accounts if acc.serves(session)), None)
        for i, row in enumerate(rows):
            if row.key == key:
                rows[i] = replace(row, usage=with_session_windows(row.usage, live))
                return rows, rows[i]
        return rows, None

    def labels(self) -> Dict[str, str]:
        """cache_key -> label of every account found now (--history)."""
        return {acc.cache_key: acc.label for acc in self._registry.accounts()}

    def most_room(self) -> Optional[AccountRow]:
        """The Claude account with the most room left, from the cache alone (--best)."""
        return self._presenter.most_room(self.cached_rows())

    def _cached_rows(self, accounts: List[Account]) -> List[AccountRow]:
        return self._rows(accounts, lambda acc: (self._usage.cached(acc), None))

    def _rows(self, accounts: List[Account],
              usage_of: Callable[[Account], Tuple[Optional[Usage], Optional[str]]],
              ) -> List[AccountRow]:
        taken: set = set()
        return [AccountRow(short_name(acc.label, taken, acc.provider), acc.label,
                           usage.email if usage and usage.email else acc.detail, usage,
                           error, acc.provider, acc.config_dir, acc.cache_key)
                for acc, (usage, error) in zip(accounts, self._map(usage_of, accounts))
                if error or usage != NO_LOGIN]

    def menu(self, force: bool = False) -> Menu:
        tag = self._releases.latest()
        rows = self.rows(force=force)
        if rows:
            self._run_log.write(rows)
            self._alerts(rows)
        newer = is_newer(tag, self._version)
        providers = sorted({r.provider for r in rows})
        troubles = {p: t for p, t in zip(providers, self._map(self._trouble, providers)) if t}
        return self._presenter.present(rows, tag if newer else None,
                                       up_to_date=tag is not None and not newer,
                                       troubles=troubles,
                                       update_error=self._releases.update_error(),
                                       last_week=self._last_week(rows) if rows else {})

    def refresh(self) -> None:
        """Probe every account and ask their status pages now, ignoring the cache."""
        accounts = self._registry.accounts()
        jobs: List[Callable[[], object]] = [partial(self._usage.usage, a, force=True) for a in accounts]
        jobs += [partial(self._trouble, p, force=True) for p in sorted({a.provider for a in accounts})]
        self._map(lambda job: job(), jobs)

    def newer_release(self, fresh: bool = False) -> Optional[str]:
        """fresh: ask GitHub now (Check for updates) instead of trusting the hourly cache."""
        tag = self._releases.latest(fresh=fresh)
        return tag if is_newer(tag, self._version) else None
