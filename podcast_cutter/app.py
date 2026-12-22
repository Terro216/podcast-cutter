"""Application wiring: handler registration and lifecycle.

Registration is flat on purpose. One callback router, one text router and one
inline handler cover every interaction, so there is no ordering subtlety about
which handler shadows which — the routers themselves decide.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from logging.handlers import RotatingFileHandler

from telegram import BotCommand, MenuButtonCommands, Update
from telegram.error import InvalidToken, TelegramError
from telegram.ext import (
    AIORateLimiter,
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from .api import PodcastIndexClient
from .asr import build_recognizer
from .audio import ensure_ffmpeg_available
from .config import Settings, load_settings
from .embeddings import build_embedder
from .errors import ConfigError
from .handlers import PodcastCutterBot
from .i18n import DEFAULT_LANGUAGE, LANGUAGES, bot_commands, t
from .indexer import Indexer
from .polling import POLLING_STALL_SECONDS, PollingRequest, TelegramRequest
from .states import Screen
from .store import RETENTION_BATCH, Event, Store

logger = logging.getLogger(__name__)

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


class TelegramLogFormatter(logging.Formatter):
    """Redact tokens after formatting, including PTB bootstrap tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return re.sub(
            r"[0-9]+(?::|%3[aA])[A-Za-z0-9_-]{24,}", "[redacted]",
            super().format(record),
        )


def configure_logging() -> None:
    logging.basicConfig(format=LOG_FORMAT, level=logging.INFO)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(TelegramLogFormatter(LOG_FORMAT))
    # httpx logs a line per request, including every getUpdates poll.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram.ext.Application").setLevel(logging.INFO)


def add_file_logging(settings: Settings) -> None:
    """Also write logs to a rotating file under the data directory.

    Container logs do not survive a redeploy: ``docker compose up --build``
    creates a new container and the old json log is discarded with it. Writing
    to a mounted directory as well is what makes the history outlive a deploy.
    """
    try:
        settings.log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            settings.log_path,
            maxBytes=settings.log_file_bytes,
            backupCount=settings.log_file_count,
            encoding="utf-8",
        )
        handler.setFormatter(TelegramLogFormatter(LOG_FORMAT))
        logging.getLogger().addHandler(handler)
        logger.info("Logging to %s", settings.log_path)
    except OSError as exc:
        # A read-only or missing volume must not stop the bot from running.
        logger.warning("File logging disabled: %s", exc)


def sweep_work_dir(settings: Settings) -> None:
    """Delete job directories left behind by a crash or a kill.

    Each cut cleans up after itself, but a hard stop mid-job leaks one
    directory, and nothing else would ever remove it. Transcription directories
    are swept too, and they are the expensive kind: one holds a whole episode.
    A queued job resumed after the restart re-downloads into the same path, so
    a half-finished download is worth removing rather than inheriting.
    """
    work_dir = settings.work_dir
    if not work_dir.is_dir():
        return

    removed = 0
    for pattern in ("cut-*", "asr-*"):
        for leftover in work_dir.glob(pattern):
            if leftover.is_dir():
                shutil.rmtree(leftover, ignore_errors=True)
                removed += 1
    if removed:
        logger.info("Removed %d leftover job director%s",
                    removed, "y" if removed == 1 else "ies")


async def _report_media_proxy(
    bot: PodcastCutterBot, store: Store, settings: Settings
) -> None:
    """Say once, at startup, whether the audio detour works.

    A proxy that is quietly broken looks exactly like no proxy at all: the
    episodes it was added for go back to failing, with the same errors they
    failed with before, and nothing points at the cause. So the answer goes to
    the log and to the journal, and either way the bot starts — degrading to
    direct fetches is the whole design, not an incident.
    """
    proxy = bot.media_proxy
    if not proxy.configured:
        logger.info(
            "MEDIA_PROXY is not configured; audio fetches go direct%s.",
            " (MEDIA_PROXY_MODE=off)" if settings.media_proxy else "",
        )
        return

    alive = await proxy.check()
    if not alive:
        logger.warning(
            "Media proxy %s did not answer at startup: %s. Audio fetches will "
            "go direct until it does.",
            proxy.url,
            proxy.down_reason,
        )
    await store.record(
        Event(
            action="proxy",
            outcome="up" if alive else "down",
            detail=f"{proxy.url} mode={settings.media_proxy_mode}"
            + ("" if alive else f" ({proxy.down_reason})"),
        )
    )


