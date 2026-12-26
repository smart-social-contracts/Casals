// The subnet whitelist as Settings edits it. The orchestra stores a list of subnets new canisters may go on; an empty
// list is no restriction. Here "no restriction" is a choice of its own: clearing the boxes, a failed read or a
// subnet the dashboard did not list never turns into it, and a stored subnet the dashboard did not list is kept.
// Pure: unit-tested with node:test.

export interface WhitelistDraft {
  /** No whitelist: every subnet allowed. The boxes show the available ones then. */
  allowAll: boolean;
  selected: Set<string>;
}

/** The draft a stored whitelist opens as. */
export function draftFrom(stored: string[], available: string[]): WhitelistDraft {
  return stored.length ? { allowAll: false, selected: new Set(stored) } : { allowAll: true, selected: new Set(available) };
}

export function toggleSubnet(d: WhitelistDraft, id: string): WhitelistDraft {
  const selected = new Set(d.selected);
  if (selected.has(id)) selected.delete(id);
  else selected.add(id);
  return { allowAll: false, selected };
}

/** Every available subnet the dashboard listed, as a list (new subnets later are not on it). */
export function selectListed(available: string[]): WhitelistDraft {
  return { allowAll: false, selected: new Set(available) };
}

export function clearSelection(): WhitelistDraft {
  return { allowAll: false, selected: new Set() };
}

export function allowEvery(available: string[]): WhitelistDraft {
  return { allowAll: true, selected: new Set(available) };
}

/** What Save sends: `[]` only for "allow all", else the ticked subnets; null when nothing is ticked. */
export function subnetsToSave(d: WhitelistDraft): string[] | null {
  if (d.allowAll) return [];
  return d.selected.size ? [...d.selected].sort() : null;
}

/** Whitelisted subnets the dashboard did not list: kept, and shown. */
export function unlisted(d: WhitelistDraft, listed: string[]): string[] {
  if (d.allowAll) return [];
  const known = new Set(listed);
  return [...d.selected].filter((id) => !known.has(id)).sort();
}

export function changed(d: WhitelistDraft, stored: string[]): boolean {
  const next = subnetsToSave(d);
  if (next === null) return true;
  const was = [...stored].sort();
  return next.length !== was.length || next.some((id, i) => id !== was[i]);
}

export function savedMessage(subnets: string[]): string {
  return subnets.length
    ? `Saved whitelist (${subnets.length} subnet${subnets.length === 1 ? '' : 's'})`
    : 'Saved: no whitelist, every subnet allowed';
}
