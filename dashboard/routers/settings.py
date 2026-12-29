from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from dashboard.auth.dependencies import get_current_user
from dashboard.auth.panel_role import resolve_panel_role, require_panel_access
from dashboard._engine.auth.panel_access import has_manage_guild
from dashboard import db
from dashboard._engine.discord_cache import discord_cache
from dashboard._engine.auth.csrf import verify_csrf
from dashboard._engine.permission_save import (
    ChannelPick,
    added_ids,
    id_changed,
    permission_values,
    refuse_foreign_channels,
    refuse_foreign_roles,
    resolve_sections,
    setting_checks,
)
from dashboard._engine.permissions import (
    add_permission_warnings_route,
    clear_incidents_after_save,
    enforce_settings,
    own_problem,
    warnings_detail,
)
from dashboard.services import stats as stats_service
from storage.audit_log import get_audit_log_manager
from storage.settings.collections import db_manager
from storage.config_manager import get_guild_config_manager, GuildConfig
from storage.sub_systems.bump_config import (
    BUMP_BOTS,
    BUMP_BOTS_CHOICES,
    SUPPORTED_BOTS,
)
from storage.log import get_logger
from storage.permissions import Problem, Verdict
from storage.settings.permissions import MANIFEST

logger = get_logger("dashboard.routers.settings")
router = APIRouter(tags=["settings"])

# Discord snowflake IDs are 64-bit and exceed JS's safe-integer range, so they
# must cross the wire as strings (JSON numbers would lose precision in the
# browser). They are stored as ints in Mongo (the bot needs ints for the Discord
# API), so we stringify on the way out and parse back to int on the way in.
_ID_FIELDS = ("bump_channel", "bump_role", "timers_channel")
_ALLOWED_KEYS = {
    "bump_channel", "bump_role", "enabled_bots",
    "timers_channel", "timers_message", "custom_message",
    "roles", "bot_delay",
}

#: Which settings-page section a changed key belongs to, for the audit trail.
#: ``bot_delay.<bot>`` is handled separately; everything else is a flat key.
_KEY_SECTIONS = {
    "bump_channel": "bumps",
    "bump_role": "bumps",
    "enabled_bots": "bots",
    "timers_channel": "timers",
    "timers_message": "timers",
    "custom_message": "message",
    "roles": "access",
}


#: Discord channel types the panel's pickers offer (each node's ``channel_types`` in
#: admin/settings/panel_configs.py). The Bump Channel is text only (0): members run
#: the bump commands there. The Timers Channel also takes an announcement channel
#: (5): only the bot posts the countdown.
_CHANNEL_TYPES = {"bump_channel": (0,), "timers_channel": (0, 5)}
_CHANNEL_KIND = {(0,): "text channel", (0, 5): "text or announcement channel"}

_CHANNEL_LABELS = {"bump_channel": "bump channel", "timers_channel": "timers channel"}


#: Which manifest feature judges each setting: the feature its panel picker names.
SETTING_FEATURES: dict[str, str] = {
    "bump_channel": "core_setup",
    "timers_channel": "core_setup",
    "bump_role": "core_setup",
    "roles.admin_role_ids": "panel_access",
}


def _permission_doc(config: GuildConfig) -> dict:
    """The settings the manifest reads, as stored: an unset id is None, never 0."""
    return {
        **{key: getattr(config, key) or None for key in _ID_FIELDS},
        "timers_message": bool(config.timers_message),
        "roles": _normalized_roles(config.roles),
    }


def _permission_patch(updates: dict) -> dict:
    """What this save writes, in the shape of ``_permission_doc``."""
    return {
        key: (value or None) if key in _ID_FIELDS else value
        for key, value in updates.items()
        if key in _ID_FIELDS or key in ("timers_message", "roles")
    }


async def _bump_role_problems(guild_id: int, role_id) -> list[Problem]:
    """A bump role that could never ping anybody (the panel's ``_bump_role_validator``):
    @everyone and an integration's role. A role that is only not mentionable is saved with
    the manifest's warning (owner ruling 2026-12-20)."""
    if str(role_id) == str(guild_id):
        text = ("**@everyone** cannot be the bump role: the reminder would ping nobody. "
                "Pick a normal role.")
    else:
        role = await discord_cache.guild_role(str(guild_id), str(role_id))
        if role is None or not role["managed"]:
            return []
        text = (f"**@{role['name']}** is managed by an integration, so Discord will not let it "
                f"be mentioned and the reminder would ping nobody. Pick a normal role.")
    return [own_problem(text, setting="bump_role", feature="core_setup")]


