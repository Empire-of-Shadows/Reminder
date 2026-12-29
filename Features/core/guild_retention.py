"""What happens to a server's data after the bot leaves it (owner decisions 2026-12-09).

- The bot is removed (``on_guild_remove``): the server's settings document
  (``settings_guild_data``, keyed by the STRING ``_id``) gets a tombstone,
  ``pending_purge_at``, integer Unix seconds 48 hours ahead. Nothing is deleted. The
  server's reminders stop at once: its timers, the reminders remembered for the settings
  sweep, its countdown redraw and its 10 second batches are dropped from memory.
- The bot is invited back inside those 48 hours (``on_guild_join``): the tombstone is
  cleared and everything is kept. After a purge the server starts from fresh defaults.
- A sweep runs every 6 hours (the first pass ten minutes after startup). Two steps:
  1. ``reconcile``: first, every server the bot is in has its tombstone cleared, whatever
     its due time, and its reminders rebuilt (``release_present``). Then every server that still owns stored data (a settings document, a
     ``guild_directory`` row, ``usage_daily`` rows) that the bot is not in and that has no
     tombstone gets one, 48 hours from now. That one rule covers a removal while the bot
     was offline (no ``on_guild_remove`` ever arrived) and servers left before this
     existed. It only ever writes a tombstone, never deletes.
  2. ``purge_due``: a tombstone that has come due is purged by ``purge_guild`` if the bot
     is still not in the server; if it is, the tombstone is cleared instead. The cache alone
     never decides a purge: Discord is asked (``fetch_guild``) first, and only Unknown Guild
     (``NotFound``) or no access (``Forbidden``) counts as gone. A successful fetch means the
     bot is in the server (the tombstone is cleared); any other outcome (an HTTP error, a
     timeout) decides nothing and the tombstone waits for the next sweep.

Deciding "the bot is not in the server" fails safe:

- nothing runs before the bot is ready AND its startup phases are done (``bot._init_done``,
  set at the end of ``Reminder.py``'s first ``on_ready``);
- only the production application may reconcile or purge (``Features/core/production_app``):
  the cache and ``fetch_guild`` answer for whichever application is logged in, so a dev or
  test bot sharing the production database would otherwise judge every production server as
  left. A dev app can also be invited to, and removed from, a production server the
  production bot is still in, so its ``on_guild_remove`` writes no tombstone and its
  ``on_guild_join`` clears none (it only drops its own in-memory state). A refusal logs one
  warning per process;
- a server is "in" when ``bot.get_guild`` returns it. discord.py 2.7.1 keeps a server that
  went unavailable (an outage, ``GUILD_DELETE`` with ``unavailable``) in that cache with
  ``unavailable=True`` and dispatches no ``on_guild_remove`` for it, and READY puts every
  server in the cache as such a placeholder before its details arrive. The bot is a plain
  ``commands.Bot`` (``startup/bot.py``), whose cache is cleared and refilled at every fresh
  login (``ConnectionState.parse_ready``), so a removal while it was disconnected is seen at
  the next login;
- an empty server list (an empty or broken cache) stops the whole pass;
- an offline removal only ever gets a fresh 48 hour tombstone, so one bad startup cannot
  delete anything: the purge looks again 48 hours later;
- the purge asks again before every step, so a re-invite part way through stops it;
- a stored id that is not a server id (missing, empty, zero, not plain digits, the wrong
  type for its collection) never reaches a filter, and one bad row never stops the sweep.

What a purge deletes, for one server (``purge_guild``):

- ``usage_daily`` (STRING ``guild_id``): its daily usage counts, after its unwritten
  counts are dropped from memory (``UsageCounter.forget``) so no flush brings a day back;
- ``guild_directory`` (STRING ``guild_id``): its name, icon and member count;
- ``permission_incidents`` (STRING ``guild_id``): its open permission failures;
- ``audit_log`` rows of the server that would never expire: written before the engine
  audit log, they carry no ``created_at`` date for the 365-day TTL to act on;
- last, ``settings_guild_data``: its settings and bump times, the tombstone carrier. It is
  deleted only when every other step succeeded and only if it still holds the tombstone
  that started the purge, so a failed step is retried by the next sweep and a re-invite
  during the purge keeps its settings.

Kept: ``audit_log`` rows that carry a ``created_at`` date; the collection's own 365-day TTL
removes them. Nothing else this bot stores names a server.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Iterable, Optional, Set, Tuple

import discord
from discord.ext import commands

from Features.core import production_app
from storage.log import get_logger

logger = get_logger("GuildRetention")

#: How long a departed server's data is kept before it is purged.
PURGE_GRACE_SECONDS = 48 * 60 * 60
#: How often the sweep (reconcile, then purge) runs.
SWEEP_INTERVAL_SECONDS = 6 * 60 * 60
#: Wait after startup before the first pass, so a fresh gateway session has settled.
FIRST_PASS_DELAY_SECONDS = 10 * 60
#: How often the sweep task checks whether the startup phases have finished.
INIT_POLL_SECONDS = 15
#: Bounds on one pass, so a large backlog is worked off over several sweeps.
MAX_NEW_TOMBSTONES_PER_PASS = 100
MAX_PURGES_PER_PASS = 25
#: How long the purge waits for Discord to answer whether the bot is still in a server.
FETCH_TIMEOUT_SECONDS = 15

TOMBSTONE_FIELD = "pending_purge_at"

CONFIG_KEY = "settings_guild_data"
USAGE_KEY = "usage_daily"
DIRECTORY_KEY = "guild_directory"
INCIDENTS_KEY = "permission_incidents"
AUDIT_KEY = "audit_log"

# A Discord id fits in 64 bits, which is at most 20 decimal digits.
_MAX_ID_DIGITS = 20


def guild_id_from(raw: Any, *, allow_int: bool = True, allow_str: bool = True) -> Optional[int]:
    """``raw`` as a server id, or None when it is not one.

    Accepts a positive int, or a string of plain ASCII digits with no sign, no spaces and no
    leading zero (so ``str(result)`` is exactly what is stored and matches it in a filter).
    ``allow_int`` / ``allow_str`` restrict it to the type a collection stores. Booleans,
    zero, negatives, empty and anything else are refused.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        if not allow_int:
            return None
        value = raw
    elif isinstance(raw, str):
        if not allow_str:
            return None
        if not raw or len(raw) > _MAX_ID_DIGITS or not (raw.isascii() and raw.isdigit()):
            return None
        if raw[0] == "0":
            return None
        value = int(raw)
    else:
        return None
    if value <= 0 or value.bit_length() > 64:
        return None
    return value


