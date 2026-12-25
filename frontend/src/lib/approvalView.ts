/**
 * What an approver sees of a proposal, built one way for every kind of action.
 *
 * The rule: every field of the payload is shown. A view names the fields it knows
 * (one `Spec` per level of the payload) and shows them its own way; a field it
 * does not know is shown as sent, marked, and counted in `unknown`, never left
 * out. A known field that a view renders as nothing falls back to its raw value
 * too. Pure: no agent or canister calls, so node:test imports it directly.
 */

import { decodeCandid, hasUnseenCharacters, quoteText, type DecodedArg } from './candidText.ts';
import { sha256Hex } from './sha256.ts';

export type RowTone = 'plain' | 'warn' | 'raw';

export interface ApprovalRow {
  label: string;
  value: string;
  /** where in the payload the value comes from, e.g. `targets[0].upgrade_args_hex` */
  path: string;
  tone?: RowTone;
  /** a sentence under the value: what the canister does with it */
  note?: string;
  /** a long value: shown in a scrolling box, whole */
  long?: boolean;
}

export interface ApprovalBlock {
  title: string;
  /** the canister the block is about, when there is one */
  canisterId?: string;
  rows: ApprovalRow[];
}

export interface ApprovalView {
  kind: string;
  summary: string;
  blurb: string;
  /** what an approver should look at twice, in plain words */
  warnings: string[];
  blocks: ApprovalBlock[];
  /** payload paths this page does not know; each is shown raw in its block */
  unknown: string[];
}

/** Where the walker is: the payload path, and what it collects on the way. */
export interface Walk {
  path: string;
  unknown: string[];
  warnings: string[];
}

export type Show = (value: unknown, at: Walk) => ApprovalRow[];
export interface Field {
  show: Show;
  /** rows for a field the payload leaves out, when its absence decides something (a default the canister applies) */
  absent?: (at: Walk) => ApprovalRow[];
}
export type Spec = Record<string, Field | Show>;

const own = (o: object, k: string) => Object.prototype.hasOwnProperty.call(o, k);

export function startWalk(): Walk {
  return { path: '', unknown: [], warnings: [] };
}

export function child(at: Walk, key: string | number): Walk {
  const path = typeof key === 'number' ? `${at.path}[${key}]` : at.path ? `${at.path}.${key}` : key;
  return { ...at, path };
}

export function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value) || value instanceof Uint8Array) return null;
  return value as Record<string, unknown>;
}

/** The fields a spec knows, in its order: what the coverage tests compare with the canister's code. */
export function specFields(spec: Spec): string[] {
  return Object.keys(spec);
}

/**
 * Rows for every field of `value`: the spec's fields first, in the spec's order,
 * then every other field as sent. Not an object at all: one raw row.
 */
export function accountFor(value: unknown, spec: Spec, at: Walk): ApprovalRow[] {
  const rec = asRecord(value);
  if (!rec) return [rawRow(at, value, 'expected an object')];
  const rows: ApprovalRow[] = [];
  for (const [key, f] of Object.entries(spec)) {
    const field: Field = typeof f === 'function' ? { show: f } : f;
    const here = child(at, key);
    if (own(rec, key)) {
      const shown = field.show(rec[key], here);
      rows.push(...(shown.length ? shown : [rawRow(here, rec[key])]));
    } else if (field.absent) {
      rows.push(...field.absent(here));
    }
  }
  for (const key of Object.keys(rec)) {
    if (!own(spec, key)) rows.push(rawRow(child(at, key), rec[key]));
  }
  return rows;
}

/** A field this page does not know (or a value of the wrong shape): the value as sent, marked. */
export function rawRow(at: Walk, value: unknown, why = ''): ApprovalRow {
  at.unknown.push(at.path || '(payload)');
  return {
    label: at.path || 'payload',
    value: rawText(value),
    path: at.path,
    tone: 'raw',
    long: true,
    note: why ? `Shown as sent: ${why}.` : 'This page does not know this field. It is shown as sent; the canister may act on it.',
  };
}

