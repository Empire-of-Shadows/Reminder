"""Central lookup for ImperialReminder's in-bot artwork under ``assets/``, and the one
place reminder artwork is sent from (wired 2026-12-09; the files sat unused before).

The art is decoration, so it never costs a message:

- **Fallback.** A missing or unreadable file, a channel where the bot lacks Attach Files,
  or a channel whose permissions cannot be read (no server, so a DM) sends the message
  exactly as it was sent before the art existed. A send refused WITH the file with any
  4xx (403, 413 for the size, or anything else Discord rejects) is sent again at once
  without it; a 5xx or a non-HTTP error is raised, never retried.
- **Upload once.** Art is uploaded only when a message is first sent. An edit never
  uploads: ``message.edit`` without ``attachments=`` keeps every attachment the message
  has (discord.py 2.7 then sends no ``attachments`` key at all), so ``keep_art_on_edit``
  points the thumbnail back at the file the message already carries, and a message
  that never got the file is edited exactly as before.
- **A fresh ``discord.File`` per send.** A File is read once by the upload and cannot
  be sent twice, so ``reminder_file`` builds a new one every call.

Placement follows ``/help``: every reminder image is a square crest, so on an embed it
is the thumbnail. The reminder ping is plain text, which has no thumbnail slot, so its
crest is attached under the text.

Holiday versions (2026-12-17): every picture has a Halloween, Christmas and New Year
version at ``assets/holidays/<holiday>/<the standard path>``, same file name. Which one a
server is shown is ``utils/holiday_art.holiday_for_guild`` (the calendar, unless the
server switched Holiday Artwork off in the admin panel). ``send_with_art`` asks for the
server of the channel it sends to, so no caller passes anything. A holiday file that is
missing falls back to the standard picture, and the file is always sent under its
standard name, which is what ``keep_art_on_edit`` matches on: a countdown posted with a
holiday crest keeps that crest when it is edited in place.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import discord

from storage.log import get_logger
from utils.holiday_art import holiday_for_guild

logger = get_logger("ReminderArt")

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
REMINDERS_FOLDER = "reminders"
REMINDERS_DIR = ASSETS_DIR / REMINDERS_FOLDER
#: Holiday versions live at ``assets/holidays/<holiday>/<the standard path>``.
HOLIDAYS_FOLDER = "holidays"

# Which crest goes on which message.
REMINDER_ART = "bump_ready.gif"       # "time to bump again" ping (handler._delayed_send)
COUNTDOWN_ART = "bump_countdown.png"  # the countdown embed (embed_manager._delayed_update)
DETECTED_ART = "bump_detected.png"    # the countdown when (re)posted right after a detected bump
SETUP_ART = "bump_setup.png"          # the two "Bump Detected" setup notices (handler nudges)
PRIVACY_ART = "privacy_shield.png"    # the /privacy panel (engine picture slot, privacy_cog)


def art_path(relative: str, holiday: Optional[str] = None) -> Optional[Path]:
    """The file for a picture named by its path under ``assets/`` (``help_overview.gif``,
    ``avatars/bot-avatar.gif``): the holiday's version when ``holiday`` is given and that
    file exists, else the standard one, else None."""
    if holiday:
        seasonal = ASSETS_DIR / HOLIDAYS_FOLDER / holiday / relative
        if seasonal.is_file():
            return seasonal
    path = ASSETS_DIR / relative
    return path if path.is_file() else None


def reminder_asset(filename: str, holiday: Optional[str] = None) -> Optional[Path]:
    """A crest under ``assets/reminders/``: the holiday's version when ``holiday`` is given
    and that file exists, else the standard one, else None."""
    if holiday:
        seasonal = ASSETS_DIR / HOLIDAYS_FOLDER / holiday / REMINDERS_FOLDER / filename
        if seasonal.is_file():
            return seasonal
    path = REMINDERS_DIR / filename
    return path if path.is_file() else None


def reminder_file(filename: str, holiday: Optional[str] = None) -> Optional[discord.File]:
    """A new ``discord.File`` for this crest (the holiday's version when there is one,
    under the standard file name), or None when it is missing or unreadable."""
    path = reminder_asset(filename, holiday)
    if path is None:
        return None
    try:
        return discord.File(path, filename=filename)
    except OSError as e:
        logger.warning(f"Could not open reminder art {filename}: {type(e).__name__}")
        return None


def attachment_url(filename: str) -> str:
    return f"attachment://{filename}"


def can_attach_in(channel) -> bool:
    """May the bot attach a file in this channel?

    Anything that cannot be read (no server, no member for the bot, no permissions)
    counts as no: without the art the message goes out as it always did.
    """
    guild = getattr(channel, "guild", None)
    me = getattr(guild, "me", None)
    permissions_for = getattr(channel, "permissions_for", None)
    if me is None or permissions_for is None:
        return False
    try:
        perms = permissions_for(me)
    except Exception:
        return False
    return getattr(perms, "attach_files", False) is True


def with_thumbnail(embed: discord.Embed, filename: str) -> discord.Embed:
    """A copy of ``embed`` with the crest as its thumbnail; the caller's embed is untouched."""
    art = embed.copy()
    art.set_thumbnail(url=attachment_url(filename))
    return art


