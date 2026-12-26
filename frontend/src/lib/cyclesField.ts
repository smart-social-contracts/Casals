// Cycle amounts in a form field, in TC (1 TC = 10^12 cycles): written and read with a dot and digits only, never
// through the browser's locale, so what a field shows is read back as the same whole number of cycles in every
// language. Pure: unit-tested with node:test.

const TC = 10n ** 12n;

/** Whole cycles as TC text: `1500000000000` → `1.5`, `0` → `0`; '' for none. */
export function tcText(cycles: number | bigint | null | undefined): string {
  if (cycles === null || cycles === undefined) return '';
  const n = BigInt(cycles);
  const sign = n < 0n ? '-' : '';
  const a = n < 0n ? -n : n;
  const frac = (a % TC).toString().padStart(12, '0').replace(/0+$/, '');
  return `${sign}${a / TC}${frac ? `.${frac}` : ''}`;
}

/**
 * TC text as whole cycles: digits, at most one dot and 12 decimals, an optional "TC". Empty is 0. Null for anything
 * else (a comma, a group separator, a sign, more decimals than a cycle has), so a form never sends a guess.
 */
export function cyclesFromTc(text: string): number | null {
  const t = text.trim().replace(/\s*tc$/i, '');
  if (!t) return 0;
  const m = /^(\d+)(?:\.(\d{1,12}))?$/.exec(t);
  if (!m) return null;
  const cycles = BigInt(m[1]) * TC + BigInt((m[2] ?? '').padEnd(12, '0'));
  return cycles <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(cycles) : null;
}
