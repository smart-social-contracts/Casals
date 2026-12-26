/**
 * Approval progress of a Baton action, counted the way the Baton counts it
 * (packages/orchestration/baton/src/approval_policy.py): the policy of the
 * action's kind (controller grants have their own), approvals weighed by each
 * approver's commander weight, an approver who is no longer an eligible
 * commander holding submit_approval weighing nothing, and no bypass for the
 * top commander. The page never says "quorum is met" before the Baton would.
 */

import type { BatonActionRecord, BatonCommander, BatonConfig, BatonUpdateResult } from './batonClient';

export interface BatonUpgradeApprovalPolicy {
  threshold: number;
  eligible: string[];
  required: string[];
}

export interface BatonApprovalProgressView {
  threshold: number;
  approvalCount: number;
  /** What the Baton compares with the threshold: the approvers' weights, counted as they stand now. */
  approvalWeight: number;
  approvals: string[];
  eligible: string[];
  required: string[];
  missingRequired: string[];
  quorumMet: boolean;
  /** `controller grant` or `upgrade`: which configured policy applies. */
  policyKind: 'controller grant' | 'upgrade';
  /** True when the proposal carries its own (stricter) policy. */
  overridden: boolean;
}

/** The Baton's capability for voting on any action (models.py CAP_SUBMIT_APPROVAL). */
export const SUBMIT_APPROVAL = 'submit_approval:managed_upgrade';
export const ACTION_TYPE_CONTROLLER_GRANT = 'controller_grant';

const DEFAULT_UPGRADE_POLICY: BatonUpgradeApprovalPolicy = { threshold: 1, eligible: [], required: [] };
/** Two weighed approvals unless the top commander configures otherwise (approval_policy.py). */
const DEFAULT_CONTROLLER_GRANT_POLICY: BatonUpgradeApprovalPolicy = { threshold: 2, eligible: [], required: [] };

function normPrincipal(p: string): string {
  return String(p ?? '').trim().toLowerCase();
}

/** A policy as the Baton normalises it: threshold at least 1, principals trimmed and deduplicated. */
function normalise(raw: unknown, fallback: BatonUpgradeApprovalPolicy): BatonUpgradeApprovalPolicy {
  let data = raw;
  if (typeof raw === 'string') {
    try {
      data = raw.trim() ? JSON.parse(raw) : null;
    } catch {
      data = null;
    }
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) return { ...fallback, eligible: [...fallback.eligible], required: [...fallback.required] };
  const d = data as { threshold?: unknown; eligible?: unknown; required?: unknown };
  const list = (v: unknown) => {
    const seen = new Set<string>();
    return (Array.isArray(v) ? v : []).map((p) => String(p).trim()).filter((p) => p && !seen.has(normPrincipal(p)) && seen.add(normPrincipal(p)));
  };
  const threshold = Number.parseInt(String(d.threshold ?? 1), 10);
  return { threshold: Number.isFinite(threshold) && threshold >= 1 ? threshold : 1, eligible: list(d.eligible), required: list(d.required) };
}

/** True when this Baton WASM exposes N-of-M approval (orchestration-baton@1.2.7+). */
export function batonSupportsQuorumApproval(config: BatonConfig): boolean {
  return config.upgrade_approval_policy !== undefined;
}

/** The configured policy for upgrades (and every action but controller grants). */
export function batonDefaultApprovalPolicy(config: BatonConfig): BatonUpgradeApprovalPolicy {
  return normalise(config.upgrade_approval_policy, DEFAULT_UPGRADE_POLICY);
}

/** The configured policy for the action's kind: controller grants have their own. */
export function configuredApprovalPolicy(config: BatonConfig, action?: BatonActionRecord | null): BatonUpgradeApprovalPolicy {
  if (action?.action_type === ACTION_TYPE_CONTROLLER_GRANT) {
    return normalise(config.controller_grant_approval_policy, DEFAULT_CONTROLLER_GRANT_POLICY);
  }
  return batonDefaultApprovalPolicy(config);
}

