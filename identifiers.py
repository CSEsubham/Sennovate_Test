"""Stable, field-specific pseudonyms for the pipeline and dashboard."""
import hmac
import os
import secrets
from pathlib import Path

KEY_FILE = Path(__file__).with_name(".hmac-key")


def load_key():
    try:
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        key = KEY_FILE.read_bytes()
        if len(key) != 32:
            raise ValueError("Invalid .hmac-key. Restore the original key file.")
        return key
    with os.fdopen(fd, "wb") as output:
        key = secrets.token_bytes(32)
        output.write(key)
        return key


def digest(key, field, value):
    if field == "tenant_id":
        value = value.strip().lower()
    return hmac.digest(key, f"{field}\0{value}".encode(), "sha256").hex()


def protect_ids(record, key):
    return {
        **record,
        "owner_id": digest(key, "owner_id", record["owner_id"]),
        "tenant_id": digest(key, "tenant_id", record["tenant_id"]),
    }


def verify_key(conn, key):
    row = conn.execute("SELECT key_check FROM identifier_settings").fetchone()
    if row != (digest(key, "key_check", "v1"),):
        raise ValueError("Key mismatch. Restore the original .hmac-key for this database.")


def migrate_ids(conn, key):
    """Upgrade plaintext databases once, inside the caller's transaction."""
    conn.execute("CREATE TABLE IF NOT EXISTS identifier_settings (key_check TEXT NOT NULL)")
    if conn.execute("SELECT 1 FROM identifier_settings").fetchone():
        verify_key(conn, key)
        return

    for table in ("asset_owners", "cloud_assets"):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for field in ("owner_id", "tenant_id"):
            if field in columns:
                conn.create_function("hash_id", 1, lambda value: digest(key, field, value))
                conn.execute(f"UPDATE {table} SET {field} = hash_id({field}) WHERE {field} IS NOT NULL")
    conn.create_function("hash_id", 1, None)
    conn.execute("INSERT INTO identifier_settings VALUES (?)", (digest(key, "key_check", "v1"),))
