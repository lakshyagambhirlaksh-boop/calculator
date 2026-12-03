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
    const positions = data.positions.map(position => {
        const row = body.insertRow();
        const short = position.size < 0;
        for (const value of [position.symbol, short ? "Short" : "Long", format.format(Math.abs(position.size)),
                             position.entry ?? "—", "", ""]) {
            row.insertCell().textContent = value;
        }
        return { ...position, short, row };
    });
    const symbols = [...new Set(positions.map(position => position.symbol))];
    const batches = [];
    for (let offset = 0; offset < symbols.length; offset += 10) batches.push(symbols.slice(offset, offset + 10));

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
    render(new Map(data.tickers.map(ticker => [ticker.symbol, ticker])));

    let active = true;
    let timer;
    let controller;
    let lastSuccess = performance.now();
    async function refresh() {
        const started = performance.now();
        controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 5000);
        try {
            const results = await Promise.all(batches.map(async batch => {
                const url = new URL("/v2/tickers/" + batch.map(encodeURIComponent).join(","), data.api);
                const response = await fetch(url, { signal: controller.signal, cache: "no-store" });
                const payload = await response.json();
                if (!response.ok || !payload.success || !payload.result) throw new Error("Delta quotes unavailable");
                return Array.isArray(payload.result) ? payload.result : [payload.result];
            }));
            if (active) {
                render(new Map(results.flat().map(ticker => [ticker.symbol, ticker])));
                update(status, "");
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
