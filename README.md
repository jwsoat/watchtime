# Watchtime Tracker

Personal watch time logger for **Twitch**, **YouTube**, **X (Twitter)**,
**Facebook**, **Instagram**, **Plex**, and any other streaming site you opt
into. A browser extension sends heartbeats
to a self-hosted API, which stores them in SQLite and serves a multi-platform
dashboard. Plex is tracked server-side by polling a Plex Media Server, so it
captures playback on every device, not just the browser. Android app usage is
tracked by the native APK in [`android/`](android/README.md) (Tasker is the
legacy alternative).

Live at **stats.jwsoat.co.nz**.

## How it works

The extension runs a heartbeat timer on twitch.tv, youtube.com, x.com,
facebook.com, instagram.com, tiktok.com, and any extra streaming site you add
(see **Other streaming** below). Every tick (~10s), if a video is playing,
it records:

- channel name
- timestamp (Unix seconds UTC)
- category / stream title
- video ID and playlist ID (YouTube)
- tab visibility
- user activity state (active, passive, audio-only)

Heartbeats buffer in `chrome.storage.local` and flush to the API about every 30 seconds.
If the API is unreachable, they accumulate locally (up to 5000) and flush on
next success.

Watch time is one interval per distinct 10-second bucket. A second tab, the embed player, or a duplicate flush in that same bucket does not add time. The headline total is wall-clock coverage; each channel still keeps its own time. "Today" starts at midnight in `TZ`.

## Dashboard

Four views behind an API key gate:

| Path | Description |
|------|-------------|
| `/` | **Merged** — combined Twitch + YouTube rankings, daily chart, quick stats |
| `/twitch` | Twitch-only — channels, categories, daily chart |
| `/youtube` | YouTube-only — channels, videos, daily chart |
| `/x` `/facebook` `/instagram` `/tiktok` `/plex` `/mobile-android` | Per-source — top accounts, top videos, daily chart |
| `/other` | **Other streaming** — one page for every opted-in site: per-site totals, top titles and creators on each site |
| `/tv` | Ambient scoreboard with rotating panels (point a spare display here) |
| `/settings` | Accounts, creator links, other-streaming sites, avatars, data management, Google Drive backup |

**Merged view** ranks creators across **all** platforms in two columns (odd
ranks left, even right, up to 40 total). Platform badges (TW/YT/X/FB/IG/TT/PLEX/DROID/OTH)
indicate source. Channels linked as the same creator (see **Creator links** in
Settings) roll up into a single combined row — e.g. watching the same creator on
YouTube and Plex counts as one.

**Account picker** lets you filter by linked Twitch + YouTube account pairs.
Configure these in Settings.

## Setup

### 1. Backend

```bash
cp .env.example .env
echo "API_KEY=$(openssl rand -hex 32)" > .env

docker compose up -d --build
```

Test:
```bash
curl http://localhost:8765/health
# {"ok":true,"interval":10}
```

Put behind a reverse proxy for HTTPS:
```caddyfile
stats.jwsoat.co.nz {
    reverse_proxy localhost:8765
}
```

### 2. Extension

1. Open `chrome://extensions`, enable Developer Mode
2. Click "Load unpacked", select the `extension/` directory
3. Click Details > Extension options
4. Set API URL and API key, click Save
5. If the API is behind Cloudflare Access, also paste the Service Token
   **Client ID** and **Client Secret**. Leave those fields empty otherwise.

Open twitch.tv or youtube.com, watch something, verify:
```bash
curl -H "X-API-Key: $API_KEY" https://stats.jwsoat.co.nz/stats/today
```

#### Other streaming

Sites such as nebula.tv and trilogyplus.com are not built in, and the
extension does not ask for access to every website. Watch time on the sites
you add is stored as one platform, `other`, and shown on `/other`.

1. Click the extension's toolbar icon to open its options.
2. Under **Other streaming**, type a domain (`nebula.tv`) and click **Add**.
3. Accept Chrome's permission prompt. That grants the extension access to
   that domain only (and its subdomains), not the rest of the web.
4. Watch a video on the site. The extension counts an unmuted, on-screen
   HTML5 `<video>` (including one inside an open shadow root or a same-site
   iframe) and ignores muted, tiny, or very short previews and ads.
5. The domain, the video title, and a creator name (from the page's JSON-LD
   author, `author` meta, or `og:title` / document title) show up on `/other`
   and in the merged rankings.

The same list is on the dashboard under **Settings → Other streaming**.
Adding a domain there saves it, but Chrome will only show the permission
prompt from the extension options — open them and click **Grant access**
next to the new site. Removing a site in either place drops the permission
the next time the extension syncs (about every 30 seconds, or when you open
the options page).

