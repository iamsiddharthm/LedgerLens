/** Main SPA controller: tab routing, global month state, DB health, and overview rendering. */

import { apiFetch, escapeHtml, fmtINR, fmtMonth, showToast } from "./api.js";
import { renderCategoryDonut, renderDailyBurnChart, renderMonthlyChart, renderWeekdayChart } from "./charts.js";
import { initCsvUpload, loadBatches, loadSamples } from "./csvUpload.js";
import {
  cacheSql,
  initInsights,
  loadAnomalies,
  loadCategoriesAndRules,
  loadSubscriptions,
  openSchemaDrawer,
  openSqlDrawer,
} from "./insights.js";
import { initTransactions, loadTransactions, resetLedgerPage, setCategoriesForLedger } from "./transactions.js";

const TAB_META = {
  overview: ["Overview", "Monthly spending, budgets, recurring bills & SQL window analytics"],
  transactions: ["Transactions", "Search, filter, recategorize & export your bank/UPI ledger"],
  import: ["Import CSV", "Parse messy Indian bank/UPI statements with dry-run preview & SHA-256 dedup"],
  subscriptions: ["Subscriptions", "Auto-detected recurring bills using PostgreSQL LAG() & STDDEV_POP()"],
  anomalies: ["Spike Alerts", "Leave-one-out z-scores, merchant surges & duplicate debit detection"],
  rules: ["Budgets & Rules", "Configure monthly category targets and automatic merchant rules"],
};

let selectedMonth = "";
let lastHealth = null;
let initializedMonth = false;

