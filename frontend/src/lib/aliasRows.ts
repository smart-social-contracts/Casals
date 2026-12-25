/**
 * The orchestra's aliases as rows the Aliases page can sort, filter and remove. A name is printable text of at most
 * 64 bytes since the conductor checks it, but an alias written before may hold any JSON value as its name: such a
 * name is shown as its raw JSON, marked, and its alias can still be removed. Pure: node:test imports it directly.
 */

import { escapeUnseen } from './candidText.ts';

export interface AliasRow {
  principal: string;
  /** the name as the page shows it: text as written (unseen characters escaped), else the raw JSON */
  name: string;
  /** the stored name is not text */
  rawName: boolean;
}

function rawJson(v: unknown): string {
  try {
    return JSON.stringify(v) ?? String(v);
  } catch {
    return String(v);
  }
}

export function aliasRows(aliases: Record<string, unknown> | null | undefined): AliasRow[] {
  return Object.entries(aliases ?? {}).map(([principal, v]) => (typeof v === 'string'
    ? { principal, name: escapeUnseen(v), rawName: false }
    : { principal, name: escapeUnseen(rawJson(v)), rawName: true }));
}

/** By name, then principal; a name that is not text sorts by its raw JSON. Never throws. */
export function sortAliasRows(rows: AliasRow[]): AliasRow[] {
  return [...rows].sort((a, b) => a.name.localeCompare(b.name) || a.principal.localeCompare(b.principal));
}

export function filterAliasRows(rows: AliasRow[], query: string): AliasRow[] {
  const q = query.trim().toLowerCase();
  return q ? rows.filter((r) => r.name.toLowerCase().includes(q) || r.principal.toLowerCase().includes(q)) : rows;
}

/** A canister's alias as a label: only a text name, else ''. */
export function aliasLabel(aliases: Record<string, unknown> | null | undefined, id: string): string {
  const v = aliases?.[id];
  return typeof v === 'string' ? escapeUnseen(v) : '';
}