async def _refuse_unusable(guild_id: int, before: GuildConfig, updates: dict) -> Verdict:
    """Refuse (422) what the panel would refuse about the channels and roles this save
    CHANGES, every problem at once; a stored value never blocks an unrelated save.

    A channel or role that is not in this server is refused first, and those checks fail
    CLOSED: an unreadable list is a "try again" (security review 2026-11-21, owner ruling
    2026-12-20). What the bot may do there comes from the manifest and fails open. Returns
    the verdict of a save that goes through, for its warnings."""
    gid = str(guild_id)
    stored, sent = _permission_doc(before), _permission_patch(updates)
    changed = [key for key in _ID_FIELDS if key in sent and id_changed(sent[key], stored[key])]
    await refuse_foreign_channels(gid, [
        ChannelPick(
            sent[key],
            not_here=f"That {_CHANNEL_LABELS[key]} is not in this server. "
                     f"Pick one of this server's channels.",
            types=_CHANNEL_TYPES[key],
            wrong_type=f"The {_CHANNEL_LABELS[key]} must be a {_CHANNEL_KIND[_CHANNEL_TYPES[key]]}. "
                       f"Pick a {_CHANNEL_KIND[_CHANNEL_TYPES[key]]} from the list.",
        )
        for key in changed if key in _CHANNEL_TYPES
    ], status_code=422)
    new_role = sent["bump_role"] if "bump_role" in changed else None
    await refuse_foreign_roles(gid, [
        ([new_role] if new_role else [],
         "That bump role is not in this server. Pick one of this server's roles."),
        (added_ids((sent.get("roles") or {}).get("admin_role_ids"), stored["roles"]["admin_role_ids"]),
         "Panel Access Roles include a role that is not in this server. Pick it again from the list."),
    ], status_code=422)
    after = permission_values(MANIFEST, resolve_sections(MANIFEST, stored, sent))
    return await enforce_settings(
        MANIFEST, gid,
        settings=setting_checks(MANIFEST, SETTING_FEATURES, sent, stored, after),
        own_problems=await _bump_role_problems(guild_id, new_role) if new_role else (),
        switched=(permission_values(MANIFEST, resolve_sections(MANIFEST, stored)), after),
    )


async def _stored_permission_values(gid: str) -> dict:
    """The server's settings the manifest reads, as stored, for the warnings route. Strict:
    a failed read is an error, never "nothing is set"."""
    gcm = await get_guild_config_manager(db_manager)
    stored = _permission_doc(await gcm.get_config(int(gid), strict=True))
    return permission_values(MANIFEST, resolve_sections(MANIFEST, stored))


def _parse_guild_id(guild_id: str) -> str:
    if not (guild_id.isascii() and guild_id.isdigit()):
        raise HTTPException(status_code=422, detail="Invalid server id")
    return guild_id


# GET /guilds/{guild_id}/permission-warnings?features= (the dashboard engine's route): what
# the bot lacks for the saved settings, shown under each section.
get_permission_warnings = add_permission_warnings_route(
    router,
    manifest_getter=lambda: MANIFEST,
    values_for=lambda gid: _stored_permission_values(gid),
    current_user=get_current_user,
    read_gate=lambda session, guild_id: require_panel_access(guild_id, session),
    parse_guild_id=_parse_guild_id,
)


#: The most roles the admin panel's Panel Access Roles picker holds (its node's
#: ``max_values``, the engine ``panel_roles_pair`` default of 10). The panel passes every
#: stored id to the picker as a default value with no trim, so a longer list saved here
#: would stop that panel screen from opening. test_dashboard_list_caps pins this to the node.
ACCESS_ROLES_MAX = 10


