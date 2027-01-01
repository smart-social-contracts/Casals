// What a failed conductor call says, made readable: the canister's own words first, the replica's wrapping and
// backtrace kept as detail. Pure, so node:test can load it.

export interface CallError {
  /** The message the canister stopped with, or the whole error when it is not a trap. */
  reason: string;
  /** The conductor restored the snapshot it took before the upgrade. */
  rolledBack: boolean;
  /** The error as received. */
  detail: string;
}

/** The conductor's own answer to a call, `{ ok: false, error }`, or an update that was not sent for want of a session. */
export class Refused extends Error {}

/** Whether a failed call has ended: the conductor refused it, or the Internet Computer rejected it. A timeout or a lost
 *  connection says nothing about what the conductor does. */
export const callEnded = (e: unknown): boolean =>
  e instanceof Refused || /Reject code/.test(String((e as Error)?.message ?? e));

/** Why an access code was refused. One that opens nothing is refused before the conductor runs the message, so the
 *  Internet Computer answers: shown in the words the conductor has for it. */
export const claimRefusal = (e: unknown): string => {
  const said = String((e as Error)?.message ?? e);
  return /Canister rejected the message/.test(said) ? 'invalid or already used access code' : said;
};

const ROLLED_BACK = 'rolled back: ';
const TRAP = /Canister called `ic0\.trap` with message: '([\s\S]*?)'\s*(?=Canister Backtrace:|\.?\s*Consider gracefully|$)/;

const RATE_LIMITED = /is rate limited because it executed too many instructions in the previous install_code/;

export function readCallError(message: string): CallError {
  const detail = (message || '').trim() || 'Operation failed';
  const rolledBack = detail.startsWith(ROLLED_BACK);
  const said = rolledBack ? detail.slice(ROLLED_BACK.length) : detail;
  if (RATE_LIMITED.test(said)) {
    return {
      reason: 'The Internet Computer allows only a few installs of one canister in a short time. Wait several minutes, then try again.',
      rolledBack,
      detail,
    };
  }
  const reason = (TRAP.exec(said)?.[1] ?? said).trim();
  // The conductor answers "unknown canister/stand '<name>'" for one the caller reads nothing of, as for one that does
  // not exist: said so, without saying which.
  const unknown = UNKNOWN.exec(reason);
  if (unknown) return { reason: `Casals has no ${unknown[1]} '${unknown[2]}' that you can see.`, rolledBack, detail };
  return { reason, rolledBack, detail };
}

const UNKNOWN = /^unknown (canister|stand) '([^']*)'$/;
