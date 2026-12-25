"""
Help Command System

/help - ephemeral Components v2 panel: one accent-colored container per page
(Section + Thumbnail header, Separator, body text) with a category select for
navigation, a dashboard link, and a close button. Each select interaction
builds a fresh view and edits the original message, matching the admin panel
pattern. Category content lives in help_content.py.

A page's crest is the server's version of it (utils/holiday_art.py): the holiday's
picture on its dates unless the server switched Holiday Artwork off, asked for when
/help opens and again on every category pick, and sent under the standard file name.

Deliberately NOT behind ``setup_gatekeeper.check_or_notify``: this bot's help is
what explains how to finish setup, so it has to work on an unconfigured guild.
"""

import os
from pathlib import Path

import discord
from discord import ui, app_commands
from discord.ext import commands

from storage.log import get_logger

from Features.interaction_errors import SupportAwareViewMixin
from utils.assets import art_path
from utils.holiday_art import holiday_for_guild
from commands.help.help_content import (
    CATEGORIES,
    CATEGORY_ORDER,
    DASHBOARD_URL,
    DEFAULT_CATEGORY,
    SUPPORT_INVITE_URL,
    SUPPORT_LINE,
    WIKI_URL,
)

logger = get_logger(__name__)

ASSETS_DIR = Path(__file__).parent.parent.parent / "assets"


# Shown under a page whose picture had to be dropped. Discord checks Attach Files even
# on an ephemeral reply, so without it the whole reply would be refused.
MISSING_ATTACH_NOTE = (
    "-# This page's picture is hidden because I am missing the **Attach Files** "
    "permission here. An admin can grant it to my role."
)


def _usage_id(name: str) -> str:
    """``reminder:help:<name>:<nonce>``. The first three segments are the stable name the usage
    counter records (``Features/usage_tracking.py``). The nonce keeps every render's ids
    unique, as discord.py's own random ids did: picking a category edits the message with a
    fresh view and then stops the old one, and discord.py files both views' components under
    the same message by custom_id, so a repeated id would be unregistered by that stop."""
    return f"reminder:help:{name}:{os.urandom(16).hex()}"


def can_attach_files(interaction: discord.Interaction) -> bool:
    """May a reply to this interaction carry a file?

    ``app_permissions`` is what the bot holds where the interaction happened (Discord
    grants Attach Files automatically in DMs). Missing data counts as allowed, which
    is how /help behaved before this check existed.
    """
    perms = getattr(interaction, "app_permissions", None)
    return perms is None or bool(perms.attach_files)


