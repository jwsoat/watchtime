# Privacy Policy — Watchtime Logger

**Last updated: December 7, 2026**

## What this extension does

Watchtime Logger tracks what you watch on **Twitch**, **YouTube**, **X (Twitter)**, **Facebook**, **Instagram**, and **TikTok**, then sends that data to a backend API you configure yourself. It does not communicate with any servers operated by the extension author.

Plex playback and Android app usage are recorded by separate pieces of this project (a server-side Plex poller and the Android app). They are not part of the extension. They send data only to the same self-hosted API you configure.

## Data collected

While you are on a supported site and something is playing, the extension periodically records:

| Field | Description |
|---|---|
| Channel or account | Name read from the page (streamer, channel, or post author) |
| Title | Stream, video, or post title when the page exposes it |
| Category | Twitch category/game when it is shown |
| Video and playlist IDs | YouTube video and playlist IDs when present |
| Viewing state | `active`, `passive`, or `audio_only` (Twitch can report audio-only) |
| Account name | Your logged-in account on that site, when the page exposes it |
| Tab visibility | Whether the tab is in the foreground |
| Timestamp | Unix timestamp of each heartbeat |
| Client ID | A random UUID generated locally to identify this browser install |

X, Facebook, Instagram, and TikTok are read from the page itself. Those sites change their markup often, so account and title are best-effort. Playback time is what the extension is designed to record.

## Where your data goes

All data is sent exclusively to the **API URL you provide** in the extension's settings. This is your own self-hosted server. The extension author never receives, stores, or has access to your data.

## Local storage

The extension stores the following in `chrome.storage.local` on your device:

- Your configured API URL and API key
- A locally generated device client ID
- A temporary queue of unsent heartbeats (capped at 5,000 entries)
- Optional saved usernames used only as a fallback when the page does not show one

## Permissions

| Permission | Why |
|---|---|
| `storage` | Save settings and the local heartbeat queue |
| `alarms` | Flush the heartbeat queue about every 30 seconds |
| Host access for twitch.tv, youtube.com, x.com, twitter.com, facebook.com, instagram.com, and tiktok.com | Read what is playing on those pages |

The extension does not request access to any other site.

## Data sharing

No data is shared with any third party. The extension has no analytics, telemetry, or external dependencies. Profile pictures on the dashboard may be loaded by your self-hosted server from unavatar.io when you open the dashboard; that request is made by the server, not by the extension.

## Contact

For questions, contact info@jwsoat.com.
