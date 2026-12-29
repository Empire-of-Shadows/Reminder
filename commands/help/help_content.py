"""
Category content for the /help command.

Plain data module (no setup(), so the cog loader leaves it alone). The view
and cog live in help_commands.py.

TextDisplay formatting rules (verified against live rendering):
  - Bold (**text**) does NOT auto-newline. Append \\n explicitly after every
    bold header.
  - Use unicode bullets instead of dash list markers.
  - Keep each body well under the 4000-char TextDisplay limit.
"""

from dataclasses import dataclass
from typing import Optional

import discord

DASHBOARD_URL = "https://reminder.eosofficial.club"
PRIVACY_URL = "https://eosofficial.club/privacy"

# This bot's own invite into the Empires Support server. Joining through it gives
# the member the Imperial Reminder role, so staff know which bot the question is
# about. The admin engine reads it through admin/settings/bindings.py
# (SUPPORT_INVITE_URL); the dashboard keeps a copy in dashboard/frontend/src/links.ts.
SUPPORT_INVITE_URL = "https://discord.gg/x4Y6j764Zk"

# This bot's section of the public wiki: what it does and how to set it up. /help
# links to it; the dashboard keeps a copy in dashboard/frontend/src/links.ts
# (pinned by test_help_support_button.py).
WIKI_URL = "https://wiki.eosofficial.club/bots/imperialreminder"

# The line every UNEXPECTED failure ends with (a crash or exception path, never an
# expected refusal). Same wording as the admin engine's SUPPORT_LINE_TEMPLATE in
# admin/views/base.py; the <url> form stops Discord unfurling an invite card.
SUPPORT_LINE = (
    f"If this keeps happening, report it in the [support server](<{SUPPORT_INVITE_URL}>)."
)


@dataclass(frozen=True)
class HelpCategory:
    key: str
    label: str
    description: str  # select-option description, max 100 chars
    emoji: str
    accent: int
    thumbnail: Optional[str]  # asset filename; None = bot avatar
    admin_only: bool
    blurb: str  # short line beside the thumbnail
    body: str


OVERVIEW = HelpCategory(
    key="overview",
    label="Overview",
    description="What this bot does and how to use this help",
    emoji="\N{BOOKS}",
    accent=discord.Color.blue().value,
    thumbnail="help_overview.gif",
    admin_only=False,
    blurb="Automatic bump reminders, with nothing for you to run.",
    body=(
        "**What this bot does**\n"
        "It keeps track of when this server can be bumped again on the server-listing "
        "sites it is set up for, and posts a reminder when the wait is over, pinging the "
        "bump role if the server has one.\n"
        "\n"
        "**How it works for you**\n"
        "\N{BULLET} Bump the server as normal in the server's bump channel\n"
        "\N{BULLET} The bot sees the listing bot's success message and starts a countdown\n"
        "\N{BULLET} A status message shows how long is left, or which bots are ready now\n"
        "\N{BULLET} When the cooldown ends, a reminder is posted in that channel, pinging "
        "the bump role if one is set\n"
        "\n"
        "There is nothing to run and nothing to sign up for. All of that happens on its "
        "own, so the only thing that keeps the server bumped is somebody bumping it.\n"
        "\n"
        "**Using this help**\n"
        "Pick a category from the dropdown below. Only you can see this message. "
        "`/privacy` shows what is stored about you.\n"
        "\n"
        f"Server admins can configure everything at {DASHBOARD_URL} or with `/admin panel`."
    ),
)

