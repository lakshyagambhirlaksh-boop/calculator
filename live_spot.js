const feedsKey = Symbol.for("calculator.liveSpotFeeds");
const format = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 8 });

function subscribe(api, asset, render) {
    const feeds = window[feedsKey] ??= new Map();
    const url = new URL("/v2/tickers/" + encodeURIComponent(asset + "USD"), api);
    const key = url.href;
    let feed = feeds.get(key);
    if (!feed) {
        feed = { listeners: new Set(), price: null, stale: false, lastSuccess: performance.now() };
        feeds.set(key, feed);
        const current = feed;
        async function poll() {
            const started = performance.now();
            const abort = new AbortController();
            current.abort = abort;
            const timeout = setTimeout(() => abort.abort(), 4000);
            try {
                const response = await fetch(url, { signal: abort.signal, cache: "no-store" });
                const payload = await response.json();
                const price = Number(payload.result?.spot_price);
                if (!response.ok || !payload.success || !Number.isFinite(price) || price <= 0) {
                    throw new Error("Delta spot unavailable");
                }
                current.price = price;
                current.stale = false;
                current.lastSuccess = performance.now();
            } catch {
                current.stale = performance.now() - current.lastSuccess >= 5000;
            } finally {
                clearTimeout(timeout);
                if (feeds.get(key) === current) {
                    for (const listener of current.listeners) listener(current.price, current.stale);
                    current.timer = setTimeout(poll, Math.max(0, 1000 - (performance.now() - started)));
                }
            }
        }
        poll();
    }
    feed.listeners.add(render);
    render(feed.price, feed.stale);
    return () => {
        feed.listeners.delete(render);
        if (!feed.listeners.size && feeds.get(key) === feed) {
            feeds.delete(key);
            clearTimeout(feed.timer);
            feed.abort?.abort();
        }
    };
}

export default function ({ parentElement, data }) {
    const view = parentElement.querySelector(".spot-quote");
    view.stopSpotRefresh?.();
    view.classList.toggle("compact", data.compact);
    const label = view.querySelector(".spot-label");
    const value = view.querySelector(".spot-value");
    const note = view.querySelector(".spot-note");
    label.textContent = data.asset + " spot";
    const stop = subscribe(data.api, data.asset, (live, stale) => {
        const price = live ?? data.initial;
        const formatted = price == null ? "—" : format.format(price);
        if (value.textContent !== formatted) value.textContent = formatted;
        const text = [stale ? "Last available quote" : "",
                      data.atm == null ? "" : "Chain ATM " + format.format(data.atm)].filter(Boolean).join(" · ");
        if (note.textContent !== text) note.textContent = text;
    });
    view.stopSpotRefresh = stop;
    return () => {
        stop();
        if (view.stopSpotRefresh === stop) delete view.stopSpotRefresh;
    };
}
