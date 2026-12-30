<template>
  <div class="space-y-6">
    <PageHeader title="Research desk">
      Independent stock analysis — your watchlist, analyzed by the same AI trading team that evaluates congressional
      signals. Add any ticker and the agents will research it overnight.
    </PageHeader>

    <ErrorState v-if="error" :message="error" />
    <div v-else-if="!loaded" class="space-y-4" aria-busy="true">
      <div class="grid grid-cols-2 lg:grid-cols-4 gap-3"><Skeleton v-for="i in 4" :key="i" class="h-24 rounded-lg" /></div>
      <Skeleton class="h-60 rounded-lg" />
    </div>
    <template v-else>

      <div class="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatTile label="Watchlist stocks" :value="`${nWatchlist}`" sub="Analyzed on rotation" />
        <StatTile label="Watchlist analyses" :value="`${watchlistDecisions.length}`"
          :sub="watchlistDecisions.length ? `Latest: ${watchlistDecisions[0]?.ticker}` : 'None yet'" />
        <StatTile v-if="wlEdge" label="Watchlist edge"
          :value="signedPct(wlEdge.mean_pnl_pct)"
          :sub="`${wlEdge.n} closed · ${pct(wlEdge.win_rate, 0)} win rate`"
          :value-class="excessClass(wlEdge.mean_pnl_pct)" />
        <StatTile v-else label="Watchlist edge" value="—" sub="Need closed positions" />
        <StatTile v-if="congressEdge" label="Congress edge"
          :value="signedPct(congressEdge.mean_pnl_pct)"
          :sub="`${congressEdge.n} closed · ${pct(congressEdge.win_rate, 0)} win rate`"
          :value-class="excessClass(congressEdge.mean_pnl_pct)" />
        <StatTile v-else label="Congress edge" value="—" sub="Need closed positions" />
      </div>

      <!-- Watchlist decisions -->
      <section>
        <h2 class="text-lg font-semibold text-ink-gray-9">Watchlist analyses</h2>
        <p class="mt-1 text-sm text-ink-gray-5">Stocks from your watchlist analyzed by the AI trading team.</p>
        <div v-if="!watchlistDecisions.length" class="mt-4 rounded-lg border border-outline-gray-2 bg-surface-gray-1 p-6 text-center">
          <div class="text-ink-gray-5">No watchlist analyses yet.</div>
          <div class="mt-2 text-sm text-ink-gray-6">
            Add stocks with <code class="rounded bg-surface-gray-3 px-1.5 py-0.5 text-xs">python -m congress.watchlist add AAPL MSFT</code>
            or <code class="rounded bg-surface-gray-3 px-1.5 py-0.5 text-xs">python -m congress.watchlist scan</code> to discover momentum stocks.
          </div>
        </div>
        <ul v-else class="mt-3 space-y-3">
          <li v-for="d in watchlistDecisions" :key="d.id" class="rounded-lg border border-outline-gray-2 p-4">
            <div class="flex flex-wrap items-start gap-x-4 gap-y-2">
              <Badge :theme="ratingTheme(d.rating)" :variant="d.rating === 'BUY' ? 'solid' : 'subtle'"
                :label="d.rating" size="lg" />
              <div class="min-w-0">
                <div class="font-semibold text-ink-gray-9">{{ d.ticker }}
                  <span v-if="d.name" class="font-normal text-ink-gray-6">{{ d.name }}</span>
                  <span class="ml-2 text-base font-normal"><LivePrice :ticker="d.ticker" /></span>
                </div>
                <div class="text-sm text-ink-gray-5">
                  Analyzed {{ d.run_at }}
                  <span v-if="d.outcome" class="ml-2">
                    · <span :class="d.outcome.status === 'open' ? 'text-ink-blue-6' : d.outcome.pnl_pct > 0 ? 'text-ink-green-6' : 'text-ink-red-6'">
                      {{ d.outcome.status === 'open' ? 'Open' : d.outcome.pnl_pct > 0 ? 'Won' : 'Lost' }}
                      {{ d.outcome.pnl_pct != null ? `(${(d.outcome.pnl_pct * 100).toFixed(1)}%)` : '' }}
                    </span>
                  </span>
                </div>
              </div>
            </div>
            <!-- Expandable sections -->
            <details v-if="d.sections" class="mt-3">
              <summary class="cursor-pointer text-sm text-ink-blue-link hover:underline">Analysis details</summary>
              <div class="mt-2 space-y-2 text-sm text-ink-gray-7">
                <div v-if="d.sections.bull"><strong class="text-ink-green-6">Bull:</strong> {{ d.sections.bull }}</div>
                <div v-if="d.sections.bear"><strong class="text-ink-red-6">Bear:</strong> {{ d.sections.bear }}</div>
                <div v-if="d.sections.risk"><strong class="text-ink-amber-7">Risk:</strong> {{ d.sections.risk }}</div>
              </div>
            </details>
          </li>
        </ul>
      </section>

      <!-- Congress decisions for comparison -->
      <section v-if="congressDecisions.length">
        <h2 class="text-lg font-semibold text-ink-gray-9">Congress signal analyses</h2>
        <p class="mt-1 text-sm text-ink-gray-5">Recent congressional trade signals analyzed by the same agents.
          <router-link to="/agents" class="text-ink-blue-link hover:underline">See all →</router-link>
        </p>
        <ul class="mt-3 space-y-2">
          <li v-for="d in congressDecisions.slice(0, 5)" :key="d.id"
            class="rounded-lg border border-outline-gray-2 p-3 flex items-center gap-3">
            <Badge :theme="ratingTheme(d.rating)" :variant="d.rating === 'BUY' ? 'solid' : 'subtle'"
              :label="d.rating" size="sm" />
            <span class="font-semibold text-ink-gray-9 w-16 shrink-0">{{ d.ticker }}</span>
            <span class="text-sm text-ink-gray-6 truncate">{{ d.member }}</span>
            <span class="ml-auto text-sm whitespace-nowrap"><LivePrice :ticker="d.ticker" /></span>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Badge, Skeleton } from 'frappe-ui'
