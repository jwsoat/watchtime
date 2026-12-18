"""Raw heartbeat pruning must not change dashboard totals."""
import sqlite3
import time

from tests.conftest import (
    DB_PATH,
    insert_heartbeat,
    insert_media_heartbeat,
    insert_youtube_heartbeat,
)


def _snapshot(client, auth_headers):
    return {
        "twitch_total": client.get(
            "/stats/total?window=all", headers=auth_headers
        ).json()["seconds"],
        "youtube_total": client.get(
            "/stats/total?window=all&platform=youtube", headers=auth_headers
        ).json()["seconds"],
        "channels": client.get("/stats/all", headers=auth_headers).json()["channels"],
        "daily": client.get(
            "/stats/daily?days=5000", headers=auth_headers
        ).json()["days"],
        "categories": client.get(
            "/stats/categories?window=all", headers=auth_headers
        ).json()["categories"],
        "media_x": client.get(
            "/stats/media/x/all", headers=auth_headers
        ).json()["channels"],
        "android": client.get(
            "/stats/media/mobile-android/all", headers=auth_headers
        ).json()["channels"],
        "merged": client.get(
            "/stats/merged/channels?window=all", headers=auth_headers
        ).json()["total_seconds"],
        "today": client.get(
            "/stats/total?window=today", headers=auth_headers
        ).json()["seconds"],
    }


def test_prune_keeps_dashboard_totals(client, auth_headers, db, monkeypatch):
    import main
    now = int(time.time())
    old = now - 400 * 86400
    insert_heartbeat(db, ts=old, channel="ancient", category="Just Chatting")
    # A full interval later, so this is a second bucket rather than a duplicate packet.
    insert_heartbeat(db, ts=old + 10, channel="ancient", category="Just Chatting")
    insert_heartbeat(db, ts=now - 5, channel="ancient", category="Just Chatting")
    insert_youtube_heartbeat(db, ts=old, channel="oldyt")
    insert_youtube_heartbeat(db, ts=now - 5, channel="oldyt")
    insert_media_heartbeat(db, ts=old, platform="x", channel="oldx")
    insert_media_heartbeat(db, ts=now - 5, platform="mobile-android", channel="youtube")
    db.commit()

    before = _snapshot(client, auth_headers)
    assert before["twitch_total"] == 30
    assert before["merged"] == 70

    monkeypatch.setattr(main, "HEARTBEAT_RAW_RETENTION_DAYS", 30)
    first = main.prune_old_heartbeats()
    second = main.prune_old_heartbeats()
    after = _snapshot(client, auth_headers)

    assert after == before
    assert first["deleted"]["heartbeats"] == 2
    assert first["deleted"]["youtube_heartbeats"] == 1
    assert first["deleted"]["media_heartbeats"] == 1
    assert second["deleted"]["heartbeats"] == 0

    conn = sqlite3.connect(DB_PATH)
    try:
        raw = conn.execute("SELECT COUNT(*) FROM heartbeats").fetchone()[0]
        rolled = conn.execute("SELECT SUM(n) FROM heartbeat_daily").fetchone()[0]
    finally:
        conn.close()
    assert raw == 1
    assert rolled == 2


def test_retention_disabled_by_default_deletes_nothing(client, auth_headers, db):
    import main
    insert_heartbeat(db, ts=int(time.time()) - 800 * 86400, channel="old")
    db.commit()
    assert main.HEARTBEAT_RAW_RETENTION_DAYS == 0
    result = main.prune_old_heartbeats()
    assert result["enabled"] is False
    assert client.get("/stats/total?window=all", headers=auth_headers).json()["seconds"] == 10
