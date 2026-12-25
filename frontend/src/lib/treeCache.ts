/**
 * Browser snapshot of the last Orchestra tree, so the page paints before the live read answers.
 * Kept per Casals backend and per signed-in principal, without the fields the conductor shows only to some readers
 * (`contacts`, the caller's own `email`), and removed on logout.
 */

export type CachedOrchestraTree = {
  sections: unknown[];
  principal_aliases?: Record<string, string>;
};

export type TreeCacheStorage = {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem?(key: string): void;
  readonly length?: number;
  key?(index: number): string | null;
};

const PREFIX = 'casals.orchestraView.';

/** Open-Orchestra plan: paint cache immediately, fetch live in the background. */
export type OrchestraOpenPlan<T extends CachedOrchestraTree = CachedOrchestraTree> = {
  tree: T | null;
  /** True when the page must block on a live orchestra_get before first paint. */
  waitForLive: boolean;
  /** Always true — live orchestra_get still refreshes after paint (or is the first load). */
  fetchLive: boolean;
};

export function treeCacheKey(backendId: string, principal: string): string {
  return `${PREFIX}${backendId || 'default'}.${principal}`;
}

/** The tree without what the conductor gives only to some readers: every user's notification email, and the caller's own. */
export function cacheableTree<T extends CachedOrchestraTree>(tree: T): T {
  const orchestra = (tree as { orchestra?: unknown }).orchestra;
  if (!orchestra || typeof orchestra !== 'object') return tree;
  const { contacts: _contacts, email: _email, ...rest } = orchestra as Record<string, unknown>;
  return { ...tree, orchestra: { ...rest, contacts: {}, email: '' } };
}

/** Every cached tree in this browser, of any backend and principal (logout). */
export function clearCachedTrees(storage?: TreeCacheStorage | null): void {
  if (!storage?.removeItem || typeof storage.key !== 'function') return;
  try {
    const keys: string[] = [];
    for (let i = 0; i < (storage.length ?? 0); i++) {
      const k = storage.key(i);
      if (k && k.startsWith(PREFIX)) keys.push(k);
    }
    for (const k of keys) storage.removeItem(k);
  } catch {
    /* storage unavailable */
  }
}

export function parseCachedTree(raw: string | null | undefined): CachedOrchestraTree | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || !Array.isArray(parsed.sections)) return null;
    return parsed as CachedOrchestraTree;
  } catch {
    return null;
  }
}

export function readCachedTree(
  backendId: string,
  principal: string,
  storage?: TreeCacheStorage | null,
): CachedOrchestraTree | null {
  if (!storage || !principal) return null;
  try {
    storage.removeItem?.(`${PREFIX}${backendId || 'default'}`); // the key before trees were kept per principal
    return parseCachedTree(storage.getItem(treeCacheKey(backendId, principal)));
  } catch {
    return null;
  }
}

export function writeCachedTree(
  backendId: string,
  principal: string,
  tree: CachedOrchestraTree | null | undefined,
  storage?: TreeCacheStorage | null,
): void {
  if (!storage || !principal || !tree || !Array.isArray(tree.sections)) return;
  try {
    storage.setItem(treeCacheKey(backendId, principal), JSON.stringify(cacheableTree(tree)));
  } catch {
    /* quota / private mode */
  }
}

export function orchestraOpenPlan<T extends CachedOrchestraTree>(
  cached: T | null,
): OrchestraOpenPlan<T> {
  if (cached && Array.isArray(cached.sections)) {
    return { tree: cached, waitForLive: false, fetchLive: true };
  }
  return { tree: null, waitForLive: true, fetchLive: true };
}

export function browserTreeStorage(): TreeCacheStorage | null {
  try {
    if (typeof localStorage === 'undefined') return null;
    return localStorage;
  } catch {
    return null;
  }
}
