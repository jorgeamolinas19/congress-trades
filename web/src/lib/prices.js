import { reactive } from 'vue'

const cache = reactive({})
const inflight = {}

export function getPrice(ticker) {
  return cache[ticker] ?? null
}

export async function refreshPrice(ticker) {
  if (!ticker || inflight[ticker]) return
  inflight[ticker] = true
  try {
    const r = await fetch(`https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(ticker)}?range=1d&interval=1d`)
    if (!r.ok) throw new Error()
    const j = await r.json()
    const price = j.chart?.result?.[0]?.meta?.regularMarketPrice
    if (price) cache[ticker] = price
  } catch { /* Yahoo may block from browser — silent fail */ }
  inflight[ticker] = false
}

export function isRefreshing(ticker) {
  return !!inflight[ticker]
}
