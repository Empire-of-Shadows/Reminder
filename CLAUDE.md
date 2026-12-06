# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Imperial Reminder** is a Discord bot that tracks and reminds users when it's time to bump their server on Discord server-listing services (Disboard, BumpIt, Bump4You, WeBump, OneBump, GuildFinder, The Bannerhall). It monitors bump success messages, schedules reminders based on cooldown periods, and manages guild-specific configuration in MongoDB. A FastAPI web dashboard lets server admins configure the bot via Discord OAuth.

ImperialReminder is fully aligned with the **shared Empire of Shadows engine architecture** (same standard as TheDecree, TheCodex, and Stygian-Relay): all four shared engines are vendored and drift-gated, with thin bot-owned seams. See the monorepo-root `../../CLAUDE.md` for the ecosystem-wide rules; this file wins on local details.

## Vendored engines - never edit the copies

Four engine masters in `EmpireSystems/` are vendored into this repo. Files carrying a `VENDORED ... DO NOT EDIT HERE` banner are generated - edit the master and re-run the sync tool **from the monorepo root, always with `--bot reminder`**:

| Engine | Vendored into | Sync tool | Bot-owned seam |
|---|---|---|---|
| storage_engine | `storage/` (48 files) | `python EmpireSystems/tools/sync_storage_engine.py --bot reminder` | `storage/settings/{bindings,collections}.py`, `config_manager.py`, `audit_log.py`, `setup_gatekeeper.py`, `sub_systems/` |
| admin_engine | `admin/` (33 files) | `python EmpireSystems/tools/sync_admin_engine.py --bot reminder` | `admin/settings/{bindings,panel_configs,panel_branding}.py` |
| runtime_engine | `health_endpoint.py`, `status_push.py`, `startup/{phases,loader,presence}.py`, `utils/env.py` | `python EmpireSystems/tools/sync_runtime_engine.py --bot reminder` | `startup/bot.py`, `startup/sync.py` |
| dashboard_engine | `dashboard/_engine/`, `dashboard/frontend/src/_engine/` | `python EmpireSystems/tools/sync_dashboard_engine.py --bot reminder` | `dashboard/config.py`, `db.py`, `app.py`, `auth/{dependencies,panel_role}.py`, `routers/`, `services/` |

Drift is gated with each tool's `--check --bot reminder`; all four report a real green (no `[PENDING-MIGRATION]`).

