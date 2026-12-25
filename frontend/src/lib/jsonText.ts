/**
 * JSON as the canister receives it. Two things JSON.parse hides from a page are
 * kept here: a number's digits as written (beyond 2^53 a JS number rounds), and
 * a key written twice in one object (JSON.parse keeps the last, silently).
 * Text sent as JSON is shown as written: only whitespace outside strings moves.
 * Pure: node:test imports it directly.
 */

import { escapeUnseen, hasUnseenCharacters } from './candidText.ts';

const EXACT = new WeakMap<object, Map<string, string>>();

/**
 * JSON.parse that remembers, for every number whose value would print other
 * than as written (`12345678901234567891`, `1.0`), its source text; `exactNumberText`
 * gives it back. Where the browser does not hand a reviver the source, nothing is
 * remembered and `exactNumberText` says so.
 */
export function parseJsonExact(text: string): unknown {
  return JSON.parse(text, function (this: unknown, key: string, value: unknown, context?: { source?: string }) {
    if (typeof value === 'number' && context && typeof context.source === 'string' && String(value) !== context.source) {
      const holder = this as object;
      let m = EXACT.get(holder);
      if (!m) EXACT.set(holder, (m = new Map()));
      m.set(key, context.source);
    }
    return value;
  });
}

/** A number as written in the JSON it came from; else as JS prints it, marked when JS cannot hold it exactly. */
export function exactNumberText(value: number, holder?: object | null, key?: string | number): string {
  const src = holder ? EXACT.get(holder)?.get(String(key)) : undefined;
  if (src !== undefined) return src;
  if (Number.isInteger(value) && !Number.isSafeInteger(value)) {
    return `${value} (rounded: the exact digits were not kept)`;
  }
  return String(value);
}

/** A string as a JSON literal, with every character that does not print as itself escaped. */
function jsonString(s: string): string {
  return escapeUnseen(JSON.stringify(s));
}

/** Any value as indented JSON: numbers as written, bigints whole, bytes in hex, unseen characters escaped. */
export function jsonValueText(value: unknown, indent = 0, holder?: object, key?: string | number): string {
  const pad = (n: number) => '  '.repeat(n);
  if (value === null) return 'null';
  if (value === undefined) return '(absent)';
  if (typeof value === 'number') return Number.isFinite(value) ? exactNumberText(value, holder, key) : String(value);
  if (typeof value === 'bigint') return value.toString();
  if (typeof value === 'boolean') return String(value);
  if (typeof value === 'string') return jsonString(value);
  if (value instanceof Uint8Array) return `"${[...value].map((b) => b.toString(16).padStart(2, '0')).join('')}"`;
  if (typeof value === 'object' && 'toText' in value && typeof (value as { toText: unknown }).toText === 'function') {
    return `principal ${jsonString((value as { toText: () => string }).toText())}`;
  }
  if (Array.isArray(value)) {
    if (!value.length) return '[]';
    return `[\n${value.map((v, i) => pad(indent + 1) + jsonValueText(v, indent + 1, value, i)).join(',\n')}\n${pad(indent)}]`;
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as object);
    if (!entries.length) return '{}';
    return `{\n${entries.map(([k, v]) => `${pad(indent + 1)}${jsonString(k)}: ${jsonValueText(v, indent + 1, value as object, k)}`).join(',\n')}\n${pad(indent)}}`;
  }
  return escapeUnseen(String(value));
}

export interface JsonAsSent {
  /** the text, indented by moving whitespace outside strings only; the text as written when it is not JSON */
  text: string;
  valid: boolean;
  /** `path.key` of every key written more than once in one object; the canister keeps the last */
  duplicates: string[];
  /** the text holds characters that do not print as themselves; they are shown escaped */
  unseen: boolean;
}

const JSON_SPACE = /[ \t\n\r]/;

/** `src` as written, indented: no token changes, so the page cannot differ from what the canister receives. */
export function jsonAsSent(src: string): JsonAsSent {
  let valid = true;
  try {
    JSON.parse(src);
  } catch {
    valid = false;
  }
  const unseen = hasUnseenCharacters(src.replace(/[\t\n\r]/g, ''));
  if (!valid) return { text: escapeUnseen(src), valid, duplicates: [], unseen };

  type Frame = { open: '{' | '['; keys: Set<string>; expectKey: boolean; path: string; lastKey: string; index: number };
  const stack: Frame[] = [];
  const duplicates: string[] = [];
  let out = '';
  const nl = () => '\n' + '  '.repeat(stack.length);
  const here = (f: Frame | undefined) => (!f ? '' : f.open === '{' ? join(f.path, f.lastKey) : `${f.path}[${f.index}]`);
  const join = (a: string, b: string) => (a ? `${a}.${b}` : b);
  let i = 0;
  while (i < src.length) {
    const ch = src[i];
    if (JSON_SPACE.test(ch)) { i++; continue; }
    if (ch === '"') {
      let j = i + 1;
      while (j < src.length && src[j] !== '"') j += src[j] === '\\' ? 2 : 1;
      const token = src.slice(i, j + 1);
      const top = stack[stack.length - 1];
      if (top?.open === '{' && top.expectKey) {
        const key = JSON.parse(token) as string;
        if (top.keys.has(key)) duplicates.push(join(top.path, escapeUnseen(key)));
        top.keys.add(key);
        top.lastKey = escapeUnseen(key);
        top.expectKey = false;
      }
      out += escapeUnseen(token);
      i = j + 1;
      continue;
    }
    if (ch === '{' || ch === '[') {
      const path = here(stack[stack.length - 1]);
      let k = i + 1;
      while (k < src.length && JSON_SPACE.test(src[k])) k++;
      if (src[k] === (ch === '{' ? '}' : ']')) { out += ch === '{' ? '{}' : '[]'; i = k + 1; continue; }
      stack.push({ open: ch, keys: new Set(), expectKey: ch === '{', path, lastKey: '', index: 0 });
      out += ch + nl();
      i++;
      continue;
    }
    if (ch === '}' || ch === ']') {
      stack.pop();
      out += nl() + ch;
      i++;
      continue;
    }
    if (ch === ',') {
      const top = stack[stack.length - 1];
      if (top?.open === '{') top.expectKey = true;
      if (top?.open === '[') top.index++;
      out += ',' + nl();
      i++;
      continue;
    }
    if (ch === ':') { out += ': '; i++; continue; }
    let j = i;
    while (j < src.length && !JSON_SPACE.test(src[j]) && !'{}[],:"'.includes(src[j])) j++;
    out += src.slice(i, j);
    i = j;
  }
  return { text: out, valid, duplicates, unseen };
}
