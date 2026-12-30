"""
Twitch Watch Time API
Heartbeat-based watch time tracker. The browser extension POSTs heartbeats
every N seconds while a Twitch video is playing. Each distinct N-second
bucket credits one interval. Per-channel figures dedupe inside that channel;
ungrouped totals are the wall-clock union, so a second tab, the embed player,
or a retried flush does not stack. "Today" is midnight in the TZ environment
variable, not UTC.
"""
import hmac
import io
import json
import os
import pathlib
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException, Depends, Query, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import cf_access

API_KEY = os.environ["API_KEY"]
DB_PATH = os.environ.get("DB_PATH", "/data/watchtime.db")
HEARTBEAT_INTERVAL = int(os.environ.get("HEARTBEAT_INTERVAL_SECONDS", "10"))
# 0 keeps every raw heartbeat. A positive value is how many days of raw rows
# to keep; older rows are rolled into daily summaries before deletion so
# dashboard totals stay the same.
HEARTBEAT_RAW_RETENTION_DAYS = int(os.environ.get("HEARTBEAT_RAW_RETENTION_DAYS", "0"))
MAX_HEARTBEAT_BATCH = 5000
MAX_AVATAR_BYTES = 2 * 1024 * 1024
MAX_IMPORT_BYTES = 256 * 1024 * 1024
MAX_REQUEST_BYTES = 256 * 1024 * 1024
_HEARTBEAT_PATHS = {"/heartbeat", "/heartbeats", "/youtube/heartbeats", "/media/heartbeats"}
_MAX_HEARTBEAT_BODY = 8 * 1024 * 1024
SQLITE_TIMEOUT_S = 30
SQLITE_BUSY_MS = 30000

# Additional "generic" video sources stored in one table with a platform
# discriminator. X/Twitter, Facebook, Instagram and TikTok are tracked by the
# browser extension; Plex is tracked server-side by polling a Plex Media
# Server; mobile-android is the phone app (channel = foreground app name, or
# the media-notification creator when one is available). `other` is opt-in
# HTML5 playback on sites the owner adds (Nebula, Trilogy, …): one platform,
# with `channel` = creator (or the domain when no creator is on the page)
# and `site` = the domain.
MEDIA_PLATFORMS = {"x", "facebook", "instagram", "plex", "tiktok", "mobile-android", "other"}
_MEDIA_PLATFORM_PATTERN = "^(" + "|".join(sorted(MEDIA_PLATFORMS)) + ")$"
# Sentinel in CREATE sql. Bump this when a new platform joins a CHECK().
_PLATFORM_CHECK_SENTINEL = "'other'"
_MEDIA_PLATFORM_CHECK = (
    "CHECK(platform IN ('x','facebook','instagram','plex','tiktok','mobile-android','other'))"
)
_CREATOR_PLATFORM_CHECK = (
    "CHECK(platform IN ('twitch','youtube','x','facebook','instagram','plex',"
    "'tiktok','mobile-android','other'))"
)

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: https://unavatar.io; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    import plex_poller
    import home_assistant_poller
    plex_poller.start(DB_PATH, HEARTBEAT_INTERVAL)
    home_assistant_poller.start(DB_PATH, HEARTBEAT_INTERVAL)
    print("[watchtime] Plex poller thread running (idle until configured)")
    print("[watchtime] Home Assistant poller thread running (idle until configured)")
    stop = threading.Event()

    def _retention_loop():
        while not stop.is_set():
            try:
                prune_old_heartbeats()
            except Exception as err:  # noqa: BLE001 — keep the loop alive
                print(f"[watchtime] heartbeat retention failed: {err}")
            stop.wait(6 * 3600)

    threading.Thread(target=_retention_loop, name="heartbeat-retention", daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Twitch Watch Time API", version="0.1.0", lifespan=_lifespan)

# Allow extension origins. Manifest V3 extensions send Origin like
# chrome-extension://<id>. We allow all here because this is a single-user
# personal API behind an API key — origin isn't load-bearing for auth.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=[
        "X-API-Key",
        "Content-Type",
        "CF-Access-Client-Id",
        "CF-Access-Client-Secret",
        "Cf-Access-Jwt-Assertion",
    ],
)


@app.middleware("http")
async def _limit_body_and_set_csp(request: Request, call_next):
    raw_len = request.headers.get("content-length")
    if raw_len:
        try:
            size = int(raw_len)
        except ValueError:
            size = 0
        limit = _MAX_HEARTBEAT_BODY if request.url.path in _HEARTBEAT_PATHS else MAX_REQUEST_BYTES
        if size > limit:
            return JSONResponse({"detail": "request too large"}, status_code=413)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


STATIC_DIR = pathlib.Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

import hashlib

def _build_hash():
    h = hashlib.md5()
    for f in sorted(STATIC_DIR.glob("*.js")) + sorted(STATIC_DIR.glob("*.css")):
        h.update(f.read_bytes())
    return h.hexdigest()[:8]

ASSET_VERSION = _build_hash()


def _serve_html(path):
    text = path.read_text()
    text = text.replace(".js\"", f".js?v={ASSET_VERSION}\"")
    text = text.replace(".css\"", f".css?v={ASSET_VERSION}\"")
    return Response(content=text, media_type="text/html")


@app.get("/", include_in_schema=False)
def root():
    return _serve_html(STATIC_DIR / "index.html")


@app.get("/tv", include_in_schema=False)
def tv():
    return _serve_html(STATIC_DIR / "tv.html")


@app.get("/twitch", include_in_schema=False)
def twitch_page():
    return _serve_html(STATIC_DIR / "twitch.html")


@app.get("/youtube", include_in_schema=False)
def youtube_page():
    return _serve_html(STATIC_DIR / "youtube.html")


@app.get("/channels", include_in_schema=False)
def channels_page():
    return _serve_html(STATIC_DIR / "channels.html")


@app.get("/x", include_in_schema=False)
def x_page():
    return _serve_html(STATIC_DIR / "media.html")


@app.get("/facebook", include_in_schema=False)
def facebook_page():
    return _serve_html(STATIC_DIR / "media.html")


@app.get("/instagram", include_in_schema=False)
def instagram_page():
    return _serve_html(STATIC_DIR / "media.html")


@app.get("/plex", include_in_schema=False)
def plex_page():
    return _serve_html(STATIC_DIR / "media.html")


@app.get("/tiktok", include_in_schema=False)
def tiktok_page():
    return _serve_html(STATIC_DIR / "media.html")


@app.get("/mobile-android", include_in_schema=False)
def mobile_android_page():
    return _serve_html(STATIC_DIR / "media.html")


@app.get("/other", include_in_schema=False)
def other_page():
    return _serve_html(STATIC_DIR / "media.html")


@app.get("/settings", include_in_schema=False)
def settings_page():
    return _serve_html(STATIC_DIR / "settings.html")


# ---------- DB ----------

# All platforms that can participate in cross-platform creator linking.
# mobile-android channels are the app display name (usage) or the creator
# taken from the phone's media notification (resolved to a YouTube handle
# at ingest when a YouTube API key is configured).
ALL_PLATFORMS = (
    "twitch", "youtube", "x", "facebook", "instagram", "plex", "tiktok",
    "mobile-android", "other",
)
_CREATOR_PLATFORM_PATTERN = "^(" + "|".join(ALL_PLATFORMS) + ")$"


def _ensure_platform_checks(conn):
    """Rebuild media_heartbeats / creator_aliases when their CHECK(platform IN
    ...) constraint predates the newest platform. SQLite cannot ALTER a CHECK
    constraint, so the table is rebuilt (create *_new, INSERT SELECT, drop,
    rename, recreate indexes — old indexes drop with the table). Idempotent:
    reads the stored CREATE sql from sqlite_master and looks for the newest
    sentinel platform ('other' here). Uses positional row access so
    it works with either row_factory."""
    specs = [
        ("media_heartbeats", "CREATE TABLE media_heartbeats_new (\n"
         "                id           INTEGER PRIMARY KEY AUTOINCREMENT,\n"
         "                ts           INTEGER NOT NULL,\n"
         f"                platform     TEXT    NOT NULL {_MEDIA_PLATFORM_CHECK},\n"
         "                channel      TEXT    NOT NULL,\n"
         "                title        TEXT,\n"
         "                video_id     TEXT,\n"
         "                state        TEXT    NOT NULL CHECK(state IN ('active','passive')),\n"
         "                tab_visible  INTEGER NOT NULL CHECK(tab_visible IN (0,1)),\n"
         "                media_user   TEXT,\n"
         "                display_name TEXT,\n"
         "                client_id    TEXT    NOT NULL,\n"
         "                site         TEXT\n"
         "            )",
         ["CREATE INDEX IF NOT EXISTS idx_media_platform_ts ON media_heartbeats(platform, ts)",
          "CREATE INDEX IF NOT EXISTS idx_media_platform_channel_ts ON media_heartbeats(platform, channel, ts)",
          "CREATE INDEX IF NOT EXISTS idx_media_platform_site ON media_heartbeats(platform, site)"]),
        ("creator_aliases", "CREATE TABLE creator_aliases_new (\n"
         "                id       INTEGER PRIMARY KEY AUTOINCREMENT,\n"
         "                group_id INTEGER NOT NULL,\n"
         f"                platform TEXT NOT NULL {_CREATOR_PLATFORM_CHECK},\n"
         "                channel  TEXT NOT NULL,\n"
         "                UNIQUE(platform, channel)\n"
         "            )",
         ["CREATE INDEX IF NOT EXISTS idx_creator_aliases_group ON creator_aliases(group_id)"]),
    ]
    for table, create_sql, index_sqls in specs:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table,),
        ).fetchone()
        if not row or _PLATFORM_CHECK_SENTINEL in (row[0] or ""):
            continue
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        conn.execute(create_sql)
        conn.execute(
            f"INSERT INTO {table}_new ({', '.join(cols)}) "
            f"SELECT {', '.join(cols)} FROM {table}"
        )
        conn.execute(f"DROP TABLE {table}")
        conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
        for idx in index_sqls:
            conn.execute(idx)


def _ensure_site_column(conn):
    """media_heartbeats.site holds the domain for platform 'other'.

    The CHECK rebuild above includes the column. This covers a database whose
    platform CHECK already mentions 'other' but never gained the column."""
    if not _table_exists(conn, "media_heartbeats"):
        return
    cols = {row[1] for row in conn.execute("PRAGMA table_info(media_heartbeats)")}
    if "site" not in cols:
        conn.execute("ALTER TABLE media_heartbeats ADD COLUMN site TEXT")