import PageHeader from '../components/PageHeader.vue'
import StatTile from '../components/StatTile.vue'
import ErrorState from '../components/ErrorState.vue'
import { getAgents } from '../lib/data'
import { excessClass, pct, signedPct } from '../lib/format'
import LivePrice from '../components/LivePrice.vue'

const ag = ref(null)
const error = ref('')
const loaded = ref(false)

onMounted(async () => {
  try {
    ag.value = await getAgents()
    loaded.value = true
  } catch (e) {
    error.value = e.message
    loaded.value = true
  }
})

const allDecisions = computed(() => ag.value?.decisions || [])
const watchlistDecisions = computed(() => allDecisions.value.filter((d) => d.source === 'watchlist'))
const congressDecisions = computed(() => allDecisions.value.filter((d) => d.source !== 'watchlist'))
const nWatchlist = computed(() => {
  const tickers = new Set(watchlistDecisions.value.map((d) => d.ticker))
  return tickers.size || '0'
})

// Edge stats per source
const wlEdge = computed(() => {
  const closed = (ag.value?.accounts?.agents?.closed || []).filter((c) => {
    const dec = allDecisions.value.find((d) => d.id === c.decision_id)
    return dec?.source === 'watchlist'
  })
  return closed.length >= 3 ? quickEdge(closed) : null
})
const congressEdge = computed(() => {
  const closed = (ag.value?.accounts?.agents?.closed || []).filter((c) => {
    const dec = allDecisions.value.find((d) => d.id === c.decision_id)
    return !dec || dec.source !== 'watchlist'
  })
  return closed.length >= 3 ? quickEdge(closed) : null
})

function quickEdge(closed) {
  const pnls = closed.map((c) => c.pnl_pct)
  const mean = pnls.reduce((a, b) => a + b, 0) / pnls.length
  const wins = pnls.filter((p) => p > 0).length
  return { n: pnls.length, mean_pnl_pct: mean, win_rate: wins / pnls.length }
}

const ratingTheme = (r) => ({ BUY: 'green', SELL: 'red', HOLD: 'gray', REVIEW: 'blue' })[r] || 'gray'
</script>
