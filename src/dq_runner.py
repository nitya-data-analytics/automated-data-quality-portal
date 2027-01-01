"""Automated pre-load data quality checks.

Validates any CSV file or MySQL staging table against four rules, writes a
structured JSON report for the reporting portal, logs every run to MySQL, and
exits non-zero when a critical check fails so the pipeline stops.

Usage
-----
    python src/dq_runner.py --source csv --path data/orders.csv
    python src/dq_runner.py --source csv --path data/orders.csv --config config/orders.json
    python src/dq_runner.py --source mysql --table orders_staging \
        --mysql-url mysql+pymysql://user:pass@localhost:3306/ecommerce_analytics
    python src/dq_runner.py --source csv --path data/orders.csv --fail-on warn

Checks
------
1. Row-count drop     current rows vs previous run and an absolute minimum
2. Null threshold     share of NULLs per critical column vs a maximum
3. Duplicate primary key   duplicate key values must be zero
4. Negative totals    monetary and quantity columns must be non-negative
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

DEFAULT_CONFIG = {
    "dataset_name": None,
    "critical_columns": [],
    "primary_key": None,
    "non_negative_columns": [],
    "max_null_pct": 1.0,
    "min_rows": 1,
    "max_row_drop_pct": 20.0,
    "warn_row_drop_pct": 10.0,
    "max_duplicate_keys": 0,
}

# Human-readable logic shown in the portal's code preview panel.
CHECK_LOGIC = {
    "row_count_drop": (
        "current_rows = len(df)\n"
        "drop_pct = 100 * (previous_rows - current_rows) / previous_rows\n"
        "FAIL if current_rows < min_rows or drop_pct > max_row_drop_pct\n"
        "WARN if drop_pct > warn_row_drop_pct"
    ),
    "null_threshold": (
        "for column in critical_columns:\n"
        "    null_pct = 100 * df[column].isna().mean()\n"
        "FAIL if null_pct > max_null_pct"
    ),
    "duplicate_primary_key": (
        "duplicate_keys = df[primary_key].duplicated().sum()\n"
        "FAIL if duplicate_keys > max_duplicate_keys"
    ),
    "negative_totals": (
        "for column in non_negative_columns:\n"
        "    negatives = (pd.to_numeric(df[column], errors='coerce') < 0).sum()\n"
        "FAIL if total_negatives > 0"
    ),
}


def load_config(path: str | None, dataset_name: str) -> dict:
    """Merge a JSON config file over the defaults."""
    config = dict(DEFAULT_CONFIG)
    if path:
        overrides = json.loads(Path(path).read_text())
        config.update(overrides)
    config["dataset_name"] = config.get("dataset_name") or dataset_name
    return config


def read_source(args) -> tuple[pd.DataFrame, str]:
    """Load the data from a CSV file or a MySQL staging table."""
    if args.source == "csv":
        if not args.path:
            raise SystemExit("--path is required when --source csv")
        df = pd.read_csv(args.path)
        return df, Path(args.path).stem
    if args.source == "mysql":
        if not args.table or not args.mysql_url:
            raise SystemExit("--table and --mysql-url are required when --source mysql")
        from sqlalchemy import create_engine

        engine = create_engine(args.mysql_url)
        df = pd.read_sql(f"SELECT * FROM {args.table}", engine)
        return df, args.table
    raise SystemExit(f"Unsupported source: {args.source}")


def previous_row_count(dataset_name: str, log_path: Path) -> int | None:
    """Read the previous row count for this dataset from the run log."""
    if not log_path.exists():
        return None
    try:
        previous = json.loads(log_path.read_text())
    except json.JSONDecodeError:
        return None
    if previous.get("dataset_name") != dataset_name:
        return None
    return previous.get("row_count")


def check_row_count(row_count: int, previous: int | None, config: dict) -> dict:
    """Regression check on volume: catches a truncated or broken extract."""
    min_rows = int(config["min_rows"])
    max_drop = float(config["max_row_drop_pct"])
    warn_drop = float(config["warn_row_drop_pct"])

    if previous is None or previous == 0:
        status = "PASS" if row_count >= min_rows else "FAIL"
        detail = ("No previous run on record; absolute minimum applied."
                  if status == "PASS" else f"Row count {row_count} is below minimum {min_rows}.")
        observed = float(row_count)
        threshold = float(min_rows)
    else:
        drop_pct = 100 * (previous - row_count) / previous
        if row_count < min_rows or drop_pct > max_drop:
            status = "FAIL"
        elif drop_pct > warn_drop:
            status = "WARN"
        else:
            status = "PASS"
        detail = (f"{row_count:,} rows vs {previous:,} in the previous run "
                  f"({-drop_pct:+.1f}% change).")
        observed = round(drop_pct, 4)
        threshold = max_drop

    return {
        "check_name": "row_count_drop",
        "status": status,
        "observed_value": observed,
        "threshold_value": threshold,
        "details": detail,
        "logic": CHECK_LOGIC["row_count_drop"],
    }


def check_null_threshold(df: pd.DataFrame, config: dict) -> dict:
    """Null concentration per critical column."""
    columns = [c for c in config["critical_columns"] if c in df.columns]
    max_null = float(config["max_null_pct"])

    if not columns:
        return {
            "check_name": "null_threshold",
            "status": "WARN",
            "observed_value": None,
            "threshold_value": max_null,
            "details": "No configured critical columns exist in the dataset.",
            "logic": CHECK_LOGIC["null_threshold"],
        }

    null_pct = {f"{c}": round(100 * df[c].isna().mean(), 4) for c in columns}
    worst = max(null_pct.values())
    offenders = [f"{c} ({p:.2f}%)" for c, p in null_pct.items() if p > max_null]

    if offenders:
        status = "FAIL"
        detail = f"Null rate above {max_null}% in: {', '.join(offenders)}."
    else:
        status = "PASS"
        detail = (f"All {len(columns)} critical columns within {max_null}% null threshold "
                  f"(worst: {worst:.2f}%).")

    return {
        "check_name": "null_threshold",
        "status": status,
        "observed_value": worst,
        "threshold_value": max_null,
        "details": detail,
        "logic": CHECK_LOGIC["null_threshold"],
    }


def check_duplicate_keys(df: pd.DataFrame, config: dict) -> dict:
    """Duplicate primary keys break downstream joins, so this is a hard fail."""
    key = config.get("primary_key")
    if not key or key not in df.columns:
        return {
            "check_name": "duplicate_primary_key",
            "status": "WARN",
            "observed_value": None,
            "threshold_value": float(config["max_duplicate_keys"]),
            "details": f"Primary key column '{key}' not found; check skipped.",
            "logic": CHECK_LOGIC["duplicate_primary_key"],
        }

    duplicates = int(df[key].duplicated().sum())
    allowed = int(config["max_duplicate_keys"])
    examples = df.loc[df[key].duplicated(keep=False), key].unique()[:5].tolist()

    if duplicates > allowed:
        status = "FAIL"
        detail = f"{duplicates:,} duplicate {key} values, e.g. {examples}."
    else:
        status = "PASS"
        detail = f"No duplicate {key} values across {len(df):,} rows."

    return {
        "check_name": "duplicate_primary_key",
        "status": status,
        "observed_value": float(duplicates),
        "threshold_value": float(allowed),
        "details": detail,
        "logic": CHECK_LOGIC["duplicate_primary_key"],
    }


def check_negative_totals(df: pd.DataFrame, config: dict) -> dict:
    """Negative money or quantity values usually mean a broken sign convention."""
    columns = [c for c in config["non_negative_columns"] if c in df.columns]
    if not columns:
        return {
            "check_name": "negative_totals",
            "status": "WARN",
            "observed_value": None,
            "threshold_value": 0.0,
            "details": "No configured numeric columns exist in the dataset.",
            "logic": CHECK_LOGIC["negative_totals"],
        }

    per_column = {}
    for column in columns:
        numeric = pd.to_numeric(df[column], errors="coerce")
        per_column[column] = int((numeric < 0).sum())

    total_negatives = sum(per_column.values())
    offenders = [f"{c} ({n:,})" for c, n in per_column.items() if n]

    if total_negatives > 0:
        status = "FAIL"
        detail = f"Negative values found in: {', '.join(offenders)}."
    else:
        status = "PASS"
        detail = f"All {len(columns)} monetary and quantity columns are non-negative."

    return {
        "check_name": "negative_totals",
        "status": status,
        "observed_value": float(total_negatives),
        "threshold_value": 0.0,
        "details": detail,
        "logic": CHECK_LOGIC["negative_totals"],
    }


def log_to_mysql(report: dict, checks: list[dict], mysql_url: str, source_type: str,
                 duration_ms: int) -> None:
    """Persist the run and its check results to MySQL."""
    from sqlalchemy import create_engine, text

    engine = create_engine(mysql_url)
    with engine.begin() as connection:
        result = connection.execute(
            text("""
                INSERT INTO dq_runs
                    (run_timestamp, dataset_name, source_type, overall_status,
                     total_checks, failed_checks, row_count, duration_ms)
                VALUES
                    (:run_timestamp, :dataset_name, :source_type, :overall_status,
                     :total_checks, :failed_checks, :row_count, :duration_ms)
            """),
            {
                "run_timestamp": report["run_timestamp"].replace("Z", ""),
                "dataset_name": report["dataset_name"],
                "source_type": source_type,
                "overall_status": report["overall_status"],
                "total_checks": report["total_checks"],
                "failed_checks": report["failed_checks"],
                "row_count": report["row_count"],
                "duration_ms": duration_ms,
            },
        )
        run_id = result.lastrowid

        for check in checks:
            connection.execute(
                text("""
                    INSERT INTO dq_check_results
                        (run_id, check_name, status, observed_value, threshold_value, details)
                    VALUES
                        (:run_id, :check_name, :status, :observed_value, :threshold_value, :details)
                """),
                {
                    "run_id": run_id,
                    "check_name": check["check_name"],
                    "status": check["status"],
                    "observed_value": check["observed_value"],
                    "threshold_value": check["threshold_value"],
                    "details": check["details"][:500],
                },
            )
    print(f"Logged run {run_id} to MySQL.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run data quality checks.")
    parser.add_argument("--source", choices=["csv", "mysql"], default="csv")
    parser.add_argument("--path", help="path to the CSV file")
    parser.add_argument("--table", help="MySQL staging table name")
    parser.add_argument("--mysql-url", help="SQLAlchemy URL for MySQL logging and reads")
    parser.add_argument("--config", help="path to a JSON check configuration")
    parser.add_argument("--log-dir", default="logs")
    parser.add_argument("--fail-on", choices=["fail", "warn"], default="fail",
                        help="exit non-zero on FAIL (default) or on WARN or worse")
    args = parser.parse_args()

    started = time.perf_counter()
    df, default_name = read_source(args)
    config = load_config(args.config, default_name)

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "latest_run.json"

    row_count = int(len(df))
    previous = previous_row_count(config["dataset_name"], log_path)

    checks = [
        check_row_count(row_count, previous, config),
        check_null_threshold(df, config),
        check_duplicate_keys(df, config),
        check_negative_totals(df, config),
    ]

    failed = sum(1 for c in checks if c["status"] == "FAIL")
    warned = sum(1 for c in checks if c["status"] == "WARN")
    overall = "FAIL" if failed else ("WARN" if warned else "PASS")

    report = {
        "run_id": int(time.time()),
        "run_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "dataset_name": config["dataset_name"],
        "source_type": args.source,
        "overall_status": overall,
        "total_checks": len(checks),
        "passed_checks": sum(1 for c in checks if c["status"] == "PASS"),
        "warned_checks": warned,
        "failed_checks": failed,
        "row_count": row_count,
        "checks": checks,
    }
    log_path.write_text(json.dumps(report, indent=2))

    duration_ms = int((time.perf_counter() - started) * 1000)

    # Console summary
    print(f"\nData quality run - {report['dataset_name']} ({args.source})")
    print(f"Timestamp : {report['run_timestamp']}")
    print(f"Rows      : {row_count:,}")
    print("-" * 78)
    for check in checks:
        print(f"[{check['status']:<4}] {check['check_name']:<24} {check['details']}")
    print("-" * 78)
    print(f"Result: {overall}  ({report['passed_checks']} passed, "
          f"{warned} warnings, {failed} failed) in {duration_ms} ms")
    print(f"Report written to {log_path}")

    if args.mysql_url:
        try:
            log_to_mysql(report, checks, args.mysql_url, args.source, duration_ms)
        except Exception as error:  # logging must not hide the validation result
            print(f"Warning: could not log to MySQL ({error}).")

    if args.fail_on == "warn" and overall in {"WARN", "FAIL"}:
        return 1
    return 1 if overall == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
