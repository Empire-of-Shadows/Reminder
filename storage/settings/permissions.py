"""ImperialReminder's permission manifest (bot-owned seam; template
``EmpireSystems/Settings/storage/permissions_reference.py``).

The one declaration of what the bot installs with and what each feature needs from Discord.
The admin panel (``PanelNode.permission_feature`` / ``permission_setting``), the runtime
guard (``storage.permissions.guard``) and the dashboard save all read it, so a need is
written here once (owner go 2026-12-29).

Two kinds of entry, on purpose:

- ``CORE_SETUP`` is what a picked channel is judged by and what the panel pages note: the
  bot's full working set.
- ``BUMP_REMINDERS`` and ``COUNTDOWN`` are what the guard checks before a post. The guard
  does not send while a required permission is missing, so they name only what Discord
  itself needs for that message. A missing Read Message History weakens detection and
  leaves old countdowns behind; it must never stop a reminder.

Attach Files is not declared: without it a message goes out without its picture
(``utils/assets.py``), and it is outside the install set, so naming it would put a standing
warning on every server's panel.

Settings are named by their path in the settings document. Nothing here imports discord, so
the dashboard can import it.
"""

from __future__ import annotations

from ..permissions import ChannelNeed, Feature, Manifest, RoleNeed, Switch

#: What the bot asks for when it is invited (the Developer Portal's install set).
INSTALL = frozenset({
    "view_channel",
    "send_messages",
    "embed_links",
    "read_message_history",
})

#: ``INSTALL`` as the number the Developer Portal shows.
INSTALL_PERMISSIONS_VALUE = 84992

# View and Read Message History: bump messages are seen, and read again when a listing bot
# fills them in late (handler.py). Send and Embed Links: reminders, notices, the countdown.
# Without Read Message History the previous countdown cannot be found and deleted.
_WORKING_SET = ("view_channel", "send_messages", "embed_links", "read_message_history")

CORE_SETUP = Feature(
    key="core_setup",
    label="Core Setup",
    channels=(
        ChannelNeed(setting="bump_channel", perms=_WORKING_SET, label="Bump Channel"),
        ChannelNeed(setting="timers_channel", perms=_WORKING_SET, label="Timers Channel"),
    ),
    # Only mentioned, never given out: a role Discord would not ping is a warning
    # (owner ruling 2026-12-20), and its place in the role list does not matter.
    roles=(RoleNeed(setting="bump_role", use="ping", label="Bump Role"),),
)

BUMP_REMINDERS = Feature(
    key="bump_reminders",
    label="Bump Reminders",
    runtime_only=True,
    channels=(
        ChannelNeed(setting="bump_channel", perms=("view_channel", "send_messages"),
                    label="Bump Channel"),
    ),
)

# Posted in the Timers Channel, or in the Bump Channel while none is set.
COUNTDOWN = Feature(
    key="countdown",
    label="Timer Embed",
    when=(Switch("timers_message"),),
    runtime_only=True,
    channels=tuple(
        ChannelNeed(setting=setting, perms=("view_channel", "send_messages", "embed_links"),
                    label=label)
        for setting, label in (("timers_channel", "Timers Channel"),
                               ("bump_channel", "Bump Channel"))
    ),
)

PANEL_ACCESS = Feature(
    key="panel_access",
    label="Panel Access Roles",
    roles=(
        RoleNeed(setting="roles.admin_role_ids", use="grant_access", label="Panel Access Role"),
    ),
)

MANIFEST = Manifest(
    install=INSTALL,
    features={f.key: f for f in (CORE_SETUP, BUMP_REMINDERS, COUNTDOWN, PANEL_ACCESS)},
    # A saved channel never keeps a listing bot or the countdown from being switched on:
    # what it lacks is shown on the page (owner ruling 2026-12-23, taken here 2026-12-29).
    saved_never_blocks=True,
)
