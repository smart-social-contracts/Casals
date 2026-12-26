// What a commander is granted, as the Operator access page lets one choose it: the listed permissions one by one, or
// everything (`'*'`), which is a choice of its own. Nothing is chosen until someone chooses it, and ticking every
// listed permission sends that list, never `'*'`.
//
// Pure TypeScript: unit-tested with node:test.

export const EVERYTHING = '*';

/** What `'*'` holds beyond the listed permissions, as the conductor checks it (src/auth.py, src/grants.py). */
export const EVERYTHING_ADDS =
  'every permission, also ones added later; on the whole orchestra its config calls reach other stands\' own ' +
  'canisters; and wherever it is held, it may grant canister calls it does not hold itself, and change or remove ' +
  'the calls others hold.';

export interface PermissionChoice {
  /** `'*'`: the boxes do not count then. */
  everything: boolean;
  keys: Set<string>;
}

/** Nothing chosen: a new commander or access-code slot. */
export function noPermissions(): PermissionChoice {
  return { everything: false, keys: new Set() };
}

/** The choice an existing grant holds. */
export function choiceOf(permissions: string[]): PermissionChoice {
  return permissions.includes(EVERYTHING)
    ? { everything: true, keys: new Set() }
    : { everything: false, keys: new Set(permissions) };
}

/** The permissions a grant is written with: `['*']` only when everything was chosen, else the ticked keys in the
 *  catalog's order (then any the page does not list, as the grant held them). */
export function permissionsToSend(choice: PermissionChoice, catalog: string[]): string[] {
  if (choice.everything) return [EVERYTHING];
  return [...catalog.filter((k) => choice.keys.has(k)), ...[...choice.keys].filter((k) => !catalog.includes(k))];
}

/** Every listed permission ticked, or none: the "all listed" box. */
export function toggleAllListed(choice: PermissionChoice, catalog: string[]): PermissionChoice {
  const all = catalog.every((k) => choice.keys.has(k));
  return { everything: false, keys: all ? new Set() : new Set(catalog) };
}

export function toggleKey(choice: PermissionChoice, key: string): PermissionChoice {
  const keys = new Set(choice.keys);
  if (keys.has(key)) keys.delete(key);
  else keys.add(key);
  return { everything: false, keys };
}

/** "3 of 17 permissions", or what everything is. */
export function choiceSummary(choice: PermissionChoice, catalog: string[]): string {
  if (choice.everything) return 'Everything (*)';
  const n = catalog.filter((k) => choice.keys.has(k)).length;
  return `${n} of ${catalog.length} permissions`;
}

/** The scope `?assign=` names on the Operator access page: `orchestra`, `section:<name>` or `stand:<name>`. */
export function assignScopeOf(param: string | null): { scope: 'orchestra' | 'section' | 'stand'; name: string } | null {
  const v = (param ?? '').trim();
  if (v === 'orchestra') return { scope: 'orchestra', name: '' };
  const m = /^(section|stand):(.+)$/.exec(v);
  return m ? { scope: m[1] as 'section' | 'stand', name: m[2] } : null;
}

/** Why the Assign dialog cannot open for `at`: an unknown section or stand, or one of Casals' own; null when it can. */
export function assignRefusal(
  at: { scope: 'orchestra' | 'section' | 'stand'; name: string },
  sections: { name: string; stands: { name: string }[] }[],
  isCasals: (section: string) => boolean,
): string | null {
  if (at.scope === 'orchestra') return null;
  const sec = at.scope === 'section'
    ? sections.find((s) => s.name === at.name)
    : sections.find((s) => s.stands.some((st) => st.name === at.name));
  if (!sec) return `${at.scope} "${at.name}" is not in this orchestra`;
  if (isCasals(sec.name)) return `${at.scope} "${at.name}" is Casals' own and cannot be assigned here`;
  return null;
}

export interface GrantFields {
  permissions: string[];
  calls: { canister_id: string; method: string }[];
}

const callKey = (c: { canister_id: string; method: string }) => `${c.canister_id}\u0000${c.method}`;
const sameSet = (a: string[], b: string[]) => {
  const x = [...new Set(a)].sort();
  const y = [...new Set(b)].sort();
  return x.length === y.length && x.every((v, i) => v === y[i]);
};

/**
 * grant_set writes a grant's permissions and its calls together: an editor that changes one sends the other as it
 * read it. Before it writes, the page reads the grant again; this says why it must not write (the grant changed or
 * went since the editor opened), or null.
 */
export function grantChangedSince(opened: GrantFields, now: GrantFields | undefined): string | null {
  if (!now) return 'This grant was removed since the page loaded it: reload the page.';
  if (!sameSet(opened.permissions, now.permissions)) {
    return "This grant's permissions changed since the page loaded it: reload the page and edit it again.";
  }
  if (!sameSet(opened.calls.map(callKey), now.calls.map(callKey))) {
    return "This grant's canister calls changed since the page loaded it: reload the page and edit it again.";
  }
  return null;
}
