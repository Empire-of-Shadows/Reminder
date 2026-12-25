import asyncio
import time
from discord.ext import commands
from Features.core.guild_scope import cached_guild_channel
from storage.config_manager import ConfigReadError
from storage.log import get_logger
from storage.sub_systems.bump_config import BUMP_BOTS

logger = get_logger("StartUp")

# Waits between attempts when a server's settings cannot be read at startup (a
# database outage). The last one repeats until the read works or the bot leaves.
_READ_RETRY_DELAYS = (15, 30, 60, 120, 300)

class StartUp(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        # One rebuild task per server at most (inspection 2026-12-05). A rebuild can
        # sit in _read_config's retry loop for as long as the database is down, so
        # every reconnect used to stack another untracked one per server, and none
        # was ever cancelled at shutdown. guild id -> (task, whether it redraws).
        # Cancelled by cancel_guild_tasks().
        self._guild_tasks: dict[int, tuple[asyncio.Task, bool]] = {}
        # Every rebuild task still alive, including one a queued redraw waits on.
        self._live_rebuilds: set[asyncio.Task] = set()

    async def cog_unload(self):
        tasks = self.cancel_guild_tasks()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def start_guild(self, guild, *, redraw: bool = False) -> asyncio.Task:
        """Rebuild one server's reminders in the background, one task per server.

        A rebuild still running for this server (still retrying an unreadable
        database, or mid-way) is returned instead of starting a second one: it does
        the same work. If that one does not redraw the countdown and this call asks
        for it, one more rebuild with the redraw is queued to run after it, never
        beside it, and becomes the tracked task.
        """
        entry = self._guild_tasks.get(guild.id)
        if entry is not None and not entry[0].done():
            running, running_redraws = entry
            if running_redraws or not redraw:
                return running
            task = asyncio.create_task(self._rebuild_after(running, guild))
        else:
            task = asyncio.create_task(self.process_guild(guild, redraw=redraw))
        self._guild_tasks[guild.id] = (task, redraw)
        self._live_rebuilds.add(task)
        task.add_done_callback(lambda done, gid=guild.id: self._forget_guild_task(gid, done))
        return task

    async def _rebuild_after(self, earlier: asyncio.Task, guild) -> None:
        # gather: cancelling this task also cancels the earlier one it waits on.
        await asyncio.gather(earlier, return_exceptions=True)
        await self.process_guild(guild, redraw=True)

    def _forget_guild_task(self, guild_id: int, task: asyncio.Task) -> None:
        self._live_rebuilds.discard(task)
        entry = self._guild_tasks.get(guild_id)
        if entry is not None and entry[0] is task:
            del self._guild_tasks[guild_id]

    def cancel_guild_tasks(self) -> list:
        """Cancel every server rebuild still running; return them for the caller to await."""
        tasks = [task for task in self._live_rebuilds if not task.done()]
        self._guild_tasks.clear()
        self._live_rebuilds.clear()
        for task in tasks:
            task.cancel()
        return tasks

    @commands.Cog.listener()
    async def on_ready(self):
        # Fires on reconnects. On first boot this cog is loaded *inside* the
        # main on_ready handler, so this listener misses that dispatch - the
        # entry point calls reschedule_all_guilds() directly for boot.
        await self.reschedule_all_guilds()

    async def reschedule_all_guilds(self, *, redraw: bool = False):
        """Rebuild every server's reminders; with ``redraw`` also its countdown embed.

        Boot passes ``redraw=True`` (Reminder.py): the embed was drawn before the
        restart, so its Ready list is stale until something redraws it. A reconnect
        does not redraw - nothing changed, and re-posting every server's countdown on
        each new gateway session would only add noise.
        """
        logger.info("Initializing tasks for all guilds...")
        for guild in self.bot.guilds:
            self.start_guild(guild, redraw=redraw)
        logger.info("Tasks initialized for all guilds.")

    async def _read_config(self, guild):
        """This server's settings as really stored, retrying while the database is down.

        A failed read used to come back as a default config (no Bump Channel), which
        silently skipped the server: its reminders were gone until the next bump or
        restart (found 2026-12-04). Returns None only if the bot left the server.
        """
        attempt = 0
        while True:
            try:
                return await self.bot.guild_config_manager.get_config(guild.id, strict=True)
            except ConfigReadError as e:
                if self.bot.get_guild(guild.id) is None:
                    return None
                delay = _READ_RETRY_DELAYS[min(attempt, len(_READ_RETRY_DELAYS) - 1)]
                attempt += 1
                logger.warning(
                    f"[{guild.id}] Could not read settings to rebuild reminders ({e}); "
                    f"trying again in {delay}s"
                )
                await asyncio.sleep(delay)

    async def _skip_overdue_while_switched_off(self, guild, config, bot_names) -> None:
        """Record as skipped the overdue reminders of bots that are switched off now.

        The 2026-12-04 rule, the same on every path: a reminder whose due time passes
        while its bot is switched off (or with no Bump Channel) is not sent late. A
        restart cannot see when the bot was switched off, so a cooldown that ended
        while it is off now is taken as having ended while off, and its reminder is
        recorded as dealt with: ticking the bot back on later never sends it. Bots
        switched ON keep the boot rule below (an overdue reminder that never went out
        fires now): the bot process being down is not the server switching anything
        off, so that reminder is still owed.
        """
        now = time.time()
        backfill = {}
        for bot_name in bot_names:
            stamp = int((config.timestamps or {}).get(f"{bot_name}_timestamp", 0) or 0)
            if not stamp:
                continue
            delay = int(config.bot_delay.get(bot_name, BUMP_BOTS.get(bot_name, 7200)))
            if stamp + delay > now:
                continue
            if int((config.timestamps or {}).get(f"{bot_name}_reminded", 0) or 0) >= stamp:
                continue
            backfill[f"timestamps.{bot_name}_reminded"] = stamp
        if backfill:
            logger.info(f"[{guild.id}] Not sending {len(backfill)} reminder(s) that came due while switched off")
            await self.bot.guild_config_manager.set_values(guild.id, backfill)

    async def process_guild(self, guild, *, redraw: bool = False):
        try:
            config = await self._read_config(guild)
            if config is None:
                return
            lifecycle = self.bot.get_cog("GuildLifecycleManager")
            if lifecycle is not None and await lifecycle.clear_missing(guild, config):
                config = await self._read_config(guild)
                if config is None:
                    return
            enabled = set(config.enabled_bots or [])
            # The Bump Role is optional (owner ruling 2026-12-04): a server with only a
            # Bump Channel gets its reminders back after a restart too, without a ping.
            if not config.bump_channel:
                await self._skip_overdue_while_switched_off(guild, config, list(BUMP_BOTS))
                return
            await self._skip_overdue_while_switched_off(
                guild, config, [b for b in BUMP_BOTS if b not in enabled]
            )

            # This server's own channel only. The timer is keyed and re-read by
            # channel.guild, so a channel of another server would also have mixed
            # the two servers' reminders together.
            channel = cached_guild_channel(self.bot, guild.id, config.bump_channel)
            if not channel:
                return

            bump_handler = self.bot.get_cog("BumpHandler")
            if not bump_handler:
                return

            active_timers, expired_timers = await bump_handler.get_timers(config)

            for bot_name, end_time in active_timers:
                remaining = end_time - time.time()
                asyncio.create_task(bump_handler.schedule_reminder(channel, remaining, config.bump_role, bot_name))

            # Cooldowns that elapsed while the bot was offline must still fire,
            # otherwise the reminder is silently lost on restart - but only if the
            # reminder for that bump never went out. Without this check every restart
            # re-pings a cooldown that was already announced (BumpHandler records
            # `{bot}_reminded` = the bump it reminded about, once the message sends).
            backfill = {}
            for bot_name in expired_timers:
                bumped_at = int(config.timestamps.get(f"{bot_name}_timestamp", 0) or 0)
                reminded_key = f"{bot_name}_reminded"
                if reminded_key not in config.timestamps:
                    # Guild predating the marker: there is no record of what was already
                    # announced, so assume it was rather than re-pinging on this boot.
                    backfill[f"timestamps.{reminded_key}"] = bumped_at
                    continue
                if int(config.timestamps.get(reminded_key, 0) or 0) >= bumped_at:
                    logger.debug(
                        f"[{guild.id}] Skipping {bot_name} reminder on boot - already sent"
                    )
                    continue
                asyncio.create_task(bump_handler.schedule_reminder(channel, 0, config.bump_role, bot_name))

            if backfill:
                await self.bot.guild_config_manager.set_values(guild.id, backfill)

            if redraw:
                # This server's own countdown, through the same guild-scoped lookups.
                # In place: a restart edits the countdown already there, it does not
                # delete and repost it into every server.
                await bump_handler.refresh_countdown(guild.id, config, in_place=True)
        except Exception as e:
            logger.exception(f"[{guild.id}] Error during processing: {e}")

async def setup(bot):
    logger.info("Setting up StartUp Cog...")
    await bot.add_cog(StartUp(bot))