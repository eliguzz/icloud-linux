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
- Contacts are off by default and read-only, gated the same way as Notes
  (`[contacts].enabled = true`). The contacts list is cached in memory only,
  never written to disk.
- The HTTP MCP server (`serve_http.py`) adds its own protections: a bearer
  token of at least 32 characters (`MCP_GATEWAY_TOKEN`), a Host allowlist
  (`MCP_ALLOWED_HOSTS`), and it is meant to be bound to loopback or the Docker
  bridge rather than exposed directly. `GET`/`HEAD /health` is the only
  unauthenticated endpoint and returns just `{"status": "ok"}` — no Apple ID,
  session state, or secrets.
- In Docker, keep the `./data` directory (session and config) private: it
  holds your trusted session token.
- Importing the package does nothing on its own: no network calls and no
  credential reads happen at import time.
- The session, cookies, reminders cache, and any local `config.toml` are
  git-ignored. Keep them out of version control.

## Supported versions

This is pre-1.0 (0.x). Fixes land on the latest release; older 0.x versions
aren't maintained separately.
