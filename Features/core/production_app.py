"""Which Discord application owns ImperialReminder's stored data (pre-commit review 2026-12-09).

The leave-server sweep (``Features/core/guild_retention.py``) decides "the bot left a server"
from the guild cache and from ``fetch_guild``, and both answer for whichever application this
process is logged in as. A dev or test bot pointed at the production database is in none of
the production servers, so without this guard its sweep would tombstone, and 48 hours later
delete, every community's data. Only the production application may reconcile or purge.

``PRODUCTION_APPLICATION_ID`` is the production bot's application id. It is public (it is in
every invite link), not a secret, and deliberately a constant: no environment override, no
fallback, nothing claims it on a first run. ``None`` would refuse everything (fail closed).
Evidence for the value: the invite links in ``README.md`` (lines 7 and 85) use
``client_id=1374835282284777513``, and the member snapshot of the production community server
lists the bot user "Imperial Reminder" under that id
(``TestsAndMigrations/DiscordServer/snapshots/2026-11-14_snapshot.json``, line 4315).
"""

from __future__ import annotations

from typing import Any, Optional

#: The production bot's Discord application id (public; see the module docstring).
PRODUCTION_APPLICATION_ID: Optional[int] = 1374835282284777513


def owns_stored_data(bot: Any) -> bool:
    """True only when the constant is set and this process is logged in as that application.

    ``bot.application_id`` is None until discord.py has learned it (login or READY); None, or
    anything that is not an int, is a refusal.
    """
    expected = PRODUCTION_APPLICATION_ID
    if expected is None:
        return False
    try:
        actual = getattr(bot, "application_id", None)
    except Exception:
        return False
    if isinstance(actual, bool) or not isinstance(actual, int):
        return False
    return actual == expected


# One warning per process, shared by every caller (the leave-server sweep and the server
# directory), so a dev bot logs the refusal once, not once per cog or per pass.
_refusal_warned = False


def owns_stored_data_or_warn(bot: Any, log: Any) -> bool:
    """``owns_stored_data``, logging ONE warning per process (on ``log``, the caller's logger)
    the first time any caller is refused. The warning names both application ids."""
    global _refusal_warned
    if owns_stored_data(bot):
        return True
    if not _refusal_warned:
        _refusal_warned = True
        log.warning(
            f"Server data writes are off in this process: it is logged in as application "
            f"{getattr(bot, 'application_id', None)}, not the production application "
            f"{PRODUCTION_APPLICATION_ID}. Only the production bot may mark, list or delete "
            f"stored servers (the leave-server sweep and the server directory), because a "
            f"test bot can share the production database.")
    return False
