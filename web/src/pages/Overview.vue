<template>
  <ErrorState v-if="error" :message="error" />
  <div v-else-if="!loaded" class="space-y-6" aria-busy="true">
    <div class="grid grid-cols-2 lg:grid-cols-4 gap-3"><Skeleton v-for="i in 4" :key="i" class="h-24 rounded-lg" /></div>
    <Skeleton class="h-80 rounded-lg" />
    <div class="grid lg:grid-cols-2 gap-6"><Skeleton class="h-64 rounded-lg" /><Skeleton class="h-64 rounded-lg" /></div>
  </div>
  <div v-else class="space-y-8">

    <!-- Portfolio overview tiles -->
    <section>
      <h1 class="text-2xl font-semibold text-ink-gray-9 tracking-tight">Dashboard</h1>
      <p class="mt-1 text-sm text-ink-gray-5">
        Updated {{ s?.data_through ? date(s.data_through) : '—' }} · updates mornings and after the close
      </p>
      <div class="mt-4 grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatTile v-if="ag" label="Agent desk" :value="ag.accounts?.agents?.value ? usd(ag.accounts.agents.value) : '—'"
          :sub="ag.accounts?.agents ? `${signedPct(ag.accounts.agents.return)} · ${ag.accounts.agents.n_closed} closed` : 'No data yet'"
          :value-class="ag.accounts?.agents ? excessClass(ag.accounts.agents.return) : 'text-ink-gray-5'" />
        <StatTile v-else label="Agent desk" value="—" sub="Loading..." />

        <StatTile v-if="ag" label="Stat picks" :value="ag.accounts?.stats?.value ? usd(ag.accounts.stats.value) : '—'"
          :sub="ag.accounts?.stats ? `${signedPct(ag.accounts.stats.return)} · ${ag.accounts.stats.n_closed} closed` : '—'"
          :value-class="ag.accounts?.stats ? excessClass(ag.accounts.stats.return) : 'text-ink-gray-5'" />
        <StatTile v-else label="Stat picks" value="—" sub="Loading..." />

        <StatTile v-if="ag" label="SPY benchmark" :value="ag.accounts?.spy?.value ? usd(ag.accounts.spy.value) : '—'"
          :sub="ag.accounts?.spy ? signedPct(ag.accounts.spy.return) : '—'" />
        <StatTile v-else label="SPY benchmark" value="—" />

        <StatTile label="Active signals"
          :value="`${nBuys + nWatches}`"
          :sub="`${nBuys} buy · ${nWatches} watch`"
          value-class="text-ink-green-6" />
      </div>
    </section>

    <!-- Equity chart -->
    <section v-if="chart.dates.length > 1" class="rounded-lg border border-outline-gray-2 p-4">
      <GrowthChart title="Paper portfolios: $1,000 each" unit="usd" :y-min="chart.yMin"
        :subtitle="`Trades fill at next close with slippage. Prices through ${ag ? date(ag.data_date) : '—'}.`"
        :dates="chart.dates" :series="chart.series" />
    </section>

    <!-- Options desk -->
    <section v-if="opt" class="rounded-lg border border-outline-gray-2 p-4">
      <div class="flex items-center justify-between">
        <h2 class="text-lg font-semibold text-ink-gray-9">Options desk</h2>
        <router-link to="/options" class="text-sm text-ink-blue-link hover:underline">All ideas →</router-link>
      </div>
      <p class="mt-1 text-sm text-ink-gray-6">
        {{ opt.ideas.length }} new ideas, {{ opt.ideas.filter((t) => t.label === 'trade').length }} cleared for real money ·
        {{ opt.open.length }} paper trades open ·
        {{ opt.record.n ? `${signedPct(opt.record.mean_pnl)} average over ${opt.record.n} closed` : 'none closed yet' }}
      </p>
      <ul v-if="opt.ideas.length" class="mt-3 divide-y divide-outline-gray-1">
        <li v-for="t in opt.ideas.slice(0, 4)" :key="t.id" class="py-2 flex items-center gap-3 text-sm">
          <Badge size="sm" :theme="t.label === 'trade' ? 'green' : 'amber'" :label="t.label === 'trade' ? 'Trade' : 'Paper only'" />
          <span class="font-semibold text-ink-gray-9 w-14 shrink-0">{{ t.ticker }}</span>
          <span class="text-ink-gray-6 truncate">{{ t.title }}</span>
          <span class="ml-auto num text-ink-gray-8 whitespace-nowrap">{{ usd(t.max_loss_usd) }}</span>
        </li>
      </ul>
    </section>

    <!-- Two-column: Actionable signals + Recent agent decisions -->
    <div class="grid lg:grid-cols-2 gap-6">

      <!-- Today's signals -->
      <section class="rounded-lg border border-outline-gray-2 p-4">
        <div class="flex items-center justify-between">
          <h2 class="text-lg font-semibold text-ink-gray-9">Actionable signals</h2>
          <router-link to="/picks" class="text-sm text-ink-blue-link hover:underline">All picks →</router-link>
        </div>
        <div v-if="!recs" class="mt-4 text-sm text-ink-gray-5">Loading picks...</div>
        <div v-else-if="!buys.length && !watches.length" class="mt-4 text-sm text-ink-gray-5">No actionable signals right now.</div>
        <ul v-else class="mt-3 divide-y divide-outline-gray-1">
          <li v-for="r in [...buys, ...watches].slice(0, 10)" :key="r.ticker + r.member + r.tx_date"
            class="py-2.5 flex items-center gap-3">
            <Badge :theme="r.rec === 'buy' ? 'green' : 'blue'" :variant="r.rec === 'buy' ? 'solid' : 'subtle'"
              :label="r.rec === 'buy' ? 'BUY' : 'WATCH'" size="sm" />
            <span class="font-semibold text-ink-gray-9 w-16 shrink-0">{{ r.ticker }}</span>
            <span class="text-sm text-ink-gray-6 truncate">{{ r.member }}</span>
            <span class="ml-auto text-sm whitespace-nowrap"><LivePrice :ticker="r.ticker" :backend-price="r.current_price" /></span>
          </li>
        </ul>
        <div v-if="buys.length + watches.length > 10" class="mt-2 text-sm text-ink-gray-5">
          + {{ buys.length + watches.length - 10 }} more signals
        </div>
      </section>

      <!-- Recent agent decisions -->
      <section class="rounded-lg border border-outline-gray-2 p-4">
        <div class="flex items-center justify-between">
          <h2 class="text-lg font-semibold text-ink-gray-9">Agent decisions</h2>
          <router-link to="/agents" class="text-sm text-ink-blue-link hover:underline">Full desk →</router-link>
        </div>
        <div v-if="!ag" class="mt-4 text-sm text-ink-gray-5">Loading...</div>
        <div v-else-if="!decisions.length" class="mt-4 text-sm text-ink-gray-5">No decisions yet.</div>
        <ul v-else class="mt-3 divide-y divide-outline-gray-1">
          <li v-for="d in decisions.slice(0, 8)" :key="d.id" class="py-2.5 flex items-center gap-3">
            <Badge :theme="ratingTheme(d.rating)" :variant="d.rating === 'Buy' ? 'solid' : 'subtle'"
              :label="d.error ? 'Stopped' : d.rating" size="sm" />
            <span class="font-semibold text-ink-gray-9 w-16 shrink-0">{{ d.ticker }}</span>
            <span class="text-sm text-ink-gray-6 truncate">{{ sourceLabel(d) }}</span>
            <span class="ml-auto text-sm text-ink-gray-5 whitespace-nowrap">{{ d.age_days === 0 ? 'today' : `${d.age_days}d ago` }}</span>
          </li>
        </ul>
      </section>
    </div>

    <!-- Budget + Edge tracker row -->
    <div v-if="ag" class="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
      <StatTile v-if="ag.budget" :label="`LLM budget (${ag.budget.period ?? 'this month'})`"
        :value="`${usd(ag.budget.spent)} / ${usd(ag.budget.cap)}`"
        :sub="`${ag.budget.runs} analyses · ~${usd(ag.budget.est_run)} each`" />
      <StatTile v-if="edge" label="Edge tracker"
        :value="signedPct(edge.mean_pnl_pct)"
        :sub="`${edge.n} closed · ${pct(edge.win_rate, 0)} win rate · t=${edge.t_stat?.toFixed(2) || '—'}`"
        :value-class="excessClass(edge.mean_pnl_pct)" />
      <StatTile v-if="ag.lessons != null" label="Lessons learned"
        :value="`${ag.lessons}`"
        sub="Outcome-based feedback for agents" />
    </div>

    <!-- Congress quick stats -->
    <section v-if="s">
      <div class="flex items-center justify-between">
        <h2 class="text-lg font-semibold text-ink-gray-9">Congressional trading</h2>
        <router-link to="/members" class="text-sm text-ink-blue-link hover:underline">All members →</router-link>
      </div>
      <div class="mt-3 grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatTile label="Copy return" :value="`${pct(filing.ann_return)} / yr`"
          :sub="`Alpha ${signedPct(filingReg.alpha_ann)} (t=${tstat(filingReg.alpha_t)})`" />
        <StatTile label="S&P 500" :value="`${pct(spy.ann_return)} / yr`" sub="Same period benchmark" />
        <StatTile label="Members tracked" :value="num(s.study.sample.n_members)" :sub="`${num(s.study.sample.n_trades)} stock trades since 2014`" />
        <StatTile label="Median delay" :value="`${s.study.sample.median_delay_days}d`"
          :sub="`${pct(s.study.sample.pct_filed_late_over_45d, 0)} filed late`" />
      </div>
    </section>

    <!-- Most-bought + latest disclosures -->
    <div class="grid lg:grid-cols-2 gap-6">
      <section v-if="s">
        <h3 class="text-base font-semibold text-ink-gray-8">Most bought (12 months)</h3>
        <table class="mt-2 w-full text-sm">
          <thead><tr class="text-left text-xs text-ink-gray-5 border-b border-outline-gray-2">
            <th class="py-1.5 font-normal">Ticker</th><th class="py-1.5 font-normal">Company</th>
            <th class="py-1.5 font-normal text-right">Price</th>
            <th class="py-1.5 font-normal text-right">Members</th></tr></thead>
          <tbody>
            <tr v-for="t in s.most_bought.slice(0, 8)" :key="t.ticker" class="border-b border-outline-gray-1">
              <td class="py-1.5 font-medium">{{ t.ticker }}</td>
              <td class="py-1.5 text-ink-gray-6 truncate max-w-[12rem]">{{ t.name }}</td>
              <td class="py-1.5 text-right"><LivePrice :ticker="t.ticker" /></td>
              <td class="py-1.5 text-right num">{{ t.members }}</td>
            </tr>
          </tbody>
        </table>
      </section>
      <section v-if="s">
        <h3 class="text-base font-semibold text-ink-gray-8">Latest disclosures</h3>
        <ul class="mt-2 divide-y divide-outline-gray-1">
          <li v-for="(t, i) in (s.recent || []).slice(0, 8)" :key="i" class="py-1.5 flex items-center gap-2 text-sm">
            <span :class="t.side === 'buy' ? 'text-ink-green-6' : 'text-ink-red-6'" class="text-xs font-mono">{{ t.side === 'buy' ? '▲' : '▼' }}</span>
            <span class="font-medium w-12 shrink-0">{{ t.ticker }}</span>
            <router-link :to="`/members/${t.member_id}`" class="truncate text-ink-gray-6 hover:underline">{{ t.member }}</router-link>
            <span class="ml-auto text-xs whitespace-nowrap"><LivePrice :ticker="t.symbol || t.ticker" /></span>
          </li>
        </ul>
        <div class="mt-2"><router-link to="/trades" class="text-sm text-ink-blue-link hover:underline">All trades →</router-link></div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Badge, Skeleton } from 'frappe-ui'
