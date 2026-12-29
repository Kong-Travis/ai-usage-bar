"""Core types shared by every layer. No I/O here."""
from __future__ import annotations

import hashlib
import time
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Protocol, Tuple


class Clock(Protocol):
    def now(self) -> float: ...


class SystemClock:
    def now(self) -> float:
        return time.time()


# Providers: the coding agents whose limits are shown.
CLAUDE, CODEX, AGY = "claude", "codex", "agy"
PROVIDERS = (CLAUDE, CODEX, AGY)  # menu order
PROVIDER_NAMES = {CLAUDE: "Claude Code", CODEX: "Codex", AGY: "Antigravity"}

# Statuspage component states that are trouble, worst first. The last one stands for any other
# word but "operational": OpenAI does not document the words its page uses.
SERVICE_OK, OTHER_TROUBLE = "operational", "other_trouble"
SERVICE_TROUBLES = ("major_outage", "partial_outage", "degraded_performance", "under_maintenance",
                    OTHER_TROUBLE)
# Other words for those states: OpenAI's page (incident.io) says "full_outage".
SERVICE_SYNONYMS = {"full_outage": "major_outage"}

# Resets reported within this many seconds of each other belong to the same limit period
# (a reset time computed from "resets in N seconds" moves a little on every probe).
SAME_PERIOD_SECONDS = 3600

# Window kinds every provider shares. Anything else is shown under its own name.
FIVE_HOUR, WEEKLY = "5h", "7d"
FIVE_HOUR_SECONDS, WEEK_SECONDS = 5 * 3600, 7 * 86400


@dataclass(frozen=True)
class StatusPage:
    """A provider's public status page. url: for the user. api: base of its /api/v2.
    components: ids of the parts the coding agent depends on; ids survive a rename."""
    url: str
    api: str
    components: Tuple[str, ...]


@dataclass(frozen=True)
class ServiceTrouble:
    """What a provider's status page reports now. status: one of SERVICE_TROUBLES."""
    status: str
    url: str


@dataclass(frozen=True)
class Window:
    """One limit: percent used of a rolling window.

    kind: FIVE_HOUR, WEEKLY, or the provider's own word for another cadence.
    pct: None when the plan has no such limit (a verified Claude Ultra has no 5-hour limit).
    reset: epoch seconds, 0 when unknown. seconds: window length, 0 when unknown.
    name: the model or model group the limit covers, e.g. "Fable"; "" for the whole plan.
    """
    kind: str
    pct: Optional[float]
    reset: int = 0
    seconds: int = 0
    name: str = ""

    def ended(self, now: float) -> bool:
        """Whether this period is over, so that pct says nothing about the limit now."""
        return 0 < self.reset <= now

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "pct": self.pct, "reset": self.reset,
                "seconds": self.seconds, "name": self.name}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> Window:
        pct = d.get("pct")
        return cls(str(d["kind"]), None if pct is None else float(pct), int(d.get("reset") or 0),
                   int(d.get("seconds") or 0), str(d.get("name") or ""))


@dataclass(frozen=True)
class Usage:
    """Plan usage of one account: its windows in display order, plus what the provider says
    about the account itself (plan name, email), "" when it says nothing.
    partial: the provider was in trouble and may have left per-model windows out. It is about
    one reading, so it is not saved."""
    windows: Tuple[Window, ...]
    plan: str = ""
    email: str = ""
    partial: bool = False

    def known(self, now: float) -> List[Window]:
        """The windows whose % is known now: the plan has the limit and its period still runs."""
        return [w for w in self.windows if w.pct is not None and not w.ended(now)]

    def to_dict(self) -> Dict[str, Any]:
        return {"windows": [w.to_dict() for w in self.windows], "plan": self.plan,
                "email": self.email}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> Usage:
        return cls(tuple(Window.from_dict(w) for w in d["windows"]), str(d.get("plan") or ""),
                   str(d.get("email") or ""))


@dataclass(frozen=True)
class ClaudeSession:
    """The Claude Code session a status line command runs for, read from the environment
    Claude Code gives it. config_dir: CLAUDE_CONFIG_DIR exactly as set (NFC), "" when unset.
    token: CLAUDE_CODE_OAUTH_TOKEN, "" when unset; it wins over any stored login."""
    config_dir: str
    token: str
    home: str

    @classmethod
    def from_env(cls, env: Mapping[str, str], home: str) -> ClaudeSession:
        return cls(unicodedata.normalize("NFC", env.get("CLAUDE_CONFIG_DIR") or ""),
                   (env.get("CLAUDE_CODE_OAUTH_TOKEN") or "").strip(), home)


class LoginExpired(Exception):
    """A browser login whose access token has expired; only Claude Code can renew it."""


class NoLogin(Exception):
    """Stored credentials that hold no Claude login at all, e.g. only those of MCP servers."""


# What an account whose credentials turn out to be NoLogin is read as: it gets no row.
NO_LOGIN = Usage(())


class Account(ABC):
    """One identity of one provider whose limits can be read."""

    provider = CLAUDE
    #: True for a Claude browser login (it has a profile email), False otherwise.
    is_login = False
    #: What the menu shows after the label when the usage names no email.
    detail = ""
    #: True when a check starts a command-line tool: it takes seconds even when it fails, so a
    #: failed one is not repeated by every redraw.
    slow_check = False

    def __init__(self, label: str):
        self.label = label

    @property
    @abstractmethod
    def identity(self) -> str:
        """Stable key within the provider: equal identities are the same account."""

    def serves(self, session: ClaudeSession) -> bool:
        """Whether a Claude Code session started with this environment uses this account."""
        return False

    @property
    def config_dir(self) -> str:
        """The Claude Code config folder of a browser login, "" when it has none or it is
        unknown (a setup-token, another provider)."""
        return ""

    @property
    def cache_key(self) -> str:
        # Claude keys stay unprefixed, so its caches survive the upgrade.
        key = self.identity if self.provider == CLAUDE else self.provider + ":" + self.identity
        return hashlib.sha256(key.encode()).hexdigest()[:16]


class ClaudeAccount(Account):
    """A Claude Code identity, read with its OAuth access token."""

    @abstractmethod
    def token(self) -> str:
        """The OAuth access token. May raise (locked keychain, expired login...)."""


class TokenAccount(ClaudeAccount):
    """A `claude setup-token` token found in a shell file, the environment or the conf file."""
    detail = "token"

    def __init__(self, label: str, token: str):
        super().__init__(label)
        self._token = token

    @property
    def identity(self) -> str:
        return self._token

    def token(self) -> str:
        return self._token

    def serves(self, session: ClaudeSession) -> bool:
        return session.token == self._token


class AccountSource(Protocol):
    """Finds accounts of one kind (keychain, credentials file, shell files...)."""

    def accounts(self) -> List[Account]: ...


class UsageReader(Protocol):
    """Reads the current usage of the accounts of one provider. Raises when it cannot."""

    def read(self, account: Account) -> Usage: ...


@dataclass(frozen=True)
class AccountRow:
    """Everything the menu shows for one account."""
    short: str
    label: str
    detail: str
    usage: Optional[Usage]
    error: Optional[str]
    provider: str = CLAUDE
    config_dir: str = ""  # Account.config_dir
    key: str = ""  # Account.cache_key: the account in the cache and the history

    def to_dict(self) -> Dict[str, Any]:
        return {"short": self.short, "label": self.label, "provider": self.provider,
                "key": self.key,
                "detail": self.detail, "error": self.error, "config_dir": self.config_dir,
                "usage": self.usage.to_dict() if self.usage else None}
