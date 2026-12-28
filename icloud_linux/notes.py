"""Read-only, gated Notes access.

Security note: enabling Notes can expose secrets stored in notes, such as
passwords or recovery keys. Notes are disabled by default and the folder
allowlist denies by default, so an empty `allowed_folders` exposes nothing
even when `notes_enabled` is true. There's no write method here.
"""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo

from .config import Config
from .formatting import (
    NotesDisabledError,
    NotesFolderNotAllowedError,
    NotFoundError,
    fmt_iso,
)


def _guard(config: Config) -> None:
    if not config.notes_enabled:
        raise NotesDisabledError(
            "Notes access is disabled. Enable [notes] in config and list "
            "allowed_folders (deny-by-default)."
        )


def _check_folder(config: Config, folder_name: str | None) -> None:
    """Folder must be in the allowlist; an empty allowlist allows nothing."""
    allowed = config.notes_allowed_folders
    if not allowed or folder_name not in allowed:
        raise NotesFolderNotAllowedError(
            f"folder not allowed: {folder_name!r} "
            "(add it to [notes].allowed_folders)"
        )


def notes_list(
    api: Any,
    config: Config,
    *,
    folder: str | None = None,
    limit: int = 50,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """List note summaries restricted to allowed folders only (read-only)."""
    _guard(config)
    if folder is not None:
        _check_folder(config, folder)

    allowed = set(config.notes_allowed_folders)
    notes: list[dict[str, Any]] = []
    for fld in api.notes.folders():
        fname = getattr(fld, "name", None)
        if fname not in allowed:
            continue
        if folder is not None and fname != folder:
            continue
        for s in api.notes.in_folder(fld.id, limit=limit):
            notes.append(
                {
                    "id": s.id,
                    "title": s.title,
                    "snippet": getattr(s, "snippet", "") or "",
                    "folder": getattr(s, "folder_name", fname),
                    "modified": fmt_iso(getattr(s, "modified_at", None)),
                    "locked": bool(getattr(s, "is_locked", False)),
                }
            )
            if len(notes) >= limit:
                break
        if len(notes) >= limit:
            break
    return {"enabled": True, "count": len(notes), "notes": notes}


def notes_get(
    api: Any, config: Config, *, note_id: str, tz: ZoneInfo
) -> dict[str, Any]:
    """Fetch a single note's text after enforcing the folder allowlist.

    Only allowlisted folders are searched, so a note outside the allowlist is
    reported as not found rather than revealing that its id exists. An empty
    allowlist fails fast with not found.
    """
    _guard(config)
    allowed = set(config.notes_allowed_folders)
    if not allowed:
        raise NotFoundError(f"note not found: {note_id}")

    # Determine the note's folder from summaries to enforce the allowlist.
    folder_name: str | None = None
    found = False
    for fld in api.notes.folders():
        fname = getattr(fld, "name", None)
        if fname not in allowed:
            continue
        for s in api.notes.in_folder(fld.id):
            if s.id == note_id:
                folder_name = getattr(s, "folder_name", fname)
                found = True
                break
        if found:
            break
    if not found:
        raise NotFoundError(f"note not found: {note_id}")

    try:
        note = api.notes.get(note_id)
    except Exception as exc:
        name = type(exc).__name__
        if name == "NoteNotFound":
            raise NotFoundError(f"note not found: {note_id}") from exc
        if name == "NoteLockedError":
            return {
                "id": note_id,
                "title": None,
                "folder": folder_name,
                "text": None,
                "locked": True,
            }
        raise

    locked = bool(getattr(note, "is_locked", False))
    return {
        "id": note.id,
        "title": note.title,
        "folder": getattr(note, "folder_name", folder_name),
        "text": None if locked else getattr(note, "text", None),
        "locked": locked,
    }
