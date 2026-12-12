import { orchestraGet } from './api';

/** Resolve the orchestra multisig canister id (URL param wins, else the conductor's).
 * '' means the orchestra has none; a refused or failed read throws. */
export async function resolveMultisigCanisterId(urlId?: string | null): Promise<string> {
  const fromUrl = (urlId ?? '').trim();
  if (fromUrl) return fromUrl;
  return (await orchestraGet()).multisig_id?.trim() ?? '';
}
