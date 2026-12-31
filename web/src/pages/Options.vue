<template>
  <div class="space-y-6">
    <PageHeader title="Options desk">
      Option ideas from a daily screen of the S&amp;P 500, held up to {{ d?.rules.hold ?? 20 }} trading days. Every idea is
      paper-traded at real quotes, so you can see what works before using real money.
    </PageHeader>

    <ErrorState v-if="error" :message="error" />
    <div v-else-if="!d" class="space-y-4" aria-busy="true"><Skeleton class="h-24 rounded-lg" /><Skeleton class="h-60 rounded-lg" /></div>
    <template v-else>
      <Alert v-if="!nPassed" theme="amber" title="Nothing here has earned real money yet">
        <template #description>
          None of the {{ d.setups.length }} setups passed the historical test after costs (most lost money), so every idea is marked
          <strong>Paper only</strong>. An idea is marked <strong>Trade</strong> once its setup passes that test and is ahead over at least
          {{ d.rules.min_closed }} closed paper trades.
        </template>
      </Alert>

      <section v-if="d.trial" class="rounded-lg border border-outline-gray-2 p-4 space-y-3">
        <div class="flex flex-wrap items-center gap-2">
          <h2 class="text-lg font-semibold text-ink-gray-9">Live test: {{ date(d.trial.start) }} to {{ date(d.trial.end) }}</h2>
          <Badge :theme="VERDICT[d.trial.verdict][0]" :label="VERDICT[d.trial.verdict][1]" />
        </div>
        <p class="text-sm text-ink-gray-7">{{ STAGE[d.trial.stage] }} Agents review up to {{ d.trial.reviews_per_day }} ideas a day. The question is
          whether the ideas they agree with make money, beat the other ideas, and beat owning the shares.</p>
        <div class="grid grid-cols-2 lg:grid-cols-4 gap-3">
          <StatTile label="Agents agreed" v-bind="result(d.trial.agree, 'mean_pnl')" />
          <StatTile label="Same ideas in shares" v-bind="result(d.trial.agree, 'shares')" />
          <StatTile label="All other ideas" v-bind="result(d.trial.other, 'mean_pnl')" />
          <StatTile label="Every trade in the test" v-bind="result(d.trial.all, 'mean_pnl')" />
        </div>
        <p class="text-sm text-ink-gray-5">Ahead means the agreed ideas made money, beat the shares and beat the other ideas. Behind means they failed all three. At least
          {{ d.trial.min_trades }} agreed trades are needed to say either. One week of trades that move together can easily be luck, so
          this result alone does not turn an idea into a real-money trade.</p>
      </section>

      <section class="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <StatTile label="New ideas" :value="d.ideas.length" :sub="d.funnel.date ? `Screened ${date(d.funnel.date)}` : 'No screen yet'" />
        <StatTile label="Open paper trades" :value="d.open.length" :sub="openSub" />
        <StatTile label="Closed: average result" :value="d.record.n ? signedPct(d.record.mean_pnl) : '—'"
          :value-class="d.record.n ? excessClass(d.record.mean_pnl) : 'text-ink-gray-5'"
          :sub="d.record.n ? `${d.record.n} trades · ${pct(d.record.win_rate, 0)} won` : 'None closed yet'" />
        <StatTile label="Same exposure in shares" :value="d.record.n ? signedPct(d.record.shares) : '—'"
          sub="What shares would have made instead" />
      </section>

      <RiskSettings />
      <TabButtons v-model="tab" :options="tabs" />

      <template v-if="tab === 'ideas' || tab === 'open'">
        <p v-if="tab === 'ideas' && d.funnel.date" class="text-sm text-ink-gray-6">
          {{ num(d.funnel.stocks) }} stocks screened, {{ d.funnel.setups }} setups checked, {{ d.funnel.ideas }} ideas.
          <span v-if="skipped">Skipped: {{ skipped }}.</span>
        </p>
        <ul class="space-y-3">
          <li v-for="t in d[tab]" :key="t.id" class="rounded-lg border border-outline-gray-2 p-4">
            <div class="flex flex-wrap items-start gap-x-4 gap-y-2">
              <Badge size="lg" :theme="t.label === 'trade' ? 'green' : 'amber'" :variant="t.label === 'trade' ? 'solid' : 'subtle'"
                :label="t.label === 'trade' ? 'Trade' : 'Paper only'" :title="t.label_why" />
              <div class="min-w-0">
                <div class="font-semibold text-ink-gray-9">{{ t.ticker }} <span class="font-normal text-ink-gray-6">{{ t.name }}</span></div>
                <div class="text-ink-gray-8">{{ t.title }}</div>
                <div class="text-sm text-ink-gray-6">{{ t.setup_label }} · <LivePrice :ticker="t.ticker" :backend-price="t.spot" /></div>
              </div>
              <div class="ml-auto text-right">
                <template v-if="tab === 'open'">
                  <div class="text-sm text-ink-gray-5">Paper result so far</div>
                  <div class="text-xl font-semibold num" :class="excessClass(t.mark.pnl_pct)">{{ signedPct(t.mark.pnl_pct, 0) }}</div>
                  <div class="text-xs text-ink-gray-5">as of {{ date(t.mark.date) }}</div>
                </template>
                <template v-else>
                  <div class="text-sm text-ink-gray-5">Your risk settings allow</div>
                  <div class="text-xl font-semibold num text-ink-gray-9">{{ contracts(t).n }} contract{{ contracts(t).n === 1 ? '' : 's' }}</div>
                  <div class="text-xs text-ink-gray-5 num">{{ contracts(t).reason }}</div>
                </template>
              </div>
            </div>
            <dl class="mt-3 grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 text-sm">
              <div v-for="[k, v] in facts(t)" :key="k"><dt class="text-ink-gray-5">{{ k }}</dt><dd class="num text-ink-gray-9">{{ v }}</dd></div>
            </dl>
            <p class="mt-3 text-sm text-ink-gray-7">{{ t.why }} {{ volNote(t) }}</p>
            <p v-if="t.agent" class="mt-1 text-sm" :class="t.agent.agrees ? 'text-ink-green-6' : 'text-ink-amber-7'">
              Agents rated the stock {{ t.agent.rating }}, which {{ t.agent.agrees ? 'supports' : 'does not support' }} this idea.
              <router-link to="/agents" class="text-ink-blue-link hover:underline">Read why</router-link>
            </p>
          </li>
          <li v-if="!d[tab].length"><EmptyState :title="tab === 'ideas' ? 'No new ideas today' : 'No open paper trades'"
            :hint="tab === 'ideas' ? 'Ideas appear after the evening update on trading days.' : 'Ideas open at the next closing quotes.'" /></li>
        </ul>
      </template>

      <div v-else-if="tab === 'closed'">
        <div v-if="d.closed.length" class="overflow-x-auto rounded-lg border border-outline-gray-2">
          <table class="w-full text-base">
            <thead class="bg-surface-gray-1 text-sm text-ink-gray-6"><tr>
              <th class="px-3 py-2 text-left font-medium">Trade</th><th class="px-3 py-2 text-left font-medium">Held</th>
              <th class="px-3 py-2 text-right font-medium">Result</th><th class="px-3 py-2 text-right font-medium">In shares</th>
              <th class="px-3 py-2 text-left font-medium">Exit</th></tr></thead>
            <tbody>
              <tr v-for="t in d.closed" :key="t.id" class="border-t border-outline-gray-1">
                <td class="px-3 py-2"><span class="font-medium">{{ t.ticker }}</span><div class="text-sm text-ink-gray-5">{{ t.title }}</div></td>
                <td class="px-3 py-2 text-sm whitespace-nowrap">{{ date(t.entry.date) }} to {{ date(t.exit.date) }}</td>
                <td class="px-3 py-2 text-right num whitespace-nowrap" :class="excessClass(t.exit.pnl_pct)">{{ signedPct(t.exit.pnl_pct, 0) }} ({{ usd2(t.exit.pnl_usd) }})</td>
                <td class="px-3 py-2 text-right num">{{ signedPct(t.exit.shares_pct, 0) }}</td>
                <td class="px-3 py-2 text-sm">{{ EXIT[t.exit.reason] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <EmptyState v-else title="No closed paper trades yet" hint="Trades close on their target, their stop, or after about four weeks." />
      </div>

      <section v-else-if="tab === 'day'" class="space-y-4">
        <EmptyState v-if="!day" title="No day-trading results yet" hint="They appear after the next update." />
        <template v-else>
          <p class="text-sm text-ink-gray-7 max-w-3xl">Two fixed rules that buy and sell the same day, scored on real 5-minute prices after each close.
            They trade stocks and funds, not options, and use no AI. Paper only: a rule has to make money on average over at least
            {{ day.min_live_days }} live days, by more than luck explains (t ≥ {{ day.min_t }}), and in the replay too.</p>
          <div v-for="r in day.rules" :key="r.key" class="rounded-lg border border-outline-gray-2 p-4 space-y-3">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="text-lg font-semibold text-ink-gray-9">{{ r.name }}</h2>
              <Badge :theme="r.passed ? 'green' : 'amber'" :label="r.passed ? 'Passed' : 'Not proven'" />
            </div>
            <p class="text-sm text-ink-gray-7">{{ r.how }}</p>
            <div class="grid grid-cols-2 lg:grid-cols-4 gap-3">
              <StatTile :label="`Live since ${date(day.live_from)}`" v-bind="dayResult(r.live)" />
              <StatTile label="Replay of earlier days" v-bind="dayResult(r.replay)" />
              <StatTile label="Replay: trades won" :value="r.replay.trades ? pct(r.replay.win_rate, 0) : '—'" />
              <StatTile label="Replay: worst day" :value="r.replay.days ? signedPct(r.replay.worst_day) : '—'" />
            </div>
          </div>
          <p class="text-sm text-ink-gray-5">Totals are after estimated trading costs, with no borrowed money.</p>
        </template>
      </section>

      <section v-else class="space-y-6">
        <div class="overflow-x-auto rounded-lg border border-outline-gray-2">
          <table class="w-full text-base">
            <thead class="bg-surface-gray-1 text-sm text-ink-gray-6"><tr>
              <th class="px-3 py-2 text-left font-medium">Setup</th>
              <th class="px-3 py-2 text-right font-medium">Historical average</th>
              <th class="px-3 py-2 text-right font-medium" title="The same trade on every S&P 500 stock that week">Any stock, same week</th>
              <th class="px-3 py-2 text-right font-medium">Won</th>
              <th class="px-3 py-2 text-left font-medium">Test</th>
              <th class="px-3 py-2 text-right font-medium">Paper average</th></tr></thead>
            <tbody>
              <tr v-for="s in d.setups" :key="s.key" class="border-t border-outline-gray-1">
                <td class="px-3 py-2">{{ s.label }}<div class="text-sm text-ink-gray-5">{{ STRUCT[s.kind + s.structure] }}</div></td>
                <template v-if="s.backtest">
                  <td class="px-3 py-2 text-right num" :class="excessClass(s.backtest.mean_pnl)">{{ signedPct(s.backtest.mean_pnl) }}</td>
                  <td class="px-3 py-2 text-right num">{{ signedPct(s.backtest.baseline) }}</td>
                  <td class="px-3 py-2 text-right num">{{ pct(s.backtest.win_rate, 0) }}</td>
                  <td class="px-3 py-2"><Badge :theme="s.backtest.passed ? 'green' : 'gray'" :label="s.backtest.passed ? 'Passed' : 'Did not pass'" /></td>
                </template>
                <td v-else colspan="4" class="px-3 py-2 text-ink-gray-5">Not tested</td>
                <td class="px-3 py-2 text-right num">{{ s.paper.n ? `${signedPct(s.paper.mean_pnl)} (${s.paper.n})` : '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div>
          <h2 class="text-lg font-semibold text-ink-gray-9">Do the agents help?</h2>
          <div class="mt-2 grid sm:grid-cols-3 gap-3">
            <StatTile v-for="[k, l] in GROUPS" :key="k" :label="l" :value="d.by_agents[k].n ? signedPct(d.by_agents[k].mean_pnl) : '—'"
              :sub="`${d.by_agents[k].n} closed`" />
          </div>
        </div>
        <p v-if="d.backtest.assumptions" class="text-sm text-ink-gray-5 leading-relaxed max-w-3xl">
          Historical test: {{ date(d.backtest.from) }} to {{ date(d.backtest.to) }}, entering weekly. Results are the share of the price paid,
          after costs. Historical option prices aren't free, so they are modelled from each stock's own volatility
          ({{ d.backtest.assumptions.iv_markup }}× it, the typical level in live quotes); treat them as estimates. Companies that left the index are missing.
          To pass, a setup must make money before and after {{ date(d.backtest.split) }} and clearly beat the same trade on any stock (t ≥ {{ d.backtest.min_t }}).
        </p>
      </section>

      <p class="text-xs text-ink-gray-5 leading-relaxed">
        Paper trades fill a quarter of the bid-ask width worse than the midpoint, plus $0.65 per contract. They close at {{ signedPct(d.rules.take, 0) }},
        {{ signedPct(d.rules.stop, 0) }}, or the exit date, checked at closing quotes. You can lose the full amount you pay. Not investment advice.
      </p>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Alert, Badge, Skeleton, TabButtons } from 'frappe-ui'
import PageHeader from '../components/PageHeader.vue'
import StatTile from '../components/StatTile.vue'
import RiskSettings from '../components/RiskSettings.vue'
import LivePrice from '../components/LivePrice.vue'
import EmptyState from '../components/EmptyState.vue'
import ErrorState from '../components/ErrorState.vue'
import { getIntraday, getOptions } from '../lib/data'
import { sizeContracts } from '../lib/risk'
import { date, excessClass, num, pct, signedPct, usd2 } from '../lib/format'

const EXIT = { target: 'Hit target', stop: 'Hit stop', time: 'Time limit', expired: 'Expired' }
const STRUCT = { Calllong: 'Buy a call', Callspread: 'Call spread', Putlong: 'Buy a put', Putspread: 'Put spread' }
const GROUPS = [['agree', 'Agents agreed'], ['disagree', 'Agents did not agree'], ['unreviewed', 'Not reviewed']]
const VERDICT = { too_few: ['gray', 'Too few trades yet'], ahead: ['green', 'Ahead so far'], behind: ['red', 'Behind so far'], mixed: ['amber', 'Mixed so far'] }
const STAGE = {
  running: 'New trades are still being added. Open trades count at what they would sell for now, after costs.',
  following: 'No new trades are being added. The open ones are followed until they close.',
  final: 'Every trade in the test has closed.',
}
const result = (g, k) => ({
  value: g.n ? signedPct(g[k]) : '—', valueClass: g.n ? excessClass(g[k]) : 'text-ink-gray-5',
  sub: g.n ? `${g.n} trades over ${g.days} ${g.days === 1 ? 'day' : 'days'}, ${g.open} open` : 'No trades yet',
})

const dayResult = (r) => ({
  value: r.days ? signedPct(r.total) : '—', valueClass: r.days ? excessClass(r.total) : 'text-ink-gray-5',
  sub: r.days ? `${r.trades} trades over ${r.days} ${r.days === 1 ? 'day' : 'days'}` : 'No trades yet',
})

const d = ref(null)
const day = ref(null)
const error = ref('')
const tab = ref('ideas')
onMounted(async () => {
  getIntraday().then((x) => { day.value = x }).catch(() => {})
  try { d.value = await getOptions() } catch (e) { error.value = 'The options desk has no data yet. It appears after the next update.' }
})

const tabs = computed(() => [
  { label: `Ideas (${d.value.ideas.length})`, value: 'ideas' }, { label: `Open (${d.value.open.length})`, value: 'open' },
  { label: `Closed (${d.value.record.n})`, value: 'closed' }, { label: 'Track record', value: 'record' },
  { label: 'Day trading', value: 'day' },
])
const nPassed = computed(() => d.value.setups.filter((s) => s.backtest?.passed).length)
const skipped = computed(() => Object.entries(d.value.funnel.dropped || {}).map(([k, n]) => `${n} ${k}`).join(', '))
const openSub = computed(() => {
  const o = d.value.open
  return o.length ? `Average ${signedPct(o.reduce((s, t) => s + t.mark.pnl_pct, 0) / o.length)} so far` : 'None open'
})
const contracts = (t) => sizeContracts(t.max_loss_usd)
const facts = (t) => [
  [t.entry ? 'Paid per contract' : 'Cost per contract', usd2((t.entry?.cost ?? t.cost) * 100)],
  ['Most you can lose', usd2((t.entry?.cost ?? t.cost) * 100)],
  ['Most you can make', t.max_gain_usd === null ? 'No cap' : usd2(t.max_gain_usd)],
  ['Breaks even at', `${usd2(t.breakeven)} (${signedPct(t.breakeven_move)})`],
  ['Chance of profit at expiry', pct(t.profit_chance, 0)],
  ['Exit by', date(t.exit_due)],
]
const volNote = (t) => `Options are priced for ${pct(t.iv, 0)} volatility, ${t.iv_ratio.toFixed(2)}× how the stock has been moving`
  + `${t.iv_rank !== null && t.iv_rank !== undefined ? ` and higher than ${pct(t.iv_rank, 0)} of recent days` : ''}.`
  + (t.flow >= 0.5 ? ' Trading in these options is unusually heavy.' : '')
</script>