def _table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _seed_once(conn, flag: str, count_sql: str, seed_fn):
    """Run seed_fn only on a database that has never been seeded and has no
    watch history. An existing install gets the flag and nothing else, so
    groups or mappings the user already deleted are not recreated."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    if conn.execute("SELECT 1 FROM app_meta WHERE key = ?", (flag,)).fetchone():
        return
    existing = conn.execute(count_sql).fetchone()[0]
    watched = 0
    for table in ("heartbeats", "youtube_heartbeats", "media_heartbeats", "user_accounts"):
        if _table_exists(conn, table):
            watched += conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    if existing or watched:
        conn.execute("INSERT INTO app_meta (key, value) VALUES (?, '1')", (flag,))
        return
    seed_fn(conn)
    conn.execute("INSERT INTO app_meta (key, value) VALUES (?, '1')", (flag,))


def migrate_db(conn):
    """Idempotent column additions and other schema migrations."""
    if _table_exists(conn, "heartbeats"):
        cols = {row[1] for row in conn.execute("PRAGMA table_info(heartbeats)")}
        if "twitch_user" not in cols:
            conn.execute("ALTER TABLE heartbeats ADD COLUMN twitch_user TEXT")
    if _table_exists(conn, "user_accounts"):
        acct_cols = {row[1] for row in conn.execute("PRAGMA table_info(user_accounts)")}
        if "twitch_user" in acct_cols:
            for col in ("x_user", "facebook_user", "instagram_user", "plex_user"):
                if col not in acct_cols:
                    conn.execute(f"ALTER TABLE user_accounts ADD COLUMN {col} TEXT")
            _migrate_account_handles_to_table(conn)
    if _table_exists(conn, "media_heartbeats"):
        media_cols = {row[1] for row in conn.execute("PRAGMA table_info(media_heartbeats)")}
        if media_cols and "display_name" not in media_cols:
            conn.execute("ALTER TABLE media_heartbeats ADD COLUMN display_name TEXT")
    if _table_exists(conn, "youtube_heartbeats"):
        yt_cols = {row[1] for row in conn.execute("PRAGMA table_info(youtube_heartbeats)")}
        if yt_cols and "is_shorts" not in yt_cols:
            conn.execute(
                "ALTER TABLE youtube_heartbeats ADD COLUMN is_shorts INTEGER NOT NULL DEFAULT 0"
            )
    # One-time seed of plex_config from legacy env vars when present.
    if _table_exists(conn, "plex_config"):
        cur = conn.execute("SELECT base_url, token FROM plex_config WHERE id = 1").fetchone()
        if cur and not cur[0] and not cur[1]:
            env_url = os.environ.get("PLEX_BASE_URL")
            env_token = os.environ.get("PLEX_TOKEN")
            if env_url and env_token:
                studio = 1 if str(os.environ.get("PLEX_CHANNEL_FROM_STUDIO", "")).lower() in ("1", "true", "yes", "on") else 0
                conn.execute(
                    "UPDATE plex_config SET base_url = ?, token = ?, channel_from_studio = ? WHERE id = 1",
                    (env_url, env_token, studio),
                )
    # home_assistant_config gained api_key (YouTube Data API key used by the
    # HA poller to resolve display names to @handles).
    if _table_exists(conn, "home_assistant_config"):
        ha_cols = {row[1] for row in conn.execute("PRAGMA table_info(home_assistant_config)")}
        if "api_key" not in ha_cols:
            conn.execute("ALTER TABLE home_assistant_config ADD COLUMN api_key TEXT")
        # One-time seed of home_assistant_config from env vars when present.
        cur = conn.execute("SELECT base_url, token FROM home_assistant_config WHERE id = 1").fetchone()
        if cur and not cur[0] and not cur[1]:
            env_url = os.environ.get("HA_BASE_URL")
            env_token = os.environ.get("HA_TOKEN")
            if env_url and env_token:
                conn.execute(
                    "UPDATE home_assistant_config SET base_url = ?, token = ? WHERE id = 1",
                    (env_url, env_token),
                )
    if _table_exists(conn, "media_heartbeats") and _table_exists(conn, "creator_aliases"):
        _ensure_platform_checks(conn)
    if _table_exists(conn, "media_heartbeats"):
        _ensure_site_column(conn)
        # Not in _init_schema: that script runs before this column exists on
        # a database created before the site column, and CREATE INDEX fails.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_media_platform_site "
            "ON media_heartbeats(platform, site)"
        )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS other_sites ("
        "domain TEXT PRIMARY KEY, created_at INTEGER NOT NULL)"
    )
    if _table_exists(conn, "channel_links") and _table_exists(conn, "creator_aliases"):
        _migrate_channel_links_to_creators(conn)
    if _table_exists(conn, "home_assistant_entity_users"):
        _seed_once(
            conn, "ha_entity_users_seeded",
            "SELECT COUNT(*) FROM home_assistant_entity_users",
            _seed_default_ha_entity_users,
        )
    if _table_exists(conn, "creator_groups") and _table_exists(conn, "creator_aliases"):
        _seed_once(
            conn, "creator_groups_seeded",
            "SELECT COUNT(*) FROM creator_groups",
            _seed_default_creators,
        )


DEFAULT_CREATOR_GROUPS = [
    ("alveussanctuary", [
        ("twitch", "alveussanctuary"),
        ("youtube", "alveussanctuary"),
        ("instagram", "alveussanctuary"),
    ]),
    ("arky", [
        ("twitch", "arky"),
        ("twitch", "arky_offline"),
        ("youtube", "arkysznlive"),
        ("youtube", "arkyszntoo"),
        ("youtube", "arkymoreclips"),
    ]),
    ("bonnie", [
        ("twitch", "bonnie"),
        ("twitch", "bonniealt"),
        ("twitch", "bonnieoffline"),
        ("youtube", "bonnieclips"),
        ("instagram", "bonnierabbit"),
        ("plex", "bonnie"),
    ]),
    ("cinna", [
        ("twitch", "cinna"),
        ("youtube", "cinnabrit"),
        ("youtube", "cinnaliive"),
        ("youtube", "cinnavodsunmuted"),
        ("x", "cinnabrit"),
        ("instagram", "cinnabrit"),
        ("plex", "cinna"),
    ]),
    ("darkviperau", [
        ("twitch", "darkviperau"),
        ("youtube", "darkviperau"),
    ]),
    ("deansocool", [
        ("twitch", "deansocool"),
        ("youtube", "deansocool"),
    ]),
    ("emiru", [
        ("twitch", "emiru"),
        ("youtube", "emiru"),
        ("youtube", "emiruvods"),
    ]),
    ("extraemily", [
        ("twitch", "extraemily"),
        ("youtube", "extraemily"),
    ]),
    ("jasontheween", [
        ("twitch", "jasontheween"),
        ("youtube", "jasontheweenie"),
        ("youtube", "jasontheweenirl"),
        ("youtube", "jasontheweenciips"),
        ("youtube", "jasontheweenvod"),
    ]),
    ("matarmstrong", [
        ("youtube", "matarmstrongbmx"),
        ("youtube", "matarmstrongmk2"),
    ]),
    ("maya", [
        ("twitch", "maya"),
        ("youtube", "mayahiga"),
        ("youtube", "mayadaily"),
    ]),
    ("misterarther", [
        ("twitch", "misterarther"),
        ("twitch", "misterarther247"),
        ("youtube", "mister_arther"),
    ]),
    ("nmplol", [
        ("twitch", "nmplol"),
        ("youtube", "nmplol"),
        ("instagram", "nmplol"),
    ]),
    ("noraexplorer", [
        ("twitch", "noraexplorer"),
        ("youtube", "noraexplorerclips"),
    ]),
    ("rosiiwun", [
        ("twitch", "rosiiwun"),
        ("youtube", "rosiirofl"),
    ]),
    ("salmmus", [
        ("twitch", "salmmus"),
        ("youtube", "salmmusclips"),
    ]),
    ("santipulgaz", [
        ("twitch", "santipulgaz"),
        ("youtube", "santipulgaz"),
        ("youtube", "santipulgazlive"),
    ]),
    ("stableronaldo", [
        ("twitch", "stableronaldo"),
        ("youtube", "stableronaldolive"),
    ]),
    ("yugi2x", [
        ("twitch", "yugi2x"),
        ("youtube", "yugi2xlive"),
    ]),
]


DEFAULT_HA_ENTITY_USERS = [
    ("media_player.jwsoat_tv", "jwsoat"),
]


def _seed_default_ha_entity_users(conn):
    """Insert baked-in HA entity → YouTube user mappings.

    INSERT OR IGNORE, so calling it directly is idempotent and won't clobber
    a mapping the user edited. Startup goes through `_seed_once`, which runs
    this only on an empty database — a deleted mapping stays deleted."""
    for entity_id, youtube_user in DEFAULT_HA_ENTITY_USERS:
        conn.execute(
            "INSERT OR IGNORE INTO home_assistant_entity_users "
            "(entity_id, youtube_user) VALUES (?, ?)",
            (entity_id, youtube_user.lower()),
        )


_LEGACY_ACCOUNT_HANDLE_COLS = (
    ("twitch", "twitch_user"),
    ("youtube", "youtube_user"),
    ("x", "x_user"),
    ("facebook", "facebook_user"),
    ("instagram", "instagram_user"),
    ("plex", "plex_user"),
)


def _migrate_account_handles_to_table(conn):
    """Move per-platform handle columns off `user_accounts` into
    `user_account_handles` rows, then rebuild `user_accounts` without them.

    Idempotent: only runs when legacy columns still exist. Runs after the
    user_account_handles table has already been created by init_db().
    """
    rows = conn.execute(
        "SELECT id, label, twitch_user, youtube_user, x_user, "
        "facebook_user, instagram_user, plex_user FROM user_accounts"
    ).fetchall()
    for row in rows:
        for platform, col in _LEGACY_ACCOUNT_HANDLE_COLS:
            handle = row[col]
            if not handle:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO user_account_handles "
                "(account_id, platform, handle) VALUES (?, ?, ?)",
                (row["id"], platform, handle.lower()),
            )
    # Rebuild user_accounts without the handle columns. Preserve id + label,
    # dedupe label collisions by suffixing with " ({id})" if needed.
    existing_labels = set()
    label_map = {}
    for row in rows:
        base = row["label"]
        label = base
        n = 2
        while label in existing_labels:
            label = f"{base} ({n})"
            n += 1
        existing_labels.add(label)
        label_map[row["id"]] = label
    conn.execute("""
        CREATE TABLE user_accounts_new (
            id     INTEGER PRIMARY KEY,
            label  TEXT NOT NULL UNIQUE
        )
    """)
    for row in rows:
        conn.execute(
            "INSERT INTO user_accounts_new (id, label) VALUES (?, ?)",
            (row["id"], label_map[row["id"]]),
        )
    conn.execute("DROP TABLE user_accounts")
    conn.execute("ALTER TABLE user_accounts_new RENAME TO user_accounts")


def _seed_default_creators(conn):
    """Insert baked-in creator groups. Aliases already linked are skipped.
    Startup goes through `_seed_once`, so this does not run again after the
    first boot and deleted groups stay deleted."""
    for label, aliases in DEFAULT_CREATOR_GROUPS:
        row = conn.execute(
            "SELECT id FROM creator_groups WHERE label = ?", (label,)
        ).fetchone()
        group_id = row[0] if row else _create_creator_group(conn, label)
        for platform, channel in aliases:
            conn.execute(
                "INSERT OR IGNORE INTO creator_aliases (group_id, platform, channel) "
                "VALUES (?, ?, ?)",
                (group_id, platform, channel.lower()),
            )


def _migrate_channel_links_to_creators(conn):
    """Fold legacy twitch/youtube channel_links into the generic creator model.

    Idempotent: aliases are UNIQUE(platform, channel), and existing groups are
    reused, so re-running never duplicates. Legacy channel_links rows are left
    in place for backward compatibility.
    """
    try:
        links = conn.execute(
            "SELECT twitch_channel, youtube_channel FROM channel_links"
        ).fetchall()
    except sqlite3.OperationalError:
        return  # tables not created yet
    for tw, yt in links:
        members = [("twitch", tw), ("youtube", yt)]
        # Reuse a group if either alias already exists.
        group_id = None
        for platform, channel in members:
            row = conn.execute(
                "SELECT group_id FROM creator_aliases WHERE platform = ? AND channel = ?",
                (platform, channel),
            ).fetchone()
            if row:
                group_id = row[0]
                break
        if group_id is None:
            group_id = _create_creator_group(conn, tw)
        for platform, channel in members:
            conn.execute(
                "INSERT OR IGNORE INTO creator_aliases (group_id, platform, channel) "
                "VALUES (?, ?, ?)",
                (group_id, platform, channel),
            )


def _create_creator_group(conn, desired_label):
    """Insert a creator_groups row, disambiguating the label if it collides."""
    label = desired_label
    suffix = 2
    while True:
        try:
            cur = conn.execute(
                "INSERT INTO creator_groups (label) VALUES (?)", (label,)
            )
            return cur.lastrowid
        except sqlite3.IntegrityError:
            label = f"{desired_label} ({suffix})"
            suffix += 1


def _init_schema(conn):
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS heartbeats (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                ts          INTEGER NOT NULL,
                channel     TEXT    NOT NULL,
                category    TEXT,
                title       TEXT,
                state       TEXT    NOT NULL CHECK(state IN ('active','passive','audio_only')),
                tab_visible INTEGER NOT NULL CHECK(tab_visible IN (0,1)),
                client_id   TEXT    NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_heartbeats_ts
                ON heartbeats(ts);
            CREATE INDEX IF NOT EXISTS idx_heartbeats_channel_ts
                ON heartbeats(channel, ts);
            CREATE TABLE IF NOT EXISTS youtube_heartbeats (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                ts           INTEGER NOT NULL,
                channel      TEXT    NOT NULL,
                title        TEXT,
                video_id     TEXT,
                playlist_id  TEXT,
                state        TEXT    NOT NULL CHECK(state IN ('active','passive')),
                tab_visible  INTEGER NOT NULL CHECK(tab_visible IN (0,1)),
                youtube_user TEXT,
                is_shorts   INTEGER NOT NULL DEFAULT 0,
                client_id    TEXT    NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_yt_ts
                ON youtube_heartbeats(ts);
            CREATE INDEX IF NOT EXISTS idx_yt_channel_ts
                ON youtube_heartbeats(channel, ts);
            CREATE TABLE IF NOT EXISTS media_heartbeats (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                ts           INTEGER NOT NULL,
                platform     TEXT    NOT NULL CHECK(platform IN ('x','facebook','instagram','plex','tiktok','mobile-android','other')),
                channel      TEXT    NOT NULL,
                title        TEXT,
                video_id     TEXT,
                state        TEXT    NOT NULL CHECK(state IN ('active','passive')),
                tab_visible  INTEGER NOT NULL CHECK(tab_visible IN (0,1)),
                media_user   TEXT,
                display_name TEXT,
                client_id    TEXT    NOT NULL,
                site         TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_media_platform_ts
                ON media_heartbeats(platform, ts);
            CREATE INDEX IF NOT EXISTS idx_media_platform_channel_ts
                ON media_heartbeats(platform, channel, ts);
            CREATE TABLE IF NOT EXISTS other_sites (
                domain     TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS channel_links (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                twitch_channel  TEXT NOT NULL,
                youtube_channel TEXT NOT NULL,
                UNIQUE(twitch_channel, youtube_channel)
            );
            CREATE TABLE IF NOT EXISTS creator_groups (
                id    INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS creator_aliases (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                platform TEXT NOT NULL CHECK(platform IN ('twitch','youtube','x','facebook','instagram','plex','tiktok','mobile-android','other')),
                channel  TEXT NOT NULL,
                UNIQUE(platform, channel)
            );
            CREATE INDEX IF NOT EXISTS idx_creator_aliases_group
                ON creator_aliases(group_id);
            CREATE TABLE IF NOT EXISTS plex_config (
                id                   INTEGER PRIMARY KEY CHECK (id = 1),
                base_url             TEXT,
                token                TEXT,
                channel_from_studio  INTEGER NOT NULL DEFAULT 1
            );
            INSERT OR IGNORE INTO plex_config (id, base_url, token, channel_from_studio)
                VALUES (1, NULL, NULL, 1);
            CREATE TABLE IF NOT EXISTS home_assistant_config (
                id        INTEGER PRIMARY KEY CHECK (id = 1),
                base_url  TEXT,
                token     TEXT,
                api_key   TEXT
            );
            INSERT OR IGNORE INTO home_assistant_config (id, base_url, token)
                VALUES (1, NULL, NULL);
            CREATE TABLE IF NOT EXISTS youtube_channel_handles (
                display_name TEXT PRIMARY KEY,
                handle       TEXT,
                resolved_at  INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS home_assistant_entity_users (
                entity_id     TEXT PRIMARY KEY,
                youtube_user  TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_accounts (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                label           TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS user_account_handles (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id  INTEGER NOT NULL REFERENCES user_accounts(id) ON DELETE CASCADE,
                platform    TEXT NOT NULL,
                handle      TEXT NOT NULL,
                UNIQUE(platform, handle)
            );
            CREATE INDEX IF NOT EXISTS idx_uah_account ON user_account_handles(account_id);
            CREATE TABLE IF NOT EXISTS app_meta (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS heartbeat_daily (
                day       TEXT    NOT NULL,
                day_start INTEGER NOT NULL,
                channel   TEXT    NOT NULL,
                state     TEXT    NOT NULL,
                user_key  TEXT    NOT NULL,
                category  TEXT    NOT NULL,
                n         INTEGER NOT NULL,
                PRIMARY KEY (day, channel, state, user_key, category)
            );
            CREATE INDEX IF NOT EXISTS idx_heartbeat_daily_start
                ON heartbeat_daily(day_start);
            CREATE TABLE IF NOT EXISTS youtube_heartbeat_daily (
                day       TEXT    NOT NULL,
                day_start INTEGER NOT NULL,
                channel   TEXT    NOT NULL,
                state     TEXT    NOT NULL,
                user_key  TEXT    NOT NULL,
                n         INTEGER NOT NULL,
                PRIMARY KEY (day, channel, state, user_key)
            );
            CREATE INDEX IF NOT EXISTS idx_yt_daily_start
                ON youtube_heartbeat_daily(day_start);
            CREATE TABLE IF NOT EXISTS media_heartbeat_daily (
                day       TEXT    NOT NULL,
                day_start INTEGER NOT NULL,
                platform  TEXT    NOT NULL,
                channel   TEXT    NOT NULL,
                state     TEXT    NOT NULL,
                user_key  TEXT    NOT NULL,
                n         INTEGER NOT NULL,
                PRIMARY KEY (day, platform, channel, state, user_key)
            );
            CREATE INDEX IF NOT EXISTS idx_media_daily_start
                ON media_heartbeat_daily(day_start, platform);
        """)
        migrate_db(conn)
        conn.commit()


def _display_tz():
    """Timezone for "today" and daily buckets. Reads TZ on each call so a
    container that sets TZ=Pacific/Auckland is honored even when libc has no
    zoneinfo (python:3.12-slim). Falls back to UTC, matching the README."""
    name = (os.environ.get("TZ") or "UTC").strip() or "UTC"
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _watch_local_day(ts):
    if ts is None:
        return None
    try:
        ts_int = int(ts)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts_int, _display_tz()).date().isoformat()


def _bucket_count_sql(ts_expr: str = "ts") -> str:
    """One interval per distinct bucket. Packets that land in the same N
    seconds — a second tab, player.twitch.tv beside the channel page, or a
    flush that posted the batch twice — credit the channel once."""
    interval = int(HEARTBEAT_INTERVAL) if int(HEARTBEAT_INTERVAL) > 0 else 10
    return f"COUNT(DISTINCT CAST({ts_expr} / {interval} AS INTEGER))"


def _configure_sqlite(conn):
    """WAL lets the API and the poller threads write together. busy_timeout
    is per connection, so every connection has to set it."""
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    # Not deterministic: TZ can change between tests in one process.
    conn.create_function("wt_local_day", 1, _watch_local_day)
    return conn


def init_db():
    conn = sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_S)
    try:
        conn.row_factory = sqlite3.Row
        _configure_sqlite(conn)
        _init_schema(conn)
    finally:
        conn.close()


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    _configure_sqlite(conn)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


init_db()


# ---------- Auth ----------