#: How often the liveness heartbeat is rewritten. The healthcheck allows a few
#: missed beats before declaring the container unhealthy — see
#: docker-compose.yml — so this is comfortably shorter than that window.
HEARTBEAT_INTERVAL = 60
RETENTION_FIRST = 60
RETENTION_INTERVAL = 5 * 60


def _touch_heartbeat(settings: Settings) -> None:
    """Rewrite the liveness marker. Never raises into the event loop: a bot
    that cannot write its heartbeat should keep answering, and the healthcheck
    going stale is itself the signal."""
    try:
        path = settings.heartbeat_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(time.time()))
    except OSError as exc:
        logger.debug("Could not write heartbeat: %s", exc)


async def _heartbeat_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    application = context.application
    polling: PollingRequest = application.bot_data["polling_request"]
    if (
        application.running
        and application.updater is not None
        and application.updater.running
        and polling.stalled_for >= POLLING_STALL_SECONDS
    ):
        logger.critical(
            "Telegram polling made no progress for %.0fs; exiting for Docker restart",
            polling.stalled_for,
        )
        # Graceful Updater.stop() waits for the polling task, which is the
        # very task that may be stuck. Exit without that wait. SQLite keeps
        # pending transcription jobs durable; Docker's unless-stopped policy
        # restarts us, and startup preserves updates still waiting at Telegram.
        os._exit(1)
    _touch_heartbeat(application.bot_data["settings"])


async def _run_retention(application: Application, source: str) -> None:
    store: Store = application.bot_data["store"]
    settings: Settings = application.bot_data["settings"]
    now = time.time()
    started = time.monotonic()
    counts = {}
    for table, ttl in settings.retention_seconds.items():
        if not ttl:
            continue
        try:
            counts[table] = await store.expire(table, ttl, now)
        except Exception as exc:
            # Do not let PTB dispatch maintenance failures to the user-facing
            # error handler. Never log SQL, bound values or exception text.
            logger.error(
                "Retention %s table=%s failed=%s, retry next pass",
                source, table, type(exc).__name__,
            )
    full = RETENTION_BATCH in counts.values()
    log = logger.warning if full else logger.info
    log(
        "Retention %s removed=%s full_batch=%s duration_ms=%d",
        source, counts, full, (time.monotonic() - started) * 1000,
    )


async def _retention_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run_retention(context.application, "scheduled")