/** Any value as text, whole: JSON for data, hex for bytes, `principal "…"` for principals. */
export function rawText(value: unknown): string {
  if (value === undefined) return '(absent)';
  if (value instanceof Uint8Array) return `${value.length} bytes: ${[...value].map((b) => b.toString(16).padStart(2, '0')).join('')}`;
  const principal = principalOf(value);
  if (principal) return `principal ${principal}`;
  try {
    return JSON.stringify(value, (_k, v) => {
      if (typeof v === 'bigint') return v.toString();
      if (v instanceof Uint8Array) return [...v].map((b) => b.toString(16).padStart(2, '0')).join('');
      const p = principalOf(v);
      return p ? `principal ${p}` : v;
    }, 2) ?? String(value);
  } catch {
    return String(value);
  }
}

/** The text of a Principal-like object, else ''. */
export function principalOf(value: unknown): string {
  if (value && typeof value === 'object' && 'toText' in value && typeof (value as { toText: unknown }).toText === 'function') {
    return (value as { toText: () => string }).toText();
  }
  return '';
}

export function row(at: Walk, label: string, value: string, extra: Partial<ApprovalRow> = {}): ApprovalRow {
  return { label, value: value === '' ? '(empty)' : value, path: at.path, ...extra };
}

export function warn(at: Walk, label: string, value: string, note: string, extra: Partial<ApprovalRow> = {}): ApprovalRow {
  at.warnings.push(note);
  return row(at, label, value, { tone: 'warn', note, ...extra });
}

/** Text the page shows as written; quoted and escaped when it holds characters that do not print as themselves. */
export function shownText(s: string): string {
  return hasUnseenCharacters(s) ? quoteText(s) : s;
}

/** A field that should be text: as written, or raw with the reason when it is not a string. */
export function textField(label: string, note?: string): Show {
  return (value, at) => {
    if (typeof value !== 'string') return [rawRow(at, value, `${label} should be text`)];
    const extra: Partial<ApprovalRow> = note ? { note } : {};
    if (hasUnseenCharacters(value)) {
      return [warn(at, label, quoteText(value), `${label} holds characters that do not print as themselves; they are shown escaped.`)];
    }
    return [row(at, label, value, { ...extra, long: value.length > 120 || value.includes('\n') })];
  };
}

/** Python's truth value, which is how the Baton reads most flags (`if ref.get("memory_keep")`). */
export function pythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === '') return false;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === 'object') return Object.keys(value as object).length > 0;
  return true;
}

/** How the Baton reads `upgrade_memory_keep` and `require_health`: a string is false only for 0 / false / no. */
export function batonFlag(value: unknown): boolean {
  if (typeof value === 'string') return !['0', 'false', 'no'].includes(value.toLowerCase());
  return pythonTruthy(value);
}

/** `yes` / `no`, saying when the stored value is not a plain boolean the way the canister reads it. */
export function flagText(value: unknown, read: (v: unknown) => boolean): string {
  const on = read(value);
  return typeof value === 'boolean' ? (on ? 'yes' : 'no') : `${on ? 'yes' : 'no'} (stored as ${rawText(value)})`;
}

/** Rows for a Candid argument sent as hex or bytes: decoded text, every byte in hex, and a warning when not empty. */
export function candidArgRows(at: Walk, label: string, input: unknown, what: string, extraLabels: readonly string[] = []): ApprovalRow[] {
  let decoded: DecodedArg;
  if (input instanceof Uint8Array) decoded = decodeCandid(input, extraLabels);
  else if (Array.isArray(input) && input.every((n) => typeof n === 'number')) decoded = decodeCandid(Uint8Array.from(input), extraLabels);
  else if (typeof input === 'string') decoded = decodeCandid(input, extraLabels);
  else return [rawRow(at, input, `${label} should be hex or bytes`)];
  if (decoded.error === 'not hex') return [rawRow(at, input, `${label} is not hex`)];
  if (decoded.empty) {
    return [row(at, label, decoded.size ? `() — the empty argument (${decoded.size} bytes)` : 'none (no bytes)')];
  }
  const rows: ApprovalRow[] = [];
  if (decoded.text !== null) {
    rows.push(warn(at, label, decoded.text, `${what} receives this argument. Read it: it can set owners, permissions or configuration.`, { long: true }));
  } else {
    rows.push(warn(at, label, `not a Candid message (${decoded.error})`, `${what} receives ${decoded.size} bytes this page cannot read as Candid; the bytes follow in hex.`));
  }
  rows.push(row(at, `${label}, hex (${decoded.size} bytes)`, decoded.hex, { long: true }));
  return rows;
}

