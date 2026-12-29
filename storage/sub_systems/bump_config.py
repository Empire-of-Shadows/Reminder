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
SIX = 6 * 60 * 60  # 6 hours
TWELVE = 12 * 60 * 60  # 12 hours
DAY = 24 * 60 * 60  # 24 hours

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
        ("discadia", DAY),
    ])),
    ("timestamps", OrderedDict([
        ("bumpit_timestamp", 0),
        ("bump4you_timestamp", 0),
        ("disboard_timestamp", 0),
        ("webump_timestamp", 0),
        ("onebump_timestamp", 0),
        ("unfocused_timestamp", 0),
        ("bannerhall_timestamp", 0),
        ("discadia_timestamp", 0),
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
# Discadia (2026-12-28): posts an empty answer to /bump and fills it in with an edit, as WeBump
# does. The id was read from a real bump and checked against Discord's application lookup.
DISCADIA_ID = 1222548162741538938

# Bot ID to (name, default_delay) mapping
BUMP_BOTS_INFO = {
    DISBOARD_ID: ("disboard", TWO),
    BUMPIT_ID: ("bumpit", ONE),
    BUMP4YOU_ID: ("bump4you", TWO),
    WEBUMP_ID: ("webump", TWO),
    ONEBUMP_ID: ("onebump", TWO),
    UNFOCUSED_ID: ("unfocused", TWO),
    BANNERHALL_ID: ("bannerhall", TWO),
    DISCADIA_ID: ("discadia", DAY),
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
# Every wording below came from the owner. The shared fallback list that BumpIt, Bump4You,
# WeBump and OneBump accepted until 2026-12-28 is gone with it.
SUCCESS_PHRASES = {
    "disboard": ("bump done",),             # "Bump done!"
    "unfocused": ("boop success",),         # GuildFinder: "Boop Success!"
    # The Bannerhall's public answer to a /bump that worked ("**Bumped on the Bannerhall**").
    # Its too-soon and other answers are private, so they never reach this bot.
    "bannerhall": ("bumped on the bannerhall",),
    "bumpit": ("bump successful",),               # "Bump successful! You can bump again..."
    "bump4you": ("server bumped successfully",),  # "Server Bumped Successfully!"
    "webump": ("server successfully bumped",),    # "Server Successfully Bumped!"
    "onebump": ("successful bump",),              # "Successful Bump"
    # "<server name> bumped. +1 Boost earned." The name comes first and can be anything, so
    # the fixed part after it is what is matched.
    "discadia": ("boost earned",),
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
    "discadia": DAY,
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
    "discadia": "Discadia",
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
    # Discadia's free plan bumps once every 24 hours; its paid plans every 12 or 6.
    "discadia": {"24 Hours": DAY, "12 Hours": TWELVE, "6 Hours": SIX},
}
