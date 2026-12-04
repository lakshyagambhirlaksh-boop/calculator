const format = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 });
const scale = 1000000;

function positive(value) {
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? n : null;
}

function update(node, value) {
    if (node.textContent !== value) node.textContent = value;
}

export default function ({ parentElement, data }) {
    const view = parentElement.querySelector(".live-positions");
    view.stopPositionRefresh?.();
    const table = view.querySelector("table");
    const body = table.tBodies[0];
    body.replaceChildren();
    const total = view.querySelector(".position-total");
    const status = view.querySelector(".position-status");
    let positions = [];
    let rows = new Map();
    let tickers = new Map(data.tickers.map(ticker => [ticker.symbol, ticker]));

    function setPositions(snapshot) {
        const next = new Map();
        const occurrences = new Map();
        positions = snapshot.map(position => {
            const index = occurrences.get(position.symbol) ?? 0;
            occurrences.set(position.symbol, index + 1);
            const key = position.symbol + ":" + index;
            const row = rows.get(key) ?? document.createElement("tr");
            const short = position.size < 0;
            if (!row.cells.length) for (let i = 0; i < 6; i++) row.insertCell();
            [position.symbol, short ? "Short" : "Long", format.format(Math.abs(position.size)),
             position.entry ?? "\u2014"].forEach((value, i) => update(row.cells[i], String(value)));
            next.set(key, row);
            return { ...position, short, row };
        });
        const previous = [...rows.keys()];
        if (next.size !== previous.length || [...next.keys()].some((key, i) => key !== previous[i])) {
            const viewport = table.parentElement;
            const scroll = viewport.scrollTop;
            body.replaceChildren(...next.values());
            viewport.scrollTop = scroll;
        }
        rows = next;
    }
    setPositions(data.positions);
    function render(tickers) {
        const totals = new Map();
        for (const { short, row, symbol, size, entry, contractValue, currency } of positions) {
            const ticker = tickers.get(symbol);
            const quote = positive(ticker?.quotes?.[short ? "best_ask" : "best_bid"]);
            const multiplier = positive(ticker?.contract_value) ?? positive(contractValue);
            const entryPrice = positive(entry);
            const label = short ? "Best ask" : "Best bid";
            update(row.cells[4], quote === null ? `${label} unavailable` : `${label} ${format.format(quote)}`);
            const pnl = quote === null || multiplier === null || entryPrice === null
                ? null : Math.round((quote - entryPrice) * size * multiplier * scale);
            update(row.cells[5], pnl === null ? "—" : format.format(pnl / scale));
            const previous = totals.has(currency) ? totals.get(currency) : 0;
            totals.set(currency, previous === null || pnl === null ? null : previous + pnl);
        }
        const values = [...totals].map(([currency, pnl]) => {
            const value = pnl === null ? "—" : format.format(pnl / scale);
            return totals.size > 1 ? `${value} ${currency || "(currency unavailable)"}` : value;
        });
        update(total, values.join(" / "));
    }
    render(tickers);

    let active = true;
    let timer;
    let controller;
    let lastSuccess = performance.now();
    async function refresh() {
        const started = performance.now();
        controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 5000);
        try {
            let notice = "";
            if (data.endpoint) {
                const response = await fetch(data.endpoint, {
                    signal: controller.signal, cache: "no-store", headers: { "X-Calculator-Positions": "1" },
                });
                if (!response.ok) throw new Error("Private positions unavailable");
                const snapshot = await response.json();
                if (!active) return;
                if (Array.isArray(snapshot.positions)) {
                    setPositions(snapshot.positions.map(row => ({ ...row, currency: row.quoteCurrency })));
                    if (!positions.length) notice = "No open option positions.";
                } else if (snapshot.status !== "Temporarily unavailable") {
                    setPositions([]);
                    notice = snapshot.detail || "Positions unavailable.";
                } else {
                    notice = positions.length ? "Showing last confirmed positions." : snapshot.detail;
                }
                render(tickers);
                update(status, notice || "");
            }
            const symbols = [...new Set(positions.map(position => position.symbol))];
            const batches = [];
            for (let offset = 0; offset < symbols.length; offset += 10) batches.push(symbols.slice(offset, offset + 10));
            const results = await Promise.all(batches.map(async batch => {
                const url = new URL("/v2/tickers/" + batch.map(encodeURIComponent).join(","), data.api);
                const response = await fetch(url, { signal: controller.signal, cache: "no-store" });
                const payload = await response.json();
                if (!response.ok || !payload.success || !payload.result) throw new Error("Delta quotes unavailable");
                return Array.isArray(payload.result) ? payload.result : [payload.result];
            }));
            if (active) {
                tickers = new Map(results.flat().map(ticker => [ticker.symbol, ticker]));
                render(tickers);
                update(status, notice || "");
                lastSuccess = performance.now();
            }
        } catch {
            if (active && performance.now() - lastSuccess >= 5000) update(status, "Showing last available Delta quotes.");
        } finally {
            clearTimeout(timeout);
            if (active) timer = setTimeout(refresh, Math.max(0, 1000 - (performance.now() - started)));
        }
    }
    function stop() {
        active = false;
        clearTimeout(timer);
        controller?.abort();
        for (const { row } of positions) row.remove();
        if (view.stopPositionRefresh === stop) delete view.stopPositionRefresh;
    }
    view.stopPositionRefresh = stop;
    refresh();
    return stop;
}
