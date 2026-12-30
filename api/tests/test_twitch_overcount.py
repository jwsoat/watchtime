"""Twitch 'today' must be local elapsed time, not a sum of stacked packets.

Reported at 11:59 NZDT on Saturday 19 Dec 2026: the Twitch dashboard showed
6h 39m after 3h 54m of watching. Two defects produce that:

* "Today" followed the container clock. python:3.12-slim has no tzdata, so
  TZ=Pacific/Auckland is ignored and the day is UTC. At 11:59 NZDT the UTC
  day is still Friday, which includes Friday afternoon and evening in Auckland.
* Every stored heartbeat credits a full interval, including a second tab, the
  embed player, or a retried flush that lands in the same 10 seconds.
"""
from datetime import datetime, timezone

from zoneinfo import ZoneInfo

from tests.conftest import insert_heartbeat

NZ = ZoneInfo("Pacific/Auckland")
# 11:59 NZDT Saturday 19 Dec 2026 == 22:59 UTC Friday 18 Dec 2026.
REPORT_UTC = datetime(2026, 12, 18, 22, 59, tzinfo=timezone.utc)
# Friday 20:00 NZDT — inside UTC "today", outside Auckland "today".
FRIDAY_EVENING_NZ = datetime(2026, 12, 18, 20, 0, tzinfo=NZ)
# Saturday 08:05 NZDT — start of a 3h54 session ending at 11:59.
SATURDAY_MORNING_NZ = datetime(2026, 12, 19, 8, 5, tzinfo=NZ)


def _freeze_container_clock(monkeypatch):
    """Pretend the API process is stuck on UTC, which is what the slim image does."""
    import main

    monkeypatch.setenv("TZ", "Pacific/Auckland")

    def utc_localtime(secs=None):
        moment = REPORT_UTC if secs is None else datetime.fromtimestamp(secs, timezone.utc)
        return moment.timetuple()

    monkeypatch.setattr(main.time, "time", lambda: REPORT_UTC.timestamp())
    monkeypatch.setattr(main.time, "localtime", utc_localtime)


def test_twitch_today_excludes_previous_auckland_evening(client, auth_headers, db, monkeypatch):
    _freeze_container_clock(monkeypatch)
    insert_heartbeat(
        db, ts=int(FRIDAY_EVENING_NZ.timestamp()), channel="gaules", client_id="ext",
    )
    insert_heartbeat(
        db, ts=int(SATURDAY_MORNING_NZ.timestamp()), channel="gaules", client_id="ext",
    )
    db.commit()

    total = client.get("/stats/total?window=today", headers=auth_headers).json()
    assert total["seconds"] == 10

    daily = client.get("/stats/daily?days=3", headers=auth_headers).json()
    by_day = {row["day"]: row["seconds"] for row in daily["days"]}
    assert by_day.get("2026-12-19") == 10
    assert by_day.get("2026-12-18") == 10


def test_overlapping_twitch_packets_count_once_per_interval(client, auth_headers, db):
    """Two clients sampling the same channel inside one 10s bucket are one interval."""
    import time

    base = (int(time.time()) // 10) * 10
    insert_heartbeat(db, ts=base, channel="gaules", client_id="tab-a")
    insert_heartbeat(db, ts=base + 4, channel="gaules", client_id="tab-b")
    insert_heartbeat(db, ts=base + 10, channel="gaules", client_id="tab-a")
    db.commit()

    total = client.get("/stats/total?window=today", headers=auth_headers).json()
    channels = client.get("/stats/today", headers=auth_headers).json()["channels"]
    assert total["seconds"] == 20
    assert channels == [{"channel": "gaules", "seconds": 20}]


def test_parallel_channels_keep_their_own_time_but_total_is_wall_clock(
    client, auth_headers, db,
):
    """Squad streams still attribute each channel; the headline total does not stack."""
    import time

    base = (int(time.time()) // 10) * 10
    insert_heartbeat(db, ts=base, channel="gaules", client_id="ext")
    insert_heartbeat(db, ts=base + 2, channel="tarik", client_id="ext")
    db.commit()

    total = client.get("/stats/total?window=today", headers=auth_headers).json()
    by_channel = {
        row["channel"]: row["seconds"]
        for row in client.get("/stats/today", headers=auth_headers).json()["channels"]
    }
    assert total["seconds"] == 10
    assert by_channel == {"gaules": 10, "tarik": 10}