/** Base64 file content: size, sha256, and the content itself (text when it reads as text, else hex). */
export function base64ContentRows(at: Walk, label: string, value: unknown): ApprovalRow[] {
  if (typeof value !== 'string') return [rawRow(at, value, `${label} should be base64 text`)];
  let bytes: Uint8Array;
  try {
    bytes = base64ToBytes(value);
  } catch {
    return [rawRow(at, value, `${label} is not valid base64`)];
  }
  const text = utf8OrNull(bytes);
  return [
    row(at, `${label}, sha256`, `${sha256Hex(bytes)} (${bytes.length.toLocaleString('en-US')} bytes)`),
    row(at, label, text !== null ? shownBody(text) : [...bytes].map((b) => b.toString(16).padStart(2, '0')).join(''), {
      long: true,
      note: text !== null ? undefined : 'Not text: every byte in hex.',
    }),
  ];
}

function shownBody(text: string): string {
  return hasUnseenCharacters(text.replace(/[\n\r\t]/g, '')) ? quoteText(text) : text;
}

export function base64ToBytes(b64: string): Uint8Array {
  const clean = b64.replace(/\s+/g, '');
  if (!/^[A-Za-z0-9+/]*={0,2}$/.test(clean) || clean.length % 4 === 1) throw new Error('not base64');
  const bin = atob(clean);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

function utf8OrNull(bytes: Uint8Array): string | null {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
}

/** Nanoseconds since the epoch as UTC, or the raw value when it is not a time. */
export function nsText(value: unknown): string {
  const n = typeof value === 'number' ? value : typeof value === 'string' && /^\d+$/.test(value.trim()) ? Number(value) : typeof value === 'bigint' ? Number(value) : NaN;
  if (!Number.isFinite(n) || n <= 0) return rawText(value);
  const d = new Date(n / 1e6);
  return Number.isNaN(d.getTime()) ? rawText(value) : `${d.toISOString().replace('T', ' ').replace(/\.\d+Z$/, ' UTC')}`;
}

/** A list field: one block of rows per item, through `each`; anything else raw. */
export function listOf(at: Walk, value: unknown, each: (item: unknown, at: Walk, index: number) => ApprovalRow[]): ApprovalRow[] {
  if (!Array.isArray(value)) return [rawRow(at, value, 'expected a list')];
  if (!value.length) return [row(at, at.path.split('.').pop() ?? 'list', '(empty list)')];
  return value.flatMap((item, i) => each(item, child(at, i), i));
}

/** Prefix every row's label (a sub-object's rows inside its parent's block). */
export function prefixed(prefix: string, rows: ApprovalRow[]): ApprovalRow[] {
  return rows.map((r) => (r.tone === 'raw' ? r : { ...r, label: `${prefix} · ${r.label}` }));
}

export function finishView(kind: string, summary: string, blurb: string, blocks: ApprovalBlock[], at: Walk, extraWarnings: string[] = []): ApprovalView {
  const unknown = [...new Set(at.unknown)];
  const warnings = [...new Set([...extraWarnings, ...at.warnings])];
  if (unknown.length) {
    warnings.unshift(`${unknown.length} field${unknown.length === 1 ? '' : 's'} this page does not know ${unknown.length === 1 ? 'is' : 'are'} shown as sent: ${unknown.join(', ')}. The canister may act on ${unknown.length === 1 ? 'it' : 'them'}.`);
  }
  return { kind, summary, blurb, warnings, blocks, unknown };
}
