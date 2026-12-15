"""Run with python dashboard.py to inspect the collector and SQLite locally."""
import json
import sqlite3
from collections import Counter
from contextlib import closing
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template

import requests

from identifiers import load_key, protect_ids, verify_key
from pipeline import DB_PATH, clean_record, fetch_all_assets

ROOT = Path(__file__).resolve().parent
FIELDS = ("asset_id", "name", "tenant_id", "owner_id", "provider", "risk_score")


def saved_rows():
    path = ROOT / DB_PATH
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        verify_key(db, load_key())
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT asset_id, name, tenant_id, owner_id, provider, risk_score, region "
            "FROM cloud_assets ORDER BY asset_id"
        )]


def display_fields(row):
    # Only these fields reach the browser, including in the expanded JSON.
    fields = {key: row.get(key) for key in FIELDS}
    fields["region"] = row.get("region", (row.get("metadata") or {}).get("region"))
    return fields


def record_html(row, repeated, key):
    issues = []
    if repeated:
        issues.append("Repeated ID")
    if row["risk_score"] is None:
        issues.append("Missing score")
    elif isinstance(row["risk_score"], str):
        issues.append("Text score")
    if not row["region"]:
        issues.append("No region")
    if row["tenant_id"] != (row["tenant_id"] or "").lower():
        issues.append("Tenant case")
    labels = "".join(f"<mark>{issue}</mark>" for issue in issues)
    if key is not None:
        row = protect_ids(row, key)
    values = {k: escape(str(v)) if v is not None else "—" for k, v in row.items()}
    score = escape(json.dumps(row["risk_score"]))
    return f"""
    <details class="{'repeat' if repeated else 'single'}">
      <summary>
        <span><strong>{values['name']}</strong><small>{values['asset_id']}</small></span>
        <span>{values['provider']}<small>{values['region']}</small></span>
        <span>{values['tenant_id'][:10]}…<small>{values['owner_id'][:10]}…</small></span>
        <code>{score}</code>
        <span>{labels or '<b>Clear</b>'}</span>
      </summary>
      <pre>{escape(json.dumps(row, indent=2))}</pre>
    </details>"""


PAGES = {"/": "All records", "/api": "API records", "/cleaned": "Cleaned", "/database": "SQLite"}


def render_section(path, records, message):
    try:
        if path == "/cleaned":
            records = [clean_record(r) for r in records]
        rows = [display_fields(r) for r in records]
    except (ValueError, KeyError, TypeError, AttributeError):
        rows = []
        message = "Unexpected record format. Check the collector response."
    if not rows and not message:
        message = ("No saved assets yet. Run python pipeline.py and refresh."
                   if path == "/database" else "The collector returned no records.")

    key = None if path == "/database" else load_key()
    counts = Counter(r["asset_id"] for r in rows)
    template = Template((ROOT / "dashboard_section.html").read_text(encoding="utf-8"))
    return template.substitute(
        title=PAGES[path],
        total=len(rows), unique=len(counts), extra=len(rows) - len(counts),
        missing=sum(r["risk_score"] is None for r in rows),
        records="".join(record_html(r, counts[r["asset_id"]] > 1, key) for r in rows),
        message=message,
        disabled="disabled" if len(rows) == len(counts) else "",
    )


def render(path):
    sections = []
    if path != "/database":
        # Both previews use the same fetch, including duplicate records.
        raw, error = [], ""
        try:
            raw = fetch_all_assets()
        except requests.RequestException:
            error = "Collector unavailable. Run python mock_api.py and refresh."
        except (ValueError, KeyError, TypeError, AttributeError):
            error = "Unexpected collector response."
        for stage in ("/api", "/cleaned"):
            if path in ("/", stage):
                sections.append(render_section(stage, raw, error))

    if path in ("/", "/database"):
        try:
            sections.append(render_section("/database", saved_rows(), ""))
        except ValueError:
            sections.append(render_section("/database", [], "Restore the original .hmac-key for this database."))
        except sqlite3.Error:
            sections.append(render_section("/database", [], "Could not read cloud_assets."))

    links = []
    for url, title in PAGES.items():
        current = ' aria-current="page"' if url == path else ""
        links.append(f'<a href="{url}"{current}>{title}</a>')
    template = Template((ROOT / "dashboard.html").read_text(encoding="utf-8"))
    return template.substitute(links="".join(links), sections="".join(sections))


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in PAGES:
            self.send_error(404)
            return
        body = render(self.path).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8765), Dashboard) as server:
        print("Asset inspector running at http://127.0.0.1:8765/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
