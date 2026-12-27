/** Drag-and-drop messy CSV uploader, dry-run preview, sample loader, and batch rollback. */

import { apiFetch, escapeHtml, fmtDate, fmtINR, showToast } from "./api.js";

let pendingFile = null;
let onDataMutated = () => {};

export function initCsvUpload(callback) {
  onDataMutated = callback;

  const dropzone = document.getElementById("csv-dropzone");
  const fileInput = document.getElementById("csv-file-input");
  const browseBtn = document.getElementById("browse-csv-btn");
  const cancelBtn = document.getElementById("cancel-preview-btn");
  const commitBtn = document.getElementById("commit-import-btn");

  browseBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    fileInput.click();
  });
  dropzone?.addEventListener("click", () => fileInput.click());

  dropzone?.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone?.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone?.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    const file = e.dataTransfer.files?.[0];
    if (file) runPreview(file);
  });

  fileInput?.addEventListener("change", () => {
    const file = fileInput.files?.[0];
    if (file) runPreview(file);
    fileInput.value = "";
  });

  cancelBtn?.addEventListener("click", () => {
    pendingFile = null;
    document.getElementById("csv-preview-card").hidden = true;
  });

  commitBtn?.addEventListener("click", async () => {
    if (!pendingFile) return;
    commitBtn.disabled = true;
    commitBtn.textContent = "Importing…";
    try {
      const fd = new FormData();
      fd.append("file", pendingFile);
      const res = await apiFetch("/api/transactions/upload", { method: "POST", body: fd });
      showToast(
        `Imported ${res.inserted_rows} txns (${res.skipped_duplicates} duplicates skipped, ${res.subscriptions_detected} recurring bills active).`,
        "success"
      );
      pendingFile = null;
      document.getElementById("csv-preview-card").hidden = true;
      await loadBatches();
      await onDataMutated();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      commitBtn.disabled = false;
      commitBtn.textContent = "Import Transactions";
    }
  });
}

async function runPreview(file) {
  pendingFile = file;
  const card = document.getElementById("csv-preview-card");
  try {
    const fd = new FormData();
    fd.append("file", file);
    const data = await apiFetch("/api/transactions/upload/preview", { method: "POST", body: fd });
    document.getElementById("preview-subtitle").textContent =
      `${data.filename} • Detected ${data.bank_format} (${data.encoding}, header row ${data.header_row_index})`;

    document.getElementById("preview-chips").innerHTML = `
      <span class="stat-chip">Parsed: <strong>${data.parsed_count}</strong></span>
      <span class="stat-chip">New to Import: <strong>${data.new_count}</strong></span>
      <span class="stat-chip">Already in DB: <strong>${data.already_in_db}</strong></span>
      <span class="stat-chip">Intra-file Dupes: <strong>${data.intra_file_duplicates}</strong></span>
      <span class="stat-chip">Preamble Skipped: <strong>${data.skipped_preamble_lines}</strong> lines</span>
      <span class="stat-chip">Footer Skipped: <strong>${data.skipped_footer_lines}</strong> lines</span>
      <span class="stat-chip">Row Errors: <strong>${data.error_count}</strong></span>
    `;

    document.getElementById("preview-mapping").innerHTML = Object.entries(data.column_mapping)
      .map(([k, v]) => `<span class="map-badge">${escapeHtml(k)} ← "${escapeHtml(v)}"</span>`)
      .join("");

    const errBox = document.getElementById("preview-errors-box");
    if (data.row_errors?.length) {
      errBox.hidden = false;
      errBox.innerHTML =
        `<strong>Skipped malformed rows (${data.error_count}):</strong><br>` +
        data.row_errors.map((e) => `Line ${e.line_number}: ${escapeHtml(e.reason)} — <code>${escapeHtml(e.preview)}</code>`).join("<br>");
    } else {
      errBox.hidden = true;
    }

    document.getElementById("preview-table-body").innerHTML = data.preview_rows
      .map((r) => `
        <tr>
          <td class="mono muted">${r.line_number}</td>
          <td class="mono">${escapeHtml(r.txn_date)}</td>
          <td>
            <div class="txn-merchant">${escapeHtml(r.merchant_name)}</div>
            <div class="txn-raw" title="${escapeHtml(r.raw_description)}">${escapeHtml(r.raw_description)}</div>
          </td>
          <td><span class="pill">${escapeHtml(r.category_name)}</span></td>
          <td><span class="pill">${escapeHtml(r.payment_mode)}</span></td>
          <td class="num mono ${r.direction === "CREDIT" ? "txn-amt-credit" : "txn-amt-debit"}">
            ${r.direction === "CREDIT" ? "+" : "−"}${fmtINR(r.amount, 2)}
          </td>
          <td>${r.is_duplicate ? '<span class="pill badge-warn">Duplicate</span>' : '<span class="pill badge-ok">New</span>'}</td>
        </tr>
      `).join("");

    const commitBtn = document.getElementById("commit-import-btn");
    commitBtn.textContent = data.new_count > 0 ? `Import ${data.new_count} New Transactions` : "No New Rows to Import";
    commitBtn.disabled = data.new_count === 0;
    card.hidden = false;
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    showToast(err.message, "error");
    pendingFile = null;
  }
}

