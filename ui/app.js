const DEFAULT_SELECTIONS = {
  US: ["GOOGL", "MSFT", "AAPL"],
  INDIA: ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"]
};
const state = {
  market: "US",
  tickers: [],
  selected: new Set(DEFAULT_SELECTIONS.US),
  lastRun: null,
  recommendations: [],
  fundamentalsByTicker: {},
  selectedRecommendation: null
};
const els = {
  tickerSearch: document.getElementById("tickerSearch"),
  tickerList: document.getElementById("tickerList"),
  selectedTickers: document.getElementById("selectedTickers"),
  marketSelect: document.getElementById("marketSelect"),
  horizonSelect: document.getElementById("horizonSelect"),
  refreshData: document.getElementById("refreshData"),
  includeMacro: document.getElementById("includeMacro"),
  ollamaText: document.getElementById("ollamaText"),
  runBtn: document.getElementById("runBtn"),
  clearBtn: document.getElementById("clearBtn"),
  downloadBtn: document.getElementById("downloadBtn"),
  runMeta: document.getElementById("runMeta"),
  statusText: document.getElementById("statusText"),
  sourceText: document.getElementById("sourceText"),
  regimeBands: document.getElementById("regimeBands"),
  recommendations: document.getElementById("recommendations"),
  decisionDetail: document.getElementById("decisionDetail"),
  recommendationCount: document.getElementById("recommendationCount"),
  reportPreview: document.getElementById("reportPreview")
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
  })[char]);
}

function classNameForLabel(label) {
  return String(label || "").toLowerCase().replace(/\s+/g, "-");
}

function formatNumber(value, digits = 2) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed.toFixed(digits) : "N/A";
}

function explanationHtml(text) {
  return escapeHtml(text || "No explanation was generated.").replace(/\n/g, "<br>");
}

function listHtml(items, emptyText) {
  const list = (items || []).filter(Boolean);
  if (!list.length) return `<div class="muted">${escapeHtml(emptyText)}</div>`;
  return `<ul class="fact-list">${list.map(item => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`;
}

function sourceLines(payload, ticker) {
  const fundamentals = payload?.source_status?.fundamentals || {};
  const regime = payload?.source_status?.regime || {};
  const lines = [];
  if (ticker && fundamentals[ticker]) lines.push(`fundamental:${ticker}: ${fundamentals[ticker]}`);
  Object.entries(regime).forEach(([key, value]) => lines.push(`regime:${key}: ${value}`));
  if (payload?.source_status?.model_feature_panel) lines.push(`model panel: ${payload.source_status.model_feature_panel}`);
  return lines;
}

function contextHtml(context) {
  const entries = [
    ["Plan", context?.investment_horizon],
    ["Overall", context?.overall],
    ["Equity", context?.equity_trend],
    ["Volatility", context?.volatility],
    ["Rates", context?.rates],
    ["Macro", context?.macro_growth]
  ];
  return `<div class="context-grid">${entries.map(([key, value]) => `
    <div><span>${escapeHtml(key)}</span><strong>${escapeHtml(value || "UNKNOWN")}</strong></div>
  `).join("")}</div>`;
}

function driverText(driver) {
  if (Array.isArray(driver)) return `${driver[0]} (${formatNumber(driver[1])})`;
  return String(driver || "");
}

function renderSelected() {
  els.selectedTickers.innerHTML = "";
  [...state.selected].forEach(symbol => {
    const chip = document.createElement("span");
    chip.className = "chip";
    chip.innerHTML = `<strong>${escapeHtml(symbol)}</strong><button type="button" aria-label="Remove ${escapeHtml(symbol)}">x</button>`;
    chip.querySelector("button").onclick = () => {
      state.selected.delete(symbol);
      renderAll();
    };
    els.selectedTickers.appendChild(chip);
  });
}

