# Setting up the `icloud` skill in OpenClaw

This walks an owner through installing `icloud-linux`, logging in to iCloud
with 2FA, and registering the `icloud` agent skill in an OpenClaw workspace.

The login step is **interactive and must be done by you, the account owner** —
it needs your Apple password and a one-time 2FA code. The agent never logs in;
it only drives the already-authenticated CLI.

## Prerequisites

- Linux host with **Python ≥ 3.11** (the CLI uses stdlib `tomllib` and `zoneinfo`).
- An Apple ID with **modern two-factor authentication (2FA)** enabled. Legacy
  two-step (2SA) accounts are not supported — the CLI will tell you to upgrade
  in your Apple ID settings.
- A trusted Apple device (phone/iPad/Mac) that can display the 6-digit 2FA code.
- An OpenClaw workspace you can add a skill to.

## 1. Install icloud-linux

From a checkout of this repo:

```bash
# from the repository root
pip install .
# or, for an isolated CLI install:
pipx install .
```

Verify the CLI is on your PATH:

```bash
icloud-linux --help
```

Optional but recommended — store your Apple app-specific password in the OS
keyring so future logins do not re-prompt. Enable it once in
`~/.config/icloud-linux/config.toml`:

```toml
apple_id = "you@example.com"
timezone = ""          # empty = use the system-local timezone
keyring = true
```

Leave `timezone` empty to follow the host's local timezone, or set an IANA name
(e.g. `"America/New_York"`). All command output is already in this timezone.

## 2. Log in with 2FA (one time, interactive)

```bash
icloud-linux login
```

The flow:

1. Enter your **Apple ID** email if not already in the config.
2. Enter your **Apple password** (input is hidden; it is never written to disk).
3. Apple pushes a **6-digit 2FA code** to your trusted device — type it in.
4. The session is trusted and cached under
   `~/.local/share/icloud-linux/session/` (or `$XDG_DATA_HOME`). The password is
   not stored unless you enabled the keyring.

Confirm you are authenticated:

```bash
icloud-linux status
```

A healthy session prints an auth-status JSON object. If you instead get
`{"ok": false, "error": {"code": "needs_login", ...}}`, the session is missing
or expired — re-run `icloud-linux login`. (`legacy_2sa` means your account still
uses two-step verification; switch it to 2FA in Apple ID settings first.)

Sanity-check that data flows:

```bash
icloud-linux lists          # your reminder lists
icloud-linux calendars      # your calendars
icloud-linux agenda --range today
```

## 3. (Optional) Enable Notes access

Notes are **read-only and disabled by default**, and the folder allowlist is
**deny-by-default** — an empty allowlist exposes nothing. Notes can contain
secrets, so only enable folders you are comfortable letting the agent read. In
`~/.config/icloud-linux/config.toml`:

```toml
[notes]
enabled = true
allowed_folders = ["Shared with assistant"]
```

Then `icloud-linux notes-list` will surface only those folders.

## 4. Register the skill in your OpenClaw workspace

OpenClaw skills are directories whose entrypoint is `SKILL.md`; the directory
name becomes the invocation command (so this skill is invoked as `/icloud`).

Point your workspace at the `skills/icloud/` directory in this repo. Either:

- **Copy** it into your workspace's skills directory:

  ```bash
  cp -r skills/icloud ~/.config/openclaw/skills/icloud
  ```

  (Use whatever skills path your OpenClaw workspace is configured to load.)

- **Or symlink** it so updates to the repo flow through:

  ```bash
  ln -s "$PWD/skills/icloud" ~/.config/openclaw/skills/icloud
  ```

Reload/restart the workspace so it picks up the new skill. You can now type
`/icloud` to invoke it explicitly, and the agent will also auto-load it when a
request matches its description (calendar, reminders, agenda, or notes).

## 5. Verify end to end

In the workspace, ask something the skill should handle, e.g.:

> What's on my agenda today?

The agent should run `icloud-linux agenda --range today` and report your events
and due/overdue tasks. Then try a write:

> Remind me to call the dentist tomorrow at 9am on my Personal list.

The agent should resolve the list against `icloud-linux lists` and run
`icloud-linux add-reminder --list "Personal" --title "Call the dentist" --due …`.

## Keeping the session alive

Apple sessions expire periodically. When that happens the agent will report
that you need to re-authenticate — just run `icloud-linux login` again. The
agent will never do this for you; it has no access to your password or the
login flow.