export async function loadSamples() {
  const box = document.getElementById("samples-list");
  if (!box) return;
  try {
    const data = await apiFetch("/api/transactions/samples");
    box.innerHTML = data.samples.map((s) => `
      <div class="sample-item">
        <div class="sample-title">${escapeHtml(s.label)}</div>
        <div class="muted small mono">${escapeHtml(s.filename)} (${(s.size_bytes / 1024).toFixed(1)} KB)</div>
        <div class="sample-actions">
          <button class="btn btn-primary btn-sm load-sample-btn" data-file="${escapeHtml(s.filename)}">Load into Postgres</button>
          <a class="btn btn-secondary btn-sm" href="/api/transactions/samples/${encodeURIComponent(s.filename)}" download>Download CSV</a>
        </div>
      </div>
    `).join("");

    box.querySelectorAll(".load-sample-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const fname = btn.dataset.file;
        btn.disabled = true;
        btn.textContent = "Loading…";
        try {
          const res = await apiFetch(`/api/transactions/samples/${encodeURIComponent(fname)}/load`, { method: "POST" });
          showToast(`Loaded ${res.inserted_rows} txns from ${fname} (${res.skipped_duplicates} dupes skipped).`, "success");
          await loadBatches();
          await onDataMutated();
        } catch (err) {
          showToast(err.message, "error");
        } finally {
          btn.disabled = false;
          btn.textContent = "Load into Postgres";
        }
      });
    });
  } catch (err) {
    box.innerHTML = `<p class="muted small">${escapeHtml(err.message)}</p>`;
  }
}

export async function loadBatches() {
  const body = document.getElementById("batches-table-body");
  if (!body) return;
  try {
    const data = await apiFetch("/api/transactions/batches");
    if (!data.batches.length) {
      body.innerHTML = `<tr><td colspan="7" class="muted">No CSV statements imported yet.</td></tr>`;
      return;
    }
    body.innerHTML = data.batches.map((b) => `
      <tr>
        <td class="mono">${escapeHtml(b.filename)}</td>
        <td><span class="pill">${escapeHtml(b.bank_format)}</span></td>
        <td class="num mono">${b.inserted_rows}</td>
        <td class="num mono muted">${b.skipped_duplicates}</td>
        <td class="num mono ${b.error_rows > 0 ? "danger" : "muted"}">${b.error_rows}</td>
        <td class="muted">${fmtDate(b.uploaded_at)}</td>
        <td class="actions-col">
          <button class="btn-danger-ghost rollback-batch-btn" data-id="${b.id}" data-name="${escapeHtml(b.filename)}">Rollback</button>
        </td>
      </tr>
    `).join("");

    body.querySelectorAll(".rollback-batch-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm(`Rollback batch "${btn.dataset.name}" and delete all its transactions?`)) return;
        try {
          await apiFetch(`/api/transactions/batches/${btn.dataset.id}`, { method: "DELETE" });
          showToast("Import batch rolled back.", "success");
          await loadBatches();
          await onDataMutated();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  } catch {
    body.innerHTML = `<tr><td colspan="7" class="muted">Connect PostgreSQL to view import batches.</td></tr>`;
  }
}
