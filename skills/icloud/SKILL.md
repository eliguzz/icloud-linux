---
name: icloud
description: Read and write the user's iCloud Calendar and Reminders, read their Apple Notes, and show a combined daily agenda — from Linux, by driving the `icloud-linux` CLI (pyicloud/CloudKit, no Mac required). Use when the user asks about their schedule, asks to list/add/complete/reschedule reminders or calendar events, asks what is due or overdue, asks for "my agenda" or "what's on today", or asks to read a note.
when_to_use: "what's on my calendar", "what's my agenda today", "remind me to…", "add a reminder", "what reminders do I have", "mark that reminder done", "schedule a meeting", "delete that event", "is anything overdue", "read my note about…"
allowed-tools: Bash
argument-hint: "[agenda|reminders|events|notes] [args]"
---

# icloud — Apple Calendar + Reminders + Notes on Linux

Drives the installed `icloud-linux` CLI, which talks to iCloud/CloudKit over the
network via pyicloud. No Mac, no EventKit, no AppleScript. Every command prints
JSON to stdout; on failure it prints `{"ok": false, "error": {"code", "message"}}`.

If `icloud-linux` is not installed or `icloud-linux status` reports it is not
logged in, see `examples/openclaw-setup.md` for setup — do not attempt to
authenticate yourself.

## Hard rules — read before acting

- **NEVER write custom pyicloud / CloudKit / CalDAV code.** Never import
  `pyicloud`, never craft HTTP requests, never read or edit the session,
  cookies, keyring, or config files. The CLI is the ONLY allowed surface. If a
  command you need does not exist, say so — do not work around it.
- **NEVER touch login, sessions, or credentials.** Do not run
  `icloud-linux login` yourself, do not read `~/.config/icloud-linux/` or the
  session/cookie directory, do not prompt for the Apple password.
  Authentication is the owner's job (interactive, with 2FA).
- **Answer ONLY the range the user asked about.** If they ask about today,
  report today; do not volunteer tomorrow or this week. If they ask about one
  reminders list, do not scan all lists. Pick the narrowest `--range`/`--list`
  that satisfies the request.
- **Show overdue tasks — never hide them.** `agenda` marks past-due timed tasks
  with `"overdue": true`. Surface them prominently; do not silently drop or
  filter them out. (All-day tasks are never marked overdue by design.)
- **Times are ALREADY in the configured timezone — do NOT re-convert.**
  `due_local`, `start`, `end`, and `now` in the output are local wall-clock
  ISO-8601 strings. Report `due_time` / `due_local` as-is. Never apply a UTC or
  any other offset. (The raw `due_iso` is the unconverted source value — ignore
  it for display.)
- **Confirm before deleting.** Always read back the exact title (and date/list)
  of the item to the user and get a clear yes before running `delete-event` or
  `delete-reminder`. Completing (`complete-reminder`) is reversible-ish and does
  not need the same gate, but still name the item you are completing.
- **On an auth error, tell the OWNER to re-run login.** If any command returns
  `error.code` of `needs_login`, `auth`, or `legacy_2sa`, stop and tell the
  user the session has expired and they must run `icloud-linux login` themselves
  (it requires their Apple password + a 2FA code). Do not retry in a loop.
- **Resolve names against the live lists.** Calendar and reminder-list names
  must match exactly. Fetch the current lists first (below) and map the user's
  phrasing to a real name; if it is ambiguous, ask which one.

## Discover the live lists first

Before adding to or filtering by a list/calendar, fetch the real names:

```bash
# Reminder lists -> [{"title","id"}]
icloud-linux lists
# Calendars -> [{"title","guid"}]
icloud-linux calendars
```

## Commands

Named ranges accepted by `--range`: `today`, `tomorrow`, `week`, `month`.
Dates/times are ISO-8601 (e.g. `2026-06-17` or `2026-06-17T09:00:00`); a naive
value is interpreted in the configured timezone.

### Auth (read-only checks only)

```bash
# Is there a valid session? Use this to decide whether to proceed.
icloud-linux status
```
When to use: at the start, or after any auth error, to confirm whether the
owner needs to log in. Never run `login`/`logout` on the user's behalf.

### Agenda — the default "what's going on" view

