"""One-shot private API file verification for an operator's own audio cut."""

import asyncio
import hashlib
import json
from pathlib import Path

from telegram import Message, Update

from .audio import CutResult, Interval, probe
from .config import Settings

# Docker provides private, ephemeral /dev/shm. The operator creates the marker
# only during acceptance. No file identifier goes to the journal or backups.
MARKER = Path("/dev/shm/cutter-verify-next-audio")


async def verify_owner_audio(
    settings: Settings, update: Update, sent: Message,
    cut: CutResult, interval: Interval,
) -> None:
    if settings.telegram_api_profile != "private" or not MARKER.exists():
        return
    user, chat = update.effective_user, update.effective_chat
    if not (user and chat and chat.type == "private" and chat.id == user.id
            and settings.is_admin(user.id) and update.callback_query is not None
            and sent and sent.chat.id == chat.id and sent.audio):
        return
    try:
        MARKER.unlink()
    except FileNotFoundError:
        return
    receipt = {"requested_seconds": interval.duration, "source_route": cut.route}
    try:
        if cut.size > 20 * 1024 * 1024:
            raise ValueError("outside getFile limit")
        info = await probe(cut.path, timeout=10)
        original = await asyncio.to_thread(cut.path.read_bytes)
        before = hashlib.sha256(original).hexdigest()
        bot = sent.get_bot()
        telegram_file = await bot.get_file(sent.audio.file_id, read_timeout=30)
        if not str(telegram_file.file_path).startswith(bot.base_file_url + "/"):
            raise ValueError("unexpected file origin")
        data = await telegram_file.download_as_bytearray(read_timeout=30)
        after = hashlib.sha256(data).hexdigest()
        receipt.update(
            ffprobe_seconds=info.duration, codec=info.codec, bytes=cut.size,
            downloaded_bytes=len(data), sent_sha256=before, downloaded_sha256=after,
            same_chat=sent.chat.id == chat.id,
            callback=update.callback_query is not None,
        )
        if before == after and len(original) == len(data) == cut.size:
            MARKER.with_suffix(".file-id").write_text(sent.audio.file_id)
        else:
            receipt["verification_error"] = "ContentMismatch"
    except Exception as exc:
        # A verification error follows a confirmed send. Never retry that send.
        receipt["verification_error"] = type(exc).__name__
    temp = MARKER.with_suffix(".tmp")
    temp.write_text(json.dumps(receipt))
    temp.replace(MARKER.with_suffix(".json"))