To merge a Nebula creator with their YouTube channel, use **Settings →
Creator links**, choose **Other streaming**, and enter the creator name the
dashboard shows (or the domain, when the page had no creator).

### 3. Android (native APK — preferred)

App usage is tracked as the `mobile-android` platform, where `channel` is the
foreground **app name** (dashboards therefore rank apps, not creators), unless
the phone read a media notification — then `channel` is that creator, and a
configured YouTube API key resolves it to the channel's @handle. Link either
value to a creator under **Settings → Creator links → Android**. The native
agent in [`android/`](android/README.md) runs its own foreground service,
detects the foreground app via UsageStats and POSTs the same heartbeat the
extension sends — no Tasker needed.

1. Install `android/app/build/outputs/apk/release/app-release.apk` (or build it:
   see [`android/README.md`](android/README.md)). Google Play publishing — the
   release bundle, store listing, and privacy policy — is in
   [`docs/play-store/listing.md`](docs/play-store/listing.md).
2. Open **Watchtime Agent**, set the API key, tap **Test beat** — expect HTTP 200.
   If the API is behind Cloudflare Access, also fill in the Service Token
   Client ID and Client Secret.
3. Grant **Usage access** (Settings → Special app access) and exempt the app from
   battery optimisation.
4. Tick the apps to track, flip **Run in background** on, then verify:
```bash
curl -H "X-API-Key: *** https://stats.jwsoat.co.nz/stats/media/mobile-android/today
```

Devices can also be provisioned headlessly — see "Provisioning from adb" in
[`android/README.md`](android/README.md).

Battery: the watcher only POSTs while a tracked app is on screen and sends a
final `passive` beat when the session ends (app switch or screen off).

#### 3b. Android (Tasker — legacy alternative)

