"""
Admin Panel Config Trees for ImperialReminder.

Defines the PanelNode config tree for the bump-reminder admin panel. The shared
engine (admin_cog + views/panel_engine) consumes this tree; only get/set/clear
accessor helpers and the tree shape are bot-specific.

Accessor contract (per PanelNode):
    get_values:   async (guild_id) -> list
    set_values:   async (guild_id, values) -> bool
    clear_values: async (guild_id) -> bool

Top-level shape follows ADMIN_PANEL_STANDARD.md 1.1 (menu when an entry groups two
or more settings, leaf when it is a single setting): Core Setup and Panel Access
Roles form the "main" cluster, with Bump Bots / Messages below the
"Feature Configurations" divider. There is no Premium section: the bot is
100% free (premium removed 2026-08-24).

The panel is admin-only: ``bindings.resolve_panel_role`` never returns "mod", so no
the engine's ``mod_allowed`` node flag was removed fleet-wide on 2026-08-06.
"""

import discord

from .panel_branding import PANEL_DESCRIPTION, PANEL_TITLE
from ..views.panel_engine import PanelNode
from ..views.base import with_support_line
from ..actions.features import panel_roles_pair
from ..permission_checks import (
    feature_permission_problems, join_permission_problems, switch_on_validator,
)
from storage.config_manager import get_guild_config_manager
from utils.holiday_art import holiday_art_enabled, set_holiday_art_enabled
from storage.log import get_logger
from storage.sub_systems.bump_config import (
    BOT_DISPLAY_NAMES,
    BUMP_BOTS,
    BUMP_BOTS_CHOICES,
    SUPPORTED_BOTS,
)

logger = get_logger("panel_configs")


# ─────────────────────────────────────────────────────────────────────────────
# Channel / role accessors
# ─────────────────────────────────────────────────────────────────────────────

async def _get_channel(guild_id: int, attr: str) -> list:
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    val = getattr(config, attr, 0)
    return [val] if val else []


async def _set_channel(guild_id: int, values: list, attr: str) -> bool:
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, attr, int(values[0]) if values else 0)


async def _clear_channel(guild_id: int, attr: str) -> bool:
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, attr, 0)


async def _set_bump_channel(guild_id: int, values: list) -> bool:
    """Save the Bump Channel. A Timers Channel that is the old Bump Channel is unset, so
    the countdown follows (unset means the Bump Channel; until 2026-12-25 this panel
    copied the Bump Channel into it, and the countdown stayed behind on a move)."""
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    updates = {"bump_channel": int(values[0]) if values else 0}
    if config.bump_channel and config.timers_channel == config.bump_channel:
        updates["timers_channel"] = 0
    return await cm.set_values(guild_id, updates)


async def _get_role(guild_id: int) -> list:
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    return [config.bump_role] if config.bump_role else []


async def _set_role(guild_id: int, values: list) -> bool:
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, "bump_role", int(values[0]) if values else 0)


async def _clear_role(guild_id: int) -> bool:
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, "bump_role", 0)


async def _create_bump_role(guild, name: str, actor):
    """Create Role for Bump Role: a role the reminder can actually ping.

    Discord creates roles unmentionable, which the reminder could only ping while
    the bot holds Mention Everyone, so this creates it mentionable and saves it (no
    ping warning is ever due for it; the engine runs no post-save hook after a
    ``create_entity``). Engine contract (``PanelNode.create_entity``):
    async (guild, name, actor) -> (entity | None, error | None); owns persistence.
    """
    try:
        role = await guild.create_role(
            name=name,
            mentionable=True,
            reason=f"Admin panel: bump role created by {actor}",
        )
    except discord.Forbidden:
        # Expected refusal the admin can fix: no support line.
        return None, "I need the **Manage Roles** permission to create a role."
    except discord.HTTPException as e:
        return None, with_support_line(f"Discord refused to create the role ({e.status}).")
    if not await _set_role(guild.id, [role.id]):
        return None, with_support_line(
            f"**@{role.name}** was created, but saving it as the Bump Role failed."
        )
    return role, None


