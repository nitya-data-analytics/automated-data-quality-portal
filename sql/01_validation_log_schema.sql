-- Project: Automated Data Quality & Alert Portal
-- File: sql/01_validation_log_schema.sql
-- Purpose: Persist every validation run and its individual check results.

CREATE DATABASE IF NOT EXISTS data_quality
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_0900_ai_ci;

USE data_quality;

DROP TABLE IF EXISTS dq_check_results;
DROP TABLE IF EXISTS dq_runs;

-- One row per pipeline execution.
CREATE TABLE dq_runs (
    run_id          INT           NOT NULL AUTO_INCREMENT,
    run_timestamp   DATETIME      NOT NULL,
    dataset_name    VARCHAR(100)  NOT NULL,
    source_type     VARCHAR(20)   NOT NULL,          -- csv or mysql
    overall_status  ENUM('PASS','WARN','FAIL') NOT NULL,
    total_checks    SMALLINT      NOT NULL,
    failed_checks   SMALLINT      NOT NULL,
    row_count       BIGINT        NULL,
    duration_ms     INT           NULL,
    PRIMARY KEY (run_id),
    KEY ix_runs_dataset_time (dataset_name, run_timestamp)
) ENGINE = InnoDB;

-- One row per check within a run.
CREATE TABLE dq_check_results (
    check_id         INT           NOT NULL AUTO_INCREMENT,
    run_id           INT           NOT NULL,
    check_name       VARCHAR(100)  NOT NULL,
    status           ENUM('PASS','WARN','FAIL') NOT NULL,
    observed_value   DECIMAL(18,4) NULL,
    threshold_value  DECIMAL(18,4) NULL,
    details          VARCHAR(500)  NULL,
    PRIMARY KEY (check_id),
    KEY ix_results_run (run_id),
    KEY ix_results_status (status),
    CONSTRAINT fk_results_run FOREIGN KEY (run_id)
        REFERENCES dq_runs (run_id) ON DELETE CASCADE
) ENGINE = InnoDB;

-- Handy monitoring queries.
-- Latest run summary:
SELECT r.run_id, r.run_timestamp, r.dataset_name, r.overall_status,
       r.total_checks, r.failed_checks, r.row_count
FROM dq_runs r
ORDER BY r.run_timestamp DESC
LIMIT 10;

-- Failure rate by check over the last 30 days, to spot a chronically flaky rule:
SELECT c.check_name,
       SUM(c.status = 'FAIL') AS failures,
       SUM(c.status = 'WARN') AS warnings,
       COUNT(*)               AS runs
FROM dq_check_results c
JOIN dq_runs r ON r.run_id = c.run_id
WHERE r.run_timestamp >= NOW() - INTERVAL 30 DAY
GROUP BY c.check_name
ORDER BY failures DESC;
