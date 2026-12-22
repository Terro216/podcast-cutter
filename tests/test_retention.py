"""Age-based maintenance on real, isolated SQLCipher WAL files."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlcipher3 import dbapi2 as sqlite3

from conftest import make_episode
from podcast_cutter import app
from podcast_cutter.database import key_connection, verify_encrypted_database
from podcast_cutter.listening import TranscriptionQueue
from podcast_cutter.store import (
    RETENTION_BATCH,
    Event,
    Store,
    _delete_expired_batch,
    expired_count,
)

pytestmark = pytest.mark.asyncio
NOW = 1_800_000_000.0
DAY = 86400


@pytest.fixture
def store(tmp_path):
    instance = Store(tmp_path / "synthetic.db", key=secrets.token_hex(32))
    instance.connect()
    yield instance
    instance.close()


def context(store, settings):
    data = {"store": store, "settings": settings}
    return SimpleNamespace(application=SimpleNamespace(bot_data=data))


def count(store, table):
    return store._execute(f"SELECT count(*) FROM {table}")[0][0]


def job(store, state, finished, created=NOW - 3 * DAY, started=None):
    store._execute(
        "INSERT INTO asr_jobs (episode_id, audio_url, user_id, chat_id, "
        "state, at, started_at, finished_at) VALUES ('e', '', 8, 8, ?, ?, ?, ?)",
        (state, created, started, finished),
    )


async def test_asr_requires_a_terminal_state_and_proven_age(store):
    boundary = NOW - DAY
    old = boundary - 0.001
    for state in ("queued", "running", "other"):
        job(store, state, old)
    for value in (None, "", 0, -1, "bad", boundary, boundary + 0.001, NOW + DAY):
        job(store, "done", value)
    job(store, "done", old, created=NOW)
    job(store, "done", old, started=NOW)
    job(store, "done", old, created="")
    job(store, "done", old, created=0)
    # A slow job can be much older than its result.
    job(store, "failed", NOW - 1, created=NOW - 360 * DAY)
    kept = store._execute("SELECT id FROM asr_jobs ORDER BY id")
    for state in ("done", "failed", "abandoned"):
        job(store, state, old)
    assert expired_count(store._connection, "asr_jobs", boundary) == 3
    assert await store.expire("asr_jobs", DAY, NOW) == 3
    assert await store.expire("asr_jobs", DAY, NOW) == 0
    assert store._execute("SELECT id FROM asr_jobs ORDER BY id") == kept


async def test_legacy_day_entrypoint_never_expires_by_creation_time(store):
    await store.enqueue_asr_job(make_episode("1"), 8, 8)
    store._execute("UPDATE asr_jobs SET at=1")
    await store.finish_asr_jobs([1], "done")
    assert await store.purge_asr_jobs(1) == 0


async def test_clocks_are_independent_and_do_not_cascade(store, settings):
    for i, delta in enumerate((-1, 0, 1), 1):
        await store.accept_terms(i, "en", settings.terms_version)
        await store.remember_recent(i, make_episode(str(i)))
        store._execute(
            "UPDATE users SET at=? WHERE user_id=?", (NOW - 365 * DAY + delta, i)
        )
        store._execute(
            "UPDATE recents SET at=? WHERE user_id=?", (NOW - 365 * DAY - delta, i)
        )
        store._execute(
            "INSERT INTO events(at, user_id, action) VALUES (?, ?, 'cut')",
            (NOW - 90 * DAY + delta, i),
        )
    for t in (0, "", -1):
        store._execute("INSERT INTO events(at, action) VALUES (?, 'bad')", (t,))
    await store.claim_clip_callback("synthetic", 1)
    store._execute("UPDATE events SET at=? WHERE action='clip_callback'", (NOW,))
    for table, ttl in settings.retention_seconds.items():
        expected = 0 if table == "asr_jobs" else 1
        assert expired_count(store._connection, table, NOW - ttl) == expected
        assert await store.expire(table, ttl, NOW) == expected
    assert count(store, "events") == 6
    assert not await store.claim_clip_callback("synthetic", 1)
    assert not await store.terms_accepted(1, settings.terms_version)
    assert len(await store.recent_episodes(1, 10)) == 1
    assert await store.terms_accepted(2, settings.terms_version)
    assert len(await store.recent_episodes(2, 10)) == 1
    assert await store.terms_accepted(3, settings.terms_version)
    assert not await store.recent_episodes(3, 10)


async def test_zero_skips_database_work(store, settings, monkeypatch):
    disabled = replace(
        settings, asr_job_retention_hours=0, log_retention_days=0,
        user_data_retention_days=0,
    )
    job(store, "done", 2, created=1)
    assert await store.purge_asr_jobs_hours(0) == 0
    assert await store.purge_inactive_user_data(0) == 0
    assert await store.purge(0) == 0
    expire = AsyncMock()
    monkeypatch.setattr(store, "expire", expire)
    await app._retention_job(context(store, disabled))
    expire.assert_not_awaited()
    assert count(store, "asr_jobs") == 1


@pytest.mark.parametrize("enabled", [True, False])
async def test_scheduler_failure_or_opt_out_preserves_heartbeat(
    store, settings, enabled, caplog, tmp_path
):
    settings = replace(
        settings, data_dir=tmp_path, log_retention_days=int(enabled),
        asr_job_retention_hours=0, user_data_retention_days=0,
    )
    application = context(store, settings).application
    application.bot = AsyncMock()
    application.bot.get_me.return_value = SimpleNamespace(username="test")
    application.job_queue = Mock()
    application.job_queue.run_repeating.side_effect = [None, RuntimeError("private")]
    application.bot_data.update(
        bot=SimpleNamespace(
            media_proxy=SimpleNamespace(configured=False), listening=None
        ),
        polling_request=Mock(),
    )
    await app._on_startup(application)
    callbacks = [
        c.args[0] for c in application.job_queue.run_repeating.call_args_list
    ]
    assert callbacks == [app._heartbeat_job] + ([app._retention_job] if enabled else [])
    assert ("Retention scheduling failed=RuntimeError" in caplog.text) == enabled
    assert "private" not in caplog.text
    assert settings.heartbeat_path.exists()
    application.bot_data["polling_request"].start_monitoring.assert_called_once()


async def test_batch_is_bounded_and_restart_finishes_backlog(store, settings, caplog):
    with store._connection as db:
        db.executemany(
            "INSERT INTO events(at, action) VALUES (?, 'old')",
            [(1,)] * (RETENTION_BATCH + 2),
        )
    await app._retention_job(context(store, settings))
    assert "full_batch=True" in caplog.text
    assert count(store, "events") == 2
    await store.aclose()
    assert not store.path.read_bytes().startswith(b"SQLite format 3")
    assert verify_encrypted_database(store.path, store.key) == (0, 2)
    store.connect()
    await app._run_retention(context(store, settings).application, "startup")
    assert count(store, "events") == 0
    await app._retention_job(context(store, settings))
    assert count(store, "events") == 0


async def test_recheck_refresh_between_read_and_delete(store):
    await store.set_user_language(8, "ru")
    store._execute("UPDATE users SET at=1")
    db = sqlite3.connect(store.path)
    try:
        key_connection(db, store.key)

        class RefreshOnDelete:
            def execute(self, sql, params):
                if sql.startswith("DELETE"):
                    store._execute("UPDATE users SET at=?", (NOW,))
                return db.execute(sql, params)

            def __enter__(self):
                return db.__enter__()

            def __exit__(self, *args):
                return db.__exit__(*args)

        assert _delete_expired_batch(RefreshOnDelete(), "users", NOW - DAY) == 0
        assert await store.user_language(8) == "ru"
    finally:
        db.close()


async def test_writer_contention_is_short_and_next_pass_recovers(
    store, settings, caplog
):
    job(store, "done", 2, created=1)
    db = store._connection
    db.execute("BEGIN IMMEDIATE")
    try:
        await asyncio.wait_for(app._retention_job(context(store, settings)), 2)
        assert "table=asr_jobs failed=OperationalError" in caplog.text
        assert db.in_transaction
    finally:
        db.rollback()
    assert count(store, "asr_jobs") == 1
    await app._retention_job(context(store, settings))
    assert count(store, "asr_jobs") == 0


async def test_failed_delete_rolls_back_only_its_batch(store, settings, caplog):
    for _ in range(2):
        job(store, "failed", 2, created=1)
    store._execute(
        "CREATE TRIGGER retention_error BEFORE DELETE ON asr_jobs "
        "WHEN OLD.id=2 BEGIN SELECT RAISE(FAIL, 'must-stay-private'); END"
    )
    await store.set_user_language(8, "ru")
    store._execute("UPDATE users SET at=1")
    with caplog.at_level(logging.INFO):
        await app._retention_job(context(store, settings))
    assert "table=asr_jobs failed=IntegrityError" in caplog.text
    assert "must-stay-private" not in caplog.text
    assert count(store, "asr_jobs") == 2
    assert count(store, "users") == 0
    store._execute("DROP TRIGGER retention_error")
    await app._retention_job(context(store, settings))
    assert count(store, "asr_jobs") == 0


async def test_cancel_does_not_run_later_tables(store, settings, monkeypatch):
    original = store.expire

    async def cancel(table, ttl, now):
        if table == "asr_jobs":
            raise asyncio.CancelledError
        return await original(table, ttl, now)

    store._execute("INSERT INTO events(at, action) VALUES (1, 'old')")
    await store.set_user_language(8, "ru")
    store._execute("UPDATE users SET at=1")
    with monkeypatch.context() as patch:
        patch.setattr(store, "expire", cancel)
        with pytest.raises(asyncio.CancelledError):
            await app._retention_job(context(store, settings))
    assert count(store, "events") == 0
    assert count(store, "users") == 1
    await app._retention_job(context(store, settings))
    assert count(store, "users") == 0


async def test_queue_restart_delivery_and_transcript_survive(store, settings, indexer):
    first = await store.enqueue_asr_job(make_episode("1"), 8, 88)
    await store.claim_asr_batch()
    second = await store.enqueue_asr_job(make_episode("2"), 9, 99)
    store._execute("UPDATE asr_jobs SET at=1")
    for uid in (8, 9):
        await store.set_user_language(uid, "ru")
    store._execute("UPDATE users SET at=1")
    await store.aclose()
    store.connect()
    # The store is reopened before the queue resumes, just like startup.
    await app._run_retention(context(store, settings).application, "startup")
    assert count(store, "users") == count(store, "asr_jobs") == 2
    delivered = []
    ready = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def notify(row, transcript):
        delivered.append((row.id, transcript))
        if len(delivered) == 2:
            finished.set()

    original = indexer.recognizer.transcribe

    async def transcribe(*args, **kwargs):
        ready.set()
        await release.wait()
        return await original(*args, **kwargs)

    indexer.recognizer.transcribe = transcribe
    queue = TranscriptionQueue(settings, store, indexer, notify)
    try:
        assert await queue.resume() == 2
        await asyncio.wait_for(ready.wait(), 3)
        job(store, "abandoned", 2, created=1)
        await asyncio.gather(
            app._retention_job(context(store, settings)),
            store.record(Event(action="test")),
        )
        assert await queue.depth() == 2
        assert count(store, "asr_jobs") == 2
        assert count(store, "users") == 2
        release.set()
        await asyncio.wait_for(finished.wait(), 5)
    finally:
        await queue.stop()
    assert [row for row, _ in delivered] == [first, second]
    assert all(result for _, result in delivered)
    assert count(store, "asr_jobs") == 2
    # Freshly finished results stay, even if they had waited for days.
    await app._retention_job(context(store, settings))
    assert count(store, "asr_jobs") == 2
    assert count(store, "users") == 0
    tables = ("transcripts", "utterances", "windows", "windows_fts")
    before = [count(store, t) for t in tables]
    assert all(before)
    assert await store.expire("asr_jobs", DAY, time.time() + DAY + 1) == 2
    assert [count(store, t) for t in tables] == before
    for _, result in delivered:
        assert await store.utterances_for(result)
    await store.aclose()
    assert verify_encrypted_database(store.path, store.key)[0] == before[0]
