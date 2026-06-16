"""icloud-linux: read/write iCloud Calendar & Reminders and read Notes on Linux.

Public surface only. No side effects on import (no network, no credential
reads) — this fixes the ground-truth bug where credentials were read from a
plaintext file at import time.
"""

from __future__ import annotations

from .client import (
    Session,
    add_event,
    add_reminder,
    auth_status,
    complete_reminder,
    connect,
    delete_event,
    delete_reminder,
    get_agenda,
    get_reminders,
    list_calendars,
    list_events,
    list_reminder_lists,
    login,
    logout,
    notes_get,
    notes_list,
)
from .config import Config, load_config
from .formatting import (
    AuthError,
    ConfigError,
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
    "add_reminder",
    "complete_reminder",
    "delete_reminder",
    # notes (gated)
    "notes_list",
    "notes_get",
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
    "ConfigError",
    "ValidationError",
    "to_error_dict",
]