def _api_key_matches(provided: Optional[str]) -> bool:
    if not provided:
        return False
    provided_b = provided.encode("utf-8")
    expected_b = API_KEY.encode("utf-8")
    if len(provided_b) != len(expected_b):
        hmac.compare_digest(expected_b, expected_b)
        return False
    return hmac.compare_digest(provided_b, expected_b)


def require_api_key(
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
):
    if _api_key_matches(x_api_key):
        return
    if cf_access.request_authenticated(request):
        return
    raise HTTPException(status_code=401, detail="bad api key")


# ---------- Models ----------

class Heartbeat(BaseModel):
    ts: int = Field(..., description="Unix seconds, UTC")
    channel: str = Field(..., min_length=1, max_length=64)
    category: Optional[str] = Field(default=None, max_length=128)
    title: Optional[str] = Field(default=None, max_length=512)
    state: str = Field(..., pattern="^(active|passive|audio_only)$")
    tab_visible: bool
    client_id: str = Field(..., min_length=1, max_length=64)
    twitch_user: Optional[str] = Field(default=None, max_length=64)


class HeartbeatBatch(BaseModel):
    heartbeats: list[Heartbeat] = Field(..., max_length=MAX_HEARTBEAT_BATCH)


class YoutubeHeartbeat(BaseModel):
    ts: int = Field(..., description="Unix seconds, UTC")
    channel: str = Field(..., min_length=1, max_length=128)
    title: Optional[str] = Field(default=None, max_length=512)
    video_id: Optional[str] = Field(default=None, max_length=16)
    playlist_id: Optional[str] = Field(default=None, max_length=64)
    state: str = Field(..., pattern="^(active|passive)$")
    tab_visible: bool
    client_id: str = Field(..., min_length=1, max_length=64)
    youtube_user: Optional[str] = Field(default=None, max_length=128)
    is_shorts: Optional[bool] = Field(default=None)


class YoutubeHeartbeatBatch(BaseModel):
    heartbeats: list[YoutubeHeartbeat] = Field(..., max_length=MAX_HEARTBEAT_BATCH)


class MediaHeartbeat(BaseModel):
    ts: int = Field(..., description="Unix seconds, UTC")
    platform: str = Field(..., pattern=_MEDIA_PLATFORM_PATTERN)
    channel: str = Field(..., min_length=1, max_length=128)
    title: Optional[str] = Field(default=None, max_length=512)
    video_id: Optional[str] = Field(default=None, max_length=128)
    state: str = Field(..., pattern="^(active|passive)$")
    tab_visible: bool
    client_id: str = Field(..., min_length=1, max_length=64)
    media_user: Optional[str] = Field(default=None, max_length=128)
    display_name: Optional[str] = Field(default=None, max_length=128)
    # Domain for platform "other" (nebula.tv). Ignored for the built-in sources.
    site: Optional[str] = Field(default=None, max_length=512)


class MediaHeartbeatBatch(BaseModel):
    heartbeats: list[MediaHeartbeat] = Field(..., max_length=MAX_HEARTBEAT_BATCH)


class ChannelLink(BaseModel):
    twitch_channel: str = Field(..., min_length=1, max_length=64)
    youtube_channel: str = Field(..., min_length=1, max_length=128)


class UserAccount(BaseModel):
    label: str = Field(..., min_length=1, max_length=64)
    twitch_user: Optional[str] = Field(default=None, max_length=64)
    youtube_user: Optional[str] = Field(default=None, max_length=128)
    x_user: Optional[str] = Field(default=None, max_length=128)
    facebook_user: Optional[str] = Field(default=None, max_length=128)
    instagram_user: Optional[str] = Field(default=None, max_length=128)
    plex_user: Optional[str] = Field(default=None, max_length=128)
    media_user: Optional[str] = Field(default=None, max_length=128)


class PlexConfig(BaseModel):
    base_url: Optional[str] = Field(default=None, max_length=512)
    token: Optional[str] = Field(default=None, max_length=512)
    channel_from_studio: bool = False


class HomeAssistantConfig(BaseModel):
    base_url: Optional[str] = Field(default=None, max_length=512)
    token: Optional[str] = Field(default=None, max_length=2048)
    api_key: Optional[str] = Field(default=None, max_length=256)


class HomeAssistantEntityUser(BaseModel):
    entity_id: str = Field(..., pattern=r"^media_player\.[a-z0-9_]+$", max_length=128)
    youtube_user: str = Field(..., min_length=1, max_length=128)


class CreatorAlias(BaseModel):
    label: str = Field(..., min_length=1, max_length=128)
    platform: str = Field(..., pattern=_CREATOR_PLATFORM_PATTERN)
    channel: str = Field(..., min_length=1, max_length=128)


class OtherSiteIn(BaseModel):
    domain: str = Field(..., min_length=1, max_length=512)


# ---------- Endpoints ----------

@app.get("/health")
def health():
    return {"ok": True, "interval": HEARTBEAT_INTERVAL}


@app.get("/auth/status")
def auth_status(
    request: Request,
    x_api_key: Optional[str] = Header(default=None),
):
    """Used by the dashboard to skip the API-key gate after Cloudflare Access login."""
    if _api_key_matches(x_api_key):
        return {"ok": True, "method": "api_key", "cf_access": cf_access.enabled()}
    if cf_access.request_authenticated(request):
        return {"ok": True, "method": "cloudflare_access", "cf_access": True}
    raise HTTPException(status_code=401, detail="bad api key")


_AVATAR_DIR = pathlib.Path(os.environ.get("DB_PATH", "/data/watchtime.db")).parent / "avatars"
_AVATAR_TTL = 86400 * 7  # 7 days
_AVATAR_INDEX = _AVATAR_DIR / "custom_index.json"


