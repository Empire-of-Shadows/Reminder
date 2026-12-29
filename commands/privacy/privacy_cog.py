"""
Privacy Cog - /privacy command for ImperialReminder.

ImperialReminder tracks servers, not members, so there are deliberately no
opt-out switches. The panel shows Overview (with live record count) and
Delete Data (redacting the member's identity from admin audit logs).
"""

import discord
from discord import app_commands
from discord.ext import commands

from admin.views.base import with_support_line
from admin.views.privacy_panel import (
    PrivacyDeleteResult,
    PrivacyPanelConfig,
    PrivacySession,
)
from commands.help.help_content import DASHBOARD_URL
from commands.privacy.privacy_actions import count_user_records, delete_user_data
from storage.log import get_logger
from utils.assets import PRIVACY_ART, reminder_asset
from utils.holiday_art import holiday_for_guild

logger = get_logger("PrivacyCog")


async def privacy_picture(guild_id=None):
    """The /privacy panel's picture: the shield crest in the version the server it is
    drawn in is shown (holiday artwork, ``utils/holiday_art.py``), or None when the file
    is missing.

    Resolved by the engine on every draw (``PrivacyPanelConfig.picture``), which hands it
    the server id and also handles Attach Files, DMs, upload refusal and upload-once itself.
    """
    return reminder_asset(PRIVACY_ART, await holiday_for_guild(guild_id))


class PrivacyCog(commands.Cog):
    """User-facing privacy overview and audit-log redaction for ImperialReminder."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _build_config(self) -> PrivacyPanelConfig:
        async def _overview_extra(user_id: int, guild_id: int) -> str:
            guild_count = await count_user_records(self.bot, user_id, guild_id)
            all_count = await count_user_records(self.bot, user_id, None)
            if guild_count is None or all_count is None:
                return (
                    "**Records naming you**\n"
                    "Could not count your audit entries right now."
                )
            return (
                "**Records naming you**\n"
                f"- In this server: **{guild_count}** settings-change record(s)\n"
                f"- Across all servers: **{all_count}** settings-change record(s)"
            )

        async def _delete_data(
            user_id: int, guild_id: int | None
        ) -> PrivacyDeleteResult:
            counts = await delete_user_data(self.bot, user_id, guild_id)
            total = counts.get("audit_log_entries", 0)
            noun = "record" if total == 1 else "records"
            return PrivacyDeleteResult(
                total=total,
                summary=f"- Stripped your name and Discord ID from **{total}** settings-change {noun}.",
                empty_message="Nothing to erase in that scope - no records name you.",
                title="Name Removed",
                message="Your name and Discord ID were taken off the records in {scope}.",
                footer="The change records themselves stay redacted so servers keep their settings history.",
            )

        return PrivacyPanelConfig(
            bot_name="Imperial Reminder",
            stored_summary=(
                "- Server-level bump settings and timers (none of which name you)\n"
                "- Admin audit log entries if you changed a server's settings\n"
                "- Technical logs, which can hold your name and ID, and your IP address when you use "
                "the dashboard. Old log files are deleted automatically\n"
                "- There are no per-member tracking switches because nothing per-member is collected"
            ),
            not_stored_summary=(
                "- Member profiles, stats, leaderboards, or activity\n"
                "- Messages in bump channels or DMs\n"
                "- Your email address or location"
            ),
            delete_summary=(
                "- Strips your name and Discord ID from every settings-change audit entry naming you"
            ),
            delete_keeps=(
                "- The redacted change records themselves, so servers keep a history of what changed and when\n"
                "- Technical logs, which are deleted on their own schedule"
            ),
            dashboard_url=f"{DASHBOARD_URL}/me/privacy",
            overview_extra=_overview_extra,
            delete_data=_delete_data,
            picture=privacy_picture,
        )

    @app_commands.command(name="privacy", description="View what data is stored and redact your records")
    @app_commands.checks.cooldown(1, 60.0)
    async def privacy(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message(
                "This command can only be used in a server.",
                ephemeral=True,
            )
            return

        session = PrivacySession(
            self._build_config(),
            user_id=interaction.user.id,
            guild_id=interaction.guild.id,
            guild_name=interaction.guild.name,
        )
        await session.start(interaction)

    @privacy.error
    async def privacy_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ):
        if isinstance(error, app_commands.CommandOnCooldown):
            message = f"Please wait {error.retry_after:.0f} seconds before using this command again."
        else:
            logger.error(
                f"Privacy command error: {error}",
                exc_info=(type(error), error, error.__traceback__),
            )
            message = with_support_line("An unexpected error occurred.")
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException as exc:
            logger.warning(f"Could not send /privacy error reply: {exc}")


async def setup(bot: commands.Bot):
    await bot.add_cog(PrivacyCog(bot))
