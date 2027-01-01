# Automated Data Quality & Alert Portal

A pre-load data quality gate for analytics pipelines, plus a single-page portal that shows the latest run. The Python runner validates any CSV or MySQL staging table against four rules, logs every run to MySQL and JSON, and exits non-zero when a critical check fails so a broken load never reaches production tables.

## Business problem

Analysts usually discover a bad load after it has already reached a dashboard, which means a day spent tracing a number that no longer reconciles. Checking data quality by hand does not scale and leaves no audit trail.

This project makes validation automatic and visible:
- Four checks that cover the failure modes that actually occur: truncated extracts, missing keys, duplicate keys and sign-flipped amounts.
- Every run persisted to MySQL with a per-check audit row, so you can prove what the data looked like before a load.
- A pipeline-friendly exit code, so an orchestrator stops on failure without custom glue.
- A browser portal that answers "is today's data safe to use" in one screen, in light or dark mode.

## Architecture

```
   source data                validation              storage                 reporting
┌───────────────┐      ┌──────────────────┐    ┌──────────────────┐    ┌──────────────────┐
│ CSV extract   │─────▶│  src/dq_runner.py │───▶│ dq_runs          │    │                  │
│ or MySQL      │      │  4 automated      │    │ dq_check_results │    │  portal/         │
│ staging table │      │  checks           │    │ (MySQL)          │    │  index.html      │
└───────────────┘      └──────────────────┘    └──────────────────┘    │  reads           │
                              │                                        │  logs/           │
                              ▼                                        │  latest_run.json │
                       logs/latest_run.json ─────────────────────────▶ │                  │
                       (structured JSON)                              └──────────────────┘
                              │
                              ▼
                       exit code 0 / 1  ──▶  pipeline gate
```

## The four checks

| Check | Rule | Why it matters |
| --- | --- | --- |
| Row-count drop | Fails below `min_rows` or above a `max_row_drop_pct` drop versus the previous run; warns above a softer threshold | Catches truncated files and broken upstream queries, the most common silent failure |
| Null threshold | Fails when any critical column exceeds `max_null_pct` (default 1%) | A missing customer ID or date breaks joins and cohorts downstream |
| Duplicate primary key | Fails when duplicate key values exist | Duplicates inflate revenue and break one-to-many joins |
| Negative totals | Fails when quantity or monetary columns contain values below zero | Almost always a sign convention or refund-handling defect |

Thresholds live in a JSON config, so a new dataset is onboarded without touching code. See `config/orders.json`.

## Logging

Every run writes two places:

1. **`logs/latest_run.json`** - the structured report the portal reads. Includes the overall status, counts, and per-check observed value, threshold, details and the check logic shown in the portal.
2. **MySQL** - a row in `dq_runs` plus one row per check in `dq_check_results`, with a foreign key between them. The schema in `sql/01_validation_log_schema.sql` also ships two monitoring queries: recent runs, and 30-day failure rate by check to find chronically flaky rules.

Exit codes: `0` when the run passes, `1` on failure, so `python src/dq_runner.py || exit 1` works in any orchestrator. Add `--fail-on warn` to treat warnings as blocking.

## Portal

`portal/index.html` is a dependency-free single page (HTML, CSS, vanilla JS).

- Light / dark toggle, with the preference saved in `localStorage` and the OS theme respected on first visit.
- Four KPI cards: overall status, checks passed, warnings, failures.
- Colour-coded PASS / WARN / FAIL badges in the check table, each row showing observed value, threshold and a plain-English explanation.
- Click any row to open a code preview panel with that check's logic.
- Responsive: the table collapses to stacked cards under 720px.
- Falls back to a bundled sample report when the page is opened directly from disk, where a local `fetch` is blocked, so the layout is always viewable.

| Light mode | Dark mode |
| --- | --- |
| ![Portal light mode](docs/portal_light.png) | ![Portal dark mode](docs/portal_dark.png) |

## Tested behaviour

Results from running the runner against the included `data/sample_orders.csv`:

```
Data quality run - orders_staging (csv)
Rows      : 2,000
[PASS] row_count_drop           No previous run on record; absolute minimum applied.
[PASS] null_threshold           All 5 critical columns within 1.0% null threshold (worst: 0.15%).
[PASS] duplicate_primary_key    No duplicate order_id values across 2,000 rows.
[PASS] negative_totals          All 3 monetary and quantity columns are non-negative.
Result: PASS  (4 passed, 0 warnings, 0 failed)
```

And against a deliberately corrupted copy with nulls, duplicated keys and negative amounts:

```
[FAIL] null_threshold           Null rate above 1.0% in: country (6.14%).
[FAIL] duplicate_primary_key    3 duplicate order_id values, e.g. ['ORD-100000', 'ORD-100001', 'ORD-100002'].
[FAIL] negative_totals          Negative values found in: total_amount (8).
Result: FAIL  (1 passed, 0 warnings, 3 failed)
exit=1
```

## How to run

```bash
# 1. Install dependencies
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 2. Create the logging schema in MySQL
#    Run sql/01_validation_log_schema.sql in MySQL Workbench

# 3. Validate a CSV
python src/dq_runner.py --source csv --path data/sample_orders.csv --config config/orders.json

# 4. Validate a MySQL staging table and log the run to MySQL
python src/dq_runner.py --source mysql --table orders_staging \
  --config config/orders.json \
  --mysql-url mysql+pymysql://root:password@localhost:3306/ecommerce_analytics

# 5. Open the portal
#    Open portal/index.html in a browser, or serve the repo root:
python -m http.server 8000
#    then visit http://localhost:8000/portal/
```

Running the CSV check writes `logs/latest_run.json`, so opening the portal after a run shows live results.

## Full loop test

1. Run `python src/dq_runner.py --source csv --path data/sample_orders.csv --config config/orders.json`.
2. Confirm `logs/latest_run.json` is updated with a new timestamp.
3. Open `portal/index.html` and confirm the KPIs and check table match the console output.
4. Point the runner at a corrupted file and confirm the portal shows red FAIL badges and the process exits with code 1.

## Repository structure

```
automated-data-quality-portal/
├── sql/
│   └── 01_validation_log_schema.sql
├── src/
│   └── dq_runner.py
├── portal/
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── config/
│   └── orders.json            # thresholds per dataset
├── data/
│   └── sample_orders.csv      # demo dataset
├── logs/
│   └── latest_run.json        # latest run report
├── docs/                      # screenshots
├── requirements.txt
└── README.md
```

## Tools

Python, pandas, SQLAlchemy, MySQL 8.0, HTML5, CSS3 (custom properties, grid, responsive breakpoints), vanilla JavaScript (fetch, localStorage, DOM rendering)

## Author

Nitya Patel, Data Analyst
