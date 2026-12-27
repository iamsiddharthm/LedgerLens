/** Chart.js renderers with safe instance replacement & crisp fintech palette. */

import { fmtINR, fmtMonth } from "./api.js";

const chartInstances = {};

function resetChart(id) {
  if (chartInstances[id]) {
    chartInstances[id].destroy();
    delete chartInstances[id];
  }
}

function getFont() {
  return { family: "Inter, -apple-system, BlinkMacSystemFont, sans-serif", size: 11.5 };
}

export function renderMonthlyChart(months) {
  resetChart("monthly");
  const canvas = document.getElementById("chart-monthly");
  if (!canvas || typeof Chart === "undefined") return;

  const labels = months.map((m) => fmtMonth(m.month_key));
  chartInstances.monthly = new Chart(canvas, {
    data: {
      labels,
      datasets: [
        {
          type: "bar",
          label: "Spend",
          data: months.map((m) => m.total_spend),
          backgroundColor: "#0f766e",
          borderRadius: 6,
          maxBarThickness: 32,
          order: 2,
        },
        {
          type: "bar",
          label: "Income",
          data: months.map((m) => m.total_income),
          backgroundColor: "#cbd5e1",
          borderRadius: 6,
          maxBarThickness: 32,
          order: 3,
        },
        {
          type: "line",
          label: "3M Rolling Avg Spend",
          data: months.map((m) => m.rolling_3m_avg_spend),
          borderColor: "#4f46e5",
          backgroundColor: "#4f46e5",
          borderWidth: 2,
          pointRadius: 3,
          tension: 0.35,
          fill: false,
          order: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top", align: "end", labels: { boxWidth: 10, font: getFont() } },
        tooltip: {
          callbacks: {
            label: (ctx) => `${ctx.dataset.label}: ${fmtINR(ctx.parsed.y)}`,
            afterBody: (items) => {
              const idx = items[0]?.dataIndex;
              const mom = months[idx]?.mom_spend_pct;
              if (mom === null || mom === undefined) return "";
              return `MoM Spend Δ: ${mom > 0 ? "+" : ""}${mom}%`;
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: getFont(), color: "#64748b" } },
        y: {
          beginAtZero: true,
          grid: { color: "#f1f5f9" },
          ticks: { font: getFont(), color: "#64748b", callback: (v) => "₹" + Number(v).toLocaleString("en-IN") },
        },
      },
    },
  });
}

export function renderCategoryDonut(categories) {
  resetChart("categories");
  const canvas = document.getElementById("chart-categories");
  if (!canvas || typeof Chart === "undefined") return;

  const nonZero = categories.filter((c) => Number(c.total_spend) > 0);
  if (!nonZero.length) return;

  chartInstances.categories = new Chart(canvas, {
    type: "doughnut",
    data: {
      labels: nonZero.map((c) => c.category_name),
      datasets: [
        {
          data: nonZero.map((c) => c.total_spend),
          backgroundColor: nonZero.map((c) => c.color_hex),
          borderWidth: 2,
          borderColor: "#ffffff",
          hoverOffset: 6,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: "63%",
      plugins: {
        legend: {
          position: "bottom",
          labels: { boxWidth: 9, padding: 10, font: { ...getFont(), size: 11 } },
        },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const row = nonZero[ctx.dataIndex];
              return ` ${row.category_name}: ${fmtINR(row.total_spend)} (${row.share_pct}%)`;
            },
          },
        },
      },
    },
  });
}

export function renderDailyBurnChart(burnData) {
  resetChart("burn");
  const canvas = document.getElementById("chart-burn");
  if (!canvas || typeof Chart === "undefined") return;

  const days = burnData.days || [];
  const titleEl = document.getElementById("burn-chart-title");
  if (titleEl && burnData.month) {
    titleEl.textContent = `Cumulative Daily Burn — ${fmtMonth(burnData.month)}`;
  }

  chartInstances.burn = new Chart(canvas, {
    type: "line",
    data: {
      labels: days.map((d) => d.day_num),
      datasets: [
        {
          label: "Cumulative Spend",
          data: days.map((d) => d.cumulative_spend),
          borderColor: "#0f766e",
          backgroundColor: "rgba(15, 118, 110, 0.1)",
          fill: true,
          tension: 0.2,
          borderWidth: 2.2,
          pointRadius: 2,
        },
        {
          label: "Linear Budget Pace",
          data: days.map((d) => d.budget_pace),
          borderColor: "#94a3b8",
          borderDash: [5, 5],
          borderWidth: 1.6,
          pointRadius: 0,
          fill: false,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top", align: "end", labels: { boxWidth: 10, font: getFont() } },
        tooltip: {
          callbacks: {
            title: (items) => `Day ${items[0]?.label} (${fmtMonth(burnData.month)})`,
            label: (ctx) => `${ctx.dataset.label}: ${fmtINR(ctx.parsed.y)}`,
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: getFont(), color: "#64748b" } },
        y: {
          beginAtZero: true,
          grid: { color: "#f1f5f9" },
          ticks: { font: getFont(), color: "#64748b", callback: (v) => "₹" + Number(v).toLocaleString("en-IN") },
        },
      },
    },
  });
}

export function renderWeekdayChart(weekdays) {
  resetChart("weekdays");
  const canvas = document.getElementById("chart-weekdays");
  if (!canvas || typeof Chart === "undefined") return;

  const order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const map = new Map(weekdays.map((w) => [w.day_name, w]));
  const values = order.map((d) => Number(map.get(d)?.total_spend || 0));

  chartInstances.weekdays = new Chart(canvas, {
    type: "bar",
    data: {
      labels: order.map((d) => d.slice(0, 3)),
      datasets: [
        {
          label: "Total Spend",
          data: values,
          backgroundColor: order.map((d) => (d === "Saturday" || d === "Sunday" ? "#4f46e5" : "#0ea5e9")),
          borderRadius: 6,
          maxBarThickness: 36,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => {
              const row = map.get(order[ctx.dataIndex]);
              const count = row ? row.txn_count : 0;
              return `${fmtINR(ctx.parsed.y)} (${count} txns)`;
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { font: getFont(), color: "#64748b" } },
        y: {
          beginAtZero: true,
          grid: { color: "#f1f5f9" },
          ticks: { font: getFont(), color: "#64748b", callback: (v) => "₹" + Number(v).toLocaleString("en-IN") },
        },
      },
    },
  });
}