The older automation still works and is documented in
[`tasker/README.md`](tasker/README.md): Tasker
(http://tasker.joaoapps.com) provides the foreground-app trigger and the HTTP
client; no APK build needed.

1. Install Tasker and grant it **Usage Stats** access (Tasker prompts for it
   when you add an Application context).
2. Import the profiles from [`tasker/watchtime-mobile-android.prj.xml`](tasker/watchtime-mobile-android.prj.xml)
   (Tasker → long-press the project list → **Import**), or build them by hand
   as described in [`tasker/README.md`](tasker/README.md).
3. In the imported `WT Setup` task, set `%WT_URL` to your API URL and `%WT_KEY`
   to the API key, then run `WT Setup` once (it mints `%WT_CLIENT`).
4. Enable the profiles and open a tracked app.

Notes: add every app you want tracked to the profile's Application context
(the XML ships with TikTok and Twitch pre-selected). Battery: the loop only
runs while a tracked app is foreground, so Doze is not engaged. If you also
use the same service in the desktop browser, both count — same as Plex.

## API endpoints

All `/stats/*`, `/heartbeat*`, and `/settings/*` require `X-API-Key`, or a
valid Cloudflare Access JWT when `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD`
are set. `GET /auth/status` reports which method authenticated the request.

### Ingestion

| Method | Path | Notes |
|--------|------|-------|
| POST | `/heartbeat` | Single Twitch heartbeat |
| POST | `/heartbeats` | Batched Twitch heartbeats |
| POST | `/youtube/heartbeats` | Batched YouTube heartbeats |
| POST | `/media/heartbeats` | Batched heartbeats for x / facebook / instagram / tiktok / plex / mobile-android / other (each carries its own `platform`; `other` also sends `site`) |

### Twitch stats

| Method | Path | Notes |
|--------|------|-------|
| GET | `/stats/today` | Per-channel seconds since midnight |
| GET | `/stats/week` | Last 7 days |
| GET | `/stats/month` | Last 30 days |
| GET | `/stats/all` | All time |
| GET | `/stats/daily?days=30` | Total seconds per day |
| GET | `/stats/now` | Currently watching |
| GET | `/stats/top_channel?window=today` | Top channel + seconds |
| GET | `/stats/total?window=today` | Total seconds |
| GET | `/stats/channel?channel=xqc` | Single channel breakdown |
| GET | `/stats/categories` | Category rankings |
| GET | `/stats/recent` | Recently watched channels |
| GET | `/stats/users` | Known Twitch users |
| GET | `/stats/channels` | All tracked channels (both platforms) |

### YouTube stats

| Method | Path | Notes |
|--------|------|-------|
| GET | `/stats/youtube/today` | Per-channel seconds since midnight |
| GET | `/stats/youtube/week` | Last 7 days |
| GET | `/stats/youtube/month` | Last 30 days |
| GET | `/stats/youtube/all` | All time |
| GET | `/stats/youtube/daily?days=30` | Seconds per day |
| GET | `/stats/youtube/now` | Currently watching |
| GET | `/stats/youtube/videos` | Video rankings |
| GET | `/stats/youtube/playlists` | Playlist stats |
| GET | `/stats/youtube/users` | Known YouTube users |

### Other sources (X, Facebook, Instagram, TikTok, Plex, Android)

`{platform}` is one of `x`, `facebook`, `instagram`, `tiktok`, `plex`,
`mobile-android` (Android app usage; `channel` = app name, `media_user` always
null — see **Android (Tasker)** under Setup), or `other` (opt-in streaming
sites; `channel` = creator name or the domain, `site` = domain).

| Method | Path | Notes |
|--------|------|-------|
| GET | `/stats/media/{platform}/today` | Per-account seconds since midnight |
| GET | `/stats/media/{platform}/week` | Last 7 days |
| GET | `/stats/media/{platform}/month` | Last 30 days |
| GET | `/stats/media/{platform}/all` | All time |
| GET | `/stats/media/{platform}/daily?days=30` | Seconds per day |
| GET | `/stats/media/{platform}/videos` | Video/post rankings |
| GET | `/stats/media/{platform}/now` | Currently watching |
| GET | `/stats/media/{platform}/users` | Known accounts |
| GET | `/stats/media/other/sites?window=today` | Per-site totals, with top creators and titles on each site |

Add `?include_passive=false` to exclude idle time. Add `?user=<handle>` to
filter by account. Add `?platform=twitch|youtube` on shared endpoints.

> **Note on attribution:** X, Facebook and Instagram are tracked by scraping the
> page DOM, which these sites obfuscate and change frequently. Playback *time* is
> reliable; the detected account/title is best-effort and may occasionally be
> missing. Expect to refresh the content-script selectors over time.

### Merged (cross-platform)

| Method | Path | Notes |
|--------|------|-------|
| GET | `/stats/merged/channels?window=today` | Per-creator watch time rolled up across every platform; linked creators collapse into one row |
| GET | `/stats/merged/daily?days=30` | Combined watch time per day across every platform |

`?user=<label>` filters Twitch + YouTube by a user-account label (media
platforms have no viewer-account linking and are always included).

### Settings

| Method | Path | Notes |
|--------|------|-------|
| GET | `/settings/creator-links` | List creator groups + their per-platform channels |
| POST | `/settings/creator-links` | Add a channel to a creator group (by label) |
| DELETE | `/settings/creator-links/alias/{id}` | Remove one channel from a creator |
| DELETE | `/settings/creator-links/group/{id}` | Remove a whole creator group |
| GET | `/settings/channel-links` | (Legacy) Twitch-YouTube channel pairs; migrated into creator links |
| POST | `/settings/channel-links` | (Legacy) Add Twitch-YouTube pair |
| DELETE | `/settings/channel-links/{id}` | (Legacy) Remove pair |
| GET | `/settings/user-accounts` | List account pairs |
| POST | `/settings/user-accounts` | Add account |
| DELETE | `/settings/user-accounts/{id}` | Remove account |
| POST | `/settings/user-accounts/auto-link` | Auto-detect pairs from extension |
| GET | `/settings/other-sites` | Opt-in domains for Other streaming |
| POST | `/settings/other-sites` | Add a domain (`{"domain":"nebula.tv"}`; a pasted URL is normalized) |
| DELETE | `/settings/other-sites/{domain}` | Remove a domain |

### Avatars

| Method | Path | Notes |
|--------|------|-------|
| GET | `/avatars/{platform}/{channel}` | Fetch avatar (custom > cache > unavatar.io) |
| POST | `/avatars/{platform}/{channel}` | Upload custom avatar |
| DELETE | `/avatars/{platform}/{channel}` | Delete custom avatar |
| GET | `/avatars/custom` | List custom avatars |

### Data management

| Method | Path | Notes |
|--------|------|-------|
| GET | `/settings/export` | Full JSON export of all tables |
| GET | `/settings/backup` | Download raw SQLite file |
| POST | `/settings/import?mode=merge` | Import JSON (merge or replace) |

### Google Drive backup

| Method | Path | Notes |
|--------|------|-------|
| GET | `/settings/gdrive/status` | Connection status + backup list |
| GET | `/settings/gdrive/connect` | Start OAuth flow |
| POST | `/settings/gdrive/backup` | Upload backup + rotate (keeps 3) |
| DELETE | `/settings/gdrive/disconnect` | Remove stored token |

Requires `GDRIVE_CLIENT_ID` and `GDRIVE_CLIENT_SECRET` env vars. Add
`https://stats.jwsoat.co.nz/settings/gdrive/callback` as an authorized
redirect URI in Google Cloud Console.

## Backups

Three options:

1. **Local download** — Settings > Data Management > Download DB backup
2. **JSON export** — Settings > Data Management > Export JSON (importable)
3. **Google Drive** — Settings > Google Drive backup > connects via OAuth,
   keeps 3 rotating backups in a "Watchtime Backups" folder

The raw database is at `api/data/watchtime.db`. For cron-based backups:
```bash
docker exec twitch-watch-api sh -c \
  "sqlite3 /data/watchtime.db .dump" > backup-$(date +%F).sql
```

## Environment variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `API_KEY` | Yes | — | Auth key for all protected endpoints |
| `CF_ACCESS_TEAM_DOMAIN` | No | — | Cloudflare Access team domain, e.g. `https://jwsoat.cloudflareaccess.com` or `jwsoat.cloudflareaccess.com`. Set together with `CF_ACCESS_AUD` to verify Access JWTs |
| `CF_ACCESS_AUD` | No | — | Access application Audience (AUD) tag. Read from the environment on every request. Recreating the Access app issues a new tag |
| `DB_PATH` | No | `/data/watchtime.db` | SQLite database path |
| `HEARTBEAT_INTERVAL_SECONDS` | No | `10` | Length of one watch-time bucket. Clients send about one packet per bucket; overlapping packets in the same bucket count once |
| `HEARTBEAT_RAW_RETENTION_DAYS` | No | `0` | Days of raw heartbeats to keep. `0` disables pruning. Older rows are rolled into daily summaries first, so channel, daily, and all-time totals stay accurate. Video and playlist rankings only cover the raw rows still kept |
| `GDRIVE_CLIENT_ID` | No | — | Google OAuth client ID (for Drive backup) |
| `GDRIVE_CLIENT_SECRET` | No | — | Google OAuth client secret |
| `PLEX_BASE_URL` | No | — | Plex Media Server URL, e.g. `http://192.168.1.10:32400` (enables Plex poller) |
| `PLEX_TOKEN` | No | — | Plex auth token ([how to find it](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/)) |
| `PLEX_CHANNEL_FROM_STUDIO` | No | `false` | Use the Plex item's `studio` field as the channel/author (falls back to show title when empty) |
| `TZ` | No | `UTC` | Timezone for "today" and daily buckets. The API image installs tzdata so this is applied (`Pacific/Auckland` in docker-compose). A slim image without tzdata ignores `TZ` and stays on UTC |

### Cloudflare Access

Set `CF_ACCESS_TEAM_DOMAIN` and `CF_ACCESS_AUD` to put the dashboard and API
behind Cloudflare Access without a second login:

1. Create a self-hosted Access application for `stats.jwsoat.co.nz`.
2. Add an Allow policy for the people who should open the dashboard
   (interactive login).
3. Create a Service Token and add a Service Auth policy so the Chrome
   extension and Android app can send `CF-Access-Client-Id` and
   `CF-Access-Client-Secret`.
4. Copy the Application Audience (AUD) tag into `CF_ACCESS_AUD`. The AUD
   changes if the Access application is deleted and recreated.
5. Restart the API. After a browser login, Cloudflare forwards
   `Cf-Access-Jwt-Assertion` (and the `CF_Authorization` cookie). The
   dashboard calls `/auth/status` and skips the API-key modal.

`X-API-Key` still works for Home Assistant, curl, and LAN access that does
not go through Access. Leave both Cloudflare variables unset to keep the
previous API-key-only behaviour.

The origin verifies the JWT signature against
`https://<team-domain>/cdn-cgi/access/certs`, plus `iss`, `aud`, and `exp`.
Service Token JWTs carry `common_name` instead of `email`; verification does
not require an email claim.

### Plex tracking

Set `PLEX_BASE_URL` and `PLEX_TOKEN` to enable the server-side Plex poller. On
startup the API polls `{PLEX_BASE_URL}/status/sessions` every
`HEARTBEAT_INTERVAL_SECONDS` and records one heartbeat per actively-playing
video session (movies, episodes, clips — music is skipped). This captures
playback from any Plex client (TV, phone, native apps), not just the browser.

By default the **channel/author** is the Plex series/show title (or the movie
title for movies). If you archive a creator's videos in Plex and want them to
line up with that creator's Twitch/YouTube channel, either name the Plex *show*
with their handle, or set `PLEX_CHANNEL_FROM_STUDIO=true` and put the handle in
each item's **Studio** field. Either way, matching across platforms is explicit:
link the channels under one creator in **Settings → Creator links**.
