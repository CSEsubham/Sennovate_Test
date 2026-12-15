import json
import sqlite3
from contextlib import closing

import pytest

import identifiers
from identifiers import digest, load_key
from mock_api import PAGES
from pipeline import clean_record, get_tenant_risk_summary, init_db, save_assets


@pytest.fixture(autouse=True)
def isolated_key(tmp_path, monkeypatch):
    monkeypatch.setattr(identifiers, "KEY_FILE", tmp_path / ".hmac-key")


def test_db_initializes_owners(tmp_path):
    conn = init_db(str(tmp_path / "test.db"))
    assert conn.execute("SELECT COUNT(*) FROM asset_owners").fetchone()[0] == 3
    conn.close()


def test_clean_record_keeps_only_region():
    for page in PAGES.values():
        for raw in page["data"]:
            record = clean_record(raw)
            metadata = raw["metadata"] or {}
            expected = {"region": metadata["region"]} if metadata else {}
            assert json.loads(record["raw_metadata"]) == expected
            assert record["region"] == metadata.get("region")


def test_clean_record_normalizes_tenant_and_score():
    raw = PAGES[1]["data"][1]
    record = clean_record(dict(raw, tenant_id=" Tenant_A "))
    assert record["tenant_id"] == "tenant_a"
    assert record["risk_score"] == 42
    assert record["region"] is None
    for missing in (None, "", "unknown", False):
        assert clean_record(dict(raw, risk_score=missing))["risk_score"] is None
    assert clean_record(dict(raw, risk_score=0))["risk_score"] == 0


def test_repeat_saves_keep_latest_record(tmp_path):
    path = tmp_path / "assets.db"
    records = [clean_record(r) for page in PAGES.values() for r in page["data"]]
    records[2]["name"] = "Team's bucket"
    for _ in range(2):
        with closing(init_db(path)) as conn:
            save_assets(conn, records)
            assert conn.execute("SELECT COUNT(*) FROM cloud_assets").fetchone() == (4,)
            assert conn.execute(
                "SELECT name, risk_score FROM cloud_assets WHERE asset_id = ?", ("ast-101",)
            ).fetchall() == [("Team's bucket", 92)]


def test_summary_groups_by_tenant_and_owner_department():
    records = [clean_record(r) for page in PAGES.values() for r in page["data"]]
    with closing(init_db(":memory:")) as conn:
        save_assets(conn, records)
        key = load_key()
        assert get_tenant_risk_summary(conn) == sorted([
            (digest(key, "tenant_id", "tenant_a"), "Data Platform", 1, 42.0),
            (digest(key, "tenant_id", "tenant_a"), "Security", 1, 92.0),
            (digest(key, "tenant_id", "tenant_b"), "AI Engineering", 1, None),
            (digest(key, "tenant_id", "tenant_b"), "Data Platform", 1, 60.0),
        ])


def test_existing_database_keeps_last_duplicate(tmp_path):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE cloud_assets (asset_id TEXT, risk_score INTEGER)")
        conn.executemany("INSERT INTO cloud_assets VALUES (?, ?)", [("a", 85), ("a", 92)])
        conn.commit()
    with closing(init_db(path)) as conn:
        assert conn.execute("SELECT * FROM cloud_assets").fetchall() == [("a", 92)]


def test_migration_matches_new_writes_and_rejects_changed_key(tmp_path):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE asset_owners (owner_id TEXT PRIMARY KEY, owner_name TEXT, department TEXT);
            INSERT INTO asset_owners VALUES ('own-1', 'Alice Sharma', 'Security');
            CREATE TABLE cloud_assets (asset_id TEXT, tenant_id TEXT, owner_id TEXT);
            INSERT INTO cloud_assets VALUES ('old', ' Tenant_A ', 'own-1');
        """)
    key = load_key()
    expected = (digest(key, "tenant_id", "tenant_a"), digest(key, "owner_id", "own-1"))
    assert digest(key, "tenant_id", "abc") != digest(key, "owner_id", "abc")
    for _ in range(2):
        with closing(init_db(path)) as db:
            assert db.execute("SELECT tenant_id, owner_id FROM cloud_assets").fetchone() == expected
            owners = db.execute("SELECT owner_id FROM asset_owners").fetchall()
            assert len(owners) == 3 and (expected[1],) in owners
            assert all(len(owner) == 64 for owner, in owners)
    identifiers.KEY_FILE.write_bytes(bytes(32))
    with pytest.raises(ValueError, match="Key mismatch"):
        init_db(path)
