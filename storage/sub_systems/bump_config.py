# Python
"""
Bump System Configuration
Constants, bot IDs, delays, keywords, and default structures
"""

from collections import OrderedDict

# Default cooldown Timers (in seconds)
THREE_0 = 30 * 60  # 30 minutes
H1_30 = 90 * 60    # 1 hour 30 minutes
ONE = 60 * 60      # 1 hour
TWO = 2 * 60 * 60  # 2 hours

# Default save structure for guilds
DEFAULT_GUILD_CONFIG = OrderedDict([
    ("enabled_bots", []),
    ("bump_channel", 0),
    ("bump_role", 0),
    ("timers_channel", 0),
    ("timers_message", True),
    ("custom_message", ""),
    ("bot_delay", OrderedDict([
        ("bumpit", ONE),
        ("bump4you", TWO),
        ("disboard", TWO),
        ("webump", TWO),
        ("onebump", TWO),
        ("unfocused", TWO),
        ("bannerhall", TWO),
    ])),
    ("timestamps", OrderedDict([
        ("bumpit_timestamp", 0),
        ("bump4you_timestamp", 0),
        ("disboard_timestamp", 0),
        ("webump_timestamp", 0),
        ("onebump_timestamp", 0),
        ("unfocused_timestamp", 0),
        ("bannerhall_timestamp", 0),
    ]))
])

# Supported Bump Bots - Bot IDs
DISBOARD_ID = 302050872383242240
BUMPIT_ID = 1006190394415005788
BUMP4YOU_ID = 1089935069927456849
WEBUMP_ID = 1154077045903593555
ONEBUMP_ID = 1028956609382199346
UNFOCUSED_ID = 835255643157168168
# The Bannerhall (thebannerhall.com, the Empire's own listing site, 2026-11-25): its application
# id. Its /bump success is an interaction reply, whose webhook_id is this id, in the newer
# component layout (a Container with a TextDisplay, read by get_component_text).
BANNERHALL_ID = 1574454988804202587

# Bot ID to (name, default_delay) mapping
BUMP_BOTS_INFO = {
    DISBOARD_ID: ("disboard", TWO),
    BUMPIT_ID: ("bumpit", ONE),
    BUMP4YOU_ID: ("bump4you", TWO),
    WEBUMP_ID: ("webump", TWO),
    ONEBUMP_ID: ("onebump", TWO),
    UNFOCUSED_ID: ("unfocused", TWO),
    BANNERHALL_ID: ("bannerhall", TWO),
}

# Bump success keywords
DISBOARD_KEYWORD = "bump done!"
BUMPIT_SUCCESS_KEYWORD = "bump successful!"
Bump4You = "server bumped successfully"
WEBUMP_SUCCESS = "server successfully bumped"

# What a successful bump says, per bump bot (keys match BUMP_BOTS). A message from bot X is
# only tested against X's phrases, as whole words, and never when negated ("not", "never",
# "isn't" just before it): Features/bump/detection/success_match.py. Sender identity stays
# the gate - a phrase alone never counts. Until 2026-12-04 one shared list was matched as a
# substring against every bot, so "successful bump" also matched "unsuccessful bump" and one
# bot's wording could match another bot's unrelated message.
#
# The fallback for every bot whose real success wording is not confirmed yet: the old
# shared list (the phrases the bot accepted until 2026-12-04) minus the two that are
# another bot's own wording.
_GENERIC_SUCCESS_PHRASES = (
    "bump done",
    "bump successful",
    "bumped successfully",
    "bump carried out",
    "server successfully bumped",
    "successful bump",
)

SUCCESS_PHRASES = {
    # Confirmed by the owner from real messages (2026-12-04).
    "disboard": ("bump done",),             # "Bump done!"
    "unfocused": ("boop success",),         # GuildFinder: "Boop Success!"
    # The Bannerhall's public answer to a /bump that worked ("**Bumped on the Bannerhall**").
    # Its too-soon and other answers are private, so they never reach this bot.
    "bannerhall": ("bumped on the bannerhall",),
    # Not yet confirmed against a real message: the wording recorded in this file's
    # constants above comes first, then every phrase of the old shared list except the
    # two that name another bot's own wording ("boop success", "bumped on the
    # bannerhall"), so a wrong guess never silently stops their reminders. Narrow each
    # one to its own phrase once a real success message confirms it.
    "bumpit": ("bump successful",) + _GENERIC_SUCCESS_PHRASES,        # BUMPIT_SUCCESS_KEYWORD
    "bump4you": ("bumped successfully",) + _GENERIC_SUCCESS_PHRASES,  # Bump4You ("server bumped successfully")
    "webump": ("server successfully bumped",) + _GENERIC_SUCCESS_PHRASES,  # WEBUMP_SUCCESS
    # Real wording unknown: the same generic fallback.
    "onebump": _GENERIC_SUCCESS_PHRASES,
}

# Default cooldown timers (bot_name -> seconds)
BUMP_BOTS = {
    "bumpit": ONE,
    "bump4you": TWO,
    "disboard": TWO,
    "webump": TWO,
    "onebump": TWO,
    "unfocused": TWO,
    "bannerhall": TWO,
}

SUPPORTED_BOTS = list(BUMP_BOTS.keys())

# Friendly display names for the bump bots (keys match BUMP_BOTS / SUPPORTED_BOTS).
BOT_DISPLAY_NAMES = {
    "disboard": "Disboard",
    "bumpit": "BumpIt",
    "bump4you": "Bump4You",
    "webump": "WeBump",
    "onebump": "OneBump",
    # Unfocused renamed itself GuildFinder (same bot, same ID). The key stays "unfocused"
    # because stored guild config uses it (bot_delay.unfocused, timestamps.unfocused_timestamp).
    "unfocused": "GuildFinder",
    "bannerhall": "The Bannerhall",
}


# Choices for slash command UI
BUMP_BOTS_CHOICES = {
    "bumpit": {"1 Hour": ONE},
    "bump4you": {"2 Hours": TWO},
    "disboard": {"2 Hours": TWO},
    "webump": {"2 Hours": TWO},
    "onebump": {"2 Hours": TWO, "30 Minutes": THREE_0},
    "unfocused": {"2 Hours": TWO, "90 Minutes": H1_30},
    "bannerhall": {"2 Hours": TWO},
}