def _refuse_overlong_lists(before: GuildConfig, updates: dict) -> None:
    """400 when a save makes the Panel Access Roles list longer than the panel can show.

    A list may always shrink, and one already over the cap may be saved unchanged, so an
    unrelated save never fails and the way back under the cap stays open. (Enabled Bots
    cannot grow past the panel's cap: only the supported bots survive parsing.)
    """
    if "roles" not in updates:
        return
    wanted = updates["roles"].get("admin_role_ids") or []
    stored = _normalized_roles(before.roles)["admin_role_ids"]
    if len(wanted) > ACCESS_ROLES_MAX and len(wanted) > len(stored):
        raise HTTPException(
            status_code=400,
            detail=f"Panel Access Roles can hold at most {ACCESS_ROLES_MAX} roles, the same as in "
                   f"the Discord admin panel. Remove some, then save again.",
        )


def _coerce_id(value) -> int:
    """Parse an incoming ID (string/number/None) to an int; 0 means unset."""
    if value in (None, "", 0, "0"):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


#: The panel's modal_max_length for the same setting (admin/settings/panel_configs.py).
CUSTOM_MESSAGE_MAX = 500


def _normalized_roles(raw) -> dict:
    """The canonical wire shape for the panel-access role list."""
    raw = raw if isinstance(raw, dict) else {}
    return {"admin_role_ids": [str(r) for r in (raw.get("admin_role_ids") or [])]}


def _coerce_bot_delay(value) -> dict[str, int]:
    """Validate an incoming ``bot_delay`` map into ``{bot: seconds}``.

    Two separate checks, and both matter. The key must be a bot this bot
    actually supports, and the value must be one of the cooldowns offered for
    THAT bot (``BUMP_BOTS_CHOICES``) - a free-typed number here would let the
    dashboard schedule a reminder shorter than the listing service's real
    cooldown, so every reminder after it would be for a bump that cannot be
    made.
    """
    value = value if isinstance(value, dict) else {}
    out: dict[str, int] = {}
    for bot, raw in value.items():
        bot = str(bot)
        if bot not in SUPPORTED_BOTS:
            raise HTTPException(
                status_code=422, detail=f"'{bot}' is not a supported bump bot"
            )
        try:
            seconds = int(raw)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=422, detail=f"bot_delay.{bot} must be a number of seconds"
            )
        allowed = set(BUMP_BOTS_CHOICES.get(bot, {}).values())
        if seconds not in allowed:
            raise HTTPException(
                status_code=422,
                detail=f"bot_delay.{bot} is not one of the cooldowns offered for that bot",
            )
        out[bot] = seconds
    return out


def _old_value(config: GuildConfig, key: str) -> Any:
    """The stored value a proposed update would replace, in the update's own shape."""
    if key.startswith("bot_delay."):
        bot = key.split(".", 1)[1]
        delays = config.bot_delay or {}
        return int(delays.get(bot, BUMP_BOTS.get(bot, 0)) or 0)
    if key == "roles":
        return _normalized_roles(config.roles)
    return getattr(config, key, None)


def _serialize(config: GuildConfig, panel_role: str) -> dict:
    """Config dict with snowflake IDs as strings ('' when unset)."""
    data = config.to_dict()
    for key in _ID_FIELDS:
        val = data.get(key) or 0
        data[key] = str(val) if val else ""
    # Role-id lists travel as strings too.
    data["roles"] = _normalized_roles(data.get("roles"))
    data["panel_role"] = panel_role
    return data


@router.get("/guilds/{guild_id}/settings")
async def get_settings(guild_id: int, session: dict = Depends(require_panel_access)):
    role = await resolve_panel_role(session, str(guild_id))
    gcm = await get_guild_config_manager(db_manager)
    config = await gcm.get_config(guild_id)
    return _serialize(config, role)


