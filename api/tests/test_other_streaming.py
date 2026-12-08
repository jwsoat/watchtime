"""Other streaming: one platform for opt-in sites, with per-site stats,
creator links, and export/import."""
import json
import sqlite3
import time

from tests.conftest import insert_media_heartbeat, insert_youtube_heartbeat


def _beat(now, **overrides):
    body = {
        "ts": now,
        "platform": "other",
        "channel": "Jessie Gender",
        "title": "A Real Video",
        "video_id": "/videos/1",
        "state": "active",
        "tab_visible": True,
        "client_id": "c1",
        "display_name": "Jessie Gender",
        "site": "https://www.nebula.tv/videos/1",
    }
    body.update(overrides)
    return body


def test_other_ingest_stores_site_title_and_creator(client, auth_headers, db):
    now = int(time.time())
    res = client.post(
        "/media/heartbeats",
        json={"heartbeats": [_beat(now, title="  <script>alert(1)</script>  ")]},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    assert res.json()["stored"] == 1

    row = db.execute("SELECT * FROM media_heartbeats").fetchone()
    assert row["platform"] == "other"
    assert row["channel"] == "jessie gender"
    assert row["display_name"] == "Jessie Gender"
    assert row["site"] == "nebula.tv"
    assert row["title"] == "<script>alert(1)</script>"
    # Untrusted page text is stored, not interpreted. JSON keeps it as text.
    payload = client.get("/stats/media/other/videos?window=today", headers=auth_headers).json()
    assert payload["videos"][0]["title"] == "<script>alert(1)</script>"


def test_other_watch_time_matches_other_platforms(client, auth_headers, db):
    now = int(time.time())
    insert_media_heartbeat(db, ts=now - 10, platform="x", channel="nasa")
    insert_media_heartbeat(db, ts=now - 20, platform="x", channel="nasa")
    insert_media_heartbeat(
        db, ts=now - 10, platform="other", channel="jessie gender",
        site="nebula.tv", title="A Real Video", display_name="Jessie Gender",
    )
    insert_media_heartbeat(
        db, ts=now - 20, platform="other", channel="jessie gender",
        site="nebula.tv", title="A Real Video", display_name="Jessie Gender",
    )
    db.commit()

    x_seconds = client.get("/stats/media/x/today", headers=auth_headers).json()["channels"][0]["seconds"]
    other = client.get("/stats/media/other/today", headers=auth_headers).json()
    assert other["channels"][0]["channel"] == "jessie gender"
    assert other["channels"][0]["seconds"] == x_seconds == 20

    sites = client.get("/stats/media/other/sites?window=today", headers=auth_headers).json()
    assert sites["sites"][0]["site"] == "nebula.tv"
    assert sites["sites"][0]["seconds"] == 20
    assert sites["sites"][0]["creators"][0]["channel"] == "jessie gender"
    assert sites["sites"][0]["creators"][0]["display_name"] == "Jessie Gender"
    assert sites["sites"][0]["titles"][0]["title"] == "A Real Video"
    assert sites["interval_seconds"] == other["interval_seconds"]


def test_other_sites_group_titles_and_creators(client, auth_headers, db):
    now = int(time.time())
    insert_media_heartbeat(
        db, ts=now - 10, platform="other", channel="jessie gender",
        site="nebula.tv", title="Video A", display_name="Jessie Gender",
    )
    insert_media_heartbeat(
        db, ts=now - 20, platform="other", channel="tom scott",
        site="nebula.tv", title="Video B", display_name="Tom Scott",
    )
    insert_media_heartbeat(
        db, ts=now - 30, platform="other", channel="trilogy",
        site="trilogyplus.com", title="Episode", display_name="Trilogy",
    )
    # Passive time is excluded the same way as the other platforms.
    insert_media_heartbeat(
        db, ts=now - 40, platform="other", channel="jessie gender",
        site="nebula.tv", title="Video A", state="passive",
    )
    db.commit()

    data = client.get(
        "/stats/media/other/sites?window=today&include_passive=false",
        headers=auth_headers,
    ).json()
    by_site = {s["site"]: s for s in data["sites"]}
    assert set(by_site) == {"nebula.tv", "trilogyplus.com"}
    assert by_site["nebula.tv"]["seconds"] == 20
    creators = {c["channel"] for c in by_site["nebula.tv"]["creators"]}
    assert creators == {"jessie gender", "tom scott"}
    titles = {t["title"] for t in by_site["nebula.tv"]["titles"]}
    assert titles == {"Video A", "Video B"}
    assert by_site["trilogyplus.com"]["seconds"] == 10


def test_sites_breakdown_only_for_other(client, auth_headers):
    assert client.get("/stats/media/x/sites", headers=auth_headers).status_code == 404
    assert client.get("/stats/media/other/sites").status_code == 401


def test_other_in_merged_totals_and_creator_links(client, auth_headers, db):
    now = int(time.time())
    insert_youtube_heartbeat(db, ts=now - 10, channel="jessiegender")
    insert_media_heartbeat(
        db, ts=now - 20, platform="other", channel="jessie gender",
        site="nebula.tv", title="Video A",
    )
    insert_media_heartbeat(
        db, ts=now - 30, platform="other", channel="someone else",
        site="nebula.tv", title="Other",
    )
    db.commit()

    for platform, channel in (("youtube", "jessiegender"), ("other", "jessie gender")):
        res = client.post(
            "/settings/creator-links",
            json={"label": "Jessie Gender", "platform": platform, "channel": channel},
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text

    data = client.get("/stats/merged/channels?window=today", headers=auth_headers).json()
    linked = next(r for r in data["rows"] if r["label"] == "Jessie Gender")
    assert set(linked["platforms"]) == {"youtube", "other"}
    assert linked["seconds"] == 20
    labels = {r["label"] for r in data["rows"]}
    assert "someone else" in labels
    assert data["total_seconds"] == 30

    days = client.get("/stats/merged/daily?days=2", headers=auth_headers).json()["days"]
    assert sum(d["seconds"] for d in days) == 30


def test_other_sites_list_add_remove(client, auth_headers):
    added = client.post(
        "/settings/other-sites",
        json={"domain": "HTTPS://WWW.TrilogyPlus.com/watch/abc"},
        headers=auth_headers,
    )
    assert added.status_code == 200, added.text
    assert added.json()["domain"] == "trilogyplus.com"

    again = client.post(
        "/settings/other-sites",
        json={"domain": "trilogyplus.com"},
        headers=auth_headers,
    )
    assert again.status_code == 200

    nebula = client.post(
        "/settings/other-sites",
        json={"domain": "nebula.tv"},
        headers=auth_headers,
    )
    assert nebula.status_code == 200

    listed = client.get("/settings/other-sites", headers=auth_headers).json()["sites"]
    assert [s["domain"] for s in listed] == ["nebula.tv", "trilogyplus.com"]

    blocked = client.post(
        "/settings/other-sites",
        json={"domain": "www.youtube.com"},
        headers=auth_headers,
    )
    assert blocked.status_code == 400

    invalid = client.post(
        "/settings/other-sites",
        json={"domain": "not a domain"},
        headers=auth_headers,
    )
    assert invalid.status_code == 400

    removed = client.delete("/settings/other-sites/trilogyplus.com", headers=auth_headers)
    assert removed.status_code == 200
    left = [s["domain"] for s in client.get("/settings/other-sites", headers=auth_headers).json()["sites"]]
    assert left == ["nebula.tv"]
    assert client.delete("/settings/other-sites/trilogyplus.com", headers=auth_headers).status_code == 404
    assert client.get("/settings/other-sites").status_code == 401


def test_other_export_import_roundtrip(client, auth_headers, db):
    now = int(time.time())
    assert client.post(
        "/settings/other-sites",
        json={"domain": "nebula.tv"},
        headers=auth_headers,
    ).status_code == 200
    assert client.post(
        "/media/heartbeats",
        json={"heartbeats": [_beat(now)]},
        headers=auth_headers,
    ).status_code == 200

    exported = client.get("/settings/export", headers=auth_headers).json()
    assert exported["tables"]["other_sites"][0]["domain"] == "nebula.tv"
    hb = exported["tables"]["media_heartbeats"][0]
    assert hb["platform"] == "other"
    assert hb["site"] == "nebula.tv"
    assert hb["channel"] == "jessie gender"
    assert hb["display_name"] == "Jessie Gender"

    db.execute("DELETE FROM media_heartbeats")
    db.execute("DELETE FROM other_sites")
    db.commit()
    assert client.get("/settings/other-sites", headers=auth_headers).json()["sites"] == []

    res = client.post(
        "/settings/import",
        params={"mode": "merge"},
        files={"file": ("backup.json", json.dumps(exported), "application/json")},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    assert res.json()["imported"]["media_heartbeats"] == 1
    assert res.json()["imported"]["other_sites"] == 1

    sites = client.get("/settings/other-sites", headers=auth_headers).json()["sites"]
    assert sites[0]["domain"] == "nebula.tv"
    row = db.execute(
        "SELECT site, channel, title FROM media_heartbeats WHERE platform = 'other'"
    ).fetchone()
    assert row["site"] == "nebula.tv"
    assert row["channel"] == "jessie gender"


def test_other_page_and_creator_option(client):
    page = client.get("/other")
    assert page.status_code == 200
    assert 'data-platform="other"' in page.text
    assert 'id="sites-card"' in page.text
    settings = client.get("/settings")
    assert 'value="other"' in settings.text
    assert "Other streaming" in settings.text
    assert "onerror=" not in settings.text


def test_platform_check_migration_adds_other_and_site():
    """An existing database whose CHECK predates 'other' must accept the new
    platform and gain the site column without dropping old rows."""
    import tempfile
    import os
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    conn = sqlite3.connect(path)
    try:
        conn.execute("""
            CREATE TABLE media_heartbeats (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                ts           INTEGER NOT NULL,
                platform     TEXT    NOT NULL CHECK(platform IN ('x','facebook','instagram','plex','tiktok','mobile-android')),
                channel      TEXT    NOT NULL,
                title        TEXT,
                video_id     TEXT,
                state        TEXT    NOT NULL CHECK(state IN ('active','passive')),
                tab_visible  INTEGER NOT NULL CHECK(tab_visible IN (0,1)),
                media_user   TEXT,
                display_name TEXT,
                client_id    TEXT    NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE creator_aliases (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                platform TEXT NOT NULL CHECK(platform IN ('twitch','youtube','x','facebook','instagram','plex','tiktok','mobile-android')),
                channel  TEXT NOT NULL,
                UNIQUE(platform, channel)
            )
        """)
        conn.execute(
            "INSERT INTO media_heartbeats "
            "(ts, platform, channel, state, tab_visible, client_id) "
            "VALUES (1, 'x', 'nasa', 'active', 1, 'c')"
        )
        conn.commit()
        try:
            conn.execute(
                "INSERT INTO media_heartbeats "
                "(ts, platform, channel, state, tab_visible, client_id) "
                "VALUES (2, 'other', 'nebula.tv', 'active', 1, 'c')"
            )
            raised = False
        except sqlite3.IntegrityError:
            raised = True
        assert raised
        conn.rollback()

        from main import migrate_db
        migrate_db(conn)
        conn.execute(
            "INSERT INTO media_heartbeats "
            "(ts, platform, channel, title, state, tab_visible, display_name, client_id, site) "
            "VALUES (2, 'other', 'jessie gender', 'Video', 'active', 1, 'Jessie Gender', 'c', 'nebula.tv')"
        )
        conn.execute(
            "INSERT INTO creator_aliases (group_id, platform, channel) VALUES (1, 'other', 'jessie gender')"
        )
        conn.commit()
        migrate_db(conn)  # idempotent

        rows = conn.execute(
            "SELECT platform, channel, site FROM media_heartbeats ORDER BY ts"
        ).fetchall()
        assert rows[0] == ("x", "nasa", None)
        assert rows[1] == ("other", "jessie gender", "nebula.tv")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(media_heartbeats)")}
        assert "site" in cols
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'other_sites'"
        ).fetchone()
    finally:
        conn.close()
        os.unlink(path)


def test_init_db_migrates_pre_site_column_database(tmp_path, monkeypatch):
    """init_db against a 0d46b59 database must not index `site` before the
    column exists. That CREATE INDEX used to raise OperationalError and the
    API never finished starting."""
    import main

    path = tmp_path / "pre13.db"
    conn = sqlite3.connect(path)
    conn.execute("""
        CREATE TABLE media_heartbeats (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            ts           INTEGER NOT NULL,
            platform     TEXT    NOT NULL CHECK(platform IN ('x','facebook','instagram','plex','tiktok','mobile-android')),
            channel      TEXT    NOT NULL,
            title        TEXT,
            video_id     TEXT,
            state        TEXT    NOT NULL CHECK(state IN ('active','passive')),
            tab_visible  INTEGER NOT NULL CHECK(tab_visible IN (0,1)),
            media_user   TEXT,
            display_name TEXT,
            client_id    TEXT    NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE creator_aliases (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id INTEGER NOT NULL,
            platform TEXT NOT NULL CHECK(platform IN ('twitch','youtube','x','facebook','instagram','plex','tiktok','mobile-android')),
            channel  TEXT NOT NULL,
            UNIQUE(platform, channel)
        )
    """)
    conn.execute(
        "INSERT INTO media_heartbeats "
        "(ts, platform, channel, state, tab_visible, client_id) "
        "VALUES (1, 'x', 'nasa', 'active', 1, 'c')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(main, "DB_PATH", str(path))
    main.init_db()

    conn = sqlite3.connect(path)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(media_heartbeats)")}
        assert "site" in cols
        idx = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_media_platform_site'"
        ).fetchone()
        assert idx is not None and "site" in idx[0]
        assert conn.execute("SELECT channel FROM media_heartbeats").fetchone()[0] == "nasa"
    finally:
        conn.close()
