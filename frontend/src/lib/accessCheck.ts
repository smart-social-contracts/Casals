import type { CommanderAccess } from './commanderAccess';

/** What a private conductor answers a caller without a grant (src/auth.py): that is an answer, not a failed read. */
const NOT_A_READER = 'unauthorized: not a reader of this orchestra';

/**
 * Runs an access read. A failed read (network, certificate, instruction limit)
 * comes back as `error`: it says nothing about whether the caller is a commander.
 */
export async function settleAccess(read: () => Promise<CommanderAccess>): Promise<CommanderAccess> {
  try {
    return await read();
  } catch (e) {
    const error = e instanceof Error ? e.message : String(e);
    return { commander: false, permissions: new Set(), ...(error === NOT_A_READER ? {} : { error }) };
  }
}
