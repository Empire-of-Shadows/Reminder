"""Create a role or a text channel from the settings page (2026-12-29, after TheCodex).

The dashboard half of the admin panel's Create buttons. The rules (which permission the bot
needs, name rules, Discord's limits) live in the engine, ``dashboard/_engine/discord_objects.py``.

Same access as saving settings: a panel admin, asked of Discord fresh. Creating saves no
setting; the page selects the new role or channel and the person saves the section. Every
create is recorded in the change history.

Text channels only: both channel settings take one, and the bot has no use for the engine's
other kinds. ``mentionable`` is the page's Bump Role button: the panel creates that role
mentionable too (``panel_configs._create_bump_role``), because the bot could not ping it
otherwise.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from dashboard._engine import discord_objects as objects
from dashboard._engine.auth.csrf import verify_csrf
from dashboard._engine.rate_limit import rate_limit_dependency
from dashboard.auth.dependencies import get_current_user
from dashboard.auth.panel_role import require_panel_access, resolve_panel_role
from dashboard.config import BOT_TOKEN
from storage.audit_log import get_audit_log_manager
from storage.log import get_logger
from storage.settings.collections import db_manager

logger = get_logger("dashboard.routers.discord_objects")
router = APIRouter(tags=["discord-objects"])

# Per IP. Creating is a deliberate click; this only stops a stuck button or a script from
# filling a server with channels.
_create_limit = rate_limit_dependency("discord_create", 10, 60)


class RoleCreate(BaseModel):
    name: str = Field(..., max_length=200)
    mentionable: bool = False


class ChannelCreate(BaseModel):
    name: str = Field(..., max_length=200)
    kind: Literal["text"] = "text"
    parent_id: str | None = Field(default=None, max_length=32)


async def _require_admin_now(
    guild_id: int,
    session: dict = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> dict:
    """The settings save's gate: CSRF first, then panel access asked of Discord now."""
    if await resolve_panel_role(session, str(guild_id), fresh=True) != "admin":
        raise HTTPException(status_code=403, detail="No panel access for this guild")
    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Bot token not configured")
    return session


def _actor(session: dict) -> tuple[str | None, str]:
    user_data = session.get("user_data") or {}
    actor_id = user_data.get("id") or session.get("user_id")
    name = user_data.get("global_name") or user_data.get("username") or str(actor_id or "unknown")
    return (str(actor_id) if actor_id is not None else None), str(name)


async def _audit(guild_id: int, session: dict, key: str, created: dict) -> None:
    """One history entry. Never fails the create: the role or channel already exists."""
    actor_id, actor_name = _actor(session)
    if actor_id is None:
        return
    try:
        await get_audit_log_manager(db_manager).log_config_change(
            guild_id=guild_id, actor_id=actor_id, actor_name=actor_name,
            action="create", section="discord", key=key,
            new_value=created["name"], source="dashboard",
        )
    except Exception as exc:
        logger.warning(f"audit entry failed for guild {guild_id} key {key} ({type(exc).__name__})")


@router.get("/guilds/{guild_id}/create-abilities")
async def create_abilities(guild_id: int, _session: dict = Depends(require_panel_access)):
    """What the bot may create in this server, for the Create buttons."""
    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Bot token not configured")
    return await objects.create_abilities(str(guild_id))


@router.post("/guilds/{guild_id}/roles", status_code=201, dependencies=[Depends(_create_limit)])
async def create_role(guild_id: int, body: RoleCreate,
                      session: dict = Depends(_require_admin_now)):
    try:
        role = await objects.create_role(
            str(guild_id), body.name, mentionable=body.mentionable,
            reason=f"Dashboard: created by {_actor(session)[1]}",
        )
    except objects.CreateRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    await _audit(guild_id, session, "role", role)
    return role


@router.post("/guilds/{guild_id}/channels", status_code=201, dependencies=[Depends(_create_limit)])
async def create_channel(guild_id: int, body: ChannelCreate,
                         session: dict = Depends(_require_admin_now)):
    try:
        channel = await objects.create_channel(
            str(guild_id), body.name, kind=body.kind, parent_id=body.parent_id or None,
            reason=f"Dashboard: created by {_actor(session)[1]}",
        )
    except objects.CreateRefused as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message)
    await _audit(guild_id, session, "text_channel", channel)
    return channel
