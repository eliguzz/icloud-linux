---
name: icloud
description: Read/write the user's iCloud Calendar and Reminders, read their Apple Notes and Contacts, and show a combined daily agenda on Linux via the `icloud-linux` CLI (pyicloud/CloudKit, no Mac needed). Use it when the user asks about their schedule, wants to list/add/edit/complete/reschedule reminders or events, asks what's due or overdue, asks for "my agenda" or "what's on today", wants to read a note, or asks about a contact.
when_to_use: "what's on my calendar", "what's my agenda today", "remind me to…", "add a reminder", "what reminders do I have", "mark that reminder done", "schedule a meeting", "delete that event", "is anything overdue", "read my note about…", "who is Josh", "find my contact for…"
allowed-tools: Bash
argument-hint: "[agenda|reminders|events|notes] [args]"
---

# icloud — Apple Calendar + Reminders + Notes on Linux

Wraps the `icloud-linux` CLI, which talks to iCloud/CloudKit over the network
through pyicloud. No Mac needed, and it doesn't go through EventKit or
AppleScript. Commands print JSON to stdout; on error you get
`{"ok": false, "error": {"code", "message"}}`.

If the CLI isn't installed, or `icloud-linux status` says you're not logged in,
point the user at `examples/openclaw-setup.md`. Don't try to log in yourself.

## Rules

- Use the CLI and nothing else. Don't import pyicloud, don't hand-write HTTP or
  CalDAV requests, don't read or edit the session, cookies, keyring, or config
  files. If there's no command for what you need, just say so.
- Auth is the owner's job, since it needs 2FA. Don't run `icloud-linux login`,
  don't read `~/.config/icloud-linux/` or the session directory, and don't ask
  for the Apple password.
- Answer only what was asked. If the question is about today, report today, not
  the rest of the week. If it's about one reminders list, don't scan all of
  them. Use the narrowest `--range`/`--list` that fits.
- Don't hide overdue tasks. `agenda` flags past-due tasks with
  `"overdue": true` — timed tasks once past their time, all-day tasks once
  their date has passed. Ranges starting today (today/week/month) also include
  earlier-day overdue tasks; `tomorrow` contains only tomorrow's. Surface
  overdue clearly.
- Times are already in the local timezone, so don't convert them. `due_local`,
  `start`, `end`, and `now` are local ISO-8601 strings. Report them as-is, no
  offset math. (`due_iso` is the raw unconverted value; ignore it for display.)
- Confirm before deleting. Read the title back to the user, with the date/list,
  and get a yes before `delete-event` or `delete-reminder`. Completing a
  reminder doesn't need that, but still name what you're completing.
- On an auth error, hand it back to the owner. If a command returns `error.code`
  `needs_login`, `auth`, or `legacy_2sa`, stop and tell the user the session
  expired and they need to run `icloud-linux login` themselves. Don't retry in a
  loop.
- Match list and calendar names exactly. Pull the current names first (see
  below) and map the user's wording onto a real one. If it's ambiguous, ask.

## Get the live lists first

Before adding to or filtering by a list/calendar, look up the real names:

```bash
icloud-linux lists        # reminder lists -> [{"title","id"}]
icloud-linux calendars    # calendars -> [{"title","guid"}]
```

## Commands

`--range` takes `today`, `tomorrow`, `week`, or `month`. Dates/times are
ISO-8601 (`2026-06-17` or `2026-06-17T09:00:00`); a value with no offset is read
in the configured timezone.

### Auth (read-only check)

```bash
icloud-linux status       # is the session valid?
```
Run it at the start, or after an auth error, to decide whether the owner needs
to log in. Never run `login`/`logout` for them.

### Agenda — default "what's going on" view

```bash
icloud-linux agenda --range today
icloud-linux agenda --range week
```
Best for open-ended questions like "what's on today" or "anything due this
week". You get `events`, `tasks_due` (each with an `overdue` flag), and counts.
Prefer it over separate events/reminders calls for an overview. Tasks come from
the reminders cache; if it looks stale, run `icloud-linux reminders --refresh`
once.

### Reminders

```bash
icloud-linux reminders                            # incomplete, all lists (cached)
icloud-linux reminders --list "Personal"          # one list
icloud-linux reminders --list "Work" --status completed
icloud-linux reminders --status all --limit 20
icloud-linux reminders --refresh                  # fresh scan, skip the cache
icloud-linux reminders --search "dentist"         # title or notes substring
icloud-linux reminders --flagged                  # only flagged (or --no-flagged)
icloud-linux reminders --due-after 2026-06-17 --due-before 2026-06-18

icloud-linux add-reminder --list "Personal" --title "Call the dentist" --due 2026-06-17T09:00:00
icloud-linux add-reminder --list "Personal" --title "Renew passport" --priority 5 --notes "form DS-82"
icloud-linux add-reminder --list "Personal" --title "Pay rent" --due 2026-07-01T09:00:00 --flagged --alarm
icloud-linux add-reminder --list "Personal" --title "Draft outline" --parent <reminder_id>   # subtask

icloud-linux get-reminder --id <reminder_id>          # full detail: tags, recurrence, alarms, subtasks
icloud-linux update-reminder --id <reminder_id> --title "New title" --priority 1
icloud-linux update-reminder --id <reminder_id> --due 2026-07-02T09:00:00   # or --due none to clear
icloud-linux complete-reminder --id <reminder_id>
icloud-linux delete-reminder --id <reminder_id>   # confirm with the user first

icloud-linux subtasks --id <reminder_id>            # list a reminder's direct subtasks
icloud-linux add-recurrence --id <reminder_id> --frequency weekly --days-of-week mon,wed,fri
icloud-linux remove-recurrence --id <reminder_id> --rule <rule_id>
icloud-linux add-tag --id <reminder_id> --name errand
icloud-linux remove-tag --id <reminder_id> --name errand
```
- `reminders` — "what do I need to do", "what's on my Work list". Scope it to a
  list unless they really want everything. `--search` matches title or notes;
  `--flagged`/`--no-flagged` filters by flag; `--due-after`/`--due-before`
  filter by due date (after inclusive, before exclusive; reminders without a
  due date are excluded when either is set). Filters never change what gets
  cached.
