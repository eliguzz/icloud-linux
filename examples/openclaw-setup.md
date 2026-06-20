# Setting up the icloud skill in OpenClaw

How to install `icloud-linux`, log in to iCloud with 2FA, and register the
`icloud` skill in an OpenClaw workspace.

Login is interactive and you have to do it yourself, since it needs your Apple
password and a 2FA code. The agent never logs in; it just drives the CLI once
it's authenticated.

## Prerequisites

- A Linux host with Python 3.11 or newer (the CLI uses stdlib `tomllib` and `zoneinfo`).
- An Apple ID with two-factor auth (2FA). Old two-step (2SA) accounts won't
  work; the CLI will tell you to upgrade in your Apple ID settings.
- A trusted Apple device (phone/iPad/Mac) to read the 6-digit code from.
- An OpenClaw workspace you can add a skill to.

## 1. Install icloud-linux

From a checkout of this repo:

```bash
pip install .       # or: pipx install .  for an isolated CLI
```

Check it's on your PATH:

```bash
icloud-linux --help
```

Optional: store your Apple app-specific password in the OS keyring so you don't
get re-prompted. Turn it on once in `~/.config/icloud-linux/config.toml`:

```toml
apple_id = "you@example.com"
timezone = ""          # empty = system timezone
keyring = true
```

Leave `timezone` empty to follow the host's timezone, or set an IANA name like
`"America/New_York"`. All output is already in this timezone.

## 2. Log in with 2FA (once)

```bash
icloud-linux login
```

What happens:

1. Enter your Apple ID email, if it's not already in the config.
2. Enter your Apple password (hidden, never written to disk).
3. Apple sends a 6-digit code to your trusted device; type it in.
4. The session is cached under `~/.local/share/icloud-linux/session/` (or
   `$XDG_DATA_HOME`). The password isn't stored unless you enabled the keyring.

Check you're in:

```bash
icloud-linux status
```

A good session prints an auth-status JSON object. If you get
`{"ok": false, "error": {"code": "needs_login", ...}}`, the session is missing
or expired, so run `icloud-linux login` again. (`legacy_2sa` means the account
is still on two-step verification; switch it to 2FA in Apple ID settings first.)

Quick check that data flows:

```bash
icloud-linux lists
icloud-linux calendars
icloud-linux agenda --range today
```

## 3. (Optional) Turn on Notes

Notes are read-only and off by default, and the folder allowlist is
deny-by-default, so an empty allowlist exposes nothing. Notes often hold
secrets, so only open folders you're fine with the agent reading. In
`~/.config/icloud-linux/config.toml`:

```toml
[notes]
enabled = true
allowed_folders = ["Shared with assistant"]
```

Now `icloud-linux notes-list` shows only those folders.

## 4. Register the skill

OpenClaw skills are directories with a `SKILL.md` entrypoint; the directory name
becomes the command (so this one is `/icloud`).

Point your workspace at `skills/icloud/`. Either copy it in:

```bash
cp -r skills/icloud ~/.config/openclaw/skills/icloud
```

or symlink it so repo updates flow through:

```bash
ln -s "$PWD/skills/icloud" ~/.config/openclaw/skills/icloud
```

(Use whatever skills path your workspace loads from.) Reload the workspace so it
picks up the skill. You can now type `/icloud`, and the agent will also auto-load
it when a request matches the description (calendar, reminders, agenda, notes).

## 5. Check it end to end

In the workspace, ask something the skill should handle:

> What's on my agenda today?

The agent should run `icloud-linux agenda --range today` and report your events
and due/overdue tasks. Then try a write:

> Remind me to call the dentist tomorrow at 9am on my Personal list.

It should resolve the list against `icloud-linux lists` and run
`icloud-linux add-reminder --list "Personal" --title "Call the dentist" --due …`.

## Keeping the session alive

Apple sessions expire every so often. When that happens the agent will tell you
to re-authenticate; just run `icloud-linux login` again. It won't do this for
you, since it has no access to your password or the login flow.