def _avatar_safe(channel: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", channel.lower())


def _load_custom_index() -> dict:
    if _AVATAR_INDEX.exists():
        try:
            return json.loads(_AVATAR_INDEX.read_text())
        except Exception:
            return {}
    return {}


def _save_custom_index(index: dict):
    _AVATAR_INDEX.write_text(json.dumps(index))


def _detect_ct(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"GIF":
        return "image/gif"
    if data[:2] in (b"\xff\xd8", b"\xff\xe0", b"\xff\xe1"):
        return "image/jpeg"
    return "image/jpeg"


@app.get("/avatars/custom", dependencies=[Depends(require_api_key)])
def list_custom_avatars():
    index = _load_custom_index()
    return {"avatars": [{"platform": k.split(":")[0], "channel": k.split(":")[1]} for k in index]}


# unavatar.io provider names keyed by our internal platform name. Plex has no
# avatar provider, so it falls through to the initials placeholder in the UI.
_AVATAR_PROVIDERS = {
    "twitch": "twitch",
    "youtube": "youtube",
    "x": "twitter",
    "facebook": "facebook",
    "instagram": "instagram",
    "tiktok": "tiktok",
}


@app.get("/avatars/{platform}/{channel}")
def get_avatar(platform: str, channel: str):
    provider = _AVATAR_PROVIDERS.get(platform)
    if provider is None:
        raise HTTPException(status_code=404)
    _AVATAR_DIR.mkdir(exist_ok=True)
    safe = _avatar_safe(channel)
    # Custom override takes priority
    custom_file = _AVATAR_DIR / f"custom_{platform}_{safe}"
    if custom_file.exists():
        data = custom_file.read_bytes()
        return Response(content=data, media_type=_detect_ct(data), headers={"Cache-Control": "public, max-age=604800"})
    # Auto-cache
    cache_file = _AVATAR_DIR / f"{platform}_{safe}"
    if cache_file.exists() and time.time() - cache_file.stat().st_mtime < _AVATAR_TTL:
        data = cache_file.read_bytes()
        return Response(content=data, media_type=_detect_ct(data), headers={"Cache-Control": "public, max-age=604800"})
    try:
        url = f"https://unavatar.io/{provider}/{urllib.parse.quote(channel)}?fallback=404"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = resp.read()
            cache_file.write_bytes(data)
            return Response(content=data, media_type=_detect_ct(data), headers={"Cache-Control": "public, max-age=604800"})
    except Exception:
        raise HTTPException(status_code=404, headers={"Cache-Control": "no-store"})


@app.post("/avatars/{platform}/{channel}", dependencies=[Depends(require_api_key)])
async def set_custom_avatar(platform: str, channel: str, file: UploadFile = File(...)):
    if platform not in _AVATAR_PROVIDERS and platform not in MEDIA_PLATFORMS:
        raise HTTPException(status_code=404)
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(status_code=400, detail="File must be an image")
    _AVATAR_DIR.mkdir(exist_ok=True)
    safe = _avatar_safe(channel)
    data = await file.read(MAX_AVATAR_BYTES + 1)
    if len(data) > MAX_AVATAR_BYTES:
        raise HTTPException(status_code=413, detail="avatar too large")
    custom_file = _AVATAR_DIR / f"custom_{platform}_{safe}"
    custom_file.write_bytes(data)
    index = _load_custom_index()
    index[f"{platform}:{channel.lower()}"] = True
    _save_custom_index(index)
    return {"ok": True}


@app.delete("/avatars/{platform}/{channel}", dependencies=[Depends(require_api_key)])
def delete_custom_avatar(platform: str, channel: str):
    _AVATAR_DIR.mkdir(exist_ok=True)
    safe = _avatar_safe(channel)
    custom_file = _AVATAR_DIR / f"custom_{platform}_{safe}"
    if custom_file.exists():
        custom_file.unlink()
    # Also clear auto-cache so it re-fetches
    cache_file = _AVATAR_DIR / f"{platform}_{safe}"
    if cache_file.exists():
        cache_file.unlink()
    index = _load_custom_index()
    index.pop(f"{platform}:{channel.lower()}", None)
    _save_custom_index(index)
    return {"ok": True}


@app.post("/heartbeat", dependencies=[Depends(require_api_key)])
def heartbeat(hb: Heartbeat):
    with db() as conn:
        conn.execute(
            "INSERT INTO heartbeats "
            "(ts, channel, category, title, state, tab_visible, client_id, twitch_user) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (hb.ts, hb.channel.lower(), hb.category, hb.title,
             hb.state, int(hb.tab_visible), hb.client_id, hb.twitch_user),
        )
    return {"ok": True}


@app.post("/heartbeats", dependencies=[Depends(require_api_key)])
def heartbeats_batch(batch: HeartbeatBatch):
    rows = [
        (hb.ts, hb.channel.lower(), hb.category, hb.title,
         hb.state, int(hb.tab_visible), hb.client_id, hb.twitch_user)
        for hb in batch.heartbeats
    ]
    with db() as conn:
        conn.executemany(
            "INSERT INTO heartbeats "
            "(ts, channel, category, title, state, tab_visible, client_id, twitch_user) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return {"ok": True, "stored": len(rows)}


@app.post("/youtube/heartbeats", dependencies=[Depends(require_api_key)])
def youtube_heartbeats_batch(batch: YoutubeHeartbeatBatch):
    rows = [
        (hb.ts, hb.channel.lower(), hb.title, hb.video_id, hb.playlist_id,
         hb.state, int(hb.tab_visible), hb.youtube_user,
         int(bool(hb.is_shorts)), hb.client_id)
        for hb in batch.heartbeats
    ]
    with db() as conn:
        conn.executemany(
            "INSERT INTO youtube_heartbeats "
            "(ts, channel, title, video_id, playlist_id, state, tab_visible, youtube_user, is_shorts, client_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return {"ok": True, "stored": len(rows)}


# ---------- mobile-android creator resolution ----------
# The Android app reports channel = the creator's display name taken from the
# media notification (e.g. "Quality Highlights"). The browser extension
# records the channel's YouTube @handle (e.g. "qualityhighlights"). To make
# phone sessions merge with browser-tracked playback we resolve display names
# to @handles at ingestion, using the exact same machinery as the Home
# Assistant poller: one search.list call (~100 quota units) per NEW display
# name, exact channelTitle match only, cached forever in
# youtube_channel_handles. Cached entries are shared with HA — a name resolved
# for the TV is never re-resolved (or re-billed) for the phone.

# App labels the phone falls back to when no creator is known. These must
# never be resolved to handles: "youtube" would otherwise be credited to the
# actual YouTube channel instead of staying an app-level bucket.
_ANDROID_APP_LABEL_NAMES = {
    "youtube", "youtube music", "youtube kids", "youtube tv",
    "netflix", "tiktok", "instagram", "facebook", "x", "twitter",
    "twitch", "plex", "prime video", "disney+", "disney plus",
    "hulu", "max", "hbo max", "peacock", "apple tv", "spotify",
}

_android_resolver_lock = threading.Lock()
_android_resolver = None
_android_resolver_key = None


def _android_handle_resolver():
    """Lazily build (and cache) the display-name → @handle resolver used for
    mobile-android beats. Rebuilt only when the YouTube API key in
    home_assistant_config changes; without a key it still serves cached
    handles. Calls are serialized so concurrent beats for the same new
    display name can't double-spend search quota."""
    global _android_resolver, _android_resolver_key
    import home_assistant_poller
    api_key = home_assistant_poller._read_api_key(DB_PATH)
    key = api_key or None
    if _android_resolver is not None and _android_resolver_key == key:
        return _android_resolver
    with _android_resolver_lock:
        if _android_resolver is None or _android_resolver_key != key:
            built = home_assistant_poller._make_resolver(DB_PATH, key)
            lock = threading.Lock()

            def resolve(display_name):
                with lock:
                    return built(display_name)

            _android_resolver = resolve
            _android_resolver_key = key
    return _android_resolver


# Domains the extension already tracks as their own platform. The opt-in list
# refuses these so a Nebula-style grant cannot double-count YouTube or Twitch.
_BUILTIN_SITE_SUFFIXES = (
    "twitch.tv",
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "x.com",
    "twitter.com",
    "facebook.com",
    "fb.watch",
    "instagram.com",
    "tiktok.com",
)
_SITE_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def _normalize_site(raw: Optional[str]) -> Optional[str]:
    """Turn a pasted URL or host into a lowercase registrable-style domain.

    Returns None when the text is not a domain. Strips a scheme, path, port,
    userinfo and a leading www. Does not guess a public suffix: player.nebula.tv
    stays player.nebula.tv, and the extension sends the top page's host.
    """
    if not raw:
        return None
    s = raw.strip().lower()
    s = re.sub(r"^[a-z][a-z0-9+.-]*://", "", s)
    s = s.split("/")[0].split("?")[0].split("#")[0]
    if "@" in s:
        s = s.rsplit("@", 1)[-1]
    if s.startswith("["):
        return None
    s = s.split(":")[0].strip(".")
    if s.startswith("www."):
        s = s[4:]
    if not s or len(s) > 253 or not _SITE_RE.fullmatch(s):
        return None
    return s


def _is_builtin_site(site: str) -> bool:
    return any(site == base or site.endswith("." + base) for base in _BUILTIN_SITE_SUFFIXES)


def _require_other_site(raw: str) -> str:
    site = _normalize_site(raw)
    if not site:
        raise HTTPException(status_code=400, detail="Enter a domain like nebula.tv")
    if _is_builtin_site(site):
        raise HTTPException(
            status_code=400,
            detail="That site already has its own platform",
        )
    return site


@app.post("/media/heartbeats", dependencies=[Depends(require_api_key)])
def media_heartbeats_batch(batch: MediaHeartbeatBatch):
    """Ingest heartbeats for the generic video sources (x, facebook, instagram,
    plex, tiktok, mobile-android, other). Each heartbeat carries its own
    `platform` so a single extension queue can serve all browser-tracked sources.

    mobile-android beats carry the creator's display name from the phone's
    media notification; it is resolved to the channel's YouTube @handle (same
    cache as the Home Assistant poller) so those sessions merge with
    browser-tracked playback. Names on the app-label blocklist are left as-is,
    and when resolution fails the display name is kept.

    `other` beats are HTML5 playback on an opt-in site. `site` is the domain,
    `channel` is the creator name when the page has one (else the domain),
    and `title` / `display_name` are untrusted page text stored as-is.
    """
    rows = []
    for hb in batch.heartbeats:
        channel = " ".join(hb.channel.lower().split())
        display_name = hb.display_name
        title = hb.title
        site = None
        if hb.platform == "mobile-android":
            # Preserve the phone's human-readable label in display_name so the
            # dashboard can show "Quality Highlights" even when channel has
            # become the resolved @handle.
            if display_name is None or display_name == hb.channel:
                display_name = hb.channel
            if channel not in _ANDROID_APP_LABEL_NAMES:
                resolver = _android_handle_resolver()
                if resolver is not None:
                    channel = resolver(channel) or channel
        if isinstance(display_name, str):
            display_name = " ".join(display_name.split()) or None
        if hb.platform == "other":
            if isinstance(title, str):
                title = " ".join(title.split()) or None
            site = _normalize_site(hb.site) or _normalize_site(hb.channel)
        rows.append((
            hb.ts, hb.platform, channel, title, hb.video_id,
            hb.state, int(hb.tab_visible),
            hb.media_user.lower() if hb.media_user else None,
            display_name, hb.client_id, site,
        ))
    with db() as conn:
        conn.executemany(
            "INSERT INTO media_heartbeats "
            "(ts, platform, channel, title, video_id, state, tab_visible, "
            "media_user, display_name, client_id, site) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return {"ok": True, "stored": len(rows)}


@app.get("/stats/channels", dependencies=[Depends(require_api_key)])
def all_channels():
    with db() as conn:
        tw = [r["channel"] for r in conn.execute(
            "SELECT channel FROM heartbeats UNION SELECT channel FROM heartbeat_daily ORDER BY channel"
        ).fetchall()]
        yt = [r["channel"] for r in conn.execute(
            "SELECT channel FROM youtube_heartbeats UNION "
            "SELECT channel FROM youtube_heartbeat_daily ORDER BY channel"
        ).fetchall()]
        media = {}
        for p in sorted(MEDIA_PLATFORMS):
            media[p] = [r["channel"] for r in conn.execute(
                "SELECT channel FROM media_heartbeats WHERE platform = ? "
                "UNION SELECT channel FROM media_heartbeat_daily WHERE platform = ? "
                "ORDER BY channel",
                (p, p),
            ).fetchall()]
    return {"twitch": tw, "youtube": yt, **media}


@app.get("/stats/youtube/users", dependencies=[Depends(require_api_key)])
def yt_stats_users():
    with db() as conn:
        rows = conn.execute("""
            SELECT youtube_user AS user, MAX(ts) AS last_ts, COUNT(*) AS count
            FROM youtube_heartbeats
            WHERE youtube_user IS NOT NULL
            GROUP BY youtube_user
            ORDER BY last_ts DESC
        """).fetchall()
    return {
        "users": [
            {"user": r["user"], "last_ts": r["last_ts"], "count": r["count"]}
            for r in rows
        ]
    }


@app.get("/stats/youtube/today", dependencies=[Depends(require_api_key)])
def yt_stats_today(include_passive: bool = True, user: Optional[str] = None):
    return _yt_stats_since(_local_midnight(), include_passive, user)


@app.get("/stats/youtube/week", dependencies=[Depends(require_api_key)])
def yt_stats_week(include_passive: bool = True, user: Optional[str] = None):
    return _yt_stats_since(int(time.time()) - 7 * 86400, include_passive, user)


@app.get("/stats/youtube/month", dependencies=[Depends(require_api_key)])
def yt_stats_month(include_passive: bool = True, user: Optional[str] = None):
    return _yt_stats_since(int(time.time()) - 30 * 86400, include_passive, user)


@app.get("/stats/youtube/all", dependencies=[Depends(require_api_key)])
def yt_stats_all(include_passive: bool = True, user: Optional[str] = None):
    return _yt_stats_since(0, include_passive, user)


@app.get("/stats/youtube/playlists", dependencies=[Depends(require_api_key)])
def yt_stats_playlists(
    window: str = "today",
    include_passive: bool = True,
    user: Optional[str] = None,
):
    since = _window_since(window)
    state_filter = "" if include_passive else "AND state = 'active'"
    user_sql, user_params = _yt_user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT playlist_id, {_bucket_count_sql()} AS n
            FROM youtube_heartbeats
            WHERE ts >= ? AND playlist_id IS NOT NULL {state_filter} {user_sql}
            GROUP BY playlist_id
            ORDER BY n DESC
        """, (since, *user_params)).fetchall()
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "playlists": [
            {"playlist_id": r["playlist_id"], "seconds": _seconds_from_count(r["n"])}
            for r in rows
        ],
    }


@app.get("/stats/youtube/now", dependencies=[Depends(require_api_key)])
def yt_stats_now(user: Optional[str] = None):
    cutoff = int(time.time()) - 120
    user_sql, user_params = _yt_user_clause(user)
    with db() as conn:
        row = conn.execute(f"""
            SELECT channel, title, youtube_user
            FROM youtube_heartbeats
            WHERE ts >= ? AND state = 'active' {user_sql}
            ORDER BY ts DESC LIMIT 1
        """, (cutoff, *user_params)).fetchone()
    if not row:
        return {"channel": None}
    return {
        "channel": row["channel"],
        "title": row["title"],
        "youtube_user": row["youtube_user"],
    }


@app.get("/stats/youtube/daily", dependencies=[Depends(require_api_key)])
def yt_stats_daily(days: int = 30, user: Optional[str] = None):
    since = int(time.time()) - days * 86400
    user_sql, user_params = _yt_user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT wt_local_day(ts) AS day, {_bucket_count_sql()} AS n
            FROM youtube_heartbeats
            WHERE ts >= ? {user_sql}
            GROUP BY day ORDER BY day ASC
        """, (since, *user_params)).fetchall()
        day_map = {r["day"]: r["n"] for r in rows}
        for day, n in _rollup_days(
            conn, "youtube_heartbeat_daily", since, True, user,
        ).items():
            day_map[day] = day_map.get(day, 0) + n
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "days": [
            {"day": day, "seconds": _seconds_from_count(day_map[day])}
            for day in sorted(day_map)
        ],
    }


@app.get("/stats/youtube/videos", dependencies=[Depends(require_api_key)])
def yt_stats_videos(window: str = "today", user: Optional[str] = None):
    since = _window_since(window)
    user_sql, user_params = _yt_user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT title, {_bucket_count_sql()} AS n
            FROM youtube_heartbeats
            WHERE ts >= ? AND title IS NOT NULL {user_sql}
            GROUP BY title ORDER BY n DESC LIMIT 10
        """, (since, *user_params)).fetchall()
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "videos": [{"title": r["title"], "seconds": _seconds_from_count(r["n"])} for r in rows],
    }


def _validate_media_platform(platform: str):
    if platform not in MEDIA_PLATFORMS:
        raise HTTPException(status_code=404, detail=f"unknown platform '{platform}'")


@app.get("/stats/media/{platform}/users", dependencies=[Depends(require_api_key)])
def media_stats_users(platform: str):
    _validate_media_platform(platform)
    with db() as conn:
        rows = conn.execute("""
            SELECT media_user AS user, MAX(ts) AS last_ts, COUNT(*) AS count
            FROM media_heartbeats
            WHERE platform = ? AND media_user IS NOT NULL
            GROUP BY media_user
            ORDER BY last_ts DESC
        """, (platform,)).fetchall()
    return {
        "users": [
            {"user": r["user"], "last_ts": r["last_ts"], "count": r["count"]}
            for r in rows
        ]
    }


@app.get("/stats/media/{platform}/today", dependencies=[Depends(require_api_key)])
def media_stats_today(platform: str, include_passive: bool = True, user: Optional[str] = None):
    _validate_media_platform(platform)
    return _media_stats_since(platform, _local_midnight(), include_passive, user)


@app.get("/stats/media/{platform}/week", dependencies=[Depends(require_api_key)])
def media_stats_week(platform: str, include_passive: bool = True, user: Optional[str] = None):
    _validate_media_platform(platform)
    return _media_stats_since(platform, int(time.time()) - 7 * 86400, include_passive, user)


@app.get("/stats/media/{platform}/month", dependencies=[Depends(require_api_key)])
def media_stats_month(platform: str, include_passive: bool = True, user: Optional[str] = None):
    _validate_media_platform(platform)
    return _media_stats_since(platform, int(time.time()) - 30 * 86400, include_passive, user)


@app.get("/stats/media/{platform}/all", dependencies=[Depends(require_api_key)])
def media_stats_all(platform: str, include_passive: bool = True, user: Optional[str] = None):
    _validate_media_platform(platform)
    return _media_stats_since(platform, 0, include_passive, user)


@app.get("/stats/media/{platform}/daily", dependencies=[Depends(require_api_key)])
def media_stats_daily(platform: str, days: int = 30, user: Optional[str] = None):
    _validate_media_platform(platform)
    since = int(time.time()) - days * 86400
    user_sql, user_params = _media_user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT wt_local_day(ts) AS day, {_bucket_count_sql()} AS n
            FROM media_heartbeats
            WHERE platform = ? AND ts >= ? {user_sql}
            GROUP BY day ORDER BY day ASC
        """, (platform, since, *user_params)).fetchall()
        day_map = {r["day"]: r["n"] for r in rows}
        for day, n in _rollup_days(
            conn, "media_heartbeat_daily", since, True, user,
            "AND platform = ?", (platform,),
        ).items():
            day_map[day] = day_map.get(day, 0) + n
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "days": [
            {"day": day, "seconds": _seconds_from_count(day_map[day])}
            for day in sorted(day_map)
        ],
    }


