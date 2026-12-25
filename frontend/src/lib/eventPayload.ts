/**
 * An audit event's arguments as the conductor keeps them. When an op's arguments pass 2000 bytes, a value that does not
 * fit whole is kept as `{cut: "<its first 160 bytes of JSON>", bytes: <full size>}`, and how many arguments were left
 * out entirely as `"(dropped)": N`. Events written before kept only the argument names, as `{keys: [...]}`. The page
 * shows such values as shortened, with their full size, never as if they were the value.
 * Pure: node:test imports it directly.
 */

export const DROPPED_KEY = '(dropped)';

export interface CutValue {
  cut: string;
  bytes: number;
}

export function isCutValue(v: unknown): v is CutValue {
  return !!v && typeof v === 'object' && !Array.isArray(v) && typeof (v as CutValue).cut === 'string'
    && typeof (v as CutValue).bytes === 'number' && Object.keys(v as object).length === 2;
}

/** A payload value as one line of text: a shortened value as its kept start, marked, with its full size. */
export function payloadValueText(v: unknown): string {
  if (isCutValue(v)) return `${v.cut}… (shortened; ${v.bytes.toLocaleString('en-US')} bytes in full)`;
  if (v === null || v === undefined) return '';
  if (typeof v === 'object') {
    try {
      return JSON.stringify(v);
    } catch {
      return String(v);
    }
  }
  return String(v);
}

/** The argument names of a payload, without the bookkeeping keys the conductor adds. */
export function payloadKeys(p: Record<string, unknown>): string[] {
  return Object.keys(p).filter((k) => k !== DROPPED_KEY);
}

/**
 * One sentence saying what the event does not keep whole, or null when it keeps everything: the shortened arguments
 * with their full sizes, how many were left out, or (older events) that only the names were kept.
 */
export function payloadShortening(p: Record<string, unknown> | null | undefined): string | null {
  if (!p) return null;
  const parts: string[] = [];
  if (Array.isArray(p.keys) && Object.keys(p).length === 1) {
    return `Only the argument names were kept: ${p.keys.map(String).join(', ') || '(none)'}.`;
  }
  const cut = Object.entries(p).filter(([, v]) => isCutValue(v)) as Array<[string, CutValue]>;
  if (cut.length) {
    parts.push(`Shortened: ${cut.map(([k, v]) => `${k} (${v.bytes.toLocaleString('en-US')} bytes in full)`).join(', ')}.`);
  }
  const dropped = p[DROPPED_KEY];
  if (typeof dropped === 'number' && dropped > 0) {
    parts.push(`${dropped} more argument${dropped === 1 ? ' was' : 's were'} not kept.`);
  }
  return parts.length ? parts.join(' ') : null;
}

/** The payload for display: each shortened value as its marked text (payloadValueText), the left-out count removed. */
export function readablePayload(p: Record<string, unknown> | null | undefined): Record<string, any> {
  const out: Record<string, any> = {};
  for (const [k, v] of Object.entries(p ?? {})) {
    if (k === DROPPED_KEY) continue;
    out[k] = isCutValue(v) ? payloadValueText(v) : v;
  }
  return out;
}
