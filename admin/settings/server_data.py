"""Delete Server Data: the admin panel entry that empties this server's stored data.

Bot-owned (2026-12-29, the fleet rollout after TheCodex and EcomRebuild). Under the panel's
Danger Zone divider: it deletes what the bot stores for the server the admin is in and puts
every setting back to its default. The bot stays in the server.

What is deleted is the departed-server purge's own list
(``Features/core/guild_retention.GuildRetention.reset_guild``), so new stored state added to
that list is covered here too. The one difference: the change history is kept.

The node is the engine's ``scoped_guild_action`` (``admin/actions/structure/scoped.py``):
Manage Server is checked on the pick, on Confirm and on the form's submit (a Panel Access Role
is not enough), the admin types the server id, a run that did not finish is never reported as
done, and one audit entry is written.
"""

from __future__ import annotations

from typing import Any, Dict

import discord

from storage.log import get_logger

from ..actions.structure import scoped_guild_action
from ..auth import manage_guild_pre_check_saying

logger = get_logger("ServerData")

NODE_KEY = "delete_server_data"
NODE_LABEL = "Delete Server Data"
NODE_DESCRIPTION = "Delete everything stored for this server and reset every setting."

CONFIRM_TEXT = (
    "This deletes what this bot stores for this server: every setting, the bump times, the "
    "daily usage counts and the notes of failed posts. The posted countdown is removed.\n\n"
    "Every setting goes back to its default, so reminders stop until you set a **Bump Channel** "
    "and tick your listing bots again. **Panel Access Roles** are cleared.\n\n"
    "Kept: the change history (each entry is deleted after a year), and reminders already "
    "posted in Discord. The server's name, icon and member count are saved again right away, "
    "because the bot is still here.\n\n"
    "This cannot be undone."
)

SUCCESS_TEXT = (
    "This server's stored data has been deleted, apart from what the confirmation listed as "
    "kept, and every setting is back to its default. Open **Core Setup** to start again."
)

FAILURE_TEXT = (
    "Not all of this server's data could be deleted. Some of it may already be gone. "
    f"Run **{NODE_LABEL}** again to finish; anything already deleted is skipped."
)

PRE_CHECK_SENTENCE = (
    "Only members with the **Manage Server** permission can delete this server's data."
)

AUDIT_VALUE = "all server data deleted, settings back to defaults"


async def _reset_server(guild: discord.Guild, interaction: discord.Interaction) -> Dict[str, Any]:
    """The engine action's runner. ``ok`` only when every delete went through."""
    retention = interaction.client.get_cog("GuildRetention")
    if retention is None or not await retention.reset_guild(guild):
        return {"ok": False, "message": FAILURE_TEXT}
    logger.info(f"Delete Server Data finished for guild {guild.id} (by user {interaction.user.id})")
    return {"ok": True, "message": SUCCESS_TEXT, "audit": AUDIT_VALUE}


DELETE_SERVER_DATA = scoped_guild_action(
    NODE_KEY,
    label=NODE_LABEL,
    description=NODE_DESCRIPTION,
    runner=_reset_server,
    typed_confirm=lambda guild: str(guild.id),
    confirm_text=CONFIRM_TEXT,
    pre_check=manage_guild_pre_check_saying(PRE_CHECK_SENTENCE),
    audit_action="delete",
)
DELETE_SERVER_DATA.category_group = "danger"
