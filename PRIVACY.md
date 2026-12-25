# Privacy Policy — Watchtime

**Publisher:** Jwsoat Limited
**Last updated: December 17, 2026**

This policy covers the Watchtime browser extension and the Watchtime Agent Android app (`nz.jwsoat.watchtime`). Jwsoat Limited publishes the Android app. The public copy of this policy is [https://jwsoat.com/watchtime-privacy/](https://jwsoat.com/watchtime-privacy/).

## What the extension does

Watchtime Logger tracks what you watch on **Twitch**, **YouTube**, **X (Twitter)**, **Facebook**, **Instagram**, and **TikTok**, plus any extra streaming site you choose to add, then sends that data to the API URL you enter in the extension. The extension has no other network endpoint. It does not send analytics.

Plex playback is recorded by a server-side poller, not by the extension. Android app usage is recorded by Watchtime Agent, described below. Both send heartbeats only to an API you configure. The Android app's URL field starts at `https://stats.jwsoat.co.nz`.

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

Extension heartbeats are sent only to the **API URL you provide** in the extension's settings. If that URL is a server you host, Jwsoat Limited does not receive the heartbeats. If you point the extension at `https://stats.jwsoat.co.nz`, that server receives them. Jwsoat Limited operates that server.

## Local storage

The extension stores the following in `chrome.storage.local` on your device:

- Your configured API URL and API key
- Optional Cloudflare Access Service Token Client ID and Client Secret, used only as request headers to the API URL you configured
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

## Watchtime Agent (Android)

Watchtime Agent is the Android app in this project, package `nz.jwsoat.watchtime`, published by Jwsoat Limited. While you turn on **Run in background** and a ticked app is in the foreground with media playing, it posts a heartbeat about every 10 seconds to the server URL on the setup screen. One last heartbeat is sent when that session ends. Nothing is posted for apps you did not tick.

The URL field is filled in with `https://stats.jwsoat.co.nz` until you change it. That host is operated by Jwsoat Limited. Heartbeats go only to the URL you leave in the field, as `POST {URL}/media/heartbeats`, with the API key you typed sent as the `X-API-Key` header. If you also enter a Cloudflare Access Service Token, the app sends `CF-Access-Client-Id` and `CF-Access-Client-Secret` on that same request. The app does not contact any other host. It includes no advertising SDK, analytics SDK, or crash reporter, and it does not read the advertising ID.

Each heartbeat can contain:

| Field | What it is |
|---|---|
| Time | Unix timestamp |
| Platform | Always `mobile-android` |
| App or creator | The foreground app's display name. If you have granted notification access and that app is showing a media notification, the notification's text line (often the channel or artist) is sent instead |
| Title | The media notification's title, or empty when notification access is off or there is no media notification |
| Video id | Always empty. The app cannot read a video id |
| State | `active` during the session, `passive` on the beat that closes it |
| On screen | Whether that beat is for a session still on screen |
| Client id | `android-` plus 10 random hex characters, created once on this install and shown in the app |
| Watching as | The account name you type, or empty if you leave the field blank |

The app name is the label from Android (for example "YouTube"), not the package name. Package names of apps you did not tick are not uploaded. The full list of launchable apps is read only to draw the picker and is not uploaded.

Notification access is optional. The listener is told about notifications so it can recognise a media notification. It keeps the title and text line in memory for the latest media notification of a package, and only the foreground ticked app's title and text are placed in a heartbeat. Other notifications are not written to storage and are not uploaded. Until you grant notification access, heartbeats carry the app name and no title, and foreground time is counted without a media-notification check.

If the server you send to has a YouTube Data API key configured, that server may send a creator name from a media notification to Google (`youtube/v3/search` and `youtube/v3/channels`) to store a matching channel handle. Names that are just an app label (YouTube, Netflix, TikTok, and the other labels the server treats as apps) are not looked up. The phone does not call Google. Whether `stats.jwsoat.co.nz` does this depends on that server's saved key.

The app allows `http://` URLs so a server on your LAN works. The prefilled URL is `https://`. Traffic is encrypted only when the URL you set is `https://`.

### Stored on the phone

In the app's private preferences:

- Server URL and API key
- Optional Cloudflare Access Service Token Client ID and Client Secret
- Client id
- Whether background tracking is on
- Package names you ticked
- The "Watching as" name
- The last status line, the last heartbeat time, and how many heartbeats were delivered
- A queue of heartbeats that could not be delivered yet, capped at 2,000

Clearing the app's storage, or uninstalling it, deletes that data on the device. The app has no account and no button that deletes rows already stored on the server. Email info@jwsoat.com with the client id shown in the app to ask Jwsoat Limited to delete heartbeats stored on a server it operates, including `https://stats.jwsoat.co.nz`. Jwsoat Limited cannot delete rows on a server you host yourself; delete those on that server.

### Android permissions

| Permission | Why |
|---|---|
| Internet, network state | Send heartbeats to the server URL |
| Usage access | Read which app is in the foreground. The app explains this and asks you to continue before it opens the system page. Tracking does not start if you refuse |
| Notifications | Show the ongoing "tracking" notification that keeps the watcher alive |
| Foreground service (`specialUse`) | Keep the watcher running with that notification |
| Run at startup | Start the watcher again after a reboot or an update, only if you had left it on |
| Ignore battery optimisations | Ask Android not to freeze the watcher. The system shows its own confirmation |
| Notification access | Optional, as described above. The app explains this before it opens the system page |

The app does not request location, camera, microphone, contacts, SMS, phone, photos, accessibility, or a list of every installed package.

## Data sharing

The extension and the Android app have no advertising or analytics SDK. They do not sell data.

Heartbeats are stored on the server you configured. Jwsoat Limited receives them when that server is one it operates, including the prefilled Android URL `https://stats.jwsoat.co.nz`. A server you host yourself is not received by Jwsoat Limited.

Two further requests can happen on a server, not in the extension or the Android app:

- When you open the dashboard, the server may load a profile picture from unavatar.io.
- When a YouTube Data API key is configured on the server, a creator name from an Android media notification may be sent to Google to resolve a channel handle, as described above.

## Contact

Jwsoat Limited
info@jwsoat.com
