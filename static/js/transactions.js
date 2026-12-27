/** Paginated, filterable ledger table with inline category editing & rule creation. */

import { apiFetch, escapeHtml, fmtDate, fmtINR, showToast } from "./api.js";

let currentPage = 1;
let searchTimer = null;
let cachedCategories = [];
let onMutated = () => {};
let getMonth = () => "";

export function initTransactions(opts) {
  onMutated = opts.onMutated;
  getMonth = opts.getMonth;

  const reloadFirst = () => {
    currentPage = 1;
    loadTransactions();
  };

  document.getElementById("txn-search")?.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(reloadFirst, 260);
  });
  ["txn-category-filter", "txn-direction-filter", "txn-mode-filter", "txn-sort"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", reloadFirst);
  });

  document.getElementById("export-csv-btn")?.addEventListener("click", () => {
    const qs = buildQueryString(false);
    window.location.href = `/api/transactions/export?${qs}`;
  });

  // Recategorize modal handlers
  const createRuleCb = document.getElementById("recat-create-rule");
  createRuleCb?.addEventListener("change", () => {
    document.getElementById("recat-pattern-wrap").hidden = !createRuleCb.checked;
  });

  document.getElementById("recat-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const txnId = document.getElementById("recat-txn-id").value;
    const categoryId = Number(document.getElementById("recat-category").value);
    const createRule = document.getElementById("recat-create-rule").checked;
    const rulePattern = document.getElementById("recat-pattern").value.trim();

    try {
      const res = await apiFetch(`/api/transactions/${txnId}`, {
        method: "PATCH",
        body: { category_id: categoryId, create_rule: createRule, rule_pattern: rulePattern || undefined },
      });
      let msg = "Category updated.";
      if (res.rule_created) {
        msg = `Category updated & rule saved (${res.retro_updated} matching rows updated).`;
      }
      showToast(msg, "success");
      document.getElementById("recat-modal").hidden = true;
      await onMutated();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

export function setCategoriesForLedger(categories) {
  cachedCategories = categories;
  const filterSel = document.getElementById("txn-category-filter");
  if (filterSel) {
    const prev = filterSel.value;
    filterSel.innerHTML = `<option value="">All Categories</option>` +
      categories.map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join("");
    filterSel.value = prev;
  }
  const recatSel = document.getElementById("recat-category");
  if (recatSel) {
    recatSel.innerHTML = categories.map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join("");
  }
  const expSel = document.getElementById("exp-category");
  if (expSel) {
    expSel.innerHTML = `<option value="">Auto-categorize</option>` +
      categories.map((c) => `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join("");
  }
}

function buildQueryString(includePagination = true) {
  const params = new URLSearchParams();
  const month = getMonth();
  if (month) params.set("month", month);
  const cat = document.getElementById("txn-category-filter")?.value;
  if (cat) params.set("category_id", cat);
  const dir = document.getElementById("txn-direction-filter")?.value;
  if (dir) params.set("direction", dir);
  const mode = document.getElementById("txn-mode-filter")?.value;
  if (mode) params.set("payment_mode", mode);
  const q = document.getElementById("txn-search")?.value?.trim();
  if (q) params.set("search", q);
  if (includePagination) {
    params.set("sort_by", document.getElementById("txn-sort")?.value || "date_desc");
    params.set("page", String(currentPage));
    params.set("page_size", "25");
  }
  return params.toString();
}

export async function loadTransactions() {
  const body = document.getElementById("txn-table-body");
  if (!body) return;
  try {
    const data = await apiFetch(`/api/transactions?${buildQueryString(true)}`);
    document.getElementById("txn-count-label").textContent =
      `Showing ${data.items.length} of ${data.total} transactions`;
    document.getElementById("txn-latency-label").textContent = `PostgreSQL ${data.query_ms} ms`;

    if (!data.items.length) {
      body.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center;padding:28px;">No matching transactions found.</td></tr>`;
      document.getElementById("txn-pagination").innerHTML = "";
      return;
    }

    body.innerHTML = data.items.map((t) => `
      <tr>
        <td class="mono muted">${fmtDate(t.txn_date)}</td>
        <td>
          <div class="txn-merchant">${escapeHtml(t.merchant_name)}</div>
          <div class="txn-raw" title="${escapeHtml(t.raw_description)}">${escapeHtml(t.raw_description)}</div>
          ${t.notes ? `<div class="muted small">Note: ${escapeHtml(t.notes)}</div>` : ""}
        </td>
        <td>
          <button class="pill pill-btn recat-btn"
            data-id="${t.id}"
            data-cat="${t.category_id}"
            data-merchant="${escapeHtml(t.merchant_name)}"
            title="Click to recategorize">
            <span class="cat-dot" style="background:${escapeHtml(t.color_hex)}"></span>
            ${escapeHtml(t.category_name)}
          </button>
        </td>
        <td><span class="pill">${escapeHtml(t.payment_mode)}</span></td>
        <td class="num mono ${t.direction === "CREDIT" ? "txn-amt-credit" : "txn-amt-debit"}">
          ${t.direction === "CREDIT" ? "+" : "−"}${fmtINR(t.amount, 2)}
        </td>
        <td class="actions-col">
          <button class="btn-danger-ghost del-txn-btn" data-id="${t.id}">Delete</button>
        </td>
      </tr>
    `).join("");

    body.querySelectorAll(".recat-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.getElementById("recat-txn-id").value = btn.dataset.id;
        document.getElementById("recat-merchant-label").textContent = `Merchant: ${btn.dataset.merchant}`;
        document.getElementById("recat-category").value = btn.dataset.cat;
        document.getElementById("recat-pattern").value = btn.dataset.merchant.toLowerCase();
        document.getElementById("recat-create-rule").checked = true;
        document.getElementById("recat-pattern-wrap").hidden = false;
        document.getElementById("recat-modal").hidden = false;
      });
    });

    body.querySelectorAll(".del-txn-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("Delete this transaction?")) return;
        try {
          await apiFetch(`/api/transactions/${btn.dataset.id}`, { method: "DELETE" });
          showToast("Transaction deleted.", "success");
          await onMutated();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    const pag = document.getElementById("txn-pagination");
    pag.innerHTML = `
      <button class="btn btn-secondary btn-sm" id="pg-prev" ${data.page <= 1 ? "disabled" : ""}>← Prev</button>
      <span class="muted small">Page ${data.page} of ${data.total_pages}</span>
      <button class="btn btn-secondary btn-sm" id="pg-next" ${data.page >= data.total_pages ? "disabled" : ""}>Next →</button>
    `;
    document.getElementById("pg-prev")?.addEventListener("click", () => { currentPage -= 1; loadTransactions(); });
    document.getElementById("pg-next")?.addEventListener("click", () => { currentPage += 1; loadTransactions(); });
  } catch (err) {
    body.innerHTML = `<tr><td colspan="6" class="muted">${escapeHtml(err.message)}</td></tr>`;
  }
}

export function resetLedgerPage() {
  currentPage = 1;
}