async def _bump_role_validator(guild, values) -> str | None:
    """Refuse a bump role that could never actually ping anybody.

    Bot policy, not engine policy: the reminder renders `<@&id>` and sends it
    with a per-send AllowedMentions that allows only the configured role
    (handler.py `_delayed_send`). Discord then delivers no ping at all - while
    the text still renders - when the role is @everyone (stripped by
    `everyone=False`), integration-managed, or gone. Each of those would save
    cleanly and then remind nobody, with no error anywhere, so the pick is
    refused at save time instead.

    A role that is merely NOT MENTIONABLE is saved (owner ruling 2026-12-20,
    replacing the refusal): Discord pings it when the bot holds Mention Everyone,
    so it is a warning after the save, not a refusal
    (``_warn_unpingable_bump_role``).

    Hierarchy is deliberately NOT checked (see the node comment): the bot only
    mentions this role, it never assigns it.

    Engine contract (admin_cog select save): async (guild, values) -> an error
    string to refuse with, or None when every value is acceptable.
    """
    for rid in values:
        role = guild.get_role(int(rid))
        if role is None:
            return "Could not find that role. It may have been deleted."

        if role.is_default():
            return (
                "**@everyone** cannot be used as the bump role - the reminder "
                "would print the mention as plain text and ping nobody.\n\n"
                "Pick a normal, mentionable role instead."
            )

        if role.managed:
            return (
                f"**@{role.name}** is managed by an integration (a bot role, the "
                f"Server Booster role, or a subscription role). Discord does not "
                f"let it be made mentionable, so the reminder would ping "
                f"nobody.\n\nPick a normal, mentionable role instead."
            )

    return None


# The role is saved either way; what can fail silently is the PING. Discord only
# pings a role for the bot when the role is mentionable by everyone, or when the
# bot holds Mention Everyone where it posts (the Bump Channel). Reminders go out
# with nobody watching, so the save is the one moment an admin can be told. The
# dashboard says the same on its save (``_bump_role_ping_warning`` in
# dashboard/routers/settings.py). TheCodex's WYR ping role is the model.
def bump_role_ping_warning(guild: discord.Guild, role_id, channel_id) -> str | None:
    """The warning for a bump role the reminder would not ping, or None.

    Inputs:
        guild:      Guild the role belongs to.
        role_id:    The picked role.
        channel_id: The stored Bump Channel, or None/0 when none is set yet (the
                    bot's server-wide permissions are read instead).
    Anything that cannot be read gives no warning.
    """
    try:
        role = guild.get_role(int(role_id))
    except (TypeError, ValueError):
        return None
    if role is None or role.mentionable:
        return None
    me = getattr(guild, "me", None)
    if me is None:
        return None
    channel = None
    if channel_id:
        try:
            channel = guild.get_channel(int(channel_id))
        except (TypeError, ValueError):
            channel = None
    perms = channel.permissions_for(me) if channel else me.guild_permissions
    if getattr(perms, "mention_everyone", False):
        return None
    name = discord.utils.escape_markdown(role.name)
    return (
        # A list takes a single newline before and after it (Discord adds the gap).
        f"**@{name}** was saved, but the bump reminder will not ping it yet. "
        f"Do one of these:\n"
        f"- Allow anyone to mention the role: Server Settings > Roles > {name}, and "
        f"switch on **Allow anyone to @mention this role**.\n"
        f"- Allow the bot to mention all roles: give it **Mention @everyone, @here, "
        f"and All Roles** in the bump channel."
    )


async def _warn_unpingable_bump_role(interaction, guild_id: int, selected_values: list) -> None:
    """Bump Role post-save hook: say so when the saved role will not be pinged."""
    guild = getattr(interaction, "guild", None)
    if guild is None or not selected_values:
        return
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    warning = bump_role_ping_warning(guild, selected_values[0], config.bump_channel)
    if warning:
        await interaction.followup.send(warning, ephemeral=True)


# ─────────────────────────────────────────────────────────────────────────────
# Bump bots accessors
# ─────────────────────────────────────────────────────────────────────────────

async def _get_enabled_bots(guild_id: int) -> list:
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    return [str(b) for b in (config.enabled_bots or [])]


async def _set_enabled_bots(guild_id: int, values: list) -> bool:
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, "enabled_bots", [str(v) for v in values])


async def _get_delay(guild_id: int, bot_name: str) -> list:
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    val = config.bot_delay.get(bot_name, BUMP_BOTS.get(bot_name))
    return [str(val)] if val is not None else []


async def _set_delay(guild_id: int, values: list, bot_name: str) -> bool:
    if not values:
        return False
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, f"bot_delay.{bot_name}", int(values[0]))


