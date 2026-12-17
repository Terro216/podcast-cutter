"""Only the owner's private callback may consume the temporary verification marker."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from podcast_cutter import acceptance
from podcast_cutter.audio import CutResult, Interval
from podcast_cutter.config import Settings


@pytest.mark.asyncio
async def test_verifier_checks_only_the_owner_file(tmp_path, monkeypatch):
    marker = tmp_path / "next"
    marker.touch()
    monkeypatch.setattr(acceptance, "MARKER", marker)
    monkeypatch.setattr(acceptance, "probe", AsyncMock(
        return_value=SimpleNamespace(codec="mp3", duration=3)
    ))
    settings = Settings(
        bot_token="123:fake", api_key="k", api_secret="s",
        telegram_api_profile="private", telegram_api_origin="http://api.test:8888",
        admin_ids=frozenset({101}),
    )
    clip = tmp_path / "a.mp3"
    clip.write_bytes(b"fixture")
    result = CutResult(clip, 7, False)
    origin = "http://api.test:8888/file/bot123:fake"
    file = SimpleNamespace(
        file_path=origin + "/music/file_1.mp3",
        download_as_bytearray=AsyncMock(return_value=bytearray(b"fixture")),
    )
    bot = SimpleNamespace(base_file_url=origin, get_file=AsyncMock(return_value=file))
    chat = SimpleNamespace(type="private", id=202)
    update = SimpleNamespace(
        effective_chat=chat, effective_user=SimpleNamespace(id=202), callback_query=1,
    )
    sent = SimpleNamespace(
        get_bot=lambda: bot, audio=SimpleNamespace(file_id="fixture-id"), chat=chat,
    )
    await acceptance.verify_owner_audio(settings, update, sent, result, Interval(1, 4))
    assert marker.exists()
    bot.get_file.assert_not_called()
    chat.id = 101
    update.effective_user.id = 101
    sent.chat = SimpleNamespace(type="private", id=202)
    await acceptance.verify_owner_audio(settings, update, sent, result, Interval(1, 4))
    assert marker.exists()
    bot.get_file.assert_not_called()
    sent.chat = chat
    update.callback_query = None
    await acceptance.verify_owner_audio(settings, update, sent, result, Interval(1, 4))
    assert marker.exists()
    bot.get_file.assert_not_called()
    update.callback_query = 1
    await acceptance.verify_owner_audio(settings, update, sent, result, Interval(1, 4))
    receipt = json.loads(marker.with_suffix(".json").read_text())
    assert receipt["sent_sha256"] == receipt["downloaded_sha256"]
    assert receipt["sent_sha256"] == hashlib.sha256(b"fixture").hexdigest()
    assert receipt["same_chat"] and receipt["callback"]
    assert receipt["ffprobe_seconds"] == 3
    assert receipt["bytes"] == receipt["downloaded_bytes"] == 7
    assert "fixture-id" not in str(receipt)
    assert marker.with_suffix(".file-id").read_text() == "fixture-id"
    await acceptance.verify_owner_audio(settings, update, sent, result, Interval(1, 4))
    bot.get_file.assert_awaited_once()
