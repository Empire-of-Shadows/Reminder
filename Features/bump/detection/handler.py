import asyncio
import json
import re
import time
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands

from Features.bump.detection.success_match import is_bump_success, why_not_bump_success
from Features.bump.display.embed_manager import TimerEmbedManager
from Features.core.guild_scope import cached_guild_channel, guild_role_ids, resolve_guild_channel
from Features.time_handler import Rearm
from storage.sub_systems.bump_config import (
    DISBOARD_ID, DISBOARD_KEYWORD, TWO, Bump4You, BUMP4YOU_ID, BUMPIT_ID,
    BUMPIT_SUCCESS_KEYWORD, ONE, BUMP_BOTS, WEBUMP_ID, WEBUMP_SUCCESS,
    BUMP_BOTS_INFO, BOT_DISPLAY_NAMES, BUMP_BOTS_CHOICES
)
from storage.config_manager import ConfigReadError
from storage.log import get_logger
from storage.permissions.guard import clear_incident, guarded
from admin.setup_notice import setup_notice_embed
from utils.assets import REMINDER_ART, SETUP_ART, send_with_art

logger = get_logger("BumpHandler")

# Keep normalization simple and safe for Unicode
_ZWSP_RE = re.compile(r"[\u200B-\u200D\uFEFF]")

# How long to stay quiet after telling a guild it is not set up. Long enough that
# the notice can never read as nagging, short enough that a server which comes
# back to it tomorrow is reminded rather than left guessing.
_SETUP_NUDGE_INTERVAL = 24 * 60 * 60

# How far a running reminder may sit from the time the current settings give before
# reconcile() moves it. A timer is scheduled with up to 3 seconds of jitter (late,
# never early) and bump timestamps are whole seconds, so anything inside this is the
# same reminder.
_RECONCILE_TOLERANCE = 5.0

# How often the bot re-checks its running reminders against the stored settings. The
# dashboard is a separate process, so this sweep is how a dashboard change reaches a
# reminder already counting down. With the 30 second config cache, a change lands within
# about 90 seconds. When a change stream is live (2026-12-05) a dashboard save also wakes
# the sweep early (``request_sweep``) and drops the cached config, so it lands within
# a couple of seconds instead.
_RECONCILE_SWEEP_INTERVAL = 60.0

# How long a woken sweep waits before its pass, so a burst of saves (one per section,
# or several fields at once) makes one extra pass rather than one per change.
_SWEEP_WAKE_SETTLE = 1.0

# Changes the bot writes itself into a server's settings document, which must not wake
# the sweep: bump times and sent/skipped markers under ``timestamps``, the countdown
# message id stored per channel as ``timer_message_<channel id>`` (top level; the
# ``extra_data.`` spelling is accepted too), the ``updated_at`` stamp every write
# carries, and the leave tombstone ``pending_purge_at`` (Features/core/guild_retention.py,
# written when the bot leaves a server and cleared when it is invited back).
_OWN_WRITE_PREFIXES = ("timestamps.", "timer_message_", "extra_data.timer_message_")
_OWN_WRITE_FIELDS = frozenset({"timestamps", "updated_at", "pending_purge_at"})


def is_own_write(change) -> bool:
    """True for a change event that only touched what the bot writes itself.

    Only an ``update`` qualifies: an insert, replace, delete or the engine's
    ``resync`` after a stream outage always counts as a settings change.
    """
    if not isinstance(change, dict) or change.get("operationType") != "update":
        return False
    desc = change.get("updateDescription") or {}
    if desc.get("truncatedArrays"):
        return False
    touched = list((desc.get("updatedFields") or {}).keys()) + list(desc.get("removedFields") or [])
    return all(path in _OWN_WRITE_FIELDS or path.startswith(_OWN_WRITE_PREFIXES) for path in touched)


def reminder_settings_guild(change) -> int | None:
    """The server whose Enabled Bots or cooldowns a change event touched, else None.

    These are the two settings the panel reconciles in full after a save, so a dashboard
    save of either gets the same (2026-12-28).
    """
    if not isinstance(change, dict):
        return None
    guild_id = str((change.get("documentKey") or {}).get("_id") or "")
    if not guild_id.isdigit():
        return None
    if change.get("operationType") == "update":
        desc = change.get("updateDescription") or {}
        touched = list((desc.get("updatedFields") or {}).keys()) + list(desc.get("removedFields") or [])
        touched += [t.get("field", "") for t in desc.get("truncatedArrays") or []]
        if not any(path.split(".", 1)[0] in ("enabled_bots", "bot_delay") for path in touched):
            return None
    elif change.get("operationType") not in ("insert", "replace"):
        return None
    return int(guild_id)


# The longest cooldown any bump bot offers. A remembered switched-off reminder (see
# _remember_switched_off) is forgotten once this long has passed since its bump, even
# when its server can no longer be read: by then it is overdue under any cooldown, and
# the sweep never fires an overdue reminder.
_LONGEST_COOLDOWN = max(
    [int(v) for v in BUMP_BOTS.values()]
    + [int(v) for choices in BUMP_BOTS_CHOICES.values() for v in choices.values()]
)

# When a reminder comes due but the server's settings cannot be read (a database
# outage), it waits this long and tries again rather than being dropped.
_CONFIG_RETRY_DELAY = 30.0

# Waits between attempts to store a bump time the database refused.
_BUMP_SAVE_RETRY_DELAYS = (5, 15, 60, 300)


def _shortest_cooldown(bot_name: str, default: int) -> int:
    """The shortest cooldown this bump bot offers (its default when it offers one choice)."""
    choices = [int(v) for v in (BUMP_BOTS_CHOICES.get(bot_name) or {}).values()]
    return min(choices) if choices else int(default)

