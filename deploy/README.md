# Optional proxy settings

For direct connections, leave the proxy fields empty. Configure only the
services you need in a local `.env` file. Keep credentials and deployment
settings outside version control.

## Episode audio

`MEDIA_PROXY` accepts an HTTP proxy URL. The media client uses CONNECT for
HTTPS sources. Choose `fallback` for direct access first, `always` for proxy
access first or `off` to disable the proxy without deleting the URL.
Use `MEDIA_PROXY_PROBE_URL` to select a suitable connectivity check.

## Telegram

The default `cloud` profile uses Telegram’s public Bot API. A configured
`TELEGRAM_PROXY` must be available for the bot to run.

For a self-hosted Bot API, set `TELEGRAM_API_PROFILE=private` and supply
`TELEGRAM_API_ORIGIN` as a trusted HTTP(S) origin with an optional port.
Exclude credentials, paths and query strings. The selected server receives
the token. Use HTTPS or an isolated private network. Both polling and
ordinary requests use this origin directly, including file downloads.
The server must serve relative file paths over HTTP. The client does
not follow redirects or switch servers on failure.

For an app-only update on an existing private server, keep the same session,
client network, data volume and both Compose files. Check pending updates via
`getWebhookInfo` and observe the receiver's successful polling marker. A
second poller can interfere with delivery. Recreate only the bot service
using an explicit image with `--no-deps --no-build --pull never`. A restart
alone reuses the old environment. Roll back to the previous private image
with the same private origin. The application preserves pending updates.

PTB uses separate [polling and ordinary request clients](https://docs.python-telegram-bot.org/en/v22.8/telegram.ext.applicationbuilder.html).
The method prefix is `/bot` and the file prefix is `/file/bot`. Both clients
ignore ambient proxies. The regular client also handles file downloads.
Polling has a 10 s long poll, 15 s HTTP read timeout and 45 s overall limit.
Clip uploads use 60 s to connect and 300 s for reads and writes. The optional
operator file check sets 30 s read timeouts for getFile and download.
Keep the media proxy independent of both clients.

Before switching an existing bot, stop its receiver, check for pending
updates and follow [Telegram’s migration instructions](https://core.telegram.org/bots/api#logout).
Run one receiver per token. Changing a setting alone does not migrate a session.

## Optional Compose profile

The `proxy` profile provides a generic SSH forwarding helper. Set `TUNNEL_HOST`,
`TUNNEL_USER`, `TUNNEL_REMOTE` (destination host and port) and `TUNNEL_KEYS_DIR`.
The key directory must contain a dedicated `tunnel_key` and a verified
`known_hosts` file. Restrict key access to the required forwarding destination.
The helper uses SSH port 22 unless `TUNNEL_PORT` is set. Its internal
listening port is configurable with `TUNNEL_LISTEN_PORT`.

Keep the proxy private. The application does not need a publicly exposed port.
