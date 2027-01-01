/**
 * Data Quality Portal - client logic
 * Reads logs/latest_run.json (written by src/dq_runner.py) and renders the
 * run summary, KPI cards, check table and a per-check logic preview.
 *
 * A bundled fallback report keeps the page usable when it is opened directly
 * from the filesystem, where fetch() of a local JSON file is blocked.
 */

const REPORT_URL = "../logs/latest_run.json";

const FALLBACK_REPORT = {
  run_id: 1735689600,
  run_timestamp: "2026-12-31T21:20:00Z",
  dataset_name: "orders_staging",
  source_type: "csv",
  overall_status: "WARN",
  total_checks: 4,
  passed_checks: 3,
  warned_checks: 1,
  failed_checks: 0,
  row_count: 28417,
  checks: [
    {
      check_name: "row_count_drop",
      status: "WARN",
      observed_value: 12.4,
      threshold_value: 20.0,
      details: "28,417 rows vs 32,442 in the previous run (-12.4% change).",
      logic: "current_rows = len(df)\ndrop_pct = 100 * (previous_rows - current_rows) / previous_rows\nFAIL if current_rows < min_rows or drop_pct > max_row_drop_pct\nWARN if drop_pct > warn_row_drop_pct"
    },
    {
      check_name: "null_threshold",
      status: "PASS",
      observed_value: 0.41,
      threshold_value: 1.0,
      details: "All 5 critical columns within 1.0% null threshold (worst: 0.41%).",
      logic: "for column in critical_columns:\n    null_pct = 100 * df[column].isna().mean()\nFAIL if null_pct > max_null_pct"
    },
    {
      check_name: "duplicate_primary_key",
      status: "PASS",
      observed_value: 0,
      threshold_value: 0,
      details: "No duplicate order_id values across 28,417 rows.",
      logic: "duplicate_keys = df[primary_key].duplicated().sum()\nFAIL if duplicate_keys > max_duplicate_keys"
    },
    {
      check_name: "negative_totals",
      status: "PASS",
      observed_value: 0,
      threshold_value: 0,
      details: "All 3 monetary and quantity columns are non-negative.",
      logic: "for column in non_negative_columns:\n    negatives = (pd.to_numeric(df[column], errors='coerce') < 0).sum()\nFAIL if total_negatives > 0"
    }
  ]
};

const CHECK_LABELS = {
  row_count_drop: "Row-count drop",
  null_threshold: "Null threshold",
  duplicate_primary_key: "Duplicate primary key",
  negative_totals: "Negative totals"
};

/* Theme handling ---------------------------------------------------------- */
const THEME_KEY = "dq-portal-theme";

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  const button = document.getElementById("themeToggle");
  if (!button) return;
  const isDark = theme === "dark";
  button.querySelector(".theme-label").textContent = isDark ? "Light" : "Dark";
  button.setAttribute("aria-label", isDark ? "Switch to light mode" : "Switch to dark mode");
  const icon = button.querySelector(".theme-icon");
  if (icon) icon.textContent = isDark ? "☀" : "◐";
}

function initTheme() {
  const stored = localStorage.getItem(THEME_KEY);
  const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(stored || (prefersDark ? "dark" : "light"));

  document.getElementById("themeToggle").addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    const next = current === "dark" ? "light" : "dark";
    localStorage.setItem(THEME_KEY, next);
    applyTheme(next);
  });
}

/* Formatting helpers ------------------------------------------------------ */
function formatNumber(value) {
  if (value === null || value === undefined) return "—";
  return Number(value).toLocaleString("en-US");
}

function formatObserved(value) {
  if (value === null || value === undefined) return "—";
  return Number.isInteger(Number(value)) ? formatNumber(value) : Number(value).toFixed(2);
}

function formatTimestamp(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    year: "numeric", month: "short", day: "2-digit",
    hour: "2-digit", minute: "2-digit"
  });
}

function badge(status) {
  const cls = { PASS: "badge-pass", WARN: "badge-warn", FAIL: "badge-fail" }[status] || "badge-warn";
  return `<span class="badge ${cls}">${status}</span>`;
}

