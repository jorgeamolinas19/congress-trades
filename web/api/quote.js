// GET /api/quote?symbols=AAPL,BRK.B -> { AAPL: { price, change }, ... }
// Yahoo sends no CORS header, so the browser can't call it directly.
const SYMBOL = /^[A-Z0-9][A-Z0-9.\-/^=]{0,11}$/
const MAX = 60
const CHUNK = 20 // Yahoo's limit per spark request

export const toYahoo = (t) => t.replace(/[./]/g, '-')

export function parseSymbols(raw) {
  return [...new Set(String(raw || '').toUpperCase().split(',').map((s) => s.trim()).filter((s) => SYMBOL.test(s)))].slice(0, MAX)
}

export default async function handler(req, res) {
  const symbols = parseSymbols(req.query.symbols)
  if (!symbols.length) return res.status(400).json({ error: 'symbols is required' })
  const chunks = []
  for (let i = 0; i < symbols.length; i += CHUNK) chunks.push(symbols.slice(i, i + CHUNK))
  const out = {}
  const results = await Promise.allSettled(chunks.map(async (c) => {
    const q = c.map((s) => encodeURIComponent(toYahoo(s))).join(',')
    const r = await fetch(`https://query1.finance.yahoo.com/v8/finance/spark?symbols=${q}&range=1d&interval=1d`,
      { headers: { 'User-Agent': 'Mozilla/5.0' }, signal: AbortSignal.timeout(8000) })
    if (!r.ok) throw new Error(`upstream ${r.status}`)
    const j = await r.json()
    for (const s of c) {
      const y = j[toYahoo(s)]
      const price = y?.close?.at(-1)
      if (Number.isFinite(price)) out[s] = { price, change: y.chartPreviousClose ? price / y.chartPreviousClose - 1 : null }
    }
  }))
  if (results.every((r) => r.status === 'rejected')) return res.status(502).json({ error: 'quotes are unavailable' })
  res.setHeader('Cache-Control', 'public, s-maxage=60, stale-while-revalidate=60')
  return res.status(200).json(out)
}
