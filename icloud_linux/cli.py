"""stdlib argparse CLI for icloud-linux.

The CLI is a thin shell over the public core facade in `icloud_linux.client`
(re-exported from the package root). Each subcommand maps 1:1 to a core function
and prints its JSON-serializable result to stdout, so agents and `SKILL.md` can
parse it deterministically.

stdout stays pure JSON: warnings are suppressed and the root logger is set to
`ERROR` before anything runs. Success exits 0; any `ICloudLinuxError` is printed
as `{"ok": false, "error": {"code", "message"}}` and exits 1.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
import warnings
from typing import Any

from . import (
    __version__,
    add_event,
    add_recurrence,
    add_reminder,
    add_tag,
    auth_status,
    complete_reminder,
    connect,
    delete_event,
    delete_reminder,
    get_agenda,
    get_contact,
    get_reminder,
    get_reminders,
    list_calendars,
    list_contacts,
    list_events,
    list_reminder_lists,
    list_subtasks,
    login,
    logout,
    me_card,
    notes_get,
    notes_list,
    remove_recurrence,
    remove_tag,
    search_contacts,
    to_error_dict,
    update_reminder,
)
from .config import Config, load_config
from .formatting import ICloudLinuxError, NeedsLoginError

RANGE_CHOICES = ("today", "tomorrow", "week", "month")
PRIORITY_CHOICES = (0, 1, 5, 9)
STATUS_CHOICES = ("incomplete", "completed", "all")


# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #


def _quiet() -> None:
    """Keep stdout pure JSON: silence warnings and noisy library logging."""
    warnings.filterwarnings("ignore")
    logging.disable(logging.WARNING)
    logging.getLogger().setLevel(logging.ERROR)


def _emit(result: Any) -> None:
    """Dump a JSON-serializable result to stdout (machine-parseable)."""
    print(
        json.dumps(result, ensure_ascii=False, indent=2, default=str)
    )


# --------------------------------------------------------------------------- #
# Config resolution (honors global --config / --tz)
# --------------------------------------------------------------------------- #


def _resolve_config(args: argparse.Namespace) -> Config:
    """Load config from `--config` and apply a per-run `--tz` override."""
    cfg = load_config(getattr(args, "config", None))
    tz = getattr(args, "tz", None)
    if tz:
        cfg = dataclasses.replace(cfg, timezone=tz)
    return cfg


# --------------------------------------------------------------------------- #
# Subcommand handlers, each returning a JSON-serializable result
# --------------------------------------------------------------------------- #


def _cmd_login(args: argparse.Namespace) -> dict[str, Any]:
    cfg = _resolve_config(args)
    if args.keyring:
        cfg = dataclasses.replace(cfg, keyring=True)
    session = login(
        args.apple_id,
        config=cfg,
        interactive=True,
    )
    return {
        "ok": True,
        "apple_id": session.config.apple_id or args.apple_id,
        "session_dir": session.config.session_dir,
    }


def _cmd_status(args: argparse.Namespace) -> dict[str, Any]:
    return auth_status(_resolve_config(args))


def _cmd_logout(args: argparse.Namespace) -> dict[str, Any]:
    return logout(_resolve_config(args), all_sessions=args.all_sessions)


def _cmd_lists(args: argparse.Namespace) -> Any:
    return list_reminder_lists(connect(_resolve_config(args)))


def _cmd_calendars(args: argparse.Namespace) -> Any:
    return list_calendars(connect(_resolve_config(args)))


def _cmd_agenda(args: argparse.Namespace) -> dict[str, Any]:
    return get_agenda(connect(_resolve_config(args)), range_name=args.range)


def _cmd_events(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return list_events(
        session,
        frm=args.frm,
        to=args.to,
        range_name=args.range,
    )


def _cmd_add_event(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return add_event(
        session,
        calendar=args.calendar,
        title=args.title,
        start=args.start,
        end=args.end,
        location=args.location,
        all_day=args.all_day,
        description=args.description,
    )


def _cmd_delete_event(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return delete_event(
        session,
        guid=args.guid,
        range_name=args.range,
        frm=args.frm,
        to=args.to,
    )


def _cmd_reminders(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return get_reminders(
        session,
        list_name=args.list,
        status=args.status,
        limit=args.limit,
        refresh=args.refresh,
        search=args.search,
        flagged=args.flagged,
        due_before=args.due_before,
        due_after=args.due_after,
    )


def _cmd_add_reminder(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return add_reminder(
        session,
        list_name=args.list,
        title=args.title,
        due=args.due,
        notes=args.notes,
        priority=args.priority,
        flagged=args.flagged,
        all_day=args.all_day,
        parent_reminder_id=args.parent,
        alarm=args.alarm,
    )


def _cmd_get_reminder(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return get_reminder(
        session, reminder_id=args.id, include_completed=args.include_completed
    )


def _cmd_update_reminder(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return update_reminder(
        session,
        reminder_id=args.id,
        title=args.title,
        notes=args.notes,
        due=args.due,
        priority=args.priority,
        flagged=args.flagged,
        all_day=args.all_day,
        completed=args.completed,
    )


def _cmd_subtasks(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return list_subtasks(
        session, reminder_id=args.id, include_completed=args.include_completed
    )


def _cmd_add_recurrence(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    days = args.days_of_week.split(",") if args.days_of_week else None
    return add_recurrence(
        session,
        reminder_id=args.id,
        frequency=args.frequency,
        interval=args.interval,
        occurrence_count=args.count,
        days_of_week=days,
        days_of_the_month=(
            [int(x) for x in args.days_of_month.split(",")]
            if args.days_of_month else None
        ),
    )


def _cmd_remove_recurrence(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return remove_recurrence(session, reminder_id=args.id, rule_id=args.rule)


def _cmd_add_tag(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return add_tag(session, reminder_id=args.id, name=args.name)


def _cmd_remove_tag(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return remove_tag(session, reminder_id=args.id, name=args.name)


def _cmd_complete_reminder(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return complete_reminder(session, reminder_id=args.id)


def _cmd_delete_reminder(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return delete_reminder(session, reminder_id=args.id)


def _cmd_notes_list(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return notes_list(session, folder=args.folder, limit=args.limit)


def _cmd_notes_get(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return notes_get(session, note_id=args.id)


def _cmd_contacts(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return list_contacts(
        session, search=args.search, limit=args.limit, sort=args.sort
    )


def _cmd_search_contacts(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return search_contacts(session, query=args.query, limit=args.limit)


def _cmd_get_contact(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return get_contact(session, id_or_name=args.id)


def _cmd_me_card(args: argparse.Namespace) -> dict[str, Any]:
    session = connect(_resolve_config(args))
    return me_card(session)


# --------------------------------------------------------------------------- #
# Parser construction
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    """Build the full argparse command surface (1:1 with the core facade)."""
    parser = argparse.ArgumentParser(
        prog="icloud-linux",
        description=(
            "Read/write iCloud Calendar and Reminders and read Notes on Linux. "
            "Every command prints JSON to stdout."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"icloud-linux {__version__}",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        default=None,
        help="path to the TOML config file (overrides the XDG default)",
    )
    parser.add_argument(
        "--tz",
        metavar="NAME",
        default=None,
        help="IANA timezone name overriding config for this run, e.g. "
        "America/New_York",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=True,
        help="emit JSON (default; always on)",
    )

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    # -- auth ------------------------------------------------------------- #
    p_login = sub.add_parser(
        "login",
        help="interactive login with 2FA (getpass + prompted 2FA code)",
    )
    p_login.add_argument("--apple-id", dest="apple_id", default=None)
    p_login.add_argument(
        "--keyring",
        action="store_true",
        help="offer to store the password in the OS keyring",
    )
    p_login.set_defaults(func=_cmd_login)

    p_status = sub.add_parser("status", help="report authentication status")
    p_status.set_defaults(func=_cmd_status)

    p_logout = sub.add_parser("logout", help="log out of the saved session")
    p_logout.add_argument(
        "--all-sessions",
        dest="all_sessions",
        action="store_true",
        help="revoke all sessions, not just this one",
    )
    p_logout.set_defaults(func=_cmd_logout)

    # -- reminders lists -------------------------------------------------- #
    p_lists = sub.add_parser("lists", help="list reminder lists")
    p_lists.set_defaults(func=_cmd_lists)

    # -- calendars -------------------------------------------------------- #
    p_calendars = sub.add_parser("calendars", help="list calendars")
    p_calendars.set_defaults(func=_cmd_calendars)

    # -- agenda ----------------------------------------------------------- #
    p_agenda = sub.add_parser(
        "agenda", help="combined events + due tasks for a named range"
    )
    p_agenda.add_argument(
        "--range", choices=RANGE_CHOICES, default="today"
    )
    p_agenda.set_defaults(func=_cmd_agenda)

    # -- events ----------------------------------------------------------- #
    p_events = sub.add_parser("events", help="list calendar events")
    p_events.add_argument("--range", choices=RANGE_CHOICES, default=None)
    p_events.add_argument("--from", dest="frm", metavar="ISO", default=None)
    p_events.add_argument("--to", dest="to", metavar="ISO", default=None)
    p_events.set_defaults(func=_cmd_events)

    p_add_event = sub.add_parser("add-event", help="create a calendar event")
    p_add_event.add_argument("--calendar", required=True, metavar="NAME")
    p_add_event.add_argument("--title", required=True, metavar="T")
    p_add_event.add_argument("--start", required=True, metavar="ISO")
    p_add_event.add_argument("--end", metavar="ISO", default=None)
    p_add_event.add_argument("--location", metavar="L", default=None)
    p_add_event.add_argument(
        "--all-day", action="store_true",
        help="create an all-day event (end defaults to the next day)",
    )
    p_add_event.add_argument(
        "--description", metavar="S", default=None, help="event description"
    )
    p_add_event.set_defaults(func=_cmd_add_event)

    p_del_event = sub.add_parser("delete-event", help="delete a calendar event")
    p_del_event.add_argument("--guid", required=True, metavar="G")
    p_del_event.add_argument("--range", choices=RANGE_CHOICES, default=None)
    p_del_event.add_argument("--from", dest="frm", metavar="ISO", default=None)
    p_del_event.add_argument("--to", dest="to", metavar="ISO", default=None)
    p_del_event.set_defaults(func=_cmd_delete_event)

    # -- reminders -------------------------------------------------------- #
    p_reminders = sub.add_parser("reminders", help="list reminders")
    p_reminders.add_argument("--list", metavar="NAME", default=None)
    p_reminders.add_argument(
        "--status", choices=STATUS_CHOICES, default="incomplete"
    )
    p_reminders.add_argument("--limit", type=int, metavar="N", default=None)
    p_reminders.add_argument(
        "--refresh",
        action="store_true",
        help="bypass the all-lists cache and refetch",
    )
    p_reminders.add_argument(
        "--search", metavar="S", default=None,
        help="case-insensitive substring of title or notes",
    )
    p_reminders.add_argument(
        "--flagged", action=argparse.BooleanOptionalAction, default=None,
        help="keep only flagged (--flagged) or unflagged (--no-flagged) reminders",
    )
    p_reminders.add_argument(
        "--due-before", metavar="ISO", default=None,
        help="keep reminders due before this datetime (exclusive)",
    )
    p_reminders.add_argument(
        "--due-after", metavar="ISO", default=None,
        help="keep reminders due at or after this datetime (inclusive)",
    )
    p_reminders.set_defaults(func=_cmd_reminders)

    p_add_reminder = sub.add_parser("add-reminder", help="create a reminder")
    p_add_reminder.add_argument("--list", required=True, metavar="NAME")
    p_add_reminder.add_argument("--title", required=True, metavar="T")
    p_add_reminder.add_argument("--due", metavar="ISO", default=None)
    p_add_reminder.add_argument("--notes", metavar="S", default=None)
    p_add_reminder.add_argument(
        "--priority", type=int, choices=PRIORITY_CHOICES, default=0
    )
    p_add_reminder.add_argument(
        "--flagged", action="store_true", help="flag the reminder"
    )
    p_add_reminder.add_argument(
        "--all-day", action="store_true", help="treat the due date as all-day"
    )
    p_add_reminder.add_argument(
        "--parent", metavar="ID", default=None,
        help="create as a subtask of this reminder"
    )
    p_add_reminder.add_argument(
        "--alarm",
        action="store_true",
        help="also create a date alarm at the due date",
    )
    p_add_reminder.set_defaults(func=_cmd_add_reminder)

    p_get_reminder = sub.add_parser(
        "get-reminder", help="fetch one reminder with full detail"
    )
    p_get_reminder.add_argument("--id", required=True, dest="id", metavar="ID")
    p_get_reminder.add_argument(
        "--include-completed",
        action="store_true",
        help="include completed subtasks (default: open only)",
    )
    p_get_reminder.set_defaults(func=_cmd_get_reminder)

    p_upd_reminder = sub.add_parser(
        "update-reminder", help="patch fields on a reminder"
    )
    p_upd_reminder.add_argument("--id", required=True, dest="id", metavar="ID")
    p_upd_reminder.add_argument("--title", metavar="T", default=None)
    p_upd_reminder.add_argument("--notes", metavar="S", default=None)
    p_upd_reminder.add_argument(
        "--due",
        metavar="ISO",
        default=None,
        help="new due datetime, or 'none' to clear it",
    )
    p_upd_reminder.add_argument(
        "--priority", type=int, choices=PRIORITY_CHOICES, default=None
    )
    p_upd_reminder.add_argument(
        "--flagged", action=argparse.BooleanOptionalAction, default=None
    )
    p_upd_reminder.add_argument(
        "--all-day", action=argparse.BooleanOptionalAction, default=None
    )
    p_upd_reminder.add_argument(
        "--completed", action=argparse.BooleanOptionalAction, default=None
    )
    p_upd_reminder.set_defaults(func=_cmd_update_reminder)

    p_subtasks = sub.add_parser("subtasks", help="list a reminder's subtasks")
    p_subtasks.add_argument("--id", required=True, dest="id", metavar="ID")
    p_subtasks.add_argument(
        "--include-completed",
        action="store_true",
        help="include completed subtasks (default: open only)",
    )
    p_subtasks.set_defaults(func=_cmd_subtasks)

    p_add_rec = sub.add_parser(
        "add-recurrence", help="make a reminder repeat"
    )
    p_add_rec.add_argument("--id", required=True, dest="id", metavar="ID")
    p_add_rec.add_argument(
        "--frequency",
        choices=("daily", "weekly", "monthly", "yearly", "hourly"),
        default="daily",
    )
    p_add_rec.add_argument("--interval", type=int, default=1)
    p_add_rec.add_argument("--count", type=int, default=0, metavar="N")
    p_add_rec.add_argument(
        "--days-of-week",
        metavar="LIST",
        default=None,
        help="comma-separated, e.g. mon,wed,fri",
    )
    p_add_rec.add_argument(
        "--days-of-month", metavar="LIST", default=None, help="comma-separated ints"
    )
    p_add_rec.set_defaults(func=_cmd_add_recurrence)

    p_del_rec = sub.add_parser(
        "remove-recurrence", help="detach a recurrence rule"
    )
    p_del_rec.add_argument("--id", required=True, dest="id", metavar="ID")
    p_del_rec.add_argument("--rule", required=True, metavar="RULE_ID")
    p_del_rec.set_defaults(func=_cmd_remove_recurrence)

    p_add_tag = sub.add_parser("add-tag", help="attach a hashtag to a reminder")
    p_add_tag.add_argument("--id", required=True, dest="id", metavar="ID")
    p_add_tag.add_argument("--name", required=True, metavar="NAME")
    p_add_tag.set_defaults(func=_cmd_add_tag)

    p_del_tag = sub.add_parser("remove-tag", help="remove a hashtag from a reminder")
    p_del_tag.add_argument("--id", required=True, dest="id", metavar="ID")
    p_del_tag.add_argument("--name", required=True, metavar="NAME")
    p_del_tag.set_defaults(func=_cmd_remove_tag)

    p_complete = sub.add_parser(
        "complete-reminder", help="mark a reminder complete"
    )
    p_complete.add_argument("--id", required=True, dest="id", metavar="ID")
    p_complete.set_defaults(func=_cmd_complete_reminder)

    p_del_reminder = sub.add_parser(
        "delete-reminder", help="delete a reminder"
    )
    p_del_reminder.add_argument("--id", required=True, dest="id", metavar="ID")
    p_del_reminder.set_defaults(func=_cmd_delete_reminder)

    # -- notes (gated, read-only) ----------------------------------------- #
    p_notes_list = sub.add_parser(
        "notes-list", help="list notes (gated; requires config opt-in)"
    )
    p_notes_list.add_argument("--folder", metavar="NAME", default=None)
    p_notes_list.add_argument("--limit", type=int, metavar="N", default=50)
    p_notes_list.set_defaults(func=_cmd_notes_list)

    p_notes_get = sub.add_parser(
        "notes-get", help="read a note's text (gated; requires config opt-in)"
    )
    p_notes_get.add_argument("--id", required=True, dest="id", metavar="ID")
    p_notes_get.set_defaults(func=_cmd_notes_get)

    # -- contacts (read-only) ---------------------------------------------- #
    p_contacts = sub.add_parser("contacts", help="list contacts")
    p_contacts.add_argument("--search", metavar="SUB", default=None)
    p_contacts.add_argument("--limit", type=int, metavar="N", default=None)
    p_contacts.add_argument(
        "--sort", choices=("modified", "name"), default="modified"
    )
    p_contacts.set_defaults(func=_cmd_contacts)

    p_search_contacts = sub.add_parser(
        "search-contacts", help="search contacts by name"
    )
    p_search_contacts.add_argument("--query", required=True, metavar="SUB")
    p_search_contacts.add_argument("--limit", type=int, metavar="N", default=20)
    p_search_contacts.set_defaults(func=_cmd_search_contacts)

    p_get_contact = sub.add_parser(
        "get-contact", help="fetch one contact by id or exact name"
    )
    p_get_contact.add_argument("--id", required=True, dest="id", metavar="ID")
    p_get_contact.set_defaults(func=_cmd_get_contact)

    p_me = sub.add_parser("me-card", help="show the user's own contact card")
    p_me.set_defaults(func=_cmd_me_card)

    return parser


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code (0 success, 1 on error)."""
    _quiet()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        result = args.func(args)
    except NeedsLoginError as exc:
        # Make the remediation explicit while keeping the stable error shape.
        payload = to_error_dict(exc)
        if "run `icloud-linux login`" not in payload["error"]["message"]:
            payload["error"]["message"] = (
                f"{exc} (run `icloud-linux login` to re-authenticate)"
            )
        _emit(payload)
        return 1
    except ICloudLinuxError as exc:
        _emit(to_error_dict(exc))
        return 1

    _emit(result)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
