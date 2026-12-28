"""Contacts read via iCloud (CardDAV-style), with client-side search.

The pyicloud contacts service exposes only `all` (a full refresh returning
every contact as a dict) and `me` (the user's own card) — no server-side
search, groups, or folders. So filtering, sorting, and limiting happen here,
client-side, over the full list.

Phone numbers may appear masked (e.g. `+124****7343`). That masking is applied
downstream by the calling agent, not by iCloud — other apps reading the same
contact see the full number. This layer returns what iCloud gives it verbatim.
Recency is available via `dateModified`, which is the lever for surfacing
active contacts over a decade of dormant ones.
"""

from __future__ import annotations

import time
from typing import Any

from .formatting import NotFoundError

# iCloud stores a business contact's name under one of these keys depending on
# how the card was created; take the first present.
_COMPANY_KEYS = ("organization", "company", "organizationName", "companyName")

# In-memory TTL for the full contacts list. Deliberately not written to
# disk: contacts are PII and the disk cache is for reminders only.
CONTACTS_TTL = 900


class ContactsCache:
    """In-memory TTL cache for the full contacts list (never persisted)."""

    def __init__(self, ttl: float = CONTACTS_TTL) -> None:
        self.ttl = ttl
        self._items: list | None = None
        self._at = 0.0

    def get(self) -> list | None:
        if self._items is not None and (time.time() - self._at) < self.ttl:
            return self._items
        return None

    def set(self, items: list) -> None:
        self._items = items
        self._at = time.time()


def _company(c: Any) -> str | None:
    for k in _COMPANY_KEYS:
        v = c.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _name(c: Any) -> str:
    first = (c.get("firstName") or "").strip()
    last = (c.get("lastName") or "").strip()
    name = " ".join(x for x in (first, last) if x)
    if name:
        return name
    comp = _company(c)
    return comp or "(no name)"


def _phones(c: Any) -> list[str]:
    return [
        p.get("field")
        for p in (c.get("phones") or [])
        if isinstance(p, dict) and p.get("field")
    ]


def _emails(c: Any) -> list[str]:
    out = []
    for e in (c.get("emails") or []):
        if isinstance(e, dict) and e.get("field"):
            out.append(e["field"])
    return out


def _digits(s: str) -> str:
    return "".join(ch for ch in s if ch.isdigit())


def _phone_like(q: str) -> bool:
    """True when the query is phone-like: digits only after stripping
    phone punctuation, and at least 4 of them."""
    stripped = "".join(ch for ch in q if ch not in "+-(). ")
    return stripped.isdigit() and len(stripped) >= 4


def _phone_matches(c: Any, q: str) -> bool:
    """Match a phone-like query against a contact's phone numbers.

    Queries of 10+ digits compare the last 10 digits of both sides; shorter
    phone-like queries match as a digit substring.
    """
    qd = _digits(q)
    for p in _phones(c):
        pd = _digits(p)
        if not pd:
            continue
        if len(qd) >= 10:
            if pd[-10:] == qd[-10:]:
                return True
        elif qd in pd:
            return True
    return False


def serialize_contact(c: Any) -> dict[str, Any]:
    """Serialize a raw contact dict to the canonical JSON shape."""
    return {
        "id": c.get("contactId"),
        "name": _name(c),
        "phones": _phones(c),
        "emails": _emails(c),
        "company": bool(c.get("isCompany")),
        "company_name": _company(c),
        "modified": c.get("dateModified"),
        "created": c.get("dateCreated"),
    }


def _fetch(api: Any, cache: ContactsCache | None = None) -> list[Any]:
    if cache is not None:
        items = cache.get()
        if items is not None:
            return items
        items = api.contacts.all or []
        cache.set(items)
        return items
    return api.contacts.all or []


def list_contacts(
    api: Any,
    *,
    search: str | None = None,
    limit: int | None = None,
    sort: str = "modified",
    cache: ContactsCache | None = None,
) -> dict[str, Any]:
    """List contacts, optionally filtered by a name substring.

    `search` also matches email addresses (case-insensitive substring) and,
    when the query is phone-like, phone numbers (see `_phone_matches`).

    `sort` is `modified` (most recently changed first — the default, which
    surfaces active contacts over dormant ones) or `name` (alphabetical).
    """
    items = _fetch(api, cache)
    total = len(items)
    if search:
        q = search.casefold()
        phone_like = _phone_like(search)
        items = [
            c
            for c in items
            if q in _name(c).casefold()
            or q in (_company(c) or "").casefold()
            or any(q in e.casefold() for e in _emails(c))
            or (phone_like and _phone_matches(c, search))
        ]
    if sort == "name":
        items.sort(key=lambda c: _name(c).casefold())
    else:
        items.sort(key=lambda c: c.get("dateModified") or "", reverse=True)
    matched = len(items)
    if limit:
        items = items[:limit]
    return {
        "total": total,
        "matched": matched,
        "count": len(items),
        "sort": sort,
        "contacts": [serialize_contact(c) for c in items],
    }


def search_contacts(
    api: Any, *, query: str, limit: int = 20,
    cache: ContactsCache | None = None,
) -> dict[str, Any]:
    """Search contacts by name substring (case-insensitive)."""
    return list_contacts(api, search=query, limit=limit, sort="name",
                         cache=cache)


def _name_words_match(c: Any, qc: str) -> bool:
    """True when every word of the query is a whole word of the name."""
    words = _name(c).casefold().split()
    return all(w in words for w in qc.split())


def get_contact(
    api: Any, *, id_or_name: str, cache: ContactsCache | None = None
) -> dict[str, Any]:
    """Fetch one contact by contactId, exact name, company, email, or phone.

    Two passes over all contacts. The first accepts exact matches:
    contactId, exact name, exact company, exact email, or a full phone
    number (10+ digits). Only if nothing matches exactly does the second
    pass try partial matches: a partial name (every word of the query must
    be a whole word of the contact's name), a partial email (only when the
    query contains an "@"), or a phone-like query. A partial match is
    returned only when exactly one contact matches; several matches raise
    an error listing their names rather than guessing.
    """
    q = (id_or_name or "").strip()
    if not q:
        raise NotFoundError("contact not found: (empty id_or_name)")
    qc = q.casefold()
    q_digits = _digits(q)
    phone_like = _phone_like(q)
    contacts = _fetch(api, cache)

    # Pass 1: exact matches, in list order.
    for c in contacts:
        comp = (_company(c) or "").casefold()
        if (
            c.get("contactId") == q
            or _name(c).casefold() == qc
            or (comp and comp == qc)
            or any(e.casefold() == qc for e in _emails(c))
            or (phone_like and len(q_digits) >= 10 and _phone_matches(c, q))
        ):
            return {"ok": True, "contact": serialize_contact(c)}

    # Pass 2: partial name, email (with "@"), or phone; unique only.
    partial = [
        c for c in contacts
        if _name_words_match(c, qc)
        or ("@" in qc and any(qc in e.casefold() for e in _emails(c)))
        or (phone_like and _phone_matches(c, q))
    ]
    if len(partial) == 1:
        return {"ok": True, "contact": serialize_contact(partial[0])}
    if len(partial) > 1:
        names = ", ".join(_name(c) for c in partial)
        raise NotFoundError(
            f"ambiguous contact for {id_or_name!r}: {names}"
        )
    raise NotFoundError(f"contact not found: {id_or_name}")


def me_card(api: Any) -> dict[str, Any]:
    """Return the user's own contact card."""
    me = api.contacts.me
    return {
        "first_name": me.first_name,
        "last_name": me.last_name,
        "name": str(me),
    }