REMINDERS = HelpCategory(
    key="reminders",
    label="Bump Reminders",
    description="How the countdown, the status message, and the ping work",
    emoji="\N{ALARM CLOCK}",
    accent=discord.Color(0x7603FF).value,  # matches the timer status embed
    thumbnail="help_reminders.gif",
    admin_only=False,
    blurb="The part that runs without anyone asking it to.",
    body=(
        "**Listing bots it can track**\n"
        "Disboard, BumpIt, Bump4You, WeBump, OneBump, GuildFinder, The Bannerhall, and Discadia. "
        "Default waits are 2 hours, except BumpIt at 1 hour and Discadia at 24 hours. An admin "
        "chooses which of them this server actually uses, and can pick the shorter wait OneBump "
        "(30 minutes), GuildFinder (90 minutes), and Discadia (12 or 6 hours) offer. A changed wait also moves the countdown already running.\n"
        "\n"
        "**What counts as a bump**\n"
        "Only a success message from one of those listing bots, posted in the server's "
        "bump channel. The bot checks who sent it, so typing \"bump done\" yourself does "
        "nothing, and messages in other channels are ignored.\n"
        "\n"
        "**The reminder**\n"
        "\N{BULLET} Only the bump role is ever pinged, and only if the server set one - "
        "never everyone, never you directly\n"
        "\N{BULLET} If two listing bots come due together, you get one message covering both\n"
        "\N{BULLET} An admin can replace the wording with the server's own message; "
        "a message without the role placeholder pings nobody\n"
        "\n"
        "**The status message**\n"
        "A few seconds after a bump, the bot posts a status message in the bump channel, or "
        "in the timers channel if the server set one, with a live countdown per listing bot and anything that is ready now. It replaces "
        "the previous one instead of piling up, and an admin can turn it off.\n"
        "\n"
        "**If the bot restarts**\n"
        "Countdowns are rebuilt from the last bump, so nothing is lost. A reminder that "
        "came due while the bot was offline still arrives, and only once, as long as that "
        "listing bot is still switched on and the bump channel is set."
    ),
)

ADMIN = HelpCategory(
    key="admin",
    label="Admin",
    description="Setup and configuration tools",
    emoji="\N{WRENCH}",
    accent=discord.Color.red().value,
    thumbnail="help_admin.png",
    admin_only=True,
    blurb="Configuration and setup. Manage Server or a Panel Access role required.",
    body=(
        "**`/admin panel`**\n"
        "The configuration panel for this server:\n"
        "\N{BULLET} **Core Setup** - bump channel, bump role, timers channel\n"
        "\N{BULLET} **Panel Access Roles** - which roles may open this panel and use the "
        "dashboard\n"
        "\N{BULLET} **Holiday Artwork** - whether the pictures in the bot's messages change for the holidays\n"
        "\N{BULLET} **Bump Bots** - which listing bots to watch, and the shorter wait OneBump, "
        "GuildFinder and Discadia offer\n"
        "\N{BULLET} **Messages** - custom reminder wording and the status "
        "message on/off\n"
        "\N{BULLET} **Delete Server Data** - empties what the bot stores for this server "
        "(Manage Server only)\n"
        "\n"
        "**First-time setup**\n"
        "Set a **Bump Channel** under Core Setup; Bump Bots and Messages stay locked until "
        "it is set. Then tick your listing bots under Bump Bots: none is ticked at the "
        "start, and nothing is tracked until one is. A **Bump Role** is optional: set one if the reminder "
        "should ping it. If somebody bumps before the Bump Channel "
        "is set, the bot posts a notice explaining what is missing, at most once a day. It does "
        "the same when a bump comes from a listing bot that is not ticked "
        "under Bump Bots.\n"
        "\n"
        "The bot needs View Channel, Send Messages, Embed Links and Read Message History in the bump channel. "
        "Attach Files is optional: without it, reminders and the countdown are posted without their artwork.\n"
        "\n"
        "**Who can open the panel**\n"
        "Anyone with Manage Server, plus any role added under Panel Access Roles. Those "
        "roles get the same full access on the web dashboard.\n"
        "\n"
        "**Web dashboard**\n"
        f"The same settings, apart from Holiday Artwork and Delete Server Data, are at {DASHBOARD_URL} - sign in with "
        "Discord. One login covers every Empire of Shadows dashboard."
    ),
)


CATEGORIES: dict[str, HelpCategory] = {
    c.key: c for c in (OVERVIEW, REMINDERS, ADMIN)
}
CATEGORY_ORDER: list[str] = list(CATEGORIES)
DEFAULT_CATEGORY = OVERVIEW.key
