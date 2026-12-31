// "Should I still buy this?" for a disclosed purchase, from the price move
// since filing, the filing's age, and the model's calibrated chance of beating SPY.
const AMBER = 'bg-surface-gray-2 text-ink-amber-7'
const RED = 'bg-surface-gray-2 text-ink-red-6'
const GREEN = 'bg-surface-gray-2 text-ink-green-6'

export function stillBuy({ rec, confidence, change, daysSinceFiling, size }) {
  if (!confidence || !['buy', 'watch'].includes(rec)) return null
  const p = Math.round(confidence * 100)
  if (change !== null && change > 0.15) {
    return { key: 'ran-up', text: `Up ${(change * 100).toFixed(1)}% since filing: much of the move may be over. If you buy, use a smaller position.`, cls: AMBER }
  }
  if (change !== null && change < -0.1) {
    return { key: 'fell', text: `Down ${(-change * 100).toFixed(1)}% since filing: check what changed before buying.`, cls: RED }
  }
  if (p <= 50) {
    return { key: 'no-edge', text: `No edge: similar trades beat SPY ${p}% of the time, no better than a coin flip. Skip it unless you have your own reason.`, cls: AMBER }
  }
  if (daysSinceFiling > 25) {
    return { key: 'stale', text: `Filed ${daysSinceFiling} days ago: about to leave the 30-day window this page tracks.`, cls: AMBER }
  }
  return { key: 'ok', text: `Still in range: similar trades beat SPY ${p}% of the time. Put in at most ${size || '—'}.`, cls: GREEN }
}
