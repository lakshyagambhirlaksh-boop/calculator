const format = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 });
const columns = [
    ["Call theta", "C", "theta"], ["Call delta", "C", "delta"],
    ["Call bid", "C", "bid"], ["Call ask", "C", "ask"], ["Select call", "C", "select"],
    ["Strike", "", "strike"], ["Select put", "P", "select"], ["Put bid", "P", "bid"],
    ["Put ask", "P", "ask"], ["Put delta", "P", "delta"], ["Put theta", "P", "theta"],
];

function text(node, value) {
    if (node.textContent !== value) node.textContent = value;
}

function quoteValue(ticker, field) {
    const isQuote = field === "bid" || field === "ask";
    const raw = isQuote ? ticker?.quotes?.["best_" + field] : ticker?.greeks?.[field];
    const value = raw == null || raw === "" ? NaN : Number(raw);
    if (!Number.isFinite(value) || (isQuote && value <= 0)) return "—";
    return isQuote ? format.format(value) : value.toFixed(4);
}

export default function ({ parentElement, data, setStateValue }) {
    const view = parentElement.querySelector(".live-chain");
    view.stopChainRefresh?.();
    const table = view.querySelector("table");
    const status = view.querySelector(".chain-status");
    const head = table.tHead;
    const body = table.tBodies[0];
    head.replaceChildren();
    body.replaceChildren();
    const header = head.insertRow();
    for (const [label] of columns) {
        const th = document.createElement("th");
        th.scope = "col";
        th.textContent = label;
        header.append(th);
    }
    const quoteCells = [];
    const initial = new Map();
    for (const { strike, C, P } of data.rows) {
        const legs = { C, P };
        const row = body.insertRow();
        if (strike === data.atm) row.className = "atm";
        for (const [label, side, field] of columns) {
            const cell = row.insertCell();
            if (field === "strike") {
                cell.textContent = format.format(strike);
                if (strike === data.selectedStrike) cell.className = "selected-strike";
            } else if (field === "select") {
                if (!legs[side]?.selectable) continue;
                const button = document.createElement("button");
                button.type = "button";
                button.textContent = legs[side].selected ? "●" : "○";
                button.setAttribute("aria-label", `${label} ${format.format(strike)}`);
                button.setAttribute("aria-pressed", String(legs[side].selected));
                button.onclick = () => setStateValue("contract", { side, strike, clickedAt: performance.now() });
                cell.append(button);
            } else {
                const ticker = legs[side]?.ticker;
                if (ticker) initial.set(ticker.symbol, ticker);
                cell.className = field;
                quoteCells.push({ cell, field, symbol: ticker?.symbol });
            }
        }
    }

    function render(tickers) {
        for (const { cell, field, symbol } of quoteCells) {
            text(cell, quoteValue(tickers.get(symbol), field));
        }
    }
    render(initial);
    const url = new URL("/v2/tickers", data.api);
    url.searchParams.set("underlying_asset_symbols", data.asset);
    url.searchParams.set("contract_types", "call_options,put_options");
    url.searchParams.set("expiry_date", data.expiry);
    let active = true;
    let timer;
    let controller;
    let lastSuccess = performance.now();
    async function refresh() {
        const started = performance.now();
        controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 5000);
        try {
            const response = await fetch(url, { signal: controller.signal, cache: "no-store" });
            const payload = await response.json();
            if (!response.ok || !payload.success || !Array.isArray(payload.result)) throw new Error("Delta quotes unavailable");
            if (active) {
                render(new Map(payload.result.map(ticker => [ticker.symbol, ticker])));
                text(status, "");
                lastSuccess = performance.now();
            }
        } catch {
            if (active && performance.now() - lastSuccess >= 5000) text(status, "Showing last available Delta quotes.");
        } finally {
            clearTimeout(timeout);
            if (active) timer = setTimeout(refresh, Math.max(0, 1000 - (performance.now() - started)));
        }
    }
    function stop() {
        active = false;
        clearTimeout(timer);
        controller?.abort();
        if (view.stopChainRefresh === stop) delete view.stopChainRefresh;
    }
    view.stopChainRefresh = stop;
    refresh();
    return stop;
}