async def _reconcile_after_save(interaction, guild_id: int, bot_names=None) -> None:
    """Bring running reminders and the countdown in line with what was just saved.

    Post-save hook for Enabled Bots and each cooldown. ``BumpHandler.reconcile`` is
    the one place that decides when a reminder is due (the stored bump time plus
    the cooldown saved now, the time the countdown embed shows): a changed cooldown
    moves the reminder already counting down, an unticked bot loses its pending
    reminder, and a ticked one with a cooldown still running gets one. The panel
    runs in the bot process, so this reaches the live timers. A failure here never
    undoes the save; the reminder still re-checks the settings when it fires.
    """
    client = getattr(interaction, "client", None)
    handler = client.get_cog("BumpHandler") if client is not None else None
    if handler is None:
        return
    try:
        await handler.reconcile(guild_id, bot_names)
    except Exception:
        logger.exception(f"[{guild_id}] Could not reconcile reminders after a panel save")


# ─────────────────────────────────────────────────────────────────────────────
# Messages accessors
# ─────────────────────────────────────────────────────────────────────────────

async def _get_custom_message(guild_id: int) -> list:
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    return [config.custom_message] if config.custom_message else []


async def _set_custom_message(guild_id: int, values: list) -> bool:
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, "custom_message", values[0] if values else "")


async def _clear_custom_message(guild_id: int) -> bool:
    cm = await get_guild_config_manager()
    return await cm.set_value(guild_id, "custom_message", "")


async def _get_timers_message(guild_id: int) -> list:
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    return ["on"] if config.timers_message else ["off"]


async def _set_timers_message(guild_id: int, values: list) -> bool:
    cm = await get_guild_config_manager()
    enabled = (values[0] == "on") if values else True
    return await cm.set_value(guild_id, "timers_message", enabled)




# ─────────────────────────────────────────────────────────────────────────────
# Lock computation
# ─────────────────────────────────────────────────────────────────────────────

async def _main_locked_children(guild_id: int) -> set[str]:
    """Lock Bump Bots / Messages until a bump channel is set.

    The Bump Role is optional (owner ruling 2026-12-04): reminders run without
    one and are posted with no ping, so it unlocks nothing.
    """
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild_id)
    if not config.bump_channel:
        return {"bots", "messages"}
    return set()


# ─────────────────────────────────────────────────────────────────────────────
# Core Setup
# ─────────────────────────────────────────────────────────────────────────────

# ── Switching something on re-checks the STORED channels (2026-12-17) ────────
# A channel is checked when it is picked. Nothing looked again afterwards, so a
# permission taken away later only showed in the log while reminders or the
# countdown silently stopped. Reminders run with nobody watching, so:
#   - the Core Setup page says what the bot is missing in the stored channels
#     (enforce_permissions on a menu with no switch draws the note only);
#   - ticking a bump bot is refused while the bot cannot use the Bump Channel;
#   - switching the countdown on is refused while the bot cannot use the channel
#     the countdown is posted in.
# dashboard/routers/settings.py _validate_switched_on is the same rule.

async def _validate_enabled_bots(guild: discord.Guild, values: list) -> str | None:
    """Refuse ticking a bump bot while the bot is missing a permission in the
    Bump Channel. Unticking, or saving the same bots, is never refused."""
    already = set(await _get_enabled_bots(guild.id))
    if not [v for v in values if str(v) not in already]:
        return None
    problems = await feature_permission_problems(SETUP_CONFIG.children["bump_channel"], guild)
    return join_permission_problems(problems) or None


async def _countdown_channel_problems(guild: discord.Guild) -> list[str]:
    """What the bot is missing where the countdown is posted: the Timers Channel,
    or the Bump Channel while none is set (embed_manager._resolve_timer_channel)."""
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild.id)
    key = "timers_channel" if config.timers_channel else "bump_channel"
    return await feature_permission_problems(SETUP_CONFIG.children[key], guild)