/** The proposal's own policy when it carries one (the Baton accepted it only as at least as strict), else the configured one. */
export function effectiveApprovalPolicy(config: BatonConfig, action?: BatonActionRecord | null): BatonUpgradeApprovalPolicy {
  const base = configuredApprovalPolicy(config, action);
  const override = (action?.payload as { approval_policy?: unknown } | undefined)?.approval_policy;
  return override == null ? base : normalise(override, base);
}

export function actionApprovals(action: BatonActionRecord): string[] {
  return [...(action.approvals ?? [])].map((p) => String(p).trim()).filter(Boolean);
}

export function hasRecordedApproval(action: BatonActionRecord, principal: string): boolean {
  const key = normPrincipal(principal);
  return actionApprovals(action).some((p) => normPrincipal(p) === key);
}

function commanderOf(principal: string, commanders: BatonCommander[]): BatonCommander | undefined {
  const key = normPrincipal(principal);
  return commanders.find((c) => normPrincipal(c.principal) === key);
}

/** The weight the Baton gives a commander: records from before weights weigh 1, never less than 1. */
export function commanderWeight(c: BatonCommander | undefined): number {
  const w = Number.parseInt(String(c?.weight ?? 1), 10);
  return Number.isFinite(w) ? Math.max(1, w) : 1;
}

/** Only a registered commander holding submit_approval may vote; the top commander gets no bypass. */
export function batonHasApprovalCapability(principal: string, _config: BatonConfig, commanders: BatonCommander[]): boolean {
  return commanderOf(principal, commanders)?.capabilities?.includes(SUBMIT_APPROVAL) ?? false;
}

function inEligible(principal: string, policy: BatonUpgradeApprovalPolicy): boolean {
  if (!policy.eligible.length) return true;
  const key = normPrincipal(principal);
  return policy.eligible.some((p) => normPrincipal(p) === key);
}

export function batonIsApprovalEligible(
  principal: string,
  policy: BatonUpgradeApprovalPolicy,
  config: BatonConfig,
  commanders: BatonCommander[],
): boolean {
  return batonHasApprovalCapability(principal, config, commanders) && inEligible(principal, policy);
}

export function batonCanApproveAction(
  principal: string,
  action: BatonActionRecord,
  config: BatonConfig,
  commanders: BatonCommander[],
): boolean {
  if (action.status !== 'PENDING') return false;
  if (hasRecordedApproval(action, principal)) return false;
  return batonIsApprovalEligible(principal, effectiveApprovalPolicy(config, action), config, commanders);
}

/** The approvals' weight as the Baton counts it now. */
export function approvalWeight(action: BatonActionRecord, commanders: BatonCommander[], policy: BatonUpgradeApprovalPolicy): number {
  let total = 0;
  for (const p of actionApprovals(action)) {
    const c = commanderOf(p, commanders);
    if (!c?.capabilities?.includes(SUBMIT_APPROVAL) || !inEligible(p, policy)) continue;
    total += commanderWeight(c);
  }
  return total;
}

export function batonApprovalProgressView(
  action: BatonActionRecord,
  config: BatonConfig,
  commanders: BatonCommander[] = [],
): BatonApprovalProgressView {
  const policy = effectiveApprovalPolicy(config, action);
  const approvals = actionApprovals(action);
  const approvedNorm = new Set(approvals.map(normPrincipal));
  const missingRequired = policy.required.filter((p) => !approvedNorm.has(normPrincipal(p)));
  const weight = approvalWeight(action, commanders, policy);
  return {
    threshold: policy.threshold,
    approvalCount: approvals.length,
    approvalWeight: weight,
    approvals,
    eligible: policy.eligible,
    required: policy.required,
    missingRequired,
    quorumMet: weight >= policy.threshold && missingRequired.length === 0,
    policyKind: action.action_type === ACTION_TYPE_CONTROLLER_GRANT ? 'controller grant' : 'upgrade',
    overridden: (action.payload as { approval_policy?: unknown } | undefined)?.approval_policy != null,
  };
}

