"""Setup gate seam - ImperialReminder (bot-owned, NOT vendored).

The cached "is this guild configured enough?" check, now backed by the engine
``storage.services.setup_gate.SetupGate`` (bounded TimedLRUCache, miss-vs-False
sentinel, fail-open on loader errors). This seam keeps the pre-migration public API
(singleton ``setup_gatekeeper`` with ``set_config_manager`` / ``is_setup_complete`` /
``check_or_notify`` / ``invalidate``) and the discord-facing notify embed, which the
engine deliberately does not carry.

Requirement: a bump channel must be configured (``require_all("bump_channel")``).
The bump role is optional (owner ruling 2026-12-04): without one, reminders still
run and are posted without a ping.
"""

from typing import Optional

import discord

from storage.log import get_logger
from storage.services.setup_gate import SetupGate, require_all

logger = get_logger("setup_gatekeeper")


class SetupGatekeeper:
    """Guards bot functionality behind a minimum setup requirement (a Bump Channel)."""

    def __init__(self):
        self._gate: Optional[SetupGate] = None

    def set_config_manager(self, config_manager) -> None:
        """Wire the guild config manager in; builds the engine gate over it."""
        async def _load(guild_id):
            config = await config_manager.get_config(int(guild_id))
            return config.to_dict()

        self._gate = SetupGate(
            _load,
            require_all("bump_channel"),
            max_size=200,
            ttl=120,
        )
        logger.info("SetupGatekeeper linked to GuildConfigManager (engine SetupGate)")

    async def is_setup_complete(self, guild_id: int) -> bool:
        if self._gate is None:
            return True  # not wired yet - fail open, same as before
        return await self._gate.is_complete(guild_id)

    async def check_or_notify(self, interaction: discord.Interaction) -> bool:
        """Guard a slash command behind completed setup.

        Currently unused: this bot has no user-facing commands to guard (its only
        commands are /admin panel and /help). Kept wired and
        correct so the first command that needs gating can just call it, and so its
        wording cannot drift from the nudge the bump handler sends.
        """
        if not interaction.guild:
            return True
        if await self.is_setup_complete(interaction.guild.id):
            return True

        # Deferred: admin/__init__ pulls in the whole panel engine, which reads back
        # into storage - importing it at module scope here would close a cycle.
        from admin.setup_notice import setup_notice_embed

        embed = await setup_notice_embed(
            interaction.guild,
            what="bump reminders",
            path="Core Setup",
            viewer=interaction.user if isinstance(interaction.user, discord.Member) else None,
            detail=(
                "Reminders stay off until a **Bump Channel** is set. A **Bump Role** "
                "is optional: set one if the reminder should ping it."
            ),
            title="Setup Required",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return False

    def invalidate(self, guild_id: int) -> None:
        if self._gate is not None:
            self._gate.invalidate(guild_id)


setup_gatekeeper = SetupGatekeeper()
