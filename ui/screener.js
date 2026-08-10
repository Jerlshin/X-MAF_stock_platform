const screenerState = {
  metadata: null,
  stocks: [],
  total: 0,
  offset: 0,
  limit: 50,
  selectedSymbol: "RELIANCE",
  period: "6m",
  loaded: false,
  listRequest: 0,
  historyRequest: 0
};

const screenerEls = {
  viewTabs: [...document.querySelectorAll(".view-tab")],
  views: [...document.querySelectorAll(".app-view")],
  refresh: document.getElementById("refreshScreener"),
  stats: document.getElementById("screenerStats"),
  search: document.getElementById("screenerSearch"),
  sector: document.getElementById("screenerSector"),
  sort: document.getElementById("screenerSort"),
  order: document.getElementById("screenerOrder"),
  limit: document.getElementById("screenerLimit"),
  rows: document.getElementById("screenerRows"),
  resultSummary: document.getElementById("screenerResultSummary"),
  previous: document.getElementById("screenerPrevious"),
  next: document.getElementById("screenerNext"),
  page: document.getElementById("screenerPage"),
  status: document.getElementById("screenerStatus"),
  chartTitle: document.getElementById("chartTitle"),
  chartSubtitle: document.getElementById("chartSubtitle"),
  chartQuote: document.getElementById("chartQuote"),
  chart: document.getElementById("marketChart"),
  periods: document.getElementById("chartPeriods")
};

function screenerEscape(value) {
  return String(value ?? "").replace(/[&<>"']/g, character => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
  })[character]);
}

function compactNumber(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return new Intl.NumberFormat("en-IN", {
    notation: Math.abs(number) >= 100000 ? "compact" : "standard",
    maximumFractionDigits: Math.abs(number) >= 100000 ? 2 : 0
  }).format(number);
}

function priceNumber(value) {
  const number = Number(value);
  return Number.isFinite(number)
    ? number.toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2})
    : "—";
}

function percentNumber(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `${number >= 0 ? "+" : ""}${number.toFixed(2)}%` : "—";
}

async function screenerJson(url) {
  const response = await fetch(url, {headers: {Accept: "application/json"}});
  let payload;
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  if (!response.ok) throw new Error(payload.detail || `Request failed (${response.status})`);
  return payload;
}