SETUP_CONFIG = PanelNode(
    key="setup",
    label="Core Setup",
    kind="menu",
    category_group="main",
    enforce_permissions=True,
    description=(
        "A **Bump Channel** is required before reminders run. The **Bump Role** "
        "is optional."
    ),
    # Picker settings open on this page, under the settings list.
    inline_pickers=True,
    children={
        "bump_channel": PanelNode(
            key="bump_channel",
            label="Bump Channel",
            kind="channel_select",
            # BumpHandler.on_message / on_message_edit return unless the message is in
            # config.bump_channel; _send_bump_reminder posts to the current bump_channel.
            description="Only bumps posted here are tracked, and reminders are sent here.",
            get_values=lambda gid: _get_channel(gid, "bump_channel"),
            set_values=_set_bump_channel,
            clear_values=lambda gid: _clear_channel(gid, "bump_channel"),
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
            # The bot's full working set in this channel: it reads bump-bot posts
            # (view), sends reminders (send - plain content only, no embed), and
            # refetches messages for WeBump's delayed edit and the empty-payload
            # fallback (read_message_history - handler.py on_message_edit/refetch).
            # embed_links is here for the countdown TIMER embed, not the reminder:
            # when timers_channel is unset (0) the embed falls back into this
            # channel (embed_manager._resolve_timer_channel, sent in
            # _delayed_update). Both refetch sites are try/except-wrapped, so a
            # missing History perm would weaken detection SILENTLY - refuse it at
            # save time instead.
            required_channel_perms=[
                "view_channel",
                "send_messages",
                "embed_links",
                "read_message_history",
            ],
        ),
        # Deliberately NO requires_role_manage on bump_role: the bot only MENTIONS
        # this role in reminders - it never assigns or edits it - and the hierarchy
        # rule would wrongly reject above-bot roles an admin may want pinged. What
        # the pick does have to be is PINGABLE, which is what the value_validator
        # guards instead (_bump_role_validator), with a warning after the save when
        # Discord would not deliver the ping (_warn_unpingable_bump_role).
        "bump_role": PanelNode(
            key="bump_role",
            label="Bump Role",
            kind="role_select",
            # _bump_role_validator above refuses @everyone and integration-managed
            # roles. A non-mentionable role is saved, with a warning when the bot also
            # lacks Mention Everyone (owner ruling 2026-12-20). Optional (owner ruling
            # 2026-12-04): Clear removes it and reminders are then posted without a ping.
            description=(
                "Optional (no role = no ping). @everyone and integration roles are "
                "refused."
            ),
            get_values=_get_role,
            set_values=_set_role,
            clear_values=_clear_role,
            value_validator=_bump_role_validator,
            post_save_hook=_warn_unpingable_bump_role,
            create_entity=_create_bump_role,
            min_values=1,
            max_values=1,
        ),
        "timers_channel": PanelNode(
            key="timers_channel",
            label="Timers Channel",
            kind="channel_select",
            # embed_manager._resolve_timer_channel falls back to the bump channel while
            # timers_channel is 0; _delayed_update runs _clear_stale_embeds, which deletes
            # a countdown left in another channel, before it posts the next one.
            description="Unset means the Bump Channel. After a move, the next countdown post deletes the old one.",
            get_values=lambda gid: _get_channel(gid, "timers_channel"),
            set_values=lambda gid, vals: _set_channel(gid, vals, "timers_channel"),
            clear_values=lambda gid: _clear_channel(gid, "timers_channel"),
            # Only the bot posts the countdown, so an announcement channel is
            # offered too. The Bump Channel stays text only: members run the
            # bump commands there. dashboard/routers/settings.py
            # _CHANNEL_TYPES mirrors both.
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            min_values=1,
            max_values=1,
            # Countdown embed lifecycle: send the new embed (send + embed) and
            # fetch-then-delete the previous one (read_message_history -
            # embed_manager._delayed_update). Without History the old embed cannot
            # be fetched, so stale countdowns pile up with only a warning log -
            # refuse the channel at save time instead.
            required_channel_perms=[
                "view_channel",
                "send_messages",
                "embed_links",
                "read_message_history",
            ],
        ),
    },
)


# ─────────────────────────────────────────────────────────────────────────────
# Bump Bots
# ─────────────────────────────────────────────────────────────────────────────

def _bot_label(bot_name: str) -> str:
    return BOT_DISPLAY_NAMES.get(bot_name, bot_name.capitalize())


def _cooldown_choices(bot_name: str) -> dict:
    return BUMP_BOTS_CHOICES.get(
        bot_name, {f"{BUMP_BOTS[bot_name] // 60} Minutes": BUMP_BOTS[bot_name]}
    )


# Bots whose listing site offers one cooldown only. A picker with a single option
# changes nothing, so these are shown as read-only text on the Cooldowns page
# instead (owner ruling 2026-12-04); their stored value is never written here.
_FIXED_COOLDOWN_BOTS = [b for b in SUPPORTED_BOTS if len(_cooldown_choices(b)) <= 1]


def _duration_text(seconds) -> str:
    """7200 -> "2 hours", 3600 -> "1 hour", 5400 -> "90 minutes"."""
    seconds = int(seconds or 0)
    if seconds and seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} hour" if hours == 1 else f"{hours} hours"
    minutes = seconds // 60
    return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"


