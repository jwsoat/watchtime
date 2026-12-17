# Google Play listing — Watchtime Agent

Publisher: **Jwsoat Limited**
Package: `nz.jwsoat.watchtime`
Version: `versionName` 1.0, `versionCode` 1
Contact email: info@jwsoat.com
Privacy policy URL: https://jwsoat.com/watchtime-privacy/

Publish `PRIVACY.md` at that URL before you submit. Play fetches it during review.

## Release path

Create the app in the Jwsoat Limited Play Console account. Enroll in Play App Signing when Console asks (new apps use it). The file you upload is signed with the upload key from `android/scripts/generate-upload-keystore.sh`, not with a key you paste into Console.

1. Build `android/app/build/outputs/bundle/release/app-release.aab` (`./gradlew bundleRelease` in `android/`).
2. Create an **internal testing** release and upload that AAB.
3. Add the Google accounts that should install it, open the opt-in link, and confirm the setup screen, a test heartbeat, and a tracked app.
4. Promote that release to **production** (or start a production release with the same AAB).

Jwsoat Limited can ship that internal test and then production. Complete the store listing, Data safety, content rating, and the foreground-service declaration before production review.

## Store listing text

### App name (15 / 30)

```
Watchtime Agent
```

### Short description (70 / 80)

```
Records which apps you watch and sends that watch time to your server.
```

### Full description (1968 / 4000)

```
Watchtime Agent records how long a chosen app stays in the foreground and sends that watch time to a server you control.

Jwsoat Limited publishes this app. It is the phone companion to a Watchtime dashboard. You pick the apps that should count, such as YouTube, Twitch, TikTok, or Netflix. While one of those apps is on screen, Watchtime Agent sends a short heartbeat about every 10 seconds. When you leave the app or turn the screen off, it sends one last heartbeat so the session stops at the right time.

The dashboard can rank those apps. If you also allow notification access, a heartbeat can include the title and the creator line from that app's media notification (for example the video title and channel on a YouTube notification).

Your server
The server URL is yours. The field is filled in with https://stats.jwsoat.co.nz, which Jwsoat Limited operates, and you can replace it with your own Watchtime API. The API key you type is sent only to that URL, as the request key. The app has no ads and no analytics SDK.

What the app accesses
• Usage access is required. The app reads which app is in the foreground so it can time the ones you tick. It explains this before it opens Settings. Tracking stays off if you refuse. The list of your other apps is used only to draw the picker and is not uploaded.
• Notifications. An ongoing notification shows what is being timed and keeps the watcher running. You can turn the watcher off with "Run in background".
• Notification access is optional. It lets the app read the title and creator line of a media notification for an app you are tracking. Other notifications are not saved or uploaded. Without it, heartbeats carry the app name and no title.
• Battery. The app asks Android not to freeze the watcher, because otherwise time on screen is missed. Android shows its own confirmation.

Privacy
The privacy policy is at https://jwsoat.com/watchtime-privacy/.
Questions and deletion requests: info@jwsoat.com.
```

### Category

**Tools.** Productivity is the reasonable second choice. The app is a personal timer for other apps, not a game, social network, or video player.

### Contact details to enter in Console

| Field | Value |
|---|---|
| Developer name | Jwsoat Limited |
| Email | info@jwsoat.com |
| Privacy policy | https://jwsoat.com/watchtime-privacy/ |

## Graphics in this folder

| Asset | File | Spec |
|---|---|---|
| App icon | [icon-512.png](icon-512.png) | 512×512, 32-bit PNG |
| Feature graphic | [feature-graphic-1024x500.png](feature-graphic-1024x500.png) | 1024×500 PNG |

Phone screenshots are not in this folder. This environment has no KVM (`/dev/kvm` is absent and the CPU does not advertise vmx or svm), so the Android emulator cannot boot and no real screenshot was taken. Do not upload a mock. Capture at least two phone screenshots from a device or an emulator (9:16, short side at least 1080) and add them before production:

1. The setup screen (server URL, API key, permission buttons).
2. The same screen scrolled to **Tracked apps**, or the screen after a successful **Test beat**, with the status line visible.

## Permissions and Play declarations

These are the permissions and special components in the release manifest.