function switchTab(tabId) {
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabId}`));
  const [title, sub] = TAB_META[tabId] || TAB_META.overview;
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = sub;
  document.getElementById("sidebar").classList.remove("open");

  if (tabId === "transactions") loadTransactions();
  if (tabId === "import") { loadSamples(); loadBatches(); }
  if (tabId === "subscriptions") loadSubscriptions();
  if (tabId === "anomalies") loadAnomalies();
  if (tabId === "rules") loadCategoriesAndRules();
}

async function checkDbHealth() {
  const pill = document.getElementById("db-status-pill");
  const text = document.getElementById("db-status-text");
  const banner = document.getElementById("db-setup-banner");
  try {
    const health = await apiFetch("/api/health");
    lastHealth = health;
    if (health.database === "connected") {
      pill.classList.add("connected");
      pill.classList.remove("error");
      text.textContent = `PostgreSQL ${String(health.pg_version || "").split(" ")[0]} Connected`;
      banner.hidden = true;
      return true;
    }
    pill.classList.add("error");
    pill.classList.remove("connected");
    text.textContent = "PostgreSQL Disconnected";
    document.getElementById("db-setup-error").textContent = health.error || "Unable to connect to PostgreSQL.";
    banner.hidden = false;
    return false;
  } catch (err) {
    pill.classList.add("error");
    text.textContent = "API Error";
    document.getElementById("db-setup-error").textContent = err.message;
    banner.hidden = false;
    return false;
  }
}

async function loadOverview() {
  const qs = selectedMonth ? `?month=${encodeURIComponent(selectedMonth)}` : "";
  const [ov, monthly, cats, weekdays, topMerch] = await Promise.all([
    apiFetch(`/api/analytics/overview${qs}`),
    apiFetch("/api/analytics/monthly"),
    apiFetch(`/api/analytics/categories${qs}`),
    apiFetch(`/api/analytics/weekdays${qs}`),
    apiFetch(`/api/analytics/top-merchants${qs ? qs + "&limit=8" : "?limit=8"}`),
  ]);

  cacheSql("monthly_summary", monthly.sql, monthly.query_ms);
  cacheSql("category_breakdown", cats.sql, cats.query_ms);
  cacheSql("weekday_pattern", weekdays.sql, weekdays.query_ms);
  cacheSql("top_merchants", topMerch.sql, topMerch.query_ms);

  // Sync month selector dropdown dynamically from DB
  const monthSel = document.getElementById("global-month-select");
  const avail = ov.available_months || [];
  monthSel.innerHTML = `<option value="">All Time</option>` +
    avail.map((m) => `<option value="${m}">${fmtMonth(m)}</option>`).join("");
  if (!initializedMonth && avail.length) {
    // Default to latest month on first load so Budget Utilization & Burn Pace shine immediately
    initializedMonth = true;
    selectedMonth = avail[0];
    monthSel.value = selectedMonth;
    return loadOverview();
  }
  monthSel.value = selectedMonth;

  const isEmpty = avail.length === 0;
  document.getElementById("overview-empty").hidden = !isEmpty;
  document.getElementById("overview-content").hidden = isEmpty;
  if (isEmpty) return;

  // Populate KPIs
  document.getElementById("kpi-spend").textContent = fmtINR(ov.total_spend);
  const spendMeta = [];
  if (ov.mom_spend_pct !== null && ov.mom_spend_pct !== undefined) {
    const cls = ov.mom_spend_pct > 0 ? "up" : "down";
    spendMeta.push(`<span class="${cls}">${ov.mom_spend_pct > 0 ? "+" : ""}${ov.mom_spend_pct}%</span> vs prev month`);
  }
  if (ov.budget_used_pct !== null && ov.budget_used_pct !== undefined) {
    spendMeta.push(`${ov.budget_used_pct}% of ${fmtINR(ov.monthly_budget)} budget`);
  }
  document.getElementById("kpi-spend-meta").innerHTML = spendMeta.join(" • ") || `${ov.txn_count} transactions`;

  document.getElementById("kpi-income").textContent = fmtINR(ov.total_income);
  document.getElementById("kpi-income-meta").textContent = `${ov.txn_count} total entries`;

  const netEl = document.getElementById("kpi-net");
  netEl.textContent = fmtINR(ov.net_cashflow);
  netEl.classList.toggle("income", ov.net_cashflow >= 0);
  netEl.classList.toggle("danger", ov.net_cashflow < 0);
  document.getElementById("kpi-net-meta").textContent =
    ov.savings_rate_pct !== null ? `Savings rate: ${ov.savings_rate_pct}%` : "No income recorded";

  document.getElementById("kpi-recurring").textContent = fmtINR(ov.monthly_recurring_cost);
  document.getElementById("kpi-recurring-meta").textContent = `${ov.active_subscriptions} active subscriptions`;

  // Daily burn chart uses selectedMonth or latest active month
  const burnMonth = selectedMonth || ov.active_month;
  const burn = burnMonth ? await apiFetch(`/api/analytics/daily-burn?month=${encodeURIComponent(burnMonth)}`) : { days: [] };
  if (burn.sql) cacheSql("daily_burn", burn.sql, burn.query_ms);

  renderMonthlyChart(monthly.months || []);
  renderCategoryDonut(cats.categories || []);
  renderDailyBurnChart(burn);
  renderWeekdayChart(weekdays.weekdays || []);

  // Budget bars
  const budgetSub = document.getElementById("budget-subtitle");
  budgetSub.textContent = selectedMonth
    ? `Spend vs monthly cap for ${fmtMonth(selectedMonth)}`
    : "Showing all-time category totals (pick a month for budget %)";

  const budgetBox = document.getElementById("budget-bars");
  const budgeted = (cats.categories || []).filter((c) => Number(c.monthly_budget) > 0 || Number(c.total_spend) > 0);
  budgetBox.innerHTML = budgeted.map((c) => {
    const used = c.budget_used_pct;
    const pctBar = used !== null ? Math.min(100, used) : Math.min(100, Number(c.share_pct || 0));
    const fillColor = used !== null && used > 100 ? "#dc2626" : used !== null && used > 85 ? "#d97706" : c.color_hex;
    const rightText = selectedMonth && Number(c.monthly_budget) > 0
      ? `${fmtINR(c.total_spend)} / ${fmtINR(c.monthly_budget)} (${used}%)`
      : `${fmtINR(c.total_spend)} (${c.share_pct}%)`;
    return `
      <div>
        <div class="budget-row-top">
          <span><strong>${escapeHtml(c.category_name)}</strong></span>
          <span class="mono ${used !== null && used > 100 ? "danger" : "muted"}">${rightText}</span>
        </div>
        <div class="budget-track">
          <div class="budget-fill" style="width:${pctBar}%;background:${escapeHtml(fillColor)}"></div>
        </div>
      </div>
    `;
  }).join("");

  // Top merchants
  document.getElementById("top-merchants-body").innerHTML = (topMerch.merchants || []).map((m) => `
    <tr>
      <td class="txn-merchant">${escapeHtml(m.merchant_name)}</td>
      <td><span class="pill"><span class="cat-dot" style="background:${escapeHtml(m.color_hex)}"></span>${escapeHtml(m.category_name)}</span></td>
      <td class="num mono muted">${m.txn_count}</td>
      <td class="num mono">${fmtINR(m.total_spend)}</td>
      <td class="num mono muted">${m.share_pct}%</td>
    </tr>
  `).join("");
}

async function refreshAll() {
  const connected = await checkDbHealth();
  if (!connected) return;
  try {
    const cats = await loadCategoriesAndRules();
    setCategoriesForLedger(cats);
    await loadOverview();
    await Promise.all([loadSubscriptions(), loadAnomalies(), loadTransactions()]);
  } catch (err) {
    showToast(err.message, "error");
  }
}

function wireGlobalEvents() {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  document.querySelectorAll("[data-jump]").forEach((el) => {
    el.addEventListener("click", () => switchTab(el.dataset.jump));
  });
  document.getElementById("mobile-menu-btn")?.addEventListener("click", () => {
    document.getElementById("sidebar").classList.toggle("open");
  });

  document.getElementById("global-month-select")?.addEventListener("change", (e) => {
    selectedMonth = e.target.value;
    initializedMonth = true;
    resetLedgerPage();
    loadOverview();
    loadTransactions();
    loadAnomalies();
  });

  document.getElementById("retry-db-btn")?.addEventListener("click", refreshAll);
  document.getElementById("open-schema-btn")?.addEventListener("click", () => openSchemaDrawer(lastHealth));

  document.querySelectorAll(".sql-chip").forEach((chip) => {
    chip.addEventListener("click", () => openSqlDrawer(chip.dataset.sqlId));
  });

  document.getElementById("empty-go-import-btn")?.addEventListener("click", () => switchTab("import"));
  document.getElementById("empty-load-sample-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Loading sample…";
    try {
      const res = await apiFetch("/api/transactions/samples/hdfc_upi_messy_sample.csv/load", { method: "POST" });
      showToast(`Imported ${res.inserted_rows} transactions & detected ${res.subscriptions_detected} subscriptions!`, "success");
      initializedMonth = false;
      await refreshAll();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Load HDFC Messy UPI Sample";
    }
  });

  // Modals
  document.getElementById("open-add-expense-btn")?.addEventListener("click", () => {
    document.getElementById("exp-date").value = new Date().toISOString().slice(0, 10);
    document.getElementById("add-expense-modal").hidden = false;
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.closeModal).hidden = true;
    });
  });

  document.querySelectorAll(".modal-backdrop").forEach((bg) => {
    bg.addEventListener("click", (e) => {
      if (e.target === bg) bg.hidden = true;
    });
  });

  document.getElementById("add-expense-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const catVal = document.getElementById("exp-category").value;
    try {
      const res = await apiFetch("/api/transactions", {
        method: "POST",
        body: {
          txn_date: document.getElementById("exp-date").value,
          direction: document.getElementById("exp-direction").value,
          raw_description: document.getElementById("exp-desc").value.trim(),
          amount: Number(document.getElementById("exp-amount").value),
          payment_mode: document.getElementById("exp-mode").value,
          category_id: catVal ? Number(catVal) : null,
          upi_ref: document.getElementById("exp-ref").value.trim() || null,
          notes: document.getElementById("exp-notes").value.trim() || null,
        },
      });
      showToast(`Saved ${res.merchant_name} under ${res.category_name}.`, "success");
      document.getElementById("add-expense-form").reset();
      document.getElementById("add-expense-modal").hidden = true;
      await refreshAll();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  initTransactions({ onMutated: refreshAll, getMonth: () => selectedMonth });
  initCsvUpload(refreshAll);
  initInsights({ onMutated: refreshAll, getMonth: () => selectedMonth });
  wireGlobalEvents();
  await loadSamples();
  await refreshAll();
});