import StatTile from '../components/StatTile.vue'
import GrowthChart from '../components/GrowthChart.vue'
import ErrorState from '../components/ErrorState.vue'
import { getAgents, getOptions, getRecs, getSummary } from '../lib/data'
import { date, excessClass, num, pct, ratingTheme, signedPct, sourceLabel, tstat, usd } from '../lib/format'
import LivePrice from '../components/LivePrice.vue'

const s = ref(null)
const recs = ref(null)
const ag = ref(null)
const opt = ref(null)
const error = ref('')
const loaded = ref(false)

onMounted(async () => {
  try {
    const results = await Promise.allSettled([getSummary(), getRecs(), getAgents(), getOptions()])
    if (results[0].status === 'fulfilled') s.value = results[0].value
    if (results[1].status === 'fulfilled') recs.value = results[1].value
    if (results[2].status === 'fulfilled') ag.value = results[2].value
    if (results[3].status === 'fulfilled') opt.value = results[3].value
    if (!s.value && !recs.value && !ag.value) throw new Error('Could not load any data')
    loaded.value = true
  } catch (e) { error.value = e.message }
})

// Picks
const buys = computed(() => (recs.value?.rows || []).filter((r) => r.rec === 'buy'))
const watches = computed(() => (recs.value?.rows || []).filter((r) => r.rec === 'watch'))
const nBuys = computed(() => buys.value.length)
const nWatches = computed(() => watches.value.length)

