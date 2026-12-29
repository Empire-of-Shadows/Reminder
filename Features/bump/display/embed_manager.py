import asyncio
from typing import List, Tuple, Optional
import discord
from discord.ext import commands

from Features.core.guild_scope import cached_guild_channel, resolve_guild_channel
from storage.log import get_logger
from storage.permissions.guard import guarded
from storage.sub_systems.bump_config import BOT_DISPLAY_NAMES
from utils.assets import COUNTDOWN_ART, DETECTED_ART, keep_art_on_edit, send_with_art

logger = get_logger("TimerEmbedManager")

# The pending redraw task is named for what it will do, so a later request can tell
# whether it is replacing a repost.
_IN_PLACE_TASK = "countdown-edit-in-place"
_REPOST_TASK = "countdown-repost"
# A repost asked for by a detected bump: it carries the detected crest (owner ruling
# 2026-12-09), and a later request replacing it in the debounce keeps that crest.
_BUMP_REPOST_TASK = "countdown-repost-after-bump"


class TimerEmbedManager(commands.Cog):
    """Manages the persistent timer embed that shows bump cooldown status.

    Exactly one instance, owned by BumpHandler (``BumpHandler.embed_manager``). This
    module has no ``setup()``, so the cog loader leaves it alone (until 2026-12-04 it
    also loaded a second, unused instance as its own cog, whose debounce map and lock
    nothing ever touched).
    """

    def __init__(self, bot):
        self.bot = bot
        self._pending_updates = {}  # guild_id -> task mapping
        self._update_lock = asyncio.Lock()

    def create_timer_embed(
        self,
        active_timers: List[Tuple[str, int]],
        expired_timers: List[str],
        role_id: int
    ) -> discord.Embed:
        purple = 0x7603FF
        embed = discord.Embed(
            title="Bump Timer Status",
            color=purple
        )

        # Add active timers
        if active_timers:
            active_text = []
            for bot_name, end_timestamp in sorted(active_timers, key=lambda x: x[1]):
                active_text.append(
                    f"**{BOT_DISPLAY_NAMES.get(bot_name, bot_name.capitalize())}**: <t:{end_timestamp}:R>"
                )
            embed.add_field(
                name="⏰ Active Timers",
                value="\n".join(active_text),
                inline=False
            )

        # Add expired timers
        if expired_timers:
            expired_text = []
            for bot_name in expired_timers:
                expired_text.append(
                    f"**{BOT_DISPLAY_NAMES.get(bot_name, bot_name.capitalize())}**: Ready to bump!"
                )
            embed.add_field(
                name="✅ Ready to Bump",
                value="\n".join(expired_text),
                inline=False
            )

        # Add footer
        if expired_timers:
            embed.set_footer(text=f"💡 Bump now and I'll remind you when it's time again!")
        else:
            embed.set_footer(text=f"🕐 Timers update automatically after each bump")

        return embed

    async def schedule_embed_update(
        self,
        guild_id: int,
        channel_id: int,
        role_id: int,
        active_timers: List[Tuple[str, int]],
        expired_timers: List[str],
        *,
        in_place: bool = False,
        after_bump: bool = False,
    ):
        """Redraw the countdown after the 10 second debounce.

        By default the old message is deleted and a new one posted, so the countdown
        sits under the bump that changed it. ``in_place`` (the boot redraw) edits the
        message already there instead: a restart changes nothing a member did, so it
        should not repost into every server. It falls back to a repost when the old
        message is gone or cannot be edited.

        ``after_bump`` (only ``BumpHandler.handle_bump_success`` passes it) gives the
        repost the detected crest; every other post carries the hourglass.
        """
        try:
            async with self._update_lock:
                pending = self._pending_updates.get(guild_id)
                if pending is not None:
                    # A repost still waiting (a bump just happened) must stay a repost:
                    # an in-place redraw replacing it would leave the countdown above
                    # the bump.
                    if not pending.done() and pending.get_name() != _IN_PLACE_TASK:
                        in_place = False
                    # And it is still the post right after that bump.
                    if not pending.done() and pending.get_name() == _BUMP_REPOST_TASK:
                        after_bump = True
                    pending.cancel()

                if in_place:
                    name = _IN_PLACE_TASK
                elif after_bump:
                    name = _BUMP_REPOST_TASK
                else:
                    name = _REPOST_TASK
                task = asyncio.create_task(
                    self._delayed_update(
                        guild_id, channel_id, role_id, active_timers, expired_timers,
                        in_place=in_place, after_bump=after_bump,
                    ),
                    name=name,
                )
                self._pending_updates[guild_id] = task

        except Exception as e:
            logger.error(f"[{guild_id}] Error scheduling embed update: {e}", exc_info=True)

    def forget_guild(self, guild_id: int) -> None:
        """Cancel this server's countdown redraw still waiting in the debounce.

        For a server the bot has left (``BumpHandler.forget_guild``): the redraw would
        otherwise write the countdown message id back into its settings document.
        """
        task = self._pending_updates.pop(int(guild_id), None)
        if task is not None and not task.done():
            task.cancel()

    @staticmethod
    def _resolve_timer_channel(config, fallback_channel_id: int) -> int:
        """Where the countdown embed belongs.

        The panel offers a Timers Channel, once described as "Channel where the live
        countdown timer embed is shown. Defaults to the Bump Channel." Both the
        panel and the dashboard wrote it and nothing ever read it, so the embed
        always landed in the bump channel and the setting did nothing. Unset
        (0/None) keeps the documented default, which is the channel the caller
        passed - the bump channel.
        """
        raw = getattr(config, "timers_channel", 0)
        try:
            configured = int(raw or 0)
        except (TypeError, ValueError):
            logger.warning(f"Unparseable timers_channel {raw!r}; using the bump channel")
            return fallback_channel_id
        return configured or fallback_channel_id

    async def _clear_stale_embeds(self, guild_id: int, config, keep_channel_id: int) -> None:
        """Remove a countdown embed left behind in a channel we no longer use.

        The stored message id is keyed per channel, so moving the Timers Channel
        would otherwise strand a frozen countdown in the old one forever.
        """
        stale_keys = [
            key for key in (config.extra_data or {})
            if key.startswith("timer_message_") and key != f"timer_message_{keep_channel_id}"
        ]
        for key in stale_keys:
            message_id = config.extra_data.get(key)
            if not message_id:
                continue
            try:
                old_channel_id = int(key.rsplit("_", 1)[1])
            except (IndexError, ValueError):
                continue
            try:
                # This server's own cache only: the id came from a stored setting.
                old_channel = cached_guild_channel(self.bot, guild_id, old_channel_id)
                if old_channel is not None:
                    old_message = await old_channel.fetch_message(int(message_id))
                    await old_message.delete()
                    logger.info(
                        f"[{guild_id}] Removed stale timer embed from channel {old_channel_id}"
                    )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException,
                    ValueError, TypeError) as e:
                logger.debug(f"[{guild_id}] Could not remove stale timer embed: {e}")
            # Forget it either way - a message we cannot reach is not ours to track.
            await self.bot.guild_config_manager.set_value(guild_id, key, None)

    async def remove_countdowns(self, guild_id: int, config) -> None:
        """Delete every countdown this server has posted (Delete Server Data)."""
        await self._clear_stale_embeds(guild_id, config, 0)

    async def _delayed_update(
        self,
        guild_id: int,
        channel_id: int,
        role_id: int,
        active_timers: List[Tuple[str, int]],
        expired_timers: List[str],
        *,
        in_place: bool = False,
        after_bump: bool = False,
    ):
        try:
            await asyncio.sleep(10)

            # Check if timers should be displayed. Read strictly: a default config from
            # a failed read has no record of the posted countdown, so this would post a
            # second one and lose track of the first. A failed read skips this redraw.
            config = await self.bot.guild_config_manager.get_config(guild_id, strict=True)
            if not config.timers_message:
                logger.debug(f"[{guild_id}] Timer messages disabled, skipping update")
                return

            # Resolved here rather than at schedule time so an admin changing the
            # setting during the debounce window still gets the new channel.
            channel_id = self._resolve_timer_channel(config, channel_id)
            await self._clear_stale_embeds(guild_id, config, channel_id)

            # Through this server only: a global lookup would find a channel id of
            # another server and post this server's countdown there.
            channel = await resolve_guild_channel(self.bot, guild_id, channel_id)

            if not channel:
                logger.warning(f"[{guild_id}] Channel {channel_id} not found in this server for embed update")
                return

            embed = self.create_timer_embed(active_timers, expired_timers, role_id)

            # Delete old timer message if it exists
            existing_msg_id = config.extra_data.get(f"timer_message_{channel_id}")

            if existing_msg_id and in_place:
                # The boot redraw: same message, new contents, nothing reposted.
                try:
                    message = await channel.fetch_message(int(existing_msg_id))
                    # No attachments= here: the message keeps the crest it was first
                    # sent with, and nothing is uploaded again (utils/assets.py).
                    await message.edit(embed=keep_art_on_edit(embed, message, DETECTED_ART, COUNTDOWN_ART))
                    logger.info(f"[{guild_id}] Updated timer embed message {existing_msg_id} in place")
                    return
                except (discord.NotFound, ValueError, TypeError):
                    # Gone or unreadable id: nothing to delete, post a fresh one.
                    logger.debug(f"[{guild_id}] Timer message {existing_msg_id} is gone; posting a new one")
                    existing_msg_id = None
                except discord.HTTPException as e:
                    # Could not edit it (permissions, Discord error): repost as before.
                    logger.warning(f"[{guild_id}] Could not edit the timer message in place ({e}); reposting")

            if existing_msg_id:
                try:
                    message = await channel.fetch_message(int(existing_msg_id))
                    await message.delete()
                    logger.debug(f"[{guild_id}] Deleted old timer embed message {existing_msg_id}")
                except (discord.NotFound, ValueError, TypeError):
                    logger.debug(f"[{guild_id}] Old timer message {existing_msg_id} not found or invalid")
                except discord.Forbidden:
                    logger.warning(f"[{guild_id}] Missing permissions to delete old timer message {existing_msg_id}")
                except discord.HTTPException as e:
                    logger.warning(f"[{guild_id}] Failed to delete old timer message: {e}")

            # Send new message (a new message, so its crest is a fresh upload; without
            # Attach Files it is sent exactly as before, without the crest). Right after
            # a detected bump it carries the detected crest, otherwise the hourglass.
            try:
                art = DETECTED_ART if after_bump else COUNTDOWN_ART
                # A refusal is recorded and shown on the panel and the dashboard until a
                # countdown works again (storage/settings/permissions.py COUNTDOWN).
                sent = await guarded(
                    channel.guild, "countdown",
                    lambda: send_with_art(channel, art, embed=embed), channel=channel,
                    channel_setting="timers_channel" if config.timers_channel else "bump_channel",
                    where="countdown",
                )
                if not sent.ok:
                    logger.warning(
                        f"[{guild_id}] Countdown not posted in {channel_id}, missing: "
                        f"{', '.join(sent.missing) or 'unknown'}"
                    )
                    return
                message = sent.result
                # Save using config manager
                await self.bot.guild_config_manager.set_value(guild_id, f"timer_message_{channel_id}", message.id)
                logger.info(f"[{guild_id}] Sent new timer embed message {message.id}")
            except discord.HTTPException as e:
                logger.error(f"[{guild_id}] Failed to send embed message: {e}")

        except asyncio.CancelledError:
            logger.debug(f"[{guild_id}] Embed update cancelled (likely debounced)")
            raise
        except Exception as e:
            logger.error(f"[{guild_id}] Error updating timer embed: {e}", exc_info=True)
        finally:
            # Only forget this task's own slot: a debounced (cancelled) update
            # finishes after its replacement is stored under the same guild, and
            # popping that would let the next bump skip cancelling it.
            async with self._update_lock:
                if self._pending_updates.get(guild_id) is asyncio.current_task():
                    self._pending_updates.pop(guild_id, None)
