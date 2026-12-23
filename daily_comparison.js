const assets = ["ETH", "BTC", "XAUT"];
const strikeOffsets = { ETH: 20, BTC: 200, XAUT: 20 };
const weeklyStrikeOffsets = { ETH: 50, BTC: 500, XAUT: 20 };
const sides = [["C", "Calls"], ["P", "Puts"]];
const dayMs = 86400000;
const firstWeeklyExpiry = Date.UTC(2026, 11, 18);
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 });
const dateLabel = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", timeZone: "UTC" });
const indiaDate = new Intl.DateTimeFormat("en-CA", {
    year: "numeric", month: "2-digit", day: "2-digit", timeZone: "Asia/Kolkata",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

function positive(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function expiryWindow(now) {
    const parts = Object.fromEntries(indiaDate.formatToParts(now).map(({ type, value }) => [type, value]));
    const today = Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day));
    const minutes = Number(parts.hour) * 60 + Number(parts.minute);
    return Object.fromEntries(assets.map(asset => {
        const rollover = (asset === "XAUT" ? 21 : 17) * 60 + 31;
        return [asset, today + (minutes >= rollover ? dayMs : 0)];
    }));
}

function snapshot(tickers, firstDays) {
    const chains = Object.fromEntries(assets.map(asset => [asset, new Map()]));
    const futures = {};
    const spots = {};
    for (const ticker of tickers) {
        const futureAsset = assets.find(asset => ticker.symbol === asset + "USD");
        if (futureAsset) {
            futures[futureAsset] = positive(ticker.close);
            spots[futureAsset] = positive(ticker.spot_price) ?? spots[futureAsset];
            continue;
        }
        if (ticker.product_trading_status !== "operational") continue;
        const match = /^([CP])-(ETH|BTC|XAUT)-[^-]+-(\d{2})(\d{2})(\d{2})$/.exec(ticker.symbol);
        const strike = positive(ticker.strike_price);
        if (!match || strike === null) continue;
        const [, side, asset, day, month, year] = match;
        const expiry = Date.UTC(2000 + Number(year), Number(month) - 1, Number(day));
        if (expiry < firstDays[asset]) continue;
        spots[asset] ??= positive(ticker.spot_price);
        const chain = chains[asset];
        if (!chain.has(expiry)) chain.set(expiry, { C: new Map(), P: new Map() });
        chain.get(expiry)[side].set(strike, ticker.quotes ?? {});
    }
    return { chains, futures, spots, firstDays };
}

function element(tag, text) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
}

function updateText(node, text) {
    if (node.textContent !== text) node.textContent = text;
}

function makeTable(container, side) {
    container.append(element("strong", side));
    const viewport = element("div");
    viewport.className = "quote-table";
    viewport.tabIndex = 0;
    viewport.setAttribute("aria-label", side);
    const table = element("table");
    const head = table.createTHead().insertRow();
    head.append(element("th", "Strikes"), element("th", "Bid − ask"));
    viewport.append(table);
    const notice = element("p");
    container.append(viewport, notice);
    return { viewport, body: table.createTBody(), notice, rows: new Map() };
}

