"""
ImperialReminder Discord bot - main orchestrator.

Unified startup sequence (mirrors Ecom / TheHost / TheCodex):
    1. Load env from docker/.env (with root .env fallback)
    2. setup_application_logging  → "Application logging initialized for: discord-bot-reminder"
    3. main(): banner + Python/discord.py versions
    4. _async_main(): install signal handlers → init DatabaseManager → start health endpoint (50014)
       → start the Uptime Kuma status push (only when KUMA_PUSH_URL_BOT is set)
    5. start_services(): bot.start raced against shutdown_event
    6. on_ready (idempotent via _init_done):
       Database Attachment → Cog Loading → Command Sync → Status Setup → Timer Reschedule → Background Tasks
       (the reminder settings sweep, then the idle rotation)
    7. shutdown_handler(): status push → health → background tasks (cancel + await: settings sweep,
       timers, batch sends, idle) → bot → DB
"""

import asyncio
import logging
import os
import signal
import sys
import time
from pathlib import Path

# Load env from docker/.env if it exists, otherwise the bot's own fallback files
# (load_project_env never looks above the bot folder, unlike a bare load_dotenv()).
from dotenv import load_dotenv
from utils.env import load_project_env
_env_dir = Path(__file__).parent / "docker"
if (_env_dir / ".env").exists():
    load_dotenv(_env_dir / ".env")
else:
    load_project_env()
# Dev override: docker/.env.local (gitignored) wins when present.
load_dotenv(_env_dir / ".env.local", override=True)

import discord

from startup.bot import bot, TOKEN, s  # noqa: E402,F401
from storage.log import get_logger, setup_application_logging  # noqa: E402
from startup.sync import load_cogs, attach_databases, log_all_commands  # noqa: E402
from startup.phases import (  # noqa: E402
    log_startup_summary,
    startup_phase,
)
from health_endpoint import (  # noqa: E402
    initialize_health_server,
    status_verdict,
    stop_health_server,
)
from status_push import start_status_push, stop_status_push  # noqa: E402
from storage.settings.collections import db_manager  # noqa: E402

# Initialize application-wide logging
APPLICATION_NAME = "discord-bot-reminder"
HEALTH_PORT = 50014

# The bot's Uptime Kuma push monitor. The dashboard pushes its own (KUMA_PUSH_URL_DASHBOARD).
_status_push_task = None

app_logger = setup_application_logging(
    app_name=APPLICATION_NAME,
    log_level=logging.INFO,
    log_dir="logs",
    enable_performance_logging=True,
    max_file_size=20 * 1024 * 1024,  # 20 MB
    backup_count=10,
)

# Main logger for this module
logger = get_logger("main")


async def on_ready():
    """
    Handle bot readiness. Idempotent across gateway reconnects via _init_done.

    On first ready: attach databases, load cogs, sync commands, set status,
    reschedule timers, log startup summary. On reconnect: refresh presence only.
    """
    if getattr(bot, "_init_done", False):
        try:
            # Discord drops presence on a new session. Restore the rotation's Idle
            # status and its last activity; a bare update would show Online with none.
            idle = getattr(bot, "idle_manager", None)
            if idle is not None:
                await idle.restore_presence()
            else:
                await bot.change_presence(status=discord.Status.idle)
            logger.info("🔁 Reconnect detected - presence refreshed, init skipped.")
        except Exception as e:
            logger.error(f"❌ Error refreshing presence on reconnect: {e}")
        return

    logger.info(f"🚀 Bot logged in as {bot.user}")
    logger.info(
        f"📊 Connected to {len(bot.guilds)} guilds with "
        f"{sum(g.member_count or 0 for g in bot.guilds)} total members"
    )

    try:
        async with startup_phase("Database Attachment"):
            await attach_databases()
    except Exception:
        logger.error("❌ Error during database attachment", exc_info=True)
        return  # Can't operate without attached managers

    try:
        async with startup_phase("Cog Loading"):
            await load_cogs()
    except Exception as cog_error:
        logger.error(f"❌ Error during cog loading: {cog_error}", exc_info=True)

    try:
        async with startup_phase("Command Sync"):
            synced_global = await bot.tree.sync()
            logger.info(f"🔄 Resynced global commands: {len(synced_global)} registered.")
    except Exception as sync_error:
        logger.error(f"❌ Error during command sync: {sync_error}", exc_info=True)

    try:
        async with startup_phase("Status Setup"):
            await bot.change_presence(status=discord.Status.online)
    except Exception as status_error:
        logger.error(f"❌ Error during status setup: {status_error}", exc_info=True)

    # Reschedule timers for all guilds. The StartUp cog's on_ready listener misses
    # the boot dispatch (the cog is loaded inside this handler), so kick it
    # explicitly now that cogs are loaded and managers attached.
    try:
        async with startup_phase("Timer Reschedule"):
            startup_cog = bot.get_cog("StartUp")
            if startup_cog:
                await startup_cog.reschedule_all_guilds(redraw=True)
            else:
                logger.warning("⚠️ StartUp cog not found; timers were not rescheduled")
    except Exception as e:
        logger.error(f"❌ Error rescheduling timers on startup: {e}", exc_info=True)

    try:
        async with startup_phase("Background Tasks"):
            # The settings sweep starts only now, after the reschedule above has
            # rebuilt the timers it checks. Once only: on_ready returns early on a
            # reconnect, and a second start returns the running task.
            try:
                bump_cog = bot.get_cog("BumpHandler")
                if bump_cog is not None:
                    bump_cog.start_reconcile_sweep()
                else:
                    logger.warning("⚠️ BumpHandler cog not found; the reminder settings sweep was not started")
            except Exception as e:
                logger.error(f"❌ Error starting the reminder settings sweep: {e}", exc_info=True)
            idle = getattr(bot, "idle_manager", None)
            if idle is not None:
                idle.start_status_rotation()
                logger.info("🎡 Idle presence rotation started")
    except Exception as e:
        logger.error(f"❌ Error starting background tasks: {e}", exc_info=True)

    log_startup_summary()
    logger.info("🎉 Bot is fully online and operational!")

    try:
        await log_all_commands(bot)
    except Exception as cmd_log_error:
        logger.error(f"❌ Error logging commands: {cmd_log_error}")

    bot._init_done = True


