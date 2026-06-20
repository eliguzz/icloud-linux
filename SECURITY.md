# Security policy

## Reporting a vulnerability

Please report security issues privately rather than in a public issue. Use
GitHub's private vulnerability reporting on this repo (the "Report a
vulnerability" button under the Security tab). I'll try to get back to you
within a few days.

## What this tool touches

icloud-linux signs in to your iCloud account through pyicloud, so a few things
are worth knowing:

- Your Apple password is never written to disk. It comes from a prompt
  (getpass), an argument, or the OS keyring if you opt in. Only the trusted
  session token is cached, under `$XDG_DATA_HOME/icloud-linux/session`.
- Use an Apple app-specific password, not your main account password.
- Notes access is off by default and read-only. The folder allowlist denies
  anything not listed, so an empty list exposes nothing. Notes often hold
  secrets, so enable folders only if you're comfortable with that.
- Importing the package does nothing on its own: no network calls and no
  credential reads happen at import time.
- The session, cookies, reminders cache, and any local `config.toml` are
  git-ignored. Keep them out of version control.

## Supported versions

This is pre-1.0 (0.x). Fixes land on the latest release; older 0.x versions
aren't maintained separately.
