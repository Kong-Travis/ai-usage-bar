"""Find setup-tokens and Claude config dirs written in shell, PowerShell and cmd files."""
from __future__ import annotations

import os
import re
from typing import List, Optional, Tuple

TOKEN_RE = re.compile(r"sk-ant-oat\d+-[A-Za-z0-9_-]+")
TOKEN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"
CONFIG_DIR_VAR = "CLAUDE_CONFIG_DIR"
# Value read from a file: bash `$(cat FILE)`, `$(< FILE)` or backticks, with a redirection or
# a pipe after FILE or not; PowerShell `Get-Content FILE` / `gc FILE`.
CAT_RE = re.compile(r"(?:\$\(|`)\s*(?:cat\s|<)\s*([^)`|<>]+?)(?:(?:\s\d)?\s*[>|][^)`]*)?\s*[)`]")
GET_CONTENT_RE = re.compile(r"\b(?:Get-Content|gc)\s+(?:-Raw\s+)?(?:-Path\s+)?([\"']?)([^\"'\s;)]+)\1",
                            re.I)
# The folder in cmd's `set "NAME=folder"` or `set NAME=folder` (to the end of the command, $T in
# a doskey macro), in quotes (escaped ones inside an alias), or bare.
CONFIG_DIR_RE = re.compile(
    r"(?i:\bset)\s+\"" + CONFIG_DIR_VAR + r"=([^\"]+)\""
    r"|(?i:\bset)\s+" + CONFIG_DIR_VAR + r"=([^\s\"&|<>](?:(?!\$[TtBb])[^\"&|<>])*)"
    r"|" + CONFIG_DIR_VAR + r"[\"']?\s*=\s*(?:\\?([\"'])((?:(?!\\?\3).)+)\\?\3|((?:\\ |[^\"'\s;])+))")
# The name a line gives its command: bash alias, PowerShell function, cmd doskey macro.
NAME_RES = [
    re.compile(r"^\s*alias\s+([\w.-]+)="),
    re.compile(r"^\s*function\s+([\w.-]+)", re.I),
    re.compile(r"^\s*doskey\s+([\w.-]+)=", re.I),
]
COMMENT_PREFIXES = ("#", "::", "rem ", "REM ")
MAX_SCAN_BYTES = 256 * 1024


def expand_path(path: str, home: str) -> str:
    """Expand ~, $HOME, ${HOME}, $env:USERPROFILE and %USERPROFILE% against `home`."""
    path = path.strip().strip("'\"")
    for var in ("${HOME}", "$HOME", "$env:USERPROFILE", "$env:HOME", "%USERPROFILE%", "%HOME%"):
        path = path.replace(var, home)
    if path == "~" or path.startswith("~/") or path.startswith("~\\"):
        path = home + path[1:]
    return path


def read_text(path: str, max_bytes: int = 0) -> str:
    """A text file as str, whatever Windows tool wrote it: UTF-8 (with or without BOM) or
    UTF-16 (what `>` and Out-File produce in Windows PowerShell 5.1). Undecodable bytes are
    dropped. max_bytes > 0 skips larger files (returns "")."""
    if max_bytes and os.path.getsize(path) > max_bytes:
        return ""
    with open(path, "rb") as f:
        raw = f.read()
    # UTF-16 text (mostly ASCII here) is about half NUL bytes; UTF-8 text has none.
    if raw.count(b"\x00") * 3 > len(raw):
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16", errors="ignore")
        return raw.decode("utf-16-le" if raw[1:2] == b"\x00" else "utf-16-be", errors="ignore")
    return raw.decode("utf-8-sig", errors="ignore")


def token_in_text(text: Optional[str]) -> Optional[str]:
    m = TOKEN_RE.search(text or "")
    return m.group(0) if m else None


def read_token_file(path: str, sole: bool = False) -> Optional[str]:
    """The first token in a file. sole: only if the file holds no other one."""
    try:
        text = read_text(path)
    except OSError:
        return None
    return None if sole and len(set(TOKEN_RE.findall(text))) > 1 else token_in_text(text)


class ShellScanner:
    """Reads tokens and config dirs from the text of a script or profile file."""

    def __init__(self, home: str):
        self.home = home

    def token_from_value(self, value: str) -> Optional[str]:
        """Resolve what follows CLAUDE_CODE_OAUTH_TOKEN on a line to a token."""
        token = token_in_text(value)
        if token:
            return token
        cat, get_content = CAT_RE.search(value), GET_CONTENT_RE.search(value)
        if not cat and not get_content:
            return None
        path = cat.group(1) if cat else get_content.group(2)
        # A pipe may pick any line of the file (grep, tail), so its token must be the only one.
        return read_token_file(expand_path(path, self.home), sole="|" in value)

    def lines(self, path: str) -> List[str]:
        try:
            text = read_text(path, MAX_SCAN_BYTES)
        except OSError:
            return []
        return [ln for ln in text.splitlines() if not ln.lstrip().startswith(COMMENT_PREFIXES)]

    def tokens(self, path: str, default_label: str) -> List[Tuple[str, str]]:
        """(label, token) for every line that sets the token variable."""
        found = []
        for line in self.lines(path):
            i = line.find(TOKEN_VAR)
            if i < 0:
                continue
            # Keep the rest of the line: a $(cat ...) path may contain spaces.
            token = self.token_from_value(line[i + len(TOKEN_VAR):])
            if token:
                found.append((self.command_name(line) or default_label, token))
        return found

    def config_dirs(self, path: str) -> List[str]:
        """Directories assigned to CLAUDE_CONFIG_DIR, e.g. alias claude-work='CLAUDE_CONFIG_DIR=~/.claude-work claude'."""
        dirs = []
        for line in self.lines(path):
            for m in CONFIG_DIR_RE.finditer(line):
                path = m.group(1) or m.group(2) or m.group(4) or m.group(5).replace("\\ ", " ")
                dirs.append(expand_path(path, self.home))
        return dirs

    @staticmethod
    def command_name(line: str) -> Optional[str]:
        for rx in NAME_RES:
            m = rx.match(line)
            if m:
                return m.group(1)
        return None
