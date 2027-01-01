# AI Usage

See the usage limits of your AI coding agents at a glance: Claude Code, OpenAI Codex and Google
Antigravity. In the macOS menu bar, the GNOME top bar, or the Windows / Linux system tray.

```
C 87/88/94  Cx 78/73  Ag 0/0
```

Each group is one account:

- `C`, `T`, ... (a letter per account): Claude Code. The numbers are the 5-hour limit % / weekly
  limit % / Fable weekly limit %.
- `Cx`: OpenAI Codex. 5-hour limit % / weekly limit %. The menu also shows the plan and the email.
- `Ag`: Google Antigravity (`agy`). The weekly limit % of each model group.

The numbers use the normal system text color by default at every level. Click it to see account names and how long until each limit resets,
with the weekday and local time when that is more than a day away.
A limit that is on course to run out before its reset gets a "will run out before the reset"
warning. The menu is in Vietnamese by default; click "Switch to English" to change it.

## Install

Download the file for your system from [Releases](../../releases/latest).

| System | File | Shows up in |
|---|---|---|
| macOS | `AI-Usage.dmg` | the menu bar (via [SwiftBar](https://github.com/swiftbar/SwiftBar)) |
| Windows 10/11 | `AI-Usage-Windows.zip` | the system tray (icon with the highest %, hover for all accounts) |
| Linux, GNOME | `ai-usage-install-linux.sh` | the top bar (via [Argos](https://github.com/p-e-w/argos)) |
| Linux, KDE / XFCE / Cinnamon / others | `ai-usage-install-linux.sh` | the system tray (AppIndicator) |

The installers ask for a language first (Vietnamese or English).

**macOS:** open the dmg and double-click **`Cài đặt AI Usage.command`**, then follow the steps
in the Terminal window. If macOS blocks the file, go to **System Settings > Privacy & Security >
Open Anyway**, or run `bash "/Volumes/AI Usage/Cài đặt AI Usage.command"`.

**Windows:** extract the zip, then double-click **`Cài đặt AI Usage.cmd`**. It installs Python
for your user if needed (winget or python.org), puts the tray app in
`%LOCALAPPDATA%\claude-usage` and starts it at login. Windows may hide new tray icons in the
overflow area (the `^` arrow): drag the icon onto the taskbar to keep it visible.

**Linux:** run `bash ai-usage-install-linux.sh` (add `--tray` or `--argos` to pick the mode).
On GNOME it installs the Argos extension if missing; on Wayland log out and back in once. In tray
mode it needs PyGObject and libayatana-appindicator and tells you the package command for your
distribution.

## Good to know

- **Claude Code** works with browser logins (`claude`) and `claude setup-token` tokens. Accounts
  are found automatically: the macOS keychain, `~/.claude/.credentials.json` (and other
  `CLAUDE_CONFIG_DIR` folders), `CLAUDE_CODE_OAUTH_TOKEN` in shell files, PowerShell profiles,
  scripts in `~/bin`, and the environment.
- **Codex** needs the `codex` CLI installed and logged in with ChatGPT (`codex login`). Limits are
  read through the official `codex app-server`, for `~/.codex` (or `CODEX_HOME`) and every
  `~/.codex-*` folder, one account each.
- **Antigravity** needs the `agy` CLI installed and logged in. Limits are read with the official
  read-only `agy -p /usage --output-format json`.
- When the Claude or Codex status page reports trouble with what these tools use (the API, Claude
  Code, the Codex CLI), a line under the provider's name says so, e.g. "Service status: partial
  outage"; click it to open the page. It is checked every 5 minutes and on "Refresh now", without
  any account data.
- Cost: a Codex or Antigravity check spends no quota. A Claude check is a tiny 1-token request per
  account.
- Refreshes every 3 minutes (or click "Làm mới ngay" / "Refresh now"). All accounts are read at the
  same time, so 10 accounts refresh as fast as one.
- Notifications: you get a desktop notification when a limit is on pace to run out before its
  reset ("at this pace it runs out in 3h, resets in 2d"), when it reaches 90% and again at 100%,
  each once per limit period. After such a limit resets, one more says it is available again.
  Turn them off with `notify = off`.
- Claude Code status line: `--statusline` prints the bar numbers as one line (`C 87/88/94  Cx 78/73`)
  and `--json` prints every account's limits. Both read only what the menu last saved, however
  old, and never check an account themselves, so they spend no quota and take well under a second.
  Claude Code itself sends the 5-hour and weekly numbers of its session to the status line after
  every answer; when they are newer than the saved ones, that account shows them.
  Add to `~/.claude/settings.json` (on Linux the file is `~/.config/argos/claude-usage.1m.py` or
  `~/.local/share/claude-usage/claude-usage.py`; on Windows it is
  `~/AppData/Local/claude-usage/claude-usage.py`, run with the `python.exe` next to the
  `pythonw.exe` of the tray's Startup shortcut, in forward slashes):

  ```json
  {
    "statusLine": {
      "type": "command",
      "command": "/usr/bin/python3 ~/.config/swiftbar/claude-usage.1m.py --statusline",
      "refreshInterval": 60
    }
  }
  ```

  With several Claude accounts, `--statusline --session` shows only the account that Claude Code
  session uses, plus when its most used limit resets (`W 42/20  5-hour: 42%  (resets in 1h)`).
  When a limit is on course to run out before its reset, the line shows that one instead, with
  the warning (`At this pace it runs out in ~28m, before the reset`).
  The account is found from the session's `CLAUDE_CODE_OAUTH_TOKEN`, else its
  `CLAUDE_CONFIG_DIR`: the credentials file in that folder, or on macOS the keychain item Claude
  Code names after it (`Claude Code-credentials-` plus the first 8 hex digits of the SHA-256 of
  the value as set; no suffix without `CLAUDE_CONFIG_DIR`). When nothing matches it prints the
  whole line.
- With two or more Claude accounts, a gray line under them names the one with the most room left:
  the lowest tightest limit at the current pace, leaving out used-up accounts, Codex and
  Antigravity. `--best` prints that account's config folder from the cache, and exits 1 when
  that account is a token, which has no folder. On macOS the default login (`~/.claude`)
  belongs to plain `claude` only: setting `CLAUDE_CONFIG_DIR`, even to `~/.claude`, makes
  Claude Code look for another keychain item. So start it like this:

  ```sh
  d="$(/usr/bin/python3 ~/.config/swiftbar/claude-usage.1m.py --best)" &&
    if [ "$d" = "$HOME/.claude" ]; then claude; else CLAUDE_CONFIG_DIR="$d" claude; fi
  ```

- History: every check of an account appends its numbers to
  `~/.cache/claude-usage/history.jsonl` (about 15 days are kept). Once it holds at least 3
  readings over the last 60-90 minutes, the "runs out" warning, its notification and the
  most-room suggestion use that recent rate for the next 5 hours and the limit's average after
  that, so a burst that has stopped stops warning and one that just started warns at once.
  `--history` prints it as CSV (`time,account,key,kind,name,pct,reset`). `--report` prints a
  plain-text table per account and limit: the peak, the average, the hours spent at or above
  100% and the hours that were measured at all over the last 7 days, next to the 7 days before.
  Each reading counts for the time up to the next one, at most 15 minutes, so a sleeping Mac is
  not counted as time at the limit but as time not measured. Under each account the menu sums up
  the last 7 days the same way, renewed once an hour, once at least an hour was measured. After
  another account logs in to the same folder, only the readings of the new one count.
- On Linux and Windows a Claude browser login can expire while `claude` is not running; the menu
  then says so, and opening `claude` once renews it.
- Too many accounts in the bar? Untick "Hiện trên thanh menu" / "Show in the menu bar" under an
  account to leave it out of the bar; it stays in the menu, so you can tick it again. Click
  "Thu gọn" / "Collapse to an icon" to show only an icon (tinted green, yellow or orange),
  and "Mở rộng" / "Expand" at the top of the menu to bring the numbers back. On Windows the tray
  is always an icon, so there is no collapse item there.
- To get colored numbers back, tick "Tô màu số liệu theo mức" / "Color the numbers by level" in
  the menu (SwiftBar and Argos) or set `colors = on` in the config file. Icons always keep their
  level color.
- New version available? The menu checks GitHub every hour and then shows "Cập nhật ngay" /
  "Update now". One click updates it. Click "Kiểm tra cập nhật" / "Check for updates" to check
  at once instead of waiting.
- Settings go in `~/.config/claude-usage.conf` (Windows: `%USERPROFILE%\.config\claude-usage.conf`),
  one per line:

  ```
  work = ~/tokens/work.txt      # add a Claude token the scan cannot find
  keychain = off                # hide Claude browser logins
  language = en                 # English menu (default: vi)
  hide = c-m, c-nsc             # accounts (by name) left out of the bar
  compact = on                  # only an icon in the bar
  colors = on                   # color the numbers by level too (default: icons only)
  notify = off                  # no notifications (run-out pace, the crit % and 100%)
  warn = 70                     # warning from this % (default 70)
  crit = 90                     # critical and a notification from this % (default 90)
  codex = off                   # hide Codex accounts
  agy = off                     # hide Antigravity
  ```

- A limit that has reset is checked again within a minute instead of waiting for the next
  3-minute check. Until a check succeeds it shows `?`, never the old number.
- After a failed Codex or Antigravity check the menu keeps the last numbers and the error, and
  tries again after 3 minutes or on "Refresh now", because starting those tools takes seconds.
- Shows `?`: click it to see the error, or check `~/.cache/claude-usage/last-run.log`.
- The file, folder and shortcut names that still say `claude-usage` (the plugin file, the config,
  the cache, the Windows Startup shortcut) are kept from the old name so existing installs update
  in place.

## Uninstall

- macOS: delete `~/.config/swiftbar/claude-usage.1m.py` (and SwiftBar if you don't need it).
- Windows: delete the "Claude Code usage" shortcut in the Startup folder (`shell:startup`) and the
  `%LOCALAPPDATA%\claude-usage` folder.
- Linux: delete `~/.config/argos/claude-usage.1m.py` (Argos), or run `pkill -f "claude-usage.py --tray"` and delete `~/.local/share/claude-usage` and
  `~/.config/autostart/claude-usage.desktop`.

## Development

The code lives in `src/claude_usage/` (Python 3.9, standard library only):

| Module | Responsibility |
|---|---|
| `domain.py` | core types: provider-neutral usage windows, `Account`, `AccountSource`, `Clock` |
| `sources.py`, `scan.py` | finding accounts: keychain, credentials files, shell/PowerShell files, env, conf |
| `usage.py` | reading Claude limits from the API, caching, profile email |
| `codex.py` | Codex accounts (`~/.codex`, `CODEX_HOME`, `~/.codex-*`) and the `codex app-server` reader |
| `antigravity.py` | the `agy` account and the `agy -p /usage` reader |
| `pace.py` | pace and run-out projection ("will run out before the reset"), most-room ranking |
| `history.py` | the local probe history (`history.jsonl`) behind the recent rate and `--history` |
| `report.py` | the last 7 days from that history: `--report` and the menu's line per account |
| `status.py` | trouble reported by the Claude and OpenAI status pages |
| `notify.py` | notifications: on pace to run out, 90%, 100%, available again |
| `updater.py` | release check and self-update |
| `view.py`, `i18n.py` | the menu model and its Vietnamese / English text |
| `xbar.py`, `tray.py`, `tray_win32.py`, `tray_gtk.py` | frontends: SwiftBar/Argos text, tray icons |
| `app.py`, `platform_setup.py`, `cli.py` | use cases, per-OS wiring, entry point |

`./build.sh` flattens it into the single file `plugin/claude-usage.1m.py` (what every OS runs and
what older versions download when they self-update) and builds the installers into `dist/`.
Tests: `bash tests/run.sh` (needs Docker for the Linux part). MIT license.
