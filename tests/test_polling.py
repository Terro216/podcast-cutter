"""Regressions for a live event loop with dead Telegram polling."""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from telegram.error import NetworkError, TelegramError, TimedOut
from telegram.request import HTTPXRequest

from podcast_cutter import app, polling
from podcast_cutter.config import Settings
from podcast_cutter.polling import POLLING_STALL_SECONDS, PollingRequest

POLL_URL = "https://api.telegram.org/bot123:fake/getUpdates"


def mock_telegram(monkeypatch, handler):
    monkeypatch.setattr(
        HTTPXRequest,
        "_build_client",
        lambda self: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


async def test_empty_poll_is_healthy_and_previous_process_marker_is_cleared(
    tmp_path, monkeypatch
):
    mock_telegram(
        monkeypatch,
        lambda request: httpx.Response(200, json={"ok": True, "result": []}),
    )
    marker = tmp_path / "polling"
    marker.touch()
    async with PollingRequest(marker) as request:
        request.start_monitoring()
        assert not marker.exists()
        assert await request.post(POLL_URL, None) == []
        assert time.time() - marker.stat().st_mtime < 5
        assert request.stalled_for < 5


@pytest.mark.parametrize("transport_error", [False, True])
async def test_network_failure_is_progress_but_not_healthy(
    tmp_path, monkeypatch, transport_error
):
    def fail(request):
        if transport_error:
            raise httpx.ConnectError("offline")
        return httpx.Response(502, json={"ok": False, "description": "Bad Gateway"})

    mock_telegram(monkeypatch, fail)
    marker = tmp_path / "polling"
    async with PollingRequest(marker) as request:
        request.start_monitoring()
        request.last_completed_at -= 600
        with pytest.raises(NetworkError):
            await request.post(POLL_URL, None)
        assert request.stalled_for < 5
        assert not marker.exists()


async def test_hung_request_times_out_and_next_poll_recovers(tmp_path, monkeypatch):
    calls = 0
    cancelled = asyncio.Event()

    async def respond(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return httpx.Response(200, json={"ok": True, "result": []})

    mock_telegram(monkeypatch, respond)
    monkeypatch.setattr(polling, "POLLING_REQUEST_TIMEOUT", 0.02)
    marker = tmp_path / "polling"
    async with PollingRequest(marker) as request:
        request.start_monitoring()
        with pytest.raises(TimedOut):
            await asyncio.wait_for(request.post(POLL_URL, None), timeout=1)
        assert cancelled.is_set()
        assert not marker.exists()
        assert await request.post(POLL_URL, None) == []
        assert marker.exists()


@pytest.mark.parametrize(
    "stalled, running", [(False, True), (True, True), (True, False)]
)
async def test_watchdog_restarts_stuck_polling_but_respects_shutdown(
    tmp_path, monkeypatch, stalled, running
):
    settings = Settings(
        bot_token="123:fake", api_key="k", api_secret="s", data_dir=tmp_path
    )
    async with PollingRequest(settings.polling_heartbeat_path) as request:
        request.start_monitoring()
        if stalled:
            request.last_completed_at -= POLLING_STALL_SECONDS + 1
        application = SimpleNamespace(
            running=True,
            updater=SimpleNamespace(running=running),
            bot_data={"settings": settings, "polling_request": request},
        )

        def exit_process(code):
            raise SystemExit(code)

        monkeypatch.setattr(app.os, "_exit", exit_process)
        context = SimpleNamespace(application=application)
        if stalled and running:
            with pytest.raises(SystemExit) as exc:
                await app._heartbeat_job(context)
            assert exc.value.code == 1
            assert not settings.heartbeat_path.exists()
        else:
            await app._heartbeat_job(context)
            assert settings.heartbeat_path.exists()


@pytest.mark.parametrize(
    "profile,telegram_proxy",
    [("cloud", ""), ("cloud", "http://proxy.test:3128"), ("private", "http://proxy.test:3128")],
)
def test_real_startup_answers_an_update_that_was_waiting_before_restart(
    tmp_path, monkeypatch, profile, telegram_proxy, caplog
):
    """Exercise run_polling, startup, the real /help handler and shutdown offline.

    The fake Telegram server implements drop_pending_updates, so restoring
    that flag loses the waiting command and this test fails on the missing reply.
    """
    pending = [{
        "update_id": 100,
        "message": {
            "message_id": 10,
            "date": int(time.time()),
            "chat": {"id": 500, "type": "private"},
            "from": {"id": 500, "is_bot": False, "first_name": "Tester"},
            "text": "/help",
            "entities": [{"type": "bot_command", "offset": 0, "length": 5}],
        },
    }]
    replies = []
    application = None
    maintenance_ran = asyncio.Event()
    failed_passes = []
    original_expire = app.Store.expire

    async def expire(store, table, ttl, now):
        if table == "events":
            failed_passes.append(table)
            if len(failed_passes) == 2:
                maintenance_ran.set()
            raise RuntimeError("private diagnostic detail")
        return await original_expire(store, table, ttl, now)

    monkeypatch.setattr(app.Store, "expire", expire)
    monkeypatch.setattr(app, "RETENTION_FIRST", 0.02)

    async def respond(request):
        expected_host = "api.test" if profile == "private" else "api.telegram.org"
        assert request.url.host == expected_host
        assert request.url.path.startswith("/bot123:fake/")
        method = request.url.path.rsplit("/", 1)[-1]
        params = parse_qs(request.content.decode())
        result = True
        if method == "getMe":
            result = {
                "id": 123, "is_bot": True, "first_name": "Bot", "username": "test_bot"
            }
        elif method == "deleteWebhook":
            if params.get("drop_pending_updates") == ["true"]:
                pending.clear()
        elif method == "getUpdates":
            offset = int(params.get("offset", [0])[0])
            pending[:] = [item for item in pending if item["update_id"] >= offset]
            result = list(pending)
            await asyncio.sleep(0.01)
        elif method == "sendMessage":
            await asyncio.wait_for(maintenance_ran.wait(), 2)
            (job,) = application.job_queue.get_jobs_by_name("retention")
            assert job.job.max_instances == 1
            assert job.job.coalesce
            assert job.job.trigger.interval.total_seconds() == 300
            replies.append(params["text"][0])
            result = {
                "message_id": 11,
                "date": int(time.time()),
                "chat": {"id": 500, "type": "private"},
                "text": replies[-1],
            }
            application.stop_running()
        return httpx.Response(200, json={"ok": True, "result": result})

    mock_telegram(monkeypatch, respond)
    settings = Settings(
        bot_token="123:fake", api_key="k", api_secret="s", data_dir=tmp_path,
        work_dir=tmp_path / "work", asr_enabled=False, telegram_proxy=telegram_proxy,
        telegram_api_profile=profile, telegram_api_origin="http://api.test:8888/",
    )
    monkeypatch.setattr(app, "load_settings", lambda: settings)
    monkeypatch.setattr(app, "configure_logging", lambda: None)
    monkeypatch.setattr(app, "add_file_logging", lambda settings: None)
    monkeypatch.setattr(app, "ensure_ffmpeg_available", lambda: None)
    build = app.build_application
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def build_and_bound_shutdown(settings):
        nonlocal application
        application = build(settings)
        expected_proxy = (telegram_proxy or None) if profile == "cloud" else None
        polling_request = application.bot_data["polling_request"]
        for transport in (application.bot.request, polling_request):
            assert transport._client_kwargs["proxy"] == expected_proxy
            assert transport._client_kwargs["trust_env"] is False
            assert transport._client_kwargs["follow_redirects"] is False
        origin = (
            "http://api.test:8888" if profile == "private" else "https://api.telegram.org"
        )
        assert application.bot.base_url == origin + "/bot123:fake"
        assert application.bot.base_file_url == origin + "/file/bot123:fake"
        loop.call_later(3, application.stop_running)
        return application

    monkeypatch.setattr(app, "build_application", build_and_bound_shutdown)
    previous_umask = os.umask(0o077)
    try:
        app.run()
    finally:
        os.umask(previous_umask)
        if not loop.is_closed():
            loop.close()
        asyncio.set_event_loop(None)
    assert len(replies) == 1
    assert len(failed_passes) == 2
    for source in ("startup", "scheduled"):
        assert f"Retention {source} table=events failed=RuntimeError" in caplog.text
    assert "private diagnostic detail" not in caplog.text
    assert settings.polling_heartbeat_path.exists()
    assert not pending


@pytest.mark.parametrize("profile", ["cloud", "private"])
async def test_ptb_poll_upload_and_download_pools(tmp_path, monkeypatch, profile):
    """Run real PTB serialization against an in-memory HTTP transport."""
    origin = (
        "http://api.test:8888" if profile == "private" else "https://api.telegram.org"
    )
    calls = []

    def build_client(transport):
        def respond(request):
            route = str(request.url)
            assert route.startswith(origin + "/")
            # PTB URL-encodes the colon on file downloads. The private
            # facade compares the decoded URL path, like httpx.URL.path.
            path = request.url.path
            calls.append((transport, path, request.extensions["timeout"]))
            if request.method == "GET":
                assert b"%3A" in request.url.raw_path
                assert path == "/file/bot123:fake/music/file.mp3"
                return httpx.Response(200, content=b"test-media")
            result = {
                "getUpdates": [],
                "sendAudio": {
                    "message_id": 1, "date": 1, "chat": {"id": 2, "type": "private"},
                },
                "getFile": {
                    "file_id": "test", "file_unique_id": "unique",
                    "file_path": "music/file.mp3",
                },
            }[request.url.path.rsplit("/", 1)[-1]]
            return httpx.Response(200, json={"ok": True, "result": result})

        return httpx.AsyncClient(
            transport=httpx.MockTransport(respond),
            timeout=transport._client_kwargs["timeout"],
        )

    monkeypatch.setattr(HTTPXRequest, "_build_client", build_client)
    settings = Settings(
        bot_token="123:fake", api_key="k", api_secret="s", data_dir=tmp_path,
        telegram_api_profile=profile, telegram_api_origin="http://api.test:8888/",
        telegram_proxy="http://proxy.test:3128", asr_enabled=False,
    )
    application = app.build_application(settings)
    bot = application.bot
    poll = application.bot_data["polling_request"]
    try:
        async with poll, bot.request:
            await bot.get_updates(timeout=10)
            await bot.send_audio(
                chat_id=2, audio=b"test-media", connect_timeout=60,
                read_timeout=settings.upload_timeout,
                write_timeout=settings.upload_timeout,
            )
            file = await bot.get_file("test", read_timeout=30)
            assert await file.download_as_bytearray(read_timeout=30) == b"test-media"
        assert [transport for transport, _, _ in calls] == [poll] + [bot.request] * 3
        assert [path for _, path, _ in calls] == [
            "/bot123:fake/getUpdates", "/bot123:fake/sendAudio",
            "/bot123:fake/getFile", "/file/bot123:fake/music/file.mp3",
        ]
        assert [timeouts["read"] for _, _, timeouts in calls] == [15, 300, 30, 30]
        assert calls[1][2]["write"] == 300
        assert calls[1][2]["connect"] == 60
        assert polling.POLLING_REQUEST_TIMEOUT == 45
    finally:
        await app._on_shutdown(application)


async def test_redirect_is_sanitized_and_does_not_refresh_health(tmp_path, monkeypatch):
    seen = []

    def redirect(request):
        seen.append(request.url.host)
        return httpx.Response(307, headers={"Location": "http://unexpected.test/"})

    mock_telegram(monkeypatch, redirect)
    marker = tmp_path / "polling"
    async with PollingRequest(marker) as request:
        with pytest.raises(NetworkError, match="redirect") as exc:
            await request.post(POLL_URL, None)
    assert "123:fake" not in str(exc.value)
    assert seen == ["api.telegram.org"]
    assert not marker.exists()


async def test_error_body_cannot_expose_token(tmp_path, monkeypatch):
    token = "12345:" + "s" * 32
    mock_telegram(monkeypatch, lambda req: httpx.Response(
        400, json={"ok": False, "description": f"bad request to /bot{token}/getUpdates"}
    ))
    async with PollingRequest(tmp_path / "polling") as request:
        with pytest.raises(NetworkError) as exc:
            await request.post(POLL_URL, None)
    assert token not in str(exc.value)


async def test_invalid_success_body_does_not_refresh_marker(tmp_path, monkeypatch):
    mock_telegram(monkeypatch, lambda req: httpx.Response(200, content=b"not JSON"))
    marker = tmp_path / "polling"
    async with PollingRequest(marker) as request:
        with pytest.raises(TelegramError):
            await request.post(POLL_URL, None)
    assert not marker.exists()