bot.event(on_ready)


async def shutdown_handler():
    """Graceful shutdown: status push → health server → background tasks (cancel + await) → bot → database.

    The status push stops first: a push sent after the database closes would report
    "Database unavailable" on the public status page for every redeploy.
    The bot closes BEFORE the database: ``bot.close()`` runs cog_unload hooks
    that may still touch the DB, and cancelled timer/batch tasks are awaited so
    nothing is mid-write when connections drop. Bump timers are safe to drop -
    they are rebuilt from the stored timestamps on next boot (StartUp cog).
    """
    shutdown_start = time.perf_counter()
    logger.info("🛑 Initiating graceful shutdown...")

    try:
        await stop_status_push(_status_push_task)
    except Exception as e:
        logger.error(f"❌ Error stopping status push: {e}")

    try:
        stop_health_server()
    except Exception as e:
        logger.error(f"❌ Error stopping health server: {e}")

    # Cancel reminder timers and any pending 10s batch sends, collecting the
    # cancelled tasks so we can await them before closing connections.
    cancelled_tasks = []
    # The settings sweep goes first, so it can never arm a timer after the timers
    # below were collected.
    try:
        bump_cog = bot.get_cog("BumpHandler")
        if bump_cog is not None:
            sweep = bump_cog.cancel_reconcile_sweep()
            if sweep is not None:
                cancelled_tasks.append(sweep)
    except Exception as e:
        logger.error(f"❌ Error stopping the reminder settings sweep: {e}")

    # Server rebuilds from boot, a reconnect or a rejoin, which may still be retrying
    # an unreadable database: also before the timers are collected, since a rebuild
    # arms timers.
    try:
        startup_cog = bot.get_cog("StartUp")
        if startup_cog is not None:
            cancelled_tasks.extend(startup_cog.cancel_guild_tasks())
    except Exception as e:
        logger.error(f"Error stopping the server reminder rebuilds: {e}")

    try:
        timer_handler = getattr(bot, "timer_handler", None)
        if timer_handler is not None:
            for task in list(timer_handler.active_timers.values()):
                task.cancel()
                cancelled_tasks.append(task)
    except Exception as e:
        logger.error(f"❌ Error cancelling reminder timers: {e}")

    try:
        bump_cog = bot.get_cog("BumpHandler")
        if bump_cog is not None:
            for task in list(getattr(bump_cog, "channel_tasks", {}).values()):
                task.cancel()
                cancelled_tasks.append(task)
    except Exception as e:
        logger.error(f"❌ Error cancelling pending reminder batches: {e}")

    try:
        idle = getattr(bot, "idle_manager", None)
        if idle is not None and hasattr(idle, "stop_status_rotation"):
            idle.stop_status_rotation()
    except Exception as e:
        logger.error(f"❌ Error stopping idle rotation: {e}")

    if cancelled_tasks:
        try:
            await asyncio.gather(*cancelled_tasks, return_exceptions=True)
            logger.info(f"✅ Drained {len(cancelled_tasks)} background task(s)")
        except Exception as e:
            logger.error(f"❌ Error awaiting cancelled background tasks: {e}")

    try:
        if not bot.is_closed():
            await bot.close()
            logger.info("✅ Bot connection closed")
    except Exception as shutdown_error:
        logger.error(f"❌ Error during bot shutdown: {shutdown_error}")

    try:
        logger.info("🔄 Closing database connections...")
        await db_manager.close()
        logger.info("✅ Database connections closed")
    except Exception as e:
        logger.error(f"❌ Error during database cleanup: {e}")

    duration = time.perf_counter() - shutdown_start
    logger.info(f"🏁 Graceful shutdown completed in {duration:.2f}s")