@app.get("/stats/media/{platform}/videos", dependencies=[Depends(require_api_key)])
def media_stats_videos(platform: str, window: str = "today", user: Optional[str] = None):
    _validate_media_platform(platform)
    since = _window_since(window)
    user_sql, user_params = _media_user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT title, {_bucket_count_sql()} AS n
            FROM media_heartbeats
            WHERE platform = ? AND ts >= ? AND title IS NOT NULL {user_sql}
            GROUP BY title ORDER BY n DESC LIMIT 10
        """, (platform, since, *user_params)).fetchall()
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "videos": [{"title": r["title"], "seconds": _seconds_from_count(r["n"])} for r in rows],
    }


@app.get("/stats/media/{platform}/now", dependencies=[Depends(require_api_key)])
def media_stats_now(platform: str, user: Optional[str] = None):
    _validate_media_platform(platform)
    cutoff = int(time.time()) - 120
    user_sql, user_params = _media_user_clause(user)
    with db() as conn:
        row = conn.execute(f"""
            SELECT channel, title, media_user, display_name, state, site
            FROM media_heartbeats
            WHERE platform = ? AND ts >= ? {user_sql}
            ORDER BY ts DESC LIMIT 1
        """, (platform, cutoff, *user_params)).fetchone()
    # The latest beat decides: a trailing passive beat (session closed — media
    # ended, app left, screen off) means nothing is playing, even though an
    # active beat exists within the 120s window.
    if not row or row["state"] != "active":
        return {"channel": None, "state": row["state"] if row else None}
    return {
        "channel": row["channel"],
        "display_name": row["display_name"],
        "title": row["title"],
        "media_user": row["media_user"],
        "state": row["state"],
        "site": row["site"],
    }


_OTHER_SITE_EXPR = "COALESCE(NULLIF(site, ''), channel)"
_SITE_TOP_N = 8


def _other_sites_breakdown(since: int, include_passive: bool, user: Optional[str]):
    """Per-domain watch time for platform 'other', with the top creators and
    titles inside each domain. Seconds are count * interval, same as every
    other stats endpoint. Detail comes from raw heartbeats (titles are not
    kept in the daily rollup)."""
    state_filter = "" if include_passive else "AND state = 'active'"
    user_sql, user_params = _media_user_clause(user)
    params = (since, *user_params)
    where = f"platform = 'other' AND ts >= ? {state_filter} {user_sql}"
    with db() as conn:
        site_rows = conn.execute(f"""
            SELECT {_OTHER_SITE_EXPR} AS site, {_bucket_count_sql()} AS n
            FROM media_heartbeats
            WHERE {where}
            GROUP BY {_OTHER_SITE_EXPR}
            ORDER BY n DESC
        """, params).fetchall()
        creator_rows = conn.execute(f"""
            SELECT {_OTHER_SITE_EXPR} AS site, channel, {_bucket_count_sql()} AS n
            FROM media_heartbeats
            WHERE {where}
            GROUP BY {_OTHER_SITE_EXPR}, channel
        """, params).fetchall()
        title_rows = conn.execute(f"""
            SELECT {_OTHER_SITE_EXPR} AS site, title, channel, {_bucket_count_sql()} AS n
            FROM media_heartbeats
            WHERE {where} AND title IS NOT NULL AND title != ''
            GROUP BY {_OTHER_SITE_EXPR}, title, channel
        """, params).fetchall()
        names = _media_display_names(conn, "other")
    creators_by_site = {}
    for row in creator_rows:
        creators_by_site.setdefault(row["site"], []).append(row)
    titles_by_site = {}
    for row in title_rows:
        titles_by_site.setdefault(row["site"], []).append(row)
    sites = []
    for row in site_rows:
        creators = sorted(
            creators_by_site.get(row["site"], []), key=lambda c: c["n"], reverse=True,
        )[:_SITE_TOP_N]
        titles = sorted(
            titles_by_site.get(row["site"], []), key=lambda c: c["n"], reverse=True,
        )[:_SITE_TOP_N]
        sites.append({
            "site": row["site"],
            "seconds": _seconds_from_count(row["n"]),
            "creators": [
                {
                    "channel": c["channel"],
                    "display_name": names.get(c["channel"]),
                    "seconds": _seconds_from_count(c["n"]),
                }
                for c in creators
            ],
            "titles": [
                {
                    "title": t["title"],
                    "channel": t["channel"],
                    "display_name": names.get(t["channel"]),
                    "seconds": _seconds_from_count(t["n"]),
                }
                for t in titles
            ],
        })
    return {"interval_seconds": HEARTBEAT_INTERVAL, "sites": sites}


@app.get("/stats/media/{platform}/sites", dependencies=[Depends(require_api_key)])
def media_stats_sites(
    platform: str,
    window: str = "today",
    include_passive: bool = True,
    user: Optional[str] = None,
):
    """Per-site totals for Other streaming, plus top titles and creators on
    each site. Other platforms have no site dimension."""
    _validate_media_platform(platform)
    if platform != "other":
        raise HTTPException(status_code=404, detail="sites breakdown is only available for other")
    return _other_sites_breakdown(_window_since(window), include_passive, user)


def _seconds_from_count(n: int) -> int:
    return n * HEARTBEAT_INTERVAL


@app.get("/settings/channel-links", dependencies=[Depends(require_api_key)])
def get_channel_links():
    with db() as conn:
        rows = conn.execute(
            "SELECT id, twitch_channel, youtube_channel FROM channel_links ORDER BY id"
        ).fetchall()
    return {
        "links": [
            {"id": r["id"], "twitch_channel": r["twitch_channel"], "youtube_channel": r["youtube_channel"]}
            for r in rows
        ]
    }


@app.post("/settings/channel-links", dependencies=[Depends(require_api_key)])
def add_channel_link(link: ChannelLink):
    tc = link.twitch_channel.lower()
    yc = link.youtube_channel.lower()
    with db() as conn:
        try:
            cursor = conn.execute(
                "INSERT INTO channel_links (twitch_channel, youtube_channel) VALUES (?, ?)",
                (tc, yc),
            )
            link_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            row = conn.execute(
                "SELECT id FROM channel_links WHERE twitch_channel = ? AND youtube_channel = ?",
                (tc, yc),
            ).fetchone()
            link_id = row["id"]
    return {"ok": True, "id": link_id}


@app.delete("/settings/channel-links/{link_id}", dependencies=[Depends(require_api_key)])
def delete_channel_link(link_id: int):
    with db() as conn:
        cur = conn.execute("DELETE FROM channel_links WHERE id = ?", (link_id,))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="link not found")
    return {"ok": True}


# ---------- Creator links (cross-platform author matching) ----------

@app.get("/settings/plex", dependencies=[Depends(require_api_key)])
def get_plex_config():
    """Return current Plex config. Token is masked (length only) — never sent
    to the browser in plaintext."""
    with db() as conn:
        row = conn.execute(
            "SELECT base_url, token, channel_from_studio FROM plex_config WHERE id = 1"
        ).fetchone()
    base_url = row["base_url"] if row else None
    token = row["token"] if row else None
    return {
        "base_url": base_url or "",
        "has_token": bool(token),
        "channel_from_studio": bool(row["channel_from_studio"]) if row else False,
        "configured": bool(base_url and token),
    }


@app.put("/settings/plex", dependencies=[Depends(require_api_key)])
def put_plex_config(cfg: PlexConfig):
    """Update Plex config. base_url must include scheme. Empty token preserves
    the stored one (the GET endpoint never returns the real token, so a UI
    re-save shouldn't have to retype it)."""
    base_url = (cfg.base_url or "").strip().rstrip("/") or None
    new_token = (cfg.token or "").strip() or None
    with db() as conn:
        if new_token is None:
            conn.execute(
                "UPDATE plex_config SET base_url = ?, channel_from_studio = ? WHERE id = 1",
                (base_url, 1 if cfg.channel_from_studio else 0),
            )
        else:
            conn.execute(
                "UPDATE plex_config SET base_url = ?, token = ?, channel_from_studio = ? "
                "WHERE id = 1",
                (base_url, new_token, 1 if cfg.channel_from_studio else 0),
            )
    return {"ok": True}


@app.delete("/settings/plex", dependencies=[Depends(require_api_key)])
def clear_plex_config():
    with db() as conn:
        conn.execute(
            "UPDATE plex_config SET base_url = NULL, token = NULL, channel_from_studio = 0 "
            "WHERE id = 1"
        )
    return {"ok": True}


@app.get("/settings/home-assistant", dependencies=[Depends(require_api_key)])
def get_home_assistant_config():
    """Return current Home Assistant config. Token and YouTube API key are
    masked (presence only)."""
    with db() as conn:
        row = conn.execute(
            "SELECT base_url, token, api_key FROM home_assistant_config WHERE id = 1"
        ).fetchone()
    base_url = row["base_url"] if row else None
    token = row["token"] if row else None
    return {
        "base_url": base_url or "",
        "has_token": bool(token),
        "has_api_key": bool(row["api_key"]) if row else False,
        "configured": bool(base_url and token),
    }


@app.put("/settings/home-assistant", dependencies=[Depends(require_api_key)])
def put_home_assistant_config(cfg: HomeAssistantConfig):
    """Update Home Assistant config. Empty token / api_key preserves the
    stored one."""
    base_url = (cfg.base_url or "").strip().rstrip("/") or None
    new_token = (cfg.token or "").strip() or None
    new_api_key = (cfg.api_key or "").strip() or None
    with db() as conn:
        if new_token is None and new_api_key is None:
            conn.execute(
                "UPDATE home_assistant_config SET base_url = ? WHERE id = 1",
                (base_url,),
            )
        elif new_token is None:
            conn.execute(
                "UPDATE home_assistant_config SET base_url = ?, api_key = ? WHERE id = 1",
                (base_url, new_api_key),
            )
        elif new_api_key is None:
            conn.execute(
                "UPDATE home_assistant_config SET base_url = ?, token = ? WHERE id = 1",
                (base_url, new_token),
            )
        else:
            conn.execute(
                "UPDATE home_assistant_config SET base_url = ?, token = ?, api_key = ? "
                "WHERE id = 1",
                (base_url, new_token, new_api_key),
            )
    return {"ok": True}


@app.delete("/settings/home-assistant", dependencies=[Depends(require_api_key)])
def clear_home_assistant_config():
    with db() as conn:
        conn.execute(
            "UPDATE home_assistant_config SET base_url = NULL, token = NULL, "
            "api_key = NULL WHERE id = 1"
        )
    return {"ok": True}


@app.get("/settings/home-assistant/entity-users", dependencies=[Depends(require_api_key)])
def list_home_assistant_entity_users():
    """List every configured HA entity → YouTube user mapping."""
    with db() as conn:
        rows = conn.execute(
            "SELECT entity_id, youtube_user FROM home_assistant_entity_users "
            "ORDER BY entity_id"
        ).fetchall()
    return {
        "mappings": [
            {"entity_id": r["entity_id"], "youtube_user": r["youtube_user"]}
            for r in rows
        ]
    }


@app.post("/settings/home-assistant/entity-users", dependencies=[Depends(require_api_key)])
def add_home_assistant_entity_user(mapping: HomeAssistantEntityUser):
    """Upsert a single entity → user mapping. Overwrites the existing user
    for that entity_id (an entity has exactly one owner)."""
    with db() as conn:
        conn.execute(
            "INSERT INTO home_assistant_entity_users (entity_id, youtube_user) "
            "VALUES (?, ?) ON CONFLICT(entity_id) DO UPDATE SET youtube_user = excluded.youtube_user",
            (mapping.entity_id, mapping.youtube_user.lower()),
        )
    return {"ok": True}


@app.delete("/settings/home-assistant/entity-users/{entity_id}",
            dependencies=[Depends(require_api_key)])
def delete_home_assistant_entity_user(entity_id: str):
    with db() as conn:
        cur = conn.execute(
            "DELETE FROM home_assistant_entity_users WHERE entity_id = ?",
            (entity_id,),
        )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="mapping not found")
    return {"ok": True}


@app.post("/settings/home-assistant/test", dependencies=[Depends(require_api_key)])
def test_home_assistant_config():
    """Fetch /api/states and report how many media_player entities are on
    YouTube right now."""
    import home_assistant_poller
    with db() as conn:
        row = conn.execute(
            "SELECT base_url, token FROM home_assistant_config WHERE id = 1"
        ).fetchone()
    if not row or not row["base_url"] or not row["token"]:
        raise HTTPException(status_code=400, detail="Home Assistant not configured")
    try:
        states = home_assistant_poller._fetch_states(row["base_url"], row["token"])
        rows = home_assistant_poller._rows_from_states(states, int(time.time()))
        return {"ok": True, "youtube_sessions": len(rows)}
    except Exception as err:
        raise HTTPException(status_code=502, detail=f"Home Assistant unreachable: {err}")


@app.post("/settings/plex/test", dependencies=[Depends(require_api_key)])
def test_plex_config():
    """Hit the saved server's /status/sessions endpoint and report success or
    the upstream error so users can debug their URL / token quickly."""
    import plex_poller
    with db() as conn:
        row = conn.execute(
            "SELECT base_url, token FROM plex_config WHERE id = 1"
        ).fetchone()
    if not row or not row["base_url"] or not row["token"]:
        raise HTTPException(status_code=400, detail="Plex not configured")
    try:
        payload = plex_poller._fetch_sessions(row["base_url"], row["token"])
        container = payload.get("MediaContainer", {}) if isinstance(payload, dict) else {}
        sessions = len(container.get("Metadata", []) or [])
        return {"ok": True, "sessions": sessions}
    except Exception as err:
        raise HTTPException(status_code=502, detail=f"Plex unreachable: {err}")


@app.get("/settings/other-sites", dependencies=[Depends(require_api_key)])
def list_other_sites():
    """Opt-in domains tracked as Other streaming. The extension mirrors this
    list and asks Chrome for host access per domain."""
    with db() as conn:
        rows = conn.execute(
            "SELECT domain, created_at FROM other_sites ORDER BY domain"
        ).fetchall()
    return {
        "sites": [{"domain": r["domain"], "created_at": r["created_at"]} for r in rows]
    }


@app.post("/settings/other-sites", dependencies=[Depends(require_api_key)])
def add_other_site(body: OtherSiteIn):
    domain = _require_other_site(body.domain)
    with db() as conn:
        conn.execute(
            "INSERT INTO other_sites (domain, created_at) VALUES (?, ?) "
            "ON CONFLICT(domain) DO NOTHING",
            (domain, int(time.time())),
        )
    return {"ok": True, "domain": domain}


@app.delete("/settings/other-sites/{domain}", dependencies=[Depends(require_api_key)])
def delete_other_site(domain: str):
    domain = _require_other_site(domain)
    with db() as conn:
        cur = conn.execute("DELETE FROM other_sites WHERE domain = ?", (domain,))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="site not in the list")
    return {"ok": True, "domain": domain}


@app.get("/settings/creator-links", dependencies=[Depends(require_api_key)])
def get_creator_links():
    """All creator groups with their per-platform channel aliases."""
    with db() as conn:
        groups = conn.execute(
            "SELECT id, label FROM creator_groups ORDER BY label"
        ).fetchall()
        aliases = conn.execute(
            "SELECT id, group_id, platform, channel FROM creator_aliases ORDER BY platform, channel"
        ).fetchall()
    by_group = {}
    for a in aliases:
        by_group.setdefault(a["group_id"], []).append(
            {"id": a["id"], "platform": a["platform"], "channel": a["channel"]}
        )
    return {
        "groups": [
            {"id": g["id"], "label": g["label"], "members": by_group.get(g["id"], [])}
            for g in groups
        ]
    }


@app.post("/settings/creator-links", dependencies=[Depends(require_api_key)])
def add_creator_alias(alias: CreatorAlias):
    """Add a platform channel to a creator group (creating the group by label
    if needed). A channel can belong to only one creator."""
    channel = alias.channel.lower()
    with db() as conn:
        grp = conn.execute(
            "SELECT id FROM creator_groups WHERE label = ?", (alias.label,)
        ).fetchone()
        group_id = grp["id"] if grp else _create_creator_group(conn, alias.label)
        try:
            cur = conn.execute(
                "INSERT INTO creator_aliases (group_id, platform, channel) VALUES (?, ?, ?)",
                (group_id, alias.platform, channel),
            )
            alias_id = cur.lastrowid
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=409,
                detail=f"{alias.platform}:{channel} is already linked to a creator",
            )
    return {"ok": True, "group_id": group_id, "alias_id": alias_id}


@app.delete("/settings/creator-links/alias/{alias_id}", dependencies=[Depends(require_api_key)])
def delete_creator_alias(alias_id: int):
    """Remove a single channel alias. Removes the group too if it becomes empty."""
    with db() as conn:
        row = conn.execute(
            "SELECT group_id FROM creator_aliases WHERE id = ?", (alias_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="alias not found")
        group_id = row["group_id"]
        conn.execute("DELETE FROM creator_aliases WHERE id = ?", (alias_id,))
        remaining = conn.execute(
            "SELECT COUNT(*) AS n FROM creator_aliases WHERE group_id = ?", (group_id,)
        ).fetchone()["n"]
        if remaining == 0:
            conn.execute("DELETE FROM creator_groups WHERE id = ?", (group_id,))
    return {"ok": True}


@app.delete("/settings/creator-links/group/{group_id}", dependencies=[Depends(require_api_key)])
def delete_creator_group(group_id: int):
    with db() as conn:
        cur = conn.execute("DELETE FROM creator_groups WHERE id = ?", (group_id,))
        conn.execute("DELETE FROM creator_aliases WHERE group_id = ?", (group_id,))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="creator not found")
    return {"ok": True}


class BulkCreatorAlias(BaseModel):
    platform: str = Field(..., pattern=_CREATOR_PLATFORM_PATTERN)
    channel: str = Field(..., min_length=1, max_length=128)


class BulkCreatorGroup(BaseModel):
    label: str = Field(..., min_length=1, max_length=128)
    aliases: list[BulkCreatorAlias] = Field(default_factory=list)


class BulkCreatorPayload(BaseModel):
    groups: list[BulkCreatorGroup]


@app.post("/settings/creator-links/bulk", dependencies=[Depends(require_api_key)])
def bulk_import_creator_links(payload: BulkCreatorPayload):
    """Bulk import creator groups and their per-platform aliases.

    Idempotent: existing groups (by label) are reused; aliases already linked
    to any creator are skipped. Returns per-group counts so the UI can show
    what was added vs. skipped.
    """
    added_groups = 0
    added_aliases = 0
    skipped_aliases = 0
    details = []
    with db() as conn:
        for g in payload.groups:
            grp = conn.execute(
                "SELECT id FROM creator_groups WHERE label = ?", (g.label,)
            ).fetchone()
            if grp:
                group_id = grp["id"]
                created = False
            else:
                group_id = _create_creator_group(conn, g.label)
                created = True
                added_groups += 1
            grp_added = 0
            grp_skipped = []
            for a in g.aliases:
                channel = a.channel.lower()
                try:
                    conn.execute(
                        "INSERT INTO creator_aliases (group_id, platform, channel) "
                        "VALUES (?, ?, ?)",
                        (group_id, a.platform, channel),
                    )
                    grp_added += 1
                    added_aliases += 1
                except sqlite3.IntegrityError:
                    grp_skipped.append(f"{a.platform}:{channel}")
                    skipped_aliases += 1
            details.append({
                "label": g.label,
                "group_created": created,
                "aliases_added": grp_added,
                "aliases_skipped": grp_skipped,
            })
    return {
        "ok": True,
        "groups_created": added_groups,
        "aliases_added": added_aliases,
        "aliases_skipped": skipped_aliases,
        "details": details,
    }


USER_ACCOUNT_PLATFORMS = (
    ("twitch", "twitch_user"),
    ("youtube", "youtube_user"),
    ("x", "x_user"),
    ("facebook", "facebook_user"),
    ("instagram", "instagram_user"),
    ("plex", "plex_user"),
    ("mobile-android", "media_user"),
)


def _load_account_handles(conn):
    """Return {account_id: [{'id','platform','handle'}, ...]}."""
    out = {}
    for r in conn.execute(
        "SELECT id, account_id, platform, handle FROM user_account_handles "
        "ORDER BY account_id, platform, id"
    ):
        out.setdefault(r["account_id"], []).append({
            "id": r["id"],
            "platform": r["platform"],
            "handle": r["handle"],
        })
    return out


def _account_to_dict(row, handles):
    """Build the response shape. Includes `handles` list plus legacy
    <platform>_user fields (first handle each) for existing clients."""
    per_platform = {}
    for h in handles:
        per_platform.setdefault(h["platform"], []).append(h["handle"])
    d = {
        "id": row["id"],
        "label": row["label"],
        "handles": handles,
    }
    for platform, col in USER_ACCOUNT_PLATFORMS:
        vals = per_platform.get(platform, [])
        d[col] = vals[0] if vals else None
    return d


