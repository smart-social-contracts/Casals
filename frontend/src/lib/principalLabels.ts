// Friendly labels for principals: the conductor, then canister names, then aliases. An alias is only ever the
// lowest of the three, and it is shown as one, with the principal's short id beside it, so a name an alias holder
// chose cannot pass for the conductor or a canister. Pure: unit-tested with node:test.

import { escapeUnseen } from './candidText.ts';

export const CASALS_BACKEND_LABEL = 'Casals backend';

/** The short form the pages use for a principal: first five, last five. */
export function shortId(p: string): string {
  return !p ? '' : p.length > 12 ? `${p.slice(0, 5)}…${p.slice(-5)}` : p;
}

export interface LabelSource {
  canister_id?: string;
  canisters: { canister_id?: string; name: string }[];
  aliases?: Record<string, unknown> | null;
}

/** An alias as a label: marked as one, its unseen characters escaped, and the principal's short id beside it. */
export function aliasText(principal: string, name: string): string {
  return `${escapeUnseen(name)} (alias, ${shortId(principal)})`;
}

/** principal → label. Set from the lowest to the highest: an alias never replaces a canister's or the conductor's. */
export function principalLabels(o: LabelSource): Map<string, string> {
  const map = new Map<string, string>();
  // Only a text name labels a principal: aliases written before names were checked may hold other values.
  for (const [principal, name] of Object.entries(o.aliases ?? {})) {
    if (typeof name === 'string' && name.trim()) map.set(principal, aliasText(principal, name));
  }
  for (const c of o.canisters) if (c.canister_id) map.set(c.canister_id, c.name);
  if (o.canister_id) map.set(o.canister_id, CASALS_BACKEND_LABEL);
  return map;
}