@router.put("/guilds/{guild_id}/settings")
async def update_settings(
    guild_id: int,
    patch: dict,
    session: dict = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
):
    # A save asks Discord now, not the cached answer the read routes use: access
    # that was taken away is gone for the very next save (2026-12-20, as TheCodex's
    # of 2026-12-19). Resolved here, after the CSRF dependency, so a request without
    # a valid token never costs a Discord lookup. Admin-only surface: anything but
    # "admin" is refused.
    role = await resolve_panel_role(session, str(guild_id), fresh=True)
    if role != "admin":
        raise HTTPException(status_code=403, detail="No panel access for this guild")

    gcm = await get_guild_config_manager(db_manager)
    # Read before writing: the audit trail needs the value each change replaced,
    # and "unchanged" has to be decidable so a save that touched nothing does
    # not fill the history with entries nobody made.
    before = await gcm.get_config(guild_id)

    # Build a whitelisted partial update and write it as one surgical $set.
    # Never replace the whole document: the bot process writes timestamps concurrently, and a full-document write from a cached
    # snapshot would silently clobber them.
    updates: dict = {}
    for key, value in patch.items():
        if key not in _ALLOWED_KEYS:
            continue
        if key in _ID_FIELDS:
            updates[key] = _coerce_id(value)
        elif key == "enabled_bots":
            bots = value if isinstance(value, list) else []
            updates[key] = [str(b) for b in bots if str(b) in SUPPORTED_BOTS]
        elif key == "timers_message":
            updates[key] = bool(value)
        elif key == "custom_message":
            text = str(value or "")
            # The panel's own limit; much longer and Discord refuses every reminder.
            if len(text) > CUSTOM_MESSAGE_MAX and text != (before.custom_message or ""):
                raise HTTPException(
                    status_code=422,
                    detail=f"The custom reminder message can be at most {CUSTOM_MESSAGE_MAX} characters.",
                )
            updates[key] = text
        elif key == "roles":
            updates[key] = _normalized_roles(value)
        elif key == "bot_delay":
            # Per-bot cooldowns are written as dotted leaves so saving one bot's
            # cooldown never rewrites another's.
            for bot, seconds in _coerce_bot_delay(value).items():
                updates[f"bot_delay.{bot}"] = seconds

    # Changing who can manage needs Manage Server itself, as it does in the panel:
    # otherwise a Panel Access role holder could hand that access to anyone. Asked
    # fresh like the access check above: a Manage Server taken away is gone here too.
    if "roles" in updates and updates["roles"] != _normalized_roles(before.roles):
        if not await has_manage_guild(session, str(guild_id), fresh=True):
            raise HTTPException(
                status_code=403,
                detail="Only members with the Manage Server permission can change who can manage this bot.",
            )

    verdicts: list[Verdict] = []
    if updates:
        _refuse_overlong_lists(before, updates)
        verdicts.append(await _refuse_unusable(guild_id, before, updates))
        if not await gcm.set_values(guild_id, updates):
            raise HTTPException(status_code=500, detail="Failed to save settings")
        await _audit_changes(guild_id, session, before, updates)
        # The failures this save settles: a changed channel, or the countdown switched
        # off. Never fails the save.
        await clear_incidents_after_save(
            MANIFEST, str(guild_id), before=_permission_doc(before),
            patch=_permission_patch(updates), incidents_collection=db.permission_incidents,
        )

    config = await gcm.get_config(guild_id)
    # The saved config, as the GET returns it, plus what the bot lacks for what was saved
    # (never a refusal; the settings page shows it under the section).
    return {
        **_serialize(config, role),
        "permission_warnings": await warnings_detail(str(guild_id), *verdicts),
    }


async def _audit_changes(
    guild_id: int, session: dict, before: GuildConfig, updates: dict
) -> None:
    """Record one audit entry per key this save actually changed.

    Until this existed the in-Discord panel wrote to the audit log and the
    dashboard did not, so a server's change history quietly omitted every edit
    made on the web - and so did the privacy export built on the same records.
    ``source`` distinguishes the two writers.

    Best-effort by design: a save that succeeded must not be reported as failed
    because the trail could not be appended.
    """
    changed = [
        (key, value)
        for key, value in updates.items()
        if _old_value(before, key) != value
    ]
    if not changed:
        return

    user_data = session.get("user_data") or {}
    actor_id = user_data.get("id") or session.get("user_id")
    if actor_id is None:
        return
    actor_name = (
        user_data.get("global_name")
        or user_data.get("username")
        or str(actor_id)
    )

    try:
        audit = get_audit_log_manager(db_manager)
    except Exception:
        logger.warning("audit log unavailable for guild %s", guild_id, exc_info=True)
        return

    for key, value in changed:
        section = (
            "cooldowns" if key.startswith("bot_delay.") else _KEY_SECTIONS.get(key, "")
        )
        try:
            await audit.log_config_change(
                guild_id=guild_id,
                actor_id=actor_id,
                actor_name=actor_name,
                action="set",
                section=section,
                key=key,
                old_value=_old_value(before, key),
                new_value=value,
                source="dashboard",
            )
        except Exception:
            logger.warning(
                "audit entry failed for guild %s key %s", guild_id, key, exc_info=True
            )