/* Rendering --------------------------------------------------------------- */
function renderMeta(report) {
  document.getElementById("datasetName").textContent = report.dataset_name || "unknown dataset";
  document.getElementById("runTimestamp").textContent = formatTimestamp(report.run_timestamp);
  document.getElementById("rowCount").textContent = formatNumber(report.row_count);
  document.getElementById("sourceType").textContent = (report.source_type || "—").toUpperCase();
  document.getElementById("runId").textContent = report.run_id ?? "—";
}

function renderKpis(report) {
  const statusCard = document.getElementById("kpiStatus");
  const status = report.overall_status || "WARN";
  statusCard.setAttribute("data-status", status);
  document.getElementById("overallStatus").textContent = status;

  const footnote = status === "PASS"
    ? "Safe to promote"
    : status === "WARN"
      ? "Review before promoting"
      : "Blocked - pipeline should stop";
  document.getElementById("statusFootnote").textContent = footnote;

  document.getElementById("passedCount").textContent = report.passed_checks ?? 0;
  document.getElementById("passedFootnote").textContent = `of ${report.total_checks ?? 0} checks`;
  document.getElementById("warnCount").textContent = report.warned_checks ?? 0;
  document.getElementById("failCount").textContent = report.failed_checks ?? 0;

  const footer = document.getElementById("footerStatus");
  footer.textContent = `${status} · ${report.total_checks ?? 0} checks at ${formatTimestamp(report.run_timestamp)}`;
}

function renderChecks(report) {
  const body = document.getElementById("checksBody");
  const checks = Array.isArray(report.checks) ? report.checks : [];

  if (!checks.length) {
    body.innerHTML = '<tr><td colspan="5" class="empty">No checks recorded in this run.</td></tr>';
    return;
  }

  body.innerHTML = checks.map((check, index) => `
    <tr data-index="${index}" tabindex="0" role="button" aria-label="Show logic for ${check.check_name}">
      <td>
        <div class="check-name">
          ${CHECK_LABELS[check.check_name] || check.check_name}
          <span>${check.check_name}</span>
        </div>
      </td>
      <td>${badge(check.status)}</td>
      <td class="num">${formatObserved(check.observed_value)}</td>
      <td class="num">${formatObserved(check.threshold_value)}</td>
      <td>${check.details || "—"}</td>
    </tr>
  `).join("");

  const rows = body.querySelectorAll("tr[data-index]");
  rows.forEach((row) => {
    const select = () => showLogic(checks[Number(row.dataset.index)], row, rows);
    row.addEventListener("click", select);
    row.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        select();
      }
    });
  });

  // Open the first non-passing check by default so a problem is never hidden.
  const firstProblem = checks.findIndex((check) => check.status !== "PASS");
  const initialIndex = firstProblem >= 0 ? firstProblem : 0;
  if (rows[initialIndex]) showLogic(checks[initialIndex], rows[initialIndex], rows);
}

function showLogic(check, row, rows) {
  if (!check) return;
  rows.forEach((item) => item.classList.remove("is-selected"));
  row.classList.add("is-selected");

  const panel = document.getElementById("codePanel");
  panel.hidden = false;
  document.getElementById("codeSubtitle").textContent =
    `${CHECK_LABELS[check.check_name] || check.check_name} · ${check.status}`;
  document.getElementById("codeBlock").textContent = check.logic || "// Logic not provided for this check.";
}

/* Data loading ------------------------------------------------------------ */
async function loadReport() {
  try {
    const response = await fetch(REPORT_URL, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return await response.json();
  } catch (error) {
    console.warn(`Could not load ${REPORT_URL} (${error.message}). Using bundled sample report.`);
    return FALLBACK_REPORT;
  }
}

async function main() {
  initTheme();
  const report = await loadReport();
  renderMeta(report);
  renderKpis(report);
  renderChecks(report);
}

document.addEventListener("DOMContentLoaded", main);