function renderTable(view, near, far, atm, expiry, asset, code, weekly) {
    const previous = view.rows;
    const next = new Map();
    let atmRow;
    if (near && far) {
        const strikes = [...near.keys()].sort((a, b) => a - b);
        for (const strike of strikes) {
            if (atm === null || (code === "C" ? strike < atm : strike > atm)) continue;
            const offset = (weekly ? weeklyStrikeOffsets : strikeOffsets)[asset];
            const targetStrike = strike + (code === "C" ? 1 : -1) * offset;
            const bid = positive(near.get(strike).best_bid);
            const ask = positive(far.get(targetStrike)?.best_ask);
            if (bid === null || ask === null) continue;
            const row = previous.get(strike) ?? element("tr");
            if (!row.cells.length) {
                const quoteCell = element("td");
                const calculation = element("span");
                const result = element("span");
                result.className = "spread-result";
                quoteCell.append(calculation, result);
                row.append(element("td", `${number.format(strike)}/${number.format(targetStrike)}`), quoteCell);
            }
            const difference = bid - ask;
            const [calculation, result] = row.cells[1].children;
            updateText(calculation, `${number.format(bid)} − ${number.format(ask)} = `);
            updateText(result, number.format(difference));
            result.dataset.sign = difference > 0 ? "positive" : difference < 0 ? "negative" : "zero";
            next.set(strike, row);
            if (strike === atm) {
                atmRow = row;
            }
        }
    }
    const previousKeys = [...previous.keys()];
    if (previous.size !== next.size || [...next.keys()].some((key, i) => key !== previousKeys[i])) {
        const scroll = view.viewport.scrollTop;
        view.body.replaceChildren(...next.values());
        view.viewport.scrollTop = scroll;
    }
    view.rows = next;
    view.viewport.hidden = next.size === 0;
    view.notice.hidden = next.size > 0;
    updateText(view.notice, !near || !far ? "Expiry unavailable." : atm === null ? "ATM unavailable." : "No strike pairs at the required distance with both quotes.");
    if (view.atmRow !== atmRow) {
        view.atmRow?.classList.remove("daily-atm");
        atmRow?.classList.add("daily-atm");
        view.atmRow = atmRow;
    }
    if (atmRow && view.centeredExpiry !== expiry) {
        const viewport = view.viewport;
        viewport.scrollTop += atmRow.getBoundingClientRect().top - viewport.getBoundingClientRect().top
            - (viewport.clientHeight - atmRow.offsetHeight) / 2;
        view.centeredExpiry = expiry;
    }
}