async def _on_startup(application: Application) -> None:
    bot: PodcastCutterBot = application.bot_data["bot"]
    store: Store = application.bot_data["store"]
    settings: Settings = application.bot_data["settings"]

    retention_enabled = any(settings.retention_seconds.values())
    if retention_enabled:
        await _run_retention(application, "startup")
    else:
        logger.info("Automatic retention disabled")

    # Takedowns are independent of age-based maintenance.
    removed_transcripts = await store.delete_transcripts_for_feeds(
        settings.podcast_blocklist
    )
    if removed_transcripts:
        logger.info(
            "Removed %d transcript(s) covered by PODCAST_BLOCKLIST",
            removed_transcripts,
        )

    await _report_media_proxy(bot, store, settings)

    try:
        me = await application.bot.get_me()
        # Needed for the deep links handed out by inline mode.
        bot.bot_username = me.username or ""
    except TelegramError as exc:
        logger.warning("Could not read the bot's own username: %s", exc)

    # After the username, because a resumed job answers with a deep link that
    # needs it, and before polling starts, so the line is already moving when
    # the first new request arrives.
    if bot.listening is not None:
        bot.telegram = application.bot
        await bot.listening.resume()

    try:
        # The default set serves every client Telegram has no dedicated
        # translation for; each non-default language gets its own on top.
        await application.bot.set_my_commands(
            [BotCommand(n, d) for n, d in bot_commands(DEFAULT_LANGUAGE)]
        )
        for lang in LANGUAGES:
            if lang == DEFAULT_LANGUAGE:
                continue
            await application.bot.set_my_commands(
                [BotCommand(n, d) for n, d in bot_commands(lang)],
                language_code=lang,
            )
        await application.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except TelegramError as exc:
        # Cosmetic; never worth refusing to start over.
        logger.warning("Could not publish the command list: %s", exc)

    try:
        # Owned by the code, not by @BotFather: whatever is set there is
        # overwritten on the next start. The avatar and the inline placeholder
        # have no API and remain BotFather's alone.
        username = bot.bot_username or "podcast_cutter_bot"
        await application.bot.set_my_short_description(
            t(DEFAULT_LANGUAGE, "short_description")
        )
        await application.bot.set_my_description(
            t(DEFAULT_LANGUAGE, "description", username=username)
        )
        for lang in LANGUAGES:
            if lang == DEFAULT_LANGUAGE:
                continue
            await application.bot.set_my_short_description(
                t(lang, "short_description"), language_code=lang
            )
            await application.bot.set_my_description(
                t(lang, "description", username=username), language_code=lang
            )
    except TelegramError as exc:
        logger.warning("Could not publish the bot's description: %s", exc)

    # Health requires both this loop heartbeat and a successful Telegram poll.
    # The repeating job also restarts a process whose polling task is stuck
    # while the rest of the event loop still runs.
    application.bot_data["polling_request"].start_monitoring()
    _touch_heartbeat(settings)
    if application.job_queue is not None:
        application.job_queue.run_repeating(
            _heartbeat_job,
            interval=HEARTBEAT_INTERVAL,
            first=HEARTBEAT_INTERVAL,
            name="heartbeat",
        )
        if retention_enabled:
            try:
                application.job_queue.run_repeating(
                    _retention_job,
                    interval=RETENTION_INTERVAL,
                    first=RETENTION_FIRST,
                    name="retention",
                    job_kwargs={"max_instances": 1, "coalesce": True},
                )
            except Exception as exc:
                logger.error("Retention scheduling failed=%s", type(exc).__name__)
    else:
        logger.warning("No job queue available; liveness heartbeat is disabled")
        if retention_enabled:
            logger.error("Retention scheduler unavailable, startup pass only")

    logger.info("Bot started as @%s", bot.bot_username or "unknown")


async def _on_shutdown(application: Application) -> None:
    bot: PodcastCutterBot = application.bot_data["bot"]
    if bot.listening is not None:
        # Stopped, not drained: a job in progress stays `running` in the
        # database, which is exactly what the next start looks for.
        await bot.listening.stop()
    client: PodcastIndexClient = application.bot_data["api_client"]
    await client.aclose()
    store: Store = application.bot_data["store"]
    await store.aclose()
    logger.info("Bot stopped")


def register_handlers(application: Application, bot: PodcastCutterBot) -> None:
    # /start carries deep-link payloads, so it must see its arguments.
    application.add_handler(CommandHandler("start", bot.cmd_start))
    application.add_handler(
        CommandHandler("help", bot.command(bot.act_help, requires_terms=False))
    )
    application.add_handler(
        CommandHandler(
            "language", bot.command(bot.act_language, requires_terms=False)
        )
    )
    application.add_handler(CommandHandler("terms", bot.cmd_terms))
    application.add_handler(CommandHandler("privacy", bot.cmd_privacy))
    application.add_handler(CommandHandler("mydata", bot.cmd_mydata))
    application.add_handler(CommandHandler("delete_me", bot.cmd_delete_me))
    application.add_handler(CommandHandler("copyright", bot.cmd_copyright))
    # /reset is the same full reset under the name people actually reach for
    # when a screen looks stuck; /cancel reads as "abort this one thing".
    application.add_handler(CommandHandler(["cancel", "reset"], bot.cmd_cancel))

    application.add_handler(
        CommandHandler(["search", "cut_podcast"], bot.command(bot.act_ask_podcast))
    )
    application.add_handler(
        CommandHandler(["person", "search_episodes"], bot.command(bot.act_ask_person))
    )
    application.add_handler(CommandHandler("trending", bot.command(bot.act_trending)))
    application.add_handler(CommandHandler("surprise", bot.command(bot.act_surprise)))
    application.add_handler(CommandHandler("recent", bot.command(bot.act_recent)))
    application.add_handler(CommandHandler("menu", bot.command(bot.act_menu)))
    # Admin-only; silently unavailable to everyone else.
    application.add_handler(CommandHandler("stats", bot.cmd_stats))

    application.add_handler(CallbackQueryHandler(bot.on_callback))
    application.add_handler(InlineQueryHandler(bot.on_inline_query))

    # Anything else typed is handled by the text router, which always has
    # somewhere to send it.
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, bot.on_text)
    )
    # Registered last, so it only sees commands nothing above claimed.
    application.add_handler(MessageHandler(filters.COMMAND, bot.cmd_unknown))

    application.add_error_handler(bot.on_error)