@app.get("/settings/user-accounts", dependencies=[Depends(require_api_key)])
def get_user_accounts():
    with db() as conn:
        rows = conn.execute("SELECT id, label FROM user_accounts ORDER BY id").fetchall()
        handles_by_acct = _load_account_handles(conn)
    return {"accounts": [
        _account_to_dict(r, handles_by_acct.get(r["id"], []))
        for r in rows
    ]}


def _insert_handle(conn, account_id: int, platform: str, handle: str):
    """Insert one handle. Returns 'added' | 'exists_same' | 'exists_other'.

    'exists_same': already linked to this account, no-op.
    'exists_other': handle owned by a different account; not moved.
    """
    try:
        conn.execute(
            "INSERT INTO user_account_handles (account_id, platform, handle) "
            "VALUES (?, ?, ?)",
            (account_id, platform, handle),
        )
        return "added"
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT account_id FROM user_account_handles "
            "WHERE platform = ? AND handle = ?",
            (platform, handle),
        ).fetchone()
        return "exists_same" if row and row["account_id"] == account_id else "exists_other"


@app.post("/settings/user-accounts", dependencies=[Depends(require_api_key)])
def add_user_account(account: UserAccount):
    handles = {
        "twitch": account.twitch_user.lower() if account.twitch_user else None,
        "youtube": account.youtube_user.lower() if account.youtube_user else None,
        "x": account.x_user.lower() if account.x_user else None,
        "facebook": account.facebook_user.lower() if account.facebook_user else None,
        "instagram": account.instagram_user.lower() if account.instagram_user else None,
        "plex": account.plex_user.lower() if account.plex_user else None,
        "mobile-android": account.media_user.lower() if account.media_user else None,
    }
    if not any(handles.values()):
        raise HTTPException(
            status_code=400,
            detail="at least one platform handle required",
        )
    with db() as conn:
        existing = conn.execute(
            "SELECT id FROM user_accounts WHERE label = ?", (account.label,),
        ).fetchone()
        if existing:
            account_id = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO user_accounts (label) VALUES (?)", (account.label,),
            )
            account_id = cur.lastrowid
        conflicts = []
        for platform, handle in handles.items():
            if not handle:
                continue
            status = _insert_handle(conn, account_id, platform, handle)
            if status == "exists_other":
                conflicts.append({"platform": platform, "handle": handle})
    return {"ok": True, "id": account_id, "conflicts": conflicts}


@app.delete("/settings/user-accounts/{account_id}", dependencies=[Depends(require_api_key)])
def delete_user_account(account_id: int):
    with db() as conn:
        cur = conn.execute("DELETE FROM user_accounts WHERE id = ?", (account_id,))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="account not found")
    return {"ok": True}


@app.delete("/settings/user-accounts/handles/{handle_id}",
            dependencies=[Depends(require_api_key)])
def delete_user_account_handle(handle_id: int):
    with db() as conn:
        cur = conn.execute(
            "DELETE FROM user_account_handles WHERE id = ?", (handle_id,),
        )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="handle not found")
    return {"ok": True}


@app.post("/settings/user-accounts/auto-link", dependencies=[Depends(require_api_key)])
def auto_link_user_accounts():
    """
    Detect Twitch+YouTube account pairs that came from the same Chrome extension
    install (same client_id) and add them to user_accounts. Idempotent — pairs
    already linked are skipped.
    """
    with db() as conn:
        pairs = conn.execute("""
            SELECT DISTINCT h.twitch_user, y.youtube_user
            FROM heartbeats h
            JOIN youtube_heartbeats y ON h.client_id = y.client_id
            WHERE h.twitch_user IS NOT NULL AND y.youtube_user IS NOT NULL
        """).fetchall()

        created = 0
        skipped = 0
        for row in pairs:
            tw = row["twitch_user"]
            yt = row["youtube_user"]
            label = f"Auto: {tw} / {yt}"
            existing = conn.execute(
                "SELECT id FROM user_accounts WHERE label = ?", (label,),
            ).fetchone()
            if existing:
                account_id = existing["id"]
            else:
                cur = conn.execute(
                    "INSERT INTO user_accounts (label) VALUES (?)", (label,),
                )
                account_id = cur.lastrowid
            tw_status = _insert_handle(conn, account_id, "twitch", tw)
            yt_status = _insert_handle(conn, account_id, "youtube", yt)
            if tw_status == "added" or yt_status == "added":
                created += 1
            else:
                skipped += 1
    return {"ok": True, "created": created, "skipped": skipped, "total_pairs": len(pairs)}


@app.get("/stats/today", dependencies=[Depends(require_api_key)])
def stats_today(include_passive: bool = True, user: Optional[str] = None):
    """Total watch time today (server local time) per channel."""
    midnight = _local_midnight()
    return _stats_since(midnight, include_passive, user)


@app.get("/stats/week", dependencies=[Depends(require_api_key)])
def stats_week(include_passive: bool = True, user: Optional[str] = None):
    """Last 7 days, per channel."""
    since = int(time.time()) - 7 * 86400
    return _stats_since(since, include_passive, user)


@app.get("/stats/month", dependencies=[Depends(require_api_key)])
def stats_month(include_passive: bool = True, user: Optional[str] = None):
    """Last 30 days (rolling), per channel."""
    since = int(time.time()) - 30 * 86400
    return _stats_since(since, include_passive, user)


@app.get("/stats/all", dependencies=[Depends(require_api_key)])
def stats_all(include_passive: bool = True, user: Optional[str] = None):
    return _stats_since(0, include_passive, user)


@app.get("/stats/daily", dependencies=[Depends(require_api_key)])
def stats_daily(days: int = 30, include_passive: bool = True, user: Optional[str] = None):
    """Watch time per day for the last N days."""
    since = int(time.time()) - days * 86400
    state_filter = "" if include_passive else "AND state = 'active'"
    user_sql, user_params = _user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT
                wt_local_day(ts) AS day,
                {_bucket_count_sql()} AS n
            FROM heartbeats
            WHERE ts >= ? {state_filter} {user_sql}
            GROUP BY day
            ORDER BY day ASC
        """, (since, *user_params)).fetchall()
        day_map = {r["day"]: r["n"] for r in rows}
        for day, n in _rollup_days(conn, "heartbeat_daily", since, include_passive, user).items():
            day_map[day] = day_map.get(day, 0) + n
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "days": [
            {"day": day, "seconds": _seconds_from_count(day_map[day])}
            for day in sorted(day_map)
        ],
    }


@app.get("/stats/top_channel", dependencies=[Depends(require_api_key)])
def stats_top_channel(window: str = "today", user: Optional[str] = None, platform: str = "twitch"):
    """Single channel name + seconds for the given window. platform: twitch|youtube|merged."""
    since = _window_since(window)
    with db() as conn:
        if platform == "youtube":
            yt_sql, yt_params = _yt_user_clause(user)
            rows = conn.execute(f"""
                SELECT channel, {_bucket_count_sql()} AS n
                FROM youtube_heartbeats
                WHERE ts >= ? {yt_sql}
                GROUP BY channel
            """, (since, *yt_params)).fetchall()
            counts = _merge_counts(rows, _rollup_channels(
                conn, "youtube_heartbeat_daily", since, True, user,
            ))
            return _top_from_counts(counts)
        if platform == "merged":
            tw_user, yt_user = _resolve_merged_user(conn, user)
            tw_sql, tw_params = _user_clause(tw_user)
            yt_sql, yt_params = _yt_user_clause(yt_user)
            # Top channel on either Twitch or YouTube (not the sum, and not
            # the other platforms) — same comparison as before, plus rollups.
            tw_rows = conn.execute(f"""
                SELECT channel, {_bucket_count_sql()} AS n FROM heartbeats
                WHERE ts >= ? {tw_sql}
                GROUP BY channel
            """, (since, *tw_params)).fetchall()
            yt_rows = conn.execute(f"""
                SELECT channel, {_bucket_count_sql()} AS n FROM youtube_heartbeats
                WHERE ts >= ? {yt_sql}
                GROUP BY channel
            """, (since, *yt_params)).fetchall()
            tw_top = _top_from_counts(_merge_counts(tw_rows, _rollup_channels(
                conn, "heartbeat_daily", since, True, tw_user,
            )))
            yt_top = _top_from_counts(_merge_counts(yt_rows, _rollup_channels(
                conn, "youtube_heartbeat_daily", since, True, yt_user,
            )))
            if tw_top["seconds"] == 0 and yt_top["seconds"] == 0:
                return {"channel": None, "seconds": 0}
            return tw_top if tw_top["seconds"] >= yt_top["seconds"] else yt_top
        # Default: twitch
        user_sql, user_params = _user_clause(user)
        rows = conn.execute(f"""
            SELECT channel, {_bucket_count_sql()} AS n
            FROM heartbeats
            WHERE ts >= ? {user_sql}
            GROUP BY channel
        """, (since, *user_params)).fetchall()
        counts = _merge_counts(rows, _rollup_channels(
            conn, "heartbeat_daily", since, True, user,
        ))
        return _top_from_counts(counts)


@app.get("/stats/total", dependencies=[Depends(require_api_key)])
def stats_total(window: str = "today", user: Optional[str] = None, platform: str = "twitch"):
    """Total seconds in a window. platform: twitch|youtube|merged."""
    since = _window_since(window)
    with db() as conn:
        if platform == "youtube":
            yt_sql, yt_params = _yt_user_clause(user)
            row = conn.execute(f"""
                SELECT {_bucket_count_sql()} AS n FROM youtube_heartbeats
                WHERE ts >= ? {yt_sql}
            """, (since, *yt_params)).fetchone()
            n = row["n"] + _rollup_total(conn, "youtube_heartbeat_daily", since, True, user)
            return {"window": window, "seconds": _seconds_from_count(n)}
        if platform == "merged":
            tw_user, yt_user = _resolve_merged_user(conn, user)
            tw_sql, tw_params = _user_clause(tw_user)
            yt_sql, yt_params = _yt_user_clause(yt_user)
            tw_row = conn.execute(f"""
                SELECT {_bucket_count_sql()} AS n FROM heartbeats
                WHERE ts >= ? {tw_sql}
            """, (since, *tw_params)).fetchone()
            yt_row = conn.execute(f"""
                SELECT {_bucket_count_sql()} AS n FROM youtube_heartbeats
                WHERE ts >= ? {yt_sql}
            """, (since, *yt_params)).fetchone()
            tw_n = tw_row["n"] + _rollup_total(conn, "heartbeat_daily", since, True, tw_user)
            yt_n = yt_row["n"] + _rollup_total(conn, "youtube_heartbeat_daily", since, True, yt_user)
            total = _seconds_from_count(tw_n) + _seconds_from_count(yt_n)
            return {"window": window, "seconds": total}
        # Default: twitch
        user_sql, user_params = _user_clause(user)
        row = conn.execute(f"""
            SELECT {_bucket_count_sql()} AS n FROM heartbeats
            WHERE ts >= ? {user_sql}
        """, (since, *user_params)).fetchone()
        n = row["n"] + _rollup_total(conn, "heartbeat_daily", since, True, user)
        return {"window": window, "seconds": _seconds_from_count(n)}


@app.get("/stats/now", dependencies=[Depends(require_api_key)])
def stats_now(user: Optional[str] = None, platform: str = "twitch"):
    """Most recent heartbeat in last 120s, or {'now': None}. platform: twitch|youtube|merged."""
    cutoff = int(time.time()) - 120
    with db() as conn:
        if platform == "youtube":
            yt_sql, yt_params = _yt_user_clause(user)
            row = conn.execute(f"""
                SELECT ts, channel, title, youtube_user
                FROM youtube_heartbeats
                WHERE ts >= ? AND state = 'active' {yt_sql}
                ORDER BY ts DESC
                LIMIT 1
            """, (cutoff, *yt_params)).fetchone()
            if not row:
                return {"now": None}
            return {
                "ts": row["ts"],
                "channel": row["channel"],
                "category": None,
                "title": row["title"],
                "twitch_user": row["youtube_user"],
            }
        if platform == "merged":
            users = _resolve_user_handles(conn, user)
            tw_sql, tw_params = _user_clause(users["twitch"])
            yt_sql, yt_params = _yt_user_clause(users["youtube"])
            candidates = []
            tw_row = conn.execute(f"""
                SELECT ts, channel, category, title, twitch_user
                FROM heartbeats WHERE ts >= ? {tw_sql}
                ORDER BY ts DESC LIMIT 1
            """, (cutoff, *tw_params)).fetchone()
            if tw_row:
                candidates.append({
                    "ts": tw_row["ts"],
                    "platform": "twitch",
                    "channel": tw_row["channel"],
                    "category": tw_row["category"],
                    "title": tw_row["title"],
                    "twitch_user": tw_row["twitch_user"],
                })
            yt_row = conn.execute(f"""
                SELECT ts, channel, title, youtube_user
                FROM youtube_heartbeats
                WHERE ts >= ? AND state = 'active' {yt_sql}
                ORDER BY ts DESC LIMIT 1
            """, (cutoff, *yt_params)).fetchone()
            if yt_row:
                candidates.append({
                    "ts": yt_row["ts"],
                    "platform": "youtube",
                    "channel": yt_row["channel"],
                    "category": None,
                    "title": yt_row["title"],
                    "twitch_user": yt_row["youtube_user"],
                })
            for p in sorted(MEDIA_PLATFORMS):
                m_sql, m_params = _media_user_clause(users.get(p))
                m_row = conn.execute(f"""
                    SELECT ts, channel, title, media_user, display_name, site
                    FROM media_heartbeats
                    WHERE platform = ? AND ts >= ? AND state = 'active' {m_sql}
                    ORDER BY ts DESC LIMIT 1
                """, (p, cutoff, *m_params)).fetchone()
                if m_row:
                    candidates.append({
                        "ts": m_row["ts"],
                        "platform": p,
                        "channel": m_row["channel"],
                        "category": None,
                        "title": m_row["title"],
                        "twitch_user": m_row["media_user"],
                        "display_name": m_row["display_name"],
                        "site": m_row["site"],
                    })
            if not candidates:
                return {"now": None}
            return max(candidates, key=lambda c: c["ts"])
        # Default: twitch
        user_sql, user_params = _user_clause(user)
        row = conn.execute(f"""
            SELECT ts, channel, category, title, twitch_user
            FROM heartbeats
            WHERE ts >= ? {user_sql}
            ORDER BY ts DESC
            LIMIT 1
        """, (cutoff, *user_params)).fetchone()
    if not row:
        return {"now": None}
    return {
        "ts": row["ts"],
        "channel": row["channel"],
        "category": row["category"],
        "title": row["title"],
        "twitch_user": row["twitch_user"],
    }


@app.get("/stats/channel", dependencies=[Depends(require_api_key)])
def stats_channel(channel: str, window: str = "today", user: Optional[str] = None, platform: str = "twitch"):
    """Seconds watched for a specific channel in a window. platform: twitch|youtube|merged."""
    since = _window_since(window)
    with db() as conn:
        if platform == "youtube":
            yt_sql, yt_params = _yt_user_clause(user)
            row = conn.execute(f"""
                SELECT {_bucket_count_sql()} AS n FROM youtube_heartbeats
                WHERE ts >= ? AND channel = ? {yt_sql}
            """, (since, channel, *yt_params)).fetchone()
            n = row["n"] + _rollup_channels(
                conn, "youtube_heartbeat_daily", since, True, user,
            ).get(channel, 0)
            return {"channel": channel, "window": window, "seconds": _seconds_from_count(n)}
        if platform == "merged":
            tw_user, yt_user = _resolve_merged_user(conn, user)
            tw_sql, tw_params = _user_clause(tw_user)
            yt_sql, yt_params = _yt_user_clause(yt_user)
            tw_row = conn.execute(f"""
                SELECT {_bucket_count_sql()} AS n FROM heartbeats
                WHERE ts >= ? AND channel = ? {tw_sql}
            """, (since, channel, *tw_params)).fetchone()
            yt_row = conn.execute(f"""
                SELECT {_bucket_count_sql()} AS n FROM youtube_heartbeats
                WHERE ts >= ? AND channel = ? {yt_sql}
            """, (since, channel, *yt_params)).fetchone()
            tw_n = tw_row["n"] + _rollup_channels(
                conn, "heartbeat_daily", since, True, tw_user,
            ).get(channel, 0)
            yt_n = yt_row["n"] + _rollup_channels(
                conn, "youtube_heartbeat_daily", since, True, yt_user,
            ).get(channel, 0)
            total = _seconds_from_count(tw_n) + _seconds_from_count(yt_n)
            return {"channel": channel, "window": window, "seconds": total}
        # Default: twitch
        user_sql, user_params = _user_clause(user)
        row = conn.execute(f"""
            SELECT {_bucket_count_sql()} AS n FROM heartbeats
            WHERE ts >= ? AND channel = ? {user_sql}
        """, (since, channel, *user_params)).fetchone()
        n = row["n"] + _rollup_channels(
            conn, "heartbeat_daily", since, True, user,
        ).get(channel, 0)
        return {"channel": channel, "window": window, "seconds": _seconds_from_count(n)}


@app.get("/stats/merged/channels", dependencies=[Depends(require_api_key)])
def merged_channels(window: str = "today", include_passive: bool = True, user: Optional[str] = None):
    """Per-creator watch time rolled up across every platform.

    Channels linked via creator-links collapse into one row; unlinked channels
    are their own row. `user` is a user_accounts label that filters every
    platform by its corresponding handle (twitch_user, youtube_user, x_user,
    facebook_user, instagram_user, plex_user).
    """
    since = _window_since(window)
    with db() as conn:
        users = _resolve_user_handles(conn, user)
        counts = _platform_channel_seconds(conn, since, users, include_passive)
        alias_rows = conn.execute(
            "SELECT group_id, platform, channel FROM creator_aliases"
        ).fetchall()
        labels = {g["id"]: g["label"] for g in conn.execute("SELECT id, label FROM creator_groups")}
        media_names = _media_display_names(conn)

    alias_to_group = {(a["platform"], a["channel"]): a["group_id"] for a in alias_rows}
    groups = {}
    for (platform, channel), n in counts.items():
        seconds = _seconds_from_count(n)
        # Label rows by the raw channel handle so browser-tracked and
        # phone-resolved entries read identically (and match what the
        # creator-links settings UI lists). The friendly display_name is still
        # attached per-member below for reference.
        display = channel
        gid = alias_to_group.get((platform, channel))
        if gid is not None:
            key = ("group", gid)
            label = labels.get(gid, display)
        else:
            key = ("single", platform, channel)
            label = display
        row = groups.get(key)
        if row is None:
            row = {"label": label, "seconds": 0, "members": []}
            groups[key] = row
        row["seconds"] += seconds
        row["members"].append({
            "platform": platform,
            "channel": channel,
            "display_name": media_names.get((platform, channel)),
            "seconds": seconds,
        })

    rows = list(groups.values())
    for row in rows:
        row["members"].sort(key=lambda m: m["seconds"], reverse=True)
        row["platforms"] = sorted({m["platform"] for m in row["members"]})
        primary = row["members"][0]
        row["primary"] = {"platform": primary["platform"], "channel": primary["channel"]}
    rows.sort(key=lambda r: r["seconds"], reverse=True)
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "total_seconds": sum(r["seconds"] for r in rows),
        "rows": rows,
    }


@app.get("/stats/merged/daily", dependencies=[Depends(require_api_key)])
def merged_daily(days: int = 30, include_passive: bool = True, user: Optional[str] = None):
    """Combined watch time per day across every platform."""
    since = int(time.time()) - days * 86400
    state_filter = "" if include_passive else "AND state = 'active'"
    day_map = {}
    with db() as conn:
        users = _resolve_user_handles(conn, user)
        tw_sql, tw_params = _user_clause(users["twitch"])
        for r in conn.execute(f"""
            SELECT wt_local_day(ts) AS day, {_bucket_count_sql()} AS n
            FROM heartbeats WHERE ts >= ? {state_filter} {tw_sql} GROUP BY day
        """, (since, *tw_params)):
            day_map[r["day"]] = day_map.get(r["day"], 0) + r["n"]
        for day, n in _rollup_days(
            conn, "heartbeat_daily", since, include_passive, users["twitch"],
        ).items():
            day_map[day] = day_map.get(day, 0) + n
        yt_sql, yt_params = _yt_user_clause(users["youtube"])
        for r in conn.execute(f"""
            SELECT wt_local_day(ts) AS day, {_bucket_count_sql()} AS n
            FROM youtube_heartbeats WHERE ts >= ? {state_filter} {yt_sql} GROUP BY day
        """, (since, *yt_params)):
            day_map[r["day"]] = day_map.get(r["day"], 0) + r["n"]
        for day, n in _rollup_days(
            conn, "youtube_heartbeat_daily", since, include_passive, users["youtube"],
        ).items():
            day_map[day] = day_map.get(day, 0) + n
        for p in sorted(MEDIA_PLATFORMS):
            m_sql, m_params = _media_user_clause(users.get(p))
            for r in conn.execute(f"""
                SELECT wt_local_day(ts) AS day, {_bucket_count_sql()} AS n
                FROM media_heartbeats WHERE platform = ? AND ts >= ?
                {state_filter} {m_sql} GROUP BY day
            """, (p, since, *m_params)):
                day_map[r["day"]] = day_map.get(r["day"], 0) + r["n"]
            for day, n in _rollup_days(
                conn, "media_heartbeat_daily", since, include_passive, users.get(p),
                "AND platform = ?", (p,),
            ).items():
                day_map[day] = day_map.get(day, 0) + n
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "days": [
            {"day": d, "seconds": _seconds_from_count(day_map[d])}
            for d in sorted(day_map)
        ],
    }


@app.get("/stats/users", dependencies=[Depends(require_api_key)])
def stats_users():
    """Distinct twitch_user values with last activity and heartbeat count.
    NULL is reported as 'anonymous'. Ordered by last_ts DESC."""
    with db() as conn:
        rows = conn.execute("""
            SELECT
                COALESCE(twitch_user, 'anonymous') AS user,
                MAX(ts) AS last_ts,
                COUNT(*) AS count
            FROM heartbeats
            GROUP BY COALESCE(twitch_user, 'anonymous')
        """).fetchall()
        extra = conn.execute("""
            SELECT
                CASE WHEN user_key = '' THEN 'anonymous' ELSE user_key END AS user,
                MAX(day_start) AS last_ts,
                SUM(n) AS count
            FROM heartbeat_daily
            GROUP BY user_key
        """).fetchall()
    merged = {}
    for row in list(rows) + list(extra):
        cur = merged.get(row["user"])
        if cur is None:
            merged[row["user"]] = {
                "user": row["user"], "last_ts": row["last_ts"], "count": row["count"],
            }
        else:
            cur["count"] += row["count"]
            cur["last_ts"] = max(cur["last_ts"], row["last_ts"])
    return {"users": sorted(merged.values(), key=lambda u: u["last_ts"], reverse=True)}


@app.get("/stats/categories", dependencies=[Depends(require_api_key)])
def stats_categories(window: str = "today", user: Optional[str] = None, platform: str = "twitch"):
    """Top 10 categories by seconds in window. platform: twitch|youtube|merged.

    YouTube heartbeats have no category column, so youtube returns empty.
    Merged returns Twitch categories only (YouTube has none to merge).
    """
    if platform == "youtube":
        return {"categories": []}
    since = _window_since(window)
    with db() as conn:
        if platform == "merged":
            tw_user, _ = _resolve_merged_user(conn, user)
            user_sql, user_params = _user_clause(tw_user)
        else:
            user_sql, user_params = _user_clause(user)
        rows = conn.execute(f"""
            SELECT category, {_bucket_count_sql()} AS n
            FROM heartbeats
            WHERE ts >= ? AND category IS NOT NULL {user_sql}
            GROUP BY category
        """, (since, *user_params)).fetchall()
        counts = {r["category"]: r["n"] for r in rows}
        who = tw_user if platform == "merged" else user
        for cat, n in _rollup_categories(conn, since, who).items():
            counts[cat] = counts.get(cat, 0) + n
        ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:10]
    return {
        "categories": [
            {"category": cat, "seconds": _seconds_from_count(n)}
            for cat, n in ranked
        ]
    }


@app.get("/stats/recent", dependencies=[Depends(require_api_key)])
def stats_recent(limit: int = 5, user: Optional[str] = None):
    """Last N distinct channels with their last-watched timestamp."""
    limit = max(1, min(limit, 50))
    user_sql, user_params = _user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT channel, MAX(ts) AS last_ts
            FROM heartbeats
            WHERE 1=1 {user_sql}
            GROUP BY channel
            ORDER BY last_ts DESC
            LIMIT ?
        """, (*user_params, limit)).fetchall()
    return {
        "recent": [
            {"channel": r["channel"], "last_ts": r["last_ts"]}
            for r in rows
        ]
    }


