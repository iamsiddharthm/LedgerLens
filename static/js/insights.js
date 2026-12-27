/** Subscriptions, Unusual Spike Alerts, Categories/Rules management, and SQL EXPLAIN drawer. */

import { apiFetch, escapeHtml, fmtDate, fmtINR, fmtMonth, showToast } from "./api.js";

let currentSqlQueryId = null;
let lastSqlCache = {};
let onMutated = () => {};
let getMonth = () => "";

export function initInsights(opts) {
  onMutated = opts.onMutated;
  getMonth = opts.getMonth;

  document.getElementById("rescan-subs-btn")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/subscriptions/detect", { method: "POST" });
      showToast(`SQL scan finished in ${res.detect_query_ms} ms — ${res.detected_count} recurring bills detected.`, "success");
      await onMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("show-dismissed-toggle")?.addEventListener("change", () => loadAnomalies());

  document.getElementById("add-rule-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/rules", {
        method: "POST",
        body: {
          pattern: document.getElementById("rule-pattern-input").value.trim(),
          match_type: document.getElementById("rule-type-select").value,
          category_id: Number(document.getElementById("rule-cat-select").value),
          priority: Number(document.getElementById("rule-priority-input").value || 25),
        },
      });
      document.getElementById("rule-pattern-input").value = "";
      showToast("Categorization rule saved.", "success");
      await loadCategoriesAndRules();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("reapply-rules-btn")?.addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/rules/reapply", { method: "POST" });
      showToast(`Checked ${res.checked} fallback rows; re-categorized ${res.updated}.`, "success");
      await onMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("open-add-cat-btn")?.addEventListener("click", () => {
    document.getElementById("add-cat-modal").hidden = false;
  });

  document.getElementById("add-cat-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiFetch("/api/categories", {
        method: "POST",
        body: {
          name: document.getElementById("new-cat-name").value.trim(),
          monthly_budget: Number(document.getElementById("new-cat-budget").value || 0),
          color_hex: document.getElementById("new-cat-color").value,
        },
      });
      document.getElementById("new-cat-name").value = "";
      document.getElementById("add-cat-modal").hidden = true;
      showToast("Category created.", "success");
      await onMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // SQL Drawer
  const closeDrawer = () => {
    document.getElementById("sql-drawer").hidden = true;
    document.getElementById("sql-drawer-backdrop").hidden = true;
  };
  document.getElementById("close-sql-drawer-btn")?.addEventListener("click", closeDrawer);
  document.getElementById("sql-drawer-backdrop")?.addEventListener("click", closeDrawer);

  document.getElementById("copy-sql-btn")?.addEventListener("click", async () => {
    const code = document.getElementById("sql-drawer-code").textContent;
    await navigator.clipboard?.writeText(code);
    showToast("SQL copied to clipboard.", "success");
  });

  document.getElementById("run-explain-btn")?.addEventListener("click", async () => {
    if (!currentSqlQueryId) return;
    try {
      const res = await apiFetch("/api/analytics/explain", {
        method: "POST",
        body: { query_id: currentSqlQueryId, month: getMonth() || undefined },
      });
      document.getElementById("sql-explain-section").hidden = false;
      document.getElementById("sql-explain-body").innerHTML = res.plan.map((p) => `
        <tr>
          <td class="mono">${escapeHtml(p.table || "—")}</td>
          <td><span class="pill ${/Index/i.test(p.type || "") ? "badge-ok" : ""}">${escapeHtml(p.type || "—")}</span></td>
          <td class="mono">${escapeHtml(p.key || "NONE")}</td>
          <td class="num mono">${p.rows ?? "—"}</td>
          <td class="muted">${escapeHtml(p.Extra || "")}</td>
        </tr>
      `).join("");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

export function cacheSql(id, sql, ms) {
  lastSqlCache[id] = { sql, ms };
}

export function openSqlDrawer(queryId, titleOverride = null) {
  const titles = {
    monthly_summary: "Monthly Cashflow + LAG() MoM Delta",
    category_breakdown: "Category Spend + SUM() OVER () Share",
    daily_burn: "generate_series() Calendar + Cumulative Daily Burn",
    weekday_pattern: "Weekday Spending Pattern",
    top_merchants: "Top Merchants Aggregation",
    recurring_candidates: "Subscription Detection (LAG + STDDEV_POP)",
    category_spikes: "Category Leave-One-Out Z-Score Outliers",
  };
  const explainable = new Set([
    "monthly_summary", "category_breakdown", "daily_burn",
    "top_merchants", "recurring_candidates", "category_spikes",
  ]);
  const entry = lastSqlCache[queryId];
  currentSqlQueryId = explainable.has(queryId) ? queryId : null;

  document.getElementById("sql-drawer-title").textContent = titleOverride || titles[queryId] || "SQL Query Inspector";
  document.getElementById("sql-drawer-meta").textContent = entry
    ? `Executed on PostgreSQL in ${entry.ms ?? "—"} ms (parameterized)`
    : "Run the corresponding view to populate timing metadata.";
  document.getElementById("sql-drawer-code").textContent = entry?.sql || "-- Query not loaded yet.";
  document.getElementById("run-explain-btn").hidden = !currentSqlQueryId;
  document.getElementById("sql-explain-section").hidden = true;
  document.getElementById("sql-indexes-section").hidden = true;
  document.getElementById("sql-drawer-backdrop").hidden = false;
  document.getElementById("sql-drawer").hidden = false;
}

export function openSchemaDrawer(health) {
  currentSqlQueryId = null;
  document.getElementById("sql-drawer-title").textContent = "PostgreSQL Schema & Indexes";
  document.getElementById("sql-drawer-meta").textContent =
    health?.pg_version ? `Connected to PostgreSQL ${health.pg_version} • Database: ${health.schema}` : "PostgreSQL disconnected";
  document.getElementById("sql-drawer-code").textContent =
    `-- Covering (INCLUDE), partial & GIN full-text indexes powering LedgerLens\n` +
    `-- See sql/01_schema.sql and sql/03_analytics_views.sql for full DDL.\n\n` +
    `INDEX idx_txn_dir_date_cat_amt   (direction, txn_date, category_id) INCLUDE (amount)\n` +
    `INDEX idx_txn_merchant_dir_date  (merchant_name, direction, txn_date) INCLUDE (amount)\n` +
    `INDEX idx_txn_cat_dir_date       (category_id, direction, txn_date) INCLUDE (amount)\n` +
    `PARTIAL INDEX idx_txn_upi_ref    (upi_ref) WHERE upi_ref IS NOT NULL\n` +
    `UNIQUE CONSTRAINT uq_txn_dedup   (dedup_hash)\n` +
    `GIN INDEX idx_txn_search_tsv     USING GIN (search_tsv)`;
  document.getElementById("run-explain-btn").hidden = true;
  document.getElementById("sql-explain-section").hidden = true;

  const idxSec = document.getElementById("sql-indexes-section");
  const idxBody = document.getElementById("sql-indexes-body");
  if (health?.indexes?.length) {
    idxSec.hidden = false;
    idxBody.innerHTML = health.indexes.map((ix) => `
      <tr>
        <td class="mono">${escapeHtml(ix.table_name)}</td>
        <td class="mono">${escapeHtml(ix.index_name)}</td>
        <td class="mono muted">${escapeHtml(ix.columns)}</td>
        <td><span class="pill">${escapeHtml(ix.index_type)}</span></td>
      </tr>
    `).join("");
  } else {
    idxSec.hidden = true;
  }
  document.getElementById("sql-drawer-backdrop").hidden = false;
  document.getElementById("sql-drawer").hidden = false;
}

export async function loadSubscriptions() {
  try {
    const data = await apiFetch("/api/subscriptions");
    cacheSql("recurring_candidates", data.sql, data.query_ms);

    const s = data.summary;
    document.getElementById("sub-kpi-count").textContent = s.active_count;
    document.getElementById("sub-kpi-monthly").textContent = fmtINR(s.monthly_total);
    document.getElementById("sub-kpi-annual").textContent = fmtINR(s.annual_total);
    document.getElementById("sub-kpi-upcoming").textContent = s.upcoming_7d_count;

    const badge = document.getElementById("nav-sub-badge");
    badge.textContent = s.active_count;
    badge.hidden = s.active_count === 0;

    const grid = document.getElementById("subscriptions-grid");
    if (!data.subscriptions.length) {
      grid.innerHTML = `<p class="muted">No recurring subscriptions detected yet. Import 2+ months of statements and click "Re-scan via SQL".</p>`;
      return;
    }

    grid.innerHTML = data.subscriptions.map((sub) => {
      const confPct = Math.round(Number(sub.confidence_score) * 100);
      const statusBadge = sub.status === "CONFIRMED"
        ? '<span class="pill badge-ok">Confirmed</span>'
        : sub.status === "DISMISSED"
          ? '<span class="pill">Dismissed</span>'
          : '<span class="pill badge-indigo">Auto-detected</span>';
      return `
        <article class="sub-card ${sub.status === "DISMISSED" ? "dismissed" : ""}">
          <div class="sub-card-head">
            <div>
              <div class="sub-name">${escapeHtml(sub.merchant_name)}</div>
              <div class="muted small">${escapeHtml(sub.category_name)} • ${escapeHtml(sub.cadence)}</div>
            </div>
            <div class="sub-amt mono">${fmtINR(sub.avg_amount)}</div>
          </div>
          <div class="btn-row">${statusBadge}<span class="pill">${sub.occurrence_count} charges</span></div>
          <div class="sub-details">
            <div>Last paid: <strong>${fmtDate(sub.last_paid_date)}</strong></div>
            <div>Next est.: <strong>${fmtDate(sub.next_expected_date)}</strong></div>
            <div>Avg cycle: <strong>${Number(sub.avg_gap_days).toFixed(1)} days</strong></div>
            <div>Annual: <strong class="mono">${fmtINR(sub.annual_projection)}</strong></div>
          </div>
          <div>
            <div class="muted small" style="display:flex;justify-content:space-between;margin-bottom:4px;">
              <span>Pattern confidence</span><span class="mono">${confPct}%</span>
            </div>
            <div class="sub-meter"><div style="width:${confPct}%"></div></div>
          </div>
          <div class="sub-actions">
            ${sub.status !== "CONFIRMED" ? `<button class="btn btn-secondary btn-sm sub-status-btn" data-id="${sub.id}" data-status="CONFIRMED">Confirm</button>` : ""}
            ${sub.status !== "DISMISSED"
              ? `<button class="btn-danger-ghost sub-status-btn" data-id="${sub.id}" data-status="DISMISSED">Not a sub</button>`
              : `<button class="btn btn-secondary btn-sm sub-status-btn" data-id="${sub.id}" data-status="ACTIVE">Restore</button>`}
          </div>
        </article>
      `;
    }).join("");

    grid.querySelectorAll(".sub-status-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/subscriptions/${btn.dataset.id}`, {
            method: "PATCH",
            body: { status: btn.dataset.status },
          });
          showToast(`Subscription marked ${btn.dataset.status.toLowerCase()}.`, "success");
          await onMutated();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  } catch {
    // DB disconnected banner handles messaging
  }
}

export async function loadAnomalies() {
  try {
    const includeDismissed = document.getElementById("show-dismissed-toggle")?.checked || false;
    const month = getMonth();
    const qs = new URLSearchParams();
    if (includeDismissed) qs.set("include_dismissed", "true");
    if (month) qs.set("month", month);

    const data = await apiFetch(`/api/anomalies?${qs.toString()}`);
    cacheSql("category_spikes", data.sql, data.query_ms);

    const s = data.summary;
    document.getElementById("anom-kpi-total").textContent = s.total_alerts;
    document.getElementById("anom-kpi-high").textContent = `${s.high_severity} high severity`;
    document.getElementById("anom-kpi-cat").textContent = s.category_outliers;
    document.getElementById("anom-kpi-merch").textContent = s.merchant_surges;
    document.getElementById("anom-kpi-dup").textContent = s.duplicate_debits;

    const kpiSpikes = document.getElementById("kpi-spikes");
    if (kpiSpikes) kpiSpikes.textContent = s.total_alerts;
    const badge = document.getElementById("nav-alert-badge");
    badge.textContent = s.total_alerts;
    badge.hidden = s.total_alerts === 0;

    renderAnomalyCards(document.getElementById("anomalies-list"), data.alerts, true);
    renderAnomalyCards(document.getElementById("overview-spikes-list"), data.alerts.slice(0, 4), false);

    const surgeCard = document.getElementById("cat-month-surges-card");
    const surgeList = document.getElementById("cat-month-surges-list");
    if (!data.category_month_surges.length) {
      surgeCard.hidden = true;
    } else {
      surgeCard.hidden = false;
      surgeList.innerHTML = data.category_month_surges.map((ms) => `
        <div class="surge-card">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <strong>${escapeHtml(ms.category_name)}</strong>
            <span class="pill badge-warn mono">${ms.multiplier}×</span>
          </div>
          <div class="muted small mt-8">${fmtMonth(ms.month_key)}</div>
          <div class="mono" style="font-weight:700;font-size:15px;margin-top:4px;">${fmtINR(ms.month_spend)}</div>
          <div class="muted small">vs ${fmtINR(ms.trailing_3m_avg)} trailing 3M avg</div>
        </div>
      `).join("");
    }
  } catch {
    // Handled globally
  }
}

function renderAnomalyCards(container, alerts, showActions) {
  if (!container) return;
  if (!alerts.length) {
    container.innerHTML = `<p class="muted">No unusual spending spikes flagged for this period.</p>`;
    return;
  }
  const labelMap = {
    CATEGORY_OUTLIER: ["Category Outlier", "badge-warn"],
    MERCHANT_SURGE: ["Merchant Surge", "badge-indigo"],
    DUPLICATE_DEBIT: ["Possible Duplicate", "badge-danger"],
  };
  container.innerHTML = alerts.map((a) => `
    <div class="anomaly-card ${a.severity === "HIGH" ? "high" : ""} ${a.is_dismissed ? "dismissed" : ""}">
      <div>
        <div class="anomaly-title">
          <span>${escapeHtml(a.merchant_name)}</span>
          ${a.signals.map((sig) => {
            const [lbl, cls] = labelMap[sig] || [sig, ""];
            return `<span class="pill ${cls}">${escapeHtml(lbl)}</span>`;
          }).join("")}
          <span class="muted small">${fmtDate(a.txn_date)}</span>
        </div>
        <div class="anomaly-reason">${escapeHtml(a.reason)}</div>
      </div>
      <div class="anomaly-right">
        <div class="anomaly-amount mono">${fmtINR(a.amount)}</div>
        ${showActions
          ? a.is_dismissed
            ? `<button class="btn btn-secondary btn-sm restore-anom-btn" data-id="${a.transaction_id}">Restore</button>`
            : `<button class="btn-ghost-sm dismiss-anom-btn" data-id="${a.transaction_id}">Dismiss</button>`
          : `<span class="muted small">${escapeHtml(a.category_name)}</span>`
        }
      </div>
    </div>
  `).join("");

  if (showActions) {
    container.querySelectorAll(".dismiss-anom-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/anomalies/${btn.dataset.id}/dismiss`, {
            method: "POST",
            body: { reason: "Expected expense" },
          });
          showToast("Spike alert dismissed.", "info");
          await loadAnomalies();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
    container.querySelectorAll(".restore-anom-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/anomalies/${btn.dataset.id}/dismiss`, { method: "DELETE" });
          showToast("Spike alert restored.", "info");
          await loadAnomalies();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }
}

export async function loadCategoriesAndRules() {
  const [catRes, ruleRes] = await Promise.all([
    apiFetch("/api/categories"),
    apiFetch("/api/rules"),
  ]);

  const catBody = document.getElementById("categories-manage-body");
  if (catBody) {
    catBody.innerHTML = catRes.categories.map((c) => `
      <tr>
        <td>
          <span class="pill">
            <span class="cat-dot" style="background:${escapeHtml(c.color_hex)}"></span>
            ${escapeHtml(c.name)}
          </span>
        </td>
        <td class="num mono muted">${c.rule_count}</td>
        <td class="num">
          ${c.is_income ? '<span class="muted small">Income</span>' : `
            <input type="number" class="input mono budget-input" style="width:110px;text-align:right;"
              data-id="${c.id}" value="${Number(c.monthly_budget).toFixed(0)}" min="0" step="100" />
          `}
        </td>
        <td class="actions-col">
          ${c.is_income ? "" : `<button class="btn btn-secondary btn-sm save-budget-btn" data-id="${c.id}">Save</button>`}
        </td>
      </tr>
    `).join("");

    catBody.querySelectorAll(".save-budget-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const input = catBody.querySelector(`.budget-input[data-id="${btn.dataset.id}"]`);
        try {
          await apiFetch(`/api/categories/${btn.dataset.id}`, {
            method: "PATCH",
            body: { monthly_budget: Number(input.value || 0) },
          });
          showToast("Monthly budget saved.", "success");
          await onMutated();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  const ruleCatSel = document.getElementById("rule-cat-select");
  if (ruleCatSel) {
    ruleCatSel.innerHTML = catRes.categories
      .map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`)
      .join("");
  }

  const ruleBody = document.getElementById("rules-table-body");
  if (ruleBody) {
    ruleBody.innerHTML = ruleRes.rules.map((r) => `
      <tr>
        <td class="mono muted">${r.priority}</td>
        <td class="mono">${escapeHtml(r.pattern)}</td>
        <td><span class="pill">${escapeHtml(r.match_type)}</span></td>
        <td>
          <span class="pill">
            <span class="cat-dot" style="background:${escapeHtml(r.color_hex)}"></span>
            ${escapeHtml(r.category_name)}
          </span>
        </td>
        <td class="actions-col">
          <button class="btn-danger-ghost del-rule-btn" data-id="${r.id}">Remove</button>
        </td>
      </tr>
    `).join("");

    ruleBody.querySelectorAll(".del-rule-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/rules/${btn.dataset.id}`, { method: "DELETE" });
          showToast("Rule deleted.", "info");
          await loadCategoriesAndRules();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  return catRes.categories;
}