async def start_services(shutdown_event: asyncio.Event):
    """Start the bot and await either its exit or a shutdown signal."""
    bot_task = asyncio.create_task(bot.start(TOKEN), name="bot_task")
    shutdown_wait = asyncio.create_task(shutdown_event.wait(), name="shutdown_wait")

    try:
        done, pending = await asyncio.wait(
            [bot_task, shutdown_wait], return_when=asyncio.FIRST_COMPLETED
        )

        if shutdown_wait in done:
            logger.info("🛑 Shutdown signal received, stopping services...")
        elif bot_task in done:
            try:
                bot_task.result()
            except Exception as e:
                logger.error(f"💥 Bot stopped unexpectedly: {e}")

        for task in pending:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    except asyncio.CancelledError:
        logger.info("🔄 Services cancelled during shutdown")
    finally:
        if bot_task and not bot_task.done():
            bot_task.cancel()
            try:
                await bot_task
            except asyncio.CancelledError:
                pass
        await shutdown_handler()


def _install_signal_handlers(loop: asyncio.AbstractEventLoop, shutdown_event: asyncio.Event):
    """Install SIGINT/SIGTERM handlers (graceful no-op on Windows)."""
    def _signal_handler(sig_name: str):
        logger.info(f"📡 Received {sig_name} signal, initiating shutdown...")
        shutdown_event.set()

    signals_to_handle = []
    if hasattr(signal, "SIGINT"):
        signals_to_handle.append(signal.SIGINT)
    if hasattr(signal, "SIGTERM"):
        signals_to_handle.append(signal.SIGTERM)

    for sig in signals_to_handle:
        try:
            loop.add_signal_handler(sig, _signal_handler, sig.name)
        except NotImplementedError:
            pass
        except Exception as e:
            logger.warning(f"⚠️ Failed to register signal handler for {sig.name}: {e}")


async def _async_main(shutdown_event: asyncio.Event):
    """Async entry: install signals, init DB, start health, start services."""
    loop = asyncio.get_running_loop()
    _install_signal_handlers(loop, shutdown_event)

    try:
        logger.info("🔄 Initializing database manager...")
        await db_manager.initialize()
        logger.info("✅ Database manager initialized successfully")
    except Exception as e:
        logger.critical(f"💥 Failed to initialize database manager: {e}")
        raise

    try:
        initialize_health_server(
            port=HEALTH_PORT,
            bot=bot,
            db_manager=db_manager,
            bot_name="ImperialReminder",
            service="Bump Reminder Bot",
        )
        logger.info("✅ Health check endpoint initialized")
    except Exception as e:
        logger.error(f"❌ Failed to start health endpoint: {e}")

    # Same verdict as /health, pushed every 30 s. Off (one log line) when the URL is unset.
    global _status_push_task
    try:
        _status_push_task = start_status_push(
            os.getenv("KUMA_PUSH_URL_BOT"), status_verdict, label="ImperialReminder bot",
        )
    except Exception as e:
        logger.error(f"❌ Failed to start status push: {e}")

    await start_services(shutdown_event)


def main():
    """Process entry point."""
    logger.info(f"=== Starting {APPLICATION_NAME} ===")
    logger.info(f"🐍 Python version: {sys.version}")
    logger.info(f"🤖 Discord.py version: {discord.__version__}")

    if not TOKEN or not TOKEN.strip():
        logger.error("❌ DISCORD_TOKEN is missing or empty. Set it before starting the bot.")
        sys.exit(1)

    shutdown_event = asyncio.Event()

    try:
        asyncio.run(_async_main(shutdown_event))
    except KeyboardInterrupt:
        logger.info("⌨️ Keyboard interrupt received.")
    except Exception:
        logger.critical("💥 Fatal error occurred in main execution", exc_info=True)
        raise
    finally:
        logger.info(f"=== {APPLICATION_NAME} shutdown complete ===")


if __name__ == "__main__":
    main()
