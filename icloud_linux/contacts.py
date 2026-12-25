"""Contacts read via iCloud (CardDAV-style), with client-side search.

The pyicloud contacts service exposes only `all` (a full refresh returning
every contact as a dict) and `me` (the user's own card) — no server-side
search, groups, or folders. So filtering, sorting, and limiting happen here,
client-side, over the full list.

Phone numbers may appear masked (e.g. `+124****7343`). That masking is applied
downstream by the calling agent (Hermes masks numbers in exactly that format),
not by iCloud — other apps reading the same contact see the full number. This
layer returns what iCloud gives it verbatim. Recency is available via
`dateModified`, which is the lever for surfacing active contacts over a decade
of dormant ones.
"""

from __future__ import annotations

from typing import Any

from .formatting import NotFoundError

# iCloud stores a business contact's name under one of these keys depending on
# how the card was created; take the first present.
_COMPANY_KEYS = ("organization", "company", "organizationName", "companyName")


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


def _fetch(api: Any) -> list[Any]:
    return api.contacts.all or []


def list_contacts(
    api: Any,
    *,
    search: str | None = None,
    limit: int | None = None,
    sort: str = "modified",
) -> dict[str, Any]:
    """List contacts, optionally filtered by a name substring.

    `sort` is `modified` (most recently changed first — the default, which
    surfaces active contacts over dormant ones) or `name` (alphabetical).
    """
    items = _fetch(api)
    total = len(items)
    if search:
        q = search.casefold()
        items = [
            c
            for c in items
            if q in _name(c).casefold() or q in (_company(c) or "").casefold()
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


def search_contacts(api: Any, *, query: str, limit: int = 20) -> dict[str, Any]:
    """Search contacts by name substring (case-insensitive)."""
    return list_contacts(api, search=query, limit=limit, sort="name")


def get_contact(api: Any, *, id_or_name: str) -> dict[str, Any]:
    """Fetch one contact by contactId or exact name."""
    for c in _fetch(api):
        comp = (_company(c) or "").casefold()
        if (
            c.get("contactId") == id_or_name
            or _name(c).casefold() == id_or_name.casefold()
            or comp == id_or_name.casefold()
        ):
            return {"ok": True, "contact": serialize_contact(c)}
    raise NotFoundError(f"contact not found: {id_or_name}")


def me_card(api: Any) -> dict[str, Any]:
    """Return the user's own contact card."""
    me = api.contacts.me
    return {
        "first_name": me.first_name,
        "last_name": me.last_name,
        "name": str(me),
    }