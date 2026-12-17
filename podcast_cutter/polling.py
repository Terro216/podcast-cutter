"""Observe the actual Telegram poll, independently of the event-loop heartbeat."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path

from telegram.error import NetworkError, TimedOut
from telegram.request import HTTPXRequest

logger = logging.getLogger(__name__)

# A normal long poll takes at most 10 seconds plus network timeouts. Bound the
# whole request too, including time spent waiting inside the HTTP connection
# pool. The watchdog covers a stuck cancellation or a polling task that died.
POLLING_REQUEST_TIMEOUT = 45.0
POLLING_STALL_SECONDS = 180.0


class TelegramRequest(HTTPXRequest):
    """Keep the token on the configured route, including on HTTP errors."""

    def __init__(self, *, proxy: str = "", connection_pool_size: int = 256) -> None:
        super().__init__(
            connection_pool_size=connection_pool_size,
            proxy=proxy or None,
            httpx_kwargs={"trust_env": False, "follow_redirects": False},
        )

    async def do_request(self, *args, **kwargs) -> tuple[int, bytes]:
        try:
            status, body = await super().do_request(*args, **kwargs)
        except TimedOut:
            raise TimedOut("Telegram request timed out") from None
        except NetworkError as exc:
            # httpx errors can include the complete request URL.
            reason = type(exc.__cause__).__name__
            raise NetworkError(f"Telegram transport failed ({reason})") from None
        if 300 <= status < 400:
            raise NetworkError("Telegram endpoint returned a redirect")
        if status >= 400:
            body = re.sub(
                rb"[0-9]+(?::|%3[aA])[A-Za-z0-9_-]{24,}", b"[redacted]", body
            )
        return status, body


class PollingRequest(TelegramRequest):
    """PTB's dedicated getUpdates transport with progress and success markers.

    Completed failures count as progress: PTB is still retrying a network
    outage. Only successful polls renew the health marker, including empty
    polls, so an idle bot stays healthy without hiding a broken Telegram path.
    """

    def __init__(self, heartbeat_path: Path, proxy: str = "") -> None:
        super().__init__(connection_pool_size=1, proxy=proxy)
        self.heartbeat_path = heartbeat_path
        self.last_completed_at: float | None = None
        self.last_failure_log: float | None = None

    def start_monitoring(self) -> None:
        # Arm after startup work, before polling begins. A previous process's
        # successful poll must not make this process look ready.
        self.last_completed_at = time.monotonic()
        try:
            self.heartbeat_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not clear the previous polling heartbeat: %s", exc)

    @property
    def stalled_for(self) -> float:
        if self.last_completed_at is None:
            return 0.0
        return time.monotonic() - self.last_completed_at

    async def do_request(self, *args, **kwargs) -> tuple[int, bytes]:
        try:
            status, payload = await asyncio.wait_for(
                super().do_request(*args, **kwargs), timeout=POLLING_REQUEST_TIMEOUT
            )
        except asyncio.TimeoutError as exc:
            logger.warning(
                "Telegram polling exceeded %.0fs; retrying", POLLING_REQUEST_TIMEOUT
            )
            raise TimedOut("Telegram polling exceeded its total timeout") from exc
        finally:
            self.last_completed_at = time.monotonic()

        return status, payload

    async def post(self, *args, **kwargs):
        try:
            updates = await super().post(*args, **kwargs)
            if not isinstance(updates, list):
                raise NetworkError("Unexpected getUpdates response")
        except Exception as exc:
            now = time.monotonic()
            if self.last_failure_log is None or now - self.last_failure_log >= 180:
                logger.warning("getUpdates failed (%s)", type(exc).__name__)
                self.last_failure_log = now
            raise
        self.last_failure_log = None
        try:
            self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
            self.heartbeat_path.write_text(str(time.time()))
        except OSError as exc:
            logger.warning("Could not write polling heartbeat: %s", exc)
        return updates