def build_indexer(settings: Settings, store: Store) -> Indexer | None:
    """The transcription pipeline, or ``None`` if it cannot run here.

    A missing recognition library must not stop the bot: everything the bot did
    before searching existed still works, and the alternative — refusing to
    start — turns an optional feature into a single point of failure.
    """
    if not settings.asr_enabled:
        logger.info("Transcription is disabled (ASR_ENABLED); search is off.")
        return None
    try:
        recognizer = build_recognizer(settings)
    except Exception:
        logger.exception("Could not set up speech recognition; search is off.")
        return None

    settings.asr_model_dir.mkdir(parents=True, exist_ok=True)
    logger.info(
        "Transcription ready: %s/%s, models in %s",
        settings.asr_backend,
        settings.asr_model,
        settings.asr_model_dir,
    )
    embedder = build_embedder(settings)
    if embedder is not None:
        logger.info("Dense search ready: %s", settings.embed_model_dir)
    return Indexer(settings, store, recognizer, embedder=embedder)


def build_application(settings: Settings, store: Store | None = None) -> Application:
    client = PodcastIndexClient(settings)
    if store is None:
        store = Store(settings.database_path, key=settings.database_key)
        store.connect()
    bot = PodcastCutterBot(settings, client, store, build_indexer(settings, store))
    private = settings.telegram_api_profile == "private"
    origin = settings.telegram_origin
    proxy = "" if private else settings.telegram_proxy
    polling = PollingRequest(settings.polling_heartbeat_path, proxy)

    builder = (
        ApplicationBuilder()
        .token(settings.bot_token)
        .base_url(origin + "/bot")
        .base_file_url(origin + "/file/bot")
        .request(TelegramRequest(proxy=proxy))
        .get_updates_request(polling)
        # Without this PTB processes updates strictly one at a time, and a
        # first-time transcription — minutes of work — freezes the bot for
        # every user at once. Bounded rather than unlimited so a flood cannot
        # hold arbitrarily many coroutines open; per-user exclusivity is the
        # busy flag in handlers, which is claimed before the first await for
        # exactly this reason.
        .concurrent_updates(32)
        # Queues outgoing calls so a burst of users cannot trip Telegram's
        # flood limits and get the bot temporarily blocked.
        .rate_limiter(AIORateLimiter())
        .post_init(_on_startup)
        .post_shutdown(_on_shutdown)
    )
    logger.info(
        "Telegram API profile %s, CONNECT %s",
        settings.telegram_api_profile, bool(proxy),
    )

    application = builder.build()
    application.bot_data["api_client"] = client
    application.bot_data["bot"] = bot
    application.bot_data["store"] = store
    application.bot_data["settings"] = settings
    application.bot_data["polling_request"] = polling

    register_handlers(application, bot)
    return application


def run() -> None:
    # New databases, WAL files, logs and temporary media start private even on
    # hosts whose service manager inherited a permissive default umask.
    os.umask(0o077)
    configure_logging()
    settings = load_settings()
    add_file_logging(settings)
    ensure_ffmpeg_available()
    sweep_work_dir(settings)

    application = build_application(settings)
    try:
        application.run_polling(
            allowed_updates=Update.ALL_TYPES, drop_pending_updates=False
        )
    except InvalidToken:
        # PTB includes the token in this exception during initialization.
        raise ConfigError("Telegram rejected the configured bot token.") from None


__all__ = ["Screen", "build_application", "run"]
