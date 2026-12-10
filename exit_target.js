function cdf(value) {
    const z = Math.abs(value) / Math.sqrt(2);
    const t = 1 / (1 + 0.3275911 * z);
    const polynomial = (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t
        - 0.284496736) * t + 0.254829592) * t;
    return (1 + Math.sign(value) * (1 - polynomial * Math.exp(-z * z))) / 2;
}

function optionPrice(spot, strike, years, iv, call) {
    const deviation = iv * Math.sqrt(years);
    const d1 = Math.log(spot / strike) / deviation + deviation / 2;
    const d2 = d1 - deviation;
    return Math.max(0, call ? spot * cdf(d1) - strike * cdf(d2) : strike * cdf(-d2) - spot * cdf(-d1));
}

function positive(value) {
    const number = Number(value);
    return Number.isFinite(number) && number > 0 ? number : null;
}

export default function ({ parentElement, data }) {
    const [date, time, price] = parentElement.querySelectorAll("input");
    const status = parentElement.querySelector("[role=status]");
    parentElement.querySelector("label span").textContent = `Target ${data.asset} price`;
    if (!date.value) [date.value, time.value] = data.defaultTarget.split("T");
    if (!price.value) price.value = data.price.toFixed(2);
    const nearClose = Date.parse(data.nearClose);
    const farClose = Date.parse(data.farClose);
    const year = 365 * 86400000;
    const format = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    let tickers = new Map();
    let active = true;
    let timer;
    let controller;

    function render() {
        const target = Date.parse(`${date.value}T${time.value}:00+05:30`);
        const spot = positive(price.value);
        let message;
        if (!spot || !(Date.now() < target && target < nearClose)) {
            message = `Enter a positive target price and a future exit before ${data.nearClose.slice(0, 16).replace("T", " ")} IST.`;
        } else {
            const values = data.pairs.map(([call, strike, quantity, debit], index) => {
                const prefix = `${call ? "C" : "P"}-${data.asset}-${strike}`;
                const near = tickers.get(`${prefix}-${data.nearCode}`);
                const far = tickers.get(`${prefix}-${data.farCode}`);
                const nearIv = positive(near?.quotes?.ask_iv) ?? data.ivs[index][0];
                const farIv = positive(far?.quotes?.bid_iv) ?? data.ivs[index][1];
                if (!nearIv || !farIv) return null;
                const entryBid = positive(near?.quotes?.best_bid);
                const entryAsk = positive(far?.quotes?.best_ask);
                const entryDebit = data.section === "strategy" && entryBid && entryAsk
                    ? (entryAsk - entryBid) * quantity : debit;
                return (optionPrice(spot, strike, (farClose - target) / year, farIv, call)
                    - optionPrice(spot, strike, (nearClose - target) / year, nearIv, call)) * quantity - entryDebit;
            });
            message = values.includes(null) ? "Waiting for Delta implied volatility for both legs."
                : `Estimated P&L at target before fees: ${format.format(values.reduce((sum, value) => sum + value, 0))}`;
        }
        if (status.textContent !== message) status.textContent = message;
    }

    const url = new URL("/v2/tickers", data.api);
    url.searchParams.set("contract_types", "call_options,put_options");
    url.searchParams.set("underlying_asset_symbols", data.asset);
    async function refresh() {
        const started = performance.now();
        controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(data.endpoint ?? url, { signal: controller.signal, cache: "no-store" });
            if (!response.ok) return;
            const payload = await response.json();
            if (active && payload.success && Array.isArray(payload.result)) {
                tickers = new Map(payload.result.map(ticker => [ticker.symbol, ticker]));
                render();
            }
        } catch {
            // Keep the latest usable values during a temporary feed failure.
        } finally {
            clearTimeout(timeout);
            if (active) timer = setTimeout(refresh, Math.max(0, 1000 - (performance.now() - started)));
        }
    }

    for (const input of [date, time, price]) input.addEventListener("input", render);
    render();
    refresh();
    return () => {
        active = false;
        clearTimeout(timer);
        controller.abort();
        for (const input of [date, time, price]) input.removeEventListener("input", render);
    };
}