# ---------- Helpers ----------

def _build_user_clause(col: str, user):
    """Filter fragment for a *_user column.

    Accepts: None -> no filter; 'anonymous' -> IS NULL; str -> equality;
    list/tuple -> IN(...) (empty list == no filter).
    """
    if user is None:
        return "", ()
    if isinstance(user, (list, tuple)):
        vals = [v for v in user if v]
        if not vals:
            return "", ()
        placeholders = ",".join("?" for _ in vals)
        return f"AND {col} IN ({placeholders})", tuple(vals)
    if user == "anonymous":
        return f"AND {col} IS NULL", ()
    return f"AND {col} = ?", (user,)


def _user_clause(user):
    return _build_user_clause("twitch_user", user)


def _user_key_clause(user):
    """Same filters as `_build_user_clause`, for daily summaries where a
    missing account is stored as '' rather than NULL."""
    if user is None:
        return "", ()
    if isinstance(user, (list, tuple)):
        vals = [v for v in user if v]
        if not vals:
            return "", ()
        placeholders = ",".join("?" for _ in vals)
        return f"AND user_key IN ({placeholders})", tuple(vals)
    if user == "anonymous":
        return "AND user_key = ''", ()
    return "AND user_key = ?", (user,)


def _rollup_filter(include_passive, user):
    state_sql = "" if include_passive else "AND state = 'active'"
    user_sql, user_params = _user_key_clause(user)
    return state_sql, user_sql, user_params


def _rollup_channels(conn, table, since, include_passive, user, extra_sql="", extra_params=()):
    state_sql, user_sql, user_params = _rollup_filter(include_passive, user)
    rows = conn.execute(
        f"""
        SELECT channel, SUM(n) AS n
        FROM {table}
        WHERE day_start >= ? {state_sql} {user_sql} {extra_sql}
        GROUP BY channel
        """,
        (since, *user_params, *extra_params),
    ).fetchall()
    return {r["channel"]: r["n"] for r in rows}


def _rollup_days(conn, table, since, include_passive, user, extra_sql="", extra_params=()):
    state_sql, user_sql, user_params = _rollup_filter(include_passive, user)
    rows = conn.execute(
        f"""
        SELECT day, SUM(n) AS n
        FROM {table}
        WHERE day_start >= ? {state_sql} {user_sql} {extra_sql}
        GROUP BY day
        """,
        (since, *user_params, *extra_params),
    ).fetchall()
    return {r["day"]: r["n"] for r in rows}


def _rollup_total(conn, table, since, include_passive, user, extra_sql="", extra_params=()):
    state_sql, user_sql, user_params = _rollup_filter(include_passive, user)
    row = conn.execute(
        f"""
        SELECT COALESCE(SUM(n), 0) AS n
        FROM {table}
        WHERE day_start >= ? {state_sql} {user_sql} {extra_sql}
        """,
        (since, *user_params, *extra_params),
    ).fetchone()
    return row["n"]


def _rollup_categories(conn, since, user):
    user_sql, user_params = _user_key_clause(user)
    rows = conn.execute(
        f"""
        SELECT category, SUM(n) AS n
        FROM heartbeat_daily
        WHERE day_start >= ? AND category != '' {user_sql}
        GROUP BY category
        """,
        (since, *user_params),
    ).fetchall()
    return {r["category"]: r["n"] for r in rows}


def _merge_counts(rows, extra):
    counts = {r["channel"]: r["n"] for r in rows}
    for channel, n in extra.items():
        counts[channel] = counts.get(channel, 0) + n
    return counts


def _top_from_counts(counts):
    if not counts:
        return {"channel": None, "seconds": 0}
    channel, n = max(counts.items(), key=lambda kv: kv[1])
    if n <= 0:
        return {"channel": None, "seconds": 0}
    return {"channel": channel, "seconds": _seconds_from_count(n)}


def _stats_since(since: int, include_passive: bool, user: Optional[str] = None):
    state_filter = "" if include_passive else "AND state = 'active'"
    user_sql, user_params = _user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT channel, {_bucket_count_sql()} AS n
            FROM heartbeats
            WHERE ts >= ? {state_filter} {user_sql}
            GROUP BY channel
        """, (since, *user_params)).fetchall()
        counts = _merge_counts(rows, _rollup_channels(
            conn, "heartbeat_daily", since, include_passive, user,
        ))
    ordered = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "channels": [
            {"channel": channel, "seconds": _seconds_from_count(n)}
            for channel, n in ordered
        ],
    }


def _window_since(window: str) -> int:
    if window == "today":
        return _local_midnight()
    if window == "week":
        return int(time.time()) - 7 * 86400
    if window == "month":
        return int(time.time()) - 30 * 86400
    return 0  # 'all' or unknown


def _local_midnight() -> int:
    """Unix ts of today's 00:00 in TZ (default UTC)."""
    tz = _display_tz()
    moment = datetime.fromtimestamp(time.time(), tz)
    midnight = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(midnight.timestamp())


def _day_start_local(day: str) -> int:
    year, month, day_n = (int(part) for part in day.split("-"))
    return int(datetime(year, month, day_n, tzinfo=_display_tz()).timestamp())


def _retention_cutoff():
    days = HEARTBEAT_RAW_RETENTION_DAYS
    if days <= 0:
        return None
    return _local_midnight() - days * 86400


