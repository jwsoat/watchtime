"""Replace-mode import must keep creator groups, their aliases, and account handles."""
import json


def test_replace_import_restores_creator_links_and_handles(client, auth_headers):
    created = client.post(
        "/settings/creator-links",
        json={"label": "Cinna", "platform": "youtube", "channel": "CinnaBrit"},
        headers=auth_headers,
    )
    assert created.status_code == 200
    group_id = created.json()["group_id"]
    linked = client.post(
        "/settings/creator-links",
        json={"label": "Cinna", "platform": "mobile-android", "channel": "YouTube"},
        headers=auth_headers,
    )
    assert linked.status_code == 200
    assert linked.json()["group_id"] == group_id

    account = client.post(
        "/settings/user-accounts",
        json={
            "label": "Me",
            "twitch_user": "me_tw",
            "youtube_user": "me_yt",
            "media_user": "pixel",
        },
        headers=auth_headers,
    )
    assert account.status_code == 200
    account_id = account.json()["id"]

    exported = client.get("/settings/export", headers=auth_headers).json()
    assert exported["tables"]["creator_groups"]
    assert exported["tables"]["user_account_handles"]

    assert client.delete(
        f"/settings/creator-links/group/{group_id}", headers=auth_headers
    ).status_code == 200
    assert client.delete(
        f"/settings/user-accounts/{account_id}", headers=auth_headers
    ).status_code == 200
    assert client.get("/settings/creator-links", headers=auth_headers).json()["groups"] == []
    assert client.get("/settings/user-accounts", headers=auth_headers).json()["accounts"] == []

    res = client.post(
        "/settings/import",
        params={"mode": "replace"},
        files={"file": ("backup.json", json.dumps(exported), "application/json")},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    imported = res.json()["imported"]
    assert imported["creator_aliases"] == 2
    assert imported["user_account_handles"] == 3

    groups = client.get("/settings/creator-links", headers=auth_headers).json()["groups"]
    assert len(groups) == 1
    assert groups[0]["id"] == group_id
    assert groups[0]["label"] == "Cinna"
    assert {(m["platform"], m["channel"]) for m in groups[0]["members"]} == {
        ("youtube", "cinnabrit"),
        ("mobile-android", "youtube"),
    }

    accounts = client.get("/settings/user-accounts", headers=auth_headers).json()["accounts"]
    assert len(accounts) == 1
    assert accounts[0]["id"] == account_id
    assert {(h["platform"], h["handle"]) for h in accounts[0]["handles"]} == {
        ("twitch", "me_tw"),
        ("youtube", "me_yt"),
        ("mobile-android", "pixel"),
    }
