// Sending treasury cycles from the Cycles page: an amount, or everything spendable chosen as such, to a canister id
// the page names, shown in full before it is sent. Pure: unit-tested with node:test.

export interface SendInput {
  to: string;
  /** The amount typed, as cycles; null when the field is blank. */
  amount: number | null;
  /** "Send everything spendable" ticked. */
  all: boolean;
  /** Is `to` a principal's text? (the page checks it with @dfinity/principal). */
  validId: (id: string) => boolean;
  /** The orchestra's canisters, to name the target. */
  canisters: { name: string; canister_id: string }[];
  /** The treasury's spendable cycles as the page last read them, if it did. */
  spendable?: number | null;
  format: (cycles: number) => string;
}

export type SendPlan =
  | { ok: false; error: string }
  | { ok: true; args: { canister_id: string; amount?: number; all?: true }; review: string };

export function sendPlan(i: SendInput): SendPlan {
  const to = i.to.trim();
  if (!to) return { ok: false, error: 'Give the canister id to send to.' };
  if (!i.validId(to)) return { ok: false, error: `${to} is not a canister id.` };
  if (i.all && i.amount !== null) return { ok: false, error: 'Give an amount, or tick "everything spendable", not both.' };
  if (!i.all && i.amount === null) return { ok: false, error: 'Give an amount, or tick "everything spendable".' };
  if (!i.all && !(i.amount! > 0)) return { ok: false, error: 'The amount is more than 0 cycles.' };
  const known = i.canisters.find((c) => c.canister_id === to);
  const target = known ? `${known.name} (${to})` : `${to}, which is not a canister of this orchestra`;
  const what = i.all
    ? `everything spendable${i.spendable != null ? ` (${i.format(i.spendable)} when last read)` : ''}`
    : i.format(i.amount!);
  return {
    ok: true,
    args: i.all ? { canister_id: to, all: true } : { canister_id: to, amount: i.amount! },
    review: `Send ${what} from the treasury to ${target}. Cycles sent to a canister cannot be taken back.`,
  };
}
