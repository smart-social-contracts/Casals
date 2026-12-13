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
  return { reason: (TRAP.exec(said)?.[1] ?? said).trim(), rolledBack, detail };
}
