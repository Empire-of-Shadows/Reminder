"""storage_engine - collection registry + manager for ImperialReminder (bot-owned, NOT vendored).

This one file declares ImperialReminder's collections AND constructs the shared
``db_manager`` the rest of the bot imports (``from storage.settings.collections import
db_manager``). It replaces the old ``define_collections`` + ``database_properties`` +
``manager`` trio: the engine base builds its own per-collection accessor map
(``db_manager.<registry_key>``) from the registry at construction, so attribute
accessors like ``db_manager.settings_guild_data`` keep working with no properties
file.

Index shapes are carried over from the old ``define_collections.py`` and database names
are preserved, so current data (live guild settings, bump timestamps) is reused with no
migration.

ENGINE CONTRACT: the registry is a ``dict[str, CollectionConfig]`` passed as
``collection_configs=``. The dict key is the *registry key* passed to
``db_manager.get_collection_manager(key)`` and listed in ``bindings.WATCHED_COLLECTIONS``.

Template: ``EmpireSystems/Settings/storage/collections_reference.py``.
"""

from __future__ import annotations

from pymongo import IndexModel

from storage.core.collection_config import CollectionConfig
from storage.database_manager import DatabaseManagerBase
from . import bindings

# Existing database name - preserved so current data is reused (no migration).
REMINDER_DB = "ImperialReminder"


# -- ImperialReminder's collections (registry_key -> CollectionConfig) -----------
COLLECTIONS: dict[str, CollectionConfig] = {
    # Per-guild settings + bump timestamps (LIVE production data - never dropped).
    "settings_guild_data": CollectionConfig(
        name="GuildData",
        database=REMINDER_DB,
        connection="primary",
        # No declared indexes: the old premium_enabled_idx is dropped by
        # migration m2 (premium removed 2026-08-24, the bot is 100% free).
        indexes=[],
    ),
    # Admin-panel audit trail (written by the engine AuditLog service via
    # storage/audit_log.py). Collection name matches the old hand-rolled writer so
    # existing entries stay put; retention applies to new engine-written entries
    # (TTL on ``created_at``).
    "audit_log": CollectionConfig(
        name="audit_log",
        database=REMINDER_DB,
        connection="primary",
        indexes=[
            IndexModel([("guild_id", 1)], name="audit_guild_id_idx"),
            IndexModel([("created_at", 1)], name="audit_ttl",
                       expireAfterSeconds=31_536_000),  # 365 days
        ],
    ),
    # How often each command and component is used, per server per UTC day (the engine
    # ``storage.usage.UsageCounter``, fed by ``Features/usage_tracking.py``; read by the
    # dashboard for fleet staff). One document per (guild_id, date): ``total`` plus
    # ``commands`` / ``components`` count maps. Never records who used anything.
    #
    # ``guild_id`` is a STRING here, the ecosystem convention. Query with ``str()``.
    # No migration: the collection is new. TTL: a day's document is removed 400 days after
    # that day (``expires_at``, set on insert).
    "usage_daily": CollectionConfig(
        name="UsageDaily",
        database=REMINDER_DB,
        connection="primary",
        indexes=[
            IndexModel([("guild_id", 1), ("date", 1)], unique=True, name="usage_guild_date_uq"),
            IndexModel([("date", 1)], name="usage_date_idx"),
            IndexModel([("expires_at", 1)], name="usage_ttl", expireAfterSeconds=0),
        ],
    ),
    # The bot's own list of the servers it is in (the engine ``storage.usage.GuildDirectory``,
    # kept by ``Features/usage_tracking.py``): name, icon hash, member count, present/left.
    # Lets the dashboard show the server and member totals without asking Discord. A STRING
    # ``guild_id`` like ``usage_daily``. No migration: the collection is new.
    "guild_directory": CollectionConfig(
        name="GuildDirectory",
        database=REMINDER_DB,
        connection="primary",
        indexes=[
            IndexModel([("guild_id", 1)], unique=True, name="guild_directory_guild_id_uq"),
            IndexModel([("present", 1)], name="guild_directory_present_idx"),
        ],
    ),
    # Runtime permission failures (2026-12-29): one open record per server and feature, a
    # reminder or countdown Discord refused (the engine ``PermissionIncidents``; the bot's
    # one instance is ``storage/settings/incidents.py``). Shown on the admin panel and the
    # dashboard. A STRING ``guild_id``; names a permission and a channel, never a member. No
    # TTL: a record lives until the post works again or the setting changes. New, no migration.
    "permission_incidents": CollectionConfig(
        name="PermissionIncidents",
        database=REMINDER_DB,
        connection="primary",
        indexes=[IndexModel([("guild_id", 1)], name="incident_guild_id_idx")],
    ),
    # What Features/profile_art.py last applied as the bot's own avatar and banner
    # (2026-12-17): one document per Discord application, so a restart does not upload the
    # same pictures again. Holds no server and no member data. New, no migration.
    "profile_art": CollectionConfig(
        name="ProfileArt",
        database=REMINDER_DB,
        connection="primary",
        indexes=[
            IndexModel([("application_id", 1)], unique=True, name="profile_art_application_id_uq"),
        ],
    ),
}


class DatabaseManager(DatabaseManagerBase):
    """ImperialReminder's MongoDB manager (engine core; no bot-specific extensions since
    the premium subsystem was removed 2026-08-24 - the raw get_collection/db_client
    accessors existed only for the engine PremiumManager to bind through)."""



# -- The shared manager (constructed from bindings + the registry above) ---------
db_manager = DatabaseManager(
    primary_uri=bindings.MONGO_URIS["primary"],
    cache=bindings.build_cache(),
    watched_collections=bindings.WATCHED_COLLECTIONS,
    collection_configs=COLLECTIONS,
)
# At startup: ``await db_manager.initialize()``; at shutdown: ``await db_manager.close()``.