"Not set up yet" messages come from the engine `admin/setup_notice.py` - never hand-write one. Besides the panel breadcrumb it names WHO can open the panel, which on a fresh guild is only the owner and Manage Server holders. This bot's node is a top-level leaf named **Panel Access Roles** rather than the engine's default "Role Configuration" menu, so `admin/settings/bindings.py` sets `ROLE_ACCESS_PATH` to override the breadcrumb. Both consumers (the bump handler's unconfigured-bump nudge and the `check_or_notify` gate) go through it; the gate imports it lazily because `admin/__init__` pulls the panel engine, which reads back into storage.

## Running the Bot

### Local Development

```bash
pip install -r requirements.txt

# Environment via docker/.env (preferred; docker/.env.local dev override wins).
# Required: DISCORD_TOKEN (or TOKEN), MONGO_URI

python Reminder.py            # bot (health on 50014)
python -m dashboard.app       # dashboard (separate process, port 54014)
```

### Docker Deployment

Docker assets live in `docker/`. `./reminder.sh` (in `docker/`) backs up images, rebuilds both services, polls health, and rolls back on failure. Bot health on **50014**, dashboard on **54014**; both on the external `obsidian_grid` network.

## Architecture

### Entry Point and Lifecycle (`Reminder.py`)

1. Load `docker/.env` (+ `.env.local` override), `setup_application_logging` (loguru via `storage.log`).
2. `_async_main()`: signal handlers -> `db_manager.initialize()` -> health server (vendored runtime_engine endpoint, `bot_name="ImperialReminder"`; returns **503 unhealthy** when the DB is down, no recon fields) -> `start_services()` races `bot.start()` against a shutdown event.
3. `on_ready()` (idempotent via `bot._init_done`), phases in order: Database Attachment -> Cog Loading -> Command Sync -> Status Setup -> Timer Reschedule -> Background Tasks (reminder settings sweep, idle rotation). On reconnect `Reminder.py` restores the Idle status and the rotation's last activity (`IdleManager.restore_presence` - Discord drops presence on a new session and discord.py does not re-send it), and the StartUp cog's `on_ready` listener reschedules every guild's timers (corrected 2026-09-13; this said only presence refreshes).
4. `shutdown_handler()` order matters: status push -> health server -> cancel + await background tasks (BumpHandler settings sweep first, then StartUp's server rebuilds, then TimerHandler `active_timers`, BumpHandler batch tasks, idle rotation) -> `bot.close()` -> `db_manager.close()` LAST (cog teardown may touch the DB). Bump timers are safe to drop - they rebuild from stored timestamps on boot.
5. **Uptime Kuma push monitors** (2026-11-21, copied from TheCodex). Each process pushes its OWN monitor every 30 s through the vendored `status_push.py`: the bot from `Reminder.py` with `KUMA_PUSH_URL_BOT` (verdict = `health_endpoint.status_verdict`, started after the health server), the dashboard from its lifespan with `KUMA_PUSH_URL_DASHBOARD` (verdict = `_status_verdict` in `dashboard/app.py`, the same `_check()` as its `/health`, ping = the bot database round trip). Both vars live in `docker/.env`; unset means off. Degraded is pushed as up for 120 s, then down. Both processes stop the pusher BEFORE closing the databases, or every redeploy would push "Database unavailable" to the public page. Push messages are public: plain words only. Pinned by `TestsAndMigrations/ImperialReminder/tests/test_status_push_wiring.py`.

### Bot Instance (`startup/bot.py`)

Slash-only: `command_prefix=commands.when_mentioned`, no prefix commands anywhere. Lean intents: `Intents.none()` + `guilds` + `guild_messages` + `message_content` (needed to read bump bots' messages). Constructor `AllowedMentions(everyone=False, roles=False, users=False)`; the reminder sender re-enables ONLY the configured bump role per send.

### Startup Seam (`startup/sync.py`)

Thin seam over the vendored `startup/loader.py`: `COG_DIRECTORIES = ["./commands", "./admin", "./Features"]` + `attach_databases()`. Auto-discovery: any `.py` under those roots defining `async def setup(bot)` is loaded - drop a file, no manual list.

`attach_databases()` initializes and attaches, in order:

| Attribute | Source | Purpose |
|---|---|---|
| `bot.db_manager` | `storage.settings.collections` | engine DatabaseManager (must init first) |
| `bot.audit_log` | `storage.audit_log` | engine AuditLog over the TTL'd `audit_log` collection |
| `bot.guild_config_manager` | `storage.config_manager` | typed wrapper over engine GuildConfigStore |
| `bot.setup_gatekeeper` | `storage.setup_gatekeeper` | engine SetupGate (bump channel required; the bump role is optional since 2026-12-04) |
| `bot.timer_handler` | `Features.time_handler.TimerHandler` | reminder scheduling (SINGLETON) |
| `bot.idle_manager` | `Features.idle.IdleManager` | presence rotation (engine PresenceRotator seam) |

### Storage Layer (`storage/`)

- **Seam** `storage/settings/collections.py`: the collection registry (`settings_guild_data` = live guild config + bump timestamps in DB `ImperialReminder`; TTL'd `audit_log`) passed as `collection_configs=` to the engine base. `db_manager` is imported as `from storage.settings.collections import db_manager`. (The engine premium collections and the raw `get_collection`/`db_client` accessors were removed 2026-08-24 with premium itself; migration m2 cleans the stored collections.)
- **`config_manager.py`**: `GuildConfig` dataclass (typed domain access) + `GuildConfigManager`, a thin wrapper over the engine `GuildConfigStore` (`id_field="_id"`, 30s cache TTL bounding cross-process staleness vs the dashboard; with a live change stream on `settings_guild_data` (2026-12-05) a dashboard save drops the cached copy at once, and without a replica set the engine logs one warning, retries in the background, and the TTL applies). Every write is a surgical dotted `$set` - never a full-document replace. `peek()` gives sync display-only access; `invalidate()` drops a guild's cache. `get_config` returns a default config on a database error; pass `strict=True` for anything that acts on the result (raises `ConfigReadError` instead, 2026-12-04). A strict read is bounded by `STRICT_READ_TIMEOUT` (5 s, below the reminder callback's 10 s timeout), so a hung database raises like a refusing one (2026-12-05). A document that was read but `from_dict` cannot use is not a read error, strict or not: one ERROR naming the guild (exception type only, never the document) and the default config, so nothing retries it forever.
  ```python
  config = await bot.guild_config_manager.get_config(guild_id)
  if not config.bump_channel:   # the Bump Role is optional (owner ruling 2026-12-04)
      return
  await bot.guild_config_manager.set_value(guild_id, "timestamps.disboard_timestamp", int(time.time()))
  ```
  `GuildConfig` fields: `enabled_bots`, `bump_channel`, `bump_role`, `timers_channel`, `timers_message`, `custom_message`, `roles` (panel access lists), `bot_delay`, `timestamps`, `extra_data` (dynamic keys like `timer_message_{channel_id}`). (The `premium` dict was removed 2026-08-24; the key stays listed in `from_dict`'s standard set so stored docs are ignored, not adopted into `extra_data`, until migration m2 unsets them.)
- **`sub_systems/bump_config.py`**: bump-bot constants (`BUMP_BOTS_INFO`, `BUMP_BOTS`, `SUCCESS_PHRASES`, `BUMP_BOTS_CHOICES`, ...).
- Logging: `from storage.log import get_logger, setup_application_logging` (loguru engine subsystem). The old `storage/logging/` and `utils/logger.py` are gone.

### TimerHandler (`Features/time_handler.py`)

Production-grade scheduler for all reminders. **One instance** created in `attach_databases()` at `bot.timer_handler` - never create another (duplication breaks cancellation and remaining-time math). Monotonic time; jitter; exponential-backoff retries; callback timeouts; dedup via `replace_if_sooner_than`; scope cancellation; pause/resume. A callback that finds it ran early returns `Rearm(seconds)`: the same timer waits the rest and runs the callback again (same id, still listed and cancellable, remaining time follows the new end) - a callback must never cancel or replace its own timer, which would cancel the callback itself. Timer ID: `{guild_id}:{channel_id}:{timer_type}:{name}`. Bot-owned by policy (sole consumer fleet-wide) - do not promote.

### BumpHandler (`Features/bump/detection/handler.py`)

Detects bump-success messages via **two listeners**: `on_message` and `on_message_edit` (WeBump edits ~1s after an empty message - handled by force-refetch on edit). `extract_all_text` aggregates embeds/content/components/attachments/stickers with a refetch fallback and normalization. `_resolve_bot_info` matches `author_id`/`webhook_id` against `BUMP_BOTS_INFO` (forgery-resistant: keywords alone never trigger). The success text is then tested against THAT bot's phrases only (`bump_config.SUCCESS_PHRASES`, matched by `Features/bump/detection/success_match.is_bump_success`): whole words after normalization, never inside a longer word ("unsuccessful bump") and never negated ("not", "never", a "...n't" word among the three words before it, same clause). A clause ends at punctuation, at a line break and at a spaced dash; `normalize_text` keeps one line break between the parts of a message (embed title, description, fields, content, components), so a title like "No Cooldown" never cancels "Bump done!" under it (until 2026-12-04 every newline was collapsed and it did). Only Disboard, GuildFinder and The Bannerhall are precise (owner-confirmed phrases). BumpIt, Bump4You and WeBump are NOT confirmed: each has the wording recorded in the constants plus `_GENERIC_SUCCESS_PHRASES` (the old shared list minus GuildFinder's and The Bannerhall's own wording), the same fallback as OneBump, whose wording is unknown, so a wrong guess never silently stops their reminders; narrow each once a real message confirms it (until 2026-12-04 one shared `SUCCESS_KEYWORDS` tuple was substring-matched against every bot). A recognised bump bot's message that is not read as a success logs one INFO line naming the bot and the reason (`success_match.why_not_bump_success`: "no text", "no success phrase", "success phrase negated"), never the text. Success flow: save timestamp (dotted `$set`) -> compute timers -> schedule embed update -> schedule reminder. A reminder is sent against the CURRENT config (`_send_bump_reminder` re-reads Enabled Bots, Bump Channel, Bump Role AND the cooldown at due time) and refreshes the countdown embed after it sends.

**One source of truth for the due time (2026-12-04).** A reminder is due at the stored bump timestamp plus the cooldown saved NOW - the time the countdown embed draws (`get_timers`). `BumpHandler.reconcile(guild_id, bot_names=None)` makes the running timers match that: an unticked bot (or no Bump Channel) loses its pending reminder, a ticked bot with a running cooldown gets one timer at the right time, an elapsed cooldown whose reminder never went out fires at once (the boot rule; `reconcile` is not called at boot, `start_up.py` applies the same rule in its own code) unless it came due while the bot was switched off (below), and it redraws a countdown already posted (`refresh_countdown` never posts one out of nowhere). The panel calls it after every Enabled Bots and cooldown save (`panel_configs._reconcile_after_save`); it is public so a later dashboard-to-bot config hook can call it directly. The dashboard has no push path of its own, so its changes reach the bot through the **settings sweep** (`BumpHandler.start_reconcile_sweep`, every `_RECONCILE_SWEEP_INTERVAL` = 60 s): one task, started once in the Background Tasks phase after the boot reschedule, passes never overlap. Each pass (`reconcile_running`) reconciles only servers with a bump reminder running, and only their running bots, with `redraw=False`, then redraws the countdown only where a timer moved or was cancelled. A server with nothing running is not read; the others cost one cached config read (30 s TTL), so a dashboard change lands within about 90 s. When the change watcher is live (`bindings.WATCHED_COLLECTIONS = ["settings_guild_data"]`, 2026-12-05) it lands in about a second: the change event drops the engine's cached copy, and a listener registered by the handler's `setup` (`_listen_for_settings_changes`, once per bot so a cog reload does not stack a second) calls `BumpHandler.request_sweep()`, which runs the next pass after `_SWEEP_WAKE_SETTLE` (1 s) instead of at the end of the interval. Changes the bot writes itself never wake it (`is_own_write`: `timestamps.*`, the top-level `timer_message_<channel>` countdown id, `updated_at`). Requests before a pass share it and a request during a pass gets one more, so a burst makes one extra pass, never one per change, and passes still never overlap. Without a change stream nothing wakes it and it runs on its interval exactly as before. A sweep moves or cancels reminders but never starts a new one (that stays with a bump, a restart or a panel save), and a failing server is logged and skipped. The one thing it re-arms: when `reconcile` (or a reminder firing early under a stale cooldown) cancels a reminder before it was due because its bot was switched off OR the server has no Bump Channel (cleared on the dashboard, or by `GuildLifecycleManager` after the channel was deleted), it remembers it in memory (`_switched_off`: (guild, bot) -> bump stamp and due time). Each pass also reads the servers with something remembered (one config read each) and, if the bot is on and a Bump Channel set again and the reminder is still not due under the CURRENT cooldown, arms it for that time and redraws the countdown (`_rearm_switched_back_on`). An entry is forgotten once re-armed, once overdue (recorded as skipped, see the rule below), when a running timer or a newer bump shows a bump or panel save already dealt with it, and, without a read, at the END of a pass once the later of its due time and its bump plus `_LONGEST_COOLDOWN` has passed (only an entry whose server stayed unreadable gets there unrecorded).

**Overdue while switched off is never sent late (2026-12-04, every path).** A reminder whose due time passes while its bot is switched off, or while the server has no Bump Channel, is skipped for that bump: `_mark_skipped` writes the same `timestamps.{bot}_reminded` marker a sent reminder writes, so nothing sends it later. It is applied by the sweep (an overdue remembered entry), a panel save (`reconcile` finds the bot remembered and overdue), the reminder's own fire time (bot off or no channel when it comes due), and a restart (`StartUp._skip_overdue_while_switched_off`: overdue reminders of bots switched off now, or of every bot when there is no Bump Channel, are marked; a restart cannot see when the bot was switched off, so it takes "off now" as "off when due"). The boot rule still fires an overdue reminder of a bot that is switched ON: the bot process being down is not the server switching anything off, so that one is owed. Edge: a re-tick less than one sweep interval (plus the 30 s cache) before the due time can be read as after it.

**Settings reads that act are strict (2026-12-04).** `get_config` hands back a DEFAULT config on a database error, which reads as "every bot switched off, no Bump Channel". Everything that cancels, sends, clears or redraws reads with `get_config(..., strict=True)` (`ConfigReadError` on a database error) and then does nothing destructive: the sweep and `reconcile` skip the server for that pass, the re-arm step keeps its entries, a reminder coming due returns `Rearm(_CONFIG_RETRY_DELAY)` (30 s) and tries again, a bump whose settings cannot be read back keeps its saved time, skips the countdown redraw and arms the reminder for the bot's shortest cooldown (fire time then waits out the real one), bump detection drops the message instead of posting the not-set-up notice, the countdown manager skips that redraw (a default config would post a second countdown), and boot retries the server (`StartUp._read_config`: 15, 30, 60, 120, then every 300 s until it reads or the bot leaves). Server rebuilds (boot, every reconnect, a rejoin via `GuildLifecycleManager`) go through `StartUp.start_guild`: one tracked task per server, a later call returns the running one (a redraw asked meanwhile is queued to run after it, never beside it), and `cancel_guild_tasks()` cancels them in `cog_unload` and in `shutdown_handler` before the timers are collected (2026-12-05; before, each reconnect stacked another untracked retry loop per server). The 10 s batch send still goes out with the standard wording when its read fails (each reminder in it was checked at fire time), without the sent marker, so a restart may repeat it once. Display-only readers (panel pages, the setup gate, the dashboard, `GuildLifecycleManager`'s clear-on-delete) keep the forgiving read. `reconcile`'s "already waiting in the 10 second batch" check is per server (`_queued_bots`: the queue's channel must be this server's bump channel or in this server's cache); until 2026-12-04 a batch in any server held this server's reminder back. It is cancelled and awaited in `cog_unload` and first among the background tasks in `shutdown_handler`. Fire time still checks too: a timer armed under a shorter cooldown returns `Rearm` and waits out the rest, and a reminder already sent for the latest bump is skipped.

The Bump Role is optional (owner ruling 2026-12-04): with none set, bumps are still detected, reminders scheduled, rebuilt at boot and posted without a mention (`AllowedMentions` then allows nothing), and the countdown drawn. `TimerEmbedManager` has exactly one instance, `BumpHandler.embed_manager`; its module has no `setup()` (until 2026-12-04 a second, unused instance was also loaded as a cog). A success message from a recognised bot that is NOT in Enabled Bots draws a once-a-day in-channel notice (`_maybe_nudge_untracked`), mirroring the unconfigured-server nudge. `GuildLifecycleManager` clears a deleted Bump/Timers Channel, Bump Role or Panel Access role from config and rebuilds timers when a server re-invites the bot. **Stored channels and roles resolve through their own guild only** (`Features/core/guild_scope.py`, security review 2026-11-21): the reminder, the countdown embed and its stale cleanup, and the boot reschedule look the channel up via `bot.get_guild(guild_id)` and refuse one outside it, and `_delayed_send` drops a role id the channel's guild does not have. Never use the global `bot.get_channel` on a stored id - it finds a channel in ANY server, which once let a foreign channel id in one server's settings post that server's reminders elsewhere. Reminders batch in a 10s window per channel (`channel_tasks`, cancelled in `cog_unload` AND at shutdown); a written `custom_message` replaces the standard wording (every feature is free - premium was removed 2026-08-24, and the old premium-only webhook delivery path went with it since nothing could ever configure it); sends use an explicit `AllowedMentions` that allows ONLY the bump role.

### Premium: removed (2026-08-24)

ImperialReminder is 100% free. The `commands/premium/` package, the engine `PremiumManager` attach, the panel Premium section, the dashboard premium surfaces, and the `PREMIUM_*` env vars are all gone; `bindings.is_premium` remains only because the vendored engine imports it by name, and it returns True. The vendored `storage/premium/` engine files remain (byte-identical fleet-wide) but nothing constructs them. Stored premium data (`entitlements`, `premium_state`, `bot_settings`, the config `premium` dict) is cleaned by migration m2.

### Admin Panel (`admin/`)

Vendored admin_engine at the bot root; seam in `admin/settings/`. `MAIN_PANEL` tree: Core Setup (bump channel, optional bump role with a Clear button, timers channel; only the channel unlocks Bump Bots and Messages) and Panel Access Roles (a top-level LEAF per ADMIN_PANEL_STANDARD 1.1 - engine `panel_roles_pair(include_mod=False, str_ids=True)` writing `roles.admin_role_ids`, the same list the dashboard reads, gated by the builder's default `manage_guild_pre_check`) in the `main` group, then Bump Bots (enabled bots, per-bot cooldowns), Messages (custom message, timer embed) in the `feature` group. Cooldowns has a picker only for bots with more than one choice in `BUMP_BOTS_CHOICES` (OneBump, GuildFinder); the single-value bots are read-only text on the page (`async_description` from the stored values, 2026-12-04), and their stored values are never written there. The dashboard's Cooldowns section draws the same split.

The panel is **ADMIN-ONLY**: `bindings.resolve_panel_role` delegates to the engine `resolve_panel_role_from_config` (Manage Server OR `roles.admin_role_ids`) and collapses anything else to "none". There is no Mod tier, no `roles.mod_role_ids` key, and no `PanelNode.mod_allowed` flags in the seam. (Corrected 2026-09-20: this line used to say the vendored engine still carried mod machinery for unconverted bots. It does not - `PanelNode.mod_allowed` and `MOD_ALLOWED_CATEGORIES` were stripped from all three engine masters fleet-wide on 2026-08-06 and appear nowhere in the tree, so do not go looking for them.)

### Dashboard (`dashboard/`)

FastAPI backend + React 19/TS/Vite SPA, on the shared dashboard_engine (`_engine/` backend: csrf/oauth/session/signing/panel_access/rate_limit/discord_cache; `frontend/src/_engine/`: EcosystemNav, formatError, eos-tokens, shared components). Shared GateKeeper SSO (identical `GATEKEEPER_*`, `DASHBOARD_SECRET_KEY`, `eos_session` cookie across all dashboards; `SHARED_SESSIONS_URI` -> `WebSessions.SharedSessions`).

- Seam config keys in `config.py`: `RATE_LIMITS`, `OAUTH_REDIRECT_ALLOWLIST`, `OAUTH_DEFAULT_REDIRECT`, `ADMINISTRATOR_PERMISSION`, env-driven `TRUSTED_PROXY_IPS` (set behind a reverse proxy or proxied visitors share one rate bucket).
- `auth/panel_role.py` is a thin 2-tier policy (admin/none) over `_engine/auth/panel_access.py`: MANAGE_GUILD verified LIVE on access-gated routes; guild-list probes use `verify_manage_live=False`. There is no Mod tier - `roles.admin_role_ids` is the only configured grant, and every dashboard route is admin-only.
- Settings PUT: whitelisted surgical dotted `$set` only (never a full-document write - the bot writes timestamps concurrently). It refuses what the panel refuses, for CHANGED values only, so a stored value never blocks an unrelated save (`_validate_guild_ids` then `_validate_like_the_panel`, 2026-11-21 fleet rule): a changed bump/timers channel must be a channel of this guild (`guild_channels_raw`) of the kind its panel picker offers (bump channel: text only, members run the bump commands there; timers channel: text or announcement since 2026-12-04, only the bot posts the countdown; `_CHANNEL_TYPES`), and this check FAILS CLOSED - an unreadable channel list refuses with "Could not check that channel against this server's channel list. Try again in a moment.", because the stored id is a security boundary. The bump role and newly added manager roles must be in the guild's FULL role list (`guild_roles_raw`, not the assignable-only list); manager roles also refuse @everyone and integration roles; the bump role must be pingable; the bot's channel permissions must cover the panel's four. Those role and permission lookups FAIL OPEN (owner decision 2026-09-14). `roles.admin_role_ids` is capped at `ACCESS_ROLES_MAX = 10`, the Panel Access Roles node's `max_values` (the engine passes every stored id as a select default with no trim, so a longer list breaks that panel screen): growth past 10 is a 400, shrinking or re-saving an over-cap list unchanged is allowed, and the page's picker stops at 10. Pinned by `test_dashboard_guild_checks.py` and `test_dashboard_list_caps.py`.
- Discord API reads (bot guilds, bot id, channels, roles) go through the engine `_engine/discord_cache.py` (TTL + single-flight + bounded).
- `routers/user_data.py` + `services/user_data.py` back the `/me/privacy` page, mirroring TheHost's `/api/user/*` surface (`/user/guilds?with_data=`, `/user/data/export`, `DELETE /user/data`). ImperialReminder has no per-member tracking, so the only account-linked records are `audit_log` entries naming the actor. Erasure REDACTS the actor identity on audit entries (never drops them - a self-service wipe of the trail would gut the audit log). Both id spellings are matched (int from the admin seam, str from the retired premium cog's historical rows).

## Supported Bump Bots

Configured in `storage/sub_systems/bump_config.py`:

| Bot | ID | Default Cooldown | Shorter Option (free) |
|-----|-----|------------------|------------------|
| Disboard | 302050872383242240 | 2 hours | - |
| BumpIt | 1006190394415005788 | 1 hour | - |
| Bump4You | 1089935069927456849 | 2 hours | - |
| WeBump | 1154077045903593555 | 2 hours | - |
| OneBump | 1028956609382199346 | 2 hours | 30 minutes |
| GuildFinder (key `unfocused`, its pre-rebrand name; stored config uses the key, so it stays) | 835255643157168168 | 2 hours | 90 minutes |
| The Bannerhall (key `bannerhall`; the Empire's own listing site, `Website/ListingSite`, added 2026-11-25) | 1574454988804202587 (application id: its `/bump` success is an interaction reply, matched on `webhook_id`) | 2 hours | - |

The Bannerhall's success message ("**Bumped on the Bannerhall**", phrase `bumped on the bannerhall`) has no content or embed: it is Components v2 (Container > Section > TextDisplay). `get_component_text` walks nested components and reads `TextDisplay.content` (before 2026-11-25 it read only action-row labels and select options, so such a message read as empty). Its other answers (too soon, not listed) are private, so they never reach this bot.

## Common Development Tasks

- **Add a cog**: drop a file with `async def setup(bot)` into `commands/`, `admin/`, or `Features/`. Managers come from `bot.<name>` - never re-instantiate.
- **Add a bump bot**: extend `BUMP_BOTS_INFO`, `BUMP_BOTS`, `DEFAULT_GUILD_CONFIG` delays/timestamps, `SUCCESS_PHRASES` (its own phrases, from a real success message), `BUMP_BOTS_CHOICES` in `sub_systems/bump_config.py`.
- **Schema changes**: additive `GuildConfig` fields need no migration (`from_dict` fills defaults). Guild config + bump timestamps are LIVE production data - migrate, never drop. Removing a field ships an idempotent script under `../../TestsAndMigrations/ImperialReminder/migrations/scripts/` (the tree moved out of this repo on 2026-08-08; `_common.py` is the harness: dry run by default, `--apply` to write a backup then `$unset`, `--rollback <file>` to replay it). Run them from `TestsAndMigrations/ImperialReminder/` as `python -m migrations.scripts.<name>`. Run the dry run, read its report, then apply.
- **Engine changes**: edit the master in `EmpireSystems/`, re-run the sync tool with `--bot reminder`, verify `--check`.
- **Debugging detection**: watch the `[on_message]` / `[on_message_edit]` log lines (the old `[extract_all_text]` tag no longer exists - corrected 2026-09-01).
- **Console log colors** (engine feature, opt-in in `docker/.env`, fleet pass 2026-09-01):
  `LOG_COLOR=force` emits ANSI without a TTY so `docker compose logs` over SSH renders
  colored; `LOG_HIGHLIGHT=true` colors the `module:function:line` segment by FEATURE
  (this bot's logger names are in the fleet table in the engine master
  `storage_engine/log/factory.py`) and paints ids, durations, counts, `key=` labels and
  outcome words inside messages; `LOG_SOURCE_COLORS=keyword:color,...` overrides the
  table without code. Files and JSON stay plain. Stdlib `extra=` fields render as a
  trailing `| k=v` on every sink.

## Important Notes

- **TimerHandler singleton**: exactly one instance at `bot.timer_handler`.
- **Crash recovery**: `Features/start_up.py` reschedules all timers on ready (remaining = `end_time - now`; expired-while-offline fire immediately, except one whose bot is switched off now, which is recorded as skipped); `replace_if_sooner_than` makes re-runs safe. A server whose settings cannot be read is retried, never skipped. At BOOT only (`reschedule_all_guilds(redraw=True)` from `Reminder.py`, not on reconnect or rejoin) it also redraws each server's countdown embed already on record, so its Ready list is current. That redraw edits the posted message in place (`refresh_countdown(..., in_place=True)`, owner ruling 2026-12-05); every other redraw deletes and reposts so the countdown sits under the bump. An in-place request never replaces a repost still waiting in the 10 s debounce, and it falls back to a repost when the message is gone or the edit is refused. Pinned by `test_countdown_edit_in_place.py`.
- **Health ports**: bot 50014, dashboard 54014 (`portsRules.md` index 14). Health follows the HealthCheck contract: DB down -> 503 `unhealthy`; Discord disconnected -> 200 `degraded`; never leak internals.
- **MongoDB conventions**: guild IDs as strings (`_id`); timestamps as integer Unix seconds; nested updates via dot notation; surgical `$set` only.
- **Never edit VENDORED-banner files in this repo**; always pass `--bot reminder` to sync tools.

### Environment Variables

Bot: `DISCORD_TOKEN` (or `TOKEN`), `MONGO_URI`, optional `KUMA_PUSH_URL_BOT`.
Dashboard: `GATEKEEPER_CLIENT_ID/SECRET`, `GATEKEEPER_REDIRECT_URI`, `DASHBOARD_SECRET_KEY`, `SHARED_SESSIONS_URI`, `DASHBOARD_HOST`, `DASHBOARD_PORT`, `ENVIRONMENT`, `BASE_URL`, optional `TRUSTED_PROXY_IPS`, `COOKIE_DOMAIN` (prod: `.eosofficial.club`), optional `KUMA_PUSH_URL_DASHBOARD`.

## Testing Locally

1. `python Reminder.py`; confirm DB init, managers attached (incl. `idle_manager`), cogs loaded (incl. `admin.admin_cog`), commands synced, health on 50014.
2. `curl http://localhost:50014/health` -> `status: healthy` (stop Mongo -> HTTP 503 `unhealthy`).
3. `/admin panel` -> Core Setup -> set bump channel (role optional); trigger a real bump; verify `Timer started: {guild_id}:{channel_id}:bump:{bot_name}`.
4. `python -m dashboard.app`; `curl http://localhost:54014/health`.
5. Sync-tool checks: all four `--check --bot reminder` green; dashboard `npm run build` passes.