```bash
# Combined events + due/overdue tasks for a named range (default: today)
icloud-linux agenda --range today
icloud-linux agenda --range week
```
When to use: open-ended questions like "what's on today", "what's my day look
like", "anything due this week". Returns `events`, `tasks_due` (each with an
`overdue` flag), and counts. Prefer this over separate events/reminders calls
when the user wants an overview. Tasks come from the reminders cache — if it
looks stale, refresh it once with `icloud-linux reminders --refresh`.

### Reminders

```bash
# Incomplete reminders across all lists (cached; default status=incomplete)
icloud-linux reminders
# One specific list
icloud-linux reminders --list "Personal"
# Include completed / show everything / cap the count
icloud-linux reminders --list "Work" --status completed
icloud-linux reminders --status all --limit 20
# Force a fresh all-lists scan (bypass the cache)
icloud-linux reminders --refresh

# Create a reminder (CloudKit write). --due, --notes, --priority are optional.
icloud-linux add-reminder --list "Personal" --title "Call the dentist" --due 2026-06-17T09:00:00
icloud-linux add-reminder --list "Personal" --title "Renew passport" --priority 5 --notes "form DS-82"

# Complete a reminder by id (get the id from `icloud-linux reminders`)
icloud-linux complete-reminder --id <reminder_id>

# Delete a reminder by id (CONFIRM with the user first)
icloud-linux delete-reminder --id <reminder_id>
```
When to use:
- `reminders` — "what do I need to do", "what's on my Work list". Omit `--list`
  only when the user truly wants everything; otherwise scope it.
- `add-reminder` — "remind me to…". Resolve `--list` against `icloud-linux lists`.
  `--priority` must be one of `0`, `1`, `5`, `9` (0 = none, 9 = high).
- `complete-reminder` — "mark X done", "I finished X".
- `delete-reminder` — "remove/delete reminder X" (confirm first; deletion is
  not the same as completion).

### Calendar

```bash
# Events in a named range (default ~ next 7 days if none given)
icloud-linux events --range today
# Events in an explicit half-open [from, to) window
icloud-linux events --from 2026-06-16 --to 2026-06-22

# Create an event. --end defaults to start + 1h; --location is optional.
icloud-linux add-event --calendar "Work" --title "Team sync" --start 2026-06-17T10:00:00 --end 2026-06-17T11:00:00
icloud-linux add-event --calendar "Personal" --title "Dentist" --start 2026-06-18T15:00:00 --location "Main St clinic"

# Delete an event by guid (CONFIRM first). Narrow the search window if needed.
icloud-linux delete-event --guid <guid> --range week
icloud-linux delete-event --guid <guid> --from 2026-06-01 --to 2026-06-30
```
When to use:
- `events` — "what's on my calendar", "do I have anything Thursday". Use the
  narrowest range that answers the question.
- `add-event` — "schedule…", "add a meeting…". Resolve `--calendar` against
  `icloud-linux calendars`. The window is half-open `[from, to)`.
- `delete-event` — "cancel/remove that event" (confirm first). Find the `guid`
  from `icloud-linux events`; if the event is outside the default lookup window,
  pass `--range` or `--from/--to` so the delete can locate it.

### Notes (read-only, often disabled)

```bash
# List note summaries (only from folders the owner allowlisted)
icloud-linux notes-list
icloud-linux notes-list --folder "Personal" --limit 20
# Read one note's text by id
icloud-linux notes-get --id <note_id>
```
When to use: only when the user explicitly asks to read a note. Notes are
read-only and **disabled by default**; if you get `error.code` of
`notes_disabled` or `notes_folder_forbidden`, tell the user notes access (or
that folder) is not enabled in their config — do not try to bypass it. Never
attempt to create, edit, or delete a note.

## Output handling

- Read the JSON; report the human-relevant fields (titles, `due_time` /
  `due_local`, `start`/`end`, `location`, list/calendar, and `overdue`).
- Use ids/guids only to act (`complete-reminder`/`delete-reminder`/
  `delete-event`); do not read them aloud unless the user needs them.
- If `error.code` is `not_found`, the id/guid/name was wrong or out of the
  search window — re-list to get the current value rather than guessing.
