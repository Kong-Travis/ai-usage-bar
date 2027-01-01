"""Account sources. Each one finds a single kind of account; AccountRegistry merges them."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from abc import abstractmethod
from dataclasses import dataclass, replace
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

from .config import CRIT_PCT, KEYCHAIN_SERVICE, WARN_PCT
from .domain import (AGY, CODEX, Account, AccountSource, ClaudeAccount, ClaudeSession, Clock,
                     LoginExpired, NoLogin, TokenAccount)
from .i18n import Translator, normalize_language
from .scan import ShellScanner, expand_path, read_text, read_token_file, token_in_text

POSIX_RC_FILES = (".zshrc", ".zprofile", ".zshenv", ".bashrc", ".bash_profile", ".profile")
WINDOWS_RC_FILES = POSIX_RC_FILES + tuple(
    os.path.join(docs, shell, profile)
    for docs in ("Documents", os.path.join("OneDrive", "Documents"))
    for shell in ("PowerShell", "WindowsPowerShell")
    for profile in ("Microsoft.PowerShell_profile.ps1", "profile.ps1")
)
SCRIPT_DIRS = ("bin", os.path.join(".local", "bin"))
WINDOWS_SCRIPT_EXTS = ("", ".ps1", ".cmd", ".bat", ".sh")
CREDENTIALS_FILE = ".credentials.json"


# ---------- user config ----------

@dataclass(frozen=True)
class UserConfig:
    """~/.config/claude-usage.conf, one entry per line:
        label = /path/to/token-file     add a Claude token the scan cannot find
        keychain = off                  hide Claude browser logins (keychain, credentials files)
        codex = off                     hide Codex accounts (agy = off: hide Antigravity)
        language = en                   English menus (default: vi, Vietnamese)
        hide = c-m, c-nsc               accounts (by label) left out of the bar title
        compact = on                    show only an icon in the bar
        colors = on                     color the numbers by level too, not only the icons
        warn = 70                       percent at which a limit turns yellow (green below)
        crit = 90                       percent at which it turns orange and notifies
        notify = off                    no notifications
    """
    token_files: Tuple[Tuple[str, str], ...] = ()
    show_logins: bool = True
    language: Optional[str] = None
    hidden: Tuple[str, ...] = ()
    compact: bool = False
    colors: bool = False
    warn: int = WARN_PCT
    crit: int = CRIT_PCT
    notify: bool = True
    providers_off: Tuple[str, ...] = ()

    @classmethod
    def load(cls, path: str, home: str) -> UserConfig:
        try:
            lines = read_text(path).splitlines()
        except OSError:
            return cls()
        token_files: List[Tuple[str, str]] = []
        off: List[str] = []
        fields: dict = {}
        for line in lines:
            line = line.split("#", 1)[0].strip()
            if "=" not in line:
                continue
            key, val = (s.strip() for s in line.split("=", 1))
            if key in ("keychain", "logins"):
                fields["show_logins"] = not is_off(val)
            elif key == "language":
                fields["language"] = normalize_language(val)
            elif key == HIDE_KEY:
                fields["hidden"] = split_labels(val)
            elif key == COMPACT_KEY:
                fields["compact"] = is_on(val)
            elif key == COLORS_KEY:
                fields["colors"] = is_on(val)
            elif key == "notify":
                fields["notify"] = not is_off(val)
            elif key in ("warn", "crit") and val.isdigit() and 0 < int(val) <= 100:
                fields[key] = int(val)
            elif key in (CODEX, AGY) and (is_on(val) or is_off(val)):
                if is_off(val):
                    off.append(key)
            elif val:
                token_files.append((key, expand_path(val, home)))
        cfg = cls(tuple(token_files), providers_off=tuple(off), **fields)
        # One threshold alone counts: the other keeps its usual distance when they would meet.
        if cfg.warn >= cfg.crit and "warn" not in fields:
            cfg = replace(cfg, warn=max(1, cfg.crit - (CRIT_PCT - WARN_PCT)))
        elif cfg.warn >= cfg.crit and "crit" not in fields:
            cfg = replace(cfg, crit=min(100, cfg.warn + (CRIT_PCT - WARN_PCT)))
        if cfg.warn >= cfg.crit:  # a mistyped pair falls back to the defaults
            cfg = replace(cfg, warn=WARN_PCT, crit=CRIT_PCT)
        return cfg


HIDE_KEY, COMPACT_KEY, COLORS_KEY = "hide", "compact", "colors"


def is_off(value: str) -> bool:
    return value.lower() in ("off", "no", "false", "0")


def is_on(value: str) -> bool:
    return value.lower() in ("on", "yes", "true", "1")


def split_labels(value: str) -> Tuple[str, ...]:
    """"c-m, c-nsc" -> ("c-m", "c-nsc"), without blanks or repeats."""
    out: List[str] = []
    for part in value.split(","):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return tuple(out)


def set_account_hidden(path: str, home: str, label: str, hidden: bool) -> None:
    """Add label to, or remove it from, the `hide =` list in the conf file."""
    labels = [x for x in UserConfig.load(path, home).hidden if x != label]
    if hidden:
        labels.append(label)
    set_conf_value(path, HIDE_KEY, ", ".join(labels) if labels else None)


def set_conf_value(path: str, key: str, value: Optional[str]) -> None:
    """Set `key = value` in the conf file, replacing an existing line for key and keeping
    every other line (comments included). value None removes the line. A conf that is a link
    (dotfiles) stays one, and a file that cannot be read is left alone (OSError)."""
    path = os.path.realpath(path)
    try:
        lines = read_text(path).splitlines()
    except FileNotFoundError:
        lines = []
    new_line = "%s = %s" % (key, value)
    out, done = [], False
    for line in lines:
        if line.split("#", 1)[0].split("=", 1)[0].strip() == key and "=" in line:
            if not done and value is not None:
                out.append(new_line)
            done = True
            continue
        out.append(line)
    if not done and value is not None:
        out.append(new_line)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    if os.path.exists(path):
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


# ---------- browser logins ----------

class LoginAccount(ClaudeAccount):
    """A browser login in the credentials JSON of Claude Code, wherever that is stored."""
    is_login = True

    def __init__(self, label: str, clock: Clock, tr: Translator):
        super().__init__(label)
        self._clock = clock
        self._tr = tr

    @abstractmethod
    def credentials(self) -> str:
        """The JSON text. May raise."""

    def oauth(self) -> dict:
        stored = json.loads(self.credentials())
        oauth = stored.get("claudeAiOauth") if isinstance(stored, dict) else None
        if not isinstance(oauth, dict):
            raise NoLogin("no Claude login")
        return oauth

    def expired(self) -> bool:
        """True when the access token is past its expiresAt (ms). No expiry: never expires."""
        expires_ms = self.oauth().get("expiresAt") or 0
        return bool(expires_ms) and expires_ms / 1000 < self._clock.now()

    def usable(self) -> Optional[bool]:
        """False when the login has expired or cannot be read (its row says why), None when
        there is none (NoLogin)."""
        try:
            return not self.expired()
        except NoLogin:
            return None
        except Exception:
            return False

    def token(self) -> str:
        """The access token, or LoginExpired: only Claude Code can renew it, and probing with
        an expired token just returns 401."""
        if self.expired():
            raise LoginExpired(self._tr("login_expired"))
        return self.oauth()["accessToken"]


# ---------- macOS keychain ----------

def keychain_service(config_dir: str) -> str:
    """The keychain item Claude Code keeps the login of a config dir in: the plain name
    without CLAUDE_CONFIG_DIR, else the name plus the first 8 hex digits of the SHA-256 of the
    value exactly as set (NFC), e.g. "Claude Code-credentials-1a2b3c4d" (Claude Code 2.1)."""
    if not config_dir:
        return KEYCHAIN_SERVICE
    return KEYCHAIN_SERVICE + "-" + hashlib.sha256(config_dir.encode("utf-8")).hexdigest()[:8]


class Keychain:
    """The macOS login keychain, through /usr/bin/security."""

    def __init__(self, security: str = "/usr/bin/security", run=subprocess.run):
        self._security = security
        self._run = run

    def services(self, prefix: str) -> List[str]:
        out = self._run([self._security, "dump-keychain"], capture_output=True, text=True,
                        timeout=15).stdout
        names = set(re.findall(r'"svce"<blob>="(%s[^"]*)"' % re.escape(prefix), out))
        return sorted(names, key=lambda s: (s != prefix, s))

    def password(self, service: str) -> str:
        return self._run([self._security, "find-generic-password", "-s", service, "-w"],
                         capture_output=True, text=True, timeout=10).stdout


class KeychainAccount(LoginAccount):
    def __init__(self, service: str, keychain: Keychain, clock: Clock, tr: Translator,
                 config_dir: str = ""):
        suffix = service[len(KEYCHAIN_SERVICE):].strip("-")
        super().__init__("claude (%s)" % suffix if suffix else "claude", clock, tr)
        self.service = service
        self._keychain = keychain
        self._text: Optional[str] = None
        self._error: Optional[Exception] = None
        self._config_dir = config_dir

    @property
    def identity(self) -> str:
        return self.service

    @property
    def config_dir(self) -> str:
        return self._config_dir

    def serves(self, session: ClaudeSession) -> bool:
        return not session.token and self.service == keychain_service(session.config_dir)

    def credentials(self) -> str:
        """Looked up once, also when that fails: each lookup starts a process, and one that a
        locked keychain keeps waiting takes 10 s."""
        if self._error:
            raise self._error
        if self._text is None:
            try:
                self._text = self._keychain.password(self.service)
            except Exception as e:
                self._error = e
                raise
        return self._text

    def oauth(self) -> dict:
        """Claude Code keeps a login it could not write to the keychain in the credentials
        file, so that one counts when the item holds none, e.g. only those of MCP servers."""
        try:
            return super().oauth()
        except NoLogin:
            path = os.path.join(self._config_dir, CREDENTIALS_FILE)
            login = CredentialsFileAccount(path, self._clock, self._tr)
            if not self._config_dir or not login.usable():
                raise
            return login.oauth()


class KeychainSource:
    """Every Claude Code item in the keychain. No secret is read here, only by a probe
    (KeychainAccount.token), so what needs the cache alone never waits for the keychain. Unlike
    the credentials-file fallback, an expired login is kept: the keychain is the real store, so
    the row shows how to renew it.

    default_dir: the folder Claude Code uses without CLAUDE_CONFIG_DIR (~/.claude), the home
    of the unsuffixed item. config_dirs: candidate folders; a suffixed item belongs to the one
    whose keychain_service() it is, written exactly that way (with or without a final slash).
    """

    def __init__(self, keychain: Keychain, clock: Clock, tr: Translator,
                 config_dirs: Callable[[], Iterable[str]] = tuple, default_dir: str = ""):
        self._keychain = keychain
        self._clock = clock
        self._tr = tr
        self._config_dirs = config_dirs
        self._default_dir = default_dir

    def accounts(self) -> List[Account]:
        services = self._keychain.services(KEYCHAIN_SERVICE)
        dirs = {KEYCHAIN_SERVICE: self._default_dir}
        if services != [KEYCHAIN_SERVICE]:
            for d in self._config_dirs():
                bare = d.rstrip("/\\") or d
                for spelling in (bare, bare + os.sep):
                    dirs.setdefault(keychain_service(spelling), spelling)
        return [KeychainAccount(s, self._keychain, self._clock, self._tr, dirs.get(s, ""))
                for s in services]


# ---------- credentials files (Linux, Windows, macOS fallback) ----------

def config_dir_label(directory: str) -> str:
    """~/.claude -> "claude", ~/.claude-work or "~/Claude work" -> "claude (work)"."""
    name = os.path.basename(os.path.normpath(directory)).lstrip(".")
    rest = re.sub(r"^claude[-_. ]?", "", name, flags=re.I)
    if not rest:
        return "claude"
    return "claude (%s)" % rest if name.lower().startswith("claude") else name


class CredentialsFileAccount(LoginAccount):
    """A browser login stored in <config dir>/.credentials.json."""

    def __init__(self, path: str, clock: Clock, tr: Translator):
        super().__init__(config_dir_label(os.path.dirname(path)), clock, tr)
        self.path = path

    @property
    def identity(self) -> str:
        return os.path.normcase(os.path.realpath(self.path))

    def serves(self, session: ClaudeSession) -> bool:
        directory = session.config_dir or os.path.join(session.home, ".claude")
        return not session.token and same_path(self.config_dir, directory)

    @property
    def config_dir(self) -> str:
        return os.path.dirname(self.path)

    def credentials(self) -> str:
        with open(self.path, encoding="utf-8") as f:
            return f.read()


def same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class CredentialsFileSource:
    """Every config dir that holds a .credentials.json.

    skip_expired: on macOS the keychain is the real store and the file is a fallback that is
    often left behind expired, so expired files are hidden there.
    """

    def __init__(self, config_dirs: Callable[[], Iterable[str]], clock: Clock, skip_expired: bool,
                 tr: Translator):
        self._config_dirs = config_dirs
        self._clock = clock
        self._skip_expired = skip_expired
        self._tr = tr

    def accounts(self) -> List[Account]:
        result: List[Account] = []
        for d in self._config_dirs():
            path = os.path.join(d, CREDENTIALS_FILE)
            if not os.path.isfile(path):
                continue
            acc = CredentialsFileAccount(path, self._clock, self._tr)
            usable = acc.usable()
            if usable or (usable is False and not self._skip_expired):
                result.append(acc)
        return result


class ConfigDirFinder:
    """Candidate Claude config dirs: $CLAUDE_CONFIG_DIR, ~/.claude, ~/.claude-*, and any dir an
    alias or script assigns to CLAUDE_CONFIG_DIR."""

    def __init__(self, home: str, env_dir: Optional[str], scanner: ShellScanner,
                 shell_files: Callable[[], Iterable[Tuple[str, str]]]):
        self._home = home
        self._env_dir = env_dir
        self._scanner = scanner
        self._shell_files = shell_files

    def __call__(self) -> List[str]:
        dirs = [self._env_dir] if self._env_dir else []
        dirs.append(os.path.join(self._home, ".claude"))
        dirs += sorted(glob.glob(os.path.join(self._home, ".claude[-_.]*")))
        for path, _ in self._shell_files():
            dirs += self._scanner.config_dirs(path)
        seen, unique = set(), []
        for d in dirs:
            key = os.path.normcase(os.path.realpath(d))
            if key not in seen:
                seen.add(key)
                unique.append(d)
        return unique


# ---------- setup-tokens ----------

class ShellFiles:
    """(path, default label) of every rc/profile file and script that may set a token."""

    def __init__(self, home: str, rc_files: Sequence[str], is_script: Callable[[str, os.stat_result], bool]):
        self._home = home
        self._rc_files = rc_files
        self._is_script = is_script

    def __call__(self) -> List[Tuple[str, str]]:
        files = [(os.path.join(self._home, rc), os.path.basename(rc)) for rc in self._rc_files]
        for d in SCRIPT_DIRS:
            d = os.path.join(self._home, d)
            try:
                entries = sorted(os.listdir(d))
            except OSError:
                continue
            for e in entries:
                p = os.path.join(d, e)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode) and self._is_script(p, st):
                    files.append((p, e))
        return files


def is_posix_script(path: str, st: os.stat_result) -> bool:
    return bool(st.st_mode & 0o111)


def is_windows_script(path: str, st: os.stat_result) -> bool:
    return os.path.splitext(path)[1].lower() in WINDOWS_SCRIPT_EXTS


class ShellTokenSource:
    def __init__(self, files: Callable[[], Iterable[Tuple[str, str]]], scanner: ShellScanner):
        self._files = files
        self._scanner = scanner

    def accounts(self) -> List[Account]:
        return [TokenAccount(label, token)
                for path, default in self._files()
                for label, token in self._scanner.tokens(path, default)]


class EnvTokenSource:
    """CLAUDE_CODE_OAUTH_TOKEN from the environment or, on Windows, the user's registry."""

    def __init__(self, readers: Sequence[Callable[[], Optional[str]]]):
        self._readers = readers

    def accounts(self) -> List[Account]:
        result: List[Account] = []
        for read in self._readers:
            try:
                value = read()
            except OSError:
                continue
            token = token_in_text(value)
            if token:
                result.append(TokenAccount("env", token))
        return result


