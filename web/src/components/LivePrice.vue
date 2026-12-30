<template>
  <div v-if="price !== null" class="inline-flex items-center gap-1">
    <span class="num">{{ fmt(price) }}</span>
    <button class="text-ink-blue-link hover:text-ink-blue-6 p-0.5" title="Refresh price"
      @click.stop="doRefresh(ticker)" :disabled="isRefreshing(ticker)">
      <svg :class="['w-3 h-3', isRefreshing(ticker) && 'animate-spin']" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
      </svg>
    </button>
  </div>
  <span v-else class="text-ink-gray-5">—</span>
</template>

<script setup>
import { computed } from 'vue'
import { getPrice, refreshPrice as doRefresh, isRefreshing } from '../lib/prices'
import { usd } from '../lib/format'

const props = defineProps({
  ticker: { type: String, default: null },
  backendPrice: { type: Number, default: null },
})
const price = computed(() => {
  if (!props.ticker) return null
  return getPrice(props.ticker) ?? props.backendPrice ?? null
})
const fmt = (v) => v != null ? usd(v) : '—'
</script>
