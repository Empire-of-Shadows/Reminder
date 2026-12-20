"""Panel-role policy for the ImperialReminder dashboard (2-tier: admin / none).

The live guild-permission plumbing (bot-token MANAGE_GUILD check, member-role fetch,
rate limiter, caches) lives in the shared engine at
``dashboard/_engine/auth/panel_access.py``. This file is only reminder's tier policy:
the admin role list lives on the guild config document (``ImperialReminder.GuildData``,
``_id`` = str(guild_id)) at the canonical ``roles.admin_role_ids`` path - the SAME list
the in-Discord ``/admin panel``'s Panel Access Roles leaf edits.

This dashboard is admin-only: there is no Mod tier on the bot side, so this seam never
resolves one either.

Tiers:
  - "admin": MANAGE_GUILD (verified live via the bot token) OR overlap with
    roles.admin_role_ids
  - "none":  no panel access
"""

from __future__ import annotations

from fastapi import Depends, HTTPException

from dashboard._engine.auth.panel_access import (
    PanelRole,
    has_manage_guild,
    member_role_ids,
    session_has_manage_guild,
)
from dashboard.auth.dependencies import get_current_user
from storage.settings.collections import db_manager
from storage.log import get_logger

logger = get_logger("dashboard.auth.panel_role")


def _guild_data_collection():
    # Engine CollectionManager for ImperialReminder.GuildData; no raw access.
    return db_manager.get_collection_manager("settings_guild_data")


async def _guild_admin_roles(guild_id: str) -> frozenset[str]:
    """Return the admin_role_ids configured for the guild."""
    try:
        doc = await _guild_data_collection().find_one(
            {"_id": str(guild_id)}, projection={"roles": 1}
        )
    except Exception:
        logger.warning(f"panel-role config lookup failed for {guild_id}", exc_info=True)
        return frozenset()
    roles = (doc or {}).get("roles") or {}
    return frozenset(str(r) for r in (roles.get("admin_role_ids") or []))


async def resolve_panel_role(
    session: dict, guild_id: str, *, verify_manage_live: bool = True, fresh: bool = False
) -> PanelRole:
    """Resolve the user's panel tier for ``guild_id``.

    ``verify_manage_live=False`` uses the cheap session snapshot for the MANAGE_GUILD
    step (for guild-list probing); the default verifies it live via the bot token, so a
    revoked Manage Server loses dashboard admin immediately rather than after the
    session's guild-list cache expires.

    ``fresh=True`` asks Discord now instead of reading the engine's answer of up to a
    minute ago (both the Manage Server check and the member's roles). The one route
    that WRITES, ``PUT /guilds/{id}/settings``, uses it (2026-12-20, as TheCodex's of
    2026-12-19), so access taken away is gone for the very next save; pages that only
    read keep the cache. The engine also denies a user who is not a member of the
    server.
    """
    if verify_manage_live:
        if await has_manage_guild(session, guild_id, fresh=fresh):
            return "admin"
    elif session_has_manage_guild(session, guild_id):
        return "admin"

    admin_ids = await _guild_admin_roles(guild_id)
    if not admin_ids:
        return "none"

    user_id = session.get("user_id") or session.get("user_data", {}).get("id")
    if not user_id:
        return "none"

    member_roles = await member_role_ids(str(guild_id), str(user_id), fresh=fresh)
    if not member_roles:
        return "none"

    if member_roles & admin_ids:
        return "admin"
    return "none"


async def require_panel_access(
    guild_id: str,
    session: dict = Depends(get_current_user),
) -> dict:
    """FastAPI dependency: 403 unless the user resolves to admin for the
    guild. Returns the session.

    This is the READ gate and uses the cached answer. It takes no ``fresh`` flag on
    purpose: FastAPI would expose any plain parameter of a dependency as a query
    parameter the browser could set. A route that writes depends on
    ``get_current_user`` and calls ``resolve_panel_role(..., fresh=True)`` itself,
    after its CSRF dependency, so a request without a valid token never costs a
    Discord lookup (``routers/settings.py`` ``update_settings``)."""
    role = await resolve_panel_role(session, str(guild_id))
    if role == "none":
        raise HTTPException(status_code=403, detail="No panel access for this guild")
    return session