function renderTickers() {
  const query = els.tickerSearch.value.trim().toUpperCase();
  const tickers = state.tickers.filter(item => {
    const symbol = String(item.symbol || "");
    const name = String(item.name || "");
    return !query || symbol.includes(query) || name.toUpperCase().includes(query);
  }).slice(0, 180);
  els.tickerList.innerHTML = "";
  tickers.forEach(item => {
    const row = document.createElement("label");
    row.className = "ticker-row";
    const symbol = String(item.symbol || "");
    const name = String(item.name || "");
    row.innerHTML = `
      <input type="checkbox" ${state.selected.has(symbol) ? "checked" : ""} />
      <span>
        <span class="ticker-symbol">${escapeHtml(symbol)}</span>
        <span class="ticker-name">${escapeHtml(name)}</span>
      </span>
    `;
    row.querySelector("input").onchange = event => {
      if (event.target.checked) state.selected.add(symbol);
      else state.selected.delete(symbol);
      renderSelected();
    };
    els.tickerList.appendChild(row);
  });
}

function renderAll() {
  els.tickerSearch.placeholder = state.market === "INDIA" ? "Search India stocks" : "Search US stocks";
  renderSelected();
  renderTickers();
}

function renderRegime(regime) {
  const items = [
    ["Overall", regime?.overall_regime || "N/A"],
    ["Equity", regime?.equity_trend_regime || "N/A"],
    ["Volatility", regime?.volatility_regime || "N/A"],
    ["Rates", regime?.rate_regime || "N/A"],
    ["Macro", regime?.macro_growth_regime || "N/A"]
  ];
  els.regimeBands.innerHTML = items.map(([label, value]) => `
    <div class="metric"><div class="label">${label}</div><div class="value">${value}</div></div>
  `).join("");
}

function renderRecommendations(recommendations) {
  els.recommendationCount.textContent = String(recommendations.length);
  if (!recommendations.length) {
    els.recommendations.innerHTML = `<div class="empty">No recommendations yet.</div>`;
    renderDecisionDetail(null);
    return;
  }
  if (!state.selectedRecommendation || !recommendations.some(item => item.ticker === state.selectedRecommendation)) {
    state.selectedRecommendation = recommendations[0].ticker;
  }
  const rows = recommendations.map(item => `
    <tr data-ticker="${escapeHtml(item.ticker)}" class="${item.ticker === state.selectedRecommendation ? "active" : ""}">
      <td><strong>${escapeHtml(item.ticker)}</strong></td>
      <td><span class="label ${classNameForLabel(item.final_label)}">${escapeHtml(item.final_label)}</span></td>
      <td>${formatNumber(item.combined_score)}</td>
      <td>${escapeHtml(item.adjusted_confidence)}</td>
      <td>${escapeHtml((item.risk_warnings || []).slice(0, 2).join("; ") || "None")}</td>
    </tr>
  `).join("");
  els.recommendations.innerHTML = `
    <table class="rec-table">
      <thead><tr><th>Ticker</th><th>Final</th><th>Score</th><th>Confidence</th><th>Warnings</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  `;
  els.recommendations.querySelectorAll("tbody tr").forEach(row => {
    row.addEventListener("click", () => {
      state.selectedRecommendation = row.dataset.ticker;
      renderRecommendations(recommendations);
    });
  });
  renderDecisionDetail(recommendations.find(item => item.ticker === state.selectedRecommendation));
}

function renderDecisionDetail(item) {
  if (!item) {
    els.decisionDetail.innerHTML = `<div class="empty">No selected recommendation.</div>`;
    return;
  }
  const fundamental = state.fundamentalsByTicker[item.ticker] || {};
  const drivers = (fundamental.top_drivers || []).map(driverText);
  const redFlags = fundamental.red_flags || [];
  const sources = sourceLines(state.lastRun, item.ticker);
  els.decisionDetail.innerHTML = `
    <div class="detail-head">
      <div>
        <div class="detail-title">${escapeHtml(item.ticker)}</div>
        <div class="score-line">
          Base ${escapeHtml(item.base_label)} at ${formatNumber(item.alpha_score)}/100 -> 
          final ${escapeHtml(item.final_label)} at ${formatNumber(item.combined_score)}/100
        </div>
      </div>
      <span class="label ${classNameForLabel(item.final_label)}">${escapeHtml(item.final_label)}</span>
    </div>
    <div class="detail-section">
      <h3>Explanation</h3>
      <div class="explanation">${explanationHtml(item.explanation)}</div>
    </div>
    <div class="detail-section">
      <h3>Supporting Points</h3>
      ${listHtml([...(item.modifiers || []), ...drivers.map(driver => `Fundamental driver: ${driver}`)], "No supporting points were recorded.")}
    </div>
    <div class="detail-section">
      <h3>Caution Points</h3>
      ${listHtml([...(item.risk_warnings || []), ...redFlags], "No caution points were recorded.")}
    </div>
    <div class="detail-section">
      <h3>Market Context</h3>
      ${contextHtml(item.regime_context)}
    </div>
    <div class="detail-section">
      <h3>Data Sources</h3>
      <div class="source-lines">${sources.length ? sources.map(line => `<div>${escapeHtml(line)}</div>`).join("") : "N/A"}</div>
    </div>
  `;
}