def prune_old_heartbeats():
    """Roll raw heartbeats older than the retention window into daily
    summaries, then delete them.

    No-op when HEARTBEAT_RAW_RETENTION_DAYS is 0 (the default), so an upgrade
    does not delete anything. The cutoff is a local midnight, so a pruned day
    is removed in full. Stats queries add the summary rows back, which keeps
    channel, daily, and all-time totals the same. Video and playlist rankings
    only cover the raw rows that are still kept.
    """
    cutoff = _retention_cutoff()
    if cutoff is None:
        return {"enabled": False, "cutoff": None, "deleted": {}}
    deleted = {}
    with db() as conn:
        rows = conn.execute(f"""
            SELECT wt_local_day(ts) AS day,
                   channel, state,
                   COALESCE(twitch_user, '') AS user_key,
                   COALESCE(category, '') AS category,
                   {_bucket_count_sql()} AS n
            FROM heartbeats
            WHERE ts < ?
            GROUP BY day, channel, state, user_key, category
        """, (cutoff,)).fetchall()
        for row in rows:
            if not row["day"]:
                continue
            conn.execute("""
                INSERT INTO heartbeat_daily
                    (day, day_start, channel, state, user_key, category, n)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(day, channel, state, user_key, category)
                DO UPDATE SET n = heartbeat_daily.n + excluded.n
            """, (
                row["day"], _day_start_local(row["day"]), row["channel"],
                row["state"], row["user_key"], row["category"], row["n"],
            ))
        deleted["heartbeats"] = conn.execute(
            "DELETE FROM heartbeats WHERE ts < ?", (cutoff,)
        ).rowcount

        rows = conn.execute(f"""
            SELECT wt_local_day(ts) AS day,
                   channel, state,
                   COALESCE(youtube_user, '') AS user_key,
                   {_bucket_count_sql()} AS n
            FROM youtube_heartbeats
            WHERE ts < ?
            GROUP BY day, channel, state, user_key
        """, (cutoff,)).fetchall()
        for row in rows:
            if not row["day"]:
                continue
            conn.execute("""
                INSERT INTO youtube_heartbeat_daily
                    (day, day_start, channel, state, user_key, n)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(day, channel, state, user_key)
                DO UPDATE SET n = youtube_heartbeat_daily.n + excluded.n
            """, (
                row["day"], _day_start_local(row["day"]), row["channel"],
                row["state"], row["user_key"], row["n"],
            ))
        deleted["youtube_heartbeats"] = conn.execute(
            "DELETE FROM youtube_heartbeats WHERE ts < ?", (cutoff,)
        ).rowcount

        rows = conn.execute(f"""
            SELECT wt_local_day(ts) AS day,
                   platform, channel, state,
                   COALESCE(media_user, '') AS user_key,
                   {_bucket_count_sql()} AS n
            FROM media_heartbeats
            WHERE ts < ?
            GROUP BY day, platform, channel, state, user_key
        """, (cutoff,)).fetchall()
        for row in rows:
            if not row["day"]:
                continue
            conn.execute("""
                INSERT INTO media_heartbeat_daily
                    (day, day_start, platform, channel, state, user_key, n)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(day, platform, channel, state, user_key)
                DO UPDATE SET n = media_heartbeat_daily.n + excluded.n
            """, (
                row["day"], _day_start_local(row["day"]), row["platform"],
                row["channel"], row["state"], row["user_key"], row["n"],
            ))
        deleted["media_heartbeats"] = conn.execute(
            "DELETE FROM media_heartbeats WHERE ts < ?", (cutoff,)
        ).rowcount
    return {"enabled": True, "cutoff": cutoff, "deleted": deleted}


def _yt_user_clause(user):
    return _build_user_clause("youtube_user", user)


def _platform_channel_seconds(conn, since, users, include_passive=True):
    """Return {(platform, channel): heartbeat_count} across every platform for
    ts >= since. `users` is a dict {platform: handle-or-None} from
    _resolve_merged_user; None means no filter for that platform."""
    state_filter = "" if include_passive else "AND state = 'active'"
    counts = {}
    tw_sql, tw_params = _user_clause(users.get("twitch"))
    for r in conn.execute(f"""
        SELECT channel, {_bucket_count_sql()} AS n FROM heartbeats
        WHERE ts >= ? {state_filter} {tw_sql} GROUP BY channel
    """, (since, *tw_params)):
        counts[("twitch", r["channel"])] = r["n"]
    for channel, n in _rollup_channels(
        conn, "heartbeat_daily", since, include_passive, users.get("twitch"),
    ).items():
        counts[("twitch", channel)] = counts.get(("twitch", channel), 0) + n
    yt_sql, yt_params = _yt_user_clause(users.get("youtube"))
    for r in conn.execute(f"""
        SELECT channel, {_bucket_count_sql()} AS n FROM youtube_heartbeats
        WHERE ts >= ? {state_filter} {yt_sql} GROUP BY channel
    """, (since, *yt_params)):
        counts[("youtube", r["channel"])] = r["n"]
    for channel, n in _rollup_channels(
        conn, "youtube_heartbeat_daily", since, include_passive, users.get("youtube"),
    ).items():
        counts[("youtube", channel)] = counts.get(("youtube", channel), 0) + n
    for p in sorted(MEDIA_PLATFORMS):
        m_sql, m_params = _media_user_clause(users.get(p))
        for r in conn.execute(f"""
            SELECT channel, {_bucket_count_sql()} AS n FROM media_heartbeats
            WHERE platform = ? AND ts >= ? {state_filter} {m_sql} GROUP BY channel
        """, (p, since, *m_params)):
            counts[(p, r["channel"])] = r["n"]
        for channel, n in _rollup_channels(
            conn, "media_heartbeat_daily", since, include_passive, users.get(p),
            "AND platform = ?", (p,),
        ).items():
            counts[(p, channel)] = counts.get((p, channel), 0) + n
    return counts


def _media_display_names(conn, platform: Optional[str] = None):
    """Return {(platform, channel): latest display_name}. Filtered to one
    platform when given, otherwise covers all media platforms."""
    if platform is None:
        rows = conn.execute("""
            SELECT platform, channel, display_name FROM media_heartbeats
            WHERE id IN (
                SELECT MAX(id) FROM media_heartbeats
                WHERE display_name IS NOT NULL
                GROUP BY platform, channel
            )
        """).fetchall()
        return {(r["platform"], r["channel"]): r["display_name"] for r in rows}
    rows = conn.execute("""
        SELECT channel, display_name FROM media_heartbeats
        WHERE platform = ? AND id IN (
            SELECT MAX(id) FROM media_heartbeats
            WHERE platform = ? AND display_name IS NOT NULL
            GROUP BY channel
        )
    """, (platform, platform)).fetchall()
    return {r["channel"]: r["display_name"] for r in rows}


def _media_user_clause(user):
    return _build_user_clause("media_user", user)


def _media_stats_since(platform: str, since: int, include_passive: bool, user: Optional[str] = None):
    state_filter = "" if include_passive else "AND state = 'active'"
    user_sql, user_params = _media_user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT channel, {_bucket_count_sql()} AS n
            FROM media_heartbeats
            WHERE platform = ? AND ts >= ? {state_filter} {user_sql}
            GROUP BY channel
        """, (platform, since, *user_params)).fetchall()
        counts = _merge_counts(rows, _rollup_channels(
            conn, "media_heartbeat_daily", since, include_passive, user,
            "AND platform = ?", (platform,),
        ))
        names = _media_display_names(conn, platform)
    ordered = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "channels": [
            {
                "channel": channel,
                "display_name": names.get(channel),
                "seconds": _seconds_from_count(n),
            }
            for channel, n in ordered
        ],
    }


def _resolve_user_handles(conn, label: Optional[str]):
    """Look up a user_accounts label and return per-platform handle lists.

    Returns dict keyed by platform ('twitch', 'youtube', 'x', 'facebook',
    'instagram', 'plex'); values are a list of handles or None. None means
    'no filter' — either label is None (all accounts) or that platform has
    no handles on this account. Raises 404 if label not found.
    """
    empty = {p: None for p, _ in USER_ACCOUNT_PLATFORMS}
    if label is None:
        return empty
    row = conn.execute(
        "SELECT id FROM user_accounts WHERE label = ?", (label,),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Merged account '{label}' not found")
    handles = {p: [] for p, _ in USER_ACCOUNT_PLATFORMS}
    for h in conn.execute(
        "SELECT platform, handle FROM user_account_handles WHERE account_id = ?",
        (row["id"],),
    ):
        if h["platform"] in handles:
            handles[h["platform"]].append(h["handle"])
    return {p: (v if v else None) for p, v in handles.items()}


def _resolve_merged_user(conn, label: Optional[str]):
    """Backwards-compat wrapper — returns (twitch_list, youtube_list) or
    (None, None). Both may be lists when an account has multiple handles on
    a platform."""
    handles = _resolve_user_handles(conn, label)
    return handles["twitch"], handles["youtube"]


def _yt_stats_since(since: int, include_passive: bool, user: Optional[str] = None):
    state_filter = "" if include_passive else "AND state = 'active'"
    user_sql, user_params = _yt_user_clause(user)
    with db() as conn:
        rows = conn.execute(f"""
            SELECT channel, {_bucket_count_sql()} AS n
            FROM youtube_heartbeats
            WHERE ts >= ? {state_filter} {user_sql}
            GROUP BY channel
        """, (since, *user_params)).fetchall()
        counts = _merge_counts(rows, _rollup_channels(
            conn, "youtube_heartbeat_daily", since, include_passive, user,
        ))
    ordered = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "interval_seconds": HEARTBEAT_INTERVAL,
        "channels": [
            {"channel": channel, "seconds": _seconds_from_count(n)}
            for channel, n in ordered
        ],
    }


# ---------- Data management (backup / export / import) ----------

EXPORT_TABLES = {
    "heartbeats": [
        "id", "ts", "channel", "category", "title", "state",
        "tab_visible", "client_id", "twitch_user",
    ],
    "youtube_heartbeats": [
        "id", "ts", "channel", "title", "video_id", "playlist_id",
        "state", "tab_visible", "youtube_user", "client_id",
    ],
    "media_heartbeats": [
        "id", "ts", "platform", "channel", "title", "video_id",
        "state", "tab_visible", "media_user", "display_name", "client_id",
        "site",
    ],
    "other_sites": ["domain", "created_at"],
    "channel_links": ["id", "twitch_channel", "youtube_channel"],
    "creator_groups": ["id", "label"],
    "creator_aliases": ["id", "group_id", "platform", "channel"],
    "user_accounts": ["id", "label"],
    "user_account_handles": ["id", "account_id", "platform", "handle"],
    "heartbeat_daily": [
        "day", "day_start", "channel", "state", "user_key", "category", "n",
    ],
    "youtube_heartbeat_daily": [
        "day", "day_start", "channel", "state", "user_key", "n",
    ],
    "media_heartbeat_daily": [
        "day", "day_start", "platform", "channel", "state", "user_key", "n",
    ],
}


@app.get("/settings/export", dependencies=[Depends(require_api_key)])
def export_data():
    """Export all data as JSON."""
    result = {"version": 1, "exported_at": int(time.time()), "tables": {}}
    with db() as conn:
        for table, cols in EXPORT_TABLES.items():
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            result["tables"][table] = [dict(r) for r in rows]
    return result


@app.get("/settings/backup", dependencies=[Depends(require_api_key)])
def backup_database():
    """Download a copy of the raw SQLite database file."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
    tmp.close()
    try:
        with sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_S) as src:
            src.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_MS}")
            with sqlite3.connect(tmp.name) as dst:
                src.backup(dst)
        data = pathlib.Path(tmp.name).read_bytes()
    finally:
        os.unlink(tmp.name)
    return Response(
        content=data,
        media_type="application/x-sqlite3",
        headers={"Content-Disposition": "attachment; filename=watchtime-backup.db"},
    )


@app.post("/settings/import", dependencies=[Depends(require_api_key)])
async def import_data(file: UploadFile = File(...), mode: str = "merge"):
    """Import data from a JSON export. mode=merge (skip dupes) or mode=replace (wipe+load)."""
    if mode not in ("merge", "replace"):
        raise HTTPException(400, "mode must be 'merge' or 'replace'")

    raw = await file.read(MAX_IMPORT_BYTES + 1)
    if len(raw) > MAX_IMPORT_BYTES:
        raise HTTPException(413, "import too large")
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid JSON file")

    tables = payload.get("tables")
    if not isinstance(tables, dict):
        raise HTTPException(400, "Missing 'tables' key in JSON")

    counts = {}
    with db() as conn:
        if mode == "replace":
            # Handles reference accounts and aliases reference groups. Delete
            # children first so foreign keys don't drop rows we are about to
            # restore with their original ids.
            for table in reversed(list(EXPORT_TABLES)):
                if table in tables:
                    conn.execute(f"DELETE FROM {table}")

        for table, cols in EXPORT_TABLES.items():
            rows = tables.get(table, [])
            if not rows:
                counts[table] = 0
                continue
            verb = "INSERT OR IGNORE" if mode == "merge" else "INSERT"
            inserted = 0
            for row in rows:
                # Replace mode keeps primary keys so creator_aliases.group_id
                # and user_account_handles.account_id still point at the right
                # parent. Merge keeps the old behaviour of assigning new ids.
                if mode == "replace":
                    insert_cols = [c for c in cols if c != "id" or row.get("id") is not None]
                else:
                    insert_cols = [c for c in cols if c != "id"]
                placeholders = ", ".join("?" for _ in insert_cols)
                col_names = ", ".join(insert_cols)
                vals = [row.get(c) for c in insert_cols]
                try:
                    conn.execute(
                        f"{verb} INTO {table} ({col_names}) VALUES ({placeholders})",
                        vals,
                    )
                    inserted += 1
                except sqlite3.IntegrityError:
                    pass
            counts[table] = inserted

    return {"status": "ok", "mode": mode, "imported": counts}


# ---------- Google Drive backup ----------

import gdrive


def _redirect_uri(request: Request):
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", "localhost"))
    return f"{scheme}://{host}/settings/gdrive/callback"


@app.get("/settings/gdrive/status", dependencies=[Depends(require_api_key)])
def gdrive_status():
    if not gdrive.is_configured():
        return {"configured": False, "connected": False, "backups": []}
    connected = gdrive.is_connected()
    backups = gdrive.list_backups() if connected else []
    return {"configured": True, "connected": connected, "backups": backups}


@app.get("/settings/gdrive/connect")
def gdrive_connect(request: Request, x_api_key: Optional[str] = Query(default=None, alias="x-api-key")):
    if not _api_key_matches(x_api_key) and not cf_access.request_authenticated(request):
        raise HTTPException(401, "bad api key")
    if not gdrive.is_configured():
        raise HTTPException(400, "GDRIVE_CLIENT_ID and GDRIVE_CLIENT_SECRET env vars not set")
    url = gdrive.get_auth_url(_redirect_uri(request))
    return RedirectResponse(url)


@app.get("/settings/gdrive/callback")
def gdrive_callback(request: Request, code: str = Query(...)):
    gdrive.exchange_code(code, _redirect_uri(request))
    return RedirectResponse("/settings")


@app.post("/settings/gdrive/backup", dependencies=[Depends(require_api_key)])
def gdrive_backup_now():
    if not gdrive.is_connected():
        raise HTTPException(400, "Google Drive not connected")
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
    tmp.close()
    try:
        with sqlite3.connect(DB_PATH, timeout=SQLITE_TIMEOUT_S) as src:
            src.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_MS}")
            with sqlite3.connect(tmp.name) as dst:
                src.backup(dst)
        ts = time.strftime("%Y-%m-%d_%H%M%S")
        uploaded = gdrive.upload_file(tmp.name, f"watchtime-{ts}.db")
    finally:
        os.unlink(tmp.name)
    deleted = gdrive.rotate_backups()
    return {"status": "ok", "uploaded": uploaded, "rotated_out": deleted}


@app.delete("/settings/gdrive/disconnect", dependencies=[Depends(require_api_key)])
def gdrive_disconnect():
    gdrive.disconnect()
    return {"status": "ok"}
