import assert from 'node:assert/strict'
import test from 'node:test'
import handler, { parseSymbols, toYahoo } from '../api/quote.js'
import { stillBuy } from '../src/lib/verdict.js'

const base = { rec: 'watch', confidence: 0.56, change: 0.02, daysSinceFiling: 5, size: '$100' }

test('stillBuy covers every outcome', () => {
  assert.equal(stillBuy(base).key, 'ok')
  assert.equal(stillBuy({ ...base, change: 0.2 }).key, 'ran-up')
  assert.equal(stillBuy({ ...base, change: -0.15 }).key, 'fell')
  assert.equal(stillBuy({ ...base, daysSinceFiling: 28 }).key, 'stale')
  assert.equal(stillBuy({ ...base, confidence: 0.474 }).key, 'no-edge')
  assert.equal(stillBuy({ ...base, change: null }).key, 'ok')
  assert.equal(stillBuy({ ...base, rec: 'dont_buy' }), null)
})

test('quote symbols are validated, de-duplicated and capped', () => {
  assert.deepEqual(parseSymbols('aapl, BRK.B,AAPL,../etc,<x>'), ['AAPL', 'BRK.B'])
  assert.equal(parseSymbols(Array.from({ length: 200 }, (_, i) => `A${i}`).join(',')).length, 60)
  assert.equal(toYahoo('BRK.B'), 'BRK-B')
})

const call = async (symbols, fetchImpl) => {
  const real = globalThis.fetch
  globalThis.fetch = fetchImpl
  const out = { headers: {} }
  const res = { setHeader: (k, v) => { out.headers[k] = v }, status: (s) => { out.status = s; return res }, json: (b) => { out.body = b; return res } }
  try { await handler({ query: { symbols } }, res) } finally { globalThis.fetch = real }
  return out
}

test('quote handler maps Yahoo symbols back and reports outages', async () => {
  const ok = await call('BRK.B,ZZZZ', async () => ({ ok: true, json: async () => ({ 'BRK-B': { close: [110], chartPreviousClose: 100 } }) }))
  assert.equal(ok.status, 200)
  assert.equal(ok.body['BRK.B'].price, 110)
  assert.ok(Math.abs(ok.body['BRK.B'].change - 0.1) < 1e-9)
  assert.equal(ok.body.ZZZZ, undefined)
  assert.equal((await call('AAPL', async () => ({ ok: false, status: 429 }))).status, 502)
  assert.equal((await call('', async () => { throw new Error('unused') })).status, 400)
})
