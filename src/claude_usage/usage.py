"""Claude usage and profile data from the Anthropic API, and the provider-neutral caching
of every provider's usage."""
from __future__ import annotations

import hashlib
import json
import re
import socket
from dataclasses import replace
from typing import Callable, List, Mapping, Optional, Sequence, Tuple

from .domain import (FIVE_HOUR, FIVE_HOUR_SECONDS, NO_LOGIN, SAME_PERIOD_SECONDS, WEEK_SECONDS,
                     WEEKLY, Account, ClaudeAccount, NoLogin, Usage, UsageReader, Window)
from .infra import HttpClient, HttpResponse, JsonCache

OAUTH_BETA = "oauth-2025-04-20"
RATE_PREFIX = "anthropic-ratelimit-unified-"
PROBE_SYSTEM = "You are Claude Code, Anthropic's official CLI for Claude."
# Seconds a probe waits for the API. After a probe that got no answer in time the next ones wait
# only the shorter time, so an outage does not hold up every redraw; each redraw still asks, so
# the numbers are back with the first one after the API is. A full wait every
# PROBE_FULL_WAIT_EVERY seconds lets an API that is only slow recover too.
PROBE_WAIT, PROBE_SHORT_WAIT, PROBE_FULL_WAIT_EVERY = 20, 5, 300
PROBE_NO_ANSWER = "claude-no-answer"  # the cache entry of the last full wait without an answer


def parse_rate_headers(h: Mapping[str, str], model_windows: Mapping[str, str]) -> Usage:
    """Usage from the anthropic-ratelimit-unified-* headers (names in lower case): the
    5-hour window, the weekly one, then each per-model weekly one."""
    p = RATE_PREFIX
    models: List[Window] = []
    for name in h:
        m = re.match(re.escape(p) + r"7d_(\w+)-utilization$", name)
        if m:
            suffix = m.group(1)
            models.append(Window(WEEKLY, float(h[name]) * 100,
                                 int(h.get(p + "7d_" + suffix + "-reset") or 0), WEEK_SECONDS,
                                 model_windows.get(suffix, suffix)))
    # A verified Ultra account has no 5-hour limit, so the API sends no 5h-* headers for it.
    five = h.get(p + "5h-utilization")
    windows = [Window(FIVE_HOUR, None if five is None else float(five) * 100,
                      int(h.get(p + "5h-reset") or 0), FIVE_HOUR_SECONDS)]
    weekly = h.get(p + "7d-utilization")
    if weekly is not None:  # a missing header is unknown, never 0%
        windows.append(Window(WEEKLY, float(weekly) * 100, int(h.get(p + "7d-reset") or 0),
                              WEEK_SECONDS))
    return Usage(tuple(windows + models))


def has_usage(h: Mapping[str, str]) -> bool:
    """Whether a response reports any usage window, e.g. only 7d-* on a plan without a 5-hour
    limit."""
    return any(name.startswith(RATE_PREFIX) and name.endswith("-utilization") for name in h)


def session_windows(text: str) -> Tuple[Window, ...]:
    """The plan limits in the JSON Claude Code pipes to its status line command, () when it
    has none. Documented at https://code.claude.com/docs/en/statusline (read 2026-12-28):
    rate_limits.five_hour and .seven_day, each with used_percentage (0-100) and resets_at
    (epoch seconds), and each may be absent."""
    try:
        limits = json.loads(text)["rate_limits"]
    except (ValueError, KeyError, TypeError):
        return ()
    if not isinstance(limits, dict):
        return ()
    found = []
    for name, kind, seconds in (("five_hour", FIVE_HOUR, FIVE_HOUR_SECONDS),
                                ("seven_day", WEEKLY, WEEK_SECONDS)):
        try:
            found.append(Window(kind, float(limits[name]["used_percentage"]),
                                int(limits[name].get("resets_at") or 0), seconds))
        except (KeyError, TypeError, ValueError):
            continue
    return tuple(found)