def _is_4xx(error: discord.HTTPException) -> bool:
    """Discord answered with a 4xx: it refused the request before creating any message,
    so sending again without the art cannot post (or ping) twice."""
    status = getattr(error, "status", None)
    return isinstance(status, int) and 400 <= status < 500


def _expected_art_refusal(error: discord.HTTPException) -> bool:
    """The refusals the art is known to cause: no Attach Files (403) or too large (413 /
    Discord code 40005). Any other 4xx also falls back, but is logged as a warning."""
    return (isinstance(error, discord.Forbidden) or getattr(error, "status", None) == 413
            or getattr(error, "code", None) == 40005)


async def send_with_art(channel, filename: str, *args, embed: Optional[discord.Embed] = None, **kwargs):
    """``channel.send(*args, embed=embed, **kwargs)`` with this crest when it can be attached.

    With an embed the crest is its thumbnail; without one it is attached under the
    text. Every fallback sends the original arguments unchanged. Returns the message.

    The crest is the version the channel's server is shown (``holiday_for_guild``): the
    holiday's on its dates, unless that server switched Holiday Artwork off.
    """
    if embed is not None:
        kwargs["embed"] = embed
    file = None
    if can_attach_in(channel):
        server_id = getattr(getattr(channel, "guild", None), "id", None)
        file = reminder_file(filename, await holiday_for_guild(server_id))
    if file is None:
        return await channel.send(*args, **kwargs)
    art_kwargs = dict(kwargs)
    if embed is not None:
        art_kwargs["embed"] = with_thumbnail(embed, filename)
    try:
        return await channel.send(*args, file=file, **art_kwargs)
    except discord.HTTPException as e:
        # Only a 4xx falls back: a 5xx (or a non-HTTP error) may already have posted
        # the message, and a second send could ping twice.
        if not _is_4xx(e):
            raise
        guild_id = getattr(getattr(channel, "guild", None), "id", None)
        status, code = getattr(e, "status", None), getattr(e, "code", None)
        if _expected_art_refusal(e):
            logger.info(f"[{guild_id}] Sending without {filename}: refused with it ({status})")
        else:
            logger.warning(
                f"[{guild_id}] Sending without {filename}: Discord refused the send with it "
                f"(status {status}, code {code})"
            )
    finally:
        file.close()
    return await channel.send(*args, **kwargs)


def keep_art_on_edit(embed: discord.Embed, message, *filenames: str) -> discord.Embed:
    """The embed to edit ``message`` with, uploading nothing.

    The caller passes no ``attachments=``, so the message keeps the files it has. When
    one of them is one of these crests (the first that matches, in the order given) the
    new embed points its thumbnail at it again, so the message keeps whichever crest it
    was posted with (an edit whose embed lacked the thumbnail would drop the picture).
    Otherwise the embed is returned as it is.
    """
    names = {getattr(a, "filename", None) for a in (getattr(message, "attachments", None) or [])}
    for filename in filenames:
        if filename in names:
            return with_thumbnail(embed, filename)
    return embed