function selectView(viewName) {
  screenerEls.viewTabs.forEach(button => {
    const active = button.dataset.view === viewName;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
  screenerEls.views.forEach(view => {
    view.classList.toggle("active", view.id === `${viewName}View`);
  });
  document.body.classList.toggle("screener-mode", viewName === "screener");
  if (viewName === "screener" && !screenerState.loaded) loadScreener();
}

function renderScreenerStats() {
  const metadata = screenerState.metadata;
  if (!metadata) return;
  screenerEls.stats.innerHTML = `
    <div class="metric"><div class="label">Symbols</div><div class="value">${compactNumber(metadata.symbol_count)}</div></div>
    <div class="metric"><div class="label">Daily bars</div><div class="value">${compactNumber(metadata.price_bar_count)}</div></div>
    <div class="metric"><div class="label">Coverage</div><div class="value">${screenerEscape(metadata.first_date)} → ${screenerEscape(metadata.last_date)}</div></div>
    <div class="metric"><div class="label">Source</div><div class="value">NSE · Local SQL</div></div>
  `;
  const currentSector = screenerEls.sector.value;
  screenerEls.sector.innerHTML = '<option value="">All sectors</option>' + (metadata.sectors || [])
    .map(item => `<option value="${screenerEscape(item.name)}">${screenerEscape(item.name)} (${item.count})</option>`)
    .join("");
  screenerEls.sector.value = currentSector;
}

function changeClass(value) {
  const number = Number(value);
  if (!Number.isFinite(number) || number === 0) return "change-flat";
  return number > 0 ? "change-up" : "change-down";
}

function renderScreenerRows() {
  if (!screenerState.stocks.length) {
    screenerEls.rows.innerHTML = '<tr><td colspan="6"><div class="empty">No stocks match these filters.</div></td></tr>';
  } else {
    screenerEls.rows.innerHTML = screenerState.stocks.map(stock => `
      <tr data-symbol="${screenerEscape(stock.symbol)}" class="${stock.symbol === screenerState.selectedSymbol ? "active" : ""}">
        <td><span class="stock-cell"><strong>${screenerEscape(stock.symbol)}</strong><span title="${screenerEscape(stock.name)}">${screenerEscape(stock.name)}</span></span></td>
        <td class="numeric">₹${priceNumber(stock.close)}</td>
        <td class="numeric ${changeClass(stock.change_percent)}">${percentNumber(stock.change_percent)}</td>
        <td class="numeric">${compactNumber(stock.volume)}</td>
        <td class="numeric">${stock.delivery_percent == null ? "—" : `${Number(stock.delivery_percent).toFixed(1)}%`}</td>
        <td>${screenerEscape(stock.date)}</td>
      </tr>
    `).join("");
    screenerEls.rows.querySelectorAll("tr[data-symbol]").forEach(row => {
      row.addEventListener("click", () => selectScreenerStock(row.dataset.symbol));
    });
  }

  const start = screenerState.total ? screenerState.offset + 1 : 0;
  const end = Math.min(screenerState.offset + screenerState.stocks.length, screenerState.total);
  const currentPage = Math.floor(screenerState.offset / screenerState.limit) + 1;
  const totalPages = Math.max(1, Math.ceil(screenerState.total / screenerState.limit));
  screenerEls.resultSummary.textContent = `${start}–${end} of ${screenerState.total.toLocaleString("en-IN")} symbols`;
  screenerEls.page.textContent = `Page ${currentPage} of ${totalPages}`;
  screenerEls.previous.disabled = screenerState.offset === 0;
  screenerEls.next.disabled = screenerState.offset + screenerState.limit >= screenerState.total;
}

async function loadScreenerMetadata() {
  const metadata = await screenerJson("/api/india/screener/meta");
  screenerState.metadata = metadata;
  renderScreenerStats();
}

async function loadScreenerList({resetOffset = false} = {}) {
  if (resetOffset) screenerState.offset = 0;
  screenerState.limit = Number(screenerEls.limit.value) || 50;
  const requestId = ++screenerState.listRequest;
  const parameters = new URLSearchParams({
    q: screenerEls.search.value.trim(),
    sector: screenerEls.sector.value,
    sort: screenerEls.sort.value,
    order: screenerEls.order.value,
    limit: String(screenerState.limit),
    offset: String(screenerState.offset)
  });
  screenerEls.status.textContent = "Loading stock list from local SQL database…";
  const payload = await screenerJson(`/api/india/screener?${parameters}`);
  if (requestId !== screenerState.listRequest) return;
  screenerState.stocks = payload.stocks || [];
  screenerState.total = payload.count || 0;
  renderScreenerRows();
  screenerEls.status.textContent = `Loaded ${screenerState.stocks.length} latest-price rows from SQLite.`;

  const selectedIsVisible = screenerState.stocks.some(stock => stock.symbol === screenerState.selectedSymbol);
  if (!screenerState.selectedSymbol || (!selectedIsVisible && !screenerState.loaded)) {
    screenerState.selectedSymbol = screenerState.stocks[0]?.symbol || null;
  }
  if (screenerState.selectedSymbol && !screenerState.loaded) {
    await loadStockHistory(screenerState.selectedSymbol);
  }
}

async function loadScreener() {
  screenerEls.refresh.disabled = true;
  try {
    await Promise.all([loadScreenerMetadata(), loadScreenerList()]);
    screenerState.loaded = true;
  } catch (error) {
    screenerEls.status.textContent = error.message;
    screenerEls.resultSummary.textContent = "Database request failed";
    screenerEls.rows.innerHTML = `<tr><td colspan="6"><div class="empty">${screenerEscape(error.message)}</div></td></tr>`;
  } finally {
    screenerEls.refresh.disabled = false;
  }
}

function selectScreenerStock(symbol) {
  screenerState.selectedSymbol = symbol;
  renderScreenerRows();
  loadStockHistory(symbol).catch(error => {
    screenerEls.status.textContent = error.message;
    screenerEls.chart.innerHTML = `<div class="empty">${screenerEscape(error.message)}</div>`;
  });
}

function renderChartQuote(payload) {
  const latest = payload.bars?.[payload.bars.length - 1];
  if (!latest) {
    screenerEls.chartQuote.innerHTML = "";
    return;
  }
  const previous = latest.previous_close;
  const change = previous ? (latest.close - previous) / previous * 100 : null;
  screenerEls.chartQuote.innerHTML = `
    <div><span>Latest close</span><strong>₹${priceNumber(latest.close)}</strong></div>
    <div><span>Daily change</span><strong class="${changeClass(change)}">${percentNumber(change)}</strong></div>
    <div><span>Volume</span><strong>${compactNumber(latest.volume)}</strong></div>
    <div><span>Delivery</span><strong>${latest.delivery_percent == null ? "—" : `${Number(latest.delivery_percent).toFixed(1)}%`}</strong></div>
  `;
}

function renderCandlestickChart(bars) {
  if (!bars?.length) {
    screenerEls.chart.innerHTML = '<div class="empty">No bars are available for this period.</div>';
    return;
  }
  const width = 900;
  const height = 390;
  const margin = {top: 18, right: 58, bottom: 28, left: 12};
  const volumeHeight = 68;
  const chartBottom = height - margin.bottom - volumeHeight - 18;
  const plotWidth = width - margin.left - margin.right;
  const priceValues = bars.flatMap(bar => [Number(bar.low), Number(bar.high)]).filter(Number.isFinite);
  const minPrice = Math.min(...priceValues);
  const maxPrice = Math.max(...priceValues);
  const pricePadding = Math.max((maxPrice - minPrice) * .06, maxPrice * .005, 1);
  const lowBound = minPrice - pricePadding;
  const highBound = maxPrice + pricePadding;
  const priceRange = highBound - lowBound || 1;
  const volumes = bars.map(bar => Number(bar.volume) || 0);
  const maxVolume = Math.max(...volumes, 1);
  const slot = plotWidth / bars.length;
  const candleWidth = Math.max(1.2, Math.min(8, slot * .62));
  const x = index => margin.left + slot * index + slot / 2;
  const y = value => margin.top + (highBound - value) / priceRange * (chartBottom - margin.top);
  const volumeY = value => height - margin.bottom - value / maxVolume * volumeHeight;

  const grid = Array.from({length: 5}, (_, index) => {
    const ratio = index / 4;
    const value = highBound - priceRange * ratio;
    const yPosition = margin.top + (chartBottom - margin.top) * ratio;
    return `<line class="chart-grid-line" x1="${margin.left}" y1="${yPosition}" x2="${width - margin.right}" y2="${yPosition}" />
      <text class="chart-axis-label" x="${width - margin.right + 7}" y="${yPosition + 3}">₹${priceNumber(value)}</text>`;
  }).join("");

  const candles = bars.map((bar, index) => {
    const open = Number(bar.open);
    const high = Number(bar.high);
    const low = Number(bar.low);
    const close = Number(bar.close);
    const direction = close >= open ? "up" : "down";
    const bodyTop = y(Math.max(open, close));
    const bodyHeight = Math.max(1, Math.abs(y(open) - y(close)));
    const candleX = x(index);
    const volumeTop = volumeY(volumes[index]);
    const title = `${bar.date} | O ${priceNumber(open)} H ${priceNumber(high)} L ${priceNumber(low)} C ${priceNumber(close)} | Vol ${compactNumber(bar.volume)}`;
    return `<g><title>${screenerEscape(title)}</title>
      <line class="chart-wick ${direction}" x1="${candleX}" y1="${y(high)}" x2="${candleX}" y2="${y(low)}" />
      <rect class="chart-candle ${direction}" x="${candleX - candleWidth / 2}" y="${bodyTop}" width="${candleWidth}" height="${bodyHeight}" />
      <rect class="chart-volume ${direction}" x="${candleX - candleWidth / 2}" y="${volumeTop}" width="${candleWidth}" height="${height - margin.bottom - volumeTop}" />
    </g>`;
  }).join("");

  const labelIndices = [...new Set([0, Math.floor((bars.length - 1) / 2), bars.length - 1])];
  const dateLabels = labelIndices.map(index => `
    <text class="chart-axis-label" x="${x(index)}" y="${height - 8}" text-anchor="${index === 0 ? "start" : index === bars.length - 1 ? "end" : "middle"}">${screenerEscape(bars[index].date)}</text>
  `).join("");
  screenerEls.chart.innerHTML = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Daily candlestick and volume chart">
    ${grid}
    <line class="chart-grid-line" x1="${margin.left}" y1="${chartBottom + 12}" x2="${width - margin.right}" y2="${chartBottom + 12}" />
    ${candles}
    ${dateLabels}
  </svg>`;
}

async function loadStockHistory(symbol) {
  const requestId = ++screenerState.historyRequest;
  screenerEls.chartTitle.textContent = symbol;
  screenerEls.chartSubtitle.textContent = `Loading ${screenerState.period.toUpperCase()} daily OHLC…`;
  screenerEls.chart.innerHTML = '<div class="empty">Loading chart data from SQL…</div>';
  const payload = await screenerJson(
    `/api/india/stocks/${encodeURIComponent(symbol)}/history?period=${encodeURIComponent(screenerState.period)}`
  );
  if (requestId !== screenerState.historyRequest) return;
  screenerEls.chartTitle.textContent = `${payload.symbol} · ${payload.name}`;
  screenerEls.chartSubtitle.textContent = `${payload.count} daily bars · ${payload.first_date} to ${payload.last_date} · ${payload.sector || "Sector unavailable"}`;
  renderChartQuote(payload);
  renderCandlestickChart(payload.bars || []);
  screenerEls.status.textContent = `Loaded ${payload.count} OHLC rows for ${payload.symbol}.`;
}

let screenerSearchTimer;
screenerEls.viewTabs.forEach(button => button.addEventListener("click", () => selectView(button.dataset.view)));
screenerEls.refresh.addEventListener("click", () => {
  screenerState.loaded = false;
  loadScreener();
});
screenerEls.search.addEventListener("input", () => {
  clearTimeout(screenerSearchTimer);
  screenerSearchTimer = setTimeout(() => loadScreenerList({resetOffset: true}).catch(error => {
    screenerEls.status.textContent = error.message;
  }), 250);
});
[screenerEls.sector, screenerEls.sort, screenerEls.order, screenerEls.limit].forEach(control => {
  control.addEventListener("change", () => loadScreenerList({resetOffset: true}).catch(error => {
    screenerEls.status.textContent = error.message;
  }));
});
screenerEls.previous.addEventListener("click", () => {
  screenerState.offset = Math.max(0, screenerState.offset - screenerState.limit);
  loadScreenerList().catch(error => { screenerEls.status.textContent = error.message; });
});
screenerEls.next.addEventListener("click", () => {
  if (screenerState.offset + screenerState.limit < screenerState.total) {
    screenerState.offset += screenerState.limit;
    loadScreenerList().catch(error => { screenerEls.status.textContent = error.message; });
  }
});
screenerEls.periods.querySelectorAll("button[data-period]").forEach(button => {
  button.addEventListener("click", () => {
    screenerState.period = button.dataset.period;
    screenerEls.periods.querySelectorAll("button").forEach(item => item.classList.toggle("active", item === button));
    if (screenerState.selectedSymbol) {
      loadStockHistory(screenerState.selectedSymbol).catch(error => {
        screenerEls.status.textContent = error.message;
      });
    }
  });
});