| Permission or component | Used for | Play declaration |
|---|---|---|
| `INTERNET`, `ACCESS_NETWORK_STATE` | POST heartbeats to the server URL | None |
| `PACKAGE_USAGE_STATS` | Which app is in the foreground | No separate Permissions Declaration Form in current Play Help (that form covers SMS, call log, broad package visibility, and similar). Usage access is still reviewed under the User Data policy. The app shows an in-app explanation with Continue / Not now before it opens Settings. Say the same thing in the listing, which the full description above does. If Console shows a declaration after you upload the AAB, complete it with that text |
| `FOREGROUND_SERVICE` and `FOREGROUND_SERVICE_SPECIAL_USE` | Ongoing watcher. Manifest subtype: `watchtime usage-stats heartbeat uplink` | **Yes.** App content → Foreground service permissions. Declare type **Special use**. Paste the text in the next section. Console asks for a video of the feature. Record one: open the app, grant usage access, tick an app, turn on **Run in background**, show the ongoing notification while that app is open |
| `POST_NOTIFICATIONS` | The ongoing notification | None beyond the runtime prompt |
| `RECEIVE_BOOT_COMPLETED` | Restart the watcher after reboot or update, only if the user left it on | None |
| `REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` | Ask the system not to freeze the watcher | No form. If review asks, the core feature is a continuous timer. Doze freezing the process drops watch time. The user confirms in the system dialog. The watcher can still be started if they decline, until the OEM stops it |
| Notification listener (`MediaListener`, permission `BIND_NOTIFICATION_LISTENER_SERVICE`) | Optional title and creator line from a media notification | No dedicated form in current Play Help. It is sensitive. The app explains it before opening Settings, and the feature works without it. If Console shows a declaration after upload, complete it with the notification paragraph from the full description |
| `<queries>` for `MAIN` / `LAUNCHER` | List launchable apps in the picker | None. `QUERY_ALL_PACKAGES` is **not** in the manifest. Do not add it back; this picker is not a permitted use of that permission |

Not in the manifest, so no declaration: exact alarm (`SCHEDULE_EXACT_ALARM`), wake lock, location, accessibility, SMS, call log, photos, microphone, advertising ID. The 15-minute restart uses `setInexactRepeating`, not an exact alarm.

### Foreground service declaration (paste)

- **Type:** Special use (`FOREGROUND_SERVICE_TYPE_SPECIAL_USE`).
- **What the user does:** Turns on **Run in background** after granting usage access. A notification stays visible while the watcher runs.
- **Why this type:** The service polls usage stats every few seconds and posts a heartbeat about every 10 seconds while a selected app is on screen. `dataSync` is the wrong type (it is for deferrable sync, and it is time-capped). `mediaPlayback` is for this app's own playback, and this app plays nothing.
- **If the system defers the start:** Watch time is not recorded until the service is running.
- **If the system stops it:** The closing heartbeat can be missed and the session is short until the watcher starts again (the user opens the app, the device reboots, or the inexact 15-minute self-check runs).
- **Video:** a screen recording of the steps above, uploaded where Console asks for the link.

## Data safety form

Answers match the Android app and `PRIVACY.md`. "Collected" means sent off the phone. The configured server storing a heartbeat is collection. It is "shared" only when that server passes it to another company.

Answer **Yes**, the app collects user data.

| Question | Answer |
|---|---|
| Encrypted in transit | **No.** The prefilled URL is `https://stats.jwsoat.co.nz`, but the app allows an `http://` URL for a server on a LAN. Not every transmission is encrypted |
| Users can request deletion | **Yes.** They email info@jwsoat.com with the client id shown in the app. Jwsoat Limited deletes heartbeats it holds on servers it operates. Say that in the form's deletion URL/details, and point at https://jwsoat.com/watchtime-privacy/. Clearing app storage deletes the on-device copy. Data on a server the user hosts is deleted by them |
| Independent security review | No |
| Families / Designed for children | No |

Data types to declare. Purpose for each is **App functionality** only. Not analytics, advertising, fraud prevention, personalization, or developer communications.