def with_session_windows(usage: Optional[Usage], live: Sequence[Window]) -> Optional[Usage]:
    """usage with the plan-wide windows a Claude Code session reports (session_windows) where
    they are newer. A session may have been idle for longer than the cache, so neither side is
    always the newer one: the later period wins, and within one period the higher number,
    because it only grows."""
    if not live:
        return usage
    windows = list(usage.windows) if usage else []
    for new in live:
        i = next((i for i, w in enumerate(windows) if (w.kind, w.name) == (new.kind, "")), None)
        if i is None:
            windows.append(new)
            continue
        old = windows[i]
        same = abs(new.reset - old.reset) < SAME_PERIOD_SECONDS
        if old.pct is None or (new.pct > old.pct if same else new.reset > old.reset):
            windows[i] = new
    return replace(usage, windows=tuple(windows)) if usage else Usage(tuple(windows))


class UsageProbe:
    """The Claude UsageReader: reads usage from the rate-limit headers of a 1-token request.

    /api/oauth/usage is not used: setup-tokens lack the scope for it and it returns 429 for
    long stretches when polled. A Fable request also returns the per-model weekly windows
    (e.g. 7d_oi), which a Haiku one omits, so models are tried in order.
    """

    def __init__(self, http: HttpClient, api: str, models: Sequence[str],
                 model_windows: Mapping[str, str], cache: JsonCache):
        self._http = http
        self._api = api
        self._models = models
        self._model_windows = model_windows
        self._cache = cache

    def read(self, account: Account) -> Usage:
        assert isinstance(account, ClaudeAccount)
        try:
            token = account.token()
        except NoLogin:
            return NO_LOGIN
        short = bool(self._cache.fresh(PROBE_NO_ANSWER, PROBE_FULL_WAIT_EVERY))
        try:
            usage = self.probe(token, PROBE_SHORT_WAIT if short else PROBE_WAIT)
        except Exception as e:
            if timed_out(e) and not short:
                self._cache.save(PROBE_NO_ANSWER, True)
            raise
        if short:
            self._cache.save(PROBE_NO_ANSWER, False)
        return usage

    def probe(self, token: str, timeout: float = PROBE_WAIT) -> Usage:
        last = None
        overloaded = False
        for model in self._models:
            body = json.dumps({
                "model": model,
                "max_tokens": 1,
                "system": PROBE_SYSTEM,
                "messages": [{"role": "user", "content": "hi"}],
            }).encode()
            # A rate-limited account (429) still returns the usage headers.
            r = self._http.request(self._api + "/v1/messages", method="POST", body=body,
                                   timeout=timeout, headers={
                                       "Authorization": "Bearer " + token,
                                       "anthropic-beta": OAUTH_BETA,
                                       "anthropic-version": "2023-06-01",
                                       "content-type": "application/json",
                                   })
            if has_usage(r.headers):
                return replace(parse_rate_headers(r.headers, self._model_windows),
                               partial=overloaded)
            last = r
            # A refused model (4xx) is not on the plan; a failing one (5xx) still has its limit.
            overloaded = overloaded or r.status >= 500
            if r.status == 401:
                break  # the token is rejected; another model will not change that
        raise RuntimeError(probe_failure(last))


def timed_out(e: BaseException) -> bool:
    """Whether a request ended for want of an answer in time, while connecting (urllib wraps
    that one) or after."""
    return isinstance(getattr(e, "reason", e), socket.timeout)


def probe_failure(r: Optional[HttpResponse]) -> str:
    """Why a probe got no usage: the API's own error message when it sent one."""
    message = ""
    if r is not None and r.body:
        try:
            message = str(r.json()["error"]["message"])
        except (ValueError, KeyError, TypeError):
            pass
    if r is None or not message:
        return "no rate-limit headers"
    return "HTTP %d: %s" % (r.status, message)


class ProfileClient:
    def __init__(self, http: HttpClient, api: str):
        self._http = http
        self._api = api

    def email(self, token: str) -> str:
        r = self._http.request(self._api + "/api/oauth/profile", timeout=15, headers={
            "Authorization": "Bearer " + token,
            "anthropic-beta": OAUTH_BETA,
        })
        if r.status != 200:
            raise RuntimeError("profile HTTP %d" % r.status)
        return r.json()["account"]["email"]


def describe_error(e: Exception) -> str:
    """One line: a line break would start another menu item."""
    return "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:160])


def cached_usage(d: object) -> Optional[Usage]:
    """A cache entry as Usage; None when missing or in a shape this version cannot read (one
    written by another version), so a bad entry costs a probe, not the whole menu."""
    if not d:
        return None
    try:
        return Usage.from_dict(d)  # type: ignore[arg-type]
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


