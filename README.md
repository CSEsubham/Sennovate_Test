# Data Engineer Intern Practical Assessment

**Estimated Effort:** 60–75 minutes (No strict timer — complete at your own pace before the deadline)  
**Stack:** Python 3, requests/httpx, SQLite, pytest

## Setup
1. `pip install -r requirements.txt`
2. Terminal 1: `python mock_api.py`
3. Terminal 2: `python pipeline.py`

## Your Mission
1. **API Collector (`fetch_all_assets`):** Dynamically paginate all pages; handle `429` (respect `Retry-After`) and `500` errors with retries/timeouts.
2. **Data Cleaning & Security (`clean_record`):** Inspect the raw API JSON—find and fix all data quality and PII/secret issues before saving to DB. Normalize `tenant_id` casing and handle null/string `risk_score`.
3. **Idempotent SQL (`init_db`, `save_assets`, `get_tenant_risk_summary`):** Running `pipeline.py` twice must keep 4 unique rows (`ON CONFLICT DO UPDATE`). Use parameterized queries and fix the SQL `JOIN`.
4. **Tests (`tests/test_pipeline.py`):** Add at least 3 `pytest` tests for PII scrubbing, idempotency, and edge cases.

## Submission
1. Push your fixes to your **Public** GitHub repository and ensure **GitHub Actions** passes (green checkmark).
2. Submit your Repo URL + a **3–5 minute unedited screen recording** (Loom or Google Drive) showing:
   - Running `python pipeline.py` twice and verifying `assets.db` stays at 4 rows.
   - Running `python -m pytest -v` with all tests passing.
   - Explaining one undocumented data or security issue you discovered and how you fixed it.

---

## My solution and results

I collected **5 records from 3 API pages** and saved **4 unique assets**. The difference came from `ast-101`, which appeared twice with an updated risk score. I ran the pipeline twice and verified that both runs produced the same four rows.

### Task 1 — Collect every API page

The original loop requested only pages 1 and 2. I changed [`fetch_all_assets()`](pipeline.py) to start at page 1 and follow the API’s `next_page` value until it returns `null`. This keeps the collector independent of the number of pages.

I configured a `requests.Session` with up to three retries per request, exponential backoff, and a five-second timeout for connection and read operations. The collector respects `Retry-After` and raises an error if a page still fails, so an incomplete collection cannot silently pass as a successful run.

| Page | What happened during the local check | Records collected |
| --- | --- | ---: |
| 1 | Succeeded on the first request | 2 |
| 2 | Returned HTTP 429. The collector waited one second and retried successfully. | 2 |
| 3 | Returned HTTP 500. The retry succeeded. | 1 |

Both collector runs returned all five records. I kept both versions of `ast-101` so the database could apply the later update.

### Task 2 — Clean records and protect sensitive data

I used [`clean_record()`](pipeline.py) to normalize each record before saving it.

| Issue | My approach | Result |
| --- | --- | --- |
| Inconsistent tenant IDs | Trim whitespace and convert to lowercase before hashing | `Tenant_A` and `tenant_a` identify the same tenant |
| Text risk score | Parse integer strings | `"42"` becomes the integer `42` |
| Missing or invalid score | Preserve an unknown value as `None` | SQLite stores `NULL`, which `AVG()` skips. A real zero still counts. |
| Missing metadata | Check the type before reading the region | `ast-102` has a null region and empty metadata `{}` |

**Hidden security issue.** I found a secret token inside `ast-103`’s `raw_config` field. It was embedded in a JSON string, so a check for top-level secret fields would have missed it. The pipeline only needs the region, so I rebuild the metadata using that field alone. This also excludes API keys and contact emails. All five records passed through cleaning.

**My additional privacy feature.** I wanted to hide owner and tenant IDs while keeping the SQL join and tenant grouping usable. I implemented HMAC-SHA256 in [identifiers.py](identifiers.py). Both tables use the same owner hashing rule, and tenant IDs use a separate field label. The same input produces a consistent pseudonym across runs with the same key.

The pipeline migrates existing IDs on first use. The dashboard and pipeline share a private, Git-ignored `.hmac-key` file. Keep a secure backup separate from `assets.db`. If the key changes, writes stop until the original key is restored. This protection covers identifiers only. The mock API still returns the original IDs, and owner and asset names remain readable in SQLite.

### Task 3 — Keep one row per asset

In [pipeline.py](pipeline.py), I added a unique index on `asset_id` and used parameterized `executemany()` with `ON CONFLICT(asset_id) DO UPDATE`. When an ID repeats, the last record received wins. For `ast-101`, page 2 updated the score from 85 to 92.

| Asset ID | Risk score after run 1 | Risk score after run 2 |
| --- | ---: | ---: |
| `ast-101` | 92 | 92 |
| `ast-102` | 42 | 42 |
| `ast-103` | NULL | NULL |
| `ast-104` | 60 | 60 |

I fixed `get_tenant_risk_summary()` by joining `cloud_assets.owner_id` to `asset_owners.owner_id` and grouping by tenant and department. The summary returned four groups. Security had an average score of 92. AI Engineering had one asset with an unknown score, so its average remained `NULL`.

### Task 4 — Test the pipeline

I added six tests to [tests/test_pipeline.py](tests/test_pipeline.py) alongside the original owner initialization test. They cover metadata scrubbing, tenant and score normalization, repeated saves, department summaries, legacy duplicates, and migration with key mismatch detection.

**Local result** — 7 tests passed. The local Python environment emitted one LibreSSL compatibility warning. I also checked pagination and retries separately against the running mock API.

### Reproduce the results

After installing the dependencies, keep `python mock_api.py` running in one terminal. In a second terminal, run the following from the project directory.

```bash
python pipeline.py
sqlite3 assets.db "SELECT COUNT(*), COUNT(DISTINCT asset_id) FROM cloud_assets;"
python pipeline.py
sqlite3 assets.db "SELECT COUNT(*), COUNT(DISTINCT asset_id) FROM cloud_assets;"
python -m pytest -v
```

Both queries should print `4|4`, meaning four rows and four distinct asset IDs.

### My additional feature — Read-only dashboard

I built [Asset Inspector](dashboard.py) to see where records change. Run `python dashboard.py` and open [All records](http://127.0.0.1:8765/). The page shows five API records, five cleaned records, and four saved rows together. The first two views fetch fresh data from the mock API. The SQLite view reads the last saved run.

Select **Repeated IDs only** in the API section to compare the two scores for `ast-101`, then check the SQLite section for the single saved score of 92. Expand a row to see its JSON with pseudonymized IDs and only the region from metadata.