class BumpHandler(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.channel_queues = defaultdict(list)
        self.channel_tasks = {}
        self.embed_manager = TimerEmbedManager(bot)
        # Track processed bumps: (guild_id, bot_name) -> timestamp
        self._processed_bumps = {}
        self._bump_cooldown = 5.0  # seconds to ignore duplicate bump detections
        # Guilds already told they are unconfigured: guild_id -> timestamp.
        # In memory on purpose - a restart costing one extra nudge is a better
        # trade than a database write on a path that exists to be rare.
        self._setup_nudged = {}
        # Guilds already told a bump came from a bot they have not ticked:
        # guild_id -> timestamp. Same once-a-day rule and the same reasoning.
        self._untracked_nudged = {}
        # Bump times the database refused, still being retried: (guild_id, bot_name) -> task.
        self._bump_save_retries = {}
        # The one settings sweep task (start_reconcile_sweep), None until boot starts it.
        self._sweep_task = None
        # Set by request_sweep() to run the next pass early (a dashboard save seen on
        # the change stream); the loop clears it before each pass.
        self._sweep_wake = asyncio.Event()
        # Servers whose Enabled Bots or cooldowns were just saved: the next pass
        # reconciles every bot there, as a panel save does.
        self._settings_changed = set()
        # Reminders cancelled because their bot was switched off while still counting
        # down: (guild_id, bot_name) -> {"stamp": bump timestamp, "due": unix time it
        # was due}. In memory on purpose: a restart rebuilds from stored state anyway.
        self._switched_off = {}

    async def cog_unload(self):
        """Stop the settings sweep and cancel pending 10s batch-send tasks so reload/shutdown never orphans them."""
        sweep = self.cancel_reconcile_sweep()
        if sweep is not None:
            await asyncio.gather(sweep, return_exceptions=True)
            logger.info("Stopped the reminder settings sweep on unload")
        tasks = list(self.channel_tasks.values()) + list(self._bump_save_retries.values())
        self.channel_tasks.clear()
        self._bump_save_retries.clear()
        self.channel_queues.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
            logger.info(f"Cancelled {len(tasks)} pending reminder task(s) on unload")

    def _resolve_bot_info(self, *, author_id: int | None, webhook_id: int | None, application_id: int | None):
        """
        Resolve (bot_name, delay) for a known bump bot using author_id, webhook_id, or application_id.
        """
        if author_id and author_id in BUMP_BOTS_INFO:
            return BUMP_BOTS_INFO[author_id]
        if webhook_id and webhook_id in BUMP_BOTS_INFO:
            return BUMP_BOTS_INFO[webhook_id]
        if application_id and application_id in BUMP_BOTS_INFO:
            return BUMP_BOTS_INFO[application_id]
        return None

    @staticmethod
    def _from_a_member(message) -> bool:
        """True for a message a person wrote. Members chat in the bump channel too; their
        messages are left alone before anything of them is read or logged."""
        return getattr(message, "webhook_id", None) is None and not getattr(message.author, "bot", False)

    def _setup_nudge_due(self, guild_id: int) -> bool:
        """Cheap pre-check: is this guild outside its nudge cooldown?

        Read-only, so it can gate the text extraction before the real claim in
        ``_maybe_nudge_unconfigured`` decides to send.
        """
        last = self._setup_nudged.get(guild_id)
        return last is None or (time.time() - last) >= _SETUP_NUDGE_INTERVAL

    async def _maybe_nudge_unconfigured(self, message, config) -> None:
        """Tell a server that bumped but never finished setup why nothing happened.

        Without this the bot is completely silent before setup: no bump channel is
        configured, so no channel ever matches and the guild gets no reminders and
        no explanation. This fires only on a real success message from a bot we
        recognise by id (keywords alone can never trigger it, same forgery rule as
        detection), and at most once per guild per day so it can never become spam.
        """
        guild = message.guild
        now = time.time()

        last = self._setup_nudged.get(guild.id)
        if last is not None and now - last < _SETUP_NUDGE_INTERVAL:
            return

        # Checked before the slot is claimed: a channel the notice cannot be posted in
        # must not use up the day for one where it can.
        perms = message.channel.permissions_for(guild.me)
        if not (perms.send_messages and perms.embed_links):
            logger.info(
                f"[{guild.id}] Skipping setup nudge in channel {message.channel.id} - "
                "missing Send Messages or Embed Links"
            )
            return

        # Claim the slot before anything is awaited, so two bumps landing together
        # cannot both get through and double-post.
        self._setup_nudged[guild.id] = now

        # Opportunistic prune - the map only grows on unconfigured guilds, but it
        # should not grow forever.
        if len(self._setup_nudged) > 1000:
            cutoff = now - _SETUP_NUDGE_INTERVAL
            for gid, ts in list(self._setup_nudged.items()):
                if ts < cutoff:
                    self._setup_nudged.pop(gid, None)

        try:
            embed = await setup_notice_embed(
                guild,
                what="bump reminders",
                path="Core Setup",
                detail=(
                    "I saw that bump, but I am not set up here yet, so no reminder "
                    "was scheduled. Set a **Bump Channel** and I will start reminding "
                    "you. A **Bump Role** is optional: set one if the reminder should "
                    "ping it."
                ),
                title="Bump Detected - Setup Required",
            )
            await send_with_art(message.channel, SETUP_ART, embed=embed)
            logger.info(f"[{guild.id}] Sent setup nudge after an unconfigured bump")
        except discord.Forbidden:
            logger.info(f"[{guild.id}] Forbidden sending setup nudge")
        except discord.HTTPException as e:
            logger.warning(f"[{guild.id}] Failed to send setup nudge: {e}")

    async def _maybe_nudge_untracked(self, message, bot_name: str) -> None:
        """Tell a server that a bump came from a listing bot it has not ticked.

        Detection only times the bots in Enabled Bots, and a new server starts with
        none, so a server that finished Core Setup and bumped would otherwise hear
        nothing at all. Same rules as the setup nudge: only a real success message
        from a bot recognised by id, only in the server's own bump channel, and at
        most once per server per day. It is a channel message answering that
        server's own bump - never a DM (Discord Developer Policy, 2024-07-08).
        """
        guild = message.guild
        now = time.time()
        last = self._untracked_nudged.get(guild.id)
        if last is not None and now - last < _SETUP_NUDGE_INTERVAL:
            return
        perms = message.channel.permissions_for(guild.me)
        if not (perms.send_messages and perms.embed_links):
            logger.info(
                f"[{guild.id}] Skipping untracked-bot notice in channel {message.channel.id} - "
                "missing Send Messages or Embed Links"
            )
            return
        self._untracked_nudged[guild.id] = now

        if len(self._untracked_nudged) > 1000:
            cutoff = now - _SETUP_NUDGE_INTERVAL
            for gid, ts in list(self._untracked_nudged.items()):
                if ts < cutoff:
                    self._untracked_nudged.pop(gid, None)

        name = BOT_DISPLAY_NAMES.get(bot_name, bot_name.capitalize())
        try:
            embed = await setup_notice_embed(
                guild,
                what=f"reminders for {name}",
                path="Bump Bots -> Enabled Bots",
                detail=(
                    f"I saw that {name} bump, but {name} is not ticked in Enabled Bots, "
                    f"so no reminder was scheduled. Tick it and I will start reminding you."
                ),
                title="Bump Detected - Bot Not Tracked",
            )
            await send_with_art(message.channel, SETUP_ART, embed=embed)
            logger.info(f"[{guild.id}] Sent untracked-bot notice for {bot_name}")
        except discord.Forbidden:
            logger.info(f"[{guild.id}] Forbidden sending untracked-bot notice")
        except discord.HTTPException as e:
            logger.warning(f"[{guild.id}] Failed to send untracked-bot notice: {e}")

    def _is_bump_recently_processed(self, guild_id: int, bot_name: str) -> bool:
        """
        Check if this bump was recently processed to prevent duplicate handling.
        """
        current_time = time.time()

        # Clean up old entries (older than 60 seconds)
        old_keys = [k for k, v in self._processed_bumps.items() if current_time - v > 60]
        for old_key in old_keys:
            self._processed_bumps.pop(old_key, None)

        key = (guild_id, bot_name)
        # Check if this bump was recently processed
        if key in self._processed_bumps:
            last_processed = self._processed_bumps[key]
            if current_time - last_processed < self._bump_cooldown:
                logger.debug(
                    f"[{guild_id}] Skipping duplicate {bot_name} bump detection "
                    f"(last processed {current_time - last_processed:.1f}s ago)"
                )
                return True

        # Mark this bump as processed
        self._processed_bumps[key] = current_time
        return False

    @commands.Cog.listener()
    async def on_message(self, message):
        if not message.guild or self._from_a_member(message):
            return

        try:
            config = await self.bot.guild_config_manager.get_config(message.guild.id, strict=True)
        except ConfigReadError as e:
            # A default config would read as "not set up" and could post the setup
            # notice into a server that is set up. Only a bump bot's message is worth
            # a log line here.
            if self._resolve_bot_info(author_id=getattr(message.author, "id", None),
                                      webhook_id=getattr(message, "webhook_id", None),
                                      application_id=None):
                logger.warning(f"[{message.guild.id}] Could not read settings for a bump bot message ({e})")
            return
        if not config:
            return

        # Resolve via author or webhook (for application webhook posts). This is a
        # dict lookup on an id, so it is cheap enough to run before the channel
        # check - which lets an unconfigured guild still be recognised below
        # without paying for text extraction on every message in the server.
        bot_info = self._resolve_bot_info(
            author_id=getattr(message.author, "id", None),
            webhook_id=getattr(message, "webhook_id", None),
            application_id=None,
        )

        if not config.bump_channel:
            # Never configured: no channel can match, so the guild would otherwise
            # get silence forever. Speak up once when a real bump lands.
            if bot_info and self._setup_nudge_due(message.guild.id):
                text = await self.extract_all_text(message, allow_refetch=True)
                if is_bump_success(bot_info[0], text):
                    await self._maybe_nudge_unconfigured(message, config)
            return

        if message.channel.id != config.bump_channel:
            return

        enabled_bots = config.enabled_bots

        # Try to grab all text (embeds + content + components); if nothing found, refetch once
        text = await self.extract_all_text(message, allow_refetch=True)
        # Only bots get this far (_from_a_member). INFO names the sender, which is how
        # an untracked listing bot's id is found; the text itself is DEBUG-only.
        logger.info(
            f"[on_message] Guild={message.guild.id} Channel={message.channel.id} "
            f"Author={message.author.id} WebhookID={getattr(message, 'webhook_id', None)} "
            f"BumpBot={bot_info[0] if bot_info else None} TextLen={len(text)}"
        )
        logger.debug(f"[on_message] Extracted text for {message.id}: '{text}'")

        if bot_info:
            bot_name, delay = bot_info
            reason = why_not_bump_success(bot_name, text)
            if reason is not None:
                # No message content here: only which bot and why, so a success phrase
                # that no longer matches a bump bot's wording shows up in the logs.
                logger.info(f"[on_message] Guild={message.guild.id} {bot_name} message not read as a bump: {reason}")
            else:
                if bot_name not in enabled_bots:
                    await self._maybe_nudge_untracked(message, bot_name)
                    return
                # Check for duplicate detection
                if self._is_bump_recently_processed(message.guild.id, bot_name):
                    return
                await self.handle_bump_success(message, bot_name, delay)

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if not after.guild or self._from_a_member(after):
            return

        try:
            config = await self.bot.guild_config_manager.get_config(after.guild.id, strict=True)
        except ConfigReadError as e:
            if self._resolve_bot_info(author_id=getattr(after.author, "id", None),
                                      webhook_id=getattr(after, "webhook_id", None),
                                      application_id=None):
                logger.warning(f"[{after.guild.id}] Could not read settings for an edited bump bot message ({e})")
            return
        if not config:
            return
        # No Bump Channel yet: a bump that only shows after an edit (WeBump) still gets
        # the setup notice, as on_message gives it.
        unconfigured = not config.bump_channel
        if not unconfigured and after.channel.id != config.bump_channel:
            return

        enabled_bots = config.enabled_bots

        # Resolve via author or webhook for edited message
        bot_info = self._resolve_bot_info(
            author_id=getattr(after.author, "id", None),
            webhook_id=getattr(after, "webhook_id", None),
            application_id=None,
        )

        if unconfigured and not (bot_info and self._setup_nudge_due(after.guild.id)):
            return

        # --- Always refetch if it's WeBump ---
        if bot_info and bot_info[0] == "webump":
            try:
                after = await after.channel.fetch_message(after.id)
                logger.debug(f"Force-refetch WeBump message {after.id}")
            except Exception as e:
                logger.warning(f"Failed to refetch after edit for {after.id}: {e}")

        after_text = await self.extract_all_text(after, allow_refetch=False)

        # Same rule as on_message: the text is DEBUG-only.
        logger.info(
            f"[on_message_edit] Guild={after.guild.id} Channel={after.channel.id} Author={after.author.id} "
            f"WebhookID={getattr(after, 'webhook_id', None)} "
            f"BumpBot={bot_info[0] if bot_info else None} TextLen={len(after_text)}"
        )
        logger.debug(f"[on_message_edit] Extracted text for {after.id}: '{after_text}'")

        if bot_info:
            bot_name, delay = bot_info
            reason = why_not_bump_success(bot_name, after_text)
            if reason is not None:
                logger.info(f"[on_message_edit] Guild={after.guild.id} {bot_name} edit not read as a bump: {reason}")
            else:
                # Only an edit that TURNS a message into a success is a bump (WeBump
                # posts empty, then edits). Discord also sends this event when a message
                # is pinned or its embed hidden, so without this check pinning an old
                # success message hours later re-recorded the bump at that moment.
                before_text = await self.extract_all_text(before, allow_refetch=False)
                if is_bump_success(bot_name, before_text):
                    logger.debug(f"[on_message_edit] {after.id} already read as a success; not a new bump")
                    return
                if unconfigured:
                    await self._maybe_nudge_unconfigured(after, config)
                    return
                if bot_name not in enabled_bots:
                    await self._maybe_nudge_untracked(after, bot_name)
                    return
                # Check for duplicate detection
                if self._is_bump_recently_processed(after.guild.id, bot_name):
                    return
                await self.handle_bump_success(after, bot_name, delay)

    async def handle_bump_success(self, message, bot_name, delay):
        try:
            bot_name = bot_name.lower()
            logger.info(f"[{message.guild.id}] {bot_name.capitalize()} bump detected.")
            from Features.usage_tracking import record_feature
            record_feature(self.bot, message.guild.id, "bumps", "detected")

            # Save bump timestamp using the new config manager
            saved = await self._save_bump_time(message.guild.id, bot_name, int(time.time()))

            try:
                if not saved:
                    raise ConfigReadError("the bump time is not stored yet")
                config = await self.bot.guild_config_manager.get_config(message.guild.id, strict=True)
            except ConfigReadError as e:
                # The settings read back failed, or they do not hold this bump yet (its
                # save is being retried). Drawing the countdown from a default config would wipe it, so skip that, and arm the
                # reminder for the SHORTEST wait this bot offers: when it fires, the
                # reminder re-reads the real cooldown and waits out the rest (Rearm).
                wait = _shortest_cooldown(bot_name, delay)
                logger.warning(
                    f"[{message.guild.id}] Could not read settings after the {bot_name} bump ({e}); "
                    f"arming the reminder for {wait}s, it re-checks the cooldown when it fires"
                )
                self._supersede_pending_reminder(message.guild.id, message.channel.id, bot_name)
                asyncio.create_task(self.schedule_reminder(message.channel, wait, 0, bot_name))
                return
            if not config:
                logger.warning(f"[{message.guild.id}] No configuration found for the guild.")
                return

            # A server's first bump for this service has no `{bot}_reminded` marker yet, and
            # the boot reschedule reads a missing marker as "a document older than the
            # marker, assume it was announced" - so a first reminder that came due while the
            # bot was down was silently lost (found 2026-11-22). Recording 0 ("nothing
            # reminded yet") lets a restart fire it like any other missed reminder.
            reminded_key = f"{bot_name}_reminded"
            if reminded_key not in (config.timestamps or {}):
                await self.bot.guild_config_manager.set_value(
                    message.guild.id, f"timestamps.{reminded_key}", 0
                )
                config.timestamps[reminded_key] = 0

            bot_delay = config.bot_delay.get(bot_name, delay)
            logger.info(f"[{message.guild.id}] Fetched custom delay for {bot_name}: {bot_delay} seconds.")

            active_timers, expired_timers = await self.get_timers(config)

            role_id = config.bump_role
            # after_bump: this repost carries the detected crest (utils/assets.py).
            await self.embed_manager.schedule_embed_update(
                message.guild.id, message.channel.id, role_id, active_timers, expired_timers,
                after_bump=True,
            )

            self._supersede_pending_reminder(message.guild.id, message.channel.id, bot_name)
            logger.info(f"[{message.guild.id}] Scheduling {bot_name} reminder in {bot_delay:.2f} seconds.")
            asyncio.create_task(self.schedule_reminder(message.channel, bot_delay, role_id, bot_name))

        except Exception as e:
            logger.error(f"[{message.guild.id}] Error handling bump success: {e}", exc_info=True)

    async def _save_bump_time(self, guild_id: int, bot_name: str, stamp: int) -> bool:
        """Store when this bot was bumped. False when the database refused the write; it is
        then retried in the background, because a reminder judged against the previous
        bump would be dropped as already sent."""
        earlier = self._bump_save_retries.pop((guild_id, bot_name), None)
        if earlier is not None:
            earlier.cancel()  # An older bump must not overwrite this one.
        if await self.bot.guild_config_manager.set_value(
            guild_id, f"timestamps.{bot_name}_timestamp", stamp
        ):
            logger.info(f"[{guild_id}] Saved bump timestamp for {bot_name} successfully.")
            return True
        logger.error(f"[{guild_id}] Could not save the {bot_name} bump time; retrying in the background")
        self._bump_save_retries[(guild_id, bot_name)] = asyncio.create_task(
            self._retry_bump_save(guild_id, bot_name, stamp)
        )
        return False

    async def _retry_bump_save(self, guild_id: int, bot_name: str, stamp: int) -> None:
        for delay in _BUMP_SAVE_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if await self.bot.guild_config_manager.set_value(
                guild_id, f"timestamps.{bot_name}_timestamp", stamp
            ):
                self._bump_save_retries.pop((guild_id, bot_name), None)
                logger.info(f"[{guild_id}] Saved the {bot_name} bump time on a later attempt")
                await self.refresh_countdown(guild_id)
                return
        self._bump_save_retries.pop((guild_id, bot_name), None)
        logger.error(f"[{guild_id}] Gave up saving the {bot_name} bump time; its reminder may not be sent")

    def _supersede_pending_reminder(self, guild_id: int, channel_id: int, bot_name: str) -> None:
        """Drop the reminder still pending for this service's PREVIOUS bump.

        A new bump answers that reminder. ``run_timer`` keeps an existing timer that
        fires earlier than a new one (right for a restart re-running the same bump), so
        a member who bumped in the seconds before the last reminder fired kept the old
        timer: it pinged "time to bump again" straight after the bump, marked the new
        bump as reminded, and the new bump got no reminder at all. The same goes for a
        reminder already fired and waiting out the 10 second batch window.
        """
        queued = self.channel_queues.get(channel_id)
        if queued:
            self.channel_queues[channel_id] = [(r, b) for r, b in queued if b != bot_name]
        # Same guard as GuildLifecycleManager.on_guild_remove.
        timer_handler = getattr(self.bot, "timer_handler", None)
        if timer_handler is None:
            return
        # Any channel: the old timer is keyed by the bump channel in force at its bump.
        for timer in timer_handler.list_timers():
            if (timer["guild_id"] == guild_id and timer["timer_type"] == "bump"
                    and timer["name"] == bot_name):
                timer_handler.cancel_timer(timer["timer_id"])

    async def get_timers(self, config):
        active_timers = []
        expired_timers = []
        # Only the bots the server ticked. Falling back to every bot when the list is
        # empty rebuilt reminders on restart for bots nobody tracks any more.
        enabled_bots = config.enabled_bots or []
        now = time.time()

        for bot_name in enabled_bots:
            delay = config.bot_delay.get(bot_name, BUMP_BOTS.get(bot_name, 7200))
            timestamp = config.timestamps.get(f"{bot_name}_timestamp", 0)
            if timestamp:
                remaining = delay - (now - timestamp)
                if remaining > 0:
                    active_timers.append((bot_name, int(timestamp + delay)))
                else:
                    expired_timers.append(bot_name)

        return active_timers, expired_timers

    # -- one source of truth for when a reminder is due (2026-12-04) ------------------
    #
    # The countdown embed draws "bump timestamp + the cooldown saved now" (get_timers),
    # while a running reminder fires when it was armed to. Before this, changing a
    # cooldown left the two disagreeing until the next bump. Everything below computes
    # the due time the same way get_timers does, and reconcile() moves any running
    # reminder that disagrees with it.

    @staticmethod
    def _cooldown(config, bot_name: str) -> int:
        """The cooldown saved for this bot now (same default as get_timers)."""
        return int(config.bot_delay.get(bot_name, BUMP_BOTS.get(bot_name, 7200)))

    def _seconds_until_due(self, config, bot_name: str) -> float:
        """Seconds until this bot's reminder is due under the current settings.

        Zero or less when it is due now. A bot with no recorded bump has nothing to
        wait for, so it reads as due (the caller decides whether anything is owed).
        """
        stamp = int((config.timestamps or {}).get(f"{bot_name}_timestamp", 0) or 0)
        if not stamp:
            return 0.0
        return stamp + self._cooldown(config, bot_name) - time.time()

    @staticmethod
    def _already_reminded(config, bot_name: str) -> bool:
        """Has the reminder for this bot's latest bump already gone out?"""
        timestamps = config.timestamps or {}
        stamp = int(timestamps.get(f"{bot_name}_timestamp", 0) or 0)
        if not stamp:
            return False
        return int(timestamps.get(f"{bot_name}_reminded", 0) or 0) >= stamp

    @staticmethod
    def _bump_stamp(config, bot_name: str) -> int:
        """This bot's latest stored bump time (0 when it was never bumped)."""
        return int((config.timestamps or {}).get(f"{bot_name}_timestamp", 0) or 0)

    async def _mark_skipped(self, guild_id: int, bot_name: str, config) -> None:
        """Record that the reminder for this bot's latest bump will not be sent.

        The rule (2026-12-04): a reminder whose due time passes while its bot is
        switched off, or while the server has no Bump Channel, is skipped for that
        bump on EVERY path - the sweep, a panel save, the reminder's own fire time
        and a restart. It is recorded in the same marker a sent reminder writes
        (``timestamps.{bot}_reminded``), so ticking the bot back on later, or a
        restart, never sends it late. Nothing is written when it is already marked.
        """
        self._switched_off.pop((int(guild_id), bot_name), None)
        if not self._bump_stamp(config, bot_name) or self._already_reminded(config, bot_name):
            return
        logger.info(f"[{guild_id}] {bot_name} reminder came due while switched off; it will not be sent late")
        await self._mark_reminded(guild_id, [bot_name], config.timestamps or {}, sent=False)

    def _reminder_target(self, config, bot_name: str):
        """When this bot's reminder should fire, in seconds from now, or None for no reminder.

        The same rule the boot reschedule follows (Features/start_up.py): a cooldown
        still running fires when it ends; one that ended without its reminder going out
        fires now; one already reminded, or a bump older than the reminded marker
        itself, owes nothing. Whether the bot is ticked is the caller's question.
        This is not called at boot: start_up.py applies the same rule in its own code,
        and both leave out a reminder that came due while its bot was switched off
        (``_mark_skipped`` records those, so they read as already reminded here).
        """
        timestamps = config.timestamps or {}
        if not int(timestamps.get(f"{bot_name}_timestamp", 0) or 0):
            return None
        wait = self._seconds_until_due(config, bot_name)
        if wait > 0:
            return wait
        if f"{bot_name}_reminded" not in timestamps or self._already_reminded(config, bot_name):
            return None
        return 0.0

    def _queued_bots(self, guild_id: int, channel=None) -> set:
        """The bots with a reminder of THIS server waiting in a 10 second batch.

        The queues are keyed by channel, so the channel says whose batch it is: the
        server's bump channel as just resolved, or any channel in this server's cache.
        Before 2026-12-04 a batch in any server held this server's reminder back too.
        """
        return {
            bot_name
            for cid, queue in self.channel_queues.items()
            if queue and ((channel is not None and cid == channel.id)
                          or cached_guild_channel(self.bot, guild_id, cid) is not None)
            for _, bot_name in queue
        }

    async def reconcile(self, guild_id: int, bot_names=None, *, redraw: bool = True) -> int:
        """Make this server's running reminders match its settings as they are NOW.

        For each bot (all supported bots when ``bot_names`` is None): a bot that is
        not ticked in Enabled Bots, or a server with no Bump Channel, has its pending
        reminder cancelled; a ticked bot whose reminder is owed gets one timer, due at
        its stored bump time plus its CURRENT cooldown (firing at once when that is
        already past and the reminder never went out); a timer already within
        ``_RECONCILE_TOLERANCE`` of that is left alone. With ``redraw`` the countdown
        embed is redrawn so it shows the same times.

        Called after an admin panel save that changes Enabled Bots or a cooldown, by
        the settings sweep (``reconcile_running``) for dashboard changes, and public so
        any later config-change hook (a dashboard save reaching the bot) can call it
        directly. A reminder that comes due under stale settings is caught at fire
        time by ``_send_bump_reminder`` as well, which re-arms rather than cancelling
        the timer it is running in. Returns how many timers it cancelled or scheduled.

        A cancelled reminder that is still not due (bot switched off, or Bump Channel
        cleared) is remembered so the sweep can re-arm it if the setting comes back in
        time. A reminder that came due while its bot was switched off is not sent late
        (the 2026-12-04 rule, the same on every path): it is recorded as dealt with.

        The settings are read strictly: if the database cannot be read this raises
        ``ConfigReadError`` and nothing is cancelled, moved or redrawn.
        """
        guild_id = int(guild_id)
        config = await self.bot.guild_config_manager.get_config(guild_id, strict=True)
        timer_handler = getattr(self.bot, "timer_handler", None)
        names = list(BUMP_BOTS) if bot_names is None else [str(b) for b in bot_names]
        enabled = set(config.enabled_bots or [])
        if not enabled:
            # No listing bot left, so no reminder will ever run to close an open failure.
            guild = self.bot.get_guild(guild_id)
            if guild is not None:
                await clear_incident(guild, "bump_reminders")

        running: dict = defaultdict(list)
        if timer_handler is not None:
            for timer in timer_handler.list_timers():
                if (timer["guild_id"] == guild_id and timer["timer_type"] == "bump"
                        and timer["name"] in names):
                    running[timer["name"]].append(timer)

        channel = None
        if config.bump_channel:
            channel = await resolve_guild_channel(self.bot, guild_id, config.bump_channel)

        # A reminder already fired and waiting in the 10 second batch is on its way
        # out; scheduling it again could send it twice.
        queued = self._queued_bots(guild_id, channel)

        changed = 0
        for bot_name in names:
            timers = running.get(bot_name, [])
            if bot_name not in enabled or not config.bump_channel:
                if timers:
                    self._remember_switched_off(guild_id, bot_name, config)
                for timer in timers:
                    timer_handler.cancel_timer(timer["timer_id"])
                    changed += 1
                    logger.info(f"[{guild_id}] Cancelled {bot_name} reminder - no longer due under the current settings")
                continue
            if channel is None or timer_handler is None or bot_name in queued:
                # Channel unreachable just now: leave what runs; the reminder re-reads
                # everything when it fires.
                continue
            target = self._reminder_target(config, bot_name)
            remembered = self._switched_off.get((guild_id, bot_name))
            if (target == 0 and remembered is not None
                    and remembered["stamp"] == self._bump_stamp(config, bot_name)):
                # It came due while switched off: not sent late, whoever ticks it back.
                await self._mark_skipped(guild_id, bot_name, config)
                target = None
            if target is None:
                for timer in timers:
                    timer_handler.cancel_timer(timer["timer_id"])
                    changed += 1
                continue
            if (len(timers) == 1 and timers[0]["channel_id"] == channel.id
                    and timers[0]["remaining"] is not None
                    and abs(timers[0]["remaining"] - target) <= _RECONCILE_TOLERANCE):
                continue
            for timer in timers:
                timer_handler.cancel_timer(timer["timer_id"])
            logger.info(f"[{guild_id}] Moving {bot_name} reminder to {target:.0f}s from now to match the current settings")
            await self.schedule_reminder(channel, target, config.bump_role, bot_name)
            # Armed again (a panel save ticked it back): nothing left to remember.
            self._switched_off.pop((guild_id, bot_name), None)
            changed += 1

        if redraw:
            await self.refresh_countdown(guild_id, config)
        return changed

    async def refresh_countdown(self, guild_id: int, config=None, *, in_place: bool = False) -> None:
        """Redraw this server's countdown embed from its current settings.

        ``in_place`` edits the message already posted instead of deleting and
        reposting it (the boot redraw; see ``schedule_embed_update``).

        Only a countdown already on record is redrawn: a settings change or a restart
        never posts a countdown into a server that has none (the first one comes with
        a bump). The embed manager still checks Show Timer Embed and the channel.
        """
        try:
            if config is None:
                config = await self.bot.guild_config_manager.get_config(guild_id, strict=True)
            if not config.bump_channel:
                return
            posted = any(
                key.startswith("timer_message_") and value
                for key, value in (config.extra_data or {}).items()
            )
            if not posted:
                return
            active_timers, expired_timers = await self.get_timers(config)
            await self.embed_manager.schedule_embed_update(
                guild_id, int(config.bump_channel), config.bump_role, active_timers, expired_timers,
                in_place=in_place,
            )
        except Exception as e:
            logger.warning(f"[{guild_id}] Could not redraw the countdown embed: {e}")

    # -- the settings sweep (2026-12-04) ------------------------------------------------
    #
    # The dashboard saves straight to the database and has no way to tell this process,
    # so a cooldown it shortened or a bot it unticked used to reach a running reminder
    # only at the next bump, restart or panel save. Once a minute the sweep reconciles
    # every server that has a bump reminder running, plus the servers where it
    # remembers a reminder cancelled by a bot being switched off, and touches nothing
    # else.

    def _remember_switched_off(self, guild_id: int, bot_name: str, config) -> None:
        """Remember a reminder cancelled before it was due: bot switched off, or no Bump Channel.

        Switching the bot back on, or setting a Bump Channel again (on the dashboard,
        which cannot tell the bot, or after the bot cleared a deleted channel), should
        not lose that reminder; the sweep re-arms it from this record. Nothing is
        remembered for a reminder already due or already sent.
        """
        stamp = self._bump_stamp(config, bot_name)
        wait = self._seconds_until_due(config, bot_name)
        if not stamp or wait <= 0 or self._already_reminded(config, bot_name):
            return
        self._switched_off[(int(guild_id), bot_name)] = {"stamp": stamp, "due": int(time.time() + wait)}

    def _forget_stale_switched_off(self) -> None:
        """Forget remembered reminders that are overdue under any cooldown.

        Runs at the end of every pass without reading anything, so the record cannot
        grow even for a server that can no longer be read (or the bot left): an entry
        lives at most until its due time or the longest cooldown after its bump,
        whichever is later. At most one entry per server and bot in between. A server
        that could be read already dealt with its overdue entries in the pass
        (``_rearm_switched_back_on`` records them as skipped); only an entry whose
        server stayed unreadable is dropped here without that record.
        """
        now = time.time()
        for key, entry in list(self._switched_off.items()):
            if now >= max(entry["due"], entry["stamp"] + _LONGEST_COOLDOWN):
                self._switched_off.pop(key, None)

    async def _rearm_switched_back_on(self, guild_id: int) -> int:
        """Re-arm this server's remembered reminders once their bot and Bump Channel are back.

        One strict config read, and only for a server with something remembered (an
        unreadable database raises and the entries are kept for the next pass). Per
        entry: a running timer or a newer bump means a panel save or a bump already
        dealt with it (forget it); due under the CURRENT cooldown already, or within
        the few seconds of reconcile tolerance, it came due while switched off, so it
        is recorded as skipped and forgotten (``_mark_skipped``: the sweep never
        fires an overdue reminder, and nothing else sends it late either); bot still
        off or no Bump Channel, keep waiting; both back with time left, arm it for
        that time and forget it. Returns how many it armed.
        """
        entries = [(name, entry) for (gid, name), entry in self._switched_off.items() if gid == guild_id]
        if not entries:
            return 0
        timer_handler = getattr(self.bot, "timer_handler", None)
        if timer_handler is None:
            return 0
        config = await self.bot.guild_config_manager.get_config(guild_id, strict=True)
        running = {
            timer["name"] for timer in timer_handler.list_timers()
            if int(timer["guild_id"]) == guild_id and timer["timer_type"] == "bump"
        }
        enabled = set(config.enabled_bots or [])
        channel = None
        armed = 0
        for bot_name, entry in entries:
            key = (guild_id, bot_name)
            if bot_name in running or self._bump_stamp(config, bot_name) != entry["stamp"]:
                self._switched_off.pop(key, None)
                continue
            wait = self._seconds_until_due(config, bot_name)
            if wait <= _RECONCILE_TOLERANCE or self._already_reminded(config, bot_name):
                await self._mark_skipped(guild_id, bot_name, config)
                continue
            if bot_name not in enabled or not config.bump_channel:
                continue
            if channel is None:
                channel = await resolve_guild_channel(self.bot, guild_id, config.bump_channel)
                if channel is None:
                    return armed
            if bot_name in self._queued_bots(guild_id, channel):
                self._switched_off.pop(key, None)
                continue
            logger.info(f"[{guild_id}] {bot_name} is switched on again; re-arming its reminder for {wait:.0f}s from now")
            await self.schedule_reminder(channel, wait, config.bump_role, bot_name)
            self._switched_off.pop(key, None)
            armed += 1
        return armed

    def _running_reminders(self) -> dict:
        """guild_id -> the bots with a bump reminder counting down in that server."""
        timer_handler = getattr(self.bot, "timer_handler", None)
        if timer_handler is None:
            return {}
        running: dict = defaultdict(set)
        for timer in timer_handler.list_timers():
            if timer["timer_type"] == "bump":
                running[int(timer["guild_id"])].add(timer["name"])
        return running

    async def reconcile_running(self) -> int:
        """One sweep: reconcile each server with a running bump reminder.

        A server whose Enabled Bots or cooldowns were just saved (``request_sweep`` with
        its id, from the change stream) is reconciled in full, exactly as after a panel
        save, so ticking a bot on the dashboard starts a reminder for a cooldown still
        running. Everywhere else only the bots whose reminder is running are reconciled:
        that moves or cancels reminders but never starts one. The one thing it re-arms is a reminder it remembers cancelling
        because its bot was switched off, once that bot is on again and the reminder
        is still not due (``_rearm_switched_back_on``); it never fires an overdue one.
        A server with nothing running and nothing remembered is not read at all; the
        others cost one cached config read each. The countdown is redrawn only where
        a reminder actually moved, was cancelled or was re-armed (its re-read hits the
        cache just filled). A server that fails is logged and skipped, never the end
        of the sweep. Returns how many timers changed in all.
        """
        running = self._running_reminders()
        remembered = {gid for gid, _ in self._switched_off}
        saved, self._settings_changed = self._settings_changed, set()
        total = 0
        for guild_id in list(running) + sorted((remembered | saved) - set(running)):
            try:
                changed = 0
                if guild_id in saved:
                    changed += await self.reconcile(guild_id, redraw=False)
                elif guild_id in running:
                    changed += await self.reconcile(guild_id, sorted(running[guild_id]), redraw=False)
                changed += await self._rearm_switched_back_on(guild_id)
                if changed:
                    total += changed
                    await self.refresh_countdown(guild_id)
            except Exception as e:
                if guild_id in saved:
                    self._settings_changed.add(guild_id)  # Tried again on the next pass.
                logger.warning(f"[{guild_id}] Reminder settings sweep could not check this server: {e}")
        # Last, so a server that could be read has already recorded its overdue
        # reminders as skipped; this only catches what could not be read.
        self._forget_stale_switched_off()
        return total

    def request_sweep(self, guild_id: int | None = None) -> None:
        """Run the next sweep pass early (within ``_SWEEP_WAKE_SETTLE``) instead of at the
        end of the interval. Safe to call any number of times: requests made before a
        pass starts share it, and a request made while a pass runs gets one pass more,
        so a save landing mid-pass is never missed. ``guild_id`` asks for that server to
        be reconciled in full (its Enabled Bots or cooldowns were saved)."""
        if guild_id is not None:
            self._settings_changed.add(int(guild_id))
        self._sweep_wake.set()

    async def _reconcile_sweep_loop(self) -> None:
        """Run ``reconcile_running`` every ``_RECONCILE_SWEEP_INTERVAL`` seconds until cancelled,
        or sooner when ``request_sweep`` asks.

        One pass at a time: the next wait starts only after a pass ends, so passes
        never overlap. The first pass waits one interval (unless asked sooner),
        because the boot reschedule that runs just before the sweep starts already
        matched every reminder to the settings.
        """
        while True:
            try:
                await asyncio.wait_for(self._sweep_wake.wait(), timeout=_RECONCILE_SWEEP_INTERVAL)
                # Woken by a save: let the rest of a burst arrive, then one pass for all.
                await asyncio.sleep(_SWEEP_WAKE_SETTLE)
            except asyncio.TimeoutError:
                pass
            self._sweep_wake.clear()
            try:
                changed = await self.reconcile_running()
                if changed:
                    logger.info(f"Reminder settings sweep moved or cancelled {changed} reminder(s)")
            except Exception as e:
                logger.error(f"Reminder settings sweep failed, trying again next interval: {e}", exc_info=True)

    def start_reconcile_sweep(self):
        """Start the settings sweep once. A second call returns the task already running."""
        if self._sweep_task is not None and not self._sweep_task.done():
            return self._sweep_task
        self._sweep_task = asyncio.create_task(
            self._reconcile_sweep_loop(), name="reminder_settings_sweep"
        )
        logger.info(f"Reminder settings sweep started (every {_RECONCILE_SWEEP_INTERVAL:.0f}s)")
        return self._sweep_task

    def cancel_reconcile_sweep(self):
        """Cancel the settings sweep and return its task for the caller to await (None if not running)."""
        task, self._sweep_task = self._sweep_task, None
        if task is None or task.done():
            return None
        task.cancel()
        return task

    def forget_guild(self, guild_id: int, *, channel_ids=()) -> None:
        """Drop everything this cog holds in memory for one server the bot has left.

        Called by ``Features/core/guild_retention.py`` when the bot is removed and again
        when the server's data is purged, so nothing can fire for that server or write
        its settings document back afterwards: its reminder timers, the reminders
        remembered for the sweep (``_switched_off``, whose re-arm step would otherwise
        write a skipped marker), its pending countdown redraw, its nudge and duplicate
        bump records, and the 10 second batches of the channels named in
        ``channel_ids`` (the batch queues are keyed by channel, so the caller passes
        the server's channels when it still knows them).
        """
        gid = int(guild_id)
        timer_handler = getattr(self.bot, "timer_handler", None)
        if timer_handler is not None:
            timer_handler.cancel_by_scope(guild_id=gid)
        for key in [k for k in self._switched_off if k[0] == gid]:
            self._switched_off.pop(key, None)
        for key in [k for k in self._processed_bumps if k[0] == gid]:
            self._processed_bumps.pop(key, None)
        self._settings_changed.discard(gid)
        self._setup_nudged.pop(gid, None)
        self._untracked_nudged.pop(gid, None)
        for key in [k for k in self._bump_save_retries if k[0] == gid]:
            self._bump_save_retries.pop(key).cancel()
        for channel_id in channel_ids or ():
            self.channel_queues.pop(channel_id, None)
            task = self.channel_tasks.pop(channel_id, None)
            if task is not None and not task.done():
                task.cancel()
        self.embed_manager.forget_guild(gid)

    async def schedule_reminder(self, channel, remaining_time, role_id, bot_name):
        try:
            logger.info(f"[{channel.guild.id}] Scheduling {bot_name} reminder in {remaining_time:.2f}s")

            await self.bot.timer_handler.run_timer(
                channel_id=channel.id,
                guild_id=channel.guild.id,
                name=bot_name,
                delay=float(remaining_time),
                callback=self._send_bump_reminder,
                timer_type="bump",
                args=(channel.id, channel.guild.id, role_id, bot_name),
                jitter=3.0,
                max_retries=2,
                backoff=5.0,
                # Must stay above config_manager.STRICT_READ_TIMEOUT: a hung settings
                # read then fails inside the callback and takes its Rearm path.
                callback_timeout=10.0,
                replace_if_sooner_than=2.0
            )
        except Exception as e:
            logger.error(f"Error scheduling bump reminder for {bot_name}: {e}")

    async def _send_bump_reminder(self, channel_id: int, guild_id: int, role_id: int, bot_name: str):
        """Fire one reminder, against the server's settings as they are NOW.

        The timer was scheduled with the channel and role in force at bump time. An
        admin may have unticked the bot, moved the Bump Channel or changed the Bump
        Role since, so those are re-read here rather than trusted from the timer.

        The cooldown is re-read too (2026-12-04): the reminder is due at the stored
        bump time plus the cooldown saved NOW, the same time the countdown embed
        shows. A timer armed under a shorter cooldown (changed on the dashboard,
        which cannot reach this process) is early, so it returns ``Rearm`` and waits
        out the rest instead of pinging before the listing site is ready.

        The settings are read strictly: when the database cannot be read the reminder
        is neither sent nor dropped, it returns ``Rearm`` and tries again shortly. A
        reminder due while its bot is switched off (or with no Bump Channel) is
        skipped for good (``_mark_skipped``); one switched off but not due yet (it
        fired early under a stale cooldown) is remembered for the sweep instead.
        """
        try:
            try:
                config = await self.bot.guild_config_manager.get_config(guild_id, strict=True)
            except ConfigReadError as e:
                logger.warning(
                    f"[{guild_id}] Could not read settings for the {bot_name} reminder ({e}); "
                    f"trying again in {_CONFIG_RETRY_DELAY:.0f}s"
                )
                return Rearm(_CONFIG_RETRY_DELAY)
            wait = self._seconds_until_due(config, bot_name)
            if bot_name not in (config.enabled_bots or []) or not config.bump_channel:
                why = ("no longer in Enabled Bots" if bot_name not in (config.enabled_bots or [])
                       else "no Bump Channel set")
                if wait > _RECONCILE_TOLERANCE:
                    self._remember_switched_off(guild_id, bot_name, config)
                    logger.info(f"[{guild_id}] Holding back {bot_name} reminder - {why}; not due for {wait:.0f}s")
                    return
                logger.info(f"[{guild_id}] Skipping {bot_name} reminder - {why}")
                await self._mark_skipped(guild_id, bot_name, config)
                return
            if wait > _RECONCILE_TOLERANCE:
                logger.info(
                    f"[{guild_id}] {bot_name} reminder came due {wait:.0f}s early under the "
                    f"current cooldown; waiting for the rest"
                )
                await self.refresh_countdown(guild_id, config)
                return Rearm(wait)
            if self._already_reminded(config, bot_name):
                logger.info(f"[{guild_id}] Skipping {bot_name} reminder - already sent for this bump")
                return
            channel_id = int(config.bump_channel)
            role_id = int(config.bump_role or 0)

            # Through this server only: a global lookup would find a channel id of
            # another server and post this server's reminder there.
            channel = await resolve_guild_channel(self.bot, guild_id, channel_id)

            if channel is None:
                logger.warning(f"[{guild_id}] Channel {channel_id} not found in this server for reminder {bot_name}")
                return

            await self.queue_reminder(channel, role_id, bot_name)
        except Exception as e:
            logger.error(f"[{guild_id}] Failed sending reminder for {bot_name} in {channel_id}: {e}")

    async def queue_reminder(self, channel, role_id, bot_name):
        channel_id = channel.id
        existing_reminders = self.channel_queues[channel_id]
        self.channel_queues[channel_id] = [(r, b) for r, b in existing_reminders if b != bot_name]
        self.channel_queues[channel_id].append((role_id, bot_name))

        if channel_id not in self.channel_tasks:
            self.channel_tasks[channel_id] = asyncio.create_task(self._delayed_send(channel))

    async def _delayed_send(self, channel):
        await asyncio.sleep(10)  # Batch delay window

        reminders = self.channel_queues.pop(channel.id, [])
        self.channel_tasks.pop(channel.id, None)

        if reminders:
            try:
                config = await self.bot.guild_config_manager.get_config(channel.guild.id, strict=True)
            except ConfigReadError as e:
                # Each reminder here was checked against the real settings when it
                # fired; only the wording and the "sent" marker come from this read.
                # Send the standard wording rather than drop the reminder, and skip the
                # marker (its bump time is unknown), so a restart may repeat it once.
                logger.warning(
                    f"[{channel.guild.id}] Could not read settings for the batched reminder ({e}); "
                    f"sending the standard wording"
                )
                config = None

            bots = ", ".join(
                f"**{BOT_DISPLAY_NAMES.get(bot_name, bot_name)}**" for _, bot_name in reminders
            )
            # Only roles of this channel's own server: an id from another server
            # would never ping anyone here, so it is left out of the message too.
            role_mentions = guild_role_ids(
                channel.guild, [role_id for role_id, _ in reminders if role_id]
            )
            role_mentions_text = " ".join(f"<@&{r}>" for r in role_mentions)

            # A written custom message is always used - every feature of this
            # bot is free for every server (gates removed 2026-08-24).
            custom_message = config.custom_message if config is not None else ""
            standard = f"{role_mentions_text} It's time to bump again for: {bots}!".lstrip()
            message = standard
            if custom_message:
                message = custom_message.replace("{bump_role}", role_mentions_text).replace("{bots}", bots)

            # Only the configured bump role(s) may ever ping - never @everyone,
            # never users, never other roles a custom_message might smuggle in.
            mentions = discord.AllowedMentions(
                everyone=False,
                users=False,
                roles=[discord.Object(id=r) for r in role_mentions],
            )

            async def post():
                # The ready crest is attached under the text when the bot may attach
                # files here; otherwise the reminder goes out exactly as before.
                try:
                    await send_with_art(channel, REMINDER_ART, message, allowed_mentions=mentions)
                except discord.HTTPException as e:
                    # 400: Discord will not take the custom wording (over 2,000 characters,
                    # or blank once filled in). Nothing was posted, so the standard one goes.
                    if e.status != 400 or message == standard:
                        raise
                    logger.warning(
                        f"[{channel.guild.id}] Custom reminder wording refused (code {e.code}); "
                        "sending the standard wording"
                    )
                    await send_with_art(channel, REMINDER_ART, standard, allowed_mentions=mentions)

            try:
                # A refusal is recorded and shown on the panel and the dashboard until a
                # reminder works again (storage/settings/permissions.py BUMP_REMINDERS).
                sent = await guarded(channel.guild, "bump_reminders", post, channel=channel,
                                     channel_setting="bump_channel", where="bump_reminder")
                if sent.ok:
                    logger.info(f"Sent batched bump reminder for {channel.guild.id} in {channel.id}: {bots}")
                else:
                    logger.warning(
                        f"[{channel.guild.id}] Bump reminder not posted in {channel.id}, missing: "
                        f"{', '.join(sent.missing) or 'unknown'}"
                    )
                if sent.ok and config is not None:
                    await self._mark_reminded(
                        channel.guild.id, [b for _, b in reminders], config.timestamps
                    )
            except Exception as e:
                # Not sent again: after a 5xx it may already be posted, and a second one
                # would ping twice. The countdown below still shows the bot as ready.
                logger.error(f"Failed to send bump reminder for guild {channel.guild.id}: {e}")

            # The countdown embed was drawn at bump time and still shows this bot as
            # cooling down. Redraw it so "Ready to Bump" is true when the ping lands.
            try:
                fresh = await self.bot.guild_config_manager.get_config(channel.guild.id, strict=True)
                active_timers, expired_timers = await self.get_timers(fresh)
                await self.embed_manager.schedule_embed_update(
                    channel.guild.id, channel.id, fresh.bump_role, active_timers, expired_timers
                )
            except Exception as e:
                logger.warning(f"[{channel.guild.id}] Could not refresh the countdown embed: {e}")

    async def _mark_reminded(self, guild_id: int, bot_names, timestamps: dict, *, sent: bool = True) -> None:
        """Record which bump each sent reminder covered.

        Stored as ``timestamps.{bot}_reminded`` = the bump timestamp the reminder was
        for. StartUp compares the two on boot, so a cooldown that elapsed while the bot
        was offline still fires once, but a restart never re-sends a reminder that
        already went out. Called after the message actually left, or with ``sent=False``
        for a reminder that is skipped for good, which is not counted as sent.
        """
        updates = {}
        names = set(bot_names)
        if names and sent:
            from Features.usage_tracking import record_feature
            record_feature(self.bot, guild_id, "bumps", "reminder_sent", count=len(names))
        for bot_name in names:
            stamp = int(timestamps.get(f"{bot_name}_timestamp", 0) or 0)
            if stamp:
                updates[f"timestamps.{bot_name}_reminded"] = stamp
        if not updates:
            return
        try:
            await self.bot.guild_config_manager.set_values(guild_id, updates)
        except Exception as e:
            logger.warning(f"[{guild_id}] Could not record reminder state: {e}")

    # Text extraction methods (kept from original but modernized)
    def normalize_text(self, s: str) -> str:
        """Lowercase, drop zero-width characters, collapse whitespace WITHIN each line.

        The line breaks between parts (embed title, description, fields, content,
        components) are kept, one per boundary: they end a clause for the negation
        check, so a title like "No Cooldown" never cancels "Bump done!" under it.
        Until 2026-12-04 every newline was collapsed to a space.
        """
        if not s: return ""
        s = _ZWSP_RE.sub("", s)
        s = s.lower()
        lines = (" ".join(line.split()) for line in s.splitlines())
        return "\n".join(line for line in lines if line)

    def get_embed_text(self, message: discord.Message) -> str:
        if not getattr(message, "embeds", None): return ""
        parts = []
        for embed in message.embeds:
            if embed.title: parts.append(str(embed.title))
            if embed.description: parts.append(str(embed.description))
            for field in embed.fields:
                if field.name: parts.append(str(field.name))
                if field.value: parts.append(str(field.value))
            if embed.footer and embed.footer.text: parts.append(str(embed.footer.text))
            if embed.author and embed.author.name: parts.append(str(embed.author.name))
        return "\n".join(p for p in parts if p)

    # How deep get_component_text follows nested components. Discord's own nesting is shallow
    # (Container > Section > TextDisplay); this only stops a malformed payload looping.
    _COMPONENT_DEPTH = 6

    def get_component_text(self, message: discord.Message) -> str:
        """Button and select labels, and (since 2026-11-25) the text of the newer component
        layout: a TextDisplay's content, inside a Container or a Section at any depth, and a
        Section's accessory. The Bannerhall's /bump answer is only such text, with no content
        or embed, so without this it read as empty."""
        parts = []

        def walk(component, depth: int) -> None:
            if component is None or depth > self._COMPONENT_DEPTH:
                return
            content = getattr(component, "content", None)
            if isinstance(content, str) and content:
                parts.append(content)
            label = getattr(component, "label", None)
            if isinstance(label, str) and label:
                parts.append(label)
            for opt in getattr(component, "options", None) or []:
                if getattr(opt, "label", None): parts.append(str(opt.label))
                if getattr(opt, "description", None): parts.append(str(opt.description))
            for child in getattr(component, "children", None) or []:
                walk(child, depth + 1)
            walk(getattr(component, "accessory", None), depth + 1)

        for component in getattr(message, "components", None) or []:
            walk(component, 0)
        return "\n".join(p for p in parts if p)

    def _extract_misc_from_message(self, message: discord.Message) -> str:
        parts = []
        for att in getattr(message, "attachments", []):
            if att.description: parts.append(str(att.description))
            if att.filename: parts.append(str(att.filename))
        for st in getattr(message, "stickers", []):
            if st.name: parts.append(str(st.name))
            if st.tags: parts.append(str(st.tags))
        return "\n".join(p for p in parts if p)

    async def extract_all_text(self, message: discord.Message, *, allow_refetch: bool) -> str:
        embed_text = self.get_embed_text(message)
        content_text = message.content or ""
        component_text = self.get_component_text(message)
        misc_text = self._extract_misc_from_message(message)

        combined = "\n".join(x for x in [embed_text, content_text, component_text, misc_text] if x).strip()
        normalized = self.normalize_text(combined)

        if normalized or not allow_refetch:
            return normalized

        try:
            fresh = await message.channel.fetch_message(message.id)
            embed_text = self.get_embed_text(fresh)
            content_text = fresh.content or ""
            component_text = self.get_component_text(fresh)
            misc_text = self._extract_misc_from_message(fresh)
            combined = "\n".join(x for x in [embed_text, content_text, component_text, misc_text] if x).strip()
            return self.normalize_text(combined)
        except Exception:
            return normalized

def _listen_for_settings_changes(bot) -> None:
    """Wake the settings sweep when a change stream reports a settings save the bot
    did not make itself (2026-12-05).

    Registered once per bot (the engine has no way to remove a listener, and a cog
    reload must not stack a second one); it looks the cog up on every change, so a
    reloaded cog is the one woken. With no change stream nothing ever calls it and
    the sweep runs on its interval, exactly as before.
    """
    if getattr(bot, "_bump_sweep_listener", False):
        return
    add_listener = getattr(getattr(bot, "db_manager", None), "add_change_listener", None)
    if add_listener is None:
        return

    def _on_settings_changed(_key, change) -> None:
        if is_own_write(change):
            return
        cog = bot.get_cog("BumpHandler")
        if cog is not None:
            cog.request_sweep(reminder_settings_guild(change))

    try:
        add_listener("settings_guild_data", _on_settings_changed)
    except Exception as e:
        logger.warning(f"Dashboard saves will reach running reminders on the sweep interval only: {e}")
        return
    bot._bump_sweep_listener = True


async def setup(bot):
    logger.info("Setting up BumpHandler Cog...")
    await bot.add_cog(BumpHandler(bot))
    _listen_for_settings_changes(bot)