import { reactive } from 'vue'

const quotes = reactive({})   // ticker -> { price, change }
const loading = reactive({})
const asked = new Set()
let queue = new Set()
const BATCH = 50

async function fetchBatch(tickers) {
  tickers.forEach((t) => { loading[t] = true })
  try {
    // Sorted, so the same table produces the same (edge-cached) URL.
    const r = await fetch(`/api/quote?symbols=${tickers.map(encodeURIComponent).sort().join(',')}`)
    if (r.ok) Object.assign(quotes, await r.json())
  } catch { /* offline or no API in local dev: the last daily close stays */ }
  tickers.forEach((t) => { loading[t] = false })
}

export const getPrice = (ticker) => quotes[ticker]?.price ?? null
export const getChange = (ticker) => quotes[ticker]?.change ?? null
export const isRefreshing = (ticker) => !!loading[ticker]
export const refreshPrice = (ticker) => (ticker && !loading[ticker] ? fetchBatch([ticker]) : undefined)

// Load a price once per visit. Calls made in the same tick share one request.
export function requestPrice(ticker) {
  if (!ticker || asked.has(ticker)) return
  asked.add(ticker)
  if (!queue.size) {
    setTimeout(() => {
      const all = [...queue]
      queue = new Set()
      for (let i = 0; i < all.length; i += BATCH) fetchBatch(all.slice(i, i + BATCH))
    })
  }
  queue.add(ticker)
}