| Data type | Collected | Shared | Optional? | What it actually is |
|---|---|---|---|---|
| Personal info → Name | Yes | No | Optional | The "Watching as" text, only if the user types one. Sent as `media_user` |
| App activity → App interactions | Yes | See below | Optional | Foreground app display name (or the media notification's creator line), media title, `active`/`passive`, on-screen flag, timestamp. Sent only after the user enables tracking and grants usage access |
| Device or other IDs | Yes | No | Optional | `android-` plus 10 random hex characters, minted on the device. Not the advertising ID and not the Android SSAID. Sent with each heartbeat |

**Sharing:** No, unless the server at the URL you ship (the default `https://stats.jwsoat.co.nz`) has a YouTube Data API key saved. If it does, that server sends a creator name from a media notification to Google (`youtube/v3/search` and `youtube/v3/channels`) to store a channel handle. App labels such as YouTube, Netflix, and TikTok are not looked up. The phone never calls Google.

- If that server **has** a YouTube API key: mark **App interactions** as shared with a third party (Google), purpose App functionality, and say the sentence above in the additional-details box.
- If that server **does not** have a key: mark shared **No** for every type. Do not declare sharing that does not happen.

Do **not** declare these. The app does not send them:

- Location, financial info, health, messages, photos, videos, audio, files, calendar, contacts, web browsing history, crash logs, diagnostics, advertising ID
- Installed-apps inventory. Package names stay on the phone except as the set the user ticked, and the heartbeat sends the app's display name, not the package name
- Notification text other than the media notification title and creator line of the foreground ticked app

The API key is the user's credential for their server. It is stored on the device and sent only as `X-API-Key` to that URL. Do not list it as a collected data type.

## Content rating questionnaire

Recommended clicks for the IARC form Play embeds. The app has no depicted violence, sex, profanity, substances, gambling, horror, or user-to-user interaction. It does not show a web browser, sell digital goods, or share the user's location with other users.

| Topic | Answer |
|---|---|
| Violence, blood, weapons | None |
| Sexuality, nudity | None |
| Language, crude humor | None. The app does not contain profanity. A media title read from another app is data, not app content |
| Controlled substances | None |
| Gambling, simulated or real | None |
| Users interact or share content with other users | No |
| Share physical location with other users | No |
| Digital purchases | No |
| Unrestricted web access (browser or search) | No |
| Ads | No. Also answer the separate Ads declaration **No, my app does not contain ads** |

Expected bands if those answers are accepted: ESRB Everyone, PEGI 3, USK 0, IARC 3+, ClassInd L. If a question is worded as "does any user data leave the device", that is the Data safety form, not this questionnaire. Do not flip a content-rating control to Yes to describe the heartbeat.

Target audience: **18 and over**. Not designed for children. It is a personal tool, and it can report time in any app the user ticks, including apps with mature content.

Other App content questions: not a news app, not a government app, no financial features, no health features. Advertising ID declaration: **the app does not use an advertising ID**.

## App access for review

The setup screen opens without an account. A test heartbeat and background tracking need the server and an API key. Under **App access**, provide instructions and a key that works against the URL you tell the reviewer to use:

1. Open Watchtime Agent.
2. Set the server URL (or leave `https://stats.jwsoat.co.nz`).
3. Paste the API key: *(put a review key here in Console, not in this file)*.
4. Tap **Test beat** and expect a success toast.
5. Tap **Usage access**, continue, and allow Watchtime Agent.
6. Tick one app, turn on **Run in background**, open that app, and show the notification.

Notification access and the battery exemption are optional for that check.

## What you still do by hand

- Run `android/scripts/generate-upload-keystore.sh` once, on a machine you control. Store the keystore and `keystore.properties` offline. Losing the upload key blocks updates.
- Put the four `WATCHTIME_*` values in GitHub Actions secrets only if you want workflow_dispatch to sign with that upload key. A pull-request build without secrets is signed with a throwaway key and must not be uploaded to Play.
- Publish `PRIVACY.md` at https://jwsoat.com/watchtime-privacy/.
- In Play Console, as Jwsoat Limited: create the app, enter the listing text, upload the icon and feature graphic, add real phone screenshots, set the contact email and privacy URL.
- Complete Data safety (including the YouTube-key sharing choice above), the content rating, ads (no), target audience (18+), advertising ID (not used), and the foreground-service declaration with a video.
- Enter App access instructions and a working API key.
- Upload the AAB to internal testing, install it, then promote it to production.