export function formatApprovalSummary(
  action: BatonActionRecord,
  config: BatonConfig,
  commanders: BatonCommander[] = [],
): string {
  const p = batonApprovalProgressView(action, config, commanders);
  const parts = [`weight ${p.approvalWeight} of ${p.threshold}`];
  if (p.required.length) parts.push(`required: ${p.required.map((x) => x.slice(0, 8) + '…').join(', ')}`);
  if (p.missingRequired.length) parts.push(`missing required: ${p.missingRequired.map((x) => x.slice(0, 8) + '…').join(', ')}`);
  return parts.join(' · ');
}

export function approvalResultMessage(res: BatonUpdateResult): string {
  if (!res.ok) return res.error || 'Approval failed';
  if (res.status === 'APPROVED') return 'Quorum reached — action approved';
  const count = res.approval_count ?? res.approvals?.length ?? 0;
  const threshold = res.threshold ?? 1;
  return `Approval recorded (${count} approval${count === 1 ? '' : 's'}; the threshold is ${threshold}, counted by weight)`;
}

/** Commanders who may approve under `policy`: registered commanders holding submit_approval, in its eligible list. */
export function batonEligibleApprovers(
  config: BatonConfig,
  commanders: BatonCommander[],
  policy?: BatonUpgradeApprovalPolicy,
): BatonCommander[] {
  const p = policy ?? batonDefaultApprovalPolicy(config);
  return commanders.filter((c) => batonIsApprovalEligible(c.principal, p, config, commanders));
}

const policyKey = (p: string) => p.trim().toLowerCase();

function uniquePrincipals(list: readonly string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of list) {
    const p = String(raw).trim();
    if (!p || seen.has(policyKey(p))) continue;
    seen.add(policyKey(p));
    out.push(p);
  }
  return out;
}

/** Whether two approval policies say the same: one threshold, and the same principals in each list, in any order or case. */
export function samePolicy(a: BatonUpgradeApprovalPolicy, b: BatonUpgradeApprovalPolicy): boolean {
  const keys = (list: readonly string[] | undefined) => new Set(uniquePrincipals(list ?? []).map(policyKey));
  const same = (x: Set<string>, y: Set<string>) => x.size === y.size && [...x].every((k) => y.has(k));
  return Number(a.threshold) === Number(b.threshold)
    && same(keys(a.eligible), keys(b.eligible))
    && same(keys(a.required), keys(b.required));
}

/**
 * What the Baton settings panel sends as the upgrade approval policy: null while its fields say what is stored, so a
 * Save of another setting never rewrites the policy. Otherwise the policy the fields say, with every principal kept,
 * a voting commander or not. Throws the Baton's own refusal (approval_policy.py) for a policy it would not store,
 * rather than changing the policy to fit.
 */
export function policyToSave(
  stored: BatonUpgradeApprovalPolicy,
  edited: { threshold: string; eligible: readonly string[]; required: readonly string[] },
): BatonUpgradeApprovalPolicy | null {
  const t = edited.threshold.trim();
  if (!/^\d+$/.test(t) || Number(t) < 1) throw new Error('approval policy threshold must be >= 1');
  const next = { threshold: Number(t), eligible: uniquePrincipals(edited.eligible), required: uniquePrincipals(edited.required) };
  if (next.eligible.length) {
    const may = new Set(next.eligible.map(policyKey));
    const outside = next.required.find((p) => !may.has(policyKey(p)));
    if (outside) throw new Error(`required approver not in eligible list: ${outside}`);
    if (next.threshold > next.eligible.length) throw new Error('threshold cannot exceed number of eligible approvers');
  }
  return samePolicy(stored, next) ? null : next;
}