class UsageService:
    """Usage of an account, read by its provider's reader at most every max_age seconds. On
    failure it falls back to the last good result and reports the error alongside; the failure
    of a slow check (Account.slow_check) stands for max_age too, any other is tried again by
    the next call. Every fresh read is also recorded (history: UsageHistory.record); cached
    reads are not.
    email: whose account it is, for a provider whose reader does not tell. It is saved with
    the usage, so the numbers never stand under the email of another login."""

    def __init__(self, readers: Mapping[str, UsageReader], cache: JsonCache, max_age: float,
                 history: Callable[[str, Usage], None] = lambda key, usage: None,
                 email: Callable[[Account], str] = lambda account: ""):
        self._readers = readers
        self._cache = cache
        self._max_age = max_age
        self._history = history
        self._email = email

    def usage(self, account: Account, force: bool = False) -> Tuple[Optional[Usage], Optional[str]]:
        key = account.cache_key
        cached = None if force else cached_usage(self._cache.fresh(key, self._max_age))
        # A limit that has reset since is worth a new check at once: it is available again.
        if cached and not any(w.reset and self._cache.passed_since_saved(key, w.reset)
                              for w in cached.windows):
            return cached, None
        failed = key + "-failed"  # the entry with the error of a slow check
        if account.slow_check and not force:
            error = self._cache.fresh(failed, self._max_age)
            if error:
                return self._last(key, ""), str(error)
        try:
            usage = self._readers[account.provider].read(account)
        except Exception as e:
            if account.slow_check:
                self._cache.save(failed, describe_error(e))
            # An API that did not answer in time is not asked, and waited for, a second time.
            return self._last(key, "" if timed_out(e) else self._email(account)), describe_error(e)
        if account.slow_check and self._cache.load(failed):
            self._cache.save(failed, None)
        self._history(key, usage)
        if not usage.email:
            usage = replace(usage, email=self._email(account))
        if usage.partial:
            usage = self._with_last_model_windows(key, usage)
        self._cache.save(key, usage.to_dict())
        return usage, None

    def _last(self, key: str, email: str) -> Optional[Usage]:
        """The last good usage. That of another login than email ("": not known whose) says
        nothing about this one and is forgotten."""
        last = cached_usage(self._cache.load(key))
        if last and last.email and email and last.email != email:
            self._cache.save(key, None)
            return None
        return last

    def _with_last_model_windows(self, key: str, usage: Usage) -> Usage:
        """usage plus the per-model windows it lacks, as last read."""
        last = self._last(key, usage.email)
        have = {(w.kind, w.name) for w in usage.windows}
        kept = [w for w in last.windows if w.name and (w.kind, w.name) not in have] if last else []
        return replace(usage, windows=usage.windows + tuple(kept))

    def cached(self, account: Account) -> Optional[Usage]:
        """The last good usage, however old. Never reads, so it spends no quota."""
        return cached_usage(self._cache.load(account.cache_key))


PROFILE_RETRY_EVERY = 300  # seconds before a failed email lookup is tried again


class IdentityService:
    """The email of a Claude browser login, asked for at most every max_age seconds. A failed
    lookup counts too, for PROFILE_RETRY_EVERY, so an API in trouble does not delay every probe."""

    def __init__(self, profile: ProfileClient, cache: JsonCache, max_age: float):
        self._profile = profile
        self._cache = cache
        self._max_age = max_age

    def email(self, account: Account) -> str:
        """"" for any other account, and when the email of the login in use is not known."""
        if not isinstance(account, ClaudeAccount) or not account.is_login:
            return ""
        name = account.cache_key + "-email"
        try:
            token = account.token()
            # A login with another account keeps the place (cache_key) but not the token.
            login = hashlib.sha256(token.encode()).hexdigest()[:16]
        except Exception:  # no usable token: the row of the failed check says why
            return ""
        entry = self._cache.load(name)
        if not isinstance(entry, dict) or entry.get("login") != login:
            entry = {"email": "", "login": login}
        elif self._cache.age(name) < (PROFILE_RETRY_EVERY if entry.get("failed") else self._max_age):
            return entry["email"]
        try:
            entry = {"email": self._profile.email(token), "login": login}
        except Exception:
            entry["failed"] = True
        self._cache.save(name, entry)
        return entry["email"]
