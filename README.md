# icloud-linux

[![CI](https://github.com/chesnokpeter/icloud-linux/actions/workflows/ci.yml/badge.svg)](https://github.com/chesnokpeter/icloud-linux/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Read and write your iCloud Calendar and Reminders, and read your Notes, from
Linux.** No Mac required, and no EventKit, AppleScript, or iPhone-in-the-loop
bridge.

`icloud-linux` talks to iCloud / CloudKit directly over the network via
[`pyicloud`](https://github.com/timlaing/pyicloud), and ships three ways to use
it: a **Python library**, a **CLI** (`icloud-linux`), and a **Model Context
Protocol (MCP) server** (`icloud-linux-mcp`) for Claude Desktop / Cursor /
Cline. There is also a pointer for wiring it up as an agent skill.

Most "Apple Calendar/Reminders for agents" tools are macOS-only (they shell out
to EventKit or AppleScript). The Linux-capable ones either cover calendar only
(CalDAV can't reach Reminders, see below), write Reminders through an
email -> iPhone-Shortcut relay, run through a hosted third-party proxy, or ship
as a bare CLI with no agent surface. `icloud-linux` runs on a headless Linux
box, covers Calendar + Reminders + Notes through pyicloud (local, no relay), and
exposes all three of a CLI, an MCP server, and an agent skill.

---

## Where it fits

| Tool | Linux (no Mac) | Reminders R/W | Calendar R/W | Notes | Mechanism | MCP | CLI | Skill |
|---|---|---|---|---|---|---|---|---|
| **icloud-linux** (this) | yes | R / W | R / W | R | pyicloud, local | yes | yes | yes |
| `icloud-cli-tools` | yes | R / W | R / W | R / W | pyicloud, local | no | yes | no |
| **Pear** (pearmcp.com) | yes | R / W | R / W | no | hosted CalDAV/IMAP relay | yes | no | yes |
| `apple-reminders-mcp-cli` | yes | R + W via email->Shortcut | no | no | CloudKit read + Shortcut write | yes | yes | no |
| `icloud-calendar-mcp` (Kotlin) | yes | no | R / W (CalDAV) | no | CalDAV | yes | partial | no |
| `MrGo2/icloud-mcp` | yes | no | R | no (Email/Contacts) | iCloud web | yes | no | no |
| `iteratio/icloud-mcp` | no (Mac) | R | R | no (Mail) | local, macOS Keychain | yes | no | no |
| `FradSer/mcp-server-apple-reminders` | no (Mac) | R / W | R | no | EventKit (Swift) | yes | no | no |
| `Omar-V2/mcp-ical` | no (Mac) | no | R / W | no | AppleScript | yes | no | no |
| **calctl** (agent skill) | no (Mac) | no | R / W | no | icalBuddy + AppleScript | no | yes | yes |
| **icalBuddy** / **icalPal** | no (Mac) | R | R | no | macOS local DB | no | yes | no |
| **ical-guy / ical** | no (Mac) | R / W | R / W | no | EventKit (Swift/Go) | no | yes | no |

The closest tools each miss part of this. **`icloud-cli-tools`** covers the same
data on Linux via pyicloud but ships CLI-only, with no MCP or agent skill.
**Pear** offers an MCP server and an agent skill, but runs through a *hosted*
CalDAV/IMAP relay (not local, not pyicloud) and skips Notes. The many CalDAV
calendar tools can't touch Reminders at all. What `icloud-linux` uniquely
combines: *local & pyicloud-based* × *Reminders read/write* × *Calendar +
Notes* × all three surfaces (CLI, MCP, and an OpenClaw/Agent-Skills skill),
with no hosted relay and no iPhone-Shortcut in the loop.

> **Why pyicloud and not CalDAV?** Apple doesn't expose the Reminders app over
> CalDAV (iCloud serves no VTODO collections), which is why nearly every
> CalDAV-based iCloud tool is calendar-only. Reading and writing Reminders from
> Linux requires iCloud's private API, which is exactly what pyicloud, and
> therefore `icloud-linux`, uses.

---

## Features

- **Calendar** — list calendars; list events in a named range (`today`,
  `tomorrow`, `week`, `month`) or an explicit `[from, to)` window; create
  events; delete events. Client-side date filtering corrects pyicloud's
  over-return (the API returns the whole month with an inclusive end date).
- **Reminders** — list reminder lists; list reminders (filter by list and by
  `incomplete` / `completed` / `all`); create reminders with due date, notes,
  and priority; complete; delete. Reads and writes go through CloudKit. The
  all-lists scan skips completed reminders and asset downloads, and is served
  from a local on-disk cache (TTL 30 min).
- **Agenda** — a combined view of a range's events plus the reminders due in
  that range. Ranges starting today also include tasks overdue from earlier
  days; an all-day task is overdue once its date has passed.
- **Notes (read-only, opt-in)** — list note summaries and read note text,
  gated behind a config flag and a folder allowlist that denies by default.
- **Timezone-aware** — interprets and emits local times using your configured
  IANA timezone, or the system-local zone (via `tzlocal`) by default. Output is
  ISO-8601 throughout.
- **Safe by construction** — importing the package performs no network or
  credential access, and the password is never written to disk.

---

## Install

Requires **Python >= 3.11** (uses stdlib `tomllib` and `zoneinfo`).

```bash
# Clone
git clone https://github.com/chesnokpeter/icloud-linux.git
cd icloud-linux

# Install the CLI + library
pip install .

# With the MCP server extra
pip install ".[mcp]"

# With OS keyring support for the app-specific password
pip install ".[keyring]"
```

This pulls in [`pyicloud`](https://github.com/timlaing/pyicloud) (the
timlaing fork, which is the canonical PyPI `pyicloud` and the one carrying
CloudKit-backed Reminders and Notes). The relevant pin is already declared in
`pyproject.toml`:

```
pyicloud>=2.6.5,<3
```

If you want to lock to the exact fork commit regardless of PyPI ownership:

```bash
pip install "pyicloud @ git+https://github.com/timlaing/pyicloud.git@v2.6.5"
```

> **App-specific password.** Use an Apple
> [app-specific password](https://support.apple.com/en-us/102654), not your
> main password.

---

## Quickstart

```bash
# 1) Log in (prompts for Apple ID if not configured, password, and 2FA code).
#    The session/trust token is cached; the password isn't stored on disk.
icloud-linux login

# 2) See today's agenda (events + reminders due today).
icloud-linux agenda --range today

# 3) Add a reminder due tomorrow at 9am.
icloud-linux add-reminder --list Personal --title "Call the dentist" --due 2026-06-17T09:00:00
```

> The installed console command is `icloud-linux` (declared in
> `pyproject.toml`). Every command prints JSON to stdout; on failure it prints
> `{"ok": false, "error": {"code", "message"}}` and exits 1.

On first login you will be prompted for a 2FA code delivered to your trusted
Apple devices. The session is trusted afterwards, so subsequent commands run
non-interactively until the session expires (about two months; see
[Security](#security)).

---

## CLI reference

Every command prints JSON to stdout (there's no `--format` flag, output is
always JSON). Global options precede the subcommand:

| Global option | Description |
|---|---|
| `--config PATH` | Path to the TOML config (overrides the XDG default). |
| `--tz NAME` | IANA timezone name overriding config for this run (e.g. `America/New_York`). |
| `--version` | Print the version and exit. |

Named ranges accepted by `--range`: `today`, `tomorrow`, `week`, `month`.
Dates/times are ISO-8601 (e.g. `2026-06-17` or `2026-06-17T09:00:00`); a naive
value is interpreted in the configured timezone.

### Auth

| Command | Description |
|---|---|
| `icloud-linux login [--apple-id EMAIL] [--keyring]` | Interactive login with 2FA; persists the session (not the password). `--keyring` offers to store the app-specific password in the OS keyring. |
| `icloud-linux status` | Probe auth status without prompting (`authenticated`, `trusted_session`, `requires_2fa`, `requires_2sa`). |
| `icloud-linux logout [--all-sessions]` | Log out; `--all-sessions` revokes every session. |

### Calendar

| Command | Description |
|---|---|
| `icloud-linux calendars` | List calendars as `{title, guid}` (use a `title` as `--calendar` for `add-event`). |
| `icloud-linux events [--range R] [--from ISO] [--to ISO]` | List events in a named range or an explicit half-open `[from, to)` window. |
| `icloud-linux add-event --calendar NAME --title T --start ISO [--end ISO] [--location L]` | Create an event (end defaults to start + 1h; calendar resolved by title). |
| `icloud-linux delete-event --guid G [--range R] [--from ISO] [--to ISO]` | Delete an event located within a window (default window: now-7d..now+60d). |

### Reminders

| Command | Description |
|---|---|
| `icloud-linux lists` | List reminder lists as `{title, id}`. |
| `icloud-linux reminders [--list NAME] [--status incomplete\|completed\|all] [--limit N] [--refresh]` | List reminders. The all-lists scan is cached; `--refresh` bypasses the cache. |
| `icloud-linux add-reminder --list NAME --title T [--due ISO] [--notes S] [--priority {0,1,5,9}] [--flagged] [--all-day] [--parent ID] [--alarm]` | Create a reminder (priority: 0 none, 1 high "!!!", 5 medium "!!", 9 low "!"). `--parent` makes it a subtask; `--alarm` adds a date alert at the due time. |
| `icloud-linux get-reminder --id ID` | Full detail on one reminder: tags, recurrence rules, alarms, attachments, subtasks. |
| `icloud-linux update-reminder --id ID [--title T] [--notes S] [--due ISO\|none] [--priority {0,1,5,9}] [--flagged\|--no-flagged] [--all-day\|--no-all-day] [--completed\|--no-completed]` | Patch fields on a reminder; omitted fields are left alone, `--due none` clears the due date. |
| `icloud-linux complete-reminder --id ID` | Mark a reminder complete. |
| `icloud-linux delete-reminder --id ID` | Delete (soft-delete) a reminder. |
| `icloud-linux subtasks --id ID` | List a reminder's direct subtasks. |
| `icloud-linux add-recurrence --id ID --frequency daily\|weekly\|monthly\|yearly\|hourly [--interval N] [--count N] [--days-of-week mon,wed,fri] [--days-of-month 1,15]` | Attach a recurrence rule. `--days-of-week` takes names or one-based ints (1 Sun … 7 Sat). |
| `icloud-linux remove-recurrence --id ID --rule RULE_ID` | Detach and delete a recurrence rule. |
| `icloud-linux add-tag --id ID --name NAME` | Attach a hashtag to a reminder. |
| `icloud-linux remove-tag --id ID --name NAME` | Remove a hashtag (by name or id). |

### Agenda

| Command | Description |
|---|---|
| `icloud-linux agenda [--range today\|tomorrow\|week\|month]` | Combined events + due reminders for the range (default `today`). Each due task carries an `overdue` flag (all-day tasks are overdue once their date has passed; ranges starting today include earlier-day overdue tasks). |

### Notes (read-only, opt-in)

| Command | Description |
|---|---|
| `icloud-linux notes-list [--folder NAME] [--limit N]` | List note summaries from allowed folders only. |
| `icloud-linux notes-get --id ID` | Read a note's text (allowlist-enforced; locked notes return no text). |

### Contacts (read-only, opt-in)

| Command | Description |
|---|---|
| `icloud-linux contacts [--search S] [--limit N] [--sort modified\|name]` | List contacts, most-recently-modified first by default. `--search` matches name or company. |
| `icloud-linux get-contact --id X` | Fetch one contact by contactId, exact name, or company name. |
| `icloud-linux me-card` | The user's own contact card. |

Contacts are off by default like Notes; enable with `[contacts].enabled = true`
in the config. Business contacts are findable by company name.

> **Note on date input.** Due dates and event times are ISO-8601. A naive
> datetime is interpreted in your configured timezone for output, but be aware
> that pyicloud itself treats a naive reminder `due` as **UTC** when writing to
> CloudKit; a naive/midnight value is treated as an all-day due date. Pass an
> explicit offset (e.g. `2026-06-17T09:00:00+02:00`) when the exact hour
> matters.

> **Note on the command name.** `pip install` exposes the command as
> `icloud-linux` (the console script in `pyproject.toml`). The agent skill in
> `skills/icloud/` drives that same `icloud-linux` command.

---

## Library API

The package is also a small, JSON-friendly library. Every facade function takes
a `Session` first and returns plain dicts/lists (ISO strings rather than raw
datetimes), raising `ICloudLinuxError` subclasses instead of printing.

```python
from icloud_linux import (
    login, connect, load_config,
    list_events, add_event, get_agenda,
    get_reminders, add_reminder, complete_reminder,
    notes_list,
)

# Interactive first run (prompts for 2FA):
session = login("you@example.com")

# ...or non-interactive from a saved session:
session = connect(load_config())

print(get_agenda(session, range_name="today"))

add_reminder(
    session,
    list_name="Personal",
    title="Buy milk",
    due="2026-06-17T18:00:00",
    priority=5,
)

print(list_events(session, range_name="week"))
```

All facade write/query functions take `session` positionally and the rest as
keyword arguments (e.g. `add_event(session, calendar=..., title=..., start=...)`,
`complete_reminder(session, reminder_id=...)`, `notes_get(session, note_id=...)`).

See `icloud_linux/__init__.py` for the full public surface (auth, calendar,
reminders, notes, config, and the error taxonomy `to_error_dict`).

---

## MCP server

The package exposes an MCP server entry point, `icloud-linux-mcp`, built on the
official `mcp` SDK (FastMCP). Install the extra first:

```bash
pip install ".[mcp]"
```

The server speaks JSON-RPC over **stdio** and keeps stdout clean (logging goes
to stderr), per the MCP stdio contract.

### Claude Desktop / Cursor / Cline config

Add an entry to the client's `mcpServers` block. For a local checkout:

```json
{
  "mcpServers": {
    "icloud-linux": {
      "command": "uv",
      "args": ["--directory", "/ABSOLUTE/PATH/TO/icloud-linux", "run", "icloud-linux-mcp"]
    }
  }
}
```

Or, if installed into a Python environment on PATH:

```json
{
  "mcpServers": {
    "icloud-linux": {
      "command": "icloud-linux-mcp"
    }
  }
}
```

Config file locations: Claude Desktop uses
`~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or
`%AppData%\Claude\claude_desktop_config.json` (Windows). Claude Desktop is not
yet available on Linux, so on a Linux host drive the server through the CLI/skill
or another MCP client (Cursor / Cline). If `uv` is not on the host's PATH, use
the absolute path from `which uv`.

> **Secrets in MCP config.** Do not hardcode your Apple password in the config.
> Either enable `keyring = true` in the config file or run `icloud-linux login`
> once so the trusted session is cached under
> `~/.local/share/icloud-linux/session`; the MCP server reuses that session.

### Docker / HTTP server

For a headless host, run the MCP server in its own container over HTTP
(streamable transport) instead of stdio. The image is built from the
`Dockerfile`; `docker-compose.yml` wires up the volumes, ports and env.

**Setup.** Copy the env template and fill it in:

```bash
cp .env.example .env
# edit .env: PUID/PGID (your host user), TZ, and a token of >= 32 chars:
#   python -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose up -d --build
```

Ports are bound to `127.0.0.1:8765` and `172.17.0.1:8765` only — never
`0.0.0.0` — so the server is reachable from the host and the Docker bridge but
not the LAN. The server refuses to start without a token of at least 32
characters, and every request without the correct `Authorization: Bearer
<Token>` header gets `401`.

**Login.** The container keeps its iCloud session in the `./data` volume
(mounted at `/data`), so log in once from inside the container:

```bash
docker compose exec icloud-mcp icloud-linux login
```

The session is cached under `/data`, survives restarts, and is reused by the
HTTP server. Keep `./data` private — it holds your session.

**Updating.** After pulling new code, rebuild and recreate; the `./data`
volume persists the session across updates:

```bash
docker compose build && docker compose up -d
```

**Connecting an MCP client.** Point a streamable-HTTP MCP client at
`http://127.0.0.1:8765/mcp` with the bearer token:

```json
{
  "mcpServers": {
    "icloud-linux": {
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer YOUR_TOKEN" }
    }
  }
}
```

The `Host` header is validated against `127.0.0.1:8765`, `localhost:8765` and
`172.17.0.1:8765`; any other host is rejected with `421`.

---

## Agent skill (OpenClaw / Agent Skills standard)

This repo ships a ready-to-use `/icloud` agent skill at
[`skills/icloud/SKILL.md`](skills/icloud/SKILL.md). It drives the CLI (the same
pattern as the macOS-only `calctl` skill, ported to Linux). The skill resolves
list/calendar names against the live lists, treats Notes as read-only, confirms
before deletes, and never touches login/credentials itself.

The directory name (`icloud`) becomes the invocation command. Register it by
copying or symlinking `skills/icloud/` into your agent's skills folder:

```bash
cp -r skills/icloud ~/.config/openclaw/skills/icloud
# or, to track repo updates:
ln -s "$PWD/skills/icloud" ~/.config/openclaw/skills/icloud
```

Full owner-facing setup (install, interactive 2FA login, enabling Notes,
registering the skill, end-to-end verification) is in
[`examples/openclaw-setup.md`](examples/openclaw-setup.md). See also the
[Agent Skills standard](https://agentskills.io) and the Claude Code
[skills docs](https://code.claude.com/docs/en/skills) for the `SKILL.md`
frontmatter reference.

---

## Optional add-on: iPhone iMessage bridge

The core tool needs no iPhone in the loop, and that is still true. The one
exception is an optional example in
[`examples/imessage-bridge/`](examples/imessage-bridge/README.md): an iPhone
Shortcut ships recent iMessages (received and sent) over restricted SSH to a
Linux server, where they are cleaned and fed to your agent, which proposes
calendar events, reminders and notes for you to approve. No Mac required; see
the example README for the Shortcut, server and scheduler setup, the design
rationale, and the limitations.

---

## Configuration

Config is a TOML file at `$XDG_CONFIG_HOME/icloud-linux/config.toml`
(falls back to `~/.config/icloud-linux/config.toml`; override with
`ICLOUD_LINUX_CONFIG`). A copy of `examples/config.example.toml`:

```toml
apple_id = "you@example.com"
timezone = ""          # empty = system-local (via tzlocal)
keyring  = false       # read app-specific password from the OS keyring

[notes]
enabled = false        # Notes are read-only and off by default
allowed_folders = []   # deny by default; empty means nothing is readable
```

- **Session/cache locations.** The session/cookie files live under
  `$XDG_DATA_HOME/icloud-linux/session` (or
  `~/.local/share/icloud-linux/session`). The reminders cache lives under
  `$XDG_CACHE_HOME/icloud-linux/reminders.json`.
- The password is never written to the config file or anywhere on disk.

---

## Security

- **Notes read access is opt-in and can leak secrets.** People keep things like
  passwords and recovery keys in Notes. Notes are disabled by default, and the
  folder allowlist denies by default: an empty `allowed_folders` exposes
  nothing even when `enabled = true`. Enable specific folders only, and only if
  you accept the risk. There is no Notes write path.
- **Don't commit your session or credentials.** The `.gitignore` excludes the
  session/cookie directory, `*.cookiejar`, `*.session`, `.creds`, the reminders
  cache, `.env`, and any local `config.toml`. Don't override these.
- **The password is never persisted.** It's supplied via getpass at login or
  read from the OS keyring if you opt in; it isn't stored in config or session
  files. Use an Apple app-specific password, not your main password.
- **Sessions expire.** A trusted session lasts roughly two months. When it
  expires, commands raise a "needs login" error, so just run `icloud-linux login`
  again to re-establish trust.
- **Importing the package is side-effect-free.** No network calls and no
  credential reads happen at import time.

---

## Credits & prior art

- **[`pyicloud`](https://github.com/timlaing/pyicloud)** (timlaing fork; building
  on [`picklepete/pyicloud`](https://github.com/picklepete/pyicloud) and
  [`coddingtonbear/pyicloud`](https://github.com/coddingtonbear/pyicloud)) — the
  iCloud / CloudKit client this is built on. Primary dependency.
- **[`ahares/pyicloudreminders`](https://github.com/ahares/pyicloudreminders)** —
  a Reminders-focused pyicloud fork; prior art for the Reminders path.
- **[`jkan67-de/apple-reminders-mcp-cli`](https://github.com/jkan67-de/apple-reminders-mcp-cli)**
  — the closest design predecessor (Linux + CloudKit reads + MCP + CLI); credit
  to its CloudKit-read approach, contrasted with its email/Shortcut write bridge.
- **[`alan13367/icloud-cli-tools`](https://github.com/alan13367/icloud-cli-tools)**
  — a contemporary Linux CLI over pyicloud covering Calendar, Reminders, and
  Notes; the closest tool on the data layer (CLI-only, no MCP or agent skill).
- **[Pear](https://pearmcp.com)** — a hosted iCloud MCP server + agent skill for
  Calendar/Reminders/Contacts/Mail; the closest on the agent-surface layer
  (hosted CalDAV/IMAP relay, no Notes, not local).
- **OpenClaw `calctl` skill** — the `SKILL.md` pattern this skill is modeled on,
  ported from macOS to Linux.
- **[icalBuddy](https://hasseg.org/icalBuddy/)** and
  **[`ajrosen/icalPal`](https://github.com/ajrosen/icalPal)** — the originals
  that defined the CLI output conventions.
- The macOS-native MCP servers
  ([`FradSer/mcp-server-apple-reminders`](https://github.com/FradSer/mcp-server-apple-reminders),
  [`Omar-V2/mcp-ical`](https://github.com/Omar-V2/mcp-ical),
  [`iteratio/icloud-mcp`](https://github.com/iteratio/icloud-mcp)) and
  `icalpal-mcp` — the macOS landscape this complements rather than replaces.

---

## License

[MIT](LICENSE) (c) 2026 Petr Chesnokov.