// Agent decisions
const decisions = computed(() => (ag.value?.decisions || []).slice(0, 8))
const edge = computed(() => ag.value?.accounts?.agents?.edge)


// Chart
const chart = computed(() => {
  if (!ag.value?.series) return { dates: [], series: [], yMin: 900 }
  const ser = ag.value.series
  const dates = ser.map((r) => r.date)
  const agentVals = ser.map((r) => r.agents)
  const statsVals = ser.map((r) => r.stats)
  const spyVals = ser.map((r) => r.spy)
  const all = [...agentVals, ...statsVals, ...spyVals].filter((v) => v != null)
  const yMin = all.length ? Math.floor(Math.min(...all) / 50) * 50 : 900
  const series = []
  if (agentVals.some((v) => v != null)) series.push({ label: 'Agent desk', color: 'agents', values: agentVals })
  if (statsVals.some((v) => v != null)) series.push({ label: 'Stat picks', color: 'stats', values: statsVals })
  series.push({ label: 'SPY', color: 'spy', values: spyVals })
  return { dates, series, yMin }
})

// Congress summary
const filing = computed(() => s.value?.study?.summary?.filing_date || {})
const spy = computed(() => s.value?.study?.summary?.spy || {})
const reg = (p) => (s.value?.study?.regressions || []).find((r) => r.portfolio === p) || {}
const filingReg = computed(() => reg('filing_date'))
</script>