_COOLDOWNS_INTRO = (
    "Per-bot reminder cooldowns. A change also moves the reminder already counting "
    "down for that bot, and the countdown embed."
)


def _cooldowns_text(delays: dict) -> str:
    fixed = ", ".join(
        f"{_bot_label(b)} {_duration_text(delays.get(b, BUMP_BOTS[b]))}"
        for b in _FIXED_COOLDOWN_BOTS
    )
    if not fixed:
        return _COOLDOWNS_INTRO
    return f"{_COOLDOWNS_INTRO}\n\n**Set by the listing site, nothing to choose:** {fixed}."


async def _cooldowns_description(guild) -> str:
    """The Cooldowns page text, with each fixed bot's cooldown as this server stores it."""
    cm = await get_guild_config_manager()
    config = await cm.get_config(guild.id)
    return _cooldowns_text(config.bot_delay or {})


def _build_cooldown_children() -> dict:
    """One option_select node per bot that offers a choice, for the Cooldowns submenu.

    Bots with a single cooldown get no picker (see _FIXED_COOLDOWN_BOTS).
    """
    children: dict[str, PanelNode] = {}
    for bot_name in SUPPORTED_BOTS:
        if bot_name in _FIXED_COOLDOWN_BOTS:
            continue
        choices = _cooldown_choices(bot_name)
        options = [(str(secs), label) for label, secs in choices.items()]
        children[f"cd_{bot_name}"] = PanelNode(
            key=f"cd_{bot_name}",
            label=_bot_label(bot_name),
            kind="option_select",
            # No note: the label names the bot, the Cooldowns menu says what this
            # sets, and each option is the cooldown itself.
            description="",
            options=options,
            get_values=lambda gid, b=bot_name: _get_delay(gid, b),
            set_values=lambda gid, vals, b=bot_name: _set_delay(gid, vals, b),
            post_save_hook=lambda i, gid, vals, b=bot_name: _reconcile_after_save(i, gid, [b]),
            min_values=1,
            max_values=1,
        )
    return children


BOTS_CONFIG = PanelNode(
    key="bots",
    label="Bump Bots",
    kind="menu",
    category_group="feature",
    description="Choose which bump bots to track and tune each one's reminder cooldown.",
    # Picker settings open on this page, under the settings list.
    inline_pickers=True,
    children={
        "enabled_bots": PanelNode(
            key="enabled_bots",
            label="Enabled Bots",
            kind="option_select",
            # _reconcile_after_save -> BumpHandler.reconcile cancels the pending reminder
            # of an unticked bot and starts one for a ticked bot whose cooldown is still
            # running; _send_bump_reminder also re-reads enabled_bots when it comes due.
            description="Unticking cancels that bot's reminder; ticking it back restarts one if its cooldown still runs.",
            options=[(b, _bot_label(b)) for b in SUPPORTED_BOTS],
            get_values=_get_enabled_bots,
            set_values=_set_enabled_bots,
            value_validator=_validate_enabled_bots,
            post_save_hook=lambda i, gid, vals: _reconcile_after_save(i, gid),
            min_values=0,
            max_values=len(SUPPORTED_BOTS),
        ),
        "cooldowns": PanelNode(
            key="cooldowns",
            label="Cooldowns",
            kind="menu",
            # Each picker's post_save_hook reconciles that bot's running reminder and
            # the countdown (BumpHandler.reconcile). The fixed cooldowns are read-only
            # text, drawn live from this server's stored values.
            description=_cooldowns_text({}),
            async_description=_cooldowns_description,
            # Picker settings open on this page, under the settings list.
            inline_pickers=True,
            children=_build_cooldown_children(),
        ),
    },
)


# ─────────────────────────────────────────────────────────────────────────────
# Messages
# ─────────────────────────────────────────────────────────────────────────────

