"""Default creators and TV mappings are inserted once, not on every boot."""


def test_deleted_creators_stay_deleted(db):
    import main
    db.execute(
        "INSERT INTO heartbeats (ts, channel, state, tab_visible, client_id) "
        "VALUES (1, 'x', 'active', 1, 'c')"
    )
    db.execute("DELETE FROM creator_groups")
    db.execute("DELETE FROM app_meta WHERE key = 'creator_groups_seeded'")
    db.commit()

    main.migrate_db(db)
    db.commit()

    n = db.execute("SELECT COUNT(*) AS n FROM creator_groups").fetchone()["n"]
    assert n == 0
    flag = db.execute(
        "SELECT value FROM app_meta WHERE key = 'creator_groups_seeded'"
    ).fetchone()
    assert flag["value"] == "1"


def test_deleted_ha_mapping_stays_deleted(db):
    import main
    db.execute("DELETE FROM home_assistant_entity_users")
    db.execute(
        "INSERT INTO heartbeats (ts, channel, state, tab_visible, client_id) "
        "VALUES (1, 'x', 'active', 1, 'c')"
    )
    db.execute("DELETE FROM app_meta WHERE key = 'ha_entity_users_seeded'")
    db.commit()

    main.migrate_db(db)
    db.commit()

    n = db.execute("SELECT COUNT(*) AS n FROM home_assistant_entity_users").fetchone()["n"]
    assert n == 0
