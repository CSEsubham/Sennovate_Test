import json
import sqlite3
from contextlib import closing

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from identifiers import digest, load_key, migrate_ids, protect_ids, verify_key

API_BASE_URL = "http://127.0.0.1:8000/api/v1/assets"
DB_PATH = "assets.db"

def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    key = load_key()
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            initialize_tables(conn, key)
    except Exception:
        conn.close()
        raise
    return conn


def initialize_tables(conn, key):
    cur = conn.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS asset_owners (owner_id TEXT PRIMARY KEY, owner_name TEXT NOT NULL, department TEXT NOT NULL)")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS cloud_assets (
            asset_id TEXT NOT NULL, name TEXT, tenant_id TEXT, owner_id TEXT,
            provider TEXT, risk_score INTEGER, region TEXT, raw_metadata TEXT
        )
    """)
    # A unique index also upgrades databases created by the starter script.
    index_sql = "CREATE UNIQUE INDEX IF NOT EXISTS cloud_assets_id ON cloud_assets(asset_id)"
    try:
        cur.execute(index_sql)
    except sqlite3.IntegrityError:
        # Legacy duplicates follow the same last-record-wins rule as the upsert.
        cur.execute("""
            DELETE FROM cloud_assets
            WHERE asset_id IS NOT NULL AND rowid NOT IN (
                SELECT MAX(rowid) FROM cloud_assets GROUP BY asset_id
            )
        """)
        cur.execute(index_sql)
    migrate_ids(conn, key)
    owners = [
        ("own-1", "Alice Sharma", "Security"),
        ("own-2", "Bob Verma", "Data Platform"),
        ("own-3", "Charlie Rao", "AI Engineering"),
    ]
    cur.executemany("INSERT OR IGNORE INTO asset_owners VALUES (?, ?, ?)", [
        (digest(key, "owner_id", owner), name, department)
        for owner, name, department in owners
    ])

def fetch_all_assets(base_url: str = API_BASE_URL) -> list[dict]:
    retries = Retry(
        total=3,
        backoff_factor=0.5,
        status_forcelist=(429, 500),
        respect_retry_after_header=True,
    )
    all_records = []
    page = 1
    with requests.Session() as session:
        session.mount("http://", HTTPAdapter(max_retries=retries))
        session.mount("https://", HTTPAdapter(max_retries=retries))
        while page is not None:
            response = session.get(base_url, params={"page": page}, timeout=5)
            response.raise_for_status()
            payload = response.json()
            all_records.extend(payload["data"])
            page = payload["next_page"]
    return all_records

def clean_record(raw: dict) -> dict:
    # Keep only the region. Even raw_config can contain secrets inside JSON text.
    metadata = raw.get("metadata")
    region = metadata.get("region") if isinstance(metadata, dict) else None
    region = region.strip() or None if isinstance(region, str) else None
    safe_metadata = {"region": region} if region else {}

    # Unknown scores stay missing so they won't lower the SQL average.
    score = raw.get("risk_score")
    if isinstance(score, str):
        try:
            score = int(score)
        except ValueError:
            score = None
    elif type(score) is not int:
        score = None

    return {
        "asset_id": raw["asset_id"],
        "name": raw["name"],
        "tenant_id": raw["tenant_id"].strip().lower(),
        "owner_id": raw["owner_id"],
        "provider": raw["provider"],
        "risk_score": score,
        "region": region,
        "raw_metadata": json.dumps(safe_metadata),
    }

def save_assets(conn: sqlite3.Connection, records: list[dict]) -> None:
    key = load_key()
    verify_key(conn, key)
    with conn:
        conn.executemany("""
            INSERT INTO cloud_assets (
                asset_id, name, tenant_id, owner_id, provider, risk_score, region, raw_metadata
            ) VALUES (
                :asset_id, :name, :tenant_id, :owner_id, :provider, :risk_score, :region, :raw_metadata
            )
            ON CONFLICT(asset_id) DO UPDATE SET
                name = excluded.name,
                tenant_id = excluded.tenant_id,
                owner_id = excluded.owner_id,
                provider = excluded.provider,
                risk_score = excluded.risk_score,
                region = excluded.region,
                raw_metadata = excluded.raw_metadata
        """, (protect_ids(record, key) for record in records))

def get_tenant_risk_summary(conn: sqlite3.Connection) -> list[tuple]:
    cur = conn.cursor()
    cur.execute("""
        SELECT a.tenant_id, o.department, COUNT(a.asset_id), ROUND(AVG(a.risk_score), 2)
        FROM cloud_assets a JOIN asset_owners o ON a.owner_id = o.owner_id
        GROUP BY a.tenant_id, o.department ORDER BY a.tenant_id, o.department
    """)
    return cur.fetchall()

def run_pipeline(db_path: str = DB_PATH, base_url: str = API_BASE_URL) -> None:
    records = [clean_record(r) for r in fetch_all_assets(base_url)]
    with closing(init_db(db_path)) as conn:
        save_assets(conn, records)

if __name__ == "__main__":
    run_pipeline()
    print("Pipeline finished.")
