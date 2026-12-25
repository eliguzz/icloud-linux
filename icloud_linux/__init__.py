"""icloud-linux: read/write iCloud Calendar & Reminders and read Notes on Linux.

Public surface only. Importing this package has no side effects: it touches
neither the network nor any credentials.
"""

from __future__ import annotations

from .client import (
    Session,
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
    update_reminder,
)
from .config import Config, load_config
from .formatting import (
    AuthError,
    ConfigError,
    ContactsDisabledError,
    ICloudLinuxError,
    Legacy2SAError,
    NeedsLoginError,
    NotesDisabledError,
    NotesFolderNotAllowedError,
    NotFoundError,
    ValidationError,
    to_error_dict,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    # client / auth
    "Session",
    "login",
    "connect",
    "auth_status",
    "logout",
    # calendar
    "list_calendars",
    "get_agenda",
    "list_events",
    "add_event",
    "delete_event",
    # reminders
    "list_reminder_lists",
    "get_reminders",
    "get_reminder",
    "add_reminder",
    "update_reminder",
    "complete_reminder",
    "delete_reminder",
    "list_subtasks",
    "add_recurrence",
    "remove_recurrence",
    "add_tag",
    "remove_tag",
    # notes (gated)
    "notes_list",
    "notes_get",
    # contacts (read-only)
    "list_contacts",
    "search_contacts",
    "get_contact",
    "me_card",
    # config
    "Config",
    "load_config",
    # errors
    "ICloudLinuxError",
    "AuthError",
    "NeedsLoginError",
    "Legacy2SAError",
    "NotFoundError",
    "NotesDisabledError",
    "NotesFolderNotAllowedError",
    "ContactsDisabledError",
    "ConfigError",
    "ValidationError",
    "to_error_dict",
]
