const DEFAULT_SELECTIONS = {
  US: ["GOOGL", "MSFT", "AAPL"],
  INDIA: ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"]
};
const MAX_SELECTION = 25;
const state = {
  market: "US",
  tickers: [],
  selected: new Set(DEFAULT_SELECTIONS.US),
  lastRun: null,
  recommendations: [],
  fundamentalsByTicker: {},
  retailStocks: [],
  retailByTicker: {},
  selectedRecommendation: null
};
const els = {
  tickerSearch: document.getElementById("tickerSearch"),
  tickerList: document.getElementById("tickerList"),
  tickerFilterSummary: document.getElementById("tickerFilterSummary"),
  resetStockFilters: document.getElementById("resetStockFilters"),
  selectedTickers: document.getElementById("selectedTickers"),
  selectedTickerCount: document.getElementById("selectedTickerCount"),
  marketSelect: document.getElementById("marketSelect"),
  indexFilter: document.getElementById("indexFilter"),
  sectorFilter: document.getElementById("sectorFilter"),
  horizonSelect: document.getElementById("horizonSelect"),
  reportAudience: document.getElementById("reportAudience"),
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
  retailReport: document.getElementById("retailReport"),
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

function safeHref(value) {
  try {
    const parsed = new URL(String(value || ""), window.location.origin);
    return ["http:", "https:"].includes(parsed.protocol) ? escapeHtml(parsed.href) : "#";
  } catch {
    return "#";
  }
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
  els.selectedTickerCount.textContent = `${state.selected.size} / ${MAX_SELECTION}`;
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

function indexNames(item) {
  if (Array.isArray(item?.indices)) return item.indices.map(String).filter(Boolean);
  if (item?.index) return [String(item.index)];
  return [];
}

function filteredTickers() {
  const query = els.tickerSearch.value.trim().toUpperCase();
  const selectedIndex = els.indexFilter.value;
  const selectedSector = els.sectorFilter.value;
  return state.tickers.filter(item => {
    const symbol = String(item.symbol || "");
    const name = String(item.name || "");
    const sector = String(item.sector || "");
    const matchesQuery = !query || symbol.includes(query) || name.toUpperCase().includes(query);
    const matchesIndex = !selectedIndex || indexNames(item).includes(selectedIndex);
    const matchesSector = !selectedSector || sector === selectedSector;
    return matchesQuery && matchesIndex && matchesSector;
  });
}

function setFilterOptions(select, values, allLabel) {
  const currentValue = select.value;
  select.innerHTML = "";
  const allOption = document.createElement("option");
  allOption.value = "";
  allOption.textContent = allLabel;
  select.appendChild(allOption);
  values.forEach(value => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    select.appendChild(option);
  });
  select.value = values.includes(currentValue) ? currentValue : "";
}

function populateTickerFilters() {
  const indices = [...new Set(state.tickers.flatMap(indexNames))].sort((a, b) => a.localeCompare(b));
  const sectors = [...new Set(
    state.tickers.map(item => String(item.sector || "").trim()).filter(Boolean)
  )].sort((a, b) => a.localeCompare(b));
  setFilterOptions(els.indexFilter, indices, "All indices");
  setFilterOptions(els.sectorFilter, sectors, "All sectors");
}

function renderTickers() {
  const matches = filteredTickers();
  const tickers = matches.slice(0, 180);
  const filterIsActive = Boolean(
    els.tickerSearch.value.trim() || els.indexFilter.value || els.sectorFilter.value
  );
  const shownText = matches.length > tickers.length
    ? `Showing ${tickers.length} of ${matches.length} matching stocks`
    : `${matches.length} matching stock${matches.length === 1 ? "" : "s"}`;
  els.tickerFilterSummary.textContent = filterIsActive
    ? `${shownText} · ${state.tickers.length} total`
    : `${shownText}`;
  els.resetStockFilters.disabled = !filterIsActive;
  els.tickerList.innerHTML = "";
  if (!tickers.length) {
    els.tickerList.innerHTML = `<div class="ticker-list-empty">No stocks match these filters.</div>`;
    return;
  }
  tickers.forEach(item => {
    const row = document.createElement("label");
    row.className = "ticker-row";
    const symbol = String(item.symbol || "");
    const name = String(item.name || "");
    const sector = String(item.sector || "");
    const indices = indexNames(item);
    const metadata = [sector, indices.join(", ")].filter(Boolean).join(" · ");
    const checked = state.selected.has(symbol);
    const selectionLimitReached = state.selected.size >= MAX_SELECTION && !checked;
    row.innerHTML = `
      <input type="checkbox" ${checked ? "checked" : ""} ${selectionLimitReached ? "disabled" : ""} />
      <span>
        <span class="ticker-symbol">${escapeHtml(symbol)}</span>
        <span class="ticker-name">${escapeHtml(name)}</span>
        ${metadata ? `<span class="ticker-metadata">${escapeHtml(metadata)}</span>` : ""}
      </span>
    `;
    row.querySelector("input").onchange = event => {
      if (event.target.checked) {
        if (state.selected.size >= MAX_SELECTION) {
          event.target.checked = false;
          els.statusText.textContent = `Select ${MAX_SELECTION} or fewer stocks`;
          return;
        }
        state.selected.add(symbol);
      } else {
        state.selected.delete(symbol);
      }
      renderAll();
    };
    els.tickerList.appendChild(row);
  });
}

function renderAll() {
  els.tickerSearch.placeholder = state.market === "INDIA" ? "Search India stocks" : "Search US stocks";
  renderSelected();
  renderTickers();
}

function renderRegime(retailView, audience = "retail") {
  const items = [
    ["Market", retailView?.market_label || "N/A"],
    ["Plan", retailView?.horizon_label || "N/A"],
    ["Stocks", retailView?.stocks?.length ?? 0],
    ["Linked sources", retailView?.source_count ?? 0],
    ["Report", audience === "analyst" ? "Detailed" : "Simple"]
  ];
  els.regimeBands.innerHTML = items.map(([label, value]) => `
    <div class="metric"><div class="label">${label}</div><div class="value">${value}</div></div>
  `).join("");
}

function calloutHtml(item) {
  if (!item) return "";
  return `
    <div class="retail-callout ${escapeHtml(item.kind || "context")}">
      <strong>${escapeHtml(item.icon || "i")} ${escapeHtml(item.title)}</strong>
      <div>${escapeHtml(item.body)}</div>
    </div>
  `;
}

function renderRecommendations(stocks) {
  els.recommendationCount.textContent = String(stocks.length);
  if (!stocks.length) {
    els.recommendations.innerHTML = `<div class="empty">No recommendations yet.</div>`;
    renderDecisionDetail(null);
    return;
  }
  if (!state.selectedRecommendation || !stocks.some(item => item.ticker === state.selectedRecommendation)) {
    state.selectedRecommendation = stocks[0].ticker;
  }
  const rows = stocks.map(item => `
    <tr data-ticker="${escapeHtml(item.ticker)}" class="${item.ticker === state.selectedRecommendation ? "active" : ""}">
      <td><strong>${escapeHtml(item.ticker)}</strong></td>
      <td><span class="label ${classNameForLabel(item.system_view)}">${escapeHtml(item.system_view)}</span></td>
      <td>${formatNumber(item.score, 1)}</td>
      <td>${escapeHtml(item.confidence_label)}</td>
      <td>${escapeHtml(item.callouts?.[0]?.title || item.boundary_text || "Review the evidence")}</td>
    </tr>
  `).join("");
  els.recommendations.innerHTML = `
    <table class="rec-table">
      <thead><tr><th>Stock</th><th>System view</th><th>Score</th><th>How sure?</th><th>Main point</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  `;
  els.recommendations.querySelectorAll("tbody tr").forEach(row => {
    row.addEventListener("click", () => {
      state.selectedRecommendation = row.dataset.ticker;
      renderRecommendations(stocks);
    });
  });
  renderDecisionDetail(stocks.find(item => item.ticker === state.selectedRecommendation));
}

function renderDecisionDetail(item) {
  if (!item) {
    els.decisionDetail.innerHTML = `<div class="empty">No selected recommendation.</div>`;
    return;
  }
  const metrics = (item.metrics || []).map(metric => `
    <div class="retail-metric ${escapeHtml(metric.impact || "neutral")}">
      <div>
        <strong>${escapeHtml(metric.plain_name)}</strong>
        <span>${escapeHtml(metric.technical_name)}</span>
      </div>
      <b>${escapeHtml(metric.value)}</b>
      <p>${escapeHtml(metric.meaning)}</p>
      <small>${escapeHtml(metric.peer_text)}</small>
    </div>
  `).join("");
  const sourceLinks = (item.source_links || []).map(source => `
    <li><a href="${safeHref(source.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(source.title)}</a>
    <span>${escapeHtml(source.source)}${source.published ? `, ${escapeHtml(source.published)}` : ""}</span></li>
  `).join("");
  els.decisionDetail.innerHTML = `
    <div class="detail-head">
      <div>
        <div class="detail-title">${escapeHtml(item.ticker)}</div>
        <div class="score-line">${escapeHtml(item.sector)} · ${escapeHtml(item.industry)} · ${escapeHtml(item.score_text)}</div>
      </div>
      <span class="label ${classNameForLabel(item.system_view)}">${escapeHtml(item.system_view)}</span>
    </div>
    ${(item.callouts || []).map(calloutHtml).join("")}
    <div class="detail-section">
      <h3>Plain summary</h3>
      <div class="explanation">${escapeHtml(item.summary)}</div>
    </div>
    <div class="detail-section">
      <h3>Financial health</h3>
      <div class="retail-metrics">${metrics || `<div class="muted">No comparable measures were available.</div>`}</div>
    </div>
    <div class="detail-section">
      <h3>Recent news</h3>
      <div class="explanation"><strong>${escapeHtml(item.sentiment_label)}</strong><br>${escapeHtml(item.sentiment_explanation)}</div>
      ${listHtml(item.news_points || [], "No plain-language news drivers were captured.")}
    </div>
    <div class="detail-section">
      <h3>Confidence and what could change</h3>
      <div class="explanation">${escapeHtml(item.confidence_explanation)}</div>
      <div class="boundary-note">${escapeHtml(item.boundary_text)}</div>
    </div>
    <div class="detail-section">
      <h3>Sources you can open</h3>
      ${sourceLinks ? `<ul class="source-link-list">${sourceLinks}</ul>` : `<div class="muted">No direct source links were captured.</div>`}
    </div>
  `;
}

function renderRetailReport(view) {
  if (!view?.stocks?.length) {
    els.retailReport.innerHTML = `<div class="empty">Run a report to see the plain-language overview.</div>`;
    return;
  }
  els.retailReport.innerHTML = `
    <div class="retail-run-summary">
      <div>
        <span>${escapeHtml(view.market_label)}</span>
        <strong>${escapeHtml(view.market_summary)}</strong>
      </div>
      <div class="muted">${escapeHtml(view.horizon_label)} · ${view.stocks.length} stocks · ${view.source_count} linked sources</div>
    </div>
    <div class="retail-stock-grid">
      ${view.stocks.map(stock => `
        <article>
          <div class="retail-stock-head">
            <strong>${escapeHtml(stock.ticker)}</strong>
            <span class="label ${classNameForLabel(stock.system_view)}">${escapeHtml(stock.system_view)}</span>
          </div>
          <div class="retail-stock-score">${escapeHtml(stock.score_text)} · ${escapeHtml(stock.confidence_label)}</div>
          <p>${escapeHtml(stock.summary)}</p>
          ${stock.callouts?.[0] ? calloutHtml(stock.callouts[0]) : ""}
        </article>
      `).join("")}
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
  populateTickerFilters();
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
        report_audience: els.reportAudience.value,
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
    state.retailStocks = payload.retail_view?.stocks || [];
    state.retailByTicker = Object.fromEntries(state.retailStocks.map(item => [item.ticker, item]));
    state.selectedRecommendation = state.retailStocks[0]?.ticker || null;
    els.runMeta.textContent = `${payload.run_id} | ${payload.market || state.market} | ${payload.report_audience || "retail"}`;
    els.statusText.textContent = "Completed";
    els.sourceText.textContent = `${payload.retail_view?.source_count || 0} linked source items · ${payload.report_audience === "analyst" ? "Detailed evidence included" : "Simple report"}`;
    els.reportPreview.textContent = payload.report_markdown || "";
    renderRetailReport(payload.retail_view);
    renderRegime(payload.retail_view, payload.report_audience);
    renderRecommendations(state.retailStocks);
    if (payload.download_url) {
      els.downloadBtn.href = payload.download_url;
      els.downloadBtn.style.display = "inline-flex";
    }
  } catch (error) {
    els.statusText.textContent = error.message;
    state.recommendations = [];
    state.fundamentalsByTicker = {};
    state.retailStocks = [];
    state.retailByTicker = {};
    renderRetailReport(null);
    renderRecommendations([]);
  } finally {
    setBusy(false);
  }
}

els.tickerSearch.addEventListener("input", renderTickers);
els.indexFilter.addEventListener("change", renderTickers);
els.sectorFilter.addEventListener("change", renderTickers);
els.resetStockFilters.addEventListener("click", () => {
  els.tickerSearch.value = "";
  els.indexFilter.value = "";
  els.sectorFilter.value = "";
  renderTickers();
});
els.marketSelect.addEventListener("change", () => {
  state.market = els.marketSelect.value;
  state.selected = new Set(DEFAULT_SELECTIONS[state.market] || []);
  els.tickerSearch.value = "";
  els.indexFilter.value = "";
  els.sectorFilter.value = "";
  els.statusText.textContent = "Loading tickers";
  loadTickers().catch(error => { els.statusText.textContent = error.message; });
});
els.runBtn.addEventListener("click", runReport);
els.clearBtn.addEventListener("click", () => {
  state.selected.clear();
  renderAll();
});
renderRegime(null);
renderRetailReport(null);
renderRecommendations([]);
loadTickers().catch(error => { els.statusText.textContent = error.message; });