MESSAGES_CONFIG = PanelNode(
    key="messages",
    label="Messages",
    kind="menu",
    category_group="feature",
    description="Customize reminder text and the live timer embed.",
    # Picker settings open on this page, under the settings list.
    inline_pickers=True,
    children={
        "custom_message": PanelNode(
            key="custom_message",
            label="Custom Reminder Message",
            kind="modal_input",
            description=(
                "Optional wording that replaces the standard reminder. Placeholders: "
                "`{bump_role}` (the role mention) and `{bots}` (the bots due). "
                "**Leave out `{bump_role}` and the reminder pings nobody.** "
                "Leave empty to go back to the standard reminder."
            ),
            modal_title="Custom Reminder Message",
            modal_label="Message",
            modal_placeholder="Time to bump {bots}! {bump_role} (no {bump_role} = no ping)",
            modal_min_length=0,
            modal_max_length=500,
            modal_paragraph=True,
            modal_required=False,
            get_values=_get_custom_message,
            set_values=_set_custom_message,
            clear_values=_clear_custom_message,
        ),
        "timers_message": PanelNode(
            key="timers_message",
            label="Show Timer Embed",
            kind="option_select",
            # embed_manager._delayed_update returns before deleting or posting anything
            # while timers_message is off, so a countdown already posted is left as is.
            description="Off stops posting the countdown. One already posted is left in place.",
            options=[("on", "On (Default)"), ("off", "Off")],
            get_values=_get_timers_message,
            set_values=_set_timers_message,
            value_validator=switch_on_validator(
                _get_timers_message, _countdown_channel_problems, on_value="on",
            ),
            min_values=1,
            max_values=1,
        ),
    },
)




# ─────────────────────────────────────────────────────────────────────────────
# Panel Access Roles (engine panel_roles_pair over roles.admin_role_ids)
# ─────────────────────────────────────────────────────────────────────────────

# One setting, so it is a top-level LEAF, not a single-child wrapper menu
# (ADMIN_PANEL_STANDARD.md 1.1). The panel and the dashboard are admin-only, there
# is no Mod tier. str_ids=True: the dashboard already stores
# roles.admin_role_ids as string snowflakes; keep one storage convention.
# Changing panel access requires Manage Server (the builder's default pre_check is
# the engine manage_guild_pre_check), so a delegated admin cannot widen access.
ACCESS_ROLES_CONFIG = panel_roles_pair(
    admin_key="panel_access_roles",
    admin_description=(
        "Roles that may open `/admin panel` and the dashboard; Manage Server "
        "always has access."
    ),
    str_ids=True,
)["panel_access_roles"]
ACCESS_ROLES_CONFIG.category_group = "main"


# ─────────────────────────────────────────────────────────────────────────────
# Holiday artwork
# ─────────────────────────────────────────────────────────────────────────────
# The per-server switch for the holiday versions of the bot's pictures
# (utils/holiday_art.py). A top-level leaf, so ``blurb`` is its dashboard select option
# (100-char cap). Not locked behind Core Setup: /help and /privacy carry pictures on a
# server that has set nothing up.

async def _get_holiday_art(guild_id: int) -> list:
    return ["true" if await holiday_art_enabled(guild_id) else "false"]


async def _set_holiday_art(guild_id: int, values: list) -> bool:
    enabled = values[0] == "true" if values else True
    return await set_holiday_art_enabled(guild_id, enabled)


async def _holiday_art_customized(guild_id: int) -> bool:
    return not await holiday_art_enabled(guild_id)


HOLIDAY_ART_CONFIG = PanelNode(
    key="holiday_art",
    label="Holiday Artwork",
    kind="option_select",
    blurb="Show Halloween, Christmas and New Year pictures on their dates.",
    description=(
        "My pictures change for the holidays: Halloween all of October, Christmas "
        "from December 1 to 25, and New Year from December 26 to January 3. "
        "Choose **Off** to keep the standard pictures all year in this server."
    ),
    options=[("true", "On"), ("false", "Off")],
    get_values=_get_holiday_art,
    set_values=_set_holiday_art,
    is_customized=_holiday_art_customized,
    min_values=1,
    max_values=1,
    category_group="main",
)


# ─────────────────────────────────────────────────────────────────────────────
# Top-level panel tree
# ─────────────────────────────────────────────────────────────────────────────

MAIN_PANEL = PanelNode(
    key="main",
    label=PANEL_TITLE,
    kind="menu",
    description=PANEL_DESCRIPTION,
    locked_children=_main_locked_children,
    lock_reason=(
        "Finish **Core Setup** first - set a **Bump Channel**, then this section "
        "unlocks."
    ),
    children={
        # ── Main Configurations ───────────────────────────────────────
        "setup": SETUP_CONFIG,
        "panel_access_roles": ACCESS_ROLES_CONFIG,
        "holiday_art": HOLIDAY_ART_CONFIG,

        # ── Feature Configurations ────────────────────────────────────
        "bots": BOTS_CONFIG,
        "messages": MESSAGES_CONFIG,
    },
)
