"""
Privacy Actions for ImperialReminder - audit-log count and actor redaction.

ImperialReminder tracks servers, not members. The only records that can name a
person are admin audit log entries written when they change a server's settings.
Erasure redacts the user's name and ID from those entries while preserving the
server's change history.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from discord.ext import commands

from storage.log import get_logger

logger = get_logger("PrivacyActions")

AUDIT_COLLECTION = "audit_log"
REDACTED_NAME = "[redacted]"

# The identity fields redaction rewrites, and what each becomes. A matched
# entry is redacted in ONE write that sets every one of these it carries (and
# never adds one it lacks), so a run that stops part way leaves each entry
# either fully redacted or untouched, and an untouched entry still names the
# member, so a retry finds it.
_IDENTITY_FIELDS: tuple[tuple[str, Any], ...] = (
    ("user_id", None),
    ("actor_id", None),
    ("actor_name", REDACTED_NAME),
    ("details.actor_name", REDACTED_NAME),
)


def _both_forms(value: int | str) -> list[Any]:
    forms: list[Any] = [str(value)]
    try:
        forms.append(int(value))
    except (TypeError, ValueError):
        pass
    return forms


def _audit_filter(user_id: int, guild_id: int | None) -> dict[str, Any]:
    forms = _both_forms(user_id)
    actor = {"$or": [{"user_id": {"$in": forms}}, {"actor_id": {"$in": forms}}]}
    if guild_id is None:
        return actor
    return {"$and": [actor, {"guild_id": {"$in": _both_forms(guild_id)}}]}


def _has_field(doc: dict[str, Any], dotted: str) -> bool:
    """Whether ``doc`` carries the (possibly dotted) field, null values included,
    the way Mongo's ``$exists: true`` reads it on a plain subdocument."""
    node: Any = doc
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


async def count_user_records(
    bot: commands.Bot, user_id: int, guild_id: int | None
) -> int | None:
    """Count audit log entries currently naming this member in scope."""
    db_manager = getattr(bot, "db_manager", None)
    if not db_manager:
        return None
    try:
        audit = db_manager.get_collection_manager(AUDIT_COLLECTION)
        return int(await audit.count_documents(_audit_filter(user_id, guild_id)))
    except Exception:
        logger.warning(
            f"Could not count audit entries for user {user_id}",
            exc_info=True,
        )
        return None


async def delete_user_data(
    bot: commands.Bot, user_id: int, guild_id: int | None
) -> dict[str, int]:
    """Redact the member's name and ID from audit log entries in scope."""
    db_manager = getattr(bot, "db_manager", None)
    if not db_manager:
        logger.error("db_manager not available for user data redaction")
        return {"audit_log_entries": 0}

    audit = db_manager.get_collection_manager(AUDIT_COLLECTION)
    matches = await audit.find_many(
        _audit_filter(user_id, guild_id),
        projection={"_id": 1, **{field: 1 for field, _ in _IDENTITY_FIELDS}},
    )
    ids = [d["_id"] for d in matches]
    if not ids:
        return {"audit_log_entries": 0}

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

    logger.info(
        f"Redacted {len(ids)} audit log entries for user {user_id} (guild={guild_id})"
    )
    return {"audit_log_entries": len(ids)}