export default function ({ parentElement, data }) {
    const root = parentElement.querySelector(".daily-quotes");
    root.replaceChildren();
    const futures = element("p");
    futures.className = "futures-prices";
    const status = element("p");
    const grid = element("div");
    grid.className = "asset-grid";
    root.append(futures, element("p", "ATM and all OTM strikes. Earlier bid minus later ask. Daily offsets: ETH 20, BTC 200, XAUT 20. Weekly: ETH 50, BTC 500, XAUT 20. A negative result is a debit."), status, grid);
    const views = assets.map(asset => {
        const section = element("section");
        section.append(element("h4", asset));
        grid.append(section);
        let pairContainer = section;
        if (asset === "XAUT") {
            section.className = "xaut-comparison";
            pairContainer = element("div");
            pairContainer.className = "xaut-pair-grid";
            section.append(pairContainer);
        }
        return (asset === "XAUT" ? [0, 1] : [0, 1, 2]).map(() => {
            const heading = element("h5");
            const columns = element("div");
            columns.className = "side-grid";
            const pair = element("div");
            pair.append(heading, columns);
            pairContainer.append(pair);
            return {
                heading,
                columns,
                tables: sides.map(([, side]) => {
                    const container = element("div");
                    columns.append(container);
                    return makeTable(container, side);
                }),
            };
        });
    });
    grid.hidden = true;

    function render({ chains, futures: prices, spots, firstDays }) {
        updateText(futures, assets.map(asset =>
            prices[asset] == null ? `${asset} futures unavailable` : `${asset} futures $${number.format(prices[asset])}`
        ).join(" · "));
        grid.hidden = assets.every(asset => !chains[asset].size);
        updateText(status, grid.hidden ? "Delta has no upcoming option expiries for these assets." : "");
        if (grid.hidden) return;
        views.forEach((pairs, assetIndex) => {
            const asset = assets[assetIndex];
            const chain = chains[asset];
            const firstDay = chain.size ? Math.min(...chain.keys()) : null;
            pairs.forEach(({ heading, columns, tables }, index) => {
                columns.hidden = firstDay === null;
                if (firstDay === null) {
                    heading.hidden = index > 0;
                    updateText(heading, "No upcoming expiry");
                    return;
                }
                heading.hidden = false;
                let near = firstDay + dayMs * index;
                let far = near + dayMs;
                const weekly = index === (asset === "XAUT" ? 1 : 2);
                if (weekly && asset !== "XAUT") {
                    const weeklyStart = Math.max(firstWeeklyExpiry, firstDays[asset] + 3 * dayMs);
                    near = [...chain.keys()].sort((a, b) => a - b).find(day =>
                        day >= weeklyStart && new Date(day).getUTCDay() === 5 && chain.has(day + 7 * dayMs)
                    );
                    if (near === undefined) {
                        columns.hidden = true;
                        updateText(heading, "No consecutive weekly expiries available");
                        return;
                    }
                    far = near + 7 * dayMs;
                } else if (weekly) {
                    if (firstDay > firstDays[asset] + dayMs) {
                        columns.hidden = true;
                        updateText(heading, "Weekly comparison needs an active daily expiry");
                        return;
                    }
                    near = chain.has(firstDay + dayMs) ? firstDay + dayMs : firstDay;
                    const daysToFriday = (5 - new Date(near).getUTCDay() + 7) % 7 || 7;
                    far = near + dayMs * daysToFriday;
                }
                const dates = `${dateLabel.format(near)} / ${dateLabel.format(far)}`;
                updateText(heading, weekly ? `Weekly · ${dates}` : dates);
                const nearChain = chain.get(near);
                const strikes = [...new Set([...(nearChain?.C.keys() ?? []), ...(nearChain?.P.keys() ?? [])])].sort((a, b) => a - b);
                const spot = spots[asset];
                const atm = spot == null || !strikes.length ? null : strikes.reduce((closest, strike) =>
                    Math.abs(strike - spot) < Math.abs(closest - spot) ? strike : closest
                );
                tables.forEach((table, sideIndex) => {
                    const code = sides[sideIndex][0];
                    renderTable(table, nearChain?.[code], chain.get(far)?.[code], atm, near, asset, code, weekly);
                });
            });
        });
    }

    const url = new URL("/v2/tickers", data.api);
    url.searchParams.set("contract_types", "call_options,put_options,perpetual_futures");
    url.searchParams.set("underlying_asset_symbols", assets.join(","));
    let quoteSource = "/_calculator/comparison-quotes";
    let active = true;
    let timer;
    let controller;
    let lastSuccess = performance.now();
    let lastTickers;
    let windowStart;
    async function refresh() {
        const started = performance.now();
        const firstDays = expiryWindow(new Date());
        if (lastTickers && assets.some(asset => firstDays[asset] !== windowStart[asset])) {
            render(snapshot(lastTickers, firstDays));
            windowStart = firstDays;
        }
        controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const options = { signal: controller.signal, cache: "no-store" };
            let response = await fetch(quoteSource, options);
            if (quoteSource !== url && (response.status === 404 ||
                (response.ok && !response.headers.get("content-type")?.includes("application/json")))) {
                quoteSource = url;
                response = await fetch(quoteSource, options);
            }
            const payload = await response.json();
            if (!response.ok || !payload.success || !Array.isArray(payload.result)) throw new Error("Delta quotes unavailable");
            if (active) {
                lastTickers = payload.result;
                windowStart = expiryWindow(new Date());
                render(snapshot(lastTickers, windowStart));
                lastSuccess = performance.now();
            }
        } catch {
            if (active && performance.now() - lastSuccess >= 5000) {
                updateText(status, grid.hidden ? "Delta quotes unavailable." : "Showing last available Delta quotes.");
            }
        } finally {
            clearTimeout(timeout);
            if (active) timer = setTimeout(refresh, Math.max(0, 1000 - (performance.now() - started)));
        }
    }
    refresh();
    return () => {
        active = false;
        clearTimeout(timer);
        controller?.abort();
    };
}
