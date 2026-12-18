"""User-scoped data service - export and erasure for a single Discord account.

ImperialReminder tracks *servers*, not members: there is no per-user profile,
message log, or activity record anywhere in its collections. Only two kinds of
document can be tied to a person:

* ``audit_log`` entries naming them as the actor of a settings change (written
  as ``user_id`` by the admin panel seam; the retired premium cog wrote
  ``actor_id``, and its historical rows are still matched).

Export dumps them. Erasure redacts the actor identity from audit entries rather
than dropping them: the entry is the *server's* record that a setting changed,
and letting an admin wipe their own trail from a public web UI would gut the
audit log. (Premium was removed 2026-08-24; entitlement records no longer
exist, migration m2 cleans the stored collections.)

Both id fields were written inconsistently across the codebase (int from the
admin seam, str from the retired premium cog), so every filter matches both
forms.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from storage.settings.collections import db_manager
from storage.log import get_logger

logger = get_logger("dashboard.services.user_data")

AUDIT_COLLECTION = "audit_log"

REDACTED_NAME = "[redacted]"

# The identity fields erasure rewrites, and what each becomes. A matched entry
# is redacted in ONE write that sets every one of these it carries (and never
# adds one it lacks), so a run that stops part way leaves each entry either
# fully redacted or untouched, and an untouched entry still names the member,
# so a retry finds it.
_IDENTITY_FIELDS: tuple[tuple[str, Any], ...] = (
    ("user_id", None),
    ("actor_id", None),
    ("actor_name", REDACTED_NAME),
    ("details.actor_name", REDACTED_NAME),
)


def _both_forms(value: str) -> list[Any]:
    """The int and str spellings of a snowflake, for filters that must match both."""
    forms: list[Any] = [str(value)]
    try:
        forms.append(int(value))
    except (TypeError, ValueError):
        pass
    return forms


def _actor_filter(user_id: str) -> dict:
    forms = _both_forms(user_id)
    return {"$or": [{"user_id": {"$in": forms}}, {"actor_id": {"$in": forms}}]}


def _guild_clause(guild_id: str) -> dict:
    return {"guild_id": {"$in": _both_forms(guild_id)}}


def _audit_filter(user_id: str, guild_id: str | None) -> dict:
    if guild_id is None:
        return _actor_filter(user_id)
    return {"$and": [_actor_filter(user_id), _guild_clause(guild_id)]}


def _has_field(doc: dict, dotted: str) -> bool:
    """Whether ``doc`` carries the (possibly dotted) field, null values included,
    the way Mongo's ``$exists: true`` reads it on a plain subdocument."""
    node: Any = doc
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _audit():
    return db_manager.get_collection_manager(AUDIT_COLLECTION)


def _serializable(doc: dict) -> dict:
    """Drop Mongo's ``_id`` and hand back plain values (json dumps with default=str
    finishes the job for datetimes)."""
    return {k: v for k, v in doc.items() if k != "_id"}


async def guild_ids_with_data(user_id: str) -> set[str]:
    """Guild ids where this user has any stored record. Powers the scope picker."""
    ids: set[str] = set()
    try:
        rows = await _audit().aggregate([
            {"$match": _actor_filter(user_id)},
            {"$group": {"_id": "$guild_id"}},
        ])
        ids |= {str(r["_id"]) for r in rows if r.get("_id") is not None}
    except Exception:
        logger.warning("audit guild scan failed for user %s", user_id, exc_info=True)
    return ids


async def fetch_audit_entries(user_id: str, guild_id: str | None) -> list[dict]:
    docs = await _audit().find_many(
        _audit_filter(user_id, guild_id),
        sort=[("created_at", -1)],
    )
    return [_serializable(d) for d in docs]


async def export_all(user_id: str, guild_id: str | None = None) -> dict:
    """Everything ImperialReminder holds against this account, optionally one server."""
    return {
        "service": "ImperialReminder",
        "exported_at": datetime.now(timezone.utc),
        "user_id": str(user_id),
        "guild_id": str(guild_id) if guild_id is not None else None,
        "note": (
            "ImperialReminder stores no per-member tracking data. These are the only "
            "records tied to your Discord account."
        ),
        "audit_log_entries": await fetch_audit_entries(user_id, guild_id),
    }


async def summary(user_id: str, guild_id: str | None = None) -> dict:
    """How many records of each kind exist for this account, in this scope.

    Counted live from the same filters ``export_all`` and ``erase_all`` use, so
    the number on the page is the number in the file. Each count is independent:
    a collection that cannot be read comes back as ``None``, which the page has
    to render as "could not be counted" rather than as a confident zero.
    """
    audit_count: int | None
    try:
        audit_count = int(await _audit().count_documents(_audit_filter(user_id, guild_id)))
    except Exception:
        logger.warning("audit count failed for user %s", user_id, exc_info=True)
        audit_count = None

    # Deliberately no "already redacted" count. Redaction nulls the very id
    # fields these filters match on, so an already-redacted entry is invisible
    # to this query by design - reporting it as 0 would read as "nothing was
    # ever erased" rather than "erased records no longer name you".
    return {
        "user_id": str(user_id),
        "guild_id": str(guild_id) if guild_id is not None else None,
        "audit_log_entries": audit_count,
    }


async def erase_all(user_id: str, guild_id: str | None = None) -> dict[str, int]:
    """Redact this user's identity from their audit entries.

    The change record survives (servers rely on it); the actor's Discord id and
    name do not. Returns per-collection counts, keyed like TheHost's delete.
    """
    audit = _audit()
    matches = await audit.find_many(
        _audit_filter(user_id, guild_id),
        projection={"_id": 1, **{field: 1 for field, _ in _IDENTITY_FIELDS}},
    )
    ids = [d["_id"] for d in matches]
    if not ids:
        return {"audit_log_entries": 0}

    # Only touch the identity fields a given entry actually carries, so redaction
    # never invents keys on entries that were written by the other code path.
    # One write per shape (which identity fields an entry carries), each setting
    # all of that shape's fields plus ``redacted_at`` together. Every entry is in
    # exactly one shape, so each entry gets exactly one atomic write. The shape is
    # repeated in the filter, so an entry whose fields changed since the read is
    # left untouched rather than given a field it lacks.
    redacted_at = datetime.now(timezone.utc)
    shapes: dict[tuple[bool, ...], list[Any]] = {}
    for doc in matches:
        shape = tuple(_has_field(doc, field) for field, _ in _IDENTITY_FIELDS)
        shapes.setdefault(shape, []).append(doc["_id"])
    for shape, shape_ids in shapes.items():
        flt: dict[str, Any] = {"_id": {"$in": shape_ids}}
        fields: dict[str, Any] = {"redacted_at": redacted_at}
        for (field, value), present in zip(_IDENTITY_FIELDS, shape):
            flt[field] = {"$exists": present}
            if present:
                fields[field] = value
        await audit.update_many(flt, {"$set": fields})
    return {"audit_log_entries": len(ids)}