class ReminderHelpView(SupportAwareViewMixin, ui.LayoutView):
    """Ephemeral help panel with a category-selector dropdown."""

    def __init__(
        self,
        bot: commands.Bot,
        is_admin: bool,
        current_key: str = DEFAULT_CATEGORY,
        can_attach: bool = True,
        timeout: float = 300.0,
        holiday: str | None = None,
    ):
        super().__init__(timeout=timeout)
        self.bot = bot
        self.is_admin = is_admin
        # The holiday whose version of the page crest this server is shown, or None.
        self.holiday = holiday
        category = CATEGORIES.get(current_key)
        if category is None or (category.admin_only and not is_admin):
            current_key = DEFAULT_CATEGORY
        self.current_key = current_key
        # False when the bot lacks Attach Files here: pictures are dropped.
        self.can_attach = can_attach
        # Files the sender must attach alongside this view (page thumbnail).
        self.files: list[discord.File] = []
        self._populate()

    def _visible_keys(self) -> list[str]:
        return [
            key for key in CATEGORY_ORDER
            if self.is_admin or not CATEGORIES[key].admin_only
        ]

    def _populate(self) -> None:
        category = CATEGORIES[self.current_key]

        picture = None
        if category.thumbnail and self.can_attach:
            picture = art_path(category.thumbnail, self.holiday) or ASSETS_DIR / category.thumbnail
        if picture is not None and picture.is_file():
            media = f"attachment://{category.thumbnail}"
            self.files = [discord.File(picture, filename=category.thumbnail)]
        else:
            media = str(self.bot.user.display_avatar.url)
            self.files = []

        header = ui.Section(accessory=ui.Thumbnail(media=media))
        header.add_item(ui.TextDisplay(f"# {category.emoji} {category.label}"))
        header.add_item(ui.TextDisplay(category.blurb))

        container = ui.Container()
        container.accent_color = category.accent
        container.add_item(header)
        container.add_item(ui.Separator())
        container.add_item(ui.TextDisplay(category.body))
        if category.thumbnail and not self.can_attach:
            container.add_item(ui.TextDisplay(MISSING_ATTACH_NOTE))
        self.add_item(container)

        select = ui.Select(
            custom_id=_usage_id("category"),
            placeholder="Pick a help category...",
            options=[
                discord.SelectOption(
                    label=CATEGORIES[key].label,
                    value=key,
                    description=CATEGORIES[key].description,
                    emoji=CATEGORIES[key].emoji,
                    default=(key == self.current_key),
                )
                for key in self._visible_keys()
            ],
        )
        select.callback = self._on_select
        self.add_item(ui.ActionRow(select))

        dashboard_btn = ui.Button(label="Dashboard", url=DASHBOARD_URL)
        # This bot's own invite, so joining through it gives the member this bot's role.
        support_btn = ui.Button(label="Support Server", url=SUPPORT_INVITE_URL)
        wiki_btn = ui.Button(label="Wiki", url=WIKI_URL)
        close_btn = ui.Button(
            label="Close", style=discord.ButtonStyle.secondary, custom_id=_usage_id("close"))
        close_btn.callback = self._on_close
        self.add_item(ui.ActionRow(dashboard_btn, wiki_btn, support_btn, close_btn))

    async def _on_select(self, interaction: discord.Interaction) -> None:
        selected = (interaction.data or {}).get("values", [DEFAULT_CATEGORY])[0]
        # Asked again on every pick, never taken from when /help opened: a member who
        # lost panel access since then gets the pages everyone gets.
        is_admin = await has_panel_access(interaction.user, interaction.guild)
        refreshed = ReminderHelpView(
            self.bot,
            is_admin,
            current_key=selected,
            can_attach=can_attach_files(interaction),
            timeout=self.timeout or 300.0,
            holiday=await holiday_for_guild(getattr(interaction, "guild_id", None)),
        )
        await interaction.response.edit_message(
            view=refreshed, attachments=refreshed.files
        )
        self.stop()

    async def _on_close(self, interaction: discord.Interaction) -> None:
        closed = ui.LayoutView()
        closed.add_item(ui.TextDisplay("Help closed. Run /help any time."))
        await interaction.response.edit_message(view=closed, attachments=[])
        self.stop()


async def has_panel_access(user, guild) -> bool:
    """The panel's own access rule: Manage Server or a Panel Access role.

    Asked when /help opens AND on every category pick (2026-12-20), never kept from
    the open, so a member who lost access since gets only the pages everyone gets.
    Fails closed: a lookup that fails is no admin pages (the member still gets every
    member page).
    """
    if guild is None or not isinstance(user, discord.Member):
        return False
    try:
        from admin.settings.bindings import resolve_panel_role  # deferred: pulls the panel engine
        return await resolve_panel_role(user, guild.id) == "admin"
    except Exception as e:
        logger.warning(f"Panel access lookup failed for /help in guild {guild.id}: {e}")
        return False


class HelpCommands(commands.Cog):
    """Public /help command. Ephemeral, browses categories via dropdown."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        logger.info("HelpCommands cog initialized")

    @app_commands.command(name="help", description="\N{BOOKS} View bot commands and documentation")
    @app_commands.guild_only()
    async def help(self, interaction: discord.Interaction):
        try:
            is_admin = await has_panel_access(interaction.user, interaction.guild)
            view = ReminderHelpView(
                self.bot, is_admin, can_attach=can_attach_files(interaction),
                holiday=await holiday_for_guild(getattr(interaction, "guild_id", None)),
            )
            await interaction.response.send_message(
                view=view, files=view.files, ephemeral=True
            )
            logger.info(
                f"Help command invoked by {interaction.user} (Admin: {is_admin})",
                extra={
                    "user_id": str(interaction.user.id),
                    "is_admin": is_admin,
                },
            )
        except Exception as e:
            logger.error(f"Error in help command: {e}", exc_info=True)
            if not interaction.response.is_done():
                await interaction.response.send_message(
                    "An error occurred while loading the help menu. Please try again later."
                    f"\n\n{SUPPORT_LINE}",
                    ephemeral=True,
                )


async def setup(bot: commands.Bot):
    await bot.add_cog(HelpCommands(bot))
    logger.info("HelpCommands cog loaded successfully")