def windows_registry_token() -> Optional[str]:
    """HKCU\\Environment\\CLAUDE_CODE_OAUTH_TOKEN, as written by `setx`."""
    import winreg  # Windows only
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return str(winreg.QueryValueEx(key, "CLAUDE_CODE_OAUTH_TOKEN")[0])
    except FileNotFoundError:
        return None


class ConfTokenSource:
    def __init__(self, config: UserConfig):
        self._config = config

    def accounts(self) -> List[Account]:
        result: List[Account] = []
        for label, path in self._config.token_files:
            token = read_token_file(path)
            if token:
                result.append(TokenAccount(label, token))
        return result


class FallbackSource:
    """The fallback's accounts only when the primary source finds none (or fails).

    On macOS Claude Code writes .credentials.json only when it cannot write the keychain, so
    the files are read only if the keychain has no Claude Code item; otherwise one login could
    show twice. An item without a login reads its own folder's file (KeychainAccount.oauth).
    """

    def __init__(self, primary: AccountSource, fallback: AccountSource):
        self._primary = primary
        self._fallback = fallback

    def accounts(self) -> List[Account]:
        try:
            found = self._primary.accounts()
        except Exception:
            found = []
        return found or self._fallback.accounts()


# ---------- registry ----------

class AccountRegistry:
    """All accounts from every source, in source order, without duplicates.
    A source that fails (no keychain, unreadable file) is skipped. Labels are unique, because
    the hide setting and the alerts go by them: a second "work" becomes "work (2)"."""

    def __init__(self, sources: Sequence[AccountSource]):
        self._sources = sources

    def accounts(self) -> List[Account]:
        seen, labels, result = set(), set(), []
        for source in self._sources:
            try:
                found = source.accounts()
            except Exception:
                continue
            for acc in found:
                if acc.identity not in seen:
                    seen.add(acc.identity)
                    name, n = acc.label, 2
                    while acc.label in labels:
                        acc.label = "%s (%d)" % (name, n)
                        n += 1
                    labels.add(acc.label)
                    result.append(acc)
        return result