- `add-reminder` — "remind me to…". Resolve `--list` against `icloud-linux lists`.
  `--priority` is one of `0`, `1`, `5`, `9` (0 none, 1 high "!!!", 5 medium "!!", 9 low "!").
  `--flagged` flags it, `--all-day` makes the due date all-day, `--parent <id>`
  makes it a subtask, `--alarm` adds a date alert at the due time.
- `get-reminder` — full detail on one reminder (tags, recurrence rules, alarms,
  attachments, subtasks). Use before editing or to report everything about it.
- `update-reminder` — change title/notes/due/priority/flag/all-day/completed on
  an existing reminder. Omitted fields are left alone; `--due none` clears the
  due date.
- `complete-reminder` — "mark X done", "I finished X".
- `delete-reminder` — "remove reminder X". Confirm first; deleting isn't the
  same as completing.
- `subtasks` — list the direct children of a reminder.
- `add-recurrence` / `remove-recurrence` — make a reminder repeat. `--frequency`
  is daily/weekly/monthly/yearly/hourly; `--days-of-week` takes names
  (mon,wed,fri) or one-based ints (1 Sun … 7 Sat); `--count N` caps occurrences.
- `add-tag` / `remove-tag` — attach or remove a hashtag on a reminder.

### Calendar

```bash
icloud-linux events --range today
icloud-linux events --from 2026-06-16 --to 2026-06-22   # explicit [from, to) window

icloud-linux add-event --calendar "Work" --title "Team sync" --start 2026-06-17T10:00:00 --end 2026-06-17T11:00:00
icloud-linux add-event --calendar "Personal" --title "Dentist" --start 2026-06-18T15:00:00 --location "Main St clinic"
icloud-linux add-event --calendar "Personal" --title "Offsite" --start 2026-06-19 --all-day --description "bring laptop"

icloud-linux delete-event --guid <guid> --range week    # confirm first
icloud-linux delete-event --guid <guid> --from 2026-06-01 --to 2026-06-30
```
- `events` — "what's on my calendar", "anything Thursday". Use the narrowest
  range that answers it.
- `add-event` — "schedule…", "add a meeting…". Resolve `--calendar` against
  `icloud-linux calendars`. `--end` defaults to start + 1h (or the next day
  with `--all-day`); `--all-day` normalizes the start to midnight;
  `--description` adds a description. The window is half-open `[from, to)`.
- `delete-event` — "cancel that event". Get the `guid` from `icloud-linux
  events`; if the event is outside the default window, pass `--range` or
  `--from/--to` so the delete can find it.

### Notes (read-only, usually off)

```bash
icloud-linux notes-list
icloud-linux notes-list --folder "Personal" --limit 20
icloud-linux notes-get --id <note_id>
```
Only when the user explicitly asks to read a note. Notes are read-only and off
by default. If you get `error.code` `notes_disabled` or `notes_folder_forbidden`,
tell the user that notes (or that folder) aren't enabled in their config; don't
try to get around it. Never create, edit, or delete a note.

### Contacts (read-only, usually off)

```bash
icloud-linux contacts                              # all, most-recently-modified first
icloud-linux contacts --search "Josh" --limit 20   # filter by name, company, email or phone
icloud-linux contacts --search "josh@"             # email substring
icloud-linux contacts --search "240-555-1234"      # phone-like query matches numbers
icloud-linux contacts --sort name                  # alphabetical
icloud-linux get-contact --id "Josh"                 # one contact by id, name, company, email or phone
icloud-linux me-card                               # the user's own card
```
Only when the user asks about a person or their contacts. Contacts are
read-only and off by default; if you get `error.code` `contacts_disabled`, tell
the user contacts aren't enabled in their config. Search matches name, company,
email substring, and — when the query is phone-like (digits only after
stripping + - ( ) . and spaces, at least 4 digits) — phone numbers, so a
business contact is findable by its company name and an unknown number from a
message can be traced to its owner. Never create, edit, or delete a contact.

## Reading the output

- Pull the fields that matter to a person: titles, `due_time`/`due_local`,
  `start`/`end`, `location`, the list/calendar, and `overdue`.
- ids/guids are only for acting (complete/delete); don't read them out unless
  the user needs them.
- `error.code` `not_found` means the id/guid/name was wrong or outside the
  search window, so re-list to get the current value instead of guessing.