class GuildRetention(commands.Cog):
    """Tombstones a departed server's data, purges it after the grace window, and finds
    servers the bot left while offline (see the module docstring)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._task: Optional[asyncio.Task] = None
        # One pass at a time, whether from the loop or a direct call.
        self._pass_lock = asyncio.Lock()

    async def cog_load(self) -> None:
        self._task = asyncio.create_task(self._run_forever(), name="guild_retention_sweep")

    async def cog_unload(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # -- state ------------------------------------------------------------------

    def started(self) -> bool:
        """Ready, startup phases done, not closing. Nothing here runs before this."""
        bot = self.bot
        try:
            return (bool(bot.is_ready()) and bool(getattr(bot, "_init_done", False))
                    and not bot.is_closed())
        except Exception:
            return False

    def owns_data(self) -> bool:
        """Whether this process is the production application, the only one that may
        reconcile or purge. Logs one warning per process on the first refusal (the flag is
        shared with the server directory's gate in ``Features/usage_tracking.py``)."""
        return production_app.owns_stored_data_or_warn(self.bot, logger)

    def bot_is_in(self, guild_id: int) -> bool:
        """Whether the bot is in this server (an unavailable server counts as in)."""
        return self.bot.get_guild(int(guild_id)) is not None

    def _present_ids(self) -> Optional[Set[int]]:
        """The servers in the cache, or None when the list is empty (never trusted)."""
        guilds = list(getattr(self.bot, "guilds", None) or [])
        if not guilds:
            return None
        return {int(g.id) for g in guilds}

    def _collection(self, key: str):
        db_manager = getattr(self.bot, "db_manager", None)
        if db_manager is None:
            return None
        return db_manager.get_collection_manager(key)

    # -- loop -------------------------------------------------------------------

    async def _run_forever(self) -> None:
        await self.bot.wait_until_ready()
        while not self.started():
            await asyncio.sleep(INIT_POLL_SECONDS)
        await asyncio.sleep(FIRST_PASS_DELAY_SECONDS)
        while True:
            try:
                await self.run_pass()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"Server data sweep failed ({type(exc).__name__}); trying again next interval")
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)

    async def run_pass(self) -> Dict[str, Any]:
        """One sweep: reconcile, then purge what is due. Skipped (nothing read or written)
        before startup has finished or while the bot's server list is empty."""
        async with self._pass_lock:
            if not self.started():
                logger.info("Server data sweep skipped: the bot has not finished starting")
                return {"skipped": True, "tombstoned": 0, "purged": 0}
            if not self.owns_data():
                return {"skipped": True, "tombstoned": 0, "purged": 0}
            if self._present_ids() is None:
                logger.warning(
                    "Server data sweep skipped: the bot's server list is empty, so no server "
                    "can be judged as left")
                return {"skipped": True, "tombstoned": 0, "purged": 0}
            tombstoned = await self.reconcile()
            purged = await self.purge_due()
            logger.info(f"Server data sweep done: tombstoned={tombstoned} purged={purged}")
            return {"skipped": False, "tombstoned": tombstoned, "purged": purged}

    # -- tombstones -------------------------------------------------------------

    async def set_tombstone(self, guild_id: int) -> bool:
        """Start (or restart) the 48 hour window for a server the bot was removed from."""
        gid = guild_id_from(guild_id)
        config = self._collection(CONFIG_KEY)
        if gid is None or config is None:
            return False
        purge_at = int(time.time()) + PURGE_GRACE_SECONDS
        try:
            await config.update_one(
                {"_id": str(gid)}, {"$set": {TOMBSTONE_FIELD: purge_at}}, upsert=True)
        except Exception as exc:
            logger.error(f"Could not mark guild {gid} for deletion ({type(exc).__name__})")
            return False
        logger.info(f"Guild {gid} marked for deletion at {purge_at} unless the bot is invited back")
        return True

    async def clear_tombstone(self, guild_id: int) -> bool:
        """Cancel a pending purge (the bot is in the server). True when one was cleared."""
        gid = guild_id_from(guild_id)
        config = self._collection(CONFIG_KEY)
        if gid is None or config is None:
            return False
        try:
            cleared = await config.update_one(
                {"_id": str(gid), TOMBSTONE_FIELD: {"$exists": True}},
                {"$unset": {TOMBSTONE_FIELD: ""}},
            )
        except Exception as exc:
            logger.error(f"Could not cancel the pending deletion of guild {gid} ({type(exc).__name__})")
            return False
        if cleared:
            logger.info(f"Guild {gid}: pending deletion cancelled, the bot is in the server")
        return bool(cleared)

    async def release_present(self, guild_id: int) -> bool:
        """The bot is in this server, so its tombstone goes now, not when it comes due (a
        stale one would otherwise sit there for 48 hours), and whatever the server's removal
        stopped in memory is rebuilt. True when a tombstone was cleared."""
        if not await self.clear_tombstone(guild_id):
            return False
        self._resume_runtime(int(guild_id))
        return True

    def _resume_runtime(self, gid: int) -> None:
        """Rebuild one present server's reminders (what ``on_guild_remove`` cancelled), through
        StartUp's tracked per-server task. Never raises."""
        try:
            startup = self.bot.get_cog("StartUp")
            guild = self.bot.get_guild(gid)
            if startup is not None and guild is not None:
                startup.start_guild(guild)
        except Exception as exc:
            logger.warning(f"Could not rebuild guild {gid}'s reminders ({type(exc).__name__})")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild) -> None:
        gid = guild_id_from(getattr(guild, "id", None))
        if gid is None:
            return
        channel_ids = [c.id for c in (getattr(guild, "channels", None) or [])]
        # This process's own timers and caches for the server go either way.
        self._forget_runtime(gid, channel_ids=channel_ids)
        if not self.owns_data():
            # A non-production application (a dev bot invited to a production server) was
            # removed; the production bot may still be in that server. Its stored data is
            # not this process's to mark.
            logger.info(f"Guild {gid}: removed, but this is not the production application; no tombstone written")
            return
        await self.set_tombstone(gid)

    @commands.Cog.listener()
    async def on_guild_join(self, guild) -> None:
        gid = guild_id_from(getattr(guild, "id", None))
        if gid is None:
            return
        if not self.owns_data():
            # A dev bot joining a server the production bot has left must not cancel the
            # production bot's pending deletion.
            logger.info(f"Guild {gid}: joined, but this is not the production application; tombstone left as it is")
            return
        await self.clear_tombstone(gid)

    # -- reconcile --------------------------------------------------------------

    async def _stored_guild_ids(self, config) -> Tuple[Set[int], Set[int]]:
        """(every server id owning stored data, those with a tombstone already).

        Reads the settings documents' ids (one per server ever configured), the directory's
        ids (one per server ever joined) and the distinct ids of ``usage_daily`` (answered
        from its ``(guild_id, date)`` index). The settings read must succeed (it is where
        tombstones live); a failed directory or usage read only narrows this pass.
        """
        stored: Set[int] = set()
        tombstoned: Set[int] = set()
        skipped = 0
        docs = await config.find_many({}, projection={"_id": 1, TOMBSTONE_FIELD: 1})
        for doc in docs:
            gid = guild_id_from(doc.get("_id"), allow_int=False)
            if gid is None:
                skipped += 1
                continue
            stored.add(gid)
            if doc.get(TOMBSTONE_FIELD) is not None:
                tombstoned.add(gid)

        directory = self._collection(DIRECTORY_KEY)
        if directory is not None:
            try:
                rows = await directory.find_many({}, projection={"guild_id": 1, "_id": 0})
            except Exception as exc:
                logger.warning(f"Server data sweep could not read the server directory ({type(exc).__name__})")
            else:
                for row in rows:
                    gid = guild_id_from(row.get("guild_id"), allow_int=False)
                    if gid is None:
                        skipped += 1
                    else:
                        stored.add(gid)

        usage = self._collection(USAGE_KEY)
        if usage is not None:
            try:
                values = await usage.collection.distinct("guild_id")
            except Exception as exc:
                logger.warning(f"Server data sweep could not read the usage counts ({type(exc).__name__})")
            else:
                for value in values:
                    gid = guild_id_from(value, allow_int=False)
                    if gid is None:
                        skipped += 1
                    else:
                        stored.add(gid)

        if skipped:
            logger.warning(f"Server data sweep: {skipped} stored id(s) are not server ids and were skipped")
        return stored, tombstoned

    async def reconcile(self) -> int:
        """Clear the tombstone of every server the bot is in, whatever its due time (and
        restore what its removal stopped), then tombstone every server with stored data that
        the bot is not in and that has no tombstone yet (48 hours from now). Never deletes.
        Returns how many it marked."""
        if not self.started() or not self.owns_data():
            return 0
        present = self._present_ids()
        config = self._collection(CONFIG_KEY)
        if present is None or config is None:
            return 0
        try:
            stored, tombstoned = await self._stored_guild_ids(config)
        except Exception as exc:
            logger.warning(f"Server data sweep could not read the stored servers ({type(exc).__name__})")
            return 0
        for gid in sorted(tombstoned & present):
            if self.started() and self.bot_is_in(gid):
                await self.release_present(gid)
        candidates = sorted(gid for gid in stored if gid not in present and gid not in tombstoned)
        if len(candidates) > MAX_NEW_TOMBSTONES_PER_PASS:
            logger.info(
                f"Server data sweep: {len(candidates)} departed servers found, marking "
                f"{MAX_NEW_TOMBSTONES_PER_PASS} this pass")
            candidates = candidates[:MAX_NEW_TOMBSTONES_PER_PASS]
        purge_at = int(time.time()) + PURGE_GRACE_SECONDS
        marked = 0
        for gid in candidates:
            if not self.started() or self.bot_is_in(gid):
                continue
            try:
                # Only where no tombstone exists: an existing one keeps its own time.
                changed = await config.update_one(
                    {"_id": str(gid), TOMBSTONE_FIELD: {"$exists": False}},
                    {"$set": {TOMBSTONE_FIELD: purge_at}},
                    upsert=True,
                )
            except Exception as exc:
                # A duplicate key here means another writer added a tombstone meanwhile.
                logger.warning(f"Could not mark departed guild {gid} for deletion ({type(exc).__name__})")
                continue
            if changed:
                marked += 1
                logger.info(
                    f"Guild {gid}: the bot is not in this server but its data is still stored; "
                    f"marked for deletion at {purge_at}")
        return marked

    # -- purge ------------------------------------------------------------------

    async def purge_due(self) -> int:
        """Purge every server whose tombstone has come due (at most ``MAX_PURGES_PER_PASS``).
        A server the bot is in has its tombstone cleared instead. Returns how many purged."""
        config = self._collection(CONFIG_KEY)
        if config is None or not self.started() or not self.owns_data():
            return 0
        now = int(time.time())
        try:
            due = await config.find_many(
                {TOMBSTONE_FIELD: {"$lte": now}},
                projection={"_id": 1, TOMBSTONE_FIELD: 1},
                limit=MAX_PURGES_PER_PASS,
            )
        except Exception as exc:
            logger.warning(f"Server data sweep could not read the pending deletions ({type(exc).__name__})")
            return 0
        purged = 0
        for doc in due:
            if not self.started() or self._present_ids() is None:
                break
            gid = guild_id_from(doc.get("_id"), allow_int=False)
            if gid is None:
                logger.warning("Server data sweep skipped a pending deletion whose id is not a server id")
                continue
            if self.bot_is_in(gid):
                await self.clear_tombstone(gid)
                continue
            gone = await self.discord_says_gone(gid)
            if gone is False:
                await self.clear_tombstone(gid)
                continue
            if gone is None:
                continue
            try:
                if await self.purge_guild(gid, doc.get(TOMBSTONE_FIELD)):
                    purged += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"Purge of guild {gid} failed ({type(exc).__name__}); retried next sweep")
        return purged

    async def discord_says_gone(self, guild_id: int) -> Optional[bool]:
        """Ask Discord whether the bot is still in this server, before anything is deleted.

        True only when Discord answers Unknown Guild (``NotFound``) or no access
        (``Forbidden``). False when the fetch succeeds: the bot is in the server. None for
        any other outcome (an HTTP error, a timeout), which decides nothing.
        """
        try:
            await asyncio.wait_for(self.bot.fetch_guild(int(guild_id)), FETCH_TIMEOUT_SECONDS)
        except (discord.NotFound, discord.Forbidden):
            return True
        except Exception as exc:
            logger.warning(
                f"Guild {guild_id}: Discord could not confirm the bot left ({type(exc).__name__}); "
                f"the deletion waits for the next sweep")
            return None
        logger.info(f"Guild {guild_id}: Discord says the bot is in this server; deletion cancelled")
        return False

    async def _forget_usage_counts(self, gid: int) -> None:
        counter = getattr(self.bot, "usage_counter", None)
        if counter is not None:
            await counter.forget(str(gid))

    def _data_steps(self, gid: int) -> tuple:
        """Every delete of one server's stored data, bar its audit log and its settings
        document, which each caller handles its own way. The ONE list: a new collection that
        holds a server's data goes here, and both the 48 hour purge and the panel's Delete
        Server Data then cover it."""
        return (
            ("unwritten usage counts", lambda: self._forget_usage_counts(gid)),
            (USAGE_KEY, lambda: self._delete_many(USAGE_KEY, {"guild_id": str(gid)})),
            (DIRECTORY_KEY, lambda: self._delete_many(DIRECTORY_KEY, {"guild_id": str(gid)})),
            (INCIDENTS_KEY, lambda: self._delete_many(INCIDENTS_KEY, {"guild_id": str(gid)})),
        )

    async def reset_guild(self, guild: discord.Guild) -> bool:
        """The admin panel's Delete Server Data (2026-12-29): empty a server the bot is STILL
        in and leave it on defaults. True only when every delete went through.

        Deletes the purge's own list and the settings document (settings, bump times); keeps
        the audit log. Asked for by a Manage Server holder of this very server, so none of the
        purge's "is the bot really gone" checks apply. A failed step is logged by type, the
        rest still run, and running it again only finds less."""
        gid = guild_id_from(guild.id)
        config = self._collection(CONFIG_KEY)
        if gid is None or config is None:
            return False
        channel_ids = [channel.id for channel in guild.channels]
        self._forget_runtime(gid, channel_ids=channel_ids)
        await self._remove_countdown(gid)

        complete = True
        steps = (*self._data_steps(gid),
                 (CONFIG_KEY, lambda: config.delete_one({"_id": str(gid)})))
        for name, step in steps:
            try:
                await step()
            except Exception as exc:
                complete = False
                logger.error(f"Delete Server Data: {name} failed for guild {gid} ({type(exc).__name__})")

        # Again: a bump or redraw that was already running may have started something since.
        self._forget_runtime(gid, channel_ids=channel_ids)
        await self._start_over(guild)
        return complete

    async def _remove_countdown(self, gid: int) -> None:
        """Delete the posted countdown while its message id is still stored; without the id
        no later countdown would ever replace it. Never raises."""
        try:
            handler = self.bot.get_cog("BumpHandler")
            if handler is not None:
                stored = await self.bot.guild_config_manager.get_config(gid, strict=True)
                await handler.embed_manager.remove_countdowns(gid, stored)
        except Exception as exc:
            logger.warning(f"Could not remove guild {gid}'s countdown ({type(exc).__name__})")

    async def _start_over(self, guild: discord.Guild) -> None:
        """What a join sets up and what other parts remember of this server (never raises)."""
        try:
            usage = self.bot.get_cog("UsageTracking")
            if usage is not None:
                await usage.on_guild_join(guild)
        except Exception as exc:
            logger.warning(f"Could not save guild {guild.id}'s details again ({type(exc).__name__})")
        try:
            from storage.settings.incidents import get_incidents

            if get_incidents.store is not None:
                await get_incidents.store.forget_guild(guild.id)
        except Exception as exc:
            logger.warning(f"Could not drop guild {guild.id}'s failures from memory ({type(exc).__name__})")

    async def _delete_many(self, key: str, flt: Dict[str, Any]) -> None:
        collection = self._collection(key)
        if collection is None:
            raise RuntimeError(f"collection {key} is not registered")
        deleted = await collection.delete_many(flt)
        if deleted:
            logger.info(f"Deleted {deleted} document(s) from {key} for one guild")

    async def purge_guild(self, guild_id: int, purge_at: Any) -> bool:
        """Delete everything stored for one departed server (see the module docstring).

        ``purge_at`` is the tombstone value that started this purge; the settings document is
        deleted only while it still holds it. Returns True when the purge finished. Each step
        is isolated: a failure is logged by type only, the others still run, the tombstone
        stays and the next sweep runs the purge again (every step deletes by server id, so a
        rerun only finds less). Stops, keeping everything left, the moment the bot is in the
        server again. Refuses outright unless this process is the production application, and
        unless the server's settings still hold exactly that tombstone (re-read here, just
        before the first delete).
        """
        if not self.owns_data():
            return False
        gid = guild_id_from(guild_id)
        config = self._collection(CONFIG_KEY)
        if gid is None or purge_at is None or isinstance(purge_at, bool) or config is None:
            return False
        try:
            current = await config.find_one({"_id": str(gid), TOMBSTONE_FIELD: purge_at})
        except Exception as exc:
            logger.warning(
                f"Purge of guild {gid}: its pending deletion could not be re-read "
                f"({type(exc).__name__}); retried next sweep")
            return False
        if current is None:
            logger.info(f"Guild {gid}: its pending deletion changed since this sweep read it; left as it is")
            return False
        logger.info(f"Purging the data of departed guild {gid} (its 48 hours have passed)")
        self._forget_runtime(gid)

        steps = (
            *self._data_steps(gid),
            (AUDIT_KEY, lambda: self._delete_many(AUDIT_KEY, {
                "guild_id": {"$in": [str(gid), gid]},
                "created_at": {"$not": {"$type": "date"}},
            })),
        )
        complete = True
        for name, step in steps:
            if self.bot_is_in(gid):
                logger.info(f"Guild {gid}: the bot is back in the server; purge stopped")
                await self.clear_tombstone(gid)
                return False
            try:
                await step()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                complete = False
                logger.error(
                    f"Purge step {name} failed for guild {gid} ({type(exc).__name__}); "
                    f"the tombstone stays and the next sweep tries again")
        if not complete:
            return False
        if self.bot_is_in(gid):
            await self.clear_tombstone(gid)
            return False

        # Last: the settings document, which carries the tombstone.
        try:
            deleted = await config.delete_one({"_id": str(gid), TOMBSTONE_FIELD: purge_at})
        except Exception as exc:
            logger.error(
                f"Purge of guild {gid}: its settings could not be deleted ({type(exc).__name__}); "
                f"retried next sweep")
            return False
        self._forget_runtime(gid)
        if deleted:
            logger.info(f"Guild {gid}: data deleted")
        else:
            logger.info(f"Guild {gid}: settings kept, its deletion was cancelled while the purge ran")
        return True

    def _forget_runtime(self, gid: int, *, channel_ids: Iterable[int] = ()) -> None:
        """Drop everything held in memory for one server (never raises)."""
        try:
            handler = self.bot.get_cog("BumpHandler")
            if handler is not None:
                handler.forget_guild(gid, channel_ids=channel_ids)
        except Exception as exc:
            logger.warning(f"Could not drop guild {gid}'s reminders from memory ({type(exc).__name__})")
        try:
            timer_handler = getattr(self.bot, "timer_handler", None)
            if timer_handler is not None:
                timer_handler.cancel_by_scope(guild_id=gid)
        except Exception as exc:
            logger.warning(f"Could not cancel guild {gid}'s timers ({type(exc).__name__})")
        for name in ("guild_config_manager", "setup_gatekeeper"):
            try:
                manager = getattr(self.bot, name, None)
                if manager is not None:
                    manager.invalidate(gid)
            except Exception as exc:
                logger.warning(f"Could not drop guild {gid} from {name} ({type(exc).__name__})")


async def setup(bot: commands.Bot):
    await bot.add_cog(GuildRetention(bot))
