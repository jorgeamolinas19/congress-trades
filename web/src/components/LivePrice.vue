<template>
  <span v-if="price !== null" class="inline-flex items-center gap-1">
    <span class="num">{{ usd2(price) }}</span>
    <span v-if="change !== null" class="num text-xs" :class="excessClass(change)" title="Change today">{{ signedPct(change) }}</span>
    <button class="text-ink-blue-link p-0.5" :title="`Refresh ${ticker}`" :aria-label="`Refresh ${ticker} price`"
      :disabled="isRefreshing(ticker)" @click.stop="refreshPrice(ticker)">
      <svg :class="['w-3 h-3', isRefreshing(ticker) && 'animate-spin']" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
      </svg>
    </button>
  </span>
  <span v-else class="text-ink-gray-5">{{ isRefreshing(ticker) ? '…' : '—' }}</span>
</template>

<script setup>
import { computed, watch } from 'vue'
import { getChange, getPrice, isRefreshing, refreshPrice, requestPrice } from '../lib/prices'
import { excessClass, signedPct, usd2 } from '../lib/format'

const props = defineProps({
  ticker: { type: String, default: null },
  backendPrice: { type: Number, default: null },   // last daily close, shown until the live quote arrives
})
watch(() => props.ticker, requestPrice, { immediate: true })
const price = computed(() => getPrice(props.ticker) ?? props.backendPrice)
const change = computed(() => getChange(props.ticker))
</script>