function setBusy(isBusy) {
  els.runBtn.disabled = isBusy;
  els.runBtn.textContent = isBusy ? "Running..." : "Run report";
  els.statusText.textContent = isBusy ? "Running pipeline" : "Ready";
}

async function loadTickers() {
  const response = await fetch(`/api/tickers?market=${encodeURIComponent(state.market)}`);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "Ticker load failed");
  state.market = payload.market || state.market;
  els.marketSelect.value = state.market;
  state.tickers = payload.tickers || [];
  const available = new Set(state.tickers.map(item => item.symbol));
  state.selected = new Set([...state.selected].filter(symbol => available.has(symbol)));
  if (!state.selected.size) {
    (DEFAULT_SELECTIONS[state.market] || []).forEach(symbol => {
      if (available.has(symbol)) state.selected.add(symbol);
    });
  }
  if (!state.selected.size) {
    state.tickers.slice(0, 3).forEach(item => state.selected.add(item.symbol));
  }
  renderAll();
}

async function runReport() {
  const tickers = [...state.selected];
  if (!tickers.length) {
    els.statusText.textContent = "Select at least one ticker";
    return;
  }
  setBusy(true);
  els.downloadBtn.style.display = "none";
  try {
    const response = await fetch("/api/report", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tickers,
        market: state.market,
        horizon: els.horizonSelect.value,
        refresh_data: els.refreshData.checked,
        include_macro: els.includeMacro.checked,
        enable_llm_explanations: els.ollamaText.checked
      })
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || "Report run failed");
    state.lastRun = payload;
    state.recommendations = payload.recommendations || [];
    state.fundamentalsByTicker = Object.fromEntries((payload.fundamentals || []).map(item => [item.ticker, item]));
    state.selectedRecommendation = state.recommendations[0]?.ticker || null;
    els.runMeta.textContent = `${payload.run_id} | ${payload.market || state.market}`;
    els.statusText.textContent = "Completed";
    const sourceBits = [`market:${payload.market || state.market}`];
    sourceBits.push(...Object.entries(payload.source_status?.regime || {}).map(([k, v]) => `${k}:${v}`));
    els.sourceText.textContent = sourceBits.join(" | ");
    els.reportPreview.textContent = payload.report_markdown || "";
    renderRegime(payload.regime);
    renderRecommendations(state.recommendations);
    if (payload.download_url) {
      els.downloadBtn.href = payload.download_url;
      els.downloadBtn.style.display = "inline-flex";
    }
  } catch (error) {
    els.statusText.textContent = error.message;
    state.recommendations = [];
    state.fundamentalsByTicker = {};
    renderRecommendations([]);
  } finally {
    setBusy(false);
  }
}

els.tickerSearch.addEventListener("input", renderTickers);
els.marketSelect.addEventListener("change", () => {
  state.market = els.marketSelect.value;
  state.selected = new Set(DEFAULT_SELECTIONS[state.market] || []);
  els.tickerSearch.value = "";
  els.statusText.textContent = "Loading tickers";
  loadTickers().catch(error => { els.statusText.textContent = error.message; });
});
els.runBtn.addEventListener("click", runReport);
els.clearBtn.addEventListener("click", () => {
  state.selected.clear();
  renderAll();
});
renderRegime(null);
renderRecommendations([]);
loadTickers().catch(error => { els.statusText.textContent = error.message; });
