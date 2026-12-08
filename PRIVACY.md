# Privacy Policy — Watchtime Logger

**Last updated: December 8, 2026**

## What this extension does

Watchtime Logger tracks what you watch on **Twitch**, **YouTube**, **X (Twitter)**, **Facebook**, **Instagram**, and **TikTok**, plus any extra streaming site you choose to add, then sends that data to a backend API you configure yourself. It does not communicate with any servers operated by the extension author.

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

### Other streaming sites

You can add extra sites (for example nebula.tv) from the extension's options page. Nothing is read on a site until you add it and Chrome grants access to that domain. On those pages the extension records:

| Field | Description |
|---|---|
| Site | The domain, such as `nebula.tv` |
| Creator | A name from the page when one is present (schema.org / JSON-LD author, an author meta tag). If the page has no creator, the domain is used |
| Title | `og:title` or the document title |
| Viewing state | `active` or `passive` (no recent mouse or keyboard activity) |
| Tab visibility | Heartbeats are sent while the tab is visible |
| Timestamp and client ID | Same as the built-in sites |

Title and creator text come from the page and are treated as untrusted. The dashboard escapes them when it draws them. Muted, tiny, and very short videos are ignored so autoplay previews and ads are not counted. The extension does not read a logged-in account name on these sites.

## Where your data goes

All data is sent exclusively to the **API URL you provide** in the extension's settings. This is your own self-hosted server. The extension author never receives, stores, or has access to your data.

## Local storage

The extension stores the following in `chrome.storage.local` on your device:

- Your configured API URL and API key
- A locally generated device client ID
- A temporary queue of unsent heartbeats (capped at 5,000 entries)
- Optional saved usernames used only as a fallback when the page does not show one
- The list of extra streaming domains you have added

## Permissions

| Permission | Why |
|---|---|
| `storage` | Save settings and the local heartbeat queue |
| `alarms` | Flush the heartbeat queue about every 30 seconds |
| `scripting` | Turn the generic video detector on for a site after you allow it |
| Host access for twitch.tv, youtube.com, x.com, twitter.com, facebook.com, instagram.com, and tiktok.com | Read what is playing on those pages |
| Optional host access, per site you add | Read a playing video on that domain only. Chrome asks when you click Add or Grant access in the extension options. Removing the site drops the permission |

The extension does not request access to all sites up front. A site is readable only after you add it and accept Chrome's prompt for that domain.

## Data sharing

No data is shared with any third party. The extension has no analytics, telemetry, or external dependencies. Profile pictures on the dashboard may be loaded by your self-hosted server from unavatar.io when you open the dashboard; that request is made by the server, not by the extension.

## Contact

For questions, contact info@jwsoat.com.
